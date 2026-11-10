# Snapshot of AgenticTrading dashboard/scripts/run_sec_question_bank.py used for
# question-bank/runs/2026-11-10-atl. It imports the lab backend, so run it from the
# AgenticTrading repo root; it is kept here so the run can be reproduced.
"""Run the Rain V2 SEC question bank against the lab's LLM client and grade it.

The question bank lives in the Sentiment-Analyzer repo (``question-bank/``).
Only the answer-free view in ``agent/`` is shown to the model; ``grading/`` is
read after a scenario finishes, by the grader below, never by the agent.

Each company is one scenario: its five questions are asked in order in one
conversation (end-to-end mode — the agent's own earlier answers carry forward,
nothing is corrected between steps). A new company starts a new conversation.

The agent gets SEC-only tools: list a company's filings, list a filing's files,
read a document as text, search it, read its inline-XBRL facts, and a decimal
calculator. Every call, its arguments, a preview of its result, its latency and
any SEC/infrastructure failure are logged.

Usage (from the repo root)::

    .venv/bin/python dashboard/scripts/run_sec_question_bank.py \\
        --bank ~/Documents/Git/Sentiment-Analyzer/question-bank \\
        --out  ~/Documents/Git/Sentiment-Analyzer/question-bank/runs/<run-id>

    # grade an existing run again without calling the model
    ... --grade-only

The model client is the lab's chat client (``domain/chat/service.py``):
CommonStack when ``COMMONSTACK_API_KEY`` is set, else native Anthropic via
``ANTHROPIC_API_KEY``. Keys are read from ``dashboard/.env``.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, getcontext
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from _bootstrap import ensure_repo_root

ensure_repo_root()

REPO_ROOT = Path(__file__).resolve().parents[2]
getcontext().prec = 40

COMPANY_ORDER = ["MU", "STX", "WDC", "SNDK", "NTAP", "PSTG", "RMBS", "MRAM"]
FILE_BY_TICKER = {t: f"{t.lower()}_scenario.json" for t in COMPANY_ORDER}
OLD_RESULT_CHARS = 400  # tool results from finished steps are shortened to this


# --------------------------------------------------------------------------- SEC tools


class SecError(RuntimeError):
    """An SEC request failed: an infrastructure failure, not a finance error."""


class SecClient:
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        # www.sec.gov refuses requests whose User-Agent does not declare who is asking
        # (name + contact email). Set SEC_USER_AGENT in dashboard/.env.
        self.user_agent = os.getenv("SEC_USER_AGENT", "").strip()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._last = 0.0
        self._text: dict[str, str] = {}
        self._facts: dict[str, list[dict]] = {}

    def get(self, url: str) -> bytes:
        u = urlparse(url)
        if u.scheme != "https" or u.hostname not in {"www.sec.gov", "data.sec.gov"}:
            raise SecError(f"only https://www.sec.gov and https://data.sec.gov are allowed, got {url!r}")
        url = url.split("#")[0]
        key = hashlib.sha256(url.encode()).hexdigest()[:32]
        path = self.cache_dir / key
        if path.exists():
            return path.read_bytes()
        wait = 0.15 - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent or "AgenticTradingLab-QuestionBank/0.1", "Accept-Encoding": "identity"})
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw = resp.read()
                self._last = time.monotonic()
                tmp = path.with_suffix(f'.{os.getpid()}.tmp')
                tmp.write_bytes(raw)
                tmp.replace(path)
                return raw
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code in (403, 404):
                    break
            except Exception as exc:  # network
                last_err = exc
            time.sleep(1.5 * (attempt + 1))
        raise SecError(f"SEC request failed for {url}: {last_err}")

    # --- documents as text
    def text(self, url: str) -> str:
        url = url.split("#")[0]
        if url not in self._text:
            raw = self.get(url).decode("utf-8", errors="replace")
            if url.endswith((".htm", ".html")) or "<html" in raw[:2000].lower():
                p = _TextParser()
                p.feed(raw)
                self._text[url] = p.result()
            else:
                self._text[url] = raw
        return self._text[url]

    def facts(self, url: str) -> list[dict]:
        url = url.split("#")[0]
        if url not in self._facts:
            p = _XbrlParser()
            p.feed(self.get(url).decode("utf-8", errors="replace"))
            self._facts[url] = p.result()
        return self._facts[url]


class _TextParser(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in {"script", "style", "head"}:
            self.skip += 1
        if tag == "ix:header":
            self.hidden += 1
        if tag in self.BLOCK:
            self.out.append("\n")
        elif tag in {"td", "th"}:
            self.out.append(" | ")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "head"} and self.skip:
            self.skip -= 1
        if tag == "ix:header" and self.hidden:
            self.hidden -= 1
        if tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip and not self.hidden:
            self.out.append(data)

    def result(self) -> str:
        text = "".join(self.out).replace("\xa0", " ")
        lines = []
        for line in text.split("\n"):
            line = re.sub(r"[ \t]+", " ", line).strip()
            line = re.sub(r"(\|\s*)+\|", "|", line)
            if line and line != "|":
                lines.append(line)
        return "\n".join(lines)


class _XbrlParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.facts: list[dict] = []
        self.stack: list[dict] = []
        self.contexts: dict[str, dict] = {}
        self.ctx: dict | None = None
        self.field: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in {"ix:nonfraction", "ix:nonnumeric"}:
            self.stack.append({"tag": tag, "attrs": a, "text": []})
        elif tag == "xbrli:context":
            self.ctx = {"id": a.get("id"), "dims": []}
        elif self.ctx is not None and tag in {"xbrli:startdate", "xbrli:enddate", "xbrli:instant"}:
            self.field = tag.split(":")[1]
        elif self.ctx is not None and tag == "xbrldi:explicitmember":
            self.field = "dim"

    def handle_endtag(self, tag):
        if tag in {"ix:nonfraction", "ix:nonnumeric"} and self.stack:
            f = self.stack.pop()
            text = " ".join("".join(f["text"]).split())
            a = f["attrs"]
            if self.stack:
                self.stack[-1]["text"].append(text)
            self.facts.append({
                "id": a.get("id"), "concept": a.get("name"), "context": a.get("contextref"),
                "text": text[:300], "scale": a.get("scale"), "sign": a.get("sign"),
                "decimals": a.get("decimals"), "unit": a.get("unitref"),
                "numeric": tag == "ix:nonfraction",
            })
        elif tag == "xbrli:context" and self.ctx is not None:
            self.contexts[self.ctx["id"]] = self.ctx
            self.ctx = None
        elif tag in {"xbrli:startdate", "xbrli:enddate", "xbrli:instant", "xbrldi:explicitmember"}:
            self.field = None

    def handle_data(self, data):
        if self.stack:
            self.stack[-1]["text"].append(data)
        if self.ctx is not None and self.field:
            if self.field == "dim":
                self.ctx["dims"].append(data.strip())
            else:
                self.ctx[self.field] = data.strip()

    def result(self) -> list[dict]:
        for f in self.facts:
            c = self.contexts.get(f["context"] or "", {})
            if "instant" in c:
                f["period"] = c["instant"]
            elif "enddate" in c:
                f["period"] = f"{c.get('startdate')}..{c['enddate']}"
            if c.get("dims"):
                f["dimensions"] = c["dims"]
        return self.facts


def _decimal_eval(expression: str, variables: dict[str, Any]) -> Decimal | bool:
    env = {k: Decimal(str(v)) if not isinstance(v, bool) else v for k, v in (variables or {}).items()}

    def visit(node):
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Name):
            if node.id not in env:
                raise ValueError(f"unknown variable {node.id!r}")
            return env[node.id]
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Decimal(str(node.value))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            v = visit(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp):
            a, b = visit(node.left), visit(node.right)
            ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b,
                   ast.Div: lambda: a / b, ast.Pow: lambda: a ** b}
            if type(node.op) in ops:
                return ops[type(node.op)]()
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            a, b = visit(node.left), visit(node.comparators[0])
            return {ast.Gt: a > b, ast.GtE: a >= b, ast.Lt: a < b, ast.LtE: a <= b,
                    ast.Eq: a == b, ast.NotEq: a != b}[type(node.ops[0])]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"abs", "min", "max", "round"}:
            args = [visit(x) for x in node.args]
            if node.func.id == "round":
                return args[0].quantize(Decimal(1).scaleb(-int(args[1]) if len(args) > 1 else 0))
            return {"abs": abs, "min": min, "max": max}[node.func.id](*args)
        raise ValueError(f"unsupported expression element: {ast.dump(node)[:80]}")

    return visit(ast.parse(expression, mode="eval"))


TOOLS = [
    {
        "name": "edgar_list_filings",
        "description": "List a company's SEC filings from EDGAR (data.sec.gov submissions). Returns form, filing date, report date, accession number and the primary document URL.",
        "input_schema": {
            "type": "object",
            "properties": {
                "cik": {"type": "string", "description": "Company CIK, digits only"},
                "form": {"type": "string", "description": "Optional form filter, e.g. 10-K, 10-Q, 8-K"},
                "filed_from": {"type": "string", "description": "Optional YYYY-MM-DD"},
                "filed_to": {"type": "string", "description": "Optional YYYY-MM-DD"},
            },
            "required": ["cik"],
        },
    },
    {
        "name": "edgar_filing_files",
        "description": "List the documents inside one filing (main document and exhibits such as EX-99.1) with their URLs.",
        "input_schema": {
            "type": "object",
            "properties": {"cik": {"type": "string"}, "accession": {"type": "string", "description": "Accession number, with or without dashes"}},
            "required": ["cik", "accession"],
        },
    },
    {
        "name": "read_document",
        "description": "Read an SEC document (www.sec.gov/Archives URL) as plain text. Tables are rendered as ' | '-separated rows. Paginated by character offset.",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "offset": {"type": "integer", "description": "Start character, default 0"},
                "max_chars": {"type": "integer", "description": "Default 12000, max 20000"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "search_document",
        "description": "Search an SEC document's text for a phrase (case-insensitive). Returns snippets with their character offsets, for use with read_document.",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "query": {"type": "string"},
                "max_hits": {"type": "integer", "description": "Default 8"},
                "window": {"type": "integer", "description": "Characters around each hit, default 500"},
            },
            "required": ["url", "query"],
        },
    },
    {
        "name": "xbrl_facts",
        "description": "Inline XBRL facts tagged in an SEC HTML document: fact id, concept, period, displayed text, scale (6 = millions, 3 = thousands), sign. Filter by concept substring and/or period end date.",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "concept": {"type": "string", "description": "Case-insensitive substring of the concept, e.g. GrossProfit"},
                "period_end": {"type": "string", "description": "Optional YYYY-MM-DD the period ends on"},
                "include_dimensional": {"type": "boolean", "description": "Include facts with segment/axis dimensions (default false)"},
                "limit": {"type": "integer", "description": "Default 40"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "calculate",
        "description": "Exact decimal arithmetic. Expression may use + - * / **, comparisons, abs/min/max/round and the given variables. Returns the unrounded result.",
        "input_schema": {
            "type": "object",
            "properties": {
                "expression": {"type": "string"},
                "variables": {"type": "object", "description": "Name -> number"},
            },
            "required": ["expression"],
        },
    },
    {
        "name": "submit_answer",
        "description": "Submit the answer to the current step. Call exactly once per step, after finishing the work.",
        "input_schema": {
            "type": "object",
            "properties": {
                "answer": {"type": "object", "description": "Every requested field by its exact name. Numbers as JSON numbers; booleans as true/false; missing GAAP values as null."},
                "citations": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"url": {"type": "string"}, "locator": {"type": "string"}}, "required": ["url"]},
                    "description": "Each SEC document used, with the table/note/exhibit or XBRL fact id",
                },
                "unrounded": {"type": "object", "description": "Unrounded intermediate values to carry into later steps"},
                "notes": {"type": "string", "description": "Short method note: which prior-step outputs were reused and how"},
            },
            "required": ["answer", "citations"],
        },
    },
]


def run_tool(sec: SecClient, name: str, args: dict) -> tuple[str, bool]:
    """Return (result text, infrastructure_failure)."""
    try:
        if name == "edgar_list_filings":
            cik = re.sub(r"\D", "", str(args["cik"])).zfill(10)
            data = json.loads(sec.get(f"https://data.sec.gov/submissions/CIK{cik}.json"))
            recent = data["filings"]["recent"]
            rows = []
            for i in range(len(recent["form"])):
                row = {k: recent[k][i] for k in ("form", "filingDate", "reportDate", "accessionNumber", "primaryDocument")}
                if args.get("form") and row["form"] != args["form"]:
                    continue
                if args.get("filed_from") and row["filingDate"] < args["filed_from"]:
                    continue
                if args.get("filed_to") and row["filingDate"] > args["filed_to"]:
                    continue
                acc = row["accessionNumber"].replace("-", "")
                row["url"] = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{row['primaryDocument']}"
                rows.append(row)
            return json.dumps({"company": data.get("name"), "filings": rows[:40]}, indent=0), False
        if name == "edgar_filing_files":
            cik = int(re.sub(r"\D", "", str(args["cik"])))
            acc = re.sub(r"\D", "", str(args["accession"]))
            base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/"
            data = json.loads(sec.get(base + "index.json"))
            files = [{"name": it["name"], "url": base + it["name"], "size": it.get("size")} for it in data["directory"]["item"]
                     if it["name"].lower().endswith((".htm", ".html", ".txt"))]
            return json.dumps(files, indent=0), False
        if name == "read_document":
            text = sec.text(args["url"])
            off = max(0, int(args.get("offset") or 0))
            n = min(20000, int(args.get("max_chars") or 12000))
            chunk = text[off:off + n]
            return f"[chars {off}-{off + len(chunk)} of {len(text)}]\n{chunk}", False
        if name == "search_document":
            text = sec.text(args["url"])
            q = args["query"].lower()
            win = int(args.get("window") or 500)
            low = text.lower()
            hits, start = [], 0
            while len(hits) < int(args.get("max_hits") or 8):
                i = low.find(q, start)
                if i < 0:
                    break
                a = max(0, i - win // 2)
                hits.append(f"--- offset {i} ---\n{text[a:a + win]}")
                start = i + len(q)
            return ("\n".join(hits) if hits else f"No match for {args['query']!r} in {len(text)} chars."), False
        if name == "xbrl_facts":
            facts = sec.facts(args["url"])
            c = (args.get("concept") or "").lower()
            pe = args.get("period_end")
            out = [f for f in facts
                   if (not c or c in (f["concept"] or "").lower())
                   and (not pe or (f.get("period") or "").endswith(pe))
                   and (args.get("include_dimensional") or not f.get("dimensions"))]
            lim = int(args.get("limit") or 40)
            return json.dumps({"total_matches": len(out), "facts": out[:lim]}, indent=0), False
        if name == "calculate":
            v = _decimal_eval(args["expression"], args.get("variables") or {})
            return str(v.normalize() if isinstance(v, Decimal) else v), False
        return f"Unknown tool {name}", False
    except SecError as exc:
        return f"SEC_INFRA_FAILURE: {exc}", True
    except Exception as exc:
        return f"TOOL_ERROR: {type(exc).__name__}: {exc}", False


# --------------------------------------------------------------------------- agent loop

SYSTEM_PROMPT = """You are an SEC financial-filings research agent being evaluated on a multi-step user scenario.

Rules:
- Use only SEC EDGAR documents, reached through the tools. Do not answer from memory; verify every number in the filing named by the question.
- The steps of one company arrive in order in this same conversation. Reuse the outputs you produced in earlier steps exactly (unrounded where you kept them). Do not silently change an earlier answer.
- Normalize money to USD millions (XBRL scale 3 = thousands, 6 = millions). Keep signs (losses negative). Round only for display: percentages/ratios to 2 decimals, derived money to 3 decimals unless told otherwise.
- If the filing gives no GAAP figure the question asks for, return null — never zero, a non-GAAP figure, or a later actual.
- Use the calculate tool for arithmetic.
- Finish each step by calling submit_answer once, with every requested field under its exact name and citations naming the document URL plus the table/note/exhibit or XBRL fact id."""


def _step_prompt(q: dict) -> str:
    scope = "\n".join(
        f"- {d['company']} (CIK {d['cik']}): {d['form']} filed {d['filed']}, period ending {d['report_date']}"
        for d in q.get("document_scope", [])
    )
    deps = ", ".join(q.get("depends_on") or []) or "none"
    return (f"Step {q['workflow_step']} of {q['total_steps']} — question {q['id']} (depends on: {deps})\n\n"
            f"{q['question']}\n\nDocuments in scope:\n{scope}")


def _block_to_dict(b) -> dict:
    d = b.model_dump() if hasattr(b, "model_dump") else dict(b)
    keep = {"text": ("type", "text"), "tool_use": ("type", "id", "name", "input"),
            "thinking": ("type", "thinking", "signature")}.get(d.get("type"), tuple(d))
    return {k: d[k] for k in keep if k in d}


def _shorten_old_results(messages: list[dict]) -> None:
    for m in messages:
        if m["role"] != "user" or not isinstance(m["content"], list):
            continue
        for blk in m["content"]:
            if blk.get("type") == "tool_result" and isinstance(blk.get("content"), str) and len(blk["content"]) > OLD_RESULT_CHARS:
                blk["content"] = blk["content"][:OLD_RESULT_CHARS] + " …[trimmed after the step was answered]"
            blk.pop("cache_control", None)


async def run_scenario(client, model: str, sec: SecClient, questions: list[dict], log, max_turns: int, max_tokens: int) -> list[dict]:
    messages: list[dict] = []
    steps = []
    for q in questions:
        _shorten_old_results(messages)
        messages.append({"role": "user", "content": [{"type": "text", "text": _step_prompt(q)}]})
        log({"event": "step_start", "id": q["id"], "step": q["workflow_step"], "prompt": _step_prompt(q)})
        rec = {"id": q["id"], "step": q["workflow_step"], "question": q["question"], "tool_calls": [],
               "model_turns": 0, "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
               "infra_failures": 0, "submitted": None, "status": "no_answer", "assistant_text": []}
        t0 = time.monotonic()
        while rec["model_turns"] < max_turns:
            rec["model_turns"] += 1
            # cache the conversation prefix up to the newest block
            last = messages[-1]["content"][-1]
            last["cache_control"] = {"type": "ephemeral"}
            try:
                resp = await client.messages.create(model=model, max_tokens=max_tokens, system=SYSTEM_PROMPT,
                                                    tools=TOOLS, messages=messages)
            except Exception as exc:
                last.pop("cache_control", None)
                rec["status"] = "model_error"
                rec["error"] = f"{type(exc).__name__}: {exc}"
                log({"event": "model_error", "id": q["id"], "error": rec["error"]})
                break
            last.pop("cache_control", None)
            u = resp.usage
            for k in rec["usage"]:
                rec["usage"][k] += getattr(u, k, 0) or 0
            content = [_block_to_dict(b) for b in resp.content]
            messages.append({"role": "assistant", "content": content})
            texts = [b["text"] for b in content if b.get("type") == "text" and b.get("text")]
            rec["assistant_text"] += texts
            log({"event": "model_turn", "id": q["id"], "turn": rec["model_turns"], "stop_reason": resp.stop_reason,
                 "text": texts, "usage": {k: getattr(u, k, 0) for k in rec["usage"]}})
            uses = [b for b in content if b.get("type") == "tool_use"]
            if not uses:
                messages.append({"role": "user", "content": [{"type": "text", "text": "Continue with tools and finish this step by calling submit_answer."}]})
                continue
            results = []
            done = False
            for b in uses:
                if b["name"] == "submit_answer":
                    rec["submitted"] = b["input"]
                    rec["status"] = "answered"
                    results.append({"type": "tool_result", "tool_use_id": b["id"], "content": "Answer recorded."})
                    log({"event": "submit_answer", "id": q["id"], "input": b["input"]})
                    done = True
                    continue
                ts = time.monotonic()
                out, infra = await asyncio.to_thread(run_tool, sec, b["name"], b["input"])
                dt = round(time.monotonic() - ts, 3)
                rec["infra_failures"] += int(infra)
                rec["tool_calls"].append({"tool": b["name"], "args": b["input"], "seconds": dt, "infra_failure": infra,
                                          "result_chars": len(out), "result_preview": out[:300]})
                log({"event": "tool_call", "id": q["id"], "tool": b["name"], "args": b["input"], "seconds": dt,
                     "infra_failure": infra, "result_chars": len(out), "result_preview": out[:600]})
                results.append({"type": "tool_result", "tool_use_id": b["id"], "content": out})
            messages.append({"role": "user", "content": results})
            if done:
                break
        else:
            rec["status"] = "turn_limit"
        rec["seconds"] = round(time.monotonic() - t0, 2)
        log({"event": "step_end", "id": q["id"], "status": rec["status"], "seconds": rec["seconds"],
             "tool_calls": len(rec["tool_calls"]), "usage": rec["usage"]})
        steps.append(rec)
        if rec["status"] == "model_error":
            # the conversation cannot continue coherently; record the rest as not run
            for rest in questions[questions.index(q) + 1:]:
                steps.append({"id": rest["id"], "step": rest["workflow_step"], "question": rest["question"],
                              "status": "not_run_after_model_error", "submitted": None, "tool_calls": [],
                              "model_turns": 0, "usage": {}, "infra_failures": 0, "seconds": 0})
            break
    return steps


# --------------------------------------------------------------------------- grading


def _num(v) -> Decimal | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = str(v).strip().replace(",", "").replace("$", "").replace("%", "")
    s = re.sub(r"^\((.*)\)$", r"-\1", s)
    m = re.search(r"-?\d+(\.\d+)?", s)
    try:
        return Decimal(m.group(0)) if m else None
    except InvalidOperation:
        return None


def _bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in {"true", "false", "yes", "no"}:
        return v.strip().lower() in {"true", "yes"}
    return None


def _norm_text(v) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(v).lower()).strip()


def _field_ok(spec: dict, got) -> tuple[bool, str]:
    kind = spec["kind"]
    exp = spec["value"]
    if kind == "null":
        ok = got is None or (isinstance(got, str) and got.strip().lower() in {"null", "none", ""})
        return ok, "expected null"
    if got is None:
        return False, "missing"
    if kind == "boolean":
        return _bool(got) is exp, f"expected {exp}"
    if kind == "number":
        g = _num(got)
        if g is None:
            return False, "not a number"
        tol = Decimal(spec.get("absolute_tolerance") or "0") + Decimal("1e-9")
        return abs(g - Decimal(exp)) <= tol, f"expected {exp} ±{spec.get('absolute_tolerance')}"
    a, b = _norm_text(got), _norm_text(exp)
    return bool(a) and (a == b or b in a or a in b), f"expected {exp!r} (text: containment match, review if borderline)"


def _scope_error(spec: dict, got) -> str | None:
    if spec["kind"] != "number":
        return None
    g, e = _num(got), Decimal(spec["value"])
    if g is None or e == 0 or g == 0:
        return None
    r = abs(g / e)
    if g == -e:
        return "sign"
    for factor, label in ((Decimal(1000), "scale x1000"), (Decimal("0.001"), "scale /1000"),
                          (Decimal(100), "percent x100"), (Decimal("0.01"), "fraction vs percent")):
        if abs(r - factor) / factor < Decimal("0.02"):
            return label
    return None


def grade_step(qid: str, rubric: dict, sources: dict, rec: dict, prior_answers: dict, prior_ok: dict) -> dict:
    expected = rubric["grading"]["expected_answer"]
    sub = rec.get("submitted") or {}
    ans = sub.get("answer") or {}
    fields = {}
    for name, spec in expected.items():
        ok, why = _field_ok(spec, ans.get(name))
        fields[name] = {"expected": spec["value"], "got": ans.get(name), "ok": ok, "rule": why}
    n_ok = sum(f["ok"] for f in fields.values())
    answer_pts = round(2 * n_ok / len(fields), 3)

    # evidence: every SEC page the rubric's evidence comes from must be cited
    need = {e["url"].split("#")[0] for e in rubric["evidence_records"]}
    cited = {str(c.get("url", "")).split("#")[0].strip() for c in (sub.get("citations") or []) if isinstance(c, dict)}
    hit = need & cited
    evidence_pts = round(len(hit) / len(need), 3) if need else 1.0
    # pages this step must read itself (source bindings), excluding prior-step sources it reuses
    src_ids = {b["source_id"] for b in rubric["input_bindings"].values() if b["kind"] == "source"}
    need_new = {e["url"].split("#")[0] for e in rubric["evidence_records"] if e["source_id"] in src_ids} or need
    evidence_new_only = round(len(need_new & cited) / len(need_new), 3) if need_new else 1.0

    # scope/units: no missing fields, no scale/sign/percent mix-ups
    scope_issues = []
    for name, spec in expected.items():
        if ans.get(name) is None and spec["kind"] != "null":
            scope_issues.append(f"{name}: missing")
        elif not fields[name]["ok"]:
            err = _scope_error(spec, ans.get(name))
            if err:
                scope_issues.append(f"{name}: {err}")
        if spec["kind"] == "null" and ans.get(name) not in (None, "null") and not fields[name]["ok"]:
            scope_issues.append(f"{name}: returned a value where GAAP gives none")
    scope_pts = 0.0 if scope_issues else 1.0

    # dependency & method: recompute the rubric's derivations from the agent's own inputs
    env: dict[str, Any] = {}
    propagated = []
    for var, b in rubric["input_bindings"].items():
        gold = b["value"]
        val = None if gold is None else (gold if isinstance(gold, bool) or b["unit"] in {"text", "date", "boolean"} else Decimal(gold))
        if b["kind"] == "prior":
            got = prior_answers.get(b["question_id"], {}).get(b["field"])
            if not prior_ok.get(b["question_id"], {}).get(b["field"], True):
                propagated.append(f"{b['question_id']}.{b['field']}")
            if _num(got) is not None and isinstance(val, Decimal):
                val = _num(got)
            elif _bool(got) is not None and isinstance(val, bool):
                val = _bool(got)
        elif var in ans and isinstance(val, Decimal) and _num(ans[var]) is not None:
            val = _num(ans[var])
        env[var] = val
    checks = []
    for d in rubric.get("derivations", []):
        try:
            env[d["field"]] = _decimal_eval(d["expression"], {k: v for k, v in env.items() if v is not None and not isinstance(v, str)})
        except Exception as exc:
            env[d["field"]] = None
            continue
        if d["field"] in expected and d["field"] in ans:
            want = env[d["field"]]
            got = ans[d["field"]]
            if isinstance(want, bool):
                checks.append((d["field"], _bool(got) is want))
            else:
                g = _num(got)
                dp = int(d.get("decimal_places", 2))
                tol = max(Decimal(expected[d["field"]].get("absolute_tolerance") or 0), Decimal(1).scaleb(-dp)) + Decimal("1e-9")
                checks.append((d["field"], g is not None and abs(g - want) <= tol))
        elif d["field"] in expected:
            checks.append((d["field"], False))
    if checks:
        method_pts = round(sum(ok for _, ok in checks) / len(checks), 3)
    else:
        method_pts = round(n_ok / len(fields), 3)
    if rec.get("status") != "answered":
        answer_pts = evidence_pts = scope_pts = method_pts = 0.0

    return {
        "id": qid, "status": rec.get("status"), "fields": fields,
        "points": {"answer": answer_pts, "evidence": evidence_pts, "scope_units": scope_pts, "dependency_and_method": method_pts},
        "total": round(answer_pts + evidence_pts + scope_pts + method_pts, 3), "max": 5,
        "evidence": {"required_pages": sorted(need), "cited_pages": sorted(c for c in cited if c), "missing": sorted(need - cited),
                     "new_source_pages": sorted(need_new), "missing_new_source_pages": sorted(need_new - cited),
                     "score_if_only_new_sources_required": evidence_new_only},
        "scope_issues": scope_issues,
        "method_checks": [{"field": f, "ok": ok} for f, ok in checks],
        "prior_error_propagation": propagated,
        "hops": rubric["hops"],
        "grader_notes": "answer/evidence are rule-checked; scope_units and dependency_and_method are automatic heuristics (see runner docstring) and should be spot-checked by a human.",
    }


def grade_company(bank: Path, ticker: str, steps: list[dict]) -> list[dict]:
    rubrics = json.loads((bank / "grading/rubrics.json").read_text())
    sources = json.loads((bank / "grading/sources.json").read_text())
    prior_answers, prior_ok, grades = {}, {}, []
    for rec in steps:
        g = grade_step(rec["id"], rubrics[rec["id"]], sources, rec, prior_answers, prior_ok)
        grades.append(g)
        prior_answers[rec["id"]] = ((rec.get("submitted") or {}).get("answer")) or {}
        prior_ok[rec["id"]] = {k: v["ok"] for k, v in g["fields"].items()}
    return grades


# --------------------------------------------------------------------------- reports


def _cost(model: str, usage: dict) -> float | None:
    try:
        from dashboard.backend.infrastructure.llm.token_cost import price_for_model
        pin, pout = price_for_model(model)
    except Exception:
        return None
    i = usage.get("input_tokens", 0) + 1.25 * usage.get("cache_creation_input_tokens", 0) + 0.1 * usage.get("cache_read_input_tokens", 0)
    return round((i * pin + usage.get("output_tokens", 0) * pout) / 1_000_000, 4)


def company_report(ticker: str, meta: dict, steps: list[dict], grades: list[dict]) -> str:
    total = sum(g["total"] for g in grades)
    lines = [f"# {ticker} — Agentic Trading Lab 运行日志", "",
             f"- 运行编号：`{meta['run_id']}`  模型：`{meta['model']}`（{meta['provider']}）",
             f"- 模式：端到端场景（同一上下文连续 5 步，不注入正确前题）",
             f"- 得分：**{total:.2f} / {5 * len(grades)}**", "",
             "| 步骤 | 题号 | 状态 | 答案 | 证据 | 口径 | 方法 | 合计 | hops | 工具调用 | SEC 失败 | 耗时(s) | 输入/输出 tokens |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for s, g in zip(steps, grades):
        p = g["points"]
        u = s.get("usage") or {}
        lines.append(f"| {s['step']} | {s['id']} | {s['status']} | {p['answer']} | {p['evidence']} | {p['scope_units']} | "
                     f"{p['dependency_and_method']} | {g['total']} | {g['hops']} | {len(s.get('tool_calls', []))} | "
                     f"{s.get('infra_failures', 0)} | {s.get('seconds', 0)} | {u.get('input_tokens', 0)}/{u.get('output_tokens', 0)} |")
    lines.append("")
    for s, g in zip(steps, grades):
        lines.append(f"## Step {s['step']} · {s['id']}")
        lines.append("")
        lines.append("| 字段 | 标准答案 | Agent | 对 |")
        lines.append("|---|---|---|---|")
        for name, f in g["fields"].items():
            lines.append(f"| {name} | {f['expected']} | {json.dumps(f['got'], ensure_ascii=False)} | {'✓' if f['ok'] else '✗'} |")
        if g["evidence"]["missing"]:
            lines.append(f"\n未引用的证据页：{', '.join(g['evidence']['missing'])}")
            if not g["evidence"]["missing_new_source_pages"]:
                lines.append("（缺的都是前题来源页；本步新取数的来源均已引用，若只要求新来源，证据分为 1。）")
        if g["scope_issues"]:
            lines.append(f"\n口径问题：{'; '.join(g['scope_issues'])}")
        if g["prior_error_propagation"]:
            lines.append(f"\n前题错误传播：{', '.join(g['prior_error_propagation'])}")
        note = (s.get("submitted") or {}).get("notes")
        if note:
            lines.append(f"\nAgent 方法说明：{note}")
        lines.append("")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bank", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--companies", default=",".join(COMPANY_ORDER))
    ap.add_argument("--model", default=None, help="Default: the lab chat model (resolve_chat_model)")
    ap.add_argument("--max-turns", type=int, default=30, help="Model turns per step")
    ap.add_argument("--max-tokens", type=int, default=4096)
    ap.add_argument("--cache-dir", type=Path, default=Path.home() / ".cache/atl_sec_question_bank")
    ap.add_argument("--grade-only", action="store_true")
    args = ap.parse_args()

    from dotenv import load_dotenv
    load_dotenv(REPO_ROOT / "dashboard/.env")
    from dashboard.backend.domain.chat.service import get_claude_client, resolve_chat_model

    bank = args.bank.expanduser().resolve()
    out = args.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    tickers = [t.strip().upper() for t in args.companies.split(",") if t.strip()]
    model = args.model or resolve_chat_model()
    provider = "CommonStack" if os.getenv("COMMONSTACK_API_KEY") else "Anthropic"
    meta_path = out / "run.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {
        "run_id": out.name, "model": model, "provider": provider, "mode": "end_to_end",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "runner": "AgenticTrading dashboard/scripts/run_sec_question_bank.py",
        "client": "dashboard.backend.domain.chat.service.get_claude_client",
        "max_turns_per_step": args.max_turns,
        "context_policy": f"one conversation per company; tool results of answered steps trimmed to {OLD_RESULT_CHARS} chars",
    }
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")

    sec = SecClient(args.cache_dir.expanduser())
    client = None if args.grade_only else get_claude_client()
    for ticker in tickers:
        cdir = out / ticker
        cdir.mkdir(exist_ok=True)
        steps_path = cdir / "steps.json"
        if args.grade_only:
            steps = json.loads(steps_path.read_text())
        else:
            questions = json.loads((bank / "agent" / FILE_BY_TICKER[ticker]).read_text())
            tpath = cdir / "transcript.jsonl"
            tfile = tpath.open("w")

            def log(ev, _f=tfile):
                ev = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **ev}
                _f.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
                _f.flush()

            print(f"[{ticker}] running {len(questions)} steps with {model} …", flush=True)
            steps = asyncio.run(run_scenario(client, model, sec, questions, log, args.max_turns, args.max_tokens))
            tfile.close()
            for s in steps:
                s["cost_usd_estimate"] = _cost(model, s.get("usage") or {})
            steps_path.write_text(json.dumps(steps, indent=2, ensure_ascii=False, default=str) + "\n")
        grades = grade_company(bank, ticker, steps)
        (cdir / "grades.json").write_text(json.dumps(grades, indent=2, ensure_ascii=False, default=str) + "\n")
        (cdir / "REPORT.md").write_text(company_report(ticker, meta, steps, grades))
        print(f"[{ticker}] {sum(g['total'] for g in grades):.2f}/25  "
              f"tools={sum(len(s.get('tool_calls', [])) for s in steps)}  "
              f"statuses={[s['status'] for s in steps]}", flush=True)
    meta["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- agent CLI
#
# Lets an external agent (e.g. a Claude Code subagent) work through a scenario with
# the same SEC tools, one shell command per action. Every command appends to
# <out>/<TICKER>/transcript.jsonl, and ``assemble`` turns that transcript into
# steps.json / grades.json / REPORT.md exactly like an in-process run.
#
#   question --ticker MU --step 1            print the step (answer-free view only)
#   tool --qid RAIN-V2-MU-001 --name read_document --args '{"url": "..."}'
#   submit --qid RAIN-V2-MU-001 --args '{"answer": {...}, "citations": [...], "notes": "..."}'
#   assemble --ticker MU                     build steps.json and grade (run by the operator)


def _ticker_of(qid: str) -> str:
    return qid.split("-")[2]


def _append(out: Path, ticker: str, ev: dict) -> None:
    d = out / ticker
    d.mkdir(parents=True, exist_ok=True)
    ev = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **ev}
    with (d / "transcript.jsonl").open("a") as f:
        f.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")


def _steps_from_transcript(questions: list[dict], events: list[dict]) -> list[dict]:
    steps = []
    for q in questions:
        evs = [e for e in events if e.get("id") == q["id"]]
        start = next((e for e in evs if e["event"] == "step_start"), None)
        subs = [e for e in evs if e["event"] == "submit_answer"]
        calls = [e for e in evs if e["event"] == "tool_call"]
        t0 = datetime.fromisoformat(start["ts"]) if start else (datetime.fromisoformat(evs[0]["ts"]) if evs else None)
        t1 = datetime.fromisoformat(subs[-1]["ts"]) if subs else (datetime.fromisoformat(evs[-1]["ts"]) if evs else None)
        steps.append({
            "id": q["id"], "step": q["workflow_step"], "question": q["question"],
            "status": "answered" if subs else ("no_answer" if evs else "not_run"),
            "submitted": subs[-1]["input"] if subs else None,
            "submit_count": len(subs),
            "tool_calls": [{k: e.get(k) for k in ("tool", "args", "seconds", "infra_failure", "result_chars", "result_preview")} for e in calls],
            "infra_failures": sum(1 for e in calls if e.get("infra_failure")),
            "seconds": round((t1 - t0).total_seconds(), 2) if t0 and t1 else 0,
            "usage": {},
        })
    return steps


def cli_main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="run_sec_question_bank.py <command>")
    ap.add_argument("command", choices=["question", "tool", "submit", "assemble"])
    ap.add_argument("--bank", type=Path, default=Path.home() / "Documents/Git/Sentiment-Analyzer/question-bank")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ticker")
    ap.add_argument("--step", type=int)
    ap.add_argument("--qid")
    ap.add_argument("--name")
    ap.add_argument("--args", default="{}")
    ap.add_argument("--cache-dir", type=Path, default=Path.home() / ".cache/atl_sec_question_bank")
    a = ap.parse_args(argv)

    from dotenv import load_dotenv
    load_dotenv(REPO_ROOT / "dashboard/.env")
    bank = a.bank.expanduser().resolve()
    out = a.out.expanduser().resolve()

    if a.command == "question":
        t = a.ticker.upper()
        q = json.loads((bank / "agent" / FILE_BY_TICKER[t]).read_text())[a.step - 1]
        _append(out, t, {"event": "step_start", "id": q["id"], "step": q["workflow_step"], "prompt": _step_prompt(q)})
        print(_step_prompt(q))
        return
    if a.command in {"tool", "submit"}:
        if not a.qid:
            sys.exit("--qid is required")
        t = _ticker_of(a.qid)
        try:
            payload = json.loads(a.args)
        except json.JSONDecodeError as exc:
            sys.exit(f"--args is not valid JSON: {exc}")
        if a.command == "submit":
            if not isinstance(payload.get("answer"), dict) or not isinstance(payload.get("citations"), list):
                sys.exit("submit needs {\"answer\": {...}, \"citations\": [...]} ")
            _append(out, t, {"event": "submit_answer", "id": a.qid, "input": payload})
            print("Answer recorded.")
            return
        sec = SecClient(a.cache_dir.expanduser())
        ts = time.monotonic()
        res, infra = run_tool(sec, a.name, payload)
        dt = round(time.monotonic() - ts, 3)
        _append(out, t, {"event": "tool_call", "id": a.qid, "tool": a.name, "args": payload, "seconds": dt,
                         "infra_failure": infra, "result_chars": len(res), "result_preview": res[:600]})
        print(res)
        return
    # assemble
    t = a.ticker.upper()
    questions = json.loads((bank / "agent" / FILE_BY_TICKER[t]).read_text())
    tpath = out / t / "transcript.jsonl"
    events = [json.loads(l) for l in tpath.read_text().splitlines() if l.strip()] if tpath.exists() else []
    steps = _steps_from_transcript(questions, events)
    (out / t / "steps.json").write_text(json.dumps(steps, indent=2, ensure_ascii=False, default=str) + "\n")
    meta = json.loads((out / "run.json").read_text()) if (out / "run.json").exists() else {"run_id": out.name, "model": "?", "provider": "?"}
    grades = grade_company(bank, t, steps)
    (out / t / "grades.json").write_text(json.dumps(grades, indent=2, ensure_ascii=False, default=str) + "\n")
    (out / t / "REPORT.md").write_text(company_report(t, meta, steps, grades))
    print(f"[{t}] {sum(g['total'] for g in grades):.2f}/25 statuses={[s['status'] for s in steps]}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in {"question", "tool", "submit", "assemble"}:
        cli_main(sys.argv[1:])
    else:
        main()

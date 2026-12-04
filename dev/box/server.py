"""Seekr box API: LLM + web research (runs on the Kaggle GPU machine, behind the Cloudflare tunnel; every route but /ping needs the token).

  GET  /ping                      "ok" (no token: the tunnel check)
  GET  /health                    model, backends, fetch methods, search engines, jobs, idle seconds
  GET  /v1/models                 OpenAI-compatible
  POST /v1/chat/completions       OpenAI-compatible, streaming too; add  "web_search": true  (or {"queries": [...], "limit": 4})
                                  to ground the answer in web results; the sources come back in "sources"
  POST /ask                       quick search-and-answer: plan queries -> multi-engine search -> read pages (stealth fetch)
                                  -> rank passages -> answer with [n] citations; "stream": true gives server-sent events
  POST /research                  automated research -> Markdown bundle (report.md, sources/*.md, images/, meta.json);
                                  modes report | answer | collect | extract; "stream": true follows it live, else a job id
  POST /extract                   pages (urls or a query) -> one JSON object per page, by your instruction / JSON schema
  GET  /jobs, /jobs/{id}          research jobs and their state;  GET /jobs/{id}/events  (SSE, from any point)
  GET  /jobs/{id}/bundle          the finished bundle as a .zip;  DELETE /jobs/{id}
  POST /fetch                     one page through the anti-bot fetch ladder -> Markdown (+ images, + bundle zip)
  POST /search                    multi-engine web search, merged;  POST /images, /news  image and news search
  POST /scrape                    (older name of /fetch, Firecrawl-shaped answer)
Requests are spread over the llama-servers (one per GPU, or one over both) by how busy each is."""
import asyncio
import base64
import contextlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import time
import zipfile
from pathlib import Path
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

import fetch as fx
import images as imgs
import research
import safety
import search as srch
import websearch as ws

TOKEN = os.environ["BOX_TOKEN"]
DEADLINE = float(os.environ.get("BOX_DEADLINE", "0") or 0)
CFG = json.loads(os.environ.get("BOX_CONFIG", "{}"))
BACKENDS = [b.strip().rstrip("/") for b in os.environ.get("LLM_BACKENDS", "").split(",") if b.strip()]
VERSION = "3.0.1"                      # the release (CHANGELOG.md), shown by /health
MODEL = CFG.get("model", "local")
PLAN_QUERIES = int(CFG.get("plan_queries", 2))
SEARCH_LIMIT = int(CFG.get("search_limit", 4))
MAX_SOURCES = int(CFG.get("max_sources", 6))
CONTEXT_CHARS = int(CFG.get("context_chars", 36000))
ANSWER_TOKENS = int(CFG.get("answer_max_tokens", 6000))
TEMPERATURE = float(CFG.get("temperature", 0.3))
EFFORT = CFG.get("effort") or {}
# thinking tokens allowed per task: Inkling can reason in long loops (a report once spent all 16000 tokens thinking and
# wrote nothing); llama-server ends the thinking at the budget and the rest of max_tokens goes to the text
BUDGET = CFG.get("think_budget") or {}
BUDGET_MSG = "\n\nThat is enough thinking: write the final answer now.\n"                           # reasoning effort per task, for models whose template takes it (Inkling)
ASK_PAGE_TIMEOUT = float(CFG.get("ask_page_timeout", 45))
MAX_JOBS = int(CFG.get("max_jobs", 2))                      # research jobs that run at once (the others wait in line)
JOB_TTL_H = float(CFG.get("job_ttl_h", 8))
JOBS_DIR = Path(os.environ.get("JOBS_DIR", "/tmp/jobs"))
MAX_URLS = 6
LLM_TIMEOUT_S = float(CFG.get("llm_timeout_s", 3 * 3600))   # longest wait for llama-server on one request
KEEPALIVE_S = 15            # Cloudflare cuts a request that sends nothing for ~100 s

app = FastAPI(title="Seekr box", docs_url=None, redoc_url=None, openapi_url=None)
STATE = {"last": time.time(), "started": time.time(), "requests": 0, "loops_stopped": 0}
INFLIGHT = {b: 0 for b in BACKENDS}
# The slots of a llama-server share one context pool. If requests running together outgrow it, llama-server fails ALL of
# them ("Context size has been exceeded"), so each request reserves its estimated size here and waits until it fits.
POOL = int(CFG.get("ctx_per_slot") or 0)
RESERVED = {b: 0 for b in BACKENDS}
_pool_cond = None
_http = None


def http():
    global _http
    if _http is None:
        # a long prompt is read before the first byte comes back (150k tokens: over 15 minutes on 2xT4), so the read limit
        # is generous; requests are still cancelled when the caller goes away
        _http = httpx.AsyncClient(timeout=httpx.Timeout(LLM_TIMEOUT_S, connect=10))
    return _http


def auth(request: Request):
    h = request.headers.get("authorization", "")
    tok = h[7:].strip() if h.lower().startswith("bearer ") else request.headers.get("x-box-token", "")
    if not hmac.compare_digest(tok.encode(), TOKEN.encode()):
        raise HTTPException(401, "bad or missing token")
    if request.url.path != "/health":                 # the notebook's own health polling must not count as activity
        STATE["last"] = time.time()
        STATE["requests"] += 1


def need_tokens(messages, max_tokens):
    """a generous estimate of the context one request takes: its text (~2.5 characters a token), images, the output"""
    n = 0.0
    for m in messages or []:
        c = m.get("content") if isinstance(m, dict) else m
        for p in (c if isinstance(c, list) else [c]):
            if isinstance(p, dict) and p.get("type") not in (None, "text"):
                n += 1500                                  # an image
            else:
                n += len(p.get("text") or "" if isinstance(p, dict) else str(p or "")) / 2.5
        n += 8
    return int(n) + int(max_tokens or ANSWER_TOKENS)


@contextlib.asynccontextmanager
async def backend(need=0):
    global _pool_cond
    if not BACKENDS:
        raise HTTPException(503, "no llama-server is running on the box")
    _pool_cond = _pool_cond or asyncio.Condition()

    def fits(x):                                           # alone, a request may use the whole pool (llama-server checks the rest)
        return not POOL or RESERVED[x] == 0 or RESERVED[x] + need <= POOL
    async with _pool_cond:
        await _pool_cond.wait_for(lambda: any(fits(x) for x in BACKENDS))
        b = min((x for x in BACKENDS if fits(x)), key=lambda x: (INFLIGHT[x], RESERVED[x]))
        INFLIGHT[b] += 1
        RESERVED[b] += need
    try:
        yield b
    finally:
        async with _pool_cond:
            INFLIGHT[b] -= 1
            RESERVED[b] -= need
            _pool_cond.notify_all()


# ----------------------------------------------------------------- the model
class ThinkSplitter:
    """reasoning and answer apart when the server leaves the <think>...</think> block inside the text"""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.mode, self.buf = "detect", ""

    def feed(self, s):
        out, self.buf = [], self.buf + s
        while True:
            if self.mode == "detect":
                t = self.buf.lstrip()
                if t.startswith(self.OPEN):
                    self.buf, self.mode = t[len(self.OPEN):], "think"; continue
                if len(t) < len(self.OPEN) and self.OPEN.startswith(t):
                    break                                  # might still become the tag
                self.mode = "answer"; continue
            if self.mode == "think":
                i = self.buf.find(self.CLOSE)
                if i >= 0:
                    if self.buf[:i]:
                        out.append(("reasoning", self.buf[:i]))
                    self.buf, self.mode = self.buf[i + len(self.CLOSE):].lstrip("\n"), "answer"; continue
                keep = len(self.CLOSE) - 1
                if len(self.buf) > keep:
                    out.append(("reasoning", self.buf[:-keep])); self.buf = self.buf[-keep:]
                break
            if self.buf:
                out.append(("content", self.buf)); self.buf = ""
            break
        return out

    def flush(self):
        b, self.buf = self.buf, ""
        return [("reasoning" if self.mode == "think" else "content", b)] if b else []


def split_think(content, reasoning=""):
    if not reasoning and "</think>" in content:
        head, _, content = content.partition("</think>")
        reasoning, content = head.replace("<think>", "").strip(), content.lstrip("\n")
    return content.strip(), (reasoning or "").strip()


def think_fields(body, effort, budget):
    if effort:
        body["reasoning_effort"] = effort
    if budget:
        body["reasoning_budget_tokens"] = int(budget)
        body["reasoning_budget_message"] = BUDGET_MSG
    return body


async def llm_chat(messages, max_tokens=1024, temperature=0.2, effort=None, budget=None, schema=None):
    """one answer, not streamed -> (answer, reasoning). schema: a JSON schema the answer must follow (llama.cpp turns it into
    a grammar for the text after the thinking: a small model then always returns valid JSON)"""
    body = {"model": MODEL, "messages": messages, "max_tokens": max_tokens, "temperature": temperature, "stream": False}
    think_fields(body, effort, budget)
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema, "strict": True}}
    async with backend(need_tokens(messages, max_tokens)) as b:
        r = await http().post(b + "/v1/chat/completions", json=body)
        if r.status_code == 400 and schema:           # a schema llama.cpp cannot turn into a grammar: ask once more without it
            body.pop("response_format")
            r = await http().post(b + "/v1/chat/completions", json=body)
    if r.status_code != 200:
        raise HTTPException(502, f"llama-server answered {r.status_code}: {r.text[:300]}")
    m = r.json()["choices"][0]["message"]
    return split_think(m.get("content") or "", m.get("reasoning_content") or "")


async def llm_stream(messages, max_tokens, temperature, effort=None, budget=None):
    """yields ("reasoning" | "content", text) pieces, then ("usage", {...}) at the end"""
    body = {"model": MODEL, "messages": messages, "max_tokens": max_tokens, "temperature": temperature, "stream": True,
            "stream_options": {"include_usage": True}}
    think_fields(body, effort, budget)
    split, last = ThinkSplitter(), {}
    finish = None
    async with backend(need_tokens(messages, max_tokens)) as b:
        async with http().stream("POST", b + "/v1/chat/completions", json=body) as r:
            if r.status_code != 200:
                raise HTTPException(502, f"llama-server answered {r.status_code}: {(await r.aread()).decode('utf-8', 'replace')[:300]}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    j = json.loads(data)
                except ValueError:
                    continue
                if j.get("usage") or j.get("timings"):
                    last = {"usage": j.get("usage"), "timings": j.get("timings")}
                ch = j.get("choices") or []
                if ch and ch[0].get("finish_reason"):
                    finish = ch[0]["finish_reason"]
                delta = (ch[0].get("delta") or {}) if ch else {}
                if delta.get("reasoning_content"):
                    yield "reasoning", delta["reasoning_content"]
                if delta.get("content"):
                    for kind, text in split.feed(delta["content"]):
                        yield kind, text
    for kind, text in split.flush():
        yield kind, text
    yield "usage", {**(last or {}), "finish_reason": finish}


# ----------------------------------------------------------------- the pipeline
def today():
    return time.strftime("%A, %d %B %Y", time.gmtime())


PLAN_PROMPT = """Today is {date}. Turn the question into at most {n} short web search queries (3 to 8 words each) that would find the
facts needed to answer it. Use the question's own names, versions and numbers; add the year only if recency matters.
Reply with ONLY a JSON array of strings, for example ["first query", "second query"].
{history}Question: {question}"""

ANSWER_SYSTEM = """You are a careful research assistant. Today is {date}.
Answer the question using the numbered web sources. Put the number of the source after each claim it supports, like [1] or [2][3].
If the sources disagree, say so. If they do not contain the answer, say what is missing instead of guessing.
Never invent sources, links or quotes. Answer in the language of the question and keep it concise."""

OFFLINE_SYSTEM = """You are a helpful assistant. Today is {date}. Answer from your own knowledge and say so when something may be out of date."""


def parse_queries(text, n, fallback):
    m = re.search(r"\[.*?\]", text, re.S)
    qs = []
    if m:
        try:
            qs = [str(x).strip() for x in json.loads(m.group(0)) if str(x).strip()]
        except ValueError:
            qs = []
    if not qs:
        qs = [re.sub(r'^[\s\-*\d.)"]+|["\s]+$', "", l) for l in text.splitlines() if 3 <= len(l.strip()) <= 120][:n]
    return (qs or [fallback])[:n]


TBS = {"qdr:d": "day", "qdr:w": "week", "qdr:m": "month", "qdr:y": "year"}


class AskIn(BaseModel):
    question: str
    history: list = []
    search: bool = True                 # False: just chat with the history
    plan: Optional[bool] = None         # False: the question itself is the one query
    queries: Optional[list] = None      # your own queries (skips planning)
    urls: Optional[list] = None         # pages to read (a URL inside the question counts too)
    limit: Optional[int] = None         # results per query
    max_sources: Optional[int] = None
    recent: Optional[str] = None        # day | week | month | year
    tbs: Optional[str] = None           # older form of recent: qdr:d (day), qdr:w, qdr:m, qdr:y
    engines: Optional[list] = None      # e.g. ["ddgs:bing", "ddgs:google", "searxng", "firecrawl"]
    region: Optional[str] = None
    country: Optional[str] = None
    methods: Optional[list] = None      # fetch methods, e.g. ["http", "browser"]
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    stream: bool = False


async def gather_sources(a: AskIn, q, emit):
    """plan -> search (all engines) -> read the best pages (fetch ladder) -> context.
    emit(event) tells the caller what happens; -> (context, sources, queries, timings)"""
    timings, queries = {}, []
    urls = list(dict.fromkeys([u for u in (a.urls or []) if isinstance(u, str)] + ws.extract_urls(q)))[:MAX_URLS]
    own = [str(x).strip() for x in (a.queries or []) if str(x).strip()][:PLAN_QUERIES + 2]
    max_sources = a.max_sources or MAX_SOURCES
    job = research.Job({"methods": a.methods, "page_timeout": ASK_PAGE_TIMEOUT, "fetch_concurrency": 6}, None, emit)
    if urls:
        t0 = time.time(); await emit({"type": "status", "stage": "reading"})
        await research.read_pages(job, [{"url": u} for u in urls], len(urls), named=True)
        timings["read_s"] = round(time.time() - t0, 1)
    if own or not urls or a.plan:
        queries = own
        if not queries and a.plan is not False:
            t0 = time.time(); await emit({"type": "status", "stage": "planning"})
            hist = "".join(f"{m.get('role', 'user')}: {str(m.get('content', ''))[:300]}\n" for m in (a.history or [])[-4:])
            prompt = PLAN_PROMPT.format(date=today(), n=PLAN_QUERIES, question=q, history=f"Conversation so far:\n{hist}" if hist else "")
            try:
                text, _ = await llm_chat([{"role": "user", "content": prompt}], max_tokens=3000, temperature=0.2,
                                        effort=EFFORT.get("plan"), budget=BUDGET.get("plan"),
                                        schema={"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": PLAN_QUERIES})
                queries = parse_queries(text, PLAN_QUERIES, q)
            except Exception as e:
                await emit({"type": "warning", "message": f"query planning failed ({str(getattr(e, 'detail', e))[:80]}): the question itself is searched"})
            timings["plan_s"] = round(time.time() - t0, 1)
        queries = queries or [re.sub(r"https?://\S+", "", q).strip()[:300] or q]
        await emit({"type": "queries", "queries": queries})
        t0 = time.time(); await emit({"type": "status", "stage": "searching"})
        limit = a.limit or SEARCH_LIMIT
        recent = a.recent or TBS.get(a.tbs or "")
        found = await asyncio.gather(*[srch.search(x, limit=max(limit, 4), recent=recent, engines=a.engines, region=a.region) for x in queries])
        if not any(found):
            await emit({"type": "warning", "message": "no search engine answered: " + "; ".join(f"{k}: {v}" for k, v in srch.STATS["last_errors"].items())[:300]})
        timings["search_s"] = round(time.time() - t0, 1)
        t0 = time.time(); await emit({"type": "status", "stage": "reading"})
        cands = ws.interleave([f[:limit] for f in found])
        await research.read_pages(job, cands, max(0, max_sources - len(job.pages)))
        if len(job.pages) < max_sources:                      # pages that failed: the next results take their place
            await research.read_pages(job, cands, max_sources - len(job.pages))
        for c in cands:                                       # still short: the search snippets are better than nothing
            if len(job.pages) >= 2 or not c.get("snippet"):
                break
            if not any(p["url"] == c["url"] for p in job.pages):
                job.pages.append({"title": c.get("title") or c["url"], "url": c["url"], "markdown": c["snippet"], "method": "snippet"})
        timings["read_s"] = round(time.time() - t0, 1)
    results = ws.dedupe(job.pages)[:max_sources]
    if not results:
        return "", [], queries, timings
    ctx, sources = ws.build_context(" ".join(queries or [q]) + " " + q, results, CONTEXT_CHARS)
    by_url = {p["url"]: p for p in results}
    for s in sources:
        s["method"] = by_url.get(s["url"], {}).get("method")
    return ctx, sources, queries, timings


async def ask_events(a: AskIn):
    q = a.question.strip()
    if not q:
        raise HTTPException(400, "empty question")
    pending = []

    async def emit(ev):
        pending.append(ev)
    ctx, sources, queries, timings = "", [], [], {}
    if a.search:
        task = asyncio.create_task(gather_sources(a, q, emit))
        while not task.done():                        # events as they happen, while the work runs
            await asyncio.wait({task}, timeout=0.2)
            while pending:
                yield pending.pop(0)
        ctx, sources, queries, timings = task.result()
        while pending:
            yield pending.pop(0)
        yield {"type": "sources", "sources": sources}
        if not sources:
            yield {"type": "warning", "message": "no web sources found: answering from the model's own knowledge"}
    history = [{"role": m.get("role", "user"), "content": str(m.get("content", ""))} for m in (a.history or [])[-6:]
               if isinstance(m, dict) and m.get("role") in ("user", "assistant")]
    if ctx:   # the question before the sources too: with it only at the end, a quiz page among them made the model answer
        #       "you asked no question" (4 of 5 live; 0 of 5 like this)
        messages = [{"role": "system", "content": ANSWER_SYSTEM.format(date=today())}] + history + \
                   [{"role": "user", "content": f"QUESTION: {q}\n\nSOURCES:\n{ctx}\n\nQUESTION: {q}"}]
    else:
        messages = [{"role": "system", "content": OFFLINE_SYSTEM.format(date=today())}] + history + [{"role": "user", "content": q}]
    yield {"type": "status", "stage": "answering"}
    t0, usage = time.time(), {}
    async for kind, text in llm_stream(messages, a.max_tokens or ANSWER_TOKENS, TEMPERATURE if a.temperature is None else a.temperature,
                                       effort=EFFORT.get("answer" if ctx else "chat"), budget=BUDGET.get("answer" if ctx else "chat")):
        if kind == "usage":
            usage = text
        else:
            yield {"type": "delta" if kind == "content" else "reasoning", "text": text}
    if (usage or {}).get("finish_reason") == "length":
        yield {"type": "delta", "text": f"\n\n> _Cut off at the limit of {a.max_tokens or ANSWER_TOKENS} tokens (thinking + answer)._"}
    timings["answer_s"] = round(time.time() - t0, 1)
    tps = ((usage or {}).get("timings") or {}).get("predicted_per_second")
    yield {"type": "done", "timings": timings, "usage": (usage or {}).get("usage"), "tokens_per_s": round(tps, 1) if tps else None}


def sse(ev):
    return ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode()


def keepalive_json(factory):
    """a JSON answer that may take minutes: blanks go out meanwhile (JSON allows leading spaces), so the tunnel stays open"""
    async def gen():
        task = asyncio.create_task(factory())
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=KEEPALIVE_S)
                if not task.done():
                    yield b" "
            try:
                yield json.dumps(task.result(), ensure_ascii=False).encode()
            except HTTPException as e:
                yield json.dumps({"error": {"message": e.detail, "code": e.status_code}}).encode()
            except Exception as e:
                yield json.dumps({"error": {"message": f"{type(e).__name__}: {str(e)[:300]}"}}).encode()
        finally:
            if not task.done():
                task.cancel()
    return StreamingResponse(gen(), media_type="application/json")


async def ask_collect(a: AskIn):
    out = {"answer": "", "reasoning": "", "queries": [], "sources": [], "warnings": [], "timings": {}}
    async for ev in ask_events(a):
        t = ev["type"]
        if t == "delta":
            out["answer"] += ev["text"]
        elif t == "reasoning":
            out["reasoning"] += ev["text"]
        elif t in ("queries", "sources"):
            out[t] = ev[t]
        elif t == "warning":
            out["warnings"].append(ev["message"])
        elif t == "done":
            out["timings"], out["usage"], out["tokens_per_s"] = ev["timings"], ev.get("usage"), ev.get("tokens_per_s")
    out["answer"], out["reasoning"] = out["answer"].strip(), out["reasoning"].strip()
    return out


# ----------------------------------------------------------------- routes
@app.get("/ping")
async def ping():
    return PlainTextResponse("ok")


async def gpu_memory():
    """used / total MiB per GPU (nvidia-smi), to see what context, -ub or a layout change leaves free; [] without GPUs"""
    try:
        p = await asyncio.create_subprocess_exec("nvidia-smi", "--query-gpu=index,name,memory.used,memory.total,utilization.gpu",
                                                 "--format=csv,noheader,nounits", stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(p.communicate(), 5)
    except (OSError, asyncio.TimeoutError):
        return []
    rows = [[x.strip() for x in line.split(",")] for line in out.decode().splitlines() if line.count(",") == 4]
    return [{"gpu": int(i), "name": n, "used_mib": int(u), "total_mib": int(t), "busy_pct": int(b)}
            for i, n, u, t, b in rows if i.isdigit() and u.isdigit() and t.isdigit() and b.isdigit()]


@app.get("/health", dependencies=[Depends(auth)])
async def health():
    ready = {}
    for b in BACKENDS:
        try:
            ready[b] = (await http().get(b + "/health", timeout=3)).status_code == 200
        except Exception:
            ready[b] = False
    return {"ok": True, "version": VERSION, "model": MODEL, "quant": CFG.get("quant"), "layout": CFG.get("layout"), "slots": CFG.get("slots"),
            "ctx_per_slot": CFG.get("ctx_per_slot"), "thinking": CFG.get("thinking"), "effort": EFFORT, "vision": CFG.get("vision"),
            "speculative": CFG.get("speculative"), "gpus": await gpu_memory(),
            "backends": {b: {"ready": ready[b], "inflight": INFLIGHT[b], "context_reserved": RESERVED[b], "context": POOL} for b in BACKENDS},
            "firecrawl": ws.has_key(), "firecrawl_url": os.environ.get("FIRECRAWL_API_URL", "https://api.firecrawl.dev/v2"),
            "web": dict(ws.STATS), "fetch": fx.stats(), "search": {"engines": srch.engines_on(), **srch.STATS},
            "jobs": {st: sum(j.status == st for j in JOBS.values()) for st in ("queued", "running", "done", "failed")},
            "idle_s": int(time.time() - STATE["last"]), "requests": STATE["requests"], "agent_loops_stopped": STATE["loops_stopped"],
            "deadline_in_s": int(DEADLINE - time.time()) if DEADLINE else None, "uptime_s": int(time.time() - STATE["started"])}


@app.get("/v1/models", dependencies=[Depends(auth)])
async def models():
    return {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "box"}]}


def last_user_text(messages):
    for m in reversed(messages):
        if m.get("role") == "user":
            c = m.get("content")
            return c if isinstance(c, str) else " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return ""


def loop_guard(body, repeats=3):
    """an agent that made the same tool call (same arguments, same result) `repeats` times is stuck: that tool is left out of
    this one request, so the model must answer or try something else. Measured with agent_check: the model ignored 20 written
    warnings in a row, but moved on as soon as the tool was gone. -> the name of the tool left out, or None"""
    asked, calls = {}, []
    for m in body.get("messages") or []:
        if not isinstance(m, dict):
            continue
        for tc in (m.get("tool_calls") or []) if m.get("role") == "assistant" else []:
            if not isinstance(tc, dict):
                continue
            f = tc.get("function") or {}
            asked[tc.get("id")] = (f.get("name"), str(f.get("arguments")))
        if m.get("role") == "tool" and m.get("tool_call_id") in asked:
            calls.append((*asked[m["tool_call_id"]], str(m.get("content"))[:4000]))
    tools = body.get("tools") or []
    if not calls or calls.count(calls[-1]) < repeats:
        return None
    name = calls[-1][0]
    kept = [t for t in tools if (t.get("function") or {}).get("name") != name]
    if not kept or len(kept) == len(tools):
        return None
    body["tools"] = kept
    if isinstance(body.get("tool_choice"), dict):                  # it may name the tool that is now left out
        body["tool_choice"] = "auto"
    return name


@app.post("/v1/chat/completions", dependencies=[Depends(auth)])
async def chat(request: Request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "the body is not JSON")
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        raise HTTPException(400, "\"messages\" is missing")
    if not body["messages"]:                  # llama-server would answer an empty prompt with whatever the model makes up
        raise HTTPException(400, "\"messages\" is empty")
    web = body.pop("web_search", None)
    body.setdefault("model", MODEL)
    if EFFORT.get("chat") and "reasoning_effort" not in body:     # the caller's own setting wins
        body["reasoning_effort"] = EFFORT["chat"]
    if BUDGET.get("chat") and "reasoning_budget_tokens" not in body and "thinking_budget_tokens" not in body:
        body["reasoning_budget_tokens"], body["reasoning_budget_message"] = int(BUDGET["chat"]), BUDGET_MSG
    if loop_guard(body):
        STATE["loops_stopped"] += 1
    sources = []
    if web:
        opts = web if isinstance(web, dict) else {}
        q = last_user_text(body["messages"])
        a = AskIn(question=q or " ", history=[], queries=opts.get("queries"), urls=opts.get("urls"), limit=opts.get("limit"),
                  max_sources=opts.get("max_sources"), tbs=opts.get("tbs"), recent=opts.get("recent"), engines=opts.get("engines"),
                  methods=opts.get("methods"), country=opts.get("country"), plan=opts.get("plan"))
        notes = []

        async def emit(ev):
            if ev["type"] == "warning":
                notes.append(ev["message"])
        ctx, sources, _, _ = await gather_sources(a, q, emit)
        if ctx:
            system = ANSWER_SYSTEM.format(date=today()) + f"\n\nSOURCES:\n{ctx}"
            msgs = list(body["messages"])
            if msgs and msgs[0].get("role") == "system" and isinstance(msgs[0].get("content"), str):
                msgs[0] = {"role": "system", "content": msgs[0]["content"] + "\n\n" + system}
            else:
                msgs.insert(0, {"role": "system", "content": system})
            body["messages"] = msgs
    if body.get("stream"):
        need = need_tokens(body.get("messages"), body.get("max_tokens"))

        async def gen():
            async with backend(need) as b:
                async with http().stream("POST", b + "/v1/chat/completions", json=body) as r:
                    if r.status_code != 200:
                        yield sse({"error": {"message": (await r.aread()).decode("utf-8", "replace")[:500], "code": r.status_code}})
                        return
                    if sources:
                        yield (": sources " + json.dumps(sources, ensure_ascii=False) + "\n\n").encode()
                    async for chunk in r.aiter_raw():
                        yield chunk
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    async def work():
        async with backend(need_tokens(body.get("messages"), body.get("max_tokens"))) as b:
            r = await http().post(b + "/v1/chat/completions", json=body)
        if r.status_code != 200:
            raise HTTPException(r.status_code, r.text[:500])
        j = r.json()
        if sources:
            j["sources"] = sources
        return j
    return keepalive_json(work)


@app.post("/ask", dependencies=[Depends(auth)])
async def ask(a: AskIn):
    if not a.question.strip():
        raise HTTPException(400, "empty question")
    if a.stream:
        async def gen():
            try:
                async for ev in ask_events(a):
                    yield sse(ev)
            except HTTPException as e:
                yield sse({"type": "error", "message": str(e.detail)})
            except Exception as e:
                yield sse({"type": "error", "message": f"{type(e).__name__}: {str(e)[:300]}"})
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    return keepalive_json(lambda: ask_collect(a))


class SearchIn(BaseModel):
    query: str
    limit: int = 8
    recent: Optional[str] = None
    engines: Optional[list] = None
    region: Optional[str] = None
    scrape: bool = False                # Firecrawl engine only: its results come with the page as Markdown
    tbs: Optional[str] = None
    country: Optional[str] = None
    include_domains: Optional[list] = None


@app.post("/search", dependencies=[Depends(auth)])
async def search(a: SearchIn):
    if not a.query.strip():
        raise HTTPException(400, "empty query")
    q = a.query + "".join(f" site:{d}" for d in (a.include_domains or [])[:1])
    rows = await srch.search(q, limit=max(1, min(a.limit, 30)), recent=a.recent or TBS.get(a.tbs or ""), engines=a.engines,
                             region=a.region, fc_scrape=a.scrape)
    return {"query": a.query, "results": [{**r, "markdown": r.get("markdown", "")} for r in rows], "engines": srch.engines_on(a.engines),
            "errors": dict(srch.STATS["last_errors"])}


class MediaIn(BaseModel):
    query: str
    limit: int = 12
    recent: Optional[str] = None


@app.post("/images", dependencies=[Depends(auth)])
async def image_search(a: MediaIn):
    return {"query": a.query, "results": await srch.images(a.query, max(1, min(a.limit, 50)))}


@app.post("/news", dependencies=[Depends(auth)])
async def news_search(a: MediaIn):
    return {"query": a.query, "results": await srch.news(a.query, max(1, min(a.limit, 50)), a.recent)}


class FetchIn(BaseModel):
    url: str
    methods: Optional[list] = None      # default: the whole ladder; e.g. ["browser"] or ["camoufox"] to force one
    images: bool = False                # also download the page's images: the answer carries a .zip (base64)
    max_images: int = 12
    html: bool = False                  # include the page's HTML (when a method produced it)


def _fetch_error(e):
    if isinstance(e, safety.UnsafeURL):
        return HTTPException(400, str(e))
    if isinstance(e, fx.FetchError):
        return HTTPException(502, e.message)
    return HTTPException(502, f"{type(e).__name__}: {str(e)[:300]}")


@app.post("/fetch", dependencies=[Depends(auth)])
async def fetch_page(a: FetchIn):
    async def work():
        try:
            p = await fx.fetch(a.url, methods=a.methods, keep_html=a.html)
        except Exception as e:
            raise _fetch_error(e)
        out = {k: v for k, v in p.items() if k != "_html"}
        if a.html:
            out["html"] = p.get("_html", "")
        if a.images and p.get("images"):
            folder = JOBS_DIR / ("fetch-" + secrets.token_hex(6))
            try:
                got = await imgs.download(p["images"], folder / "images", referer=p.get("final_url") or p["url"], limit=max(1, min(a.max_images, 40)))
                md = research.extract.rewrite_images(p["markdown"], {u: f"images/{n}" for u, n in got.items()})
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                    z.writestr("page.md", f"# {p.get('title') or p['url']}\n\n<{p.get('final_url') or p['url']}>\n\n{md}\n")
                    for n in got.values():
                        z.write(folder / "images" / n, f"images/{n}")
                out["bundle_zip_b64"] = base64.b64encode(buf.getvalue()).decode()
                out["images_saved"] = len(got)
            finally:
                shutil.rmtree(folder, ignore_errors=True)
        return out
    return keepalive_json(work)


class ScrapeIn(BaseModel):
    url: str


@app.post("/scrape", dependencies=[Depends(auth)])
async def scrape(a: ScrapeIn):
    async def work():
        try:
            p = await fx.fetch(a.url)
        except Exception as e:
            raise _fetch_error(e)
        return {"title": p.get("title") or a.url, "url": p.get("final_url") or a.url, "snippet": "", "markdown": p.get("markdown", ""),
                "method": p.get("method")}
    return keepalive_json(work)


# ----------------------------------------------------------------- research jobs
class ResearchIn(BaseModel):
    question: str = ""
    mode: str = "report"                # report | answer | collect | extract
    queries: Optional[list] = None
    urls: Optional[list] = None
    search: Optional[bool] = None       # False: read only the urls
    plan: Optional[bool] = None
    depth: Optional[int] = None         # search rounds (report mode): 1-4
    max_pages: Optional[int] = None
    plan_queries: Optional[int] = None
    recent: Optional[str] = None
    engines: Optional[list] = None
    region: Optional[str] = None
    methods: Optional[list] = None
    images: Optional[bool] = None
    max_images: Optional[int] = None
    images_per_page: Optional[int] = None
    instruction: Optional[str] = None   # extract mode
    schema_: Optional[dict] = Field(None, alias="schema")    # extract mode: a JSON schema
    report_max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    page_timeout: Optional[float] = None
    stream: bool = False

    model_config = {"populate_by_name": True}

    def spec(self):
        d = self.model_dump(exclude={"stream", "schema_"}, exclude_none=True)
        if self.schema_:
            d["schema"] = self.schema_
        return d



class JobState:
    def __init__(self, spec):
        self.id = secrets.token_hex(8)
        self.spec, self.status, self.events, self.result, self.error = spec, "queued", [], None, None
        self.created, self.started, self.finished = time.time(), None, None
        self.changed = asyncio.Event()
        self.folder, self.zip = JOBS_DIR / self.id, JOBS_DIR / f"{self.id}.zip"
        self.task = None

    async def emit(self, ev):
        self.events.append({**ev, "t": round(time.time() - self.created, 1)})
        STATE["last"] = time.time()                     # a running job is activity: the box must not stop for idleness
        self.changed.set()

    def summary(self):
        return {"id": self.id, "status": self.status, "question": self.spec.get("question", "")[:200], "mode": self.spec.get("mode"),
                "created": int(self.created), "seconds": round((self.finished or time.time()) - (self.started or self.created), 1),
                "events": len(self.events), "error": self.error,
                "result": {k: v for k, v in (self.result or {}).items() if k != "report"} if self.result else None,
                "bundle": f"/jobs/{self.id}/bundle" if self.status == "done" else None}


JOBS: dict = {}
_job_slots = None


def job_slots():
    global _job_slots
    if _job_slots is None:
        _job_slots = asyncio.Semaphore(MAX_JOBS)
    return _job_slots


def cleanup_jobs():
    old = [j for j in JOBS.values() if j.status in ("done", "failed") and time.time() - j.created > JOB_TTL_H * 3600]
    finished = sorted([j for j in JOBS.values() if j.status in ("done", "failed")], key=lambda j: j.created)
    old += finished[:-50] if len(finished) > 50 else []
    for j in old:
        JOBS.pop(j.id, None)
        shutil.rmtree(j.folder, ignore_errors=True)
        with contextlib.suppress(OSError):
            j.zip.unlink()


async def run_job(j: JobState):
    async with job_slots():
        j.status, j.started = "running", time.time()
        await j.emit({"type": "status", "stage": "started"})
        try:
            mode = j.spec.get("mode", "report")

            async def think(messages, max_tokens, temperature, schema=None):   # planning, gap checks, extraction: short reasoning
                return await llm_chat(messages, max_tokens=max_tokens, temperature=temperature,
                                      effort=EFFORT.get("extract" if mode == "extract" else "plan"),
                                      budget=BUDGET.get("extract" if mode == "extract" else "plan"), schema=schema)

            def write(messages, max_tokens, temperature):           # the report / answer
                task = "report" if mode == "report" else "answer"
                return llm_stream(messages, max_tokens, temperature, effort=EFFORT.get(task), budget=BUDGET.get(task))
            j.result = await research.run(j.spec, j.folder, think, write, j.emit)
            await asyncio.to_thread(research.zip_folder, j.folder, j.zip)
            j.status = "done"
            await j.emit({"type": "done", "job": j.id, "bundle": f"/jobs/{j.id}/bundle", "pages": j.result["pages"], "failed": j.result["failed"],
                          "images": j.result["images"], "seconds": j.result["seconds"], "timings": j.result["timings"]})
        except Exception as e:
            j.status, j.error = "failed", (getattr(e, "detail", None) or f"{type(e).__name__}: {str(e)[:400]}")
            await j.emit({"type": "error", "message": str(j.error)})
        finally:
            j.finished = time.time()
            j.changed.set()


def start_job(spec):
    if not (spec.get("question") or "").strip() and not spec.get("urls"):
        raise HTTPException(400, "a question or urls is needed")
    if spec.get("mode", "report") not in research.MODES:
        raise HTTPException(400, f"mode must be one of {list(research.MODES)}")
    cleanup_jobs()
    j = JobState(spec)
    JOBS[j.id] = j
    j.task = asyncio.create_task(run_job(j))
    return j


async def job_events(j: JobState, since=0):
    """server-sent events of a job from event number `since`, until it ends; comments keep the tunnel open"""
    i = since
    while True:
        while i < len(j.events):
            yield sse({**j.events[i], "i": i})
            i += 1
        if j.status in ("done", "failed") and i >= len(j.events):
            return
        j.changed.clear()
        if i < len(j.events):
            continue
        try:
            await asyncio.wait_for(j.changed.wait(), KEEPALIVE_S)
        except asyncio.TimeoutError:
            yield b": keepalive\n\n"


def sse_response(gen):
    return StreamingResponse(gen, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/research", dependencies=[Depends(auth)])
async def research_start(a: ResearchIn):
    j = start_job(a.spec())
    if a.stream:
        async def gen():
            yield sse({"type": "job", "job": j.id})
            async for chunk in job_events(j):
                yield chunk
        return sse_response(gen())
    return {"job": j.id, "status": j.status, "events": f"/jobs/{j.id}/events", "bundle": f"/jobs/{j.id}/bundle"}


class ExtractIn(BaseModel):
    urls: Optional[list] = None
    query: Optional[str] = None         # or search for the pages
    instruction: str = "Summarize the page: its main facts, numbers and dates."
    schema_: Optional[dict] = Field(None, alias="schema")
    max_pages: int = 5
    methods: Optional[list] = None
    stream: bool = False

    model_config = {"populate_by_name": True}


@app.post("/extract", dependencies=[Depends(auth)])
async def extract_route(a: ExtractIn):
    if not a.urls and not (a.query or "").strip():
        raise HTTPException(400, "urls or query is needed")
    spec = {"mode": "extract", "question": a.query or "", "urls": a.urls, "search": bool(a.query), "instruction": a.instruction,
            "max_pages": max(1, min(a.max_pages, 30)), "methods": a.methods, "images": False}
    if a.schema_:
        spec["schema"] = a.schema_
    j = start_job({k: v for k, v in spec.items() if v is not None})
    if a.stream:
        return sse_response(job_events(j))

    async def work():
        await asyncio.shield(j.task)
        if j.status != "done":
            raise HTTPException(502, str(j.error))
        return {"job": j.id, "results": j.result.get("results"), "bundle": f"/jobs/{j.id}/bundle"}
    return keepalive_json(work)


def get_job(job_id):
    j = JOBS.get(job_id)
    if not j:
        raise HTTPException(404, "no such job (finished jobs are kept JOB_TTL_H hours)")
    return j


@app.get("/jobs", dependencies=[Depends(auth)])
async def jobs_list():
    return {"jobs": [j.summary() for j in sorted(JOBS.values(), key=lambda x: -x.created)]}


@app.get("/jobs/{job_id}", dependencies=[Depends(auth)])
async def job_get(job_id: str, report: bool = False):
    j = get_job(job_id)
    out = j.summary()
    if report and j.result:
        out["report"] = j.result.get("report")
    return out


@app.get("/jobs/{job_id}/events", dependencies=[Depends(auth)])
async def job_stream(job_id: str, since: int = 0):
    return sse_response(job_events(get_job(job_id), max(0, since)))


@app.get("/jobs/{job_id}/bundle", dependencies=[Depends(auth)])
async def job_bundle(job_id: str):
    j = get_job(job_id)
    if j.status != "done" or not j.zip.is_file():
        raise HTTPException(409, f"the job is {j.status}" + (f": {j.error}" if j.error else ""))
    name = re.sub(r"[^\w-]+", "-", j.spec.get("question", "research"))[:50].strip("-") or "research"
    return FileResponse(j.zip, media_type="application/zip", filename=f"{name}-{j.id}.zip")


@app.delete("/jobs/{job_id}", dependencies=[Depends(auth)])
async def job_delete(job_id: str):
    j = get_job(job_id)
    if j.task and not j.task.done():
        j.task.cancel()
    JOBS.pop(job_id, None)
    shutil.rmtree(j.folder, ignore_errors=True)
    with contextlib.suppress(OSError):
        j.zip.unlink()
    return {"deleted": job_id}

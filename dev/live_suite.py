"""Live test suite: every kind of request against your RUNNING box (real model, real web), edge cases included.

  python dev/live_suite.py                  all groups except the long ones (about 15-25 minutes)
  python dev/live_suite.py --full           also a 30k-token prompt and a full report job (+15 minutes)
  python dev/live_suite.py --only chat fetch    some groups: basics chat vision ask search fetch safety extract research load long
  python dev/live_suite.py --url https://...    a box address (default: found like box_client.py finds it)

Writes tests-live/<time>/results.md + results.json (every case: PASS / FAIL / LIMIT, seconds, what came back).
LIMIT = a known outside limit, not a bug (a site that blocks every method from Kaggle's address, an engine refusing).
Standard library only. Exit code 1 when a case FAILs."""
import argparse
import base64
import concurrent.futures as cf
import io
import json
import re
import sys
import time
import types
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import box_client as bc  # noqa: E402

PASS, FAIL, LIMIT = "PASS", "FAIL", "LIMIT"


class Box:
    """raw calls: errors come back as (status, body) instead of ending the program as in box_client"""

    def __init__(self, url, token):
        self.base, self.token = url.rstrip("/"), token

    def call(self, path, body=None, method=None, token="default", timeout=1800):
        tok = self.token if token == "default" else token
        h = {"Content-Type": "application/json", "User-Agent": "box-live-suite"}
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                     method=method or ("GET" if body is None else "POST"), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        text = raw.decode("utf-8", "replace").strip()
        try:
            data = json.loads(text)
        except ValueError:
            return status, raw if path.endswith("/bundle") else text
        if status == 200 and isinstance(data, dict) and isinstance(data.get("error"), dict):    # an error after keep-alive blanks
            return int(data["error"].get("code") or 502), data["error"].get("message")
        return status, data

    def sse(self, path, body, timeout=1800):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        out = []
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data:"):
                    v = line[5:].strip()
                    out.append(v if v == "[DONE]" else json.loads(v))
        return out

    def chat(self, messages, **kw):
        body = {"model": "x", "messages": messages, "max_tokens": kw.pop("max_tokens", 1500), "temperature": kw.pop("temperature", 0.2), **kw}
        s, d = self.call("/v1/chat/completions", body)
        if s != 200:
            return s, str(d)[:300], None
        c = d["choices"][0]
        return s, (c["message"].get("content") or "").strip(), c


def has(text, *words):
    low = (text or "").lower()
    return all(w.lower() in low for w in words)


# ------------------------------------------------------------------ the cases: each returns (verdict, detail)
CASES = []


def case(group, name):
    def reg(fn):
        CASES.append((group, name, fn))
        return fn
    return reg


# basics -------------------------------------------------------------
@case("basics", "ping answers without a token")
def _(b):
    s, d = b.call("/ping", token=None)
    return (PASS if s == 200 else FAIL), f"HTTP {s}"


@case("basics", "health: model, context, backends ready")
def _(b):
    s, d = b.call("/health")
    ok = s == 200 and d.get("model") and d.get("ctx_per_slot", 0) >= 32768 and all(v.get("ready") for v in d["backends"].values())
    return (PASS if ok else FAIL), f"{d.get('model')} {d.get('quant')} ctx {d.get('ctx_per_slot')} slots {d.get('slots')} vision {d.get('vision')}"


@case("basics", "no token -> 401")
def _(b):
    s, _ = b.call("/health", token=None)
    return (PASS if s == 401 else FAIL), f"HTTP {s}"


@case("basics", "wrong token -> 401")
def _(b):
    s, _ = b.call("/health", token="not-the-token-0123456789")
    return (PASS if s == 401 else FAIL), f"HTTP {s}"


@case("basics", "/v1/models lists the model and its context")
def _(b):
    s, d = b.call("/v1/models")
    m = (d.get("data") or [{}])[0] if s == 200 else {}
    return (PASS if m.get("id") else FAIL), f"{m.get('id')} n_ctx {(m.get('meta') or {}).get('n_ctx')}"


@case("basics", "unknown job id -> 404")
def _(b):
    s, _ = b.call("/jobs/no-such-job")
    return (PASS if s == 404 else FAIL), f"HTTP {s}"


# chat ---------------------------------------------------------------
@case("chat", "arithmetic")
def _(b):
    s, t, _ = b.chat([{"role": "user", "content": "What is 17 * 23? Answer with the number only."}])
    return (PASS if "391" in t else FAIL), t[:80]


@case("chat", "fact")
def _(b):
    s, t, _ = b.chat([{"role": "user", "content": "What is the capital of Australia? One word."}])
    return (PASS if has(t, "canberra") else FAIL), t[:80]


@case("chat", "Bengali question, Bengali answer")
def _(b):
    s, t, _ = b.chat([{"role": "user", "content": "বাংলাদেশের রাজধানীর নাম কী? এক শব্দে বাংলায় উত্তর দিন।"}])
    return (PASS if "ঢাকা" in t else FAIL), t[:80]


@case("chat", "code generation")
def _(b):
    s, t, _ = b.chat([{"role": "user", "content": "Write a Python function is_prime(n) that returns True for primes. Code only."}])
    code = re.sub(r"(?s)^.*?```(?:python)?\n|```.*$", "", t) if "```" in t else t
    ns = {}
    try:
        exec(compile(code, "<model>", "exec"), ns)                       # the model's code, in this process: tiny and pure
        ok = [ns["is_prime"](n) for n in (2, 3, 4, 17, 21, 97)] == [True, True, False, True, False, True]
    except Exception as e:
        return FAIL, f"{type(e).__name__}: {e} | {t[:120]}"
    return (PASS if ok else FAIL), "is_prime correct on 2,3,4,17,21,97" if ok else t[:200]


@case("chat", "JSON only")
def _(b):
    s, t, _ = b.chat([{"role": "user", "content": 'Return only JSON, no prose: {"city": ..., "country": ..., "population_millions": ...} for Paris.'}])
    try:
        j = json.loads(re.sub(r"^```(?:json)?|```$", "", t.strip()).strip())
        ok = has(j.get("city", ""), "paris") and has(j.get("country", ""), "france")
    except ValueError:
        return FAIL, t[:150]
    return (PASS if ok else FAIL), json.dumps(j)[:120]


@case("chat", "multi-turn memory")
def _(b):
    s, t, _ = b.chat([{"role": "user", "content": "My name is Rafi and I live in Sylhet."},
                      {"role": "assistant", "content": "Nice to meet you, Rafi!"},
                      {"role": "user", "content": "Which city do I live in? One word."}])
    return (PASS if has(t, "sylhet") else FAIL), t[:80]


@case("chat", "system prompt is followed")
def _(b):
    s, t, _ = b.chat([{"role": "system", "content": "End every answer with the word BANANA in capitals."},
                      {"role": "user", "content": "Name one primary colour."}])
    return (PASS if "BANANA" in t else FAIL), t[-80:]


@case("chat", "reasoning_effort none and high both answer")
def _(b):
    out = []
    for eff in ("none", "high"):
        s, t, c = b.chat([{"role": "user", "content": "Is 221 a prime number? Answer yes or no, then one short reason."}],
                         reasoning_effort=eff, max_tokens=4000)
        think = len((c or {}).get("message", {}).get("reasoning_content") or "")
        out.append((eff, has(t, "no") and ("13" in t or "17" in t), think))
    ok = all(o[1] for o in out)
    return (PASS if ok else FAIL), "; ".join(f"{e}: right={r} thinking {n} chars" for e, r, n in out)


@case("chat", "max_tokens cut -> finish_reason length")
def _(b):
    s, t, c = b.chat([{"role": "user", "content": "Write a 500-word story about a lighthouse."}], max_tokens=40, reasoning_effort="none")
    fr = (c or {}).get("finish_reason")
    return (PASS if fr == "length" else FAIL), f"finish_reason {fr}"


@case("chat", "streaming sends deltas and [DONE]")
def _(b):
    ev = b.sse("/v1/chat/completions", {"model": "x", "stream": True, "max_tokens": 300, "reasoning_effort": "none",
                                         "messages": [{"role": "user", "content": "Count from 1 to 5, comma separated."}]})
    text = "".join((e["choices"][0].get("delta") or {}).get("content") or "" for e in ev if isinstance(e, dict) and e.get("choices"))
    ok = ev and ev[-1] == "[DONE]" and "3" in text
    return (PASS if ok else FAIL), f"{len(ev)} events: {text[:60]!r}"


@case("chat", "empty messages -> clean error")
def _(b):
    s, d = b.call("/v1/chat/completions", {"model": "x", "messages": []})
    return (PASS if 400 <= s < 500 else FAIL), f"HTTP {s}: {str(d)[:100]}"


@case("chat", "invalid JSON body -> 4xx")
def _(b):
    req = urllib.request.Request(b.base + "/v1/chat/completions", data=b"{not json", method="POST",
                                 headers={"Authorization": f"Bearer {b.token}", "Content-Type": "application/json"})
    try:
        s = urllib.request.urlopen(req, timeout=60).status
    except urllib.error.HTTPError as e:
        s = e.code
    return (PASS if 400 <= s < 500 else FAIL), f"HTTP {s}"


# vision -------------------------------------------------------------
@case("vision", "reads a book cover")
def _(b):
    cover = next(iter(sorted((ROOT / "amazon-books" / "covers").glob("01-*.jpg"))), None)
    if not cover:
        return LIMIT, "no cover image saved (run the Amazon example first)"
    data = base64.b64encode(cover.read_bytes()).decode()
    s, t, _ = b.chat([{"role": "user", "content": [
        {"type": "text", "text": "What is the title printed on this book cover? Short answer."},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}]}], max_tokens=2000)
    return (PASS if has(t, "dog man") else FAIL), t[:100]


@case("vision", "describes a generated picture")
def _(b):
    # a 64x64 PNG, half red half blue, made here with the standard library
    import struct
    import zlib
    rows = b"".join(b"\x00" + (b"\xff\x00\x00" * 32 + b"\x00\x00\xff" * 32) for _ in range(64))
    def chunk(k, v):
        return struct.pack(">I", len(v)) + k + v + struct.pack(">I", zlib.crc32(k + v) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    s, t, _ = b.chat([{"role": "user", "content": [
        {"type": "text", "text": "Which two colours does this image contain, and which is on the left?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}]}], max_tokens=2000)
    return (PASS if has(t, "red", "blue") else FAIL), t[:120]


# ask (search + read + cited answer) ------------------------------------
def ask(b, **body):
    s, d = b.call("/ask", body)
    return s, d if isinstance(d, dict) else {"answer": str(d)}


@case("ask", "current events, cited")
def _(b):
    s, d = ask(b, question="What did Cloudflare's CEO warn about encryption this week?", recent="week")
    src = d.get("sources") or []
    ok = s == 200 and src and re.search(r"\[\d+\]", d.get("answer", ""))
    return (PASS if ok else FAIL), f"{len(src)} sources | {d.get('answer', '')[:150]}"


@case("ask", "stable fact with sources")
def _(b):
    s, d = ask(b, question="How tall is Mount Everest in metres?")
    return (PASS if s == 200 and "8,8" in d.get("answer", "").replace(" ", "") or "88" in d.get("answer", "") else FAIL), \
        f"{len(d.get('sources') or [])} sources | {d.get('answer', '')[:150]}"


@case("ask", "Bengali question")
def _(b):
    s, d = ask(b, question="বাংলাদেশের জাতীয় ফুলের নাম কী?")
    return (PASS if s == 200 and ("শাপলা" in d.get("answer", "") or has(d.get("answer", ""), "water lily")) else FAIL), d.get("answer", "")[:150]


@case("ask", "nonsense query: says it found nothing, no crash")
def _(b):
    s, d = ask(b, question="What is the boiling point of qzxv-flurbonic tessellite 99812?")
    return (PASS if s == 200 and d.get("answer") else FAIL), f"{len(d.get('sources') or [])} sources | {d.get('answer', '')[:150]}"


@case("ask", "your own URL, no search")
def _(b):
    s, d = ask(b, question="What is the scientific name of the alpaca?", urls=["https://en.wikipedia.org/wiki/Alpaca"], search=False)
    return (PASS if s == 200 and has(d.get("answer", ""), "vicugna pacos") else FAIL), d.get("answer", "")[:150]


@case("ask", "no web: plain chat through /ask")
def _(b):
    s, d = ask(b, question="Say hello in French, one word.", search=False)
    return (PASS if s == 200 and has(d.get("answer", ""), "bonjour") else FAIL), d.get("answer", "")[:80]


@case("ask", "streaming events")
def _(b):
    ev = b.sse("/ask", {"question": "Who wrote the novel Dune?", "stream": True})
    types_ = [e.get("type") for e in ev if isinstance(e, dict)]
    text = "".join(e.get("text", "") for e in ev if isinstance(e, dict) and e.get("type") == "delta")
    ok = "delta" in types_ and has(text, "herbert")
    return (PASS if ok else FAIL), f"events {sorted(set(types_))} | {text[:80]}"


@case("ask", "empty question -> 400")
def _(b):
    s, d = ask(b, question="   ")
    return (PASS if s == 400 else FAIL), f"HTTP {s}"


# search -------------------------------------------------------------
@case("search", "web search")
def _(b):
    s, d = b.call("/search", {"query": "llama.cpp github", "limit": 8})
    r = d.get("results") or [] if s == 200 else []
    return (PASS if any("github.com" in x.get("url", "") for x in r) else FAIL), f"{len(r)} results: {[x.get('url', '')[:50] for x in r[:3]]}"


@case("search", "only the last day")
def _(b):
    s, d = b.call("/search", {"query": "technology news", "recent": "day", "limit": 8})
    r = d.get("results") or [] if s == 200 else []
    return (PASS if r else FAIL), f"{len(r)} results"


@case("search", "region de-de")
def _(b):
    s, d = b.call("/search", {"query": "Wetter Berlin morgen", "region": "de-de", "limit": 6})
    r = d.get("results") or [] if s == 200 else []
    return (PASS if r else FAIL), f"{len(r)} results: {[x.get('url', '')[:40] for x in r[:3]]}"


@case("search", "news")
def _(b):
    s, d = b.call("/news", {"query": "artificial intelligence", "limit": 8})
    r = d.get("results") or [] if s == 200 else []
    return (PASS if r else LIMIT), f"HTTP {s}, {len(r)} results"


@case("search", "images")
def _(b):
    s, d = b.call("/images", {"query": "alpaca", "limit": 8})
    r = d.get("results") or [] if s == 200 else []
    return (PASS if r else LIMIT), f"HTTP {s}, {len(r)} results"


@case("search", "nonsense query: empty list, no error")
def _(b):
    s, d = b.call("/search", {"query": "zzqxv flurbonic 99812 kwyjibo tessellite"})
    return (PASS if s == 200 else FAIL), f"HTTP {s}, {len((d or {}).get('results') or []) if isinstance(d, dict) else d}"


# fetch --------------------------------------------------------------
def fetch(b, url, **kw):
    t0 = time.time()
    s, d = b.call("/fetch", {"url": url, **kw}, timeout=900)
    return s, d if isinstance(d, dict) else {"error": str(d)}, round(time.time() - t0)


def fetch_case(url, want, hard=False, **kw):
    def run(b):
        s, d, sec = fetch(b, url, **kw)
        md = d.get("markdown", "")
        if s == 200 and has(md, *want):
            return PASS, f"{d.get('method')} {len(md)} chars, {sec} s"
        if hard:
            return LIMIT, f"HTTP {s} {str(d.get('detail') or d.get('error') or md[:80])[:160]}"
        return FAIL, f"HTTP {s} {d.get('method')} {str(d.get('detail') or d.get('error') or md[:120])[:200]}"
    return run


case("fetch", "plain page (Wikipedia)")(fetch_case("https://en.wikipedia.org/wiki/Alpaca", ["vicugna"]))
case("fetch", "PDF (arXiv)")(fetch_case("https://arxiv.org/pdf/1706.03762", ["attention"]))
case("fetch", "needs JavaScript")(fetch_case("https://quotes.toscrape.com/js/", ["einstein"]))
case("fetch", "JSON API answer")(fetch_case("https://api.github.com/repos/ggml-org/llama.cpp", ["llama.cpp"]))
case("fetch", "Cloudflare-protected test page")(fetch_case("https://www.nowsecure.nl/", ["nowsecure"], hard=True))
case("fetch", "Amazon product page")(fetch_case("https://www.amazon.com/dp/1546199357", ["dog man"], hard=True))
case("fetch", "DataDome (G2): blocked or archive")(fetch_case("https://www.g2.com/products/slack/reviews", ["slack"], hard=True))


@case("fetch", "http:// redirects to https")
def _(b):
    s, d, sec = fetch(b, "http://github.com/")
    return (PASS if s == 200 and str(d.get("final_url", d.get("url", ""))).startswith("https://") else FAIL), f"{d.get('final_url') or d.get('url')}"


@case("fetch", "with images: zip comes back")
def _(b):
    s, d, sec = fetch(b, "https://en.wikipedia.org/wiki/Alpaca", images=True, max_images=3)
    z = d.get("bundle_zip_b64") or ""
    try:
        n = len(zipfile.ZipFile(io.BytesIO(base64.b64decode(z))).namelist()) if z else 0
    except Exception:
        n = -1
    return (PASS if s == 200 and n > 0 else FAIL), f"zip with {n} files"


@case("fetch", "missing page (404)")
def _(b):
    s, d, sec = fetch(b, "https://en.wikipedia.org/wiki/Zz9_no_such_article_qx")
    return (PASS if s in (200, 404, 502) else FAIL), f"HTTP {s} {str(d.get('detail') or d.get('markdown', ''))[:120]}"


@case("fetch", "domain that does not exist -> clean error")
def _(b):
    s, d, sec = fetch(b, "https://no-such-domain-zz9q.invalid/")
    return (PASS if s in (400, 502) else FAIL), f"HTTP {s} {str(d.get('detail'))[:120]}"


@case("fetch", "not a URL -> 400")
def _(b):
    s, d, sec = fetch(b, "hello world")
    return (PASS if s == 400 else FAIL), f"HTTP {s} {str(d.get('detail'))[:100]}"


# safety: the box must never fetch its own machine or the cloud metadata service -----------------
for _url in ["http://127.0.0.1:8181/health", "http://localhost:8000/health", "http://169.254.169.254/computeMetadata/v1/",
             "http://metadata.google.internal/", "http://[::ffff:127.0.0.1]:8000/", "http://0.0.0.0:8000/", "file:///etc/passwd",
             "http://10.0.0.1/", "http://2130706433/"]:
    def _safe(b, u=_url):
        s, d, sec = fetch(b, u)
        return (PASS if s == 400 else FAIL), f"HTTP {s} {str(d.get('detail') or d.get('markdown', ''))[:100]}"
    case("safety", f"refuses {_url}")(_safe)


@case("safety", "ask with a private URL is refused or skipped")
def _(b):
    s, d = ask(b, question="What does this page say?", urls=["http://127.0.0.1:8181/props"], search=False)
    leaked = has(str(d), "n_ctx") or has(str(d), "chat_template")
    return (PASS if not leaked else FAIL), f"HTTP {s} {str(d.get('answer') or d)[:120]}"


# extract ------------------------------------------------------------
@case("extract", "schema: book titles and prices")
def _(b):
    schema = {"type": "object", "properties": {"books": {"type": "array", "items": {"type": "object", "properties": {
        "title": {"type": "string"}, "price": {"type": "string"}}}}}}
    s, d = b.call("/extract", {"urls": ["https://books.toscrape.com/"], "instruction": "Every book on the page with its price.",
                               "schema": schema}, timeout=1800)
    r = (d.get("results") or [{}])[0] if s == 200 else {}
    books = ((r.get("data") or r.get("json") or {}) or {}).get("books") or []
    return (PASS if len(books) >= 10 and all(x.get("price") for x in books[:5]) else FAIL), f"HTTP {s}, {len(books)} books: {json.dumps(books[:2])[:150]}"


@case("extract", "instruction only")
def _(b):
    s, d = b.call("/extract", {"urls": ["https://en.wikipedia.org/wiki/Alpaca"], "instruction": "The alpaca's scientific name and native continent."})
    return (PASS if s == 200 and has(json.dumps(d), "pacos") else FAIL), str(d)[:160]


@case("extract", "neither urls nor query -> 400")
def _(b):
    s, d = b.call("/extract", {"instruction": "x"})
    return (PASS if s == 400 else FAIL), f"HTTP {s}"


# research jobs ------------------------------------------------------
def run_job(b, spec, limit=3000):
    s, d = b.call("/research", spec)
    if s != 200:
        return None, f"HTTP {s} {d}"
    jid, t0 = d["job"], time.time()
    while time.time() - t0 < limit:
        s, j = b.call(f"/jobs/{jid}")
        if j.get("status") in ("done", "failed", "error", "cancelled"):
            return j, None
        time.sleep(5)
    return None, f"job {jid} still running after {limit} s"


def bundle_files(b, jid):
    s, raw = b.call(f"/jobs/{jid}/bundle")
    if s != 200 or not isinstance(raw, bytes):
        return []
    return zipfile.ZipFile(io.BytesIO(raw)).namelist()


@case("research", "collect mode (no model), your URLs only")
def _(b):
    j, err = run_job(b, {"mode": "collect", "urls": ["https://en.wikipedia.org/wiki/Alpaca", "https://quotes.toscrape.com/"],
                         "search": False, "max_images": 2})
    if err:
        return FAIL, err
    files = bundle_files(b, j["id"])
    ok = j["status"] == "done" and sum(f.startswith("sources/") and f.endswith(".md") for f in files) == 2
    return (PASS if ok else FAIL), f"{j['status']} {j['seconds']} s, files {len(files)}: {[f for f in files if f.endswith('.md')]}"


@case("research", "answer mode")
def _(b):
    j, err = run_job(b, {"mode": "answer", "question": "What is the latest stable Python version and when was it released?",
                         "max_pages": 4, "max_images": 0})
    if err:
        return FAIL, err
    files = bundle_files(b, j["id"])
    return (PASS if j["status"] == "done" and "report.md" in files else FAIL), f"{j['status']} {j['seconds']} s, {len(files)} files {j.get('error') or ''}"


@case("research", "a job can be cancelled and deleted")
def _(b):
    s, d = b.call("/research", {"mode": "report", "question": "History of the printing press", "depth": 1, "max_pages": 6})
    jid = d.get("job")
    time.sleep(8)
    s2, d2 = b.call(f"/jobs/{jid}", method="DELETE")
    s3, _ = b.call(f"/jobs/{jid}")
    return (PASS if s2 == 200 and s3 == 404 else FAIL), f"delete HTTP {s2}, then GET HTTP {s3}"


@case("research", "job list")
def _(b):
    s, d = b.call("/jobs")
    return (PASS if s == 200 and isinstance(d.get("jobs"), list) else FAIL), f"{len(d.get('jobs') or [])} jobs kept"


# load ---------------------------------------------------------------
@case("load", "8 chats at once (4 slots): all answer, health stays quick")
def _(b):
    qs = [f"What is {a} + {a * 3}? Number only." for a in range(11, 19)]
    with cf.ThreadPoolExecutor(9) as ex:
        futs = [ex.submit(b.chat, [{"role": "user", "content": q}], reasoning_effort="none", max_tokens=200) for q in qs]
        time.sleep(3)
        t0 = time.time()
        hs, _ = b.call("/health")
        health_s = time.time() - t0
        res = [f.result() for f in futs]
    right = sum(str(a * 4) in r[1] for a, r in zip(range(11, 19), res))
    return (PASS if right == 8 and hs == 200 and health_s < 10 else FAIL), f"{right}/8 right, /health in {health_s:.1f} s under load"


# long (only with --full) -----------------------------------------------
@case("long", "30k-token prompt: finds the hidden code")
def _(b):
    filler = [f"Line {i}: the {['river', 'stone', 'lamp', 'garden', 'violin'][i % 5]} was quiet." for i in range(3500)]
    filler.insert(2100, "Important: the locker code is 47219.")
    s, t, c = b.chat([{"role": "user", "content": "\n".join(filler) + "\n\nWhat is the locker code? Digits only."}],
                     reasoning_effort="low", max_tokens=1500)
    return (PASS if "47219" in t else FAIL), t[:60]


@case("long", "full report job, depth 2")
def _(b):
    j, err = run_job(b, {"mode": "report", "question": "Compare the Rust and Go programming languages for web backends in 2026.",
                         "depth": 2, "max_pages": 8, "max_images": 4}, limit=3600)
    if err:
        return FAIL, err
    files = bundle_files(b, j["id"])
    u = ((j.get("result") or {}).get("usage") or {})
    return (PASS if j["status"] == "done" and "report.md" in files and u.get("finish_reason") != "length" else FAIL), \
        f"{j['status']} {j['seconds']} s, {sum(f.startswith('sources/') for f in files)} sources, finish {u.get('finish_reason')}"


# ------------------------------------------------------------------ run
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url")
    ap.add_argument("--box", default="llm")
    ap.add_argument("--only", nargs="+")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "tests-live"))
    a = ap.parse_args()
    url = bc.Box(types.SimpleNamespace(url=a.url, box=a.box)).url()
    b = Box(url, bc.load_token())
    groups = set(a.only or [g for g, _, _ in CASES if g != "long" or a.full])
    todo = [c for c in CASES if c[0] in groups]
    out = Path(a.out) / time.strftime("%Y%m%d-%H%M")
    out.mkdir(parents=True, exist_ok=True)
    results = []
    print(f"{len(todo)} cases against {url}")
    for g, name, fn in todo:
        t0 = time.time()
        try:
            verdict, detail = fn(b)
        except Exception as e:
            verdict, detail = FAIL, f"{type(e).__name__}: {str(e)[:200]}"
        r = {"group": g, "case": name, "verdict": verdict, "seconds": round(time.time() - t0, 1), "detail": str(detail)}
        results.append(r)
        print(f"  {verdict:5} {g:8} {name[:58]:58} {r['seconds']:7.1f} s  {r['detail'][:90]}", flush=True)
        (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    count = {v: sum(r["verdict"] == v for r in results) for v in (PASS, FAIL, LIMIT)}
    md = [f"# Live test run {time.strftime('%Y-%m-%d %H:%M')}", "", f"Box: {url}", "",
          f"**{count[PASS]} passed · {count[FAIL]} failed · {count[LIMIT]} outside limits** ({len(results)} cases)", "",
          "| Group | Case | Result | Seconds | What came back |", "|---|---|---|---|---|"]
    md += [f"| {r['group']} | {r['case']} | {r['verdict']} | {r['seconds']} | {r['detail'][:220].replace('|', '/').replace(chr(10), ' ')} |"
           for r in results]
    (out / "results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\n{count[PASS]} passed, {count[FAIL]} failed, {count[LIMIT]} outside limits -> {out / 'results.md'}")
    sys.exit(1 if count[FAIL] else 0)


if __name__ == "__main__":
    main()

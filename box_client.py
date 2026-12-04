#!/usr/bin/env python3
"""box_client.py: use the Seekr box (LLM + web research on a Kaggle notebook) from your PC. Python 3.10+, standard library only.

Put this file and a file `.box_token` (the same BOX_TOKEN as the Kaggle secret) in one folder, then:

  research   python box_client.py research "how do solid-state batteries compare to Li-ion in 2026?"
             -> research/<name>/report.md + sources/*.md + images/ (searched, read and cited automatically)
             --mode report|answer|collect|extract  --depth 3  --pages 15  --recent month  --url URL  --query Q  --no-images
  batch      python box_client.py batch queries.txt          one research job per line (a line may be URLs only)
  jobs       python box_client.py jobs                       the box's jobs;  job ID  follows one and downloads its bundle
  ask        python box_client.py ask "what changed in the latest llama.cpp release?"     quick answer with [n] sources
  chat       python box_client.py chat "explain MoE routing in two sentences"             the model alone, no web
  repl       python box_client.py repl                       a conversation: /web on|off, /think on|off, /new, /quit
  fetch      python box_client.py fetch https://example.com/page --images --out pages/     one page as Markdown (anti-bot ladder)
  extract    python box_client.py extract https://a.com/1 https://b.com/2 --instruction "price and rating" --schema s.json
  search     python box_client.py search "firecrawl pricing"     (also: images "...", news "..." --recent day)
  proxy      python box_client.py proxy                      OpenAI-compatible endpoint on http://127.0.0.1:8787/v1
  --health   model, fetch methods, search engines, jobs, idle time
The box's address changes every run; it is found through the signed announcement the notebook posts (ntfy.sh), or pass --url."""
import argparse
import hashlib
import hmac
import http.client
import http.server
import io
import json
import os
import re
import socketserver
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

__version__ = "3.0.1"                  # the release (CHANGELOG.md); the box reports its own in --health
BOX_NAME = "llm"
HERE = os.path.dirname(os.path.abspath(__file__))
DIM, BOLD, RESET = ("\033[2m", "\033[1m", "\033[0m") if sys.stderr.isatty() else ("", "", "")
RECENT = ["day", "week", "month", "year"]


def die(msg):
    print(msg, file=sys.stderr); sys.exit(1)


def note(msg):
    print(f"{DIM}{msg}{RESET}", file=sys.stderr, flush=True)


def load_token():
    t = os.environ.get("BOX_TOKEN", "").strip()
    for p in (os.path.join(os.getcwd(), ".box_token"), os.path.join(HERE, ".box_token")):
        if not t and os.path.isfile(p):
            t = open(p, encoding="utf-8").read().strip()
    if len(t) < 16:
        die("No token: put the BOX_TOKEN of the Kaggle secret into a file named .box_token (next to this script) or set BOX_TOKEN.")
    return t


def ping(url, timeout=8):
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/ping", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def discover(token, box):
    """the newest address the box announced (checked against the token's signature), that still answers"""
    topic = "mbox-" + hashlib.sha256(("announce:" + token).encode()).hexdigest()[:40]
    try:
        with urllib.request.urlopen(f"https://ntfy.sh/{topic}/json?poll=1&since=24h", timeout=20) as r:
            lines = r.read().decode("utf-8", "replace").splitlines()
    except Exception:
        return None
    found = []
    for line in lines:
        try:
            m = json.loads(json.loads(line).get("message", ""))
            sig = hmac.new(token.encode(), f"{m['box']}|{m['url']}|{m['t']}".encode(), "sha256").hexdigest()
            if m["box"] == box and hmac.compare_digest(sig, m["sig"]) and m["deadline"] > time.time():
                found.append((m["t"], m["url"]))
        except Exception:
            continue
    for _, url in sorted(found, reverse=True):
        if ping(url):
            return url
    return None


class Box:
    def __init__(self, args):
        self.token, self.args, self._url = load_token(), args, None

    def url(self, refresh=False):
        if self._url and not refresh:
            return self._url
        cache = os.path.join(HERE, ".box_url")
        cands = [self.args.url or os.environ.get("BOX_URL")]
        if not refresh and os.path.isfile(cache):
            cands.append(open(cache, encoding="utf-8").read().strip())
        for c in cands:
            if c and ping(c):
                self._url = c.rstrip("/"); return self._url
        if self.args.url:
            die(f"{self.args.url} does not answer (is the notebook running?)")
        u = discover(self.token, self.args.box)
        if not u:
            die("Could not find the box: start the Kaggle notebook and wait for BOX READY, or pass --url.")
        try:
            open(cache, "w", encoding="utf-8").write(u)
        except OSError:
            pass
        self._url = u
        return u

    def request(self, path, body=None, method=None, timeout=1800):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url() + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json", "User-Agent": "box-client"})
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(msg).get("detail", msg)
            except ValueError:
                pass
            die(f"box answered {e.code}: {msg}")
        except urllib.error.URLError:
            self.url(refresh=True)                       # the tunnel changed address: once more with the new one
            req.full_url = self.url() + path
            return urllib.request.urlopen(req, timeout=timeout)

    def json(self, path, body=None, method=None):
        raw = self.request(path, body, method).read().decode("utf-8", "replace").strip()
        j = json.loads(raw)
        if isinstance(j, dict) and isinstance(j.get("error"), dict):
            die("box error: " + str(j["error"].get("message")))
        return j

    def events(self, path, body=None):
        with self.request(path, body) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data:"):
                    try:
                        yield json.loads(line[5:].strip())
                    except ValueError:
                        pass


# ----------------------------------------------------------------- quick answers
def ask(box, question, history=None, web=True, show_thinking=False, **opts):
    """streams one answer to the terminal -> (answer text, sources)"""
    body = {"question": question, "history": history or [], "search": web, "stream": True, **{k: v for k, v in opts.items() if v is not None}}
    answer, sources, thinking, in_reasoning = [], [], False, False
    for ev in box.events("/ask", body):
        t = ev.get("type")
        if t == "status":
            note(f"… {ev['stage']}")
        elif t == "queries":
            note("🔎 " + "  |  ".join(ev["queries"]))
        elif t == "fetched":
            note(f"   📄 {ev['title'][:70]}  ({ev['method']})")
        elif t == "failed":
            note(f"   ✗ {ev['url'][:70]}: {ev['reason'][:90]}")
        elif t == "sources":
            sources = ev["sources"]
        elif t == "warning":
            print(f"⚠ {ev['message']}", file=sys.stderr, flush=True)
        elif t == "reasoning":
            if show_thinking:
                in_reasoning = True
                print(f"{DIM}{ev['text']}{RESET}", end="", file=sys.stderr, flush=True)
            elif not thinking:
                thinking = True; note("… thinking")
        elif t == "delta":
            if in_reasoning:
                print(file=sys.stderr); in_reasoning = False
            thinking = False
            answer.append(ev["text"]); print(ev["text"], end="", flush=True)
        elif t == "done":
            tps = ev.get("tokens_per_s")
            note(f"\n[{', '.join(f'{k} {v}' for k, v in ev.get('timings', {}).items())}" + (f", {tps} tok/s" if tps else "") + "]")
        elif t == "error":
            die("\nbox error: " + ev["message"])
    print()
    if sources:
        print("\nSources:")
        for s in sources:
            print(f"  [{s['n']}] {s['title']}\n      {s['url']}" + (f"  ({s['method']})" if s.get("method") else ""))
    return "".join(answer).strip(), sources


def repl(box, args):
    history, web, think = [], not args.no_web, args.thinking
    print("Commands: /web on|off   /think on|off   /new   /quit      (web is %s)" % ("on" if web else "off"))
    while True:
        try:
            q = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print(); return
        if not q:
            continue
        if q in ("/quit", "/exit", "/q"):
            return
        if q == "/new":
            history = []; print("(new conversation)"); continue
        if q.startswith("/web"):
            web = q.endswith("on") or (not q.endswith("off") and not web); print("web search:", "on" if web else "off"); continue
        if q.startswith("/think"):
            think = q.endswith("on") or (not q.endswith("off") and not think); print("show thinking:", "on" if think else "off"); continue
        a, _ = ask(box, q, history, web, think, limit=args.limit)
        history += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]


# ----------------------------------------------------------------- research jobs
def safe_extract(data, folder):
    """unzip into folder; names that would land outside it are refused"""
    folder = Path(folder).resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            target = (folder / info.filename).resolve()
            if folder != target and folder not in target.parents:
                die(f"refusing a bundle entry outside the folder: {info.filename}")
        folder.mkdir(parents=True, exist_ok=True)
        z.extractall(folder)
    return folder


def slugify(text, n=50):
    return re.sub(r"[^\w-]+", "-", text.lower()).strip("-")[:n].strip("-") or "research"


def download_bundle(box, job_id, out_dir, name):
    data = box.request(f"/jobs/{job_id}/bundle").read()
    folder = safe_extract(data, Path(out_dir) / f"{slugify(name)}-{job_id[:6]}")
    return folder


def follow(box, job_id, show_report=True, show_thinking=False, since=0, first=None):
    """prints a job's progress until it ends (reconnecting when the stream drops) -> the last event"""
    last, i, printed_delta, tries = None, since, False, 0
    stream = first
    while True:
        try:
            for ev in stream if stream is not None else box.events(f"/jobs/{job_id}/events?since={i}"):
                if "i" in ev:
                    i = ev["i"] + 1
                t, last = ev.get("type"), ev
                if t == "status":
                    note(f"… {ev['stage']}")
                elif t == "queries":
                    note("🔎 " + "  |  ".join(ev["queries"]))
                elif t == "results":
                    note(f"   {ev['count']} results for {ev['query']!r} ({', '.join(e.split(':')[-1] for e in ev.get('engines', []))})")
                elif t == "fetched":
                    note(f"   📄 {ev['title'][:70]}  ({ev['method']}, {ev['chars']} chars, {ev['images']} images)")
                elif t == "failed":
                    note(f"   ✗ {ev['url'][:70]}: {ev['reason'][:100]}")
                elif t == "warning":
                    print(f"⚠ {ev['message']}", file=sys.stderr, flush=True)
                elif t == "reasoning" and show_thinking:
                    print(f"{DIM}{ev['text']}{RESET}", end="", file=sys.stderr, flush=True)
                elif t == "delta" and show_report:
                    printed_delta = True
                    print(ev["text"], end="", flush=True)
                elif t in ("done", "error"):
                    if printed_delta:
                        print()
                    return last
            stream = None
            if last and last.get("type") in ("done", "error"):
                return last
            raise ConnectionError("stream ended early")
        except (ConnectionError, OSError, urllib.error.URLError, http.client.HTTPException) as e:
            stream, tries = None, tries + 1
            if tries > 20:
                die(f"lost the job's stream ({e}); later: python box_client.py job {job_id}")
            note(f"(stream interrupted: {type(e).__name__}; reconnecting)")
            time.sleep(min(30, 2 * tries))
            box.url(refresh=True)


def research_body(args, question):
    body = {"question": question, "mode": args.mode, "depth": args.depth, "max_pages": args.pages, "recent": args.recent,
            "images": False if args.no_images else None, "max_images": args.max_images, "urls": args.url_read or None,
            "queries": args.query or None, "engines": args.engines, "methods": args.methods, "instruction": args.instruction,
            "region": args.region}
    if getattr(args, "schema", None):
        body["schema"] = json.loads(Path(args.schema).read_text(encoding="utf-8"))
    if args.no_search:
        body["search"] = False
    return {k: v for k, v in body.items() if v is not None}


def cmd_research(box, args):
    question = " ".join(args.question)
    body = research_body(args, question)
    if args.detach:
        r = box.json("/research", body)
        print(f"job {r['job']} queued; follow it with:  python box_client.py job {r['job']}"); return
    evs = box.events("/research", {**body, "stream": True})
    first = next(evs)
    job_id = first.get("job")
    if not job_id:
        die(f"unexpected answer: {first}")
    note(f"job {job_id}  (Ctrl-C leaves it running on the box: python box_client.py job {job_id})")
    try:
        last = follow(box, job_id, show_report=not args.quiet, show_thinking=args.thinking, first=evs)
    except KeyboardInterrupt:
        print(f"\nleft running; later: python box_client.py job {job_id}", file=sys.stderr); return
    finish(box, job_id, last, args.out, question)


def finish(box, job_id, last, out, name):
    if not last or last.get("type") != "done":
        die("job failed: " + str((last or {}).get("message", "no result")))
    folder = download_bundle(box, job_id, out, name)
    note(f"{last.get('pages')} pages read, {last.get('failed')} failed, {last.get('images')} images, {last.get('seconds')} s")
    print(f"\n{BOLD}saved:{RESET} {folder / 'report.md'}\n       {folder / 'sources'}  {folder / 'images'}")
    return folder


def cmd_job(box, args):
    j = box.json(f"/jobs/{args.id}")
    if j["status"] in ("queued", "running"):
        last = follow(box, args.id, show_report=not args.quiet)
    else:
        last = {"type": "done", **(j.get("result") or {})} if j["status"] == "done" else {"type": "error", "message": j.get("error")}
    finish(box, args.id, last, args.out, j.get("question") or args.id)


def cmd_jobs(box, args):
    for j in box.json("/jobs")["jobs"]:
        r = j.get("result") or {}
        print(f"{j['id']}  {j['status']:8} {j['mode'] or '':8} {j['seconds']:7.0f}s  pages {r.get('pages', '-'):>3}  {j['question'][:70]}")


def cmd_batch(box, args):
    lines = [l.strip() for l in Path(args.file).read_text(encoding="utf-8").splitlines()]
    tasks = [l for l in lines if l and not l.startswith("#")]
    if not tasks:
        die("no tasks in the file (one question per line; lines starting with # are skipped)")
    jobs = []
    for t in tasks:
        urls = [w for w in t.split() if w.startswith(("http://", "https://"))]
        body = research_body(args, " ".join(w for w in t.split() if w not in urls))     # words + URLs: search and read both
        if urls:
            body["urls"] = urls
        r = box.json("/research", body)
        jobs.append((r["job"], t))
        note(f"queued {r['job']}: {t[:80]}")
    out, index, pending = Path(args.out), [], dict(jobs)
    while pending:
        time.sleep(10)
        for job_id, task in list(pending.items()):
            j = box.json(f"/jobs/{job_id}")
            if j["status"] in ("done", "failed"):
                pending.pop(job_id)
                if j["status"] == "done":
                    folder = download_bundle(box, job_id, out, task)
                    index.append(f"- [{task[:120]}]({folder.name}/report.md) — {j['result'].get('pages')} pages")
                    print(f"done   {job_id}: {folder / 'report.md'}")
                else:
                    index.append(f"- {task[:120]} — FAILED: {j.get('error')}")
                    print(f"failed {job_id}: {j.get('error')}", file=sys.stderr)
        if pending:
            note(f"{len(pending)} of {len(jobs)} still running")
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.md").write_text("# Research batch\n\n" + "\n".join(index) + "\n", encoding="utf-8")
    print(f"\nindex: {out / 'index.md'}")


# ----------------------------------------------------------------- pages, search, extraction
def cmd_fetch(box, args):
    for u in args.page:
        d = box.json("/fetch", {"url": u, "images": args.images or bool(args.out), "methods": args.methods, "html": args.html})
        tried = " > ".join(a["method"] + ("" if a["ok"] else " ✗") for a in d.get("attempts", []))
        note(f"{u}: {d.get('method')} [{tried}] {len(d.get('markdown', ''))} chars, {len(d.get('images', []))} images")
        if args.out:
            folder = Path(args.out) / slugify(d.get("title") or u)
            if d.get("bundle_zip_b64"):
                import base64
                safe_extract(base64.b64decode(d["bundle_zip_b64"]), folder)
            else:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "page.md").write_text(f"# {d.get('title')}\n\n<{d.get('final_url') or u}>\n\n{d.get('markdown', '')}\n", encoding="utf-8")
            if args.html and d.get("html"):
                (folder / "page.html").write_text(d["html"], encoding="utf-8")
            print(f"saved: {folder / 'page.md'}")
        else:
            print(f"# {d.get('title')}\n{d.get('final_url') or u}\n\n{d.get('markdown', '')}\n")


def cmd_extract(box, args):
    body = {"urls": args.page or None, "query": args.query, "instruction": args.instruction, "max_pages": args.pages, "methods": args.methods}
    if args.schema:
        body["schema"] = json.loads(Path(args.schema).read_text(encoding="utf-8"))
    r = box.json("/extract", {k: v for k, v in body.items() if v is not None})
    print(json.dumps(r["results"], indent=2, ensure_ascii=False))
    if args.out:
        Path(args.out).write_text(json.dumps(r["results"], indent=2, ensure_ascii=False), encoding="utf-8")
        note(f"saved: {args.out}")


def cmd_search(box, args, kind):
    body = {"query": " ".join(args.query), "limit": args.limit, "recent": args.recent}
    if kind == "search":
        body["engines"] = args.engines
    r = box.json("/" + kind, {k: v for k, v in body.items() if v is not None})
    if args.json:
        print(json.dumps(r, indent=2, ensure_ascii=False)); return
    for i, x in enumerate(r["results"], 1):
        if kind == "images":
            print(f"[{i}] {x['title'][:80]}\n    {x['image']}\n    from {x['url']}  ({x.get('width')}x{x.get('height')})\n")
        else:
            extra = f"  [{', '.join(e.split(':')[-1] for e in x.get('engines', []))}]" if x.get("engines") else f"  {x.get('date', '')} {x.get('source', '')}"
            print(f"[{i}] {x['title']}{extra}\n    {x['url']}\n    {(x.get('snippet') or '').strip()[:200]}\n")
    if kind == "search" and not r["results"] and r.get("errors"):
        note("engine errors: " + json.dumps(r["errors"])[:500])


# ----------------------------------------------------------------- OpenAI-compatible proxy
class Proxy(http.server.BaseHTTPRequestHandler):
    """a local OpenAI-compatible endpoint: tools talk to http://127.0.0.1:8787/v1 without a token, and it finds the box"""
    protocol_version = "HTTP/1.0"
    box, force_web = None, False

    def log_message(self, *a):
        pass

    def _forward(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else None
        if body and self.force_web and self.path.endswith("/chat/completions"):
            try:
                j = json.loads(body); j.setdefault("web_search", True); body = json.dumps(j).encode()
            except ValueError:
                pass
        for attempt in (0, 1):
            req = urllib.request.Request(self.box.url() + self.path, data=body, method=self.command,
                                         headers={"Authorization": f"Bearer {self.box.token}", "Content-Type": "application/json"})
            try:
                r = urllib.request.urlopen(req, timeout=1800)
                code = r.status
            except urllib.error.HTTPError as e:
                r, code = e, e.code
            except urllib.error.URLError:
                if attempt == 0:
                    self.box.url(refresh=True); continue
                self.send_error(502, "box unreachable"); return
            self.send_response(code)
            self.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            while True:
                chunk = r.read1(8192) if hasattr(r, "read1") else r.read(8192)
                if not chunk:
                    break
                self.wfile.write(chunk); self.wfile.flush()
            return

    do_GET = do_POST = do_DELETE = _forward


def add_research_opts(s, batch=False):
    s.add_argument("--mode", choices=["report", "answer", "collect", "extract"], default="report",
                   help="report: multi-round cited report (default); answer: one round, short; collect: no model, pages only; extract: JSON per page")
    s.add_argument("--depth", type=int, help="search rounds for report mode (1-4, default 2)")
    s.add_argument("--pages", type=int, help="pages to read at most (default 10)")
    s.add_argument("--recent", choices=RECENT, help="only recent results")
    s.add_argument("--no-images", action="store_true", help="do not download pictures")
    s.add_argument("--max-images", type=int)
    s.add_argument("--url", dest="url_read", action="append", metavar="URL", help="a page to read (repeatable)")
    s.add_argument("--query", action="append", help="your own search query instead of the planned ones (repeatable)")
    s.add_argument("--no-search", action="store_true", help="read only the --url pages")
    s.add_argument("--engines", nargs="+", help="e.g. ddgs:bing ddgs:google searxng firecrawl")
    s.add_argument("--methods", nargs="+", help="fetch methods, e.g. http browser camoufox firecrawl reader archive")
    s.add_argument("--region", help="search region, e.g. us-en, de-de")
    s.add_argument("--instruction", help="extract mode: what to pull from each page")
    s.add_argument("--schema", help="extract mode: a JSON schema file")
    s.add_argument("--out", default="research", help="folder for the bundles (default ./research)")
    if not batch:
        s.add_argument("--thinking", action="store_true", help="show the model's reasoning")
        s.add_argument("--quiet", action="store_true", help="do not print the report while it is written")
        s.add_argument("--detach", action="store_true", help="queue the job and return at once")


def main():
    p = argparse.ArgumentParser(description="Seekr: LLM + web research box client", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    p.add_argument("--url"); p.add_argument("--box", default=BOX_NAME); p.add_argument("--health", action="store_true")
    p.add_argument("--version", action="version", version=f"Seekr client {__version__}")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("research", help="search, read and write a cited report bundle"); s.add_argument("question", nargs="*"); add_research_opts(s)
    s = sub.add_parser("batch", help="one research job per line of a file"); s.add_argument("file"); add_research_opts(s, batch=True)
    s = sub.add_parser("job", help="follow a job and download its bundle"); s.add_argument("id"); s.add_argument("--out", default="research"); s.add_argument("--quiet", action="store_true")
    sub.add_parser("jobs", help="list the box's jobs")
    for name in ("ask", "chat"):
        s = sub.add_parser(name); s.add_argument("question", nargs="+")
        s.add_argument("--thinking", action="store_true", help="show the model's reasoning"); s.add_argument("--limit", type=int, help="results per query")
        s.add_argument("--recent", choices=RECENT, help="only recent pages")
        s.add_argument("--url-read", action="append", metavar="URL", help="a page to read (repeatable)")
        s.add_argument("--engines", nargs="+"); s.add_argument("--methods", nargs="+")
    r = sub.add_parser("repl"); r.add_argument("--no-web", action="store_true"); r.add_argument("--thinking", action="store_true"); r.add_argument("--limit", type=int)
    for name in ("fetch", "scrape"):
        s = sub.add_parser(name, help="pages as Markdown through the anti-bot ladder"); s.add_argument("page", nargs="+")
        s.add_argument("--images", action="store_true"); s.add_argument("--out", help="save page.md + images/ under this folder")
        s.add_argument("--methods", nargs="+"); s.add_argument("--html", action="store_true", help="also save the HTML")
    s = sub.add_parser("extract", help="JSON from pages by instruction / schema"); s.add_argument("page", nargs="*")
    s.add_argument("--query", help="search for the pages instead"); s.add_argument("--instruction", default="Summarize the page: its main facts, numbers and dates.")
    s.add_argument("--schema"); s.add_argument("--pages", type=int, default=5); s.add_argument("--methods", nargs="+"); s.add_argument("--out")
    for name in ("search", "images", "news"):
        s = sub.add_parser(name); s.add_argument("query", nargs="+"); s.add_argument("--limit", type=int, default=8)
        s.add_argument("--recent", choices=RECENT); s.add_argument("--engines", nargs="+"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("proxy"); s.add_argument("--port", type=int, default=8787); s.add_argument("--web", action="store_true", help="web search on every chat request")
    args = p.parse_args()
    if not args.cmd and not args.health:
        p.print_help(); return
    box = Box(args)
    if args.health:
        print(json.dumps(box.json("/health"), indent=2)); return
    if args.cmd == "research":
        if not args.question and not args.url_read:
            die("give a question, or --url pages")
        cmd_research(box, args)
    elif args.cmd == "batch":
        cmd_batch(box, args)
    elif args.cmd == "job":
        cmd_job(box, args)
    elif args.cmd == "jobs":
        cmd_jobs(box, args)
    elif args.cmd in ("ask", "chat"):
        ask(box, " ".join(args.question), web=args.cmd == "ask", show_thinking=args.thinking, limit=args.limit, recent=args.recent,
            urls=args.url_read, engines=args.engines, methods=args.methods)
    elif args.cmd == "repl":
        repl(box, args)
    elif args.cmd in ("fetch", "scrape"):
        cmd_fetch(box, args)
    elif args.cmd == "extract":
        if not args.page and not args.query:
            die("give page URLs or --query")
        cmd_extract(box, args)
    elif args.cmd in ("search", "images", "news"):
        cmd_search(box, args, args.cmd)
    elif args.cmd == "proxy":
        Proxy.box, Proxy.force_web = box, args.web
        box.url()

        class S(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
        print(f"OpenAI-compatible endpoint: http://127.0.0.1:{args.port}/v1   (api key: anything; add \"web_search\": true to a request for the web)" + ("  [web on]" if args.web else ""))
        try:
            S(("127.0.0.1", args.port), Proxy).serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

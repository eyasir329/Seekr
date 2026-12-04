"""The research pipeline of THIS folder, end to end, with the running box's model, search, news and fetch (Kaggle's network).

The box runs the code of the notebook you imported; a change to dev/box/research.py (planning, filters, citation check)
can be tried here before you import the new notebook:

    python dev/e2e_box.py "What are the most important AI chip news from the last 24 hours?" [--mode report] [--pages 10]

Only the pipeline runs on your PC; every model call, search and page read goes to the box (BOX_URL / .box_url, .box_token
as for box_client.py). Images are not downloaded. The bundle goes to --out; a summary is printed at the end: the intent
the planner chose, the pages left out and why, the sites and dates read, the citation check and every model call.
Needs the box's Python packages (pip install -r requirements-dev.txt)."""
import argparse
import asyncio
import json
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "dev"), str(ROOT / "dev" / "box")]
import box_client as bc            # noqa: E402
import fetch                       # noqa: E402
import images                      # noqa: E402
import live_suite                  # noqa: E402
import research                    # noqa: E402
import search                      # noqa: E402

# the notebook's defaults for Inkling (02_config.py): sampling (the server's cuts, the report temperature), reasoning effort
# and thinking budget per task
CUTS, TEMPERATURE = {"top_k": 0, "top_p": 1.0, "min_p": 0.0}, 1.0
THINK = {"effort": "low", "budget": 1500}                    # planning, gap checks, extraction
WRITE = {"report": ("low", 4000), "answer": ("medium", 3000)}
BUDGET_MSG = "\n\nThat is enough thinking: write the final answer now.\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("question")
    ap.add_argument("--mode", default="report", choices=research.MODES)
    ap.add_argument("--pages", type=int, default=10)
    ap.add_argument("--depth", type=int, default=2)
    ap.add_argument("--recent", choices=["day", "week", "month", "year"])
    ap.add_argument("--out", default=None, help="bundle folder (default: a new temporary folder)")
    a = ap.parse_args()
    box = live_suite.Box(bc.Box(types.SimpleNamespace(url=None, box="llm")).url(), bc.load_token())
    calls = []

    async def call(path, body, timeout):
        return await asyncio.to_thread(box.call, path, body, None, "default", timeout)

    async def box_search(q, limit=8, recent=None, engines=None, region=None, fc_scrape=True):
        s, d = await call("/search", {"query": q, "limit": limit, "recent": recent, "engines": engines, "region": region}, 120)
        calls.append(f"search  {q!r} recent={recent}: " + (f"{len(d['results'])} results" if s == 200 else f"HTTP {s}"))
        return d["results"] if s == 200 else []

    async def box_news(q, limit=10, recent=None):
        s, d = await call("/news", {"query": q, "limit": limit, "recent": recent}, 120)
        calls.append(f"news    {q!r} recent={recent}: " + (f"{len(d['results'])} results" if s == 200 else f"HTTP {s}"))
        return d["results"] if s == 200 else []

    async def box_fetch(url, methods=None, keep_html=False):
        s, d = await call("/fetch", {"url": url, "methods": methods}, 300)
        if s != 200:
            raise fetch.FetchError(str(d.get("detail") if isinstance(d, dict) else d)[:300], s)
        return d

    async def chat(messages, max_tokens, temperature, effort, budget, schema=None):
        body = {"model": "box", "messages": messages, "max_tokens": max_tokens, "temperature": temperature, **CUTS,
                "reasoning_effort": effort, "reasoning_budget_tokens": budget, "reasoning_budget_message": BUDGET_MSG}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema, "strict": True}}
        t0 = time.time()
        s, d = await call("/v1/chat/completions", body, 3 * 3600)
        if s != 200:
            raise RuntimeError(f"the box answered {s}: {str(d)[:200]}")
        calls.append(f"model   {'schema' if schema else 'text  '} {time.time() - t0:4.0f} s, {(d.get('usage') or {}).get('completion_tokens')} tokens")
        return d

    async def llm(messages, max_tokens, temperature, schema=None):
        m = (await chat(messages, max_tokens, temperature, THINK["effort"], THINK["budget"], schema))["choices"][0]["message"]
        return m.get("content") or "", m.get("reasoning_content") or ""

    async def llm_stream(messages, max_tokens, temperature):          # one call, handed on in the stream's shape
        effort, budget = WRITE["report" if a.mode == "report" else "answer"]
        d = await chat(messages, max_tokens, TEMPERATURE, effort, budget)
        m = d["choices"][0]
        yield "reasoning", m["message"].get("reasoning_content") or ""
        yield "content", m["message"].get("content") or ""
        yield "usage", {**(d.get("usage") or {}), "finish_reason": m.get("finish_reason")}

    async def no_images(imgs, folder, referer=None, limit=8, seen=None):
        return {}

    search.search, search.news, fetch.fetch, images.download = box_search, box_news, box_fetch, no_images

    async def emit(ev):
        if ev["type"] in ("status", "queries", "skipped", "failed", "warning"):
            print(time.strftime("%H:%M:%S"), ev["type"], json.dumps({k: v for k, v in ev.items() if k != "type"}, ensure_ascii=False)[:220],
                  flush=True)

    out = Path(a.out or tempfile.mkdtemp(prefix="e2e-box-"))
    spec = {"question": a.question, "mode": a.mode, "max_pages": a.pages, "depth": a.depth, "images": False, "recent": a.recent}
    t0 = time.time()
    res = asyncio.run(research.run(spec, out, llm, llm_stream, emit))
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    print(f"\n{time.time() - t0:.0f} s · {res['pages']} pages · {res['failed']} failed · bundle: {out}")
    print("intent :", meta["intent"])
    print("sites  :", [research.site_of(p["url"]) for p in meta["pages"]])
    print("dates  :", [p.get("date") or "?" for p in meta["pages"]])
    for s in meta["skipped"]:
        print("skipped:", s["url"][:80], "-", s["reason"])
    c = meta.get("citation_check") or {}
    if c:
        print(f"citations: {c['figures_checked']} figures checked, {len(c['figures_in_another_source'])} in another source, "
              f"{len(c['figures_in_no_source'])} in none, removed numbers {c['citations_removed']}")
    print("calls  :\n  " + "\n  ".join(calls))


if __name__ == "__main__":
    main()

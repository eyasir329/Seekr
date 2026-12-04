"""Live check of the search engines and the fetch ladder against real sites (needs the internet; no GPU, no model).

  python dev/live_check.py                         every engine once, every site through the whole ladder
  python dev/live_check.py --methods http browser  only these methods, each on its own (shows which one gets through)
  python dev/live_check.py --url https://...       your own sites
Needs the box's packages (pip install -r requirements-box.txt) and, for the browser methods, the browsers
(patchright install chromium; python -m camoufox fetch). Sites change their protection: this is a snapshot."""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "box"))

SITES = [
    "https://en.wikipedia.org/wiki/Alpaca",                      # no protection
    "https://www.nowsecure.nl/",                                  # Cloudflare test page
    "https://www.g2.com/products/slack/reviews",                  # DataDome
    "https://www.indeed.com/",                                    # Cloudflare
    "https://www.walmart.com/",                                   # Akamai + PerimeterX
    "https://www.zillow.com/",                                    # PerimeterX
    "https://arxiv.org/pdf/1706.03762",                           # a PDF
    "https://quotes.toscrape.com/js/",                            # needs JavaScript
]


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--methods", nargs="*")
    ap.add_argument("--url", action="append")
    ap.add_argument("--query", default="llama.cpp latest release")
    ap.add_argument("--no-search", action="store_true")
    args = ap.parse_args()
    os.environ.setdefault("WS_CACHE_DIR", "/tmp/wscache-live")
    import fetch
    import search
    if not args.no_search:
        print(f"== search: {args.query!r}")
        for e in search.engines_on():
            t0 = time.time()
            rows = await search.search(args.query, limit=5, engines=[e])
            err = search.STATS["last_errors"].get(e, "")
            print(f"  {e:18} {len(rows)} results  {time.time() - t0:5.1f}s  {rows[0]['url'] if rows else err}")
        rows = await search.search(args.query, limit=8)
        print("  merged:", len(rows), "results;", [(r["url"][:60], r["engines"]) for r in rows[:3]])
        im = await search.images("alpaca", 3)
        print("  images:", len(im), im[0]["image"][:80] if im else search.STATS["last_errors"].get("images"))
    print("\n== fetch   (methods available here:", fetch.available(), ")")
    combos = [[m] for m in args.methods] if args.methods else [None]
    for url in args.url or SITES:
        for methods in combos:
            t0 = time.time()
            try:
                p = await asyncio.wait_for(fetch.fetch(url, methods=methods), 240)
                tried = " > ".join(f"{a['method']}{'' if a['ok'] else ' x'}" for a in p["attempts"])
                print(f"  OK   {url[:50]:50} {p['method']:9} {len(p['markdown']):7} chars {len(p['images']):3} imgs {time.time() - t0:5.1f}s  [{tried}]  {p['title'][:40]!r}")
            except Exception as e:
                print(f"  FAIL {url[:50]:50} {','.join(methods or ['ladder']):9} {time.time() - t0:5.1f}s  {getattr(e, 'message', str(e))[:220]}")
    print("\n", json.dumps(fetch.stats(), indent=1)[:1500])
    await fetch.close()


if __name__ == "__main__":
    asyncio.run(main())

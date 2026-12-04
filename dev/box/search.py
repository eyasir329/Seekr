"""Web search over several engines at once, merged (ddgs, SearXNG, Firecrawl).

  search(query, limit, recent, engines)  -> [{"title", "url", "snippet", "engines": [...], "markdown"?}]
  images(query, limit)                   -> [{"title", "image", "thumbnail", "url", "width", "height"}]
  news(query, limit, recent)             -> [{"title", "url", "snippet", "date", "source"}]

Engines (SEARCH_ENGINES, any subset):
  ddgs:<backend>  the ddgs library scraping one search engine: bing, google, yahoo, duckduckgo, brave, mojeek, yandex,
                  wikipedia (free; a datacenter IP like Kaggle's gets throttled by some of them, so several run at once)
  searxng         your own SearXNG instance (SEARXNG_URL, its JSON format switched on): 70+ engines behind one call
  firecrawl       Firecrawl /search (FIRECRAWL_API_KEY; its results come with the page already as Markdown: costs credits,
                  so it is not on by default; name it in SEARCH_CONFIG["engines"] or a request's "engines")
All engines run at once; each one's ranking counts in the merge (reciprocal rank fusion), so a page several engines
find comes first. An engine that fails or times out is left out; its error is reported in the stats. An engine that fails
or finds nothing 3 searches running is rested for 10 minutes (SEARCH_CONFIG "rest_s"): from a datacenter IP some engines
are blocked, and every search would wait for them. Engines a request names itself are always asked."""
import asyncio
import json
import os
import re
import time
from urllib.parse import urlsplit

CFG = {"engines": ["ddgs:bing", "ddgs:google", "ddgs:yandex", "ddgs:yahoo", "ddgs:duckduckgo", "ddgs:brave", "ddgs:wikipedia",
                   "searxng"],                       # + "firecrawl" (credits)
       "timeout": 15, "rest_s": 600, **json.loads(os.environ.get("SEARCH_CONFIG", "{}") or "{}")}
STATS = {"queries": 0, "engine_ok": {}, "engine_fail": {}, "last_errors": {}, "resting": {}}
MISSES = {}                                          # engine -> searches in a row that failed or found nothing
RECENT = {"day": ("d", "qdr:d", "day"), "week": ("w", "qdr:w", "week"), "month": ("m", "qdr:m", "month"), "year": ("y", "qdr:y", "year")}
JUNK = re.compile(r"(?i)^https?://([a-z0-9-]+\.)*(bing\.com/(aclick|ck/a)|google\.[a-z.]+/(url|aclk)|duckduckgo\.com/y\.js)")


def norm_url(u):
    u = re.sub(r"#.*$", "", (u or "").strip())
    u = re.sub(r"([?&])(utm_[a-z]+|fbclid|gclid|ref|ref_src|mc_cid|mc_eid)=[^&]*", r"\1", u)
    u = re.sub(r"[?&]+$", "", u.replace("?&", "?"))
    p = urlsplit(u)
    hostname = (p.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    return (hostname + p.path.rstrip("/") + ("?" + p.query if p.query else "")).lower()


def engines_on(wanted=None):
    out = []
    for e in wanted or CFG["engines"]:
        if e == "searxng" and not os.environ.get("SEARXNG_URL"):
            continue
        if e == "firecrawl" and not os.environ.get("FIRECRAWL_API_KEY", "").strip():
            continue
        out.append(e)
    awake = [e for e in out if wanted or STATS["resting"].get(e, 0) <= time.time()]
    return awake or out                              # all resting: ask them all rather than nobody


def _note(engine, found):
    """count an engine's misses in a row; the third one rests it, and each miss after a rest rests it again"""
    if found:
        MISSES.pop(engine, None)
        STATS["resting"].pop(engine, None)
        return
    MISSES[engine] = MISSES.get(engine, 0) + 1
    if MISSES[engine] >= 3:
        STATS["resting"][engine] = time.time() + float(CFG["rest_s"])


def _ddgs_text(backend, query, limit, recent, region):
    from ddgs import DDGS
    kw = {"max_results": limit, "backend": backend}
    if region:                                  # e.g. "us-en", "de-de"; none: the engine's own default
        kw["region"] = region
    if recent:
        kw["timelimit"] = RECENT[recent][0]
    proxy = os.environ.get("SEARCH_PROXY") or None
    rows = DDGS(proxy=proxy, timeout=int(CFG["timeout"])).text(query, **kw) or []
    return [{"title": r.get("title") or "", "url": r.get("href") or r.get("url") or "", "snippet": r.get("body") or ""} for r in rows]


async def _searxng(query, limit, recent, region):
    import httpx
    params = {"q": query, "format": "json", "safesearch": 0}
    if recent:
        params["time_range"] = RECENT[recent][2]
    if region:
        params["language"] = region
    async with httpx.AsyncClient(timeout=CFG["timeout"]) as c:
        r = await c.get(os.environ["SEARXNG_URL"].rstrip("/") + "/search", params=params)
        r.raise_for_status()
        rows = r.json().get("results") or []
    return [{"title": x.get("title") or "", "url": x.get("url") or "", "snippet": x.get("content") or ""} for x in rows[:limit]]


async def _firecrawl(query, limit, recent, scrape):
    import websearch as ws
    return await ws.search(query, limit=limit, scrape=scrape, tbs=RECENT[recent][1] if recent else None)


async def _one(engine, query, limit, recent, region, fc_scrape):
    t0 = time.time()
    try:
        if engine.startswith("ddgs:"):
            rows = await asyncio.wait_for(asyncio.to_thread(_ddgs_text, engine[5:], query, limit, recent, region), CFG["timeout"] + 5)
        elif engine == "searxng":
            rows = await _searxng(query, limit, recent, region)
        elif engine == "firecrawl":
            rows = await asyncio.wait_for(_firecrawl(query, limit, recent, fc_scrape), 120)
        else:
            return engine, []
        STATS["engine_ok"][engine] = STATS["engine_ok"].get(engine, 0) + 1
        rows = [r for r in rows if r.get("url", "").startswith("http") and not JUNK.match(r["url"])]
        _note(engine, bool(rows))
        return engine, rows
    except Exception as e:
        _note(engine, False)
        STATS["engine_fail"][engine] = STATS["engine_fail"].get(engine, 0) + 1
        msg = getattr(e, "message", None) or str(e) or type(e).__name__
        STATS["last_errors"][engine] = f"{time.strftime('%H:%M:%S')} {msg[:150]} ({time.time() - t0:.0f}s)"
        return engine, []


def fuse(ranked, limit, k=60):
    """reciprocal rank fusion: score = sum over engines of 1 / (k + rank); the first title / snippet seen is kept"""
    best, score = {}, {}
    for engine, rows in ranked:
        for rank, r in enumerate(rows):
            key = norm_url(r["url"])
            if not key:
                continue
            score[key] = score.get(key, 0.0) + 1.0 / (k + rank + 1)
            if key not in best:
                best[key] = {**r, "engines": [engine]}
            else:
                if engine not in best[key]["engines"]:
                    best[key]["engines"].append(engine)
                for f in ("title", "snippet", "markdown"):
                    if not best[key].get(f) and r.get(f):
                        best[key][f] = r[f]
    return [best[k_] for k_ in sorted(score, key=lambda x: -score[x])][:limit]


async def search(query, limit=8, recent=None, engines=None, region=None, fc_scrape=True):
    query = " ".join(str(query).split())[:400]
    if not query:
        return []
    if recent and recent not in RECENT:
        recent = None
    STATS["queries"] += 1
    on = engines_on(engines)
    per = max(limit, 6)
    ranked = await asyncio.gather(*[_one(e, query, per, recent, region, fc_scrape) for e in on])
    if on and not any(rows for _, rows in ranked):          # every engine empty at once: usually a short rate limit
        await asyncio.sleep(2.5)
        ranked = await asyncio.gather(*[_one(e, query, per, recent, region, fc_scrape) for e in on])
    return fuse([r for r in ranked if r[1]], limit)


def _ddgs_call(kind, query, limit, recent=None):
    from ddgs import DDGS
    kw = {"max_results": limit}
    if recent:
        kw["timelimit"] = RECENT[recent][0]
    return getattr(DDGS(proxy=os.environ.get("SEARCH_PROXY") or None, timeout=int(CFG["timeout"])), kind)(query, **kw) or []


async def images(query, limit=12):
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(_ddgs_call, "images", query, limit), CFG["timeout"] + 10)
    except Exception as e:
        STATS["last_errors"]["images"] = str(e)[:150]
        return []
    return [{"title": r.get("title") or "", "image": r.get("image") or "", "thumbnail": r.get("thumbnail") or "",
             "url": r.get("url") or "", "width": r.get("width"), "height": r.get("height")} for r in rows if r.get("image")]


async def news(query, limit=10, recent=None):
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(_ddgs_call, "news", query, limit, recent), CFG["timeout"] + 10)
    except Exception as e:
        STATS["last_errors"]["news"] = str(e)[:150]
        return []
    return [{"title": r.get("title") or "", "url": r.get("url") or "", "snippet": r.get("body") or "", "date": r.get("date") or "",
             "source": r.get("source") or "", "image": r.get("image") or ""} for r in rows if r.get("url")]

"""Firecrawl search / scrape and the context the model reads (httpx + standard library).

  search(query)   Firecrawl POST /search (web results, each page already as Markdown)  -> [{title, url, snippet, markdown}]
  scrape(url)     Firecrawl POST /scrape (one page as Markdown, images kept)            -> {title, url, snippet, markdown, images}
  build_context   cleans the pages, cuts them into passages, ranks the passages against the question (BM25) and keeps the
                  best ones of every source within a character budget, numbered [1], [2] ... so the answer can cite them
Results are cached on disk (WS_CACHE_TTL_H hours): the same question twice costs no Firecrawl credits.
FIRECRAWL_API_URL points it at a self-hosted Firecrawl instead of api.firecrawl.dev (same API)."""
import asyncio
import hashlib
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path

import httpx

STATS = {"search": 0, "scrape": 0, "cache_hits": 0, "errors": 0}
_client = None


class FirecrawlError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def has_key():
    return bool(os.environ.get("FIRECRAWL_API_KEY", "").strip())


def client():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10), follow_redirects=True)
    return _client


# ----------------------------------------------------------------- cache
def _cache_dir():
    return Path(os.environ.get("WS_CACHE_DIR", "/tmp/wscache"))


def _ttl():
    return float(os.environ.get("WS_CACHE_TTL_H", "24")) * 3600


def _key(kind, payload):
    return kind + "-" + hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def cache_get(k):
    f = _cache_dir() / f"{k}.json"
    try:
        if f.is_file() and time.time() - f.stat().st_mtime < _ttl():
            return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None


def cache_put(k, value):
    try:
        d = _cache_dir(); d.mkdir(parents=True, exist_ok=True)
        tmp = d / f"{k}.tmp"
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, d / f"{k}.json")
    except Exception:
        pass


# ----------------------------------------------------------------- Firecrawl
async def fc_post(path, payload, tries=3):
    key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if not key:
        raise FirecrawlError(503, "FIRECRAWL_API_KEY secret is not set on the box: web search is off")
    base = os.environ.get("FIRECRAWL_API_URL", "https://api.firecrawl.dev/v2").rstrip("/")
    last = FirecrawlError(502, "Firecrawl did not answer")
    for attempt in range(tries):
        try:
            r = await client().post(base + path, json=payload, headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as e:
            last = FirecrawlError(502, f"Firecrawl unreachable ({type(e).__name__})")
            await asyncio.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 200:
            try:
                j = r.json()
            except ValueError:
                raise FirecrawlError(502, "Firecrawl sent an answer that is not JSON")
            if isinstance(j, dict) and j.get("success") is False:
                raise FirecrawlError(502, str(j.get("error") or j)[:300])
            return j
        try:
            msg = str(r.json().get("error") or r.text)[:300]
        except Exception:
            msg = r.text[:300]
        if r.status_code == 401:
            raise FirecrawlError(401, "Firecrawl rejected the API key (secret FIRECRAWL_API_KEY)")
        if r.status_code == 402:
            raise FirecrawlError(402, "Firecrawl credits are used up (HTTP 402)")
        if r.status_code == 429 or r.status_code >= 500:
            try:
                wait = float(r.headers.get("retry-after") or 2 * (attempt + 1))
            except ValueError:
                wait = 2 * (attempt + 1)
            last = FirecrawlError(r.status_code, f"Firecrawl busy ({r.status_code}): {msg}")
            await asyncio.sleep(min(wait, 20))
            continue
        raise FirecrawlError(r.status_code, msg)
    STATS["errors"] += 1
    raise last


def parse_results(j):
    """v2 answers {"data": {"web": [...]}}; older shapes gave {"data": [...]}: both are read"""
    data = j.get("data", j) if isinstance(j, dict) else j
    items = (data.get("web") or data.get("results") or []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        meta = it.get("metadata") or {}
        url = it.get("url") or meta.get("sourceURL") or meta.get("url") or ""
        if not url:
            continue
        out.append({"title": str(it.get("title") or meta.get("title") or url).strip(),
                    "url": url,
                    "snippet": str(it.get("description") or meta.get("description") or "").strip(),
                    "markdown": it.get("markdown") or ""})
    return out


async def search(query, limit=5, scrape=True, tbs=None, country=None, include_domains=None):
    """web results for a query; scrape=True also fetches every result's page as Markdown (1 credit per page more)"""
    query = " ".join(str(query).split())[:500]
    if not query:
        return []
    payload = {"query": query, "limit": max(1, min(int(limit), 20))}
    if scrape:
        payload["scrapeOptions"] = {"formats": ["markdown"], "onlyMainContent": True}
    if tbs:
        payload["tbs"] = tbs
    if country:
        payload["country"] = country
    if include_domains:
        payload["includeDomains"] = list(include_domains)
    k = _key("search", payload)
    hit = cache_get(k)
    if hit is not None:
        STATS["cache_hits"] += 1
        return hit
    items = parse_results(await fc_post("/search", payload))
    STATS["search"] += 1
    if items:
        cache_put(k, items)
    return items


async def scrape(url, stealth=False):
    """one page as Markdown; stealth=True lets Firecrawl retry through its stealth proxies (proxy "auto": costs more only then)"""
    payload = {"url": url, "formats": ["markdown"], "onlyMainContent": True}
    if stealth:
        payload["proxy"] = "auto"
    k = _key("scrape", payload)
    hit = cache_get(k)
    if hit is not None:
        STATS["cache_hits"] += 1
        return hit
    j = await fc_post("/scrape", payload)
    d = (j.get("data") if isinstance(j, dict) else None) or {}
    meta = d.get("metadata") or {}
    md = d.get("markdown") or ""
    page = {"title": str(meta.get("title") or d.get("title") or url).strip(), "url": meta.get("sourceURL") or url,
            "snippet": str(meta.get("description") or "").strip(), "markdown": md,
            "images": [{"url": u, "alt": a} for a, u in re.findall(r"!\[([^\]]*)\]\((https?://[^)\s]+)", md)],
            "author": str(meta.get("author") or ""), "date": str(meta.get("publishedTime") or meta.get("article:published_time") or ""),
            "site": str(meta.get("ogSiteName") or ""), "lead_image": str(meta.get("ogImage") or ""), "extractor": "firecrawl"}
    STATS["scrape"] += 1
    if page["markdown"]:
        cache_put(k, page)
    return page


# ----------------------------------------------------------------- what the model reads
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
LINK_RE = re.compile(r"\[([^\]]*)\]\((?:[^()\s]|\([^)]*\))+\)")
IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
STOP = set("the and for are but not you all can was were has have had this that with from they will would there their what about which when where who how why into than then them these those been being does did its our out any".split())


def extract_urls(text):
    return [u.rstrip(".,;:!?") for u in URL_RE.findall(text or "")]


def norm_url(u):
    u = re.sub(r"#.*$", "", u.strip())
    u = re.sub(r"[?&](utm_[a-z]+|fbclid|gclid)=[^&]*", "", u)
    return u.rstrip("/?&").lower()


def clean_markdown(md):
    """pictures out, links reduced to their text, runs of blank lines and lines with only symbols gone"""
    md = IMG_RE.sub("", md or "")
    md = LINK_RE.sub(r"\1", md)
    lines = [l.rstrip() for l in md.splitlines()]
    lines = [l for l in lines if not l.strip() or re.search(r"\w", l)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def tokens(text):
    return [t for t in re.findall(r"\w+", text.lower()) if (len(t) >= 3 or not t.isascii()) and t not in STOP]


def passages(md, size=900):
    """paragraphs joined up to about `size` characters; a longer paragraph is cut at sentence ends"""
    out, cur = [], ""
    for para in re.split(r"\n\s*\n", md):
        para = para.strip()
        if not para:
            continue
        pieces = [para] if len(para) <= size * 1.5 else re.split(r"(?<=[.!?。！？])\s+", para)
        for piece in pieces:
            if cur and len(cur) + len(piece) > size:
                out.append(cur); cur = ""
            cur = (cur + "\n\n" + piece).strip() if cur else piece
    if cur:
        out.append(cur)
    return out


def build_context(query, results, budget_chars=36000, passage_chars=900):
    """-> (context text with [n] headers, [{"n", "title", "url", "chars", "passages"}]) for the results in the order given.
    Every source gets passages in turn (its best-ranked first, its opening always first), until the budget is used."""
    docs = []
    for r in results:
        text = clean_markdown(r.get("markdown", "")) or r.get("snippet", "")
        if text.strip():
            docs.append((r, passages(text, passage_chars)))
    if not docs:
        return "", []
    q = Counter(tokens(query))
    flat = [(d, k, tokens(p)) for d, (_, ps) in enumerate(docs) for k, p in enumerate(ps)]
    n_all = max(1, len(flat))
    df = Counter(t for _, _, ts in flat for t in set(ts))
    avg = sum(len(ts) for _, _, ts in flat) / n_all or 1.0

    def score(ts):
        tf, s = Counter(ts), 0.0
        for t in q:
            if t in tf:
                idf = math.log(1 + (n_all - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * 2.4 / (tf[t] + 1.4 * (0.25 + 0.75 * len(ts) / avg))
        return s
    ranked = []
    for d, (_, ps) in enumerate(docs):
        sc = [(score(ts), -k, k) for dd, k, ts in flat if dd == d]
        order = [k for _, _, k in sorted(sc, reverse=True)]
        if 0 in order:
            order.remove(0); order.insert(0, 0)                       # a page's opening says what the page is
        ranked.append(order)
    chosen, used, pos = [[] for _ in docs], 0, [0] * len(docs)
    while used < budget_chars:
        progress = False
        for d, (_, ps) in enumerate(docs):
            if pos[d] < len(ranked[d]):
                p = ps[ranked[d][pos[d]]]
                if used + len(p) > budget_chars and used > 0:
                    pos[d] = len(ranked[d]); continue
                chosen[d].append(ranked[d][pos[d]]); used += len(p); pos[d] += 1; progress = True
        if not progress:
            break
    blocks, sources = [], []
    for d, (r, ps) in enumerate(docs):
        if not chosen[d]:
            continue
        n = len(sources) + 1
        body = "\n…\n".join(ps[k] for k in sorted(chosen[d]))
        blocks.append(f"[{n}] {r['title']}\n{r['url']}\n{body}")
        sources.append({"n": n, "title": r["title"], "url": r["url"], "chars": len(body), "passages": len(chosen[d])})
    return "\n\n".join(blocks), sources


def dedupe(results):
    seen, out = set(), []
    for r in results:
        k = norm_url(r["url"])
        if k not in seen:
            seen.add(k); out.append(r)
    return out


def interleave(lists):
    """results of several queries mixed: every query's first result, then every query's second ..."""
    out = []
    for i in range(max((len(l) for l in lists), default=0)):
        out += [l[i] for l in lists if i < len(l)]
    return out
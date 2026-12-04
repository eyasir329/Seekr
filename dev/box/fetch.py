"""Fetch any public page as Markdown, escalating through methods until one is not blocked.

  fetch(url, methods=None)  -> page dict (extract.py fields + method, status, vendor, attempts, final_url, archived)

The ladder (FETCH_METHODS, cheapest first; a method that is not installed is skipped):
  http       curl_cffi with a real browser's TLS + HTTP/2 fingerprint and header set (Chrome, then Safari / Firefox),
             cookies kept per host, redirects followed one hop at a time (every hop checked by safety.py)
  browser    Patchright (undetected Playwright fork) driving real Chrome / Chromium, headed on a virtual display when one
             is there; waits out JavaScript challenges, clicks a Cloudflare Turnstile box, holds a PerimeterX button, scrolls
             lazy pages. The cookies it earns go back to the http method for that host (a browser once, then cheap HTTP).
  camoufox   Camoufox (patched Firefox with consistent fingerprints, humanized mouse), the same challenge handling
  firecrawl  Firecrawl /scrape with proxy "auto" (stealth proxies on retry; needs FIRECRAWL_API_KEY; costs credits)
  reader     r.jina.ai reader (renders the page on their side; JINA_API_KEY optional, for higher limits)
  archive    the newest Wayback Machine snapshot (the page as it was, marked as such)
A host remembers which method worked, and starts there next time. Requests to one host are limited (PER_HOST at a
time, with a delay that doubles after a block and shrinks after successes). PROXIES (one per line or comma-separated,
http://user:pass@host:port or socks5://...) are scored, rested after failures and stuck to a host.

Settings come from the FETCH_CONFIG environment variable (JSON), see DEFAULTS."""
import asyncio
import contextlib
import json
import os
import random
import re
import shutil
import tempfile
import time
from urllib.parse import urljoin, urlsplit

import detect
import extract
import safety

DEFAULTS = {
    "methods": ["http", "browser", "camoufox", "firecrawl", "reader", "archive"],
    "http_profiles": ["chrome", "safari", "firefox"],     # curl_cffi impersonation targets, tried in turn when blocked
    "http_timeout": 25,
    "browser_timeout": 60,              # seconds for one page in a browser, challenge included
    "challenge_wait": 30,               # seconds a browser waits for a challenge page to clear
    "browser_tabs": 3,                  # pages open at once per browser
    "browser_channel": "auto",          # "auto": real Chrome when installed, else Patchright's Chromium; or "chrome" / "chromium"
    "per_host": 2,                      # requests to one host at a time
    "max_bytes": 15_000_000,
    "accept_language": "en-US,en;q=0.9",
    "reader_url": "https://r.jina.ai/",
    "scroll": True,                     # scroll browser pages to load lazy content and images
    "remember_s": 900,                  # seconds a host's working method is remembered; then the cheaper methods get a new try
}
CFG = {**DEFAULTS, **json.loads(os.environ.get("FETCH_CONFIG", "{}") or "{}")}
STATS = {"pages": 0, "blocked": 0, "by_method": {}, "errors": 0}
PAGE_TYPES = ("text/html", "application/xhtml", "application/xml", "text/xml", "text/plain", "application/json", "application/pdf",
              "text/markdown", "application/rss+xml", "application/atom+xml")
TWEET = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/(\w{1,15})/status(?:es)?/(\d{1,25})", re.I)


class FetchError(Exception):
    def __init__(self, message, status=0, vendor=None, blocked=False, unreachable=False):
        super().__init__(message)
        self.message, self.status, self.vendor, self.blocked, self.unreachable = message, status, vendor, blocked, unreachable


LOCAL = ("http", "browser", "camoufox")          # methods that reach the site from this machine
UNREACHABLE = re.compile(r"(?i)curl: \((6|7|28|35|56)\)|timed? ?out|could not resolve|connection refused|operation too slow|name resolution")


# ----------------------------------------------------------------- per host: pacing, cookies, what worked
class Host:
    def __init__(self):
        self.sem = asyncio.Semaphore(int(CFG["per_host"]))
        self.delay, self.next_at = 0.3, 0.0
        self.best, self.best_at = None, 0.0    # the method that last worked, and when
        self.cookies, self.ua = {}, None       # earned by a browser, reused by http
        self.proxy = None

    async def turn(self):
        wait = self.next_at - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self.next_at = time.time() + self.delay * random.uniform(0.7, 1.3)

    def ok(self):
        self.delay = max(0.2, self.delay - 0.1)

    def worked(self, m):
        if m != "archive":                     # an old copy must not stop the live methods next time
            self.best, self.best_at = m, time.time()

    def start_at(self):
        """the method to start with: the one that last worked, for a while (one odd page must not pin a slow method for good)"""
        return self.best if time.time() - self.best_at < float(CFG["remember_s"]) else None

    def blocked(self):
        self.delay = min(20.0, self.delay * 2)


HOSTS = {}


def host_of(url):
    h = (urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def host(url):
    h = host_of(url)
    if h not in HOSTS:
        HOSTS[h] = Host()
    return HOSTS[h]


# ----------------------------------------------------------------- proxies
class ProxyPool:
    """score = moving average of success (0..1); a failing proxy rests 30 s x failures in a row; 5 in a row: banned"""
    def __init__(self, proxies):
        self.p = {x: {"score": 1.0, "fails": 0, "rest_until": 0.0, "banned": False} for x in proxies}

    def pick(self, sticky=None):
        now = time.time()
        live = [x for x, s in self.p.items() if not s["banned"] and s["rest_until"] <= now]
        if sticky in live:
            return sticky
        if not live:
            return None
        return random.choices(live, weights=[max(0.05, self.p[x]["score"]) ** 2 for x in live])[0]

    def report(self, proxy, ok):
        s = self.p.get(proxy)
        if not s:
            return
        s["score"] = 0.8 * s["score"] + 0.2 * (1.0 if ok else 0.0)
        if ok:
            s["fails"] = 0
        else:
            s["fails"] += 1
            s["rest_until"] = time.time() + 30 * s["fails"]
            s["banned"] = s["fails"] >= 5

    def health(self):
        return {"total": len(self.p), "banned": sum(s["banned"] for s in self.p.values()),
                "resting": sum(s["rest_until"] > time.time() for s in self.p.values())}


def _proxy_list():
    raw = os.environ.get("PROXIES", "")
    return [p.strip() for p in re.split(r"[\s,]+", raw) if p.strip() and "://" in p]


POOL = ProxyPool(_proxy_list())


def proxy_for(url):
    h = host(url)
    h.proxy = POOL.pick(h.proxy) if POOL.p else None
    return h.proxy


# ----------------------------------------------------------------- method 1: browser-grade HTTP (curl_cffi)
_sessions = {}


def http_session(profile, proxy=None):
    from curl_cffi.requests import AsyncSession
    k = (profile, proxy)
    if k not in _sessions:
        _sessions[k] = AsyncSession(impersonate=profile, proxy=proxy, timeout=CFG["http_timeout"], max_clients=20)
    return _sessions[k]


def _headers(h, accept=None, referer=None):
    hd = {"Accept-Language": CFG["accept_language"]}
    if accept:
        hd["Accept"] = accept
    if referer:
        hd["Referer"] = referer
    if h.ua:                                    # a browser earned this host's cookies with this user agent
        hd["User-Agent"] = h.ua
    return hd


async def http_get(url, profile="chrome", accept=None, referer=None, max_bytes=None, proxy=None):
    """-> (status, headers, cookie names, body bytes, final url); redirects followed one hop at a time, each hop checked"""
    max_bytes = max_bytes or CFG["max_bytes"]
    s = http_session(profile, proxy)
    cur = url
    for _ in range(8):
        safety.check_url(cur)
        r = await s.get(cur, headers=_headers(host(cur), accept, referer), cookies=host(cur).cookies or None,
                        allow_redirects=False, stream=True)
        try:
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                nxt = urljoin(cur, r.headers["location"])
                referer, cur = cur, nxt
                continue
            size = int(r.headers.get("content-length") or 0)
            if size > max_bytes:
                raise FetchError(f"too big ({size} bytes)", r.status_code)
            chunks, n = [], 0
            async for c in r.aiter_content():
                chunks.append(c); n += len(c)
                if n > max_bytes:
                    raise FetchError(f"too big (over {max_bytes} bytes)", r.status_code)
            body = b"".join(chunks)
            cookies = list(r.cookies.keys()) + list(s.cookies.keys())
            return r.status_code, dict(r.headers), cookies, body, cur
        finally:
            with contextlib.suppress(Exception):
                await r.aclose()
    raise FetchError("too many redirects")


def _decode(body, headers):
    ct = (headers.get("content-type") or headers.get("Content-Type") or "").lower()
    m = re.search(r"charset=([\w-]+)", ct)
    for enc in ([m.group(1)] if m else []) + ["utf-8", "cp1252"]:
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


def to_page(body, headers, url):
    """bytes of any page type -> page dict"""
    ct = (headers.get("content-type") or headers.get("Content-Type") or "").lower()
    if "pdf" in ct or body[:5] == b"%PDF-":
        return extract.pdf_to_page(body, url)
    if ct and not any(t in ct for t in PAGE_TYPES):
        raise FetchError(f"not a page ({ct.split(';')[0]})")
    text = _decode(body, headers)
    if ("xml" in ct or not ct) and re.search(r"<(rss|feed|rdf:RDF)\b", text[:4000]):     # a feed: its items as a list
        feed = extract.feed_to_page(body, url)
        if feed:
            return feed
    if "json" in ct:
        return {**extract.html_to_page("", url), "title": url, "markdown": "```json\n" + text[:200000] + "\n```", "extractor": "json"}
    if "text/plain" in ct or "markdown" in ct:
        return {**extract.html_to_page("", url), "title": url, "markdown": text[:500000], "extractor": "text"}
    return {**extract.html_to_page(text, url), "_html": text}


def looks_js_only(html, page):
    """the server sent an app shell: the content arrives by JavaScript, so a browser is needed"""
    if len(page.get("markdown") or "") >= 300:
        return False
    low = (html or "")[:400000].lower()
    scripts = sum(len(x) for x in re.findall(r"(?is)<script\b[^>]*>(.*?)</script>", low))
    shell = any(x in low for x in ('id="root"', 'id="__next"', 'id="app"', "enable javascript", "requires javascript", "<noscript"))
    return scripts > max(1000, 3 * len(page.get("markdown") or "")) or (shell and "<script" in low)


async def m_http(url):
    last = None
    profiles = list(CFG["http_profiles"])
    for i, profile in enumerate(profiles[:3]):
        proxy = proxy_for(url) if POOL.p else None
        try:
            status, headers, cookies, body, final = await http_get(url, profile, proxy=proxy,
                                                                   accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
        except FetchError:
            raise
        except safety.UnsafeURL:
            raise
        except Exception as e:
            POOL.report(proxy, False)
            last = FetchError(f"{type(e).__name__}: {str(e)[:150]}", unreachable=bool(UNREACHABLE.search(str(e))))
            if last.unreachable and not POOL.p:
                break                                # the site does not answer this machine: other TLS profiles will not help
            continue
        ct = (headers.get("content-type") or "").lower()
        text = "" if ("pdf" in ct or body[:5] == b"%PDF-") else _decode(body, headers)
        v = detect.verdict(status, headers, cookies, text)
        if v["blocked"]:
            POOL.report(proxy, False)
            last = FetchError(v["reason"], status, v["vendor"], True)
            if i == 0 and v["vendor"] in ("cloudflare", "datadome", "kasada", "perimeterx") and not POOL.p:
                break                                # these judge the browser itself: another TLS profile rarely helps
            continue
        POOL.report(proxy, True)
        if status >= 400:
            raise FetchError(f"HTTP {status}", status, v["vendor"])
        page = to_page(body, headers, final)
        if text and looks_js_only(text, page):
            raise FetchError("the page is built by JavaScript (only an app shell came back)", status, v["vendor"], blocked=True)
        return {**page, "status": status, "vendor": v["vendor"], "final_url": final}
    raise last or FetchError("no http profile worked")


# ----------------------------------------------------------------- methods 2 + 3: stealth browsers
def headed():
    return bool(os.environ.get("DISPLAY"))


class Browser:
    """one browser process shared by all requests, a few tabs at a time, restarted after a crash"""
    def __init__(self, kind):
        self.kind, self.ctx, self.closer, self.lock = kind, None, None, asyncio.Lock()
        self.tabs = asyncio.Semaphore(int(CFG["browser_tabs"]))
        self.ua, self.proxy = None, None

    async def start(self):
        async with self.lock:
            if self.ctx is not None:
                return self.ctx
            self.proxy = POOL.pick() if POOL.p else None
            pw_proxy = _pw_proxy(self.proxy)
            if self.kind == "browser":
                from patchright.async_api import async_playwright
                pw = await async_playwright().start()
                ch = CFG["browser_channel"]
                channel = "chrome" if ch == "chrome" or (ch == "auto" and os.path.exists("/opt/google/chrome/chrome")) else None
                profile = tempfile.mkdtemp(prefix="pr-profile-")
                kw = dict(user_data_dir=profile, headless=not headed(), no_viewport=True)
                if channel:
                    kw["channel"] = channel
                if pw_proxy:
                    kw["proxy"] = pw_proxy
                self.ctx = await pw.chromium.launch_persistent_context(**kw)

                async def close():
                    with contextlib.suppress(Exception):
                        await self.ctx.close()
                    with contextlib.suppress(Exception):
                        await pw.stop()
                    shutil.rmtree(profile, ignore_errors=True)
                self.closer = close
            else:
                from camoufox.async_api import AsyncCamoufox
                kw = dict(headless=not headed(), humanize=1.2, block_webrtc=True, i_know_what_im_doing=True)   # OS: its fingerprint model picks
                if pw_proxy:
                    kw.update(proxy=pw_proxy, geoip=True)      # timezone, locale and position follow the exit IP
                cm = AsyncCamoufox(**kw)
                b = await cm.__aenter__()
                self.ctx = await b.new_context() if hasattr(b, "new_context") else b

                async def close():
                    with contextlib.suppress(Exception):
                        await cm.__aexit__(None, None, None)
                self.closer = close
            return self.ctx

    async def stop(self):
        async with self.lock:
            if self.closer:
                await self.closer()
            self.ctx, self.closer = None, None


def _pw_proxy(p):
    if not p:
        return None
    u = urlsplit(p)
    d = {"server": f"{u.scheme}://{u.hostname}:{u.port}"}
    if u.username:
        d.update(username=u.username, password=u.password or "")
    return d


BROWSERS = {"browser": Browser("browser"), "camoufox": Browser("camoufox")}


async def _human(page):
    with contextlib.suppress(Exception):
        vp = page.viewport_size or {"width": 1280, "height": 800}
        for _ in range(random.randint(2, 4)):
            await page.mouse.move(random.randint(50, vp["width"] - 50), random.randint(50, vp["height"] - 50), steps=random.randint(8, 20))
            await page.wait_for_timeout(random.randint(80, 300))


async def _click_turnstile(page):
    """a Cloudflare Turnstile / managed challenge box: click its checkbox like a person would"""
    for fr in page.frames:
        if "challenges.cloudflare.com" in (fr.url or ""):
            with contextlib.suppress(Exception):
                el = await fr.frame_element()
                box = await el.bounding_box()
                if box and box["width"] > 20:
                    x, y = box["x"] + min(30, box["width"] / 6) + random.uniform(-3, 3), box["y"] + box["height"] / 2 + random.uniform(-3, 3)
                    await page.mouse.move(x - random.randint(40, 120), y + random.randint(-30, 30), steps=12)
                    await page.mouse.move(x, y, steps=8)
                    await page.mouse.click(x, y, delay=random.randint(60, 160))
                    return True
    return False


async def _press_and_hold(page):
    """PerimeterX / HUMAN "press & hold" button"""
    with contextlib.suppress(Exception):
        el = await page.query_selector("#px-captcha")
        if el:
            box = await el.bounding_box()
            if box:
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                await page.mouse.move(x, y, steps=15)
                await page.mouse.down()
                await page.wait_for_timeout(random.randint(9000, 12000))
                await page.mouse.up()
                return True
    return False


async def _scroll(page):
    with contextlib.suppress(Exception):
        for _ in range(6):
            await page.mouse.wheel(0, random.randint(700, 1200))
            await page.wait_for_timeout(random.randint(250, 500))
        await page.evaluate("window.scrollTo(0, 0)")


async def m_browser(url, kind="browser"):
    safety.check_url(url)
    b = BROWSERS[kind]
    try:
        ctx = await b.start()
    except Exception as e:
        raise FetchError(f"{kind} could not start: {type(e).__name__}: {str(e)[:200]}")
    async with b.tabs:
        page = await ctx.new_page()
        try:
            t0, deadline = time.time(), time.time() + CFG["browser_timeout"]
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=CFG["browser_timeout"] * 1000)
            except Exception as e:
                if "Download is starting" in str(e):
                    raise FetchError("the address is a download, not a page")
                raise FetchError(f"{kind}: {type(e).__name__}: {str(e)[:160]}")
            status = resp.status if resp else 200
            headers = await resp.all_headers() if resp else {}
            with contextlib.suppress(Exception):
                await page.wait_for_load_state("networkidle", timeout=8000)
            if not safety.is_safe(page.url):
                raise FetchError("redirected to a non-public address")
            v, tried = None, 0
            while True:
                html = await page.content()
                names = [c["name"] for c in await ctx.cookies(page.url)]
                v = detect.verdict(status if tried == 0 else 200, headers if tried == 0 else {}, names, html)
                if not v["blocked"] or time.time() - t0 > CFG["challenge_wait"] or time.time() > deadline:
                    break
                tried += 1
                await _human(page)
                if not await _click_turnstile(page):
                    await _press_and_hold(page)
                with contextlib.suppress(Exception):
                    await page.wait_for_load_state("domcontentloaded", timeout=5000)
                await page.wait_for_timeout(random.randint(1500, 2500))
            if v["blocked"]:
                raise FetchError(f"{kind}: still blocked after {int(time.time() - t0)} s ({v['reason']})", status, v["vendor"], True)
            if CFG["scroll"]:
                await _scroll(page)
                html = await page.content()
            final = page.url
            p = {**extract.html_to_page(html, final), "_html": html}
            # the cookies this browser earned make plain HTTP work for this host from now on
            h = host(final)
            with contextlib.suppress(Exception):
                h.cookies = {c["name"]: c["value"] for c in await ctx.cookies(final)}
                h.ua = await page.evaluate("navigator.userAgent")
            return {**p, "status": 200 if tried else status, "vendor": v["vendor"], "final_url": final}
        finally:
            with contextlib.suppress(Exception):
                await page.close()


def browser_ok(kind):
    try:
        if kind == "browser":
            import patchright  # noqa: F401
        else:
            import camoufox  # noqa: F401
        return True
    except ImportError:
        return False


# ----------------------------------------------------------------- methods 4-6: remote fallbacks
async def m_firecrawl(url):
    import websearch as ws
    if not ws.has_key():
        raise FetchError("no FIRECRAWL_API_KEY")
    safety.check_url(url)
    try:
        return {**await ws.scrape(url, stealth=True), "status": 200, "vendor": None, "final_url": url}
    except ws.FirecrawlError as e:
        raise FetchError(f"firecrawl: {e.message}", e.status)


async def m_reader(url):
    safety.check_url(url)
    hd = {"Accept": "application/json", "X-With-Images-Summary": "true", "X-Retain-Images": "all"}
    if os.environ.get("JINA_API_KEY"):
        hd["Authorization"] = "Bearer " + os.environ["JINA_API_KEY"]
    s = http_session("chrome")
    r = await s.get(CFG["reader_url"] + url, headers=hd, timeout=60)
    if r.status_code != 200:
        raise FetchError(f"reader: HTTP {r.status_code}", r.status_code)
    d = (r.json() or {}).get("data") or {}
    md = d.get("content") or ""
    v = detect.verdict(200, {}, [], (d.get("title") or "") + "\n" + md if len(md) < 3000 else "")
    if not md.strip() or v["blocked"]:
        raise FetchError(f"reader: {'blocked' if v['blocked'] else 'empty page'}", blocked=v["blocked"])
    imgs = [{"url": u, "alt": a} for a, u in extract.IMG_MD.findall(md) if u.startswith("http")]
    return {"url": url, "title": d.get("title") or url, "author": "", "date": d.get("publishedTime") or "", "site": host_of(url),
            "lead_image": "", "markdown": md, "images": imgs, "extractor": "reader", "status": 200, "vendor": None, "final_url": d.get("url") or url}


async def m_archive(url):
    safety.check_url(url, resolve=False)
    s = http_session("chrome")
    r = await s.get("https://archive.org/wayback/available", params={"url": url}, timeout=30)
    snap = ((r.json() or {}).get("archived_snapshots") or {}).get("closest") if r.status_code == 200 else None
    if not snap or not snap.get("available"):
        raise FetchError("archive: no snapshot")
    m = re.match(r"(https?://web\.archive\.org/web/)(\d+)(/.*)", snap["url"].replace("http://", "https://", 1))
    if not m:
        raise FetchError("archive: unexpected snapshot address")
    raw = f"{m.group(1)}{m.group(2)}id_{m.group(3)}"            # id_: the page as archived, without the archive's toolbar
    status, headers, _, body, _ = await http_get(raw, "chrome")
    if status != 200:
        raise FetchError(f"archive: HTTP {status}", status)
    ts = m.group(2)
    page = to_page(body, headers, url)
    page.pop("_html", None)
    stamp = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
    page["markdown"] = f"> _Archived copy from {stamp} (web.archive.org): the live page could not be read._\n\n" + page["markdown"]
    return {**page, "status": 200, "vendor": None, "final_url": url, "archived": stamp}


async def m_fxtwitter(url):
    """a post on X through the public FxTwitter API: x.com itself shows nothing without a login and JavaScript"""
    m = TWEET.match(url)
    if not m:
        raise FetchError("not the address of an X post")
    status, _, _, body, _ = await http_get(f"https://api.fxtwitter.com/{m.group(1)}/status/{m.group(2)}", accept="application/json")
    try:
        t = json.loads(body).get("tweet") if status == 200 else None
    except ValueError:
        t = None
    if not t:
        raise FetchError(f"fxtwitter: HTTP {status}", status)
    return {**extract.html_to_page("", url), **extract.tweet_to_page(t, url), "status": 200, "vendor": None, "final_url": t.get("url") or url}


METHODS = {"http": m_http, "browser": lambda u: m_browser(u, "browser"), "camoufox": lambda u: m_browser(u, "camoufox"),
           "firecrawl": m_firecrawl, "reader": m_reader, "archive": m_archive, "fxtwitter": m_fxtwitter}


def available():
    import websearch as ws
    out = []
    for m in CFG["methods"]:
        if m in ("browser", "camoufox") and not browser_ok(m):
            continue
        if m == "firecrawl" and not ws.has_key():
            continue
        if m in METHODS:
            out.append(m)
    return out


async def fetch(url, methods=None, keep_html=False):
    """the page as Markdown through the first method that is not blocked; -> page dict (raises FetchError when all fail)"""
    url = safety.check_url(url)
    h = host(url)
    order = [m for m in (methods or available()) if m in METHODS]
    best = h.start_at()
    if not methods and best in order:                          # start where this host last worked
        order = order[order.index(best):] + [m for m in order[:order.index(best)] if m in ("archive",)]
    if not methods and TWEET.match(url):                       # an X post: its public API first, the ladder after
        order = ["fxtwitter"] + [m for m in order if m != "fxtwitter"]
    attempts, thin, t_all, dead = [], None, time.time(), False
    async with h.sem:
        for m in order:
            if dead and m in LOCAL:
                attempts.append({"method": m, "ok": False, "reason": "skipped: the site does not answer this machine", "s": 0})
                continue
            await h.turn()
            t0 = time.time()
            try:
                page = await METHODS[m](url)
            except safety.UnsafeURL:
                raise
            except FetchError as e:
                attempts.append({"method": m, "ok": False, "reason": e.message[:200], "s": round(time.time() - t0, 1)})
                if e.blocked:
                    h.blocked(); STATS["blocked"] += 1
                dead = dead or (e.unreachable and m in LOCAL)
                continue
            except Exception as e:
                attempts.append({"method": m, "ok": False, "reason": f"{type(e).__name__}: {str(e)[:160]}", "s": round(time.time() - t0, 1)})
                STATS["errors"] += 1
                if m in BROWSERS and ("closed" in str(e).lower() or "crash" in str(e).lower()):
                    await BROWSERS[m].stop()
                continue
            attempts.append({"method": m, "ok": True, "reason": "ok", "s": round(time.time() - t0, 1)})
            text = re.sub(r"^> _Archived copy from .*?_\n*", "", (page.get("markdown") or "").strip())   # the archive's note is not content
            if len(text.strip()) < 80 and (m != order[-1] or thin):
                thin = thin or (m, page)                            # keep looking; the first (livest) short page wins
                continue
            h.ok()
            h.worked(m)
            STATS["pages"] += 1; STATS["by_method"][m] = STATS["by_method"].get(m, 0) + 1
            if not keep_html:
                page.pop("_html", None)
            return {**page, "method": m, "attempts": attempts, "seconds": round(time.time() - t_all, 1)}
    if thin:                                                   # a short page that really is short (e.g. a one-line site)
        m, page = thin
        h.ok()
        h.worked(m)
        STATS["pages"] += 1; STATS["by_method"][m] = STATS["by_method"].get(m, 0) + 1
        if not keep_html:
            page.pop("_html", None)
        return {**page, "method": m, "attempts": attempts, "seconds": round(time.time() - t_all, 1)}
    raise FetchError("every method failed: " + "; ".join(f"{a['method']}: {a['reason']}" for a in attempts) if attempts else "no fetch method available",
                     blocked=any("block" in a["reason"] or "challenge" in a["reason"] for a in attempts))


async def close():
    for b in BROWSERS.values():
        await b.stop()
    for s in list(_sessions.values()):
        with contextlib.suppress(Exception):
            await s.close()
    _sessions.clear()


def stats():
    return {**STATS, "methods": available(), "proxies": POOL.health(), "hosts_remembered": {k: v.best for k, v in HOSTS.items() if v.best}}

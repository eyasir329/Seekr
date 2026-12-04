# The anti-bot fetch ladder

Every page the box reads goes through `fetch.fetch(url)` ([`dev/box/fetch.py`](../dev/box/fetch.py)). It tries methods
from cheapest to most expensive and **stops at the first one that returns real content**. "Real content" is decided by
[`detect.py`](../dev/box/detect.py), not by the HTTP status: Cloudflare answers a challenge page with `200`, and
DataDome answers its captcha page with `403` or `200`.

## The methods

| # | Method | What it is | Gets past | Cost |
|---|---|---|---|---|
| 1 | `http` | [curl_cffi](https://github.com/lexiforest/curl_cffi) impersonating Chrome, then Safari, then Firefox: their real TLS (JA3/JA4) and HTTP/2 fingerprints and header sets, cookies kept per site, redirects followed one hop at a time | most sites, plain Cloudflare, Akamai at low strictness, CloudFront | ~1 s |
| 2 | `browser` | [Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python) (Playwright with its automation leaks patched) driving **real Google Chrome**, headed on a virtual screen (Xvfb) as Patchright recommends; no injected fingerprint | JavaScript challenges ("Just a moment…"), Turnstile (the box clicks it), PerimeterX "press & hold" (the box holds it), JavaScript-only apps | 5-40 s |
| 3 | `camoufox` | [Camoufox](https://github.com/CloverLabsAI/camoufox): Firefox patched at the C++ level, with a consistent generated fingerprint and a human-like mouse; with a proxy, its timezone, locale and position follow the exit IP | the same, from a different browser family (sites that flag Chromium automation) | 5-40 s |
| 4 | `firecrawl` | [Firecrawl](https://docs.firecrawl.dev) `/scrape` with `proxy: "auto"` (retries through its stealth proxies) | pages that need a residential IP | credits (only when reached; needs `FIRECRAWL_API_KEY`) |
| 5 | `reader` | [r.jina.ai](https://jina.ai/reader/) renders the page on its own servers and returns Markdown | some IP-based blocks | free with limits (`JINA_API_KEY` raises them) |
| 6 | `archive` | the newest [Wayback Machine](https://web.archive.org) snapshot, fetched raw (`id_`); the page is marked as archived with its date | everything, if the page was archived; content may be old | free |

A method that is not installed or has no key is skipped. You can force methods per request (`"methods": ["browser"]`,
`--methods camoufox`) and set the default order with `FETCH_METHODS` in the notebook.

## How it decides

```
for each method in the ladder:
    page = method(url)
    blocked?   (detect.verdict: status, headers, cookies, body markers)  -> next method, and the site's pause doubles
    an app shell?  (lots of script, almost no text)                   -> next method (a browser renders it)
    too little text (< 80 chars)                                     -> kept as a fallback, next method
    unreachable? (DNS, timeout, refused)                             -> skip the other local methods, go to firecrawl / reader / archive
    otherwise                                                        -> done; this site starts at this method for the
                                                                        next 15 minutes (remember_s), then cheaper methods
                                                                        get a new try (one odd page must not pin a slow method)
```

Two kinds of address skip the ladder's first steps:

- **X / Twitter posts** (`x.com/<user>/status/<id>`): read through the public [FxTwitter](https://github.com/FixTweet/FxTwitter)
  API first (text, author, time, replies / reposts / likes / views, quoted post, community note, media), because x.com
  shows nothing without a login and JavaScript. Profiles and searches still go through the ladder.
- **RSS and Atom feeds** become a numbered list of items (title, link, date, source, summary). Bing News links are
  unwrapped to the article's own address. Entities are not resolved, so a hostile feed cannot use XML-entity tricks.
  Google News, Bing News, GitHub releases and HN feeds were checked live.

- **Block detection** ([`detect.py`](../dev/box/detect.py)): each vendor has *strong* markers that only a challenge
  page has (Cloudflare's `<title>Just a moment...</title>` and `cf_chl_opt`, DataDome's `captcha-delivery.com`,
  PerimeterX's `px-captcha`, Akamai's `/_sec/cp_challenge` ...) and *weak* markers that ordinary protected pages also
  load (Cloudflare's `cdn-cgi/challenge-platform` script). A strong marker on a short page is a block; a weak marker only
  counts together with a 401/403/429/503. Headers (`cf-mitigated: challenge`, `x-datadome`, `x-kpsdk-*`, `x-iinfo` ...)
  and cookies (`__cf_bm`, `_abck`, `datadome`, `_px3`, `reese84` ...) name the vendor. A captcha widget on a short page
  counts only if there are block words ("verify you are human" ...): a contact form with Turnstile is not a block.
- **A browser once, then cheap HTTP**: when a browser gets through, its cookies (for example `cf_clearance`) and user
  agent are handed to the `http` method for that site, so the following pages of the same site come at HTTP speed.
- **Pacing per site** (`PER_HOST`, default 2 at a time): after each request the next one waits a jittered delay that
  doubles after a block (up to 20 s) and shrinks after successes (additive increase / multiplicative decrease).
- **Proxies** (`PROXIES` secret, one per line, `http://user:pass@host:port` or `socks5://...`): each has a score (moving
  average of success); a failing proxy rests 30 s × failures in a row, and 5 failures in a row ban it. A site sticks to
  one proxy while it works (sessions stay consistent). Browsers launch through a proxy too; Camoufox then matches
  timezone, locale and geolocation to it.
- **Search engines** are scraped by [ddgs](https://github.com/deedy5/ddgs). All engines run at once and are merged by
  reciprocal rank fusion, so a blocked engine just contributes nothing. `SEARCH_PROXY` routes them through a proxy.

## Safety

The box only fetches public `http(s)` addresses ([`safety.py`](../dev/box/safety.py)). Loopback, private ranges,
link-local (including the cloud metadata service at `169.254.169.254`), carrier-grade NAT, `localhost`/`.internal` names
and IPv4-mapped IPv6 forms are refused, for the first URL and for every redirect hop. A page can't make the box read its
own model server or the Kaggle VM's metadata. Responses are capped at 15 MB, images at 10 MB.

## Limits

These are real limits, not tuning problems:

- **IP reputation.** DataDome, Akamai Bot Manager and PerimeterX at their strictest score the IP address before the
  browser. Kaggle runs on Google Cloud, a datacenter range. In testing, G2 (DataDome) blocked headed Chrome and Camoufox
  alike, even from a home connection. For such sites use residential or mobile proxies (`PROXIES`) or Firecrawl's stealth
  proxies, or accept the archive copy.
- **Interactive captchas** (sliders, image grids, hCaptcha/reCAPTCHA challenges) are not solved. The Turnstile checkbox
  and the PerimeterX hold button are handled because a human-like click is all they ask for.
- **Logins and paywalls**: the box doesn't log in. Content behind an account is out of reach.
- **Search engines throttle datacenter IPs.** On one test machine bing, google and yahoo answered while duckduckgo,
  brave and mojeek returned nothing. That is why several engines run at once. Your own SearXNG (`SEARXNG_URL`) or
  `SEARCH_PROXY` helps when all of them refuse.
- **Fingerprints drift.** Browser vendors and protection vendors change monthly. `curl_cffi`'s `impersonate="chrome"`
  follows its newest profile, and the notebook installs the newest Patchright and Camoufox each run. When a method that
  used to work starts failing, run `python dev/live_check.py` to see which one, and update.

## Checking what gets through today

```bash
pip install -r requirements-box.txt && patchright install chromium && python -m camoufox fetch
python dev/live_check.py                           # every engine, every test site through the whole ladder
python dev/live_check.py --methods http browser    # each method on its own
python dev/live_check.py --url https://site-you-need.com/page
```

The box's `/health` shows the same from Kaggle: pages per method, blocks, the errors of each search engine, and which
method each site needed.

## The ideas behind it

The access ladder (cheapest rung that works; a browser once, then reuse its cookies; coherent fingerprints rather than
randomised ones; pacing that backs off on blocks; proxy scoring and rest) follows common web-scraping practice on
detection, identity and blocking. The tool choices follow 2026 comparisons of stealth browsers and HTTP clients:
[Scrapfly: best stealth browsers](https://scrapfly.io/blog/posts/best-stealth-browsers),
[anti-detect tools compared](https://github.com/pim97/anti-detect-browser-tools-tech-comparison),
[Patchright best practice](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python),
[Camoufox](https://github.com/CloverLabsAI/camoufox), [curl_cffi](https://github.com/lexiforest/curl_cffi),
[ddgs](https://github.com/deedy5/ddgs), [Firecrawl proxies](https://docs.firecrawl.dev/advanced-scraping-guide).

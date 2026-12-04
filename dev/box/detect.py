"""Which bot protection answered, and did it block us (standard library).

verdict(status, headers, cookies, body) -> {"vendor": "cloudflare" | ... | None, "blocked": bool, "reason": str}

A protection vendor being present is not a block (most of the web sits behind Cloudflare). A block is: a challenge
or captcha page (a strong marker on a short page), a 401/403/429/503 from a protected site, or a near-empty page
with a block phrase in it.
Markers are matched case-insensitively; cookies by name prefix."""
import re

# vendor -> (header names, cookie name prefixes, strong body markers, weak body markers)
# strong: only a challenge / block page has them.  weak: ordinary protected pages load them too (a vendor script),
# so they mean a block only together with a block status.
VENDORS = {
    "cloudflare": (("cf-ray", "cf-mitigated", "cf-chl-bypass"), ("__cf_bm", "cf_clearance", "__cflb"),
                   ("<title>just a moment...</title>", "cf_chl_opt", "cf-browser-verification", "attention required! | cloudflare",
                    "enable javascript and cookies to continue", "cf-challenge-running", "why have i been blocked?"),
                   ("cdn-cgi/challenge-platform", "challenges.cloudflare.com")),
    "akamai": ((), ("_abck", "bm_sz", "ak_bmsc", "bm_sv", "akavpau"),
               ("/_sec/cp_challenge", "sec-if-cpt-container", "reference&#32;&#35;",
                # its "Access Denied" page as a browser renders it (Reference # in plain text) or a reader writes it
                "errors.edgesuite.net", "you don't have permission to access"), ("access denied</h1>",)),
    "datadome": (("x-datadome", "x-dd-b", "x-datadome-cid"), ("datadome",), ("captcha-delivery.com", "geo.captcha-delivery"), ("datadome",)),
    "perimeterx": (("x-px",), ("_px3", "_pxvid", "_pxhd", "pxcts", "_px2"),
                   ("px-captcha", "press & hold", "press &amp; hold", "access to this page has been denied"), ("perimeterx", "human challenge")),
    "kasada": (("x-kpsdk-ct", "x-kpsdk-cd", "x-kpsdk-c"), ("kp_uidz",), (), ("/ips.js", "kpsdk")),
    "imperva": (("x-iinfo", "x-cdn"), ("incap_ses_", "visid_incap_", "reese84", "nlbi_"),
                ("incapsula incident", "request unsuccessful. incapsula"), ("_incapsula_resource",)),
    "aws-waf": (("x-amzn-waf-action",), ("aws-waf-token",), (), ("awswaf", "challenge.js", "aws-waf-token")),
    "f5": ((), ("ts01", "tsbf"), ("the requested url was rejected. please consult with your administrator",), ()),
    "sucuri": (("x-sucuri-id", "x-sucuri-block"), ("sucuri_cloudproxy",), ("sucuri website firewall", "access denied - sucuri"), ()),
    "vercel": (("x-vercel-mitigated",), (), ("vercel security checkpoint",), ()),
}
CAPTCHA = ("g-recaptcha", "www.google.com/recaptcha", "h-captcha", "hcaptcha.com/1/api.js", "cf-turnstile", "arkoselabs", "funcaptcha",
           "geetest", "friendlycaptcha")
PHRASES = ("verify you are human", "verifying you are human", "unusual traffic from your computer", "are you a robot", "not a robot",
           "checking your browser", "checking if the site connection is secure", "please enable cookies", "access to this page has been denied",
           "request unsuccessful. incapsula", "pardon our interruption", "we've detected unusual activity", "bot detection",
           "please verify you are a human", "press and hold", "complete the security check",
           # Cloudflare's current interstitial (title "Just a moment..."), as HTML or as a reader's Markdown
           "just a moment...", "performing security verification", "verifies you are not a bot",
           "security service to protect against malicious bots", "enable javascript and cookies to continue",
           # Cloudflare block pages, also when a site styles them as its own ("Security Check - Indeed.com")
           "additional verification required", "ray id for this request", "sorry, you have been blocked",
           "attention required! | cloudflare",
           # Amazon CloudFront / AWS WAF block pages
           "the request could not be satisfied", "request blocked. we can't connect to the server")
BLOCK_STATUS = {401, 403, 405, 429, 503}


def _text_len(body):
    """visible text length, roughly: tags, scripts and styles out"""
    b = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", body or "")
    return len(re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", b)).strip())


def verdict(status, headers=None, cookies=None, body=""):
    h = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    names = [str(c).lower() for c in (cookies or [])]
    low = (body or "")[:300000].lower()
    vendor, strong, weak = None, None, None
    for name, (hs, cs, marks, soft) in VENDORS.items():
        hit = any(x in h for x in hs) or any(n.startswith(c) for n in names for c in cs)
        if name == "cloudflare" and h.get("server", "") == "cloudflare":
            hit = True
        if name == "akamai" and "akamaighost" in h.get("server", ""):
            hit = True
        mark = next((m for m in marks if m in low), None)
        soft_mark = next((m for m in soft if m in low), None)
        if mark and not strong:
            strong = (name, mark)
        if soft_mark and not weak:
            weak = (name, soft_mark)
        if (hit or mark or soft_mark) and not vendor:
            vendor = name
    if strong:
        vendor = strong[0]
    if h.get("cf-mitigated") == "challenge":
        return {"vendor": "cloudflare", "blocked": True, "reason": "cloudflare challenge (cf-mitigated)"}
    if h.get("x-vercel-mitigated") == "challenge":
        return {"vendor": "vercel", "blocked": True, "reason": "vercel challenge"}
    short = _text_len(body) < 1500
    captcha = next((c for c in CAPTCHA if c in low), None)
    phrase = next((p for p in PHRASES if p in low), None)
    if strong and (short or status in BLOCK_STATUS):
        return {"vendor": strong[0], "blocked": True, "reason": f"{strong[0]} challenge page ({strong[1]!r}, HTTP {status})"}
    if weak and status in BLOCK_STATUS:
        return {"vendor": weak[0], "blocked": True, "reason": f"{weak[0]} block (HTTP {status}, {weak[1]!r})"}
    if status in BLOCK_STATUS and (vendor or captcha or phrase or short):
        return {"vendor": vendor, "blocked": True, "reason": f"HTTP {status}" + (f" from {vendor}" if vendor else "")}
    if short and phrase:                       # a captcha widget alone may sit on an ordinary form: the words decide
        return {"vendor": vendor, "blocked": True, "reason": f"block page ({phrase!r}" + (f", {captcha!r})" if captcha else ")")}
    if status >= 400:
        return {"vendor": vendor, "blocked": status in BLOCK_STATUS, "reason": f"HTTP {status}"}
    return {"vendor": vendor, "blocked": False, "reason": "ok"}

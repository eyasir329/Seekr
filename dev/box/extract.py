"""A fetched page -> clean Markdown with its images kept (trafilatura, markdownify, lxml; pymupdf for PDF).

  html_to_page(html, url)   main content as Markdown (headings, lists, tables, links, ![alt](absolute url) images),
                            title / author / date / site / lead image, the list of content images, and the page's
                            structured data (JSON-LD, __NEXT_DATA__) when the visible text is thin (JavaScript apps)
  pdf_to_page(data, url)    text of every page of a PDF as Markdown
  feed_to_page(data, url)   an RSS / Atom feed: its items as a numbered list (title, link, date, source, summary)
  tweet_to_page(t, url)     one X post from FxTwitter's JSON: text, author, time, counts, quote, community note, media
The main-content extractor is trafilatura; when it finds too little, the page's <main>/<article>/<body> goes
through markdownify instead, with navigation, scripts and forms removed."""
import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import parse_qs, urljoin, urlsplit

MIN_TEXT = 400               # fewer characters of main text than this: try the fallbacks
MAX_STRUCTURED = 12000
IMG_MD = re.compile(r"!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
SKIP_IMG = re.compile(r"(?i)(sprite|pixel|spacer|blank\.gif|tracking|/ads?/|doubleclick|/icons?/|favicon|logo[^/]*\.svg|1x1|badge|avatar|emoji|gravatar)")


def _abs(base, u):
    u = (u or "").strip()
    if not u or u.startswith(("data:", "javascript:", "blob:", "#")):
        return ""
    try:
        u = urljoin(base, u)
    except ValueError:
        return ""
    return u if urlsplit(u).scheme in ("http", "https") else ""


def _best_src(img, base):
    """the largest candidate of srcset / data-src / src"""
    cands = []
    for attr in ("srcset", "data-srcset"):
        for part in (img.get(attr) or "").split(","):
            bits = part.strip().split()
            if bits:
                w = re.match(r"(\d+)[wx]", bits[1]) if len(bits) > 1 else None
                cands.append((int(w.group(1)) if w else 1, bits[0]))
    if cands:
        return _abs(base, max(cands)[1])
    for attr in ("data-src", "data-lazy-src", "data-original", "src"):
        if img.get(attr):
            return _abs(base, img.get(attr))
    return ""


def _small(img):
    for attr in ("width", "height"):
        v = re.match(r"\s*(\d+)", str(img.get(attr) or ""))
        if v and int(v.group(1)) < 64:
            return True
    return False


def page_images(tree, base, limit=60):
    """content images of the page, in order: [{"url", "alt"}]"""
    out, seen = [], set()
    for img in tree.iter("img"):
        u = _best_src(img, base)
        if not u or u in seen or _small(img) or SKIP_IMG.search(u) or u.lower().endswith(".svg"):
            continue
        seen.add(u)
        out.append({"url": u, "alt": (img.get("alt") or img.get("title") or "").strip()[:200]})
        if len(out) >= limit:
            break
    return out


def structured(tree):
    """JSON-LD objects and Next.js / Nuxt page data: what JavaScript apps render from"""
    found = []
    for s in tree.iter("script"):
        typ, sid, txt = (s.get("type") or "").lower(), s.get("id") or "", (s.text or "").strip()
        if not txt:
            continue
        if typ == "application/ld+json" or sid in ("__NEXT_DATA__", "__NUXT_DATA__"):
            try:
                found.append((sid or "json-ld", json.loads(txt)))
            except ValueError:
                continue
    return found


def _strings(obj, out, depth=0):
    """the readable text inside a JSON value (long strings only: ids and flags are noise)"""
    if depth > 12 or len(out) > 400:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and len(v) >= 40 and not v.startswith(("http", "/", "data:")) and " " in v:
                out.append(f"- **{k}**: {re.sub(r'<[^>]+>', ' ', v).strip()[:1500]}")
            else:
                _strings(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _strings(v, out, depth + 1)


def structured_markdown(items):
    parts = []
    for name, data in items:
        if name == "json-ld":
            for d in data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []:
                if isinstance(d, dict):
                    keep = {k: v for k, v in d.items() if k in ("@type", "name", "headline", "description", "articleBody", "author",
                                                                 "datePublished", "dateModified", "price", "offers", "aggregateRating",
                                                                 "brand", "sku", "address", "telephone", "openingHours", "recipeIngredient",
                                                                 "recipeInstructions", "text", "acceptedAnswer", "mainEntity")}
                    if keep:
                        parts.append("```json\n" + json.dumps(keep, ensure_ascii=False, indent=1)[:4000] + "\n```")
        else:
            lines = []
            _strings(data, lines)
            if lines:
                parts.append("\n".join(dict.fromkeys(lines)))
    return ("## Structured data on the page\n\n" + "\n\n".join(parts))[:MAX_STRUCTURED] if parts else ""


def _fallback_markdown(tree, base):
    from lxml import etree
    from markdownify import markdownify
    for bad in tree.xpath("//script|//style|//noscript|//nav|//footer|//header|//form|//iframe|//svg|//aside|"
                          "//*[@role='navigation' or @role='banner' or @aria-hidden='true']"):
        if bad.getparent() is not None:
            bad.getparent().remove(bad)
    for img in tree.iter("img"):                                   # lazy images: the real address into src
        src = _best_src(img, base)
        if src:
            img.set("src", src)
    for a in tree.iter("a"):
        if a.get("href"):
            a.set("href", _abs(base, a.get("href")) or a.get("href"))
    node = (tree.xpath("//main") or tree.xpath("//article") or tree.xpath("//*[@role='main']") or tree.xpath("//body") or [tree])[0]
    md = markdownify(etree.tostring(node, encoding="unicode"), heading_style="ATX", strip=["span"])
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def _looks_like_code(title):
    return len(title) > 300 or bool(re.search(r"\{\s*[\w-]+\s*:", title))      # CSS or JS ("{font-family:", "{x:")


def html_to_page(html, url):
    import lxml.html
    import trafilatura
    page = {"url": url, "title": "", "author": "", "date": "", "site": "", "lead_image": "", "markdown": "", "images": [], "extractor": ""}
    if not html or not html.strip():
        return page
    try:
        tree = lxml.html.fromstring(html)
    except Exception:
        return page
    meta = None
    try:
        meta = trafilatura.extract_metadata(html, default_url=url)
    except Exception:
        pass
    if meta:
        page.update(title=meta.title or "", author=meta.author or "", date=meta.date or "", site=meta.sitename or "",
                    lead_image=_abs(url, meta.image or ""))
    if not page["title"]:
        t = tree.findtext(".//title")
        page["title"] = (t or "").strip()
    md = ""
    try:
        md = trafilatura.extract(html, url=url, output_format="markdown", include_images=True, include_tables=True, include_links=True,
                                 include_formatting=True, favor_recall=True, deduplicate=True) or ""
        page["extractor"] = "trafilatura"
    except Exception:
        md = ""
    if len(md) < MIN_TEXT:
        try:
            fb = _fallback_markdown(lxml.html.fromstring(html), url)
            if len(fb) > len(md):
                md, page["extractor"] = fb, "markdownify"
        except Exception:
            pass
    if len(md) < MIN_TEXT * 3:
        extra = structured_markdown(structured(tree))
        if extra:
            md = (md + "\n\n" + extra).strip()
            page["extractor"] += "+structured"
    md = IMG_MD.sub(lambda m: f"![{m.group(1)}]({_abs(url, m.group(2)) or m.group(2)})", md)
    page["markdown"] = md
    if not page["title"] or _looks_like_code(page["title"]):   # e.g. CSS-in-JS text taken for a title on pages without <title>
        h = re.search(r"(?m)^#{1,3} +(.+)$", md)
        page["title"] = (h.group(1).strip() if h else "") or page["site"] or (urlsplit(url).hostname or url)
    imgs = page_images(tree, url)
    in_md = {u for _, u in IMG_MD.findall(md)}
    page["images"] = [i for i in imgs if i["url"] in in_md] + [i for i in imgs if i["url"] not in in_md]   # the article's own first
    if page["lead_image"] and page["lead_image"] not in {i["url"] for i in page["images"]}:
        page["images"].insert(0, {"url": page["lead_image"], "alt": page["title"]})
    return page


def pdf_to_page(data, url):
    import pymupdf
    page = {"url": url, "title": "", "author": "", "date": "", "site": urlsplit(url).hostname or "", "lead_image": "", "markdown": "",
            "images": [], "extractor": "pymupdf"}
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        m = doc.metadata or {}
        page.update(title=(m.get("title") or "").strip(), author=(m.get("author") or "").strip(), date=(m.get("creationDate") or "")[2:10])
        parts = []
        for i, p in enumerate(doc):
            if i >= 150:
                parts.append(f"\n_(PDF has {doc.page_count} pages; the first 150 are kept)_"); break
            txt = p.get_text("text").strip()
            if txt:
                parts.append(f"<!-- page {i + 1} -->\n{txt}")
        page["markdown"] = "\n\n".join(parts)
    if not page["title"]:
        first = next((l.strip() for l in page["markdown"].splitlines() if len(l.strip()) > 8 and not l.startswith("<!--")), "")
        page["title"] = first[:150] or url
    return page


def _tag(el):
    return el.tag.rsplit("}", 1)[-1].lower() if el is not None and isinstance(el.tag, str) else ""


def _plain(s):
    """feed text, which is often escaped HTML -> one line of plain text"""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


def _iso_date(s):
    s = (s or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    try:
        return parsedate_to_datetime(s).date().isoformat()          # RSS: "Thu, 04 Dec 2026 08:00:00 GMT"
    except (TypeError, ValueError, IndexError):
        return s[:40]


def feed_to_page(data, url):
    """an RSS or Atom feed -> page whose Markdown lists the items; None when the XML is not a feed. Entities are not
    resolved and nothing is loaded from the network, so a hostile feed cannot use XML-entity tricks."""
    from lxml import etree
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True, huge_tree=False)
    try:
        root = etree.fromstring(data if isinstance(data, bytes) else data.encode("utf-8"), parser)
    except etree.XMLSyntaxError:
        return None
    if _tag(root) not in ("rss", "feed", "rdf"):
        return None
    title, items = "", []
    for el in root.iter():
        name = _tag(el)
        if name == "title" and not title and _tag(el.getparent()) in ("channel", "feed"):
            title = _plain("".join(el.itertext()))
        if name not in ("item", "entry"):
            continue
        d = {}
        for c in el:
            n, text = _tag(c), _plain("".join(c.itertext()))
            if n == "link":
                href = c.get("href") or text
                if href and (c.get("rel") in (None, "alternate") or "link" not in d):
                    d["link"] = href
            elif n == "title":
                d["title"] = text
            elif n in ("pubdate", "published", "updated", "date") and text:
                d.setdefault("date", _iso_date(text))
            elif n in ("description", "summary", "content", "encoded") and text:
                d.setdefault("summary", text)
            elif n == "source" and text:
                d["source"] = text
        if "bing.com/news/apiclick" in d.get("link", ""):           # Bing News wraps the article address
            d["link"] = parse_qs(urlsplit(d["link"]).query).get("url", [d["link"]])[0]
        items.append(d)
    lines = [f"# {title or url}", "", f"_{len(items)} items in this feed._", ""]
    for i, d in enumerate(items[:300], 1):
        name = (d.get("title") or d.get("link") or "untitled").replace("[", "(").replace("]", ")")
        when = " · ".join(x for x in (d.get("date"), d.get("source")) if x)
        lines.append(f"{i}. **" + (f"[{name}]({d['link']})" if d.get("link") else name) + "**" + (f" — {when}" if when else ""))
        if d.get("summary") and d["summary"] != d.get("title"):
            lines.append(f"   {d['summary'][:400]}")
    dates = [d["date"] for d in items if re.match(r"\d{4}-\d{2}-\d{2}$", d.get("date") or "")]
    return {**html_to_page("", url), "title": title or url, "date": max(dates, default=""), "markdown": "\n".join(lines), "extractor": "feed"}


def tweet_to_page(t, url):
    """FxTwitter's JSON for one X post -> page fields"""
    a = t.get("author") or {}
    who = f"{a.get('name') or ''} (@{a.get('screen_name') or '?'})".strip()
    ts = t.get("created_timestamp")
    when = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else (t.get("created_at") or "")
    counts = " · ".join(f"{n:,} {k}" for k, n in (("replies", t.get("replies")), ("reposts", t.get("retweets")), ("quotes", t.get("quotes")),
                                                  ("likes", t.get("likes")), ("views", t.get("views"))) if isinstance(n, int))
    lines = [f"# {who} on X", "", t.get("text") or "", "", f"- Posted: {when}"] + ([f"- {counts}"] if counts else [])
    if t.get("replying_to"):
        lines.append(f"- In reply to @{t['replying_to']}")
    q = t.get("quote")
    if q:
        lines += ["", f"> Quoting @{(q.get('author') or {}).get('screen_name', '?')}: " + (q.get("text") or "").replace("\n", "\n> ")]
    note = t.get("community_note")
    if note:
        lines += ["", "**Community note:** " + str(note.get("text") if isinstance(note, dict) else note)]
    media, images = (t.get("media") or {}).get("all") or [], []
    for x in media:
        if x.get("type") in ("video", "gif") and x.get("url"):
            lines.append(f"- Video: {x['url']}")
        if x.get("thumbnail_url") or x.get("url"):
            images.append({"url": x.get("thumbnail_url") or x["url"], "alt": x.get("altText") or f"{x.get('type') or 'image'} from the post"})
    return {"title": f"{who}: {(t.get('text') or '')[:80]}", "author": who, "date": when[:10], "site": "X",
            "markdown": "\n".join(lines).strip(), "images": images, "extractor": "fxtwitter"}


def rewrite_images(md, mapping):
    """![alt](remote) -> ![alt](local) for the images that were downloaded (mapping: remote url -> local path)"""
    return IMG_MD.sub(lambda m: f"![{m.group(1)}]({mapping.get(m.group(2), m.group(2))})", md or "")

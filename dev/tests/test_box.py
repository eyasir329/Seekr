"""Offline tests of the box modules: no network, no GPU, no browser (network and model are faked).
python -m pytest -q dev/tests"""
import asyncio
import io
import json
import random
import time
import zipfile
from datetime import date, timedelta

import pytest

import detect
import extract
import fetch
import images
import research
import safety
import search


def run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------- safety
@pytest.mark.parametrize("url", ["http://127.0.0.1:8181/v1", "http://169.254.169.254/computeMetadata/v1/", "http://10.0.0.5/",
                                 "http://[::1]/", "http://[::ffff:127.0.0.1]/", "file:///etc/passwd", "ftp://example.com/",
                                 "http://localhost:8000/health", "http://metadata.google.internal/", "http://100.64.1.1/", "https:///x"])
def test_unsafe_urls_are_refused(url):
    with pytest.raises(safety.UnsafeURL):
        safety.check_url(url, resolve=False)


def test_public_urls_pass():
    assert safety.check_url("https://93.184.215.14/x", resolve=False)
    assert safety.check_url("https://example.com/a?b=c", resolve=False)


# ----------------------------------------------------------------- detect
CF_CHALLENGE = "<html><head><title>Just a moment...</title></head><body><script>window._cf_chl_opt={}</script></body></html>"


def test_cloudflare_challenge_is_a_block():
    v = detect.verdict(403, {"server": "cloudflare", "cf-ray": "x"}, ["__cf_bm"], CF_CHALLENGE)
    assert v["blocked"] and v["vendor"] == "cloudflare"


def test_cf_mitigated_header_is_a_block():
    assert detect.verdict(200, {"cf-mitigated": "challenge"}, [], "<html></html>")["blocked"]


def test_ordinary_cloudflare_page_with_its_script_is_not_a_block():
    body = "<html><body>" + "<p>Real article text about alpacas and their wool.</p>" * 80 + \
           '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></body></html>'
    v = detect.verdict(200, {"server": "cloudflare"}, ["__cf_bm"], body)
    assert not v["blocked"] and v["vendor"] == "cloudflare"


def test_short_page_with_turnstile_widget_but_no_block_words_is_not_a_block():
    body = '<html><body><h1>NOWSECURE</h1><div class="cf-turnstile"></div><script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script></body></html>'
    assert not detect.verdict(200, {"server": "cloudflare"}, [], body)["blocked"]


def test_datadome_403_is_a_block():
    v = detect.verdict(403, {"x-datadome": "protected"}, ["datadome"], "<html><script src='https://ct.captcha-delivery.com/c.js'></script></html>")
    assert v["blocked"] and v["vendor"] == "datadome"


def test_perimeterx_press_and_hold_page():
    body = "<html><body><div id='px-captcha'></div><p>Press &amp; Hold to confirm you are a human</p></body></html>"
    assert detect.verdict(200, {}, ["_pxvid"], body)["blocked"]


def test_generic_block_words_on_short_page():
    v = detect.verdict(200, {}, [], "<html><body>Please verify you are a human to continue.</body></html>")
    assert v["blocked"]


def test_plain_404_is_not_a_block_but_429_is():
    assert not detect.verdict(404, {}, [], "<html>" + "x " * 2000 + "</html>")["blocked"]
    assert detect.verdict(429, {}, [], "")["blocked"]


# ----------------------------------------------------------------- extract
ARTICLE = """<html><head><title>Alpacas - Example</title><meta property="og:image" content="/lead.jpg">
<meta name="author" content="Ana Lopez"></head><body><nav>Home | About</nav><article><h1>All about alpacas</h1>
<p>Alpacas are domesticated camelids from South America. They are kept in herds that graze on the level heights of the Andes
of southern Peru, western Bolivia, Ecuador and northern Chile at an altitude of 3,500 to 5,000 metres above sea level.</p>
<img src="/img/herd.jpg" alt="A herd of alpacas" width="800" height="500">
<img data-src="/img/lazy.png" src="data:image/gif;base64,R0lGOD" alt="Lazy loaded" width="640" height="480">
<img src="/icons/star.png" width="16" height="16" alt="star">
<p>Alpaca fleece is used for making knitted and woven items. More than 52 natural colours are recognised in Peru,
22 in Australia and 16 in the United States, and their wool has been traded for centuries.</p>
<table><tr><th>Country</th><th>Colours</th></tr><tr><td>Peru</td><td>52</td></tr><tr><td>Australia</td><td>22</td></tr></table>
</article><footer>Copyright</footer></body></html>"""


WORDS = "river stone market garden copper lantern meadow harbor violin quarry orchard glacier ember willow saddle marble".split()


def test_article_to_markdown_keeps_text_table_and_images():
    p = extract.html_to_page(ARTICLE, "https://ex.com/animals/alpaca")
    md = p["markdown"]
    assert "domesticated camelids" in md and "| Peru" in md
    urls = [i["url"] for i in p["images"]]
    assert "https://ex.com/img/herd.jpg" in urls and "https://ex.com/img/lazy.png" in urls
    assert not any("star.png" in u for u in urls)                    # 16 px icons are not content
    assert p["lead_image"] == "https://ex.com/lead.jpg"
    assert "Home | About" not in md


def test_js_app_page_falls_back_to_structured_data():
    html = """<html><head><title>Product</title><script type="application/ld+json">{"@type": "Product", "name": "Trail Shoe X",
    "description": "A lightweight trail running shoe with a rock plate.", "offers": {"price": "129.00", "priceCurrency": "USD"}}</script>
    <script id="__NEXT_DATA__" type="application/json">{"props": {"pageProps": {"review": {"body": "Great grip on wet rocks and very comfortable for long runs."}}}}</script>
    </head><body><div id="__next"></div></body></html>"""
    p = extract.html_to_page(html, "https://shop.example/p/1")
    assert "Trail Shoe X" in p["markdown"] and "129.00" in p["markdown"]
    assert "Great grip on wet rocks" in p["markdown"]
    assert "structured" in p["extractor"]


def test_rewrite_images_points_to_local_files():
    md = "text ![a](https://x.com/a.png) and ![b](https://x.com/b.png)"
    out = extract.rewrite_images(md, {"https://x.com/a.png": "images/1.png"})
    assert "![a](images/1.png)" in out and "![b](https://x.com/b.png)" in out


def test_js_shell_detection():
    shell = "<html><body><div id='root'></div><script>" + "var a=1;" * 500 + "</script></body></html>"
    assert fetch.looks_js_only(shell, {"markdown": ""})
    assert not fetch.looks_js_only(ARTICLE, extract.html_to_page(ARTICLE, "https://ex.com/a"))


# ----------------------------------------------------------------- search
def test_norm_url_ignores_tracking_and_www():
    assert search.norm_url("https://www.ex.com/a/?utm_source=x&id=3#top") == search.norm_url("https://ex.com/a?id=3")


def test_fusion_puts_pages_several_engines_found_first():
    a = [{"url": "https://a.com/1", "title": "A1"}, {"url": "https://b.com/", "title": "B"}]
    b = [{"url": "https://www.b.com", "title": "B again", "snippet": "about b"}, {"url": "https://c.com", "title": "C"}]
    out = search.fuse([("ddgs:bing", a), ("ddgs:google", b)], 10)
    assert out[0]["url"] == "https://b.com/" and out[0]["engines"] == ["ddgs:bing", "ddgs:google"]
    assert out[0]["snippet"] == "about b" and len(out) == 3


def test_search_survives_failing_engines(monkeypatch):
    def fake(backend, query, limit, recent, region):
        if backend == "google":
            raise RuntimeError("blocked")
        return [{"title": "T", "url": f"https://{backend}.example/{query}", "snippet": "s"}]
    monkeypatch.setattr(search, "_ddgs_text", fake)
    rows = run(search.search("x", limit=5, engines=["ddgs:bing", "ddgs:google"]))
    assert [r["engines"] for r in rows] == [["ddgs:bing"]]
    assert "blocked" in search.STATS["last_errors"]["ddgs:google"]


# ----------------------------------------------------------------- proxies
def test_proxy_pool_rests_and_bans_failing_proxies():
    pool = fetch.ProxyPool(["http://p1:1", "http://p2:2"])
    for _ in range(5):
        pool.report("http://p1:1", False)
    assert pool.p["http://p1:1"]["banned"]
    assert all(pool.pick() == "http://p2:2" for _ in range(20))
    pool.report("http://p2:2", True)
    assert pool.pick("http://p2:2") == "http://p2:2"


# ----------------------------------------------------------------- images
def png(w, h, color=(200, 30, 30)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def test_images_keeps_real_pictures_only(tmp_path, monkeypatch):
    data = {"https://x.com/big.png": png(400, 300), "https://x.com/same.png": png(400, 300), "https://x.com/icon.png": png(20, 20),
            "https://x.com/notimg.png": b"<html>nope</html>"}

    async def fake_get(url, profile="chrome", accept=None, referer=None, max_bytes=None, proxy=None):
        return 200, {"content-type": "image/png"}, [], data[url], url
    monkeypatch.setattr(fetch, "http_get", fake_get)
    monkeypatch.setattr(images.safety, "check_url", lambda u, resolve=True: u)
    got = run(images.download([{"url": u} for u in data], tmp_path, referer="https://x.com/page"))
    assert set(got) == {"https://x.com/big.png", "https://x.com/same.png"}
    assert got["https://x.com/big.png"] == got["https://x.com/same.png"]         # same bytes: one file
    assert len(list(tmp_path.iterdir())) == 1


# ----------------------------------------------------------------- research pipeline (fake search, fetch, model)
def test_parse_json_finds_the_value_inside_prose():
    assert research.parse_json('Sure! ```json\n["a b", "c]d"]\n``` done', list) == ["a b", "c]d"]
    assert research.parse_json('<think>[1]</think> {"enough": false, "queries": ["x"]}', dict) == {"enough": False, "queries": ["x"]}
    assert research.parse_json("no json here", list) is None


class FakeLLM:
    def __init__(self):
        self.calls, self.efforts, self.schemas = [], [], []

    async def chat(self, messages, max_tokens, temperature, effort=None, schema=None):
        text = messages[-1]["content"]
        self.calls.append(text[:40])
        self.schemas.append(schema)
        self.efforts.append(("chat", effort))
        if "plan web searches" in text:
            return '["alpaca wool prices", "alpaca farming peru"]', ""
        if "still missing" in text:
            return '{"enough": false, "queries": ["alpaca fleece colours"]}', ""
        if "Extract information" in text:
            return '{"colours": 52}', ""
        return "?", ""

    async def stream(self, messages, max_tokens, temperature, effort=None, budget=None):
        self.efforts.append(("stream", effort))
        self.written = messages[-1]["content"]
        yield "reasoning", "thinking..."
        for piece in ["Alpacas ", "are camelids [1]. ", "Fleece has 52 colours [2]."]:
            yield "content", piece
        yield "usage", {"usage": {"completion_tokens": 9}}


@pytest.fixture
def fake_web(monkeypatch):
    seen = {"search": [], "fetch": [], "recent": [], "news": []}

    async def fake_search(q, limit=8, recent=None, engines=None, region=None, fc_scrape=True):
        seen["search"].append(q)
        seen["recent"].append(recent)
        n = len(seen["search"])
        return [{"url": f"https://site{n}.example/{i}", "title": f"{q} page {i}", "snippet": "s", "engines": ["ddgs:bing"]} for i in range(3)]

    async def fake_fetch(url, methods=None, keep_html=False):
        seen["fetch"].append(url)
        if url.endswith("/2"):
            raise fetch.FetchError("every method failed: http: datadome challenge page", blocked=True)
        own = " ".join(random.Random(url).choices(WORDS, k=60))          # every page its own text, so none is a near-copy
        return {**extract.html_to_page(ARTICLE.replace("</article>", f"<p>{own}.</p></article>"), url),
                "method": "http", "attempts": [{"method": "http", "ok": True}], "seconds": 0.1}

    async def fake_news(q, limit=10, recent=None):
        seen["news"].append((q, recent))
        return [{"url": f"https://news{len(seen['news'])}.example/{i}", "title": f"{q} story {i}", "snippet": "n",
                 "date": date.today().isoformat() + "T08:00:00+00:00", "source": "Wire"} for i in range(2)]

    async def fake_download(imgs, folder, referer=None, limit=8, seen=None):
        folder.mkdir(parents=True, exist_ok=True)
        out = {}
        for i in imgs[:limit]:
            name = str(abs(hash(i["url"])))[:10] + ".png"
            (folder / name).write_bytes(b"png")
            out[i["url"]] = name
        return out
    monkeypatch.setattr(search, "search", fake_search)
    monkeypatch.setattr(search, "news", fake_news)
    monkeypatch.setattr(fetch, "fetch", fake_fetch)
    monkeypatch.setattr(images, "download", fake_download)
    return seen


def test_report_mode_writes_the_bundle(tmp_path, fake_web):
    llm, events = FakeLLM(), []

    async def emit(ev):
        events.append(ev)
    out = run(research.run({"question": "What should I know about alpaca wool?", "depth": 2, "max_pages": 6},
                           tmp_path / "job", llm.chat, llm.stream, emit))
    report = (tmp_path / "job" / "report.md").read_text()
    assert "Alpacas are camelids [1]" in report and "## Sources" in report and "## Figures" in report
    assert "(images/" in report and "Could not be read" in report
    assert fake_web["search"][:2] == ["alpaca wool prices", "alpaca farming peru"]
    assert "alpaca fleece colours" in fake_web["search"]                     # the gap round searched again
    srcs = sorted((tmp_path / "job" / "sources").iterdir())
    assert srcs and srcs[0].read_text().startswith("---\ntitle:")
    assert "../images/" in srcs[0].read_text()
    meta = json.loads((tmp_path / "job" / "meta.json").read_text())
    assert len(meta["rounds"]) == 2 and meta["failed"]
    assert out["pages"] == len(meta["pages"]) <= 6 and not meta["skipped"]           # distinct pages: none dropped as a copy
    assert "52 colours [2]" in report and "## Citation check" not in report          # a correct figure is not flagged
    assert llm.written.startswith("TASK: What should") and llm.written.endswith("alpaca wool?")  # the task around the sources
    kinds = {e["type"] for e in events}
    assert {"queries", "fetched", "failed", "sources", "delta"} <= kinds


def test_collect_mode_uses_no_model(tmp_path, fake_web):
    llm = FakeLLM()

    async def emit(ev):
        pass
    run(research.run({"question": "alpaca", "mode": "collect", "max_pages": 3, "images": False}, tmp_path / "c", llm.chat, llm.stream, emit))
    assert llm.calls == [] and fake_web["search"] == ["alpaca"]
    assert "### [1]" in (tmp_path / "c" / "report.md").read_text()
    assert not (tmp_path / "c" / "images").exists()


def test_extract_mode_writes_results_json(tmp_path, fake_web):
    llm = FakeLLM()

    async def emit(ev):
        pass
    run(research.run({"mode": "extract", "urls": ["https://a.example/1", "https://a.example/3"], "instruction": "How many colours?",
                      "schema": {"type": "object", "properties": {"colours": {"type": "integer"}}}},
                     tmp_path / "e", llm.chat, llm.stream, emit))
    res = json.loads((tmp_path / "e" / "results.json").read_text())
    assert [r["data"] for r in res] == [{"colours": 52}, {"colours": 52}]
    assert fake_web["search"] == []                                           # only the named pages


class Planner(FakeLLM):
    """a planner that answers with the JSON object its schema asks for"""
    def __init__(self, reply):
        super().__init__()
        self.reply = reply

    async def chat(self, messages, max_tokens, temperature, effort=None, schema=None):
        if "plan web searches" in messages[-1]["content"]:
            self.schemas.append(schema)
            return json.dumps(self.reply), ""
        return await super().chat(messages, max_tokens, temperature, effort, schema)


@pytest.mark.parametrize("question, reply, recent, news", [
    ("Who won the alpaca show?", {"queries": ["alpaca show winner"], "recent": "day", "news": True}, "day", True),
    # the word "today" is there, but the planner reads the question: not news, no freshness
    ("How do today's alpaca shears work?", {"queries": ["alpaca shears"], "recent": None, "news": False}, None, False),
    ("alpaca history", {"queries": ["alpaca history"], "recent": "year", "news": False}, None, False),   # "year" never narrows
])
def test_the_planner_decides_freshness_and_news_search(tmp_path, fake_web, question, reply, recent, news):
    llm = Planner(reply)

    async def emit(ev):
        pass
    run(research.run({"question": question, "depth": 1, "max_pages": 4, "images": False}, tmp_path / "j", llm.chat, llm.stream, emit))
    assert llm.schemas == [research.PLAN_SCHEMA]                             # the planner's answer is held to the schema
    assert fake_web["recent"] == [recent] and bool(fake_web["news"]) is news
    meta = json.loads((tmp_path / "j" / "meta.json").read_text())
    assert meta["intent"] == {"recent": recent, "recent_found_automatically": recent, "news_search": news}
    if news:                                                                 # news results are read too and keep their date
        assert any(p["url"].startswith("https://news1.example/") and p["date"] == date.today().isoformat() for p in meta["pages"])


def test_question_words_set_freshness_when_nothing_is_planned(tmp_path, fake_web):
    async def emit(ev):
        pass
    llm = FakeLLM()
    run(research.run({"question": "alpaca news this week", "mode": "collect", "max_pages": 2, "images": False}, tmp_path / "c",
                     llm.chat, llm.stream, emit))
    assert llm.calls == [] and fake_web["recent"] == ["week"] and fake_web["news"] == [("alpaca news this week", "week")]
    assert research.recency_hint("What is trending on X today?") == "day" and research.recency_hint("alpaca wool") is None
    assert research.similar("alpaca wool prices 2026", ["2026 alpaca wool prices"])      # gap queries: no reworded repeats
    assert not research.similar("alpaca fleece colours", ["alpaca wool prices"])
    assert research._str_list("one query") == ["one query"] and research._str_list(["a", " ", 3, None]) == ["a", "3"]


def test_one_site_cannot_fill_the_sources(tmp_path, fake_web):
    async def emit(ev):
        pass
    job = research.Job({"question": "q", "per_site": 2}, None, emit)
    found = [{"url": f"https://www.big.example/{i}"} for i in (0, 1, 3)] + [{"url": "https://news.big.example/4"}, {"url": "https://small.example/1"}]
    got = run(research.read_pages(job, found, 10))
    assert sorted(p["url"] for p in got) == ["https://small.example/1", "https://www.big.example/0", "https://www.big.example/1"]
    named = run(research.read_pages(job, [{"url": "https://www.big.example/5"}, {"url": "https://big.example/6"}], 2, named=True))
    assert len(named) == 2                                                   # pages you name are always read
    assert research.site_of("https://news.bbc.co.uk/x") == "bbc.co.uk" and research.site_of("https://finance.yahoo.com/q") == "yahoo.com"


def test_near_copies_and_stale_pages_are_dropped():
    def page(url, words, **kw):
        return {"url": url, "markdown": " ".join(random.Random(words).choices(WORDS, k=80)), **kw}
    old, new = (date.today() - timedelta(days=40)).isoformat(), date.today().isoformat()
    a, copy = page("a", 1, date=new), page("copy", 1)                        # same text: a syndicated copy
    today = date.today()
    misdated = {"url": "misdated", "date": old, "markdown": f"The hearing on {research.MONTHS[today.month - 1][:3]}. {today.day} ran long. " * 3}
    pages = [a, copy, page("old", 2, date=old), page("arch", 3, archived=True), page("b", 4, date=new), page("c", 5),
             page("mine", 1, named=True, date=old), misdated]
    keep, dropped = research.quality_filter(pages, "week")
    assert [p["url"] for p in keep] == ["a", "b", "c", "mine", "misdated"]          # its text names a date in the window
    assert {p["url"]: why.split(",")[0].split(" ")[0] for p, why in dropped} == {"copy": "a", "old": "dated", "arch": "an"}
    keep, _ = research.quality_filter(pages, None)                           # no freshness asked: old and archived pages stay
    assert [p["url"] for p in keep] == ["a", "old", "arch", "b", "c", "mine", "misdated"]
    keep, _ = research.quality_filter([page("old", 2, date=old), page("b", 4, date=new)], "day")
    assert len(keep) == 2                                                    # too few fresh pages: freshness is relaxed


def test_citation_check_removes_bad_numbers_and_flags_figures():
    sources = [{"n": 1, "url": "u1"}, {"n": 2, "url": "u2"}]
    pages = [{"url": "u1", "markdown": "Peru recognises 52 colours of fleece."}, {"url": "u2", "markdown": "Herds graze at 3,500 to 5,000 metres."}]
    body = ("Peru recognises 52 colours [1]. Herds graze at 3500 metres [1]. Prices rose 47% [2]. See also [9].\n"
            "Some graze at 5,000 metres. In 2026 they were counted. [2]")           # one citation after the paragraph covers it
    out, chk = research.check_citations(body, sources, pages)
    assert "See also." in out and "[9]" not in out and chk["citations_removed"] == [9]
    assert [x["figure"] for x in chk["figures_in_another_source"]] == ["3500"]
    assert [x["figure"] for x in chk["figures_in_no_source"]] == ["47"]
    assert chk["figures_checked"] == 4                                       # 52, 3500, 47, 5000 (years are left out)
    note = research.citation_note(chk)
    assert note.startswith("## Citation check") and "**47**" in note and "[9]" in note
    assert research.citation_note(research.check_citations("Fine [1].", sources, pages)[1]) == ""


def test_akamai_access_denied_page_is_a_block():
    page = ("# Access Denied\nYou don't have permission to access \"http://news.example/story\" on this server.\n"
            "Reference #18.53f2e17.1796340818.6ddbc31 https://errors.edgesuite.net/18.53f2e17.1796340818.6ddbc31")
    v = detect.verdict(200, {}, [], page)
    assert v["blocked"] and v["vendor"] == "akamai"


# ----------------------------------------------------------------- the API (fake model, fake web)
@pytest.fixture
def client(fake_web, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import server
    llm = FakeLLM()
    monkeypatch.setattr(server, "llm_chat", lambda messages, max_tokens=1024, temperature=0.2, effort=None, budget=None, schema=None: llm.chat(messages, max_tokens, temperature, effort, schema))
    monkeypatch.setattr(server, "llm_stream", llm.stream)
    monkeypatch.setattr(server, "EFFORT", {"plan": "low", "extract": "low", "answer": "medium", "report": "medium", "chat": "medium"})
    server.TEST_LLM = llm
    monkeypatch.setattr(server, "JOBS_DIR", tmp_path / "jobs")
    server.JOBS.clear()
    server._job_slots = None
    with TestClient(server.app) as c:
        c.headers["Authorization"] = "Bearer " + server.TOKEN
        yield c


def sse_events(resp):
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


def test_token_is_required(client):
    assert client.get("/jobs", headers={"Authorization": "Bearer wrong-token-xxxxxxxx"}).status_code == 401
    assert client.get("/ping", headers={}).text == "ok"


def test_research_stream_then_bundle(client):
    r = client.post("/research", json={"question": "alpaca wool", "depth": 1, "max_pages": 3, "stream": True})
    evs = sse_events(r)
    assert evs[0]["type"] == "job" and evs[-1]["type"] == "done"
    job = evs[0]["job"]
    z = client.get(f"/jobs/{job}/bundle")
    assert z.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert "report.md" in names and "meta.json" in names and any(n.startswith("sources/") for n in names)
    assert client.get(f"/jobs/{job}").json()["status"] == "done"
    assert client.get(f"/jobs/{job}/events?since=2").text.count("data:") == len(evs) - 1 - 2


def test_research_rejects_a_bad_mode(client):
    assert client.post("/research", json={"question": "x", "mode": "nonsense"}).status_code == 400


def test_ask_answers_with_sources(client):
    r = client.post("/ask", json={"question": "alpaca wool?", "stream": True})
    evs = sse_events(r)
    srcs = next(e for e in evs if e["type"] == "sources")["sources"]
    assert srcs and srcs[0]["method"] == "http"
    assert "".join(e["text"] for e in evs if e["type"] == "delta").startswith("Alpacas")
    import server
    assert server.TEST_LLM.schemas[0]["type"] == "array"                    # the quick planner's JSON is held to a schema too
    w = server.TEST_LLM.written                                             # the question before and after the sources
    assert w.startswith("QUESTION: alpaca wool?") and w.endswith("QUESTION: alpaca wool?") and "SOURCES:" in w


def test_fetch_route_refuses_private_addresses(client, monkeypatch):
    import server

    async def real_check(url, methods=None, keep_html=False):
        safety.check_url(url, resolve=False)
        return {}
    monkeypatch.setattr(server.fx, "fetch", real_check)
    r = client.post("/fetch", json={"url": "http://169.254.169.254/latest/meta-data"})
    assert r.status_code == 200 and json.loads(r.text)["error"]["code"] == 400


def test_extract_route(client):
    r = client.post("/extract", json={"urls": ["https://a.example/1"], "instruction": "colours?", "schema": {"type": "object"}})
    assert json.loads(r.text)["results"][0]["data"] == {"colours": 52}


def test_unreachable_site_skips_the_browsers(monkeypatch):
    calls = []

    async def dead(url):
        calls.append("http")
        raise fetch.FetchError("Timeout: curl: (28) Operation too slow", unreachable=True)

    async def browser(url):
        calls.append("browser")
        raise AssertionError("must not be tried")

    async def archive(url):
        calls.append("archive")
        return {**extract.html_to_page(ARTICLE, url), "status": 200, "vendor": None, "final_url": url, "archived": "2025-01-01"}
    monkeypatch.setattr(fetch, "METHODS", {"http": dead, "browser": browser, "camoufox": browser, "archive": archive})
    monkeypatch.setattr(fetch.safety, "check_url", lambda u, resolve=True: u)
    p = run(fetch.fetch("https://dead.example/x", methods=["http", "browser", "camoufox", "archive"]))
    assert calls == ["http", "archive"] and p["method"] == "archive"
    assert [a["reason"].startswith("skipped") for a in p["attempts"]] == [False, True, True, False]


def test_named_urls_beside_a_question_are_read_and_searched(tmp_path, fake_web):
    llm = FakeLLM()

    async def emit(ev):
        pass
    run(research.run({"question": "alpaca colours", "urls": ["https://named.example/1"], "mode": "collect", "images": False},
                     tmp_path / "a", llm.chat, llm.stream, emit))
    assert fake_web["fetch"][0] == "https://named.example/1" and fake_web["search"] == ["alpaca colours"]
    fake_web["search"].clear(); fake_web["fetch"].clear()
    run(research.run({"question": "summarize https://inline.example/1", "mode": "collect", "images": False},
                     tmp_path / "b", llm.chat, llm.stream, emit))
    assert fake_web["fetch"] == ["https://inline.example/1"] and fake_web["search"] == []


def test_search_retries_once_when_every_engine_is_empty(monkeypatch):
    calls = []

    def flaky(backend, query, limit, recent, region):
        calls.append(backend)
        if len(calls) == 1:
            raise RuntimeError("No results found.")
        return [{"title": "T", "url": "https://ok.example/", "snippet": ""}]
    monkeypatch.setattr(search, "_ddgs_text", flaky)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(search.asyncio, "sleep", lambda s: real_sleep(0))
    assert [r["url"] for r in run(search.search("x", engines=["ddgs:bing"]))] == ["https://ok.example/"]
    assert calls == ["bing", "bing"]


def test_reasoning_effort_follows_the_task(client):
    import server
    llm = server.TEST_LLM
    sse_events(client.post("/research", json={"question": "alpaca wool", "depth": 1, "max_pages": 2, "stream": True}))
    assert ("chat", "low") in llm.efforts and ("stream", "medium") in llm.efforts


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Alpaca Daily</title>
<item><title>Alpaca prices climb</title><link>https://www.bing.com/news/apiclick.aspx?ref=1&amp;url=https%3a%2f%2fwire.example%2fprices&amp;c=9</link>
<pubDate>Thu, 04 Dec 2026 08:00:00 GMT</pubDate><description>&lt;p&gt;Fleece up &lt;b&gt;12%&lt;/b&gt;&lt;/p&gt;</description><source>Wire</source></item>
<item><title>Shearing season [live]</title><link>https://farm.example/shear</link><pubDate>Wed, 03 Dec 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""
ATOM = b"""<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>llama.cpp releases</title>
<entry><title>b12952</title><link rel="replies" href="https://gh.example/r/comments"/><link rel="alternate" href="https://gh.example/r/b12952"/>
<updated>2026-12-02T09:00:00Z</updated><content type="html">&lt;p&gt;server: reasoning budget&lt;/p&gt;</content></entry></feed>"""


def test_feeds_become_readable_lists():
    p = fetch.to_page(RSS, {"content-type": "application/rss+xml; charset=utf-8"}, "https://wire.example/rss")
    assert p["extractor"] == "feed" and p["title"] == "Alpaca Daily" and p["date"] == "2026-12-04"
    assert "1. **[Alpaca prices climb](https://wire.example/prices)** — 2026-12-04 · Wire" in p["markdown"]   # Bing's wrapper removed
    assert "Fleece up 12%" in p["markdown"] and "(live)" in p["markdown"] and "_2 items in this feed._" in p["markdown"]
    a = fetch.to_page(ATOM, {"content-type": "application/atom+xml"}, "https://gh.example/r.atom")
    assert "[b12952](https://gh.example/r/b12952)** — 2026-12-02" in a["markdown"] and "server: reasoning budget" in a["markdown"]
    x = fetch.to_page(b"<?xml version='1.0'?><note><to>A</to></note>", {"content-type": "text/xml"}, "https://n.example/x")
    assert x["extractor"] != "feed"                                          # XML that is not a feed is not forced into a list
    evil = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss><channel><title>&x;</title></channel></rss>'
    assert "root:" not in fetch.to_page(evil, {"content-type": "application/rss+xml"}, "https://e.example/f")["markdown"]


def test_x_posts_are_read_through_fxtwitter_first(monkeypatch):
    t = {"text": "just setting up my twttr", "created_timestamp": 1142974214, "replies": 19262, "retweets": 126180, "likes": 325621,
         "views": None, "url": "https://x.com/jack/status/20", "author": {"name": "jack", "screen_name": "jack"},
         "quote": {"text": "hello", "author": {"screen_name": "biz"}}, "media": {"all": [{"type": "photo", "url": "https://pbs.example/a.jpg"}]}}
    page = extract.tweet_to_page(t, "https://x.com/jack/status/20")
    assert page["date"] == "2006-03-21" and "19,262 replies · 126,180 reposts · 325,621 likes" in page["markdown"]
    assert "> Quoting @biz: hello" in page["markdown"] and page["images"][0]["url"] == "https://pbs.example/a.jpg"
    tried = []

    def method(name):
        async def m(url):
            tried.append(name)
            return {**extract.html_to_page(ARTICLE, url), "status": 200, "vendor": None, "final_url": url}
        return m
    monkeypatch.setattr(fetch, "METHODS", {k: method(k) for k in ("http", "browser", "fxtwitter")})
    monkeypatch.setattr(fetch, "available", lambda: ["http", "browser"])
    monkeypatch.setattr(fetch.safety, "check_url", lambda u, resolve=True: u)
    assert run(fetch.fetch("https://twitter.com/jack/status/20?s=46"))["method"] == "fxtwitter"
    assert run(fetch.fetch("https://x.com/jack"))["method"] == "http" and tried == ["fxtwitter", "http"]   # a profile: the ladder


def test_a_remembered_method_expires(monkeypatch):
    tried = []

    def method(name):
        async def m(url):
            tried.append(name)
            return {**extract.html_to_page(ARTICLE, url), "status": 200, "vendor": None, "final_url": url}
        return m
    monkeypatch.setattr(fetch, "METHODS", {k: method(k) for k in ("http", "camoufox")})
    monkeypatch.setattr(fetch, "available", lambda: ["http", "camoufox"])
    monkeypatch.setattr(fetch.safety, "check_url", lambda u, resolve=True: u)
    h = fetch.host("https://wiki.example/a")
    h.worked("camoufox")
    run(fetch.fetch("https://wiki.example/a"))
    h.best_at -= fetch.CFG["remember_s"] + 1                                # 15 minutes later
    run(fetch.fetch("https://wiki.example/b"))
    assert tried == ["camoufox", "http"] and h.best == "http"


def test_short_live_page_beats_the_archive_and_archive_is_not_remembered(monkeypatch):
    tiny = "<html><head><title>NOWSECURE</title></head><body><h1>NOWSECURE</h1><h3>by nodriver</h3></body></html>"

    async def blocked(url):
        raise fetch.FetchError("cloudflare challenge page", 403, blocked=True)

    async def browser(url):
        return {**extract.html_to_page(tiny, url), "status": 200, "vendor": None, "final_url": url}

    async def archive(url):                                  # like m_archive: its note makes the markdown longer than 80
        return {**extract.html_to_page(tiny, url), "status": 200, "vendor": None, "final_url": url, "archived": "2025-01-01",
            "markdown": "> _Archived copy from 2025-01-01 (web.archive.org): the live page could not be read._\n\n"
                        + extract.html_to_page(tiny, url)["markdown"]}
    monkeypatch.setattr(fetch, "METHODS", {"http": blocked, "browser": browser, "archive": archive})
    monkeypatch.setattr(fetch.safety, "check_url", lambda u, resolve=True: u)
    p = run(fetch.fetch("https://tiny.example/", methods=["http", "browser", "archive"]))
    assert p["method"] == "browser" and fetch.HOSTS["tiny.example"].best == "browser"

    monkeypatch.setattr(fetch, "METHODS", {"http": blocked, "browser": blocked, "archive": archive})
    big = "https://old.example/"
    monkeypatch.setattr(fetch, "available", lambda: ["http", "browser", "archive"])

    async def archive_big(url):
        return {**extract.html_to_page(ARTICLE, url), "status": 200, "vendor": None, "final_url": url, "archived": "2025-01-01"}
    fetch.METHODS["archive"] = archive_big
    assert run(fetch.fetch(big))["method"] == "archive"
    assert fetch.HOSTS["old.example"].best is None          # next time the live methods are tried first again


def test_cloudflare_just_a_moment_page_as_markdown_is_blocked():
    md = ("Just a moment...\n![Image 1: logo](blob:http://localhost/a0b5)\n\nwww.indeed.com\n--------------\n\n"
          "Performing security verification\n\nThis website uses a security service to protect against malicious bots.")
    assert detect.verdict(200, {}, [], md)["blocked"]
    styled = ("Security Check - Indeed.com\n[Find jobs](https://www.indeed.com/)\n# Additional Verification Required\n\n"
              "Your Ray ID for this request is a643f7437d9555d0\n[Return home](https://www.indeed.com/)")
    assert detect.verdict(200, {}, [], styled)["blocked"]


def test_a_css_title_falls_back_to_the_first_heading():
    html = ("<html><head></head><body><style>.css-1j3{font-family:'Indeed Sans';color:var(--x)}</style><main><h2>Indeed</h2>"
            + "<p>Career guide articles about finding a job, resumes, interviews and pay. </p>" * 20 + "</main></body></html>")
    p = extract.html_to_page(html, "https://www.indeed.com/career-advice")
    assert not extract._looks_like_code(p["title"]) and p["title"]
    assert extract._looks_like_code(".css-1j3etp1{font-family:'Indeed Sans'") and not extract._looks_like_code("C# in depth; a review: part {2}")


def test_a_report_cut_by_the_token_limit_says_so(tmp_path):
    async def cut_stream(messages, max_tokens, temperature):
        yield "reasoning", "long thinking..."
        yield "content", "## CPU and perf"
        yield "usage", {"usage": {"completion_tokens": max_tokens}, "finish_reason": "length"}
    events = []

    async def emit(ev):
        events.append(ev)
    job = research.Job({"question": "pi 5 vs pi 4", "report_max_tokens": 100}, tmp_path, emit)
    body, usage = run(research.write_report(job, cut_stream, "report", "[1] x"))
    assert body.startswith("## CPU and perf") and "limit of 100 tokens" in body and usage["finish_reason"] == "length"


def test_requests_wait_instead_of_overflowing_the_shared_context(monkeypatch):
    import server
    monkeypatch.setattr(server, "BACKENDS", ["b"]); monkeypatch.setattr(server, "INFLIGHT", {"b": 0})
    monkeypatch.setattr(server, "RESERVED", {"b": 0}); monkeypatch.setattr(server, "POOL", 1000)
    monkeypatch.setattr(server, "_pool_cond", None)
    order = []

    async def req(name, need, hold):
        async with server.backend(need):
            order.append(name + "+")
            await asyncio.sleep(hold)
            order.append(name + "-")

    async def main():
        await asyncio.gather(req("big", 800, 0.05), req("small", 100, 0.01), req("next", 600, 0.01))
    run(main())
    assert order.index("next+") > order.index("big-")         # 800 + 600 > 1000: waited for the big one
    assert order.index("small+") < order.index("big-")        # 800 + 100 fits: ran beside it
    assert server.RESERVED["b"] == 0 and server.INFLIGHT["b"] == 0
    assert server.need_tokens([{"role": "user", "content": "x" * 2500}], 100) == 1000 + 8 + 100
    assert server.need_tokens([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:..."}}]}], 0) >= 1500


def test_thinking_budget_reaches_llama_server_and_cloudfront_page_is_a_block():
    import server
    b = server.think_fields({}, "low", 4000)
    assert b["reasoning_effort"] == "low" and b["reasoning_budget_tokens"] == 4000 and b["reasoning_budget_message"]
    assert server.think_fields({}, None, None) == {}
    page = ("# 403 ERROR\n## The request could not be satisfied.\nRequest blocked.\nWe can't connect to the server for this app "
            "or website at this time.\nGenerated by cloudfront (CloudFront)")
    assert detect.verdict(200, {}, [], page)["blocked"]


def test_schema_reaches_llama_server_and_a_refused_schema_is_dropped(monkeypatch):
    import contextlib
    import server
    sent = []

    class Reply:
        def __init__(self, code):
            self.status_code, self.text = code, "unsupported schema"

        def json(self):
            return {"choices": [{"message": {"content": '{"queries": ["x"]}', "reasoning_content": "hm"}}]}

    class Http:
        async def post(self, url, json):
            sent.append(json.copy())
            return Reply(400 if "response_format" in json else 200)
    monkeypatch.setattr(server, "http", lambda: Http())
    monkeypatch.setattr(server, "backend", lambda need=0: contextlib.nullcontext("http://llm"))
    out = run(server.llm_chat([{"role": "user", "content": "plan"}], schema=research.PLAN_SCHEMA))
    assert sent[0]["response_format"]["json_schema"]["schema"] is research.PLAN_SCHEMA
    assert "response_format" not in sent[1] and out[0] == '{"queries": ["x"]}'


def test_an_engine_that_keeps_missing_is_rested(monkeypatch):
    asked = []

    def fake_text(backend, query, limit, recent, region):
        asked.append(backend)
        return [] if backend == "brave" else [{"title": "t", "url": f"https://{backend}.example/{query}", "snippet": ""}]
    monkeypatch.setattr(search, "_ddgs_text", fake_text)
    monkeypatch.setitem(search.CFG, "engines", ["ddgs:bing", "ddgs:brave"])
    monkeypatch.setattr(search, "MISSES", {})
    monkeypatch.setitem(search.STATS, "resting", {})
    for i in range(5):
        run(search.search(f"q{i}"))
    assert asked.count("bing") == 5 and asked.count("brave") == 3          # three misses running: rested
    assert search.engines_on(["ddgs:brave"]) == ["ddgs:brave"]              # a request that names it still gets it
    search.STATS["resting"]["ddgs:brave"] = time.time() - 1                 # the rest is over: asked again, missed, rested again
    run(search.search("q5"))
    assert asked.count("brave") == 4 and search.STATS["resting"]["ddgs:brave"] > time.time()


def test_health_reports_gpu_memory(monkeypatch):
    import server

    class Proc:
        async def communicate(self):
            return b"0, Tesla T4, 14100, 15360, 87\n1, Tesla T4, 13020, 15360, 12\n", b""

    async def smi(*args, **kw):
        return Proc()

    async def no_smi(*args, **kw):
        raise FileNotFoundError("nvidia-smi")
    monkeypatch.setattr(server.asyncio, "create_subprocess_exec", smi)
    assert run(server.gpu_memory()) == [{"gpu": 0, "name": "Tesla T4", "used_mib": 14100, "total_mib": 15360, "busy_pct": 87},
                                        {"gpu": 1, "name": "Tesla T4", "used_mib": 13020, "total_mib": 15360, "busy_pct": 12}]
    monkeypatch.setattr(server.asyncio, "create_subprocess_exec", no_smi)
    assert run(server.gpu_memory()) == []


def test_an_agent_stuck_on_one_tool_call_loses_that_tool_for_a_turn():
    import server
    tools = [{"type": "function", "function": {"name": n, "parameters": {}}} for n in ("run_tests", "write_file")]

    def body(results):
        msgs = [{"role": "user", "content": "fix the bug"}]
        for i, r in enumerate(results):
            msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}", "type": "function",
                      "function": {"name": "run_tests", "arguments": "{}"}}]}, {"role": "tool", "tool_call_id": f"c{i}", "content": r}]
        return {"messages": msgs, "tools": list(tools), "tool_choice": {"type": "function", "function": {"name": "run_tests"}}}
    b = body(["1 failed", "1 failed"])
    assert server.loop_guard(b) is None and len(b["tools"]) == 2              # twice: not stuck yet
    b = body(["1 failed", "1 failed", "1 failed"])
    assert server.loop_guard(b) == "run_tests" and [t["function"]["name"] for t in b["tools"]] == ["write_file"]
    assert b["tool_choice"] == "auto"
    b = body(["1 failed", "2 failed", "1 failed"])
    assert server.loop_guard(b) is None                                      # the result changes in between: progress, maybe
    b = body(["1 failed"] * 3)
    b["tools"] = tools[:1]
    assert server.loop_guard(b) is None and b["tools"] == tools[:1]          # never left with no tools at all


def test_chat_with_no_messages_is_refused(client):
    r = client.post("/v1/chat/completions", json={"model": "x", "messages": []})
    assert r.status_code == 400 and "empty" in r.json()["detail"]


def test_client_and_box_carry_the_newest_release_number():
    import re
    from pathlib import Path

    import server
    root = Path(__file__).resolve().parents[2]
    newest = re.search(r"^## (\d+\.\d+\.\d+) ", (root / "CHANGELOG.md").read_text(encoding="utf-8"), re.M).group(1)
    client = re.search(r'^__version__ = "([^"]+)"', (root / "box_client.py").read_text(encoding="utf-8"), re.M).group(1)
    cited = re.search(r'^version: "([^"]+)"', (root / "CITATION.cff").read_text(encoding="utf-8"), re.M).group(1)
    assert server.VERSION == client == cited == newest

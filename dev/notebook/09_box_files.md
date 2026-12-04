## 5. Box files (these cells only write files)
| File | What it does |
|---|---|
| `safety.py` | only public `http(s)` addresses are fetched (no metadata service, no localhost), every redirect hop checked |
| `detect.py` | which bot protection answered (Cloudflare, Akamai, DataDome, PerimeterX, Kasada, Imperva, AWS WAF ...) and whether it blocked |
| `extract.py` | HTML / PDF to clean Markdown with images, tables and links; structured data (JSON-LD, `__NEXT_DATA__`) for JavaScript apps |
| `websearch.py` | Firecrawl search / scrape, and the ranked, numbered `[n]` passages the model reads |
| `fetch.py` | the anti-bot ladder: browser-grade HTTP, Patchright Chrome, Camoufox, Firecrawl, reader, archive; proxies, pacing, cookie reuse |
| `search.py` | several search engines at once, merged by rank |
| `images.py` | downloads the pages' pictures (real images only, deduplicated) |
| `research.py` | the research pipeline: plan, search, read, find gaps, search again, write the cited report and the bundle |
| `server.py` | the API: `/ask`, `/research` jobs, `/fetch`, `/search`, `/extract`, the OpenAI-compatible route, the token check |

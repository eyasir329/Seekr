# Architecture

```
PC                                   Kaggle VM (2 × T4, the notebook)
──                                   ────────────────────────────────
box_client.py ──HTTPS──▶ Cloudflare quick tunnel ──▶ uvicorn: server.py (token check)
  (stdlib only)                                          │
                                                         ├── llm_chat / llm_stream ──▶ llama-server :8181 (Inkling 2 Mini IQ4_NL, both GPUs)
                                                         ├── research.py   plan → search → read → gaps → write → bundle
                                                         │     ├── search.py   ddgs engines ‖ SearXNG ‖ Firecrawl  → RRF merge
                                                         │     ├── fetch.py    http → browser → camoufox → firecrawl → reader → archive
                                                         │     │     ├── detect.py   blocked?  which vendor?
                                                         │     │     ├── safety.py   public addresses only, every hop
                                                         │     │     └── extract.py  HTML / PDF → Markdown + images + metadata
                                                         │     ├── images.py   download, verify, dedupe pictures
                                                         │     └── websearch.py  BM25 passages → numbered [n] context (and Firecrawl client)
                                                         └── jobs: queue (MAX_JOBS at once), events (SSE, resumable), .zip bundles
                                        Xvfb :99  ◀── headed Chrome (Patchright) and Camoufox
```

## The notebook

[`seekr.ipynb`](../seekr.ipynb) is **generated**: `python dev/build_nb.py` assembles it from
`dev/notebook/NN_*.md|py` (one cell each, in order) and the box modules `dev/box/*.py` (each written to disk on Kaggle by a
`%%writefile` cell after `09_box_files.md`). Edit the sources, never the notebook; CI fails if they differ.

| Cell | Does |
|---|---|
| `02_config.py` | every setting (model, GPUs, search engines, fetch ladder, research defaults) |
| `04_preflight.py` | secrets, GPUs |
| `06_install.py` | pip packages; starts a thread that installs Xvfb, Chrome (via Patchright) and Camoufox |
| `08_model.py` | picks the biggest GGUF quant that fits, downloads it while fetching llama.cpp's CUDA build |
| `11_start.py` | starts llama-server(s) and tests them (arithmetic, a 12k-token needle, speed); waits for the browsers; starts Xvfb and the API; self-tests search and each fetch method |
| `13_tunnel.py` | Cloudflare quick tunnel; announces the signed address on ntfy.sh; prints BOX READY |
| `15_serve.py` | watchdog: restarts the API, model servers, Xvfb or tunnel if they die; idle stop (not while jobs run) |

## The modules

| Module | Responsibility | Depends on |
|---|---|---|
| `safety.py` | URL check: scheme, host, DNS → public addresses only | stdlib |
| `detect.py` | `verdict(status, headers, cookies, body)` → vendor, blocked, reason | stdlib |
| `extract.py` | `html_to_page`, `pdf_to_page`, `feed_to_page` (RSS/Atom), `tweet_to_page` (FxTwitter JSON), image lists, structured-data fallback, image link rewriting | trafilatura, markdownify, lxml, pymupdf |
| `websearch.py` | Firecrawl client with disk cache; passage ranking (BM25) and the `[n]` context | httpx |
| `fetch.py` | the ladder, per-site state (pacing, cookies, best method for 15 min), proxy pool, shared browsers, X posts via FxTwitter | curl_cffi, patchright, camoufox |
| `search.py` | engines in parallel, reciprocal rank fusion, resting engines that keep missing, image and news search | ddgs, httpx |
| `images.py` | download with referer, verify with Pillow, size filter, content-hash dedupe | curl_cffi (via fetch), Pillow |
| `research.py` | the pipeline and the bundle: schema-held planning (queries, freshness, news), web + news search, per-site cap, near-copy and freshness filter, citation check; the model is passed in as two functions | all of the above |
| `server.py` | FastAPI routes, auth, llama-server balancing, think/answer splitting, jobs, SSE, keep-alive | all of the above |

Design rules kept throughout:

- **The model is a parameter.** `research.run(spec, folder, llm, llm_stream, emit)` gets the model as two functions, so
  tests and `dev/e2e_live.py` run the whole pipeline with a fake one.
- **Events, not polling.** Everything long emits events (`status`, `queries`, `results`, `fetching`, `fetched`, `failed`,
  `sources`, `reasoning`, `delta`, `done`, `error`). A job keeps all its events, so a client that reconnects asks for
  `?since=n` and misses nothing.
- **Cloudflare's 100-second idle cut.** Streams send a comment every 15 s; long JSON answers send leading spaces (valid
  JSON whitespace) until the result is ready.
- **One browser per kind, a few tabs.** Browsers start on first use and are shared; a crashed one is restarted on the
  next request.
- **Untrusted page text.** Pages go to the model inside clearly delimited blocks; the extraction prompt says to ignore
  instructions inside them; the report prompt allows citing only the given numbers.
- **The model's JSON is held to a schema.** Planning, gap checks and extraction send `response_format` with a JSON
  schema, which llama.cpp turns into a grammar for the text after the thinking. A small model then cannot break the
  JSON. A schema llama.cpp refuses is dropped, and the request is asked once more without it.
- **Checks without the model.** Near-copies (5-word shingles, Jaccard ≥ 0.8), freshness, the per-site cap and the
  citation check are plain code: cheap, testable, and the same every run.

## Tests

| File | Runs | Needs |
|---|---|---|
| `dev/tests/test_box.py` | safety, detection, extraction (pages, feeds, X posts), fusion, engine resting, proxy pool, image filter, the research pipeline (4 modes, planner intent, per-site cap, near-copies, freshness, citation check), the API routes, schema fallback, agent loop guard | nothing (fakes) |
| `dev/e2e_box.py` | this folder's research pipeline with the running box's model, search, news and fetch: try a pipeline change before importing the new notebook | a running box |
| `dev/e2e_live.py` | the API + client against the real web with `dev/fake_llm.py` as the model | internet, box packages |
| `dev/live_check.py` | each engine and fetch method against real protected sites | internet, box packages, browsers |
| `dev/live_suite.py` | 66 cases against your running box: chat, vision, ask, search, fetch, URL safety, extract, jobs, load, long context | a running box |
| `dev/agent_check.py` | the model as a subagent through any OpenAI endpoint (default: `box_client.py proxy`): tool calls, fixing code until tests pass, web research, data questions with Python; every result checked independently | a running box + the proxy |

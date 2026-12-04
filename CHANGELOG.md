# Changelog

All notable changes to Seekr. Versions follow [semantic versioning](https://semver.org/); dates are UTC.

## Unreleased

## 3.0.1 — 2026-12-04

First release as **Seekr**, in its own repository (previously *llm-search-box*).

- **Renamed.** The notebook is now `seekr.ipynb` and the project is called Seekr. The client keeps its name,
  `box_client.py`, and existing `.box_token` files still work.
- **Version numbers.** `python box_client.py --version` prints the client's release, and `/health` reports the box's
  as `version`. A test keeps both in step with this changelog.
- **Repository.** Added a contributing guide, security policy, code of conduct, NOTICE (third-party licenses), issue
  forms (bug, research quality, page can't be read, feature), a pull request template, Dependabot, citation metadata
  (`CITATION.cff`) and [docs/development.md](docs/development.md). The README now has a diagram of how a question is
  answered, and its quick start downloads the notebook and client from the latest release.
- **Notebook intro:** it no longer says DSpark speculative decoding is used when it measures faster; it has been off by
  default since 3.0.0.
- **The question now comes before the sources as well as after them** (`/ask`, answer and report jobs). In the live suite
  on 3.0.0, a Bengali `/ask` answered correctly but began "your message has no specific question". A quiz page among the
  sources caused it. With the same six pages and the question only at the end, the model did this 4 times in 5; with the
  question before and after, 0 times in 5. Every answer was right either way.

## 3.0.0 — 2026-12-04

The final edition. The pipeline now chooses and checks its sources. The changes come from recent deep-research and
AI-search work, from similar public projects, and from measurements on the box (Kaggle's IP, Inkling on b12952).

- **Planning held to a JSON schema.** The planner, the gap check, extract mode and the quick `/ask` planner send
  `response_format` with a JSON schema, and llama.cpp turns it into a grammar for the text after the thinking. Inkling
  then always returns valid JSON (checked live). If llama.cpp refuses a schema, the request is sent again without it.
- **The planner decides freshness and news.** Besides the queries it returns `recent` (`day` / `week` / `month` / `year`
  / null) and `news`. Live, it got 8 of 8 test questions right, including "How do today's CPUs use branch prediction?"
  (no freshness: the word "today" alone would have narrowed the search to the last day) and "Who won yesterday's
  Premier League matches?" (`day`, news, and the date in the queries). The question's words decide only when there is no
  plan; `year` never narrows. Pass `recent` yourself to overrule both.
- **News vertical.** News questions also search ddgs's news results (dated publisher articles, about 1 s from Kaggle).
  They follow the web results of each rank and keep their date. In the live run below, the merged web ranking was the
  more on-topic one.
- **Source quality.** At most 3 pages per site (`per_site`); near-copies (5-word shingles, Jaccard ≥ 0.8: syndicated
  stories, mirrors) are dropped. For a question about now, pages older than its window (3 / 14 / 62 days) and archive
  copies are dropped too, unless fewer than 3 pages would remain. A page whose own text names a date inside the window
  stays whatever its metadata says; live, a story about the Dec 3 hearing carried an October date. Pages you name always
  stay. `meta.json` records the `intent`, every `skipped` page with its reason, and each page's `date`.
- **Citation check, without the model.** After writing, citation numbers that match no source are removed. Every
  figure in a cited sentence is looked up word for word in the pages it cites; a citation placed after a paragraph
  covers that paragraph. Figures found only in another source, or in none, are listed under `## Citation check`. On
  two saved reports: 39 and 42 figures checked, one found in no source.
- **End to end on the box** (`dev/e2e_box.py`, "the most important AI and chip industry news from the last 24 hours";
  357 s):
  - The planner chose `day` plus news search in 36 s.
  - Kept: 6 pages from 5 sites, all from the day before.
  - Dropped: 4 stale pages.
  - Citation check: 48 figures checked, 1 found in no source.
- **Fetch.**
  - Akamai's "Access Denied" page is detected as a browser renders it (Reference # in plain text, `errors.edgesuite.net`)
    or as a reader writes it. It had been returned as a page (news.sky.com, live).
  - RSS and Atom feeds become numbered item lists (they were refused as "not a page"). Bing News links are unwrapped,
    and entities are never resolved. Checked live: Google News (100 items), Bing News, GitHub releases, HN.
  - X / Twitter posts go through the public FxTwitter API first (text, counts, quoted post, community note, media; 1.2 s).
  - A site's working method is remembered for 15 minutes (`remember_s`); after that the cheaper methods get a new try.
    One odd page had pinned Wikipedia to Camoufox for the box's whole life.
- **Search.** Yandex and Wikipedia are now default engines; measured from Kaggle, bing, google and yandex answer, while
  duckduckgo and brave return nothing. An engine that fails or finds nothing 3 searches running rests for 10 minutes
  (`rest_s`), so it no longer adds its timeout to every search; `/health` lists resting engines.
- **Serving.**
  - The Inkling presets use the model card's sampling (temperature 1.0, no top-k / top-p / min-p cut). A/B on one
    saved report: 42 figures checked, none wrong, against 39 checked and 1 found in no source at the old 0.7 with
    llama.cpp's cuts. The server applies it to OpenAI clients that set no sampling of their own.
  - `SPECULATIVE` is now False. DSpark never won the start-up test on 2×T4 (published gains are 1.1–1.2×), and each
    try loaded the model twice. Its flags are fixed for those who turn it on: `--spec-draft-p-min 0`, n-max 2.
  - New `UBATCH` setting (`-ub`).
  - `/health` shows memory and load per GPU.
  - The per-request thinking budget is checked live: with a 60-token budget the model thought for about 51 tokens and
    then answered correctly.
- **Agents.** The OpenAI route leaves out a tool when the history shows it called 3 times with the same arguments and
  the same result. With `dev/agent_check.py`, the model ignored 20 written warnings in a row but moved on once the tool
  was gone. `/health` counts these stops (`agent_loops_stopped`).
- **The ~16 tokens/s explained** (troubleshooting). llama.cpp splits Inkling's looped layers over the GPUs by count, not
  by weight ([#33040](https://github.com/ggml-org/llama.cpp/issues/33040), open). On other GPUs, keeping the loop on one
  card doubled decode speed; on 2×T4 that would cost most of the context, and `--fit` refuses a user-set split. Watch
  the issue, then raise `LLAMA_CPP_REF`.
- `/ask`: URLs you name are never capped by `per_site`.
- `dev/e2e_box.py` runs this folder's pipeline with the running box's model, search, news and fetch, so a pipeline
  change can be tried live before the new notebook is imported.
- 65 offline tests (were 50).

## 2.1.0 — 2026-12-03

- **Model: Inkling 2 Mini** (Thinking Machines, 26.4B MoE, 3.4B active, vision, 1M context) replaces Ring-mini-2.0 as the
  default: ggml-org's official IQ4_NL GGUF (the precision of the native NVFP4 release) over both T4s, 64K tokens per
  request with automatic fallback to 32K / fewer slots, reasoning effort per task (`REASONING_EFFORT`), the image
  encoder loaded (`VISION`), DSpark speculative decoding measured at start and kept only if faster (`SPECULATIVE`).
  Presets `inkling-2-mini-q6` and `inkling-2-mini-small`; Ring/Ling stay available.
- Model placement by llama.cpp's `--fit` instead of `-ngl 99 --tensor-split`: forcing them made `--fit` give up, so on a
  one-GPU session the whole 16 GiB model went to a 15 GiB T4 and every variant failed with "cudaMalloc failed: out of
  memory". Now the layers are spread over the GPUs and MoE experts that don't fit stay in RAM (`CPU_SPILL_GB`), with
  small contexts tried first and a lower speed bar (`LLM_MIN_TOK_S_SPILL`) in that case.
- Tunnel fallbacks (`TUNNELS`): own Cloudflare tunnel or ngrok when their secrets are attached, then the Cloudflare quick
  tunnel (retried on its 429 "Tunnelstore request failed" rate limit), then localhost.run over SSH. Tokens reach the
  tunnel programs through the environment, never the logged command line. The watchdog survives a failed reopen.
- Fetch ladder: a short live page (e.g. a one-line site) now wins over a later archive copy, and the archive is never
  remembered as a site's best method (it made later fetches skip the live methods). Cloudflare's current "Just a
  moment… Performing security verification" page is detected, also in the reader's Markdown (it was returned as content).
- Reports no longer end silently mid-section: measured on the box, "medium" thinking over ~20k tokens of sources used
  ~5,900 of the 7,000-token budget. Reports now think "low", `REPORT_MAX_TOKENS` is 16000, answers 8000, and a report or
  answer that still hits the limit ends with a note. Titles that are CSS/JS (pages without `<title>`) fall back to the
  first heading.
- Context as large as the hardware allows (`CONTEXT = "max"`): `llama-fit-params` (llama.cpp's memory planner, no model
  load) is binary-searched for the largest context with the whole model on the GPUs, and llama-server starts with
  `--fit` at that size (bigger GPUs, more context, up to the model's 1M). Two llama.cpp behaviours with Inkling made
  this necessary: `-ngl 99 --tensor-split 1,1` puts the whole model on GPU 0 ("cudaMalloc failed" on two T4s), and
  `--fit` with an unset context projects that placement and settles on its minimum context. in one pool the slots share
  (`--kv-unified`), so one request may use all of it. A number instead fixes the size and moves experts to RAM when
  needed. The API reserves each request's estimated tokens and makes requests wait rather than overflow the pool
  (llama-server would fail every running request). `KV_CACHE = "q4_0"` doubles it again; free CPU RAM holds a prompt
  cache (`PROMPT_CACHE_GB`); reports read as much source text as their share of the context holds.
- The API waits up to 3 hours for llama-server on one request (was 15 minutes): a 150k-token prompt took longer than that
  to read on 2×T4 and came back as an error although the model had answered.
- Thinking budget per task (`REASONING_BUDGET`, llama.cpp `reasoning_budget_tokens`): a news report at "low" effort spent
  all 16000 tokens thinking and wrote nothing. CloudFront / AWS "The request could not be satisfied" pages are detected
  as blocks (they were saved as sources).
- `dev/live_suite.py`: 66 live cases against the running box (chat, vision, ask, search, fetch, URL safety, extract,
  research jobs, load, long context); results in `tests-live/<time>/results.md`. First run: 64 passed, 2 fixed.
- `dev/agent_check.py`: the model as a subagent (OpenAI tool calls through the PC proxy). First run: 4/4 (parallel tool
  calls, 3 planted bugs fixed with tests passing, latest llama.cpp release found on the web, 4/4 data answers by Python).
- `/v1/chat/completions` with an empty `messages` list answers 400 (llama-server made up a reply).
- llama.cpp pinned to `b12952` (all Inkling 2 model, parser and CUDA fixes up to 2026-12-03).
- Quant matching no longer counts `Q6_K_L` / `Q6_K_S` files as `Q6_K` (repos with several variants downloaded them all).
- The model's speed test uses prose instead of counting (fair to speculative decoding); report and answer context sizes
  follow the context the GPUs could hold.

## 2.0.0 — 2026-12-03

Web research box: the Firecrawl-only search of 1.x becomes free multi-engine search, an anti-bot fetch ladder and
automated research with Markdown bundles.

- **Research jobs** (`POST /research`, `box_client.py research | batch | jobs | job`): plan queries, search, read pages,
  ask the model what is missing and search again (`depth` rounds), then write a cited report. The bundle holds
  `report.md`, `sources/*.md`, `images/` and `meta.json`. Modes `report`, `answer`, `collect` (no model) and `extract`
  (JSON per page). Jobs queue, keep their events (resumable SSE), and survive client disconnects.
- **Fetch ladder** (`fetch.py`): curl_cffi browser impersonation → Patchright + real Chrome (headed on Xvfb, Turnstile
  click, PerimeterX hold) → Camoufox → Firecrawl stealth proxies → r.jina.ai reader → Wayback Machine. Block detection
  for Cloudflare, Akamai, DataDome, PerimeterX, Kasada, Imperva, AWS WAF, F5, Sucuri and Vercel; per-site pacing;
  browser cookies reused over HTTP; proxy pool with scoring, rest and bans; unreachable sites skip the local methods.
- **Search** (`search.py`): Bing, Google, DuckDuckGo, Brave and Yahoo via ddgs at once, plus optional SearXNG and
  Firecrawl, merged by reciprocal rank fusion. Image and news search too.
- **Markdown with images** (`extract.py`, `images.py`): trafilatura main content with tables, links and images, a
  markdownify fallback, PDFs via PyMuPDF, and JSON-LD / `__NEXT_DATA__` for JavaScript apps. Images are downloaded,
  verified and deduplicated.
- **Safety** (`safety.py`): only public addresses are fetched, every redirect hop is checked.
- **API**: `/fetch`, `/search`, `/images`, `/news`, `/extract`, `/jobs…`; `/ask` and the OpenAI route's `web_search`
  now use the free engines and the ladder (Firecrawl optional).
- **Repository**: the notebook is built from `dev/notebook` + `dev/box` (`dev/build_nb.py`); offline tests, a live
  end-to-end test with a fake model, a live check of engines and methods, CI, docs.

## 1.0.0

Ring-mini-2.0 on llama.cpp over Kaggle's 2 × T4, Firecrawl search and scrape, cited answers, OpenAI-compatible API,
Cloudflare tunnel, `box_client.py`.

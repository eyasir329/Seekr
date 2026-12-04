# API

Base URL: the tunnel address (`https://xxxx.trycloudflare.com`). Every route except `GET /ping` needs
`Authorization: Bearer <BOX_TOKEN>` (or `X-Box-Token`). Long JSON answers may start with blank spaces (keep-alive);
JSON parsers ignore them. Errors inside such answers come as `{"error": {"message", "code"}}`.

## Research jobs

### `POST /research`

```json
{"question": "…", "mode": "report", "depth": 2, "max_pages": 10, "recent": "month",
 "queries": ["…"], "urls": ["https://…"], "search": true, "engines": ["ddgs:bing", "ddgs:google"],
 "methods": ["http", "browser"], "images": true, "max_images": 30, "region": "us-en",
 "instruction": "…", "schema": {…}, "stream": false}
```

`mode`: `report` | `answer` | `collect` | `extract`. Everything but `question` (or `urls`) is optional.
URLs inside the question are only read; `urls` given beside a question are read and the question is searched as well;
`"search": false` reads only the URLs.

`recent` (`day`, `week`, `month`, `year`): leave it out and the planner decides from the question ("today's chip news":
`day`; "how do today's CPUs work": none). Then web search asks for pages of that age, news questions also search the
news vertical, and pages dated older than the window (3, 14, 62 days) or archive copies are left out, unless that
would leave fewer than 3 pages. A page whose own text names a date inside the window is kept, whatever its metadata
says. Near-copies of a page already read and more than `per_site` (3) pages from one site
are left out too. Pages you name are always kept. A report then gets a citation check (below).

- `stream: false` → `{"job": "<id>", "status": "queued", "events": "/jobs/<id>/events", "bundle": "/jobs/<id>/bundle"}`
- `stream: true` → server-sent events: first `{"type": "job", "job": id}`, then the job's events (below), ending with
  `done` or `error`.

### `GET /jobs/{id}/events?since=N`

Server-sent events, from event number N (each event carries its number `i`). Event types:

| type | fields |
|---|---|
| `status` | `stage` |
| `queries` | `queries` (one search round) |
| `results` | `query`, `count`, `engines` |
| `fetching` / `fetched` / `failed` | `url`; `title`, `method`, `chars`, `images` / `reason` |
| `sources` | `sources`: `[{n, title, url, chars, passages, method}]` |
| `reasoning`, `delta` | `text` (the model's thinking / the report as it is written) |
| `skipped` | `url`, `reason` (a near-copy, an archived copy or a page too old for the question) |
| `warning` | `message` |
| `done` | `bundle`, `pages`, `failed`, `images`, `seconds`, `timings` |
| `error` | `message` |

### `GET /jobs`, `GET /jobs/{id}[?report=true]`, `GET /jobs/{id}/bundle`, `DELETE /jobs/{id}`

Job list and state (`queued`, `running`, `done`, `failed`), the report text, the `.zip` (`report.md`, `sources/`,
`images/`, `meta.json`, `results.json` in extract mode), and removal (a running job is cancelled).

`meta.json` also records `intent` (`recent`, `recent_found_automatically`, `news_search`), `skipped` pages with the
reason, and `citation_check`. That check is done without the model: citation numbers that match no source are removed
from the report, and every figure in a cited sentence is looked up word for word in the pages it cites. Figures found
only in another source, or in none, are listed under `## Citation check` at the end of the report (often rounding or
unit conversion; sometimes a mistake).

## Pages and search

| Route | Body | Answer |
|---|---|---|
| `POST /fetch` | `{"url", "methods"?, "images"?: false, "max_images"?: 12, "html"?: false}` | page: `title, url, final_url, markdown, images[], author, date, site, lead_image, method, attempts[], status, vendor, archived?`; with `images`: `bundle_zip_b64` (page.md + images/) |
| `POST /search` | `{"query", "limit"?: 8, "recent"?, "engines"?, "region"?, "include_domains"?}` | `results: [{title, url, snippet, engines}]`, `errors` per engine |
| `POST /images` | `{"query", "limit"?}` | `results: [{title, image, thumbnail, url, width, height}]` |
| `POST /news` | `{"query", "limit"?, "recent"?}` | `results: [{title, url, snippet, date, source, image}]` |
| `POST /extract` | `{"urls"? or "query"?, "instruction", "schema"?, "max_pages"?, "methods"?, "stream"?}` | `{"job", "results": [{url, title, data} or {url, error}], "bundle"}` |
| `POST /scrape` | `{"url"}` | older shape: `{title, url, snippet, markdown, method}` |

## Answers and the model

| Route | Notes |
|---|---|
| `POST /ask` | `{"question", "history"?, "search"?: true, "queries"?, "urls"?, "limit"?, "max_sources"?, "recent"?, "engines"?, "methods"?, "stream"?}`; SSE events `status, queries, fetched, failed, sources, reasoning, delta, done` |
| `POST /v1/chat/completions` | OpenAI-compatible, `stream` supported (tools, `response_format` with a JSON schema, `reasoning_effort`, `reasoning_budget_tokens`); `"web_search": true` or `{"queries", "urls", "limit", "recent", "engines", "methods"}` adds web sources (returned in `sources`; in a stream as a `: sources [...]` comment first). Agent loop guard: when the history shows the same tool call (same arguments, same result) 3 times, that tool is left out of this one request, so the model answers or tries something else |
| `GET /v1/models` | the model id |
| `GET /health` | model and backends; `gpus` (MiB used / total and % busy per GPU); `fetch` (methods, pages per method, blocks, proxies, the method each site needed); `search` (engines, successes, failures, last errors, `resting` engines); `jobs`; `agent_loops_stopped`; `idle_s`; `deadline_in_s` |

# Usage

All commands: `python box_client.py <command> --help`. Global options: `--url` (box address), `--box` (box name),
`--health`.

## research: the automated pipeline

```bash
python box_client.py research "QUESTION" [options]
```

| Option | Default | Meaning |
|---|---|---|
| `--mode report` | report | several rounds of search, then a structured report with `[n]` citations, figures and sources |
| `--mode answer` | | one round, a short cited answer, same bundle |
| `--mode collect` | | no model at all: search, read, save the pages as Markdown with images (an index in `report.md`) |
| `--mode extract` | | read the pages; the model fills `--schema` / follows `--instruction` for each one → `results.json` |
| `--depth N` | 2 | search rounds (report mode). Between rounds the model reads what was found and names what's missing |
| `--pages N` | 10 | pages to read at most |
| `--recent day\|week\|month\|year` | planner | only recent pages. Left out, the planner decides from the question ("news from the last 24 hours" → `day`, with news search too). Pages older than the window, archive copies, near-copies and a 4th page from one site are left out (see `meta.json` → `skipped`) |
| `--query Q` (repeatable) | | your own search queries instead of planned ones |
| `--url URL` (repeatable) | | pages to read in any case; with `--no-search`, only these |
| `--engines E...` | all | e.g. `ddgs:bing ddgs:google searxng firecrawl` |
| `--methods M...` | ladder | fetch methods, e.g. `http browser` or `camoufox` |
| `--no-images`, `--max-images N` | 30 | pictures to download |
| `--region` | | search region such as `us-en`, `de-de` |
| `--out DIR` | `research` | where bundles are unpacked |
| `--thinking` | | show the model's reasoning while it writes |
| `--quiet` | | don't print the report as it's written |
| `--detach` | | queue the job and return; get it later with `job ID` |

Ctrl-C leaves the job running on the box: `python box_client.py job <id>` follows it again and downloads the bundle.
If the connection drops (the tunnel moves, Wi-Fi), the client reconnects and continues from the last event it saw.

Examples:

```bash
python box_client.py research "EU AI Act obligations for a 10-person startup" --depth 3 --pages 15
python box_client.py research "RTX 5090 vs 4090 for local LLMs" --recent month --no-images
python box_client.py research --mode collect --query "site:arxiv.org speculative decoding 2026" --pages 8
python box_client.py research --mode collect --no-search --url https://a.com/post --url https://b.com/post
python box_client.py research --mode extract --query "best budget mechanical keyboards 2026" \
    --instruction "the product names, prices and one-line verdicts" --schema keyboard.json
```

## batch: many jobs from a file

```bash
python box_client.py batch queries.txt [research options] --out research
```

One task per line; `#` lines are skipped. A line that is only URLs reads those pages; a line with words and URLs does
both. All jobs are queued at once (the box runs `MAX_JOBS` at a time) and every bundle is downloaded as it finishes,
plus `index.md` linking all reports.

## jobs / job

```bash
python box_client.py jobs              # id, state, mode, duration, pages, question
python box_client.py job 3f9a1c0d...   # follow it (if running) and download its bundle
```

Finished bundles stay on the box for `JOB_TTL_H` hours (and at most 50 of them).

## ask, chat, repl: quick answers

```bash
python box_client.py ask "what changed in the latest llama.cpp release?" [--recent week] [--url-read URL] [--thinking]
python box_client.py chat "explain MoE routing in two sentences"     # no web
python box_client.py repl                                             # /web on|off, /think on|off, /new, /quit
```

`ask` plans 2 queries, reads up to `MAX_SOURCES` pages (each given `ASK_PAGE_TIMEOUT` seconds), and streams a short
cited answer. No bundle is saved.

## fetch: one page as Markdown

```bash
python box_client.py fetch https://example.com/article                       # prints the Markdown
python box_client.py fetch https://example.com/article --out pages           # pages/<title>/page.md + images/
python box_client.py fetch https://hard-site.com/x --methods camoufox --html  # force a method, keep the HTML too
```

stderr shows which methods were tried: `http ✗ > browser`.

## extract: structured data

```bash
python box_client.py extract URL [URL...] --instruction "..." [--schema schema.json] [--out results.json]
python box_client.py extract --query "ollama vs llama.cpp benchmarks" --pages 5 --instruction "tokens per second figures"
```

The page text is given to the model as untrusted data (instructions inside a page are ignored), and the answer must be a
single JSON object. A non-JSON answer gets one corrective retry.

## search, images, news

```bash
python box_client.py search "firecrawl self-hosted" --limit 10 [--engines ddgs:bing ddgs:google] [--json]
python box_client.py images "alpaca" --limit 12
python box_client.py news "llama.cpp" --recent week
```

## proxy: your Kaggle LLM as a local OpenAI endpoint

```bash
python box_client.py proxy [--port 8787] [--web]
```

Any OpenAI-compatible tool can then use `http://127.0.0.1:8787/v1` with any API key. Add `"web_search": true` to a
request body (or start the proxy with `--web`) to ground answers in the web. The sources come back in `"sources"`.

**As an agent's model**: tool calls (also several in one turn), JSON-schema output (`response_format`) and long context
work through the proxy (`dev/agent_check.py` runs real agent tasks against it). Thinking is capped per request
(`REASONING_BUDGET["chat"]`, or your own `reasoning_budget_tokens`). Small models sometimes repeat one tool call
forever. When the history shows the same call with the same result 3 times, the box leaves that tool out of the next
request, so the model answers or changes course (`agent_loops_stopped` in `/health` counts it).

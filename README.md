<div align="center">

# Seekr

**Cited web research on a free Kaggle GPU box, driven from your PC.**

Ask a question from your terminal. A local LLM ([Inkling 2 Mini](https://huggingface.co/thinkingmachines/Inkling-2-Mini)) on Kaggle's 2 × T4 plans the searches, several search
engines run at once, and every page is read through a ladder of fetch methods that gets past bot protection. Each page
becomes clean Markdown with its images. The model checks what is still missing and searches again. You get back a folder:
a cited report, every source as Markdown, and the pictures.

[![CI](https://github.com/eyasir329/Seekr/actions/workflows/ci.yml/badge.svg)](https://github.com/eyasir329/Seekr/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/eyasir329/Seekr)](https://github.com/eyasir329/Seekr/releases/latest)
[![Client: Python 3.10+](https://img.shields.io/badge/client-Python%203.10%2B%2C%20no%20dependencies-3776AB.svg)](box_client.py)
[![Runs on: Kaggle 2×T4](https://img.shields.io/badge/runs%20on-Kaggle%202%C3%97T4%20(free)-20BEFF.svg)](docs/getting-started.md)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

[Getting started](docs/getting-started.md) ·
[Usage](docs/usage.md) ·
[Anti-bot fetch ladder](docs/anti-bot.md) ·
[Architecture](docs/architecture.md) ·
[Configuration](docs/configuration.md) ·
[API](docs/api.md) ·
[Troubleshooting](docs/troubleshooting.md) ·
[Contributing](CONTRIBUTING.md)

</div>

---

## What you get

```
$ python box_client.py research "how do solid-state batteries compare to Li-ion in 2026?"
… planning
🔎 solid-state battery energy density 2026  |  solid-state vs lithium-ion cost  |  solid-state battery production problems
   8 results for 'solid-state battery energy density 2026' (bing, google, yahoo)
   📄 Solid-state batteries: where they stand in 2026  (http, 14210 chars, 6 images)
   📄 Toyota delays solid-state launch ...              (browser, 8120 chars, 3 images)
   ✗ https://www.example-paywall.com/...: every method failed: http: datadome challenge page ...
… checking what is still missing
🔎 solid-state battery cycle life tests 2026
… writing
Solid-state cells reached 400-500 Wh/kg in pilot production [1][3] ...

saved: research/how-do-solid-state-batteries-compare-to-li-ion-in-2026-3f9a1c/report.md
       research/.../sources  research/.../images
```

```
research/<name>/
├── report.md          summary, sections, tables, [n] citations, figures, numbered source list (and what could not be read)
├── sources/
│   ├── 01-solid-state-batteries-where-they-stand.md   the whole page as Markdown, front matter: url, method, date ...
│   └── ...
├── images/            the pictures of those pages (report and sources link to them relatively)
└── meta.json          queries of every round, every fetch attempt with its method and block reason, timings
```

## Why this project

- **No GPU of your own.** The model runs on Kaggle's free 2 × T4 sessions (30 GPU-hours a week). Your PC needs Python 3.10+
  and one file, [`box_client.py`](box_client.py), standard library only.
- **Gets the page, not the bot wall.** Each page climbs a [fetch ladder](docs/anti-bot.md) and stops at the first method
  that isn't blocked: browser-grade TLS and HTTP/2 (curl_cffi), then undetected Chrome (Patchright, headed on a virtual
  screen, Turnstile click), then Camoufox, then Firecrawl's stealth proxies, a reader service, and the Wayback Machine. Block
  pages are recognised (Cloudflare, Akamai, DataDome, PerimeterX, Kasada, Imperva, AWS WAF and more), so a challenge page
  is never mistaken for content.
- **Free search, several engines at once.** Bing, Google, Yandex, Yahoo, DuckDuckGo, Brave and Wikipedia run together and
  are merged by rank. An engine that refuses Kaggle's IP is rested instead of slowing every search. News questions also
  search dated news articles. Your own SearXNG and Firecrawl can be added.
- **Sources chosen, not just found.** The planner decides how fresh the pages must be ("today" vs "how does X work"). At
  most 3 pages come from one site, near-copies of syndicated stories are dropped, and so are stale pages for a question
  about now. RSS/Atom feeds and X posts are read too.
- **Markdown you can keep.** Main content only (no menus or footers), with headings, tables, links and images. PDFs are
  read, and JavaScript apps fall back to their JSON-LD and `__NEXT_DATA__`.
- **Answers that cite, checked.** The model writes only from the numbered passages it was given, and the report says what
  the sources don't settle. Each figure in the report is then looked up word for word in the page it cites, and anything
  not found there is listed under the report.
- **Your local LLM, anywhere.** The same box is an OpenAI-compatible API (`box_client.py proxy` gives it a fixed local
  address), with optional web grounding on any request. Tool calls, JSON-schema output, a thinking budget per request
  and a guard against agents that repeat one tool call forever make it usable as an agent's model.

## How it works

```mermaid
flowchart LR
  subgraph PC["Your PC"]
    C["box_client.py<br/>research · ask · fetch · proxy"]
  end
  subgraph Kaggle["Kaggle notebook (2×T4)"]
    API["API (token-protected)"]
    P["plan<br/>queries · freshness · news"]
    S["search<br/>7 engines + news, rank fusion"]
    F["fetch ladder<br/>http → Chrome → Camoufox →<br/>Firecrawl → reader → archive"]
    Q["choose sources<br/>per-site cap · near-copies · stale pages"]
    W["write with [n] citations<br/>then check every figure"]
    L["llama-server<br/>Inkling 2 Mini"]
    API --> P --> S --> F --> Q --> W
    Q -.->|"what is still missing?"| S
    P & W -.-> L
  end
  C -->|"HTTPS tunnel<br/>(address found via a signed ntfy.sh post)"| API
  W -->|"bundle: report.md · sources/ · images/ · meta.json"| C
```

1. **Plan.** The model turns the question into search queries. It also decides how fresh the pages must be, and
   whether to search news. A JSON schema holds its answer to that shape.
2. **Search.** All engines run at once and their rankings are merged. An engine that keeps returning nothing from
   Kaggle's address is rested for 10 minutes.
3. **Read.** Each page climbs the [fetch ladder](docs/anti-bot.md) until a method isn't blocked, and becomes Markdown
   with its images.
4. **Choose.** At most 3 pages per site. Near-copies are dropped, and so are stale pages when the question is about
   now. The model checks what is still missing and searches again (`--depth`).
5. **Write and check.** The report is written only from numbered passages of the sources. Citations to no source are
   removed. Every figure is looked up in the page it cites, and any not found are listed under the report.

The same model is also an OpenAI-compatible API, so any tool on your PC can use it. [Architecture](docs/architecture.md)
has the details.

## Quick start

1. Download [`seekr.ipynb`](https://github.com/eyasir329/Seekr/releases/latest/download/seekr.ipynb) and
   [`box_client.py`](https://github.com/eyasir329/Seekr/releases/latest/download/box_client.py) from the
   [latest release](https://github.com/eyasir329/Seekr/releases/latest).
2. Kaggle: import `seekr.ipynb`, set **Accelerator → GPU T4 ×2** and **Internet → On**, and add the secret
   `BOX_TOKEN` (16+ characters). Optional secrets: `FIRECRAWL_API_KEY`, `PROXIES`, `SEARXNG_URL`, `JINA_API_KEY`,
   `HF_TOKEN`.
3. **Save Version → Save & Run All**, and wait for **BOX READY** (about 10 minutes the first time).
4. On your PC, next to `box_client.py`, create a file `.box_token` holding the same token, then run:

```bash
python box_client.py research "your question"                 # cited report + sources + images
python box_client.py ask "quick question"                     # short cited answer, streamed
python box_client.py fetch https://example.com/a --out pages  # one page as Markdown + images
python box_client.py batch queries.txt                        # many research jobs, one per line
python box_client.py proxy                                    # http://127.0.0.1:8787/v1 for any OpenAI client
```

Full walkthrough: [Getting started](docs/getting-started.md). Every command and option: [Usage](docs/usage.md).

## Limitations

No tool gets past every protection. Sites that judge **the IP address** at their strictest (DataDome, Akamai, PerimeterX
on retail and ticketing sites) refuse datacenter addresses like Kaggle's, whatever the browser does. For those, add
residential proxies (`PROXIES` secret) or a Firecrawl key; otherwise the ladder ends at the archived copy, and the report
lists the page as unreadable. Interactive captchas (sliders, image puzzles) aren't solved. See
[the ladder's limits](docs/anti-bot.md#limits).

## Use it responsibly

The box reads pages the way a person's browser would: one site at a time, with pauses that grow when a site pushes back.
Respect sites' terms of service and the law where you live, don't collect personal data, and don't use it to overload a
site. You are responsible for what you fetch.

## Documentation

| Guide | What's in it |
|---|---|
| [Getting started](docs/getting-started.md) | the Kaggle notebook, secrets, your PC, the first research |
| [Usage](docs/usage.md) | every client command and option: research, batch, ask, chat, fetch, extract, search, proxy |
| [Anti-bot fetch ladder](docs/anti-bot.md) | the methods, how the ladder decides, safety, limits |
| [Configuration](docs/configuration.md) | every notebook setting: model, GPUs, search, fetch, research |
| [API](docs/api.md) | the box's HTTP API, for your own tools |
| [Architecture](docs/architecture.md) | the notebook cells, the modules, the tests |
| [Troubleshooting](docs/troubleshooting.md) | the box isn't found, searches fail, pages won't read, thin reports |
| [Development](docs/development.md) | setup, tests, live checks, building the notebook, releasing |

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest -q dev/tests          # offline: no network, GPU or browser
ruff check .
python dev/build_nb.py                 # rebuild seekr.ipynb after changing dev/box or dev/notebook
```

Live checks against a running box (`dev/e2e_box.py`, `dev/live_suite.py`, `dev/agent_check.py`) and the release steps
are in [Development](docs/development.md).

## Licenses

Seekr is licensed under the [Apache License 2.0](LICENSE). The notebook downloads third-party software and a model at
run time, each under its own license: Inkling 2 Mini (Apache 2.0), llama.cpp (MIT), Patchright and Camoufox, PyMuPDF
(AGPL 3.0) and more. See [NOTICE](NOTICE).

## Contributing

Reports of reports that cite badly, and of pages that can't be read, are as welcome as code. See
[CONTRIBUTING.md](CONTRIBUTING.md), and please follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems:
[SECURITY.md](SECURITY.md).

## Acknowledgements

Seekr stands on [llama.cpp](https://github.com/ggml-org/llama.cpp), [Inkling 2 Mini](https://huggingface.co/thinkingmachines/Inkling-2-Mini)
by Thinking Machines, [ddgs](https://github.com/deedy5/ddgs), [curl_cffi](https://github.com/lexiforest/curl_cffi),
[Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python), [Camoufox](https://github.com/CloverLabsAI/camoufox),
[trafilatura](https://github.com/adbar/trafilatura), [Firecrawl](https://github.com/firecrawl/firecrawl),
[FxTwitter](https://github.com/FxEmbed/FxEmbed) and the [Wayback Machine](https://web.archive.org). Kaggle provides the GPUs.

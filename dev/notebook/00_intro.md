# 🧠🌐 Seekr: LLM web research on Kaggle's 2×T4 with Inkling 2 Mini, multi-engine search and an anti-bot fetch ladder, driven from your PC

Runs a **small open model on the Kaggle GPUs** (llama.cpp, GGUF) and gives it the **web**: searches several engines at once,
reads the pages through a **ladder of fetch methods that gets past bot protection** (browser-grade TLS, undetected Chrome,
Camoufox, Firecrawl, a reader and the Wayback Machine), and turns them into **clean Markdown with their images**. From your PC
you send a question; the box plans the searches, reads the pages, checks what is still missing, searches again, and sends
back a **Markdown bundle**: a cited report, every source page as Markdown, and the pictures. The model is also an
**OpenAI-compatible API**, so any tool on your PC can use the Kaggle GPU as its local LLM.

| Step | What runs | Where |
|---|---|---|
| Model | **[Inkling 2 Mini](https://huggingface.co/thinkingmachines/Inkling-2-Mini)** (Thinking Machines; 26.4B mixture of experts, 3.4B active per token, thinks before it answers, reads images), the official `IQ4_NL` GGUF (16.4 GiB, the precision of its native 4-bit release) over both T4s, the largest context the GPUs hold (measured at start, up to 1M, shared by the requests), reasoning effort and a thinking budget set per task, sampling as its model card recommends | `llama-server` on the T4s |
| Plan | the model turns your task into several search queries and says how fresh the pages must be and whether it is news (JSON held to a schema), or you give your own queries or URLs | llama-server |
| Search | Bing, Google, Yandex, Yahoo, DuckDuckGo, Brave, Wikipedia (ddgs) at once, merged by rank, engines that keep failing rested; news questions add dated news results; optional SearXNG and Firecrawl | API process |
| Read | each page through the fetch ladder: `http` (curl_cffi, Chrome/Safari/Firefox TLS + HTTP/2) → `browser` (Patchright + real Chrome, headed on Xvfb: JS challenges, Turnstile click) → `camoufox` (fingerprint-consistent Firefox) → `firecrawl` (stealth proxies) → `reader` (r.jina.ai) → `archive` (Wayback) | API process |
| Clean | trafilatura / markdownify → Markdown with headings, tables, links and `![images]`; PDFs; JSON-LD and `__NEXT_DATA__` for JavaScript apps | API process |
| Gaps | the model reads what was found and names what is missing; another search round (`depth`) | llama-server |
| Filter | at most 3 pages per site; near-copies dropped; for a question about now, stale pages and archive copies dropped | API process |
| Write | the best passages of every page, numbered `[n]`; a structured report citing them; figures from the sources; then every cited figure is checked against its source | llama-server |
| Bundle | `report.md`, `sources/NN-*.md`, `images/`, `meta.json` (every fetch attempt and block reason), zipped for your PC | API process |

```
your PC                                Cloudflare quick tunnel             Kaggle (this notebook, 2×T4)
box_client.py research "..."  ───▶  https://xxxx.trycloudflare.com ──▶  API (token) ─▶ llama-server (Inkling 2 Mini)
box_client.py ask / fetch / batch                                        │
OpenAI tools ─▶ box_client.py proxy                                       ├─▶ search: bing, google, ddg, brave, yahoo (+ SearXNG, Firecrawl)
   http://127.0.0.1:8787/v1                                               └─▶ fetch ladder: http → Chrome → Camoufox → Firecrawl → reader → archive
   ◀──── progress events, then research/<name>/report.md + sources/ + images/ ────────────────────────────
```

### One-time setup (Kaggle)
1. **Settings → Accelerator → `GPU T4 ×2`**, **Settings → Internet → On**.
2. **Add-ons → Secrets** (tick *attached*): `BOX_TOKEN` (16+ characters; the same one goes into `.box_token` on your PC).
   Optional: `FIRECRAWL_API_KEY` (paid fallback for blocked pages), `PROXIES` (residential proxies, one per line: sites
   that judge the IP need them), `SEARXNG_URL` (your own SearXNG), `JINA_API_KEY` (reader limits), `HF_TOKEN`.
3. **Save Version → Save & Run All (Commit)** and wait for **BOX READY** (about 10 minutes the first time: llama.cpp, the
   model, 16.4 GiB, and the browsers are downloaded and every part is tested).
4. The box stops by itself after `IDLE_STOP_MIN` minutes without requests (never during a job), to save the 30 GPU-hours/week.

### On your PC
Put `box_client.py` and a file `.box_token` in one folder (Python 3.10+, nothing to install), then:
```
python box_client.py research "how do solid-state batteries compare to Li-ion in 2026?"   # -> research/<name>/report.md + sources/ + images/
python box_client.py research "EU AI Act obligations for startups" --depth 3 --pages 15 --recent month
python box_client.py research --mode collect --url https://example.com/a --url https://example.com/b --no-search   # pages only, no model
python box_client.py batch queries.txt                                     # one job per line, all bundles + an index.md
python box_client.py ask "what changed in the latest llama.cpp release?"   # quick cited answer, streamed
python box_client.py fetch https://example.com/page --out pages/           # one page as Markdown + images, through the ladder
python box_client.py extract https://a.com/p1 https://b.com/p2 --instruction "price, rating" --schema schema.json
python box_client.py search "firecrawl pricing"    /   images "alpaca"   /   news "llama.cpp" --recent week
python box_client.py chat "explain mixture of experts in 3 sentences"     # the model alone, no web
python box_client.py proxy                                                 # OpenAI-compatible: http://127.0.0.1:8787/v1 (any api key)
python box_client.py jobs   /   job <id>   /   --health
```
The tunnel's address changes on every run; the notebook announces it (signed with your token) and the client finds it.

### Use it from any OpenAI client
```python
from openai import OpenAI
c = OpenAI(base_url="http://127.0.0.1:8787/v1", api_key="x")          # box_client.py proxy
r = c.chat.completions.create(model="inkling-2-mini", messages=[{"role": "user", "content": "latest Python release?"}],
                              extra_body={"web_search": True})          # or {"queries": [...], "recent": "week", "methods": ["http", "browser"]}
print(r.choices[0].message.content, r.sources)
```
`reasoning_effort` (`none` … `max`) and images (`{"type": "image_url", ...}` content parts) work in the same request.

### API (every route but `/ping` needs `Authorization: Bearer <BOX_TOKEN>`)
| Route | What it does |
|---|---|
| `POST /research` | the research job: `{"question", "mode": report/answer/collect/extract, "depth", "max_pages", "recent", "urls", "queries", "engines", "methods", "images", "instruction", "schema", "stream"}` |
| `GET /jobs`, `/jobs/{id}`, `/jobs/{id}/events?since=n`, `/jobs/{id}/bundle` | job state, its live events (SSE, resumable), the finished `.zip` |
| `POST /ask` | quick cited answer (SSE with `stream: true`) |
| `POST /fetch` | one page through the ladder: `{"url", "methods", "images", "html"}` → Markdown, images, every attempt |
| `POST /search`, `/images`, `/news` | multi-engine web search; image and news search |
| `POST /extract` | `{"urls" or "query", "instruction", "schema"}` → one JSON object per page |
| `POST /v1/chat/completions`, `GET /v1/models` | OpenAI-compatible (streaming too); `"web_search": true` grounds the answer |
| `GET /health` | model, fetch methods and their counts, search engines and their errors, proxies, jobs, idle time |

**Costs:** search and the local fetch methods are free. Firecrawl is used only when the free methods are blocked (and only
with a key); `FIRECRAWL_SEARCH = True` also uses it as a search engine. Settings are in section 1; how the ladder decides
is in `docs/anti-bot.md` of the repository.

**Use it fairly:** the box reads pages the way a person's browser would, one at a time with pauses per site. Respect sites'
terms and the law where you are, do not collect personal data, and do not hammer a site: `PER_HOST` limits it.

# Configuration

Everything is set in **section 1** of the notebook ([`dev/notebook/02_config.py`](../dev/notebook/02_config.py)).
Per-request options (client flags, API fields) override the defaults for that request.

## Box and session

| Setting | Default | Meaning |
|---|---|---|
| `BOX_NAME` | `llm` | name the client looks for (`--box`) |
| `SESSION_HOURS` | 8.5 | hard stop (Kaggle ends sessions at 12 h) |
| `IDLE_STOP_MIN` | 60 | stop after this many minutes without requests; running jobs count as activity (0 = never) |
| `ANNOUNCE` | True | post the signed tunnel address to ntfy.sh so the client finds it |
| `TUNNELS` | cloudflare-named, ngrok, cloudflare, localhost.run | public address: the first that works; the first two only with their secrets |
| `QUICK_TUNNEL_RETRY_S` | [20, 60] | waits before retrying a Cloudflare quick tunnel refused with 429 |

## Model and GPUs

| Setting | Default | Meaning |
|---|---|---|
| `MODEL` | `inkling-2-mini` | a key of `MODEL_PRESETS` (see below) |
| `THINKING` | None | None = as the preset says; False = answer without thinking |
| `REASONING_EFFORT` | plan/extract/report `low`, answer/chat `medium` | how hard Inkling thinks per task (`none` … `max`; its own default is `high`) |
| `REASONING_BUDGET` | plan/extract 1500, answer 3000, report 4000, chat 6000 | hard cap on thinking tokens per task; the rest of the token limit is left for the text |
| `TEMPERATURE` | None | the preset's: Inkling 1.0 with no top-k / top-p / min-p cut, as its model card says. In an A/B on one saved report it checked 42 figures with none wrong, against 39 checked and 1 found in no source at the old 0.7 with llama.cpp's cuts. The server also uses it for OpenAI clients that send no sampling of their own |
| `VISION` | True | load the image encoder: chat requests may include images |
| `SPECULATIVE` | False | DSpark draft model (`--spec-draft-n-max 2 --spec-draft-p-min 0`). `auto` measures it at start and keeps it only if faster; on 2×T4 it never won (published gains are 1.1–1.2×), and each try loads the model a second time |
| `UBATCH` | None | tokens per GPU micro-batch (`-ub`, llama.cpp's default 512). 256 makes the compute buffers smaller, so `--fit` finds room for more context, but long prompts are read more slowly. Untested on 2×T4: compare `gpus` and `ctx_per_slot` in `/health` |
| `GPU_LAYOUT` | `split` | `split`: one server over both T4s; `replicate`: one per T4 (models under ~11 GiB) |
| `SLOTS` | 4 | requests answered at once; they share one context pool, and a single request may use all of it |
| `CONTEXT` | `max` | `max`: the largest context that fits beside the whole model in GPU memory, found at start with llama.cpp's own memory planner (`llama-fit-params`, a binary search of a few seconds per step) between `CONTEXT_MIN` and `CONTEXT_MAX` (1M), leaving `GPU_HEADROOM_MB` free per GPU; bigger GPUs give more with no change. A number: exactly that many tokens; past the GPUs, MoE experts move to CPU RAM to make room (slower, e.g. `1048576` for the full 1M) |
| `CONTEXT_MIN` | 32768 | `max` never goes below this |
| `KV_CACHE` | `q8_0` | memory per context token; `q4_0` gives about twice the context, slightly less exact |
| `PROMPT_CACHE_GB` | `auto` | CPU RAM for recently used prompts (a quarter of free RAM, max 32): follow-ups skip re-reading them |
| `LLAMA_CPP_REF` | `b12952` | llama.cpp release with all Inkling 2 fixes; `master` = newest |

### Model presets

| Preset | Files | Size | When |
|---|---|---|---|
| `inkling-2-mini` | `ggml-org/Inkling-2-Mini-GGUF` IQ4_NL (official) | 16.4 GiB | **default**: the release is natively 4-bit (NVFP4), so IQ4_NL keeps its precision and leaves ~12 GiB for context |
| `inkling-2-mini-q6` | `bartowski/Inkling-2-Mini-GGUF` Q6_K → Q5_K_M → Q4_K_M | 23 GiB | a little more precision for the 8-bit layers; less context room, slower |
| `inkling-2-mini-small` | bartowski IQ3_XXS → IQ2_M | 12.4 / 11.1 GiB | one copy per T4 (`replicate`); clearly weaker |
| `ring-mini-2.0`, `ling-mini-2.0` | inclusionAI GGUF | 17 GiB | the previous default (16B MoE, 32K context) |

Why not a bigger quant: a T4 has no FP4/FP8 hardware, the 26 GiB Q8_0 leaves ~3 GiB on two T4s for context, and above
~4.5 bits nothing is gained over the 4-bit original. Unsloth's GGUFs need Unsloth's llama.cpp fork (mainline reports a
missing tensor); its DSpark draft file is tried and dropped automatically if mainline can't load it.

## Quick answers (`/ask`)

| Setting | Default | Meaning |
|---|---|---|
| `PLAN_QUERIES` | 2 | search queries per question |
| `SEARCH_LIMIT` | 4 | results per query that are read |
| `MAX_SOURCES` | 6 | pages per answer |
| `CONTEXT_CHARS` | 36000 | source text the model gets (~9k tokens) |
| `ASK_PAGE_TIMEOUT` | 45 | seconds per page, all fetch methods together |

## Search

| Setting | Default | Meaning |
|---|---|---|
| `SEARCH_ENGINES` | bing, google, yandex, yahoo, duckduckgo, brave, wikipedia (via ddgs), searxng | run at once and merged; `searxng` needs the `SEARXNG_URL` secret. Measured from Kaggle's IP: bing, google and yandex answer; duckduckgo and brave usually return nothing. An engine that fails or finds nothing 3 searches running rests for 10 minutes (`SEARCH_CONFIG` `rest_s`), so it no longer slows every search; an engine a request names itself is always asked |
| `FIRECRAWL_SEARCH` | False | add Firecrawl as an engine (credits per result read) |
| `FIRECRAWL_API_URL` | api.firecrawl.dev/v2 | a self-hosted Firecrawl works too |

Other ddgs backends you can name: `ddgs:mojeek`, `ddgs:startpage`. News questions also search ddgs's news vertical (dated
articles from publishers), automatically.

## Fetch ladder

| Setting | Default | Meaning |
|---|---|---|
| `FETCH_METHODS` | http, browser, camoufox, firecrawl, reader, archive | order of the ladder; remove a method to never use it |
| `INSTALL_BROWSERS` | True | install Chrome + Camoufox (~700 MB, during the model download) |
| `HEADED_BROWSERS` | True | run browsers headed on Xvfb (fewer bot checks fail than headless) |
| `BROWSER_TABS` | 3 | pages open at once per browser |
| `PER_HOST` | 2 | requests to one site at once |
| `CHALLENGE_WAIT` | 30 | seconds a browser waits for a challenge to clear |

Finer settings live in `fetch.DEFAULTS` ([`dev/box/fetch.py`](../dev/box/fetch.py)) and can be set from the notebook through
the `FETCH_CONFIG` JSON built in `11_start.py`: `http_profiles` (curl_cffi impersonation targets), `http_timeout`,
`browser_timeout`, `browser_channel` (`auto`, `chrome`, `chromium`), `max_bytes`, `accept_language`, `scroll`, `remember_s`
(900: how long a site's working method is remembered before the cheaper methods get a new try).

## Research jobs

| Setting | Default | Meaning |
|---|---|---|
| `RESEARCH_DEPTH` | 2 | search rounds |
| `RESEARCH_PAGES` | 10 | pages per job |
| `RESEARCH_IMAGES` | 30 | pictures per job (4 per page) |
| `REPORT_CONTEXT_CHARS` | `auto` | source text a report reads: what fits in the job's share (context / `MAX_JOBS`). Reading runs at ~350 tokens/s on 2×T4, so 100k tokens of sources take ~5 min; use `--pages` to bring more |
| `REPORT_MAX_TOKENS` | 16000 | thinking + report; a report that hits it ends with a note saying so |
| `MAX_JOBS` | 2 | jobs at once (others queue) |
| `RESEARCH_CONFIG` `per_site` | 3 | pages from one site at most (search results only: pages you name always count) |
| `JOB_TTL_H` | 8 | hours finished bundles are kept |

## Secrets

`BOX_TOKEN` (required), `FIRECRAWL_API_KEY`, `PROXIES`, `SEARXNG_URL`, `SEARCH_PROXY`, `JINA_API_KEY`, `HF_TOKEN`: see
[Getting started](getting-started.md#1-the-kaggle-notebook). Secrets are never printed; the token only appears as its
length.

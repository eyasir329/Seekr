BOX_NAME      = "llm"       # the PC client looks for this name (box_client.py --box)
SESSION_HOURS = 8.5         # hard stop (Kaggle kills sessions at 12 h; GPU quota is 30 h/week)
IDLE_STOP_MIN = 60          # stop when no request has come for this long, to save GPU quota (0 = never)
API_PORT      = 8000
TUNNELS       = ["cloudflare-named", "ngrok", "cloudflare", "localhost.run"]   # public address: the first that works.
                            # cloudflare-named / ngrok are used only when their secrets exist (no rate limits, fixed address);
                            # cloudflare = quick tunnel, no account (Kaggle's shared IPs sometimes hit its rate limit, 429);
                            # localhost.run = over SSH, no account (the address changes every few hours; it is re-announced)
QUICK_TUNNEL_RETRY_S = [20, 60]   # waits before retrying a quick tunnel refused with 429
ANNOUNCE      = True        # post the temporary tunnel address (signed, no secrets) to a private ntfy.sh topic so your PC finds it

# ---- the model (llama.cpp runs GGUF files from Hugging Face)
MODEL = "inkling-2-mini"    # a key of MODEL_PRESETS
MODEL_PRESETS = {
    # Thinking Machines' Inkling 2 Mini: 26.4B mixture of experts, 3.4B active per token (12 looped layers: ~5.4B effective),
    # thinks before it answers, reads images, 1M context, Apache-2.0. The release itself is 4-bit (NVFP4, 4 layers MXFP8), so
    # ggml-org's official IQ4_NL keeps its precision: 16.4 GiB over both T4s, ~12 GiB left for context. Bigger quants only cost
    # memory and speed on a T4 (no FP4/FP8 hardware), Unsloth's files need Unsloth's llama.cpp fork.
    # sampling: the model card's (temperature 1.0, no top-k / top-p / min-p cut). A/B on one saved report: 42 figures checked,
    # none wrong, against 39 checked, 1 found in no source at 0.7 with llama.cpp's cuts; lower values invite reasoning loops
    "inkling-2-mini": dict(repo="ggml-org/Inkling-2-Mini-GGUF", quants=["IQ4_NL"], thinking=True, effort=True, temperature=1.0,
                           sampling="--top-k 0 --top-p 1.0 --min-p 0", mmproj="mmproj-Inkling-2-Mini-Q8_0.gguf",
                           # Inkling's own DSpark drafter (0.5 GB, mainline llama.cpp format since 2026-11-23); SPECULATIVE decides.
                           # DSpark drafts need --spec-draft-p-min 0 (the default cut drops most of them)
                           draft=("unsloth/Inkling-2-Mini-GGUF", "dspark-Inkling-2-Mini-Q8_0.gguf",
                                  "--spec-type draft-dspark --spec-draft-n-max 2 --spec-draft-p-min 0")),
    # the same model with 6-bit quants (bartowski, imatrix): a little more precision for its 8-bit layers, 23 GiB, less context room
    "inkling-2-mini-q6": dict(repo="bartowski/Inkling-2-Mini-GGUF", quants=["Q6_K", "Q5_K_M", "Q4_K_M"], thinking=True, effort=True,
                              temperature=1.0, sampling="--top-k 0 --top-p 1.0 --min-p 0", mmproj="mmproj-Inkling-2-Mini-f16.gguf"),
    # small enough for one copy per T4 (GPU_LAYOUT = "replicate"): more requests at once, clearly weaker (3-bit)
    "inkling-2-mini-small": dict(repo="bartowski/Inkling-2-Mini-GGUF", quants=["IQ3_XXS", "IQ2_M"], thinking=True, effort=True,
                                 temperature=1.0, sampling="--top-k 0 --top-p 1.0 --min-p 0"),
    # older choices: 16B MoE, 1.4B active, 32K context (Ring thinks, Ling does not)
    "ring-mini-2.0": dict(repo="inclusionAI/Ring-mini-2.0-GGUF", quants=["Q8_0", "Q6_K", "Q4_K_M"], thinking=True, temperature=0.3),
    "ling-mini-2.0": dict(repo="inclusionAI/Ling-mini-2.0-GGUF", quants=["Q8_0", "Q6_K", "Q4_K_M"], thinking=False, temperature=0.3),
    # any other GGUF repo: copy a line, change the repo and the quant names (best first, as they appear in the file names)
}
THINKING      = None        # None = as the preset says; False = answer without a thinking step (--reasoning-budget 0)
# how hard the model thinks, per task (models whose preset has effort=True; levels: none minimal low medium high xhigh max).
# Inkling's own default is "high", and its card warns it can reason in long loops: research uses less, with token caps.
# A report reads ~20k tokens of sources: "medium" thinking over them used ~6k tokens (measured), so reports think "low".
REASONING_EFFORT = {"plan": "low", "extract": "low", "answer": "medium", "report": "low", "chat": "medium"}
# hard cap on thinking tokens per task (llama.cpp ends the thinking there; the rest of the token limit goes to the text).
# Needed: on a messy news search, a "low" report once thought for all 16000 tokens (32 min) and wrote nothing.
REASONING_BUDGET = {"plan": 1500, "extract": 1500, "answer": 3000, "report": 4000, "chat": 6000}
VISION        = True        # load the image encoder (mmproj, 0.3 GiB) when the preset has one: chat requests may carry images
SPECULATIVE   = False       # the preset's draft model for speculative decoding (Inkling: DSpark): "auto" = measured at start and
                            # kept only if it generates faster; True = always; False = never. Off: on 2xT4 it never won the
                            # start-up test (published gains are 1.1-1.2x), and the test costs a second model load every start

# ---- GPUs
GPU_LAYOUT    = "split"     # "split": ONE server over both T4s (needed for a 16 GiB model on 15 GiB cards)
                            # "replicate": one server per T4, requests spread over both (only for models under ~11 GiB)
SLOTS         = 4           # requests answered at the same time (split; with "replicate": per GPU, 2 is plenty)
CONTEXT       = "max"       # tokens of context (one pool the requests share; one request may use all of it):
                            # "max" = the largest that fits beside the whole model in GPU memory, found at start with llama.cpp's
                            #         own memory planner (seconds), up to CONTEXT_MAX. Bigger GPUs -> more context.
                            # a number = exactly that many; past what the GPUs hold, MoE experts move to CPU memory (RAM) to make
                            #         room (slower generation, much longer context), e.g. 1048576 for Inkling's full 1M
CONTEXT_MIN   = 32768       # "max" never goes below this (then experts move to RAM instead)
CONTEXT_MAX   = 1048576     # "max" never goes above this (Inkling's own limit is 1M)
GPU_HEADROOM_MB = 1024      # GPU memory llama.cpp leaves free per card (CUDA workspaces created on first use)
UBATCH        = None        # tokens per GPU micro-batch (-ub); None = llama.cpp's 512. 256 shrinks the compute buffers, so --fit
                            # finds room for more context, but long prompts are read more slowly (untested on 2xT4: compare /health)
KV_CACHE      = "q8_0"      # context memory per token: "q8_0" (near lossless), "q4_0" (about twice the context, slightly less exact), "f16"
PROMPT_CACHE_GB = "auto"    # CPU RAM kept for recently used prompts (follow-up questions skip re-reading them): "auto" = a quarter of
                            # the free RAM, at most 32; 0 = off
KV_RESERVE_GB = 3.0         # GPU memory kept free per GPU for the context and compute buffers when the quant is chosen
CPU_SPILL_GB  = 10.0        # when no quant fits the GPUs (one T4, a P100), this much of the model may stay in CPU memory: llama.cpp's
                            # --fit keeps the shared layers on the GPU and the overflow of MoE experts in RAM (slower, still works)
LLM_MIN_TOK_S_SPILL = 2.5   # the speed a model with experts in RAM must reach
LLM_MIN_FREE_MB = 500       # a variant must leave this much GPU memory free after loading, else the next one is tried
LLM_MIN_TOK_S = 8.0         # a variant must answer the tests and generate at least this fast once warm
_FAST = f"-fa on -ctk {KV_CACHE} -ctv {KV_CACHE}"   # flash attention + a compact KV cache
_CTX = None if CONTEXT == "max" else int(CONTEXT)    # None: llama.cpp --fit picks the largest
# (llama-server flags, slots, context tokens shared by the slots), best first; the next is tried when one fails
LLM_VARIANTS  = [(_FAST, SLOTS, _CTX), (_FAST, SLOTS, 131072), (_FAST, 2, 65536), ("", 2, 32768), ("", 1, 16384)]
NEEDLE_TOKENS = 12000       # the start test hides a code in a prompt this long (proves the context works); 0 = skip
LLAMA_PREBUILT = True       # download llama.cpp's released CUDA build (~30 s) instead of compiling it (~15 min)
LLAMA_CPP_REF = "b12952"    # llama.cpp release with every Inkling 2 fix (model #32694, parser #32833, kernels up to #33507).
                            # "master" = the newest release (it ships daily and sometimes renames flags)

# ---- quick answers (/ask, the OpenAI route's "web_search")
PLAN_QUERIES  = 2           # the model turns a question into this many search queries
SEARCH_LIMIT  = 4           # results per query that are read
MAX_SOURCES   = 6           # pages one answer may read
CONTEXT_CHARS = 36000       # characters of source text the model gets (~9k tokens): the best passages of each page
ASK_PAGE_TIMEOUT = 45       # seconds one page may take in a quick answer (all fetch methods together)
ANSWER_MAX_TOKENS = 8000    # thinking + answer, at most
TEMPERATURE   = None        # None = the preset's (Inkling: 1.0, its model card's; very low values invite reasoning loops)

# ---- search engines: all run at once and their rankings are merged (free ones first; a datacenter IP gets throttled by some)
SEARCH_ENGINES = ["ddgs:bing", "ddgs:google", "ddgs:yandex", "ddgs:yahoo", "ddgs:duckduckgo", "ddgs:brave", "ddgs:wikipedia", "searxng"]
FIRECRAWL_SEARCH = False    # also Firecrawl /search (needs FIRECRAWL_API_KEY; every result read costs credits)
                            # "searxng" is used when the secret SEARXNG_URL points at your own SearXNG (JSON format on)
FIRECRAWL_API_URL = "https://api.firecrawl.dev/v2"   # a self-hosted Firecrawl works too (same API)

# ---- the anti-bot fetch ladder: each method is tried only when the one before is blocked (see docs/anti-bot.md)
FETCH_METHODS = ["http", "browser", "camoufox", "firecrawl", "reader", "archive"]
#   http      curl_cffi: a real browser's TLS / HTTP2 fingerprint and headers (Chrome, Safari, Firefox)
#   browser   Patchright (undetected Playwright) + real Chrome, headed on a virtual screen; solves JS challenges, clicks Turnstile
#   camoufox  Camoufox: Firefox with consistent fingerprints and a human mouse
#   firecrawl Firecrawl /scrape with its stealth proxies (only with FIRECRAWL_API_KEY; costs credits only when reached)
#   reader    r.jina.ai renders the page on their side (JINA_API_KEY secret optional)
#   archive   the newest Wayback Machine copy (marked as archived)
INSTALL_BROWSERS = True     # Chrome + Camoufox (~700 MB, installed while the model downloads); False: http/firecrawl/reader/archive only
HEADED_BROWSERS  = True     # run them headed on a virtual screen (Xvfb): bot checks catch headless browsers more often
BROWSER_TABS  = 3           # pages open at once per browser
PER_HOST      = 2           # requests to one site at a time (a block doubles the pause between them)
CHALLENGE_WAIT = 30         # seconds a browser waits for a challenge page to clear
# PROXIES secret (optional): residential / mobile proxies, one per line (http://user:pass@host:port, socks5://...). Sites that judge
# the IP (DataDome, Akamai, PerimeterX at their strictest) refuse datacenter IPs like Kaggle's whatever the browser does.

# ---- research jobs (/research: search -> read -> gaps -> search again -> cited report + sources + images as a .zip)
RESEARCH_DEPTH  = 2         # search rounds (the model checks what is still missing between rounds); 1-4
RESEARCH_PAGES  = 10        # pages one job reads at most
RESEARCH_IMAGES = 30        # pictures one job downloads at most (4 per page)
REPORT_CONTEXT_CHARS = "auto"  # source text a report is written from: "auto" = what fits in this job's share of the context
                               # (context / MAX_JOBS, minus thinking + report); more pages (--pages) then really reach the model.
                               # Reading is ~350 tokens/s on 2xT4: 100k tokens of sources take ~5 min before writing starts
REPORT_MAX_TOKENS = 16000   # thinking + report, at most (~15 tok/s: a long report takes minutes; the report says when it was cut)
MAX_JOBS      = 2           # jobs that run at once; more wait in line
JOB_TTL_H     = 8           # finished bundles are kept this long on the box

CACHE_TTL_H   = 24          # the same Firecrawl call twice within this time costs no credits
SELFTEST_WEB  = True        # check search + fetch (+ Firecrawl if there is a key) at start; False = skip

P = MODEL_PRESETS[MODEL]
LLM_REPO, LLM_QUANTS, LLM_ALIAS = P["repo"], P["quants"], MODEL
if THINKING is None: THINKING = P["thinking"]
if TEMPERATURE is None: TEMPERATURE = P.get("temperature", 0.3)
EFFORT = dict(REASONING_EFFORT) if P.get("effort") else {}
BUDGET = dict(REASONING_BUDGET) if THINKING else {}
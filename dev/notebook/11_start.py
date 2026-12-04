LOGS = Path("logs"); LOGS.mkdir(exist_ok=True); PROCS = {}
def start(name, cmd, env=None, cwd=None):
    stop(name)
    log = open(LOGS / f"{name}.log", "a"); log.write(f"\n==== start {time.strftime('%H:%M:%S')}: {cmd}\n"); log.flush()
    PROCS[name] = subprocess.Popen(["bash", "-lc", cmd], stdout=log, stderr=subprocess.STDOUT, env=env, cwd=cwd, start_new_session=True)
def alive(name):
    p = PROCS.get(name); return p is not None and p.poll() is None
def stop(name):
    p = PROCS.pop(name, None)
    if p and p.poll() is None:
        try: os.killpg(p.pid, 15); p.wait(15)
        except Exception:
            try: os.killpg(p.pid, 9)
            except Exception: pass
def log_tail(name, n=25):
    f = LOGS / f"{name}.log"; return "\n".join(f.read_text(errors="replace").splitlines()[-n:]) if f.exists() else "(no log)"
def wait_http(url, timeout=60, every=2, ok=(200,)):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "box"}), timeout=5) as r:
                if r.status in ok: return True
        except Exception: pass
        time.sleep(every)
    return False

# llama.cpp releases daily and renames options: ask this build which it knows, and leave out optional flags it does not
LLAMA_HELP = subprocess.run(f"{LLAMA_ENV} {LLAMA_BIN} --help", shell=True, capture_output=True, text=True, timeout=120).stdout
def has_flag(flag):
    return not LLAMA_HELP or re.search(r"(^|[\s,`|])" + re.escape(flag) + r"([\s,=`|]|$)", LLAMA_HELP, re.M) is not None
NO_MMAP = "--load-mode none" if has_flag("--load-mode") else ("--no-mmap" if has_flag("--no-mmap") else "")   # weights go to the GPU, not RAM
OPTIONAL = ("--load-mode", "--no-mmap", "-fa", "--flash-attn", "-ctk", "-ctv", "--cache-type-k", "--cache-type-v", "--reasoning-budget",
            "--reasoning-format", "--threads", "--cache-ram", "--ctx-checkpoints", "--split-mode", "--tensor-split", "--mmproj", "--fit", "--fit-target",
            "-md", "--spec-type", "--spec-draft-n-max", "--spec-draft-p-min", "--kv-unified", "--fit-ctx", "-ub")
def ram_free_gb():
    m = re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text()); return int(m.group(1)) / 2**20 if m else 0
_cache_gb = min(32, int(ram_free_gb() / 4)) if PROMPT_CACHE_GB == "auto" else int(PROMPT_CACHE_GB or 0)
if QGIB > QBUDGET: _cache_gb = 0                          # the RAM holds model experts in this case
# old prompts kept in CPU RAM (follow-ups skip re-reading them); llama.cpp's default (8 GB per server) would ignore what is free
NO_HOST_CACHE = f"--cache-ram {_cache_gb * 1024}" + ("" if _cache_gb else " --ctx-checkpoints 0")
print(f"CPU RAM: {ram_free_gb():.0f} GB free, prompt cache {_cache_gb} GB")
# --fit (on by default in new builds) places the layers over the GPUs and spills MoE experts to RAM when they don't fit,
# but only if -ngl and --tensor-split are left to it: setting them makes it give up and the load fails with "out of memory"
FIT = has_flag("--fit") and bool(LLAMA_HELP)
MIN_TPS = LLM_MIN_TOK_S if QGIB <= QBUDGET else min(LLM_MIN_TOK_S, LLM_MIN_TOK_S_SPILL)
print("model placement: llama.cpp --fit" + (" (the model is bigger than the GPUs: experts that don't fit go to RAM)" if QGIB > QBUDGET else
      "; CONTEXT='max' = the largest context with the whole model on the GPUs, found with llama-fit-params") if FIT else "model placement: -ngl 99")
DROPPED = set()
def opt(flags):
    """the optional flags this llama-server build supports (each with its value); the others are left out and reported once"""
    out, toks, i = [], flags.split(), 0
    while i < len(toks):
        j = i + 1
        while j < len(toks) and not toks[j].startswith("-"): j += 1
        if toks[i] in OPTIONAL and not has_flag(toks[i]):
            if toks[i] not in DROPPED: DROPPED.add(toks[i]); print(f"   this llama-server has no {toks[i]}: left out")
        else: out += toks[i:j]
        i = j
    return " ".join(out)
def bad_args(name):
    t = log_tail(name, 4); return "invalid argument" in t or "unknown argument" in t
print("llama-server:", "help read," if LLAMA_HELP else "no --help output (all flags kept),", f"no-mmap via [{NO_MMAP or 'not available'}]")

# ---- the model server(s), each tested with real requests before the box says READY
def llm_call(port, messages, max_tokens, timeout=900):
    body = {"model": LLM_ALIAS, "temperature": 0.3 if EFFORT else 0, "max_tokens": max_tokens, "messages": messages}
    if EFFORT: body["reasoning_effort"] = "low"             # the tests check answers, not depth of thought
    t0 = time.time()
    r = json.load(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=json.dumps(body).encode(),
                                                                 headers={"Content-Type": "application/json"}), timeout=timeout))
    m = r["choices"][0]["message"]
    n = (r.get("usage") or {}).get("completion_tokens") or 0
    tps = (r.get("timings") or {}).get("predicted_per_second") or (n / max(0.1, time.time() - t0))
    return ((m.get("content") or "") + "\n" + (m.get("reasoning_content") or "")), tps
def llm_speed(port):
    """generation speed on ordinary prose (counting numbers would flatter a draft model)"""
    _, tps = llm_call(port, [{"role": "user", "content": "In about 200 words, explain how a refrigerator moves heat out of its inside. Plain prose."}], 700)
    return tps
def llm_test(port):
    """the answer must be right (a code hidden in a long prompt: the context works at the size we promise) and generation fast enough"""
    text, _ = llm_call(port, [{"role": "user", "content": "What is 17 * 23? Answer with the number only."}], 3000)
    if "391" not in text: raise ValueError(f"wrong answer to 17 * 23: {text[-120:]!r}")
    if NEEDLE_TOKENS:
        filler = "The grass is green and the sky is blue. " * (NEEDLE_TOKENS // 10)
        text, _ = llm_call(port, [{"role": "user", "content": f"Remember this: the secret code is 7421.\n\n{filler}\n\nWhat is the secret code? Answer with the digits only."}], 3000)
        if "7421" not in text: raise ValueError(f"lost the code in a ~{NEEDLE_TOKENS}-token prompt: {text[-120:]!r}")
    tps = llm_speed(port)
    if tps < MIN_TPS: raise ValueError(f"too slow: {tps:.1f} tok/s < {MIN_TPS} (LLM_MIN_TOK_S / LLM_MIN_TOK_S_SPILL)")
    return tps
def free_mb(g):
    return int(subprocess.run(["nvidia-smi", f"--id={g}", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout.strip() or 0)
LLM_RUN = {}                                               # server name -> the settings that passed the tests (dict)
SPILL = QGIB > QBUDGET                                     # the model does not fit the GPUs: --fit moves experts to RAM
FIT_TARGET_MB = GPU_HEADROOM_MB + (600 if MMPROJ_PATH else 0)   # left free per GPU (the image encoder loads after --fit planned)
FIT_PARAMS = str(Path(LLAMA_BIN).with_name("llama-fit-params"))
def llm_cmd(port, devices, slots, flags, ctx, draft=False):
    """the llama-server command. --fit places the layers: with Inkling, -ngl 99 --tensor-split puts the whole model on GPU 0"""
    two = len(devices) > 1
    if FIT: place = f"--fit on --fit-target {FIT_TARGET_MB}" + (" --split-mode layer" if two else "")
    else: place = "-ngl 99" + (f" --split-mode layer --tensor-split {','.join('1' for _ in devices)}" if two else "")
    think = "--reasoning-format deepseek" + ("" if THINKING else " --reasoning-budget 0")
    vision = f"--mmproj {MMPROJ_PATH}" if MMPROJ_PATH else ""
    spec = f"-md {DRAFT_PATH} {P['draft'][2]}" if draft and DRAFT_PATH else ""
    # the server's own sampling, for requests that set none (the OpenAI route); the box's own requests send their temperature
    samp = f"--temp {TEMPERATURE} {P.get('sampling', '')}" + (f" -ub {UBATCH}" if UBATCH else "")
    # one context pool shared by the slots (--kv-unified): a single request may use all of it
    extra = opt(f"{NO_MMAP} {NO_HOST_CACHE} --threads 2 {flags} {place} {think} {vision} {spec} {samp} --kv-unified")
    return (f"CUDA_VISIBLE_DEVICES={','.join(map(str, devices))} {LLAMA_ENV} {LLAMA_BIN} -m {MODEL_PATH} {extra} "
            f"--host 127.0.0.1 --port {port} --parallel {slots} --ctx-size {ctx} --alias {LLM_ALIAS} --jinja"), bool(spec), bool(vision)
def fit_plan(devices, flags, ctx):
    """llama.cpp's placement for ctx tokens of context, without loading the model (llama-fit-params prints the arguments --fit
    would use; "=CPU" in them means experts would go to RAM). One sequence needs the memory of one shared pool."""
    two = len(devices) > 1
    cmd = (f"CUDA_VISIBLE_DEVICES={','.join(map(str, devices))} {LLAMA_ENV} {FIT_PARAMS} -m {MODEL_PATH} {opt(flags)} -c {ctx} -np 1 "
           f"--fit-target {FIT_TARGET_MB}" + (" -sm layer" if two else ""))
    try: r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired: return None
    out = r.stdout.strip().splitlines()
    return out[-1] if r.returncode == 0 and out else None
def plan_spills(args, base_ngl):
    m = re.search(r"-ngl (-?\d+)", args or ""); ngl = int(m.group(1)) if m else -1
    return "=CPU" in args or (ngl != -1 and base_ngl is not None and (base_ngl == -1 or ngl < base_ngl))
def max_ctx(name, devices, flags):
    """the largest context (in 4096 steps, CONTEXT_MIN..CONTEXT_MAX) with the whole model still on the GPUs"""
    if not os.path.exists(FIT_PARAMS): return None
    base = fit_plan(devices, flags, CONTEXT_MIN)
    if base is None: return None
    if SPILL or "=CPU" in base:
        print(f"   {name}: the model does not fit the GPUs whole: context {CONTEXT_MIN:,}, experts partly in RAM"); return CONTEXT_MIN
    base_ngl = int(re.search(r"-ngl (-?\d+)", base).group(1)) if re.search(r"-ngl (-?\d+)", base) else None
    lo, hi, steps = CONTEXT_MIN, CONTEXT_MAX, 0
    top = fit_plan(devices, flags, hi)
    if top is not None and not plan_spills(top, base_ngl):
        lo = hi
    while hi - lo > 4096:
        mid = (lo + hi) // 2 // 4096 * 4096; steps += 1
        a = fit_plan(devices, flags, mid)
        if a is None or plan_spills(a, base_ngl): hi = mid
        else: lo = mid
    print(f"   {name}: {lo:,} tokens of context fit beside the model on the GPUs ({steps + 2} placement checks, "
          f"{FIT_TARGET_MB} MiB kept free per GPU)")
    return lo
def start_llm(name, port, devices, slots, flags, ctx, draft=False):
    """one llama-server on the given GPUs; returns its port if it starts and passes llm_test"""
    cmd, spec, vision = llm_cmd(port, devices, slots, flags, ctx, draft)
    start(name, cmd)
    what = f"{slots} slots sharing {ctx or 'the largest'} tokens" + (", draft" if spec else "") + (", vision" if vision else "") + f" | {flags or 'plain'}"
    t0 = time.time()
    while time.time() - t0 < 1500 and alive(name):
        if wait_http(f"http://127.0.0.1:{port}/health", timeout=6, every=3):
            free = min(free_mb(g) for g in devices)
            if free < LLM_MIN_FREE_MB:
                print(f"   {name}: {what} leaves {free} MiB GPU memory (< LLM_MIN_FREE_MB={LLM_MIN_FREE_MB}): trying a smaller setup"); stop(name); return None
            try:
                tps = llm_test(port)
                got = served_ctx(port) or ctx or 65536
                print(f"   {name}: {LLM_ALIAS} {QUANT} ok | GPUs {devices}, {slots} slots, context {got:,} tokens (shared), "
                      f"{tps:.1f} tok/s warm, {free} MiB free | {what}")
                LLM_RUN[name] = dict(devices=devices, slots=slots, flags=flags, ctx_req=ctx, ctx=got, draft=bool(spec), port=port, tps=tps)
                return port
            except Exception as e:
                print(f"   {name}: test failed: {str(e)[:300]}"); break
    print(f"   {name}: not usable with {what}:\n" + log_tail(name, 8)); stop(name)
    return None
def served_ctx(port):
    """the context llama-server really has (after --fit chose it)"""
    try:
        d = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=10))
        return int(((d.get("data") or [{}])[0].get("meta") or {}).get("n_ctx") or 0)
    except Exception:
        return 0
def restart_llm(name):
    r = LLM_RUN[name]
    return start_llm(name, r["port"], r["devices"], r["slots"], r["flags"], r["ctx_req"], r["draft"])
def setup_llm(name, port, devices):
    variants = LLM_VARIANTS
    if QGIB > QBUDGET:                                     # experts in RAM: each context token pushes more of them out, so small first
        variants = sorted(LLM_VARIANTS, key=lambda v: ((v[2] or CONTEXT_MIN) > 65536, -(v[2] or CONTEXT_MIN)))
    for flags, slots, ctx in variants:
        if ctx is None:                                    # "max": the largest that fits, then a bit less if it fails anyway
            m = max_ctx(name, devices, flags) or 65536
            if any(start_llm(name, port, devices, slots, flags, max(CONTEXT_MIN, int(m * f) // 4096 * 4096)) for f in (1.0, 0.9, 0.75)):
                break
            continue
        if start_llm(name, port, devices, slots, flags, ctx): break
    else:
        return None
    if SPECULATIVE and DRAFT_PATH:                         # speculative decoding: kept only if it starts, passes and is faster
        base = dict(LLM_RUN[name]); stop(name)
        ok = start_llm(name, port, devices, base["slots"], base["flags"], base["ctx_req"], draft=True)
        gain = LLM_RUN[name]["tps"] / base["tps"] if ok and LLM_RUN[name]["draft"] else 0
        if SPECULATIVE is True and ok or gain > 1.1:
            print(f"   {name}: speculative decoding on ({gain:.2f}x the speed)")
        else:
            print(f"   {name}: speculative decoding " + (f"brings {gain:.2f}x: off" if ok else "did not start: off"))
            stop(name); LLM_RUN[name] = base
            if not restart_llm(name): return None
    return port
t0 = time.time(); LLM_PORTS = {}
jobs = [("llm0", 8181, list(range(len(GPUS))))] if LAYOUT == "split" else [(f"llm{g}", 8181 + g, [g]) for g in range(len(GPUS))]
th = [threading.Thread(target=lambda n=n, p=p, d=d: LLM_PORTS.__setitem__(n, setup_llm(n, p, d))) for n, p, d in jobs]
for t in th: t.start()
for t in th: t.join()
LLM_PORTS = {n: p for n, p in LLM_PORTS.items() if p}
if not LLM_PORTS: raise RuntimeError(f"no model server could be started with {LLM_REPO} {QUANT}: see the logs above (logs/llm0.log)")
SLOTS_TOTAL = sum(LLM_RUN[n]["slots"] for n in LLM_PORTS)
CTX = min(LLM_RUN[n]["ctx"] for n in LLM_PORTS)           # tokens of context per server, shared by its slots
print(f"model {LLM_ALIAS} ({QUANT}): {len(LLM_PORTS)} server(s), {SLOTS_TOTAL} slots sharing {CTX:,} tokens each, ready in {time.time()-t0:.0f}s")

# ---- the browsers (installed meanwhile) and a virtual screen for them
if INSTALL_BROWSERS:
    browser_thread.join()
FETCH_METHODS = [m for m in FETCH_METHODS if m not in ("browser", "camoufox") or BROWSERS_OK.get(m)]
DISPLAY = None
if HEADED_BROWSERS and shutil.which("Xvfb") and any(BROWSERS_OK.values()):
    start("xvfb", "Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp")
    time.sleep(2)
    DISPLAY = ":99" if alive("xvfb") else None
print("fetch ladder:", " > ".join(FETCH_METHODS), "| browsers", "headed on Xvfb" if DISPLAY else "headless")

# ---- the API (token required; model, search and the fetch ladder behind it)
sys.path.insert(0, str(Path("llmbox").resolve()))
def fit_chars(out_tokens, ctx=None):
    """characters of source text that fit one request beside the prompt, the thinking and the answer (~3 characters a token)"""
    return max(8000, int(((ctx or CTX) - out_tokens - 3000) * 3))
def api_env():
    env = os.environ.copy()
    env.pop("DISPLAY", None)
    if DISPLAY: env["DISPLAY"] = DISPLAY
    cfg = dict(model=LLM_ALIAS, quant=QUANT, layout=LAYOUT, slots=SLOTS_TOTAL, ctx_per_slot=CTX, thinking=bool(THINKING), plan_queries=PLAN_QUERIES,
               search_limit=SEARCH_LIMIT, max_sources=MAX_SOURCES, context_chars=min(CONTEXT_CHARS, fit_chars(ANSWER_MAX_TOKENS)),
               answer_max_tokens=ANSWER_MAX_TOKENS, temperature=TEMPERATURE, ask_page_timeout=ASK_PAGE_TIMEOUT, max_jobs=MAX_JOBS,
               job_ttl_h=JOB_TTL_H, effort=EFFORT, think_budget=BUDGET, vision=bool(MMPROJ_PATH), speculative=any(r["draft"] for r in LLM_RUN.values()))
    fetch_cfg = dict(methods=FETCH_METHODS, browser_tabs=BROWSER_TABS, per_host=PER_HOST, challenge_wait=CHALLENGE_WAIT)
    search_cfg = dict(engines=SEARCH_ENGINES + (["firecrawl"] if FIRECRAWL_SEARCH else []))
    research_cfg = dict(depth=RESEARCH_DEPTH, max_pages=RESEARCH_PAGES, max_images=RESEARCH_IMAGES,
                        report_context_chars=fit_chars(REPORT_MAX_TOKENS, max(CTX // max(1, MAX_JOBS), min(CTX, 4 * REPORT_MAX_TOKENS)))
                                             if REPORT_CONTEXT_CHARS == "auto"
                                             else min(int(REPORT_CONTEXT_CHARS), fit_chars(REPORT_MAX_TOKENS)),
                        report_max_tokens=REPORT_MAX_TOKENS, temperature=TEMPERATURE)
    env.update(BOX_TOKEN=BOX_TOKEN, BOX_DEADLINE=str(DEADLINE), BOX_CONFIG=json.dumps(cfg), FIRECRAWL_API_URL=FIRECRAWL_API_URL,
               FETCH_CONFIG=json.dumps(fetch_cfg), SEARCH_CONFIG=json.dumps(search_cfg), RESEARCH_CONFIG=json.dumps(research_cfg),
               LLM_BACKENDS=",".join(f"http://127.0.0.1:{p}" for p in LLM_PORTS.values()), WS_CACHE_DIR=str(TMPD / "wscache"),
               JOBS_DIR=str(TMPD / "jobs"), WS_CACHE_TTL_H=str(CACHE_TTL_H), PYTHONPATH=str(Path("llmbox").resolve()))
    return env
def start_api():
    start("api", f"{sys.executable} -m uvicorn server:app --host 127.0.0.1 --port {API_PORT} --log-level warning", env=api_env(), cwd=str(Path("llmbox").resolve()))
    if not wait_http(f"http://127.0.0.1:{API_PORT}/ping", timeout=90): raise RuntimeError("API did not start:\n" + log_tail("api"))
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{API_PORT}/health", timeout=5); raise RuntimeError("API answered without a token!")
    except urllib.error.HTTPError as e: assert e.code == 401, e.code
def api_call(path, body=None, timeout=60):
    req = urllib.request.Request(f"http://127.0.0.1:{API_PORT}{path}", data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {BOX_TOKEN}", "Content-Type": "application/json"})
    j = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace").strip())
    if isinstance(j, dict) and isinstance(j.get("error"), dict): raise RuntimeError(j["error"].get("message"))
    return j
def api_get(path): return api_call(path, None, 10)
start_api()
h = api_get("/health")
print("API up | token required | backends:", {b.rsplit(':', 1)[-1]: v["ready"] for b, v in h["backends"].items()})

# ---- the web: one search, one page per local fetch method, Firecrawl if there is a key
WEB_OK = {}
def check(name, fn):
    t0 = time.time()
    try:
        msg = fn(); WEB_OK[name] = True; print(f"   {name:10} ok   {time.time() - t0:5.1f}s  {msg}")
    except Exception as e:
        WEB_OK[name] = False; print(f"   {name:10} FAIL {time.time() - t0:5.1f}s  {str(e)[:200]}")
def t_search():
    r = api_call("/search", {"query": "llama.cpp github", "limit": 5}, 60)
    if not r["results"]: raise RuntimeError(f"no results; engine errors: {r.get('errors')}")
    return f"{len(r['results'])} results from {sorted({e for x in r['results'] for e in x['engines']})}"
def t_fetch(methods):
    def go():
        p = api_call("/fetch", {"url": "https://en.wikipedia.org/wiki/Web_scraping", "methods": methods}, 180)
        if len(p["markdown"]) < 2000: raise RuntimeError(f"only {len(p['markdown'])} characters")
        return f"{len(p['markdown'])} chars, {len(p['images'])} images via {p['method']}"
    return go
def t_firecrawl():
    r = api_call("/search", {"query": "llama.cpp", "limit": 1, "engines": ["firecrawl"]}, 90)
    if not r["results"]: raise RuntimeError(f"no result: {r.get('errors', {}).get('firecrawl')}")
    return r["results"][0]["url"]
if SELFTEST_WEB:
    check("search", t_search)
    for m in ("http", "browser", "camoufox"):
        if m in FETCH_METHODS: check(m, t_fetch([m]))
    if os.environ.get("FIRECRAWL_API_KEY"): check("firecrawl", t_firecrawl)

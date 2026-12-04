# ---- a public address for the API, from the first of TUNNELS that works. Tokens go to the tunnel programs through their
# environment, never on the command line (start() writes the command into the log).
def tunnel_url_from_log(pattern, timeout, ready=lambda u: wait_http(u + "/ping", timeout=40, every=3)):
    t0, url = time.time(), None
    while time.time() - t0 < timeout:
        f = LOGS / "tunnel.log"
        log = f.read_text(errors="replace").rsplit("==== start", 1)[-1] if f.exists() else ""
        urls = re.findall(pattern, log)
        if urls:
            url = urls[-1]
            if ready(url): return url
        if not alive("tunnel"): break
        time.sleep(2)
    raise RuntimeError(f"no reachable address (seen: {url}):\n" + log_tail("tunnel", 6))
def need_cloudflared():
    if not shutil.which("cloudflared"):
        subprocess.run('curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb" -o /tmp/cf.deb && dpkg -i /tmp/cf.deb', shell=True, check=True, capture_output=True)
def t_cloudflare_named():
    """your own Cloudflare tunnel (free account, no rate limit, a fixed hostname): secrets CLOUDFLARE_TUNNEL_TOKEN + CLOUDFLARE_TUNNEL_URL"""
    tok, url = secret("CLOUDFLARE_TUNNEL_TOKEN"), (secret("CLOUDFLARE_TUNNEL_URL") or "").strip().rstrip("/")
    if not (tok and url): return None
    if not url.startswith("https://"): url = "https://" + url
    need_cloudflared()
    start("tunnel", "cloudflared tunnel --no-autoupdate --protocol http2 run", env=dict(os.environ, TUNNEL_TOKEN=tok.strip()))
    if wait_http(url + "/ping", timeout=90, every=3): return url
    raise RuntimeError("named tunnel did not answer at " + url + ":\n" + log_tail("tunnel", 6))
def t_ngrok():
    """ngrok (free account): secret NGROK_AUTHTOKEN, optional NGROK_DOMAIN (your free static domain: the address never changes)"""
    tok = secret("NGROK_AUTHTOKEN")
    if not tok: return None
    if not shutil.which("ngrok"):
        subprocess.run("curl -fsSL https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-linux-amd64.tgz | tar xz -C /usr/local/bin", shell=True, check=True, capture_output=True)
    dom = (secret("NGROK_DOMAIN") or "").strip().removeprefix("https://").rstrip("/")
    start("tunnel", f"ngrok http 127.0.0.1:{API_PORT} --log stdout --log-format logfmt" + (f" --url https://{dom}" if dom else ""),
          env=dict(os.environ, NGROK_AUTHTOKEN=tok.strip()))
    return tunnel_url_from_log(r"url=(https://[A-Za-z0-9.-]+)", 90)
def t_cloudflare():
    """Cloudflare quick tunnel (no account). Shared Kaggle addresses sometimes get 429 "Tunnelstore request failed": retried"""
    need_cloudflared()
    for i, wait in enumerate([0] + QUICK_TUNNEL_RETRY_S):
        if wait: print(f"   quick tunnel refused (rate limit); retrying in {wait} s"); time.sleep(wait)
        start("tunnel", f"cloudflared tunnel --no-autoupdate --protocol http2 --edge-ip-version 4 --url http://127.0.0.1:{API_PORT}")
        try: return tunnel_url_from_log(r"https://[a-z0-9-]+\.trycloudflare\.com", 150)
        except RuntimeError as e:
            if "429" not in str(e) or i == len(QUICK_TUNNEL_RETRY_S): raise
def t_localhost_run():
    """localhost.run over SSH (no account; the free address changes every few hours: the watchdog re-announces it)"""
    if not shutil.which("ssh"): subprocess.run("apt-get install -y -qq openssh-client", shell=True, capture_output=True)
    start("tunnel", "ssh -T -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes "
                    f"-R 80:127.0.0.1:{API_PORT} nokey@localhost.run")
    return tunnel_url_from_log(r"https://[a-z0-9.-]+\.lhr\.life", 90)
TUNNEL_FN = {"cloudflare-named": t_cloudflare_named, "ngrok": t_ngrok, "cloudflare": t_cloudflare, "localhost.run": t_localhost_run}
def tunnel_up():
    errors = []
    for name in TUNNELS:
        try:
            url = TUNNEL_FN[name]()
            if url: print(f"   tunnel: {name} -> {url}"); return url
        except Exception as e:
            stop("tunnel"); errors.append(f"{name}: {str(e)[-300:]}"); print(f"   tunnel {name} failed; trying the next")
    raise RuntimeError("no tunnel could be opened (TUNNELS = " + str(TUNNELS) + "):\n" + "\n".join(errors) +
                       "\nAdd the NGROK_AUTHTOKEN secret (free at ngrok.com) or CLOUDFLARE_TUNNEL_TOKEN + CLOUDFLARE_TUNNEL_URL, then run this cell again.")
def announce(url):
    topic = "mbox-" + hashlib.sha256(("announce:" + BOX_TOKEN).encode()).hexdigest()[:40]
    t = int(time.time())
    msg = {"box": BOX_NAME, "url": url, "t": t, "deadline": int(DEADLINE), "sig": hmac.new(BOX_TOKEN.encode(), f"{BOX_NAME}|{url}|{t}".encode(), "sha256").hexdigest()}
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://ntfy.sh/{topic}", data=json.dumps(msg).encode()), timeout=15).close()
        print("   address announced: your PC will find it automatically")
    except Exception as e: print(f"   could not announce ({type(e).__name__}); pass the url below with --url")
def network_up():
    url = tunnel_up()
    if ANNOUNCE: announce(url)
    return url
PUBLIC_URL = network_up()
h = api_get("/health")
print("\n================ BOX READY ================")
print("  box   :", BOX_NAME, "| model:", h["model"], h["quant"], "| thinking:", "on" if h["thinking"] else "off")
print("  GPUs  :", f"{h['layout']}, {h['slots']} requests at once sharing {h['ctx_per_slot']:,} tokens of context (one request may use all)")
print("  web   :", "  ".join(f"{k} {'ok' if v else 'FAILED'}" for k, v in WEB_OK.items()) or "not checked",
      "| ladder:", " > ".join(h["fetch"]["methods"]), "| proxies:", h["fetch"]["proxies"]["total"])
print("  url   :", PUBLIC_URL)
print("  PC    : python box_client.py research \"your question\"   -> research/<name>/report.md + sources/ + images/")
print("          ask = quick cited answer, fetch URL = one page, batch FILE = many jobs, chat = no web, proxy = OpenAI-compatible")
print("          (add  --url", PUBLIC_URL, " if auto-find does not work)")
print("===========================================")

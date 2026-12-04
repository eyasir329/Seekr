def api_ok(): return alive("api") and wait_http(f"http://127.0.0.1:{API_PORT}/ping", timeout=15)
def net_ok(): return alive("tunnel") and wait_http(PUBLIC_URL + "/ping", timeout=20)
fails = {"api": 0, "net": 0}; last_beat = 0
try:
    while time.time() < DEADLINE:
        for name, ok in (("api", api_ok), ("net", net_ok)): fails[name] = 0 if ok() else fails[name] + 1
        for name in LLM_RUN:
            if name in LLM_PORTS and not alive(name):
                print(time.strftime("%H:%M:%S"), f"model server {name} died; restarting\n" + log_tail(name, 6)); restart_llm(name)
        if fails["api"] >= 2: print(time.strftime("%H:%M:%S"), "API down; restarting\n" + log_tail("api", 8)); start_api(); fails["api"] = 0
        if fails["net"] >= 2:
            print(time.strftime("%H:%M:%S"), "tunnel down; reopening"); fails["net"] = 0
            try: PUBLIC_URL = network_up(); print("   new url:", PUBLIC_URL)
            except Exception as e: print("   no tunnel yet, trying again in a minute:", str(e)[-200:])
        try: h = api_get("/health")
        except Exception: h = {}
        if DISPLAY and not alive("xvfb"): print(time.strftime("%H:%M:%S"), "virtual screen died; restarting"); start("xvfb", "Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp")
        busy = (h.get("jobs") or {}).get("running", 0) + (h.get("jobs") or {}).get("queued", 0)
        if IDLE_STOP_MIN and not busy and h.get("idle_s", 0) > IDLE_STOP_MIN * 60:
            print(f"{time.strftime('%H:%M:%S')} idle for {IDLE_STOP_MIN} min: stopping to save GPU quota (run the notebook again when needed)"); break
        if time.time() - last_beat > 300:
            last_beat = time.time()
            try: print(f"{time.strftime('%H:%M:%S')} alive | {(DEADLINE-time.time())/3600:.1f} h left | idle {h.get('idle_s')} s | requests {h.get('requests')} | "
                       f"jobs {h.get('jobs')} | pages by method {h.get('fetch', {}).get('by_method')}, blocked {h.get('fetch', {}).get('blocked')} | "
                       f"searches {h.get('search', {}).get('queries')} | in flight {[v['inflight'] for v in h.get('backends', {}).values()]}")
            except Exception as e: print("heartbeat:", repr(e)[:100])
        time.sleep(30)
finally:
    for n in ["tunnel", "api", "xvfb"] + list(LLM_RUN): stop(n)
    print("box stopped after %.1f h" % ((time.time() - T0) / 3600))
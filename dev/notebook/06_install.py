sh(f'{sys.executable} -m pip install -q --no-warn-conflicts -U fastapi uvicorn httpx huggingface_hub '
   '"curl_cffi>=0.15" "ddgs>=9.5" "trafilatura>=2.0" markdownify lxml beautifulsoup4 pillow pymupdf')
sh(f'{sys.executable} -m pip install -q --no-warn-conflicts hf_xet', check=False)     # faster model download
sh("mkdir -p llmbox logs cache")
print(sh(f"{sys.executable} -m pip list 2>/dev/null | grep -iE '^(fastapi|uvicorn|httpx|curl.cffi|ddgs|trafilatura|pymupdf) '").stdout)

BROWSERS_OK = {}                                           # "browser" / "camoufox" -> True when installed and launchable
def install_browsers():
    """Patchright + real Chrome (Chromium if Chrome fails), Camoufox, and Xvfb for headed runs. Runs in a thread."""
    t0 = time.time()
    if HEADED_BROWSERS:
        r = sh("apt-get install -y -qq xvfb > logs/apt-xvfb.log 2>&1 || (apt-get update -qq && apt-get install -y -qq xvfb >> logs/apt-xvfb.log 2>&1)", check=False)
        if r.returncode: print("   xvfb could not be installed: browsers run headless (logs/apt-xvfb.log)")
    if "browser" in FETCH_METHODS:
        r = sh(f"{sys.executable} -m pip install -q --no-warn-conflicts patchright", check=False)
        if not r.returncode:
            r = sh(f"{sys.executable} -m patchright install --with-deps chrome > logs/browser-install.log 2>&1", check=False)
            if r.returncode:                                 # Chrome's .deb did not install: Patchright's own Chromium
                r = sh(f"{sys.executable} -m patchright install --with-deps chromium >> logs/browser-install.log 2>&1", check=False)
        BROWSERS_OK["browser"] = not r.returncode
    if "camoufox" in FETCH_METHODS:
        r = sh(f'{sys.executable} -m pip install -q --no-warn-conflicts "camoufox[geoip]"', check=False)
        if not r.returncode:
            sh(f"{sys.executable} -m patchright install-deps firefox >> logs/browser-install.log 2>&1", check=False)   # Firefox's system libraries
            r = sh(f"{sys.executable} -m camoufox fetch > logs/camoufox-install.log 2>&1", check=False)
        BROWSERS_OK["camoufox"] = not r.returncode
    print(f"   browsers installed in {time.time() - t0:.0f}s: {BROWSERS_OK or 'none'}" + ("" if all(BROWSERS_OK.values()) else "  (see logs/*install.log)"))
browser_thread = threading.Thread(target=install_browsers, daemon=True)
if INSTALL_BROWSERS:
    browser_thread.start()
else:
    FETCH_METHODS = [m for m in FETCH_METHODS if m not in ("browser", "camoufox")]

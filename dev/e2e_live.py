"""End to end on your PC, with the real web and a fake model: fake llama-server + the box API + box_client.py.

  python dev/e2e_live.py [--keep]
Starts dev/fake_llm.py and the API (dev/box/server.py) on local ports, then runs the client's research (report and
collect modes), fetch, search, extract and ask commands against them and checks what they write. Needs the internet
and the box's packages (requirements-box.txt); the browser methods are used only if their browsers are installed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
TOKEN = "e2e-token-0123456789abcdef"
LLM_PORT, API_PORT = 18181, 18000


def wait(url, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return
        except Exception:
            time.sleep(0.3)
    raise SystemExit(f"{url} did not come up")


def client(*args, timeout=900):
    env = {**os.environ, "BOX_TOKEN": TOKEN}
    r = subprocess.run([PY, str(ROOT / "box_client.py"), "--url", f"http://127.0.0.1:{API_PORT}", *args], capture_output=True, text=True,
                       timeout=timeout, env=env, cwd=WORK)
    print(f"$ box_client.py {' '.join(args)}  -> exit {r.returncode}")
    if r.returncode:
        print(r.stdout[-2000:], r.stderr[-3000:])
        raise SystemExit("client command failed")
    return r


WORK = Path(tempfile.mkdtemp(prefix="box-e2e-"))


def main():
    procs = []
    try:
        procs.append(subprocess.Popen([PY, str(ROOT / "dev" / "fake_llm.py"), str(LLM_PORT)]))
        env = {**os.environ, "BOX_TOKEN": TOKEN, "LLM_BACKENDS": f"http://127.0.0.1:{LLM_PORT}", "JOBS_DIR": str(WORK / "jobs"),
               "WS_CACHE_DIR": str(WORK / "cache"), "PYTHONPATH": str(ROOT / "dev" / "box"),
               "BOX_CONFIG": json.dumps({"model": "fake", "plan_queries": 2, "max_sources": 4})}
        procs.append(subprocess.Popen([PY, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(API_PORT), "--log-level", "warning"],
                                      env=env, cwd=str(ROOT / "dev" / "box")))
        wait(f"http://127.0.0.1:{LLM_PORT}/health"); wait(f"http://127.0.0.1:{API_PORT}/ping")

        client("research", "alpaca fleece natural colours", "--depth", "1", "--pages", "4", "--max-images", "6", "--out", "out")
        rep = next((WORK / "out").glob("alpaca-fleece*/report.md"))
        text = rep.read_text()
        assert "## Sources" in text and "[1]" in text, text[:500]
        srcs = list((rep.parent / "sources").glob("*.md"))
        imgs = list((rep.parent / "images").glob("*")) if (rep.parent / "images").exists() else []
        print(f"   report {len(text)} chars, {len(srcs)} sources, {len(imgs)} images -> {rep}")
        assert srcs

        client("research", "--mode", "collect", "--url", "https://en.wikipedia.org/wiki/Alpaca", "--no-search", "--out", "out2")
        assert next((WORK / "out2").glob("*/sources/01-*.md")).read_text().count("alpaca") > 5

        r = client("fetch", "https://quotes.toscrape.com/js/")
        print("   fetch js page:", r.stderr.strip().splitlines()[-1][:160])
        client("fetch", "https://en.wikipedia.org/wiki/Llama", "--out", "pages")
        page = next((WORK / "pages").glob("*/page.md"))
        print(f"   fetch --out: {page} with {len(list(page.parent.glob('images/*')))} images")

        r = client("search", "llama.cpp releases", "--limit", "5")
        assert "[1]" in r.stdout, r.stdout
        r = client("extract", "https://en.wikipedia.org/wiki/Alpaca", "--instruction", "the page title")
        assert json.loads(r.stdout)[0]["data"]["title"], r.stdout
        r = client("ask", "what is an alpaca", "--limit", "3")
        assert "Sources:" in r.stdout, r.stdout[-800:]
        (WORK / "q.txt").write_text("# a comment\nhttps://en.wikipedia.org/wiki/Vicu%C3%B1a\nllama wool uses\n", encoding="utf-8")
        client("batch", "q.txt", "--mode", "collect", "--pages", "2", "--no-images", "--out", "batch")
        index = (WORK / "batch" / "index.md").read_text()
        assert index.count("report.md") == 2, index
        r = client("jobs")
        assert r.stdout.count("done") >= 5, r.stdout
        h = json.loads(client("--health").stdout)
        print("   health: fetch", h["fetch"]["by_method"], "| engines", h["search"]["engines"], "| jobs", h["jobs"])
        print("\nE2E OK  (files in", WORK, ")")
    finally:
        for p in procs:
            p.terminate()
        if "--keep" not in sys.argv:
            shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    main()

import os, sys, re, json, time, glob, shutil, hashlib, hmac, threading, subprocess, urllib.request, urllib.error
from pathlib import Path
T0 = time.time(); DEADLINE = T0 + SESSION_HOURS * 3600
def sh(cmd, check=True):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and r.returncode: raise RuntimeError(f"{cmd}\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
    return r
def secret(name):
    v = os.environ.get(name)
    if not v:
        try:
            from kaggle_secrets import UserSecretsClient; v = UserSecretsClient().get_secret(name)
        except Exception: v = None
    return v
BOX_TOKEN = (secret("BOX_TOKEN") or "").strip()
if len(BOX_TOKEN) < 16: raise RuntimeError("Secret BOX_TOKEN is missing or shorter than 16 chars: Kaggle -> Add-ons -> Secrets, tick it for this notebook.")
OPTIONAL_SECRETS = ("HF_TOKEN", "FIRECRAWL_API_KEY", "PROXIES", "SEARXNG_URL", "JINA_API_KEY", "SEARCH_PROXY")
for s in OPTIONAL_SECRETS:
    if secret(s): os.environ[s] = secret(s).strip()
out = subprocess.run(["nvidia-smi", "--query-gpu=index,name,memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout
GPUS = []                                                  # [(name, MiB)]
for l in out.strip().splitlines():
    p = [x.strip() for x in l.split(",")]
    if len(p) == 3 and p[2].isdigit(): GPUS.append((p[1], int(p[2])))
if not GPUS: raise RuntimeError("No GPU: Settings -> Accelerator -> 'GPU T4 x2', then run again.")
print("GPUs:", *[f"{i}: {n}, {m} MiB" for i, (n, m) in enumerate(GPUS)], sep="\n   ")
if len(GPUS) < 2 and GPU_LAYOUT == "split": print("NOTE: one GPU only. Settings -> Accelerator -> 'GPU T4 x2' gives two: the model (16 GiB) needs both to fit;\n"
                                                         "      on one GPU part of it stays in CPU memory (works, several times slower).")
print(f"model {MODEL} ({LLM_REPO}) | thinking {'on' if THINKING else 'off'} | session ends in {SESSION_HOURS} h | idle stop {IDLE_STOP_MIN} min")
n_proxies = len([p for p in re.split(r"[\s,]+", os.environ.get("PROXIES", "")) if "://" in p])
print(f"token length {len(BOX_TOKEN)} (never printed) | HF token: {'yes' if os.environ.get('HF_TOKEN') else 'no'}")
print(f"web: free search engines + fetch ladder | Firecrawl key: {'yes' if os.environ.get('FIRECRAWL_API_KEY') else 'no (optional)'} | "
      f"proxies: {n_proxies or 'none (Kaggle IP)'} | SearXNG: {'yes' if os.environ.get('SEARXNG_URL') else 'no'} | Jina key: {'yes' if os.environ.get('JINA_API_KEY') else 'no'}")
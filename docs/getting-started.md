# Getting started

## 1. The Kaggle notebook

1. Sign in at [kaggle.com](https://www.kaggle.com) and verify your phone number (needed for GPUs and internet).
2. **Create → New Notebook → File → Import Notebook**, and choose [`seekr.ipynb`](../seekr.ipynb).
3. In the right panel: **Session options → Accelerator → GPU T4 ×2** and **Internet → On**.
4. **Add-ons → Secrets**: add the secrets below and tick **attached** for this notebook.

| Secret | Needed | What for |
|---|---|---|
| `BOX_TOKEN` | **yes** | the password of your box, 16+ characters (e.g. `python -c "import secrets; print(secrets.token_urlsafe(24))"`) |
| `FIRECRAWL_API_KEY` | no | fetch method 4 (stealth proxies) for pages the free methods can't get; optional search engine |
| `PROXIES` | no | residential/mobile proxies, one per line: needed for sites that block datacenter IPs |
| `SEARXNG_URL` | no | your own SearXNG instance (JSON format enabled), as one more search engine |
| `SEARCH_PROXY` | no | a proxy for the search engines only, if they refuse Kaggle's IP |
| `JINA_API_KEY` | no | higher limits for the `reader` fetch method |
| `HF_TOKEN` | no | faster or gated model downloads |
| `NGROK_AUTHTOKEN` | no | a tunnel without Cloudflare's rate limit (free at ngrok.com); `NGROK_DOMAIN` = your free static domain, so the address never changes |
| `CLOUDFLARE_TUNNEL_TOKEN`, `CLOUDFLARE_TUNNEL_URL` | no | your own Cloudflare tunnel (Zero Trust → Networks → Tunnels; public hostname → `http://localhost:8000`) and its `https://` hostname |

5. **Save Version → Save & Run All (Commit)**. A committed run keeps going when you close the browser tab.
6. Open the version's log and wait for:

```
================ BOX READY ================
  box   : llm | model: inkling-2-mini IQ4_NL | thinking: on
  GPUs  : split, 4 requests at once sharing <the largest that fits> tokens of context (one request may use all)
  web   : search ok  http ok  browser ok  camoufox ok | ladder: http > browser > camoufox > reader > archive | proxies: 0
  url   : https://xxxx.trycloudflare.com
```

The first start takes about 10 minutes (llama.cpp, the 16.4 GiB model, Chrome and Camoufox are downloaded, then each is
tested). The box stops by itself after `IDLE_STOP_MIN` minutes without requests (never while a job runs) and at
`SESSION_HOURS`, to save your 30 GPU-hours a week.

## 2. Your PC

You need Python 3.10 or newer, and nothing else.

1. Download [`box_client.py`](../box_client.py) into a folder.
2. In the same folder, create a file named `.box_token` containing exactly your `BOX_TOKEN`.
3. Check the connection:

```bash
python box_client.py --health
```

The client finds the box by itself: the notebook posts the tunnel's address, signed with your token, to a private
[ntfy.sh](https://ntfy.sh) topic derived from the token, and the client checks the signature. If that doesn't work,
pass the address from the log: `python box_client.py --url https://xxxx.trycloudflare.com --health`.

## 3. First research

```bash
python box_client.py research "what are the main differences between llama.cpp and vLLM?"
```

You will see the planned queries, each page as it is read (with the fetch method that got it), the report as the model
writes it, and finally the folder it was saved in:

```
research/what-are-the-main-differences-between-llama-cpp-and-vllm-1a2b3c/
  report.md   sources/   images/   meta.json
```

Next: [Usage](usage.md) for every command, [Configuration](configuration.md) to tune the box.

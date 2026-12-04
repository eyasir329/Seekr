# Troubleshooting

## The client can't find the box

- Wait for **BOX READY** in the notebook's log; the address exists only from then on.
- `.box_token` must hold exactly the `BOX_TOKEN` secret (the client strips spaces and newlines).
- Pass the address by hand: `python box_client.py --url https://xxxx.trycloudflare.com --health`.
- ntfy.sh blocked on your network: use `--url` (or set `BOX_URL`).

## `quick tunnel provisioning failed with status 429`

Cloudflare rate-limits quick tunnels, and Kaggle machines share addresses. The box retries, then falls back to
localhost.run. For a tunnel that never hits this, add the `NGROK_AUTHTOKEN` secret (free account) or your own Cloudflare
tunnel (`CLOUDFLARE_TUNNEL_TOKEN` + `CLOUDFLARE_TUNNEL_URL`); see [Getting started](getting-started.md). If the model is
already up, rerun only the tunnel cell and the ones after it.

## `web : search FAILED`

All search engines refused Kaggle's IP at that moment. `--health` shows each engine's last error under `search.last_errors`.
Fixes: try again later; add `SEARXNG_URL` (your own instance) or `SEARCH_PROXY`; set `FIRECRAWL_SEARCH = True` with a key.

## `browser FAILED` / `camoufox FAILED` at start

See `logs/browser-install.log` and `logs/camoufox-install.log` in the notebook's output. The ladder still works without
them (http, firecrawl, reader, archive). Common causes: internet off; apt mirrors slow (rerun); a new Chrome needing a
newer Patchright (the notebook installs the newest each run).

## A page comes back as "every method failed"

`meta.json` (or the `failed` event) lists every attempt and why:

| Reason | Meaning | What helps |
|---|---|---|
| `datadome challenge page` / `perimeterx …` / `HTTP 403 from akamai` on all methods | the site judges the IP | `PROXIES` (residential), `FIRECRAWL_API_KEY` |
| `cloudflare challenge page` on http only, then ok in browser | normal: the ladder worked | nothing |
| `skipped: the site does not answer this machine` | DNS/timeout from Kaggle | the reader/archive methods try instead |
| `the page is built by JavaScript` | app shell over HTTP | a browser method (installed by default) |
| `archive: no snapshot` | never archived | nothing more to try |
| `not a page (image/…, application/zip)` | the URL is a file | fetch it another way |

Run `python dev/live_check.py --url <that url>` on your PC to see which method gets it from a home connection.

## Reports are thin or cite little

- More pages and rounds: `--pages 15 --depth 3`.
- Recent topics: `--recent month`; your own wording: `--query "…"` (repeatable).
- The model reads `REPORT_CONTEXT_CHARS` of the best passages (`auto`: all that fits in the job's share of the context, shown in BOX READY); more pages (`--pages 30`) fill it.
- `--mode collect` gives you all the material without the model, to read yourself or give to another model.
- `## Citation check` at the end of a report lists figures that were not found word for word in the pages they cite.
  Often they are rounded or converted ("1.2 billion" for "1,200 million"); otherwise check them in the source before using them.
- A question about recent events with few pages: freshness may have left old pages out (`meta.json` → `skipped`).
  Name the window yourself (`--recent month`) or give your own `--query`.

## The box stopped by itself

`IDLE_STOP_MIN` minutes without requests (jobs count as activity), or `SESSION_HOURS` reached. Run the notebook again.
Bundles on the box are lost when it stops: download them before (`python box_client.py job <id>`).

## Out of GPU memory / model too slow

`cudaMalloc failed: out of memory` with about 15800 MiB "on device 0": the whole model went to one GPU. Either the
session has **one** GPU (choose **Settings → Accelerator → GPU T4 ×2**; on one GPU the box still starts with part of the
experts in CPU memory), or llama.cpp placed it without `--fit`: with Inkling, `-ngl 99 --tensor-split` puts everything on
GPU 0, so the box uses `--fit` (llama.cpp b12952 or newer). With an older llama.cpp, use the `inkling-2-mini-small` preset.


See the model notes in the notebook (section 4) and set `GPU_LAYOUT = "replicate"` or fewer `SLOTS`. The web side uses
CPU and RAM only; with many browser tabs lower `BROWSER_TABS`.

**Why ~16 tokens/s on 2×T4**: Inkling loops 12 of its 24 layers three times. llama.cpp spreads the 48 executions over the
GPUs by count rather than by weight, so each token crosses between the cards several times. On two RTX 5060 Ti,
keeping the loop on one card took decode speed from 25 to 52 tokens/s ([llama.cpp #33040](https://github.com/ggml-org/llama.cpp/issues/33040),
still open on 2026-12-04). On two 15 GiB T4s that placement leaves little room for context, and `--fit` refuses a split
you set yourself ("tensor_split already set by user, abort"). When the issue is fixed upstream, set `LLAMA_CPP_REF` to
that release.

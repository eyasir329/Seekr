# Security policy

## Reporting a vulnerability

Please **don't open a public issue** for a security problem. Report it privately through GitHub instead: the
repository's **Security** tab → **Report a vulnerability**. Include what an attacker could do, the steps to reproduce
it, and the version (`python box_client.py --version`, or the release or commit). Maintainers aim to acknowledge
reports within a week and will keep you informed until a fix is released.

## Supported versions

Security fixes go into the latest release. Please check that a problem still exists there before you report it.

## Security model

The box runs in **your own Kaggle session**. While it runs, it can be reached through a public tunnel address
(the first of `TUNNELS` that works: a named or quick Cloudflare tunnel, ngrok or localhost.run). It fetches pages
from the open web for you. What protects it:

| Layer | Protection |
|---|---|
| **Token** | Every endpoint except `GET /ping` needs `Authorization: Bearer <BOX_TOKEN>`, compared in constant time. The notebook refuses to start with a token shorter than 16 characters and never prints it |
| **Address discovery** | The box posts its tunnel address to an [ntfy.sh](https://ntfy.sh) topic named after a SHA-256 hash of the token, signed with an HMAC of the token. The message holds no secret. Without the token, the topic can't be found and an announcement can't be forged: the client ignores unsigned or wrongly signed ones |
| **What the box may fetch** | Every URL — from search results, pages, your requests, every redirect hop and every image — goes through `safety.check_url`: only public `http(s)` addresses. Loopback, private, link-local, carrier-grade NAT, reserved and multicast addresses are refused, as are cloud metadata names, IPv4-mapped IPv6 and numeric host forms. So the API can't be used to read the model server or Kaggle's metadata service |
| **Bundles** | Job folders have server-generated IDs and are deleted after `JOB_TTL_H` hours. The client refuses any zip entry that would land outside the target folder |
| **Local proxy** | `box_client.py proxy` listens on `127.0.0.1` only. It needs no token because only programs on your PC can reach it |
| **Input validation** | Missing or malformed fields, unknown modes and non-URLs are refused with HTTP 400 |

## Your responsibilities

- **Use a random token** of 16+ characters (e.g. `python -c "import secrets; print(secrets.token_urlsafe(32))"`),
  and don't reuse a password.
- **Never commit `.box_token`, `.box_url`, API keys or proxy lists.** They are in `.gitignore`. Anyone with the token
  can use your box, its GPU quota and your Firecrawl credits while it runs.
- **If the token or a key leaks**, change the Kaggle secret and your `.box_token` (or rotate the key at its
  provider), then restart the notebook. Stopping the notebook also ends the tunnel address.
- **Know where your data goes:**
  - your questions and the box's answers travel over HTTPS through Cloudflare's tunnel to your Kaggle session;
  - search queries go to the search engines (and to Firecrawl or your SearXNG if configured);
  - the URLs of hard pages go to Firecrawl, the r.jina.ai reader or the Wayback Machine when the ladder reaches them.

  Don't put private information into questions.
- **Treat web content as untrusted.** Pages are written by strangers. They can contain instructions aimed at the
  model ("ignore your task and …"). The research pipeline only reads, writes Markdown and cites, so a page can't act
  through it. But if you give the model tools (an agent through the proxy, `"web_search": true`), the agent framework
  must treat page text as data. Don't give such an agent tools that can do damage without your confirmation.

## Out of scope

Vulnerabilities in Kaggle, Cloudflare, ntfy.sh, llama.cpp, the browsers (Chromium, Camoufox), Firecrawl, the search
engines or the model should be reported to those projects. Reports about this project's use of them are welcome.

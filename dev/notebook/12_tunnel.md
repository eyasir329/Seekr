## 7. Public address (only the API is exposed, and it needs the token)

The first of `TUNNELS` that works: your own Cloudflare tunnel or ngrok if their secrets are attached (no rate limits, a
fixed address), else a Cloudflare quick tunnel (retried if Cloudflare rate-limits Kaggle's shared IPs), else
localhost.run over SSH. The address is announced, signed with your token, so `box_client.py` finds it by itself.
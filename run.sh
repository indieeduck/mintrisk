#!/bin/bash
# Start/restart MintRisk API on :8791 with a public cloudflared quick tunnel.
cd "$(dirname "$0")" || exit 1
pkill -f "python3 server.py" 2>/dev/null; sleep 1
nohup python3 server.py >> server.log 2>&1 &
sleep 2
if ! pgrep -f "cloudflared tunnel --url http://127.0.0.1:8791" >/dev/null; then
  nohup /home/ubuntu/.local/bin/cloudflared tunnel --url http://127.0.0.1:8791 --no-autoupdate > /tmp/cf-mintrisk.log 2>&1 &
  sleep 12
fi
grep -o "https://[a-z0-9-]*\.trycloudflare\.com" /tmp/cf-mintrisk.log | head -1 | tee tunnel_url.txt
curl -s -m 20 "http://127.0.0.1:8791/healthz"

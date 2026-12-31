#!/bin/bash
# Start/restart MintRisk API on :8791 behind Tailscale Funnel (stable public URL).
cd "$(dirname "$0")" || exit 1
pkill -f "python3 server.py" 2>/dev/null; sleep 1
PUBLIC_BASE="${PUBLIC_BASE:-$(cat public_base.txt 2>/dev/null)}" nohup python3 server.py >> server.log 2>&1 &
sleep 2
if ! sudo -n tailscale funnel status 2>/dev/null | grep -q "proxy http://127.0.0.1:8791"; then
  sudo -n tailscale funnel --bg 8791 >/dev/null 2>&1
  sleep 3
fi
URL=$(sudo -n tailscale status --json 2>/dev/null | python3 -c "import sys,json; print('https://'+json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))" 2>/dev/null)
[ -z "$URL" ] && URL="https://mintrisk.tailb50df0.ts.net"
echo "$URL" > stable_url.txt
echo "$URL"
curl -s -m 25 "http://127.0.0.1:8791/healthz"

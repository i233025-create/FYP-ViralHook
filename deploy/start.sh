#!/usr/bin/env bash
# Turn the lab-PC deployment ON (deploy/README.md). Nothing starts at boot;
# deploy/stop.sh turns it all off again.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
UNITS="$HOME/.config/systemd/user"
ENVF="$HOME/.config/viralhook/demo.env"

[ -f "$ENVF" ] || { echo "Missing $ENVF (deployment settings, see README)"; exit 1; }
for port in 8000 5173; do
  if ss -ltn "sport = :$port" | grep -q LISTEN && ! systemctl --user is-active -q viralhook-backend; then
    echo "Port $port is in use (a hand-started uvicorn / npm run dev?) — stop it first."; exit 1
  fi
done

echo "1/4 Building the frontend…"
cd "$ROOT/frontend_extracted/frontend"
[ -d node_modules ] || npm ci
npm run build --silent >/dev/null

echo "2/4 Starting the services…"
mkdir -p "$UNITS"
cp "$ROOT"/deploy/viralhook-*.service "$UNITS/"
systemctl --user daemon-reload
if ss -ltn "sport = :11434" | grep -q LISTEN && ! systemctl --user is-active -q viralhook-ollama; then
  echo "   (Ollama already running by hand — using it)"
  systemctl --user start viralhook-backend viralhook-frontend
else
  systemctl --user start viralhook-ollama viralhook-backend viralhook-frontend
fi

echo "3/4 HTTPS through Tailscale…"
# Without HTTPS certificates enabled, tailscale prints an approval link and waits
timeout 30 tailscale serve --bg 5173 || echo "   ! tailscale serve did not finish: enable HTTPS Certificates in the Tailscale admin console (DNS page), then: tailscale serve --bg 5173"

echo "4/4 Checking…"
sleep 8
"$ROOT/deploy/check.sh"

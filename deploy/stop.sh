#!/usr/bin/env bash
# Turn the lab-PC deployment OFF: no Tailscale address, no services.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
tailscale serve reset 2>/dev/null && echo "Tailscale serve: off"
systemctl --user stop viralhook-frontend viralhook-backend viralhook-ollama 2>/dev/null
for s in viralhook-frontend viralhook-backend viralhook-ollama; do
  printf "  %-22s %s\n" "$s" "$(systemctl --user is-active $s 2>/dev/null)"
done
echo "Deployment is off. For local development: uvicorn server:app --reload + npm run dev (and ollama serve)."

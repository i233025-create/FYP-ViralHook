#!/usr/bin/env bash
# Is the deployment up? Each line: OK / FAIL and what it checked.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fail=0
ok()  { printf "  OK    %s\n" "$1"; }
bad() { printf "  FAIL  %s\n" "$1"; fail=1; }

for s in viralhook-backend viralhook-frontend; do
  [ "$(systemctl --user is-active $s 2>/dev/null)" = active ] && ok "service $s" || bad "service $s  (journalctl --user -u $s -n 50)"
done
curl -sf -m 5 http://127.0.0.1:11434/api/tags >/dev/null && ok "Ollama answers" || bad "Ollama on :11434"
for m in qwen2.5:7b qwen2.5:14b; do
  ollama list 2>/dev/null | grep -q "^$m" && ok "model $m" || bad "model $m missing (ollama pull $m)"
done
curl -sf -m 5 http://127.0.0.1:8000/health >/dev/null && ok "backend /health" || bad "backend on :8000"
curl -sf -m 5 http://127.0.0.1:5173/ >/dev/null && ok "frontend page" || bad "frontend on :5173"
curl -sf -m 5 http://127.0.0.1:5173/api/health >/dev/null && ok "frontend → /api → backend" || bad "/api proxy"

URL="https://$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys;print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null)"
tailscale serve status 2>/dev/null | grep -q 5173 && ok "tailscale serve → $URL" || bad "tailscale serve (run: tailscale serve --bg 5173)"
ENVF="$HOME/.config/viralhook/demo.env"
for k in APP_ENV JWT_SECRET COOKIE_SECURE ALLOWED_ORIGINS; do
  grep -q "^$k=" "$ENVF" 2>/dev/null && ok "demo.env $k" || bad "demo.env $k not set"
done
grep -q "^VIDEO_PYTHON=" "$ROOT/.env" && ok ".env VIDEO_PYTHON" || bad ".env VIDEO_PYTHON not set"
grep -q "^ALLOWED_ORIGINS=.*$URL" "$ENVF" 2>/dev/null && ok "ALLOWED_ORIGINS has $URL" || bad "ALLOWED_ORIGINS must include $URL"
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>/dev/null | sed 's/^/  GPU   /'
[ $fail = 0 ] && echo "All good — open $URL on the laptop." || echo "Something is down (see FAIL above)."
exit $fail

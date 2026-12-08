# Lab PC deployment (FYP evaluation)

Backend, Ollama and all models run on the lab GPU PC. The laptop only opens a
browser at the PC's private HTTPS address over Tailscale.

```
Laptop browser ──Tailscale HTTPS──► lab PC
                                    tailscale serve :443 → vite preview 127.0.0.1:5173 (built app)
                                                          └─ /api → uvicorn 127.0.0.1:8000
                                    Ollama 127.0.0.1:11434, GPU models, video venv renders
```

Frontend and API share one origin, so the session cookies are first-party
(`SameSite=Lax`, `Secure`). Nothing but `tailscale serve` is reachable from outside.

PC address: **https://gpu-lab-precision-3680.tailaa6719.ts.net**

**Only switched on for testing and on the evaluation day.** Nothing starts at
boot; `deploy/stop.sh` turns everything off again.

## One-time setup (done 2026-12-04)

1. **Tailscale on the PC** (sudo): `curl -fsSL https://tailscale.com/install.sh | sh`,
   `sudo tailscale up`, `sudo tailscale set --operator=$USER`.
2. **Tailscale admin console → DNS**: turn on *MagicDNS* and *HTTPS Certificates*.
3. **Laptop**: install the Tailscale app, log in with the same account.
4. **Deployment settings** live in `~/.config/viralhook/demo.env` (outside the repo,
   read only by the backend service; `.env` stays the dev config):
   `APP_ENV=production`, a fixed `JWT_SECRET`, `COOKIE_SECURE=1`,
   `ALLOWED_ORIGINS` / `FRONTEND_URL` = the PC address.

## On / off

| What | Command |
|---|---|
| **Turn ON** (builds the frontend, starts Ollama + backend + frontend, Tailscale HTTPS, checks) | `deploy/start.sh` |
| **Turn ON the released version** (last `main` that passed CD) | `deploy/release.sh` |
| **Turn OFF** (Tailscale address off, services stopped) | `deploy/stop.sh` |
| Is everything up? | `deploy/check.sh` |
| Logs | `journalctl --user -u viralhook-backend -f` (or `-frontend`, `-ollama`) |
| After a backend code change (while on) | `systemctl --user restart viralhook-backend` |
| After a frontend code change (while on) | `deploy/start.sh` again |

Before `start.sh`, stop any hand-started `uvicorn` / `npm run dev` (ports 8000 / 5173).
After `stop.sh`, local development works as before (`uvicorn server:app --reload`,
`npm run dev`, `ollama serve`).

## Demo rules

- One render at a time (the GPU is at its limit with Wan). The server queues renders.
- Test from the laptop on a **mobile hotspot** before the evaluation.
- Fallbacks if Tailscale fails on the day:
  - `tailscale funnel --bg 5173` — public HTTPS URL, laptop needs no Tailscale
    (add the funnel URL to `ALLOWED_ORIGINS` if it differs).
  - `cloudflared tunnel --url http://localhost:5173` — add the printed URL to `ALLOWED_ORIGINS`, restart the backend.
  - The recorded screen capture of the full demo.

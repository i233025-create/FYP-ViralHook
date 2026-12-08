# ViralHook — AI-Driven Content Production System

> Final Year Project — School of Computing
> Team: Rabeeha Kamran (i233025) · Zainab Tahir (i230042) · Hashaam Waheed Bhatti (i230002)
> Supervisor: Dr. Muhammad Bilal

## What is ViralHook?

ViralHook learns how a short-video creator talks, looks and edits from their own
videos, then helps them make the next one: a trending topic, checked facts, three
scripts in their voice, a production plan, and a finished video or a Premiere Pro
project.

**Core contribution:** creator-specific multimodal RAG (text + visual + audio). Scripts
and videos are scored against the creator's measured style and compared with a generic
baseline.

Everything runs on local models (Ollama, Whisper, CLIP, Kokoro, LTX / Wan). Only
research and stock footage use the internet.

## How it works

```
Creator's videos
   │  Module 1: Whisper transcripts → LLM profile per video → ChromaDB → text profile
   │  Module 2: CLIP, shots, captions, colours, audio → Qdrant → multimodal profile
   ▼
Trend Agent      what to make: recent YouTube Shorts, clustered, matched to the creator
   ▼
Fact Agent       what is true: only for factual topics (Tavily, PubMed, Wikipedia)
   ▼
Scripting Agent  three scripts with different hooks, scored, rewritten when weak;
   │             lines without a source are replaced
   ▼
Production plan  editable, scene by scene
   ├─► Module 3: Premiere Pro XML
   └─► Module 4, Video Agent: voiceover → shots → visuals → captions → MP4 + scores
   ▼
Publish          caption, then schedule or mark as posted
```

`pipeline/graph.py` connects the Trend, Fact and Scripting agents with LangGraph. In the
app the creator picks the topic between research and scripting, so the graph starts with
a topic there. The Video Agent runs as a separate background job.

Full description: [docs/SYSTEM_ARCHITECTURE.md](docs/SYSTEM_ARCHITECTURE.md).

## Project structure

```
server.py                    FastAPI app: AI endpoints and background jobs
backend/                     accounts, billing, content library, workspaces, database
module1_style_extraction/    Module 1: transcripts and text profile
module2_multimodal_rag/      Module 2: visual and audio profile
pipeline/
  agents/research_agent.py   Trend Agent (YouTube; Instagram source is optional)
  agents/fact_agent.py       Fact Agent: sourced facts and the script fact check
  agents/scripting_agent.py  Scripting Agent and its evaluator
  agents/video_agent.py      Video Agent: script → MP4 and measured scores
  graph.py, state.py         LangGraph graph and its shared state
  safety.py                  guard rails (strict, family-friendly by default)
  json_to_premiere_xml.py    Module 3: Premiere XML export
  video/                     Module 4 parts: voice, shots, visuals, renderer, evaluator
frontend_extracted/frontend/ React 18 + Vite + Tailwind
experiments/                 experiments behind the design choices (see below)
tests/backend/               automated tests
deploy/                      lab PC deployment over Tailscale
data/                        user workspaces and database (git-ignored)
```

## Setup

Needed: Python 3.11, Node.js 20+, FFmpeg, [Ollama](https://ollama.com). An NVIDIA GPU is
needed for AI video clips (tested on an RTX 4000 Ada, 20 GB).

**1. App environment**

```bash
python3.11 -m venv ~/.venvs/viralhook
source ~/.venvs/viralhook/bin/activate
pip install -r module1_style_extraction/requirements.txt -r pipeline/requirements.txt
pip install open-clip-torch==2.24.0 "scenedetect[opencv]==0.6.4" librosa==0.10.2 \
            soundfile==0.12.1 qdrant-client==1.9.1 wordfreq==3.1.1
```

**2. Video environment.** Module 4 needs a newer PyTorch than Module 1, so renders run in
their own environment:

```bash
python3.11 -m venv ~/.venvs/viralhook-video
~/.venvs/viralhook-video/bin/pip install torch==2.8.0 torchvision==0.23.0 \
    --index-url https://download.pytorch.org/whl/cu128
~/.venvs/viralhook-video/bin/pip install -r pipeline/video/requirements.txt
```

**3. Models**

```bash
ollama pull qwen2.5:3b     # default model
ollama pull qwen2.5:7b     # video profiles and safety check
ollama pull qwen2.5:14b    # scripts, facts, trends and shot prompts
```

**4. Settings.** Create `.env` in the project root. [pipeline/.env.example](pipeline/.env.example)
lists every option.

| Variable | Needed? | Purpose |
|---|---|---|
| `YOUTUBE_API_KEY` | For trends | YouTube Data API (10,000 free units a day, about 1,200 per new search) |
| `SCRIPT_MODEL` | Recommended | `qwen2.5:14b` for scripts, facts and trends |
| `VIDEO_PYTHON` | For video | Full path of `~/.venvs/viralhook-video/bin/python` |
| `VIDEO_CLIP_MODEL` | Optional | `ltx` (about 3 min per video) or `wan14` (better, about 15 min) |
| `TAVILY_API_KEY` | Optional | Web pages and recent news for the Fact Agent |
| `PEXELS_API_KEY`, `PIXABAY_API_KEY` | Optional | Stock footage |
| `GROQ_API_KEY` | Optional | Only with `LLM_PROVIDER=groq` |

**5. Frontend**

```bash
cd frontend_extracted/frontend && npm install
```

## Run

```bash
ollama serve                                                  # if it is not running yet
~/.venvs/viralhook/bin/python -m uvicorn server:app --port 8000   # project root
npm run dev                                                   # frontend_extracted/frontend
```

Open `http://localhost:5173`. API docs: `http://localhost:8000/docs`.

- The database is created and updated when the server starts.
- Verification and password-reset emails are **printed in the backend terminal**.
- Payments are a demo; no card is charged.
- `VITE_USE_REAL_BACKEND=false` in `frontend_extracted/frontend/.env.local` runs the UI on
  mock data. `http://localhost:5173/?preview=<screen>` then opens any screen directly.

### Updating a creator profile

"Update my style" offers two ways, with up to 10 videos per upload:

- **Add to my profile:** only the new videos are analysed, and the profile is then built
  from the old and new ones together (at most 50). Videos it already has are skipped.
- **Start over:** the profile is built from the new videos only.

The previous profile is kept in the user's `archive/` folder and comes back if the update
fails.

## Tests

```bash
~/.venvs/viralhook/bin/python -m pytest tests -q
```

About 640 tests. They need no GPU, LLM, API key or internet connection.

## Main API endpoints

All except `/`, `/health`, the public plans and the sign-in routes need a signed-in user.

| Endpoint | Purpose |
|---|---|
| `/auth/*` | Sign up, sign in, sessions, email verification, password reset |
| `POST /onboarding/upload` → `GET /onboarding/status/{id}` | Learn the style from videos |
| `POST /onboarding/new-creator` | Starting profile without videos |
| `GET /onboarding/profile` | The creator profile |
| `POST /research/start` → `GET /jobs/{id}` | Trend Agent |
| `POST /script/start` → `GET /jobs/{id}` | Fact Agent and Scripting Agent |
| `POST /export/xml` | Premiere Pro XML |
| `POST /assets/upload`, `POST /assets/match` | The creator's own photos, matched to scenes |
| `POST /video/generate` → `GET /video/status/{id}` | Render a video |
| `POST /video/visual-options`, `POST /video/edit` | Change one scene of a finished video |
| `/content`, `/publish/*`, `POST /captions/generate` | Library, scheduling, captions |
| `/billing/*` | Plans, usage, demo checkout |

## Experiments

| Folder | Question |
|---|---|
| [rag_e1](experiments/rag_e1/README.md) | Which search method best finds a creator's own past reels? |
| [rag_e3](experiments/rag_e3/README.md) | Can the system pick the right creator photo for each scene? |
| [rag_e4](experiments/rag_e4/README.md) | How good are Roman Urdu transcripts, and do they change the scripts? |
| [trend_e1](experiments/trend_e1/README.md) | YouTube or Instagram as the trend source? |
| video_e5 | Which local model makes the best video clips (LTX, Wan 2.2)? |

## Known limits

- Scripts are **source-checked, not guaranteed true**. An LLM decides whether a line matches
  a fact, so creators should read health and science scripts before posting.
- A topic is called a "trend" only when its growth was measured from daily snapshots, so a
  niche needs research runs on more than one day.
- Nothing is posted to Instagram automatically yet; the creator posts and marks it.
- Three scripts take about 2 to 3 minutes. Videos render one at a time.

## CI/CD and deployment

Feature branch → pull request → CI → merge to `main` → CD.

- **CI** (every push and pull request): flake8, all tests, frontend build.
- **CD** (every merge to `main`): runs CI again, builds the Docker images, starts them and
  checks that they answer, publishes them to GitHub Container Registry, then deploys the UI
  preview to GitHub Pages: https://i233025-create.github.io/FYP-ViralHook/.
  A failed step stops the rest.
- **UI preview**: the real interface with sample data. No AI runs there.
- **Full app**: needs the GPU PC. `deploy/release.sh` puts the last version that passed CD on
  it and starts it; `deploy/stop.sh` turns it off. See [deploy/README.md](deploy/README.md).
- **Docker**: `docker compose up --build` (CPU only, no AI video clips). It uses the Ollama on
  your PC. On Linux, Ollama must also listen on Docker's address: start it with
  `OLLAMA_HOST=172.17.0.1 ollama serve`.

## Team rules

1. Never push directly to `main`; open a pull request from a feature branch.
2. Never commit `.env` files, API keys, videos, model weights or `node_modules/`.
3. Tests must pass before a pull request.
4. The `poc` branch is the frozen mid-evaluation snapshot.
5. Commit messages start with `feat:`, `fix:`, `test:`, `docs:`, `refactor:` or `chore:`.

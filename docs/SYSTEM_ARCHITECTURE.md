# ViralHook — System Architecture and Workflow

_State of the project on 2026-12-04 (branch `feature/full-integration`)._
Diagrams are Mermaid: they render on GitHub, in VS Code (Markdown Preview Mermaid
Support extension) and at https://mermaid.live.

---

## 1. System overview

```mermaid
flowchart TB
    subgraph FE["Frontend — React + Vite (:5173)"]
        S1[Landing / Auth] --> S2[Onboarding] --> S3[Dashboard] --> S4[Ideation / Topic select]
        S4 --> S5[Script] --> S6[Production] --> S7{Output choice}
        S7 --> S8a[XML export]
        S7 --> S8b[Creator photos] --> S8c[Video gen]
        S8a --> S9[Publish]
        S8c --> S9
        S10[Library / Billing / Settings]
        API["services/api.js — all calls, httpOnly cookies, job polling"]
    end

    subgraph BE["Backend — FastAPI server.py (:8000)"]
        AUTH[backend/auth.py<br/>JWT + refresh cookies]
        BILL[backend/billing.py<br/>plans, credits, checkout]
        CONT[backend/content.py<br/>content library, publish, captions]
        WS[backend/workspace.py<br/>data/users/&lt;id&gt;/]
        DB[(SQLite / Postgres<br/>SQLAlchemy + Alembic)]
        JOBS[Background jobs<br/>+ /status polling]
    end

    subgraph AI["AI pipeline"]
        M1[Module 1<br/>Style extraction]
        M2[Module 2<br/>Multimodal RAG]
        RA[Trend Agent]
        FA[Fact Agent]
        SA[Scripting Agent]
        M3[Module 3<br/>Premiere XML + SRT]
        M4[Module 4<br/>Video Agent]
        LLM[local_llm.py<br/>Ollama qwen2.5 / Groq]
        EMB[embeddings.py<br/>MiniLM, multilingual-e5-small]
    end

    FE -- REST/JSON --> BE
    AUTH --- DB
    BILL --- DB
    CONT --- DB
    JOBS --> M1 & M2 & M4
    BE --> RA & M3
    BE -- LangGraph --> FA --> SA
    M1 & M2 --> WS
    M4 --> WS
    RA & FA & SA & M1 & M4 --> LLM
    RA & SA --> EMB
```

### Layers

| Layer | Contents |
|---|---|
| Frontend | `frontend_extracted/frontend` — React + Vite screens, `services/api.js` |
| Backend | `server.py` (AI endpoints, jobs) + `backend/` (auth, billing, content, workspace, db) |
| AI pipeline | `module1_style_extraction/`, `module2_multimodal_rag/`, `pipeline/agents/`, `pipeline/video/` |
| Shared | `pipeline/local_llm.py` (Ollama by default, Groq optional), `pipeline/embeddings.py` |

---

## 2. User journey (end-to-end flow)

```mermaid
sequenceDiagram
    actor C as Creator
    participant FE as Frontend
    participant BE as FastAPI
    participant AI as AI pipeline

    C->>FE: sign up / log in
    FE->>BE: /auth/signup, /auth/login
    C->>FE: onboarding (upload videos or pick niche)
    FE->>BE: /onboarding/upload → poll /onboarding/status
    BE->>AI: Module 1 + Module 2 → creator profile
    C->>FE: find trending topics
    FE->>BE: /research/start → poll /jobs (1 credit)
    BE->>AI: Trend Agent
    C->>FE: pick topic, generate scripts
    FE->>BE: /script/start → poll /jobs (1 credit)
    BE->>AI: content graph: Fact Agent (if factual) → Scripting Agent
    C->>FE: edit scene plan (Production) → saved as Draft (/content)
    alt Export
        FE->>BE: /export/xml
        BE->>AI: Module 3 → XML + SRT
    else AI video
        FE->>BE: /assets/upload, /assets/match (optional photos)
        FE->>BE: /video/generate (1 credit) → poll /video/status
        BE->>AI: Module 4 Video Agent → final.mp4
        C->>FE: swap visual / edit scene
        FE->>BE: /video/visual-options, /video/edit → poll /video/status
    end
    C->>FE: publish
    FE->>BE: /captions/generate, /publish/schedule, /publish/mark-posted
```

| # | Screen | Endpoint | Behind it |
|---|---|---|---|
| 1 | Auth | `/auth/*` | account, session cookies, free plan |
| 2 | Onboarding — experienced | `/onboarding/upload` → `/onboarding/status` | Module 1 + Module 2 on the creator's videos (background job) |
| 2b | Onboarding — new creator | `/onboarding/new-creator` | starter profile from chosen niche / tone / style |
| 3 | Dashboard | `/content`, `/billing/usage` | counts, recent content, credits left |
| 4 | Ideation → Topic select | `/research/start` → `/jobs/{id}` | Trend Agent |
| 5 | Script | `/script/start` → `/jobs/{id}` | Fact Agent (factual topics) → Scripting Agent |
| 6 | Production | `/content` (Draft) | editable scene plan: voiceover, caption, visual idea |
| 7 | Output choice | — | export to editor or AI video |
| 7a | XML export | `/export/xml` | Module 3 |
| 7b | Creator photos | `/assets/upload`, `/assets/match` | SigLIP photo → scene matching (E3) |
| 7c | Video gen | `/video/generate` → `/video/status` | Module 4; then `/video/visual-options`, `/video/edit` |
| 8 | Publish | `/publish/*`, `/captions/generate` | LLM caption, schedule / mark as posted |
| 9 | Library | `/content` | all content and its status |

---

## 3. Backend

```mermaid
flowchart LR
    REQ[HTTP request] --> OG[Origin guard<br/>CSRF protection]
    OG --> AU{auth.get_current_user<br/>vh_access JWT}
    AU -- 401 --> REF[/auth/refresh<br/>rotate vh_refresh/]
    AU --> MET{billing.metered<br/>script / render / research}
    MET -- 402 limit reached --> X[error to UI]
    MET --> EP[Endpoint]
    EP --> WSP[workspace: data/users/&lt;id&gt;/]
    EP --> Q[Background job queue]
    Q -- fail --> RF[meter.refund]
    EP --> DBB[(DB: users, sessions,<br/>plans, usage, content)]
```

- **auth.py** — `vh_access` JWT (15 min) + `vh_refresh` opaque token (30 days, rotated; reuse revokes all sessions). Soft email verification; `require_verified` guards payments / Instagram.
- **billing.py** — per-plan limits per period; `metered()` dependency returns 402 when used up; failed jobs are refunded. Checkout runs in demo mode.
- **content.py** — ContentItem lifecycle: Draft → Exported / Rendered → Scheduled / Posted.
- **workspace.py** — one folder per user; ids validated (12 hex), file names reduced to base names.

---

## 4. Module 1 — Style extraction (text)

```mermaid
flowchart LR
    V[Creator videos<br/>upload / yt-dlp] --> W[Whisper<br/>English + Roman Urdu pass]
    W --> P[Per-video LLM profile<br/>format, topic, hook]
    P --> E[MiniLM embeddings]
    E --> CH[(ChromaDB<br/>transcripts + metadata)]
    P --> AGG[profile_stats + creator_profiler]
    CH --> AGG
    AGG --> OUT[creator_profile.json<br/>tone, hooks, vocabulary, niche]
```

## 5. Module 2 — Multimodal RAG (visual + audio)

```mermaid
flowchart LR
    V[Creator videos] --> F[FFmpeg frames] --> CL[CLIP ViT-B/32<br/>visual embedding]
    V --> SD[PySceneDetect<br/>cuts, shot length]
    V --> AU[librosa<br/>speech rate, energy]
    V --> TX[Whisper text + caption / tone analysis]
    CL & SD & AU & TX --> Q[(Qdrant<br/>named vectors + payload)]
    Q --> SNAP[qdrant_snapshot.json]
    Q --> PROF[creator_profile_multimodal.json<br/>sec per cut, wpm, look]
```

Used later by the Scripting Agent (speech rate, style) and the Video Agent
(cut length, wpm, CLIP centroid = the creator's look).

---

## 6. Trend Agent and Fact Agent

The Research Agent is split in two: the Trend Agent finds **what to make**, the
Fact Agent finds **what is true** about the chosen topic. `pipeline/graph.py`
(LangGraph) runs each only when it is needed:

```mermaid
flowchart LR
    S((Start)) --> Q1{Topic given?}
    Q1 -- no --> TA[Trend Agent<br/>YouTube] --> P{Factual topic?}
    Q1 -- yes: creator picked or typed it --> P
    P -- yes --> FA[Fact Agent<br/>PubMed, Wikipedia, Tavily]
    P -- no: skit, vlog --> SA[Scripting Agent]
    FA --> SA
    SA <-- claims checked against sources --> CH[Fact check]
    SA --> E((3 scripts))
```

In the app the creator always picks the topic, so the server starts the graph
with one; without a topic the graph uses the Trend Agent's best result.

### Trend Agent

```mermaid
flowchart LR
    N[Niche + creator profile] --> QG[LLM writes search queries]
    QG --> SRC{TREND_SOURCE}
    SRC -- youtube V1 --> YT[YouTube Data API v3<br/>Shorts search]
    SRC -- instagram V2 --> IG[Instagram Graph API<br/>Business Discovery + Hashtags]
    YT & IG --> POSTS[Posts in one shape]
    POSTS --> SC[Score vs channel baselines]
    SNAPS[(Daily view snapshots<br/>trend_snapshots.py)] --> SC
    SC --> CLU[Cluster with MiniLM]
    CLU --> DEF[Trend definition check<br/>growth / acceleration]
    DEF --> NAME[LLM names + explains trends]
    NAME --> OUT[Trends + creator-fit score]
```

Every number comes from real posts; the LLM only does language work.
Supports 4 niches and Urdu / Roman Urdu.

## 7. Scripting Agent

```mermaid
flowchart LR
    T[Chosen topic / trend] --> C1[1 Context<br/>profile + real transcripts<br/>+ speech rate → word budget]
    C1 --> C2[2 Retrieve<br/>multilingual-e5-small, E1<br/>3 most similar transcripts]
    C2 --> C3[3 Write<br/>LLM drafts in creator voice]
    C3 --> C4{4 Check<br/>measured metrics:<br/>length, hook, style match}
    C4 -- fails --> FB[Concrete feedback] --> C3
    C4 -- passes --> OUT[Scored scripts<br/>scene plan: voiceover, caption, visual idea]
```

## 8. Module 3 — Premiere XML export

```mermaid
flowchart LR
    PLAN[Scene plan] --> X[json_to_premiere_xml.py]
    X --> XML[FCP XML / xmeml<br/>V1 visuals, V2 captions, A1 voice]
    X --> SRT[SRT captions]
    XML --> ED[Premiere Pro / DaVinci Resolve]
```

---

## 9. Module 4 — Video Agent

### 9.1 Job flow

```mermaid
sequenceDiagram
    participant FE as VideoGenScreen
    participant BE as server.py
    participant VA as video_agent.py (video venv)
    FE->>BE: POST /video/generate {plan, mode, sceneAssets}
    BE->>BE: charge 1 credit, queue job
    BE->>VA: subprocess VIDEO_PYTHON -m pipeline.agents.video_agent --job job.json
    loop progress lines
        VA-->>BE: [VideoAgent] n/7 step detail
        FE->>BE: GET /video/status/{jobId}
        BE-->>FE: step, label, detail
    end
    VA-->>BE: final.mp4, timeline.json, evaluation.json
    BE-->>FE: status done → video player
    Note over BE: on failure → refund the credit
```

The app venv (`~/.venvs/viralhook`, torch 2.2) has no diffusers / kokoro, so
renders run in `~/.venvs/viralhook-video` (torch 2.8) via `VIDEO_PYTHON`.

### 9.2 The 7 steps (`generate_video`)

```mermaid
flowchart TB
    IN[Scene plan + creator profile] --> S1[1 Planning edit style<br/>style_plan.py, creator_visual.py<br/>sec/cut, wpm, captions, CLIP look]
    S1 --> S2[2 Generating voiceover<br/>tts.py — Kokoro at creator wpm<br/>audio length = scene length]
    S2 --> S3[3 Planning shots<br/>shot_planner.py, prompt_writer.py<br/>LLM: query + video prompt per shot]
    S3 --> REL[release_gpu: unload Ollama]
    REL --> S4[4 Fetching visual assets<br/>assets.py, clip_gen.py]
    S4 --> S5[5 Building timeline<br/>timeline.json = single source of truth]
    S5 --> S6[6 Rendering video<br/>renderer.py — FFmpeg 1080x1920,<br/>voice, music, burned captions]
    S6 --> S7[7 Evaluating video<br/>evaluator.py — measured vs profile]
    S7 --> OUT[final.mp4 + timeline.json + evaluation.json]
```

### 9.3 Visual fallback chain (step 4, per shot)

```mermaid
flowchart LR
    SHOT[Shot query + prompts] --> A0{Creator photo?<br/>SigLIP ≥ threshold}
    A0 -- yes --> USE[Use asset]
    A0 -- no --> A1{Stock<br/>Pexels / Pixabay<br/>CLIP ≥ threshold}
    A1 -- yes --> USE
    A1 -- no / animated creator --> A2{AI clip<br/>VIDEO_CLIP_MODEL<br/>ltx ~16 s · wan14 ~2.8 min}
    A2 -- ok --> USE
    A2 -- fail --> A3{SDXL-Lightning still<br/>+ Ken Burns}
    A3 -- ok --> USE
    A3 -- fail --> A4[Placeholder card]
    A4 --> USE
```

Ranking: `rank = CLIP(candidate, query) + w · CLIP(candidate, creator centroid)`;
`w = 0` in generic mode (the baseline), `CREATOR_WEIGHT` in personalised mode.
All assets are cached in `pipeline/cache/video_assets/`.

### 9.4 Editing a finished video (`edit_video`)

```mermaid
flowchart TB
    U1[Swap visual] --> VO[POST /video/visual-options<br/>9 options + 3 LLM suggestions]
    VO --> ED[POST /video/edit kind=swap]
    U2[Edit scene] --> ED2[POST /video/edit kind=text<br/>voiceover / caption / visual]
    ED & ED2 --> LOAD[Load old timeline.json]
    LOAD --> K{edit kind}
    K -- swap option --> RS[reshoot_plan: new prompts / source / take]
    K -- custom / suggestion / new visual --> RP[re-plan scene shots with LLM]
    K -- new voiceover --> TTS[re-voice this scene,<br/>shift later scenes]
    K -- new caption --> CAP[captions only]
    RS & RP --> A4[Step 4 for changed shots only]
    TTS & CAP & A4 --> R[Steps 5–7: timeline, render, evaluate]
    R --> OUT[New job: final.mp4]
```

Swap options: another take, close-up, wide, slow motion, stock, AI clip,
still, my style, custom. Unchanged scenes come from the cache.

### 9.5 Configuration (`.env`)

| Variable | Meaning |
|---|---|
| `VIDEO_PYTHON` | Python of the video venv used for renders |
| `VIDEO_CLIP_MODEL` | `ltx` (fast) or `wan14` (better, ~5× slower) |
| `VIDEO_CLIP_GEN` | `auto` / `ltx` / `off` |
| `PEXELS_API_KEY`, `PIXABAY_API_KEY` | stock footage (skipped without keys) |
| `VIDEO_ALLOW_PEOPLE`, `VIDEO_STOCK_FOR_ANIMATED` | shot content rules |

---

## 9.6 Guard rails (strict mode)

```mermaid
flowchart LR
    IN[Topic / trend / plan /<br/>edit text] --> L1{1 Input check<br/>blocklist EN + Roman Urdu + Urdu<br/>→ LLM classifier qwen2.5:7b}
    L1 -- refused --> R[422 + reason<br/>no credit used]
    L1 --> SA[Scripting Agent<br/>safety rules in prompt]
    SA --> L2{2 Script check}
    L2 -- flagged --> RW[rewrite once with reason] --> L2b{still flagged?}
    L2b -- yes --> DROP[variant dropped]
    L2 & L2b -- ok --> SH[Shot prompts]
    SH --> L3[3 Prompt guard<br/>revealing words rewritten,<br/>dress rule after the subject,<br/>holy figures → non-figurative]
    L3 --> GEN[Wan / LTX / SDXL / stock]
    GEN --> L4{4 Frame check<br/>NSFW ViT + CLIP modesty ≥ 0.80}
    L4 -- rejected --> RT[retry: new seed + dress rule first<br/>→ next source → placeholder]
    L4 -- ok --> USE[timeline]
```

- Negative prompts don't work here (Wan/LTX guidance 1.0, SDXL 0): safety comes from wording + output checks.
- Calibration (cached assets, 142 clips): CLIP 0.80 → 10/10 unsafe caught, 1/132 false. Text classifier qwen2.5:7b → 0/42 safe topics blocked, 0/10 unsafe missed.
- Incident prompt (2026-12-03) re-generated with LTX: raw 3/3 bare-chested, guarded 3/3 clothed.
- Every render's `evaluation.json` / `result.json` has a `safety` report (visuals checked / rejected, reasons).
- Research trends are filtered with the blocklist; captions are checked before and after the LLM.

## 10. Data layout

```mermaid
flowchart LR
    DB[(data/viralhook.db<br/>users, sessions, plans,<br/>usage, content items)]
    subgraph U["data/users/&lt;user_id&gt;/"]
        I[input_videos/ chroma_db/<br/>creator_profile.json — M1]
        M[creator_profile_multimodal.json<br/>qdrant_snapshot.json — M2]
        AS[assets/&lt;library_id&gt;/ — photos]
        VD[videos/&lt;job_id&gt;/<br/>final.mp4 timeline.json evaluation.json — M4]
        AR[archive/&lt;stamp&gt;/ — old profiles]
        CM[creator_meta.json]
    end
    CACHE[pipeline/cache/video_assets/<br/>stock, LTX, Wan, SDXL]
```

## 11. Runtime / deployment

```mermaid
flowchart LR
    BR[Browser] --> VITE[npm run dev :5173]
    VITE --> UV[uvicorn server:app :8000<br/>~/.venvs/viralhook]
    UV --> OL[Ollama qwen2.5<br/>local LLM]
    UV --> VV[video_agent subprocess<br/>~/.venvs/viralhook-video]
    VV --> GPU[RTX 4000 Ada 20 GB<br/>Kokoro, CLIP, LTX / Wan, SDXL]
    OL --> GPU
```

| Piece | Where |
|---|---|
| Frontend | `npm run dev` (port 5173) |
| Backend + Modules 1–3 + agents | `~/.venvs/viralhook`, uvicorn (port 8000) |
| Video renders | `~/.venvs/viralhook-video` subprocess |
| LLM | Ollama (local), Groq optional |
| GPU | RTX 4000 Ada, 20 GB — unload Ollama before Wan |
| Containers | `Dockerfile.backend`, `Dockerfile.frontend`, `docker-compose.yml` |

Start:
```bash
cd ~/FYP-ViralHook && ~/.venvs/viralhook/bin/uvicorn server:app --port 8000
cd ~/FYP-ViralHook/frontend_extracted/frontend && npm run dev
```

## 12. Not live yet

- **Instagram publishing** — needs Meta app review and a public video URL; Publish schedules or records "posted".
- **Payments** — demo checkout; provider webhook wired but no real gateway.
- **Wan 14B** — integrated, ~15 min per full video; use LTX or cached results for the live demo.

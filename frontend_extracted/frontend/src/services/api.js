// ─────────────────────────────────────────────────────────────────────────────
// VIRALHOOK — API SERVICE LAYER
//
// Real backend (FastAPI, uvicorn server:app --port 8000) is the default for
// everything: accounts, billing, onboarding (new + experienced), research,
// scripting, XML export, AI video, the content library, captions and
// scheduling. Instagram itself is not connected (backend/content.py says why),
// so "publish now" records a post the creator made themselves.
//
// The UI calls the API at /api on its own origin (Vite dev proxy, nginx in
// Docker), so session cookies are first-party. Sessions are httpOnly cookies:
// this file never sees a token. A 401 triggers one silent /auth/refresh and a
// retry; if that fails, the app returns to the sign-in screen.
//
// Override in frontend/.env.local:
//   VITE_USE_REAL_BACKEND=false        → whole UI on mock data (offline demo)
//   VITE_API_TARGET=http://host:8000   → where the dev proxy sends /api
// ─────────────────────────────────────────────────────────────────────────────

import {
  MOCK_USERS,
  MOCK_NEW_CREATOR_PROFILE,
  MOCK_EXPERIENCED_CREATOR_PROFILE,
  MOCK_TRENDING_TOPICS,
  MOCK_SCRIPT_VARIANTS,
  MOCK_FAILED_VARIANTS,
  MOCK_PRODUCTION_PLAN,
  generateMockXML,
  MOCK_VIDEO_TIMELINE,
  MOCK_INSTAGRAM_ACCOUNT,
  MOCK_CAPTION,
  MOCK_CONTENT_HISTORY,
} from '../data/mockData'

/** Wait this many milliseconds. */
const delay = (ms) => new Promise((r) => setTimeout(r, ms))
const PROFILE_POLL_MS = 2000

// ── Backend switch ─────────────────────────────────────────────────────────
export const USE_REAL_BACKEND = import.meta.env.VITE_USE_REAL_BACKEND !== 'false'
export const API_BASE = import.meta.env.VITE_API_BASE || '/api'

/** An API failure with the HTTP status (0 = server unreachable). */
export class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.status = status
  }
}

// FastAPI sends `detail` as a string, or as a list of field errors (422).
function detailMessage(detail) {
  if (!detail) return ''
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail.map((d) => {
      const field = d.loc?.[d.loc.length - 1]
      if (field === 'email') return 'Please enter a valid email address.'
      return field ? `${field}: ${d.msg}` : d.msg
    }).join(' ')
  }
  if (typeof detail === 'object' && detail.message) return detail.message
  return String(detail)
}

// The app shell registers what to do when a session can't be renewed.
let onSessionExpired = () => {}
/** Set what happens when the session can't be renewed. */
export function setSessionExpiredHandler(fn) { onSessionExpired = fn }

// Several requests may get a 401 at once; they share one refresh call.
let refreshing = null
/** Renew the session; requests at the same time share one renewal. */
function refreshSession() {
  refreshing ||= fetch(`${API_BASE}/auth/refresh`, { method: 'POST', credentials: 'include' })
    .then((r) => r.ok)
    .catch(() => false)
    .finally(() => { refreshing = null })
  return refreshing
}

/**
 * The one way to call the backend. Sends the session cookies, renews an
 * expired session once and retries, and turns errors into ApiError with a
 * readable message.
 */
async function request(path, { method = 'GET', json, form, retry = true } = {}) {
  const init = { method, credentials: 'include', headers: {} }
  if (json !== undefined) {
    init.headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(json)
  }
  if (form) init.body = form

  let res
  try {
    res = await fetch(`${API_BASE}${path}`, init)
  } catch {
    throw new ApiError("Can't reach the ViralHook server. Check that the backend is running.", 0)
  }
  if (res.status === 401 && retry && !path.startsWith('/auth/')) {
    if (await refreshSession()) return request(path, { method, json, form, retry: false })
    onSessionExpired()
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    const error = new ApiError(detailMessage(err.detail) || `Server error ${res.status}`, res.status)
    // 402 = a plan limit is used up: the app shows the upgrade pop-up wherever it happened
    if (res.status === 402 && typeof err.detail === 'object') {
      error.billing = err.detail
      window.dispatchEvent(new CustomEvent('vh:out-of-credits', { detail: err.detail }))
    }
    throw error
  }
  return res.status === 204 ? null : res.json()
}

/** POST JSON to the API. */
const apiFetch = (path, body) => request(path, { method: 'POST', json: body })

const JOB_POLL_MS = 1500
const MAX_OFFLINE_MS = 60000

/**
 * request() that rides out a short connection loss (Wi-Fi reconnecting, backend
 * restarting): retries while the server can't be reached, up to maxMs. Only for
 * calls that are safe to repeat.
 */
async function steadyRequest(path, options, maxMs = MAX_OFFLINE_MS) {
  const giveUpAt = Date.now() + maxMs
  for (;;) {
    try {
      return await request(path, options)
    } catch (err) {
      const unreachable = err.status === 0 || err.status >= 500   // the dev proxy answers 500 when the backend is down
      if (!unreachable || Date.now() > giveUpAt) throw err
      await delay(JOB_POLL_MS)
    }
  }
}

/**
 * Start a background job (POST → { jobId }) and wait for its result on
 * GET /jobs/{jobId}. Starting twice is safe: the backend joins a running job.
 */
async function runJob(startPath, body, onProgress) {
  const { jobId } = await steadyRequest(startPath, { method: 'POST', json: body }, 5000)
  for (;;) {
    await delay(JOB_POLL_MS)
    const job = await steadyRequest(`/jobs/${jobId}`)
    if (job.step && onProgress) onProgress({ id: job.step, detail: job.detail })
    if (job.status === 'done') return job.result
    if (job.status === 'error') throw new ApiError(detailMessage(job.error) || 'Something went wrong.', job.httpStatus)
  }
}

// ── Auth ──────────────────────────────────────────────────────────────────────

/** POST /auth/login → { user } */
export async function loginUser({ email, password }) {
  if (!USE_REAL_BACKEND) {
    await delay(600)
    const user = MOCK_USERS.find((u) => u.email === email && u.password === password)
    if (!user) throw new ApiError('Wrong email or password.', 401)
    const { password: _, ...safe } = user
    return { user: { ...safe, emailVerified: true } }
  }
  return request('/auth/login', { method: 'POST', json: { email, password } })
}

/** POST /auth/signup → { user } (signed in; a verification email is sent) */
export async function signupUser({ name, email, password }) {
  if (!USE_REAL_BACKEND) {
    await delay(600)
    return { user: { id: 'u_' + Date.now(), name, email, emailVerified: true } }
  }
  return request('/auth/signup', { method: 'POST', json: { name, email, password } })
}

/** POST /auth/logout — ends this device's session (best effort). */
export async function logoutUser() {
  if (!USE_REAL_BACKEND) return
  await request('/auth/logout', { method: 'POST' }).catch(() => {})
}

/**
 * The signed-in user, or null. Renews an expired access cookie once, so a
 * returning visitor with a valid refresh cookie stays signed in.
 */
export async function getCurrentUser() {
  if (!USE_REAL_BACKEND) return null
  try {
    return (await request('/auth/me')).user
  } catch (err) {
    if (err.status !== 401) throw err
  }
  if (!(await refreshSession())) return null
  try {
    return (await request('/auth/me')).user
  } catch (err) {
    if (err.status === 401) return null
    throw err
  }
}

/** Verify the email with the token from the link. */
export const verifyEmail = (token) => request('/auth/verify-email', { method: 'POST', json: { token } })
/** Send the verification email again. */
export const resendVerification = () => request('/auth/resend-verification', { method: 'POST' })
/** Email a password reset link. */
export const requestPasswordReset = (email) => request('/auth/forgot-password', { method: 'POST', json: { email } })
/** Set a new password with the token from the link. */
export const resetPassword = (token, password) =>
  request('/auth/reset-password', { method: 'POST', json: { token, password } })

/** GET /onboarding/profile → the signed-in user's creator profile, or null if none yet. */
export async function getCreatorProfile() {
  if (!USE_REAL_BACKEND) return null
  try {
    return (await request('/onboarding/profile')).profile
  } catch (err) {
    if (err.status === 404) return null
    throw err
  }
}

// ── Creator Onboarding ────────────────────────────────────────────────────────

/**
 * POST /onboarding/new-creator { name, handle, niche, contentPreferences }
 * Returns: { profile } — a real starting profile, so research and scripts work before any upload.
 */
export async function createNewCreatorProfile(formData) {
  if (USE_REAL_BACKEND) {
    return apiFetch('/onboarding/new-creator', {
      name: formData.name, handle: formData.handle, niche: formData.niche,
      contentPreferences: formData.contentPreferences || '',
    })
  }
  await delay(800)
  return { profile: MOCK_NEW_CREATOR_PROFILE(formData) }
}

/**
 * POST /onboarding/upload (videos + handle + niche) → poll GET /onboarding/status/{jobId}
 * → GET /onboarding/profile. The backend saves the videos as the new creator,
 * runs Module 1 (text RAG) + Module 2 (multimodal) and builds the REAL profile.
 * onStep({ id, label, detail }) fires on every progress change.
 */
export async function processCreatorVideos({ files = [], handle, niche, mode = 'replace', onStep }) {
  if (USE_REAL_BACKEND) {
    const form = new FormData()
    files.forEach((f) => form.append('files', f, f.name))
    form.append('handle', handle || '')
    form.append('niche', niche || '')
    form.append('mode', mode)

    const { jobId } = await request('/onboarding/upload', { method: 'POST', form })

    for (;;) {
      await delay(PROFILE_POLL_MS)
      const job = await steadyRequest(`/onboarding/status/${jobId}`)
      if (onStep) onStep({ id: job.step, label: job.stepLabel, detail: job.detail })
      if (job.status === 'error') throw new Error(job.error || 'Profile extraction failed')
      if (job.status === 'done') break
    }

    const params = new URLSearchParams({ handle: handle || '', niche: niche || '' })
    return { profile: (await request(`/onboarding/profile?${params}`)).profile }
  }

  const steps = [
    { id: 1, label: 'Uploading videos', duration: 1200 },
    { id: 2, label: 'Transcribing & extracting text style (Module 1)', duration: 1500 },
    { id: 3, label: 'Building creator knowledge base', duration: 1800 },
    { id: 4, label: 'Visual & audio analysis (Module 2)', duration: 2000 },
    { id: 5, label: 'Generating creator profile', duration: 1200 },
  ]
  for (const step of steps) {
    await delay(step.duration)
    onStep(step)
  }
  return { profile: MOCK_EXPERIENCED_CREATOR_PROFILE(handle, niche) }
}

// ── Research / Trends ─────────────────────────────────────────────────────────

/**
 * POST /research/start → poll GET /jobs/{jobId}
 * Returns: { topics }
 */
export async function fetchTrendingTopics({ niche, onStep }) {
  const steps = [
    { id: 1, label: 'Analysing recent trends' },
    { id: 2, label: 'Filtering by niche' },
    { id: 3, label: 'Comparing creator relevance' },
    { id: 4, label: 'Ranking topics' },
  ]

  if (USE_REAL_BACKEND) {
    // Emit steps manually while the real call runs (the job reports no progress)
    for (let i = 0; i < steps.length - 1; i++) {
      if (onStep) onStep(steps[i])
      await delay(400)
    }
    const data = await runJob('/research/start', { niche: niche || 'Tech' })
    if (onStep) onStep(steps[steps.length - 1])
    return data  // { topics: [...] }
  }

  for (const step of steps) {
    await delay(900)
    if (onStep) onStep(step)
  }
  return { topics: MOCK_TRENDING_TOPICS }
}

// ── Script Generation ─────────────────────────────────────────────────────────

/**
 * POST /script/start → poll GET /jobs/{jobId}
 * Returns: { variants } | { failed: true, variants }
 */
export async function generateScripts({ topic, trend = null, creatorProfile, mode = 'full_pipeline', forceFail = false, onStep }) {
  const steps = [
    { id: 1, label: 'Checking if the topic needs facts' },
    { id: 2, label: 'Fact Agent: researching sources' },
    { id: 3, label: 'Scripting Agent: variant A' },
    { id: 4, label: 'Scripting Agent: variant B' },
    { id: 5, label: 'Scripting Agent: variant C' },
  ]

  if (USE_REAL_BACKEND && !forceFail) {
    // Real progress from the content graph; step ids match steps below
    return runJob('/script/start', { topic, trend, niche: creatorProfile?.niche || 'Tech', mode }, onStep)
  }

  for (const step of steps) {
    await delay(700)
    if (onStep) onStep(step)
  }
  if (forceFail) {
    return { failed: true, variants: MOCK_FAILED_VARIANTS(topic) }
  }
  return { failed: false, variants: MOCK_SCRIPT_VARIANTS(topic).map((v) => ({ ...v, id: `${mode}_${v.id}`, mode })) }
}

// ── Production Plan ───────────────────────────────────────────────────────────

/**
 * The selected script variant → production plan, saved as a Draft in the
 * creator's library (POST /content). plan.contentId links later steps
 * (XML export, video, publish) to that library item. All `variants` are saved
 * with it, so the draft can show its scripts, scores and sources again.
 */
export async function buildProductionPlan(scriptVariant, { niche = '', variants = [] } = {}) {
  const scenes = scriptVariant?.scenes || []
  const lastEnd = scenes.length > 0 ? scenes[scenes.length - 1].endTime : '00:30'
  const plan = {
    id: 'pp_' + Date.now(),
    title: scriptVariant?.topic || 'ViralHook Production',
    totalDuration: lastEnd,
    scenes,
    variants,
    variantId: scriptVariant?.id,
  }
  if (!USE_REAL_BACKEND) {
    await delay(400)
    return { plan }
  }
  const { contentId: _, ...planToSave } = plan
  const item = await apiFetch('/content', {
    title: plan.title.slice(0, 255), topic: (scriptVariant?.topic || '').slice(0, 255), niche: niche.slice(0, 80),
    hookType: scriptVariant?.hookType || '', overall: scriptVariant?.overall ?? null, plan: planToSave,
  })
  return { plan: { ...plan, contentId: item.id } }
}

/** PATCH /content/{id} — record progress on a library item. Best effort: never blocks the workflow. */
export async function updateContent(contentId, fields) {
  if (!USE_REAL_BACKEND || !contentId) return null
  try {
    return await request(`/content/${contentId}`, { method: 'PATCH', json: fields })
  } catch (err) {
    console.warn('Could not update the library item', err)
    return null
  }
}

// ── XML Export ────────────────────────────────────────────────────────────────

/**
 * POST /export/xml
 * Returns: { xml: string }
 */
export async function exportXML({ plan, onStep }) {
  const steps = [
    { id: 1, label: 'Preparing timeline' },
    { id: 2, label: 'Mapping clips' },
    { id: 3, label: 'Building tracks' },
    { id: 4, label: 'Adding timestamps' },
    { id: 5, label: 'Adding captions' },
    { id: 6, label: 'Generating XML' },
  ]

  if (USE_REAL_BACKEND) {
    for (let i = 0; i < steps.length - 1; i++) {
      if (onStep) onStep(steps[i])
      await delay(300)
    }
    const data = await apiFetch('/export/xml', { plan })
    if (onStep) onStep(steps[steps.length - 1])
    return data  // { xml: string }
  }

  for (const step of steps) {
    await delay(600)
    if (onStep) onStep(step)
  }
  return { xml: generateMockXML(plan) }
}

// ── AI Video Generation ───────────────────────────────────────────────────────

// Same order as pipeline/agents/video_agent.py STEPS
export const VIDEO_STEPS = [
  { id: 1, label: 'Planning edit style' },
  { id: 2, label: 'Generating voiceover' },
  { id: 3, label: 'Planning shots' },
  { id: 4, label: 'Fetching visual assets' },
  { id: 5, label: 'Building timeline' },
  { id: 6, label: 'Rendering video' },
  { id: 7, label: 'Evaluating video' },
]
const VIDEO_POLL_MS = 1500

/**
 * POST /video/generate → poll GET /video/status/{jobId}
 * onStep({ id, label, detail }) fires on every progress change.
 * Returns: { timeline, videoUrl, evaluation, mode }   (videoUrl null when mocked)
 */
export async function generateAIVideo({ plan, mode = 'personalised', assetLibraryId = null, sceneAssets = null, onStep }) {
  if (USE_REAL_BACKEND) {
    const { variants: _, ...planToRender } = plan || {}   // the other scripts are not needed to render
    const { jobId } = await apiFetch('/video/generate', { plan: planToRender, mode, assetLibraryId, sceneAssets })
    return pollVideoJob(jobId, onStep)
  }

  for (const step of VIDEO_STEPS) {
    await delay(step.id === 6 ? 1500 : 400)
    if (onStep) onStep(step)
  }
  return { timeline: MOCK_VIDEO_TIMELINE(plan?.scenes), videoUrl: null, evaluation: null, mode }
}

/** Poll GET /video/status/{jobId} until the render (or edit) is done. */
async function pollVideoJob(jobId, onStep) {
  for (;;) {
    await delay(VIDEO_POLL_MS)
    const job = await steadyRequest(`/video/status/${jobId}`)
    if (job.step && onStep) onStep({ id: job.step, label: job.stepLabel, detail: job.detail })
    if (job.status === 'error') throw new Error(job.error || 'Video generation failed')
    if (job.status === 'done') {
      return finishedVideo(job, jobId)
    }
  }
}

/** A finished job from the server → what the video screen shows. */
const finishedVideo = (job, jobId) => ({
  timeline: MOCK_VIDEO_TIMELINE(job.timeline),   // adds thumbnailBg colours
  videoUrl: `${API_BASE}${job.videoUrl}`,
  evaluation: job.evaluation,
  mode: job.mode,
  jobId,
})

/** The finished video of a saved draft, or null if there is none. */
export async function getSavedVideo(jobId) {
  if (!USE_REAL_BACKEND || !jobId) return null
  try {
    const job = await request(`/video/status/${jobId}`)
    return job.status === 'done' ? finishedVideo(job, jobId) : null
  } catch {
    return null      // the file is gone: the draft still opens with its script and plan
  }
}

// Generic "swap visual" choices (mock mode; the backend fills the hints with the scene's subject)
const MOCK_VISUAL_OPTIONS = [
  { id: 'another_take', label: 'Another take', hint: 'A new version of the same shot', available: true },
  { id: 'close_up', label: 'Close-up', hint: 'Move in on the detail', available: true },
  { id: 'wide', label: 'Wide shot', hint: 'Show the whole place around it', available: true },
  { id: 'slow_motion', label: 'Slow motion', hint: 'Same shot, dramatic and slowed down', available: true },
  { id: 'stock', label: 'Real footage', hint: 'Stock video from Pexels / Pixabay', available: true },
  { id: 'ai_clip', label: 'AI video clip', hint: 'A generated moving clip', available: true },
  { id: 'still', label: 'Still image + zoom', hint: 'A generated picture with a slow camera move (fastest)', available: true },
  { id: 'my_style', label: 'In my style', hint: 'Push your measured look', available: true },
]

/**
 * POST /video/visual-options { jobId, scene }
 * → { current, options: [{ id, label, hint, available, slow, reason? }], suggestions: [string] }
 */
export async function getVisualOptions({ jobId, scene }) {
  if (USE_REAL_BACKEND && jobId) return apiFetch('/video/visual-options', { jobId, scene })
  await delay(400)
  return { current: '', options: MOCK_VISUAL_OPTIONS, suggestions: [] }
}

/**
 * POST /video/edit → poll like a render. Changes one scene of a finished video:
 *   swap: { option, description? }            new visual for the scene
 *   text: { voiceover?, caption?, visual? }   only the fields that changed
 * The other scenes are reused, so it is much faster than a full render.
 * Returns the same shape as generateAIVideo (new jobId / videoUrl).
 */
export async function editVideo({ jobId, scene, kind, onStep, ...fields }) {
  if (USE_REAL_BACKEND && jobId) {
    const { jobId: editId } = await apiFetch('/video/edit', { jobId, scene, kind, ...fields })
    return pollVideoJob(editId, onStep)
  }
  for (const id of kind === 'text' && fields.voiceover ? [2, 4, 6, 7] : [3, 4, 6, 7]) {
    await delay(500)
    if (onStep) onStep(VIDEO_STEPS[id - 1])
  }
  return null      // mock mode: the screen applies the change locally
}

// ── Creator photos (experiment E3: SigLIP match → creator review) ─────────────

/** Backend photo URLs are relative; blob: URLs (mock mode) are used as-is. */
export const photoUrl = (url) => (!url || url.startsWith('blob:') ? url : `${API_BASE}${url}`)

/**
 * POST /assets/upload (multipart files[]) → { libraryId, photos: [{ name, url }] }
 */
export async function uploadCreatorPhotos(files) {
  if (USE_REAL_BACKEND) {
    const form = new FormData()
    files.forEach((f) => form.append('files', f, f.name))
    return request('/assets/upload', { method: 'POST', form })
  }
  await delay(500)
  return { libraryId: 'mock', photos: files.map((f) => ({ name: f.name, url: URL.createObjectURL(f) })) }
}

/**
 * POST /assets/match { libraryId, plan }
 * → { threshold, photos, scenes: [{ index, segment, clipIdea, ranked: [{ name, score }], suggested }] }
 * `suggested` is the best photo above the threshold (null → stock / generated);
 * the creator confirms or swaps it before rendering.
 */
export async function matchCreatorPhotos({ libraryId, plan, photos = [] }) {
  if (USE_REAL_BACKEND) return apiFetch('/assets/match', { libraryId, plan })
  await delay(600)
  return {
    threshold: 0.064,
    photos,
    scenes: (plan?.scenes || []).map((sc, index) => ({
      index, segment: sc.segment, clipIdea: sc.visual || sc.clip_idea || '',
      ranked: photos.map((p) => ({ name: p.name, score: null })), suggested: null,
    })),
  }
}

// ── Publishing ────────────────────────────────────────────────────────────────

/** GET /publish/account → { account: { handle, connected, followers, avatar } } */
export async function getInstagramAccount() {
  if (USE_REAL_BACKEND) return request('/publish/account')
  await delay(400)
  return { account: MOCK_INSTAGRAM_ACCOUNT }
}

/**
 * POST /publish/mark-posted { contentId, caption, postUrl } — Instagram is not
 * connected, so the creator posts the video and this records it as Published.
 */
export async function publishNow({ contentId, caption, postUrl = '' }) {
  if (USE_REAL_BACKEND) {
    if (!contentId) throw new ApiError('This video is not in your library yet. Go back and pick the script again.', 400)
    return apiFetch('/publish/mark-posted', { contentId, caption, postUrl })
  }
  await delay(1800)
  return { success: true, postId: 'post_' + Date.now() }
}

/** POST /publish/schedule { contentId, caption, scheduledAt } — date + time are the browser's local time. */
export async function schedulePost({ contentId, caption, date, time }) {
  if (USE_REAL_BACKEND) {
    if (!contentId) throw new ApiError('This video is not in your library yet. Go back and pick the script again.', 400)
    const when = new Date(`${date}T${time}`)
    if (Number.isNaN(when.getTime())) throw new ApiError('Pick a valid date and time.', 422)
    return apiFetch('/publish/schedule', { contentId, caption, scheduledAt: when.toISOString() })
  }
  await delay(1200)
  return { success: true, scheduledAt: `${date} ${time}` }
}

/** GET /content → { history, counts } — the creator's own drafts, scheduled and published videos. */
export async function getContentHistory() {
  if (USE_REAL_BACKEND) return request('/content')
  await delay(500)
  return { history: MOCK_CONTENT_HISTORY }
}

/** POST /captions/generate { topic, script, niche } → { caption, source: 'llm' | 'template' } */
export async function generateCaption({ topic, script = [], niche = '' }) {
  if (USE_REAL_BACKEND) return apiFetch('/captions/generate', { topic: (topic || '').slice(0, 255), script, niche })
  await delay(600)
  return { caption: MOCK_CAPTION(topic) }
}

// ── Billing (backend/billing.py) ──────────────────────────────────────────────
// Offline demo (VITE_USE_REAL_BACKEND=false) keeps a fake plan in memory so the
// pricing, checkout and billing pages can still be shown.

const MOCK_PLANS = [
  { id: 'free', name: 'Free', tagline: 'Try ViralHook with your own style', highlight: false,
    prices: { PKR: { month: 0, year: 0 }, USD: { month: 0, year: 0 } },
    limits: { script: 5, render: 0, research: 3 },
    features: { xml_export: true, creator_photos: false, publish: false, schedule: false, profiles: 1 } },
  { id: 'creator', name: 'Creator', tagline: 'For creators posting every week', highlight: true,
    prices: { PKR: { month: 1999, year: 19990 }, USD: { month: 9, year: 90 } },
    limits: { script: 50, render: 10, research: 30 },
    features: { xml_export: true, creator_photos: true, publish: true, schedule: false, profiles: 1 } },
  { id: 'pro', name: 'Pro', tagline: 'For daily posting and small teams', highlight: false,
    prices: { PKR: { month: 4999, year: 49990 }, USD: { month: 19, year: 190 } },
    limits: { script: null, render: 40, research: 100 },
    features: { xml_export: true, creator_photos: true, publish: true, schedule: true, profiles: 3 } },
]
const mockBilling = { plan: 'free', used: { script: 2, render: 0, research: 1 }, cancelAtPeriodEnd: false, sessions: {} }

/** Plan and usage for mock mode. */
function mockMe() {
  const plan = MOCK_PLANS.find((p) => p.id === mockBilling.plan)
  const start = new Date(); start.setDate(1); start.setHours(0, 0, 0, 0)
  const end = new Date(start); end.setMonth(end.getMonth() + 1)
  const usage = Object.fromEntries(Object.entries(plan.limits).map(([m, limit]) => {
    const used = mockBilling.used[m] || 0
    return [m, { used, limit, remaining: limit === null ? null : Math.max(0, limit - used) }]
  }))
  return {
    plan, usage, demoPayments: true,
    period: { start: start.toISOString(), end: end.toISOString() },
    subscription: plan.id === 'free' ? null : { plan: plan.id, interval: 'month', status: 'active',
      currentPeriodEnd: end.toISOString(), cancelAtPeriodEnd: mockBilling.cancelAtPeriodEnd, provider: 'demo' },
  }
}

/** All plans and prices. */
export async function getPlans() {
  if (!USE_REAL_BACKEND) return { plans: MOCK_PLANS, currencies: ['PKR', 'USD'], intervals: ['month', 'year'] }
  return request('/billing/plans')
}

/** The user's plan, usage and subscription. */
export async function getBilling() {
  if (!USE_REAL_BACKEND) return mockMe()
  return request('/billing/me')
}

/** Recent use of credits. */
export async function getUsageHistory() {
  if (!USE_REAL_BACKEND) {
    const now = Date.now()
    return { events: [
      { meter: 'script', at: new Date(now - 3600e3).toISOString(), note: 'Rs 50 vs Rs 500 kulfi' },
      { meter: 'research', at: new Date(now - 86400e3).toISOString(), note: 'Food reviews' },
      { meter: 'script', at: new Date(now - 2 * 86400e3).toISOString(), note: 'Sahiwal kulfi review' },
    ] }
  }
  return request('/billing/usage')
}

/** POST /billing/checkout → { sessionId, url } (the provider's hosted checkout, or our demo page) */
export async function startCheckout({ plan, interval, currency }) {
  if (!USE_REAL_BACKEND) {
    const sessionId = 'mock_' + Date.now()
    const p = MOCK_PLANS.find((x) => x.id === plan)
    mockBilling.sessions[sessionId] = { status: 'open', plan, interval, currency, amount: p.prices[currency][interval] }
    return { sessionId, url: `/checkout/demo?session=${sessionId}`, demo: true }
  }
  return request('/billing/checkout', { method: 'POST', json: { plan, interval, currency } })
}

/** One checkout. */
export async function getCheckout(sessionId) {
  if (!USE_REAL_BACKEND) return { sessionId, ...mockBilling.sessions[sessionId] }
  return request(`/billing/checkout/${sessionId}`)
}

/** Demo provider only: plays the payment provider's "paid" / "failed" webhook. */
export async function completeDemoCheckout(sessionId, outcome) {
  if (!USE_REAL_BACKEND) {
    await delay(900)
    const s = mockBilling.sessions[sessionId]
    if (s && s.status === 'open') {
      s.status = outcome === 'paid' ? 'paid' : 'failed'
      if (s.status === 'paid') { mockBilling.plan = s.plan; mockBilling.cancelAtPeriodEnd = false }
    }
    return { status: s?.status || 'failed' }
  }
  return request('/billing/demo/complete', { method: 'POST', json: { sessionId, outcome } })
}

/** Cancel at the end of the period. */
export async function cancelSubscription() {
  if (!USE_REAL_BACKEND) { mockBilling.cancelAtPeriodEnd = true; return mockMe() }
  return request('/billing/cancel', { method: 'POST' })
}

/** Undo the cancellation. */
export async function resumeSubscription() {
  if (!USE_REAL_BACKEND) { mockBilling.cancelAtPeriodEnd = false; return mockMe() }
  return request('/billing/resume', { method: 'POST' })
}

/** POST /auth/change-password (signs out other devices) */
export async function changePassword(currentPassword, newPassword) {
  if (!USE_REAL_BACKEND) { await delay(600); return null }
  return request('/auth/change-password', { method: 'POST', json: { current_password: currentPassword, new_password: newPassword } })
}

/** Sign out on every device. */
export async function logoutEverywhere() {
  if (!USE_REAL_BACKEND) return null
  return request('/auth/logout-all', { method: 'POST' })
}

// AI video: photo step → rendering progress → preview with measured scores. One scene can
// be edited or get a new visual without rendering the rest again.
import { useState, useEffect, useRef } from 'react'
import { Edit2, RefreshCw, ArrowRight, Play, Images, Clapperboard, Sparkles, Clock, AlertTriangle, PenLine, ListVideo } from 'lucide-react'
import { useApp } from '../../context/AppContext'
import { generateAIVideo, editVideo, getVisualOptions, photoUrl, updateContent, VIDEO_STEPS } from '../../services/api'
import CreatorPhotosStep from './CreatorPhotosStep'
import {
  Btn, Card, Badge, Page, PageHero, Modal, Input, Textarea, ActionBar, Stat, Segmented,
  SegmentTag, SEGMENT_BAR, InfoTip, Spinner, Alert,
} from '../../components/ui'
import JobProgress from '../../components/JobProgress'
import { Stagger, StaggerItem, motion, EASE } from '../../components/motion'

/** 0.82 → "82". */
const pct = (v) => (v === null || v === undefined ? '—' : `${Math.round(v * 100)}`)

const SOURCE_LABEL = { creator: 'your photo', pexels: 'stock', pixabay: 'stock', ltx: 'AI clip', sdxl: 'generated', placeholder: 'placeholder' }

/** How a scene's shots were filled, e.g. "your photo · generated". */
function sceneSources(scene) {
  const seen = []
  for (const sh of scene.shots || []) {
    const label = SOURCE_LABEL[sh.source] || sh.source
    if (label && !seen.includes(label)) seen.push(label)
  }
  return seen.join(' · ')
}

/** The scene's shot that uses the creator's own photo, if any. */
const creatorShot = (scene) => (scene.shots || []).find((sh) => sh.source === 'creator')
const MODES = [{ value: 'personalised', label: 'Personalised' }, { value: 'generic', label: 'Generic' }]

/** The AI video screen. */
export default function VideoGenScreen() {
  const { productionPlan, videoTimeline, setVideoTimeline, videoResult, setVideoResult, selectedTopic, selectedVariant, navigate } = useApp()
  const [phase, setPhase] = useState(videoTimeline ? 'done' : 'setup')
  const [step, setStep] = useState(0)
  const [stepDetail, setStepDetail] = useState('')
  const [error, setError] = useState(null)
  const [mode, setMode] = useState(videoResult?.mode || 'personalised')
  const videoRef = useRef(null)
  const [timeline, setTimeline] = useState(videoTimeline || [])
  const [selected, setSelected] = useState(null)
  const [editModal, setEditModal] = useState(false)
  const [editForm, setEditForm] = useState({})
  const [assetModal, setAssetModal] = useState(false)
  // A one-scene edit (swap visual / edit scene) re-rendering on the server:
  // { sceneId, label, step, detail, startedAt, error }
  const [editJob, setEditJob] = useState(null)
  const [visualOptions, setVisualOptions] = useState({ loading: false, data: null, error: null })
  const [customVisual, setCustomVisual] = useState('')
  const pendingSeek = useRef(null)
  const editing = editJob && !editJob.error
  // Creator photos (E3): review = SigLIP suggestions, choices = creator's pick per scene,
  // photoRun = what the last render used (kept for Regenerate / mode switch)
  const [review, setReview] = useState(null)
  const [choices, setChoices] = useState({})
  const [photoRun, setPhotoRun] = useState(videoResult?.photoRun || null)

  useEffect(() => {
    if (videoTimeline) setTimeline(videoTimeline)
  }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  // Render with the chosen photos.
  const startFromPhotos = (run) => { setPhotoRun(run); runGeneration(mode, run) }

  // Render the video and follow its progress.
  const runGeneration = async (runMode = mode, run = photoRun) => {
    setPhase('generating')
    setStep(0)
    setStepDetail('')
    setError(null)
    setSelected(null)
    try {
      const result = await generateAIVideo({
        plan: productionPlan,
        mode: runMode,
        assetLibraryId: run?.libraryId || null,
        sceneAssets: run?.sceneAssets || null,
        onStep: (s) => { setStep(s.id - 1); setStepDetail(s.detail || '') },
      })
      setTimeline(result.timeline)
      setVideoTimeline(result.timeline)
      setVideoResult({ videoUrl: result.videoUrl, evaluation: result.evaluation, mode: result.mode, photoRun: run, jobId: result.jobId })
      if (result.jobId) updateContent(productionPlan?.contentId, { videoJobId: result.jobId })
      setPhase('done')
    } catch (e) {
      setError(e.message)
    }
  }

  // Render again as personalised or generic.
  const switchMode = (m) => { if (m !== mode) { setMode(m); runGeneration(m) } }

  // Select a scene and play the video from there.
  const selectScene = (scene) => {
    setSelected(scene)
    if (videoRef.current && scene.start !== undefined) {
      videoRef.current.currentTime = scene.start
      videoRef.current.play().catch(() => {})
    }
  }

  // Open the scene editor.
  const openEdit = (scene) => { setEditForm({ ...scene }); setEditModal(true) }

  /**
   * Re-render the video with one scene changed (the server reuses every other
   * scene). Progress shows under that scene; when done the new version plays
   * from the edited scene.
   */
  const runEdit = async (scene, kind, fields, label) => {
    const index = timeline.findIndex((s) => s.id === scene.id)
    setEditJob({ sceneId: scene.id, label, step: 0, detail: '', startedAt: Date.now(), error: null })
    try {
      const result = await editVideo({
        jobId: videoResult?.jobId, scene: index, kind, ...fields,
        onStep: (st) => setEditJob((j) => (j ? { ...j, step: st.id, detail: st.detail || '' } : j)),
      })
      if (result) {
        setTimeline(result.timeline)
        setVideoTimeline(result.timeline)
        setVideoResult((v) => ({ ...v, videoUrl: result.videoUrl, evaluation: result.evaluation, jobId: result.jobId }))
        if (result.jobId) updateContent(productionPlan?.contentId, { videoJobId: result.jobId })
        const fresh = result.timeline.find((s) => s.id === scene.id) || result.timeline[index]
        setSelected(fresh || null)
        pendingSeek.current = fresh?.start ?? null
      } else {
        // mock mode (no backend): apply the change to the list only
        const local = kind === 'swap'
          ? { visual: fields.description || `${label} — ${scene.visual || ''}`.trim() }
          : Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== undefined))
        setTimeline((prev) => prev.map((s) => (s.id === scene.id ? { ...s, ...local } : s)))
        setSelected((s) => (s && s.id === scene.id ? { ...s, ...local } : s))
      }
      setEditJob(null)
    } catch (e) {
      setEditJob((j) => ({ ...(j || { sceneId: scene.id, label }), error: e.message }))
    }
  }

  // Re-render the scene with the changed text or visual.
  const saveEdit = () => {
    const scene = timeline.find((s) => s.id === editForm.id)
    if (!scene) return
    const changed = {}
    for (const k of ['voiceover', 'caption', 'visual']) {
      if ((editForm[k] || '').trim() !== (scene[k] || '').trim()) changed[k] = (editForm[k] || '').trim()
    }
    if ('voiceover' in changed && !changed.voiceover) return
    setEditModal(false)
    if (Object.keys(changed).length === 0) return
    const what = Object.keys(changed).map((k) => (k === 'visual' ? 'new visual' : `new ${k}`)).join(', ')
    runEdit(scene, 'text', changed, `Scene edit (${what})`)
  }

  // Load the choices for a new visual.
  const openSwap = async () => {
    setAssetModal(true)
    setCustomVisual('')
    setVisualOptions({ loading: true, data: null, error: null })
    try {
      const index = timeline.findIndex((s) => s.id === selected.id)
      const data = await getVisualOptions({ jobId: videoResult?.jobId, scene: index })
      setVisualOptions({ loading: false, data, error: null })
    } catch (e) {
      setVisualOptions({ loading: false, data: null, error: e.message })
    }
  }

  // Re-render the scene with the chosen visual.
  const swapVisual = (option, description) => {
    setAssetModal(false)
    const label = description ? `New visual: ${description}` : option.label
    runEdit(selected, 'swap', { option: option.id, description: description || undefined }, label)
  }

  // After an edit, play from the edited scene.
  const onVideoLoaded = () => {
    if (pendingSeek.current !== null && videoRef.current) {
      videoRef.current.currentTime = pendingSeek.current
      videoRef.current.play().catch(() => {})
      pendingSeek.current = null
    }
  }

  // URL of one of the creator's photos.
  const creatorPhotoUrl = (name) =>
    photoRun?.libraryId && name ? photoUrl(`/assets/${photoRun.libraryId}/file/${encodeURIComponent(name)}`) : null

  // ── Creator photos: upload + review ─────────────────────────────────────────
  if (phase === 'setup') {
    return (
      <CreatorPhotosStep plan={productionPlan} mode={mode} review={review} setReview={setReview}
        choices={choices} setChoices={setChoices} onGenerate={startFromPhotos} topic={selectedTopic?.topic}
        onBack={videoTimeline ? () => setPhase('done') : null} />
    )
  }

  // ── Rendering ───────────────────────────────────────────────────────────────
  if (phase === 'generating') {
    return (
      // no Back while rendering: leaving would lose the progress view
      <Page art="video" back={error ? { label: 'Back to photos', onClick: () => setPhase('setup') } : false}>
        <PageHero step="04" label="AI video" title={['Rendering', 'Your video']} topic={selectedTopic?.topic}
          lead={`${mode === 'personalised' ? 'Personalised' : 'Generic baseline'} edit: voiceover → shots → visuals → render. This takes a few minutes on the GPU.`} />
        <JobProgress icon={Clapperboard} title="Rendering your video" steps={VIDEO_STEPS} currentStep={step}
          detail={stepDetail} error={error}
          action={<Btn size="sm" variant="secondary" icon={RefreshCw} onClick={() => runGeneration()}>Try again</Btn>}
          hint="Voiceover → shots → visuals → render. A few minutes on the GPU." />
      </Page>
    )
  }

  // ── Preview ─────────────────────────────────────────────────────────────────
  const ev = videoResult?.evaluation
  const totalEnd = timeline.length ? timeline[timeline.length - 1].endTime : '—'

  return (
    <Page art="video">
      <PageHero
        step="04"
        label="AI video"
        title={['Your', 'Cut']}
        topic={selectedTopic?.topic}
        lead="Play it through, click any scene to jump to it, then edit or swap its visual."
        aside={
          <div className="flex flex-wrap items-center gap-2">
            {selectedVariant && <Btn variant="secondary" size="sm" icon={PenLine} onClick={() => navigate('script')}>Script</Btn>}
            <Btn variant="secondary" size="sm" icon={ListVideo} onClick={() => navigate('production')}>Plan</Btn>
            <Segmented label="Edit mode" options={MODES} value={mode} onChange={switchMode} size="sm" />
            <Btn variant="secondary" size="sm" icon={Images} onClick={() => setPhase('setup')}>Your photos</Btn>
            <Btn variant="secondary" size="sm" icon={RefreshCw} onClick={() => runGeneration()}>Re-render</Btn>
          </div>
        }
      />

      <div className="grid gap-8 lg:grid-cols-[minmax(0,20rem)_minmax(0,1fr)]">
        {/* Player */}
        <div>
          <div className="relative mx-auto flex aspect-[9/16] w-full max-w-[16rem] items-center justify-center overflow-hidden rounded-2xl bg-vh-night shadow-accent sm:max-w-[19rem] lg:max-w-none">
            {videoResult?.videoUrl ? (
              <video ref={videoRef} key={videoResult.videoUrl} src={videoResult.videoUrl} controls playsInline
                onLoadedMetadata={onVideoLoaded} className="h-full w-full object-contain" />
            ) : selected ? (
              <>
                <div className={`absolute inset-0 opacity-25 ${SEGMENT_BAR[selected.segment] || 'bg-vh-frame'}`} />
                <div className="relative text-center">
                  <span className="mx-auto mb-3 flex h-16 w-16 items-center justify-center rounded-full bg-vh-accent text-vh-night">
                    <Play size={26} className="ml-1" fill="currentColor" />
                  </span>
                  <SegmentTag segment={selected.segment} />
                  <p className="mt-1.5 font-mono text-[12px] text-vh-cream">{selected.startTime}–{selected.endTime}</p>
                </div>
                {selected.caption && (
                  <p className="absolute inset-x-4 bottom-10 text-center">
                    <span className="display inline-block rounded bg-vh-night px-3 py-1 text-[1.6rem] text-vh-cream">{selected.caption}</span>
                  </p>
                )}
              </>
            ) : (
              <div className="px-6 text-center">
                <span className="mx-auto mb-3 flex h-16 w-16 items-center justify-center rounded-full bg-vh-accent text-vh-night">
                  <Play size={26} className="ml-1" fill="currentColor" />
                </span>
                <p className="font-mono text-[13px] text-vh-cream">Select a scene to preview</p>
              </div>
            )}
          </div>
        </div>

        {/* Scenes + selected scene */}
        <div className="min-w-0">
          <h2 className="display mb-4 text-[2.4rem]">{timeline.length} scenes · {totalEnd}</h2>
          <Stagger as="ol" gap={0.05} className="space-y-3">
            {timeline.map((scene, i) => {
              const on = selected?.id === scene.id
              const photo = creatorPhotoUrl(creatorShot(scene)?.assetName)
              return (
                <StaggerItem as="li" key={scene.id}>
                  <button type="button" onClick={() => selectScene(scene)} aria-pressed={on}
                    className={`flex w-full items-center gap-4 rounded-xl border-2 border-vh-night bg-white px-4 py-3 text-left transition-[transform,box-shadow] duration-200
                      ${on ? 'shadow-accent' : 'hover:-translate-y-0.5 hover:shadow-hard-sm'}`}>
                    <span className="display w-8 shrink-0 text-[2rem] leading-none text-vh-accent2 tabular">{String(i + 1).padStart(2, '0')}</span>
                    {photo
                      ? <img src={photo} alt="" className="h-12 w-12 shrink-0 rounded-md border-2 border-vh-night object-cover" />
                      : <span className={`h-12 w-12 shrink-0 rounded-md ${SEGMENT_BAR[scene.segment] || 'bg-vh-cream'}`} />}
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <SegmentTag segment={scene.segment} />
                        <span className="font-mono text-[12px]">{scene.startTime}–{scene.endTime}</span>
                      </div>
                      <p className="mt-1 truncate text-[15px] font-medium">{scene.voiceover}</p>
                    </div>
                    {sceneSources(scene) && (
                      <span className={`hidden shrink-0 font-mono text-[12px] sm:block ${creatorShot(scene) ? 'font-bold' : ''}`}>
                        {sceneSources(scene)}
                      </span>
                    )}
                  </button>
                  {editJob?.sceneId === scene.id && selected?.id !== scene.id && (
                    <EditProgress job={editJob} onDismiss={() => setEditJob(null)} className="mt-2" />
                  )}
                </StaggerItem>
              )
            })}
          </Stagger>

          {selected && (
            <Card className="mt-6 p-5 sm:p-6">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <SegmentTag segment={selected.segment} />
                  <p className="mt-2 text-[16px] font-medium leading-relaxed">{selected.voiceover}</p>
                  {selected.visual && <p className="mt-1 font-mono text-[13px]">Visual: {selected.visual}</p>}
                </div>
                <div className="flex gap-2">
                  <Btn variant="secondary" size="sm" icon={Edit2} disabled={!!editing} onClick={() => openEdit(selected)}>Edit</Btn>
                  <Btn variant="secondary" size="sm" icon={RefreshCw} disabled={!!editing}
                    loading={editing && editJob.sceneId === selected.id} onClick={openSwap}>
                    {editing && editJob.sceneId === selected.id ? 'Updating…' : 'Swap visual'}
                  </Btn>
                </div>
              </div>
              {selected.shots?.length > 0 && (
                <ul className="mt-4 space-y-2 border-t-2 border-vh-night/10 pt-4">
                  {selected.shots.map((sh, i) => (
                    <li key={i} className="flex items-center gap-2.5 text-[13px]">
                      {sh.source === 'creator' && creatorPhotoUrl(sh.assetName)
                        ? <img src={creatorPhotoUrl(sh.assetName)} alt="" className="h-9 w-9 rounded object-cover" />
                        : <span className="h-9 w-9 rounded bg-vh-cream" />}
                      <Badge color={sh.source === 'creator' ? 'ok' : 'muted'}>{SOURCE_LABEL[sh.source] || sh.source}</Badge>
                      <span className="flex-1 truncate">{sh.query}</span>
                      <span className="font-mono">
                        {sh.source === 'creator'
                          ? `fit ${sh.assetScore?.toFixed(3) ?? '—'}`
                          : sh.clipScore !== null && sh.clipScore !== undefined ? `CLIP ${sh.clipScore.toFixed(3)}` : ''}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {editJob?.sceneId === selected.id && (
                <EditProgress job={editJob} onDismiss={() => setEditJob(null)} className="mt-4" />
              )}
            </Card>
          )}
        </div>
      </div>

      {ev?.scores && (
        <Card tone="dark" as="section" className="mt-12 p-6 sm:p-8">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="display text-[2.4rem]">Measured style fidelity</h2>
            <span className="font-mono text-[13px] uppercase text-vh-accent">{videoResult.mode}</span>
          </div>
          <dl className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-5">
            <Metric label="Style fidelity" value={pct(ev.scores.style_fidelity)} tip="Overall match between this video and your measured style." />
            <Metric label="Visual look" value={pct(ev.scores.visual_match)}
              hint={ev.visual ? `CLIP ${ev.visual.creator_similarity} vs your own ${ev.visual.creator_self_similarity}` : 'no visual profile yet'} />
            <Metric label="Cut pacing" value={pct(ev.scores.pacing_match)}
              hint={`${ev.measured?.avg_shot_duration ?? '—'} s vs ${ev.target?.avg_shot_duration ?? '—'} s`} />
            <Metric label="Speech rate" value={pct(ev.scores.speech_rate_match)}
              hint={`${ev.measured?.speech_rate_wpm ?? '—'} vs ${ev.target?.speech_rate_wpm ?? '—'} wpm`} />
            <Metric label="Picture–voice match" value={ev.clip_alignment?.mean?.toFixed(3) ?? '—'}
              tip="How well each scene's picture matches what the voiceover says (CLIP)." />
          </dl>
        </Card>
      )}

      <ActionBar actions={<Btn size="lg" iconRight={ArrowRight} onClick={() => navigate('publish')}>Continue to publish</Btn>}>
        <Stat label="Mode" value={mode === 'personalised' ? 'Personalised' : 'Generic'} />
        <Stat label="Duration" value={totalEnd} />
        <Stat label="Your photos" value={photoRun ? `${Object.values(photoRun.sceneAssets || {}).filter(Boolean).length} scenes` : 'None'} />
      </ActionBar>

      <Modal open={editModal} onClose={() => setEditModal(false)} title="Edit scene">
        <div className="space-y-4">
          <p className="font-mono text-[13px]">{editForm.startTime}–{editForm.endTime} · timing follows the voiceover</p>
          <Textarea label="Voiceover / subtitle" value={editForm.voiceover || ''} rows={3}
            onChange={(e) => setEditForm((f) => ({ ...f, voiceover: e.target.value }))} />
          <Input label="Caption overlay" value={editForm.caption || ''} onChange={(e) => setEditForm((f) => ({ ...f, caption: e.target.value }))} />
          <Textarea label="Visual (what the scene shows)" value={editForm.visual || ''} rows={2}
            hint="Change it to get new shots for this scene."
            onChange={(e) => setEditForm((f) => ({ ...f, visual: e.target.value }))} />
          <p className="font-mono text-[12px] leading-relaxed">
            Saving re-renders the video. A new voiceover gets a new voice and moves the scenes after it;
            a new visual generates new shots; other scenes are reused.
          </p>
          <div className="flex justify-end gap-2 pt-1">
            <Btn variant="ghost" onClick={() => setEditModal(false)}>Cancel</Btn>
            <Btn onClick={saveEdit} disabled={!(editForm.voiceover || '').trim()}>Save & re-render</Btn>
          </div>
        </div>
      </Modal>

      <Modal open={assetModal} onClose={() => setAssetModal(false)} title="Swap visual" width="max-w-2xl">
        <SwapVisualPanel state={visualOptions} scene={selected} custom={customVisual} setCustom={setCustomVisual}
          onPick={swapVisual} />
      </Modal>
    </Page>
  )
}

/** The choices for one scene: generic re-shoot options, LLM ideas for this scene, or the creator's own words. */
function SwapVisualPanel({ state, scene, custom, setCustom, onPick }) {
  if (state.loading) {
    return <p className="flex items-center gap-2 py-6 font-mono text-[13px]"><Spinner /> Finding options for this scene…</p>
  }
  if (state.error) return <Alert type="error">{state.error}</Alert>
  const { options = [], suggestions = [], current } = state.data || {}
  return (
    <div className="space-y-5">
      {(current || scene?.visual) && <p className="font-mono text-[13px]">Now: {current || scene.visual}</p>}

      <section>
        <h4 className="mb-2 font-mono text-[12px] font-bold uppercase tracking-[0.08em]">Re-shoot this scene</h4>
        <div className="grid gap-2 sm:grid-cols-2">
          {options.map((o) => (
            <button key={o.id} type="button" disabled={!o.available} onClick={() => onPick(o)}
              title={o.available ? o.hint : o.reason}
              className="flex flex-col items-start gap-0.5 rounded-xl border-2 border-vh-night bg-white px-4 py-3 text-left transition hover:bg-vh-accent disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-white">
              <span className="flex w-full items-center justify-between gap-2 text-[15px] font-semibold">
                {o.label}
                {o.slow && <span className="flex items-center gap-1 font-mono text-[11px] font-normal"><Clock size={12} /> ~3 min/shot</span>}
              </span>
              <span className="text-[13px] leading-snug">{o.available ? o.hint : o.reason}</span>
            </button>
          ))}
        </div>
      </section>

      {suggestions.length > 0 && (
        <section>
          <h4 className="mb-2 flex items-center gap-1.5 font-mono text-[12px] font-bold uppercase tracking-[0.08em]">
            <Sparkles size={13} /> Ideas for this scene
          </h4>
          <div className="space-y-2">
            {suggestions.map((idea) => (
              <button key={idea} type="button" onClick={() => onPick({ id: 'suggestion', label: 'Suggested visual' }, idea)}
                className="w-full rounded-xl border-2 border-dashed border-vh-night bg-white px-4 py-3 text-left text-[15px] hover:bg-vh-accent">
                {idea}
              </button>
            ))}
          </div>
        </section>
      )}

      <section>
        <Textarea label="Or describe it yourself" rows={2} value={custom} maxLength={400}
          placeholder="e.g. a glowing stomach seen from inside, bubbles rising"
          onChange={(e) => setCustom(e.target.value)} />
        <div className="mt-2 flex justify-end">
          <Btn size="sm" disabled={!custom.trim()} onClick={() => onPick({ id: 'custom', label: 'Your visual' }, custom.trim())}>
            Use this visual
          </Btn>
        </div>
      </section>
    </div>
  )
}

/**
 * Progress of a one-scene edit: what is changing, a bar (steps 1–7, with the
 * shot count inside a step), the live detail and elapsed time.
 */
function EditProgress({ job, onDismiss, className = '' }) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (job.error) return undefined
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [job.error])
  const total = VIDEO_STEPS.length
  const m = /shot (\d+)\/(\d+)/.exec(job.detail || '')
  const within = m ? (Number(m[1]) - 1) / Number(m[2]) : 0
  const pct = Math.min(99, Math.round(((Math.max(job.step, 1) - 1 + within) / total) * 100))
  const secs = Math.max(0, Math.round((now - (job.startedAt || now)) / 1000))
  const elapsed = `${String(Math.floor(secs / 60)).padStart(2, '0')}:${String(secs % 60).padStart(2, '0')}`
  const label = job.step ? VIDEO_STEPS[job.step - 1]?.label : 'Queued'

  return (
    <div role="status" aria-live="polite"
      className={`rounded-xl border-2 px-4 py-3 ${job.error ? 'border-vh-accent2 bg-white' : 'border-vh-night bg-vh-cream'} ${className}`}>
      <div className="flex items-center justify-between gap-3">
        <p className="flex min-w-0 items-center gap-2 text-[14px] font-semibold">
          {job.error ? <AlertTriangle size={15} className="shrink-0 text-vh-accent2" /> : <Spinner size={14} />}
          <span className="truncate">{job.label}</span>
        </p>
        <span className="shrink-0 font-mono text-[12px] tabular">{job.error ? 'failed' : elapsed}</span>
      </div>
      {job.error ? (
        <div className="mt-2 flex items-start justify-between gap-3">
          <p className="text-[13px] leading-snug">{job.error}</p>
          <Btn size="sm" variant="ghost" onClick={onDismiss}>Dismiss</Btn>
        </div>
      ) : (
        <>
          <div className="relative mt-2 h-2.5 overflow-hidden rounded-full border-2 border-vh-night bg-white">
            <motion.div className="relative h-full overflow-hidden bg-vh-accent" initial={false}
              animate={{ width: `${pct}%` }} transition={{ duration: 0.6, ease: EASE }}>
              <span className="absolute inset-y-0 w-1/2 animate-shimmer bg-gradient-to-r from-transparent via-white/60 to-transparent" />
            </motion.div>
          </div>
          <p className="mt-1.5 flex justify-between gap-3 font-mono text-[12px]">
            <span className="truncate">{job.step ? `${job.step}/${total} · ` : ''}{label}{job.detail ? ` · ${job.detail}` : ''}</span>
            <span className="tabular">{pct}%</span>
          </p>
        </>
      )}
    </div>
  )
}

/** One measured score with an explanation. */
function Metric({ label, value, hint, tip }) {
  return (
    <div className="rounded-xl bg-vh-frame px-4 py-4">
      <dt className="flex items-center gap-1 font-mono text-[12px]">{label}{tip && <InfoTip text={tip} />}</dt>
      <dd className="display mt-2 text-[2.6rem] leading-[0.85] text-vh-accent tabular">{value}</dd>
      {hint && <p className="mt-1.5 truncate font-mono text-[11px]">{hint}</p>}
    </div>
  )
}

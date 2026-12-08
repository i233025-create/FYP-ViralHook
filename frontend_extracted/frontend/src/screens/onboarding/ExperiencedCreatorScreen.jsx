// Upload past videos, watch Modules 1 and 2 learn the creator's style, then see the result.
// Also used later to view or rebuild the profile.
import { useState, useRef } from 'react'
import { Upload, Film, X, ArrowRight, AudioWaveform, Mic2, ListTree, Palette, Clapperboard, Gauge, Scissors, Users } from 'lucide-react'
import { useApp } from '../../context/AppContext'
import { processCreatorVideos } from '../../services/api'
import { Segmented, Btn, Card, Input, Select, Alert, Badge, Page, PageHero, ActionBar, Stat, Tile } from '../../components/ui'
import { Stagger, StaggerItem } from '../../components/motion'
import JobProgress from '../../components/JobProgress'
import { NICHES } from '../../data/mockData'
import { stylePreviewProfile } from '../../dev/previewState'

const PROCESS_STEPS = [
  { id: 1, label: 'Uploading videos' },
  { id: 2, label: 'Transcribing & extracting text style' },
  { id: 3, label: 'Building your knowledge base' },
  { id: 4, label: 'Visual & audio analysis' },
  { id: 5, label: 'Generating your creator profile' },
]
const MAX_VIDEOS = 10
const LEARN = [[Mic2, 'How you talk'], [ListTree, 'Your hooks and structure'], [Gauge, 'Speaking speed and energy'], [Scissors, 'Shot length and look']]
// development preview of the result screen (?preview=style-ready)
const STYLE_PREVIEW = stylePreviewProfile()

/**
 * mode "onboarding": first set-up. mode "view" (Studio → Your style): the
 * current profile in the same detailed layout. mode "update" (Studio → Update my style):
 * an existing creator uploads more videos, which join the current ones ("add") or
 * replace them (the server keeps the previous one as a backup and restores it
 * if the rebuild fails).
 */
export default function ExperiencedCreatorScreen({ mode = 'onboarding' }) {
  const { creatorProfile, setCreatorProfile, navigate } = useApp()
  const updating = mode === 'update' && !!creatorProfile
  const viewing = mode === 'view' && !!creatorProfile
  const known = updating ? creatorProfile.analyzedVideos || 0 : 0   // videos in the current profile
  const [uploadMode, setUploadMode] = useState(known ? 'add' : 'replace')
  const adding = uploadMode === 'add'
  const fileRef = useRef(null)
  const [handle, setHandle] = useState(updating ? String(creatorProfile.handle || '').replace(/^@/, '') : '')
  const [niche, setNiche] = useState(updating && NICHES.includes(creatorProfile.niche) ? creatorProfile.niche : NICHES[0])
  const [videos, setVideos] = useState([])
  const [captionsFile, setCaptionsFile] = useState(null) // optional captions.csv (file, caption)
  const [phase, setPhase] = useState(STYLE_PREVIEW || viewing ? 'done' : 'form') // 'form' | 'processing' | 'done'
  const [currentStep, setCurrentStep] = useState(-1)
  const [stepDetail, setStepDetail] = useState('')
  const [profile, setProfile] = useState(STYLE_PREVIEW || (viewing ? creatorProfile : null))
  const [error, setError] = useState('')
  const [dragging, setDragging] = useState(false)
  const [showFull, setShowFull] = useState(false)

  // Add chosen videos, and captions.csv if it is among them.
  const addVideos = (files) => {
    const all = Array.from(files)
    const csv = all.find((f) => f.name.toLowerCase().endsWith('.csv'))
    if (csv) setCaptionsFile(csv)
    const valid = all.filter((f) => f.type.startsWith('video/'))
    if (!valid.length) { setError(csv ? '' : 'Please upload video files only.'); return }
    setError('')
    setVideos((v) => [...v, ...valid.map((f) => ({ id: crypto.randomUUID(), file: f, name: f.name, size: f.size }))].slice(0, MAX_VIDEOS))
  }
  // Take a video off the list.
  const removeVideo = (id) => setVideos((v) => v.filter((x) => x.id !== id))
  // File size as KB or MB.
  const fmt = (b) => (b < 1e6 ? `${(b / 1024).toFixed(0)} KB` : `${(b / 1e6).toFixed(1)} MB`)

  // Upload the videos and follow the analysis.
  const startProcessing = async () => {
    if (!handle.trim()) { setError('Please enter your social handle.'); return }
    if (videos.length === 0) { setError('Please upload at least one video.'); return }
    setError('')
    setPhase('processing')
    setCurrentStep(0)
    try {
      const { profile: p } = await processCreatorVideos({
        files: [...videos.map((v) => v.file), ...(captionsFile ? [captionsFile] : [])], handle, niche, mode: uploadMode,
        onStep: (step) => { setCurrentStep(step.id - 1); setStepDetail(step.detail || '') },
      })
      setProfile(p)
      setPhase('done')
    } catch (err) {
      setError(err?.message || 'Processing failed. Please try again.')
      setPhase('form')
    }
  }

  // Use the new profile and go to the studio.
  const finish = () => {
    setCreatorProfile(profile)
    navigate('dashboard')
  }

  // ── Done: the learned style, organised ─────────────────────────────────────
  if (phase === 'done' && profile) {
    const raw = profile.rawProfile || {}
    const audio = raw.audio_analysis
    const visual = raw.visual_analysis
    const hooks = raw.signature_hooks?.length ? raw.signature_hooks : [profile.dominantHookType].filter(Boolean)
    const topics = raw.recurring_topics || []
    // "4/10" video counts measured by Module 1 (profile_stats.py), when present
    const total = raw.videos_analyzed || 0
    const countOf = (list, name) => {
      const hit = (raw.counts?.[list] || []).find((c) => c.name.toLowerCase() === String(name).toLowerCase())
      return hit && total ? `${hit.videos}/${total}` : ''
    }
    const firstName = (value) => String(value || '').split(' and ')[0]
    const withCount = (list, value) => {
      const n = value && countOf(list, firstName(value))
      return value ? (n ? `${value} · ${n}` : value) : null
    }
    const pacing = raw.avg_pacing || visual?.visual_pacing
    const [lead, ...rest] = (profile.styleSummary || '').split(/(?<=\.)\s+/)
    const tiles = [
      [Clapperboard, 'Format', withCount('formats', raw.content_format)],
      [Mic2, 'Signature hook', withCount('hooks', profile.dominantHookType)],
      [ListTree, 'Structure', profile.dominantStructure],
      [Palette, 'Tone', withCount('tones', raw.dominant_tone)],
      [Gauge, 'Pacing', [pacing, audio ? `${Math.round(audio.mean_speech_rate_wpm)} wpm` : null].filter(Boolean).join(' · ') || null],
      [Scissors, 'Average shot', visual ? `${visual.mean_avg_shot_duration?.toFixed(1)} s` : null],
    ]

    return (
      <Page art="onboarding" back={viewing ? undefined : { label: updating ? 'Back to studio' : 'Go to studio', onClick: finish }}>
        <PageHero
          label={viewing ? 'Studio · Your profile' : 'Profile ready'}
          title={['Your', 'Style']}
          topic={profile.handle}
          lead={profile.analyzedVideos
            ? `${updating ? 'Updated · ' : ''}Learned from ${profile.analyzedVideos} video${profile.analyzedVideos === 1 ? '' : 's'}. Every script you generate is written and scored against this profile.`
            : 'A starting profile for your niche. Upload your videos to learn your real style.'}
        />

        {/* style fingerprint */}
        <Card className="p-6 sm:p-8">
          <h2 className="display text-[2.4rem]">Your style at a glance</h2>
          <Stagger as="dl" className="mt-5 grid grid-cols-2 gap-3 md:grid-cols-3">
            {tiles.map(([Icon, label, value]) => (
              <StaggerItem key={label}><Tile icon={Icon} label={label} value={value} /></StaggerItem>
            ))}
          </Stagger>
        </Card>

        <div className="mt-8 grid items-start gap-8 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
          {/* summary: first sentence as the headline, the rest collapsible */}
          <Card tone="dark" className="p-6 sm:p-9">
            <p className="font-mono text-[13px] font-semibold uppercase tracking-[0.08em] text-vh-accent">How you come across</p>
            <p className="display mt-4 text-[clamp(1.9rem,3.2vw,2.7rem)] leading-[1.04]">{lead}</p>
            {rest.length > 0 && (
              <>
                <p className={`mt-4 text-[16px] leading-relaxed ${showFull ? '' : 'line-clamp-3'}`}>{rest.join(' ')}</p>
                <button type="button" onClick={() => setShowFull((v) => !v)}
                  className="mt-2 text-[15px] font-bold text-vh-accent underline underline-offset-4">
                  {showFull ? 'Show less' : 'Read more'}
                </button>
              </>
            )}
          </Card>

          <div className="space-y-6">
            {hooks.length > 0 && (
              <Card shadow={false} className="p-6">
                <h3 className="display text-[1.9rem]">Hooks you use</h3>
                <div className="mt-3 flex flex-wrap gap-2">
                  {hooks.map((h, i) => <Badge key={h} size="md" color={i === 0 ? 'accent' : 'muted'}>{i === 0 && '★ '}{h}{countOf('hooks', h) && ` · ${countOf('hooks', h)}`}</Badge>)}
                </div>
              </Card>
            )}
            {topics.length > 0 && (
              <Card shadow={false} className="p-6">
                <h3 className="display text-[1.9rem]">You talk about</h3>
                <ul className="mt-3 flex flex-wrap gap-2">
                  {topics.map((t) => (
                    <li key={t} className="rounded-full border-2 border-vh-night px-3 py-1 text-[14px] font-semibold">
                      {t}{countOf('topics', t) && <span className="ml-1.5 font-mono text-[12px] font-normal">{countOf('topics', t)}</span>}
                    </li>
                  ))}
                </ul>
              </Card>
            )}
            {raw.target_audience && (
              <Card shadow={false} className="p-6">
                <h3 className="display flex items-center gap-2 text-[1.9rem]"><Users size={20} />Your audience</h3>
                <p className="mt-2 text-[15px] leading-relaxed">{raw.target_audience}</p>
              </Card>
            )}
          </div>
        </div>

        <ActionBar actions={viewing ? (
          <>
            <Btn variant="secondary" icon={Upload} onClick={() => navigate('style-update')}>Update my style</Btn>
            <Btn size="lg" iconRight={ArrowRight} onClick={() => navigate('dashboard')}>Back to studio</Btn>
          </>
        ) : <Btn size="lg" iconRight={ArrowRight} onClick={finish}>{updating ? 'Back to studio' : 'Go to studio'}</Btn>}>
          <Stat label="Videos analysed" value={profile.analyzedVideos} />
          <Stat label="Niche" value={profile.niche} />
        </ActionBar>
      </Page>
    )
  }

  // ── Processing ──────────────────────────────────────────────────────────────
  if (phase === 'processing') {
    return (
      <Page art="onboarding" back={false /* leaving would lose the progress view */}>
        <PageHero
          label={updating ? 'Updating your profile' : 'Building your profile'}
          title={['Learning', 'Your style']}
          lead={`${videos.length} video${videos.length !== 1 ? 's' : ''} queued. This takes a few minutes per video — keep this tab open.`}
        />
        <JobProgress icon={AudioWaveform} title="Building your creator profile" steps={PROCESS_STEPS}
          currentStep={currentStep} detail={stepDetail}
          hint="A few minutes per video. Keep this tab open — your profile appears as soon as it's ready." />
      </Page>
    )
  }

  // ── Form ────────────────────────────────────────────────────────────────────
  return (
    <Page art="onboarding">
      {updating ? (
        <PageHero
          label="Studio"
          title={['Update', 'Your style']}
          lead="Add your newer videos to your profile, or start over with a new set. We measure topics, hooks, tone, pacing and look."
        />
      ) : (
        <PageHero
          step="02"
          label="Set up"
          title={['Teach us', 'Your style']}
          lead="Upload a few of your best past videos. We transcribe them and measure how you speak, hook and cut."
        />
      )}

      <div className="grid items-start gap-8 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <Card className="p-6 sm:p-8">
          {known > 0 && (
            <div className="mb-6">
              <Segmented label="What to do with these videos" value={uploadMode} onChange={setUploadMode}
                options={[{ value: 'add', label: 'Add to my profile' }, { value: 'replace', label: 'Start over' }]} />
            </div>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <Input label="Social handle" value={handle} onChange={(e) => setHandle(e.target.value)} placeholder="@yourhandle" required />
            <Select label="Primary niche" value={niche} onChange={(e) => setNiche(e.target.value)} options={NICHES} />
          </div>

          <div
            role="button"
            tabIndex={0}
            onClick={() => fileRef.current?.click()}
            onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && fileRef.current?.click()}
            onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => { e.preventDefault(); setDragging(false); addVideos(e.dataTransfer.files) }}
            className={`mt-6 flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-vh-night px-6 py-12 text-center transition-colors
              ${dragging ? 'bg-vh-accent/25' : 'bg-vh-cream hover:bg-vh-accent/10'}`}
          >
            <input ref={fileRef} type="file" accept="video/*,.csv" multiple onChange={(e) => addVideos(e.target.files)} />
            <Upload size={34} strokeWidth={2.25} className="mb-4" />
            <p className="display text-[clamp(2.1rem,3.4vw,2.8rem)]">Drop videos here</p>
            <p className="mt-1 text-[16px]">or <span className="font-bold underline underline-offset-4">browse</span> from your device</p>
            <p className="mt-3 font-mono text-[13px]">MP4, MOV or AVI · up to {MAX_VIDEOS} videos</p>
            <p className="mt-1 text-[13px]">Optional: add a captions.csv (columns <span className="font-mono">file, caption</span>) with each video's caption</p>
          </div>

          {captionsFile && (
            <div className="mt-4 flex items-center gap-3 rounded-xl border-2 border-dashed border-vh-night px-4 py-2.5">
              <span className="flex-1 truncate text-[15px] font-semibold">Captions: {captionsFile.name}</span>
              <button type="button" onClick={() => setCaptionsFile(null)} aria-label="Remove captions file"
                className="rounded p-1 hover:bg-vh-accent2 hover:text-white"><X size={16} /></button>
            </div>
          )}

          {videos.length > 0 && (
            <ul className="mt-5 space-y-2">
              {videos.map((v) => (
                <li key={v.id} className="flex items-center gap-3 rounded-xl border-2 border-vh-night px-4 py-2.5">
                  <span className="flex h-9 w-8 shrink-0 items-center justify-center rounded bg-vh-night"><Film size={14} className="text-vh-accent" /></span>
                  <span className="flex-1 truncate text-[15px] font-semibold">{v.name}</span>
                  <span className="font-mono text-[12px] tabular">{fmt(v.size)}</span>
                  <button type="button" onClick={() => removeVideo(v.id)} aria-label={`Remove ${v.name}`}
                    className="rounded p-1 hover:bg-vh-accent2 hover:text-white"><X size={16} /></button>
                </li>
              ))}
            </ul>
          )}

          {updating && (
            <div className="mt-4">
              <Alert type="info">
                {adding
                  ? `Your profile will be built from your ${known} current video${known === 1 ? '' : 's'} and these new ones. Only the new ones are analysed.`
                  : `Your new profile will be built from these videos only${known ? `, without your ${known} current one${known === 1 ? '' : 's'}` : ''}.`}
                {' '}If it fails, your current profile stays.
                Your scripts and videos are not affected.
              </Alert>
            </div>
          )}
          {error && <div className="mt-4"><Alert type="error">{error}</Alert></div>}

          <div className="mt-6 flex flex-wrap items-center justify-between gap-4">
            <p className="font-mono text-[13px]">{videos.length}/{MAX_VIDEOS} videos added</p>
            <Btn size="lg" iconRight={ArrowRight} onClick={startProcessing} disabled={!videos.length || !handle}>
              {adding ? 'Add to my profile' : updating ? 'Rebuild my profile' : 'Analyse my videos'}
            </Btn>
          </div>
        </Card>

        <Card tone="dark" className="p-6 sm:p-8">
          <p className="font-mono text-[13px] font-semibold uppercase tracking-[0.08em] text-vh-accent">What we learn</p>
          <h2 className="display mt-3 text-[2.6rem]">{videos.length ? `${videos.length} video${videos.length > 1 ? 's' : ''} ready` : 'Your style, measured'}</h2>
          <ol className="mt-5 space-y-3.5">
            {LEARN.map(([Icon, label], i) => (
              <li key={label} className="flex items-center gap-4">
                <span className="display w-9 text-[2rem] leading-none text-vh-accent">{String(i + 1).padStart(2, '0')}</span>
                <Icon size={18} className="shrink-0" />
                <span className="text-[17px] font-semibold">{label}</span>
              </li>
            ))}
          </ol>
        </Card>
      </div>
    </Page>
  )
}

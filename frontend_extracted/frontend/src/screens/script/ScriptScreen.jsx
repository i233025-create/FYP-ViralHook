// Step 2, scripts: three variants with different hooks, each scored against the creator's
// style, with the sources behind factual claims.
import { useState, useEffect } from 'react'
import { RotateCcw, Edit2, AlertTriangle, ArrowRight, ArrowLeft, Check, X, PenLine } from 'lucide-react'
import { useApp } from '../../context/AppContext'
import { generateScripts, buildProductionPlan, updateContent, USE_REAL_BACKEND } from '../../services/api'
import {
  Btn, Card, Badge, ScoreBar, Page, PageHero, ActionBar, Alert, Modal, Textarea, Segmented,
  SegmentTag, InfoTip,
} from '../../components/ui'
import JobProgress from '../../components/JobProgress'
import { CountUp, Stagger, StaggerItem } from '../../components/motion'
import { MOCK_SCRIPT_VARIANTS } from '../../data/mockData'

// Real steps, reported by pipeline/graph.py (skips 2 when the topic is not factual)
const GEN_STEPS = [
  { id: 1, label: 'Checking if the topic needs facts' },
  { id: 2, label: 'Fact Agent: researching sources' },
  { id: 3, label: 'Scripting Agent: variant A' },
  { id: 4, label: 'Scripting Agent: variant B' },
  { id: 5, label: 'Scripting Agent: variant C' },
]
const PASS = 70

// How each score is measured (docs/UI_WORKFLOW.md §7). Shown in ⓘ tooltips.
const HOW = {
  style: 'How close the sentence length, use of "you" and share of questions are to your own past videos. — if we have no transcripts of yours yet.',
  hook: 'An AI judge answers 6 fixed questions about the opening line (keeps you watching, specific, concrete, promises a benefit, matches the hook type, sayable in ~3 s). It is checked first against a deliberately weak hook.',
  structure: 'Share of structure checks passed: 5 scenes in order, ends at ~0:30, a real hook, short captions, no repeated scenes, nothing copied from your past videos.',
  timing: 'Spoken words vs what fits 30 seconds at your speaking speed: full marks within ±15%.',
  overall: 'The average of the scores that could be measured. 70% or more passes.',
}

// languageOk: the script's English share is close to the creator's own (server LANGUAGE_TOLERANCE)
// How much the writer knows about the creator (scripting_agent.py MODES), to compare scripts
const MODES = [
  { value: 'full_pipeline', label: 'Full pipeline', lead: 'your profile, your past videos, and rewrites until it scores well' },
  { value: 'retrieval_only', label: 'Retrieval only', lead: 'your profile and past videos, without the score-based rewrites' },
  { value: 'no_history', label: 'No history', lead: 'the topic only, knowing nothing about you' },
]
/** A script's mode (older drafts did not save it). */
const modeOf = (v) => v?.mode || 'full_pipeline'
const unsourced = (v) => v.facts?.check?.unverified?.length > 0
/** True if a variant is good enough to use as it is. */
const passed = (v) => v.overall != null && v.overall >= PASS && v.languageOk !== false && !unsourced(v)
// best first: a passing variant (right language mix) beats a higher score that fails
const byBest = (a, b) => (passed(b) - passed(a)) || ((b.overall ?? -1) - (a.overall ?? -1))
// Hooks sometimes arrive already wrapped in quotes
const unquote = (t = '') => t.trim().replace(/^["“”']+|["“”']+$/g, '')
/** Hook in two parts for the two-colour quote: first sentence, then the rest (or two halves). */
function splitHook(text) {
  const sentences = text.match(/[^.!?]+[.!?]*\s*/g) || [text]
  if (sentences.length > 1) return [sentences[0].trim(), sentences.slice(1).join('').trim()]
  const words = text.split(/\s+/)
  if (words.length < 6) return [text, '']
  const mid = Math.ceil(words.length / 2)
  return [words.slice(0, mid).join(' '), words.slice(mid).join(' ')]
}

const NO_FACTS = {
  unavailable: "Facts were not checked: the web search could not be reached. Check the script's claims yourself before posting.",
  none_found: "Facts were not checked: no usable source was found for this topic. Check the script's claims yourself before posting.",
}

/** Web facts behind a script (fact_agent.py): unverified claims first, then each fact with its source. */
function Sources({ facts }) {
  if (!facts) return null
  if (NO_FACTS[facts.status]) return <Alert type="warning" className="mt-6">{NO_FACTS[facts.status]}</Alert>
  if (!facts.facts?.length) return null     // not a factual topic, or fact search is off
  const used = new Set((facts.check?.claims || []).flatMap((c) => c.factIds || []))
  const unverified = facts.check?.unverified || []
  return (
    <Card shadow={false} as="section" className="mt-10 p-5 sm:p-8">
      <h2 className="display text-[2.2rem]">Sources</h2>
      {!facts.check && <Alert type="warning" className="mt-4">This script could not be compared with the sources. Check its claims yourself.</Alert>}
      {unverified.length > 0 && (
        <Alert type="warning" className="mt-4">
          <span className="font-medium">Edit these lines before posting:</span>
          <ul className="mt-1 list-disc pl-5">{unverified.map((u, i) => <li key={i}>Scene {u.scene}: {u.text} ({u.medical ? 'medicine advice' : 'no source found'})</li>)}</ul>
        </Alert>
      )}
      <ul className="mt-4 divide-y divide-vh-night/15">
        {facts.facts.map((f) => (
          <li key={f.id} className="py-4">
            <p className="text-[16px] font-medium leading-relaxed">
              {f.fact} {used.has(f.id) && <Badge color="accent">Used in this script</Badge>}
            </p>
            <p className="mt-1 text-[15px] leading-relaxed">“{f.quote}”</p>
            <a href={f.url} target="_blank" rel="noopener noreferrer" className="mt-1 inline-block break-words text-[15px] underline underline-offset-4">
              {f.title} · {f.site}{f.date ? ` · ${f.date}` : ''}
            </a>
          </li>
        ))}
      </ul>
    </Card>
  )
}

/** The script variants screen. */
export default function ScriptScreen() {
  const {
    selectedTopic, selectedVariant, setSelectedVariant, productionPlan, setProductionPlan, navigate, creatorProfile,
    scriptRuns, setScriptRuns, setExportXML, setVideoTimeline, setVideoResult, setPublishStatus,
  } = useApp()
  // Scripts already written for this topic and profile: shown again instead of written again
  const topicKey = selectedTopic?.topic || ''
  const saved = scriptRuns[topicKey]?.profile === creatorProfile ? scriptRuns[topicKey] : null
  // Remember the scripts, so coming back does not write them again.
  const keepRun = (v, failed) => setScriptRuns((runs) => ({ ...runs, [topicKey]: { profile: creatorProfile, variants: v, failed } }))
  const [phase, setPhase] = useState(!saved ? 'generating' : saved.failed ? 'failed' : 'results') // generating | results | failed | error
  const [step, setStep] = useState(0)
  const [stepDetail, setStepDetail] = useState('')
  const [variants, setVariants] = useState(saved?.variants || [])
  const [selected, setSelected] = useState(
    saved ? saved.variants.find((v) => v === selectedVariant) || saved.variants.filter((v) => modeOf(v) === 'full_pipeline').sort(byBest)[0] || saved.variants[0] || null : null)
  const [mode, setMode] = useState(modeOf(selected))
  const shown = variants.filter((v) => modeOf(v) === mode)   // `variants` holds the scripts of every mode
  const modeInfo = MODES.find((m) => m.value === mode)
  const [editTarget, setEditTarget] = useState(null)
  const [editedHook, setEditedHook] = useState('')
  const [buildingPlan, setBuildingPlan] = useState(false)
  const [planError, setPlanError] = useState('')
  const [errorMsg, setErrorMsg] = useState('')

  useEffect(() => { if (!saved) runGeneration() }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  // Show the scripts of another mode (written on request).
  const switchMode = (m) => {
    setMode(m)
    setSelected(variants.filter((v) => modeOf(v) === m).sort(byBest)[0] || null)
  }

  // Write three new scripts in the current mode and follow the progress.
  const runGeneration = async () => {
    setPhase('generating')
    setStep(0)
    setStepDetail('')
    setSelected(null)
    const others = variants.filter((v) => modeOf(v) !== mode)
    try {
      const { failed, variants: fresh } = await generateScripts({
        topic: selectedTopic?.topic,
        // Research card → scripting context (why it trends, angle, real evidence).
        // Own ideas have no research behind them, so no trend is sent.
        trend: selectedTopic?.evidence ? {
          why_trending: selectedTopic.signals?.[0] || '',
          suggested_angle: selectedTopic.whyThis || '',
          evidence: selectedTopic.evidence,
        } : null,
        creatorProfile,
        mode,
        onStep: (s) => { setStep(s.id - 1); setStepDetail(s.detail || '') },
      })
      const v = [...others, ...fresh]
      const below = failed && mode === 'full_pipeline'   // the comparison modes are shown whatever they score
      setVariants(v)
      keepRun(v, below)
      // This topic is already a draft: save the comparison scripts with it. Its own script
      // (and video) must stay, so regenerating that mode does not change the draft.
      if (productionPlan?.contentId && productionPlan.title === topicKey && modeOf(selectedVariant) !== mode) {
        const { contentId, ...plan } = { ...productionPlan, variants: v }
        setProductionPlan({ ...plan, contentId })
        updateContent(contentId, { plan })
      }
      // Start on the best-scoring variant; the creator can switch freely
      setSelected([...fresh].sort(byBest)[0] || null)
      setPhase(below ? 'failed' : 'results')
    } catch (err) {
      setPhase('error')
      setErrorMsg(err?.message || 'Script generation failed. Check that the backend server is running.')
    }
  }

  // Turn the chosen script into a production plan.
  const proceed = async () => {
    if (!selected) return
    // same script as before: keep its plan, edits and video
    if (selected === selectedVariant && productionPlan) { navigate('production'); return }
    setBuildingPlan(true)
    setPlanError('')
    try {
      // Saves the script as a Draft in the library (plan.contentId)
      const { plan } = await buildProductionPlan(selected, { niche: creatorProfile?.niche || '', variants })
      setSelectedVariant(selected)
      setProductionPlan(plan)
      // a new script starts clean, not with the previous script's video
      setExportXML(null)
      setVideoTimeline(null)
      setVideoResult(null)
      setPublishStatus(null)
      navigate('production')
    } catch (err) {
      setPlanError(err?.message || 'Could not save this script. Check that the backend is running.')
    } finally {
      setBuildingPlan(false)
    }
  }

  // Save the edited hook.
  const saveHook = () => {
    const updated = { ...editTarget, hook: editedHook }
    const next = variants.map((v) => (v.id === editTarget.id ? updated : v))
    setVariants(next)
    keepRun(next, false)
    if (selected?.id === editTarget.id) setSelected(updated)
    setEditTarget(null)
  }

  // The page title with this text.
  const hero = (lead, aside) => (
    <PageHero step="02" label="Scripting" title={['Script', 'Variants']} topic={selectedTopic?.topic} lead={lead} aside={aside} />
  )

  // ── Generating ──────────────────────────────────────────────────────────────
  if (phase === 'generating') {
    return (
      <Page art="script">
        {hero('Writing three scripts in your voice and measuring each one. This takes a few minutes.')}
        <JobProgress icon={PenLine} title="Writing your scripts" steps={GEN_STEPS} currentStep={step} detail={stepDetail}
          hint="Three variants in your voice, each scored on style, hook, structure and timing." />
      </Page>
    )
  }

  // ── Backend error ───────────────────────────────────────────────────────────
  if (phase === 'error') {
    return (
      <Page art="script">
        {hero('Something went wrong while writing your scripts.')}
        <div className="max-w-xl space-y-4">
          <Alert type="error">{errorMsg}</Alert>
          <div className="flex gap-2">
            <Btn icon={RotateCcw} onClick={runGeneration}>Try again</Btn>
            {variants.length > 0
              ? <Btn variant="ghost" icon={ArrowLeft} onClick={() => { switchMode(modeOf(variants[0])); setPhase('results') }}>Back to scripts</Btn>
              : <Btn variant="ghost" icon={ArrowLeft} onClick={() => navigate('topic-select')}>Change topic</Btn>}
          </div>
        </div>
      </Page>
    )
  }

  // ── No variant passed ───────────────────────────────────────────────────────
  if (phase === 'failed') {
    return (
      <Page art="script">
        {hero('None of the variants reached the quality bar. Regenerate, change the topic, or edit one by hand.')}
        <Card className="max-w-2xl p-6">
          <div className="mb-4 flex items-center gap-2 text-sm font-medium text-vh-strong">
            <AlertTriangle size={16} className="text-vh-warn" /> No candidate scored {PASS}% or more
          </div>
          <ul className="divide-y divide-vh-line/10 rounded-lg border border-vh-edge/25">
            {variants.map((v) => (
              <li key={v.id} className="flex items-center justify-between px-4 py-3 text-sm">
                <span className="text-vh-text">{v.label}</span>
                <span className="font-semibold text-vh-bad tabular">{v.overall ?? '—'}%</span>
              </li>
            ))}
          </ul>
          {variants[0]?.failReason && (
            <div className="mt-4"><Alert type="warning"><span className="font-medium">Example issue:</span> {variants[0].failReason}</Alert></div>
          )}
          <div className="mt-6 flex flex-wrap gap-2">
            <Btn icon={RotateCcw} onClick={runGeneration}>Regenerate</Btn>
            <Btn variant="secondary" icon={ArrowLeft} onClick={() => navigate('topic-select')}>Change topic</Btn>
            <Btn variant="ghost" icon={Edit2} onClick={() => {
              // Real mode: keep the generated (below-threshold) variants and edit them by hand
              const v = USE_REAL_BACKEND && variants.length ? variants : MOCK_SCRIPT_VARIANTS(selectedTopic?.topic)
              setVariants(v); setSelected(v[0]); setPhase('results')
            }}>Edit manually</Btn>
          </div>
        </Card>
      </Page>
    )
  }

  // ── Results ─────────────────────────────────────────────────────────────────
  const topPickId = [...shown].sort(byBest)[0]?.id
  const totalDuration = selected?.scenes?.length ? selected.scenes[selected.scenes.length - 1].endTime || '0:30' : '0:30'
  const [hookA, hookB] = splitHook(unquote(selected?.hook || ''))

  return (
    <Page art="script">
      {hero(
        <>Scripts for “{selectedTopic?.topic}”. Every score below is measured — hover the info icons to see how.</>,
      )}

      {/* Same topic, hooks and scoring; only what the writer knows about the creator changes */}
      <div className="mb-7 flex flex-wrap items-center gap-x-5 gap-y-2">
        <Segmented label="How much the writer knows about you" options={MODES} value={mode} onChange={switchMode} />
        <p className="text-[15px]">Written from {modeInfo.lead}.</p>
      </div>
      {shown.length === 0 && (
        <Card className="max-w-2xl p-6">
          <p className="text-[16px]">No {modeInfo.label.toLowerCase()} scripts for this topic yet. Writing them takes a few minutes and uses one script credit.</p>
          <Btn className="mt-5" icon={PenLine} onClick={runGeneration}>Write them</Btn>
        </Card>
      )}

      {/* Variant tabs */}
      <Stagger role="tablist" aria-label="Script variants" className="grid gap-5 sm:grid-cols-3">
        {shown.map((v) => {
          const on = selected?.id === v.id
          const ok = passed(v)
          return (
            <StaggerItem as="button" key={v.id} type="button" role="tab" aria-selected={on} onClick={() => setSelected(v)}
              className={`min-w-0 w-full rounded-2xl border-2 border-vh-night bg-white p-5 text-left transition-[transform,box-shadow] duration-200
                ${on ? 'shadow-accent' : 'hover:-translate-y-0.5 hover:shadow-hard-sm'}`}>
              <div className="flex items-start justify-between gap-3">
                <span className="flex flex-wrap items-center gap-2 pt-1">
                  <span className="font-mono text-[13px] font-semibold uppercase tracking-[0.06em]">{v.label}</span>
                  {v.id === topPickId && <span className="rounded bg-vh-accent2 px-1.5 py-0.5 font-mono text-[12px] font-bold text-white">Top pick</span>}
                </span>
                <span className={`display text-[3rem] leading-[0.85] tabular ${ok ? '' : 'text-vh-accent2'}`}>
                  <CountUp value={v.overall ?? '—'} />%
                </span>
              </div>
              <p className="mt-3 truncate text-[15px] font-bold">{v.hookType}{v.structure ? ` · ${v.structure}` : ''}</p>
              <p className={`mt-1.5 flex items-center gap-1 text-[15px] font-medium ${ok ? '' : 'text-vh-accent2'}`}>
                {ok ? <Check size={15} strokeWidth={3} /> : <X size={15} strokeWidth={3} />}
                {ok ? (on ? 'Passed · selected' : 'Passed')
                  : `${unsourced(v) ? 'Has a line to fix' : v.languageOk === false ? 'Language mix off' : `Below ${PASS}%`}${on ? ' · selected' : ''}`}
              </p>
            </StaggerItem>
          )
        })}
      </Stagger>

      {/* Selected variant: the hook on a black panel */}
      {selected && (
        <Card tone="dark" className="mt-9 p-6 sm:p-9">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex min-w-0 max-w-full flex-wrap gap-2">
              <Badge color="accent" size="md" className="max-w-full"><span className="truncate">{selected.hookType}</span></Badge>
              {selected.structure && (
                <Badge color="steel" size="md" className="max-w-full"><span className="truncate" title={selected.structure}>{selected.structure}</span></Badge>
              )}
            </div>
            <div className="flex items-center gap-5 text-[15px] font-semibold">
              <button type="button" onClick={() => { setEditTarget(selected); setEditedHook(selected.hook) }}
                className="text-vh-accent underline underline-offset-4 hover:text-vh-accent-hover">Edit hook</button>
              <span className="group relative flex items-center gap-1 underline underline-offset-4">
                How is this scored? <InfoTip text={HOW.overall} />
              </span>
            </div>
          </div>

          <blockquote className="display mt-7 text-[clamp(2rem,4.4vw,3.6rem)] leading-[1.02]">
            <span className="text-vh-cream">“{hookA}</span>
            {hookB && <span className="text-vh-accent"> {hookB}</span>}
            <span className={hookB ? 'text-vh-accent' : 'text-vh-cream'}>”</span>
          </blockquote>

          <div className="mt-9 grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
            <ScoreBar label="Style consistency" value={selected.styleConsistency} hint={HOW.style} />
            <ScoreBar label="Hook alignment" value={selected.hookAlignment} hint={HOW.hook} />
            <ScoreBar label="Structure" value={selected.structureAlignment} hint={HOW.structure} />
            <ScoreBar label="Timing fit" value={selected.timingFit} hint={HOW.timing} />
          </div>

          {selected.feedback?.length > 0 && (
            <ul className="mt-7 space-y-1.5">
              {selected.feedback.slice(0, 4).map((f, i) => (
                <li key={i} className="flex items-start gap-2 text-[15px] leading-relaxed">
                  <AlertTriangle size={15} className="mt-0.5 shrink-0 text-vh-accent" />{f}
                </li>
              ))}
            </ul>
          )}
          {!selected.feedback?.length && passed(selected) && selected.evaluatorScores && (
            <p className="mt-7 flex items-center gap-2 text-[16px]">
              <Check size={17} strokeWidth={3} /> No issues found by the evaluator.
            </p>
          )}
        </Card>
      )}

      {/* Scenes */}
      {selected?.scenes?.length > 0 && (
        <Card shadow={false} as="section" className="mt-10 overflow-hidden">
          <header className="flex flex-wrap items-center justify-between gap-2 border-b-2 border-vh-night px-5 py-4 sm:px-8">
            <h2 className="display text-[2.2rem]">{selected.scenes.length} scenes · {totalDuration}</h2>
            <span className="font-mono text-[13px]">Full script of {selected.label.toLowerCase()}</span>
          </header>
          <Stagger as="ol" gap={0.05} className="divide-y divide-vh-night/15">
            {selected.scenes.map((sc, i) => (
              <StaggerItem as="li" key={i} className="grid gap-2 px-5 py-4 transition-colors hover:bg-vh-cream/60 sm:grid-cols-[9.5rem_9.5rem_1fr] sm:items-center sm:gap-4 sm:px-8">
                {/* phones: time + segment on one line, text below; wider: three columns */}
                <div className="flex items-center gap-3 sm:contents">
                  <span className="font-mono text-[13px]">{sc.startTime}{sc.endTime ? `–${sc.endTime}` : ''}</span>
                  <span><SegmentTag segment={sc.segment} /></span>
                </div>
                <p className="text-[16px] font-medium leading-relaxed">{sc.voiceover}</p>
              </StaggerItem>
            ))}
          </Stagger>
        </Card>
      )}

      <Sources facts={selected?.facts} />

      {planError && <Alert type="error" className="mt-6">{planError}</Alert>}

      <ActionBar actions={<>
        {shown.length > 0 && <Btn variant="secondary" icon={RotateCcw} onClick={runGeneration}>Regenerate</Btn>}
        <Btn size="lg" onClick={proceed} loading={buildingPlan} disabled={!selected} iconRight={ArrowRight}>
          {buildingPlan ? 'Building plan…' : 'Continue to plan'}
        </Btn>
      </>}>
        {selected ? (
          <div>
            <p className="flex items-center gap-1.5 text-lg font-bold">
              {passed(selected) ? <Check size={19} strokeWidth={3} /> : <AlertTriangle size={17} className="text-vh-accent" />}
              {selected.label.replace('VARIANT', 'Variant')} selected · {selected.overall ?? '—'}%
            </p>
            <p className="mt-0.5 text-[15px]">You can still edit every scene in the next step.</p>
          </div>
        ) : <p className="text-[15px]">Choose a variant</p>}
      </ActionBar>

      <Modal open={!!editTarget} onClose={() => setEditTarget(null)} title={`Edit hook · ${editTarget?.label || ''}`}>
        <Textarea label="Hook" value={editedHook} onChange={(e) => setEditedHook(e.target.value)} rows={4}
          hint="Scores were measured on the original hook; they update when you regenerate." />
        <div className="mt-5 flex justify-end gap-2">
          <Btn variant="ghost" onClick={() => setEditTarget(null)}>Cancel</Btn>
          <Btn onClick={saveHook}>Save hook</Btn>
        </div>
      </Modal>
    </Page>
  )
}

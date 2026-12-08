// Where the Back button of each screen goes. <Page> (components/ui.jsx) shows it
// on every screen listed here; a screen can pass its own `back` instead.
// Workflow screens go to the step before them. Account screens can be opened from
// anywhere, so they return to the screen the user came from.
// Home screens (landing, studio, first set-up choice) have nothing to go back to.

const PARENT = {
  'ideation':               ['dashboard', 'Back to studio'],
  'topic-select':           ['ideation', 'Back to ideation'],
  'script':                 ['topic-select', 'Back to topics'],
  'production':             ['script', 'Back to scripts'],
  'output':                 ['production', 'Back to plan'],
  'xml-export':             ['output', 'Back to output'],
  'video-gen':              ['output', 'Back to output'],
  'publish':                ['output', 'Back to output'],
  'style-update':           ['dashboard', 'Back to studio'],
  'style-profile':          ['dashboard', 'Back to studio'],
  'onboarding-new':         ['creator-type', 'All options'],
  'onboarding-experienced': ['creator-type', 'All options'],
}
const FROM_ANYWHERE = ['library', 'library-scheduled', 'settings', 'billing', 'pricing']

/** The Back button of the current screen: { label, onClick }, or null on home screens. */
export function backFor({ screen, navigate, goBack, selectedVariant }) {
  if (FROM_ANYWHERE.includes(screen)) return { label: 'Back', onClick: goBack }
  // a draft opened from the library has no script variants to go back to
  const parent = screen === 'production' && !selectedVariant ? PARENT.ideation : PARENT[screen]
  return parent ? { label: parent[1], onClick: () => navigate(parent[0]) } : null
}

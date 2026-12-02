import { useEffect, useState } from 'react'

import { Advisor } from './pages/Advisor'
import { Lessons } from './pages/Lessons'
import { Overview } from './pages/Overview'
import { Review } from './pages/Review'

const VIEWS = [
  { id: 'overview', label: 'Overview', hint: 'Is it running, and keeping up?' },
  { id: 'review', label: 'Review', hint: 'Judge its decisions' },
  { id: 'lessons', label: 'Lessons', hint: 'What it has learned' },
  { id: 'advisor', label: 'Advisor', hint: 'Job map and sizing' },
] as const

type ViewId = (typeof VIEWS)[number]['id']
type ThemePref = 'auto' | 'light' | 'dark'

function viewFromHash(): ViewId {
  const wanted = window.location.hash.replace(/^#/, '')
  return VIEWS.some((view) => view.id === wanted) ? (wanted as ViewId) : 'overview'
}

/** The shell: a title, four tabs, a theme toggle.
 *
 * The view lives in the URL hash so a page can be linked to and the back
 * button works. Only the visible page is mounted, which matters for the
 * overview: it polls, and should not keep a warehouse awake from behind
 * another tab.
 */
export default function App() {
  const [view, setView] = useState<ViewId>(viewFromHash)
  const [theme, setTheme] = useState<ThemePref>(
    () => (localStorage.getItem('snow-gent-theme') as ThemePref | null) ?? 'auto',
  )

  useEffect(() => {
    const onHash = () => setView(viewFromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    const root = document.documentElement
    if (theme === 'auto') root.removeAttribute('data-theme')
    else root.setAttribute('data-theme', theme)
    localStorage.setItem('snow-gent-theme', theme)
  }, [theme])

  return (
    <div className="app">
      <header className="masthead">
        <h1>snow-gent · operations</h1>

        <nav className="tabs" aria-label="Sections">
          {VIEWS.map((item) => (
            <a
              key={item.id}
              href={`#${item.id}`}
              title={item.hint}
              aria-current={view === item.id ? 'page' : undefined}
            >
              {item.label}
            </a>
          ))}
        </nav>

        <div className="segmented" role="group" aria-label="Theme">
          {(['auto', 'light', 'dark'] as const).map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={theme === option}
              onClick={() => setTheme(option)}
            >
              {option}
            </button>
          ))}
        </div>
      </header>

      {view === 'overview' ? <Overview /> : null}
      {view === 'review' ? <Review /> : null}
      {view === 'lessons' ? <Lessons /> : null}
      {view === 'advisor' ? <Advisor /> : null}
    </div>
  )
}

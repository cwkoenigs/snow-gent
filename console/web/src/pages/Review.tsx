import { useState } from 'react'

import { fetchEpisodes, postVerdict } from '../api'
import { exact, parseUtc, stamp } from '../format'
import { useResource } from '../hooks/useResource'
import type { Episode, Verdict } from '../types'

const WINDOWS = [
  { label: '24h', hours: 24 },
  { label: '3d', hours: 72 },
  { label: '7d', hours: 168 },
] as const

const SHOW = [
  { id: 'needs_review', label: 'Needs review' },
  { id: 'alerted', label: 'Alerted' },
  { id: 'watched', label: 'Watched' },
  { id: 'reviewed', label: 'Reviewed' },
  { id: 'all', label: 'All' },
] as const

const SEVERITY_COLOR: Record<string, string> = {
  CRITICAL: 'var(--status-critical)',
  HIGH: 'var(--status-serious)',
  MEDIUM: 'var(--status-warning)',
}

interface Choice {
  verdict: Verdict
  label: string
  /** What submitting this does, in terms of what the agent will do next. */
  consequence: string
}

/** Which verdicts make sense depends on what the agent did. The wording is the
 *  reviewer's, the stored value is the agent's: "it was right to stay quiet"
 *  is recorded as NOISE on a WATCHED episode, which the learning pass scores
 *  as a correct call. */
function choicesFor(action: string | null): Choice[] {
  if (action === 'ALERTED') {
    return [
      {
        verdict: 'USEFUL',
        label: 'Worth the alert',
        consequence: 'Counts in favour of the lessons this decision relied on.',
      },
      {
        verdict: 'NOISE',
        label: 'Noise',
        consequence:
          'Counts against the lessons it relied on, and mutes this signature for 7 days at the next learning pass.',
      },
      {
        verdict: 'WRONG_SEVERITY',
        label: 'Wrong severity',
        consequence: 'Right to alert, wrong level. Counts against the lessons it relied on.',
      },
    ]
  }
  return [
    {
      verdict: 'NOISE',
      label: 'Right to stay quiet',
      consequence: 'Confirms the call. Counts in favour of the lessons it relied on.',
    },
    {
      verdict: 'MISSED',
      label: 'Should have alerted',
      consequence: 'Counts against the lessons it relied on. The clearest correction there is.',
    },
    {
      verdict: 'WRONG_SEVERITY',
      label: 'Wrong severity',
      consequence: 'Right direction, wrong level. Counts against the lessons it relied on.',
    },
  ]
}

const VERDICT_LABEL: Record<Verdict, string> = {
  USEFUL: 'Worth the alert',
  NOISE: 'Noise',
  MISSED: 'Should have alerted',
  WRONG_SEVERITY: 'Wrong severity',
}

function SeverityPill({ severity }: { severity: string | null }) {
  const name = severity ?? 'UNKNOWN'
  return (
    <span className="pill">
      <span className="dot" style={{ background: SEVERITY_COLOR[name] ?? 'var(--baseline)' }} />
      {name}
    </span>
  )
}

function EpisodeCard({ episode }: { episode: Episode }) {
  const [pending, setPending] = useState<Choice | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Shown the moment the server confirms, without waiting for the list to
  // reload: the reviewer should see their verdict land where they gave it.
  const [given, setGiven] = useState<Verdict | null>(null)

  const verdict = given ?? episode.verdict
  const noteId = `note-${episode.episode_id}`

  async function submit() {
    if (!pending) return
    setBusy(true)
    setError(null)
    try {
      await postVerdict(episode.episode_id, pending.verdict, note)
      setGiven(pending.verdict)
      setPending(null)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  return (
    <article className="card episode">
      <div className="episode-head">
        <SeverityPill severity={episode.severity} />
        <span className="pill plain">{episode.action ?? '—'}</span>
        {episode.degraded ? <span className="pill plain">triage failed</span> : null}
        <h2>{episode.title ?? '(no title)'}</h2>
      </div>

      <div className="meta-line">
        <span>{stamp(parseUtc(episode.created_at))}</span>
        <span>{episode.source ?? 'unknown source'}</span>
        <span>{exact(episode.occurrences)} occurrences</span>
        {episode.confidence != null ? (
          <span>confidence {Number(episode.confidence).toFixed(2)}</span>
        ) : null}
        <span>
          {exact(episode.lessons_applied ?? 0)} lesson
          {Number(episode.lessons_applied ?? 0) === 1 ? '' : 's'} used
        </span>
        <span className="mono">{episode.fingerprint}</span>
      </div>

      {episode.summary ? <p className="episode-text">{episode.summary}</p> : null}
      {episode.likely_cause ? (
        <p className="episode-text muted">
          <b>Likely cause</b> {episode.likely_cause}
        </p>
      ) : null}

      {verdict ? (
        <div className="verdict-given">
          <span className="pill plain">Reviewed: {VERDICT_LABEL[verdict] ?? verdict}</span>
          {episode.reviewed_by ? <span>by {episode.reviewed_by}</span> : null}
          {episode.reviewed_at ? <span>{stamp(parseUtc(episode.reviewed_at))}</span> : null}
          {episode.verdict_note ? <span className="wrap">“{episode.verdict_note}”</span> : null}
          {given ? <span>Applied at the next learning pass.</span> : null}
        </div>
      ) : pending ? (
        <div className="verdict-confirm">
          <p>
            <b>{pending.label}.</b> {pending.consequence}
          </p>
          <label htmlFor={noteId}>Why (optional, but it is the useful part)</label>
          <input
            id={noteId}
            type="text"
            value={note}
            maxLength={4000}
            placeholder="e.g. nightly reload, expected until 03:00"
            onChange={(event) => setNote(event.target.value)}
          />
          <div className="button-row">
            <button type="button" className="primary-button" disabled={busy} onClick={submit}>
              {busy ? 'Saving…' : 'Submit verdict'}
            </button>
            <button
              type="button"
              className="ghost-button"
              disabled={busy}
              onClick={() => setPending(null)}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="button-row">
          {choicesFor(episode.action).map((choice) => (
            <button
              key={choice.verdict}
              type="button"
              className="ghost-button"
              onClick={() => setPending(choice)}
            >
              {choice.label}
            </button>
          ))}
        </div>
      )}

      {error ? (
        <p className="inline-error" role="alert">
          Could not save the verdict: {error}
        </p>
      ) : null}
    </article>
  )
}

/** Give verdicts on the agent's decisions.
 *
 * This page is the one place the console writes anything. A verdict is the
 * agent's only ground truth, so each one is a two-step act: pick it, read what
 * it will do, then submit.
 */
export function Review() {
  const [hours, setHours] = useState<number>(72)
  const [show, setShow] = useState<string>('needs_review')

  const { data, error, loading, refetching, refresh } = useResource(
    `episodes:${hours}:${show}`,
    (signal) => fetchEpisodes(hours, show, signal),
  )
  const episodes = data?.episodes ?? []

  return (
    <>
      <div className="filter-row">
        <span className="filter-label">Window</span>
        <div className="segmented" role="group" aria-label="Time window">
          {WINDOWS.map((window) => (
            <button
              key={window.hours}
              type="button"
              aria-pressed={hours === window.hours}
              onClick={() => setHours(window.hours)}
            >
              {window.label}
            </button>
          ))}
        </div>

        <span className="filter-label">Show</span>
        <div className="segmented" role="group" aria-label="Which decisions">
          {SHOW.map((option) => (
            <button
              key={option.id}
              type="button"
              aria-pressed={show === option.id}
              onClick={() => setShow(option.id)}
            >
              {option.label}
            </button>
          ))}
        </div>

        <span className="spacer" />
        <button type="button" className="ghost-button" onClick={refresh}>
          Refresh
        </button>
      </div>

      <p className="page-note">
        The agent only improves when its decisions are judged. Each verdict here is applied to the
        lessons that decision relied on, the next time the learning pass runs.
      </p>

      {error ? (
        <div className="banner" role="alert">
          <h2>Could not load decisions</h2>
          <p>{error}</p>
        </div>
      ) : null}

      {loading && !data ? (
        <div className="empty">Loading…</div>
      ) : (
        <div className="content stack" data-refetching={refetching}>
          {episodes.length === 0 ? (
            <div className="card empty">
              {show === 'needs_review'
                ? 'Nothing waiting for review in this window.'
                : 'No decisions match in this window.'}
            </div>
          ) : (
            episodes.map((episode) => (
              // No reload after a verdict. Under "Needs review" that would make
              // the card vanish the instant it was judged; it stays, showing
              // the result, until the reviewer refreshes.
              <EpisodeCard key={episode.episode_id} episode={episode} />
            ))
          )}
          {episodes.length >= 100 ? (
            <p className="page-note">Showing the newest 100. Narrow the window to see older ones.</p>
          ) : null}
        </div>
      )}
    </>
  )
}

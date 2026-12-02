import { useMemo, useState } from 'react'

import { fetchLessons } from '../api'
import { StatTile } from '../components/StatTile'
import { exact, parseUtc, stamp } from '../format'
import { useResource } from '../hooks/useResource'
import type { Lesson } from '../types'

const KINDS = ['ALL', 'SUPPRESS', 'ESCALATE', 'CONTEXT', 'RUNBOOK'] as const

const KIND_MEANING: Record<string, string> = {
  SUPPRESS: 'known to be benign',
  ESCALATE: 'known to be serious',
  CONTEXT: 'background that changes how to read it',
  RUNBOOK: 'what to do about it',
}

function record(lesson: Lesson): string {
  const wins = Number(lesson.win_count ?? 0)
  const losses = Number(lesson.loss_count ?? 0)
  if (wins + losses === 0) return 'untested'
  return `${wins} right · ${losses} wrong`
}

/** What the agent has learned, and how each lesson has held up.
 *
 * Read-only. A lesson is promoted or retired by verdicts on the decisions that
 * used it, not by hand — that arithmetic is the only ground truth in the loop,
 * so this page shows it rather than offering a way around it.
 */
export function Lessons() {
  const [kind, setKind] = useState<(typeof KINDS)[number]>('ALL')
  const [showRetired, setShowRetired] = useState(false)

  const { data, error, loading, refetching, refresh } = useResource('lessons', (signal) =>
    fetchLessons(signal),
  )

  const all = data?.lessons ?? []
  const floor = data?.min_lesson_confidence ?? 0
  const active = all.filter((lesson) => lesson.active)
  const retired = all.length - active.length
  const belowFloor = active.filter(
    (lesson) => Number(lesson.effective_confidence ?? 0) < floor,
  ).length

  const rows = useMemo(
    () =>
      all.filter(
        (lesson) =>
          (showRetired || lesson.active) && (kind === 'ALL' || lesson.kind === kind),
      ),
    [all, kind, showRetired],
  )

  const pending = Number(data?.backlog.pending_verdicts ?? 0)

  return (
    <>
      <div className="filter-row">
        <span className="filter-label">Kind</span>
        <div className="segmented" role="group" aria-label="Lesson kind">
          {KINDS.map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={kind === option}
              title={KIND_MEANING[option]}
              onClick={() => setKind(option)}
            >
              {option === 'ALL' ? 'All' : option.charAt(0) + option.slice(1).toLowerCase()}
            </button>
          ))}
        </div>

        <span className="spacer" />
        <button
          type="button"
          className="ghost-button"
          aria-pressed={showRetired}
          onClick={() => setShowRetired((value) => !value)}
        >
          {showRetired ? 'Hide retired' : `Show retired (${retired})`}
        </button>
        <button type="button" className="ghost-button" onClick={refresh}>
          Refresh
        </button>
      </div>

      {error ? (
        <div className="banner" role="alert">
          <h2>Could not load lessons</h2>
          <p>{error}</p>
        </div>
      ) : null}

      {loading && !data ? (
        <div className="empty">Loading…</div>
      ) : data ? (
        <div className="content" data-refetching={refetching}>
          <div className="grid kpis">
            <StatTile
              label="Active lessons"
              value={exact(active.length)}
              note={
                belowFloor > 0
                  ? `${exact(belowFloor)} below the retrieval floor`
                  : 'all in use'
              }
            />
            <StatTile label="Retired" value={exact(retired)} note="shown wrong often enough" />
            <StatTile
              label="Verdicts waiting"
              value={exact(pending)}
              note={
                pending > 0 ? 'applied at the next learning pass' : 'everything given is applied'
              }
            />
            <StatTile
              label="Last learning pass"
              value={
                data.backlog.last_reflected_at
                  ? stamp(parseUtc(data.backlog.last_reflected_at)).split(',')[0] ?? '—'
                  : 'never'
              }
              note={
                data.backlog.last_reflected_at
                  ? stamp(parseUtc(data.backlog.last_reflected_at))
                  : 'run `make reflect`'
              }
            />
          </div>

          <div className="card">
            <div className="card-head">
              <h2>Lessons</h2>
              <p className="subtitle">
                Confidence is earned: it moves with verdicts on the decisions that used the lesson.
                Below {floor.toFixed(2)} a lesson stops being shown to the agent.
              </p>
            </div>
            {rows.length === 0 ? (
              <div className="empty">No lessons match</div>
            ) : (
              <div className="table-wrap">
                <table className="data">
                  <thead>
                    <tr>
                      <th>Kind</th>
                      <th>Applies to</th>
                      <th>Guidance</th>
                      <th className="num">Confidence</th>
                      <th>Track record</th>
                      <th className="num">Retrieved</th>
                      <th>Source</th>
                      <th>Updated</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((lesson) => {
                      const confidence = Number(lesson.effective_confidence ?? 0)
                      return (
                        <tr key={lesson.lesson_id} className={lesson.active ? '' : 'retired'}>
                          <td>
                            {lesson.kind}
                            {lesson.active ? '' : ' (retired)'}
                          </td>
                          <td className="wrap">{lesson.pattern}</td>
                          <td className="wrap">
                            {lesson.lesson}
                            {lesson.rationale ? (
                              <span className="cell-note">Why: {lesson.rationale}</span>
                            ) : null}
                          </td>
                          <td className="num">
                            {confidence.toFixed(2)}
                            {lesson.active && confidence < floor ? (
                              <span className="cell-note">below floor</span>
                            ) : null}
                          </td>
                          <td>{record(lesson)}</td>
                          <td className="num">{exact(lesson.hit_count)}</td>
                          <td>{lesson.source ?? '—'}</td>
                          <td>{stamp(parseUtc(lesson.updated_at))}</td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      ) : null}
    </>
  )
}

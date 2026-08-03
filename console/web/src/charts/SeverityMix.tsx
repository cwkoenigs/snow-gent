import { useMemo, useState } from 'react'

import { exact } from '../format'
import { useMeasure } from '../hooks/useMeasure'
import type { MixRow } from '../types'

/** Action is *identity*, not magnitude, so it gets categorical slots assigned in
 *  fixed order. The colour follows the action, never its rank in the current
 *  window — filtering to a shorter window must not repaint the survivors. */
export const ACTION_ORDER = ['ALERTED', 'SUPPRESSED', 'WATCHED'] as const
const ACTION_COLOR: Record<string, string> = {
  ALERTED: 'var(--series-1)',
  SUPPRESSED: 'var(--series-2)',
  WATCHED: 'var(--series-3)',
}
const OTHER_COLOR = 'var(--text-muted)'

/** Severity is the row category, ordered worst-first — the reader scans from the
 *  top and stops as soon as they have seen what they came for. */
const SEVERITY_ORDER = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'NOISE']

const LABEL_WIDTH = 74
const ROW_HEIGHT = 30
const BAR_HEIGHT = 20
const SEGMENT_GAP = 2

interface Props {
  rows: MixRow[]
}

interface Segment {
  action: string
  value: number
}

export function SeverityMix({ rows }: Props) {
  const { ref, width } = useMeasure<HTMLDivElement>()
  const [hovered, setHovered] = useState<{ severity: string; action: string; value: number } | null>(
    null,
  )

  const { severities, byRow, maxTotal, actions } = useMemo(() => {
    const present = new Set(rows.map((r) => r.severity))
    const ordered = [
      ...SEVERITY_ORDER.filter((s) => present.has(s)),
      ...[...present].filter((s) => !SEVERITY_ORDER.includes(s)).sort(),
    ]

    const actionSet = new Set(rows.map((r) => r.action))
    const orderedActions = [
      ...ACTION_ORDER.filter((a) => actionSet.has(a)),
      ...[...actionSet].filter((a) => !ACTION_ORDER.includes(a as never)).sort(),
    ]

    const grouped = new Map<string, Segment[]>()
    let max = 0
    for (const severity of ordered) {
      const segments = orderedActions
        .map((action) => ({
          action,
          value: rows
            .filter((r) => r.severity === severity && r.action === action)
            .reduce((sum, r) => sum + Number(r.n ?? 0), 0),
        }))
        .filter((segment) => segment.value > 0)
      grouped.set(severity, segments)
      max = Math.max(
        max,
        segments.reduce((sum, s) => sum + s.value, 0),
      )
    }

    return { severities: ordered, byRow: grouped, maxTotal: Math.max(max, 1), actions: orderedActions }
  }, [rows])

  const plotWidth = Math.max(width - LABEL_WIDTH - 44, 10)
  const height = Math.max(severities.length * ROW_HEIGHT, ROW_HEIGHT)

  return (
    <div className="card">
      <div className="card-head">
        <h2>Decisions by severity</h2>
        <p className="subtitle">
          What the agent concluded, and what the harness did about it
        </p>
      </div>

      <div className="chart-wrap" ref={ref}>
        {severities.length === 0 ? (
          <div className="empty">No episodes in this window</div>
        ) : (
          <svg width={width || 300} height={height} role="img" aria-label="Episodes by severity and action">
            {severities.map((severity, rowIndex) => {
              const segments = byRow.get(severity) ?? []
              const total = segments.reduce((sum, s) => sum + s.value, 0)
              const y = rowIndex * ROW_HEIGHT + (ROW_HEIGHT - BAR_HEIGHT) / 2
              let cursor = LABEL_WIDTH

              return (
                <g key={severity}>
                  <text
                    x={LABEL_WIDTH - 10}
                    y={y + BAR_HEIGHT / 2 + 4}
                    textAnchor="end"
                    fontSize={11.5}
                    fill="var(--text-secondary)"
                  >
                    {severity}
                  </text>

                  {segments.map((segment) => {
                    const segmentWidth = (segment.value / maxTotal) * plotWidth
                    const x = cursor
                    // The 2px surface gap does the separating — never a border
                    // drawn around the fill.
                    cursor += segmentWidth + SEGMENT_GAP
                    return (
                      <rect
                        key={segment.action}
                        x={x}
                        y={y}
                        width={Math.max(segmentWidth - SEGMENT_GAP, 1)}
                        height={BAR_HEIGHT}
                        rx={2}
                        fill={ACTION_COLOR[segment.action] ?? OTHER_COLOR}
                        opacity={
                          hovered && !(hovered.severity === severity && hovered.action === segment.action)
                            ? 0.55
                            : 1
                        }
                        onPointerEnter={() =>
                          setHovered({ severity, action: segment.action, value: segment.value })
                        }
                        onPointerLeave={() => setHovered(null)}
                      />
                    )
                  })}

                  {/* One direct label per bar — the total at the tip. Per-segment
                      values live in the tooltip and the table. */}
                  <text
                    x={cursor + 4}
                    y={y + BAR_HEIGHT / 2 + 4}
                    fontSize={11.5}
                    fill="var(--text-secondary)"
                    style={{ fontVariantNumeric: 'tabular-nums' }}
                  >
                    {exact(total)}
                  </text>
                </g>
              )
            })}
          </svg>
        )}

        {hovered ? (
          <div className="tooltip" style={{ left: LABEL_WIDTH, top: 0 }}>
            <div className="tt-head">{hovered.severity}</div>
            <div className="tt-row">
              <span
                className="tt-key"
                style={{ background: ACTION_COLOR[hovered.action] ?? OTHER_COLOR }}
              />
              <span className="tt-value">{exact(hovered.value)}</span>
              <span className="tt-name">{hovered.action.toLowerCase()}</span>
            </div>
          </div>
        ) : null}
      </div>

      {/* A legend is always present once there are two or more series, so
          identity never rests on colour matching alone. */}
      {actions.length > 0 ? (
        <div className="legend">
          {actions.map((action) => (
            <span className="legend-item" key={action}>
              <span
                className="swatch"
                style={{ background: ACTION_COLOR[action] ?? OTHER_COLOR }}
              />
              {action.toLowerCase()}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  )
}

import { useMemo, useState } from 'react'

import { axisTime, stamp } from '../format'
import { useMeasure } from '../hooks/useMeasure'
import { columnPath, niceScale } from './scale'

export interface Point {
  t: Date
  v: number
}

interface Props {
  title: string
  subtitle?: string
  seriesName: string
  points: Point[]
  spanHours: number
  formatValue: (value: number) => string
  /** Axis-tick formatter, when ticks want to be terser than tooltip values. */
  formatTick?: (value: number) => string
  /** Round tick steps to whole numbers — for counts, which have no halves. */
  integerTicks?: boolean
  /** Domain-specific tick steps, e.g. TIME_STEPS_MS for durations. */
  tickSteps?: number[]
  mode?: 'line' | 'column'
  /** A horizontal reference the reader is meant to compare against. */
  threshold?: { value: number; label: string }
  height?: number
}

const MARGIN = { top: 12, right: 14, bottom: 24, left: 48 }
const MAX_BAR_WIDTH = 24
const BAR_GAP = 2

/** A single-series chart over time.
 *
 * One series means no legend box — the card title already names what is
 * plotted, and a one-swatch legend would just restate it. Values stay
 * reachable without hovering via the table view, so the tooltip enhances
 * rather than gates.
 */
export function TimeSeries({
  title,
  subtitle,
  seriesName,
  points,
  spanHours,
  formatValue,
  formatTick,
  integerTicks,
  tickSteps,
  mode = 'line',
  threshold,
  height = 168,
}: Props) {
  const { ref, width } = useMeasure<HTMLDivElement>()
  const [active, setActive] = useState<number | null>(null)

  const innerWidth = Math.max(width - MARGIN.left - MARGIN.right, 10)
  const innerHeight = height - MARGIN.top - MARGIN.bottom

  const scale = useMemo(() => {
    const dataMax = points.reduce((acc, p) => Math.max(acc, p.v), 0)
    // The threshold is part of the domain: an axis that stops below it would
    // hide the very line the reader is meant to compare against.
    return niceScale(Math.max(dataMax, threshold?.value ?? 0), {
      steps: tickSteps,
      integer: integerTicks,
    })
  }, [points, threshold, tickSteps, integerTicks])

  const maxValue = scale.max
  const yTicks = scale.ticks
  const tickLabel = formatTick ?? formatValue

  const toY = (value: number) => MARGIN.top + innerHeight - (value / maxValue) * innerHeight

  const bandWidth = points.length > 0 ? innerWidth / points.length : innerWidth
  const barWidth = Math.max(Math.min(bandWidth - BAR_GAP, MAX_BAR_WIDTH), 1)

  const toX = (index: number) => {
    if (mode === 'column') return MARGIN.left + index * bandWidth + bandWidth / 2
    if (points.length <= 1) return MARGIN.left + innerWidth / 2
    return MARGIN.left + (index / (points.length - 1)) * innerWidth
  }

  const linePath = useMemo(() => {
    if (mode !== 'line' || points.length === 0) return ''
    return points.map((p, i) => `${i === 0 ? 'M' : 'L'} ${toX(i)} ${toY(p.v)}`).join(' ')
    // toX/toY close over width-derived values, which is what should retrigger this.
  }, [points, mode, width, maxValue, innerHeight])

  const areaPath = useMemo(() => {
    if (mode !== 'line' || points.length < 2) return ''
    const baseline = MARGIN.top + innerHeight
    return `${linePath} L ${toX(points.length - 1)} ${baseline} L ${toX(0)} ${baseline} Z`
  }, [linePath, points, mode, innerHeight, width])

  function handlePointer(event: React.PointerEvent<SVGSVGElement>) {
    if (points.length === 0) return
    const bounds = event.currentTarget.getBoundingClientRect()
    const x = event.clientX - bounds.left

    if (mode === 'column') {
      const index = Math.floor((x - MARGIN.left) / bandWidth)
      setActive(index >= 0 && index < points.length ? index : null)
      return
    }

    // The crosshair finds the X: snap to the nearest data position so the
    // reader aims at a time, never at a 2px line.
    const ratio = (x - MARGIN.left) / innerWidth
    const index = Math.round(ratio * (points.length - 1))
    setActive(Math.min(Math.max(index, 0), points.length - 1))
  }

  function handleKey(event: React.KeyboardEvent<SVGSVGElement>) {
    if (points.length === 0) return
    if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
      event.preventDefault()
      const step = event.key === 'ArrowRight' ? 1 : -1
      setActive((current) => {
        const next = (current ?? (step > 0 ? -1 : points.length)) + step
        return Math.min(Math.max(next, 0), points.length - 1)
      })
    } else if (event.key === 'Escape') {
      setActive(null)
    }
  }

  const activePoint = active != null ? points[active] : undefined
  const summary = `${title}: ${points.length} points, peak ${formatValue(
    points.reduce((acc, p) => Math.max(acc, p.v), 0),
  )}`

  return (
    <div className="card">
      <div className="card-head">
        <h2>{title}</h2>
        {subtitle ? <p className="subtitle">{subtitle}</p> : null}
      </div>

      <div className="chart-wrap" ref={ref}>
        {points.length === 0 ? (
          <div className="empty" style={{ height }}>
            No cycles in this window
          </div>
        ) : (
          <>
            <svg
              width={width || 300}
              height={height}
              role="img"
              aria-label={summary}
              tabIndex={0}
              onPointerMove={handlePointer}
              onPointerLeave={() => setActive(null)}
              onBlur={() => setActive(null)}
              onKeyDown={handleKey}
              style={{ display: 'block', touchAction: 'none' }}
            >
              {/* Gridlines: solid hairlines one step off the surface, recessive. */}
              {yTicks.map((tick) => (
                <g key={tick}>
                  <line
                    x1={MARGIN.left}
                    x2={MARGIN.left + innerWidth}
                    y1={toY(tick)}
                    y2={toY(tick)}
                    stroke="var(--gridline)"
                    strokeWidth={1}
                  />
                  <text
                    x={MARGIN.left - 8}
                    y={toY(tick) + 3.5}
                    textAnchor="end"
                    fontSize={10.5}
                    fill="var(--text-muted)"
                    style={{ fontVariantNumeric: 'tabular-nums' }}
                  >
                    {tickLabel(tick)}
                  </text>
                </g>
              ))}

              {threshold && threshold.value <= maxValue ? (
                <g>
                  <line
                    x1={MARGIN.left}
                    x2={MARGIN.left + innerWidth}
                    y1={toY(threshold.value)}
                    y2={toY(threshold.value)}
                    stroke="var(--baseline)"
                    strokeWidth={1}
                  />
                  <text
                    x={MARGIN.left + innerWidth}
                    y={toY(threshold.value) - 5}
                    textAnchor="end"
                    fontSize={10.5}
                    fill="var(--text-muted)"
                  >
                    {threshold.label}
                  </text>
                </g>
              ) : null}

              {mode === 'line' ? (
                <>
                  {/* Area wash at ~10% — a hint of volume, never a saturated block. */}
                  {areaPath ? <path d={areaPath} fill="var(--series-1)" opacity={0.1} /> : null}
                  <path
                    d={linePath}
                    fill="none"
                    stroke="var(--series-1)"
                    strokeWidth={2}
                    strokeLinejoin="round"
                    strokeLinecap="round"
                  />
                  {/* End marker with a surface ring so it stays legible on the line. */}
                  {points.length > 0 ? (
                    <circle
                      cx={toX(points.length - 1)}
                      cy={toY(points[points.length - 1]!.v)}
                      r={4}
                      fill="var(--series-1)"
                      stroke="var(--surface-1)"
                      strokeWidth={2}
                    />
                  ) : null}
                </>
              ) : (
                points.map((point, index) => {
                  const y = toY(point.v)
                  const barHeight = MARGIN.top + innerHeight - y
                  const x = MARGIN.left + index * bandWidth + (bandWidth - barWidth) / 2
                  return (
                    <path
                      key={point.t.getTime()}
                      d={columnPath(x, y, barWidth, barHeight)}
                      fill="var(--series-1)"
                      opacity={active == null || active === index ? 1 : 0.55}
                    />
                  )
                })
              )}

              {/* Baseline last so marks sit on it rather than under it. */}
              <line
                x1={MARGIN.left}
                x2={MARGIN.left + innerWidth}
                y1={MARGIN.top + innerHeight}
                y2={MARGIN.top + innerHeight}
                stroke="var(--baseline)"
                strokeWidth={1}
              />

              {activePoint ? (
                <g pointerEvents="none">
                  <line
                    x1={toX(active!)}
                    x2={toX(active!)}
                    y1={MARGIN.top}
                    y2={MARGIN.top + innerHeight}
                    stroke="var(--baseline)"
                    strokeWidth={1}
                  />
                  {mode === 'line' ? (
                    <circle
                      cx={toX(active!)}
                      cy={toY(activePoint.v)}
                      r={4}
                      fill="var(--series-1)"
                      stroke="var(--surface-1)"
                      strokeWidth={2}
                    />
                  ) : null}
                </g>
              ) : null}

              {/* X labels: first, middle, last — enough to orient without clutter. */}
              {[0, Math.floor(points.length / 2), points.length - 1]
                .filter((index, position, all) => all.indexOf(index) === position)
                .map((index, position, all) => (
                  <text
                    key={index}
                    x={toX(index)}
                    y={height - 6}
                    textAnchor={position === 0 ? 'start' : position === all.length - 1 ? 'end' : 'middle'}
                    fontSize={10.5}
                    fill="var(--text-muted)"
                    style={{ fontVariantNumeric: 'tabular-nums' }}
                  >
                    {axisTime(points[index]!.t, spanHours)}
                  </text>
                ))}
            </svg>

            {activePoint ? (
              <div
                className="tooltip"
                style={{
                  left: Math.min(Math.max(toX(active!) + 12, 4), Math.max(width - 150, 4)),
                  top: 4,
                }}
              >
                <div className="tt-head">{stamp(activePoint.t)}</div>
                <div className="tt-row">
                  <span className="tt-key" style={{ background: 'var(--series-1)' }} />
                  <span className="tt-value">{formatValue(activePoint.v)}</span>
                  <span className="tt-name">{seriesName}</span>
                </div>
              </div>
            ) : null}
          </>
        )}
      </div>
    </div>
  )
}

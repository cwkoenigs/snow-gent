interface Props {
  values: number[]
  width?: number
  height?: number
  /** Points to condense the series down to. Twelve is the stat-tile default. */
  buckets?: number
}

/** The trend line inside a stat tile.
 *
 * Deliberately unlabelled and non-interactive: it shows shape, not values. The
 * numbers it summarises are all in the chart above and the table below, so it
 * never becomes the only way to read something.
 */
export function Sparkline({ values, width = 120, height = 26, buckets = 12 }: Props) {
  if (values.length === 0) return <svg width={width} height={height} aria-hidden="true" />

  // Condense to a fixed point count so a 24h window and a 7d window produce
  // the same visual density.
  const size = Math.ceil(values.length / buckets)
  const points: number[] = []
  for (let i = 0; i < values.length; i += size) {
    const slice = values.slice(i, i + size)
    points.push(slice.reduce((a, b) => a + b, 0) / slice.length)
  }

  const max = Math.max(...points, 1)
  const step = points.length > 1 ? width / (points.length - 1) : 0
  const toY = (value: number) => height - 2 - (value / max) * (height - 4)

  const path = points.map((value, i) => `${i === 0 ? 'M' : 'L'} ${i * step} ${toY(value)}`).join(' ')
  const lastValue = points[points.length - 1]!

  return (
    <svg width={width} height={height} aria-hidden="true" style={{ display: 'block' }}>
      <path
        d={path}
        fill="none"
        stroke="var(--text-muted)"
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      {/* Current period in the accent hue; the rest recedes. */}
      <circle
        cx={(points.length - 1) * step}
        cy={toY(lastValue)}
        r={2.5}
        fill="var(--series-1)"
        stroke="var(--surface-1)"
        strokeWidth={1.5}
      />
    </svg>
  )
}

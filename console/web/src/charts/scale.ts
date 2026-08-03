/** Shared scale helpers. Kept tiny and dependency-free on purpose — this is a
 *  handful of linear maps, and a charting library would be a larger surface
 *  than the thing it draws. */

/** Step mantissas, smallest first. A step is one of these times a power of ten. */
const MANTISSAS = [1, 2, 2.5, 5, 10]

/** Time-domain steps in milliseconds, for axes measured in duration.
 *  Decimal steps produce ticks like "2m 47s"; these produce "2m". */
export const TIME_STEPS_MS = [
  1_000, 2_000, 5_000, 10_000, 15_000, 30_000,
  60_000, 120_000, 300_000, 600_000, 900_000, 1_800_000, 3_600_000,
]

export interface Scale {
  max: number
  ticks: number[]
}

function stepFor(target: number, steps: number[] | undefined): number {
  if (steps) {
    const found = steps.find((step) => step >= target)
    if (found) return found
    // Past the largest listed step, keep doubling rather than giving up.
    let step = steps[steps.length - 1]!
    while (step < target) step *= 2
    return step
  }

  const magnitude = 10 ** Math.floor(Math.log10(target))
  const found = MANTISSAS.find((mantissa) => mantissa * magnitude >= target)
  return (found ?? 10) * magnitude
}

/** Pick clean, evenly spaced axis ticks that cover `rawMax`.
 *
 * Dividing the maximum by a fixed tick count is what produces axes labelled
 * "0 / 7 / 13 / 20" — technically correct and unreadable. Instead: choose a
 * round *step*, then let the axis top land wherever that puts it. Two tick
 * counts are tried and the one that wastes least headroom wins, so a chart
 * peaking at 20 gets 0/5/10/15/20 rather than 0/10/20/30.
 */
export function niceScale(
  rawMax: number,
  options: { steps?: number[]; integer?: boolean } = {},
): Scale {
  if (!Number.isFinite(rawMax) || rawMax <= 0) {
    const fallback = options.steps ? options.steps[0]! : 1
    return { max: fallback, ticks: [0, fallback] }
  }

  let best: Scale | null = null

  for (const count of [3, 4]) {
    let step = stepFor(rawMax / count, options.steps)
    if (options.integer) step = Math.max(1, Math.round(step))

    const max = step * count
    if (max < rawMax) continue
    if (best === null || max < best.max) {
      best = {
        max,
        ticks: Array.from({ length: count + 1 }, (_, i) => i * step),
      }
    }
  }

  // Both candidates covered rawMax by construction, but stay defensive: an
  // axis that silently clips the peak is worse than a slightly loose one.
  return best ?? { max: rawMax, ticks: [0, rawMax] }
}

/** A column path with rounded top corners and square feet on the baseline. */
export function columnPath(x: number, y: number, width: number, height: number, radius = 4): string {
  if (height <= 0) return ''
  const r = Math.min(radius, width / 2, height)
  return [
    `M ${x} ${y + height}`,
    `L ${x} ${y + r}`,
    `Q ${x} ${y} ${x + r} ${y}`,
    `L ${x + width - r} ${y}`,
    `Q ${x + width} ${y} ${x + width} ${y + r}`,
    `L ${x + width} ${y + height}`,
    'Z',
  ].join(' ')
}

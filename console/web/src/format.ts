/** Parse a timestamp coming back from the API.
 *
 * Snowflake TIMESTAMP_NTZ values serialise as "YYYY-MM-DD HH:MM:SS.ffffff" with
 * no zone marker. They are UTC by construction — the state tables default from
 * SYSDATE() — so the zone has to be stated explicitly here. Without this the
 * browser reads them as local time and every "seconds ago" is wrong by the
 * host's UTC offset, which looks like a stalled agent to anyone west of London.
 */
export function parseUtc(value: string | null | undefined): Date | null {
  if (!value) return null
  let s = value.trim()
  if (!s) return null

  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(s)
  s = s.replace(' ', 'T').replace(/(\.\d{3})\d+/, '$1')
  if (!hasZone) s += 'Z'

  const parsed = new Date(s)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

/** 1,284 · 12.9K · 4.2M — for stat tiles and hero figures. */
export function compact(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  const abs = Math.abs(value)
  if (abs < 1000) return String(Math.round(value))
  if (abs < 1_000_000) {
    const k = value / 1000
    return `${k < 10 ? k.toFixed(1) : Math.round(k)}K`
  }
  const m = value / 1_000_000
  return `${m < 10 ? m.toFixed(1) : Math.round(m)}M`
}

/** Full precision with thousands separators — for tables and tooltips. */
export function exact(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return value.toLocaleString()
}

/** A duration in milliseconds, at the coarsest unit that stays informative. */
export function duration(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return '—'
  if (ms < 1000) return `${Math.round(ms)}ms`
  const seconds = ms / 1000
  if (seconds < 10) return `${seconds.toFixed(1)}s`
  // Round once, then split. Splitting first rendered 119.6s as "1m 60s".
  const whole = Math.round(seconds)
  if (whole < 60) return `${whole}s`
  if (whole < 3600) return `${Math.floor(whole / 60)}m ${String(whole % 60).padStart(2, '0')}s`
  // Past an hour the seconds are noise, and "6300m 46s" is not a duration
  // anyone reads. Totals over many runs reach this range.
  const minutes = Math.round(whole / 60)
  return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, '0')}m`
}

/** Terser duration for axis ticks: "0", "30s", "2m", "1h".
 *
 * Tick values land on round steps, so they want a round label. The full
 * `duration()` form renders 120000ms as "2m 00s", which is noise on an axis. */
export function axisDuration(ms: number): string {
  if (ms === 0) return '0'
  if (ms < 1000) return `${Math.round(ms)}ms`

  const seconds = ms / 1000
  if (seconds < 60) return `${Number.isInteger(seconds) ? seconds : seconds.toFixed(1)}s`

  const minutes = seconds / 60
  if (minutes < 60) return `${Number.isInteger(minutes) ? minutes : minutes.toFixed(1)}m`

  const hours = minutes / 60
  return `${Number.isInteger(hours) ? hours : hours.toFixed(1)}h`
}

/** Split a duration so the unit can be rendered smaller than the figure. */
export function durationParts(ms: number | null | undefined): { value: string; unit: string } {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return { value: '—', unit: '' }
  if (ms < 1000) return { value: String(Math.round(ms)), unit: 'ms' }
  const seconds = ms / 1000
  if (seconds < 60) {
    return { value: seconds < 10 ? seconds.toFixed(1) : String(Math.round(seconds)), unit: 's' }
  }
  return { value: (seconds / 60).toFixed(1), unit: 'm' }
}

export function secondsAgo(seconds: number | null | undefined): { value: string; unit: string } {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return { value: '—', unit: '' }
  if (seconds < 90) return { value: String(Math.round(seconds)), unit: 's ago' }
  const minutes = seconds / 60
  if (minutes < 90) return { value: String(Math.round(minutes)), unit: 'm ago' }
  return { value: (minutes / 60).toFixed(1), unit: 'h ago' }
}

/** Clock label for a time axis; includes the date once the window is long. */
export function axisTime(date: Date, spanHours: number): string {
  if (spanHours > 48) {
    return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
  }
  return date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

/** Full local timestamp for tooltips and table cells. */
export function stamp(date: Date | null): string {
  if (!date) return '—'
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function truncate(text: string | null | undefined, max: number): string {
  if (!text) return '—'
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`
}

import { useEffect, useMemo, useState } from 'react'

import { SeverityMix } from './charts/SeverityMix'
import { TIME_STEPS_MS } from './charts/scale'
import { TimeSeries, type Point } from './charts/TimeSeries'
import { StatTile } from './components/StatTile'
import { StatusHero } from './components/StatusHero'
import {
  AlertsCard,
  FailuresCard,
  MixTable,
  RunsTable,
  SuppressionsCard,
} from './components/Tables'
import { axisDuration, compact, duration, durationParts, exact, parseUtc, stamp } from './format'
import { useDashboard } from './hooks/useDashboard'
import type { Run } from './types'

const WINDOWS = [
  { label: '1h', hours: 1 },
  { label: '6h', hours: 6 },
  { label: '24h', hours: 24 },
  { label: '3d', hours: 72 },
  { label: '7d', hours: 168 },
] as const

type ThemePref = 'auto' | 'light' | 'dark'

/** Condense per-cycle counts into fixed-width buckets.
 *
 * A 24h window at the default five-minute interval is ~288 cycles; drawn as
 * columns those are sub-pixel bars with no room for the 2px gap between them.
 * Bucketing by index rather than by clock is deliberate — cycles are evenly
 * spaced by construction, so index buckets are uniform in time without needing
 * empty-bucket handling.
 */
function bucketSum(runs: Run[], field: 'alerts_sent', buckets = 36): Point[] {
  if (runs.length === 0) return []
  const size = Math.max(1, Math.ceil(runs.length / buckets))
  const points: Point[] = []

  for (let i = 0; i < runs.length; i += size) {
    const slice = runs.slice(i, i + size)
    const at = parseUtc(slice[0]!.started_at)
    if (!at) continue
    points.push({
      t: at,
      v: slice.reduce((sum, run) => sum + Number(run[field] ?? 0), 0),
    })
  }
  return points
}

function series(runs: Run[], pick: (run: Run) => number | null): Point[] {
  return runs
    .map((run) => {
      const at = parseUtc(run.started_at)
      const value = pick(run)
      // A cycle still RUNNING has no duration or counts yet. That is unknown,
      // not zero: plotting it drew every chart diving to 0 at its right edge.
      return at && value != null ? { t: at, v: Number(value) } : null
    })
    .filter((point): point is Point => point !== null)
}

export default function App() {
  const [hours, setHours] = useState<number>(24)
  const [showTables, setShowTables] = useState(false)
  const [theme, setTheme] = useState<ThemePref>(
    () => (localStorage.getItem('snow-gent-theme') as ThemePref | null) ?? 'auto',
  )

  const { data, error, loading, refetching, refresh } = useDashboard(hours)

  useEffect(() => {
    const root = document.documentElement
    if (theme === 'auto') root.removeAttribute('data-theme')
    else root.setAttribute('data-theme', theme)
    localStorage.setItem('snow-gent-theme', theme)
  }, [theme])

  const runs = data?.runs ?? []

  const durationPoints = useMemo(() => series(runs, (run) => run.duration_ms), [runs])
  const groupPoints = useMemo(() => series(runs, (run) => run.groups_considered), [runs])
  const alertPoints = useMemo(() => bucketSum(runs, 'alerts_sent'), [runs])

  const totals = data?.totals
  const config = data?.config
  const failed = Number(totals?.failed_runs ?? 0)
  const totalRuns = Number(totals?.total_runs ?? 0)
  const undelivered = Number(totals?.alerts_undelivered ?? 0)
  const dryRunAlerts = Number(totals?.alerts_dry_run ?? 0)
  // Label charts from the snapshot on screen, not the button just pressed: if
  // the new window's request fails, the old window's data is still showing.
  const shownHours = data?.window_hours ?? hours

  return (
    <div className="app">
      <header className="masthead">
        <h1>snow-gent · operations</h1>
        {config ? (
          <span className="scope">
            {config.database}.{config.schema} · {config.warehouse}
            {data ? ` · updated ${stamp(parseUtc(data.generated_at))}` : ''}
          </span>
        ) : null}
      </header>

      {/* One filter row, above everything it scopes. Every panel below re-renders
          against the same slice, so the numbers always agree. */}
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

        <span className="spacer" />

        <button
          type="button"
          className="ghost-button"
          aria-pressed={showTables}
          onClick={() => setShowTables((value) => !value)}
        >
          {showTables ? 'Hide data tables' : 'Show data tables'}
        </button>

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

        <button type="button" className="ghost-button" onClick={refresh}>
          Refresh
        </button>
      </div>

      {error ? (
        <div className="banner" role="alert">
          <h2>Could not reach the agent&rsquo;s state tables</h2>
          <p>{error}</p>
        </div>
      ) : null}

      {config?.dry_run ? (
        <div className="banner" style={{ borderLeftColor: 'var(--status-warning)' }}>
          <h2>Dry run is enabled</h2>
          <p>
            Decisions are recorded and shown here, but no email leaves the account. Alert counts
            below reflect what <em>would</em> have been sent.
          </p>
        </div>
      ) : null}

      {loading && !data ? (
        <div className="empty">Loading…</div>
      ) : data ? (
        <div className="content" data-refetching={refetching}>
          <StatusHero
            health={data.health}
            agentStatus={data.agent_status}
            probeConfigured={data.agent_status_configured ?? false}
            lastRunAt={totals?.last_run_at ?? null}
          />

          <div className="grid kpis">
            <StatTile
              label="Cycles run"
              value={compact(Number(totals?.total_runs ?? 0))}
              note={
                totalRuns === 0
                  ? 'no cycles in this window'
                  : failed > 0
                    ? `${exact(failed)} failed`
                    : 'none failed'
              }
              noteTone={totalRuns > 0 && failed === 0 ? 'good' : 'default'}
            />
            <StatTile
              label="Alerts sent"
              value={compact(Number(totals?.alerts_sent ?? 0))}
              note={
                undelivered > 0
                  ? `${exact(undelivered)} failed to deliver`
                  : dryRunAlerts > 0
                    ? `${exact(dryRunAlerts)} dry run, not emailed`
                    : config
                      ? `cap ${config.max_alerts_per_run} per cycle`
                      : undefined
              }
              trend={alertPoints.map((point) => point.v)}
            />
            <StatTile
              label="Average cycle"
              value={durationParts(totals?.avg_duration_ms ?? null).value}
              unit={durationParts(totals?.avg_duration_ms ?? null).unit}
              note={`peak ${duration(totals?.max_duration_ms ?? null)}`}
              trend={durationPoints.map((point) => point.v)}
            />
            <StatTile
              label="Groups considered"
              value={compact(Number(totals?.groups_considered ?? 0))}
              note={config ? `cap ${config.max_groups_per_run} per cycle` : undefined}
              trend={groupPoints.map((point) => point.v)}
            />
          </div>

          {/* Three measures on three different scales, so three charts. Sharing
              one plot with two y-axes would invent a correlation the data does
              not contain. */}
          <div className="grid charts-3">
            <TimeSeries
              title="Cycle duration"
              subtitle="Wall-clock time per monitoring cycle"
              seriesName="duration"
              points={durationPoints}
              spanHours={shownHours}
              formatValue={(value) => duration(value)}
              formatTick={axisDuration}
              tickSteps={TIME_STEPS_MS}
              threshold={
                config
                  ? {
                      value: config.poll_interval_seconds * 1000,
                      label: `poll interval ${config.poll_interval_seconds}s`,
                    }
                  : undefined
              }
            />
            <TimeSeries
              title="Alerts sent"
              subtitle={`Summed per bucket across ${shownHours}h`}
              seriesName="alerts"
              points={alertPoints}
              spanHours={shownHours}
              mode="column"
              integerTicks
              formatValue={(value) => exact(Math.round(value))}
            />
            <TimeSeries
              title="Groups considered"
              subtitle="Distinct error signatures triaged per cycle"
              seriesName="groups"
              points={groupPoints}
              spanHours={shownHours}
              integerTicks
              formatValue={(value) => exact(Math.round(value))}
            />
          </div>

          <div className="grid split">
            <SeverityMix rows={data.episode_mix} />
            <FailuresCard failures={data.failures} />
          </div>

          <div className="grid split">
            <AlertsCard alerts={data.alerts} />
            <SuppressionsCard suppressions={data.suppressions} />
          </div>

          {showTables ? (
            <div className="grid">
              <MixTable rows={data.episode_mix} />
              <RunsTable runs={runs} />
            </div>
          ) : null}

          {config ? (
            <div className="config-strip">
              <span>
                <b>sources</b> {config.sources.join(', ')}
              </span>
              <span>
                <b>model</b> {config.cortex_model}
              </span>
              <span>
                <b>poll</b> {config.poll_interval_seconds}s
              </span>
              <span>
                <b>lookback</b> {config.lookback_minutes}m
              </span>
              <span>
                <b>severity floor</b> {config.min_severity_to_alert}
              </span>
              <span>
                <b>dedupe</b> {config.dedupe_window_minutes}m
              </span>
              <span>
                <b>recipients</b> {config.recipient_count}
              </span>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

import { Fragment, useState } from 'react'

import { fetchAdvisor, fetchFootprint } from '../api'
import { StatTile } from '../components/StatTile'
import { compact, duration, exact, parseUtc, stamp } from '../format'
import { useResource } from '../hooks/useResource'
import type { ProjectRow, Recommendation } from '../types'

const SHOW = [
  { id: 'change', label: 'Changes' },
  { id: 'trial', label: 'Trial runs' },
  { id: 'all', label: 'All jobs' },
] as const

type ShowId = (typeof SHOW)[number]['id']

function credits(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  if (value >= 100) return value.toFixed(0)
  if (value >= 1) return value.toFixed(2)
  return value.toFixed(4)
}

function percent(fraction: number | null | undefined): string {
  if (fraction == null || !Number.isFinite(fraction)) return '—'
  return `${Math.round(fraction * 100)}%`
}

function jobKey(rec: Recommendation): string {
  return [rec.project, rec.job, rec.env ?? '', rec.warehouse_name].join('|')
}

function RecommendationRow({ rec }: { rec: Recommendation }) {
  const [open, setOpen] = useState(false)
  const changing = rec.kind === 'CHANGE'

  return (
    <Fragment>
      <tr>
        <td>
          <button
            type="button"
            className="link-button"
            aria-expanded={open}
            onClick={() => setOpen((value) => !value)}
          >
            {open ? '▾' : '▸'} {rec.project} / {rec.job}
          </button>
          {rec.env ? <span className="cell-note">{rec.env}</span> : null}
        </td>
        <td className="mono">{rec.warehouse_name}</td>
        <td>
          {changing ? (
            <b>
              {rec.current_size} → {rec.recommended_size}
            </b>
          ) : (
            <>Keep {rec.current_size}</>
          )}
          {rec.explore_size ? <span className="cell-note">try {rec.explore_size} once</span> : null}
        </td>
        <td className="num">{changing ? percent(rec.saving_fraction) : '—'}</td>
        <td className="num">
          {duration(Number(rec.current_seconds ?? NaN) * 1000)}
          {changing ? ` → ${duration(Number(rec.recommended_seconds ?? NaN) * 1000)}` : ''}
        </td>
        <td className="num">
          {credits(rec.current_credits)}
          {changing ? ` → ${credits(rec.recommended_credits)}` : ''}
        </td>
        <td className="num">{exact(rec.runs_observed)}</td>
      </tr>
      {open ? (
        <tr className="detail">
          <td colSpan={7}>
            <p className="episode-text">{rec.rationale}</p>
            {rec.estimates.length > 0 ? (
              <table className="data nested">
                <thead>
                  <tr>
                    <th>Size</th>
                    <th className="num">Expected runtime</th>
                    <th className="num">Credits per run</th>
                    <th className="num">Runtime known to within</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {rec.estimates.map((estimate) => (
                    <tr key={estimate.size}>
                      <td>{estimate.size}</td>
                      <td className="num">{duration(estimate.seconds * 1000)}</td>
                      <td className="num">{credits(estimate.credits)}</td>
                      <td className="num">±{percent(Math.exp(estimate.uncertainty) - 1)}</td>
                      <td>
                        {estimate.size === rec.current_size ? 'current' : ''}
                        {estimate.size === rec.recommended_size && changing ? 'recommended' : ''}
                        {estimate.size === rec.explore_size ? 'worth a trial' : ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : null}
          </td>
        </tr>
      ) : null}
    </Fragment>
  )
}

function Footprint({ project }: { project: string }) {
  const { data, error, loading } = useResource(`footprint:${project}`, (signal) =>
    fetchFootprint(project, signal),
  )
  const objects = data?.objects ?? []

  return (
    <div className="card">
      <div className="card-head">
        <h2>What {project} touches</h2>
        <p className="subtitle">
          Every object its jobs read or wrote in the last 30 days, and the warehouses they ran on.
          Refreshed by each advisor pass.
        </p>
      </div>
      {error ? (
        <p className="inline-error" role="alert">
          {error}
        </p>
      ) : loading ? (
        <div className="empty">Loading…</div>
      ) : objects.length === 0 ? (
        <div className="empty">
          Nothing recorded for this project yet. Object-level rows need Enterprise Edition.
        </div>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Type</th>
                <th>Object</th>
                <th>Access</th>
                <th>Job</th>
                <th className="num">Queries</th>
                <th>Last seen</th>
              </tr>
            </thead>
            <tbody>
              {objects.map((row, index) => (
                <tr key={`${row.object_name}-${row.direction}-${row.job}-${index}`}>
                  <td>{row.object_domain ?? '—'}</td>
                  <td className="mono">{row.object_name ?? '—'}</td>
                  <td>{row.direction ?? '—'}</td>
                  <td>
                    {row.job ?? '—'}
                    {row.env ? ` (${row.env})` : ''}
                  </td>
                  <td className="num">{exact(row.queries)}</td>
                  <td>{stamp(parseUtc(row.last_seen))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function ProjectsCard({
  projects,
  selected,
  onSelect,
}: {
  projects: ProjectRow[]
  selected: string | null
  onSelect: (project: string) => void
}) {
  return (
    <div className="card">
      <div className="card-head">
        <h2>Projects</h2>
        <p className="subtitle">
          Last 30 days of tagged work, heaviest first. Select one to see what it touches.
        </p>
      </div>
      {projects.length === 0 ? (
        <div className="empty">No tagged job runs have been recorded yet</div>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Project</th>
                <th className="num">Jobs</th>
                <th className="num">Warehouses</th>
                <th className="num">Runs</th>
                <th className="num">Compute time</th>
                <th className="num">GB scanned</th>
                <th className="num">Runs with failures</th>
                <th>Last run</th>
              </tr>
            </thead>
            <tbody>
              {projects.map((project) => (
                <tr key={project.project} aria-selected={selected === project.project}>
                  <td>
                    <button
                      type="button"
                      className="link-button"
                      aria-pressed={selected === project.project}
                      onClick={() => onSelect(project.project)}
                    >
                      {project.project}
                    </button>
                  </td>
                  <td className="num">{exact(project.jobs)}</td>
                  <td className="num">{exact(project.warehouses)}</td>
                  <td className="num">{exact(project.runs)}</td>
                  <td className="num">
                    {duration(Number(project.execution_seconds ?? NaN) * 1000)}
                  </td>
                  <td className="num">{compact(project.gb_scanned)}</td>
                  <td className="num">{exact(project.runs_with_failures)}</td>
                  <td>{stamp(parseUtc(project.last_run_at))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

/** The job map and what the sizing learner suggests.
 *
 * Deliberately has no "apply" button. The advisor recommends; a person acts.
 * Turning these rows into warehouse changes is a separate decision with its
 * own guardrails, and it does not start with a button on this page.
 */
export function Advisor() {
  const [show, setShow] = useState<ShowId>('change')
  const [project, setProject] = useState<string | null>(null)

  const { data, error, loading, refetching, refresh } = useResource('advisor', (signal) =>
    fetchAdvisor(signal),
  )

  const all = data?.recommendations ?? []
  const changes = all.filter((rec) => rec.kind === 'CHANGE')
  const trials = all.filter((rec) => rec.explore_size)
  const rows = show === 'change' ? changes : show === 'trial' ? trials : all
  const last = data?.last_pass
  const sigma = last?.noise_sigma

  return (
    <>
      <div className="filter-row">
        <span className="filter-label">Show</span>
        <div className="segmented" role="group" aria-label="Which recommendations">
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
        {last?.started_at ? (
          <span className="scope">last pass {stamp(parseUtc(last.started_at))}</span>
        ) : null}
        <button type="button" className="ghost-button" onClick={refresh}>
          Refresh
        </button>
      </div>

      {error ? (
        <div className="banner" role="alert">
          <h2>Could not load the advisor</h2>
          <p>{error}</p>
        </div>
      ) : null}

      {loading && !data ? (
        <div className="empty">Loading…</div>
      ) : data && !data.available ? (
        <div className="banner" style={{ borderLeftColor: 'var(--baseline)' }}>
          <h2>The advisor has not been set up</h2>
          <p>
            Create its tables with <code>make advisor-sql</code>, then run a first pass with{' '}
            <code>snow-advisor run --backfill-days 90</code>. Jobs need a JSON query tag carrying{' '}
            <code>project</code>, <code>job</code> and <code>run_id</code>.
          </p>
          {data.reason ? <p className="mono">{data.reason}</p> : null}
        </div>
      ) : data ? (
        <div className="content" data-refetching={refetching}>
          <p className="page-note">
            Recommendations only. Nothing on this page, and nothing the advisor runs, changes a
            warehouse.
          </p>

          {last?.status === 'FAILED' ? (
            <div className="banner" role="alert">
              <h2>The last advisor pass failed</h2>
              <p>{last.error ?? 'No error was recorded.'}</p>
            </div>
          ) : null}

          <div className="grid kpis">
            <StatTile
              label="Jobs learned"
              value={exact(last?.jobs_seen ?? 0)}
              note={`from ${exact(last?.runs_used ?? 0)} runs`}
            />
            <StatTile
              label="Changes recommended"
              value={exact(changes.length)}
              note="backed by runs at more than one size"
            />
            <StatTile
              label="Trial runs suggested"
              value={exact(trials.length)}
              note="the only way it learns a new size"
            />
            <StatTile
              label="Typical prediction error"
              value={sigma != null ? `±${percent(Math.exp(Number(sigma)) - 1)}` : '—'}
              note="on runtime, scored before each run is learned"
            />
          </div>

          <div className="card" style={{ marginBottom: 12 }}>
            <div className="card-head">
              <h2>Warehouse sizing</h2>
              <p className="subtitle">
                Per run, counting an hour of runtime as worth{' '}
                {data.time_value_credits_per_hour ?? '—'} credit
                {data.time_value_credits_per_hour === 1 ? '' : 's'}. Never above {data.max_size}.
                Select a job for the estimate at every size.
              </p>
            </div>
            {rows.length === 0 ? (
              <div className="empty">
                {all.length === 0
                  ? 'No recommendations yet. A job needs at least five tagged runs.'
                  : show === 'change'
                    ? 'No changes recommended. See trial runs: without them there is no evidence.'
                    : 'Nothing to show'}
              </div>
            ) : (
              <div className="table-wrap">
                <table className="data">
                  <thead>
                    <tr>
                      <th>Job</th>
                      <th>Warehouse</th>
                      <th>Size</th>
                      <th className="num">Better by</th>
                      <th className="num">Runtime</th>
                      <th className="num">Credits per run</th>
                      <th className="num">Runs seen</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((rec) => (
                      <RecommendationRow key={jobKey(rec)} rec={rec} />
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="grid" style={{ marginBottom: 12 }}>
            <ProjectsCard
              projects={data.projects ?? []}
              selected={project}
              onSelect={(name) => setProject((current) => (current === name ? null : name))}
            />
          </div>

          {project ? <Footprint project={project} /> : null}
        </div>
      ) : null}
    </>
  )
}

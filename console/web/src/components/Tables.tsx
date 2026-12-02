import { duration, exact, parseUtc, stamp, truncate } from '../format'
import type { AlertRow, FailureRow, MixRow, Run, SuppressionRow } from '../types'

/** Every chart on this page has a table twin. Tooltips enhance; they never gate
 *  — anything the hover layer shows is readable here without a pointer. */

function Card({
  title,
  subtitle,
  children,
}: {
  title: string
  subtitle?: string
  children: React.ReactNode
}) {
  return (
    <div className="card">
      <div className="card-head">
        <h2>{title}</h2>
        {subtitle ? <p className="subtitle">{subtitle}</p> : null}
      </div>
      {children}
    </div>
  )
}

export function RunsTable({ runs }: { runs: Run[] }) {
  // Newest first here, even though the charts plot oldest-to-newest: a reader
  // scanning a table wants the most recent cycle at the top.
  const rows = [...runs].reverse().slice(0, 60)

  return (
    <Card title="Cycles" subtitle="Most recent first, newest 60 in the window">
      {rows.length === 0 ? (
        <div className="empty">No cycles in this window</div>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Started</th>
                <th>Status</th>
                <th className="num">Duration</th>
                <th className="num">Groups</th>
                <th className="num">Alerts</th>
                <th className="num">Iterations</th>
                <th>Run</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((run) => (
                <tr key={run.run_id}>
                  <td>{stamp(parseUtc(run.started_at))}</td>
                  <td>{run.status ?? '—'}</td>
                  <td className="num">{duration(run.duration_ms)}</td>
                  <td className="num">{exact(run.groups_considered)}</td>
                  <td className="num">{exact(run.alerts_sent)}</td>
                  <td className="num">{exact(run.iterations)}</td>
                  <td className="mono">{truncate(run.run_id, 14)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

export function FailuresCard({ failures }: { failures: FailureRow[] }) {
  return (
    <Card title="Failed cycles" subtitle="Cycles that raised — the list an operator acts on">
      {failures.length === 0 ? (
        <div className="empty">No failed cycles in this window</div>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Started</th>
                <th>Run</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              {failures.map((failure) => (
                <tr key={failure.run_id}>
                  <td>{stamp(parseUtc(failure.started_at))}</td>
                  <td className="mono">{truncate(failure.run_id, 14)}</td>
                  <td className="wrap">{failure.error ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

export function AlertsCard({ alerts }: { alerts: AlertRow[] }) {
  return (
    <Card title="Alerts" subtitle="Every alert the agent decided on, with its delivery status">
      {alerts.length === 0 ? (
        <div className="empty">No alerts in this window</div>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Sent</th>
                <th>Severity</th>
                <th>Subject</th>
                <th>Status</th>
                <th>Episode</th>
              </tr>
            </thead>
            <tbody>
              {alerts.map((alert) => (
                <tr key={alert.alert_id}>
                  <td>{stamp(parseUtc(alert.sent_at))}</td>
                  <td>{alert.severity ?? '—'}</td>
                  <td className="wrap">{alert.subject ?? '—'}</td>
                  <td>{alert.status ?? '—'}</td>
                  <td className="mono">{truncate(alert.episode_id, 14)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

export function MixTable({ rows }: { rows: MixRow[] }) {
  const sorted = [...rows].sort((a, b) => Number(b.n) - Number(a.n))

  return (
    <Card title="Decisions by severity — values" subtitle="The table twin of the chart above">
      {sorted.length === 0 ? (
        <div className="empty">No episodes in this window</div>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Severity</th>
                <th>Action</th>
                <th className="num">Episodes</th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((row) => (
                <tr key={`${row.severity}-${row.action}`}>
                  <td>{row.severity}</td>
                  <td>{row.action.toLowerCase()}</td>
                  <td className="num">{exact(Number(row.n))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

export function SuppressionsCard({ suppressions }: { suppressions: SuppressionRow[] }) {
  const indefinite = suppressions.filter((s) => s.is_indefinite).length

  return (
    <Card
      title="Active suppressions"
      subtitle="Muted fingerprints short-circuit before inference — they are invisible everywhere else on this page"
    >
      {suppressions.length === 0 ? (
        <div className="empty">Nothing is currently suppressed</div>
      ) : (
        <>
          {indefinite > 0 ? (
            <p className="subtitle" style={{ marginBottom: 8 }}>
              {indefinite} of {suppressions.length} never expire.
            </p>
          ) : null}
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>Fingerprint</th>
                  <th>Reason</th>
                  <th>Expires</th>
                  <th>Created by</th>
                </tr>
              </thead>
              <tbody>
                {suppressions.map((suppression) => (
                  <tr key={suppression.fingerprint}>
                    <td className="mono">{truncate(suppression.fingerprint, 16)}</td>
                    <td className="wrap">{suppression.reason ?? '—'}</td>
                    <td>
                      {suppression.is_indefinite ? 'never' : stamp(parseUtc(suppression.suppress_until))}
                    </td>
                    <td>{suppression.created_by ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Card>
  )
}

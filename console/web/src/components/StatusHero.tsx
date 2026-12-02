import { secondsAgo, stamp, parseUtc } from '../format'
import type { AgentStatus, Health, HealthState } from '../types'

/** Status colours are reserved for state and always ship with an icon and a
 *  label — a reader who cannot separate the hues still gets the meaning. */
const STATE_STYLE: Record<HealthState, { color: string; icon: string; label: string }> = {
  ok: { color: 'var(--status-good)', icon: '✓', label: 'Healthy' },
  warning: { color: 'var(--status-warning)', icon: '!', label: 'Warning' },
  degraded: { color: 'var(--status-critical)', icon: '✕', label: 'Degraded' },
  stalled: { color: 'var(--status-serious)', icon: '⏸', label: 'Stalled' },
  unknown: { color: 'var(--text-muted)', icon: '?', label: 'Unknown' },
}

interface Props {
  health: Health
  agentStatus: AgentStatus | null
  probeConfigured: boolean
  lastRunAt: string | null
}

export function StatusHero({ health, agentStatus, probeConfigured, lastRunAt }: Props) {
  const style = STATE_STYLE[health.state] ?? STATE_STYLE.unknown
  const ago = secondsAgo(health.seconds_since_last_run)
  const started = parseUtc(agentStatus?.started_at)

  return (
    <div className="card status-hero">
      <div>
        {/* The one hero figure on the page: is it alive, and how recently? */}
        <div className="figure">
          {ago.value}
          {ago.unit ? <span className="unit">{ago.unit}</span> : null}
        </div>
        <div className="figure-label">since last cycle</div>
      </div>

      <div style={{ flex: '1 1 240px', minWidth: 0 }}>
        <span className="status-pill">
          <span className="dot" style={{ background: style.color }} />
          <span aria-hidden="true">{style.icon}</span>
          {style.label}
        </span>
        <div className="status-detail">{health.reason}</div>
        <div className="status-meta">
          last cycle {stamp(parseUtc(lastRunAt))}
          {agentStatus?.total_runs != null ? ` · ${agentStatus.total_runs} runs this process` : ''}
          {started ? ` · up since ${stamp(started)}` : ''}
          {agentStatus == null
            ? probeConfigured
              ? ' · agent status endpoint not answering'
              : ' · service probe not configured'
            : ''}
        </div>
      </div>
    </div>
  )
}

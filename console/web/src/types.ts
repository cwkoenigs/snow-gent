export type HealthState = 'ok' | 'warning' | 'degraded' | 'stalled' | 'unknown'

export interface Health {
  state: HealthState
  reason: string
  consecutive_failures: number
  seconds_since_last_run: number | null
  overruns: number
}

export interface Run {
  run_id: string
  started_at: string
  finished_at: string | null
  status: string | null
  duration_ms: number | null
  groups_considered: number | null
  alerts_sent: number | null
  iterations: number | null
  model: string | null
  error: string | null
}

export interface Totals {
  total_runs: number | null
  failed_runs: number | null
  alerts_sent: number | null
  alerts_delivered?: number | null
  alerts_undelivered?: number | null
  alerts_dry_run?: number | null
  groups_considered: number | null
  last_run_at: string | null
  avg_duration_ms: number | null
  max_duration_ms: number | null
}

export interface MixRow {
  severity: string
  action: string
  n: number
}

export interface AlertRow {
  alert_id: string
  episode_id: string | null
  fingerprint: string | null
  severity: string | null
  subject: string | null
  recipients: string | null
  status: string | null
  error: string | null
  sent_at: string
}

export interface FailureRow {
  run_id: string
  started_at: string
  finished_at: string | null
  error: string | null
}

export interface SuppressionRow {
  fingerprint: string
  reason: string | null
  suppress_until: string | null
  created_by: string | null
  created_at: string
  is_indefinite: boolean
}

export interface PublicConfig {
  database: string
  schema: string
  warehouse: string
  sources: string[]
  cortex_model: string
  poll_interval_seconds: number
  lookback_minutes: number
  min_severity_to_alert: string
  max_alerts_per_run: number
  max_groups_per_run: number
  dedupe_window_minutes: number
  dry_run: boolean
  recipient_count: number
}

export interface AgentStatus {
  status?: string
  started_at?: string
  last_run_at?: string | null
  last_run_status?: string
  consecutive_failures?: number
  total_runs?: number
}

export interface Dashboard {
  generated_at: string
  window_hours: number
  config: PublicConfig
  health: Health
  agent_status: AgentStatus | null
  agent_status_configured?: boolean
  totals: Totals
  runs: Run[]
  episode_mix: MixRow[]
  alerts: AlertRow[]
  failures: FailureRow[]
  suppressions: SuppressionRow[]
}

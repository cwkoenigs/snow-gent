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

// -- Review -----------------------------------------------------------------

export type Verdict = 'USEFUL' | 'NOISE' | 'MISSED' | 'WRONG_SEVERITY'

export interface Episode {
  episode_id: string
  created_at: string
  fingerprint: string
  source: string | null
  severity: string | null
  action: string | null
  title: string | null
  summary: string | null
  likely_cause: string | null
  confidence: number | null
  occurrences: number | null
  lessons_applied: number | null
  degraded: boolean | null
  verdict: Verdict | null
  verdict_note: string | null
  reviewed_by: string | null
  reviewed_at: string | null
}

export interface EpisodesResponse {
  window_hours: number
  show: string
  episodes: Episode[]
}

// -- Lessons ----------------------------------------------------------------

export interface Lesson {
  lesson_id: string
  kind: string
  pattern: string
  lesson: string
  rationale: string | null
  source: string | null
  effective_confidence: number | null
  hit_count: number | null
  win_count: number | null
  loss_count: number | null
  active: boolean | null
  created_at: string | null
  updated_at: string | null
}

export interface LessonsResponse {
  lessons: Lesson[]
  backlog: {
    pending_verdicts?: number | null
    total_verdicts?: number | null
    last_reflected_at?: string | null
  }
  min_lesson_confidence: number
}

// -- Advisor ----------------------------------------------------------------

export interface Estimate {
  size: string
  seconds: number
  credits: number
  objective: number
  uncertainty: number
}

export interface Recommendation {
  project: string
  job: string
  env: string | null
  warehouse_name: string
  kind: 'KEEP' | 'CHANGE'
  current_size: string | null
  recommended_size: string | null
  explore_size: string | null
  saving_fraction: number | null
  current_seconds: number | null
  recommended_seconds: number | null
  current_credits: number | null
  recommended_credits: number | null
  runs_observed: number | null
  rationale: string | null
  estimates: Estimate[]
  created_at: string | null
}

export interface AdvisorPass {
  pass_id?: string
  started_at?: string | null
  finished_at?: string | null
  status?: string | null
  runs_used?: number | null
  jobs_seen?: number | null
  recommendations?: number | null
  changes?: number | null
  experiments?: number | null
  noise_sigma?: number | null
  error?: string | null
}

export interface ProjectRow {
  project: string
  jobs: number | null
  warehouses: number | null
  runs: number | null
  execution_seconds: number | null
  gb_scanned: number | null
  runs_with_failures: number | null
  last_run_at: string | null
}

export interface AdvisorResponse {
  available: boolean
  reason?: string
  last_pass?: AdvisorPass
  recommendations?: Recommendation[]
  projects?: ProjectRow[]
  time_value_credits_per_hour?: number
  max_size?: string
}

export interface FootprintRow {
  job: string | null
  env: string | null
  object_domain: string | null
  object_name: string | null
  direction: string | null
  queries: number | null
  first_seen: string | null
  last_seen: string | null
}

export interface FootprintResponse {
  project: string
  objects: FootprintRow[]
}

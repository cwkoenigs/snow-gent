import type {
  AdvisorResponse,
  Dashboard,
  EpisodesResponse,
  FootprintResponse,
  LessonsResponse,
  Verdict,
} from './types'

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init)

  if (!response.ok) {
    // FastAPI puts the useful part in `detail`; fall back to the status text
    // when the failure happened before the app got involved (proxy, 502).
    let detail = response.statusText
    try {
      const body = (await response.json()) as { detail?: unknown }
      if (typeof body.detail === 'string') detail = body.detail
      // Validation errors arrive as a list of {msg}; show the first.
      else if (Array.isArray(body.detail) && body.detail[0]?.msg) detail = body.detail[0].msg
    } catch {
      /* non-JSON error body — the status text is all we have */
    }
    throw new ApiError(detail, response.status)
  }

  return (await response.json()) as T
}

export function fetchDashboard(hours: number, signal?: AbortSignal): Promise<Dashboard> {
  return request<Dashboard>(`/api/dashboard?hours=${hours}`, { signal })
}

export function fetchEpisodes(
  hours: number,
  show: string,
  signal?: AbortSignal,
): Promise<EpisodesResponse> {
  const query = new URLSearchParams({ hours: String(hours), show })
  return request<EpisodesResponse>(`/api/episodes?${query}`, { signal })
}

/** The console's only write. See conn.py for why this one is allowed. */
export function postVerdict(
  episodeId: string,
  verdict: Verdict,
  note: string,
): Promise<{ feedback_id: string }> {
  return request(`/api/episodes/${encodeURIComponent(episodeId)}/verdict`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ verdict, note }),
  })
}

export function fetchLessons(signal?: AbortSignal): Promise<LessonsResponse> {
  return request<LessonsResponse>('/api/lessons', { signal })
}

export function fetchAdvisor(signal?: AbortSignal): Promise<AdvisorResponse> {
  return request<AdvisorResponse>('/api/advisor', { signal })
}

export function fetchFootprint(project: string, signal?: AbortSignal): Promise<FootprintResponse> {
  const query = new URLSearchParams({ project })
  return request<FootprintResponse>(`/api/advisor/footprint?${query}`, { signal })
}

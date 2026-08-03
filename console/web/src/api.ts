import type { Dashboard } from './types'

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

export async function fetchDashboard(hours: number, signal?: AbortSignal): Promise<Dashboard> {
  const response = await fetch(`/api/dashboard?hours=${hours}`, { signal })

  if (!response.ok) {
    // FastAPI puts the useful part in `detail`; fall back to the status text
    // when the failure happened before the app got involved (proxy, 502).
    let detail = response.statusText
    try {
      const body = (await response.json()) as { detail?: string }
      if (body.detail) detail = body.detail
    } catch {
      /* non-JSON error body — the status text is all we have */
    }
    throw new ApiError(detail, response.status)
  }

  return (await response.json()) as Dashboard
}

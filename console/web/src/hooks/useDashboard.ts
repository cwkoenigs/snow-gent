import { useCallback, useEffect, useRef, useState } from 'react'

import { fetchDashboard } from '../api'
import type { Dashboard } from '../types'

interface Result {
  data: Dashboard | null
  error: string | null
  loading: boolean
  refetching: boolean
  refresh: () => void
}

/** Poll the dashboard endpoint, holding the previous snapshot across refetches.
 *
 * Two things matter here. The previous render stays mounted while new data is
 * in flight — a skeleton on every poll would make the page flash every fifteen
 * seconds. And polling stops while the tab is hidden: each poll wakes a
 * Snowflake warehouse, and a forgotten background tab should not bill anyone
 * overnight.
 */
export function useDashboard(hours: number, intervalMs = 15_000): Result {
  const [data, setData] = useState<Dashboard | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [refetching, setRefetching] = useState(false)
  const [tick, setTick] = useState(0)

  const hasData = useRef(false)

  const refresh = useCallback(() => setTick((value) => value + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    async function load() {
      if (hasData.current) setRefetching(true)
      try {
        const next = await fetchDashboard(hours, controller.signal)
        if (cancelled) return
        setData(next)
        setError(null)
        hasData.current = true
      } catch (cause) {
        if (cancelled || controller.signal.aborted) return
        setError(cause instanceof Error ? cause.message : String(cause))
      } finally {
        if (!cancelled) {
          setLoading(false)
          setRefetching(false)
        }
      }
    }

    void load()

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [hours, tick])

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) refresh()
    }, intervalMs)

    // Catch up immediately when the tab comes back rather than waiting out the
    // remainder of an interval that elapsed while hidden.
    const onVisible = () => {
      if (!document.hidden) refresh()
    }
    document.addEventListener('visibilitychange', onVisible)

    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [intervalMs, refresh])

  return { data, error, loading, refetching, refresh }
}

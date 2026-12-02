import { useCallback, useEffect, useRef, useState } from 'react'

interface Result<T> {
  data: T | null
  error: string | null
  loading: boolean
  refetching: boolean
  refresh: () => void
}

/** Load something once, and again on demand.
 *
 * No timer, unlike the overview. These pages are read deliberately rather than
 * watched, the data moves on the scale of hours, and a page that redraws under
 * someone halfway through writing a verdict note is worse than a stale one.
 *
 * `load` must be stable for a given `key`: the effect re-runs when `key`
 * changes, not when the function identity does.
 */
export function useResource<T>(key: string, load: (signal: AbortSignal) => Promise<T>): Result<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [refetching, setRefetching] = useState(false)
  const [tick, setTick] = useState(0)

  const loader = useRef(load)
  loader.current = load
  const shownKey = useRef<string | null>(null)

  const refresh = useCallback(() => setTick((value) => value + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    // A different key is a different question: drop the old answer rather than
    // show it under the new heading while the new one loads.
    if (shownKey.current !== key) {
      setData(null)
      setLoading(true)
    } else {
      setRefetching(true)
    }

    loader
      .current(controller.signal)
      .then((next) => {
        if (cancelled) return
        setData(next)
        setError(null)
        shownKey.current = key
      })
      .catch((cause: unknown) => {
        if (cancelled || controller.signal.aborted) return
        setError(cause instanceof Error ? cause.message : String(cause))
      })
      .finally(() => {
        if (cancelled) return
        setLoading(false)
        setRefetching(false)
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [key, tick])

  return { data, error, loading, refetching, refresh }
}

import { useEffect, useState } from 'react'

/** Re-renders every `ms` and returns Date.now() — for countdowns / "x s ago" labels. */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(id)
  }, [ms])
  return now
}

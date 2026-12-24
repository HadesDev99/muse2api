import { useCallback, useState, type Dispatch, type SetStateAction } from "react"

export function readPersisted<T>(
  key: string,
  fallback: T,
  validate?: (val: unknown) => val is T
): T {
  try {
    const raw = localStorage.getItem(key)
    if (raw === null) return fallback
    const parsed: unknown = JSON.parse(raw)
    if (validate && !validate(parsed)) return fallback
    return parsed as T
  } catch {
    return fallback
  }
}

export function writePersisted<T>(key: string, value: T): void {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // Ignore quota or private mode storage errors
  }
}

export function usePersistedState<T>(
  key: string,
  initial: T | (() => T),
  validate?: (val: unknown) => val is T
): [T, Dispatch<SetStateAction<T>>] {
  const [state, setState] = useState<T>(() => {
    const fallback = typeof initial === "function" ? (initial as () => T)() : initial
    return readPersisted(key, fallback, validate)
  })

  const setPersisted: Dispatch<SetStateAction<T>> = useCallback(
    (next) => {
      setState((prev) => {
        const resolved = typeof next === "function" ? (next as (p: T) => T)(prev) : next
        writePersisted(key, resolved)
        return resolved
      })
    },
    [key]
  )

  return [state, setPersisted]
}

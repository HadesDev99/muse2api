import type { ApiFn } from "./api.ts"

export interface PollResponse {
  id?: string
  status?: string
  error?: string
  account?: string
  queue_elapsed?: number
  url?: string
  video?: { url?: string }
  data?: Array<{ url?: string; b64_json?: string; bytes?: number }>
  result?: { url?: string; bytes?: number }
}

export interface PollTaskOptions {
  api: ApiFn
  path: string
  intervalMs: number
  initial: PollResponse | null
  queueTimeoutSec: number
  execTimeoutSec: number
  isMounted: () => boolean
  onUpdate: (res: PollResponse) => void
  now?: () => number
  sleep?: (ms: number) => Promise<void>
}

export async function pollTask({
  api,
  path,
  intervalMs,
  initial,
  queueTimeoutSec,
  execTimeoutSec,
  isMounted,
  onUpdate,
  now = () => Date.now(),
  sleep = (ms) => new Promise((res) => setTimeout(res, ms)),
}: PollTaskOptions): Promise<PollResponse | null> {
  // Mirror backend's separate queue and generation budgets with safety headroom so the server's real status wins.
  const queueBudgetMs =
    queueTimeoutSec > 0 ? (queueTimeoutSec + 180) * 1000 : Number.POSITIVE_INFINITY
  const execBudgetMs = Math.max(execTimeoutSec * 2, execTimeoutSec + 600, 1200) * 1000
  const queuedAt = now()
  let processingAt: number | null = null
  let lastQueueElapsed = 0
  let failures = 0
  let current = initial

  while (true) {
    if (!isMounted()) return null
    if (current) {
      if (current.status === "completed" || current.status === "succeeded") return current
      if (current.status === "failed") throw new Error(current.error || "Failed")
      const isQueued = current.status === "queued" || current.status === "pending"
      const wasProcessing = processingAt !== null
      if (!isQueued && !wasProcessing) {
        processingAt = now()
      }
      if (typeof current.queue_elapsed === "number" && current.queue_elapsed > lastQueueElapsed) {
        if (wasProcessing && processingAt !== null) {
          processingAt += (current.queue_elapsed - lastQueueElapsed) * 1000
        }
        lastQueueElapsed = current.queue_elapsed
      }
      onUpdate(current)
    }

    const curNow = now()
    if (processingAt === null) {
      if (curNow - queuedAt >= queueBudgetMs) throw new Error("STUDIO_POLL_TIMEOUT")
    } else if (curNow - processingAt >= execBudgetMs) {
      throw new Error("STUDIO_POLL_TIMEOUT")
    }

    await sleep(intervalMs)
    if (!isMounted()) return null
    try {
      current = await api<PollResponse>(path)
      failures = 0
    } catch (err) {
      const status = (err as { status?: number })?.status
      if (status === 401 || status === 403 || status === 404) throw err
      if (++failures >= 6) throw err
      current = null
    }
  }
}

import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"
import type { ProxyPoolEntry } from "./types"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function isProxyEligible(p: ProxyPoolEntry): boolean {
  return p.enabled !== false && p.status?.ok !== false && p.status?.quality_ok !== false
}

export interface PickablePoolOptions {
  currentAccountId?: string | null
  currentServer?: string | null
}

export function getPickablePoolProxies(
  proxies: ProxyPoolEntry[],
  maxAccountsPerProxy: number,
  opts: PickablePoolOptions = {}
): ProxyPoolEntry[] {
  const cap = Math.max(1, Number(maxAccountsPerProxy) || 5)
  const currentAccountId = opts.currentAccountId || ""
  const currentServer = (opts.currentServer || "").trim()

  const isOwnedByCurrent = (p: ProxyPoolEntry): boolean => {
    if (currentServer && p.server === currentServer) return true
    if (currentAccountId && p.assigned_accounts?.some((a) => a.id === currentAccountId)) {
      return true
    }
    return false
  }

  return proxies
    .filter((p) => {
      if (!isProxyEligible(p)) return false
      const bound = p.assigned_accounts?.length ?? 0
      return bound < cap || isOwnedByCurrent(p)
    })
    .sort((a, b) => {
      const boundDiff = (a.assigned_accounts?.length ?? 0) - (b.assigned_accounts?.length ?? 0)
      if (boundDiff !== 0) return boundDiff
      const okRankA = a.status?.ok === true ? 0 : 1
      const okRankB = b.status?.ok === true ? 0 : 1
      if (okRankA !== okRankB) return okRankA - okRankB
      const scoreA = typeof a.status?.quality_score === "number" ? a.status.quality_score : -1
      const scoreB = typeof b.status?.quality_score === "number" ? b.status.quality_score : -1
      if (scoreA !== scoreB) return scoreB - scoreA
      const latA =
        typeof a.status?.latency_ms === "number" ? a.status.latency_ms : Number.POSITIVE_INFINITY
      const latB =
        typeof b.status?.latency_ms === "number" ? b.status.latency_ms : Number.POSITIVE_INFINITY
      if (latA !== latB) return latA - latB
      return (a.name || a.server).localeCompare(b.name || b.server)
    })
}

export function getVpnPoolProxies(proxies: ProxyPoolEntry[]): ProxyPoolEntry[] {
  return proxies
    .filter((p) => p.enabled !== false && p.status?.reachable !== false)
    .sort((a, b) => {
      const okRankA = a.status?.ok === true ? 0 : a.status?.reachable === true ? 1 : 2
      const okRankB = b.status?.ok === true ? 0 : b.status?.reachable === true ? 1 : 2
      if (okRankA !== okRankB) return okRankA - okRankB
      const scoreA = typeof a.status?.quality_score === "number" ? a.status.quality_score : -1
      const scoreB = typeof b.status?.quality_score === "number" ? b.status.quality_score : -1
      if (scoreA !== scoreB) return scoreB - scoreA
      const latA =
        typeof a.status?.latency_ms === "number" ? a.status.latency_ms : Number.POSITIVE_INFINITY
      const latB =
        typeof b.status?.latency_ms === "number" ? b.status.latency_ms : Number.POSITIVE_INFINITY
      if (latA !== latB) return latA - latB
      return (a.name || a.server).localeCompare(b.name || b.server)
    })
}

export async function copyToClipboard(text: string): Promise<void> {
  if (!text) throw new Error("Empty")
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text)
    return
  }
  const ta = document.createElement("textarea")
  ta.value = text
  ta.style.position = "fixed"
  ta.style.opacity = "0"
  document.body.appendChild(ta)
  ta.focus()
  ta.select()
  const ok = document.execCommand("copy")
  ta.remove()
  if (!ok) throw new Error("Copy failed")
}

export function fmtBytes(n?: number | null): string {
  if (n == null || Number.isNaN(n)) return "0 B"
  if (n < 1024) return `${n} B`
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1048576).toFixed(2)} MB`
}

export function fmtTime(ts?: number | null): string {
  if (!ts) return ""
  const d = new Date(ts * 1000)
  const p = (v: number) => String(v).padStart(2, "0")
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

export function fmtShortDateTime(ts?: number | null): string {
  if (!ts) return ""
  const d = new Date(ts * 1000)
  const p = (v: number) => String(v).padStart(2, "0")
  return `${p(d.getDate())}/${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function fmtCooldownLeft(sec?: number | null): string {
  const s = Math.max(0, Number(sec) || 0)
  if (s < 60) return "<1m"
  const minsTotal = Math.ceil(s / 60)
  const d = Math.floor(minsTotal / 1440)
  const h = Math.floor((minsTotal % 1440) / 60)
  const m = minsTotal % 60
  if (d > 0) return h > 0 ? `${d}d${h}h` : `${d}d`
  return h > 0 ? (m > 0 ? `${h}h${m}m` : `${h}h`) : `${m}m`
}

export function maskApiKey(k: string): string {
  if (!k) return ""
  return k.length <= 14 ? k : `${k.slice(0, 8)}••••••••••••${k.slice(-4)}`
}

export function sanitizeDisplayText(s: string): string {
  return s
    .replace(/\s*[\u00b7]\s*/g, ", ")
    .replace(/\s*[\u2014\u2013]\s*/g, ", ")
    .replace(/\s+\u002d\s+/g, ", ")
}

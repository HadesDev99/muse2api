import { useEffect, useState } from "react"
import { ChevronDown, ChevronRight, ExternalLink, Loader2, RefreshCw } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import type { DesktopUpdateInfo, DesktopUpdateProgress } from "@/lib/desktop"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import type { Lang, RepoStatus } from "@/lib/types"
import { cn, fmtBytes } from "@/lib/utils"

interface UpdateDialogProps {
  open: boolean
  status: RepoStatus | null
  isDesktop: boolean
  desktopUpdate: DesktopUpdateInfo | null
  desktopProgress: DesktopUpdateProgress | null
  desktopError: string
  checking: boolean
  upgrading: boolean
  lang: Lang
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenChange: (open: boolean) => void
  onCheckNow: () => Promise<void> | void
  onUpgradeNow: () => void
}

export interface HighlightItem {
  main: string
  detail: string
}

export interface ParsedHighlight {
  version: string | null
  items: HighlightItem[]
}

export function compareSemver(a: string, b: string): number {
  const pa = a.match(/\d+/g)?.map(Number) || []
  const pb = b.match(/\d+/g)?.map(Number) || []
  const len = Math.max(pa.length, pb.length)
  for (let i = 0; i < len; i++) {
    const da = pa[i] ?? 0
    const db = pb[i] ?? 0
    if (da !== db) return da > db ? 1 : -1
  }
  return 0
}

function splitTopLevelSemicolons(text: string): string[] {
  const parts: string[] = []
  let cur = ""
  let paren = 0
  let bracket = 0
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (ch === "(") paren++
    else if (ch === ")" && paren > 0) paren--
    else if (ch === "[") bracket++
    else if (ch === "]" && bracket > 0) bracket--
    if (ch === ";" && paren === 0 && bracket === 0) {
      if (cur.trim()) parts.push(cur.trim())
      cur = ""
      continue
    }
    cur += ch
  }
  if (cur.trim()) parts.push(cur.trim())
  return parts
}

function capitalizeClause(s: string): string {
  const firstWord = s.split(/\s+/)[0] || ""
  if (/^\p{Ll}+$/u.test(firstWord)) {
    return s.charAt(0).toUpperCase() + s.slice(1)
  }
  return s
}

function splitTrailingDetail(raw: string): HighlightItem {
  const clean = raw.replace(/[.;]+$/, "").trim()
  if (!clean.endsWith(")")) return { main: clean, detail: "" }
  let depth = 0
  let openIdx = -1
  for (let i = clean.length - 1; i >= 0; i--) {
    if (clean[i] === ")") depth++
    else if (clean[i] === "(") {
      depth--
      if (depth === 0) {
        openIdx = i
        break
      }
    }
  }
  if (openIdx <= 0) return { main: clean, detail: "" }
  const main = clean.slice(0, openIdx).trim()
  const detail = clean.slice(openIdx + 1, -1).trim()
  // Only break long parenthetical notes onto a muted sub-line; keep short tags like (1 to 1000) inline.
  if (detail.length < 40 || main.length < 18) return { main: clean, detail: "" }
  return { main, detail: capitalizeClause(detail) }
}

export function parseHighlightEntry(raw: string): ParsedHighlight {
  const text = raw.trim()
  const match = text.match(/^v?(\d+(?:\.\d+)+)\s*[:\uff1a]\s*(.+)$/s)
  const version = match ? match[1] : null
  const body = match ? match[2].trim() : text
  const clauses = splitTopLevelSemicolons(body)
  const items = (clauses.length > 0 ? clauses : [body])
    .map((c) => splitTrailingDetail(capitalizeClause(c)))
    .filter((it) => it.main.length > 0)
  return { version, items }
}

export function getRepoStateInfo(
  s: RepoStatus | null,
  tr: (key: TextKey) => string,
  desktop?: DesktopUpdateInfo | null
): { label: string; sameRelease: boolean; notify: boolean; tone: "warning" | "success" | "secondary" } {
  if (desktop) {
    if (desktop.available && desktop.version) {
      return { label: tr("upd_available"), sameRelease: false, notify: true, tone: "warning" }
    }
    return { label: tr("upd_latest"), sameRelease: false, notify: false, tone: "success" }
  }
  if (!s) return { label: tr("upd_unconfirmed"), sameRelease: false, notify: false, tone: "secondary" }
  const sameRelease = Boolean(
    s.managed_deployment &&
      s.has_update &&
      !s.check_error &&
      s.local_sha &&
      s.remote_sha &&
      s.local_version &&
      s.local_version === s.remote_version
  )
  const label = sameRelease
    ? tr("upd_same_ver")
    : s.has_update
      ? tr("upd_available")
      : s.up_to_date === true
        ? tr("upd_latest")
        : tr("upd_unconfirmed")
  const notify = Boolean(s.has_update && !sameRelease && s.remote_sha)
  const tone = notify ? "warning" : s.up_to_date === true ? "success" : "secondary"
  return { label, sameRelease, notify, tone }
}

function ReleaseCard({
  entry,
  tag,
  accent,
  expanded,
  onToggle,
  tr,
}: {
  entry: ParsedHighlight
  tag: "new" | "installed" | null
  accent: boolean
  expanded: boolean
  onToggle: () => void
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
}) {
  const countLabel =
    entry.items.length === 1
      ? tr("upd_change_one")
      : tr("upd_changes_count", { n: entry.items.length })
  const preview = entry.items[0]?.main || ""

  return (
    <div
      data-testid={entry.version ? `release-card-${entry.version}` : "release-card-item"}
      className={cn(
        "min-w-0 rounded-lg border transition-colors",
        accent ? "border-amber-500/35 bg-amber-500/[0.04]" : "bg-muted/20"
      )}
    >
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className="flex w-full min-w-0 items-center gap-2 px-3.5 py-2.5 text-left hover:bg-muted/35 transition-colors rounded-lg cursor-pointer"
      >
        {expanded ? (
          <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
        ) : (
          <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />
        )}
        {entry.version && (
          <span className="font-mono text-xs font-semibold text-foreground shrink-0">
            {`v${entry.version}`}
          </span>
        )}
        {tag === "new" && (
          <Badge variant="warning" className="text-[11px] px-1.5 py-0">
            {tr("upd_tag_new")}
          </Badge>
        )}
        {tag === "installed" && (
          <Badge variant="success" className="text-[11px] px-1.5 py-0">
            {tr("upd_tag_installed")}
          </Badge>
        )}
        {!expanded && preview && (
          <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
            {preview}
          </span>
        )}
        <span className={cn("text-xs text-muted-foreground shrink-0", expanded && "ml-auto")}>
          {countLabel}
        </span>
      </button>

      {expanded && (
        <ul className="border-t border-border/60 px-3.5 py-3 space-y-2.5">
          {entry.items.map((item, idx) => (
            <li key={idx} className="flex min-w-0 items-start gap-2.5">
              <span
                aria-hidden="true"
                className={cn(
                  "mt-2 size-1.5 shrink-0 rounded-full",
                  accent ? "bg-amber-500/80" : "bg-muted-foreground/60"
                )}
              />
              <div className="min-w-0 flex-1 break-words">
                <p className="text-[13px] leading-relaxed text-foreground/95">{item.main}</p>
                {item.detail && (
                  <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
                    {item.detail}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export function UpdateDialog({
  open,
  status,
  isDesktop,
  desktopUpdate,
  desktopProgress,
  desktopError,
  checking,
  upgrading,
  lang,
  tr,
  onOpenChange,
  onCheckNow,
  onUpgradeNow,
}: UpdateDialogProps) {
  const [showEarlier, setShowEarlier] = useState(false)
  const [showCommits, setShowCommits] = useState(false)
  const [toggled, setToggled] = useState<Record<string, boolean>>({})

  useEffect(() => {
    if (!open) {
      setShowEarlier(false)
      setShowCommits(false)
      setToggled({})
    }
  }, [open])

  const info = getRepoStateInfo(status, tr, isDesktop ? desktopUpdate : null)
  const rawHighlights =
    lang === "vi" && status?.highlights_vi?.length
      ? status.highlights_vi
      : status?.highlights_en?.length
        ? status.highlights_en
        : status?.highlights || []

  const repoUrl = status?.repo_url || "https://github.com/HadesDev99/muse2api"
  const repoRef = status?.repo_ref || "main"
  const localVer = (isDesktop && desktopUpdate?.current_version) || status?.local_version || "?"
  const remoteVer = isDesktop
    ? desktopUpdate?.version || desktopUpdate?.current_version || status?.remote_version
    : status?.remote_version
  const hasLocalSemver = /\d/.test(localVer)

  const parsedEntries = rawHighlights.map((h) =>
    parseHighlightEntry(translateServerMessage(h, lang))
  )

  const newerCount = hasLocalSemver
    ? parsedEntries.filter((e) => e.version && compareSemver(e.version, localVer) > 0).length
    : 0
  const primaryCount = newerCount > 0 ? Math.min(newerCount, 3) : Math.min(parsedEntries.length, 1)
  const primaryEntries = parsedEntries.slice(0, primaryCount)
  const earlierEntries = parsedEntries.slice(primaryCount)

  const getTag = (entry: ParsedHighlight): "new" | "installed" | null => {
    if (!entry.version || !hasLocalSemver) return null
    const cmp = compareSemver(entry.version, localVer)
    if (cmp > 0) return "new"
    if (cmp === 0) return "installed"
    return null
  }

  const isCardExpanded = (key: string, defaultOpen: boolean) =>
    key in toggled ? toggled[key] : defaultOpen

  const toggleCard = (key: string, defaultOpen: boolean) =>
    setToggled((prev) => ({ ...prev, [key]: !(key in prev ? prev[key] : defaultOpen) }))

  const canUpgrade = isDesktop
    ? Boolean(desktopUpdate?.available)
    : !status?.managed_deployment

  const pct =
    desktopProgress?.phase === "downloading" && desktopProgress.total && desktopProgress.total > 0
      ? Math.min(100, Math.round((desktopProgress.downloaded / desktopProgress.total) * 100))
      : null

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && upgrading) return; onOpenChange(next) }}>
      <DialogContent
        className="flex flex-col sm:max-w-2xl max-h-[88dvh] overflow-hidden gap-0 p-0"
        data-testid="update-dialog"
      >
        <DialogHeader className="shrink-0 border-b px-6 py-5 pr-14">
          <DialogTitle className="flex flex-wrap items-center gap-2.5">
            <span>{tr("upd_dialog_title")}</span>
            <Badge variant={info.tone} className="font-normal" data-testid="repo-badge">
              {info.label}
            </Badge>
          </DialogTitle>
        </DialogHeader>

        <div className="flex-1 min-h-0 min-w-0 overflow-y-auto overflow-x-hidden px-6 py-4 space-y-4 text-[13px]">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 rounded-lg border bg-muted/30 p-3.5">
            <div className="min-w-0">
              <div className="text-xs text-muted-foreground">{tr("upd_installed")}</div>
              <div
                className="mt-1 font-mono text-sm font-medium break-words"
                title={!isDesktop && status?.local_sha ? `SHA: ${status.local_sha}` : undefined}
              >
                {`v${localVer}`}
              </div>
            </div>
            <div className="min-w-0">
              <div className="text-xs text-muted-foreground">{tr("upd_remote")}</div>
              <div
                className={cn(
                  "mt-1 font-mono text-sm font-medium break-words",
                  info.notify && "text-amber-600 dark:text-amber-400"
                )}
                title={!isDesktop && status?.remote_sha ? `SHA: ${status.remote_sha}` : undefined}
              >
                {remoteVer ? `v${remoteVer}` : tr("expiry_unknown")}
              </div>
            </div>
            <div className="sm:col-span-2 pt-2 border-t text-xs break-words">
              <span className="text-muted-foreground">{tr("upd_source")}: </span>
              <a
                href={repoUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="font-mono text-blue-500 hover:underline"
              >
                {repoUrl.replace("https://github.com/", "")}
              </a>
              <span className="text-muted-foreground"> / </span>
              <code className="font-mono">{isDesktop ? "releases" : repoRef}</code>
            </div>
          </div>

          {desktopError && (
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-amber-600 dark:text-amber-400 break-words">
              {desktopError}
            </div>
          )}

          {!isDesktop && status?.check_error && (
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-amber-600 dark:text-amber-400 break-words">
              {translateServerMessage(status.check_error, lang)}
            </div>
          )}

          {!isDesktop && status?.managed_deployment && (
            <div className="rounded-lg border bg-muted/40 px-3.5 py-2.5 text-muted-foreground leading-relaxed">
              {tr("upd_managed_note")}
            </div>
          )}

          {upgrading && (
            <div className="space-y-2 rounded-lg border bg-muted/30 p-3.5" data-testid="update-progress">
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="inline-flex items-center gap-2">
                  <Loader2 className="size-3.5 animate-spin shrink-0" />
                  <span>
                    {isDesktop
                      ? desktopProgress?.phase === "installing"
                        ? tr("upd_installing")
                        : tr("upd_downloading")
                      : tr("upd_upgrading")}
                  </span>
                </span>
                {isDesktop && desktopProgress?.phase === "downloading" && (
                  <span className="font-mono text-muted-foreground tabular-nums shrink-0">
                    {fmtBytes(desktopProgress.downloaded)}
                    {desktopProgress.total ? ` / ${fmtBytes(desktopProgress.total)}` : ""}
                    {pct !== null ? ` (${pct}%)` : ""}
                  </span>
                )}
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                <div
                  className={cn(
                    "h-full bg-primary transition-all",
                    (!isDesktop || desktopProgress?.phase === "installing" || pct === null) && "animate-pulse"
                  )}
                  style={{
                    width: `${!isDesktop || desktopProgress?.phase === "installing" ? 100 : pct ?? 25}%`,
                  }}
                />
              </div>
            </div>
          )}

          {isDesktop && desktopUpdate?.body ? (
            <div className="space-y-2 min-w-0">
              <div className="font-medium text-foreground">{tr("upd_highlights")}</div>
              <div className="rounded-lg border bg-muted/20 p-3.5 text-[13px] text-foreground/90 leading-relaxed whitespace-pre-line break-words">
                {desktopUpdate.body}
              </div>
            </div>
          ) : (
            parsedEntries.length > 0 && (
              <div className="space-y-2.5 min-w-0" data-testid="update-highlights">
                <div className="font-medium text-foreground">{tr("upd_highlights")}</div>

                <div className="space-y-2 min-w-0">
                  {primaryEntries.map((entry, idx) => {
                    const key = `p-${entry.version || idx}`
                    const defaultOpen = idx === 0 || primaryEntries.length <= 2
                    const tag = getTag(entry)
                    return (
                      <ReleaseCard
                        key={key}
                        entry={entry}
                        tag={tag}
                        accent={tag === "new"}
                        expanded={isCardExpanded(key, defaultOpen)}
                        onToggle={() => toggleCard(key, defaultOpen)}
                        tr={tr}
                      />
                    )
                  })}
                </div>

                {earlierEntries.length > 0 && (
                  <div className="space-y-2 pt-1 min-w-0">
                    <button
                      type="button"
                      onClick={() => setShowEarlier((v) => !v)}
                      aria-expanded={showEarlier}
                      data-testid="toggle-earlier-versions"
                      className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                    >
                      {showEarlier ? (
                        <ChevronDown className="size-3.5" />
                      ) : (
                        <ChevronRight className="size-3.5" />
                      )}
                      <span>{tr("upd_earlier_versions", { n: earlierEntries.length })}</span>
                    </button>

                    {showEarlier && (
                      <div className="space-y-2 min-w-0" data-testid="earlier-versions-list">
                        {earlierEntries.map((entry, idx) => {
                          const key = `e-${entry.version || idx}`
                          const tag = getTag(entry)
                          return (
                            <ReleaseCard
                              key={key}
                              entry={entry}
                              tag={tag}
                              accent={false}
                              expanded={isCardExpanded(key, false)}
                              onToggle={() => toggleCard(key, false)}
                              tr={tr}
                            />
                          )
                        })}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )
          )}

          {!isDesktop && status?.recent_commits && status.recent_commits.length > 0 && (
            <div className="space-y-2 min-w-0 pt-1">
              <button
                type="button"
                onClick={() => setShowCommits((v) => !v)}
                aria-expanded={showCommits}
                className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              >
                {showCommits ? (
                  <ChevronDown className="size-3.5" />
                ) : (
                  <ChevronRight className="size-3.5" />
                )}
                <span>{`${tr("upd_commits")} (${Math.min(5, status.recent_commits.length)})`}</span>
              </button>
              {showCommits && (
                <div className="min-w-0 overflow-hidden rounded-lg border divide-y">
                  {status.recent_commits.slice(0, 5).map((c) => (
                    <div key={c.sha} className="flex min-w-0 items-center gap-2.5 px-3.5 py-2">
                      <a
                        href={c.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="font-mono text-xs text-blue-500 hover:underline shrink-0"
                      >
                        {c.sha}
                      </a>
                      <span className="min-w-0 truncate flex-1 text-foreground/90" title={c.message}>
                        {c.message}
                      </span>
                      <span className="font-mono text-xs text-muted-foreground shrink-0">
                        {(c.date || "").slice(0, 10)}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        <DialogFooter className="shrink-0 border-t bg-background px-6 py-3.5 gap-2 sm:justify-between">
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={checking || upgrading}
              onClick={() => void onCheckNow()}
            >
              <RefreshCw className={`size-3.5 ${checking ? "animate-spin" : ""}`} />
              {tr("upd_btn_check")}
            </Button>
            <Button type="button" variant="ghost" size="sm" asChild>
              <a
                href={isDesktop ? `${repoUrl}/releases` : `${repoUrl}/commits/${encodeURIComponent(repoRef)}`}
                target="_blank"
                rel="noopener noreferrer"
              >
                <ExternalLink className="size-3.5" />
                {tr("upd_btn_github")}
              </a>
            </Button>
          </div>
          <Button
            type="button"
            size="sm"
            disabled={upgrading || !canUpgrade}
            onClick={onUpgradeNow}
            data-testid="upgrade-now-btn"
          >
            {upgrading && <Loader2 className="size-3.5 animate-spin" />}
            {upgrading ? tr("upd_upgrading") : tr("upd_btn_upgrade")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

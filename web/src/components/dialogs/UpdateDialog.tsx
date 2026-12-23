import { ExternalLink, Loader2, RefreshCw } from "lucide-react"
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
import { fmtBytes } from "@/lib/utils"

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
  const info = getRepoStateInfo(status, tr, isDesktop ? desktopUpdate : null)
  const highlights =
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

  const canUpgrade = isDesktop
    ? Boolean(desktopUpdate?.available)
    : !status?.managed_deployment

  const pct =
    desktopProgress?.phase === "downloading" && desktopProgress.total && desktopProgress.total > 0
      ? Math.min(100, Math.round((desktopProgress.downloaded / desktopProgress.total) * 100))
      : null

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && upgrading) return; onOpenChange(next) }}>
      <DialogContent className="sm:max-w-2xl" data-testid="update-dialog">
        <DialogHeader>
          <DialogTitle>
            <span>{tr("upd_dialog_title")}</span>
            <Badge variant={info.tone} className="ml-auto font-normal" data-testid="repo-badge">
              {info.label}
              {localVer !== "?" ? ` (v${localVer})` : ""}
            </Badge>
          </DialogTitle>
        </DialogHeader>

        <div className="grid gap-3.5 text-[13px]">
          <div className="grid grid-cols-2 gap-3 rounded-lg border bg-muted/30 p-3.5">
            <div>
              <div className="text-xs text-muted-foreground">{tr("upd_installed")}</div>
              <div className="mt-1 font-mono text-sm font-medium">
                {`v${localVer}`}
                {!isDesktop && status?.local_sha ? ` (${status.local_sha})` : ""}
              </div>
            </div>
            <div>
              <div className="text-xs text-muted-foreground">{tr("upd_remote")}</div>
              <div className="mt-1 font-mono text-sm font-medium">
                {remoteVer ? `v${remoteVer}` : tr("expiry_unknown")}
                {!isDesktop && status?.remote_sha ? ` (${status.remote_sha})` : ""}
              </div>
            </div>
            <div className="col-span-2 pt-2 border-t text-xs">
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
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-amber-600 dark:text-amber-400">
              {desktopError}
            </div>
          )}

          {!isDesktop && status?.check_error && (
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-amber-600 dark:text-amber-400">
              {translateServerMessage(status.check_error, lang)}
            </div>
          )}

          {!isDesktop && status?.managed_deployment && (
            <div className="rounded-lg border bg-muted/40 px-3.5 py-2.5 text-muted-foreground leading-relaxed">
              {tr("upd_managed_note")}
            </div>
          )}

          {upgrading && isDesktop && (
            <div className="space-y-2 rounded-lg border bg-muted/30 p-3.5">
              <div className="flex items-center justify-between text-xs">
                <span>
                  {desktopProgress?.phase === "installing"
                    ? tr("upd_installing")
                    : tr("upd_downloading")}
                </span>
                {desktopProgress?.phase === "downloading" && (
                  <span className="font-mono text-muted-foreground tabular-nums">
                    {fmtBytes(desktopProgress.downloaded)}
                    {desktopProgress.total ? ` / ${fmtBytes(desktopProgress.total)}` : ""}
                    {pct !== null ? ` (${pct}%)` : ""}
                  </span>
                )}
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                <div
                  className="h-full bg-primary transition-all"
                  style={{ width: `${desktopProgress?.phase === "installing" ? 100 : pct ?? 20}%` }}
                />
              </div>
            </div>
          )}

          {isDesktop && desktopUpdate?.body ? (
            <div className="grid gap-1.5">
              <div className="font-medium">{tr("upd_highlights")}</div>
              <div className="max-h-60 overflow-y-auto rounded-lg border bg-muted/20 p-3.5 text-muted-foreground leading-relaxed whitespace-pre-line">
                {desktopUpdate.body}
              </div>
            </div>
          ) : (
            highlights.length > 0 && (
              <div className="grid gap-1.5">
                <div className="font-medium">{tr("upd_highlights")}</div>
                <ul className="list-disc pl-5 space-y-1.5 text-muted-foreground leading-relaxed">
                  {highlights.map((h, i) => (
                    <li key={i}>{translateServerMessage(h, lang)}</li>
                  ))}
                </ul>
              </div>
            )
          )}

          {!isDesktop && status?.recent_commits && status.recent_commits.length > 0 && (
            <div className="grid gap-1.5">
              <div className="font-medium">{tr("upd_commits")}</div>
              <div className="rounded-lg border divide-y">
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
                    <span className="truncate flex-1" title={c.message}>
                      {c.message}
                    </span>
                    <span className="font-mono text-xs text-muted-foreground shrink-0">
                      {(c.date || "").slice(0, 10)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        <DialogFooter className="gap-2 sm:justify-between">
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

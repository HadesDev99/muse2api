import { useCallback, useEffect, useRef, useState } from "react"
import {
  Archive,
  ChevronDown,
  ChevronRight,
  Download,
  Eye,
  EyeOff,
  FileArchive,
  History,
  Loader2,
  Lock,
  RotateCcw,
  Upload,
  X,
} from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState } from "@/components/ConfirmDialog"
import { InfoHint } from "@/components/InfoHint"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import type { ApiFn } from "@/lib/api"
import { saveDesktopDownload } from "@/lib/desktop"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import type {
  BackupInfo,
  BackupInspectResponse,
  BackupRestoreResponse,
  Lang,
} from "@/lib/types"
import { cn, fmtBytes, fmtShortDateTime, fmtTime } from "@/lib/utils"

interface BackupRestoreCardProps {
  realApiKey: string
  open: boolean
  onOpenChange: (open: boolean) => void
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onConfirm: (cfg: ConfirmState) => void
  onRestored: () => Promise<void> | void
}

async function parseErrorResponse(resp: Response, lang: Lang): Promise<string> {
  const txt = await resp.text()
  try {
    const obj = JSON.parse(txt) as { detail?: unknown; message?: unknown }
    if (typeof obj.detail === "string" && obj.detail) {
      return translateServerMessage(obj.detail, lang)
    }
    if (typeof obj.message === "string" && obj.message) {
      return translateServerMessage(obj.message, lang)
    }
  } catch {
    // Non-JSON response
  }
  return `HTTP ${resp.status}`
}

function filenameFromDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback
  const match = header.match(/filename="?([^";]+)"?/i)
  return match?.[1] || fallback
}

async function triggerBlobDownload(blob: Blob, filename: string): Promise<string | null> {
  const desktopSaved = await saveDesktopDownload(filename, blob)
  if (desktopSaved) return desktopSaved
  const link = document.createElement("a")
  link.href = URL.createObjectURL(blob)
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(link.href), 30000)
  return null
}

export function BackupRestoreCard({
  realApiKey,
  open,
  onOpenChange,
  lang,
  api,
  tr,
  onConfirm,
  onRestored,
}: BackupRestoreCardProps) {
  const [info, setInfo] = useState<BackupInfo | null>(null)
  const [exportPassword, setExportPassword] = useState("")
  const [showExportPw, setShowExportPw] = useState(false)
  const [exporting, setExporting] = useState(false)

  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [restorePassword, setRestorePassword] = useState("")
  const [showRestorePw, setShowRestorePw] = useState(false)
  const [inspecting, setInspecting] = useState(false)
  const [inspectResult, setInspectResult] = useState<BackupInspectResponse | null>(null)
  const [inspectError, setInspectError] = useState("")
  const [restoring, setRestoring] = useState(false)
  const [downloadingSafety, setDownloadingSafety] = useState("")
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const authHeaders = useCallback((): Record<string, string> => {
    return realApiKey ? { Authorization: `Bearer ${realApiKey}` } : {}
  }, [realApiKey])

  const loadInfo = useCallback(async () => {
    try {
      const data = await api<BackupInfo>("/admin/backup/info")
      if (
        data &&
        typeof data === "object" &&
        data.counts &&
        typeof data.counts.accounts === "number" &&
        Array.isArray(data.safety_backups)
      ) {
        setInfo(data)
      }
    } catch {
      // Ignore silent metadata fetch failures (e.g. older backend or fixture server)
    }
  }, [api])

  useEffect(() => {
    void loadInfo()
  }, [loadInfo])

  const handleExport = async (e: React.FormEvent) => {
    e.preventDefault()
    if (exportPassword && exportPassword.length < 4) {
      toast.error(tr("auth_pw_too_short"))
      return
    }
    setExporting(true)
    try {
      const resp = await fetch("/admin/backup/export", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(),
        },
        body: JSON.stringify({ password: exportPassword }),
      })
      if (!resp.ok) {
        throw new Error(await parseErrorResponse(resp, lang))
      }
      const blob = await resp.blob()
      const fallbackName = exportPassword ? "muse2api-backup.m2abak" : "muse2api-backup.zip"
      const filename = filenameFromDisposition(resp.headers.get("content-disposition"), fallbackName)
      const savedPath = await triggerBlobDownload(blob, filename)
      toast.success(
        savedPath ? tr("backup_export_ok_path", { path: savedPath }) : tr("backup_export_ok")
      )
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setExporting(false)
    }
  }

  const runInspect = useCallback(
    async (file: File, password: string) => {
      setInspecting(true)
      setInspectError("")
      try {
        const form = new FormData()
        form.append("file", file)
        if (password) form.append("password", password)
        const resp = await fetch("/admin/backup/inspect", {
          method: "POST",
          credentials: "same-origin",
          headers: authHeaders(),
          body: form,
        })
        if (!resp.ok) {
          throw new Error(await parseErrorResponse(resp, lang))
        }
        const data = (await resp.json()) as BackupInspectResponse
        setInspectResult(data)
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Error"
        setInspectError(msg)
        setInspectResult((prev) => (prev?.encrypted ? { ok: true, encrypted: true, needs_password: true } : null))
      } finally {
        setInspecting(false)
      }
    },
    [authHeaders, lang]
  )

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0] || null
    e.target.value = ""
    setSelectedFile(file)
    setRestorePassword("")
    setInspectResult(null)
    setInspectError("")
    if (file) {
      void runInspect(file, "")
    }
  }

  const clearSelectedFile = () => {
    setSelectedFile(null)
    setRestorePassword("")
    setInspectResult(null)
    setInspectError("")
    if (fileInputRef.current) fileInputRef.current.value = ""
  }

  const executeRestore = async () => {
    if (!selectedFile) return
    setRestoring(true)
    try {
      const form = new FormData()
      form.append("file", selectedFile)
      if (restorePassword) form.append("password", restorePassword)
      const resp = await fetch("/admin/backup/restore", {
        method: "POST",
        credentials: "same-origin",
        headers: authHeaders(),
        body: form,
      })
      if (!resp.ok) {
        throw new Error(await parseErrorResponse(resp, lang))
      }
      const res = (await resp.json()) as BackupRestoreResponse
      toast.success(tr("backup_restore_ok", { name: res.safety_backup }))
      for (const warn of res.warnings || []) {
        toast.warning(translateServerMessage(warn, lang))
      }
      clearSelectedFile()
      await loadInfo()
      await onRestored()
    } finally {
      setRestoring(false)
    }
  }

  const handleRestoreClick = () => {
    if (!selectedFile || !inspectResult || inspectResult.needs_password) return
    onConfirm({
      title: tr("backup_confirm_title"),
      message: tr("backup_confirm_msg"),
      confirmLabel: tr("backup_restore_btn"),
      cancelLabel: tr("btn_cancel"),
      destructive: true,
      onConfirm: async () => {
        await executeRestore()
      },
    })
  }

  const handleDownloadSafety = async (name: string) => {
    setDownloadingSafety(name)
    try {
      const resp = await fetch(`/admin/backup/safety/${encodeURIComponent(name)}`, {
        credentials: "same-origin",
        headers: authHeaders(),
      })
      if (!resp.ok) {
        throw new Error(await parseErrorResponse(resp, lang))
      }
      const blob = await resp.blob()
      const savedPath = await triggerBlobDownload(blob, name)
      if (savedPath) {
        toast.success(tr("backup_export_ok_path", { path: savedPath }))
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setDownloadingSafety("")
    }
  }

  const counts = info?.counts
  const readyToRestore = Boolean(
    selectedFile && inspectResult && !inspectResult.needs_password && inspectResult.counts && !inspecting
  )

  return (
    <Card
      className={cn(!open && "gap-0 py-3.5", "lg:col-span-2")}
      data-testid="settings-card-backup"
    >
      <CardHeader
        role="button"
        tabIndex={0}
        aria-expanded={open}
        data-testid="collapse-toggle-backup"
        onClick={(e) => {
          if ((e.target as HTMLElement).closest("button, a, input")) return
          onOpenChange(!open)
        }}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault()
            onOpenChange(!open)
          }
        }}
        className="group flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between cursor-pointer select-none"
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <div className="inline-flex items-center gap-2 text-left">
            {open ? (
              <ChevronDown className="size-4 text-muted-foreground transition-colors group-hover:text-foreground shrink-0" />
            ) : (
              <ChevronRight className="size-4 text-muted-foreground transition-colors group-hover:text-foreground shrink-0" />
            )}
            <CardTitle className="flex items-center gap-2">
              <Archive className="size-4 text-muted-foreground" />
              <span>{tr("backup_title")}</span>
            </CardTitle>
          </div>
          <InfoHint text={tr("backup_hint")} />
        </div>

        {counts && (
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="secondary" className="font-normal">
              {tr("backup_badge_accounts", { n: counts.accounts })}
            </Badge>
            <Badge variant="secondary" className="font-normal">
              {tr("backup_badge_proxies", { n: counts.proxies })}
            </Badge>
            {counts.vpn_accounts > 0 && (
              <Badge variant="outline" className="font-normal">
                {tr("backup_badge_vpn", { n: counts.vpn_accounts })}
              </Badge>
            )}
          </div>
        )}
      </CardHeader>

      {open && (
        <CardContent className="flex flex-col gap-4">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <form
              onSubmit={(e) => void handleExport(e)}
              className="flex flex-col justify-between gap-3 rounded-lg border bg-muted/20 p-4"
            >
              <div className="flex flex-col gap-3">
                <div className="flex items-center gap-2 text-sm font-medium">
                  <Download className="size-4 text-muted-foreground" />
                  <span>{tr("backup_export_title")}</span>
                </div>
                <p className="text-xs text-muted-foreground leading-relaxed">
                  {tr("backup_export_desc")}
                </p>
                <div className="grid gap-1.5">
                  <Label htmlFor="backup-export-password">{tr("backup_password_label")}</Label>
                  <div className="flex items-center gap-1.5">
                    <Input
                      id="backup-export-password"
                      data-testid="backup-export-password"
                      type={showExportPw ? "text" : "password"}
                      value={exportPassword}
                      onChange={(e) => setExportPassword(e.target.value)}
                      placeholder={tr("backup_password_placeholder")}
                      autoComplete="new-password"
                      className="text-xs"
                    />
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => setShowExportPw((v) => !v)}
                      title={showExportPw ? tr("btn_hide") : tr("btn_show")}
                    >
                      {showExportPw ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                    </Button>
                  </div>
                  <p className="text-[11px] text-muted-foreground">
                    {tr("backup_password_hint")}
                  </p>
                </div>
              </div>

              <div className="flex justify-end pt-1">
                <Button
                  type="submit"
                  size="sm"
                  disabled={exporting}
                  data-testid="btn-backup-export"
                >
                  {exporting ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <Download className="size-3.5" />
                  )}
                  {exporting ? tr("backup_exporting") : tr("backup_export_btn")}
                </Button>
              </div>
            </form>

            <div className="flex flex-col justify-between gap-3 rounded-lg border bg-muted/20 p-4">
              <div className="flex flex-col gap-3">
                <div className="flex items-center gap-2 text-sm font-medium">
                  <Upload className="size-4 text-muted-foreground" />
                  <span>{tr("backup_restore_title")}</span>
                </div>
                <p className="text-xs text-muted-foreground leading-relaxed">
                  {tr("backup_restore_desc")}
                </p>

                <div className="flex flex-wrap items-center gap-2">
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".zip,.m2abak,application/zip,application/octet-stream"
                    onChange={handleFileChange}
                    className="hidden"
                    data-testid="backup-file-input"
                  />
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={inspecting || restoring}
                    onClick={() => fileInputRef.current?.click()}
                    data-testid="btn-backup-choose"
                  >
                    <FileArchive className="size-3.5" />
                    {tr("backup_choose_file")}
                  </Button>
                  {selectedFile && (
                    <div className="inline-flex items-center gap-1.5 rounded-md border bg-background px-2.5 py-1 text-xs min-w-0 max-w-full">
                      <span className="font-mono truncate">{selectedFile.name}</span>
                      <span className="text-muted-foreground shrink-0">
                        ({fmtBytes(selectedFile.size)})
                      </span>
                      <button
                        type="button"
                        onClick={clearSelectedFile}
                        className="text-muted-foreground hover:text-foreground shrink-0"
                        aria-label={tr("btn_cancel")}
                      >
                        <X className="size-3.5" />
                      </button>
                    </div>
                  )}
                </div>

                {inspecting && (
                  <div className="flex items-center gap-2 text-xs text-muted-foreground">
                    <Loader2 className="size-3.5 animate-spin" />
                    <span>{tr("backup_inspecting")}</span>
                  </div>
                )}

                {inspectResult?.needs_password && selectedFile && (
                  <div className="flex flex-col gap-2 rounded-md border bg-background p-3">
                    <div className="flex items-center gap-1.5 text-xs font-medium">
                      <Lock className="size-3.5 text-muted-foreground" />
                      <span>{tr("backup_encrypted_notice")}</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <Input
                        type={showRestorePw ? "text" : "password"}
                        value={restorePassword}
                        onChange={(e) => setRestorePassword(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && restorePassword) {
                            e.preventDefault()
                            void runInspect(selectedFile, restorePassword)
                          }
                        }}
                        placeholder={tr("backup_restore_password_placeholder")}
                        autoComplete="current-password"
                        className="text-xs"
                        data-testid="backup-restore-password"
                      />
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => setShowRestorePw((v) => !v)}
                        title={showRestorePw ? tr("btn_hide") : tr("btn_show")}
                      >
                        {showRestorePw ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                      </Button>
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        disabled={!restorePassword || inspecting}
                        onClick={() => void runInspect(selectedFile, restorePassword)}
                        data-testid="btn-backup-unlock"
                      >
                        {tr("backup_unlock_btn")}
                      </Button>
                    </div>
                  </div>
                )}

                {inspectError && (
                  <p className="text-xs text-destructive" data-testid="backup-inspect-error">
                    {inspectError}
                  </p>
                )}

                {readyToRestore && inspectResult?.counts && (
                  <div
                    className="flex flex-col gap-2 rounded-md border bg-background p-3"
                    data-testid="backup-preview"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs font-medium">{tr("backup_preview_title")}</span>
                        {inspectResult.compatibility && (
                          <Badge
                            variant={
                              inspectResult.compatibility.status === "warning"
                                ? "warning"
                                : inspectResult.compatibility.status === "migrated"
                                  ? "info"
                                  : "success"
                            }
                            data-testid="backup-compat-badge"
                          >
                            {inspectResult.compatibility.status === "migrated"
                              ? tr("backup_compat_migrated", {
                                  from: inspectResult.compatibility.migrated_from ?? 1,
                                  to: inspectResult.compatibility.current_schema_version,
                                })
                              : inspectResult.compatibility.status === "warning"
                                ? tr("backup_compat_warning")
                                : tr("backup_compat_ok")}
                          </Badge>
                        )}
                        {inspectResult.compatibility?.integrity_verified && (
                          <Badge variant="outline" className="font-normal">
                            {tr("backup_integrity_ok")}
                          </Badge>
                        )}
                      </div>
                      {inspectResult.manifest?.created_at && (
                        <span className="text-[11px] text-muted-foreground">
                          {tr("backup_preview_meta", {
                            time: fmtTime(inspectResult.manifest.created_at),
                            version: inspectResult.manifest.app_version || "?",
                          })}
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      <Badge variant="secondary" className="font-normal">
                        {tr("backup_preview_accounts", { n: inspectResult.counts.accounts })}
                      </Badge>
                      <Badge variant="secondary" className="font-normal">
                        {tr("backup_preview_proxies", {
                          n: inspectResult.counts.proxies,
                          wg: inspectResult.counts.wireguard_configs,
                        })}
                      </Badge>
                      <Badge variant="secondary" className="font-normal">
                        {tr("backup_preview_vpn", { n: inspectResult.counts.vpn_accounts })}
                      </Badge>
                      {inspectResult.counts.has_runtime_settings && (
                        <Badge variant="outline" className="font-normal">
                          {tr("backup_preview_runtime")}
                        </Badge>
                      )}
                      {inspectResult.counts.has_tunnel_config && (
                        <Badge variant="outline" className="font-normal">
                          {tr("backup_preview_tunnel")}
                        </Badge>
                      )}
                    </div>
                    {inspectResult.compatibility && inspectResult.compatibility.warnings.length > 0 && (
                      <div
                        className="flex flex-col gap-1 rounded border border-amber-500/40 bg-amber-500/10 p-2 text-[11px] text-amber-800 dark:text-amber-200"
                        data-testid="backup-compat-warnings"
                      >
                        {inspectResult.compatibility.warnings.map((w, idx) => (
                          <div key={idx}>{translateServerMessage(w, lang)}</div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="flex justify-end pt-1">
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  disabled={!readyToRestore || restoring}
                  onClick={handleRestoreClick}
                  data-testid="btn-backup-restore"
                >
                  {restoring ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RotateCcw className="size-3.5" />
                  )}
                  {restoring ? tr("backup_restoring") : tr("backup_restore_btn")}
                </Button>
              </div>
            </div>
          </div>

          {info && Array.isArray(info.safety_backups) && info.safety_backups.length > 0 && (
            <div className="flex flex-col gap-2 border-t pt-3">
              <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                <History className="size-3.5" />
                <span>{tr("backup_safety_title")}</span>
              </div>
              <div className="flex flex-col gap-1.5">
                {info.safety_backups.map((item) => (
                  <div
                    key={item.name}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/15 px-3 py-1.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center gap-2 min-w-0">
                      <span className="font-mono truncate">{item.name}</span>
                      <span className="text-muted-foreground">
                        {fmtShortDateTime(item.created_at)}
                      </span>
                      <span className="text-muted-foreground">{fmtBytes(item.size)}</span>
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={downloadingSafety === item.name}
                      onClick={() => void handleDownloadSafety(item.name)}
                    >
                      {downloadingSafety === item.name ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        <Download className="size-3.5" />
                      )}
                      {tr("backup_safety_download")}
                    </Button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </CardContent>
      )}
    </Card>
  )
}

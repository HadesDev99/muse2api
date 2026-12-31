import { useCallback, useEffect, useState, type ReactNode } from "react"
import {
  AlertTriangle,
  Bot,
  ChevronDown,
  ChevronRight,
  Copy,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  RefreshCw,
  RotateCcw,
  SlidersHorizontal,
} from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState } from "@/components/ConfirmDialog"
import { BackupRestoreCard } from "@/components/BackupRestoreCard"
import { InfoHint } from "@/components/InfoHint"
import { TunnelCard } from "@/components/TunnelCard"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import type { ApiFn } from "@/lib/api"
import type { TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type {
  Lang,
  RuntimeSettings,
  StatusConfig,
  TunnelStatus,
} from "@/lib/types"
import { cn, copyToClipboard, maskApiKey } from "@/lib/utils"

interface SettingsTabProps {
  baseUrl: string
  realApiKey: string
  passwordConfigured: boolean
  noAuth: boolean
  runtimeSettings: RuntimeSettings | null
  runtimeOverrides?: string[]
  statusConfig: StatusConfig | null
  maxConcurrency?: number
  tunnel: TunnelStatus | null
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onKeyRotated: (newKey: string) => void
  onPasswordChanged: () => void
  onNoAuthChanged: (enabled: boolean, passwordConfigured: boolean) => void
  onRuntimeSaved: (next: RuntimeSettings, nextBaseUrl?: string, nextOverrides?: string[]) => void
  onTunnelChange: (next: TunnelStatus) => void
  onConfirm: (cfg: ConfirmState) => void
  onRestored: () => Promise<void> | void
  onCopyDiagnostics?: () => Promise<void> | void
}

type SectionId = "tunnel" | "chat" | "conn" | "auth" | "backup" | "runtime"
type MediaStorageMode = "off" | "days" | "forever"

interface CollapsibleCardProps {
  id: SectionId
  open: boolean
  onToggle: () => void
  icon: ReactNode
  title: string
  hint?: string
  badges?: ReactNode
  className?: string
  children: ReactNode
}

function CollapsibleCard({
  id,
  open,
  onToggle,
  icon,
  title,
  hint,
  badges,
  className,
  children,
}: CollapsibleCardProps) {
  return (
    <Card
      className={cn(!open && "gap-0 py-3.5", className)}
      data-testid={`settings-card-${id}`}
    >
      <CardHeader
        role="button"
        tabIndex={0}
        aria-expanded={open}
        data-testid={`collapse-toggle-${id}`}
        onClick={(e) => {
          if ((e.target as HTMLElement).closest("button, a, input")) return
          onToggle()
        }}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault()
            onToggle()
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
              {icon}
              <span>{title}</span>
            </CardTitle>
          </div>
          {hint && <InfoHint text={hint} />}
        </div>

        {badges && <div className="flex flex-wrap items-center gap-1.5">{badges}</div>}
      </CardHeader>

      {open && <CardContent>{children}</CardContent>}
    </Card>
  )
}

function isCollapseRecord(val: unknown): val is Record<string, boolean> {
  if (!val || typeof val !== "object" || Array.isArray(val)) return false
  return Object.values(val as Record<string, unknown>).every((v) => typeof v === "boolean")
}

export function SettingsTab({
  baseUrl,
  realApiKey,
  passwordConfigured,
  noAuth,
  runtimeSettings,
  runtimeOverrides = [],
  statusConfig,
  maxConcurrency,
  tunnel,
  lang,
  api,
  tr,
  onKeyRotated,
  onPasswordChanged,
  onNoAuthChanged,
  onRuntimeSaved,
  onTunnelChange,
  onConfirm,
  onRestored,
  onCopyDiagnostics,
}: SettingsTabProps) {
  const [collapseMap, setCollapseMap] = usePersistedState<Record<string, boolean>>(
    "muse2api_settings_collapse",
    {},
    isCollapseRecord
  )
  const [showKey, setShowKey] = useState(false)
  const [savingSwitches, setSavingSwitches] = useState<Record<string, boolean>>({})
  const [savingRuntimeForm, setSavingRuntimeForm] = useState(false)
  const [resettingRuntime, setResettingRuntime] = useState(false)
  const [savingPublicBase, setSavingPublicBase] = useState(false)

  const eff: RuntimeSettings & { max_concurrency: number; save_media: boolean } = {
    tool_protocol: runtimeSettings?.tool_protocol ?? false,
    stream_reasoning: runtimeSettings?.stream_reasoning ?? true,
    thread_cache_enabled: runtimeSettings?.thread_cache_enabled ?? true,
    auto_delete_threads: runtimeSettings?.auto_delete_threads ?? true,
    mcp_enabled: runtimeSettings?.mcp_enabled ?? true,
    rtk_compress_enabled: runtimeSettings?.rtk_compress_enabled ?? true,
    estimate_usage: runtimeSettings?.estimate_usage ?? false,
    queue_timeout: runtimeSettings?.queue_timeout ?? 3600,
    max_concurrency: runtimeSettings?.max_concurrency ?? maxConcurrency ?? 8,
    image_timeout: runtimeSettings?.image_timeout ?? statusConfig?.image_timeout ?? 240,
    video_timeout: runtimeSettings?.video_timeout ?? statusConfig?.video_timeout ?? 600,
    chat_timeout: runtimeSettings?.chat_timeout ?? statusConfig?.chat_timeout ?? 300,
    video_hedge: runtimeSettings?.video_hedge ?? false,
    busy_retries: runtimeSettings?.busy_retries ?? 3,
    keepalive_disabled_accounts: runtimeSettings?.keepalive_disabled_accounts ?? false,
    keepalive_interval_min: runtimeSettings?.keepalive_interval_min ?? 15,
    auto_relogin_batch_size: runtimeSettings?.auto_relogin_batch_size ?? 5,
    auto_relogin_concurrency: runtimeSettings?.auto_relogin_concurrency ?? 3,
    auto_relogin_cooldown_hours: runtimeSettings?.auto_relogin_cooldown_hours ?? 6,
    save_media: runtimeSettings?.save_media ?? true,
    media_retention_days: runtimeSettings?.media_retention_days ?? 0,
    max_tasks: runtimeSettings?.max_tasks ?? 500,
    public_base: runtimeSettings?.public_base ?? "",
  }

  const effMediaMode: MediaStorageMode = !eff.save_media
    ? "off"
    : eff.media_retention_days > 0
      ? "days"
      : "forever"

  const [publicBaseInput, setPublicBaseInput] = useState(eff.public_base)
  const [queueTimeout, setQueueTimeout] = useState(String(eff.queue_timeout))
  const [maxConcurrencyInput, setMaxConcurrencyInput] = useState(String(eff.max_concurrency))
  const [imageTimeout, setImageTimeout] = useState(String(eff.image_timeout))
  const [videoTimeout, setVideoTimeout] = useState(String(eff.video_timeout))
  const [chatTimeout, setChatTimeout] = useState(String(eff.chat_timeout))
  const [mediaMode, setMediaMode] = useState<MediaStorageMode>(effMediaMode)
  const [mediaDaysInput, setMediaDaysInput] = useState(
    String(eff.media_retention_days > 0 ? eff.media_retention_days : 3)
  )
  const [maxTasksInput, setMaxTasksInput] = useState(String(eff.max_tasks))
  const [busyRetriesInput, setBusyRetriesInput] = useState(String(eff.busy_retries))
  const [keepaliveIntervalInput, setKeepaliveIntervalInput] = useState(
    String(eff.keepalive_interval_min ?? 15)
  )
  const [reloginBatchInput, setReloginBatchInput] = useState(
    String(eff.auto_relogin_batch_size ?? 5)
  )
  const [reloginConcurrencyInput, setReloginConcurrencyInput] = useState(
    String(eff.auto_relogin_concurrency ?? 3)
  )
  const [reloginCooldownInput, setReloginCooldownInput] = useState(
    String(eff.auto_relogin_cooldown_hours ?? 6)
  )

  const [currentPw, setCurrentPw] = useState("")
  const [newPw, setNewPw] = useState("")
  const [confirmPw, setConfirmPw] = useState("")
  const [savingPw, setSavingPw] = useState(false)
  const [savingNoAuth, setSavingNoAuth] = useState(false)

  useEffect(() => {
    setPublicBaseInput(eff.public_base)
  }, [eff.public_base])

  useEffect(() => {
    setQueueTimeout(String(eff.queue_timeout))
  }, [eff.queue_timeout])

  useEffect(() => {
    setMaxConcurrencyInput(String(eff.max_concurrency))
    setImageTimeout(String(eff.image_timeout))
    setVideoTimeout(String(eff.video_timeout))
    setChatTimeout(String(eff.chat_timeout))
    setMediaMode(effMediaMode)
    if (eff.media_retention_days > 0) {
      setMediaDaysInput(String(eff.media_retention_days))
    }
    setMaxTasksInput(String(eff.max_tasks))
    setBusyRetriesInput(String(eff.busy_retries))
    setKeepaliveIntervalInput(String(eff.keepalive_interval_min ?? 15))
    setReloginBatchInput(String(eff.auto_relogin_batch_size ?? 5))
    setReloginConcurrencyInput(String(eff.auto_relogin_concurrency ?? 3))
    setReloginCooldownInput(String(eff.auto_relogin_cooldown_hours ?? 6))
  }, [
    eff.max_concurrency,
    eff.image_timeout,
    eff.video_timeout,
    eff.chat_timeout,
    eff.save_media,
    eff.media_retention_days,
    effMediaMode,
    eff.max_tasks,
    eff.busy_retries,
    eff.keepalive_interval_min,
    eff.auto_relogin_batch_size,
    eff.auto_relogin_concurrency,
    eff.auto_relogin_cooldown_hours,
  ])

  const tunnelActiveOrError = Boolean(
    tunnel &&
      ((tunnel.status && tunnel.status !== "stopped") ||
        tunnel.cf_login_status === "waiting" ||
        tunnel.cf_login_status === "downloading")
  )

  const isSectionOpen = (id: SectionId, smartDefault: boolean): boolean => {
    if (typeof collapseMap[id] === "boolean") return collapseMap[id]
    return smartDefault
  }

  const setSectionOpen = useCallback(
    (id: SectionId, nextOpen: boolean) => {
      setCollapseMap((prev) => ({ ...prev, [id]: nextOpen }))
    },
    [setCollapseMap]
  )

  const handleTunnelOpenChange = useCallback(
    (nextOpen: boolean) => setSectionOpen("tunnel", nextOpen),
    [setSectionOpen]
  )

  const handleBackupOpenChange = useCallback(
    (nextOpen: boolean) => setSectionOpen("backup", nextOpen),
    [setSectionOpen]
  )

  const effectiveBase = baseUrl || `${window.location.origin}/v1`

  const copy = (val: string) => {
    void copyToClipboard(val)
      .then(() => toast.success(tr("toast_copied")))
      .catch(() => toast.error(tr("toast_copy_fail")))
  }

  const patchRuntimeSetting = async (
    patch: Partial<RuntimeSettings>,
    keyName?: string
  ): Promise<RuntimeSettings | null> => {
    if (keyName) setSavingSwitches((prev) => ({ ...prev, [keyName]: true }))
    try {
      const r = await api<{
        ok?: boolean
        settings?: RuntimeSettings
        overrides?: string[]
        base_url?: string
      }>(
        "/admin/runtime-settings",
        {
          method: "PUT",
          body: patch,
        }
      )
      const resolved = r.settings ?? { ...eff, ...patch }
      onRuntimeSaved(resolved, r.base_url, r.overrides)
      toast.success(tr("toast_settings_saved"))
      return resolved
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
      return null
    } finally {
      if (keyName) {
        setSavingSwitches((prev) => {
          const next = { ...prev }
          delete next[keyName]
          return next
        })
      }
    }
  }

  const handleSavePublicBase = async (e: React.FormEvent) => {
    e.preventDefault()
    setSavingPublicBase(true)
    try {
      const saved = await patchRuntimeSetting({ public_base: publicBaseInput.trim() })
      if (saved) setPublicBaseInput(saved.public_base)
    } finally {
      setSavingPublicBase(false)
    }
  }

  const handleClearPublicBaseForTunnel = async () => {
    setSavingPublicBase(true)
    try {
      const saved = await patchRuntimeSetting({ public_base: "" })
      if (saved) setPublicBaseInput(saved.public_base)
    } finally {
      setSavingPublicBase(false)
    }
  }

  const handleResetRuntimeDefaults = () => {
    onConfirm({
      title: tr("btn_reset_runtime_defaults"),
      message: tr("confirm_reset_runtime_defaults"),
      confirmLabel: tr("btn_reset_runtime_defaults"),
      cancelLabel: tr("btn_cancel"),
      destructive: true,
      onConfirm: async () => {
        setResettingRuntime(true)
        try {
          const r = await api<{
            ok?: boolean
            settings?: RuntimeSettings
            overrides?: string[]
            base_url?: string
          }>("/admin/runtime-settings/reset", { method: "POST" })
          if (r.settings) onRuntimeSaved(r.settings, r.base_url, r.overrides ?? [])
          toast.success(tr("toast_runtime_reset"))
        } finally {
          setResettingRuntime(false)
        }
      },
    })
  }

  const targetSaveMedia = mediaMode !== "off"
  const parsedMediaDays = Math.max(1, Math.min(365, Math.round(Number(mediaDaysInput) || 1)))
  const targetMediaRetentionDays =
    mediaMode === "off"
      ? eff.media_retention_days
      : mediaMode === "forever"
        ? 0
        : parsedMediaDays

  const handleSaveRuntimeNumbers = async (e: React.FormEvent) => {
    e.preventDefault()
    if (mediaMode === "days") {
      const rawDays = Number(mediaDaysInput)
      if (!Number.isFinite(rawDays) || rawDays < 1 || rawDays > 365) return
    }
    setSavingRuntimeForm(true)
    try {
      const nextQueue = Number(queueTimeout)
      const body: Partial<RuntimeSettings> = {}
      if (nextQueue !== eff.queue_timeout) body.queue_timeout = nextQueue
      if (Number(maxConcurrencyInput) !== eff.max_concurrency) {
        body.max_concurrency = Number(maxConcurrencyInput)
      }
      if (Number(imageTimeout) !== eff.image_timeout) body.image_timeout = Number(imageTimeout)
      if (Number(videoTimeout) !== eff.video_timeout) body.video_timeout = Number(videoTimeout)
      if (Number(chatTimeout) !== eff.chat_timeout) body.chat_timeout = Number(chatTimeout)
      if (targetSaveMedia !== eff.save_media) body.save_media = targetSaveMedia
      if (targetSaveMedia && targetMediaRetentionDays !== eff.media_retention_days) {
        body.media_retention_days = targetMediaRetentionDays
      }
      if (Number(maxTasksInput) !== eff.max_tasks) body.max_tasks = Number(maxTasksInput)
      if (Number(busyRetriesInput) !== eff.busy_retries) {
        body.busy_retries = Number(busyRetriesInput)
      }
      if (Number(keepaliveIntervalInput) !== (eff.keepalive_interval_min ?? 15)) {
        body.keepalive_interval_min = Number(keepaliveIntervalInput)
      }
      if (Number(reloginBatchInput) !== (eff.auto_relogin_batch_size ?? 5)) {
        body.auto_relogin_batch_size = Number(reloginBatchInput)
      }
      if (Number(reloginConcurrencyInput) !== (eff.auto_relogin_concurrency ?? 3)) {
        body.auto_relogin_concurrency = Number(reloginConcurrencyInput)
      }
      if (Number(reloginCooldownInput) !== (eff.auto_relogin_cooldown_hours ?? 6)) {
        body.auto_relogin_cooldown_hours = Number(reloginCooldownInput)
      }
      if (Object.keys(body).length === 0) return
      const r = await api<{
        settings?: RuntimeSettings
        overrides?: string[]
        base_url?: string
      }>(
        "/admin/runtime-settings",
        {
          method: "PUT",
          body,
        }
      )
      if (r.settings) onRuntimeSaved(r.settings, r.base_url, r.overrides)
      toast.success(tr("toast_settings_saved"))
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSavingRuntimeForm(false)
    }
  }

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanNew = newPw.trim()
    if (cleanNew.length < 4) {
      toast.error(tr("auth_pw_too_short"))
      return
    }
    if (cleanNew !== confirmPw.trim()) {
      toast.error(tr("auth_pw_mismatch"))
      return
    }
    setSavingPw(true)
    try {
      await api("/admin/auth/password", {
        method: "POST",
        body: {
          current_password: currentPw.trim(),
          new_password: cleanNew,
        },
      })
      setCurrentPw("")
      setNewPw("")
      setConfirmPw("")
      onPasswordChanged()
      toast.success(tr("auth_pw_saved"))
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSavingPw(false)
    }
  }

  const applyNoAuth = async (enabled: boolean, currentPassword = "", rethrow = false) => {
    setSavingNoAuth(true)
    try {
      const res = await api<{ password_configured?: boolean; no_auth?: boolean }>(
        "/admin/auth/no-auth",
        {
          method: "POST",
          body: enabled ? { enabled, current_password: currentPassword } : { enabled },
        }
      )
      const nextNoAuth = typeof res.no_auth === "boolean" ? res.no_auth : enabled
      const nextPwCfg =
        typeof res.password_configured === "boolean" ? res.password_configured : !nextNoAuth && passwordConfigured
      setCurrentPw("")
      setNewPw("")
      setConfirmPw("")
      onNoAuthChanged(nextNoAuth, nextPwCfg)
      toast.success(tr(nextNoAuth ? "auth_no_auth_enabled" : "auth_no_auth_disabled"))
    } catch (err) {
      if (rethrow) throw err
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSavingNoAuth(false)
    }
  }

  const handleToggleNoAuth = (checked: boolean) => {
    if (checked) {
      onConfirm({
        title: tr("auth_no_auth_confirm_title"),
        message: tr("auth_no_auth_confirm_msg"),
        confirmLabel: tr("auth_no_auth_confirm_btn"),
        cancelLabel: tr("btn_cancel"),
        destructive: true,
        secretLabel: passwordConfigured ? tr("auth_current_pin_label") : undefined,
        secretPlaceholder: passwordConfigured ? tr("auth_pin_placeholder") : undefined,
        onConfirm: async (secret) => {
          await applyNoAuth(true, secret || "", true)
        },
      })
      return
    }
    if (!passwordConfigured) {
      onConfirm({
        title: tr("auth_setup_title"),
        message: tr("auth_no_auth_disabled"),
        confirmLabel: tr("auth_setup_btn"),
        cancelLabel: tr("btn_cancel"),
        secretLabel: tr("auth_new_pin_label"),
        secretPlaceholder: tr("auth_pin_placeholder"),
        onConfirm: async (secret) => {
          const cleanNew = (secret || "").trim()
          if (cleanNew.length < 4) {
            throw new Error(tr("auth_pw_too_short"))
          }
          setSavingNoAuth(true)
          try {
            await api("/admin/auth/password", {
              method: "POST",
              body: { current_password: "", new_password: cleanNew },
            })
            setCurrentPw("")
            setNewPw("")
            setConfirmPw("")
            onNoAuthChanged(false, true)
            toast.success(tr("auth_pw_saved"))
          } finally {
            setSavingNoAuth(false)
          }
        },
      })
      return
    }
    void applyNoAuth(false)
  }

  const activeTunnelUrl = (tunnel?.public_url || "").trim().replace(/\/+$/, "")
  const publicBaseOverridesTunnel = Boolean(
    eff.public_base && activeTunnelUrl && eff.public_base.replace(/\/+$/, "") !== activeTunnelUrl
  )
  const publicBaseDirty = publicBaseInput.trim().replace(/\/+$/, "") !== eff.public_base
  const runtimeNumbersDirty =
    Number(queueTimeout) !== eff.queue_timeout ||
    Number(maxConcurrencyInput) !== eff.max_concurrency ||
    Number(imageTimeout) !== eff.image_timeout ||
    Number(videoTimeout) !== eff.video_timeout ||
    Number(chatTimeout) !== eff.chat_timeout ||
    targetSaveMedia !== eff.save_media ||
    (targetSaveMedia && targetMediaRetentionDays !== eff.media_retention_days) ||
    Number(maxTasksInput) !== eff.max_tasks ||
    Number(busyRetriesInput) !== eff.busy_retries ||
    Number(keepaliveIntervalInput) !== (eff.keepalive_interval_min ?? 15) ||
    Number(reloginBatchInput) !== (eff.auto_relogin_batch_size ?? 5) ||
    Number(reloginConcurrencyInput) !== (eff.auto_relogin_concurrency ?? 3) ||
    Number(reloginCooldownInput) !== (eff.auto_relogin_cooldown_hours ?? 6)

  const chatSwitches: Array<{
    field: keyof Pick<
      RuntimeSettings,
      | "tool_protocol"
      | "stream_reasoning"
      | "thread_cache_enabled"
      | "auto_delete_threads"
      | "mcp_enabled"
      | "rtk_compress_enabled"
      | "estimate_usage"
    >
    labelKey: TextKey
    descKey: TextKey
    testId: string
  }> = [
    {
      field: "tool_protocol",
      labelKey: "opt_tool_protocol_label",
      descKey: "opt_tool_protocol_desc",
      testId: "switch-tool-protocol",
    },
    {
      field: "stream_reasoning",
      labelKey: "opt_reasoning_label",
      descKey: "opt_reasoning_desc",
      testId: "switch-stream-reasoning",
    },
    {
      field: "thread_cache_enabled",
      labelKey: "opt_thread_cache_label",
      descKey: "opt_thread_cache_desc",
      testId: "switch-thread-cache",
    },
    {
      field: "auto_delete_threads",
      labelKey: "opt_auto_delete_threads_label",
      descKey: "opt_auto_delete_threads_desc",
      testId: "switch-auto-delete-threads",
    },
    {
      field: "mcp_enabled",
      labelKey: "opt_mcp_label",
      descKey: "opt_mcp_desc",
      testId: "switch-mcp-enabled",
    },
    {
      field: "rtk_compress_enabled",
      labelKey: "opt_rtk_label",
      descKey: "opt_rtk_desc",
      testId: "switch-rtk-compress",
    },
    {
      field: "estimate_usage",
      labelKey: "opt_estimate_usage_label",
      descKey: "opt_estimate_usage_desc",
      testId: "switch-estimate-usage",
    },
  ]

  const tunnelOpen = isSectionOpen("tunnel", tunnelActiveOrError)
  const chatOpen = isSectionOpen("chat", false)
  const connOpen = isSectionOpen("conn", true)
  const authOpen = isSectionOpen("auth", !passwordConfigured && !noAuth)
  const backupOpen = isSectionOpen("backup", true)
  const runtimeOpen = isSectionOpen("runtime", false)

  return (
    <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-2">
      <TunnelCard
        tunnel={tunnel}
        passwordConfigured={passwordConfigured}
        open={tunnelOpen}
        onOpenChange={handleTunnelOpenChange}
        lang={lang}
        api={api}
        tr={tr}
        onTunnelChange={onTunnelChange}
      />

      <CollapsibleCard
        id="chat"
        open={chatOpen}
        onToggle={() => setSectionOpen("chat", !chatOpen)}
        icon={<Bot className="size-4 text-muted-foreground" />}
        title={tr("settings_chat_title")}
        hint={tr("settings_chat_hint")}
        className="lg:col-span-2"
        badges={
          <>
            <Badge
              variant={eff.tool_protocol ? "success" : "secondary"}
              data-testid="badge-tool-protocol"
            >
              {`Tool Call: ${eff.tool_protocol ? tr("badge_on") : tr("badge_off")}`}
            </Badge>
            <Badge variant={eff.mcp_enabled ? "info" : "secondary"}>
              {`MCP: ${eff.mcp_enabled ? tr("badge_on") : tr("badge_off")}`}
            </Badge>
          </>
        }
      >
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {chatSwitches.map((item) => (
            <div
              key={item.field}
              className="flex items-start justify-between gap-3 rounded-lg border bg-muted/20 p-3"
            >
              <div className="flex flex-col gap-1 min-w-0">
                <div className="text-xs font-medium">{tr(item.labelKey)}</div>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {tr(item.descKey)}
                </p>
              </div>
              <Switch
                checked={Boolean(eff[item.field])}
                disabled={Boolean(savingSwitches[item.field])}
                onCheckedChange={(checked) =>
                  void patchRuntimeSetting({ [item.field]: checked }, item.field)
                }
                aria-label={tr(item.labelKey)}
                data-testid={item.testId}
              />
            </div>
          ))}
        </div>
      </CollapsibleCard>

      <CollapsibleCard
        id="conn"
        open={connOpen}
        onToggle={() => setSectionOpen("conn", !connOpen)}
        icon={<KeyRound className="size-4 text-muted-foreground" />}
        title={tr("settings_conn")}
        badges={
          !connOpen ? (
            <Badge variant="outline" className="font-mono font-normal max-w-[200px] truncate">
              {effectiveBase}
            </Badge>
          ) : null
        }
      >
        <div className="flex flex-col gap-4">
          <div className="grid gap-1.5">
            <Label htmlFor="settings-base-url">{tr("label_base_url")}</Label>
            <div className="flex items-center gap-1.5">
              <Input
                id="settings-base-url"
                value={effectiveBase}
                readOnly
                className="font-mono text-xs"
              />
              <Button type="button" variant="outline" size="sm" onClick={() => copy(effectiveBase)}>
                <Copy className="size-3.5" />
                {tr("btn_copy")}
              </Button>
            </div>
          </div>

          <div className="grid gap-1.5">
            <Label htmlFor="settings-api-key">{tr("label_api_key")}</Label>
            <div className="flex flex-wrap items-center gap-1.5">
              <Input
                id="settings-api-key"
                value={showKey ? realApiKey : maskApiKey(realApiKey)}
                placeholder={tr("auth_placeholder")}
                readOnly
                className="font-mono text-xs flex-1 min-w-[180px]"
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setShowKey((v) => !v)}
                title={showKey ? tr("btn_hide") : tr("btn_show")}
              >
                {showKey ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
              </Button>
              <Button type="button" variant="outline" size="sm" onClick={() => copy(realApiKey)}>
                <Copy className="size-3.5" />
              </Button>
              <Button
                type="button"
                variant="destructive"
                size="sm"
                onClick={() =>
                  onConfirm({
                    title: tr("confirm_title"),
                    message: tr("confirm_rotate_key"),
                    confirmLabel: tr("btn_rotate"),
                    cancelLabel: tr("btn_cancel"),
                    destructive: true,
                    onConfirm: async () => {
                      const r = await api<{ api_key: string }>("/admin/apikey/rotate", {
                        method: "POST",
                      })
                      setShowKey(true)
                      onKeyRotated(r.api_key)
                      toast.success(tr("toast_key_rotated"))
                    },
                  })
                }
              >
                <RefreshCw className="size-3.5" />
                {tr("btn_rotate")}
              </Button>
            </div>
          </div>

          <form onSubmit={(e) => void handleSavePublicBase(e)} className="grid gap-1.5">
            <Label htmlFor="settings-public-base">{tr("label_public_base")}</Label>
            <div className="flex items-center gap-1.5">
              <Input
                id="settings-public-base"
                value={publicBaseInput}
                onChange={(e) => setPublicBaseInput(e.target.value)}
                placeholder={tr("placeholder_public_base")}
                className="font-mono text-xs"
              />
              <Button
                type="submit"
                variant="outline"
                size="sm"
                disabled={savingPublicBase || !publicBaseDirty}
              >
                {tr("btn_save")}
              </Button>
            </div>
            {publicBaseOverridesTunnel && (
              <div
                data-testid="public-base-tunnel-warning"
                className="mt-1 flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
              >
                <div className="flex items-start gap-1.5 min-w-0 flex-1">
                  <AlertTriangle className="size-3.5 shrink-0 mt-0.5" />
                  <span className="break-all">
                    {tr("public_base_overrides_tunnel", { url: activeTunnelUrl })}
                  </span>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={savingPublicBase}
                  onClick={() => void handleClearPublicBaseForTunnel()}
                  data-testid="btn-use-tunnel-url"
                >
                  {tr("btn_use_tunnel_url")}
                </Button>
              </div>
            )}
          </form>

          {onCopyDiagnostics && (
            <div className="flex items-center justify-end pt-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="btn-copy-diagnostics"
                onClick={() => void onCopyDiagnostics()}
                title={tr("settings_diag_desc")}
              >
                <Copy className="size-3.5" />
                {tr("btn_copy_diagnostics")}
              </Button>
            </div>
          )}
        </div>
      </CollapsibleCard>

      <CollapsibleCard
        id="auth"
        open={authOpen}
        onToggle={() => setSectionOpen("auth", !authOpen)}
        icon={<Lock className="size-4 text-muted-foreground" />}
        title={tr("auth_change_pw_title")}
        hint={tr("auth_setup_hint")}
        badges={
          <Badge variant={noAuth ? "secondary" : passwordConfigured ? "success" : "warning"}>
            {noAuth
              ? tr("auth_pw_disabled")
              : passwordConfigured
                ? tr("auth_pw_configured")
                : tr("auth_pw_unset")}
          </Badge>
        }
      >
        <div className="flex flex-col gap-4">
          <div className="flex items-start justify-between gap-3 rounded-lg border bg-muted/20 p-3">
            <div className="flex flex-col gap-1 min-w-0">
              <div className="text-xs font-medium">{tr("auth_no_auth_label")}</div>
              <p className="text-[11px] text-muted-foreground leading-relaxed">
                {tr("auth_no_auth_desc")}
              </p>
            </div>
            <Switch
              checked={noAuth}
              disabled={savingNoAuth}
              onCheckedChange={handleToggleNoAuth}
              aria-label={tr("auth_no_auth_label")}
              data-testid="switch-admin-no-auth"
            />
          </div>

          {noAuth ? (
            <p
              data-testid="auth-no-auth-hidden-hint"
              className="text-xs text-muted-foreground leading-relaxed"
            >
              {tr("auth_no_auth_form_hidden_hint")}
            </p>
          ) : (
            <form onSubmit={(e) => void handleChangePassword(e)} className="flex flex-col gap-3">
              {passwordConfigured && (
                <div className="grid gap-1.5">
                  <Label htmlFor="settings-cur-pw">{tr("auth_current_pin_label")}</Label>
                  <Input
                    id="settings-cur-pw"
                    type="password"
                    value={currentPw}
                    onChange={(e) => setCurrentPw(e.target.value)}
                    placeholder={tr("auth_pin_placeholder")}
                    autoComplete="current-password"
                  />
                </div>
              )}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="grid gap-1.5">
                  <Label htmlFor="settings-new-pw">{tr("auth_new_pin_label")}</Label>
                  <Input
                    id="settings-new-pw"
                    type="password"
                    value={newPw}
                    onChange={(e) => setNewPw(e.target.value)}
                    placeholder={tr("auth_pin_placeholder")}
                    autoComplete="new-password"
                  />
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="settings-confirm-pw">{tr("auth_confirm_pin_label")}</Label>
                  <Input
                    id="settings-confirm-pw"
                    type="password"
                    value={confirmPw}
                    onChange={(e) => setConfirmPw(e.target.value)}
                    placeholder={tr("auth_pin_placeholder")}
                    autoComplete="new-password"
                  />
                </div>
              </div>
              <div>
                <Button
                  type="submit"
                  size="sm"
                  disabled={
                    savingPw ||
                    !newPw.trim() ||
                    !confirmPw.trim() ||
                    (passwordConfigured && !currentPw.trim())
                  }
                >
                  {passwordConfigured ? tr("auth_change_pw_btn") : tr("auth_set_pw_btn")}
                </Button>
              </div>
            </form>
          )}
        </div>
      </CollapsibleCard>

      <BackupRestoreCard
        realApiKey={realApiKey}
        open={backupOpen}
        onOpenChange={handleBackupOpenChange}
        lang={lang}
        api={api}
        tr={tr}
        onConfirm={onConfirm}
        onRestored={onRestored}
      />

      <CollapsibleCard
        id="runtime"
        open={runtimeOpen}
        onToggle={() => setSectionOpen("runtime", !runtimeOpen)}
        icon={<SlidersHorizontal className="size-4 text-muted-foreground" />}
        title={tr("settings_queue")}
        className="lg:col-span-2"
        badges={
          <>
            <Badge variant="info" className="font-mono font-normal">
              {tr("summary_concurrency", { n: eff.max_concurrency })}
            </Badge>
            <Badge variant="secondary" className="font-mono font-normal">
              {tr("summary_timeouts", {
                i: eff.image_timeout,
                v: eff.video_timeout,
                c: eff.chat_timeout,
              })}
            </Badge>
            <Badge variant={eff.save_media ? "outline" : "secondary"} className="font-normal">
              {!eff.save_media
                ? tr("summary_retention_off")
                : eff.media_retention_days > 0
                  ? tr("summary_retention_days", { n: eff.media_retention_days })
                  : tr("summary_retention_forever")}
            </Badge>
          </>
        }
      >
        <div className="flex flex-col gap-4">
          <form onSubmit={(e) => void handleSaveRuntimeNumbers(e)} className="flex flex-col gap-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="grid gap-1.5">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor="settings-max-concurrency">{tr("label_max_concurrency")}</Label>
                  <InfoHint text={tr("max_concurrency_hint")} />
                </div>
                <Input
                  id="settings-max-concurrency"
                  data-testid="input-max-concurrency"
                  type="number"
                  min={1}
                  max={Math.max(10000, eff.max_concurrency)}
                  required
                  value={maxConcurrencyInput}
                  onChange={(e) => setMaxConcurrencyInput(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor="settings-queue-timeout">{tr("label_queue_timeout")}</Label>
                  <InfoHint text={tr("queue_timeout_hint")} />
                </div>
                <Input
                  id="settings-queue-timeout"
                  type="number"
                  min={0}
                  max={86400}
                  required
                  value={queueTimeout}
                  onChange={(e) => setQueueTimeout(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="settings-image-timeout">{tr("label_image_timeout")}</Label>
                <Input
                  id="settings-image-timeout"
                  type="number"
                  min={10}
                  max={600}
                  required
                  value={imageTimeout}
                  onChange={(e) => setImageTimeout(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="settings-video-timeout">{tr("label_video_timeout")}</Label>
                <Input
                  id="settings-video-timeout"
                  type="number"
                  min={10}
                  max={1800}
                  required
                  value={videoTimeout}
                  onChange={(e) => setVideoTimeout(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="settings-chat-timeout">{tr("label_chat_timeout")}</Label>
                <Input
                  id="settings-chat-timeout"
                  type="number"
                  min={10}
                  max={900}
                  required
                  value={chatTimeout}
                  onChange={(e) => setChatTimeout(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="settings-max-tasks">{tr("label_max_tasks")}</Label>
                <Input
                  id="settings-max-tasks"
                  type="number"
                  min={50}
                  max={100000}
                  required
                  value={maxTasksInput}
                  onChange={(e) => setMaxTasksInput(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="settings-busy-retries">{tr("label_busy_retries")}</Label>
                <Input
                  id="settings-busy-retries"
                  type="number"
                  min={0}
                  max={10}
                  required
                  value={busyRetriesInput}
                  onChange={(e) => setBusyRetriesInput(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor="settings-keepalive-interval">
                    {tr("label_keepalive_interval")}
                  </Label>
                  <InfoHint text={tr("keepalive_interval_hint")} />
                </div>
                <Input
                  id="settings-keepalive-interval"
                  data-testid="input-keepalive-interval"
                  type="number"
                  min={1}
                  max={1440}
                  required
                  value={keepaliveIntervalInput}
                  onChange={(e) => setKeepaliveIntervalInput(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor="settings-relogin-batch">{tr("label_relogin_batch")}</Label>
                  <InfoHint text={tr("relogin_batch_hint")} />
                </div>
                <Input
                  id="settings-relogin-batch"
                  data-testid="input-relogin-batch"
                  type="number"
                  min={1}
                  max={50}
                  required
                  value={reloginBatchInput}
                  onChange={(e) => setReloginBatchInput(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor="settings-relogin-concurrency">
                    {tr("label_relogin_concurrency")}
                  </Label>
                  <InfoHint text={tr("relogin_concurrency_hint")} />
                </div>
                <Input
                  id="settings-relogin-concurrency"
                  data-testid="input-relogin-concurrency"
                  type="number"
                  min={1}
                  max={10}
                  required
                  value={reloginConcurrencyInput}
                  onChange={(e) => setReloginConcurrencyInput(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="grid gap-1.5">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor="settings-relogin-cooldown">
                    {tr("label_relogin_cooldown")}
                  </Label>
                  <InfoHint text={tr("relogin_cooldown_hint")} />
                </div>
                <Input
                  id="settings-relogin-cooldown"
                  data-testid="input-relogin-cooldown"
                  type="number"
                  min={1}
                  max={168}
                  required
                  value={reloginCooldownInput}
                  onChange={(e) => setReloginCooldownInput(e.target.value)}
                  className="font-mono"
                />
              </div>
            </div>

            <div className="flex flex-col gap-3 rounded-lg border bg-muted/20 p-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex flex-col gap-1 min-w-0">
                <Label htmlFor="settings-media-storage" className="text-xs font-medium">
                  {tr("label_media_storage")}
                </Label>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {mediaMode === "off"
                    ? tr("media_storage_desc_off")
                    : mediaMode === "days"
                      ? tr("media_storage_desc_days")
                      : tr("media_storage_desc_forever")}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <Select
                  value={mediaMode}
                  onValueChange={(val) => {
                    const next = val as MediaStorageMode
                    if (next === "days" && !(Number(mediaDaysInput) >= 1)) {
                      setMediaDaysInput("3")
                    }
                    setMediaMode(next)
                  }}
                >
                  <SelectTrigger
                    id="settings-media-storage"
                    data-testid="select-media-storage"
                    className="h-8.5 w-full sm:w-56 text-xs bg-background"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="off">{tr("media_storage_off")}</SelectItem>
                    <SelectItem value="days">{tr("media_storage_days")}</SelectItem>
                    <SelectItem value="forever">{tr("media_storage_forever")}</SelectItem>
                  </SelectContent>
                </Select>
                {mediaMode === "days" && (
                  <div className="flex items-center gap-1.5">
                    <Input
                      id="settings-media-retention"
                      data-testid="input-media-retention"
                      type="number"
                      min={1}
                      max={365}
                      required
                      value={mediaDaysInput}
                      onChange={(e) => setMediaDaysInput(e.target.value)}
                      className="h-8.5 w-20 font-mono text-xs bg-background"
                    />
                    <span className="text-xs text-muted-foreground">{tr("unit_days")}</span>
                  </div>
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
              {runtimeOverrides.length > 0 ? (
                <div
                  data-testid="runtime-overrides-banner"
                  className="flex flex-wrap items-center gap-2 text-[11px] text-amber-700 dark:text-amber-300"
                >
                  <AlertTriangle className="size-3.5 shrink-0" />
                  <span>
                    {tr("runtime_overrides_note", {
                      n: runtimeOverrides.length,
                      keys: runtimeOverrides.join(", "),
                    })}
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    disabled={resettingRuntime || savingRuntimeForm}
                    onClick={handleResetRuntimeDefaults}
                    data-testid="btn-reset-runtime-defaults"
                  >
                    <RotateCcw className="size-3" />
                    {tr("btn_reset_runtime_defaults")}
                  </Button>
                </div>
              ) : (
                <div />
              )}
              <Button
                type="submit"
                size="sm"
                disabled={savingRuntimeForm || (Boolean(runtimeSettings) && !runtimeNumbersDirty)}
                data-testid="runtime-numbers-save"
              >
                {tr("btn_save")}
              </Button>
            </div>
          </form>

          <div className="grid grid-cols-1 gap-3 border-t pt-3 md:grid-cols-2">
            <div className="flex items-start justify-between gap-3 rounded-lg border bg-muted/20 p-3">
              <div className="flex flex-col gap-1 min-w-0">
                <div className="text-xs font-medium">{tr("opt_video_hedge_label")}</div>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {tr("opt_video_hedge_desc")}
                </p>
              </div>
              <Switch
                checked={eff.video_hedge}
                disabled={Boolean(savingSwitches.video_hedge)}
                onCheckedChange={(checked) =>
                  void patchRuntimeSetting({ video_hedge: checked }, "video_hedge")
                }
                aria-label={tr("opt_video_hedge_label")}
                data-testid="switch-video-hedge"
              />
            </div>

            <div className="flex items-start justify-between gap-3 rounded-lg border bg-muted/20 p-3">
              <div className="flex flex-col gap-1 min-w-0">
                <div className="text-xs font-medium">{tr("opt_keepalive_disabled_label")}</div>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {tr("opt_keepalive_disabled_desc")}
                </p>
              </div>
              <Switch
                checked={eff.keepalive_disabled_accounts}
                disabled={Boolean(savingSwitches.keepalive_disabled_accounts)}
                onCheckedChange={(checked) =>
                  void patchRuntimeSetting(
                    { keepalive_disabled_accounts: checked },
                    "keepalive_disabled_accounts"
                  )
                }
                aria-label={tr("opt_keepalive_disabled_label")}
                data-testid="switch-keepalive-disabled"
              />
            </div>
          </div>
        </div>
      </CollapsibleCard>
    </div>
  )
}

import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  Activity,
  BookOpen,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Globe,
  Image as ImageIcon,
  ListChecks,
  LogOut,
  Menu,
  Moon,
  Package,
  Play,
  Radio,
  Settings,
  ShieldCheck,
  Sun,
  Users,
  X,
} from "lucide-react"
import { Toaster, toast } from "sonner"

import { AdminAuthScreen } from "@/components/AdminAuthScreen"
import { ConfirmDialog, TextPromptDialog, type ConfirmState, type TextPromptState } from "@/components/ConfirmDialog"
import { AccountProxyDialog } from "@/components/dialogs/AccountProxyDialog"
import { AddProxyDialog } from "@/components/dialogs/AddProxyDialog"
import { AutoImportDialog } from "@/components/dialogs/AutoImportDialog"
import { GuidedLoginDialog } from "@/components/dialogs/GuidedLoginDialog"
import { ImportCookieDialog } from "@/components/dialogs/ImportCookieDialog"
import { InviteDialog } from "@/components/dialogs/InviteDialog"
import { MediaPreviewDialog, type MediaPreviewItem } from "@/components/dialogs/MediaPreviewDialog"
import { UpdateDialog, getRepoStateInfo } from "@/components/dialogs/UpdateDialog"
import { VpnAccountDialog } from "@/components/dialogs/VpnAccountDialog"
import { DocsTab } from "@/components/tabs/DocsTab"
import { MediaTab } from "@/components/tabs/MediaTab"
import { PlaygroundTab } from "@/components/tabs/PlaygroundTab"
import { PoolTab } from "@/components/tabs/PoolTab"
import { ProxiesTab } from "@/components/tabs/ProxiesTab"
import { SettingsTab } from "@/components/tabs/SettingsTab"
import { TasksTab } from "@/components/tabs/TasksTab"
import { VpnAccountsTab } from "@/components/tabs/VpnAccountsTab"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { TooltipProvider } from "@/components/ui/tooltip"
import { createApiClient } from "@/lib/api"
import { buildDiagnosticReport } from "@/lib/diagnostics"
import {
  checkDesktopUpdate,
  installDesktopUpdate,
  isDesktopApp,
  listenDesktopOpenUpdate,
  type DesktopUpdateInfo,
  type DesktopUpdateProgress,
} from "@/lib/desktop"
import { loadInitialLang, persistLang, translate, translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type {
  Account,
  AccountsResponse,
  AdminStatusResponse,
  AdminTab,
  AutoImportJob,
  AutoImportSummary,
  GenerationQueueSettings,
  Lang,
  MediaItem,
  PoolStats,
  ProxyPoolEntry,
  ProxyPoolResponse,
  RepoStatus,
  RuntimeSettings,
  StatusConfig,
  TaskItem,
  TunnelStatus,
  VpnAccountEntry,
} from "@/lib/types"
import { copyToClipboard } from "@/lib/utils"

const KEY_STORE = "muse2api_key"
const THEME_STORE = "muse2api_theme"
const DISMISSED_SHA_STORE = "muse2api_dismissed_sha"
const ALL_ADMIN_TABS: readonly AdminTab[] = [
  "pool",
  "proxies",
  "vpn",
  "tasks",
  "media",
  "play",
  "docs",
  "settings",
]

function isAdminTab(v: unknown): v is AdminTab {
  return typeof v === "string" && (ALL_ADMIN_TABS as readonly string[]).includes(v)
}

function safeReadStorage(key: string): string {
  try {
    return localStorage.getItem(key) || ""
  } catch {
    return ""
  }
}

export function App() {
  const [lang, setLangState] = useState<Lang>(loadInitialLang)
  const [theme, setTheme] = useState<"dark" | "light">(() =>
    safeReadStorage(THEME_STORE) === "light" ? "light" : "dark"
  )
  const [apiKey, setApiKeyState] = useState<string>(() => safeReadStorage(KEY_STORE))
  const [authOK, setAuthOK] = useState<boolean | null>(null)
  const [bootError, setBootError] = useState(false)
  const [passwordConfigured, setPasswordConfigured] = useState(true)
  const [noAuth, setNoAuth] = useState(false)
  const [authRequired, setAuthRequired] = useState(true)
  const [localRequest, setLocalRequest] = useState(true)
  const [setupNeedsKey, setSetupNeedsKey] = useState(false)
  const [activeTab, setActiveTab] = usePersistedState<AdminTab>(
    "muse2api_active_tab",
    "pool",
    isAdminTab
  )
  const [visitedTabs, setVisitedTabs] = useState<Set<AdminTab>>(
    () => new Set<AdminTab>(["pool", activeTab])
  )
  const [mobileNavOpen, setMobileNavOpen] = useState(false)

  // Data state
  const [accounts, setAccounts] = useState<Account[]>([])
  const [poolStats, setPoolStats] = useState<PoolStats>({})
  const [mediaCount, setMediaCount] = useState(0)
  const [activeTaskCount, setActiveTaskCount] = useState(0)
  const [tasksSearchOverride, setTasksSearchOverride] = useState<string | null>(null)
  const [serviceOk, setServiceOk] = useState<boolean | null>(null)
  const [engineLabel, setEngineLabel] = useState("")
  const [baseUrl, setBaseUrl] = useState("")
  const [realApiKey, setRealApiKey] = useState("")
  const [queueSettings, setQueueSettings] = useState<GenerationQueueSettings | null>(null)
  const [runtimeSettings, setRuntimeSettings] = useState<RuntimeSettings | null>(null)
  const [statusConfig, setStatusConfig] = useState<StatusConfig | null>(null)
  const [tunnelStatus, setTunnelStatus] = useState<TunnelStatus | null>(null)
  const [statusMeta, setStatusMeta] = useState<{
    transport?: string
    rustWorker?: boolean
    noiseAvailable?: boolean
    browserRunning?: boolean
    browserFallbackCount?: number
    maxConcurrency?: number
  }>({})

  const [proxies, setProxies] = useState<ProxyPoolEntry[]>([])
  const [vpnAccounts, setVpnAccounts] = useState<VpnAccountEntry[]>([])
  const [vpnLoginAvailable, setVpnLoginAvailable] = useState(true)
  const [proxySourceFilter, setProxySourceFilter] = useState<string>("all")
  const [proxyMenuOpen, setProxyMenuOpen] = useState(true)
  const [proxyStats, setProxyStats] = useState<NonNullable<ProxyPoolResponse["stats"]>>({})
  const [wireproxyAvailable, setWireproxyAvailable] = useState(true)
  const [portRange, setPortRange] = useState<[number, number]>([18801, 18900])
  const [maxAccountsPerProxy, setMaxAccountsPerProxy] = useState(5)
  const [proxySweepInterval, setProxySweepInterval] = useState(5)
  const [autoSwitchProxy, setAutoSwitchProxy] = useState(true)

  const [tasks, setTasks] = useState<TaskItem[]>([])
  const [tasksRefreshTick, setTasksRefreshTick] = useState(0)
  const [media, setMedia] = useState<MediaItem[]>([])

  const [repoStatus, setRepoStatus] = useState<RepoStatus | null>(null)
  const [desktopMode] = useState(() => isDesktopApp())
  const [desktopUpdate, setDesktopUpdate] = useState<DesktopUpdateInfo | null>(null)
  const [desktopProgress, setDesktopProgress] = useState<DesktopUpdateProgress | null>(null)
  const [desktopUpdateError, setDesktopUpdateError] = useState("")
  const [dismissedSha, setDismissedSha] = useState(() => safeReadStorage(DISMISSED_SHA_STORE))
  const [checkingUpdate, setCheckingUpdate] = useState(false)
  const [upgrading, setUpgrading] = useState(false)

  // Dialogs
  const [importCookieOpen, setImportCookieOpen] = useState(false)
  const [guidedOpen, setGuidedOpen] = useState(false)
  const [guidedAccountId, setGuidedAccountId] = useState("")
  const [autoImportOpen, setAutoImportOpen] = useState(false)
  const [autoImportSummary, setAutoImportSummary] = useState<AutoImportSummary | null>(null)
  const [invitesOpen, setInvitesOpen] = useState(false)
  const [proxyEditAccount, setProxyEditAccount] = useState<Account | null>(null)
  const [addProxyOpen, setAddProxyOpen] = useState(false)
  const [vpnDialog, setVpnDialog] = useState<{
    open: boolean
    mode: "connect" | "generate"
    provider: "surfshark" | "proton"
    account: VpnAccountEntry | null
    initialCount?: number
    initialCountries?: string[]
    lockProvider?: boolean
  }>({
    open: false,
    mode: "connect",
    provider: "surfshark",
    account: null,
    lockProvider: false,
  })
  const [updateDialogOpen, setUpdateDialogOpen] = useState(false)
  const [previewItem, setPreviewItem] = useState<MediaPreviewItem | null>(null)
  const [confirmState, setConfirmState] = useState<ConfirmState | null>(null)
  const [promptState, setPromptState] = useState<TextPromptState | null>(null)

  const keyRef = useRef(apiKey)
  const langRef = useRef(lang)
  const activeTabRef = useRef(activeTab)
  const authOkRef = useRef(authOK)
  const upgradingRef = useRef(false)
  const autoImportOpenRef = useRef(autoImportOpen)
  const prevAutoImportRef = useRef<{ jobId: string; status: string; done: number } | null>(null)

  keyRef.current = apiKey
  langRef.current = lang
  activeTabRef.current = activeTab
  authOkRef.current = authOK
  autoImportOpenRef.current = autoImportOpen

  const tr = useCallback(
    (key: TextKey, vars?: Record<string, string | number>) => translate(lang, key, vars),
    [lang]
  )

  const api = useMemo(
    () =>
      createApiClient({
        getKey: () => keyRef.current,
        getLang: () => langRef.current,
        onAuthChange: (ok) => {
          authOkRef.current = ok
          setAuthOK(ok)
          if (ok) setBootError(false)
        },
      }),
    []
  )

  useEffect(() => {
    document.documentElement.lang = lang
    document.title = translate(lang, "app_title")
    persistLang(lang)
  }, [lang])

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark")
    try {
      localStorage.setItem(THEME_STORE, theme)
    } catch {
      // Ignore
    }
  }, [theme])

  const applyProxyPayload = useCallback((d: ProxyPoolResponse) => {
    if (!d || !Array.isArray(d.proxies)) return
    setProxies(d.proxies)
    if (Array.isArray(d.vpn_accounts)) setVpnAccounts(d.vpn_accounts)
    if (typeof d.vpn_login_available === "boolean") {
      setVpnLoginAvailable(d.vpn_login_available)
    } else if (typeof d.in_docker === "boolean") {
      setVpnLoginAvailable(!d.in_docker)
    }
    if (d.stats) setProxyStats(d.stats)
    if (typeof d.wireproxy_available === "boolean") setWireproxyAvailable(d.wireproxy_available)
    if (Array.isArray(d.port_range) && d.port_range.length === 2) {
      setPortRange([d.port_range[0], d.port_range[1]])
    }
    if (typeof d.max_accounts_per_proxy === "number" && d.max_accounts_per_proxy > 0) {
      setMaxAccountsPerProxy(d.max_accounts_per_proxy)
    }
    if (typeof d.sweep_interval_minutes === "number" && d.sweep_interval_minutes >= 1) {
      setProxySweepInterval(d.sweep_interval_minutes)
    }
    if (typeof d.auto_switch_proxy === "boolean") {
      setAutoSwitchProxy(d.auto_switch_proxy)
    }
  }, [])

  const loadPool = useCallback(async () => {
    try {
      const d = await api<AccountsResponse>("/admin/accounts")
      setAccounts(d.accounts || [])
      setPoolStats(d.stats || {})
    } catch {
      // Auth state handled by api client
    }
  }, [api])

  const loadProxies = useCallback(async () => {
    try {
      const d = await api<ProxyPoolResponse>("/admin/proxies")
      applyProxyPayload(d)
    } catch {
      // Ignore
    }
  }, [api, applyProxyPayload])

  const syncAutoImportSummary = useCallback(
    (next: AutoImportSummary | null) => {
      const counts = next?.counts || {}
      const done =
        (counts.succeeded || 0) +
        (counts.warning || 0) +
        (counts.failed || 0) +
        (counts.skipped || 0) +
        (counts.cancelled || 0)
      const prev = prevAutoImportRef.current
      if (
        prev &&
        next &&
        prev.jobId === next.job_id &&
        prev.status === "running" &&
        !autoImportOpenRef.current
      ) {
        if (next.status === "running" && done > prev.done) {
          void loadPool()
          void loadProxies()
        } else if (next.status !== "running") {
          void loadPool()
          void loadProxies()
          if (next.status === "finished") {
            const ok = counts.succeeded || 0
            const total = counts.total || 0
            const warn = counts.warning || 0
            const fail = counts.failed || 0
            const msg =
              warn > 0 || fail > 0
                ? translate(langRef.current, "ai_bg_done_toast_issues", { ok, total, warn, fail })
                : translate(langRef.current, "ai_bg_done_toast", { ok, total })
            if (fail > 0 || warn > 0) toast.warning(msg)
            else toast.success(msg)
          }
        }
      }
      prevAutoImportRef.current = next ? { jobId: next.job_id, status: next.status, done } : null
      setAutoImportSummary(next)
    },
    [loadPool, loadProxies]
  )

  const loadTasks = useCallback(() => {
    setTasksRefreshTick((n) => n + 1)
  }, [])

  const loadMedia = useCallback(async () => {
    try {
      const d = await api<{ media?: MediaItem[] }>("/admin/media")
      const list = d.media || []
      setMedia(list)
      setMediaCount(list.length)
    } catch {
      // Ignore
    }
  }, [api])

  const loadApikey = useCallback(async () => {
    try {
      const d = await api<{ api_key?: string; base_url?: string }>("/admin/apikey")
      setRealApiKey(d.api_key || "")
      if (typeof d.base_url === "string") setBaseUrl(d.base_url)
    } catch {
      // Ignore
    }
  }, [api])

  const loadTunnel = useCallback(async () => {
    try {
      const d = await api<TunnelStatus>("/admin/tunnel")
      if (d && typeof d.mode === "string") setTunnelStatus(d)
    } catch {
      // Ignore
    }
  }, [api])

  const handleTunnelChange = useCallback(
    (next: TunnelStatus) => {
      setTunnelStatus(next)
      void loadApikey()
    },
    [loadApikey]
  )

  const loadStatus = useCallback(async (): Promise<boolean> => {
    try {
      const d = await api<AdminStatusResponse>("/admin/status")
      setServiceOk(true)
      if (d.generation_queue) setQueueSettings(d.generation_queue)
      if (d.runtime_settings) setRuntimeSettings(d.runtime_settings)
      if (d.config) setStatusConfig(d.config)
      setStatusMeta({
        transport: d.transport,
        rustWorker: Boolean(d.rust_worker),
        noiseAvailable: Boolean(d.noise_available),
        browserRunning: Boolean(d.browser_running),
        browserFallbackCount: Number(d.browser_fallback_count || 0),
        maxConcurrency: typeof d.max_concurrency === "number" && d.max_concurrency > 0 ? d.max_concurrency : undefined,
      })
      setMediaCount(d.media_count ?? 0)
      if (typeof d.base_url === "string") setBaseUrl(d.base_url)
      if (d.tunnel && typeof d.tunnel.mode === "string") setTunnelStatus(d.tunnel)
      if ("auto_import" in d) syncAutoImportSummary(d.auto_import ?? null)

      const statusTasks = Array.isArray((d as { tasks?: TaskItem[] }).tasks)
        ? ((d as { tasks?: TaskItem[] }).tasks || []).filter((t) =>
            ["processing", "running", "queued", "pending"].includes(String(t.status || ""))
          ).length
        : 0
      const rustActive = Number(d.rust_active_tasks || 0)
      setActiveTaskCount(Math.max(rustActive, statusTasks))

      if (d.rust_worker) {
        setEngineLabel(
          d.browser_running
            ? translate(langRef.current, "engine_rust_browser")
            : `${translate(langRef.current, "engine_rust")}${rustActive ? ` (${rustActive})` : ""}`
        )
      } else if (d.browser_running) {
        setEngineLabel(translate(langRef.current, "engine_browser"))
      } else {
        setEngineLabel(translate(langRef.current, "engine_idle"))
      }

      if (Array.isArray(d.accounts)) {
        setAccounts(d.accounts)
        setPoolStats(d.stats || {})
        return true
      }
      return false
    } catch {
      setServiceOk(false)
      return false
    }
  }, [api, syncAutoImportSummary])

  const loadRepoStatus = useCallback(
    async (force = false) => {
      setCheckingUpdate(true)
      try {
        const jobs: Array<Promise<void>> = []
        if (desktopMode) {
          setDesktopUpdateError("")
          jobs.push(
            checkDesktopUpdate()
              .then((info) => {
                setDesktopUpdate(info)
                if (force) {
                  toast.info(
                    info.available && info.version
                      ? `${translate(langRef.current, "upd_available")} (v${info.version})`
                      : translate(langRef.current, "upd_latest")
                  )
                }
              })
              .catch((err) => {
                const msg = err instanceof Error ? err.message : "Error"
                setDesktopUpdateError(msg)
                if (force) toast.error(msg)
              })
          )
        }
        jobs.push(
          api<RepoStatus>(`/admin/update/check${force ? "?force=true" : ""}`)
            .then((s) => {
              setRepoStatus(s)
              if (force && !desktopMode) {
                const info = getRepoStateInfo(s, (k) => translate(langRef.current, k))
                if (info.tone === "success") toast.success(info.label)
                else toast.info(info.label)
              }
            })
            .catch(() => {
              // Ignore unauth or network error
            })
        )
        await Promise.all(jobs)
      } finally {
        setCheckingUpdate(false)
      }
    },
    [api, desktopMode]
  )

  const refreshAll = useCallback(async () => {
    const merged = await loadStatus()
    if (!merged) await loadPool()
    const jobs: Array<Promise<unknown>> = [loadProxies(), loadApikey(), loadRepoStatus(false)]
    const cur = activeTabRef.current
    if (cur === "tasks") loadTasks()
    if (cur === "media" || cur === "play") jobs.push(loadMedia())
    if (cur === "settings") jobs.push(loadTunnel())
    await Promise.all(jobs)
  }, [loadStatus, loadPool, loadProxies, loadApikey, loadRepoStatus, loadTasks, loadMedia, loadTunnel])

  const checkAuthStatus = useCallback(async () => {
    setBootError(false)
    try {
      const headers: Record<string, string> = {}
      if (keyRef.current) headers.Authorization = `Bearer ${keyRef.current}`
      const r = await fetch("/admin/auth/status", {
        credentials: "same-origin",
        headers,
      })
      if (r.ok) {
        const st = (await r.json()) as {
          authenticated?: boolean
          password_configured?: boolean
          no_auth?: boolean
          auth_required?: boolean
          setup_needs_key?: boolean
          local_request?: boolean
        }
        if (typeof st.password_configured === "boolean") setPasswordConfigured(st.password_configured)
        if (typeof st.no_auth === "boolean") setNoAuth(st.no_auth)
        if (typeof st.auth_required === "boolean") setAuthRequired(st.auth_required)
        if (typeof st.setup_needs_key === "boolean") setSetupNeedsKey(st.setup_needs_key)
        if (typeof st.local_request === "boolean") setLocalRequest(st.local_request)
        if (st.authenticated) {
          authOkRef.current = true
          setAuthOK(true)
          await refreshAll()
          return
        }
        if (typeof st.authenticated === "boolean") {
          authOkRef.current = false
          setAuthOK(false)
          return
        }
      }
    } catch {
      // Fallback to standard status check (e.g. fixture server without /admin/auth/status)
    }
    await refreshAll()
    if (authOkRef.current === null) {
      setBootError(true)
    }
  }, [refreshAll])

  const handleSetupPassword = async (password: string, setupApiKey: string) => {
    await api("/admin/auth/setup", {
      method: "POST",
      body: { password, api_key: setupApiKey },
    })
    setPasswordConfigured(true)
    setNoAuth(false)
    setAuthRequired(true)
    setSetupNeedsKey(false)
    setAuthOK(true)
    toast.success(tr("auth_saved"))
    await refreshAll()
  }

  const handleSkipPasswordSetup = async (setupApiKey: string) => {
    await api("/admin/auth/setup", {
      method: "POST",
      body: { no_auth: true, api_key: setupApiKey },
    })
    setPasswordConfigured(false)
    setNoAuth(true)
    setAuthRequired(!localRequest)
    setSetupNeedsKey(false)
    setAuthOK(true)
    toast.success(tr("auth_no_auth_enabled"))
    await refreshAll()
  }

  const handleLoginSecret = async (secret: string) => {
    await api("/admin/auth/login", {
      method: "POST",
      body: { secret },
    })
    setAuthOK(true)
    toast.success(tr("auth_saved"))
    await refreshAll()
  }

  const handleLogout = async () => {
    try {
      await api("/admin/auth/logout", { method: "POST" })
    } catch {
      // Ignore
    }
    keyRef.current = ""
    setApiKeyState("")
    try {
      localStorage.removeItem(KEY_STORE)
    } catch {
      // Ignore
    }
    setAccounts([])
    setProxies([])
    setTasks([])
    setMedia([])
    setRealApiKey("")
    setTunnelStatus(null)
    prevAutoImportRef.current = null
    setAutoImportSummary(null)
    setAuthOK(false)
    toast.success(tr("auth_logged_out"))
  }

  const executeUpgrade = useCallback(async () => {
    if (upgradingRef.current) return
    upgradingRef.current = true
    setUpgrading(true)
    setUpdateDialogOpen(true)
    if (desktopMode) {
      setDesktopUpdateError("")
      try {
        const pre = await api<{ can_upgrade?: boolean; busy_reason?: string }>(
          "/admin/update/preflight"
        )
        if (pre && pre.can_upgrade === false) {
          const msg = translateServerMessage(
            pre.busy_reason || "Tasks are still running, wait before updating",
            langRef.current
          )
          setDesktopUpdateError(msg)
          toast.warning(msg)
          upgradingRef.current = false
          setUpgrading(false)
          return
        }
      } catch {
        // Backend may be offline or on an older version; Desktop native preflight still guards.
      }
      setDesktopProgress({ phase: "downloading", downloaded: 0, total: null })
      try {
        await installDesktopUpdate((p) => setDesktopProgress(p))
      } catch (err) {
        const rawMsg = err instanceof Error ? err.message : "Error"
        const msg = translateServerMessage(rawMsg, langRef.current)
        setDesktopUpdateError(msg)
        toast.error(msg)
        upgradingRef.current = false
        setUpgrading(false)
        setDesktopProgress(null)
      }
      return
    }
    try {
      const r = await api<{ message?: string }>("/admin/update/upgrade", {
        method: "POST",
        body: { restart: true },
      })
      toast.success(translateServerMessage(r.message || "OK", langRef.current))
      let tries = 0
      const waitReady = async () => {
        tries += 1
        try {
          const hr = await fetch(`/healthz?t=${Date.now()}`, { cache: "no-store" })
          if (hr.ok) {
            window.location.reload()
            return
          }
        } catch {
          // Still restarting
        }
        if (tries < 20) window.setTimeout(waitReady, 1000)
        else window.location.reload()
      }
      window.setTimeout(waitReady, 2500)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
      upgradingRef.current = false
      setUpgrading(false)
    }
  }, [api, desktopMode])

  const requestUpgrade = useCallback(() => {
    if (upgradingRef.current) return
    if (desktopMode) {
      if (!desktopUpdate?.available) return
      setConfirmState({
        title: tr("confirm_title"),
        message: tr("confirm_upgrade", {
          repo: repoStatus?.repo_url || "https://github.com/HadesDev99/muse2api",
          ref: desktopUpdate.version ? `v${desktopUpdate.version}` : "latest",
        }),
        confirmLabel: tr("upd_btn_upgrade"),
        cancelLabel: tr("btn_cancel"),
        // Hand off asynchronously so ConfirmDialog closes right away and reveals UpdateDialog progress.
        onConfirm: () => {
          void executeUpgrade()
        },
      })
      return
    }
    if (repoStatus?.managed_deployment) {
      toast.warning(tr("upd_managed_note"))
      return
    }
    setConfirmState({
      title: tr("confirm_title"),
      message: tr("confirm_upgrade", {
        repo: repoStatus?.repo_url || "https://github.com/HadesDev99/muse2api",
        ref: repoStatus?.repo_ref || "main",
      }),
      confirmLabel: tr("upd_btn_upgrade"),
      cancelLabel: tr("btn_cancel"),
      onConfirm: () => {
        void executeUpgrade()
      },
    })
  }, [desktopMode, desktopUpdate, repoStatus, tr, executeUpgrade])

  useEffect(() => {
    void checkAuthStatus()
  }, [checkAuthStatus])

  useEffect(() => {
    if (!desktopMode) return
    return listenDesktopOpenUpdate(() => {
      setUpdateDialogOpen(true)
      void loadRepoStatus(true)
    })
  }, [desktopMode, loadRepoStatus])

  useEffect(() => {
    const onVis = () => {
      if (!document.hidden && authOkRef.current === true) {
        void loadStatus().then((merged) => {
          if (!merged) void loadPool()
        })
      }
    }
    document.addEventListener("visibilitychange", onVis)

    const pollTimer = window.setInterval(() => {
      if (document.hidden || upgradingRef.current) return
      if (authOkRef.current === null) {
        void checkAuthStatus()
        return
      }
      if (authOkRef.current !== true) return
      void loadStatus().then((merged) => {
        if (!merged) void loadPool()
      })
      if (activeTabRef.current === "tasks") loadTasks()
      if (activeTabRef.current === "proxies" || activeTabRef.current === "vpn") void loadProxies()
    }, 8000)

    const repoTimer = window.setInterval(() => {
      if (!document.hidden && !upgradingRef.current && authOkRef.current === true) void loadRepoStatus(false)
    }, 60000)

    return () => {
      document.removeEventListener("visibilitychange", onVis)
      window.clearInterval(pollTimer)
      window.clearInterval(repoTimer)
    }
  }, [checkAuthStatus, loadStatus, loadPool, loadTasks, loadProxies, loadRepoStatus])

  const runningAutoImportId =
    authOK === true && !autoImportOpen && autoImportSummary?.status === "running"
      ? autoImportSummary.job_id
      : ""

  useEffect(() => {
    if (!runningAutoImportId) return
    const timer = window.setInterval(() => {
      if (document.hidden || upgradingRef.current) return
      void api<AutoImportJob>(
        `/admin/auto-import/status/${encodeURIComponent(runningAutoImportId)}`
      )
        .then((job) => {
          syncAutoImportSummary({
            job_id: job.job_id,
            status: job.status,
            concurrency: job.options?.concurrency,
            counts: job.counts,
          })
        })
        .catch(() => {
          // Ignore transient poll errors
        })
    }, 3000)
    return () => window.clearInterval(timer)
  }, [runningAutoImportId, api, syncAutoImportSummary])

  const switchTab = (tab: AdminTab) => {
    setPreviewItem(null)
    setVisitedTabs((prev) => {
      if (prev.has(tab)) return prev
      const next = new Set(prev)
      next.add(tab)
      return next
    })
    setActiveTab(tab)
    setMobileNavOpen(false)
    if (tab === "proxies" || tab === "vpn") {
      setProxyMenuOpen(true)
      void loadProxies()
    }
    if (tab === "media" || tab === "play") void loadMedia()
    if (tab === "settings") void loadTunnel()
  }

  if (authOK === null) {
    if (!bootError) {
      return <div className="min-h-screen bg-background" />
    }
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-3 bg-background p-6 text-center text-foreground">
        <div className="text-sm font-medium">{tr("boot_conn_error")}</div>
        <Button type="button" size="sm" variant="outline" onClick={() => void checkAuthStatus()}>
          {tr("btn_retry")}
        </Button>
      </div>
    )
  }

  if (authOK === false) {
    return (
      <TooltipProvider>
        <Toaster position="bottom-right" theme={theme} richColors closeButton />
        <AdminAuthScreen
          mode={passwordConfigured || noAuth ? "login" : "setup"}
          setupNeedsKey={setupNeedsKey}
          noAuth={noAuth}
          lang={lang}
          theme={theme}
          tr={tr}
          onLangChange={setLangState}
          onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
          onSetup={handleSetupPassword}
          onSkipSetup={handleSkipPasswordSetup}
          onLogin={handleLoginSecret}
        />
      </TooltipProvider>
    )
  }

  const repoInfo = getRepoStateInfo(repoStatus, tr, desktopMode ? desktopUpdate : null)
  const updateId = desktopMode ? desktopUpdate?.version || "" : repoStatus?.remote_sha || ""
  const showUpdateBar = repoInfo.notify && Boolean(updateId) && updateId !== dismissedSha

  const vpnReauthCount = vpnAccounts.filter((a) => a.status === "needs_reauth").length

  const navGroups: Array<{
    label: string
    items: Array<{
      id: AdminTab
      label: string
      icon: typeof Users
      count?: number
      children?: Array<{
        id: AdminTab
        label: string
        icon: typeof Users
        count?: number
        alert?: boolean
      }>
    }>
  }> = [
    {
      label: tr("nav_group_core"),
      items: [
        { id: "pool", label: tr("tab_pool"), icon: Users, count: accounts.length },
        {
          id: "proxies",
          label: tr("tab_proxies"),
          icon: Globe,
          count: proxies.length,
          children: [
            { id: "proxies", label: tr("tab_proxies_list"), icon: Globe, count: proxies.length },
            {
              id: "vpn",
              label: tr("tab_vpn_accounts"),
              icon: ShieldCheck,
              count: vpnAccounts.length,
              alert: vpnReauthCount > 0,
            },
          ],
        },
      ],
    },
    {
      label: tr("nav_group_activity"),
      items: [
        { id: "tasks", label: tr("tab_tasks"), icon: ListChecks, count: activeTaskCount },
        { id: "media", label: tr("tab_media"), icon: ImageIcon, count: mediaCount },
      ],
    },
    {
      label: tr("nav_group_tools"),
      items: [
        { id: "play", label: tr("tab_play"), icon: Play },
        { id: "docs", label: tr("tab_docs"), icon: BookOpen },
        { id: "settings", label: tr("tab_settings"), icon: Settings },
      ],
    },
  ]

  const currentTabTitle =
    activeTab === "vpn"
      ? tr("tab_vpn_accounts")
      : activeTab === "proxies"
        ? tr("tab_proxies")
        : navGroups.flatMap((g) => g.items).find((i) => i.id === activeTab)?.label || tr("tab_pool")

  const serverStatusText =
    serviceOk === false
      ? tr("server_offline")
      : activeTaskCount > 0
        ? tr("server_busy", { n: activeTaskCount })
        : tr("server_ready")

  const renderSidebarNav = () => (
    <div className="flex h-full flex-col">
      <div className="flex h-14 items-center justify-between gap-2 border-b px-4">
        <div className="flex items-center gap-2 font-semibold tracking-tight text-sm">
          <span className="flex size-6 items-center justify-center rounded-md bg-primary text-primary-foreground text-xs font-bold">
            M
          </span>
          <span>muse2api</span>
        </div>
        <button
          type="button"
          onClick={() => {
            setUpdateDialogOpen(true)
            void loadRepoStatus(false)
          }}
          className="inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-mono text-muted-foreground hover:bg-accent hover:text-foreground transition-colors cursor-pointer"
          data-testid="version-pill"
        >
          <Package className="size-3" />
          <span>{repoStatus?.local_version ? `v${repoStatus.local_version}` : "v2"}</span>
          {showUpdateBar && <span className="size-1.5 rounded-full bg-amber-500" />}
        </button>
      </div>

      <nav className="flex-1 overflow-y-auto px-3 py-4 space-y-5" aria-label="Main">
        {navGroups.map((group) => (
          <div key={group.label} className="space-y-1">
            <div className="px-2.5 text-[11px] font-medium text-muted-foreground">
              {group.label}
            </div>
            {group.items.map((item) => {
              const Icon = item.icon
              if (item.children && item.children.length > 0) {
                const groupActive = item.children.some((c) => c.id === activeTab)
                return (
                  <div key={item.id} className="space-y-0.5">
                    <button
                      type="button"
                      onClick={() => setProxyMenuOpen((open) => !open)}
                      className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-xs font-medium transition-colors cursor-pointer ${
                        groupActive && !proxyMenuOpen
                          ? "bg-accent text-accent-foreground"
                          : "text-muted-foreground hover:bg-accent/50 hover:text-foreground"
                      }`}
                    >
                      <span className="flex items-center gap-2.5 truncate">
                        <Icon className="size-4 shrink-0" />
                        <span className="truncate">{item.label}</span>
                      </span>
                      <span className="flex items-center gap-1.5">
                        {vpnReauthCount > 0 && !proxyMenuOpen && (
                          <span className="size-1.5 rounded-full bg-amber-500" />
                        )}
                        {proxyMenuOpen ? (
                          <ChevronDown className="size-3.5 text-muted-foreground" />
                        ) : (
                          <ChevronRight className="size-3.5 text-muted-foreground" />
                        )}
                      </span>
                    </button>
                    {proxyMenuOpen && (
                      <div className="ml-4 space-y-0.5 border-l border-border/70 pl-2.5">
                        {item.children.map((sub) => {
                          const SubIcon = sub.icon
                          const subActive = activeTab === sub.id
                          return (
                            <button
                              key={sub.id}
                              type="button"
                              data-nav={sub.id}
                              onClick={() => switchTab(sub.id)}
                              className={`flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-xs font-medium transition-colors cursor-pointer ${
                                subActive
                                  ? "bg-accent text-accent-foreground"
                                  : "text-muted-foreground hover:bg-accent/50 hover:text-foreground"
                              }`}
                            >
                              <span className="flex items-center gap-2 truncate">
                                <SubIcon className="size-3.5 shrink-0" />
                                <span className="truncate">{sub.label}</span>
                              </span>
                              <span className="flex items-center gap-1.5">
                                {sub.alert && <span className="size-1.5 rounded-full bg-amber-500" />}
                                {typeof sub.count === "number" && sub.count > 0 && (
                                  <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                                    {sub.count}
                                  </span>
                                )}
                              </span>
                            </button>
                          )
                        })}
                      </div>
                    )}
                  </div>
                )
              }
              const active = activeTab === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  data-nav={item.id}
                  onClick={() => switchTab(item.id)}
                  className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-xs font-medium transition-colors cursor-pointer ${
                    active
                      ? "bg-accent text-accent-foreground"
                      : "text-muted-foreground hover:bg-accent/50 hover:text-foreground"
                  }`}
                >
                  <span className="flex items-center gap-2.5 truncate">
                    <Icon className="size-4 shrink-0" />
                    <span className="truncate">{item.label}</span>
                  </span>
                  {typeof item.count === "number" && item.count > 0 && (
                    item.id === "tasks" ? (
                      <span
                        data-testid="sidebar-active-tasks"
                        className="rounded-full bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium text-amber-600 dark:text-amber-400 tabular-nums"
                      >
                        {item.count}
                      </span>
                    ) : (
                      <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                        {item.count}
                      </span>
                    )
                  )}
                </button>
              )
            })}
          </div>
        ))}
      </nav>

      <div className="border-t p-3 space-y-2 text-[11px]">
        <div
          className="flex items-center justify-between gap-2 rounded-lg bg-muted/40 px-2.5 py-1.5"
          title={engineLabel || tr("engine_idle")}
          data-testid="sidebar-server-status"
        >
          <span className="flex items-center gap-1.5 text-muted-foreground truncate">
            <Activity className="size-3.5 shrink-0" />
            <span className="truncate">{serverStatusText}</span>
          </span>
          <span
            className={`size-2 rounded-full shrink-0 ${
              serviceOk === false
                ? "bg-red-500"
                : activeTaskCount > 0
                  ? "bg-amber-500 animate-pulse"
                  : "bg-emerald-500"
            }`}
          />
        </div>

        {(tunnelStatus?.status === "running" || tunnelStatus?.status === "waiting_dns") && (
          <button
            type="button"
            onClick={() => switchTab("settings")}
            data-testid="sidebar-tunnel-pill"
            className={`flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 transition-colors cursor-pointer ${
              tunnelStatus.status === "running"
                ? "border-emerald-500/35 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/15"
                : "border-amber-500/35 bg-amber-500/10 text-amber-700 dark:text-amber-300 hover:bg-amber-500/15"
            }`}
          >
            <span className="flex items-center gap-1.5 truncate">
              <Radio className="size-3.5 shrink-0" />
              <span className="truncate">
                {tunnelStatus.status === "running"
                  ? tr("tunnel_sidebar_on")
                  : tr("tunnel_sidebar_dns")}
              </span>
            </span>
            <span
              className={`size-2 rounded-full shrink-0 ${
                tunnelStatus.status === "running" ? "bg-emerald-500" : "bg-amber-500"
              }`}
            />
          </button>
        )}

        <div className="flex items-center justify-end px-1 text-muted-foreground">
          <a
            href={repoStatus?.repo_url || "https://github.com/HadesDev99/muse2api"}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 hover:text-foreground"
          >
            <span>GitHub</span>
            <ExternalLink className="size-3" />
          </a>
        </div>
      </div>
    </div>
  )

  return (
    <TooltipProvider>
      <div className="flex min-h-screen bg-background text-foreground">
        <Toaster position="bottom-right" theme={theme} richColors closeButton />

        <aside className="hidden lg:flex lg:w-56 lg:shrink-0 lg:flex-col lg:sticky lg:top-0 lg:h-screen border-r bg-card/40">
          {renderSidebarNav()}
        </aside>

        <div className="flex min-w-0 flex-1 flex-col">
          <header className="sticky top-0 z-30 flex h-14 items-center justify-between gap-3 border-b bg-background/95 px-4 backdrop-blur-md lg:px-6">
            <div className="flex items-center gap-2.5 min-w-0">
              <Button
                type="button"
                variant="outline"
                size="icon"
                className="lg:hidden"
                onClick={() => setMobileNavOpen(true)}
                aria-label="Menu"
              >
                <Menu className="size-4" />
              </Button>
              <h1 className="text-sm font-semibold tracking-tight truncate sm:text-base">
                {currentTabTitle}
              </h1>
            </div>

            <div className="flex items-center gap-2">
              {autoImportSummary?.status === "running" && (() => {
                const c = autoImportSummary.counts || {}
                const total = c.total || 0
                const done =
                  (c.succeeded || 0) +
                  (c.warning || 0) +
                  (c.failed || 0) +
                  (c.skipped || 0) +
                  (c.cancelled || 0)
                const needsHuman = c.needs_human || 0
                const label =
                  needsHuman > 0
                    ? tr("ai_bg_pill_human", { done, total, n: needsHuman })
                    : tr("ai_bg_pill", { done, total })
                return (
                  <button
                    type="button"
                    onClick={() => setAutoImportOpen(true)}
                    data-testid="header-auto-import-pill"
                    title={label}
                    className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-1 text-[11px] sm:px-2.5 sm:text-xs font-medium transition-colors cursor-pointer tabular-nums shrink-0 ${
                      needsHuman > 0
                        ? "border-amber-500/40 bg-amber-500/15 text-amber-700 dark:text-amber-300 hover:bg-amber-500/20"
                        : "border-blue-500/35 bg-blue-500/10 text-blue-700 dark:text-blue-300 hover:bg-blue-500/15"
                    }`}
                  >
                    <span
                      className={`size-2 rounded-full shrink-0 animate-pulse ${
                        needsHuman > 0 ? "bg-amber-500" : "bg-blue-500"
                      }`}
                    />
                    <span className="sm:hidden">
                      {needsHuman > 0 ? `${done}/${total} (!${needsHuman})` : `${done}/${total}`}
                    </span>
                    <span className="hidden sm:inline whitespace-nowrap">{label}</span>
                  </button>
                )
              })()}

              <Select value={lang} onValueChange={(v) => setLangState(v as Lang)}>
                <SelectTrigger size="sm" className="w-[74px]" data-testid="lang-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="vi">VI</SelectItem>
                  <SelectItem value="en">EN</SelectItem>
                </SelectContent>
              </Select>

              <Button
                type="button"
                variant="outline"
                size="icon"
                onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
                aria-label="Theme"
              >
                {theme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />}
              </Button>

              {authRequired && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="gap-1.5 text-xs text-muted-foreground"
                  onClick={() => void handleLogout()}
                  data-testid="logout-btn"
                >
                  <LogOut className="size-3.5" />
                  <span className="hidden sm:inline">{tr("auth_logout_btn")}</span>
                </Button>
              )}
            </div>
          </header>

          <main className="mx-auto w-full max-w-[1440px] flex-1 p-4 space-y-4 lg:p-6">
            {showUpdateBar && (
              <div
                data-testid="update-banner"
                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-blue-500/35 bg-blue-500/10 px-4 py-2.5 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="info">
                    {`v${(desktopMode ? desktopUpdate?.version : repoStatus?.remote_version) || "?"}`}
                  </Badge>
                  <span className="font-medium">{tr("upd_available")}</span>
                  {!desktopMode && repoStatus?.remote_sha && (
                    <code className="font-mono text-muted-foreground">{repoStatus.remote_sha}</code>
                  )}
                </div>
                <div className="flex items-center gap-1.5">
                  {(desktopMode || !repoStatus?.managed_deployment) && (
                    <Button type="button" size="xs" disabled={upgrading} onClick={requestUpgrade}>
                      {tr("upd_btn_upgrade")}
                    </Button>
                  )}
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={() => setUpdateDialogOpen(true)}
                  >
                    {tr("upd_btn_details")}
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    onClick={() => {
                      setDismissedSha(updateId)
                      try {
                        localStorage.setItem(DISMISSED_SHA_STORE, updateId)
                      } catch {
                        // Ignore
                      }
                    }}
                    aria-label="Dismiss"
                  >
                    <X className="size-3.5" />
                  </Button>
                </div>
              </div>
            )}

            {visitedTabs.has("pool") && (
              <div className={activeTab === "pool" ? "" : "hidden"} data-tab-panel="pool">
                <PoolTab
                  accounts={accounts}
                  proxies={proxies}
                  stats={poolStats}
                  keepaliveIntervalMin={runtimeSettings?.keepalive_interval_min ?? 15}
                  lang={lang}
                  api={api}
                  tr={tr}
                  onRefresh={loadPool}
                  onOpenImportCookie={() => setImportCookieOpen(true)}
                  onOpenGuidedLogin={(aid) => {
                    setGuidedAccountId(aid || "")
                    setGuidedOpen(true)
                    void loadProxies()
                  }}
                  onOpenAutoImport={() => setAutoImportOpen(true)}
                  onOpenInvites={() => setInvitesOpen(true)}
                  onOpenAccountProxy={(acc) => {
                    setProxyEditAccount(acc)
                    void loadProxies()
                  }}
                  onOpenProxies={() => switchTab("proxies")}
                  onViewAccountTasks={(q) => {
                    setTasksSearchOverride(q)
                    switchTab("tasks")
                  }}
                  onConfirm={setConfirmState}
                  onPrompt={setPromptState}
                />
              </div>
            )}

            {visitedTabs.has("proxies") && (
              <div className={activeTab === "proxies" ? "" : "hidden"} data-tab-panel="proxies">
                <ProxiesTab
                  proxies={proxies}
                  vpnAccounts={vpnAccounts}
                  stats={proxyStats}
                  wireproxyAvailable={wireproxyAvailable}
                  portRange={portRange}
                  maxAccountsPerProxy={maxAccountsPerProxy}
                  sweepIntervalMinutes={proxySweepInterval}
                  autoSwitchProxy={autoSwitchProxy}
                  sourceFilter={proxySourceFilter}
                  onSourceFilterChange={setProxySourceFilter}
                  lang={lang}
                  api={api}
                  tr={tr}
                  onOpenAddProxy={() => setAddProxyOpen(true)}
                  onOpenVpnTab={() => switchTab("vpn")}
                  onApplied={applyProxyPayload}
                  onRefresh={loadProxies}
                  onRefreshPool={loadPool}
                  onConfirm={setConfirmState}
                  onPrompt={setPromptState}
                />
              </div>
            )}

            {visitedTabs.has("vpn") && (
              <div className={activeTab === "vpn" ? "" : "hidden"} data-tab-panel="vpn">
                <VpnAccountsTab
                  vpnAccounts={vpnAccounts}
                  proxies={proxies}
                  vpnLoginAvailable={vpnLoginAvailable}
                  autoSwitchProxy={autoSwitchProxy}
                  lang={lang}
                  api={api}
                  tr={tr}
                  onOpenAddProxy={() => setAddProxyOpen(true)}
                  onOpenConnectVpn={(prov = "surfshark", acc) =>
                    setVpnDialog({
                      open: true,
                      mode: "connect",
                      provider: acc?.provider || prov,
                      account: acc || null,
                      lockProvider: true,
                    })
                  }
                  onOpenGenerateVpn={(acc) =>
                    setVpnDialog({
                      open: true,
                      mode: "generate",
                      provider: acc.provider,
                      account: acc,
                      lockProvider: true,
                    })
                  }
                  onViewAccountProxies={(accId) => {
                    setProxySourceFilter(accId)
                    switchTab("proxies")
                  }}
                  onApplied={applyProxyPayload}
                  onRefresh={loadProxies}
                  onRefreshPool={loadPool}
                />
              </div>
            )}

            {visitedTabs.has("tasks") && (
              <div className={activeTab === "tasks" ? "" : "hidden"} data-tab-panel="tasks">
                <TasksTab
                  accounts={accounts}
                  isActive={activeTab === "tasks"}
                  refreshTick={tasksRefreshTick}
                  searchOverride={tasksSearchOverride}
                  onSearchOverrideConsumed={() => setTasksSearchOverride(null)}
                  onTasksLoaded={setTasks}
                  lang={lang}
                  api={api}
                  tr={tr}
                  onPreview={setPreviewItem}
                  onConfirm={setConfirmState}
                />
              </div>
            )}

            {visitedTabs.has("media") && (
              <div className={activeTab === "media" ? "" : "hidden"} data-tab-panel="media">
                <MediaTab
                  media={media}
                  api={api}
                  tr={tr}
                  onRefresh={loadMedia}
                  onPreview={setPreviewItem}
                  onConfirm={setConfirmState}
                />
              </div>
            )}

            <div className={activeTab === "play" ? "" : "hidden"} data-tab-panel="play">
              <PlaygroundTab
                api={api}
                lang={lang}
                media={media}
                accounts={accounts}
                serverMaxConcurrency={runtimeSettings?.max_concurrency ?? statusMeta.maxConcurrency}
                serverQueueTimeout={runtimeSettings?.queue_timeout ?? queueSettings?.queue_timeout}
                serverVideoTimeout={runtimeSettings?.video_timeout ?? statusConfig?.video_timeout}
                serverImageTimeout={runtimeSettings?.image_timeout ?? statusConfig?.image_timeout}
                tr={tr}
                onRefreshMedia={loadMedia}
                onMediaCreated={async () => {
                  await loadMedia()
                  loadTasks()
                }}
              />
            </div>

            {visitedTabs.has("docs") && (
              <div className={activeTab === "docs" ? "" : "hidden"} data-tab-panel="docs">
                <DocsTab
                  baseUrl={baseUrl}
                  toolProtocolEnabled={Boolean(runtimeSettings?.tool_protocol)}
                  repoUrl={repoStatus?.repo_url}
                  repoRef={repoStatus?.repo_ref}
                  api={api}
                  tr={tr}
                />
              </div>
            )}

            {visitedTabs.has("settings") && (
              <div className={activeTab === "settings" ? "" : "hidden"} data-tab-panel="settings">
                <SettingsTab
                  baseUrl={baseUrl}
                  realApiKey={realApiKey}
                  passwordConfigured={passwordConfigured}
                  noAuth={noAuth}
                  queueSettings={queueSettings}
                  runtimeSettings={runtimeSettings}
                  statusConfig={statusConfig}
                  maxConcurrency={statusMeta.maxConcurrency}
                  tunnel={tunnelStatus}
                  lang={lang}
                  api={api}
                  tr={tr}
                  onKeyRotated={(newKey) => {
                    setRealApiKey(newKey)
                    if (keyRef.current) {
                      keyRef.current = newKey
                      setApiKeyState(newKey)
                      try {
                        localStorage.setItem(KEY_STORE, newKey)
                      } catch {
                        // Ignore
                      }
                    }
                  }}
                  onPasswordChanged={() => {
                    setPasswordConfigured(true)
                    setNoAuth(false)
                    setAuthRequired(true)
                  }}
                  onNoAuthChanged={(enabled, nextPwConfigured) => {
                    setNoAuth(enabled)
                    setPasswordConfigured(nextPwConfigured)
                    setAuthRequired(!(enabled && localRequest))
                  }}
                  onRuntimeSaved={(next, nextBaseUrl) => {
                    setRuntimeSettings(next)
                    setQueueSettings({ queue_timeout: next.queue_timeout })
                    if (typeof nextBaseUrl === "string") setBaseUrl(nextBaseUrl)
                  }}
                  onQueueSaved={async () => {
                    await loadStatus()
                  }}
                  onTunnelChange={handleTunnelChange}
                  onConfirm={setConfirmState}
                  onRestored={refreshAll}
                  onCopyDiagnostics={async () => {
                    try {
                      const report = buildDiagnosticReport({
                        version: repoStatus?.local_version,
                        lang,
                        transport: statusMeta.transport,
                        rustWorker: statusMeta.rustWorker,
                        noiseAvailable: statusMeta.noiseAvailable,
                        browserRunning: statusMeta.browserRunning,
                        browserFallbackCount: statusMeta.browserFallbackCount,
                        poolStats,
                        proxyStats,
                        runtimeSettings,
                        accounts,
                        proxies,
                        tasks,
                      })
                      await copyToClipboard(report)
                      toast.success(tr("toast_diagnostics_copied"))
                    } catch {
                      toast.error(tr("toast_copy_fail"))
                    }
                  }}
                />
              </div>
            )}
          </main>
        </div>

        <Dialog open={mobileNavOpen} onOpenChange={setMobileNavOpen}>
          <DialogContent className="p-0 sm:max-w-xs">
            <DialogHeader className="sr-only">
              <DialogTitle>Navigation</DialogTitle>
            </DialogHeader>
            {renderSidebarNav()}
          </DialogContent>
        </Dialog>

        <ImportCookieDialog
          open={importCookieOpen}
          hasProxies={proxies.length > 0}
          onOpenChange={setImportCookieOpen}
          lang={lang}
          api={api}
          tr={tr}
          onImported={loadPool}
        />

        <GuidedLoginDialog
          open={guidedOpen}
          preselectAccountId={guidedAccountId}
          accounts={accounts}
          proxies={proxies}
          maxAccountsPerProxy={maxAccountsPerProxy}
          lang={lang}
          api={api}
          tr={tr}
          onOpenChange={setGuidedOpen}
          onCompleted={async () => {
            await Promise.all([loadPool(), loadProxies()])
          }}
        />

        <AutoImportDialog
          open={autoImportOpen}
          proxies={proxies}
          maxAccountsPerProxy={maxAccountsPerProxy}
          apiKey={apiKey}
          lang={lang}
          api={api}
          tr={tr}
          onOpenChange={setAutoImportOpen}
          onRefreshData={async () => {
            await Promise.all([loadPool(), loadProxies()])
          }}
          onJobChange={(job) =>
            syncAutoImportSummary(
              job
                ? {
                    job_id: job.job_id,
                    status: job.status,
                    concurrency: job.options?.concurrency,
                    counts: job.counts,
                  }
                : null
            )
          }
          onPreviewImage={(title, url) =>
            setPreviewItem({ kind: "image", title, url, revokeOnClose: true })
          }
        />

        <InviteDialog
          open={invitesOpen}
          accounts={accounts}
          apiKey={apiKey}
          lang={lang}
          api={api}
          tr={tr}
          onOpenChange={setInvitesOpen}
          onRefreshPool={loadPool}
          onConfirm={setConfirmState}
        />

        <AccountProxyDialog
          account={proxyEditAccount}
          proxies={proxies}
          maxAccountsPerProxy={maxAccountsPerProxy}
          lang={lang}
          api={api}
          tr={tr}
          onClose={() => setProxyEditAccount(null)}
          onSaved={async () => {
            await Promise.all([loadPool(), loadProxies()])
          }}
        />

        <AddProxyDialog
          open={addProxyOpen}
          wireproxyAvailable={wireproxyAvailable}
          portRange={portRange}
          lang={lang}
          api={api}
          tr={tr}
          onOpenChange={setAddProxyOpen}
          onApplied={applyProxyPayload}
          onOpenVpnConnect={
            vpnLoginAvailable
              ? (prov = "surfshark") =>
                  setVpnDialog({
                    open: true,
                    mode: "connect",
                    provider: prov,
                    account: null,
                    lockProvider: false,
                  })
              : undefined
          }
        />

        <VpnAccountDialog
          open={vpnDialog.open}
          mode={vpnDialog.mode}
          account={vpnDialog.account}
          proxies={proxies}
          initialProvider={vpnDialog.provider}
          initialCount={vpnDialog.initialCount}
          initialCountries={vpnDialog.initialCountries}
          lockProvider={vpnDialog.lockProvider}
          vpnLoginAvailable={vpnLoginAvailable}
          lang={lang}
          api={api}
          tr={tr}
          onOpenChange={(open) => setVpnDialog((cur) => ({ ...cur, open }))}
          onApplied={applyProxyPayload}
          onSwitchToConnect={(prov, acc, cnt, ccs) =>
            setVpnDialog({
              open: true,
              mode: "connect",
              provider: prov,
              account: acc,
              initialCount: cnt,
              initialCountries: ccs,
              lockProvider: true,
            })
          }
        />

        <MediaPreviewDialog
          item={previewItem}
          tr={tr}
          onClose={() => setPreviewItem(null)}
        />

        <UpdateDialog
          open={updateDialogOpen}
          status={repoStatus}
          isDesktop={desktopMode}
          desktopUpdate={desktopUpdate}
          desktopProgress={desktopProgress}
          desktopError={desktopUpdateError}
          checking={checkingUpdate}
          upgrading={upgrading}
          lang={lang}
          tr={tr}
          onOpenChange={setUpdateDialogOpen}
          onCheckNow={() => loadRepoStatus(true)}
          onUpgradeNow={requestUpgrade}
        />

        <ConfirmDialog state={confirmState} onClose={() => setConfirmState(null)} />
        <TextPromptDialog state={promptState} onClose={() => setPromptState(null)} />
      </div>
    </TooltipProvider>
  )
}

import { useState } from "react"
import { Check, Copy, Eye, EyeOff, HelpCircle, KeyRound, Loader2, Lock, Moon, Sun } from "lucide-react"
import { toast } from "sonner"
import { InfoHint } from "@/components/InfoHint"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import type { TextKey } from "@/lib/i18n"
import type { Lang } from "@/lib/types"
import { copyToClipboard } from "@/lib/utils"

const RECOVER_CMD_UNIX =
  "curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.sh | sh"
const RECOVER_CMD_WIN =
  "irm https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.ps1 | iex"

function detectInitialOs(): "unix" | "win" {
  try {
    return /win/i.test(navigator.userAgent || "") ? "win" : "unix"
  } catch {
    return "unix"
  }
}

interface AdminAuthScreenProps {
  mode: "setup" | "login"
  setupNeedsKey: boolean
  noAuth: boolean
  lang: Lang
  theme: "dark" | "light"
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onLangChange: (lang: Lang) => void
  onToggleTheme: () => void
  onSetup: (password: string, apiKey: string) => Promise<void>
  onSkipSetup: (apiKey: string) => Promise<void>
  onLogin: (secret: string) => Promise<void>
}

export function AdminAuthScreen({
  mode,
  setupNeedsKey,
  noAuth,
  lang,
  theme,
  tr,
  onLangChange,
  onToggleTheme,
  onSetup,
  onSkipSetup,
  onLogin,
}: AdminAuthScreenProps) {
  const forceApiKey = mode === "login" && noAuth
  const [authMethod, setAuthMethod] = useState<"password" | "apikey">(() =>
    forceApiKey ? "apikey" : "password"
  )
  const [secret, setSecret] = useState("")
  const [confirmSecret, setConfirmSecret] = useState("")
  const [setupKey, setSetupKey] = useState("")
  const [showSecret, setShowSecret] = useState(false)
  const [showForgotHelp, setShowForgotHelp] = useState(false)
  const [recoverOs, setRecoverOs] = useState<"unix" | "win">(detectInitialOs)
  const [copiedCmd, setCopiedCmd] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")

  const usingApiKey = forceApiKey || authMethod === "apikey"

  const switchMethod = (next: "password" | "apikey") => {
    if (next === authMethod) return
    setAuthMethod(next)
    setSecret("")
    setConfirmSecret("")
    setError("")
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError("")
    const val = secret.trim()
    if (mode === "setup" && !usingApiKey) {
      if (val.length < 4) {
        setError(tr("auth_pw_too_short"))
        return
      }
      if (val !== confirmSecret.trim()) {
        setError(tr("auth_pw_mismatch"))
        return
      }
      setBusy(true)
      try {
        await onSetup(val, setupKey.trim())
      } catch (err) {
        setError(err instanceof Error ? err.message : tr("auth_verify_failed"))
      } finally {
        setBusy(false)
      }
      return
    }

    if (!val) return
    setBusy(true)
    try {
      await onLogin(val)
    } catch (err) {
      const status = (err as { status?: number } | null)?.status
      if (usingApiKey && status === 401) {
        setError(tr("auth_wrong_api_key"))
      } else {
        setError(err instanceof Error ? err.message : tr(usingApiKey ? "auth_wrong_api_key" : "auth_wrong_secret"))
      }
    } finally {
      setBusy(false)
    }
  }

  const handleSkip = async () => {
    setError("")
    setBusy(true)
    try {
      await onSkipSetup(setupKey.trim())
    } catch (err) {
      setError(err instanceof Error ? err.message : tr("auth_verify_failed"))
    } finally {
      setBusy(false)
    }
  }

  const loginHint = forceApiKey ? tr("auth_card_hint_remote_no_auth") : tr("auth_card_hint")
  const isSetupForm = mode === "setup" && !usingApiKey

  return (
    <div className="relative flex min-h-screen flex-col items-center justify-center bg-background p-4 text-foreground">
      <div className="fixed top-4 right-4 flex items-center gap-2">
        <Select value={lang} onValueChange={(v) => onLangChange(v as Lang)}>
          <SelectTrigger size="sm" className="w-[74px]" data-testid="lang-select">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="vi">VI</SelectItem>
            <SelectItem value="en">EN</SelectItem>
          </SelectContent>
        </Select>
        <Button type="button" variant="outline" size="icon" onClick={onToggleTheme} aria-label="Theme">
          {theme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />}
        </Button>
      </div>

      <Card className="w-full max-w-sm shadow-lg" data-testid="admin-auth-card">
        <CardHeader className="space-y-3 pb-2">
          <div className="flex items-center gap-2.5">
            <span className="flex size-8 items-center justify-center rounded-lg bg-primary text-primary-foreground text-sm font-bold">
              M
            </span>
            <span className="text-base font-semibold tracking-tight">muse2api</span>
          </div>
          <CardTitle className="flex items-center gap-1.5 text-base">
            {usingApiKey ? (
              <KeyRound className="size-4 text-muted-foreground" />
            ) : (
              <Lock className="size-4 text-muted-foreground" />
            )}
            <span>{isSetupForm ? tr("auth_setup_title") : tr("auth_card_title")}</span>
            <InfoHint text={isSetupForm ? tr("auth_setup_hint") : loginHint} />
          </CardTitle>

          {!forceApiKey && (
            <div className="grid grid-cols-2 gap-1 rounded-lg border bg-muted/40 p-1 text-xs">
              <button
                type="button"
                onClick={() => switchMethod("password")}
                data-testid="auth-method-password"
                className={`inline-flex items-center justify-center gap-1.5 rounded-md px-2.5 py-1.5 font-medium transition-colors cursor-pointer ${
                  !usingApiKey
                    ? "bg-background text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                <Lock className="size-3.5" />
                <span>{mode === "setup" ? tr("auth_method_setup") : tr("auth_method_password")}</span>
              </button>
              <button
                type="button"
                onClick={() => switchMethod("apikey")}
                data-testid="auth-method-apikey"
                className={`inline-flex items-center justify-center gap-1.5 rounded-md px-2.5 py-1.5 font-medium transition-colors cursor-pointer ${
                  usingApiKey
                    ? "bg-background text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                <KeyRound className="size-3.5" />
                <span>{tr("auth_method_api_key")}</span>
              </button>
            </div>
          )}
        </CardHeader>

        <CardContent>
          <form onSubmit={(e) => void handleSubmit(e)} className="grid gap-3.5">
            <div className="grid gap-1.5">
              <Label htmlFor="admin-auth-secret">
                {usingApiKey
                  ? tr("auth_api_key_label")
                  : isSetupForm
                    ? tr("auth_new_pin_label")
                    : tr("auth_pin_label")}
              </Label>
              <div className="relative">
                <Input
                  id="admin-auth-secret"
                  type={showSecret ? "text" : "password"}
                  value={secret}
                  onChange={(e) => {
                    setSecret(e.target.value)
                    setError("")
                  }}
                  placeholder={usingApiKey ? tr("auth_placeholder") : tr("auth_pin_placeholder")}
                  className={usingApiKey ? "pr-9 font-mono text-xs" : "pr-9"}
                  autoComplete={usingApiKey ? "off" : isSetupForm ? "new-password" : "current-password"}
                  autoFocus
                  data-testid="auth-secret-input"
                />
                <button
                  type="button"
                  onClick={() => setShowSecret((v) => !v)}
                  className="absolute top-1/2 right-2.5 -translate-y-1/2 text-muted-foreground hover:text-foreground cursor-pointer"
                  aria-label={showSecret ? tr("btn_hide") : tr("btn_show")}
                >
                  {showSecret ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
              {usingApiKey && (
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {tr("auth_api_key_login_hint")}
                </p>
              )}
            </div>

            {isSetupForm && (
              <div className="grid gap-1.5">
                <Label htmlFor="admin-auth-confirm">{tr("auth_confirm_pin_label")}</Label>
                <Input
                  id="admin-auth-confirm"
                  type={showSecret ? "text" : "password"}
                  value={confirmSecret}
                  onChange={(e) => {
                    setConfirmSecret(e.target.value)
                    setError("")
                  }}
                  placeholder={tr("auth_pin_placeholder")}
                  autoComplete="new-password"
                  data-testid="auth-confirm-input"
                />
              </div>
            )}

            {isSetupForm && setupNeedsKey && (
              <div className="grid gap-1.5">
                <Label htmlFor="admin-setup-key">{tr("label_api_key")}</Label>
                <Input
                  id="admin-setup-key"
                  type="password"
                  value={setupKey}
                  onChange={(e) => {
                    setSetupKey(e.target.value)
                    setError("")
                  }}
                  placeholder={tr("auth_placeholder")}
                  className="font-mono text-xs"
                  autoComplete="off"
                />
              </div>
            )}

            {error && (
              <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-500">
                {error}
              </div>
            )}

            <Button
              type="submit"
              className="w-full"
              disabled={busy || !secret.trim() || (isSetupForm && !confirmSecret.trim())}
              data-testid="auth-submit-btn"
            >
              {busy && <Loader2 className="size-4 animate-spin" />}
              {usingApiKey
                ? tr("auth_login_api_key_btn")
                : isSetupForm
                  ? tr("auth_setup_btn")
                  : tr("auth_login_btn")}
            </Button>

            {isSetupForm && !setupNeedsKey && (
              <div className="grid gap-1.5 pt-1 border-t">
                <Button
                  type="button"
                  variant="outline"
                  className="w-full"
                  disabled={busy}
                  onClick={() => void handleSkip()}
                  data-testid="auth-skip-setup-btn"
                >
                  {tr("auth_skip_setup_btn")}
                </Button>
                <p className="text-[11px] text-muted-foreground leading-relaxed text-center">
                  {tr("auth_skip_setup_hint")}
                </p>
              </div>
            )}

            {(mode === "login" || usingApiKey) && (
              <div className="grid gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setShowForgotHelp((v) => !v)}
                  className="inline-flex items-center justify-center gap-1.5 text-xs text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                  data-testid="auth-forgot-toggle"
                >
                  <HelpCircle className="size-3.5" />
                  <span>{tr("auth_forgot_toggle")}</span>
                </button>
                {showForgotHelp && (
                  <div
                    className="grid gap-2 rounded-lg border bg-muted/35 p-3 text-[11px] leading-relaxed text-muted-foreground"
                    data-testid="auth-forgot-help"
                  >
                    <p>{tr("auth_forgot_cmd_hint")}</p>
                    <div className="flex items-center justify-between gap-2">
                      <div className="inline-flex rounded-md border bg-background p-0.5 text-[10px]">
                        <button
                          type="button"
                          onClick={() => setRecoverOs("unix")}
                          className={`rounded px-2 py-0.5 cursor-pointer transition-colors ${
                            recoverOs === "unix"
                              ? "bg-primary text-primary-foreground font-medium"
                              : "text-muted-foreground hover:text-foreground"
                          }`}
                        >
                          macOS / Linux
                        </button>
                        <button
                          type="button"
                          onClick={() => setRecoverOs("win")}
                          className={`rounded px-2 py-0.5 cursor-pointer transition-colors ${
                            recoverOs === "win"
                              ? "bg-primary text-primary-foreground font-medium"
                              : "text-muted-foreground hover:text-foreground"
                          }`}
                        >
                          Windows
                        </button>
                      </div>
                      <Button
                        type="button"
                        size="xs"
                        variant="outline"
                        className="h-6 gap-1 px-2 text-[10px]"
                        onClick={() => {
                          const cmd = recoverOs === "win" ? RECOVER_CMD_WIN : RECOVER_CMD_UNIX
                          void copyToClipboard(cmd)
                            .then(() => {
                              setCopiedCmd(true)
                              toast.success(tr("toast_copied"))
                              window.setTimeout(() => setCopiedCmd(false), 1800)
                            })
                            .catch(() => toast.error(tr("toast_copy_fail")))
                        }}
                        data-testid="auth-forgot-copy-btn"
                      >
                        {copiedCmd ? <Check className="size-3" /> : <Copy className="size-3" />}
                        <span>{tr("btn_copy")}</span>
                      </Button>
                    </div>
                    <pre className="overflow-x-auto rounded border bg-background px-2.5 py-2 font-mono text-[10px] leading-snug text-foreground select-all whitespace-pre-wrap break-all">
                      {recoverOs === "win" ? RECOVER_CMD_WIN : RECOVER_CMD_UNIX}
                    </pre>
                    <p>{tr("auth_forgot_step1")}</p>
                    <p>{tr("auth_forgot_step2")}</p>
                  </div>
                )}
              </div>
            )}
          </form>
        </CardContent>
      </Card>
    </div>
  )
}

import { useState } from "react"
import { Eye, EyeOff, Loader2, Lock, Moon, Sun } from "lucide-react"
import { InfoHint } from "@/components/InfoHint"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import type { TextKey } from "@/lib/i18n"
import type { Lang } from "@/lib/types"

interface AdminAuthScreenProps {
  mode: "setup" | "login"
  setupNeedsKey: boolean
  lang: Lang
  theme: "dark" | "light"
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onLangChange: (lang: Lang) => void
  onToggleTheme: () => void
  onSetup: (password: string, apiKey: string) => Promise<void>
  onLogin: (secret: string) => Promise<void>
}

export function AdminAuthScreen({
  mode,
  setupNeedsKey,
  lang,
  theme,
  tr,
  onLangChange,
  onToggleTheme,
  onSetup,
  onLogin,
}: AdminAuthScreenProps) {
  const [secret, setSecret] = useState("")
  const [confirmSecret, setConfirmSecret] = useState("")
  const [setupKey, setSetupKey] = useState("")
  const [showSecret, setShowSecret] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError("")
    const val = secret.trim()
    if (mode === "setup") {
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
      setError(err instanceof Error ? err.message : tr("auth_wrong_secret"))
    } finally {
      setBusy(false)
    }
  }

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
            <SelectItem value="zh">ZH</SelectItem>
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
            <Lock className="size-4 text-muted-foreground" />
            <span>{mode === "setup" ? tr("auth_setup_title") : tr("auth_card_title")}</span>
            <InfoHint text={mode === "setup" ? tr("auth_setup_hint") : tr("auth_card_hint")} />
          </CardTitle>
        </CardHeader>

        <CardContent>
          <form onSubmit={(e) => void handleSubmit(e)} className="grid gap-3.5">
            <div className="grid gap-1.5">
              <Label htmlFor="admin-auth-secret">
                {mode === "setup" ? tr("auth_new_pin_label") : tr("auth_pin_label")}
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
                  placeholder={tr("auth_pin_placeholder")}
                  className="pr-9"
                  autoComplete={mode === "setup" ? "new-password" : "current-password"}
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
            </div>

            {mode === "setup" && (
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

            {mode === "setup" && setupNeedsKey && (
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
              disabled={busy || !secret.trim() || (mode === "setup" && !confirmSecret.trim())}
              data-testid="auth-submit-btn"
            >
              {busy && <Loader2 className="size-4 animate-spin" />}
              {mode === "setup" ? tr("auth_setup_btn") : tr("auth_login_btn")}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}

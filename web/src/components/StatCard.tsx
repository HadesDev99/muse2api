import type { LucideIcon } from "lucide-react"
import { cn } from "@/lib/utils"

interface StatCardProps {
  label: string
  value: number | string
  icon: LucideIcon
  tone?: "default" | "success" | "danger" | "warning" | "info" | "purple"
}

const TONE_ICON: Record<NonNullable<StatCardProps["tone"]>, string> = {
  default: "text-muted-foreground bg-muted",
  success: "text-emerald-600 dark:text-emerald-400 bg-emerald-500/12",
  danger: "text-red-600 dark:text-red-400 bg-red-500/12",
  warning: "text-amber-600 dark:text-amber-400 bg-amber-500/12",
  info: "text-blue-600 dark:text-blue-400 bg-blue-500/12",
  purple: "text-violet-600 dark:text-violet-400 bg-violet-500/12",
}

export function StatCard({ label, value, icon: Icon, tone = "default" }: StatCardProps) {
  return (
    <div className="flex items-center gap-3 rounded-xl border bg-card px-4 py-3 shadow-xs">
      <div className={cn("flex size-9 shrink-0 items-center justify-center rounded-lg", TONE_ICON[tone])}>
        <Icon className="size-4" />
      </div>
      <div className="min-w-0">
        <div className="text-[11px] font-medium text-muted-foreground truncate">{label}</div>
        <div className="text-xl font-semibold tracking-tight tabular-nums leading-tight mt-0.5">{value}</div>
      </div>
    </div>
  )
}

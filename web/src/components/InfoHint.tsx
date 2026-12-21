import { useState } from "react"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"

interface InfoHintProps {
  text: string
  className?: string
  side?: "top" | "right" | "bottom" | "left"
}

export function InfoHint({ text, className, side = "top" }: InfoHintProps) {
  const [open, setOpen] = useState(false)

  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger asChild>
        <button
          type="button"
          onClick={(e) => {
            e.preventDefault()
            e.stopPropagation()
            setOpen((v) => !v)
          }}
          aria-label={text}
          className={cn(
            "inline-flex size-4 shrink-0 items-center justify-center rounded-full border border-border bg-muted/70 text-[10px] leading-none font-bold text-muted-foreground transition-colors hover:border-foreground/35 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring cursor-pointer",
            className
          )}
        >
          !
        </button>
      </TooltipTrigger>
      <TooltipContent side={side}>{text}</TooltipContent>
    </Tooltip>
  )
}

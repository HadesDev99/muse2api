import * as React from "react"
import { cva, type VariantProps } from "class-variance-authority"

import { cn } from "@/lib/utils"

const badgeVariants = cva(
  "inline-flex items-center justify-center rounded-md border px-2 py-0.5 text-xs font-medium w-fit whitespace-nowrap shrink-0 gap-1 transition-[color,box-shadow]",
  {
    variants: {
      variant: {
        default: "border-transparent bg-primary text-primary-foreground",
        secondary: "border-transparent bg-secondary text-secondary-foreground",
        destructive: "bg-red-500/12 text-red-600 dark:text-red-400 border-red-500/25",
        outline: "text-foreground border-border",
        success: "bg-emerald-500/12 text-emerald-700 dark:text-emerald-400 border-emerald-500/25",
        warning: "bg-amber-500/12 text-amber-700 dark:text-amber-400 border-amber-500/25",
        info: "bg-blue-500/12 text-blue-700 dark:text-blue-400 border-blue-500/25",
        purple: "bg-violet-500/12 text-violet-700 dark:text-violet-400 border-violet-500/25",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
)

function Badge({
  className,
  variant,
  ...props
}: React.ComponentProps<"span"> & VariantProps<typeof badgeVariants>) {
  return (
    <span
      data-slot="badge"
      className={cn(badgeVariants({ variant }), className)}
      {...props}
    />
  )
}

export { Badge, badgeVariants }

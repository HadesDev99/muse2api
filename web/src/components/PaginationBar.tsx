import { ChevronLeft, ChevronRight } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"

interface PaginationBarProps {
  total: number
  allTotal: number
  hasFilter: boolean
  page: number
  pageSize: number
  pageSizes: number[]
  onPageChange: (page: number) => void
  onPageSizeChange: (size: number) => void
  formatTotal: (shown: number, total: number, filtered: boolean) => string
  formatPerPage: (n: number) => string
}

export function PaginationBar({
  total,
  allTotal,
  hasFilter,
  page,
  pageSize,
  pageSizes,
  onPageChange,
  onPageSizeChange,
  formatTotal,
  formatPerPage,
}: PaginationBarProps) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const winStart = Math.max(1, Math.min(page - 2, pages - 4))
  const winEnd = Math.min(pages, winStart + 4)
  const nums: number[] = []
  for (let p = winStart; p <= winEnd; p++) nums.push(p)

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 pt-1 text-xs text-muted-foreground">
      <div className="tabular-nums">{formatTotal(total, allTotal, hasFilter)}</div>
      <div className="flex items-center gap-2">
        {pages > 1 && (
          <div className="flex items-center gap-1">
            <Button
              type="button"
              variant="outline"
              size="icon-xs"
              disabled={page <= 1}
              onClick={() => onPageChange(page - 1)}
              aria-label="Prev"
            >
              <ChevronLeft className="size-3.5" />
            </Button>
            {winStart > 1 && (
              <>
                <Button type="button" variant="outline" size="xs" onClick={() => onPageChange(1)}>
                  1
                </Button>
                {winStart > 2 && <span className="px-1">...</span>}
              </>
            )}
            {nums.map((p) => (
              <Button
                key={p}
                type="button"
                variant={p === page ? "default" : "outline"}
                size="xs"
                onClick={() => onPageChange(p)}
                className="min-w-7 tabular-nums"
              >
                {p}
              </Button>
            ))}
            {winEnd < pages && (
              <>
                {winEnd < pages - 1 && <span className="px-1">...</span>}
                <Button type="button" variant="outline" size="xs" onClick={() => onPageChange(pages)}>
                  {pages}
                </Button>
              </>
            )}
            <Button
              type="button"
              variant="outline"
              size="icon-xs"
              disabled={page >= pages}
              onClick={() => onPageChange(page + 1)}
              aria-label="Next"
            >
              <ChevronRight className="size-3.5" />
            </Button>
          </div>
        )}
        <Select value={String(pageSize)} onValueChange={(v) => onPageSizeChange(Number(v))}>
          <SelectTrigger size="sm" className="h-7 text-xs w-auto min-w-[92px]">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {pageSizes.map((s) => (
              <SelectItem key={s} value={String(s)}>
                {formatPerPage(s)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
    </div>
  )
}

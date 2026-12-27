import { useCallback, useEffect, useMemo, useState } from "react"
import { BookOpenText, Check, ChevronDown, ChevronRight, Copy, ExternalLink, RotateCcw, Terminal, Wrench } from "lucide-react"
import { toast } from "sonner"
import rawSkillMd from "@skills/muse2api/SKILL.md?raw"
import { InfoHint } from "@/components/InfoHint"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import type { ApiFn } from "@/lib/api"
import type { TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { CliToolsResponse } from "@/lib/types"
import { copyToClipboard } from "@/lib/utils"

interface DocsTabProps {
  baseUrl: string
  toolProtocolEnabled?: boolean
  repoUrl?: string
  repoRef?: string
  api?: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
}

function extractGithubSlug(repoUrl?: string): string {
  const m = (repoUrl || "").match(/github\.com\/([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+?)(?:\.git|\/|$)/i)
  return m ? m[1] : "HadesDev99/muse2api"
}

export function DocsTab({
  baseUrl,
  toolProtocolEnabled = false,
  repoUrl,
  repoRef,
  api,
  tr,
}: DocsTabProps) {
  const [exampleTab, setExampleTab] = usePersistedState<string>(
    "muse2api_docs_tab",
    "chat",
    (v): v is string => typeof v === "string" && ["chat", "tools", "image", "video", "python"].includes(v)
  )
  const [previewOpen, setPreviewOpen] = usePersistedState<boolean>(
    "muse2api_docs_preview_open",
    false,
    (v): v is boolean => typeof v === "boolean"
  )
  const [cliModel, setCliModel] = useState("muse-spark")
  const [cliData, setCliData] = useState<CliToolsResponse | null>(null)
  const [cliBusy, setCliBusy] = useState<Record<string, boolean>>({})

  const loadCliTools = useCallback(async (mdl: string) => {
    if (!api) return
    try {
      const res = await api<CliToolsResponse>(`/admin/cli-tools?model=${encodeURIComponent(mdl)}`)
      setCliData(res)
    } catch {
      // Keep Docs tab resilient even if cli-tools endpoint is unavailable
    }
  }, [api])

  useEffect(() => {
    void loadCliTools(cliModel)
  }, [loadCliTools, cliModel])

  const handleCliApply = async (id: string, name: string) => {
    if (!api) return
    setCliBusy((prev) => ({ ...prev, [id]: true }))
    try {
      await api(`/admin/cli-tools/${encodeURIComponent(id)}/apply`, {
        method: "POST",
        body: { model: cliModel, include_mcp: true },
      })
      toast.success(tr("docs_cli_applied", { name }))
      await loadCliTools(cliModel)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setCliBusy((prev) => ({ ...prev, [id]: false }))
    }
  }

  const handleCliRestore = async (id: string, name: string) => {
    if (!api) return
    setCliBusy((prev) => ({ ...prev, [id]: true }))
    try {
      await api(`/admin/cli-tools/${encodeURIComponent(id)}/restore`, { method: "POST" })
      toast.success(tr("docs_cli_restored", { name }))
      await loadCliTools(cliModel)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setCliBusy((prev) => ({ ...prev, [id]: false }))
    }
  }
  const effectiveBase = (baseUrl || `${window.location.origin}/v1`).replace(/\/v1\/?$/, "")

  const slug = extractGithubSlug(repoUrl)
  const ref = (repoRef || "main").trim() || "main"
  const rawSkillUrl = `https://raw.githubusercontent.com/${slug}/${ref}/skills/muse2api/SKILL.md`
  const githubSkillUrl = `https://github.com/${slug}/blob/${ref}/skills/muse2api/SKILL.md`
  const curlInstallCmd = `mkdir -p ~/.claude/skills/muse2api && curl -fsSL ${rawSkillUrl} -o ~/.claude/skills/muse2api/SKILL.md`
  const curlRawCmd = `curl -fsSL ${rawSkillUrl}`

  const fullDocsMd = useMemo(
    () => rawSkillMd.replaceAll("http://127.0.0.1:18610", effectiveBase),
    [effectiveBase]
  )

  const snippets: Record<string, string> = {
    chat: `curl -X POST "${effectiveBase}/v1/chat/completions" \\
  -H "Authorization: Bearer $MUSE2API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"muse-spark","stream":true,"messages":[{"role":"user","content":"Hello"}]}'`,
    tools: `curl -X POST "${effectiveBase}/v1/chat/completions" \\
  -H "Authorization: Bearer $MUSE2API_KEY" \\
  -H "X-Muse2api-Tool-Protocol: 1" \\
  -H "Content-Type: application/json" \\
  -d '{
    "model": "muse-spark",
    "messages": [{"role": "user", "content": "Weather in Tokyo?"}],
    "tools": [{
      "type": "function",
      "function": {
        "name": "get_weather",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
      }
    }]
  }'`,
    image: `curl -X POST "${effectiveBase}/v1/images/generations" \\
  -H "Authorization: Bearer $MUSE2API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"muse-image-2.0","prompt":"A Shiba Inu astronaut","size":"1:1","response_format":"url"}'`,
    video: `# 1. Create video task
curl -X POST "${effectiveBase}/v1/videos" \\
  -H "Authorization: Bearer $MUSE2API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"muse-video-2.0","prompt":"Orange kitten on sunny grass","duration":5,"size":"16:9"}'

# 2. Poll result
curl "${effectiveBase}/v1/videos/<task_id>" \\
  -H "Authorization: Bearer $MUSE2API_KEY"`,
    python: `from openai import OpenAI

client = OpenAI(base_url="${effectiveBase}/v1", api_key="m2a_...")

img = client.images.generate(
    model="muse-image-2.0",
    prompt="A Shiba Inu astronaut",
)
print(img.data[0].url)`,
  }

  const copy = (text: string) => {
    void copyToClipboard(text)
      .then(() => toast.success(tr("toast_copied")))
      .catch(() => toast.error(tr("toast_copy_fail")))
  }

  return (
    <div className="flex flex-col gap-4">
      <Card data-testid="docs-skill-card">
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <CardTitle className="flex items-center gap-2">
              <BookOpenText className="size-4 text-muted-foreground shrink-0" />
              <span>{tr("docs_skill_title")}</span>
            </CardTitle>
            <Badge variant="secondary" className="font-mono font-normal">
              SKILL.md
            </Badge>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              type="button"
              size="sm"
              onClick={() => copy(fullDocsMd)}
              data-testid="docs-copy-full"
            >
              <Copy className="size-3.5" />
              {tr("docs_btn_copy_full")}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setPreviewOpen((v) => !v)}
              data-testid="docs-preview-toggle"
            >
              {previewOpen ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
              {previewOpen ? tr("docs_btn_hide_preview") : tr("docs_btn_preview")}
            </Button>
            <Button variant="outline" size="sm" asChild>
              <a href={githubSkillUrl} target="_blank" rel="noopener noreferrer">
                <ExternalLink className="size-3.5" />
                {tr("docs_btn_open_github")}
              </a>
            </Button>
          </div>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <p className="text-xs text-muted-foreground leading-relaxed">
            {tr("docs_skill_desc")}
          </p>

          <div className="grid grid-cols-1 gap-2.5">
            <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground mb-0.5">
                  <Terminal className="size-3 shrink-0" />
                  <span>{tr("docs_curl_install_label")}</span>
                </div>
                <div className="font-mono text-xs truncate" title={curlInstallCmd}>
                  {curlInstallCmd}
                </div>
              </div>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => copy(curlInstallCmd)}
                data-testid="docs-copy-curl-install"
              >
                <Copy className="size-3" />
                {tr("btn_copy")}
              </Button>
            </div>

            <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground mb-0.5">
                  <Terminal className="size-3 shrink-0" />
                  <span>{tr("docs_curl_raw_label")}</span>
                </div>
                <div className="font-mono text-xs truncate" title={curlRawCmd}>
                  {curlRawCmd}
                </div>
              </div>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => copy(curlRawCmd)}
                data-testid="docs-copy-curl-raw"
              >
                <Copy className="size-3" />
                {tr("btn_copy")}
              </Button>
            </div>
          </div>

          {previewOpen && (
            <pre
              data-testid="docs-full-preview"
              className="max-h-[460px] overflow-auto rounded-lg border bg-muted/35 p-3.5 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words"
            >
              {fullDocsMd}
            </pre>
          )}
        </CardContent>
      </Card>

      {cliData && Array.isArray(cliData.tools) && cliData.tools.length > 0 && (
        <Card data-testid="docs-cli-tools-card">
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-2 min-w-0">
              <CardTitle className="flex items-center gap-2">
                <Wrench className="size-4 text-muted-foreground shrink-0" />
                <span>{tr("docs_cli_title")}</span>
              </CardTitle>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground whitespace-nowrap">{tr("docs_cli_model")}</span>
              <Select value={cliModel} onValueChange={setCliModel}>
                <SelectTrigger className="h-8 w-[148px] text-xs font-mono">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="muse-spark">muse-spark</SelectItem>
                  <SelectItem value="muse-image-2.0">muse-image-2.0</SelectItem>
                  <SelectItem value="muse-image">muse-image</SelectItem>
                  <SelectItem value="muse-video-2.0">muse-video-2.0</SelectItem>
                  <SelectItem value="muse-video">muse-video</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <p className="text-xs text-muted-foreground leading-relaxed">
              {cliData.local_supported ? tr("docs_cli_desc") : tr("docs_cli_docker_note")}
            </p>
            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
              {cliData.tools.map((tool) => (
                <div
                  key={tool.id}
                  data-testid={`cli-tool-card-${tool.id}`}
                  className="flex flex-col justify-between gap-2.5 rounded-lg border bg-muted/20 p-3"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="text-xs font-medium">{tool.name}</div>
                      <div className="font-mono text-[11px] text-muted-foreground truncate">{tool.protocol}</div>
                    </div>
                    <div className="flex flex-wrap items-center gap-1 shrink-0">
                      {tool.connected && (
                        <Badge variant="success" className="text-[10px]">
                          <Check className="size-2.5 mr-0.5" />
                          {tr("docs_cli_connected")}
                        </Badge>
                      )}
                      {tool.installed && !tool.connected && (
                        <Badge variant="secondary" className="text-[10px]">
                          {tr("docs_cli_installed")}
                        </Badge>
                      )}
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {cliData.local_supported && (
                      <Button
                        type="button"
                        size="xs"
                        disabled={Boolean(cliBusy[tool.id])}
                        onClick={() => void handleCliApply(tool.id, tool.name)}
                        data-testid={`btn-cli-apply-${tool.id}`}
                      >
                        {tr("docs_cli_apply")}
                      </Button>
                    )}
                    {cliData.local_supported && tool.has_backup && (
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        disabled={Boolean(cliBusy[tool.id])}
                        onClick={() => void handleCliRestore(tool.id, tool.name)}
                        data-testid={`btn-cli-restore-${tool.id}`}
                      >
                        <RotateCcw className="size-3" />
                        {tr("docs_cli_restore")}
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => copy(tool.snippet)}
                      data-testid={`btn-cli-copy-${tool.id}`}
                    >
                      <Copy className="size-3" />
                      {tr("docs_cli_copy_cfg")}
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>{tr("docs_quick")}</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3 text-xs">
            <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2">
              <div className="min-w-0">
                <div className="text-[11px] text-muted-foreground">{tr("label_base_url")}</div>
                <div className="font-mono truncate">{`${effectiveBase}/v1`}</div>
              </div>
              <Button type="button" variant="ghost" size="icon-xs" onClick={() => copy(`${effectiveBase}/v1`)}>
                <Copy className="size-3.5" />
              </Button>
            </div>
            <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2">
              <div className="min-w-0">
                <div className="text-[11px] text-muted-foreground">{tr("docs_auth_header")}</div>
                <div className="font-mono truncate">Authorization: Bearer &lt;MUSE2API_KEY&gt;</div>
              </div>
              <Button type="button" variant="ghost" size="icon-xs" onClick={() => copy("Authorization: Bearer ")}>
                <Copy className="size-3.5" />
              </Button>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-1.5">
              <span>{tr("docs_models")}</span>
              <InfoHint text={tr("docs_model_hint")} />
            </CardTitle>
          </CardHeader>
          <CardContent className="px-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Model</TableHead>
                  <TableHead>Endpoint</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                <TableRow>
                  <TableCell className="font-mono font-medium whitespace-nowrap">muse-spark</TableCell>
                  <TableCell className="font-mono text-[11px] text-muted-foreground">
                    POST /v1/chat/completions, /v1/responses, /v1/messages
                  </TableCell>
                </TableRow>
                <TableRow>
                  <TableCell className="font-mono font-medium whitespace-nowrap">muse-image-2.0, muse-image</TableCell>
                  <TableCell className="font-mono text-[11px] text-muted-foreground">
                    POST /v1/images/generations, /v1/images/edits, /v1/images/tasks
                  </TableCell>
                </TableRow>
                <TableRow>
                  <TableCell className="font-mono font-medium whitespace-nowrap">muse-video-2.0, muse-video</TableCell>
                  <TableCell className="font-mono text-[11px] text-muted-foreground">
                    POST /v1/videos, GET /v1/videos/{"{id}"}
                  </TableCell>
                </TableRow>
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader className="flex-row items-center justify-between gap-2">
          <CardTitle>{tr("docs_examples")}</CardTitle>
          <Button type="button" variant="outline" size="xs" onClick={() => copy(snippets[exampleTab] || snippets.chat)}>
            <Copy className="size-3" />
            {tr("btn_copy")}
          </Button>
        </CardHeader>
        <CardContent>
          <Tabs value={exampleTab} onValueChange={setExampleTab}>
            <TabsList className="flex-wrap">
              <TabsTrigger value="chat">Chat</TabsTrigger>
              <TabsTrigger value="tools">Tool Call</TabsTrigger>
              <TabsTrigger value="image">Image</TabsTrigger>
              <TabsTrigger value="video">Video</TabsTrigger>
              <TabsTrigger value="python">Python</TabsTrigger>
            </TabsList>
            {Object.entries(snippets).map(([key, code]) => (
              <TabsContent key={key} value={key}>
                <pre className="overflow-x-auto rounded-lg border bg-muted/35 p-3.5 font-mono text-xs leading-relaxed">
                  {code}
                </pre>
              </TabsContent>
            ))}
          </Tabs>
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>{tr("docs_compat")}</CardTitle>
          </CardHeader>
          <CardContent className="px-0">
            <Table>
              <TableBody>
                {[
                  ["Chat / Streaming SSE", "POST /v1/chat/completions", true, false],
                  ["OpenAI Responses (Codex)", "POST /v1/responses, /compact", true, false],
                  ["Anthropic Messages (Claude)", "POST /v1/messages, /count_tokens", true, false],
                  ["Gemini Native API", "GET/POST /v1beta/models", true, false],
                  ["Image Generation", "POST /v1/images/generations", true, false],
                  ["Video Async", "POST /v1/videos", true, false],
                  ["MCP Server", "POST /mcp", true, false],
                  ["Tool Calling (Agent)", "tool_calls / function_call / tool_use", toolProtocolEnabled, true],
                ].map(([label, ep, ok, hasHint]) => (
                  <TableRow key={String(label)}>
                    <TableCell className="font-medium">
                      <div className="flex items-center gap-1.5">
                        <span>{String(label)}</span>
                        {Boolean(hasHint) && <InfoHint text={tr("docs_tool_calls_hint")} />}
                      </div>
                    </TableCell>
                    <TableCell className="font-mono text-[11px] text-muted-foreground">{String(ep)}</TableCell>
                    <TableCell className="text-right">
                      <Badge variant={ok ? "success" : "warning"}>
                        {ok ? tr("docs_supported") : tr("docs_opt_in")}
                      </Badge>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>{tr("docs_admin_api")}</CardTitle>
          </CardHeader>
          <CardContent className="px-0">
            <Table>
              <TableBody>
                {[
                  ["GET", "/admin/status"],
                  ["GET, PUT", "/admin/runtime-settings"],
                  ["GET, POST", "/admin/accounts"],
                  ["PATCH, DELETE", "/admin/accounts/{id}"],
                  ["POST", "/admin/accounts/{id}/test"],
                  ["POST", "/admin/accounts/{id}/quota"],
                  ["GET, POST", "/admin/proxies"],
                  ["GET", "/admin/tasks"],
                  ["GET, POST", "/admin/media"],
                ].map(([method, path]) => (
                  <TableRow key={path}>
                    <TableCell className="font-mono text-[11px] font-medium w-28">{method}</TableCell>
                    <TableCell className="font-mono text-[11px] text-muted-foreground">{path}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}

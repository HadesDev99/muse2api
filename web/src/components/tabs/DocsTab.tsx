import { Copy } from "lucide-react"
import { toast } from "sonner"
import { InfoHint } from "@/components/InfoHint"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import type { TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import { copyToClipboard } from "@/lib/utils"

interface DocsTabProps {
  baseUrl: string
  toolProtocolEnabled?: boolean
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
}

export function DocsTab({ baseUrl, toolProtocolEnabled = false, tr }: DocsTabProps) {
  const [exampleTab, setExampleTab] = usePersistedState<string>(
    "muse2api_docs_tab",
    "chat",
    (v): v is string => typeof v === "string" && ["chat", "tools", "image", "video", "python"].includes(v)
  )
  const effectiveBase = (baseUrl || `${window.location.origin}/v1`).replace(/\/v1\/?$/, "")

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
  -d '{"model":"muse-image","prompt":"A Shiba Inu astronaut","size":"1:1","response_format":"url"}'`,
    video: `# 1. Create video task
curl -X POST "${effectiveBase}/v1/videos" \\
  -H "Authorization: Bearer $MUSE2API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"muse-video","prompt":"Orange kitten on sunny grass","duration":5,"size":"16:9"}'

# 2. Poll result
curl "${effectiveBase}/v1/videos/<task_id>" \\
  -H "Authorization: Bearer $MUSE2API_KEY"`,
    python: `from openai import OpenAI

client = OpenAI(base_url="${effectiveBase}/v1", api_key="m2a_...")

img = client.images.generate(
    model="muse-image",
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
                  <TableCell className="font-mono font-medium whitespace-nowrap">muse-image</TableCell>
                  <TableCell className="font-mono text-[11px] text-muted-foreground">
                    POST /v1/images/generations, /v1/images/edits, /v1/images/tasks
                  </TableCell>
                </TableRow>
                <TableRow>
                  <TableCell className="font-mono font-medium whitespace-nowrap">muse-video</TableCell>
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
                  ["Anthropic Messages", "POST /v1/messages", true, false],
                  ["Image Generation", "POST /v1/images/generations", true, false],
                  ["Video Async", "POST /v1/videos", true, false],
                  ["MCP Server", "POST /mcp", true, false],
                  ["Tool Calling (Agent)", "tool_calls / tool_use", toolProtocolEnabled, true],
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

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Activity, Copy, KeyRound, Plus, RefreshCw, ShieldAlert, Terminal, Trash2 } from 'lucide-react'
import { patsApi, type McpCallLogItem, type PatItem } from '@panwatch/api'
import { Input } from '@panwatch/base-ui/components/ui/input'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@panwatch/base-ui/components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@panwatch/base-ui/components/ui/tabs'
import { useConfirm } from '@panwatch/base-ui/components/ui/confirm-dialog'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { useTranslation } from 'react-i18next'
import { formatDate } from '@/i18n/format'

type ExpiryPreset = '30' | '90' | '365' | 'never'
type ClientTab = 'claude' | 'cursor' | 'http' | 'skill'

function buildMcpSnippets(endpointUrl: string, token: string) {
  const claude = `claude mcp add --transport http panwatch ${endpointUrl} --header "Authorization: Bearer ${token}"`
  const cursor = JSON.stringify(
    {
      mcpServers: {
        panwatch: {
          url: endpointUrl,
          headers: {
            Authorization: `Bearer ${token}`,
          },
        },
      },
    },
    null,
    2,
  )
  const http = JSON.stringify(
    {
      transport: 'streamable-http',
      url: endpointUrl,
      headers: {
        Authorization: `Bearer ${token}`,
      },
    },
    null,
    2,
  )
  const skill = [
    'npx skills add TNT-Likely/PanWatch --skill panwatch',
    '',
    `# MCP endpoint: ${endpointUrl}`,
    `# Header: Authorization: Bearer ${token}`,
  ].join('\n')
  return { claude, cursor, http, skill }
}

/**
 * MCP 访问令牌(PAT)管理与 AI Agent 一键接入面板。
 *
 * 令牌用于 Claude Code / Cursor / OpenClaw / Cherry Studio 等客户端连接 PanWatch 的 MCP 端点(/mcp)。
 * 默认只读(mcp:read),写权限(mcp:write)需显式开启;明文仅创建时展示一次。
 */
export default function PatSection({ className = 'lg:col-span-12' }: { className?: string }) {
  const { t } = useTranslation(['configuration', 'common'])
  const { toast } = useToast()
  const confirmAction = useConfirm()

  const [items, setItems] = useState<PatItem[]>([])
  const [loading, setLoading] = useState(false)
  const [name, setName] = useState('')
  const [allowWrite, setAllowWrite] = useState(false)
  const [expiry, setExpiry] = useState<ExpiryPreset>('90')
  const [creating, setCreating] = useState(false)
  const [newToken, setNewToken] = useState<string | null>(null)
  const [clientTab, setClientTab] = useState<ClientTab>('claude')

  const [logsOpen, setLogsOpen] = useState(false)
  const [logsLoading, setLogsLoading] = useState(false)
  const [logs, setLogs] = useState<McpCallLogItem[]>([])

  const endpointUrl = useMemo(() => {
    if (typeof window === 'undefined' || !window.location?.origin) return '/mcp'
    return `${window.location.origin}/mcp`
  }, [])

  const snippets = useMemo(
    () => (newToken ? buildMcpSnippets(endpointUrl, newToken) : null),
    [endpointUrl, newToken],
  )

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const res = await patsApi.list()
      setItems(res.items || [])
    } catch (e) {
      toast(e instanceof Error ? e.message : t('configuration:pat.loadFailed'), 'error')
    } finally {
      setLoading(false)
    }
  }, [t, toast])

  const loadLogs = useCallback(async () => {
    setLogsLoading(true)
    try {
      const res = await patsApi.logs({ limit: 20 })
      setLogs(res.items || [])
    } catch (e) {
      toast(e instanceof Error ? e.message : t('configuration:pat.logsLoadFailed'), 'error')
    } finally {
      setLogsLoading(false)
    }
  }, [t, toast])

  useEffect(() => {
    void load()
  }, [load])

  const create = async () => {
    if (!name.trim()) {
      toast(t('configuration:pat.nameRequired'), 'error')
      return
    }
    setCreating(true)
    try {
      const scopes = allowWrite ? ['mcp:read', 'mcp:write'] : ['mcp:read']
      const expiresInDays = expiry === 'never' ? null : Number(expiry)
      const res = await patsApi.create({
        name: name.trim(),
        scopes,
        expires_in_days: expiresInDays,
      })
      setNewToken(res.token)
      setName('')
      setAllowWrite(false)
      await load()
      toast(t('configuration:pat.created'), 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : t('configuration:pat.createFailed'), 'error')
    } finally {
      setCreating(false)
    }
  }

  const revoke = async (item: PatItem) => {
    const label = item.name || t('configuration:pat.unnamed')
    const confirmed = await confirmAction(
      t('configuration:pat.revokeConfirm', { name: label }),
      { destructive: true },
    )
    if (!confirmed) return
    try {
      await patsApi.revoke(item.id)
      await load()
      toast(t('configuration:pat.revoked'), 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : t('configuration:pat.revokeFailed'), 'error')
    }
  }

  const copy = (text: string) => {
    void navigator.clipboard?.writeText(text)
    toast(t('configuration:pat.copied'), 'success')
  }

  const toggleLogs = () => {
    const next = !logsOpen
    setLogsOpen(next)
    if (next) {
      void loadLogs()
    }
  }

  return (
    <section id="sec-pat" className={`card p-4 md:p-6 ${className}`}>
      <div className="flex flex-wrap items-start justify-between mb-4 gap-3">
        <div className="min-w-0 flex-1">
          <h3 className="text-[12px] md:text-[13px] font-semibold text-foreground flex items-center gap-1.5">
            <KeyRound className="w-3.5 h-3.5 shrink-0" /> {t('configuration:pat.title')}
          </h3>
          <p className="text-[11px] text-muted-foreground mt-1 break-words">
            {t('configuration:pat.descriptionBeforeEndpoint')}
            <span className="font-mono text-foreground">{endpointUrl}</span>
            {t('configuration:pat.descriptionAfterEndpoint')}
          </p>
        </div>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          className="h-8 shrink-0"
          onClick={toggleLogs}
        >
          <Activity className="w-3.5 h-3.5" />
          {logsOpen ? t('configuration:pat.logsHide') : t('configuration:pat.logsShow')}
        </Button>
      </div>

      {/* 新建令牌表单 */}
      <div className="rounded-xl border border-border/50 bg-accent/15 p-3 mb-4 space-y-3">
        <div className="flex flex-col sm:flex-row gap-2">
          <Input
            value={name}
            onChange={e => setName(e.target.value)}
            placeholder={t('configuration:pat.namePlaceholder')}
            className="sm:flex-1 sm:max-w-sm"
          />
          <div className="w-full sm:w-44">
            <Select value={expiry} onValueChange={v => setExpiry(v as ExpiryPreset)}>
              <SelectTrigger aria-label={t('configuration:pat.expiryAria')} className="h-9 text-[12px]">
                <SelectValue placeholder={t('configuration:pat.expiryLabel')} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="30">{t('configuration:pat.expiry30d')}</SelectItem>
                <SelectItem value="90">{t('configuration:pat.expiry90d')}</SelectItem>
                <SelectItem value="365">{t('configuration:pat.expiry365d')}</SelectItem>
                <SelectItem value="never">{t('configuration:pat.expiryNever')}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <Button type="button" size="sm" className="h-9 shrink-0" onClick={create} disabled={creating}>
            <Plus className="w-3.5 h-3.5" /> {t('configuration:pat.create')}
          </Button>
        </div>

        <div className="flex items-start gap-2.5 pt-1">
          <Switch
            id="pat-allow-write"
            checked={allowWrite}
            onCheckedChange={setAllowWrite}
            aria-label={t('configuration:pat.writeScopeLabel')}
          />
          <div className="min-w-0">
            <label
              htmlFor="pat-allow-write"
              className="text-[12px] font-medium text-foreground cursor-pointer flex items-center gap-1.5"
            >
              {t('configuration:pat.writeScopeLabel')}
              {allowWrite ? <ShieldAlert className="w-3.5 h-3.5 text-amber-500 shrink-0" /> : null}
            </label>
            <p className="text-[11px] text-muted-foreground mt-0.5">
              {t('configuration:pat.writeScopeHint')}
            </p>
          </div>
        </div>
      </div>

      {/* 一次性明文展示 + 一键接入配置 */}
      {newToken && snippets ? (
        <div className="mb-4 rounded-xl border border-amber-400/40 bg-amber-50/60 dark:bg-amber-950/20 p-3 space-y-3">
          <div>
            <div className="text-[11px] text-amber-700 dark:text-amber-400 mb-1.5">
              {t('configuration:pat.saveNow')}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <code className="flex-1 min-w-0 truncate rounded bg-background/80 px-2 py-1 font-mono text-[12px]">
                {newToken}
              </code>
              <Button type="button" variant="secondary" size="sm" className="h-8" onClick={() => copy(newToken)}>
                <Copy className="w-3.5 h-3.5" /> {t('common:actions.copy')}
              </Button>
              <Button type="button" variant="ghost" size="sm" className="h-8" onClick={() => setNewToken(null)}>
                {t('configuration:pat.understood')}
              </Button>
            </div>
          </div>

          <div className="pt-2 border-t border-amber-400/25">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
              <span className="text-[11px] font-medium text-foreground flex items-center gap-1.5">
                <Terminal className="w-3.5 h-3.5 shrink-0" /> {t('configuration:pat.setupTitle')}
              </span>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                className="h-7 text-[11px]"
                onClick={() => copy(snippets[clientTab])}
              >
                <Copy className="w-3 h-3" /> {t('configuration:pat.copySnippet')}
              </Button>
            </div>
            <Tabs value={clientTab} onValueChange={v => setClientTab(v as ClientTab)}>
              <TabsList>
                <TabsTrigger value="claude">{t('configuration:pat.tabClaudeCode')}</TabsTrigger>
                <TabsTrigger value="cursor">{t('configuration:pat.tabCursor')}</TabsTrigger>
                <TabsTrigger value="http">{t('configuration:pat.tabHttp')}</TabsTrigger>
                <TabsTrigger value="skill">{t('configuration:pat.tabSkill')}</TabsTrigger>
              </TabsList>
              {(['claude', 'cursor', 'http', 'skill'] as const).map(tabKey => (
                <TabsContent key={tabKey} value={tabKey} className="mt-2">
                  <pre className="rounded-lg bg-background/85 border border-border/50 p-2.5 text-[11px] font-mono text-foreground overflow-x-auto scrollbar whitespace-pre">
                    <code>{snippets[tabKey]}</code>
                  </pre>
                  {tabKey === 'skill' ? (
                    <p className="text-[11px] text-muted-foreground mt-1.5">
                      {t('configuration:pat.skillHint')}
                    </p>
                  ) : null}
                </TabsContent>
              ))}
            </Tabs>
          </div>
        </div>
      ) : null}

      {/* 令牌列表 */}
      {loading ? (
        <div className="text-[12px] text-muted-foreground">{t('common:states.loading')}</div>
      ) : items.length === 0 ? (
        <div className="text-[12px] text-muted-foreground">{t('configuration:pat.empty')}</div>
      ) : (
        <div className="space-y-2">
          {items.map(it => {
            const hasWrite = (it.scopes || []).includes('mcp:write')
            return (
              <div
                key={it.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border/40 bg-accent/20 px-3 py-2"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="text-[12px] font-medium text-foreground truncate">
                      {it.name || t('configuration:pat.unnamed')}
                    </span>
                    <code className="font-mono text-[11px] text-muted-foreground">{it.prefix}…</code>
                    <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-primary/10 text-primary">
                      {t('configuration:pat.scopeReadBadge')}
                    </span>
                    {hasWrite ? (
                      <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-amber-500/15 text-amber-600 dark:text-amber-400">
                        {t('configuration:pat.scopeWriteBadge')}
                      </span>
                    ) : null}
                    {it.revoked ? (
                      <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-rose-500/15 text-rose-600">
                        {t('configuration:pat.statusRevoked')}
                      </span>
                    ) : (
                      <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600">
                        {t('configuration:pat.statusValid')}
                      </span>
                    )}
                  </div>
                  <div className="text-[10px] text-muted-foreground mt-0.5">
                    {it.last_used_at
                      ? t('configuration:pat.lastUsed', { date: formatDate(it.last_used_at) })
                      : t('configuration:pat.neverUsed')}
                    {it.expires_at
                      ? t('configuration:pat.expires', { date: formatDate(it.expires_at) })
                      : t('configuration:pat.neverExpires')}
                  </div>
                </div>
                {!it.revoked ? (
                  <Button type="button" variant="ghost" size="sm" className="h-8 text-rose-600" onClick={() => revoke(it)}>
                    <Trash2 className="w-3.5 h-3.5" /> {t('configuration:pat.revoke')}
                  </Button>
                ) : null}
              </div>
            )
          })}
        </div>
      )}

      {/* 近期 MCP 调用审计日志 */}
      {logsOpen ? (
        <div className="mt-4 pt-4 border-t border-border/50">
          <div className="flex items-center justify-between gap-2 mb-2.5">
            <h4 className="text-[12px] font-medium text-foreground">
              {t('configuration:pat.logsTitle')}
            </h4>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 text-[11px]"
              onClick={() => void loadLogs()}
              disabled={logsLoading}
            >
              <RefreshCw className={`w-3 h-3 ${logsLoading ? 'animate-spin' : ''}`} />
              {t('configuration:pat.logsRefresh')}
            </Button>
          </div>
          {logsLoading && logs.length === 0 ? (
            <div className="text-[12px] text-muted-foreground">{t('common:states.loading')}</div>
          ) : logs.length === 0 ? (
            <div className="text-[12px] text-muted-foreground">{t('configuration:pat.logsEmpty')}</div>
          ) : (
            <div className="max-h-72 overflow-y-auto scrollbar space-y-1.5 pr-1">
              {logs.map(entry => (
                <div
                  key={entry.id}
                  className="rounded-lg border border-border/40 bg-background/60 px-2.5 py-2 text-[11px]"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 flex-wrap min-w-0">
                      <code className="font-mono font-medium text-foreground">{entry.tool_name}</code>
                      <span
                        className={
                          entry.status === 'ok'
                            ? 'text-[10px] px-1.5 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600'
                            : 'text-[10px] px-1.5 py-0.5 rounded-full bg-rose-500/15 text-rose-600'
                        }
                      >
                        {entry.status === 'ok'
                          ? t('configuration:pat.logsStatusOk')
                          : t('configuration:pat.logsStatusError')}
                      </span>
                      <span className="text-[10px] text-muted-foreground">
                        {t('configuration:pat.logsDuration', { ms: entry.duration_ms })}
                      </span>
                    </div>
                    <div className="text-[10px] text-muted-foreground flex items-center gap-1.5">
                      <span>{entry.pat_name || entry.pat_prefix || '—'}</span>
                      {entry.called_at ? (
                        <span>
                          {formatDate(entry.called_at, {
                            month: 'short',
                            day: 'numeric',
                            hour: '2-digit',
                            minute: '2-digit',
                            second: '2-digit',
                          })}
                        </span>
                      ) : null}
                    </div>
                  </div>
                  {entry.args_summary ? (
                    <div className="font-mono text-[10px] text-muted-foreground mt-1 break-all">
                      {entry.args_summary}
                    </div>
                  ) : null}
                  {entry.error_message ? (
                    <div className="text-[10px] text-rose-600 mt-1 break-all">
                      {entry.error_message}
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          )}
        </div>
      ) : null}
    </section>
  )
}

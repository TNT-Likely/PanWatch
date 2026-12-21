import { useCallback, useEffect, useMemo, useState } from 'react'
import { Activity, Cable, CheckCircle2, Copy, KeyRound, Plus, RefreshCw, ShieldAlert, Terminal, Trash2 } from 'lucide-react'
import { patsApi, type McpCallLogItem, type McpCapabilities, type McpSelfTestResult, type PatItem } from '@panwatch/api'
import { Input } from '@panwatch/base-ui/components/ui/input'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@panwatch/base-ui/components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@panwatch/base-ui/components/ui/tabs'
import { useConfirm } from '@panwatch/base-ui/components/ui/confirm-dialog'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { useTranslation } from 'react-i18next'
import { formatDate } from '@/i18n/format'

type ExpiryPreset = '30' | '90' | '365' | 'never'
type ClientTab = 'claude' | 'cursor' | 'http' | 'skill'
type LogFilter = 'all' | 'ok' | 'error'

function buildMcpSnippets(endpointUrl: string, token: string) {
  return {
    claude: `claude mcp add --transport http panwatch ${endpointUrl} --header "Authorization: Bearer ${token}"`,
    cursor: JSON.stringify({ mcpServers: { panwatch: { url: endpointUrl, headers: { Authorization: `Bearer ${token}` } } } }, null, 2),
    http: JSON.stringify({ transport: 'streamable-http', url: endpointUrl, headers: { Authorization: `Bearer ${token}` } }, null, 2),
    skill: ['npx skills add TNT-Likely/PanWatch --skill panwatch', '', `# MCP endpoint: ${endpointUrl}`, `# Header: Authorization: Bearer ${token}`].join('\n'),
  }
}

export default function McpAccessPage() {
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

  const [logFilter, setLogFilter] = useState<LogFilter>('all')
  const [logsLoading, setLogsLoading] = useState(false)
  const [logs, setLogs] = useState<McpCallLogItem[]>([])
  const [logsTotal, setLogsTotal] = useState(0)
  const [caps, setCaps] = useState<McpCapabilities | null>(null)
  const [testing, setTesting] = useState(false)
  const [selfTest, setSelfTest] = useState<McpSelfTestResult | null>(null)

  const endpointUrl = useMemo(
    () => (typeof window === 'undefined' || !window.location?.origin ? '/mcp' : `${window.location.origin}/mcp`),
    [],
  )
  const snippets = useMemo(() => (newToken ? buildMcpSnippets(endpointUrl, newToken) : null), [endpointUrl, newToken])
  const activeCount = useMemo(() => items.filter(it => !it.revoked).length, [items])

  const loadTokens = useCallback(async () => {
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

  const loadLogs = useCallback(async (filter: LogFilter = logFilter) => {
    setLogsLoading(true)
    try {
      const res = await patsApi.logs({ limit: 30, status: filter === 'all' ? undefined : filter })
      setLogs(res.items || [])
      setLogsTotal(res.total || 0)
    } catch (e) {
      toast(e instanceof Error ? e.message : t('configuration:pat.logsLoadFailed'), 'error')
    } finally {
      setLogsLoading(false)
    }
  }, [logFilter, t, toast])

  useEffect(() => { void loadTokens() }, [loadTokens])
  useEffect(() => { void loadLogs(logFilter) }, [loadLogs, logFilter])
  useEffect(() => {
    void patsApi.capabilities().then(setCaps).catch(() => {})
  }, [])

  const runSelfTest = async () => {
    setTesting(true)
    try {
      const res = await patsApi.selfTest()
      setSelfTest(res)
      toast(
        t('configuration:pat.testPassed', {
          version: res.server_version,
          read: res.read_tool_count,
          write: res.write_tool_count,
          prompts: res.prompt_count,
          ms: res.latency_ms,
        }),
        'success',
      )
    } catch (e) {
      toast(e instanceof Error ? e.message : t('configuration:pat.testFailed'), 'error')
    } finally {
      setTesting(false)
    }
  }

  const copy = (text: string) => {
    void navigator.clipboard?.writeText(text)
    toast(t('configuration:pat.copied'), 'success')
  }

  const create = async () => {
    if (!name.trim()) {
      toast(t('configuration:pat.nameRequired'), 'error')
      return
    }
    setCreating(true)
    try {
      const res = await patsApi.create({
        name: name.trim(),
        scopes: allowWrite ? ['mcp:read', 'mcp:write'] : ['mcp:read'],
        expires_in_days: expiry === 'never' ? null : Number(expiry),
      })
      setNewToken(res.token)
      setName('')
      setAllowWrite(false)
      await loadTokens()
      toast(t('configuration:pat.created'), 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : t('configuration:pat.createFailed'), 'error')
    } finally {
      setCreating(false)
    }
  }

  const revoke = async (item: PatItem) => {
    const confirmed = await confirmAction(
      t('configuration:pat.revokeConfirm', { name: item.name || t('configuration:pat.unnamed') }),
      { destructive: true },
    )
    if (!confirmed) return
    try {
      await patsApi.revoke(item.id)
      await loadTokens()
      toast(t('configuration:pat.revoked'), 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : t('configuration:pat.revokeFailed'), 'error')
    }
  }

  return (
    <div id="mcp-access-page" className="space-y-4 md:space-y-6">
      {/* Page Hero */}
      <section className="card p-4 md:p-6">
        <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
          <div className="min-w-0">
            <h1 className="text-[18px] md:text-[20px] font-semibold text-foreground flex items-center gap-2">
              <Cable className="w-5 h-5 text-primary shrink-0" />
              {t('configuration:pat.title')}
            </h1>
            <p className="text-[12px] text-muted-foreground mt-1">{t('configuration:pat.subtitle')}</p>
            <div className="flex flex-wrap items-center gap-2 mt-3">
              <span className="text-[11px] px-2.5 py-0.5 rounded-full bg-primary/10 text-primary font-medium">{t('configuration:pat.statReadTools', { count: caps?.read_tool_count ?? 23 })}</span>
              <span className="text-[11px] px-2.5 py-0.5 rounded-full bg-amber-500/15 text-amber-600 dark:text-amber-400 font-medium">{t('configuration:pat.statWriteTools', { count: caps?.write_tool_count ?? 10 })}</span>
              <span className="text-[11px] px-2.5 py-0.5 rounded-full bg-accent text-foreground font-medium">{t('configuration:pat.statPrompts', { count: caps?.prompt_count ?? 4 })}</span>
              <span className="text-[11px] px-2.5 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600 font-medium">{t('configuration:pat.statActiveTokens', { count: activeCount })}</span>
            </div>
          </div>
          <div className="rounded-xl border border-border/60 bg-accent/20 px-3 py-2.5 flex flex-wrap items-center gap-2 shrink-0 max-w-full">
            <div className="min-w-0">
              <div className="text-[10px] text-muted-foreground">{t('configuration:pat.endpointLabel')}</div>
              <code className="text-[12px] font-mono text-foreground break-all">{endpointUrl}</code>
            </div>
            <Button type="button" variant="secondary" size="sm" className="h-8 shrink-0" onClick={() => copy(endpointUrl)}>
              <Copy className="w-3.5 h-3.5" /> {t('configuration:pat.copyEndpoint')}
            </Button>
            <Button type="button" variant="outline" size="sm" className="h-8 shrink-0" onClick={() => void runSelfTest()} disabled={testing}>
              <CheckCircle2 className="w-3.5 h-3.5" /> {testing ? t('configuration:pat.testingConnection') : t('configuration:pat.testConnection')}
            </Button>
          </div>
        </div>
        {selfTest ? (
          <div className="mt-3 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-[11px] text-emerald-700 dark:text-emerald-300 space-y-0.5">
            <div className="font-medium flex items-center gap-1.5">
              <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
              {t('configuration:pat.testPassed', {
                version: selfTest.server_version,
                read: selfTest.read_tool_count,
                write: selfTest.write_tool_count,
                prompts: selfTest.prompt_count,
                ms: selfTest.latency_ms,
              })}
            </div>
            {selfTest.sample_summary ? <div className="text-muted-foreground break-all">{selfTest.sample_summary}</div> : null}
          </div>
        ) : null}
      </section>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 md:gap-6 items-start">
        {/* Left: PAT Management & Quick-Connect Snippets */}
        <section id="sec-pat" className="card p-4 md:p-6 lg:col-span-7 space-y-4">
          <div>
            <h2 className="text-[13px] md:text-[14px] font-semibold text-foreground flex items-center gap-1.5">
              <KeyRound className="w-4 h-4 shrink-0" /> {t('configuration:pat.tokensTitle')}
            </h2>
            <p className="text-[11px] text-muted-foreground mt-1">{t('configuration:pat.tokensDescription')}</p>
          </div>

          <div className="rounded-xl border border-border/50 bg-accent/15 p-3 space-y-3">
            <div className="flex flex-col sm:flex-row gap-2">
              <Input value={name} onChange={e => setName(e.target.value)} placeholder={t('configuration:pat.namePlaceholder')} className="sm:flex-1" />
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
            <div className="flex items-start gap-2.5 pt-0.5">
              <Switch id="pat-allow-write" checked={allowWrite} onCheckedChange={setAllowWrite} aria-label={t('configuration:pat.writeScopeLabel')} />
              <div className="min-w-0">
                <label htmlFor="pat-allow-write" className="text-[12px] font-medium text-foreground cursor-pointer flex items-center gap-1.5">
                  {t('configuration:pat.writeScopeLabel')}
                  {allowWrite ? <ShieldAlert className="w-3.5 h-3.5 text-amber-500 shrink-0" /> : null}
                </label>
                <p className="text-[11px] text-muted-foreground mt-0.5">{t('configuration:pat.writeScopeHint')}</p>
              </div>
            </div>
          </div>

          {newToken && snippets ? (
            <div className="rounded-xl border border-amber-400/40 bg-amber-50/60 dark:bg-amber-950/20 p-3 space-y-3">
              <div>
                <div className="text-[11px] text-amber-700 dark:text-amber-400 mb-1.5">{t('configuration:pat.saveNow')}</div>
                <div className="flex flex-wrap items-center gap-2">
                  <code className="flex-1 min-w-0 truncate rounded bg-background/80 px-2 py-1 font-mono text-[12px]">{newToken}</code>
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
                  <Button type="button" variant="secondary" size="sm" className="h-7 text-[11px]" onClick={() => copy(snippets[clientTab])}>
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
                  {(['claude', 'cursor', 'http', 'skill'] as const).map(k => (
                    <TabsContent key={k} value={k} className="mt-2">
                      <pre className="rounded-lg bg-background/85 border border-border/50 p-2.5 text-[11px] font-mono text-foreground overflow-x-auto scrollbar whitespace-pre">
                        <code>{snippets[k]}</code>
                      </pre>
                      {k === 'skill' ? <p className="text-[11px] text-muted-foreground mt-1.5">{t('configuration:pat.skillHint')}</p> : null}
                    </TabsContent>
                  ))}
                </Tabs>
              </div>
            </div>
          ) : null}

          {loading ? (
            <div className="text-[12px] text-muted-foreground">{t('common:states.loading')}</div>
          ) : items.length === 0 ? (
            <div className="text-[12px] text-muted-foreground">{t('configuration:pat.empty')}</div>
          ) : (
            <div className="space-y-2">
              {items.map(it => {
                const hasWrite = (it.scopes || []).includes('mcp:write')
                return (
                  <div key={it.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border/40 bg-accent/20 px-3 py-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className="text-[12px] font-medium text-foreground truncate">{it.name || t('configuration:pat.unnamed')}</span>
                        <code className="font-mono text-[11px] text-muted-foreground">{it.prefix}…</code>
                        <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-primary/10 text-primary">{t('configuration:pat.scopeReadBadge')}</span>
                        {hasWrite ? <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-amber-500/15 text-amber-600 dark:text-amber-400">{t('configuration:pat.scopeWriteBadge')}</span> : null}
                        <span className={it.revoked ? 'text-[10px] px-1.5 py-0.5 rounded-full bg-rose-500/15 text-rose-600' : 'text-[10px] px-1.5 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600'}>
                          {it.revoked ? t('configuration:pat.statusRevoked') : t('configuration:pat.statusValid')}
                        </span>
                      </div>
                      <div className="text-[10px] text-muted-foreground mt-0.5">
                        {it.last_used_at ? t('configuration:pat.lastUsed', { date: formatDate(it.last_used_at) }) : t('configuration:pat.neverUsed')}
                        {it.expires_at ? t('configuration:pat.expires', { date: formatDate(it.expires_at) }) : t('configuration:pat.neverExpires')}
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
        </section>

        {/* Right: MCP Call Audit Logs */}
        <section id="sec-mcp-logs" className="card p-4 md:p-6 lg:col-span-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <h2 className="text-[13px] md:text-[14px] font-semibold text-foreground flex items-center gap-1.5">
                <Activity className="w-4 h-4 shrink-0" /> {t('configuration:pat.logsTitle')}
              </h2>
              <span className="text-[11px] text-muted-foreground">{t('configuration:pat.logsCount', { count: logsTotal })}</span>
            </div>
            <Button type="button" variant="ghost" size="sm" className="h-7 text-[11px]" onClick={() => void loadLogs(logFilter)} disabled={logsLoading}>
              <RefreshCw className={`w-3 h-3 ${logsLoading ? 'animate-spin' : ''}`} /> {t('configuration:pat.logsRefresh')}
            </Button>
          </div>
          <Tabs value={logFilter} onValueChange={v => setLogFilter(v as LogFilter)}>
            <TabsList>
              <TabsTrigger value="all">{t('configuration:pat.logsFilterAll')}</TabsTrigger>
              <TabsTrigger value="ok">{t('configuration:pat.logsFilterOk')}</TabsTrigger>
              <TabsTrigger value="error">{t('configuration:pat.logsFilterError')}</TabsTrigger>
            </TabsList>
          </Tabs>
          {logsLoading && logs.length === 0 ? (
            <div className="text-[12px] text-muted-foreground">{t('common:states.loading')}</div>
          ) : logs.length === 0 ? (
            <div className="text-[12px] text-muted-foreground">{t('configuration:pat.logsEmpty')}</div>
          ) : (
            <div className="max-h-[34rem] overflow-y-auto scrollbar space-y-1.5 pr-1">
              {logs.map(entry => (
                <div key={entry.id} className="rounded-lg border border-border/40 bg-background/60 px-2.5 py-2 text-[11px]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 flex-wrap min-w-0">
                      <code className="font-mono font-medium text-foreground">{entry.tool_name}</code>
                      <span className={entry.status === 'ok' ? 'text-[10px] px-1.5 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600' : 'text-[10px] px-1.5 py-0.5 rounded-full bg-rose-500/15 text-rose-600'}>
                        {entry.status === 'ok' ? t('configuration:pat.logsStatusOk') : t('configuration:pat.logsStatusError')}
                      </span>
                      <span className="text-[10px] text-muted-foreground">{t('configuration:pat.logsDuration', { ms: entry.duration_ms })}</span>
                    </div>
                    <div className="text-[10px] text-muted-foreground flex items-center gap-1.5">
                      <span>{entry.pat_name || entry.pat_prefix || '—'}</span>
                      {entry.called_at ? <span>{formatDate(entry.called_at, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span> : null}
                    </div>
                  </div>
                  {entry.args_summary ? <div className="font-mono text-[10px] text-muted-foreground mt-1 break-all">{entry.args_summary}</div> : null}
                  {entry.error_message ? <div className="text-[10px] text-rose-600 mt-1 break-all">{entry.error_message}</div> : null}
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  )
}

import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import { sourceImportsApi, type ImportSource, type SourceImportPreview, type SourceImportResult } from '@panwatch/api'
import { Badge } from '@panwatch/base-ui/components/ui/badge'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { useConfirm } from '@panwatch/base-ui/components/ui/confirm-dialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@panwatch/base-ui/components/ui/select'
import { IMPORT_SOURCES } from './import-sources'

const MAX_BYTES = 5 * 1024 * 1024
const MAX_WRITES = 100
const STATUS = ['new', 'update', 'unchanged', 'skipped', 'needs_review'] as const

function difference(before: string | number | null | undefined, after: string | number | null | undefined) {
  if (after == null) return '—'
  return before == null || String(before) === String(after) ? String(after) : `${before} → ${after}`
}

interface Props {
  initialSource: ImportSource
  onApplying: (value: boolean) => void
  onImported: (source: ImportSource, result: SourceImportResult) => Promise<void> | void
  onClose: () => void
}

export function SourceImportPanel({ initialSource, onApplying, onImported, onClose }: Props) {
  const { t } = useTranslation('configuration')
  const tr = t as unknown as (key: string, opts?: Record<string, unknown>) => string
  const msg = (key: string, opts?: Record<string, unknown>) => tr(`stocksPage.sourceImport.${key}`, opts)
  const confirmAction = useConfirm()
  const fileInput = useRef<HTMLInputElement>(null)
  const resultHeading = useRef<HTMLHeadingElement>(null)
  const pending = useRef<AbortController | null>(null)
  const [source, setSource] = useState(() => IMPORT_SOURCES.some(item => item.id === initialSource) ? initialSource : IMPORT_SOURCES[0].id)
  const [file, setFile] = useState<{ name: string; text: string } | null>(null)
  const [preview, setPreview] = useState<SourceImportPreview | null>(null)
  const [selected, setSelected] = useState<string[]>()
  const [watchOnly, setWatchOnly] = useState<string[]>([])
  const [overrides, setOverrides] = useState<Record<string, string>>({})
  const [rebind, setRebind] = useState<string[]>([])
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState<'read' | 'preview' | 'apply' | 'detach' | null>(null)
  const [error, setError] = useState('')
  const [result, setResult] = useState<SourceImportResult | null>(null)
  const [target, setTarget] = useState<number>()
  const config = IMPORT_SOURCES.find(item => item.id === source) ?? IMPORT_SOURCES[0]
  const holding = source !== 'tradingview'
  const applying = busy === 'apply' || busy === 'detach'

  useEffect(() => () => pending.current?.abort(), [])
  useEffect(() => { if (result) resultHeading.current?.focus() }, [result])

  const errorMessage = (cause: unknown) => {
    const code = (cause as { errorCode?: string } | null)?.errorCode
    const fallback = tr('stocksPage.sourceImport.errors.unknown')
    return code ? msg(`errors.${code}`, { defaultValue: fallback }) : fallback
  }

  const reset = () => {
    pending.current?.abort()
    if (fileInput.current) fileInput.current.value = ''
    setFile(null)
    setPreview(null)
    setSelected(undefined)
    setWatchOnly([])
    setOverrides({})
    setRebind([])
    setDirty(false)
    setBusy(null)
    setError('')
    setResult(null)
  }

  const pick = (picked: File | undefined) => {
    if (!picked || applying) return
    reset()
    if (!picked.name.toLowerCase().endsWith(config.extension) || !picked.size || picked.size > MAX_BYTES) {
      setError(msg('invalidFile', { type: config.extension }))
      return
    }
    const task = new AbortController()
    pending.current = task
    setBusy('read')
    const reader = new FileReader()
    reader.onload = () => {
      if (task.signal.aborted) return
      setFile({ name: picked.name, text: String(reader.result ?? '') })
      setBusy(null)
    }
    reader.onerror = () => {
      if (task.signal.aborted) return
      setError(msg('errors.unknown'))
      setBusy(null)
    }
    reader.readAsText(picked)
  }

  const review = async () => {
    if (!file || applying) return
    pending.current?.abort()
    const task = new AbortController()
    pending.current = task
    setBusy('preview')
    setError('')
    try {
      const next = await sourceImportsApi.preview({
        source, text: file.text, selected, market_overrides: overrides, watch_only: watchOnly, rebind,
      }, task.signal)
      if (task.signal.aborted) return
      setPreview(next)
      setSelected(selected ?? next.rows.filter(row => row.status === 'new' || row.status === 'update').map(row => row.id))
      setDirty(false)
    } catch (cause) {
      if (!task.signal.aborted) setError(errorMessage(cause))
    } finally {
      if (!task.signal.aborted) setBusy(null)
    }
  }

  const apply = async () => {
    if (!preview || dirty || busy || !chosen || chosen > MAX_WRITES) return
    onApplying(true)
    setBusy('apply')
    setError('')
    try {
      const applied = await sourceImportsApi.apply(preview.preview_id)
      setTarget(applied.stock_ids[0])
      setResult(applied)
      void Promise.resolve().then(() => onImported(source, applied)).catch(() => setError(msg('refreshFailed')))
    } catch (cause) {
      const code = (cause as { errorCode?: string } | null)?.errorCode
      if (code === 'source_import_conflict' || code === 'source_import_expired') setDirty(true)
      setError(errorMessage(cause))
    } finally {
      setBusy(null)
      onApplying(false)
    }
  }

  const detach = async (targetId: number) => {
    if (!await confirmAction(msg('detachConfirm'))) return
    onApplying(true)
    setBusy('detach')
    setError('')
    try {
      await sourceImportsApi.detach(targetId)
      setPreview(null)
      setSelected(undefined)
      setRebind([])
      setDirty(true)
    } catch (cause) {
      setError(errorMessage(cause))
    } finally {
      setBusy(null)
      onApplying(false)
    }
  }

  const chosen = preview?.rows.filter(row => selected?.includes(row.id) && (
    row.status === 'new' || row.status === 'update' || (row.can_watch && watchOnly.includes(row.id))
  )).length ?? 0

  const toggle = (id: string, checked: boolean, watch = false) => {
    setSelected(ids => checked ? [...new Set([...(ids ?? []), id])] : (ids ?? []).filter(item => item !== id))
    if (watch) setWatchOnly(ids => checked ? [...new Set([...ids, id])] : ids.filter(item => item !== id))
    setDirty(true)
  }

  if (result) return (
    <div className="space-y-3" role="status">
      <h3 ref={resultHeading} tabIndex={-1} className="font-semibold">{msg('done')}</h3>
      <p className="text-sm text-muted-foreground">{msg('result', { ...result })}</p>
      {error && <p className="text-sm text-destructive">{error}</p>}
      {!!result.stocks?.length && target != null && <Select value={String(target)} onValueChange={id => setTarget(Number(id))}>
        <SelectTrigger aria-label={msg('alertInstrument')}><SelectValue /></SelectTrigger>
        <SelectContent>{result.stocks.map(stock => <SelectItem key={stock.id} value={String(stock.id)}>{stock.market} · {stock.symbol} · {stock.name}</SelectItem>)}</SelectContent>
      </Select>}
      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="outline" onClick={reset}>{msg('again')}</Button>
        <Button variant="outline" onClick={onClose}>{msg('close')}</Button>
        {target != null && <Button asChild><Link to={`/alerts?stock_id=${target}`}>{msg('setAlert')}</Link></Button>}
      </div>
    </div>
  )

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="group" aria-label={msg('source')}>
        {IMPORT_SOURCES.map(item => <Button key={item.id} type="button" size="sm"
          variant={source === item.id ? 'secondary' : 'outline'} aria-pressed={source === item.id} disabled={applying}
          onClick={() => { if (source !== item.id) { reset(); setSource(item.id) } }}
        >{item.name}</Button>)}
      </div>
      <div className="rounded-lg border border-dashed p-3 space-y-2"
        onDragOver={event => event.preventDefault()}
        onDrop={event => { event.preventDefault(); pick(event.dataTransfer.files[0]) }}
      >
        <p className="text-sm text-muted-foreground">{msg(`help.${source}`)}</p>
        <input ref={fileInput} type="file" className="hidden" accept={config.extension} aria-label={msg('file')}
          disabled={applying} onChange={event => pick(event.target.files?.[0])} />
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" disabled={applying} onClick={() => fileInput.current?.click()}>{msg('file')}</Button>
          {file && <span className="break-all text-xs text-muted-foreground">{file.name}</span>}
        </div>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {preview && <div className="space-y-2">
        <div className="flex flex-wrap gap-1.5">
          {STATUS.map(status => <Badge key={status} variant="outline">{msg(`status.${status}`)} · {preview.summary[status]}</Badge>)}
        </div>
        {holding && <p className="text-xs text-muted-foreground">{msg('holdingsHint')}</p>}
        {preview.accounts.map(account => <div key={account.key} className="rounded-md border px-3 py-2 text-xs space-y-1">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="min-w-0 break-all font-medium">{account.name}</span>
            {account.target_id && <Button type="button" variant="outline" size="sm" disabled={!!busy} onClick={() => void detach(account.target_id!)}>{msg('detach')}</Button>}
            {account.detached_id && !rebind.includes(account.key) && <Button type="button" variant="outline" size="sm" disabled={!!busy}
              onClick={() => { setRebind(ids => [...ids, account.key]); setSelected(undefined); setDirty(true) }}>{msg('rebind')}</Button>}
          </div>
          <p className="text-muted-foreground">
            {account.target_id ? msg('linkedAccount') : account.detached_id ? msg('detachedAccount') : msg('newAccount')}
            {account.as_of && <> · {msg('asOf', { date: account.as_of })}</>}
          </p>
          {account.warning && <p>{msg(`warnings.${account.warning}`, { defaultValue: msg('warnings.generic') })}</p>}
        </div>)}
        <ul aria-label={msg('rows')} className="max-h-64 overflow-y-auto scrollbar overscroll-contain rounded-md border divide-y">
          {preview.rows.map(row => {
            const writable = row.status === 'new' || row.status === 'update'
            const watch = !writable && !!row.can_watch
            return <li key={row.id} className="flex items-start gap-2 px-3 py-2 text-sm">
              {(writable || watch) && <input type="checkbox" className="mt-1 size-4 shrink-0 accent-primary"
                aria-label={msg(watch ? 'watchOnly' : 'selectRow', { symbol: row.symbol })} disabled={!!busy}
                checked={watch ? watchOnly.includes(row.id) : !!selected?.includes(row.id)}
                onChange={event => toggle(row.id, event.target.checked, watch)} />}
              <div className="min-w-0 grow break-words">
                <p className="font-medium">{row.market ? `${row.market} · ` : ''}{row.symbol || '—'} {row.name && row.name !== row.symbol ? row.name : ''}</p>
                <p className="text-xs text-muted-foreground">
                  {msg('line', { line: row.source_line })} · {msg(`status.${row.status}`)}
                  {row.section && <> · {row.section}</>}{row.account_name && <> · {row.account_name}</>}
                </p>
                {holding && row.quantity != null && <p className="text-xs text-muted-foreground">
                  {msg('quantity', { value: difference(row.previous_quantity, row.quantity) })} · {msg('cost', { value: difference(row.previous_cost_price, row.cost_price), currency: row.currency || '' })}
                </p>}
                {row.reason && <p className="text-xs text-muted-foreground">{msg(`reasons.${row.reason}`, { defaultValue: tr('stocksPage.sourceImport.reasons.unknown') })}</p>}
                {watch && <p className="text-xs text-muted-foreground">{msg('watchOnly', { symbol: row.symbol })}</p>}
                {!!row.market_options?.length && <Select value={overrides[row.id]} disabled={!!busy} onValueChange={market => {
                  setOverrides(items => ({ ...items, [row.id]: market }))
                  toggle(row.id, true)
                }}>
                  <SelectTrigger aria-label={msg('market', { symbol: row.symbol })} className="mt-1 h-7 w-28 text-xs"><SelectValue placeholder={msg('marketPlaceholder')} /></SelectTrigger>
                  <SelectContent>{row.market_options.map(market => <SelectItem key={market} value={market}>{market}</SelectItem>)}</SelectContent>
                </Select>}
              </div>
            </li>
          })}
        </ul>
        {chosen === 0 && !dirty && <p className="text-xs text-muted-foreground">{msg('noChanges')}</p>}
        {chosen > MAX_WRITES && <p className="text-xs text-destructive">{msg('limit', { max: MAX_WRITES })}</p>}
      </div>}
      <div className="flex flex-wrap items-center justify-end gap-2">
        {(busy === 'read' || busy === 'preview') && <span role="status" className="text-xs text-muted-foreground">{msg('loading')}</span>}
        {dirty && <span className="mr-auto text-xs text-muted-foreground">{msg('refreshHint')}</span>}
        <Button type="button" size="sm" variant="outline" disabled={!file || !!busy} onClick={() => void review()}>
          {preview ? msg('refresh') : msg('preview')}
        </Button>
        {preview && <Button type="button" size="sm" disabled={dirty || !!busy || chosen === 0 || chosen > MAX_WRITES} onClick={() => void apply()}>
          {busy === 'apply' ? msg('applying') : msg('confirm', { count: chosen })}
        </Button>}
      </div>
    </div>
  )
}

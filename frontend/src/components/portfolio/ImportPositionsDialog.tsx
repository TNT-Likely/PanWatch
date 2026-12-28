import { useEffect, useRef, useState, type DragEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import { Camera, Download, FileSpreadsheet, Loader2, Sparkles, Trash2, Upload, AlertCircle } from 'lucide-react'
import { portfolioApi, type ImportSource, type PositionImportPreview, type PositionImportPreviewItem, type SourceImportResult } from '@panwatch/api'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@panwatch/base-ui/components/ui/dialog'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@panwatch/base-ui/components/ui/tabs'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@panwatch/base-ui/components/ui/select'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Badge } from '@panwatch/base-ui/components/ui/badge'
import { Input } from '@panwatch/base-ui/components/ui/input'
import { Label } from '@panwatch/base-ui/components/ui/label'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import type { Account } from './types'
import { SourceImportPanel } from './SourceImportPanel'

const MAX_IMAGE_BYTES = 6 * 1024 * 1024
const VALID_IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp'])

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  accounts: Account[]
  onImported: () => Promise<void> | void
  externalSource?: ImportSource
  onSourceImported?: (source: ImportSource, result: SourceImportResult) => Promise<void> | void
}

export function ImportPositionsDialog({ open, onOpenChange, accounts, onImported, externalSource, onSourceImported }: Props) {
  const { t } = useTranslation('configuration')
  const tr = t as unknown as (key: string, opts?: Record<string, unknown>) => string
  const { toast } = useToast()
  const navigate = useNavigate()
  const imgInputRef = useRef<HTMLInputElement>(null)
  const csvInputRef = useRef<HTMLInputElement>(null)

  const [tab, setTab] = useState<'screenshot' | 'csv' | 'source'>(externalSource ? 'source' : 'screenshot')
  const [sourceApplying, setSourceApplying] = useState(false)
  const [accountVal, setAccountVal] = useState('auto')
  const [imageDataUrl, setImageDataUrl] = useState('')
  const [imageName, setImageName] = useState('')
  const [csvText, setCsvText] = useState('')
  const [preview, setPreview] = useState<PositionImportPreview | null>(null)
  const [items, setItems] = useState<PositionImportPreviewItem[]>([])
  const [busy, setBusy] = useState<'parse' | 'apply' | null>(null)
  const [errorMsg, setErrorMsg] = useState('')
  const [missingAiModel, setMissingAiModel] = useState(false)
  const [dragActive, setDragActive] = useState(false)

  const defaultAccountId = accountVal !== 'auto' ? Number(accountVal) : undefined
  const resetPreview = () => { setPreview(null); setItems([]); setErrorMsg(''); setMissingAiModel(false) }
  const handleClose = (nextOpen: boolean) => {
    if (!nextOpen && sourceApplying) return
    if (!nextOpen) { resetPreview(); setImageDataUrl(''); setImageName(''); setDragActive(false) }
    onOpenChange(nextOpen)
  }

  useEffect(() => {
    if (open && externalSource) setTab('source')
  }, [open, externalSource])

  const handleImagePick = (file: File | undefined) => {
    if (!file) return
    if (!VALID_IMAGE_TYPES.has(file.type) || file.size > MAX_IMAGE_BYTES) { setErrorMsg(tr('stocksPage.importDialog.invalidFile')); return }
    resetPreview(); setImageName(file.name || 'pasted-screenshot.png')
    const reader = new FileReader()
    reader.onload = () => { if (typeof reader.result === 'string') setImageDataUrl(reader.result) }
    reader.readAsDataURL(file)
  }

  useEffect(() => {
    if (!open || sourceApplying) return
    const onPaste = (e: ClipboardEvent) => {
      const imgItem = Array.from(e.clipboardData?.items || []).find(item => item.type.startsWith('image/'))
      const file = imgItem?.getAsFile()
      if (!file) return
      e.preventDefault(); setTab('screenshot'); handleImagePick(file)
    }
    window.addEventListener('paste', onPaste)
    return () => window.removeEventListener('paste', onPaste)
  }, [open, sourceApplying])

  const handleDrop = (e: DragEvent, mode: 'screenshot' | 'csv') => {
    e.preventDefault(); setDragActive(false)
    const file = e.dataTransfer?.files?.[0]
    if (!file) return
    if (mode === 'screenshot') handleImagePick(file)
    else handleCsvPick(file)
  }

  const handleCsvPick = (file: File | undefined) => {
    if (!file) return
    resetPreview()
    const reader = new FileReader()
    reader.onload = () => { if (typeof reader.result === 'string') setCsvText(reader.result) }
    reader.readAsText(file)
  }

  const handleDownloadTemplate = async () => {
    try {
      const tpl = await portfolioApi.importTemplate()
      const url = URL.createObjectURL(new Blob([`\ufeff${tpl.content}`], { type: 'text/csv;charset=utf-8' }))
      const a = document.createElement('a')
      a.href = url; a.download = tpl.filename || 'panwatch-positions-template.csv'; a.click()
      URL.revokeObjectURL(url)
    } catch (e) { toast((e as Error).message, 'error') }
  }

  const handleParse = async (mode: 'screenshot' | 'csv') => {
    if ((mode === 'screenshot' && !imageDataUrl) || (mode === 'csv' && !csvText.trim())) return
    setBusy('parse'); setErrorMsg(''); setMissingAiModel(false)
    try {
      const res = mode === 'screenshot'
        ? await portfolioApi.parseScreenshotImport({ image_data_url: imageDataUrl, default_account_id: defaultAccountId, create_missing_accounts: true })
        : await portfolioApi.parseCsvImport({ csv_text: csvText, default_account_id: defaultAccountId, create_missing_accounts: true })
      setPreview(res); setItems(res.items)
    } catch (e) {
      const err = e as Error & { errorCode?: string }
      if (err.errorCode === 'ai_model_not_configured') setMissingAiModel(true)
      setErrorMsg(err.message)
    } finally { setBusy(null) }
  }

  const updateItem = (idx: number, field: 'quantity' | 'cost_price', raw: string) => {
    const num = Number(raw)
    setItems(prev => prev.map((it, i) => (i === idx ? { ...it, [field]: Number.isFinite(num) ? num : 0 } : it)))
  }

  const handleApply = async () => {
    if (items.length === 0) return
    setBusy('apply'); setErrorMsg('')
    try {
      const res = await portfolioApi.applyPositionImport({
        positions: items.map(({ symbol, market, stock_name, quantity, cost_price, account_id, account_name, trading_style }) => ({
          symbol, market, stock_name, quantity, cost_price, account_id, account_name, trading_style,
        })),
        default_account_id: defaultAccountId, create_missing_accounts: true,
      })
      toast(tr('stocksPage.importDialog.importSuccess', { created: res.created, updated: res.updated }), 'success')
      await onImported()
      handleClose(false)
    } catch (e) { setErrorMsg((e as Error).message) } finally { setBusy(null) }
  }

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto scrollbar">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><Upload className="w-4 h-4 text-primary" />{tr(tab === 'source' ? 'stocksPage.sourceImport.title' : 'stocksPage.importDialog.title')}</DialogTitle>
          <DialogDescription>{tr(tab === 'source' ? 'stocksPage.sourceImport.description' : 'stocksPage.importDialog.description')}</DialogDescription>
        </DialogHeader>
        <div className="space-y-3 mt-1">
          {tab !== 'source' && <div className="flex flex-wrap items-center justify-between gap-2">
            <Label className="text-[12px] text-muted-foreground">{tr('stocksPage.importDialog.defaultAccount')}</Label>
            <Select value={accountVal} onValueChange={v => { setAccountVal(v); resetPreview() }}>
              <SelectTrigger className="h-8 w-52 text-[12px]"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="auto">{tr('stocksPage.importDialog.autoAccount')}</SelectItem>
                {accounts.map(a => <SelectItem key={a.id} value={String(a.id)}>{a.name}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>}
          <Tabs value={tab} onValueChange={v => { if (!sourceApplying) { setTab(v as typeof tab); resetPreview() } }}>
            <TabsList className={`w-full grid ${externalSource ? 'grid-cols-3' : 'grid-cols-2'}`}>
              {externalSource && <TabsTrigger value="source" className="text-xs" disabled={sourceApplying}>{tr('stocksPage.sourceImport.tab')}</TabsTrigger>}
              <TabsTrigger value="screenshot" disabled={sourceApplying} className="inline-flex items-center justify-center gap-1.5 text-[12px] py-1.5"><Camera className="w-3.5 h-3.5" />{tr('stocksPage.importDialog.tabScreenshot')}</TabsTrigger>
              <TabsTrigger value="csv" disabled={sourceApplying} className="inline-flex items-center justify-center gap-1.5 text-[12px] py-1.5"><FileSpreadsheet className="w-3.5 h-3.5" />{tr('stocksPage.importDialog.tabCsv')}</TabsTrigger>
            </TabsList>
            {externalSource && <TabsContent value="source">
              <SourceImportPanel initialSource={externalSource} onApplying={setSourceApplying}
                onImported={onSourceImported ?? onImported} onClose={() => handleClose(false)} />
            </TabsContent>}
            <TabsContent value="screenshot" className="space-y-3">
              <input ref={imgInputRef} type="file" accept="image/png,image/jpeg,image/webp" className="hidden" onChange={e => handleImagePick(e.target.files?.[0])} />
              <div
                onDragOver={e => { e.preventDefault(); setDragActive(true) }}
                onDragLeave={() => setDragActive(false)}
                onDrop={e => handleDrop(e, 'screenshot')}
                className={`rounded-lg border border-dashed p-4 text-center space-y-2.5 transition-colors ${dragActive ? 'border-primary bg-primary/10' : 'border-border/80 bg-accent/20'}`}
              >
                {imageDataUrl ? (
                  <div className="space-y-2">
                    <img src={imageDataUrl} alt={imageName} className="max-h-44 mx-auto rounded-md border border-border/60 object-contain" />
                    <div className="text-[11px] text-muted-foreground truncate">{imageName}</div>
                  </div>
                ) : <p className="text-[12px] text-muted-foreground">{tr('stocksPage.importDialog.screenshotHint')}</p>}
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <Button type="button" variant="secondary" size="sm" onClick={() => imgInputRef.current?.click()}><Upload className="w-3.5 h-3.5" />{tr('stocksPage.importDialog.uploadScreenshot')}</Button>
                  <Button type="button" size="sm" disabled={!imageDataUrl || busy !== null} onClick={() => handleParse('screenshot')}>
                    {busy === 'parse' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                    {busy === 'parse' ? tr('stocksPage.importDialog.recognizing') : tr('stocksPage.importDialog.recognize')}
                  </Button>
                </div>
              </div>
            </TabsContent>
            <TabsContent value="csv" className="space-y-2.5">
              <input ref={csvInputRef} type="file" accept=".csv,.tsv,.txt,text/csv,text/plain" className="hidden" onChange={e => handleCsvPick(e.target.files?.[0])} />
              <div className="flex flex-wrap items-center gap-2">
                <Button type="button" variant="outline" size="sm" onClick={handleDownloadTemplate}><Download className="w-3.5 h-3.5" />{tr('stocksPage.importDialog.downloadTemplate')}</Button>
                <Button type="button" variant="secondary" size="sm" onClick={() => csvInputRef.current?.click()}><Upload className="w-3.5 h-3.5" />{tr('stocksPage.importDialog.uploadCsv')}</Button>
              </div>
              <textarea
                value={csvText}
                onChange={e => { setCsvText(e.target.value); if (preview) resetPreview() }}
                onDragOver={e => { e.preventDefault(); setDragActive(true) }}
                onDragLeave={() => setDragActive(false)}
                onDrop={e => handleDrop(e, 'csv')}
                placeholder={tr('stocksPage.importDialog.csvPlaceholder')}
                rows={5}
                className={`w-full rounded-lg border bg-background p-2.5 font-mono text-[12px] leading-5 outline-none focus:border-primary scrollbar ${dragActive ? 'border-primary bg-primary/5' : 'border-border'}`}
              />
              <div className="flex justify-end">
                <Button type="button" size="sm" disabled={!csvText.trim() || busy !== null} onClick={() => handleParse('csv')}>
                  {busy === 'parse' && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                  {busy === 'parse' ? tr('stocksPage.importDialog.parsing') : tr('stocksPage.importDialog.previewBtn')}
                </Button>
              </div>
            </TabsContent>
          </Tabs>
          {tab !== 'source' && errorMsg && (
            <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-[12px] text-destructive space-y-2">
              <div className="flex items-start gap-2"><AlertCircle className="w-4 h-4 shrink-0 mt-0.5" /><span>{missingAiModel ? tr('stocksPage.importDialog.noVisionModel') : errorMsg}</span></div>
              {missingAiModel && (
                <div className="flex flex-wrap gap-2 pl-6">
                  <Button type="button" size="sm" variant="secondary" className="h-7 text-[11px]" onClick={() => { setTab('csv'); resetPreview() }}>{tr('stocksPage.importDialog.switchToCsv')}</Button>
                  <Button type="button" size="sm" variant="outline" className="h-7 text-[11px]" onClick={() => { handleClose(false); navigate('/settings') }}>{tr('stocksPage.importDialog.goSettings')}</Button>
                </div>
              )}
            </div>
          )}
          {tab !== 'source' && preview && (
            <div className="rounded-lg border border-border/70 bg-card p-3 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[12px] font-semibold">{tr('stocksPage.importDialog.previewTitle', { count: items.length })}</span>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge variant="default" className="text-[10px]">{tr('stocksPage.importDialog.toCreate', { count: items.filter(i => i.action === 'create').length })}</Badge>
                  <Badge variant="secondary" className="text-[10px]">{tr('stocksPage.importDialog.toUpdate', { count: items.filter(i => i.action === 'update').length })}</Badge>
                  {preview.errors.length > 0 && <Badge variant="destructive" className="text-[10px]">{tr('stocksPage.importDialog.errorCount', { count: preview.errors.length })}</Badge>}
                </div>
              </div>
              <p className="text-[11px] text-muted-foreground">{tr('stocksPage.importDialog.preserveHint')}</p>
              {preview.errors.length > 0 && (
                <ul className="text-[11px] text-destructive bg-destructive/10 rounded p-2 space-y-0.5">
                  {preview.errors.map(err => <li key={`${err.row}-${err.error}`}>#{err.row}: {err.error}</li>)}
                </ul>
              )}
              {items.length > 0 && (
                <div className="max-h-56 overflow-auto scrollbar rounded border border-border/60">
                  <table className="w-full text-[12px]">
                    <thead className="bg-accent/40 text-[11px] text-muted-foreground sticky top-0">
                      <tr>
                        <th className="text-left px-2 py-1.5 font-medium">{tr('stocksPage.importDialog.colSymbol')}</th>
                        <th className="text-left px-2 py-1.5 font-medium">{tr('stocksPage.importDialog.colAccount')}</th>
                        <th className="text-right px-2 py-1.5 font-medium">{tr('stocksPage.importDialog.colQty')}</th>
                        <th className="text-right px-2 py-1.5 font-medium">{tr('stocksPage.importDialog.colCost')}</th>
                        <th className="text-center px-2 py-1.5 font-medium">{tr('stocksPage.importDialog.colAction')}</th>
                        <th className="w-8" />
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/50">
                      {items.map((item, idx) => (
                        <tr key={`${item.account_name}-${item.market}-${item.symbol}-${idx}`}>
                          <td className="px-2 py-1.5">
                            <div className="font-mono font-medium">{item.symbol} <span className="text-[10px] text-muted-foreground">{item.market}</span></div>
                            {item.stock_name && item.stock_name !== item.symbol && <div className="text-[10px] text-muted-foreground truncate max-w-[120px]">{item.stock_name}</div>}
                          </td>
                          <td className="px-2 py-1.5 text-[11px] text-muted-foreground">{item.account_name}</td>
                          <td className="px-2 py-1.5"><Input aria-label={`${item.symbol} ${tr('stocksPage.importDialog.colQty')}`} type="number" step="any" min="0" value={item.quantity} onChange={e => updateItem(idx, 'quantity', e.target.value)} className="h-7 w-20 ml-auto text-right font-mono text-[11px] px-1.5" /></td>
                          <td className="px-2 py-1.5"><Input aria-label={`${item.symbol} ${tr('stocksPage.importDialog.colCost')}`} type="number" step="any" min="0" value={item.cost_price} onChange={e => updateItem(idx, 'cost_price', e.target.value)} className="h-7 w-20 ml-auto text-right font-mono text-[11px] px-1.5" /></td>
                          <td className="px-2 py-1.5 text-center"><Badge variant={item.action === 'create' ? 'default' : 'secondary'} className="text-[10px]">{item.action === 'create' ? tr('stocksPage.importDialog.badgeCreate') : tr('stocksPage.importDialog.badgeUpdate')}</Badge></td>
                          <td className="px-1 py-1.5 text-center"><Button type="button" variant="ghost" size="sm" aria-label={tr('stocksPage.importDialog.removeRow')} className="h-6 w-6 p-0 text-muted-foreground hover:text-destructive" onClick={() => setItems(p => p.filter((_, i) => i !== idx))}><Trash2 className="w-3.5 h-3.5" /></Button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
          {tab !== 'source' && <div className="flex justify-end gap-2 pt-1">
            <Button type="button" variant="ghost" onClick={() => handleClose(false)}>{tr('stocksPage.messages.cancel')}</Button>
            {preview && (
              <Button type="button" disabled={items.length === 0 || busy !== null} onClick={handleApply}>
                {busy === 'apply' && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                {busy === 'apply' ? tr('stocksPage.importDialog.importing') : tr('stocksPage.importDialog.confirmImport', { count: items.length })}
              </Button>
            )}
          </div>}
        </div>
      </DialogContent>
    </Dialog>
  )
}

import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { marketsApi, type MarketSettings } from '@panwatch/api/markets'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Label } from '@panwatch/base-ui/components/ui/label'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@panwatch/base-ui/components/ui/select'
import { useConfirm } from '@panwatch/base-ui/components/ui/confirm-dialog'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { marketName, publishMarketSettings } from './MarketCatalog'
import { MarketIntegrationGuide } from './MarketIntegrationGuide'

function sameSelection(left: string[], right: string[]) {
  return left.length === right.length && left.every(id => right.includes(id))
}

export function MarketSettingsSection() {
  const { t, i18n } = useTranslation('configuration')
  const confirmAction = useConfirm()
  const { toast } = useToast()
  const [settings, setSettings] = useState<MarketSettings>()
  const [enabled, setEnabled] = useState<string[]>([])
  const [currency, setCurrency] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [latest, setLatest] = useState<MarketSettings>()
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    setError('')
    void marketsApi.settings(controller.signal).then(value => {
      if (controller.signal.aborted) return
      setSettings(value)
      setEnabled(value.enabled_ids)
      setCurrency(value.base_currency)
    }).catch(() => { if (!controller.signal.aborted) setError(t('marketPreferences.loadFailed')) })
    return () => controller.abort()
  }, [retry])

  const language = i18n.resolvedLanguage || i18n.language
  const displayCurrency = (value: string) => new Intl.DisplayNames(language, { type: 'currency' }).of(value) || value
  const closing = settings?.markets.filter(item => settings.enabled_ids.includes(item.id) && !enabled.includes(item.id)) ?? []
  const changed = Boolean(settings && (settings.state === 'repair_required' || !sameSelection(settings.enabled_ids, enabled) || settings.base_currency !== currency))
  useEffect(() => {
    if (!changed) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [changed])
  const impact = t('marketPreferences.impact', {
    markets: closing.map(entry => marketName(entry, language)).join(', '),
    positions: closing.reduce((sum, entry) => sum + entry.position_count, 0),
    alerts: closing.reduce((sum, entry) => sum + entry.enabled_alert_count, 0),
  })
  const reset = (value: MarketSettings) => {
    setSettings(value)
    setEnabled(value.enabled_ids)
    setCurrency(value.base_currency)
    setLatest(undefined)
    setError('')
  }
  const saved = (value: MarketSettings) => {
    reset(value)
    publishMarketSettings(value)
    toast(t('marketPreferences.saved'), 'success')
  }
  const save = async () => {
    if (!settings || busy || latest || !enabled.length || !changed) return
    setBusy(true)
    setError('')
    try {
      if (closing.length && !await confirmAction(
        [impact, t('marketPreferences.confirm'), ...(closing.some(entry => entry.paper_position_count) ? [t('marketPreferences.paperWarning')] : [])].join('\n\n'),
      )) return
      saved(await marketsApi.save({
        revision: settings.revision, catalog_version: settings.catalog_version,
        enabled_ids: enabled, base_currency: currency,
      }))
    } catch (cause) {
      const code = (cause as { errorCode?: string }).errorCode
      try {
        const current = await marketsApi.settings()
        if (sameSelection(current.enabled_ids, enabled) && current.base_currency === currency && current.state === 'ready') {
          saved(current)
        } else if (current.revision !== settings.revision || current.catalog_version !== settings.catalog_version) {
          setLatest(current)
          publishMarketSettings(current)
          setError(t('marketPreferences.conflict'))
        } else {
          setError(cause instanceof Error ? cause.message : t('marketPreferences.saveFailed'))
        }
      } catch {
        setError(code === 'market_settings_conflict' || code === 'market_catalog_changed' ? t('marketPreferences.conflict') : t('marketPreferences.saveFailed'))
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <section id="sec-markets" className="card space-y-4 p-4 md:p-6 lg:col-span-12" aria-labelledby="market-preferences-title">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 id="market-preferences-title" className="text-[13px] font-semibold">{t('marketPreferences.title')}</h3>
          <p className="mt-1 text-xs text-muted-foreground">{t('marketPreferences.description')}</p>
        </div>
        <MarketIntegrationGuide />
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {!settings && <div aria-live="polite">{error
        ? <Button variant="outline" onClick={() => setRetry(value => value + 1)}>{t('marketPreferences.retry')}</Button>
        : <p className="text-sm text-muted-foreground">{t('marketPreferences.loading')}</p>}</div>}
      {settings && <>
        {settings.state === 'repair_required' && <p className="text-sm text-destructive">{t('marketPreferences.repair')}</p>}
        {settings.unavailable_ids.length > 0 && <p className="text-sm text-muted-foreground">{t('marketPreferences.unavailable', { ids: settings.unavailable_ids.join(', ') })}</p>}
        <p className="text-sm font-medium">{t('marketPreferences.enabledCount', { count: enabled.length, total: settings.markets.length })}</p>
        <div className="grid gap-2 md:grid-cols-3">
          {settings.markets.map(item => {
            const selected = enabled.includes(item.id)
            const id = `market-preference-${item.id}`
            return (
              <div key={item.id} className="flex min-w-0 items-center justify-between gap-3 rounded-lg border border-border px-3 py-2.5">
                <div className="min-w-0">
                  <Label htmlFor={id}>{marketName(item, language)}</Label>
                  <p className="text-xs text-muted-foreground">{item.id} · {item.currency}</p>
                  {item.features?.quote && item.features.quote.state !== 'available' && <p className="text-xs text-muted-foreground">{t('marketPreferences.quoteUnavailable')}</p>}
                </div>
                <Switch id={id} checked={selected} aria-describedby="market-preferences-minimum"
                  disabled={busy || Boolean(latest) || (selected && enabled.length === 1)}
                  onCheckedChange={checked => setEnabled(previous => checked
                    ? [...previous, item.id]
                    : previous.length > 1 ? previous.filter(value => value !== item.id) : previous)} />
              </div>
            )
          })}
        </div>
        <p id="market-preferences-minimum" className="text-xs text-muted-foreground">{t(enabled.length === 1 ? 'marketPreferences.lastMarket' : 'marketPreferences.minimum')}</p>
        <div className="space-y-2 border-t border-border pt-4">
          <Label htmlFor="market-base-currency">{t('marketPreferences.baseCurrency')}</Label>
          <Select value={currency} onValueChange={setCurrency} disabled={busy || Boolean(latest)}>
            <SelectTrigger id="market-base-currency" aria-describedby="market-base-hint" className="w-full sm:w-52">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>{settings.base_currency_options.map(value => (
              <SelectItem key={value} value={value}>{displayCurrency(value)} · {value}</SelectItem>
            ))}</SelectContent>
          </Select>
          <p id="market-base-hint" className="text-xs text-muted-foreground">{t('marketPreferences.baseHint')}</p>
        </div>
        {changed && <div className="space-y-1 text-xs text-muted-foreground" aria-live="polite">
          {closing.length > 0 && <p>{impact}</p>}
          {settings.base_currency !== currency && <p>{t('marketPreferences.currencyChange', { before: settings.base_currency, after: currency })}</p>}
        </div>}
        {latest ? <div className="space-y-2 border-t border-border pt-3">
          <p className="text-xs text-muted-foreground">{t('marketPreferences.latest', { markets: latest.enabled_ids.join(', '), currency: latest.base_currency })}</p>
          <Button variant="outline" onClick={() => reset(latest)}>{t('marketPreferences.useLatest')}</Button>
        </div> : <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" disabled={!changed || busy} onClick={() => reset(settings)}>{t('marketPreferences.discard')}</Button>
          <Button disabled={!changed || !enabled.length || busy} onClick={() => void save()}>{t('marketPreferences.save')}</Button>
        </div>}
      </>}
    </section>
  )
}

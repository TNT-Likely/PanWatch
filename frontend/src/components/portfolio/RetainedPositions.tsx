import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@panwatch/base-ui/components/ui/select'
import { formatQuantity } from '@/lib/position-quantity'
import { loadRetainedPositions, type PositionScope, type RetainedPosition } from '@/lib/portfolio-valuation'
import { useMarketCatalog } from '@/components/MarketCatalog'

export function RetainedPositions({ scope, accountId }: { scope: Exclude<PositionScope, 'active'>; accountId?: number }) {
  const { t, i18n } = useTranslation('configuration')
  const catalog = useMarketCatalog()
  const [rows, setRows] = useState<RetainedPosition[]>()
  const [failed, setFailed] = useState(false)
  const [market, setMarket] = useState('ALL')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setRows(undefined)
    setFailed(false)
    setMarket('ALL')
    void loadRetainedPositions(scope, controller.signal, accountId).then(result => {
      if (controller.signal.aborted) return
      if (catalog && (result.revision !== catalog.revision || result.catalog_version !== catalog.catalog_version)) {
        setFailed(true)
      } else {
        setRows(result.items)
      }
    }).catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [scope, accountId, retry, catalog])
  const markets = Array.from(new Set(rows?.map(row => row.market)))
  const visible = rows?.filter(row => market === 'ALL' || row.market === market)
  const money = (value: number, currency: string | null) =>
    `${new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 4 }).format(value)}${currency ? ` ${currency}` : ''}`

  return (
    <section className="card space-y-3 p-4" aria-label={t(scope === 'disabled' ? 'marketPreferences.disabled' : 'marketPreferences.unavailablePositions', { count: rows?.length ?? 0 })}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">{t('marketPreferences.archiveHint')}</p>
        <Button variant="outline" asChild><Link to="/settings#sec-markets">{t('marketPreferences.openSettings')}</Link></Button>
      </div>
      {markets.length > 1 && <Select value={market} onValueChange={setMarket}>
        <SelectTrigger aria-label={t('marketPreferences.filterMarket')} className="w-full sm:w-48"><SelectValue /></SelectTrigger>
        <SelectContent>
          <SelectItem value="ALL">{t('marketPreferences.allMarkets')}</SelectItem>
          {markets.map(value => <SelectItem key={value} value={value}>{value}</SelectItem>)}
        </SelectContent>
      </Select>}
      {failed ? <div role="alert" className="space-y-2 text-sm">
        <p>{t('marketPreferences.archiveFailed')}</p><Button variant="outline" onClick={() => setRetry(value => value + 1)}>{t('marketPreferences.retry')}</Button>
      </div> : !visible ? <p role="status" className="text-sm text-muted-foreground">{t('marketPreferences.loadingPositions')}</p>
        : visible.length === 0 ? <p className="text-sm text-muted-foreground">{t('marketPreferences.archiveEmpty')}</p>
          : <ul className="divide-y divide-border">
            {visible.map(row => <li key={row.id} className="grid gap-2 py-2.5 sm:grid-cols-[minmax(12rem,1fr)_auto]">
              <div>
                <div className="text-sm font-medium">{row.name || row.symbol} <span className="text-xs font-normal text-muted-foreground">{row.market}:{row.symbol}</span></div>
                <p className="text-xs text-muted-foreground">{row.account_name} · {t('marketPreferences.quantity', { amount: formatQuantity(row.quantity) })}</p>
              </div>
              <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs sm:text-right">
                <div><dt className="text-muted-foreground">{t('marketPreferences.originalCost')}</dt><dd className="font-mono">{money(row.cost_price, row.currency)}</dd></div>
                <div><dt className="text-muted-foreground">{t('marketPreferences.originalCostTotal')}</dt><dd className="font-mono">{money(row.cost_amount, row.currency)}</dd></div>
              </dl>
            </li>)}
          </ul>}
    </section>
  )
}

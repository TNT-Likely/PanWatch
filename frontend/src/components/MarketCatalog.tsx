import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { marketsApi, type MarketCatalog, type MarketEntry, type MarketSettings } from '@panwatch/api/markets'
import { Button } from '@panwatch/base-ui/components/ui/button'

const Context = createContext<MarketCatalog | null>(null)
const LoadStateContext = createContext<'loading' | 'ready' | 'error'>('ready')
const CHANGE_KEY = 'panwatch.market-preferences'
const RELOAD_EVENT = 'panwatch.market-catalog-reload'
const LEGACY_MARKETS: MarketEntry[] = [
  { id: 'CN', currency: 'CNY', names: { 'zh-CN': 'A股', 'en-US': 'A shares' } },
  { id: 'HK', currency: 'HKD', names: { 'zh-CN': '港股', 'en-US': 'Hong Kong' } },
  { id: 'US', currency: 'USD', names: { 'zh-CN': '美股', 'en-US': 'US' } },
]

export function marketName(entry: MarketEntry, language: string) {
  return entry.names[language] ?? entry.names['en-US'] ?? entry.id
}

export function useMarketCatalog() {
  return useContext(Context)
}

export function useMarketOptions() {
  const catalog = useMarketCatalog()
  const { i18n } = useTranslation()
  const language = i18n.resolvedLanguage || i18n.language
  return useMemo(() => (catalog?.markets ?? LEGACY_MARKETS).map(entry => ({
    ...entry,
    value: entry.id,
    label: marketName(entry, language),
  })), [catalog, language])
}

export function publishMarketSettings(settings: MarketSettings) {
  window.dispatchEvent(new CustomEvent<MarketSettings>(CHANGE_KEY, { detail: settings }))
  try { localStorage.setItem(CHANGE_KEY, JSON.stringify([settings.revision, settings.catalog_version])) } catch { /* optional cross-tab delivery */ }
}

export function reloadMarketCatalog() {
  window.dispatchEvent(new Event(RELOAD_EVENT))
}

export function MarketCatalogProvider({ children }: { children: ReactNode }) {
  const [catalog, setCatalog] = useState<MarketCatalog | null>(null)
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'error'>('loading')
  const update = useCallback((next: MarketCatalog) => {
    setCatalog(current => current?.revision === next.revision && current?.catalog_version === next.catalog_version ? current : next)
  }, [])

  useEffect(() => {
    let pending: AbortController | undefined
    const load = (waitForCatalog = false) => {
      pending?.abort()
      if (waitForCatalog) setLoadState('loading')
      const request = new AbortController()
      pending = request
      void marketsApi.catalog(request.signal).then(next => {
        if (request.signal.aborted) return
        update(next)
        setLoadState('ready')
      }).catch(() => { if (!request.signal.aborted) setLoadState(previous => previous === 'ready' ? previous : 'error') })
    }
    const saved = (event: Event) => {
      pending?.abort()
      const settings = (event as CustomEvent<MarketSettings>).detail
      const { revision, catalog_version, base_currency, enabled_ids } = settings
      update({
        revision, catalog_version, base_currency,
        markets: settings.markets.filter(entry => enabled_ids.includes(entry.id)),
        disabled_ids: settings.markets.filter(entry => !enabled_ids.includes(entry.id)).map(entry => entry.id),
      })
      load()
    }
    const reload = () => load(true)
    const storage = (event: StorageEvent) => { if (event.key === CHANGE_KEY) reload() }
    const focus = () => { if (!document.hidden) load() }
    load()
    const timer = window.setInterval(focus, 30_000)
    window.addEventListener(CHANGE_KEY, saved)
    window.addEventListener(RELOAD_EVENT, reload)
    window.addEventListener('storage', storage)
    window.addEventListener('focus', focus)
    document.addEventListener('visibilitychange', focus)
    return () => {
      pending?.abort()
      window.clearInterval(timer)
      window.removeEventListener(CHANGE_KEY, saved)
      window.removeEventListener(RELOAD_EVENT, reload)
      window.removeEventListener('storage', storage)
      window.removeEventListener('focus', focus)
      document.removeEventListener('visibilitychange', focus)
    }
  }, [update])

  return <Context.Provider value={catalog}><LoadStateContext.Provider value={loadState}>{children}</LoadStateContext.Provider></Context.Provider>
}

export function MarketScopedPage({ children }: { children: ReactNode }) {
  const catalog = useMarketCatalog()
  const loadState = useContext(LoadStateContext)
  const { t } = useTranslation('configuration')
  if (loadState === 'loading') return <p role="status" className="card p-4 text-muted-foreground">{t('marketPreferences.loading')}</p>
  if (loadState === 'error') return <div className="card p-4" role="alert">
    <p className="mb-2 text-sm">{t('marketPreferences.loadFailed')}</p>
    <Button variant="outline" onClick={reloadMarketCatalog}>{t('marketPreferences.retry')}</Button>
  </div>
  return <div className="contents" key={JSON.stringify([catalog?.revision, catalog?.catalog_version])}>{children}</div>
}

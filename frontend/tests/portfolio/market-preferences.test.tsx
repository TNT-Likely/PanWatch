import { render, cleanup, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { ConfirmProvider } from '@panwatch/base-ui/components/ui/confirm-dialog'
import { fetchAPI } from '@panwatch/api/client'
import { marketsApi, type MarketSettings } from '@panwatch/api/markets'
import { MarketSettingsSection } from '@/components/MarketSettingsSection'
import { MarketCatalogProvider, MarketScopedPage } from '@/components/MarketCatalog'
import StocksPage from '@/pages/Stocks'
import { MarketColorProvider } from '@/hooks/use-market-colors'

vi.mock('@panwatch/api/client', async importOriginal => ({
  ...await importOriginal<typeof import('@panwatch/api/client')>(),
  fetchAPI: vi.fn(),
}))

const markets = [
  { id: 'CN', names: { 'zh-CN': 'A 股' }, currency: 'CNY', position_count: 0, enabled_alert_count: 0 },
  { id: 'HK', names: { 'zh-CN': '港股' }, currency: 'HKD', position_count: 1, enabled_alert_count: 1 },
  { id: 'US', names: { 'zh-CN': '美股' }, currency: 'USD', position_count: 0, enabled_alert_count: 0 },
]
const settings: MarketSettings = {
  state: 'ready', revision: 'r1', catalog_version: 'c1', enabled_ids: ['HK'], markets,
  base_currency: 'HKD', base_currency_options: ['CNY', 'HKD', 'USD'], unavailable_ids: [],
}
const labels = { title: '确认', confirm: '确认', cancel: '取消' }
afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear() })

it('opens the market integration guide and restores focus on dismissal without saving settings', async () => {
  vi.spyOn(marketsApi, 'settings').mockResolvedValue(settings)
  const save = vi.spyOn(marketsApi, 'save')
  const user = userEvent.setup()
  render(<ConfirmProvider labels={labels}><MarketSettingsSection /></ConfirmProvider>)
  await screen.findByRole('switch', { name: '港股' })
  const trigger = screen.getByRole('button', { name: '接入新市场' })

  await user.tab()
  expect(document.activeElement).toBe(trigger)
  await user.keyboard('{Enter}')
  const guide = screen.getByRole('dialog', { name: '接入新市场' })
  expect(within(guide).getByText('src/platform/markets/definitions/<id>/market.yaml')).toBeTruthy()
  const download = within(guide).getByRole('link', { name: '下载 YAML 模板' })
  expect(download.getAttribute('href')).toBe('/guides/market.example.yaml')
  expect(download.getAttribute('download')).toBe('market.example.yaml')
  await user.keyboard('{Escape}')
  expect(screen.queryByRole('dialog')).toBeNull()
  await waitFor(() => expect(document.activeElement).toBe(trigger))
  expect(save).not.toHaveBeenCalled()
})

it('keeps the last market enabled and saves a replacement market with a new base currency in one request', async () => {
  vi.spyOn(marketsApi, 'settings').mockResolvedValue(settings)
  const save = vi.spyOn(marketsApi, 'save').mockResolvedValue({
    ...settings, revision: 'r2', enabled_ids: ['US'], base_currency: 'USD',
  })
  const user = userEvent.setup()
  render(<ConfirmProvider labels={labels}><MarketSettingsSection /></ConfirmProvider>)
  const hk = await screen.findByRole('switch', { name: '港股' }) as HTMLButtonElement
  expect(hk.disabled).toBe(true)
  await user.click(screen.getByRole('switch', { name: '美股' }))
  await user.click(hk)
  await user.click(screen.getByRole('combobox', { name: '主货币' }))
  await user.click(screen.getByRole('option', { name: /USD/ }))
  await user.click(screen.getByRole('button', { name: '保存更改' }))
  const dialog = screen.getByRole('dialog')
  await user.click(within(dialog).getByRole('button', { name: '取消' }))
  expect(save).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '保存更改' }))
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '确认' }))
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
  expect(save).toHaveBeenCalledWith({ revision: 'r1', catalog_version: 'c1', enabled_ids: ['US'], base_currency: 'USD' })
  await waitFor(() => expect((screen.getByRole('switch', { name: '美股' }) as HTMLButtonElement).disabled).toBe(true))
})

it('hides currency suffixes by default, collapses scope/account/market filters into a popover, and displays archived holdings on demand', async () => {
  const marketVersion = { revision: 'r1', catalog_version: 'c1' }
  const asMetric = (value: number) => ({ value, coverage: 'complete' })
  const total = { market_value: asMetric(0), cost: asMetric(0), cash: asMetric(200), assets: asMetric(200),
    unrealized_pnl: asMetric(0), daily_pnl: asMetric(0), unrealized_pnl_pct: null }
  vi.mocked(fetchAPI).mockImplementation(async path => {
    if (path === '/markets') return { ...marketVersion, base_currency: 'USD', markets: [markets[0], markets[2]], disabled_ids: ['HK'] }
    if (path.startsWith('/portfolio/summary?valuation=base')) return {
      ...marketVersion, base_currency: 'USD', disabled_position_count: 1, unavailable_position_count: 0, total,
      accounts: [
        { id: 1, name: '账户甲', positions: [], total, cash: { amount: 1500, currency: 'CNY', amount_base: 200 } },
        { id: 2, name: '账户乙', positions: [], total: { ...total, cash: asMetric(0), assets: asMetric(0) }, cash: { amount: 0, currency: 'USD', amount_base: 0 } },
      ],
    }
    if (path === '/portfolio/disabled-positions') return { ...marketVersion, items: [{
      id: 12, account_id: 1, account_name: '账户甲', market: 'HK', symbol: '00700', name: '示例乙',
      cost_price: 22.5, cost_amount: 2250, quantity: 100, currency: 'HKD',
    }] }
    if (path.startsWith('/suggestions')) return {}
    return []
  })
  const user = userEvent.setup()
  render(<MemoryRouter><MarketColorProvider><MarketCatalogProvider><MarketScopedPage><StocksPage /></MarketScopedPage></MarketCatalogProvider></MarketColorProvider></MemoryRouter>)

  // Default: currency suffix hidden, filter selects collapsed inside popover
  expect((await screen.findAllByText('200.00')).length).toBeGreaterThan(0)
  expect(screen.queryByText('200.00 USD')).toBeNull()
  expect(screen.queryByRole('button', { name: '已启用市场' })).toBeNull()
  expect(screen.queryByRole('combobox', { name: '全部启用账户' })).toBeNull()
  expect(screen.queryByRole('combobox', { name: '按市场筛选' })).toBeNull()
  expect(screen.queryByText('示例乙')).toBeNull()

  // Open filter popover, toggle currency suffix on, then dismiss via Escape and check focus restoration
  const filterTrigger = screen.getByRole('button', { name: '筛选' })
  await user.click(filterTrigger)
  expect(screen.getByRole('combobox', { name: '全部启用账户' })).toBeTruthy()
  expect(screen.getByRole('combobox', { name: '按市场筛选' })).toBeTruthy()
  await user.click(screen.getByRole('switch', { name: /显示币种/ }))
  expect(screen.getAllByText('200.00 USD').length).toBeGreaterThan(0)
  await user.keyboard('{Escape}')
  await waitFor(() => expect(document.activeElement).toBe(filterTrigger))

  // Switch to disabled holdings via filter popover
  await user.click(filterTrigger)
  await user.click(screen.getByRole('button', { name: '已关闭市场（1）' }))
  await screen.findByText('示例乙')
  expect(screen.getByText('2,250 HKD')).toBeTruthy()
  expect(screen.queryByText('200.00 USD')).toBeNull()
  expect(vi.mocked(fetchAPI).mock.calls.filter(([path]) => path === '/quotes/batch')).toHaveLength(0)

  // Return to active holdings via filter popover
  await user.click(filterTrigger)
  await user.click(screen.getByRole('button', { name: '已启用市场' }))
  expect(screen.queryByText('示例乙')).toBeNull()
  expect(screen.getAllByText('200.00 USD').length).toBeGreaterThan(0)
})

import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchAPI, portfolioApi } from '@panwatch/api'
import { klinesApi } from '@panwatch/api/klines'
import { useMarketCatalog } from '@/components/MarketCatalog'
import StocksPage from '@/pages/Stocks'
import { MarketColorProvider } from '@/hooks/use-market-colors'
import { loadPortfolioValuation } from '@/lib/portfolio-valuation'
import type { PortfolioSummary, Position } from '@/lib/portfolio-quotes'

vi.mock('@panwatch/api', async importOriginal => ({
  ...await importOriginal<typeof import('@panwatch/api')>(),
  fetchAPI: vi.fn(),
}))
vi.mock('@panwatch/api/klines', () => ({ klinesApi: { summaryBatch: vi.fn() } }))
vi.mock('@/components/MarketCatalog', async importOriginal => ({
  ...await importOriginal<typeof import('@/components/MarketCatalog')>(),
  useMarketCatalog: vi.fn(() => null),
}))
vi.mock('@/lib/portfolio-valuation', async importOriginal => ({
  ...await importOriginal<typeof import('@/lib/portfolio-valuation')>(),
  loadPortfolioValuation: vi.fn(),
}))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.clearAllMocks()
  vi.mocked(useMarketCatalog).mockReturnValue(null)
  localStorage.clear()
})

it('closes the CSV import and shows the committed holding while valuation is pending', async () => {
  const scope = { revision: 'fixture', catalog_version: 'fixture', base_currency: 'CNY' }
  vi.mocked(useMarketCatalog).mockReturnValue({ ...scope, markets: [] })
  const total = {
    total_market_value: 0, total_cost: 0, total_pnl: 0, total_pnl_pct: 0,
    total_daily_pnl: 0, total_assets: 0, available_funds: 0,
  }
  const position: Position = {
    id: 1, stock_id: 1, symbol: '600987', name: 'Imported holding', market: 'CN',
    quantity: 100, cost_price: 12.25, trading_style: 'long', invested_amount: null,
    current_price: null, current_price_cny: null, change_pct: null, market_value: null,
    market_value_cny: null, pnl: null, pnl_pct: null, daily_pnl: null, daily_pnl_pct: null, exchange_rate: null,
  }
  let saved = false
  vi.mocked(fetchAPI).mockResolvedValue([])
  vi.mocked(klinesApi.summaryBatch).mockResolvedValue([])
  const getPortfolio = (): PortfolioSummary => ({
    ...scope, total, accounts: [{ ...total, id: 1, name: 'CSV account', positions: saved ? [position] : [] }],
  })
  vi.mocked(loadPortfolioValuation).mockImplementation(includeQuotes =>
    includeQuotes ? new Promise(() => {}) : Promise.resolve(getPortfolio()),
  )
  vi.spyOn(portfolioApi, 'parseCsvImport').mockResolvedValue({
    dry_run: true,
    summary: { total_rows: 1, to_create: 1, to_update: 0, error_count: 0, accounts_to_create: [], stocks_to_create: ['CN:600987'], preserves_unspecified_holdings: true },
    items: [{
      row: 1, action: 'create', account_id: 1, account_name: 'CSV account', symbol: position.symbol,
      market: position.market, stock_name: position.name, quantity: position.quantity, cost_price: position.cost_price,
      trading_style: position.trading_style, previous_quantity: null, previous_cost_price: null,
    }],
    errors: [],
  })
  vi.spyOn(portfolioApi, 'applyPositionImport').mockImplementation(async () => {
    saved = true
    return { dry_run: false, created: 1, updated: 0, accounts_created: [], stocks_created: ['CN:600987'] }
  })

  const user = userEvent.setup()
  render(<MemoryRouter><MarketColorProvider><StocksPage /></MarketColorProvider></MemoryRouter>)
  await screen.findByText('CSV account')
  await user.click(screen.getAllByRole('button', { name: /^(导入持仓|Import)$/ })[0])
  const dialog = within(screen.getByRole('dialog'))
  await user.click(dialog.getByRole('tab', { name: /CSV/i }))
  await user.type(dialog.getByRole('textbox'), 'symbol,quantity,cost_price\n600987,100,12.25')
  await user.click(dialog.getByRole('button', { name: /解析并预览|Preview import/i }))
  await user.click(await dialog.findByRole('button', { name: /确认导入|Confirm import/i }))

  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(screen.getAllByRole('button', { name: position.name }).length).toBeGreaterThan(0)
  expect(vi.mocked(loadPortfolioValuation).mock.calls.filter(([includeQuotes]) => includeQuotes).length).toBeGreaterThan(1)
})

describe('portfolio mutations while K-line summaries are slow', () => {
  it('shows a new account without waiting for or reloading K-lines and quotes', async () => {
    let saved = false
    const account = { id: 1, name: 'New account', available_funds: 0, positions: [] }
    vi.mocked(klinesApi.summaryBatch).mockImplementation(() => new Promise(() => {}))
    vi.mocked(fetchAPI).mockImplementation(async (path, options) => {
      if (path === '/stocks') return [{ id: 1, symbol: '600519', name: 'Stock', market: 'CN', agents: [] }]
      if (path === '/accounts' && options?.method === 'POST') { saved = true; return account }
      if (path.startsWith('/portfolio/summary')) return {
        accounts: saved ? [account] : [],
        total: { total_market_value: 0, total_cost: 0, total_pnl: 0,
          total_pnl_pct: 0, total_daily_pnl: 0, available_funds: 0, total_assets: 0 },
      }
      if (path === '/quotes/batch') return [{ symbol: '600519', market: 'CN', current_price: 10, change_pct: null, daily_move_status: 'closed' }]
      if (path === '/stocks/markets/status') return [{ code: 'CN', status: 'closed', status_text: '休市', is_trading: false, sessions: [], local_time: '12:00' }]
      if (path.startsWith('/suggestions')) return {}
      if (path === '/price-alerts') return []
      throw new Error(`Unexpected request: ${path}`)
    })
    const user = userEvent.setup()
    render(<MemoryRouter><MarketColorProvider><StocksPage /></MarketColorProvider></MemoryRouter>)
    await waitFor(() => expect(klinesApi.summaryBatch).toHaveBeenCalledTimes(1))
    const quotesBefore = vi.mocked(fetchAPI).mock.calls.filter(([path]) => path === '/quotes/batch').length
    await user.click(screen.getAllByRole('button', { name: '添加账户' })[0])
    const dialog = screen.getByRole('dialog')
    await user.type(within(dialog).getByPlaceholderText('账户名称'), 'New account')
    await user.click(within(dialog).getByRole('button', { name: '创建' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await screen.findByText('New account')
    expect(klinesApi.summaryBatch).toHaveBeenCalledTimes(1)
    expect(vi.mocked(fetchAPI).mock.calls.filter(([path]) => path === '/quotes/batch')).toHaveLength(quotesBefore)
  })

  it('updates holding quantity using the displayed price while summaries remain pending', async () => {
    let quantity = 100
    vi.mocked(klinesApi.summaryBatch).mockImplementation(() => new Promise(() => {}))
    vi.mocked(fetchAPI).mockImplementation(async (path, options) => {
      if (path === '/stocks') return [{ id: 1, symbol: '600519', name: 'Stock', market: 'CN', agents: [] }]
      if (path === '/positions/1' && options?.method === 'PUT') {
        quantity = JSON.parse(String(options.body)).quantity
        return { id: 1 }
      }
      if (path.startsWith('/portfolio/summary')) return {
        accounts: [{ id: 1, name: 'Account', available_funds: 0, positions: [{
          id: 1, stock_id: 1, symbol: '600519', name: 'Stock', market: 'CN',
          cost_price: 8, quantity, invested_amount: null, trading_style: '',
          current_price: null, change_pct: null, daily_move_status: 'closed',
        }] }],
        total: { total_market_value: 0, total_cost: 0, total_pnl: 0,
          total_pnl_pct: 0, total_daily_pnl: 0, available_funds: 0, total_assets: 0 },
      }
      if (path === '/quotes/batch') return [{ symbol: '600519', market: 'CN', current_price: 10, change_pct: null, daily_move_status: 'closed' }]
      if (path === '/stocks/markets/status') return []
      if (path.startsWith('/suggestions')) return {}
      if (path === '/price-alerts') return []
      throw new Error(`Unexpected request: ${path}`)
    })
    const user = userEvent.setup()
    render(<MemoryRouter><MarketColorProvider><StocksPage /></MarketColorProvider></MemoryRouter>)
    await waitFor(() => expect(klinesApi.summaryBatch).toHaveBeenCalledTimes(1))
    const quotesBefore = vi.mocked(fetchAPI).mock.calls.filter(([path]) => path === '/quotes/batch').length
    await user.click(screen.getAllByRole('button', { name: '编辑持仓' })[0])
    const dialog = screen.getByRole('dialog')
    const input = within(dialog).getByPlaceholderText('0')
    await user.clear(input)
    await user.type(input, '250')
    await user.click(within(dialog).getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.getAllByText('250').length).toBeGreaterThan(0))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getAllByText('10.00').length).toBeGreaterThan(0)
    expect(klinesApi.summaryBatch).toHaveBeenCalledTimes(1)
    expect(vi.mocked(fetchAPI).mock.calls.filter(([path]) => path === '/quotes/batch')).toHaveLength(quotesBefore)
  })

  it.each(['0.5', '0.22'])('saves a fractional holding quantity (%s) instead of truncating it', async (typed) => {
    let quantity: number | undefined
    vi.mocked(klinesApi.summaryBatch).mockImplementation(() => new Promise(() => {}))
    vi.mocked(fetchAPI).mockImplementation(async (path, options) => {
      if (path === '/stocks') return [{ id: 1, symbol: '600519', name: 'Stock', market: 'CN', agents: [] }]
      if (path === '/positions/1' && options?.method === 'PUT') {
        quantity = JSON.parse(String(options.body)).quantity
        return { id: 1 }
      }
      if (path.startsWith('/portfolio/summary')) return {
        accounts: [{ id: 1, name: 'Account', available_funds: 0, positions: [{
          id: 1, stock_id: 1, symbol: '600519', name: 'Stock', market: 'CN',
          cost_price: 8, quantity: 100, invested_amount: null, trading_style: '',
          current_price: null, change_pct: null, daily_move_status: 'closed',
        }] }],
        total: { total_market_value: 0, total_cost: 0, total_pnl: 0,
          total_pnl_pct: 0, total_daily_pnl: 0, available_funds: 0, total_assets: 0 },
      }
      if (path === '/quotes/batch') return [{ symbol: '600519', market: 'CN', current_price: 10, change_pct: null, daily_move_status: 'closed' }]
      if (path === '/stocks/markets/status') return []
      if (path.startsWith('/suggestions')) return {}
      if (path === '/price-alerts') return []
      throw new Error(`Unexpected request: ${path}`)
    })
    const user = userEvent.setup()
    render(<MemoryRouter><MarketColorProvider><StocksPage /></MarketColorProvider></MemoryRouter>)
    await waitFor(() => expect(klinesApi.summaryBatch).toHaveBeenCalledTimes(1))
    await user.click(screen.getAllByRole('button', { name: '编辑持仓' })[0])
    const dialog = screen.getByRole('dialog')
    const input = within(dialog).getByPlaceholderText('0')
    await user.clear(input)
    await user.type(input, typed)
    await user.click(within(dialog).getByRole('button', { name: '保存' }))
    await waitFor(() => expect(quantity).toBe(Number(typed)))
  })
})

it('reveals portfolio metadata and suggestions while quotes and K-lines are pending', async () => {
  vi.mocked(klinesApi.summaryBatch).mockImplementation(() => new Promise(() => {}))
  vi.mocked(fetchAPI).mockImplementation(async path => {
    if (path === '/stocks') return [{ id: 1, symbol: '601238', name: '广汽集团', market: 'CN', agents: [] }]
    if (path.startsWith('/portfolio/summary')) return {
      accounts: [{ id: 1, name: 'Fast metadata account', available_funds: 0,
        positions: [{ id: 1, stock_id: 1, symbol: '601238', name: '广汽集团', market: 'CN', cost_price: 10, quantity: 100, current_price: null, pnl: null }] }],
      total: { total_market_value: 0, total_cost: 1000, total_pnl: -1000, total_pnl_pct: -100, total_daily_pnl: 0, available_funds: 0, total_assets: 0 },
    }
    if (path === '/quotes/batch') return new Promise(() => {})
    if (path.startsWith('/suggestions')) return { '601238': { id: 1, action: 'watch', action_label: '观望', signal: '快建议', reason: '观察', agent_name: 'premarket_outlook' } }
    return []
  })
  render(<MemoryRouter><MarketColorProvider><StocksPage /></MarketColorProvider></MemoryRouter>)
  expect(await screen.findByText('Fast metadata account')).toBeTruthy()
  expect(screen.getAllByRole('button', { name: '添加账户' })[0]).toBeTruthy()
  expect(document.body.textContent).not.toContain('-100.00%')
  await waitFor(() => expect(klinesApi.summaryBatch).toHaveBeenCalledTimes(1))
  expect(vi.mocked(fetchAPI).mock.calls.some(([path]) => path === '/portfolio/summary?include_quotes=false&refresh_exchange_rates=false')).toBe(true)
})

import { fetchAPI } from '@panwatch/api/client'
import type { MarketVersion } from '@panwatch/api/markets'
import type { PortfolioSummary, Position } from './portfolio-quotes'

export interface ValuationMetric {
  value: number | null
  known_value?: number | null
  coverage: 'complete' | 'partial' | 'unavailable'
  missing?: Array<{ position_id?: number; reason: string }>
}

export type ValuationTotals = Record<'market_value' | 'cost' | 'unrealized_pnl' | 'daily_pnl' | 'cash' | 'assets', ValuationMetric> & {
  unrealized_pnl_pct: number | null
}

type BasePosition = Omit<Position, 'current_price_cny' | 'market_value_cny' | 'pnl' | 'daily_pnl' | 'exchange_rate'> & {
  currency: string | null
  market_value_base: number | null
  pnl_base: number | null
  daily_pnl_base: number | null
}

interface BasePortfolio extends MarketVersion {
  base_currency: string
  disabled_position_count: number
  unavailable_position_count: number
  total: ValuationTotals
  accounts: Array<{
    id: number
    name: string
    cash: { currency: string; amount: number; amount_base: number | null }
    disabled_position_count?: number
    unavailable_position_count?: number
    total: ValuationTotals
    positions: BasePosition[]
  }>
}

export interface RetainedPosition {
  id: number
  account_id: number
  account_name: string
  market: string
  symbol: string
  name: string
  quantity: number
  currency: string | null
  cost_price: number
  cost_amount: number
}

export type PositionScope = 'active' | 'disabled' | 'unavailable'

function displayTotals(total: ValuationTotals) {
  return {
    total_market_value: total.market_value.value ?? 0,
    total_cost: total.cost.value ?? 0,
    total_pnl: total.unrealized_pnl.value ?? 0,
    total_pnl_pct: total.unrealized_pnl_pct ?? 0,
    total_daily_pnl: total.daily_pnl.value ?? 0,
    total_assets: total.assets.value ?? 0,
    available_funds: total.cash.value ?? 0,
    valuation: total,
  }
}

export async function loadPortfolioValuation(
  includeQuotes: boolean, signal?: AbortSignal, accountId?: number,
): Promise<PortfolioSummary> {
  const params = new URLSearchParams({
    valuation: 'base',
    include_quotes: String(includeQuotes),
    refresh_exchange_rates: String(includeQuotes),
  })
  if (accountId) params.set('account_id', String(accountId))
  const data = await fetchAPI<BasePortfolio>(`/portfolio/summary?${params}`, { signal })

  return {
    ...data,
    total: displayTotals(data.total),
    accounts: data.accounts.map(account => ({
      ...account,
      ...displayTotals(account.total),
      positions: account.positions.map(position => ({
        ...position, currency: position.currency ?? undefined,
        current_price_cny: null,
        market_value_cny: null,
        pnl: position.pnl_base,
        daily_pnl: position.daily_pnl_base,
        exchange_rate: null,
      })),
    })),
  }
}

export function loadRetainedPositions(
  scope: Exclude<PositionScope, 'active'>, signal?: AbortSignal, accountId?: number,
) {
  const query = accountId ? `?account_id=${accountId}` : ''
  return fetchAPI<MarketVersion & { items: RetainedPosition[] }>(`/portfolio/${scope}-positions${query}`, { signal })
}

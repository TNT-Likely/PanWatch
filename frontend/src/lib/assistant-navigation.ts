export interface AssistantPortfolioTarget {
  view: 'kline'
  symbol: string
  market: string
}

const SYMBOL_PATTERN = /^[A-Za-z0-9.]{1,32}$/
const MARKET_PATTERN = /^(?!ALL$)[A-Z][A-Z0-9]{1,15}$/

export function parseAssistantPortfolioTarget(
  params: URLSearchParams,
  markets: readonly string[] | null = ['CN', 'HK', 'US'],
): AssistantPortfolioTarget | null {
  if (params.get('view') !== 'kline') return null
  const symbol = (params.get('symbol') || '').trim().toUpperCase()
  const market = (params.get('market') || '').trim().toUpperCase()
  if (!SYMBOL_PATTERN.test(symbol) || !MARKET_PATTERN.test(market) || (markets && !markets.includes(market))) {
    return null
  }
  return { view: 'kline', symbol, market }
}

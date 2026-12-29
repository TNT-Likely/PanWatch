import { fetchAPI } from './client'

export interface PortfolioDiagnostics {
  currency?: string
  empty?: false
  position_count: number
  total_market_value: number
  hhi: number
  max_weight: number
  by_market: Record<string, number>
  by_strategy: Record<string, number>
  total_unrealized_pnl: number
  alerts: string[]
  alert_details?: Array<{
    code: 'single_concentration' | 'hhi_concentration' | 'too_few_positions' | 'market_concentration' | string
    weight?: number
    hhi?: number
    count?: number
    market?: string
  }>
}

export type PortfolioDiagnosticsResult = PortfolioDiagnostics | {
  empty: true
  reason: 'valuation_unavailable'
  currency: string
}

export interface BenchmarkCurvePoint {
  date: string
  portfolio: number
  benchmark: number
}

export interface PortfolioBenchmark {
  empty?: boolean
  reason?: string
  portfolio_return?: number
  benchmark_return?: number
  excess_return?: number
  information_ratio?: number
  relative_drawdown?: number
  days?: number
  benchmark_code?: string
  benchmark_label?: string
  curve?: BenchmarkCurvePoint[]
}

export const portfolioApi = {
  /** 真实持仓组合诊断(集中度/分布/风险提示)。 */
  diagnostics: () => fetchAPI<PortfolioDiagnosticsResult>('/portfolio/diagnostics'),

  /** 组合 vs 基准(超额/信息比率/相对回撤 + 归一化曲线)。 */
  benchmark: (params?: { days?: number; benchmark?: string }) =>
    fetchAPI<PortfolioBenchmark>(
      `/portfolio/benchmark?days=${params?.days ?? 60}${params?.benchmark ? `&benchmark=${encodeURIComponent(params.benchmark)}` : ''}`,
      { timeoutMs: 60000 },
    ),

  /** 个股对组合收益的贡献(谁拖累/贡献)。 */
  attribution: (days = 60) =>
    fetchAPI<{ items: AttributionItem[] }>(`/portfolio/attribution?days=${days}`, { timeoutMs: 60000 }),

  /** 组合 AI 体检(叙述结论 + 调仓建议)。 */
  aiReview: () => fetchAPI<PortfolioAiReview>('/portfolio/ai-review', { method: 'POST', timeoutMs: 60000 }),

  /** 获取持仓批量导入 CSV 模板。 */
  importTemplate: () => fetchAPI<{ filename: string; content: string }>('/positions/import/template'),

  /** 解析 CSV / 粘贴文本并返回导入预览。 */
  parseCsvImport: (body: { csv_text: string; default_account_id?: number; default_account_name?: string; create_missing_accounts?: boolean }) =>
    fetchAPI<PositionImportPreview>('/positions/import/parse-csv', { method: 'POST', body: JSON.stringify(body) }),

  /** 上传券商持仓截图(data URL)调用视觉模型解析预览。 */
  parseScreenshotImport: (body: { image_data_url: string; default_account_id?: number; default_account_name?: string; create_missing_accounts?: boolean; model_id?: number }) =>
    fetchAPI<PositionImportPreview>('/positions/import/parse-screenshot', { method: 'POST', body: JSON.stringify(body), timeoutMs: 90000 }),

  /** 事务提交用户确认后的持仓批量导入。 */
  applyPositionImport: (body: { positions: PositionImportApplyRow[]; default_account_id?: number; default_account_name?: string; create_missing_accounts?: boolean }) =>
    fetchAPI<PositionImportApplyResult>('/positions/import/apply', { method: 'POST', body: JSON.stringify(body) }),
}

export interface PositionImportApplyRow {
  symbol: string
  market: string
  stock_name?: string
  quantity: number
  cost_price: number
  account_id?: number | null
  account_name?: string | null
  trading_style?: string
}

export interface PositionImportPreviewItem extends PositionImportApplyRow {
  row: number
  action: 'create' | 'update'
  previous_quantity: number | null
  previous_cost_price: number | null
}

export interface PositionImportPreview {
  dry_run: boolean
  summary: {
    total_rows: number
    to_create: number
    to_update: number
    error_count: number
    accounts_to_create: string[]
    stocks_to_create: string[]
    preserves_unspecified_holdings: boolean
  }
  items: PositionImportPreviewItem[]
  errors: Array<{ row: number; error: string }>
}

export interface PositionImportApplyResult {
  dry_run: boolean
  created: number
  updated: number
  accounts_created: string[]
  stocks_created: string[]
}

export interface AttributionItem {
  symbol: string
  name: string
  market: string
  return_pct: number
  weight_pct: number
  contribution_pct: number
}

export interface PortfolioAiReview {
  empty?: boolean
  reason?: string
  content?: string
  top?: AttributionItem[]
  worst?: AttributionItem[]
}

export type ImportSource = 'tradingview' | 'ghostfolio' | 'ibkr' | 'futu'
export type SourceRowStatus = 'new' | 'update' | 'unchanged' | 'skipped' | 'needs_review'

export interface SourceImportRow {
  id: string
  source_line: number
  section?: string | null
  market?: string | null
  symbol: string
  name?: string | null
  account_key?: string | null
  account_name?: string | null
  currency?: string | null
  quantity?: string | number | null
  cost_price?: string | number | null
  previous_quantity?: string | number | null
  previous_cost_price?: string | number | null
  status: SourceRowStatus
  reason?: string | null
  can_watch?: boolean
  market_options?: string[]
}

export interface SourceImportPreview {
  preview_id: string
  rows: SourceImportRow[]
  summary: Record<SourceRowStatus, number>
  accounts: Array<{
    key: string
    name: string
    target_id?: number | null
    detached_id?: number | null
    as_of?: string | null
    warning?: string | null
  }>
}

export interface SourceImportPreviewRequest {
  source: ImportSource
  text: string
  market_overrides?: Record<string, string>
  selected?: string[]
  watch_only?: string[]
  rebind?: string[]
}

export interface SourceImportResult {
  created: number
  updated: number
  watch_added: number
  retained: number
  stock_ids: number[]
  stocks?: Array<{ id: number; symbol: string; market: string; name: string }>
}

export const sourceImportsApi = {
  preview: (body: SourceImportPreviewRequest, signal?: AbortSignal) =>
    fetchAPI<SourceImportPreview>('/source-imports/preview', { method: 'POST', body: JSON.stringify(body), signal }),
  apply: (previewId: string) =>
    fetchAPI<SourceImportResult>('/source-imports/apply', { method: 'POST', body: JSON.stringify({ preview_id: previewId }) }),
  detach: (targetId: number) =>
    fetchAPI<unknown>(`/source-imports/bindings/${targetId}`, { method: 'DELETE' }),
}

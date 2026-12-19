/**
 * TradingAgents 深度分析 API。
 * 复用现有 /api/stocks/:id/agents/:name/trigger,只是 agent_name = "tradingagents"。
 * 进度走新增的 /api/agents/runs/:trace_id/progress。
 */
import { fetchAPI, getToken } from './client'
import { interfaceText } from './locale'

export interface TradingAgentsTriggerResult {
  ok: boolean
  queued?: boolean
  trace_id?: string
  message?: string
  /** 后端幂等命中:已有在跑任务,trace_id 是现有任务的,不是新启的 */
  deduplicated?: boolean
}

export interface AnalystReports {
  market: string
  social: string
  news: string
  fundamentals: string
}

export interface DebateHistory {
  history: string
  current_response: string
  judge_decision: string
}

export interface DeepAnalysisSuggestion {
  action: 'buy' | 'add' | 'reduce' | 'sell' | 'hold' | 'watch' | 'avoid'
  action_label: string
  /** 上游五档评级；review 表示无法安全解析，需要人工复核而不是普通持有。 */
  rating_raw?: 'buy' | 'overweight' | 'hold' | 'underweight' | 'sell' | 'review'
  review_required?: boolean
  /** 上游 propagate 的原始输出，便于展示与排查映射差异。 */
  upstream_decision?: string
  signal: string
  reason: string
  should_alert: boolean
  agent_name: string
  agent_label: string
  confidence: number
}

export interface AnalysisTokenUsage {
  input_tokens: number
  output_tokens: number
  total_tokens: number
  recorded_calls: number
  completed_calls: number
  complete: boolean
}

export interface DeepAnalysisResult {
  stock_market?: string
  agent_name: string
  title: string
  content: string
  raw_data: {
    suggestion: DeepAnalysisSuggestion
    cost_usd: number
    token_usage?: AnalysisTokenUsage | null
    should_alert: boolean
    decision: string
    upstream_decision?: string
    confidence: number
    debate_history: DebateHistory
    risk_judgment: string
    risk_debate?: { history: string; judge_decision: string }
    analyst_reports: AnalystReports
    final_decision: string
    trader_plan: string
    from_cache?: boolean
    notified?: boolean
    toolkit_diagnostic?: {
      summary: { hit: number; miss: number; passthrough: number; fallthrough?: number; error: number }
      recent: Array<{
        action?: string
        method?: string
        symbol?: string
        chars?: number
        snippet?: string
        source?: string
        reason?: string
      }>
    }
  }
  timestamp?: string
  analysis_date?: string
  generated_at?: string
}

export interface ProgressStage {
  name: string
  status: 'pending' | 'running' | 'done' | 'failed' | 'review'
  started_at?: string
  duration_sec?: number
  cost_usd?: number
}

export interface ProgressDataSource {
  name: string
  status: 'pending' | 'running' | 'done' | 'error'
  error?: string
}

export interface ProgressActiveOperation {
  kind: 'llm' | 'tool'
  name: string
  /** TradingAgents LangGraph 节点名；旧后端快照可能没有该字段。 */
  agent?: string
}

export interface ToolkitHit {
  timestamp: string
  action: string  // HIT / MISS / PASSTHROUGH / ERROR
  method: string
  symbol: string
  reason?: string
  chars?: number
}

export interface ProgressResponse {
  trace_id: string
  status: 'not_found' | 'running' | 'success' | 'failed' | 'skipped' | 'stale'
  current_stage?: string | null
  completed_stages: string[]
  started_at?: string | null
  elapsed_sec: number
  total_cost_usd: number
  token_usage?: AnalysisTokenUsage | null
  active_operation?: ProgressActiveOperation | null
  stages: ProgressStage[]
  data_sources?: ProgressDataSource[]
  toolkit_summary?: { hit: number; miss: number; passthrough: number; fallthrough?: number; error: number }
  toolkit_recent?: ToolkitHit[]
  run?: {
    agent_name: string
    status: string
    result: string
    error: string
    duration_ms: number
    model_label: string
    notify_sent: boolean
  }
}

export interface HistoryComparisonItem {
  review_required?: boolean
  rating_raw?: string
  trace_id: string
  analysis_date: string
  action: 'buy' | 'add' | 'reduce' | 'sell' | 'hold' | 'watch' | 'avoid'
  action_label: string
  confidence: number | null
  cost_usd: number | null
  price_at_analysis: number | null
  return_1d_pct: number | null
  return_5d_pct: number | null
  return_20d_pct: number | null
  hit_20d: boolean | null
}

export interface HistoryComparisonStats {
  total: number
  buy_count: number
  sell_count: number
  hold_count: number
  buy_hit_rate: number | null
  sell_hit_rate: number | null
  hold_hit_rate: number | null
  overall_hit_rate: number | null
  avg_return_20d_pct: number | null
}

export interface HistoryComparisonResponse {
  items: HistoryComparisonItem[]
  stats: HistoryComparisonStats
}

export function analysisDetailPath(symbol: string, date: string, market?: string): string {
  const path = `/analysis/${encodeURIComponent(symbol)}/${encodeURIComponent(date)}`
  return market ? `${path}?${new URLSearchParams({ market })}` : path
}

export const tradingAgentsApi = {
  /** 触发深度分析(异步排队)。force=true 跳过同日缓存。
   *  TradingAgents 不要求 StockAgent 绑定 — 始终带 allow_unbound=true。 */
  trigger(stockId: number, opts: { force?: boolean } = {}): Promise<TradingAgentsTriggerResult> {
    const qsParts = ['allow_unbound=true']
    if (opts.force) qsParts.push('force_refresh=true')
    return fetchAPI(
      `/stocks/${stockId}/agents/tradingagents/trigger?${qsParts.join('&')}`,
      {
        method: 'POST',
        body: JSON.stringify({}),
      },
    )
  },

  /** 把某次深度分析报告导出为 PDF 文件并触发下载(后台直出,不走打印对话框)。 */
  async downloadAnalysisPdf(symbol: string, date: string, market?: string): Promise<void> {
    const token = getToken()
    const qs = new URLSearchParams({ stock_symbol: symbol, analysis_date: date })
    if (market) qs.set('market', market)
    const resp = await fetch(`/api/agents/tradingagents/analysis/pdf?${qs.toString()}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (!resp.ok) {
      let msg = interfaceText(`导出失败 (${resp.status})`, `Export failed (${resp.status})`)
      try {
        const j = await resp.json()
        msg = (j && (j.message || j.detail)) || msg
      } catch {
        /* 非 JSON 错误体,用默认提示 */
      }
      throw new Error(msg)
    }
    const blob = await resp.blob()
    let filename = interfaceText(`深度分析-${date}.pdf`, `deep-analysis-${date}.pdf`)
    const cd = resp.headers.get('Content-Disposition') || ''
    const m = cd.match(/filename\*=UTF-8''([^;]+)/i)
    if (m) {
      try {
        filename = decodeURIComponent(m[1])
      } catch {
        /* 保留默认文件名 */
      }
    }
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  },

  /** 查某只股票最近 30 分钟有没有在跑或刚完成的 TA 任务(后端权威源)。
   *  返回 status: running | success | failed | stale | none
   *  stale = 5 分钟无新进度日志,前端可据此 reset 到 idle 允许重新触发 */
  findRunning(symbol: string, market: string): Promise<{
    trace_id: string | null
    status: 'running' | 'success' | 'failed' | 'skipped' | 'stale' | 'none'
    last_activity_at?: string
  }> {
    return fetchAPI(`/agents/tradingagents/running?${new URLSearchParams({ stock_symbol: symbol, market })}`)
  },

  /** 拉取进度(前端轮询)。 */
  getProgress(traceId: string): Promise<ProgressResponse> {
    return fetchAPI(`/agents/runs/${encodeURIComponent(traceId)}/progress`)
  },

  /** 历史决策 vs 实际涨跌对比。 */
  getHistoryComparison(
    symbol: string,
    market: string,
    days = 90,
  ): Promise<HistoryComparisonResponse> {
    const qs = new URLSearchParams({
      stock_symbol: symbol,
      market,
      days: String(days),
    })
    return fetchAPI(`/agents/tradingagents/history-comparison?${qs.toString()}`)
  },

  /** 拉取某只股票最近一次深度分析结果(含完整 raw_data)。 */
  getLatestForStock(symbol: string, market: string): Promise<DeepAnalysisResult | null> {
    return fetchAPI(
      `/agents/tradingagents/latest?${new URLSearchParams({ stock_symbol: symbol, market })}`,
    ).then((item: unknown) => {
      if (!item || typeof item !== 'object') return null
      const rec = item as { content?: string; title?: string; raw_data?: unknown; stock_market?: string; analysis_date?: string; created_at?: string; updated_at?: string }
      if (!rec.content) return null
      return {
        agent_name: 'tradingagents',
        title: rec.title || '',
        content: rec.content || '',
        stock_market: rec.stock_market,
        raw_data: (rec.raw_data || {}) as DeepAnalysisResult['raw_data'],
        timestamp: rec.analysis_date,
        analysis_date: rec.analysis_date,
        generated_at: rec.updated_at || rec.created_at,
      }
    })
  },

  /** 按 symbol + date 拉某次深度分析完整结果(详细阅读页用)。 */
  getAnalysisByDate(symbol: string, date: string, market?: string): Promise<DeepAnalysisResult | null> {
    const qs = new URLSearchParams({ stock_symbol: symbol, analysis_date: date })
    if (market) qs.set('market', market)
    return fetchAPI(`/agents/tradingagents/analysis?${qs.toString()}`).then((item: unknown) => {
      if (!item || typeof item !== 'object') return null
      const rec = item as { content?: string; title?: string; raw_data?: unknown; stock_market?: string; analysis_date?: string; created_at?: string; updated_at?: string }
      if (!rec.content) return null
      return {
        agent_name: 'tradingagents',
        title: rec.title || '',
        content: rec.content || '',
        stock_market: rec.stock_market,
        raw_data: (rec.raw_data || {}) as DeepAnalysisResult['raw_data'],
        timestamp: rec.analysis_date,
        analysis_date: rec.analysis_date,
        generated_at: rec.updated_at || rec.created_at,
      }
    })
  },
}

export type AIProxyMode = 'inherit' | 'direct' | 'proxy'
export type AIModelType = 'chat' | 'vision' | 'specialized'
export type AIThinkingMode = 'default' | 'off' | 'low' | 'on'
export type AIThinkingProtocol = 'auto' | 'enable_thinking' | 'openai_reasoning' | 'zhipu_thinking'

export interface AIModel {
  id: number
  name: string
  service_id: number
  model: string
  is_default: boolean
  model_type?: AIModelType
  thinking_mode?: AIThinkingMode
  thinking_protocol?: AIThinkingProtocol
  allow_failover?: boolean
  failover_priority?: number
  request_timeout_seconds?: number | null
}

export interface AIService {
  id: number
  name: string
  base_url: string
  api_key: string
  proxy_mode?: AIProxyMode
  models: AIModel[]
}

export interface FailoverChainItem {
  id: number
  name: string
  model: string
  service_name: string
  label: string
  model_type: AIModelType
  thinking_mode: AIThinkingMode
  failover_priority: number
  is_primary: boolean
}

export interface NotifyChannel {
  id: number
  name: string
  type: string
  config: Record<string, string>
  enabled: boolean
  is_default: boolean
}

export interface SourceHealth {
  count: number
  success_rate: number | null
  p50_latency_ms: number | null
  last_error?: string
  last_success_at?: number
}

export interface DataSource {
  id: number
  name: string
  type: string
  provider: string
  config: Record<string, unknown>
  enabled: boolean
  priority: number
  supports_batch: boolean
  test_symbols: string[]
  engine_attached?: boolean
  health?: SourceHealth | null
  /** 孤儿源:该 (type, provider) 在包内无对应 vendor 且不在种子里,抓取/测试必失败。 */
  is_orphan?: boolean
}

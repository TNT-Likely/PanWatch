import { fetchAPI } from './client'

/** 个人访问令牌(PAT)—— MCP 端点专用凭据 */
export interface PatItem {
  id: number
  name: string
  prefix: string
  scopes: string[]
  expires_at: string | null
  last_used_at: string | null
  revoked_at: string | null
  created_at: string | null
  revoked: boolean
}

/** 创建响应:额外带一次性明文 token */
export interface PatCreated extends PatItem {
  token: string
}

export interface CreatePatBody {
  name?: string
  scopes?: string[]
  /** 过期天数;null = 永不过期 */
  expires_in_days?: number | null
}

export interface McpCallLogItem {
  id: number
  pat_id: number | null
  pat_prefix: string | null
  pat_name: string | null
  tool_name: string
  status: 'ok' | 'error' | string
  error_message: string | null
  args_summary: string | null
  duration_ms: number
  client_ip: string | null
  called_at: string | null
}

export interface McpCallLogsResponse {
  total: number
  items: McpCallLogItem[]
}

export interface McpCapabilities {
  protocol_version: string
  server_info: { name: string; version: string }
  read_tool_count: number
  write_tool_count: number
  prompt_count: number
  read_tools: string[]
  write_tools: string[]
  prompts: string[]
}

export interface McpSelfTestResult {
  ok: boolean
  latency_ms: number
  protocol_version: string
  server_version: string
  read_tool_count: number
  write_tool_count: number
  prompt_count: number
  sample_tool: string
  sample_summary: string
  checked_at: string
}

export const patsApi = {
  list: () => fetchAPI<{ items: PatItem[] }>('/pats'),
  create: (body: CreatePatBody) => fetchAPI<PatCreated>('/pats', { method: 'POST', body: JSON.stringify(body) }),
  revoke: (id: number) => fetchAPI<{ ok: boolean; id: number }>(`/pats/${encodeURIComponent(String(id))}`, { method: 'DELETE' }),
  capabilities: () => fetchAPI<McpCapabilities>('/pats/mcp-capabilities'),
  selfTest: () => fetchAPI<McpSelfTestResult>('/pats/mcp-self-test', { method: 'POST' }),
  logs: (params?: { limit?: number; status?: string; tool_name?: string }) => {
    const q = new URLSearchParams()
    if (params?.limit) q.set('limit', String(params.limit))
    if (params?.status) q.set('status', params.status)
    if (params?.tool_name) q.set('tool_name', params.tool_name)
    return fetchAPI<McpCallLogsResponse>(`/pats/mcp-logs${q.toString() ? `?${q.toString()}` : ''}`)
  },
}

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

export const patsApi = {
  list: () => fetchAPI<{ items: PatItem[] }>('/pats'),

  create: (body: CreatePatBody) =>
    fetchAPI<PatCreated>('/pats', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  revoke: (id: number) =>
    fetchAPI<{ ok: boolean; id: number }>(`/pats/${encodeURIComponent(String(id))}`, {
      method: 'DELETE',
    }),

  logs: (params?: { limit?: number; status?: string; tool_name?: string }) => {
    const query = new URLSearchParams()
    if (params?.limit) query.set('limit', String(params.limit))
    if (params?.status) query.set('status', params.status)
    if (params?.tool_name) query.set('tool_name', params.tool_name)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return fetchAPI<McpCallLogsResponse>(`/pats/mcp-logs${suffix}`)
  },
}

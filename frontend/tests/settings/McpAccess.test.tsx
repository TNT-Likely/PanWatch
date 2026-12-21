import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ConfirmProvider } from '@panwatch/base-ui/components/ui/confirm-dialog'
import { ToastProvider } from '@panwatch/base-ui/components/ui/toast'
import '@/i18n'
import McpAccessPage from '@/pages/McpAccess'

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  revoke: vi.fn(),
  logs: vi.fn(),
  capabilities: vi.fn(),
  selfTest: vi.fn(),
}))

vi.mock('@panwatch/api', () => ({
  patsApi: {
    list: mocks.list,
    create: mocks.create,
    revoke: mocks.revoke,
    logs: mocks.logs,
    capabilities: mocks.capabilities,
    selfTest: mocks.selfTest,
  },
}))

function renderPage() {
  return render(
    <ToastProvider>
      <ConfirmProvider labels={{ title: '确认', cancel: '取消', confirm: '确认' }}>
        <McpAccessPage />
      </ConfirmProvider>
    </ToastProvider>,
  )
}

describe('McpAccessPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.list.mockResolvedValue({
      items: [
        {
          id: 1, name: 'Existing Reader', prefix: 'pwmcp_12345678', scopes: ['mcp:read'],
          expires_at: null, last_used_at: null, revoked_at: null,
          created_at: '2026-12-14T00:00:00+00:00', revoked: false,
        },
      ],
    })
    mocks.create.mockResolvedValue({
      id: 2, name: 'Claude Code', prefix: 'pwmcp_abcdefgh', scopes: ['mcp:read', 'mcp:write'],
      expires_at: null, last_used_at: null, revoked_at: null,
      created_at: '2026-12-14T00:00:00+00:00', revoked: false, token: 'pwmcp_abcdefgh_secret_once',
    })
    mocks.revoke.mockResolvedValue({ ok: true, id: 1 })
    mocks.capabilities.mockResolvedValue({
      protocol_version: '2025-03-26',
      server_info: { name: 'PanWatch', version: '0.25.0' },
      read_tool_count: 23,
      write_tool_count: 10,
      prompt_count: 4,
      read_tools: [],
      write_tools: [],
      prompts: [],
    })
    mocks.selfTest.mockResolvedValue({
      ok: true,
      latency_ms: 6,
      protocol_version: '2025-03-26',
      server_version: '0.25.0',
      read_tool_count: 23,
      write_tool_count: 10,
      prompt_count: 4,
      sample_tool: 'get_market_status',
      sample_summary: 'CN(A股): closed; HK(港股): closed; US(美股): closed',
      checked_at: '2026-12-14T15:00:00+00:00',
    })
    mocks.logs.mockResolvedValue({
      total: 1,
      items: [
        {
          id: 10, pat_id: 1, pat_prefix: 'pwmcp_12345678', pat_name: 'Existing Reader',
          tool_name: 'list_positions', status: 'ok', error_message: null,
          args_summary: 'scope=all', duration_ms: 42, client_ip: '127.0.0.1',
          called_at: '2026-12-14T12:00:00+00:00',
        },
      ],
    })
  })

  afterEach(cleanup)

  it('creates a write-enabled token, displays snippets, and loads audit logs on mount', async () => {
    const user = userEvent.setup()
    renderPage()

    expect((await screen.findAllByText('Existing Reader')).length).toBeGreaterThanOrEqual(1)
    expect(await screen.findByText('list_positions')).toBeTruthy()

    await user.type(screen.getByRole('textbox'), 'Claude Code')
    await user.click(screen.getByRole('switch'))
    await user.click(screen.getByRole('button', { name: /创建令牌|Create token/i }))

    await waitFor(() => {
      expect(mocks.create).toHaveBeenCalledWith({
        name: 'Claude Code', scopes: ['mcp:read', 'mcp:write'], expires_in_days: 90,
      })
    })
    expect(await screen.findByText('pwmcp_abcdefgh_secret_once')).toBeTruthy()
    await user.click(screen.getByRole('tab', { name: 'Cursor' }))
    expect(await screen.findByText(/"mcpServers"/)).toBeTruthy()
    await user.click(screen.getByRole('tab', { name: /OpenClaw/i }))
    expect(await screen.findByText(/npx skills add TNT-Likely\/PanWatch/i)).toBeTruthy()
  })

  it('requires confirmation before revoking and filters audit logs', async () => {
    const user = userEvent.setup()
    renderPage()

    expect((await screen.findAllByText('Existing Reader')).length).toBeGreaterThanOrEqual(1)
    await user.click(screen.getByRole('button', { name: /吊销|Revoke/i }))
    expect(await screen.findByRole('dialog')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '取消' }))
    expect(mocks.revoke).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: /吊销|Revoke/i }))
    await user.click(screen.getByRole('button', { name: '确认' }))
    await waitFor(() => expect(mocks.revoke).toHaveBeenCalledWith(1))

    await user.click(screen.getByRole('tab', { name: /失败|Error/i }))
    await waitFor(() => expect(mocks.logs).toHaveBeenCalledWith({ limit: 30, status: 'error' }))
  })

  it('shows dynamic capability counts and runs one-click MCP self-test', async () => {
    const user = userEvent.setup()
    renderPage()

    expect(await screen.findByText(/23 (只读工具|read tools)/i)).toBeTruthy()
    expect(await screen.findByText(/10 (可写工具|write tools)/i)).toBeTruthy()

    await user.click(screen.getByRole('button', { name: /连通性自检|Test connection/i }))
    await waitFor(() => expect(mocks.selfTest).toHaveBeenCalledTimes(1))
    expect(await screen.findByText(/CN\(A股\): closed/i)).toBeTruthy()
  })
})

import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ConfirmProvider } from '@panwatch/base-ui/components/ui/confirm-dialog'
import { ToastProvider } from '@panwatch/base-ui/components/ui/toast'
import '@/i18n'
import PatSection from '@/components/PatSection'

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  revoke: vi.fn(),
  logs: vi.fn(),
}))

vi.mock('@panwatch/api', () => ({
  patsApi: {
    list: mocks.list,
    create: mocks.create,
    revoke: mocks.revoke,
    logs: mocks.logs,
  },
}))

function renderSection() {
  return render(
    <ToastProvider>
      <ConfirmProvider labels={{ title: '确认', cancel: '取消', confirm: '确认' }}>
        <PatSection />
      </ConfirmProvider>
    </ToastProvider>,
  )
}

describe('PatSection', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.list.mockResolvedValue({
      items: [
        {
          id: 1,
          name: 'Existing Reader',
          prefix: 'pwmcp_12345678',
          scopes: ['mcp:read'],
          expires_at: null,
          last_used_at: null,
          revoked_at: null,
          created_at: '2026-12-14T00:00:00+00:00',
          revoked: false,
        },
      ],
    })
    mocks.create.mockResolvedValue({
      id: 2,
      name: 'Claude Code',
      prefix: 'pwmcp_abcdefgh',
      scopes: ['mcp:read', 'mcp:write'],
      expires_at: null,
      last_used_at: null,
      revoked_at: null,
      created_at: '2026-12-14T00:00:00+00:00',
      revoked: false,
      token: 'pwmcp_abcdefgh_secret_once',
    })
    mocks.revoke.mockResolvedValue({ ok: true, id: 1 })
    mocks.logs.mockResolvedValue({
      total: 1,
      items: [
        {
          id: 10,
          pat_id: 1,
          pat_prefix: 'pwmcp_12345678',
          pat_name: 'Existing Reader',
          tool_name: 'list_positions',
          status: 'ok',
          error_message: null,
          args_summary: 'scope=all',
          duration_ms: 42,
          client_ip: '127.0.0.1',
          called_at: '2026-12-14T12:00:00+00:00',
        },
      ],
    })
  })

  afterEach(cleanup)

  it('creates a write-enabled token and renders copyable client snippets', async () => {
    const user = userEvent.setup()
    renderSection()

    expect(await screen.findByText('Existing Reader')).toBeTruthy()
    await user.type(screen.getByRole('textbox'), 'Claude Code')
    await user.click(screen.getByRole('switch'))
    await user.click(screen.getByRole('button', { name: /创建令牌|Create token/i }))

    await waitFor(() => {
      expect(mocks.create).toHaveBeenCalledWith({
        name: 'Claude Code',
        scopes: ['mcp:read', 'mcp:write'],
        expires_in_days: 90,
      })
    })
    expect(await screen.findByText('pwmcp_abcdefgh_secret_once')).toBeTruthy()
    expect(screen.getByText(/claude mcp add --transport http panwatch/i)).toBeTruthy()

    await user.click(screen.getByRole('tab', { name: 'Cursor' }))
    expect(await screen.findByText(/"mcpServers"/)).toBeTruthy()

    await user.click(screen.getByRole('tab', { name: /OpenClaw/i }))
    expect(await screen.findByText(/npx skills add TNT-Likely\/PanWatch/i)).toBeTruthy()
  })

  it('requires confirmation before revoking and loads MCP audit logs on demand', async () => {
    const user = userEvent.setup()
    renderSection()

    expect(await screen.findByText('Existing Reader')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: /吊销|Revoke/i }))
    expect(await screen.findByRole('dialog')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '取消' }))
    expect(mocks.revoke).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: /吊销|Revoke/i }))
    await user.click(screen.getByRole('button', { name: '确认' }))
    await waitFor(() => expect(mocks.revoke).toHaveBeenCalledWith(1))

    await user.click(screen.getByRole('button', { name: /查看调用日志|Show call logs/i }))
    expect(await screen.findByText('list_positions')).toBeTruthy()
    expect(screen.getByText('scope=all')).toBeTruthy()
  })
})

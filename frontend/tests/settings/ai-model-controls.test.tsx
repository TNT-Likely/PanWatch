import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/i18n'
import { fetchAPI, patsApi } from '@panwatch/api'
import { ToastProvider } from '@panwatch/base-ui/components/ui/toast'
import { MarketColorProvider } from '@/hooks/use-market-colors'
import SettingsPage from '@/pages/Settings'

vi.mock('@panwatch/api', async original => ({ ...await original<typeof import('@panwatch/api')>(), fetchAPI: vi.fn() }))

const servicesFixture = [
  {
    id: 1,
    name: 'SiliconFlow',
    base_url: 'https://api.siliconflow.cn/v1',
    api_key: 'sk-test',
    proxy_mode: 'direct',
    models: [
      {
        id: 29,
        name: 'DeepSeek-V4-Flash',
        service_id: 1,
        model: 'deepseek-ai/DeepSeek-V4-Flash',
        is_default: true,
        model_type: 'chat',
        thinking_mode: 'off',
        thinking_protocol: 'enable_thinking',
        allow_failover: true,
        failover_priority: 10,
        request_timeout_seconds: 150,
      },
      {
        id: 6,
        name: 'glm-4v-flash',
        service_id: 1,
        model: 'glm-4v-flash',
        is_default: false,
        model_type: 'vision',
        thinking_mode: 'default',
        thinking_protocol: 'auto',
        allow_failover: false,
        failover_priority: 100,
        request_timeout_seconds: null,
      },
    ],
  },
]

const failoverFixture = {
  purpose: 'research',
  chain: [
    {
      id: 29,
      name: 'DeepSeek-V4-Flash',
      model: 'deepseek-ai/DeepSeek-V4-Flash',
      service_name: 'SiliconFlow',
      label: 'SiliconFlow/deepseek-ai/DeepSeek-V4-Flash',
      model_type: 'chat',
      thinking_mode: 'off',
      failover_priority: 10,
      is_primary: true,
    },
  ],
}

beforeEach(() => {
  vi.spyOn(patsApi, 'list').mockResolvedValue({ items: [] })
  vi.mocked(fetchAPI).mockImplementation(async (path, options) => {
    if (path === '/settings') return [{ key: 'http_proxy', value: '', description: '代理' }]
    if (path === '/providers/services') return structuredClone(servicesFixture)
    if (path.startsWith('/providers/failover-preview')) return structuredClone(failoverFixture)
    if (path === '/channels') return []
    if (path === '/settings/version') return { version: 'dev' }
    if (path === '/agents/health') return { timezone: 'Asia/Shanghai', summary: { next_24h_count: 0, recent_failed_count: 0 } }
    if (path === '/settings/timezone') return { execution_timezone: 'Asia/Shanghai' }
    if (path === '/settings/avatar') return { value: '' }
    if (path === '/providers/models' && options?.method === 'POST') return { id: 99 }
    return {}
  })
})

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks() })

const wrap = (child: React.ReactNode) => <MemoryRouter><MarketColorProvider>{child}</MarketColorProvider></MemoryRouter>

describe('Settings AI thinking and failover controls', () => {
  it.each([
    [true, '连接正常 · 14ms · 已关闭思考'],
    [false, '连接正常 · 14ms · 未确认关闭思考'],
  ])('reports the model test thinking status when off is effective: %s', async (thinkingEffective, message) => {
    const fallback = vi.mocked(fetchAPI).getMockImplementation()!
    vi.mocked(fetchAPI).mockImplementation(async (path, options) => {
      if (path === '/providers/models/29/test') {
        return { ok: true, latency_ms: 14, thinking_mode: 'off', thinking_effective: thinkingEffective }
      }
      return fallback(path, options)
    })
    render(wrap(<ToastProvider><SettingsPage onConnectPhone={vi.fn()} /></ToastProvider>))
    expect(await screen.findByText('投研容灾链')).toBeTruthy()
    fireEvent.click(screen.getAllByRole('button', { name: '测试模型', exact: true })[0])
    expect(await screen.findByText(message)).toBeTruthy()
  })

  it('renders model badges, service direct badge, failover chain preview, and saves explicit thinking mode', async () => {
    render(wrap(<SettingsPage onConnectPhone={vi.fn()} />))
    expect(await screen.findByText('投研容灾链')).toBeTruthy()
    expect(screen.getByText(/SiliconFlow\/deepseek-ai\/DeepSeek-V4-Flash/)).toBeTruthy()
    expect(screen.getByText('思考:关')).toBeTruthy()
    expect(screen.getByText('仅视觉')).toBeTruthy()
    expect(screen.getByText('直连')).toBeTruthy()

    // Open Add Model dialog and select thinking off + vision type
    fireEvent.click(screen.getByRole('button', { name: '模型', exact: true }))
    const dialog = await screen.findByRole('dialog')
    const inputs = dialog.querySelectorAll('input')
    fireEvent.change(inputs[1], { target: { value: 'Qwen3.5-27B' } })

    fireEvent.keyDown(screen.getByRole('combobox', { name: '思考模式' }), { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: /关闭思考/ }))

    const priorityInput = screen.getByLabelText(/容灾优先级/)
    fireEvent.change(priorityInput, { target: { value: '' } })
    expect((priorityInput as HTMLInputElement).value).toBe('')
    fireEvent.change(priorityInput, { target: { value: '10' } })

    fireEvent.click(screen.getByRole('button', { name: '创建' }))
    await waitFor(() => {
      const postCall = vi.mocked(fetchAPI).mock.calls.find(([p, opt]) => p === '/providers/models' && opt?.method === 'POST')
      expect(postCall).toBeTruthy()
      const payload = JSON.parse(String(postCall![1]?.body))
      expect(payload.model).toBe('Qwen3.5-27B')
      expect(payload.thinking_mode).toBe('off')
      expect(payload.model_type).toBe('chat')
      expect(payload.allow_failover).toBe(true)
      expect(payload.failover_priority).toBe(10)
    })
  })
})

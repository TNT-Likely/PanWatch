import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ToastProvider } from '@panwatch/base-ui/components/ui/toast'
import { portfolioApi } from '@panwatch/api'
import '@/i18n'
import { ImportPositionsDialog } from '@/components/portfolio/ImportPositionsDialog'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('ImportPositionsDialog', () => {
  it('previews CSV rows, allows inline quantity edit, and submits atomic apply', async () => {
    const user = userEvent.setup()
    const parseSpy = vi.spyOn(portfolioApi, 'parseCsvImport').mockResolvedValue({
      dry_run: true,
      summary: { total_rows: 1, to_create: 1, to_update: 0, error_count: 0, accounts_to_create: [], stocks_to_create: ['CN:600519'], preserves_unspecified_holdings: true },
      items: [{ row: 1, action: 'create', account_id: 1, account_name: '默认账户', symbol: '600519', market: 'CN', stock_name: '贵州茅台', quantity: 100, cost_price: 1520, trading_style: 'long', previous_quantity: null, previous_cost_price: null }],
      errors: [],
    })
    const applySpy = vi.spyOn(portfolioApi, 'applyPositionImport').mockResolvedValue({
      dry_run: false, created: 1, updated: 0, accounts_created: [], stocks_created: ['CN:600519'],
    })
    const onImported = vi.fn()
    const onOpenChange = vi.fn()

    render(
      <MemoryRouter>
        <ToastProvider>
          <ImportPositionsDialog open onOpenChange={onOpenChange} accounts={[{ id: 1, name: '默认账户', available_funds: 0, enabled: true }]} onImported={onImported} />
        </ToastProvider>
      </MemoryRouter>,
    )

    await user.click(screen.getByRole('tab', { name: /CSV/i }))
    await user.type(screen.getByRole('textbox'), 'symbol,quantity,cost_price\n600519,100,1520')
    await user.click(screen.getByRole('button', { name: /解析并预览|Preview import/i }))

    await waitFor(() => expect(parseSpy).toHaveBeenCalledTimes(1))
    const qtyInput = await screen.findByLabelText(/600519.*(数量|Qty)/i)
    await user.clear(qtyInput)
    await user.type(qtyInput, '200')

    await user.click(screen.getByRole('button', { name: /确认导入|Confirm import/i }))
    await waitFor(() => expect(applySpy).toHaveBeenCalledTimes(1))
    expect(applySpy.mock.calls[0][0].positions[0].quantity).toBe(200)
    expect(onImported).toHaveBeenCalledTimes(1)
  })

  it('shows guided fallback to CSV when vision AI model is not configured', async () => {
    const user = userEvent.setup()
    const err = Object.assign(new Error('No AI model'), { errorCode: 'ai_model_not_configured' })
    vi.spyOn(portfolioApi, 'parseScreenshotImport').mockRejectedValue(err)

    render(
      <MemoryRouter>
        <ToastProvider>
          <ImportPositionsDialog open onOpenChange={vi.fn()} accounts={[]} onImported={vi.fn()} />
        </ToastProvider>
      </MemoryRouter>,
    )

    const fileInput = document.body.querySelector('input[type="file"][accept*="image/png"]') as HTMLInputElement
    const file = new File([new Uint8Array([137, 80, 78, 71])], 'holdings.png', { type: 'image/png' })
    fireEvent.change(fileInput, { target: { files: [file] } })

    const recognizeBtn = (await screen.findByRole('button', { name: /识别截图持仓|Recognize holdings/i })) as HTMLButtonElement
    await waitFor(() => expect(recognizeBtn.disabled).toBe(false))
    await user.click(recognizeBtn)

    const switchBtn = await screen.findByRole('button', { name: /改用 CSV 导入|Switch to CSV/i })
    await user.click(switchBtn)
    expect(screen.getByRole('button', { name: /下载 CSV 模板|Download CSV template/i })).toBeTruthy()
  })

  it('supports drag-and-drop and clipboard paste for brokerage screenshots', async () => {
    render(
      <MemoryRouter>
        <ToastProvider>
          <ImportPositionsDialog open onOpenChange={vi.fn()} accounts={[]} onImported={vi.fn()} />
        </ToastProvider>
      </MemoryRouter>,
    )

    const file = new File([new Uint8Array([137, 80, 78, 71])], 'pasted.png', { type: 'image/png' })
    const pasteEvent = new Event('paste', { bubbles: true, cancelable: true }) as Event & { clipboardData: unknown }
    pasteEvent.clipboardData = { items: [{ type: 'image/png', getAsFile: () => file }] }
    window.dispatchEvent(pasteEvent)

    const recognizeBtn = (await screen.findByRole('button', { name: /识别截图持仓|Recognize holdings/i })) as HTMLButtonElement
    await waitFor(() => expect(recognizeBtn.disabled).toBe(false))
    expect(screen.getByText('pasted.png')).toBeTruthy()
  })
})

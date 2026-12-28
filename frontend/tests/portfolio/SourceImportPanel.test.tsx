import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { sourceImportsApi, type SourceImportPreview } from '@panwatch/api'
import { ConfirmProvider } from '@panwatch/base-ui/components/ui/confirm-dialog'
import '@/i18n'
import { SourceImportPanel } from '@/components/portfolio/SourceImportPanel'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const preview: SourceImportPreview = {
  preview_id: 'synthetic-preview',
  rows: [{ id: '1:1', source_line: 1, symbol: 'AAPL', market: 'US', status: 'new' }],
  summary: { new: 1, update: 0, unchanged: 0, skipped: 0, needs_review: 0 },
  accounts: [],
}

function renderPanel(onImported = vi.fn(), onApplying = vi.fn()) {
  render(<MemoryRouter><ConfirmProvider labels={{ title: 'Confirm', cancel: 'Cancel', confirm: 'Confirm' }}>
    <SourceImportPanel initialSource="tradingview" onApplying={onApplying} onImported={onImported} onClose={vi.fn()} />
  </ConfirmProvider></MemoryRouter>)
  return onImported
}

async function previewFile() {
  const file = new File(['NASDAQ:AAPL'], 'watchlist.txt', { type: 'text/plain' })
  fireEvent.change(screen.getByLabelText(/选择文件|Choose file/), { target: { files: [file] } })
  const button = screen.getByRole('button', { name: /预览导入|Preview import/ })
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false))
  await userEvent.click(button)
}

it('confirms a preview and links to alerts for the persisted stock', async () => {
  vi.spyOn(sourceImportsApi, 'preview').mockResolvedValue(preview)
  const saved = { created: 0, updated: 0, watch_added: 1, retained: 0, stock_ids: [27] }
  const apply = vi.spyOn(sourceImportsApi, 'apply').mockResolvedValue(saved)
  const onApplying = vi.fn()
  const onImported = renderPanel(vi.fn(() => new Promise<void>(() => {})), onApplying)
  await previewFile()

  await userEvent.click(await screen.findByRole('button', { name: /确认应用 1 条|Apply 1 rows/ }))
  expect(apply).toHaveBeenCalledWith('synthetic-preview')
  expect(onImported).toHaveBeenCalledWith('tradingview', saved)
  expect(onApplying).toHaveBeenLastCalledWith(false)
  expect((await screen.findByRole('link', { name: /设价格提醒|Set price alert/ })).getAttribute('href')).toBe('/alerts?stock_id=27')
})

it('discards a pending preview when the user changes sources', async () => {
  let resolvePreview: (value: SourceImportPreview) => void = () => {}
  const request = vi.spyOn(sourceImportsApi, 'preview').mockReturnValue(new Promise(resolve => { resolvePreview = resolve }))
  renderPanel()
  await previewFile()
  await waitFor(() => expect(request).toHaveBeenCalledOnce())

  await userEvent.click(screen.getByRole('button', { name: 'Ghostfolio' }))
  await act(async () => resolvePreview(preview))
  await waitFor(() => expect(request.mock.calls[0][1]?.aborted).toBe(true))
  expect(screen.queryByText('US · AAPL')).toBeNull()
  expect(screen.queryByRole('button', { name: /确认应用|Apply .* rows/ })).toBeNull()
})

// @vitest-environment-options {"url":"http://127.0.0.1:5183/settings"}
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { DesktopWorkspaceDetails } from '@/components/DesktopWorkspace'

const local = {
  mode: 'local' as const, appVersion: '0.2.0', serviceOrigin: window.location.origin,
  session: 'test-session',
}
const reply = (state: string, received = 0) => new Response(JSON.stringify({
  state, total: 129 * 1024 ** 2, received,
}))

afterEach(() => {
  delete window.__PANWATCH_DESKTOP__
  vi.unstubAllGlobals()
})

describe('desktop chart capture components', () => {
  it('never offers downloads on the web or a remote workspace', () => {
    const request = vi.fn()
    vi.stubGlobal('fetch', request)
    const page = render(<DesktopWorkspaceDetails version="" />)
    window.__PANWATCH_DESKTOP__ = { ...local, mode: 'remote', serviceOrigin: 'https://example.test' }
    page.rerender(<DesktopWorkspaceDetails version="0.27.0" />)
    expect(screen.queryByText('K 线截图组件')).toBeNull()
    expect(request).not.toHaveBeenCalled()
  })

  it('shows the download size, posts once and reads progress after returning', async () => {
    window.__PANWATCH_DESKTOP__ = local
    const request = vi.fn()
      .mockResolvedValueOnce(reply('missing'))
      .mockResolvedValueOnce(reply('downloading', 129 * 1024 ** 2 / 2))
      .mockResolvedValueOnce(reply('verifying'))
      .mockResolvedValueOnce(reply('ready'))
    vi.stubGlobal('fetch', request)
    const page = render(<DesktopWorkspaceDetails version="" />)
    expect(await screen.findByText(/129 MiB/)).toBeTruthy()
    expect(request.mock.calls[0][1].method).toBe('GET')
    fireEvent.click(screen.getByRole('button', { name: '提前下载' }))
    expect((await screen.findByRole('progressbar')).getAttribute('value')).toBe('50')
    expect(screen.queryByRole('button')).toBeNull()
    page.unmount()
    render(<DesktopWorkspaceDetails version="" />)
    expect(await screen.findByText(/正在解压/)).toBeTruthy()
    expect(await screen.findByText(/已安装并通过校验/, {}, { timeout: 3000 })).toBeTruthy()
    expect(request.mock.calls.map(([, opts]) => opts.method)).toEqual(['GET', 'POST', 'GET', 'GET'])
    for (const [path, opts] of request.mock.calls) {
      expect(path).toBe('/_desktop/chart-runtime')
      expect(opts.headers.get('X-PanWatch-Desktop-Session')).toBe(local.session)
    }
  })

  it('retries a failed status check without starting a download', async () => {
    window.__PANWATCH_DESKTOP__ = local
    const request = vi.fn().mockRejectedValueOnce(new Error()).mockResolvedValueOnce(reply('failed')).mockResolvedValueOnce(reply('checking'))
    vi.stubGlobal('fetch', request)
    render(<DesktopWorkspaceDetails version="" />)
    fireEvent.click(await screen.findByRole('button', { name: '重试' }))
    expect(await screen.findByText(/下载或校验失败/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    await waitFor(() => expect(request.mock.calls.map(([, opts]) => opts.method)).toEqual(['GET', 'GET', 'POST']))
  })
})

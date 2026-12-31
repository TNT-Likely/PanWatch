import { expect, it, vi } from 'vitest'

import { downloadBlob } from '@panwatch/api/download'

it('leaves a same-origin object URL alive for asynchronous download handoff', () => {
  vi.useFakeTimers()
  const url = `blob:${window.location.origin}/download-fixture`
  const revokeObjectURL = vi.fn()
  vi.stubGlobal('URL', Object.assign(class extends URL {}, {
    createObjectURL: () => url,
    revokeObjectURL,
  }))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.href).toBe(url)
    expect(this.download).toBe('测试报告.pdf')
    expect(this.isConnected).toBe(true)
  })
  try {
    downloadBlob(new Blob(['fixture'], { type: 'application/pdf' }), '测试报告.pdf')
    expect(click).toHaveBeenCalledOnce()
    expect(document.querySelector('a[download]')).toBeNull()
    vi.advanceTimersByTime(1000)
    expect(revokeObjectURL).not.toHaveBeenCalled()
    vi.runAllTimers()
    expect(revokeObjectURL).toHaveBeenCalledWith(url)
  } finally {
    click.mockRestore()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
})

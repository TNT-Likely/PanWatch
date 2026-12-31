// @vitest-environment-options {"url":"http://127.0.0.1:5183/login"}
import { afterEach, describe, expect, it, vi } from 'vitest'

import { fetchAPI, getToken, saveAuthSession, syncDesktopNotificationSession } from '@panwatch/api/client'
import { fetchPanWatch, serviceOrigin } from '@panwatch/api/desktop'
import { readSSE } from '@panwatch/api/sse'

const remote = {
  mode: 'remote' as const,
  serviceOrigin: 'https://panwatch.example:8443',
  appVersion: '0.27.1',
  session: 'desktop-capability',
}
const expiresAt = '2099-01-01T00:00:00Z'

afterEach(() => {
  delete window.__PANWATCH_DESKTOP__
  localStorage.clear()
  vi.unstubAllGlobals()
})

describe('desktop workspace transport', () => {
  it('isolates saved login sessions by workspace at a reused local port', () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response()))
    saveAuthSession('browser-token', expiresAt)
    window.__PANWATCH_DESKTOP__ = remote
    expect(serviceOrigin()).toBe(remote.serviceOrigin)
    expect(getToken()).toBeNull()
    saveAuthSession('remote-token', expiresAt)

    window.__PANWATCH_DESKTOP__ = { ...remote, serviceOrigin: 'https://other.example' }
    expect(getToken()).toBeNull()
    window.__PANWATCH_DESKTOP__ = { ...remote, mode: 'local', serviceOrigin: window.location.origin }
    expect(getToken()).toBeNull()
    window.__PANWATCH_DESKTOP__ = { ...remote, session: 'new-boot-capability' }
    expect(getToken()).toBe('remote-token')
    delete window.__PANWATCH_DESKTOP__
    expect(serviceOrigin()).toBe(window.location.origin)
    expect(getToken()).toBe('browser-token')
  })

  it('sends separate desktop and business credentials for JSON and streaming requests', async () => {
    window.__PANWATCH_DESKTOP__ = remote
    const request = vi.fn()
      .mockResolvedValueOnce(new Response())
      .mockResolvedValueOnce(new Response(JSON.stringify({ code: 0, data: { version: '0.27.1' } })))
      .mockResolvedValueOnce(new Response('id: 7\nevent: changed\ndata: {}\n\n', {
        headers: { 'Content-Type': 'text/event-stream' },
      }))
    vi.stubGlobal('fetch', request)
    saveAuthSession('remote-token', expiresAt)

    await expect(fetchAPI('/version')).resolves.toEqual({ version: '0.27.1' })
    await expect(readSSE('/progress', { lastEventId: 6, onEvent: vi.fn() })).resolves.toEqual({ lastEventId: 7 })
    for (const [path, options] of request.mock.calls.slice(1)) {
      expect(path).toMatch(/^\/api\//)
      expect(options.headers.get('Authorization')).toBe('Bearer remote-token')
      expect(options.headers.get('X-PanWatch-Desktop-Session')).toBe(remote.session)
      expect(options.redirect).toBe('error')
      expect(options.mode).toBe('same-origin')
    }
    expect(request.mock.calls[2][1].headers.get('Last-Event-ID')).toBe('6')
  })

  it('keeps the capability off static pages and off the canonical server origin', async () => {
    window.__PANWATCH_DESKTOP__ = remote
    const request = vi.fn().mockResolvedValue(new Response())
    vi.stubGlobal('fetch', request)

    await fetchPanWatch('/_desktop/health')
    for (const path of ['/assets/logo.png', '/mcp', `${remote.serviceOrigin}/api/auth/status`, '//127.0.0.1:5184/api/auth/status']) {
      await fetchPanWatch(path, { headers: { 'X-PanWatch-Desktop-Session': 'invalid-external-value' } })
    }
    expect(request.mock.calls[0][1].headers.get('X-PanWatch-Desktop-Session')).toBe(remote.session)
    for (const [, options] of request.mock.calls.slice(1)) {
      expect(options.headers.has('X-PanWatch-Desktop-Session')).toBe(false)
    }
  })

  it('starts and restores a native notification session, then clears it when the JWT expires', async () => {
    window.__PANWATCH_DESKTOP__ = remote
    const request = vi.fn().mockResolvedValue(new Response())
    vi.stubGlobal('fetch', request)
    saveAuthSession('remote-token', expiresAt)
    window.__PANWATCH_DESKTOP__ = { ...remote, session: 'new-boot-capability' }
    syncDesktopNotificationSession()
    request.mockResolvedValueOnce(new Response(null, { status: 401 }))

    await expect(fetchAPI('/positions')).rejects.toThrow()
    const sessionRequests = request.mock.calls.filter(([path]) => path === '/_desktop/notifications/session')
    expect(sessionRequests.map(([, options]) => options.method)).toEqual(['POST', 'POST', 'DELETE'])
    expect(sessionRequests[0][1].headers.get('Authorization')).toBe('Bearer remote-token')
    expect(sessionRequests[1][1].headers.get('X-PanWatch-Desktop-Session')).toBe('new-boot-capability')
    expect(sessionRequests[2][1]).toMatchObject({ keepalive: true })
    expect(sessionRequests[2][1].headers.get('Authorization')).toBeNull()
    expect(getToken()).toBeNull()
  })
})

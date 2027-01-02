interface DesktopRuntime {
  mode: 'local' | 'remote'
  serviceOrigin: string
  appVersion: string
  serviceVersion?: string
  session: string
}

declare global {
  interface Window {
    __PANWATCH_DESKTOP__?: DesktopRuntime
  }
}

export function getDesktopRuntime(): DesktopRuntime | undefined {
  if (typeof window === 'undefined') return undefined
  const runtime = window.__PANWATCH_DESKTOP__
  if (!runtime || window.location.protocol !== 'http:' || window.location.hostname !== '127.0.0.1') {
    return undefined
  }
  return runtime
}

/** The business service address advertised to other devices and clients. */
export function serviceOrigin(): string {
  return getDesktopRuntime()?.serviceOrigin ?? (typeof window === 'undefined' ? '' : window.location.origin)
}

export function fetchPanWatch(path: string, options?: RequestInit): Promise<Response> {
  const runtime = getDesktopRuntime()
  if (!runtime) return fetch(path, options)

  const target = new URL(path, window.location.href)
  const ownApi = /^\/(?:api|_desktop)(?:\/|$)/.test(target.pathname)
  const headers = new Headers(options?.headers)
  if (target.origin !== window.location.origin || !ownApi) {
    headers.delete('X-PanWatch-Desktop-Session')
    return fetch(path, { ...options, headers })
  }
  headers.set('X-PanWatch-Desktop-Session', runtime.session)
  return fetch(path, { ...options, headers, mode: 'same-origin', redirect: 'error' })
}

export function openPanWatchPage(path: string) {
  if (getDesktopRuntime()) window.location.assign(path)
  else window.open(path, '_blank')
}

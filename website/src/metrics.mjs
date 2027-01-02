// Keep the event dimensions finite. Never send URLs, query strings or clipboard text.
export const events = ['github', 'download_page', 'desktop', 'ios', 'android', 'docker_copy'];
export const pages = ['home', 'features', 'reports', 'docs', 'mcp', 'download', 'privacy'];
export const sources = ['direct', 'google', 'bing', 'baidu', 'github', 'other'];

export function linkEvent(url, origin) {
  if (url.origin === origin && /^\/(zh\/)?download\/$/.test(url.pathname)) return 'download_page';
  if (url.hostname === 'testflight.apple.com') return 'ios';
  if (url.hostname === 'play.google.com') return 'android';
  if (url.hostname !== 'github.com') return;
  const path = url.pathname.replace(/\/$/, '').toLowerCase();
  if (path === '/tnt-likely/panwatch') return 'github';
  if (path === '/tnt-likely/panwatch/issues/307') return 'android';
  if (path.startsWith('/tnt-likely/panwatch/releases/tag/desktop/') ||
      (path.startsWith('/tnt-likely/panwatch/releases/download/desktop/') && /\.(dmg|exe)$/.test(path))) return 'desktop';
}

export function startMetrics() {
  if (location.hostname !== 'panwatch.beejz.com' || navigator.doNotTrack === '1' ||
      navigator.globalPrivacyControl || document.documentElement.dataset.pwEmbed) return;
  const lang = document.documentElement.lang === 'zh-CN' ? 'zh' : 'en';
  const page = location.pathname.replace(/^\/zh\//, '/').split('/')[1] || 'home';
  if (!pages.includes(page)) return;
  const ref = document.documentElement.dataset.pwSource;
  const source = sources.includes(ref) ? ref : 'direct';
  function count(event) {
    fetch('/_events', {
      method: 'POST', credentials: 'omit', keepalive: true, referrerPolicy: 'origin',
      headers: { 'X-PanWatch-Event': [event, page, lang, source].join('/') },
    }).catch(() => {});
  }
  function click(e) {
    if (!e.isTrusted || e.defaultPrevented || (e.type === 'auxclick' && e.button !== 1)) return;
    const link = e.target.closest('a[href]');
    if (!link) return;
    const event = linkEvent(new URL(link.href), location.origin);
    if (event) count(event);
  }
  document.addEventListener('click', click);
  document.addEventListener('auxclick', click);
  document.addEventListener('panwatch:docker-copy', () => count('docker_copy'));
}

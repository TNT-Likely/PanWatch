import { events, pages, sources } from './src/metrics.mjs';

const hostname = 'panwatch.beejz.com';

function optedOut(headers) {
  return headers.get('DNT') === '1' || headers.get('Sec-GPC') === '1';
}

async function count(request, env) {
  const { headers } = request;
  if (headers.get('Origin') !== 'https://' + hostname || request.body !== null) {
    return new Response(null, { status: 403 });
  }
  if (optedOut(headers)) return new Response(null, { status: 204 });
  const parts = (headers.get('X-PanWatch-Event') || '').split('/');
  const [event, page, lang, source] = parts;
  if (parts.length !== 4 || !events.includes(event) || !pages.includes(page) ||
      !['en', 'zh'].includes(lang) || !sources.includes(source)) {
    return new Response(null, { status: 400 });
  }
  await env.METRICS.prepare(`
    INSERT INTO conversions (day, event, page, lang, source)
    VALUES (date('now', '+8 hours'), ?, ?, ?, ?)
    ON CONFLICT (day, event, page, lang, source) DO UPDATE SET clicks = clicks + 1
  `).bind(event, page, lang, source).run();
  return new Response(null, { status: 204 });
}

// Keep the verification values and analytics site ID with this deployment.
function instrument(response, url, request, env) {
  const tags = [];
  if (url.pathname === '/') {
    for (const [name, value] of [
      ['google-site-verification', env.GOOGLE_SITE_VERIFICATION],
      ['msvalidate.01', env.BING_SITE_VERIFICATION],
    ]) {
      if (/^[a-zA-Z0-9_-]{16,128}$/.test(value || '')) {
        tags.push(`<meta name="${name}" content="${value}">`);
      }
    }
  }
  const token = env.CF_WEB_ANALYTICS;
  if (!optedOut(request.headers) && url.searchParams.get('embed') !== '1' && /^[0-9a-f]{32}$/.test(token || '')) {
    tags.push(`<script type="module" src="https://static.cloudflareinsights.com/beacon.min.js" data-cf-beacon='{"token":"${token}"}'></script>`);
  }
  if (!tags.length) return response;
  const html = new HTMLRewriter().on('head', {
    element(head) { head.append(tags.join(''), { html: true }); },
  }).transform(response);
  html.headers.delete('ETag');
  html.headers.set('Cache-Control', 'private, no-cache');
  return html;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.origin === 'https://' + hostname && url.pathname === '/_events' && request.method === 'POST') {
      return count(request, env);
    }
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return new Response(null, { status: 405, headers: { Allow: 'GET, HEAD' } });
    }
    if (url.protocol === 'http:') {
      url.protocol = 'https:';
      return Response.redirect(url, 308);
    }
    // This hostname used to serve the app. Never fall through to its origin.
    const response = await env.ASSETS.fetch(request);
    if (url.hostname === hostname && request.method === 'GET' && response.status === 200 &&
        response.headers.get('Content-Type')?.startsWith('text/html')) {
      return instrument(response, url, request, env);
    }
    return response;
  },
};

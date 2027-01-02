import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const distDir = path.resolve(__dirname, '..', 'dist');
const SITE = 'https://panwatch.beejz.com';

async function collectHtmlFiles(dir, base = '') {
  const entries = await fs.readdir(dir, { withFileTypes: true });
  const files = [];
  for (const e of entries) {
    const rel = base ? `${base}/${e.name}` : e.name;
    if (e.isDirectory()) {
      files.push(...(await collectHtmlFiles(path.join(dir, e.name), rel)));
    } else if (e.name.endsWith('.html')) {
      files.push(rel);
    }
  }
  return files;
}

test('dist build generates English-default root, /zh/ locale, SEO/GEO endpoints and OG images', async () => {
  assert.ok(existsSync(distDir), 'dist/ must exist after astro build');
  for (const required of [
    'index.html',
    'zh/index.html',
    'download/index.html',
    'zh/download/index.html',
    'mcp/index.html',
    'zh/mcp/index.html',
    'reports/index.html',
    'reports/510300-csi300-etf/index.html',
    'zh/reports/510300-csi300-etf/index.html',
    'features/tradingagents/index.html',
    'zh/features/panwatch-vs-ghostfolio/index.html',
    'docs/index.html',
    'docs/mcp/index.html',
    'zh/docs/nas-and-ai-setup/index.html',
    'privacy/index.html',
    'zh/privacy/index.html',
    'robots.txt',
    'llms.txt',
    'llms-full.txt',
    'sitemap-index.xml',
    'sitemap-0.xml',
    '_media/og-en.png',
    '_media/og-zh.png',
    '_media/en/portfolio.webp',
    '_media/zh/portfolio.webp',
  ]) {
    assert.ok(existsSync(path.join(distDir, required)), `Missing required artifact: ${required}`);
  }

  const rootHtml = await fs.readFile(path.join(distDir, 'index.html'), 'utf8');
  assert.match(rootHtml, /<html lang="en"/);

  const zhHtml = await fs.readFile(path.join(distDir, 'zh/index.html'), 'utf8');
  assert.match(zhHtml, /<html lang="zh-CN"/);

  const robots = await fs.readFile(path.join(distDir, 'robots.txt'), 'utf8');
  assert.match(robots, /Sitemap: https:\/\/panwatch\.beejz\.com\/sitemap-index\.xml/);
  assert.match(robots, /Baiduspider/);
  assert.match(robots, /OAI-SearchBot/);

  const sitemap = await fs.readFile(path.join(distDir, 'sitemap-0.xml'), 'utf8');
  assert.match(sitemap, /hreflang="en"/);
  assert.match(sitemap, /hreflang="zh-CN"/);
});

test('site icons come directly from the PanWatch product assets', async () => {
  const assets = path.resolve(__dirname, '../../frontend/public');
  for (const name of ['icon.svg', 'icon-192.png']) {
    const source = await fs.readFile(path.join(assets, name));
    const published = await fs.readFile(path.join(distDir, '_media', name));
    assert.deepEqual(published, source, `Website changed the product icon: ${name}`);
  }
});

test('every indexable HTML page has valid meta, canonical, hreflang, JSON-LD, and unbroken internal links', async () => {
  const htmlFiles = (await collectHtmlFiles(distDir)).filter((f) => f !== '404.html');
  assert.ok(htmlFiles.length >= 40, `Expected >= 40 static SEO pages, got ${htmlFiles.length}`);

  const titles = new Set();

  for (const rel of htmlFiles) {
    const html = await fs.readFile(path.join(distDir, rel), 'utf8');
    assert.match(html, /<link rel="icon" [^>]*href="\/_media\/icon\.svg"/, rel);
    assert.match(html, /<link rel="apple-touch-icon" href="\/_media\/icon-192\.png"/, rel);
    assert.equal([...html.matchAll(/<img src="\/_media\/icon\.svg"/g)].length, 2, `Header and footer logo in ${rel}`);

    const titleMatch = html.match(/<title>([^<]+)<\/title>/);
    assert.ok(titleMatch && titleMatch[1].trim().length >= 12, `Missing/short <title> in ${rel}`);
    assert.ok(!titles.has(titleMatch[1]), `Duplicate <title> "${titleMatch[1]}" in ${rel}`);
    titles.add(titleMatch[1]);

    const descMatch = html.match(/<meta name="description" content="([^"]+)"/);
    assert.ok(descMatch && descMatch[1].trim().length >= 28, `Missing/short description in ${rel}`);

    const h1Count = [...html.matchAll(/<h1[\s>]/g)].length;
    assert.equal(h1Count, 1, `Expected exactly one <h1> in ${rel}, found ${h1Count}`);

    const route = '/' + rel.replace(/index\.html$/, '');
    const enPath = route.replace(/^\/zh\//, '/');
    assert.ok(html.includes(`rel="canonical" href="${SITE}${route}"`), rel);
    for (const [lang, pathname] of [['en', enPath], ['zh-CN', '/zh' + enPath], ['x-default', enPath]]) {
      assert.ok(html.includes(`hreflang="${lang}" href="${SITE}${pathname}"`), rel);
      assert.ok(existsSync(path.join(distDir, pathname, 'index.html')), pathname);
    }

    const ldBlocks = [...html.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/g)];
    assert.ok(ldBlocks.length >= 2, `Expected >= 2 JSON-LD schemas in ${rel}`);
    for (const block of ldBlocks) {
      const parsed = JSON.parse(block[1]);
      assert.equal(parsed['@context'], 'https://schema.org');
    }

    for (const [, href] of html.matchAll(/\b(?:src|href)="([^"]+)"/g)) {
      const url = new URL(href, SITE + route);
      if (url.origin !== SITE) continue;
      const target = path.join(distDir, url.pathname, url.pathname.endsWith('/') ? 'index.html' : '');
      assert.ok(existsSync(target), `Broken link or media "${href}" in ${rel}`);
      if (url.hash && target.endsWith('.html')) {
        const page = await fs.readFile(target, 'utf8');
        assert.ok(page.includes(`id="${decodeURIComponent(url.hash.slice(1))}"`), `Broken section ${href} in ${rel}`);
      }
    }

    const body = html.split('<body>')[1].replace(/<script\b[^>]*>[\s\S]*?<\/script>/g, '').replace(/<[^>]+>/g, ' ');
    assert.equal([...body.matchAll(/\bMIT\b/g)].length, 1, `License duplicated in ${rel}`);
    assert.doesNotMatch(body, /赞助商|Sponsors\b/i);
  }
});

test('homepage language routing respects browser order, user choice, shared links and crawlers', async () => {
  async function visit({ path: url = '/', languages = ['zh-CN'], saved, agent = 'Browser' } = {}) {
    const location = new URL(url, SITE);
    const file = path.join(distDir, location.pathname, 'index.html');
    const page = await fs.readFile(file, 'utf8');
    const init = page.match(/<script>([\s\S]*?)<\/script>/)[1];
    const storage = new Map([['pw-lang', saved]]);
    let redirect;
    location.replace = (target) => { redirect = target; };
    vm.runInNewContext(init, {
      document: { documentElement: { dataset: {} } },
      navigator: { userAgent: agent, languages, language: languages[0] },
      location, URLSearchParams,
      localStorage: { getItem: (k) => storage.get(k), setItem: (k, v) => storage.set(k, v) },
    });
    return redirect;
  }
  assert.equal(await visit({ languages: ['en-US', 'zh-CN'] }), undefined);
  assert.equal(await visit({ languages: ['fr'] }), undefined);
  assert.equal(await visit({ path: '/?from=docs#workspace' }), '/zh/?from=docs#workspace');
  assert.equal(await visit({ saved: 'en' }), undefined);
  assert.equal(await visit({ saved: 'zh', languages: ['en-US'] }), '/zh/');
  assert.equal(await visit({ agent: 'Googlebot' }), undefined);
  assert.equal(await visit({ path: '/zh/', saved: 'en' }), undefined);
  assert.equal(await visit({ path: '/reports/' }), undefined);
  assert.equal(await visit({ path: '/zh/reports/?lang=en' }), '/reports/?lang=en');
});

test('both homepages expose the three sample reports and the complete product gallery', async () => {
  for (const prefix of ['', '/zh']) {
    const html = await fs.readFile(path.join(distDir, prefix, 'index.html'), 'utf8');
    const market = html.match(/<figure class="market"[\s\S]*?<\/figure>/)[0];
    assert.equal([...market.matchAll(/data-symbol\b/g)].length, 3);
    assert.equal([...market.matchAll(/class="report-link"/g)].length, 3);
    assert.equal([...html.matchAll(/<figure class="workspace-view"/g)].length, 5);
    assert.match(html, /tradingagents-demo\.(mp4|gif)/);
    assert.doesNotMatch(html, /<video[^>]*autoplay/);
    assert.equal([...html.matchAll(/<details>/g)].length, 4);
  }
});

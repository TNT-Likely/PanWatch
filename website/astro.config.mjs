import { defineConfig } from 'astro/config';
import sitemap from '@astrojs/sitemap';

const SITE = 'https://panwatch.beejz.com';

function pairAlternates(url) {
  const path = url.replace(SITE, '') || '/';
  const isZh = path === '/zh/' || path.startsWith('/zh/');
  const enPath = isZh ? (path.replace(/^\/zh/, '') || '/') : path;
  const zhPath = isZh ? path : (path === '/' ? '/zh/' : `/zh${path}`);
  return [
    { lang: 'en', url: `${SITE}${enPath}` },
    { lang: 'zh-CN', url: `${SITE}${zhPath}` },
    { lang: 'x-default', url: `${SITE}${enPath}` },
  ];
}

export default defineConfig({
  site: SITE,
  devToolbar: { enabled: false },
  trailingSlash: 'always',
  compressHTML: true,
  build: {
    format: 'directory',
  },
  integrations: [
    sitemap({
      changefreq: 'weekly',
      priority: 0.8,
      filter: (page) => !page.includes('/404'),
      serialize(item) {
        const isTop = item.url === `${SITE}/` || item.url === `${SITE}/zh/`;
        const isHigh = /\/(mcp|download|reports)\/$/.test(item.url);
        return {
          ...item,
          priority: isTop ? 1.0 : isHigh ? 0.9 : 0.8,
          links: pairAlternates(item.url),
        };
      },
    }),
  ],
});

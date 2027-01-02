# PanWatch Official Website (`panwatch.beejz.com`)

Bilingual (`en` default at `/` + `zh-CN` at `/zh/`, with SEO-safe browser language auto-detection) static marketing, public 9-Agent sample report library, MCP showcase, and documentation website for **PanWatch**, built with **Astro 5** for zero-JS initial paint and maximum SEO / GEO (AI search) visibility.

## Local Development & Verification

```bash
pnpm --dir website install
pnpm --dir website dev       # http://127.0.0.1:4321
pnpm --dir website build     # Optimizes WebP screenshots, generates OG PNGs & static HTML into website/dist
pnpm --dir website test      # Audits titles, meta, canonicals, hreflang, JSON-LD schemas & internal links
```

## Deploy to Cloudflare Workers

Use a clean checkout with Node.js 24, pnpm 9.15.9, ffmpeg and a Chinese font
for the share cards. The build reads the product icons and screenshots from
the repository. The Worker serves `website/dist` and accepts aggregate counts at `POST /_events`.

```bash
cd website
pnpm install --frozen-lockfile
pnpm build && pnpm test && pnpm exec tsc --noEmit
pnpm dlx wrangler@4.96.0 d1 migrations apply METRICS --remote
pnpm dlx wrangler@4.96.0 deploy --dry-run
pnpm dlx wrangler@4.96.0 deploy
```

Cloudflare manages DNS and TLS for the Worker custom domain
`panwatch.beejz.com`. The website covers all paths, including 404s, without
contacting the former application server. The replacement `/sw.js` retires the
old app cache on browser update. For a site rollback, restore the last known
good Worker version and keep the domain binding in place.

## Search and website analytics

The production Worker reads the public verification values from the
`GOOGLE_SITE_VERIFICATION` and `BING_SITE_VERIFICATION` bindings and the
Web Analytics snippet ID from `CF_WEB_ANALYTICS`. Use `wrangler secret put`
with each name when configuring or rotating a value. These are the HTML tag
contents and public beacon ID. Never supply an account API key. Local builds
and forks send no events. Use a separate D1 database and domain for a fork.

View pages and referrals in Cloudflare Web Analytics. To review the last
28 days of action counts, run this from `website/` or use the D1 console.

```sh
pnpm dlx wrangler@4.96.0 d1 execute METRICS --remote --command \
  "SELECT day, event, source, lang, page, clicks FROM conversions
   WHERE day >= date('now', '+8 hours', '-27 days') ORDER BY day DESC, clicks DESC"
```

Each day follows Asia/Shanghai time. Counts cover visits to the download page
via site links, clicks to distribution channels, repository links and successful
Docker command copies. They do not measure completed downloads or unique users.
The source category is reused for internal navigation within the tab.

## Search indexing

1. Submit `https://panwatch.beejz.com/sitemap-index.xml` in **Google Search Console**, **Bing Webmaster Tools** (enable IndexNow), and **Baidu Search Resource Platform**.
2. Set `https://panwatch.beejz.com` as the repository **Website** URL on GitHub (`TNT-Likely/PanWatch`), Docker Hub description, and `server.json` (`websiteUrl` -> `https://panwatch.beejz.com/mcp/`).

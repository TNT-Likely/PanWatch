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
the repository. The Worker serves only the contents of `website/dist`.

```bash
cd website
pnpm install --frozen-lockfile
pnpm build && pnpm test && pnpm exec tsc --noEmit
pnpm dlx wrangler@4.96.0 deploy --dry-run
pnpm dlx wrangler@4.96.0 deploy
```

The route covers all paths on the existing proxied `panwatch.beejz.com`
record. Keep the previous origin out of the request path, including on 404s.
The replacement `/sw.js` retires the old app cache on browser update. For a
site rollback, restore the last known good Worker version. Removing the route
will expose the previous application again if its origin is still running.

## Post-Launch SEO & GEO Checklist

1. Submit `https://panwatch.beejz.com/sitemap-index.xml` in **Google Search Console**, **Bing Webmaster Tools** (enable IndexNow), and **Baidu Search Resource Platform**.
2. Set `https://panwatch.beejz.com` as the repository **Website** URL on GitHub (`TNT-Likely/PanWatch`), Docker Hub description, and `server.json` (`websiteUrl` -> `https://panwatch.beejz.com/mcp/`).

import fs from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import sharp from 'sharp';
import { contours, plot, prices } from '../src/plot.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const siteRoot = path.resolve(__dirname, '..');
const repoRoot = path.resolve(siteRoot, '..');
const outDir = path.join(siteRoot, 'public', '_media');

async function ensureDir(dir) {
  await fs.mkdir(dir, { recursive: true });
}

async function toWebp(src, dest, maxWidth = 1600, quality = 84) {
  await ensureDir(path.dirname(dest));
  await sharp(src)
    .resize({ width: maxWidth, withoutEnlargement: true })
    .webp({ quality, effort: 4 })
    .toFile(dest);
}

function buildOgSvg(locale) {
  const zh = locale === 'zh';
  const { points, line, last } = plot(prices['510300.SH']);
  const font = zh ? 'Songti SC, Noto Serif CJK SC, serif' : 'Georgia, serif';
  return `<svg width="1200" height="630" viewBox="0 0 1200 630" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <linearGradient id="ink" x1="0" x2="0" y1="0" y2="1">
        <stop stop-color="#e8c78e" stop-opacity=".9" />
        <stop offset="100%" stop-color="#e8c78e" stop-opacity="0" />
      </linearGradient>
    </defs>
    <rect width="1200" height="630" fill="#10110f"/>
    <g fill="#f4f2e9" font-family="Helvetica, Arial, sans-serif">
      <text x="128" y="89" font-size="33" font-weight="700" letter-spacing="-1">PanWatch</text>
      <text x="1136" y="85" font-size="20" fill="#aaa99f" text-anchor="end">panwatch.beejz.com</text>
      <path d="M64 142H1136M64 503H1136" stroke="#383934"/>
      <g font-family="${font}" font-size="${zh ? 88 : 72}" letter-spacing="-2">
        <text x="60" y="303">${zh ? '三地持仓，' : 'Three markets.'}</text>
        <text x="60" y="405" fill="#e8c78e" font-style="${zh ? 'normal' : 'italic'}">${zh ? '一屏看清。' : 'One portfolio.'}</text>
      </g>
      <text x="64" y="569" font-size="25" fill="#d3d2c9">${zh ? '盯盘侠 · 开源自托管 AI 投研工作台' : 'Open-source portfolio tracking and AI research'}</text>
    </g>
    <g transform="translate(586 164) scale(.94 1)" fill="none">
      <path d="${contours(points)}" stroke="url(#ink)" stroke-width="1.2"/>
      <path d="${line}" stroke="#e8c78e" stroke-width="2.2" stroke-linejoin="round"/>
      <circle cx="${last.x}" cy="${last.y}" r="7" fill="#e8c78e"/>
    </g>
  </svg>`;
}

async function main() {
  await ensureDir(outDir);
  await ensureDir(path.join(outDir, 'zh'));
  await ensureDir(path.join(outDir, 'en'));

  const shots = ['portfolio', 'opportunities', 'papertrading', 'alerts'];
  for (const name of shots) {
    await toWebp(
      path.join(repoRoot, 'docs', 'screenshots', 'zh-CN', `${name}.png`),
      path.join(outDir, 'zh', `${name}.webp`),
      1600,
    );
    await toWebp(
      path.join(repoRoot, 'docs', 'screenshots', `${name}.png`),
      path.join(outDir, 'en', `${name}.webp`),
      1600,
    );
  }

  // Use the product artwork for the web, home screen and share cards.
  const productAssets = path.join(repoRoot, 'frontend', 'public');
  for (const name of ['icon.svg', 'icon-192.png']) {
    await fs.copyFile(path.join(productAssets, name), path.join(outDir, name));
  }
  const logo = await sharp(path.join(outDir, 'icon.svg')).resize(48, 48).png().toBuffer();
  for (const locale of ['zh', 'en']) {
    await sharp(Buffer.from(buildOgSvg(locale)))
      .composite([{ input: logo, left: 64, top: 54 }])
      .png({ compressionLevel: 9 }).toFile(path.join(outDir, `og-${locale}.png`));
  }

  // Keep the demo usable on build hosts without ffmpeg or the H.264 encoder.
  for (const locale of ['zh', 'en']) {
    const gif = path.join(repoRoot, 'docs', 'screenshots', locale === 'zh' ? 'zh-CN' : '', 'tradingagents-demo.gif');
    const mp4 = path.join(outDir, locale, 'tradingagents-demo.mp4');
    const fallback = path.join(outDir, locale, 'tradingagents-demo.gif');
    const cached = existsSync(mp4) && await fs.stat(mp4);
    if (cached && cached.size && cached.mtimeMs >= (await fs.stat(gif)).mtimeMs) continue;
    const result = spawnSync('ffmpeg', [
      '-y', '-i', gif, '-movflags', 'faststart', '-pix_fmt', 'yuv420p',
      '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2',
      '-c:v', 'libx264', '-crf', '26', '-preset', 'veryfast', mp4,
    ], { stdio: 'ignore' });
    if (result.status === 0) {
      await fs.rm(fallback, { force: true });
    } else {
      await fs.rm(mp4, { force: true });
      await fs.copyFile(gif, fallback);
    }
  }
}

main().catch((err) => {
  console.error('[prepare-assets] Failed:', err);
  process.exit(1);
});

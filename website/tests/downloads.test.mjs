import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

const version = '0.3.0';
const releases = 'https://github.com/TNT-Likely/PanWatch/releases';
const tag = `${releases}/tag/desktop/${version}`;
const assets = `${releases}/download/desktop/${version}`;
const files = ['Full', 'Lite'].flatMap(edition => [
  `${assets}/PanWatch-${edition}-macOS-arm64.dmg`,
  `${assets}/PanWatch-${edition}-Windows-x64-setup.exe`,
]);

for (const prefix of ['', 'zh/']) {
  test(`/${prefix} points to one stable desktop release in both editions`, async () => {
    const read = file => readFile(new URL(file, import.meta.url), 'utf8');
    const site = `../dist/${prefix}`;
    const home = await read(`${site}index.html`);
    assert.ok(home.includes(`href="${tag}"`));
    const download = await read(`${site}download/index.html`);
    assert.ok(download.includes(`href="/${prefix}docs/desktop-macos/"`));
    assert.match(download, /sunxiao0721\/panwatch:latest/);
    const guide = await read(`${site}docs/desktop-macos/index.html`);
    const readme = await read(prefix ? '../../README.zh-CN.md' : '../../README.md');
    for (const text of [download, guide, readme]) {
      for (const url of [tag, ...files, `${assets}/SHA256SUMS.txt`]) {
        const link = text === readme ? `](${url})` : `href="${url}"`;
        assert.equal(text.split(link).length, 2, `Expected one link to ${url}`);
      }
      assert.match(text, prefix ? /Windows 安装包未签名/ : /Windows installers are unsigned/);
      assert.doesNotMatch(text, /releases\/(?:tag|download)\/desktop\/0\.2\.|0\.3\.0 (?:[Pp]review|预览版)/);
    }
  });
}

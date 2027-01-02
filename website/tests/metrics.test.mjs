import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';
import { linkEvent } from '../src/metrics.mjs';
import worker from '../worker.mjs';

const origin = 'https://panwatch.beejz.com';

test('repository, download page, desktop and mobile actions are distinct', () => {
  const classify = href => linkEvent(new URL(href, origin), origin);
  assert.equal(classify('/zh/download/?lang=zh'), 'download_page');
  assert.equal(classify('/download/'), 'download_page');
  assert.equal(classify('https://github.com/TNT-Likely/PanWatch/'), 'github');
  assert.equal(classify('https://github.com/TNT-Likely/PanWatch/releases/tag/desktop/0.2.0'), 'desktop');
  assert.equal(classify('https://github.com/TNT-Likely/PanWatch/issues/307'), 'android');
  assert.equal(classify('https://testflight.apple.com/join/demo'), 'ios');
  assert.equal(classify('https://example.org/download/'), undefined);
  assert.equal(classify('https://github.com/TNT-Likely/PanWatch/security'), undefined);
});

test('a referral category survives language redirects without saving URLs or search terms', async () => {
  const saved = new Map();
  const sessionStorage = { getItem: k => saved.get(k), setItem: (k, v) => saved.set(k, v) };
  async function load(path, referrer, opts = {}) {
    const html = await fs.readFile(new URL('../dist' + path + 'index.html', import.meta.url), 'utf8');
    const location = new URL(path, origin);
    location.replace = () => {};
    const dataset = {};
    vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], {
      location, URL, URLSearchParams, sessionStorage,
      document: { referrer, documentElement: { dataset } },
      navigator: { userAgent: 'Browser', languages: ['zh-CN'], ...opts },
    });
    return dataset.pwSource;
  }
  assert.equal(await load('/', 'https://www.google.com/search?q=sensitive'), 'google');
  assert.equal(await load('/zh/', origin + '/'), 'google');
  assert.deepEqual([...saved.entries()], [['pw-source', 'google']]);
  assert.equal(await load('/', 'https://www.bing.com/'), 'bing');
  assert.equal(await load('/', 'https://google.com.example.org/'), 'other');
  assert.equal(await load('/', '', { doNotTrack: '1' }), undefined);
  assert.equal(await load('/', '', { globalPrivacyControl: true }), undefined);
});

test('only same-origin anonymous counters reach D1, with allowlisted dimensions', async () => {
  const writes = [];
  const env = { METRICS: { prepare: () => ({
    bind: (...args) => ({ run: async () => { writes.push(args); } }),
  }) } };
  const post = (action, extra = {}, body) => worker.fetch(new Request(origin + '/_events', {
    method: 'POST', headers: { Origin: origin, 'X-PanWatch-Event': action, ...extra }, body,
  }), env);
  const action = 'docker_copy/home/zh/google';
  assert.equal((await post(action, { Origin: 'https://example.org' })).status, 403);
  assert.equal((await post(action, {}, 'clipboard')).status, 403);
  for (const invalid of ['new/home/zh/direct', 'github/private/zh/google', 'ios/home/de/bing',
    'docker_copy/home/zh/q=private', action + '/extra']) {
    assert.equal((await post(invalid)).status, 400);
  }
  for (const key of ['DNT', 'Sec-GPC']) assert.equal((await post(action, { [key]: '1' })).status, 204);
  assert.equal(writes.length, 0);
  assert.equal((await post(action)).status, 204);
  assert.deepEqual(writes, [['docker_copy', 'home', 'zh', 'google']]);
});

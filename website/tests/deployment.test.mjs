import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';
import worker from '../worker.mjs';

test('HTTP redirects to the same HTTPS page and preserves the language choice', async () => {
  const res = await worker.fetch(new Request('http://panwatch.beejz.com/download/?lang=zh'));
  assert.equal(res.status, 308);
  assert.equal(res.headers.get('Location'), 'https://panwatch.beejz.com/download/?lang=zh');
});

test('the site serves only assets, including misses, and rejects app writes', async () => {
  const paths = [];
  const env = { ASSETS: { fetch(request) {
    paths.push(new URL(request.url).pathname);
    return new Response(null, { status: paths.at(-1) === '/' ? 200 : 404 });
  } } };
  const root = 'https://panwatch.beejz.com/';
  assert.equal((await worker.fetch(new Request(root, { method: 'HEAD' }), env)).status, 200);
  assert.equal((await worker.fetch(new Request(root + 'login'), env)).status, 404);
  const write = await worker.fetch(new Request(root + 'api/', { method: 'POST' }), env);
  assert.equal(write.status, 405);
  assert.deepEqual(paths, ['/', '/login']);
});

test('the replacement service worker retires only the former app cache', async () => {
  const events = {};
  const calls = [];
  const code = await fs.readFile(new URL('../dist/sw.js', import.meta.url), 'utf8');
  vm.runInNewContext(code, {
    self: {
      addEventListener: (name, handler) => { events[name] = handler; },
      skipWaiting: async () => calls.push('skipWaiting'),
      registration: { unregister: async () => calls.push('unregister') },
    },
    caches: { delete: async (name) => calls.push(name) },
  });
  for (const name of ['install', 'activate']) {
    let done;
    events[name]({ waitUntil: (promise) => { done = promise; } });
    await done;
  }
  assert.deepEqual(calls, ['skipWaiting', 'panwatch-v2', 'unregister']);
  assert.equal(events.fetch, undefined);
});

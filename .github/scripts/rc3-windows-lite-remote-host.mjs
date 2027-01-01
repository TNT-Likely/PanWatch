// Optional data-path proof via the installed app's own Windows WebView.
const [debugPort, appPort, operation] = process.argv.slice(2);
const origin = `http://127.0.0.1:${appPort}`;
const account = { name: 'Synthetic Windows Lite account', amount: 42 };

function probe(target) {
  return new Promise((resolve, reject) => {
    const socket = new WebSocket(target);
    const timer = setTimeout(() => finish('devtools_timeout'), 4000);
    function finish(error, value) {
      clearTimeout(timer);
      socket.close();
      if (error) reject(new Error(error));
      else resolve(value);
    }
    const expression = `(async () => {
      if (location.origin !== ${JSON.stringify(origin)}) return false;
      const runtime = window.__PANWATCH_DESKTOP__;
      if (!runtime?.session || runtime.mode !== 'remote') return false;
      const response = await fetch('/api/accounts', {
        method: ${JSON.stringify(operation === 'write' ? 'POST' : 'GET')},
        headers: {'X-PanWatch-Desktop-Session':runtime.session, 'Content-Type':'application/json'},
        body: ${operation === 'write' ? JSON.stringify(JSON.stringify(account)) : 'undefined'}
      });
      if (response.status !== ${operation === 'write' ? 201 : 200}) return false;
      const payload = (await response.json()).data;
      const record = Array.isArray(payload) ? payload[0] : payload;
      return record?.name === ${JSON.stringify(account.name)} && record?.amount === ${account.amount};
    })()`;
    socket.addEventListener('open', () => socket.send(JSON.stringify({
      id: 1, method: 'Runtime.evaluate',
      params: { expression, awaitPromise: true, returnByValue: true },
    })), { once: true });
    socket.addEventListener('error', () => finish('devtools_connection'), { once: true });
    socket.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data);
      if (message.id === 1) finish(null, message.result?.result?.value === true);
    });
  });
}

const deadline = Date.now() + 7000;
try {
  while (Date.now() < deadline) {
    const targets = await fetch(`http://127.0.0.1:${debugPort}/json/list`, {
      signal: AbortSignal.timeout(750),
    }).then(response => response.json()).catch(() => []);
    const selected = targets.find(tab => tab.type === 'page' && tab.url?.startsWith(`${origin}/`));
    if (selected && new URL(selected.webSocketDebuggerUrl).hostname === '127.0.0.1') {
      console.log(await probe(selected.webSocketDebuggerUrl) ? 'pass' : 'probe_returned_false');
      process.exit(0);
    }
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  console.log('no_devtools_target');
} catch {
  console.log('devtools_error');
}

/**
 * Settings-tab probe: click every tab and report what rendered.
 *
 * `smoke.mjs` proves a page mounts; it cannot see a *tab* that throws when it is
 * opened, because tabs are component state rather than a URL. This drives the
 * real bundle in headless Chrome: click a tab, wait, and read whether React is
 * still mounted, how much text is on screen and whether a 4xx/5xx escaped.
 *
 * Usage: node scripts/tabs.mjs --url http://127.0.0.1:8032/app/
 */
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const CANDIDATES = ['google-chrome', 'chromium', 'chromium-browser', 'google-chrome-stable'];

const arg = (name, fallback = null) => {
  const index = process.argv.indexOf(`--${name}`);
  return index === -1 ? fallback : process.argv[index + 1];
};

async function resolveChrome() {
  for (const name of CANDIDATES) {
    const found = await new Promise((resolve) => {
      const probe = spawn('which', [name], { stdio: ['ignore', 'pipe', 'ignore'] });
      let out = '';
      probe.stdout.on('data', (chunk) => {
        out += chunk.toString();
      });
      probe.on('close', (code) => resolve(code === 0 ? out.trim() : null));
    });
    if (found) return found;
  }
  return null;
}

class Cdp {
  constructor(socket) {
    this.socket = socket;
    this.id = 0;
    this.pending = new Map();
    this.listeners = [];
    socket.onmessage = (event) => {
      const message = JSON.parse(event.data);
      if (message.id && this.pending.has(message.id)) {
        const { resolve, reject } = this.pending.get(message.id);
        this.pending.delete(message.id);
        if (message.error) reject(new Error(JSON.stringify(message.error)));
        else resolve(message.result);
        return;
      }
      for (const listener of this.listeners) listener(message);
    };
  }

  send(method, params = {}, sessionId) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.socket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
    });
  }

  on(listener) {
    this.listeners.push(listener);
  }
}

async function connect(port) {
  const deadline = Date.now() + 15000;
  let version = null;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (response.ok) {
        version = await response.json();
        break;
      }
    } catch {
      /* not up yet */
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  if (!version) throw new Error(`Chrome did not expose a debugger on port ${port}`);
  const socket = new WebSocket(version.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.onopen = resolve;
    socket.onerror = () => reject(new Error('could not open the CDP websocket'));
  });
  return new Cdp(socket);
}

const TAB_LABELS = [
  'General',
  'Broker connections',
  'Account management',
  'Account registry',
  'Configuration centre',
  'Trading mode',
  'Broker routing',
  'Risk management',
  'Strategy configuration',
  'Market data',
  'Trading sessions',
  'Execution permissions',
  'Notifications',
  'Telegram',
  'Security & audit',
];

const url = arg('url', 'http://127.0.0.1:8020/app/');
const chrome = await resolveChrome();
if (!chrome) {
  console.error('tabs: no Chrome/Chromium found');
  process.exit(2);
}

const profile = mkdtempSync(join(tmpdir(), 'console-tabs-'));
const port = Number(arg('port', '9345'));
const child = spawn(
  chrome,
  [
    '--headless=new',
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--no-sandbox',
    '--disable-gpu',
    '--disable-dev-shm-usage',
    'about:blank',
  ],
  { stdio: 'ignore' }
);

const results = [];
let failure = null;
try {
  const browser = await connect(port);
  const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
  const send = (method, params) => browser.send(method, params, sessionId);

  const exceptions = [];
  const badResponses = [];
  browser.on((message) => {
    if (message.sessionId !== sessionId) return;
    if (message.method === 'Runtime.exceptionThrown') {
      const detail = message.params.exceptionDetails;
      exceptions.push(detail.exception?.description || detail.text);
    }
    if (message.method === 'Network.responseReceived' && message.params.response.status >= 400) {
      badResponses.push(`${message.params.response.status} ${message.params.response.url}`);
    }
  });
  await send('Runtime.enable');
  await send('Network.enable');
  await send('Page.enable');

  await send('Page.navigate', { url: `${url.replace(/#.*$/, '')}#settings` });
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    const mounted = await send('Runtime.evaluate', {
      expression: 'document.querySelector("#root")?.children.length ?? 0',
      returnByValue: true,
    }).then((r) => r.result.value);
    if (mounted > 0) break;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  await new Promise((resolve) => setTimeout(resolve, 1200));

  for (const label of TAB_LABELS) {
    const before = exceptions.length;
    const clicked = await send('Runtime.evaluate', {
      expression: `(() => {
        //: Scope to the content area: several tab labels also exist in the
        //: sidebar navigation ("Notifications"), and clicking the nav item
        //: leaves Settings instead of switching tab.
        const buttons = [...document.querySelectorAll('button')].filter(
          (item) => !item.closest('aside') && !item.closest('header')
        );
        const button = buttons.find((item) => item.textContent.trim() === ${JSON.stringify(label)});
        if (!button) return { clicked: false, candidates: buttons.map((b) => b.textContent.trim()).filter((t) => t && t.length < 40).slice(0, 40) };
        button.click();
        return { clicked: true };
      })()`,
      returnByValue: true,
    }).then((r) => r.result.value);
    if (!clicked?.clicked) {
      console.log(`missing tab ${label}: ${JSON.stringify(clicked?.candidates)}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 900));
    const snapshot = await send('Runtime.evaluate', {
      expression: `(() => ({
        root: document.querySelector('#root')?.children.length ?? 0,
        text: (document.body.innerText || '').trim().length,
        headings: document.querySelectorAll('h1,h2,h3').length,
        sample: (document.body.innerText || '').trim().slice(0, 90).replace(/\\s+/g, ' '),
      }))()`,
      returnByValue: true,
    }).then((r) => r.result.value || {});
    results.push({
      label,
      clicked: Boolean(clicked?.clicked),
      exception: exceptions.slice(before).join(' | ') || '',
      ...snapshot,
    });
  }

  await browser.send('Target.closeTarget', { targetId });
} catch (error) {
  failure = error.message;
} finally {
  const exited = new Promise((resolve) => child.once('exit', resolve));
  child.kill('SIGKILL');
  await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 3000))]);
  try {
    rmSync(profile, { recursive: true, force: true });
  } catch {
    /* best effort */
  }
}

for (const row of results) {
  const problems = [];
  if (!row.clicked) problems.push('tab button not found');
  if (row.exception) problems.push(`uncaught: ${row.exception.slice(0, 200)}`);
  if (!row.root) problems.push('React unmounted (#root empty)');
  if (row.text < 120) problems.push(`blank-ish: text=${row.text}`);
  console.log(
    `${(problems.length ? 'FAIL' : 'ok').padEnd(5)} ${row.label.padEnd(22)} ` +
      `text=${String(row.text).padStart(5)} headings=${String(row.headings).padStart(2)} ` +
      `sample=${JSON.stringify(row.sample)}` +
      (problems.length ? `\n      -> ${problems.join('; ')}` : '')
  );
}
if (failure) console.error(`tabs: ${failure}`);
process.exit(failure || results.some((r) => r.exception || !r.root || !r.clicked) ? 1 : 0);


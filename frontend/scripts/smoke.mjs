/**
 * Console smoke test: does the built bundle actually *render*?
 *
 * `vite build` only proves the module graph is valid. It cannot see a temporal
 * dead zone, a hook reading a `const` declared below it, or a component that
 * throws on first render — all of which produce a successful build and a blank
 * page. This loads the real bundle in headless Chrome, waits for React to mount,
 * and fails on any uncaught exception.
 *
 * That is not hypothetical: a `useEffect` placed above the `useState`/`useRef`
 * it read shipped a ReferenceError and an empty `#root` while the build reported
 * success.
 *
 * Usage:
 *   node scripts/smoke.mjs
 *   node scripts/smoke.mjs --url http://127.0.0.1:8020/app/ --routes overview,risk
 *
 * Requires a Chrome/Chromium binary (`--chrome` to name one). No npm packages.
 */
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const CANDIDATES = ['google-chrome', 'chromium', 'chromium-browser', 'google-chrome-stable'];

function arg(name, fallback = null) {
  const index = process.argv.indexOf(`--${name}`);
  return index === -1 ? fallback : process.argv[index + 1];
}

async function resolveChrome() {
  const explicit = arg('chrome');
  if (explicit) return explicit;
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

/** Minimal CDP client on Node's global WebSocket (no dev dependency). */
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
      this.socket.send(
        JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) })
      );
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
      // The debugger endpoint is not up yet; wait rather than guess.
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

/** Load `url` in a fresh tab and report what actually happened. */
async function probe(browser, url) {
  const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
  const send = (method, params) => browser.send(method, params, sessionId);

  const exceptions = [];
  const consoleErrors = [];
  const badResponses = [];
  browser.on((message) => {
    if (message.sessionId !== sessionId) return;
    if (message.method === 'Runtime.exceptionThrown') {
      const detail = message.params.exceptionDetails;
      exceptions.push(detail.exception?.description || detail.text);
    }
    if (message.method === 'Runtime.consoleAPICalled' && message.params.type === 'error') {
      consoleErrors.push(
        message.params.args.map((a) => a.description || a.value || '').join(' ').slice(0, 200)
      );
    }
    if (message.method === 'Network.responseReceived' && message.params.response.status >= 400) {
      badResponses.push(`${message.params.response.status} ${message.params.response.url}`);
    }
  });

  await send('Runtime.enable');
  await send('Network.enable');
  await send('Page.enable');
  await send('Page.navigate', { url });

  // Wait for React to mount rather than for a fixed delay: a page that renders
  // after 400 ms is not a failure, and one that never renders is.
  let mounted = false;
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    const result = await send('Runtime.evaluate', {
      expression: 'document.querySelector("#root")?.children.length ?? 0',
      returnByValue: true,
    }).catch(() => null);
    if ((result?.result?.value ?? 0) > 0) {
      mounted = true;
      break;
    }
    if (exceptions.length) break;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  await new Promise((resolve) => setTimeout(resolve, 1000));

  const summary = await send('Runtime.evaluate', {
    expression: `(() => ({
      text: (document.body.innerText || '').length,
      headings: document.querySelectorAll('h1,h2,h3,h4,h5,h6').length,
      h1: document.querySelector('h1')?.textContent?.trim() || null,
      buttons: document.querySelectorAll('button').length,
      hash: window.location.hash,
    }))()`,
    returnByValue: true,
  })
    .then((r) => r.result.value)
    .catch(() => ({}));

  await browser.send('Target.closeTarget', { targetId });
  return { url, mounted, exceptions, consoleErrors, badResponses, ...summary };
}

const url = arg('url', 'http://127.0.0.1:8020/app/');
const routes = (arg('routes', 'overview,risk') || '').split(',').filter(Boolean);
const chrome = await resolveChrome();
if (!chrome) {
  console.error('smoke: no Chrome/Chromium found; pass --chrome <path>');
  process.exit(2);
}

const profile = mkdtempSync(join(tmpdir(), 'console-smoke-'));
const port = Number(arg('port', '9333'));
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

let failure = null;
const results = [];
try {
  const browser = await connect(port);
  for (const route of ['', ...routes.map((r) => `#${r}`)]) {
    results.push(await probe(browser, `${url.replace(/#.*$/, '')}${route}`));
  }
} catch (error) {
  failure = error.message;
} finally {
  // Wait for the browser to actually exit before removing its profile: Chrome
  // keeps writing to it for a moment after SIGKILL, and a temp directory is not
  // worth failing a render check over.
  const exited = new Promise((resolve) => child.once('exit', resolve));
  child.kill('SIGKILL');
  await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 3000))]);
  try {
    rmSync(profile, { recursive: true, force: true });
  } catch {
    // Best effort only.
  }
}

for (const result of results) {
  const problems = [];
  if (result.exceptions.length) problems.push(`uncaught: ${result.exceptions[0]}`);
  if (!result.mounted) problems.push('React did not mount (#root empty)');
  if (result.consoleErrors.length) problems.push(`console.error: ${result.consoleErrors[0]}`);
  if (result.badResponses.length) problems.push(`HTTP: ${result.badResponses[0]}`);
  console.log(
    `${(problems.length ? 'FAIL' : 'ok').padEnd(5)} ${result.url} hash=${result.hash || '-'} ` +
      `h1=${JSON.stringify(result.h1)} text=${result.text} headings=${result.headings} buttons=${result.buttons}` +
      (problems.length ? `\n      -> ${problems.join('; ')}` : '')
  );
}

const failed = results.filter(
  (r) => r.exceptions.length || !r.mounted || r.consoleErrors.length || r.badResponses.length
);
if (failure) console.error(`smoke: ${failure}`);
process.exit(failure || failed.length ? 1 : 0);

/**
 * Live socket client tests — dependency-free, using a simulated WebSocket.
 *
 * Run: node --test scripts/live.test.mjs
 *
 * The client is a module singleton, so every test imports a fresh instance with a
 * cache-busting query and installs fake `window`, `document`, storage and timers.
 * No browser, server or real network is involved.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances = [];

  constructor(url, protocols = []) {
    this.url = url;
    this.protocols = protocols;
    this.readyState = FakeWebSocket.CONNECTING;
    this.sent = [];
    FakeWebSocket.instances.push(this);
  }

  send(data) {
    this.sent.push(JSON.parse(data));
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }

  message(payload) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }

  fail(code = 1006) {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason: '' });
  }

  close(code = 1000, reason = '') {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason });
  }
}

let importCounter = 0;
const original = {
  WebSocket: globalThis.WebSocket,
  window: globalThis.window,
  document: globalThis.document,
  sessionStorage: globalThis.sessionStorage,
  setTimeout: globalThis.setTimeout,
  clearTimeout: globalThis.clearTimeout,
  setInterval: globalThis.setInterval,
  clearInterval: globalThis.clearInterval,
};

function installEnvironment({ token = '', apiKey = '' } = {}) {
  FakeWebSocket.instances = [];
  const timers = new Map();
  let timerId = 0;
  const storage = new Map();
  if (token) storage.set('mtaagrid_access_token', token);
  if (apiKey) storage.set('mtaagrid_api_key', apiKey);

  globalThis.WebSocket = FakeWebSocket;
  globalThis.window = {
    location: { protocol: 'http:', host: 'console.test' },
    addEventListener() {},
  };
  globalThis.document = { visibilityState: 'visible', addEventListener() {} };
  globalThis.sessionStorage = {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  };
  globalThis.setTimeout = (fn, delay) => {
    const id = ++timerId;
    timers.set(id, { fn, delay });
    return id;
  };
  globalThis.clearTimeout = (id) => timers.delete(id);
  globalThis.setInterval = () => ++timerId;
  globalThis.clearInterval = () => {};

  return { timers, storage };
}

function restoreEnvironment() {
  for (const [key, value] of Object.entries(original)) {
    globalThis[key] = value;
  }
}

async function loadLive(caseName) {
  importCounter += 1;
  return import(`../src/lib/live.js?case=${caseName}-${importCounter}`);
}

function firstTimer(timers) {
  const entry = [...timers.values()][0];
  assert.ok(entry, 'expected a reconnect timer');
  return entry;
}

test('reconnects after an abnormal close and resubscribes', async () => {
  const { timers } = installEnvironment();
  try {
    const live = await loadLive('reconnect');
    const received = [];
    const statuses = [];
    const offStatus = live.onOperationsStatus((next) => statuses.push(next));
    const unsubscribe = live.subscribeOperations('health', (data) => received.push(data));

    assert.equal(FakeWebSocket.instances.length, 1);
    const first = FakeWebSocket.instances[0];
    assert.deepEqual(first.protocols, ['mtaagrid']);
    assert.equal(first.url, 'ws://console.test/ws/operations');
    assert.equal(live.getOperationsStatus(), 'connecting');

    first.open();
    assert.equal(live.getOperationsStatus(), 'live');
    assert.deepEqual(first.sent.at(-1), {
      type: 'subscribe',
      topics: ['health'],
      filters: {},
    });

    first.message({ type: 'update', topic: 'health', seq: 10, data: { overall: 'HEALTHY' } });
    assert.equal(received.length, 1);

    first.fail(1006);
    assert.equal(live.getOperationsStatus(), 'offline');
    const timer = firstTimer(timers);
    assert.ok(timer.delay >= 1000 && timer.delay < 1500, `backoff was ${timer.delay}`);

    timer.fn();
    assert.equal(FakeWebSocket.instances.length, 2, 'the timer must open one new socket');
    const second = FakeWebSocket.instances[1];
    second.open();
    assert.equal(live.getOperationsStatus(), 'live');
    assert.deepEqual(second.sent.at(-1).topics, ['health'], 'must resubscribe on reconnect');

    // The server restarts its sequence at 1; the client cleared its per-topic high-water
    // mark on connect, so fresh updates are accepted and duplicates are still dropped.
    second.message({ type: 'update', topic: 'health', seq: 1, data: { overall: 'DEGRADED' } });
    assert.equal(received.length, 2);
    second.message({ type: 'update', topic: 'health', seq: 1, data: { overall: 'DEGRADED' } });
    assert.equal(received.length, 2, 'a stale/duplicate sequence must not render twice');

    assert.deepEqual(statuses, ['idle', 'connecting', 'live', 'offline', 'connecting', 'live']);
    unsubscribe();
    offStatus();
    assert.equal(live.getOperationsStatus(), 'idle');
  } finally {
    restoreEnvironment();
  }
});

test('a refused credential stops reconnecting until the credential changes', async () => {
  const { timers, storage } = installEnvironment({ token: 'token-one' });
  try {
    const live = await loadLive('auth');
    const unsubscribe = live.subscribeOperations('agents', () => {});

    assert.equal(FakeWebSocket.instances.length, 1);
    const first = FakeWebSocket.instances[0];
    assert.deepEqual(first.protocols, ['mtaagrid', 'bearer.token-one']);

    first.fail(4401);
    assert.equal(live.getOperationsStatus(), 'auth-required');
    assert.equal(timers.size, 0, 'an auth refusal must not schedule a retry');

    live.connectOperationsSocket();
    assert.equal(FakeWebSocket.instances.length, 1, 'the blocked client must stay closed');

    // A new login replaces the token; that is a new reason to try.
    storage.set('mtaagrid_access_token', 'token-two');
    live.connectOperationsSocket();
    assert.equal(FakeWebSocket.instances.length, 2);
    assert.deepEqual(FakeWebSocket.instances[1].protocols, ['mtaagrid', 'bearer.token-two']);

    unsubscribe();
  } finally {
    restoreEnvironment();
  }
});

test('a refused origin is terminal, like an auth refusal', async () => {
  const { timers } = installEnvironment({ apiKey: 'deployment-key' });
  try {
    const live = await loadLive('origin');
    const unsubscribe = live.subscribeOperations('incidents', () => {});

    const socket = FakeWebSocket.instances[0];
    assert.deepEqual(socket.protocols, ['mtaagrid', 'bearer.deployment-key']);
    socket.fail(4403);

    assert.equal(live.getOperationsStatus(), 'refused');
    assert.equal(timers.size, 0, 'a refused origin must not retry');
    unsubscribe();
  } finally {
    restoreEnvironment();
  }
});

test('a normal close with an active subscription reconnects', async () => {
  const { timers } = installEnvironment();
  try {
    const live = await loadLive('normal-close');
    const unsubscribe = live.subscribeOperations('pipeline', () => {});
    FakeWebSocket.instances[0].open();
    FakeWebSocket.instances[0].fail(1000);

    assert.equal(live.getOperationsStatus(), 'offline');
    assert.equal(timers.size, 1);
    unsubscribe();
  } finally {
    restoreEnvironment();
  }
});

/**
 * Shared live operations socket.
 *
 * One WebSocket per tab serves every page. It carries read-only snapshots for the
 * four operations read models; mutations still go through the audited REST API.
 *
 * The credential is offered as the second WebSocket subprotocol, never in the
 * query string (URLs end up in access logs). A close code of 4401/4403 means
 * "sign in or wrong origin" and is not retried; every other close reconnects with
 * exponential backoff and capped jitter. A watchdog reconnects a socket that has
 * gone silent behind a dead proxy. Polling in `useOperationsLive` keeps the page
 * useful while the socket is down.
 */
import { getAccessToken, getApiKey } from './api.js';

const TOPICS = ['agents', 'pipeline', 'health', 'incidents'];
const SILENCE_LIMIT_MS = 45000;
const PING_MS = 25000;
const WATCHDOG_MS = 15000;

const handlers = new Map();
const topicFilters = {};
const lastSeq = new Map();
const statusListeners = new Set();

let socket = null;
let reconnectTimer = null;
let watchdogTimer = null;
let pingTimer = null;
let attempt = 0;
let status = 'idle';
let lastMessageAt = 0;
let authBlocked = false;
let lastCredential = '';

function credential() {
  return getAccessToken() || getApiKey();
}

export function getOperationsStatus() {
  return status;
}

export function onOperationsStatus(listener) {
  statusListeners.add(listener);
  listener(status);
  return () => statusListeners.delete(listener);
}

function setStatus(next) {
  if (status === next) return;
  status = next;
  statusListeners.forEach((listener) => listener(next));
}

function socketUrl() {
  const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${scheme}//${window.location.host}/ws/operations`;
}

function subscribersFor(topic) {
  return handlers.get(topic)?.size || 0;
}

function activeTopics() {
  return [...handlers.keys()].filter((topic) => subscribersFor(topic) > 0);
}

function sendSubscribe() {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  const topics = activeTopics();
  if (!topics.length) return;
  const filters = {};
  topics.forEach((topic) => {
    if (topicFilters[topic]) filters[topic] = topicFilters[topic];
  });
  socket.send(JSON.stringify({ type: 'subscribe', topics, filters }));
}

function clearTimers() {
  if (reconnectTimer) clearTimeout(reconnectTimer);
  if (watchdogTimer) clearInterval(watchdogTimer);
  if (pingTimer) clearInterval(pingTimer);
  reconnectTimer = null;
  watchdogTimer = null;
  pingTimer = null;
}

function scheduleReconnect() {
  if (authBlocked || !activeTopics().length || reconnectTimer) return;
  const delay = Math.min(30000, 1000 * 2 ** attempt) + Math.random() * 500;
  attempt += 1;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connectOperationsSocket();
  }, delay);
}

function handleMessage(event) {
  lastMessageAt = Date.now();
  let message;
  try {
    message = JSON.parse(event.data);
  } catch {
    return;
  }
  if (message.type !== 'update') return;
  const { topic, seq, data } = message;
  if (!TOPICS.includes(topic)) return;
  const previous = lastSeq.get(topic) || 0;
  if (typeof seq === 'number' && seq <= previous) return;
  if (typeof seq === 'number') lastSeq.set(topic, seq);
  const listeners = handlers.get(topic);
  if (!listeners) return;
  listeners.forEach((listener) => listener(data));
}

export function connectOperationsSocket() {
  if (typeof window === 'undefined') return;
  if (!activeTopics().length) return;
  const token = credential();
  if (token !== lastCredential) {
    lastCredential = token;
    authBlocked = false;
  }
  if (authBlocked) return;
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }

  const protocols = ['mtaagrid'];
  if (token) protocols.push(`bearer.${token}`);

  setStatus('connecting');
  let current;
  try {
    current = new WebSocket(socketUrl(), protocols);
    socket = current;
  } catch {
    socket = null;
    setStatus('offline');
    scheduleReconnect();
    return;
  }

  current.onopen = () => {
    if (socket !== current) return;
    attempt = 0;
    lastMessageAt = Date.now();
    lastSeq.clear();
    setStatus('live');
    sendSubscribe();
    if (pingTimer) clearInterval(pingTimer);
    pingTimer = setInterval(() => {
      if (current.readyState === WebSocket.OPEN) {
        current.send(JSON.stringify({ type: 'ping' }));
      }
    }, PING_MS);
    if (watchdogTimer) clearInterval(watchdogTimer);
    watchdogTimer = setInterval(() => {
      if (current.readyState === WebSocket.OPEN && Date.now() - lastMessageAt > SILENCE_LIMIT_MS) {
        // A silent socket is indistinguishable from a dead one; force a retry.
        current.close();
      }
    }, WATCHDOG_MS);
  };

  current.onmessage = (event) => {
    if (socket === current) handleMessage(event);
  };

  current.onclose = (event) => {
    // An intentional close from the unsubscribe path may race a fresh socket; only
    // the socket that is still current may change global state.
    if (socket !== current) return;
    socket = null;
    clearTimers();
    if (event.code === 4401 || event.code === 4403) {
      authBlocked = true;
      setStatus(event.code === 4401 ? 'auth-required' : 'refused');
      return;
    }
    if (!activeTopics().length) {
      setStatus('idle');
      return;
    }
    setStatus('offline');
    scheduleReconnect();
  };

  current.onerror = () => {
    // The close event that follows decides whether to retry.
  };
}

export function subscribeOperations(topic, listener, { filters = null } = {}) {
  if (!handlers.has(topic)) handlers.set(topic, new Set());
  handlers.get(topic).add(listener);
  topicFilters[topic] = filters;

  if (handlers.size === 1) {
    // A fresh page is a fresh attempt, even after an earlier auth refusal.
    const current = credential();
    if (current !== lastCredential) authBlocked = false;
  }
  connectOperationsSocket();
  if (socket && socket.readyState === WebSocket.OPEN) sendSubscribe();

  return () => {
    const set = handlers.get(topic);
    if (set) set.delete(listener);
    if (set && set.size === 0) {
      handlers.delete(topic);
      delete topicFilters[topic];
    }
    if (!activeTopics().length) {
      authBlocked = false;
      clearTimers();
      const closing = socket;
      socket = null;
      if (closing) closing.close(1000, 'CLIENT_IDLE');
      setStatus('idle');
    } else if (socket && socket.readyState === WebSocket.OPEN) {
      sendSubscribe();
    }
  };
}

if (typeof window !== 'undefined') {
  window.addEventListener('online', () => {
    if (activeTopics().length) {
      authBlocked = false;
      connectOperationsSocket();
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && activeTopics().length && !socket) {
      authBlocked = false;
      connectOperationsSocket();
    }
  });
}

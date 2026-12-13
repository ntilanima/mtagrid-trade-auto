/**
 * Live Trading Room socket.
 *
 * One socket per selected account. The server sends a snapshot, then persists a
 * cursor per event. A reconnect sends the last cursor and receives the events it
 * missed; the client de-duplicates by ``event_id`` so a replay cannot double-render.
 * Close codes 4401/4403/4404 are terminal; every other close retries with
 * exponential backoff. The page keeps the last snapshot visible while offline.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { getAccessToken, getApiKey } from './api.js';

const PING_MS = 20000;
const WATCHDOG_MS = 15000;
const SILENCE_LIMIT_MS = 50000;

function socketUrl(accountId, sinceId) {
  const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const params = new URLSearchParams();
  if (accountId) params.set('account_id', accountId);
  if (sinceId) params.set('since_id', String(sinceId));
  const suffix = params.toString();
  return `${scheme}//${window.location.host}/ws/trading-room${suffix ? `?${suffix}` : ''}`;
}

function credential() {
  return getAccessToken() || getApiKey();
}

export function useTradingRoomSocket(accountId, reconnectToken = 0) {
  const [state, setState] = useState({
    status: 'idle',
    snapshot: null,
    events: [],
    cursor: 0,
    lastEventAt: null,
    error: null,
  });
  const socketRef = useRef(null);
  const cursorRef = useRef(0);
  const seenRef = useRef(new Set());

  const sendFilter = useCallback((types, symbol) => {
    const socket = socketRef.current;
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: 'filter', types: types || [], symbol: symbol || '' }));
    }
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    let disposed = false;
    let socket = null;
    let attempt = 0;
    let reconnectTimer = null;
    let pingTimer = null;
    let watchdogTimer = null;
    let lastMessageAt = Date.now();
    let authBlocked = false;
    cursorRef.current = 0;
    seenRef.current = new Set();

    const set = (patch) =>
      setState((prev) => ({ ...prev, ...(typeof patch === 'function' ? patch(prev) : patch) }));

    const mergeEvents = (incoming, { replace = false } = {}) => {
      if (!Array.isArray(incoming) || !incoming.length) return;
      const seen = seenRef.current;
      set((prev) => {
        const byId = new Map((replace ? [] : prev.events).map((event) => [event.event_id, event]));
        let maxId = replace ? 0 : prev.cursor;
        incoming.forEach((event) => {
          if (!event?.event_id) return;
          if (!replace && seen.has(event.event_id)) return;
          seen.add(event.event_id);
          byId.set(event.event_id, event);
          if (typeof event.id === 'number' && event.id > maxId) maxId = event.id;
        });
        const events = [...byId.values()]
          .sort((a, b) => (b.id || 0) - (a.id || 0))
          .slice(0, 1500);
        cursorRef.current = Math.max(cursorRef.current, maxId);
        return {
          events,
          cursor: cursorRef.current,
          lastEventAt: events[0]?.occurred_at || prev.lastEventAt,
        };
      });
    };

    const clearTimers = () => {
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (pingTimer) clearInterval(pingTimer);
      if (watchdogTimer) clearInterval(watchdogTimer);
      reconnectTimer = null;
      pingTimer = null;
      watchdogTimer = null;
    };

    const scheduleReconnect = () => {
      if (disposed || authBlocked || reconnectTimer) return;
      const delay = Math.min(30000, 1000 * 2 ** attempt) + Math.random() * 500;
      attempt += 1;
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        connect();
      }, delay);
    };

    const connect = () => {
      if (disposed) return;
      const token = credential();
      const protocols = ['mtaagrid'];
      if (token) protocols.push(`bearer.${token}`);
      set({ status: 'connecting', error: null });
      try {
        socket = new WebSocket(socketUrl(accountId, cursorRef.current), protocols);
        socketRef.current = socket;
      } catch (err) {
        set({ status: 'offline', error: err });
        scheduleReconnect();
        return;
      }

      socket.onopen = () => {
        attempt = 0;
        lastMessageAt = Date.now();
        set({ status: 'live', error: null });
        if (pingTimer) clearInterval(pingTimer);
        pingTimer = setInterval(() => {
          if (socket?.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: 'ping' }));
          }
        }, PING_MS);
        if (watchdogTimer) clearInterval(watchdogTimer);
        watchdogTimer = setInterval(() => {
          if (socket?.readyState === WebSocket.OPEN && Date.now() - lastMessageAt > SILENCE_LIMIT_MS) {
            socket.close();
          }
        }, WATCHDOG_MS);
      };

      socket.onmessage = (messageEvent) => {
        lastMessageAt = Date.now();
        let message;
        try {
          message = JSON.parse(messageEvent.data);
        } catch {
          return;
        }
        if (message.type === 'ready') {
          if (typeof message.cursor === 'number') {
            cursorRef.current = Math.max(cursorRef.current, message.cursor);
          }
          set({ status: 'live', cursor: cursorRef.current });
          return;
        }
        if (message.type === 'snapshot') {
          const snapshot = message.data || null;
          if (typeof snapshot?.cursor === 'number') {
            cursorRef.current = Math.max(cursorRef.current, snapshot.cursor);
          }
          mergeEvents(snapshot?.events || [], { replace: true });
          set({ snapshot, cursor: cursorRef.current, error: null });
          return;
        }
        if (message.type === 'missed' || message.type === 'events') {
          mergeEvents(message.events || []);
          return;
        }
        if (message.type === 'heartbeat') {
          set({ status: 'live', lastEventAt: message.last_event_at || null });
          return;
        }
        if (message.type === 'error') {
          set({ error: message });
        }
      };

      socket.onclose = (event) => {
        if (disposed) return;
        socketRef.current = null;
        clearTimers();
        if (event.code === 4401 || event.code === 4403 || event.code === 4404) {
          authBlocked = true;
          set({
            status:
              event.code === 4401
                ? 'auth-required'
                : event.code === 4404
                  ? 'not-found'
                  : 'refused',
            error: { code: event.reason || String(event.code) },
          });
          return;
        }
        set({ status: 'offline' });
        scheduleReconnect();
      };

      socket.onerror = () => {
        /* the close event decides whether to retry */
      };
    };

    connect();
    const onOnline = () => {
      if (!socket && !authBlocked) {
        attempt = 0;
        connect();
      }
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible' && !socket && !authBlocked) {
        attempt = 0;
        connect();
      }
    };
    window.addEventListener('online', onOnline);
    document.addEventListener('visibilitychange', onVisible);

    return () => {
      disposed = true;
      window.removeEventListener('online', onOnline);
      document.removeEventListener('visibilitychange', onVisible);
      clearTimers();
      const closing = socket;
      socket = null;
      socketRef.current = null;
      if (closing) closing.close(1000, 'CLIENT_CLOSE');
    };
  }, [accountId, reconnectToken]);

  return { ...state, sendFilter };
}


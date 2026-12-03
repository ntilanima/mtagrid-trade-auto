/**
 * Session activity log.
 *
 * A browser-side record of what the operator did in this tab. It is not the
 * server audit trail (that is `execution_records` / `execution_control`); it
 * exists so a support conversation can reconstruct which clicks produced which
 * API call.
 */

const entries = [];
const listeners = new Set();
let counter = 0;

export function logEvent(kind, message, detail = '') {
  counter += 1;
  const entry = {
    id: counter,
    at: new Date().toISOString(),
    kind,
    message,
    detail,
  };
  entries.unshift(entry);
  if (entries.length > 400) entries.pop();
  listeners.forEach((listener) => listener(entry));
  return entry;
}

export function getEntries() {
  return [...entries];
}

export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

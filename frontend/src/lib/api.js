/**
 * API client for the operator console.
 *
 * Rules this module enforces:
 *  - every request is same-origin and goes through one wrapper, so the API key
 *    and the correlation id are applied consistently;
 *  - a `401` is surfaced as `AuthRequiredError` so the shell can ask for a key
 *    instead of showing a broken page;
 *  - nothing here fabricates market or account data. When the backend cannot
 *    answer, the caller receives an error and the UI says so.
 */

const API_KEY_STORAGE = 'mtaagrid_api_key';

export class AuthRequiredError extends Error {
  constructor(message) {
    super(message || 'A valid API key is required for this deployment.');
    this.name = 'AuthRequiredError';
  }
}

export class ApiError extends Error {
  constructor(message, status, code, errors = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    /** Field-level validation rows: [{field, message}]. */
    this.errors = errors;
  }
}

export function getApiKey() {
  try {
    return sessionStorage.getItem(API_KEY_STORAGE) || '';
  } catch {
    return '';
  }
}

export function setApiKey(value) {
  try {
    if (value) sessionStorage.setItem(API_KEY_STORAGE, value.trim());
    else sessionStorage.removeItem(API_KEY_STORAGE);
  } catch {
    /* storage can be blocked; the key then only lives for this request cycle */
  }
}

export function clearApiKey() {
  setApiKey('');
}

function detailMessage(body) {
  const detail = body?.detail;
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object') return detail.message || detail.code;
  return body?.message || '';
}

async function request(path, options = {}) {
  const headers = { Accept: 'application/json', ...(options.headers || {}) };
  const key = getApiKey();
  if (key) headers['X-API-Key'] = key;
  if (options.body) headers['Content-Type'] = 'application/json';

  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch (error) {
    throw new ApiError(
      `Cannot reach the server (${error.message}). Is uvicorn running?`,
      0,
      'NETWORK'
    );
  }

  const text = await response.text();
  let body = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = { detail: text };
  }

  if (response.status === 401) {
    throw new AuthRequiredError(detailMessage(body));
  }
  if (!response.ok) {
    const detail = body?.detail;
    throw new ApiError(
      detailMessage(body) || `${response.status} ${response.statusText}`,
      response.status,
      detail?.code || body?.code,
      Array.isArray(detail?.errors) ? detail.errors : null
    );
  }
  return body;
}

export const api = {
  get: (path) => request(path),
  post: (path, body) =>
    request(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) }),
  put: (path, body) =>
    request(path, { method: 'PUT', body: body === undefined ? undefined : JSON.stringify(body) }),
  patch: (path, body) =>
    request(path, { method: 'PATCH', body: body === undefined ? undefined : JSON.stringify(body) }),
  del: (path) => request(path, { method: 'DELETE' }),
};

/* --- typed-ish endpoint helpers ------------------------------------------ */

export const endpoints = {
  meta: () => api.get('/api/meta'),
  status: () => api.get('/api/status'),
  health: () => api.get('/health'),
  ready: () => api.get('/ready'),
  metrics: () => api.get('/metrics'),
  // --- strategy registry ------------------------------------------------
  //: The registry is the source of truth: keys, parameters, bounds and versions
  //: come from here, so no page has to describe a strategy from memory.
  strategies: () => api.get('/api/strategies'),

  // --- live quotes (read-only feed) -------------------------------------
  quotes: () => api.get('/api/quotes'),
  startQuotes: (symbols) => api.post('/api/quotes/start', { symbols }),
  stopQuotes: () => api.post('/api/quotes/stop'),

  candles: (symbol, timeframe, limit = 300) =>
    api.get(`/api/candles?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=${limit}`),
  indicators: (symbol, timeframe, limit = 300, accountId = null) =>
    api.get(
      //: ``account_id`` reads bars through that account's own broker session instead
      //: of the shared stored series. Omitted, nothing changes.
      `/api/analysis/indicators?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=${limit}` +
        (accountId ? `&account_id=${encodeURIComponent(accountId)}` : '')
    ),
  scan: (symbols, timeframe, limit = 400, accountId = null) =>
    api.post('/api/analysis/scan', {
      symbols,
      timeframe,
      limit,
      ...(accountId ? { account_id: accountId } : {}),
    }),
  explain: (symbol, timeframe, limit = 400) =>
    api.post('/api/ai/explain', { symbol, timeframe, limit }),
  signals: (limit = 100) => api.get(`/api/signals?limit=${limit}`),
  paperAccount: () => api.get('/api/paper/account'),
  paperPositions: () => api.get('/api/paper/positions'),
  paperTrades: (limit = 100) => api.get(`/api/paper/trades?limit=${limit}`),
  paperPerformance: () => api.get('/api/paper/performance'),
  paperTick: (symbol, timeframe) => api.post('/api/paper/tick', { symbol, timeframe, limit: 400 }),
  paperReset: () => api.post('/api/paper/reset'),
  autotrader: () => api.get('/api/autotrader'),
  autotraderConnect: () => api.post('/api/autotrader/connect'),
  autotraderCycle: (payload) => api.post('/api/autotrader/cycle', payload || {}),
  autotraderTicket: (payload) => api.post('/api/autotrader/ticket', payload),
  autotraderClose: (payload) => api.post('/api/autotrader/close', payload),
  autotraderDisconnect: () => api.post('/api/autotrader/disconnect'),
  autotraderHalt: (reason) => api.post('/api/autotrader/halt', { reason }),
  autotraderRelease: (confirmation) => api.post('/api/autotrader/release', { confirmation }),
  autotraderProtect: (broker) => api.post('/api/autotrader/protect', broker ? { broker } : {}),
  autotraderReconcile: (broker) => api.post('/api/autotrader/reconcile', broker ? { broker } : {}),
  brokerHealth: () => api.get('/api/autotrader/brokers/health'),
  autotraderPerformance: () => api.get('/api/autotrader/performance'),
  executions: (params) => {
    const query = new URLSearchParams();
    if (params?.broker) query.set('broker', params.broker);
    if (params?.status) query.set('status', params.status);
    if (params?.limit) query.set('limit', String(params.limit));
    const suffix = query.toString();
    return api.get(`/api/autotrader/executions${suffix ? `?${suffix}` : ''}`);
  },
  backtests: () => api.get('/api/backtests'),
  backtest: (id) => api.get(`/api/backtests/${id}`),
  runBacktest: (payload) => api.post('/api/backtests', payload),
  performanceReport: () => api.get('/api/reports/performance'),
  marketDataHealth: () => api.get('/api/market-data/health'),
  marketDataQuality: (symbol, timeframe, limit = 500) =>
    api.get(
      `/api/market-data/quality?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=${limit}`
    ),
  syncMarketData: (symbol, timeframe, limit = 300) =>
    api.post('/api/market-data/sync', { symbol, timeframe, limit }),
  ctrader: () => api.get('/api/ctrader'),
  ctraderAccount: () => api.get('/api/ctrader/account'),
  ctraderSync: () => api.post('/api/ctrader/account/sync'),
  ctraderVerify: (symbol, timeframe, limit = 5) =>
    api.post('/api/ctrader/verify', { symbol, timeframe, limit }),
  ctraderReadiness: () => api.get('/api/ctrader/readiness'),

  // --- runtime settings -------------------------------------------------
  settings: () => api.get('/api/settings'),
  settingsEffective: () => api.get('/api/settings/effective'),
  updateSettings: (section, values) => api.put(`/api/settings/${section}`, values),
  resetSettings: (section) => api.post(`/api/settings/${section}/reset`),
  settingsAudit: (limit = 100) => api.get(`/api/settings/audit?limit=${limit}`),
  testNotification: () => api.post('/api/settings/notifications/test'),
  testBroker: (broker) => api.post(`/api/settings/brokers/${broker}/test`),

  // --- account registry --------------------------------------------------
  accounts: () => api.get('/api/accounts'),
  accountOptions: () => api.get('/api/accounts/options'),
  account: (id) => api.get(`/api/accounts/${id}`),
  createAccount: (payload) => api.post('/api/accounts', payload),
  updateAccount: (id, payload) => api.patch(`/api/accounts/${id}`, payload),
  retireAccount: (id, confirm) =>
    api.del(`/api/accounts/${id}?confirm=${encodeURIComponent(confirm)}`),
  writeCredentials: (id, credentials, acknowledgeLive = false) =>
    api.put(`/api/accounts/${id}/credentials`, {
      credentials,
      acknowledge_live: Boolean(acknowledgeLive),
    }),
  deleteCredentials: (id) => api.del(`/api/accounts/${id}/credentials`),
  verifyAccount: (id) => api.post(`/api/accounts/${id}/verification`),
  requestLiveAuthorisation: (id, acknowledgement) =>
    api.post(`/api/accounts/${id}/authorisation`, { acknowledgement }),
  revokeLiveAuthorisation: (id) => api.del(`/api/accounts/${id}/authorisation`),
  registerEngine: (id) => api.post(`/api/accounts/${id}/engine`, {}),
  accountEngine: (id) => api.get(`/api/accounts/${id}/engine`),
  engines: () => api.get('/api/accounts/engines'),

  // --- engine supervision (M4) -------------------------------------------
  engineStatus: () => api.get('/api/engines'),
  engine: (engineId) => api.get(`/api/engines/${engineId}`),
  startEngine: (engineId) => api.post(`/api/engines/${engineId}/start`, {}),
  pauseEngine: (engineId) => api.post(`/api/engines/${engineId}/pause`, {}),
  resumeEngine: (engineId) => api.post(`/api/engines/${engineId}/resume`, {}),
  stopEngine: (engineId, reason) =>
    api.post(`/api/engines/${engineId}/stop`, { reason: reason || 'operator' }),
  restartEngine: (engineId) => api.post(`/api/engines/${engineId}/restart`, {}),
  reconcileEngine: (engineId) => api.post(`/api/engines/${engineId}/reconcile`, {}),
  emergencyStopEngines: (reason) =>
    api.post('/api/engines/emergency-stop', { reason: reason || 'operator emergency stop' }),

  // --- account risk and exposure (M5) ------------------------------------
  // --- MT5 connector (demo only) ------------------------------------------
  // Reads and session control only: there is no MT5 order route, by design.
  mt5Status: () => api.get('/api/mt5/status'),
  mt5Accounts: () => api.get('/api/mt5/accounts'),
  mt5OpenSession: (accountId, symbols) =>
    api.post('/api/mt5/sessions', { account_id: accountId, symbols: symbols || null }),
  mt5CloseSession: (accountId) => api.del(`/api/mt5/sessions/${accountId}`),
  mt5AccountSnapshot: (accountId) => api.get(`/api/mt5/accounts/${accountId}/account`),
  mt5Symbols: (accountId) => api.get(`/api/mt5/accounts/${accountId}/symbols`),
  mt5MarketData: (accountId, symbol, timeframe = 'H1', count = 200) =>
    api.get(
      `/api/mt5/accounts/${accountId}/market-data/${encodeURIComponent(symbol)}?timeframe=${timeframe}&count=${count}`
    ),
  mt5Positions: (accountId) => api.get(`/api/mt5/accounts/${accountId}/positions`),
  mt5Pending: (accountId) => api.get(`/api/mt5/accounts/${accountId}/pending`),
  mt5History: (accountId, days = 7) =>
    api.get(`/api/mt5/accounts/${accountId}/history?days=${days}`),
  mt5Health: (accountId) => api.get(`/api/mt5/accounts/${accountId}/health`),

  // --- command centre (M6) ------------------------------------------------
  commandCentre: (activityLimit = 25) =>
    api.get(`/api/command-centre?activity_limit=${activityLimit}`),
  commandCentreActivity: (params = {}) => {
    const query = new URLSearchParams();
    if (params.limit) query.set('limit', params.limit);
    if (params.accountId) query.set('account_id', params.accountId);
    const suffix = query.toString();
    return api.get(`/api/command-centre/activity${suffix ? `?${suffix}` : ''}`);
  },
  performance: (params = {}) => {
    const query = new URLSearchParams();
    if (params.accountId) query.set('account_id', params.accountId);
    if (params.days) query.set('days', params.days);
    const suffix = query.toString();
    return api.get(`/api/analytics/performance${suffix ? `?${suffix}` : ''}`);
  },
  notificationStatus: () => api.get('/api/notifications/status'),
  notificationEvents: (params = {}) => {
    const query = Object.entries(params)
      .filter(([, value]) => value !== '' && value !== null && value !== undefined)
      .map(([key, value]) => `${key}=${encodeURIComponent(value)}`)
      .join('&');
    return api.get(`/api/notifications/events${query ? `?${query}` : ''}`);
  },
  notificationPreview: (event, message, fields) =>
    api.post('/api/notifications/preview', { event, message, fields: fields || {} }),

  riskState: (id) => api.get(`/api/accounts/${id}/risk-state`),
  exposure: (id) => api.get(`/api/accounts/${id}/exposure`),
  riskHalt: (id, reason) =>
    api.post(`/api/accounts/${id}/risk-halt`, { reason: reason || 'operator risk halt' }),
  riskRelease: (id, confirmation) =>
    api.post(`/api/accounts/${id}/risk-release`, { confirmation }),
  connections: () => api.get('/api/broker-connections'),
  createConnection: (payload) => api.post('/api/broker-connections', payload),

  // --- per-account broker session (read-only) ----------------------------
  accountSnapshot: (id) => api.get(`/api/accounts/${id}/snapshot`),
  accountDiscovery: (id) => api.get(`/api/accounts/${id}/discovery`),
  accountSymbols: (id, symbols) =>
    api.get(
      `/api/accounts/${id}/symbols${
        symbols && symbols.length ? `?symbols=${encodeURIComponent(symbols.join(','))}` : ''
      }`
    ),
  accountCandles: (id, symbol, timeframe = 'H1', count = 200) =>
    api.get(
      `/api/accounts/${id}/candles?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&count=${count}`
    ),
  accountPositions: (id) => api.get(`/api/accounts/${id}/positions`),
  accountDeals: (id, days = 7) => api.get(`/api/accounts/${id}/deals?days=${days}`),
  accountReconciliation: (id) => api.get(`/api/accounts/${id}/reconciliation`),
  accountSession: (id) => api.get(`/api/accounts/${id}/session`),
  accountReadiness: (id) => api.get(`/api/accounts/${id}/readiness`),

  // --- cTrader OAuth ----------------------------------------------------
  oauthStatus: () => api.get('/api/ctrader/oauth/status'),
  oauthAuthorisation: (accountId, scope = 'trading') =>
    api.get(`/api/ctrader/oauth/authorisation?account_id=${accountId}&scope=${scope}`),
  oauthExchange: (accountId, code, verify = true) =>
    api.post('/api/ctrader/oauth/token', { account_id: accountId, code, verify }),
  oauthRefresh: (accountId) =>
    api.post('/api/ctrader/oauth/refresh', { account_id: accountId }),

  // --- scoped configuration ---------------------------------------------
  configSections: () => api.get('/api/config/sections'),
  accountEffectiveConfig: (id) => api.get(`/api/config/accounts/${id}/effective`),
  configResolve: (scopeType, scopeId, section) =>
    api.get(`/api/config/${scopeType}/${encodeURIComponent(scopeId)}/${section}`),
  configPreview: (scopeType, scopeId, section, patch) =>
    api.post(`/api/config/${scopeType}/${encodeURIComponent(scopeId)}/${section}/preview`, patch),
  configWrite: (scopeType, scopeId, section, patch) =>
    api.put(`/api/config/${scopeType}/${encodeURIComponent(scopeId)}/${section}`, patch),
  configReset: (scopeType, scopeId, section) =>
    api.post(`/api/config/${scopeType}/${encodeURIComponent(scopeId)}/${section}/reset`),
  configRevisions: (scopeType, scopeId, section, limit = 50) =>
    api.get(
      `/api/config/${scopeType}/${encodeURIComponent(scopeId)}/${section}/revisions?limit=${limit}`
    ),
  configRollback: (scopeType, scopeId, section, revisionId) =>
    api.post(
      `/api/config/${scopeType}/${encodeURIComponent(scopeId)}/${section}/rollback/${revisionId}`
    ),
};

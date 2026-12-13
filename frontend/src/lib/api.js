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
const ACCESS_TOKEN_STORAGE = 'mtaagrid_access_token';
const REFRESH_TOKEN_STORAGE = 'mtaagrid_refresh_token';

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

function readStored(key) {
  try {
    return sessionStorage.getItem(key) || '';
  } catch {
    return '';
  }
}

function writeStored(key, value) {
  try {
    if (value) sessionStorage.setItem(key, value);
    else sessionStorage.removeItem(key);
  } catch {
    /* storage can be blocked; the value then only lives for this request cycle */
  }
}

/* --- user sessions (M1a) -------------------------------------------------- */

export function getAccessToken() {
  return readStored(ACCESS_TOKEN_STORAGE);
}

export function getRefreshToken() {
  return readStored(REFRESH_TOKEN_STORAGE);
}

/** True when this tab holds a user session. An API-key tab has no tokens. */
export function hasUserToken() {
  return Boolean(getAccessToken());
}

/**
 * Store the pair a login or refresh returned.
 *
 * Only the two tokens and the identity are kept: the role is re-read from the
 * server on every call, so a demoted user loses their reach immediately rather
 * than at token expiry (``AUTH.md`` §2).
 */
export function setTokens(payload) {
  if (!payload) return;
  writeStored(ACCESS_TOKEN_STORAGE, payload.access_token || '');
  writeStored(REFRESH_TOKEN_STORAGE, payload.refresh_token || '');
  if (payload.user) {
    const { id, email, role, display_name: displayName } = payload.user;
    writeStored(
      'mtaagrid_user',
      JSON.stringify({ id, email, role, displayName: displayName || '' })
    );
  }
}

export function getStoredUser() {
  try {
    const raw = sessionStorage.getItem('mtaagrid_user');
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function clearTokens() {
  writeStored(ACCESS_TOKEN_STORAGE, '');
  writeStored(REFRESH_TOKEN_STORAGE, '');
  writeStored('mtaagrid_user', '');
}

/**
 * Exchange the refresh token for a new pair, once.
 *
 * Uses a bare ``fetch`` rather than :func:`request` so a refresh can never
 * recurse into itself, and returns ``null`` on any failure: a caller that
 * cannot refresh must be told to sign in, not left guessing.
 */
async function refreshAccessToken() {
  const refreshToken = getRefreshToken();
  if (!refreshToken) return null;
  try {
    const response = await fetch('/api/auth/refresh', {
      method: 'POST',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    if (!response.ok) {
      clearTokens();
      return null;
    }
    const payload = await response.json();
    setTokens(payload);
    return payload;
  } catch {
    return null;
  }
}

async function request(path, options = {}, { retryAuth = true } = {}) {
  const headers = { Accept: 'application/json', ...(options.headers || {}) };
  const key = getApiKey();
  if (key) headers['X-API-Key'] = key;
  //: A user token is a narrower credential than the deployment key: identity
  //: and a role, re-checked server-side on every request.
  const token = getAccessToken();
  if (token) headers.Authorization = `Bearer ${token}`;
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

  //: One quiet refresh-and-retry on an expired access token. The refresh route
  //: itself is never retried, and never recurses.
  const isAuthPath = path.startsWith('/api/auth/');
  if (response.status === 401 && !isAuthPath && retryAuth && getRefreshToken()) {
    const refreshed = await refreshAccessToken();
    if (refreshed) return request(path, options, { retryAuth: false });
  }

  const text = await response.text();
  let body = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = { detail: text };
  }

  if (response.status === 401) {
    //: An auth route's own 401 is the answer (a wrong password is
    //: ``CREDENTIALS_INVALID``); only a *protected* route's 401 means "sign in".
    if (isAuthPath) {
      throw new ApiError(
        detailMessage(body) || 'Authentication failed',
        401,
        body?.detail?.code || body?.code,
        Array.isArray(body?.detail?.errors) ? body.detail.errors : null
      );
    }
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
  // --- intelligence & operations (read models; no trading authority) ---
  operationsIntelligence: () => api.get('/api/operations/intelligence'),
  operationsPipeline: (params = {}) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== null && value !== undefined && value !== '') query.set(key, String(value));
    }
    const suffix = query.toString();
    return api.get(`/api/operations/pipeline${suffix ? `?${suffix}` : ''}`);
  },
  operationsHealth: () => api.get('/api/operations/health'),
  operationsIncidents: (limit = 50) => api.get(`/api/operations/incidents?limit=${limit}`),
  operationsIncident: (incidentId, { page = 1, limit = 50, action = '', actor = '' } = {}) => {
    const params = new URLSearchParams({ page: String(page), limit: String(limit) });
    if (action) params.set('action', action);
    if (actor) params.set('actor', actor);
    return api.get(`/api/operations/incidents/${encodeURIComponent(incidentId)}?${params}`);
  },
  acknowledgeIncident: (incidentId, payload) =>
    api.post(`/api/operations/incidents/${encodeURIComponent(incidentId)}/acknowledge`, payload),
  requestRecovery: (payload) => api.post('/api/operations/recovery-requests', payload),
  ready: () => api.get('/ready'),
  metrics: () => api.get('/metrics'),
  // --- strategy registry ------------------------------------------------
  //: The registry is the source of truth: keys, parameters, bounds and versions
  //: come from here, so no page has to describe a strategy from memory.
  strategies: () => api.get('/api/strategies'),

  // --- Live Trading Room -------------------------------------------------
  //: Read-only monitoring. The WebSocket is the primary stream; these HTTP
  //: routes render the first frame and give an operator a polling fallback.
  tradingRoomAccounts: () => api.get('/api/trading-room/accounts'),
  tradingRoomEventTypes: () => api.get('/api/trading-room/event-types'),
  tradingRoomSnapshot: (id) => api.get(`/api/trading-room/accounts/${id}/snapshot`),
  tradingRoomEvents: (id, { sinceId = 0, types = '', symbol = '', limit = 200, ascending = true } = {}) => {
    const params = new URLSearchParams({
      since_id: String(sinceId),
      limit: String(limit),
      ascending: ascending ? 'true' : 'false',
    });
    if (types) params.set('types', types);
    if (symbol) params.set('symbol', symbol);
    return api.get(`/api/trading-room/accounts/${id}/events?${params.toString()}`);
  },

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
  paperSandboxTransactions: (limit = 100) => api.get(`/api/paper/account/transactions?limit=${limit}`),
  // --- a registered paper account's own virtual wallet ---------------------
  //: These are simulated credits/debits. The API path says credit/debit because
  //: the safety middleware refuses anything that reads like real funding; the
  //: payload still calls the movement DEPOSIT or WITHDRAWAL.
  paperAccounts: () => api.get('/api/paper/accounts'),
  paperPaperAccount: (id) => api.get(`/api/paper/accounts/${id}`),
  paperAccountPositions: (id) => api.get(`/api/paper/accounts/${id}/positions`),
  paperAccountOrders: (id, openOnly = false) =>
    api.get(`/api/paper/accounts/${id}/order-book?open_only=${openOnly ? 'true' : 'false'}`),
  paperAccountTrades: (id, limit = 100) => api.get(`/api/paper/accounts/${id}/trades?limit=${limit}`),
  paperAccountPerformance: (id) => api.get(`/api/paper/accounts/${id}/performance`),
  paperAccountTransactions: (id, limit = 100) =>
    api.get(`/api/paper/accounts/${id}/transactions?limit=${limit}`),
  paperAccountReconciliation: (id) => api.get(`/api/paper/accounts/${id}/reconciliation`),
  paperWalletCredit: (id, payload) => api.post(`/api/paper/accounts/${id}/wallet/credit`, payload),
  paperWalletDebit: (id, payload) => api.post(`/api/paper/accounts/${id}/wallet/debit`, payload),
  autotrader: () => api.get('/api/autotrader'),
  autotraderConnect: (payload) => api.post('/api/autotrader/connect', payload || {}),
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
  // --- deployment-wide MT5 transport (admin only; restart required) ------
  mt5Transport: () => api.get('/api/deployment/mt5-transport'),
  setMt5Transport: (payload) => api.post('/api/deployment/mt5-transport', payload),
  //: Admin-only. Read answers presence + fingerprint; write never echoes a value.
  deploymentSecrets: () => api.get('/api/deployment/secrets'),
  setDeploymentSecret: (payload) => api.post('/api/deployment/secrets', payload),
  testNotification: () => api.post('/api/settings/notifications/test'),
  testBroker: (broker) => api.post(`/api/settings/brokers/${broker}/test`),

  // --- Telegram channel (token is write-only, encrypted at rest) ---------
  telegramSettings: () => api.get('/api/telegram'),
  telegramSave: (payload) => api.put('/api/telegram', payload),
  telegramReset: () => api.del('/api/telegram'),
  telegramTest: () => api.post('/api/telegram/test'),
  //: Chats that have messaged the bot — read-only, used to fill the chat id.
  telegramChats: () => api.get('/api/telegram/chats'),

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
  engineUniverse: (engineId) => api.get(`/api/engines/${engineId}/universe`),
  startEngine: (engineId) => api.post(`/api/engines/${engineId}/start`, {}),
  pauseEngine: (engineId) => api.post(`/api/engines/${engineId}/pause`, {}),
  resumeEngine: (engineId) => api.post(`/api/engines/${engineId}/resume`, {}),
  stopEngine: (engineId, reason) =>
    api.post(`/api/engines/${engineId}/stop`, { reason: reason || 'operator' }),
  restartEngine: (engineId) => api.post(`/api/engines/${engineId}/restart`, {}),
  reconcileEngine: (engineId) => api.post(`/api/engines/${engineId}/reconcile`, {}),
  //: One action over many engines. The server attempts each engine on its own
  //: and reports a refusal per engine, so "start all" never hides a failure.
  enginesBulk: (action, accountIds = null, reason = null) =>
    api.post('/api/engines/bulk', {
      action,
      ...(accountIds && accountIds.length ? { account_ids: accountIds } : {}),
      ...(reason ? { reason } : {}),
    }),
  emergencyStopEngines: (reason) =>
    api.post('/api/engines/emergency-stop', { reason: reason || 'operator emergency stop' }),

  // --- autonomous trading service -----------------------------------------
  //: The persistent service that keeps enabled accounts trading. `enable` sets
  //: desired_state=RUNNING and starts the worker; it persists across restarts.
  autonomousStatus: () => api.get('/api/autonomous'),
  autonomousReconcile: () => api.post('/api/autonomous/reconcile', {}),
  autonomousEnable: (accountId) =>
    api.post(`/api/autonomous/accounts/${accountId}/enable`, {}),
  autonomousDisable: (accountId) =>
    api.post(`/api/autonomous/accounts/${accountId}/disable`, {}),

  // --- account risk and exposure (M5) ------------------------------------
  // --- MT5 connector ------------------------------------------------------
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
  //: ``acknowledgeLive`` is the risk acknowledgement the server requires to
  //: store credentials for a live account (``LIVE_ACKNOWLEDGEMENT_REQUIRED``).
  //: Omitting it made the live onboarding path fail on a fresh account, because
  //: the exchange writes the first credential blob and is therefore the call
  //: that must carry the acknowledgement.
  oauthExchange: (accountId, code, verify = true, acknowledgeLive = false) =>
    api.post('/api/ctrader/oauth/token', {
      account_id: accountId,
      code,
      verify,
      acknowledge_live: Boolean(acknowledgeLive),
    }),
  oauthRefresh: (accountId) =>
    api.post('/api/ctrader/oauth/refresh', { account_id: accountId }),

  // --- user sessions (M1a) ------------------------------------------------
  //: These are the second credential. The API key stays available for a host
  //: console or a script; a person uses a token so audit rows can name them.
  authLogin: (payload) => api.post('/api/auth/login', payload),
  //: The second step when Telegram login is required: the code, exchanged for tokens.
  authLoginVerify: (payload) => api.post('/api/auth/login/verify', payload),
  //: Link a Telegram chat from the console. The server returns a t.me deep link
  //: carrying a single-use token; the status call detects the /start.
  authLinkStart: (payload) => api.post('/api/auth/telegram/link/start', payload),
  authLinkStatus: (token) =>
    api.get(`/api/auth/telegram/link/status?token=${encodeURIComponent(token)}`),
  //: Account recovery is delivered through the linked Telegram chat.
  authPasswordForgot: (payload) => api.post('/api/auth/password/forgot', payload),
  authPasswordReset: (payload) => api.post('/api/auth/password/reset', payload),
  authEmailRecover: (payload) => api.post('/api/auth/email/recover', payload),
  //: Public: the console must know whether a login exists before it holds a
  //: credential, so it is told rather than left to infer it from a 401.
  authPosture: () => api.get('/api/auth/status'),
  authRefresh: (refreshToken) => api.post('/api/auth/refresh', { refresh_token: refreshToken }),
  authLogout: (refreshToken) => api.post('/api/auth/logout', { refresh_token: refreshToken }),
  authMe: () => api.get('/api/auth/me'),
  authDevices: () => api.get('/api/auth/devices'),
  authRevokeDevice: (deviceId) => api.del(`/api/auth/devices/${deviceId}`),
  authUsers: () => api.get('/api/auth/users'),
  authCreateUser: (payload) => api.post('/api/auth/users', payload),
  //: Self-registration (off unless the deployment enables it). A new account is
  //: the least role by default and may need a Telegram code before it can sign in.
  authRegister: (payload) => api.post('/api/auth/register', payload),
  authVerifyTelegram: (payload) => api.post('/api/auth/verify-telegram', payload),
  authResendVerification: (payload) =>
    api.post('/api/auth/verification/resend', payload),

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

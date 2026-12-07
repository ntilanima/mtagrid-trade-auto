/**
 * Broker connections — three questions, three sections.
 *
 * The page used to answer all three at once, in one column, and the result was
 * unreadable: an adapter card, a "STANDBY" card and a session panel could each
 * describe the same broker, and a cTrader account appeared beside the account
 * registry even when the registry was empty. That last one was the worst
 * confusion, because it looked like a deleted account had come back. It had not:
 * that account comes from `CTRADER_*` in the server environment, not from the
 * registry.
 *
 * So the page is ordered by *whose* thing it is:
 *
 *   1. Registered accounts     — rows the operator created; deleting one removes
 *                                it here, and its engine with it;
 *   2. Routing and permission  — what the engine would do with an order;
 *   3. Execution adapters      — the transport each broker reports;
 *   4. Deployment transports   — the connections `.env` owns, collapsed because
 *                                they are not accounts and are rarely what an
 *                                operator came here to change.
 *
 * Read-only by design: there is no credential form (secrets belong in the server
 * environment) and no order route (an account's engine owns that).
 */
import { useState } from 'react';
import { AlertTriangle, CheckCircle2, Info, Lock, Plus, RefreshCw } from 'lucide-react';
import { Badge, Button, Card, ErrorNote, Loading, SectionHeader } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import {
  brokerStateLabel,
  brokerStateTone,
  describeBrokerPermission,
  routingLabel,
} from '../lib/brokers.js';
import { money, timestamp } from '../lib/format.js';
import BrokerTransports from '../components/BrokerTransports.jsx';

function Field({ label, children, mono = true }) {
  return (
    <div>
      <div className="text-[10px] uppercase tracking-wider text-muted">{label}</div>
      <div className={`mt-0.5 text-zinc-300 ${mono ? 'font-mono' : ''}`}>{children}</div>
    </div>
  );
}

function HealthRow({ label, value }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <dt className="text-muted">{label}</dt>
      <dd className="text-zinc-300">{value}</dd>
    </div>
  );
}

/** One adapter's own account of itself — state and capability, no money. */
export function AdapterCard({ name, health, error, note }) {
  const state = health?.state || (error ? 'unavailable' : 'unknown');
  const simulated = Boolean(health?.simulated);
  return (
    <Card className="p-3.5 space-y-2">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">{name}</h3>
          <p className="text-[11px] text-muted">
            {simulated
              ? 'simulated terminal — no broker is contacted'
              : 'reported by the adapter and the terminal/bridge'}
          </p>
        </div>
        <Badge variant={brokerStateTone(state)}>{brokerStateLabel(state)}</Badge>
      </div>
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-[11px] font-mono">
        <HealthRow label="Connected" value={health?.connected ? 'yes' : 'no'} />
        <HealthRow label="Healthy" value={health?.healthy ? 'yes' : 'no'} />
        <HealthRow
          label="Demo verified"
          value={
            // Absent is not "no": the cTrader adapter reports no such field, and a
            // simulator's verification is not a broker's verification.
            health?.account_verified === undefined || health?.account_verified === null
              ? 'not reported'
              : simulated
                ? 'n/a (simulator)'
                : health.account_verified
                  ? 'yes'
                  : 'no'
          }
        />
        <HealthRow
          label="Bridge"
          value={
            health?.bridge_configured
              ? health?.bridge_reachable === false
                ? 'unreachable'
                : 'configured'
              : 'not configured'
          }
        />
      </dl>
      {health?.detail ? <p className="text-[11px] text-zinc-400">{health.detail}</p> : null}
      {note ? <p className="text-[11px] text-amber-200/90">{note}</p> : null}
      {error ? (
        <p className="text-[11px] text-rose-300">
          Health unavailable: {error.message || 'request failed'}
        </p>
      ) : null}
    </Card>
  );
}


/**
 * One registered account and its engine.
 *
 * The registry row and the engine are two different facts — "its credentials
 * were accepted" and "a process is trading it" — so they are shown as two rows
 * rather than merged into one status chip, which is what made a verified row
 * look like a live session.
 */
function AccountCard({
  row,
  engine,
  link,
  mt5Permitted,
  busy,
  onOpenSession,
  onCloseSession,
  navigate,
}) {
  const mode = String(row.execution_mode || '').toLowerCase();
  const isPaper = mode === 'paper';
  //: A paper account has no broker session to open: its fills come from the
  //: ledger adapter, so the Open/Close session buttons would be a dead end.
  const hasSession = String(row.broker || '').toLowerCase() === 'mt5' && !isPaper;
  const engineState = engine?.state || 'NO ENGINE';
  const engineTone = ['RUNNING', 'LIVE'].includes(engineState)
    ? 'success'
    : ['ERROR', 'BLOCKED'].includes(engineState)
      ? 'danger'
      : 'neutral';
  const lastSeen =
    engine?.last_execution_at ||
    engine?.last_market_data_at ||
    engine?.heartbeat_at ||
    row.last_snapshot_at ||
    row.last_verified_at;
  const currency = row.currency || 'USD';

  return (
    <Card className="p-3.5 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold">{row.name}</h3>
            <span className="text-[11px] font-mono text-muted">{row.account || '—'}</span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 mt-1">
            <Badge variant="neutral">{String(row.broker).toUpperCase()}</Badge>
            <Badge variant={row.environment === 'demo' ? 'success' : 'warning'}>
              {String(row.environment).toUpperCase()}
            </Badge>
            <Badge variant={row.execution_mode === 'disabled' ? 'neutral' : 'purple'}>
              MODE {String(row.execution_mode).toUpperCase()}
            </Badge>
            {row.live_trading_authorised ? <Badge variant="warning">LIVE AUTHORISED</Badge> : null}
          </div>
        </div>
        <Badge variant={engineTone}>ENGINE {engineState}</Badge>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2 text-[11px]">
        <Field label="Strategy">
          {row.strategy_key}
          <div className="text-muted">{(row.symbols || []).join(', ') || 'no symbols'}</div>
        </Field>
        <Field label="Registration">
          <Badge variant={row.status === 'verified' ? 'success' : 'warning'}>{row.status}</Badge>
          {row.is_enabled ? null : <div className="text-muted mt-0.5">disabled</div>}
        </Field>
        <Field label="Credentials">
          {isPaper
            ? 'not required (ledger)'
            : row.credentials?.present
              ? 'stored'
              : 'missing'}
        </Field>
        <Field label="Balance">
          {row.last_balance === null || row.last_balance === undefined
            ? 'not published'
            : money(row.last_balance, currency)}
        </Field>
        <Field label="Equity">
          {row.last_equity === null || row.last_equity === undefined
            ? 'not published'
            : money(row.last_equity, currency)}
        </Field>
        <Field label="Last activity">{lastSeen ? timestamp(lastSeen) : 'never'}</Field>
      </div>

      {hasSession ? (
        <div className="text-[11px] font-mono text-zinc-400">
          session: {link?.state || 'DISCONNECTED'}
          {link?.server ? ` · ${link.server}` : ''}
          {link?.login ? ` · login ${link.login}` : ''}
          {link?.verified ? ' · verified' : ''}
        </div>
      ) : null}

      {engine?.error_state ? (
        <div className="p-2.5 rounded border border-rose-500/30 bg-rose-500/10 text-[11px] text-rose-200 font-mono">
          {engine.error_state}
        </div>
      ) : null}

      <div className="flex flex-wrap gap-1.5">
        <Button variant="secondary" onClick={() => navigate?.('engines', { accountId: row.id })}>
          Open in Engines
        </Button>
        <Button
          variant="ghost"
          onClick={() => navigate?.('settings', { tab: 'account-registry', accountId: row.id })}
        >
          Credentials &amp; mode
        </Button>
        {hasSession ? (
          <>
            <Button
              variant="secondary"
              disabled={!mt5Permitted || busy === `open-${row.id}`}
              title={
                mt5Permitted
                  ? 'Open (or re-open) this account’s MT5 session'
                  : 'This deployment cannot open an MT5 session: see Deployment transports'
              }
              onClick={() => onOpenSession?.(row.id)}
            >
              <RefreshCw className="w-3.5 h-3.5" />
              {busy === `open-${row.id}` ? 'Opening…' : 'Open session'}
            </Button>
            <Button
              variant="ghost"
              disabled={busy === `close-${row.id}`}
              onClick={() => onCloseSession?.(row.id)}
            >
              Close session
            </Button>
          </>
        ) : null}
      </div>
    </Card>
  );
}


const BROKER_NAME = { mt5: 'MetaTrader 5', ctrader: 'cTrader' };

export default function Brokers({ notify, status, navigate }) {
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  const brokersHealth = useApi(() => endpoints.brokerHealth(), [], { pollMs: 20000 });
  const providerHealth = useApi(() => endpoints.marketDataHealth(), [], { pollMs: 30000 });
  const ctraderAccount = useApi(() => endpoints.ctraderAccount(), [], { pollMs: 30000 });
  const registry = useApi(() => endpoints.accounts(), [], { pollMs: 30000 });
  const engines = useApi(() => endpoints.engines(), [], { pollMs: 30000 });
  //: One read of MT5 status serves both the session buttons on the account cards
  //: and the transport panel below, so the two cannot disagree about what is
  //: permitted.
  const mt5Status = useApi(() => endpoints.mt5Status(), [], { pollMs: 20000 });
  const mt5Accounts = useApi(() => endpoints.mt5Accounts(), [], { pollMs: 20000 });

  const [busy, setBusy] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [verification, setVerification] = useState(null);

  const data = autotrader.data;
  const account = ctraderAccount.data || {};
  const provider = providerHealth.data || {};
  const healthBrokers = brokersHealth.data?.brokers || {};
  const routing = brokersHealth.data?.routing || data?.authorisation?.routing || null;
  const dualExecution = Boolean(data?.authorisation?.dual_execution);
  const layerEnabled = Boolean(brokersHealth.data?.layer_enabled);

  const rows = registry.data?.accounts || [];
  const engineByAccount = new Map(
    (engines.data?.engines || []).map((engine) => [engine.account_id, engine]),
  );
  const linkByAccount = new Map(
    (mt5Accounts.data?.accounts || []).map((row) => [row.id, row.link]),
  );
  const ctraderSessionOpen = Boolean(account.verified && account.connected);
  const mt5Permitted = Boolean(mt5Status.data?.permitted);

  //: Live posture comes from the server (`/api/status.live_trading`), never from
  //: this file: it is a conjunction, and the missing condition has a name.
  const livePermitted = Boolean(status?.live_trading?.permitted);
  const liveAuthorised = Boolean(status?.live_trading?.authorised);
  const liveReasons = status?.live_trading?.blocking_reasons || [];

  const permissionFor = (broker) =>
    describeBrokerPermission(data?.broker_permissions?.[broker], {
      connected: Boolean(healthBrokers[broker]?.connected),
    });

  const scrollTo = (id) => {
    const target = document.getElementById(id);
    if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };


  /**
   * Everything on this page that is currently *wrong*, in the operator's terms.
   *
   * Derived from the same facts the sections render, so an item can never point
   * at a problem the page then fails to show.
   */
  const attention = [];
  for (const row of rows) {
    const engine = engineByAccount.get(row.id);
    const openSettings = () => navigate?.('settings', { tab: 'account-registry', accountId: row.id });
    const openEngines = () => navigate?.('engines', { accountId: row.id });
    if (!engine) {
      attention.push({
        id: `no-engine-${row.id}`,
        tone: 'warning',
        title: `${row.name} has no engine`,
        detail: 'An account without an engine records signals but never trades.',
        action: { label: 'Open Settings', onClick: openSettings },
      });
    } else if (['ERROR', 'BLOCKED'].includes(engine.state)) {
      attention.push({
        id: `engine-${row.id}`,
        tone: 'danger',
        title: `${row.name}: engine ${engine.state}`,
        detail: engine.error_state || 'The engine stopped rather than retrying blind.',
        action: { label: 'Open in Engines', onClick: openEngines },
      });
    }
    if (!row.credentials?.present && String(row.execution_mode).toLowerCase() !== 'paper') {
      attention.push({
        id: `creds-${row.id}`,
        tone: 'danger',
        title: `${row.name} has no stored credentials`,
        detail: 'Nothing can verify or trade this account until its credentials are stored.',
        action: { label: 'Store credentials', onClick: openSettings },
      });
    } else if (row.status === 'verification_pending') {
      attention.push({
        id: `verify-${row.id}`,
        tone: 'warning',
        title: `${row.name}: registration not verified yet`,
        detail: 'The credentials were accepted at registration; no session has proved them since.',
        action: { label: 'Open in Engines', onClick: openEngines },
      });
    }
  }
  for (const broker of ['mt5', 'ctrader']) {
    const permission = permissionFor(broker);
    //: Only a real gap when an account in this deployment is meant to trade
    //: that broker. A paper-only deployment routes nothing and needs no session.
    const brokerAccounts = rows.filter(
      (row) =>
        String(row.broker).toLowerCase() === broker &&
        ['demo', 'live'].includes(String(row.execution_mode).toLowerCase()),
    );
    if (permission.routed && !healthBrokers[broker]?.connected && brokerAccounts.length) {
      attention.push({
        id: `session-${broker}`,
        tone: 'warning',
        title: `${BROKER_NAME[broker]} is routed but has no execution session`,
        detail: 'Nothing can be sent to it until a session is open for one of its accounts.',
        action: { label: 'See accounts', onClick: () => scrollTo('registered-accounts') },
      });
    }
  }
  if (!provider.simulated && provider.name && !provider.verified) {
    attention.push({
      id: 'feed',
      tone: 'danger',
      title: 'Market data is not verified',
      detail: provider.detail || 'No genuine candle has been proven for this deployment yet.',
      action: { label: 'Deployment transports', onClick: () => scrollTo('deployment-transports') },
    });
  }

  const syncAccount = async () => {
    setBusy('sync');
    setActionError(null);
    try {
      const snapshot = await endpoints.ctraderSync();
      ctraderAccount.setData(snapshot);
      notify?.(
        snapshot.verified
          ? `cTrader demo account verified · ${snapshot.account || 'masked id'}`
          : 'cTrader account sync did not verify: see the error under Deployment transports',
        snapshot.verified ? 'info' : 'warning',
      );
    } catch (err) {
      setActionError(err);
      notify?.(err.message || 'cTrader account sync failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  const verifyFeed = async () => {
    setBusy('verify');
    setActionError(null);
    try {
      const result = await endpoints.ctraderVerify();
      setVerification(result);
      if (result.account) ctraderAccount.setData(result.account);
      await providerHealth.refresh();
      notify?.(
        result.market_data?.ok
          ? 'Genuine cTrader candles verified'
          : 'Market-data verification failed: no candles were substituted',
        result.market_data?.ok ? 'info' : 'warning',
      );
    } catch (err) {
      setActionError(err);
      notify?.(err.message || 'cTrader verification failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  const mt5SessionAct = async (key, fn, message) => {
    setBusy(key);
    setActionError(null);
    try {
      await fn();
      notify?.(message, 'info');
      await Promise.all([mt5Accounts.refresh(), registry.refresh(), engines.refresh()]);
    } catch (err) {
      setActionError(err);
      notify?.(err.message || 'MT5 session action failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Broker connections"
        subtitle="The accounts you registered, what the engine would do with an order, and the transports this deployment runs. No credential is ever requested here."
        badge={<Badge variant="success">NO SECRETS IN THE UI</Badge>}
        right={
          <>
            <Badge variant={routing === 'hybrid' ? 'purple' : 'neutral'}>
              {routingLabel(routing).toUpperCase()}
            </Badge>
            <Badge variant={livePermitted ? 'warning' : 'success'}>
              <Lock className="w-3 h-3" /> LIVE {livePermitted ? 'PERMITTED' : 'LOCKED'}
            </Badge>
          </>
        }
      />

      {/*
        The confusion this page caused, answered once and at the top: a cTrader
        account was visible with an empty registry, and it looked like a deleted
        account had come back. Two different owners, two different rows.
      */}
      <div className="grid gap-3 sm:grid-cols-2">
        <Card className="p-3 space-y-1">
          <div className="flex items-center gap-2 text-xs font-semibold text-zinc-200">
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" /> Accounts — yours
          </div>
          <p className="text-[11px] text-zinc-400">
            Rows you added in Settings → Account registry.{' '}
            {rows.length === 0 ? 'There are none right now.' : `${rows.length} registered.`} Deleting
            one removes it here, and its engine with it.
          </p>
        </Card>
        <Card className="p-3 space-y-1">
          <div className="flex items-center gap-2 text-xs font-semibold text-zinc-200">
            <Info className="w-3.5 h-3.5 text-sky-400" /> Transports — the deployment's
          </div>
          <p className="text-[11px] text-zinc-400">
            The MT5 gateway, the cTrader read-only session and the market-data feed come from the
            server environment (<span className="font-mono">.env</span>). They exist with zero
            accounts registered, and deleting an account does not remove them.
          </p>
        </Card>
      </div>

      {attention.length ? (
        <Card className="p-3.5 space-y-2 border-amber-500/25">
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-amber-400" />
            <h2 className="text-sm font-semibold">Needs attention</h2>
            <Badge variant="warning">{attention.length}</Badge>
          </div>
          <ul className="divide-y divide-[#1E2230]">
            {attention.map((item) => (
              <li key={item.id} className="py-2 flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="text-xs text-zinc-200">{item.title}</div>
                  <div className="text-[11px] text-muted font-mono break-words">{item.detail}</div>
                </div>
                <Button variant="secondary" className="shrink-0" onClick={item.action.onClick}>
                  {item.action.label}
                </Button>
              </li>
            ))}
          </ul>
        </Card>
      ) : rows.length ? (
        <div className="flex items-center gap-2 text-[11px] text-emerald-300">
          <CheckCircle2 className="w-3.5 h-3.5" /> Nothing needs attention: every account has an
          engine, and every routed broker has a session.
        </div>
      ) : null}

      <section id="registered-accounts" className="space-y-2.5">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Registered accounts</h2>
            <p className="text-[11px] text-muted">
              Each row is an account, its engine and its own session. A row being{' '}
              <span className="font-mono">verified</span> means its credentials were accepted at
              registration — it is not a live session, which is what the adapter cards below report.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="neutral">
              {rows.length} account{rows.length === 1 ? '' : 's'}
            </Badge>
            <Badge variant="neutral">
              {engineByAccount.size} engine{engineByAccount.size === 1 ? '' : 's'}
            </Badge>
            <Button
              variant="secondary"
              onClick={() => navigate?.('settings', { tab: 'account-registry' })}
            >
              <Plus className="w-3.5 h-3.5" /> Add account
            </Button>
          </div>
        </div>

        {registry.error ? (
          <p className="text-[11px] text-rose-300">
            Account registry unavailable: {registry.error.message || 'request failed'}
          </p>
        ) : null}

        {rows.length ? (
          <div className="space-y-3">
            {rows.map((row) => (
              <AccountCard
                key={row.id}
                row={row}
                engine={engineByAccount.get(row.id)}
                link={linkByAccount.get(row.id)}
                mt5Permitted={mt5Permitted}
                busy={busy}
                onOpenSession={(id) =>
                  mt5SessionAct(
                    `open-${id}`,
                    () => endpoints.mt5OpenSession(id),
                    'MT5 session verified',
                  )
                }
                onCloseSession={(id) =>
                  mt5SessionAct(
                    `close-${id}`,
                    () => endpoints.mt5CloseSession(id),
                    'MT5 session closed',
                  )
                }
                navigate={navigate}
              />
            ))}
          </div>
        ) : (
          <Card className="p-6 text-center space-y-2">
            <h3 className="text-sm font-semibold">No accounts registered</h3>
            <p className="text-[11px] text-muted max-w-xl mx-auto">
              Adding one also registers its engine (left <span className="font-mono">STOPPED</span>),
              so the remaining steps are its credentials and its execution mode. The transports
              further down are not accounts: they come from the server environment.
            </p>
            <Button onClick={() => navigate?.('settings', { tab: 'account-registry' })}>
              <Plus className="w-3.5 h-3.5" /> Add an account
            </Button>
          </Card>
        )}
      </section>

      <Card className="p-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Routing and permission</h2>
            <p className="text-[11px] text-muted">
              What the engine would do with an order — a different question from whether a session
              happens to be open.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant={routing === 'hybrid' ? 'purple' : 'neutral'}>
              ROUTING {routingLabel(routing).toUpperCase()}
            </Badge>
            <Badge variant={dualExecution ? 'warning' : 'neutral'}>
              DUAL EXECUTION {dualExecution ? 'ON' : 'OFF'}
            </Badge>
            <Badge variant={layerEnabled ? 'warning' : 'neutral'}>
              LAYER {layerEnabled ? 'ENABLED' : 'DISABLED'}
            </Badge>
          </div>
        </div>

        <p className="text-[11px] text-muted">
          {routing === 'hybrid'
            ? dualExecution
              ? 'Hybrid routing with dual execution on: one signal can open a position on both brokers, each with its own quote and idempotency key.'
              : 'Hybrid routing with dual execution off: the primary platform receives the order and the second broker stays idle for that signal.'
            : `Only ${routingLabel(routing)} receives orders. The other adapter is still reported below, because "reachable" and "routed" are different questions.`}
        </p>

        <div className="grid gap-2 sm:grid-cols-2">
          {['mt5', 'ctrader'].map((broker) => {
            const permission = permissionFor(broker);
            const routed = Boolean(data?.broker_permissions?.[broker]?.routed);
            const connected = Boolean(healthBrokers[broker]?.connected);
            const canSendNow = permission.effective && connected;
            return (
              <div
                key={broker}
                className="rounded-lg border border-[#1E2230] bg-[#0B0D12] p-2.5 space-y-1"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold">{BROKER_NAME[broker]}</span>
                  <Badge variant={canSendNow ? 'warning' : 'neutral'}>
                    {canSendNow ? 'CAN SEND NOW' : 'CANNOT SEND'}
                  </Badge>
                </div>
                <div className="text-[11px] font-mono text-zinc-400">
                  <div>routed: {routed ? 'yes' : 'no'}</div>
                  <div>session: {connected ? 'open' : 'none'}</div>
                  <div>permission: {permission.label}</div>
                </div>
              </div>
            );
          })}
        </div>

        <div className="rounded-lg border border-[#1E2230] p-2.5 space-y-1">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-semibold">Live institutional account</span>
            <Badge variant={livePermitted ? 'warning' : 'neutral'}>
              <Lock className="w-3 h-3" /> {livePermitted ? 'PERMITTED' : 'LOCKED'}
            </Badge>
          </div>
          <p className="text-[11px] text-zinc-400">
            {livePermitted
              ? 'Reached only through a registered, authorised live account: a live balance is reported by that account’s own session, after the authorisation is recorded.'
              : 'This deployment refuses live trading until every condition holds. The gaps are listed here rather than described in prose, and nothing on this page can widen them.'}
          </p>
          <div className="text-[11px] font-mono text-zinc-400">
            order path armed: {liveAuthorised ? 'yes' : 'no'}
          </div>
          {!livePermitted && liveReasons.length ? (
            <ul className="text-[11px] font-mono text-amber-200/80 space-y-0.5 pl-4 list-disc">
              {liveReasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : null}
        </div>
      </Card>

      <div className="grid gap-3 sm:grid-cols-2">
        <AdapterCard
          name="MetaTrader 5 execution"
          health={healthBrokers.mt5}
          error={brokersHealth.error}
        />
        <AdapterCard
          name="cTrader execution"
          health={healthBrokers.ctrader}
          error={brokersHealth.error}
          note={
            ctraderSessionOpen && !healthBrokers.ctrader?.connected
              ? 'The read-only account session under Deployment transports is open; execution is a separate transport and is not.'
              : null
          }
        />
      </div>

      <ErrorNote
        error={actionError || autotrader.error || brokersHealth.error || providerHealth.error}
        onRetry={() => {
          autotrader.refresh();
          brokersHealth.refresh();
          providerHealth.refresh();
          ctraderAccount.refresh();
          registry.refresh();
          mt5Status.refresh();
        }}
      />
      {(autotrader.loading && !data) || (registry.loading && !registry.data) ? <Loading /> : null}

      <div id="deployment-transports">
        <BrokerTransports
          mt5Status={mt5Status.data}
          mt5Error={mt5Status.error}
          account={account}
          connected={ctraderSessionOpen}
          busy={busy}
          onSync={syncAccount}
          onVerify={verifyFeed}
          verification={verification}
          provider={provider}
          generatedAt={data?.generated_at}
        />
      </div>
    </div>
  );
}

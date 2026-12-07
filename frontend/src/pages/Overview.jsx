/**
 * Overview: which accounts exist and what each one may do, the money at a
 * glance, one symbol's market context, the account-scoped performance block,
 * the server's own health, and the newest recorded events.
 *
 * The page never blends accounts: the matrix reports each one separately, and
 * the performance block shows one at a time. A paper balance and a broker
 * balance are different money.
 *
 * Two blocks arrive from endpoints this page did not previously read, and both
 * are shaped by what the server can prove:
 *
 *  - **the chart** reads ``/api/analysis/indicators``, the one route that returns
 *    EMA20/50/200 and RSI14 alongside the bars. ``/api/candles`` carries no
 *    indicator column, so a chart drawn from it would show three empty overlays;
 *  - **market watch** reads ``/api/quotes`` and says "no feed" unless the
 *    read-only quote session is running. A stored bar close is never printed as a
 *    bid — ``app/market_data/quotes.py`` refuses to do that itself.
 */
import { useMemo, useState } from 'react';
import { RefreshCw, ZoomIn, ZoomOut } from 'lucide-react';
import AccountPerformance from '../components/AccountPerformance.jsx';
import { CandlestickChart } from '../components/charts.jsx';
import {
  Badge,
  Button,
  Card,
  ErrorNote,
  SectionHeader,
  StatTile,
  inputClass,
} from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import {
  BROKER_DISPLAY_NAMES,
  brokerStateLabel,
  brokerStateTone,
  describeBrokerPermission,
  routingLabel,
} from '../lib/brokers.js';
import { useApi } from '../lib/hooks.js';
import { instrumentOf } from '../lib/instruments.js';
import { money, price, relativeAge, signedMoney, timestamp, titleCase } from '../lib/format.js';

/**
 * A health verdict is one of four, not a boolean.
 *
 * ``ok`` and ``down`` are facts about the running system; ``off`` is a feature
 * that is switched off and needs no action from anyone; ``check`` is something an
 * operator should look at. Collapsing ``off`` into ``check`` — which is what this
 * page did — teaches an operator that the amber badge means "nothing is wrong",
 * and that is exactly how a real failure gets scrolled past.
 */
const HEALTH_BADGE = {
  ok: { variant: 'success', label: 'ok' },
  off: { variant: 'neutral', label: 'off' },
  check: { variant: 'warning', label: 'check' },
  down: { variant: 'danger', label: 'down' },
};

//: Execution-event outcomes, in the vocabulary the execution log actually writes
//: (``app/execution/history.py``). An outcome this build has never seen renders
//: neutral: calling an unknown state a failure would be as wrong as calling it ok.
const OUTCOME_TONE = {
  ok: 'success',
  info: 'neutral',
  pending: 'warning',
  rejected: 'danger',
  uncertain: 'purple',
};

//: Environments where an unauthenticated API is a deliberate local-development
//: setting rather than a deployment fault.
const LOCAL_ENVIRONMENTS = new Set(['development', 'dev', 'local', 'test', 'testing']);

/**
 * The six health rows, each with a verdict and the reason for it.
 *
 * Bar freshness and provider health are separate facts, so they are separate
 * rows: a frame whose newest bar is recent says nothing about whether the
 * provider behind it has ever been verified. Reporting the provider as ``ok``
 * while ``verified`` is false would be the badge asserting something nobody
 * checked.
 */
function healthRows(status) {
  const provider = status?.market_data?.provider || null;
  const fresh = Boolean(status?.market_data?.fresh);
  const synthetic = Boolean(status?.market_data?.synthetic);
  const local = LOCAL_ENVIRONMENTS.has(String(status?.environment || '').toLowerCase());
  const authEnabled = Boolean(status?.security?.api_auth_enabled);
  const notifications = status?.notifications || {};

  const providerRow = (() => {
    if (!provider) {
      return {
        name: 'Market data',
        value: '—',
        verdict: status ? 'check' : 'off',
        why: status ? 'The status payload has no market-data provider.' : 'Status has not loaded yet.',
        detail: null,
      };
    }
    const name = provider.name || '—';
    if (provider.simulated || synthetic) {
      return {
        name: 'Market data',
        value: `${name} · SIMULATED`,
        verdict: 'ok',
        why: 'A simulated provider is expected to be unverified: nothing was fetched from a broker.',
        detail: null,
      };
    }
    if (provider.verified === false || provider.healthy === false) {
      return {
        name: 'Market data',
        value: `${name} · unverified`,
        verdict: 'check',
        why: 'The provider is configured but has not produced a verified bar yet.',
        detail: provider.detail || null,
      };
    }
    return {
      name: 'Market data',
      value: `${name} · verified`,
      verdict: 'ok',
      why: 'The provider has produced a verified bar.',
      detail: null,
    };
  })();

  return [
    {
      name: 'Database',
      value: status?.database?.detail || (status?.database?.ok ? 'ok' : '—'),
      verdict: status?.database?.ok ? 'ok' : 'down',
      why: status?.database?.ok
        ? 'The API answered a query against its own database.'
        : 'The database check failed.',
      detail: null,
    },
    providerRow,
    {
      name: 'Bar freshness',
      value: `${relativeAge(status?.market_data?.age_minutes)} (limit ${status?.market_data?.max_age_minutes ?? '—'}m)`,
      verdict: fresh ? 'ok' : 'check',
      why: fresh
        ? 'The newest bar is inside the staleness limit.'
        : 'The newest bar is older than the configured limit, or no bar has arrived.',
      detail: null,
    },
    {
      name: 'Kill switch',
      value: status?.kill_switch?.halted ? `ENGAGED · ${status.kill_switch.reason}` : 'released',
      verdict: status?.kill_switch?.available === false || status?.kill_switch?.halted ? 'down' : 'ok',
      why: status?.kill_switch?.halted
        ? 'Trading is halted: no order path can proceed until it is released.'
        : 'Trading is not halted.',
      detail: null,
    },
    {
      name: 'API authentication',
      value: authEnabled ? 'required' : local ? 'disabled (local dev)' : 'DISABLED',
      //: Calling a dev workstation a fault, and calling an unauthenticated
      //: production API acceptable, are the same mistake in opposite directions.
      verdict: authEnabled ? 'ok' : local ? 'off' : 'down',
      why: authEnabled
        ? 'Every /api route requires an API key or a user token.'
        : local
          ? 'Deliberate on a local workstation: the server refuses to boot in a deployment without API_AUTH_ENABLED and AUTH_JWT_SECRET.'
          : 'This is not a local workstation, so an unauthenticated API is a deployment fault.',
      detail: null,
    },
    {
      name: 'Notifications',
      value: notifications.channel || 'none',
      verdict: notifications.enabled ? 'ok' : 'off',
      why: notifications.enabled
        ? `Announcing ${notifications.events?.length ?? 0} event types on ${notifications.channel}.`
        : 'No notification channel is configured, so nothing is sent.',
      detail: notifications.enabled
        ? null
        : 'Monitoring-only: events are still stored and shown in the console; no message leaves the server.',
    },
  ];
}


export default function Overview({ status, meta, refreshStatus, navigate, notify }) {
  const symbols = useMemo(() => meta?.symbols || [], [meta]);
  const timeframes = useMemo(() => meta?.timeframes || [], [meta]);
  //: Which instrument the chart shows. Left unset until the operator picks one so
  //: the server's own default wins over a literal written in this file.
  const [symbol, setSymbol] = useState(null);
  const [timeframe, setTimeframe] = useState(null);
  const activeSymbol = symbol || meta?.default_symbol || symbols[0] || 'EURUSD';
  const activeTimeframe =
    timeframe || meta?.default_timeframe || (timeframes.includes('H1') ? 'H1' : timeframes[0] || 'H1');
  //: Bars shown. Zooming is pure windowing of bars the server already sent: no
  //: point on this chart is interpolated or synthesised by the browser.
  const [chartWindow, setChartWindow] = useState(80);

  //: 50, not 8: the tile beside this list counts the same rows the cards show, and
  //: a count of a truncated page would be a number about the page, not the gate.
  const signals = useApi(() => endpoints.signals(50), []);
  //: The broker verdicts are not derivable from the paper account: an adapter
  //: can be connected, unreachable or on the wrong account, and only these two
  //: endpoints know which. They are polled, so a bridge that dies mid-session
  //: shows up here instead of only on the Broker Connections page.
  const brokerHealth = useApi(() => endpoints.brokerHealth(), [], { pollMs: 20000 });
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  //: The one route that returns indicator columns with the bars. It reads the
  //: shared stored series (no ``account_id``), so it opens no broker session.
  const indicators = useApi(
    () => endpoints.indicators(activeSymbol, activeTimeframe, 200),
    [activeSymbol, activeTimeframe]
  );
  //: A GET. Whether a feed exists is the server's answer; opening one is an
  //: action, and it belongs to Live Market rather than to the landing page.
  const quotes = useApi(() => endpoints.quotes(), [], { pollMs: 15000 });
  const activity = useApi(() => endpoints.commandCentreActivity({ limit: 5 }), [], { pollMs: 30000 });

  const execution = status?.execution || {};
  const routing = execution.routing || brokerHealth.data?.routing || null;
  const dualExecution = Boolean(execution.dual_execution);
  const paper = status?.paper?.account || null;

  // ---------------------------------------------------------------------------
  // Values derived from a figure the server sent. Each can be ``null``: a
  // missing reading is drawn as "—", never as zero (Article 4.2).
  // ---------------------------------------------------------------------------
  //: Equity minus balance, which is the open P&L the paper ledger is carrying.
  //: It is *not* "today's" P&L: the status payload reports week and month, and a
  //: tile labelled "today" built from either would be wrong by up to six days.
  const unrealisedPnl =
    paper && Number.isFinite(Number(paper.equity)) && Number.isFinite(Number(paper.balance))
      ? Number(paper.equity) - Number(paper.balance)
      : null;
  const signalRows = signals.data?.signals || [];
  const approvedSignals = signalRows.filter((row) => row.approved).length;

  const series = indicators.data?.series || [];
  const snapshot = indicators.data?.indicators || {};
  //: Decimals from the instrument table the server publishes, not from the
  //: letters in the ticker: gold is two decimals, a yen pair three.
  const digits = instrumentOf(meta, activeSymbol).digits;
  const emaAlignment = (() => {
    const fast = Number(snapshot.ema20);
    const mid = Number(snapshot.ema50);
    const slow = Number(snapshot.ema200);
    if (![fast, mid, slow].every(Number.isFinite)) {
      return { label: '—', tone: 'neutral', verdict: 'unknown: the series did not report all three' };
    }
    const text = `${price(fast, digits)} / ${price(mid, digits)} / ${price(slow, digits)}`;
    if (fast > mid && mid > slow) return { label: text, tone: 'success', verdict: 'bullish stack' };
    if (fast < mid && mid < slow) return { label: text, tone: 'danger', verdict: 'bearish stack' };
    return { label: text, tone: 'warning', verdict: 'mixed stack' };
  })();
  //: Swing pivots, not orders — the distinction `/api/analysis/indicators` makes
  //: explicit. A support level is where price turned before, not a stop.
  const chartLevels = [
    { price: snapshot.support, tone: 'support', label: 'SUPPORT' },
    { price: snapshot.resistance, tone: 'resistance', label: 'RESISTANCE' },
  ].filter((level) => Number.isFinite(Number(level.price)));

  /**
   * One row per account, matching the five performance scopes: paper, and demo
   * and live for each broker. Nothing is inferred — a broker that is not
   * connected reports no money, and a live row is a refusal, not a balance.
   */
  //: Recomputed with the status payload and nothing else: a health row must not
  //: change verdict because some unrelated request re-rendered the page.
  const healthReport = useMemo(() => healthRows(status), [status]);

  const accountRows = useMemo(() => {
    const healthBrokers = brokerHealth.data?.brokers || {};
    const snapshots = Object.fromEntries(
      (autotrader.data?.brokers || []).map((item) => [item.name, item])
    );

    const liveAuthorised = Boolean(status?.live_trading?.authorised);

    const paperRow = {
      key: 'paper',
      label: 'Paper account',
      scope: `${paper?.currency || 'USD'} · internal ledger, no broker order`,
      stateLabel: paper ? 'SIMULATED' : 'UNAVAILABLE',
      tone: paper ? 'warning' : 'danger',
      verified: false,
      verifyLabel: 'internal ledger only',
      orders: 'SIMULATED FILLS',
      ordersTone: 'neutral',
      balance: paper ? money(paper.balance, paper.currency) : '—',
      equity: paper ? money(paper.equity, paper.currency) : '—',
      detail: '',
    };

    const demoRow = (name) => {
      const health = healthBrokers[name] || {};
      const snapshot = snapshots[name] || {};
      const brokerAccount = snapshot.account || null;
      const state = health.state || (brokerHealth.error ? 'unavailable' : 'unknown');
      const permission = describeBrokerPermission(
        execution.brokers?.[name] || autotrader.data?.broker_permissions?.[name]
      );
      //: Whether *this adapter* has a session it could send through, which the
      //: permission matrix (a policy answer) does not know about.
      const sessionOpen = health.connected === true || health.trade_allowed === true;
      return {
        key: `${name}_demo`,
        label: `${BROKER_DISPLAY_NAMES[name]} demo`,
        scope: health.simulated
          ? 'simulated adapter — no broker contacted'
          : `${health.environment || snapshot.environment || 'demo'} account`,
        stateLabel: brokerStateLabel(state),
        tone: brokerStateTone(state),
        //: A simulated backend reports ``account_verified: true`` because its
        //: account *is* demo — but nothing was verified with a broker, so the
        //: cell says so instead of borrowing the demo verification's authority.
        verified: Boolean(health.account_verified) && !health.simulated,
        verifyLabel: health.simulated
          ? 'no broker contacted'
          : health.account_verified
            ? 'demo verified'
            : 'demo unverified',
        //: "DEMO ONLY" is the policy ceiling, not a promise that an order can be
        //: sent now: with no session (disconnected, or the simulated terminal)
        //: the adapter itself reports ``trade_allowed: false``. Saying so stops
        //: the cell claiming a capability the next request would refuse.
        orders: sessionOpen ? permission.label : `${permission.label} · NO SESSION`,
        ordersTone: sessionOpen && permission.effective ? 'warning' : 'neutral',
        balance: brokerAccount ? money(brokerAccount.balance, brokerAccount.currency) : '—',
        equity: brokerAccount ? money(brokerAccount.equity, brokerAccount.currency) : '—',
        detail: health.detail || '',
      };
    };

    const liveRow = (name) => ({
      key: `${name}_live`,
      label: `${BROKER_DISPLAY_NAMES[name]} live`,
      //: This row is a live account by definition, so it must not borrow the
      //: platform's execution environment: ``execution.environment`` is 'demo'
      //: here, and printing it made a live row read "demo environment · locked
      //: by policy", which is the opposite of what the row means.
      scope: 'live account · locked by policy',
      stateLabel: liveAuthorised ? 'AUTHORISED' : 'LOCKED',
      tone: 'danger',
      verified: false,
      verifyLabel: '',
      orders: 'REFUSED',
      ordersTone: 'neutral',
      balance: '—',
      equity: '—',
      detail: liveAuthorised
        ? `${BROKER_DISPLAY_NAMES[name]} live is authorised by this deployment, but the account still needs its own recorded authorisation before an engine may submit.`
        : `No live ${BROKER_DISPLAY_NAMES[name]} order can be placed: live trading is not permitted by this deployment. The safety panel lists the condition that is missing.`,
    });

    //: Same five accounts, same order, as the performance tabs.
    return [
      paperRow,
      demoRow('ctrader'),
      liveRow('ctrader'),
      demoRow('mt5'),
      liveRow('mt5'),
    ];
  }, [status, brokerHealth.data, brokerHealth.error, autotrader.data, paper]);

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Overview"
        subtitle="Which accounts exist, what each may do, the money at a glance, and one symbol's market context. Every value comes from the running API."
        badge={status ? <Badge variant="success">LIVE FROM API</Badge> : <Badge variant="warning">AWAITING API</Badge>}
        right={
          <Button
            onClick={() => {
              [signals, brokerHealth, autotrader, indicators, quotes, activity].forEach((item) =>
                item.refresh()
              );
              refreshStatus();
              notify('Refreshed accounts, broker health, market context and status');
            }}
          >
            <RefreshCw className="w-3.5 h-3.5" /> Refresh all
          </Button>
        }
      />

      <ErrorNote error={signals.error} />

      {/* One tile per account, in the order the matrix below lists them. This row
          used to be four paper figures — one of the five accounts, and the same
          four numbers the "Paper account" card reports in full further down. A
          scope that reported no money says so and carries the reason instead of
          showing a broker balance nobody sent (Article 4.2). */}
      <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-3">
        {accountRows.map((row) => {
          const isPaper = row.key === 'paper';
          const isLive = row.key.endsWith('_live');
          const reported = row.balance !== '—';
          const source = isPaper ? 'SIMULATED' : reported ? 'BROKER' : isLive ? 'POLICY' : 'NO SESSION';
          return (
            <StatTile
              key={row.key}
              label={row.label}
              value={row.balance}
              sub={
                isPaper
                  ? `${row.equity} equity · ${signedMoney(unrealisedPnl, paper?.currency || 'USD')} open`
                  : isLive
                    ? row.stateLabel === 'AUTHORISED'
                      ? 'authorised · no session'
                      : 'locked by policy'
                    : row.stateLabel
              }
              source={source}
              title={row.detail ? `${row.scope} — ${row.detail}` : row.scope}
            />
          );
        })}
        <StatTile
          label="Signals evaluated"
          value={signals.data ? String(signals.data.count ?? signalRows.length) : '—'}
          sub={
            signals.data
              ? `${approvedSignals} approved by the gate · ${signalRows.length - approvedSignals} blocked`
              : 'gate has not answered'
          }
          source="GATE"
          title="Rows returned by /api/signals (most recent 50). A count of the list, not of all time."
        />
      </div>

      <Card className="p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Trading accounts</h2>
            <p className="text-xs text-zinc-400 max-w-2xl">
              Every account this deployment knows about, and what each one may do right now. <span className="font-mono">Orders</span> is the
              policy ceiling; a broker with no session adds
              <span className="font-mono"> NO SESSION</span> because the next order would be refused, not filled. A broker row
              shows only money the broker reported: an adapter with no session shows
              <span className="font-mono"> — </span>
              instead of a remembered balance.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant={routing === 'hybrid' ? 'purple' : 'neutral'}>
              ROUTING: {routingLabel(routing).toUpperCase()}
            </Badge>
            <Badge variant={dualExecution ? 'warning' : 'neutral'}>
              DUAL EXECUTION: {dualExecution ? 'ON' : 'OFF'}
            </Badge>
            <Button variant="secondary" onClick={() => navigate('brokers')}>
              Broker connections
            </Button>
          </div>
        </div>

        <div className="overflow-x-auto">
          {/* A minimum width keeps the account column readable on a phone: at
              390 px an unconstrained table squeezed the label to ~40 px and
              wrapped "internal ledger, no broker order" over five lines. The
              card scrolls instead, which is honest about the width it needs. */}
          <table className="w-full min-w-[560px] text-xs text-left">
            <thead className="text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
              <tr>
                <th className="py-2 pr-3">Account</th>
                <th className="py-2 px-2">State</th>
                <th className="py-2 px-2">Orders</th>
                <th className="py-2 px-2">Balance</th>
                <th className="py-2 pl-2 text-right">Equity</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#181C28]">
              {accountRows.map((row) => (
                <tr key={row.key} className="hover:bg-[#151822]">
                  <td className="py-2 pr-3">
                    <div className="font-semibold">{row.label}</div>
                    <div className="text-[10px] text-muted font-mono">{row.scope}</div>
                  </td>
                  <td className="py-2 px-2">
                    <Badge variant={row.tone}>{row.stateLabel}</Badge>
                    {row.verifyLabel ? (
                      <div
                        className={`text-[10px] font-mono mt-0.5 ${row.verified ? 'text-emerald-400/80' : 'text-muted'}`}
                      >
                        {row.verifyLabel}
                      </div>
                    ) : null}
                  </td>
                  <td className="py-2 px-2">
                    <Badge variant={row.ordersTone}>{row.orders}</Badge>
                  </td>
                  <td className="py-2 px-2 font-mono">{row.balance}</td>
                  <td className="py-2 pl-2 text-right font-mono">{row.equity}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {accountRows.filter((row) => row.detail).map((row) => (
          <p key={`detail-${row.key}`} className="text-[11px] text-amber-200/85">
            <span className="text-zinc-400">{row.label}:</span> {row.detail}
          </p>
        ))}

        {brokerHealth.error ? (
          <p className="text-[11px] text-rose-300">
            Broker health is unavailable ({brokerHealth.error.message || 'request failed'}), so the adapter states
            above are not being refreshed. Treat any broker order capability as unknown until it answers.
          </p>
        ) : null}
      </Card>

      {/* Market context: the bars and indicators the strategy itself reads, and a
          watchlist that admits it has no quotes unless the read-only feed runs. */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <Card className="p-4 space-y-3 xl:col-span-8">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Market performance &amp; indicator overlay</h2>
              <p className="text-xs text-zinc-400 max-w-2xl">
                Bars, EMA 20/50/200 and RSI 14 from{' '}
                <span className="font-mono">/api/analysis/indicators</span> — the same series the strategy evaluates.
                Levels are confirmed swing pivots, not orders.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {indicators.data ? (
                <Badge variant={indicators.data.is_synthetic ? 'warning' : 'neutral'}>
                  {indicators.data.is_synthetic
                    ? 'SIMULATED FEED'
                    : String(indicators.data.source || 'feed').toUpperCase()}
                </Badge>
              ) : null}
              <select
                value={activeSymbol}
                onChange={(event) => setSymbol(event.target.value)}
                aria-label="Chart symbol"
                className={`${inputClass} w-auto font-mono`}
              >
                {(symbols.length ? symbols : [activeSymbol]).map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </select>
              <div className="flex items-center rounded-lg bg-[#0B0D12] border border-[#252A3C] p-0.5">
                {(timeframes.length ? timeframes : [activeTimeframe]).map((item) => (
                  <button
                    key={item}
                    type="button"
                    onClick={() => setTimeframe(item)}
                    aria-pressed={activeTimeframe === item}
                    className={`px-2 py-1 rounded text-[11px] font-mono ${
                      activeTimeframe === item
                        ? 'bg-violet-600 text-white font-semibold'
                        : 'text-zinc-400 hover:text-zinc-200'
                    }`}
                  >
                    {item}
                  </button>
                ))}
              </div>
              <Button
                variant="secondary"
                onClick={() => setChartWindow((value) => Math.max(40, value - 20))}
                title="Show fewer bars"
                aria-label="Zoom in"
              >
                <ZoomIn className="w-3.5 h-3.5" />
              </Button>
              <Button
                variant="secondary"
                onClick={() => setChartWindow((value) => Math.min(200, value + 20))}
                title="Show more bars"
                aria-label="Zoom out"
              >
                <ZoomOut className="w-3.5 h-3.5" />
              </Button>
            </div>
          </div>

          <ErrorNote error={indicators.error} onRetry={indicators.refresh} />

          <CandlestickChart
            candles={series}
            overlays={{ ema20: true, ema50: true, ema200: true }}
            digits={digits}
            levels={chartLevels}
            window={chartWindow}
            height={300}
          />

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
            <div className="p-2 rounded bg-[#0B0D12] border border-[#1B1F2C]">
              <div className="text-[10px] uppercase text-zinc-500">EMA 20 / 50 / 200</div>
              <div className="text-zinc-200 mt-0.5">{emaAlignment.label}</div>
              <div className="mt-1">
                <Badge variant={emaAlignment.tone}>{emaAlignment.verdict}</Badge>
              </div>
            </div>
            <div className="p-2 rounded bg-[#0B0D12] border border-[#1B1F2C]">
              <div className="text-[10px] uppercase text-zinc-500">RSI 14</div>
              <div className="text-zinc-200 mt-0.5">
                {Number.isFinite(Number(snapshot.rsi14)) ? Number(snapshot.rsi14).toFixed(1) : '—'}
              </div>
              <div className="text-[10px] text-muted mt-1">momentum, not a signal</div>
            </div>
            <div className="p-2 rounded bg-[#0B0D12] border border-[#1B1F2C]">
              <div className="text-[10px] uppercase text-zinc-500">ADX 14</div>
              <div className="text-zinc-200 mt-0.5">
                {Number.isFinite(Number(snapshot.adx14)) ? Number(snapshot.adx14).toFixed(1) : '—'}
              </div>
              <div className="text-[10px] text-muted mt-1">trend strength</div>
            </div>
            <div className="p-2 rounded bg-[#0B0D12] border border-[#1B1F2C]">
              <div className="text-[10px] uppercase text-zinc-500">ATR 14</div>
              <div className="text-zinc-200 mt-0.5">
                {Number.isFinite(Number(snapshot.atr14)) ? price(snapshot.atr14, digits) : '—'}
              </div>
              <div className="text-[10px] text-muted mt-1">range per bar</div>
            </div>
          </div>

          <p className="text-[11px] text-muted font-mono">
            {series.length} indicator bars returned of {indicators.data?.series_limit ?? '—'} max
            {indicators.data?.indicator_as_of ? ` · as of ${timestamp(indicators.data.indicator_as_of)}` : ''}
            {indicators.data?.rows ? ` · ${indicators.data.rows} stored candles read` : ''}
          </p>
        </Card>

        <Card className="p-4 space-y-3 xl:col-span-4">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Market watch</h2>
              <p className="text-xs text-zinc-400">
                Bid and ask exist only while the read-only quote feed is running.
              </p>
            </div>
            <Badge variant={quotes.data?.running ? 'success' : 'neutral'}>
              {quotes.data?.running ? 'FEED RUNNING' : 'NO FEED'}
            </Badge>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full min-w-[320px] text-xs text-left">
              <thead className="text-[10px] uppercase text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="py-2 pr-2">Symbol</th>
                  <th className="py-2 px-1.5 text-right">Bid</th>
                  <th className="py-2 px-1.5 text-right">Ask</th>
                  <th className="py-2 px-1.5 text-right">Sprd</th>
                  <th className="py-2 pl-2 text-right">Feed</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#181C28] font-mono">
                {symbols.map((item) => {
                  const quote = quotes.data?.quotes?.[item];
                  //: Decimals and pip from the server's instrument table. Pips are
                  //: computed from the server's own bid and ask, never from a bar
                  //: close, and never with a pip size guessed off the ticker.
                  const spec = instrumentOf(meta, item);
                  const spreadPips =
                    quote && Number.isFinite(Number(quote.spread))
                      ? (Number(quote.spread) / spec.pipSize).toFixed(1)
                      : '—';
                  return (
                    <tr
                      key={item}
                      onClick={() => setSymbol(item)}
                      title={`Show ${item} on the chart`}
                      className={`cursor-pointer hover:bg-[#151822] ${
                        activeSymbol === item ? 'bg-violet-500/10' : ''
                      }`}
                    >
                      <td className="py-1.5 pr-2 font-semibold text-zinc-200">{item}</td>
                      <td className="py-1.5 px-1.5 text-right text-zinc-300">
                        {quote ? price(quote.bid, spec.digits) : '—'}
                      </td>
                      <td className="py-1.5 px-1.5 text-right text-zinc-300">
                        {quote ? price(quote.ask, spec.digits) : '—'}
                      </td>
                      <td className="py-1.5 px-1.5 text-right text-zinc-400">{spreadPips}</td>
                      <td className="py-1.5 pl-2 text-right">
                        <Badge variant={quote ? (quote.stale ? 'warning' : 'success') : 'neutral'}>
                          {quote ? (quote.stale ? 'STALE' : 'LIVE') : 'NO FEED'}
                        </Badge>
                      </td>
                    </tr>
                  );
                })}
                {!symbols.length ? (
                  <tr>
                    <td colSpan={5} className="py-4 text-center text-muted font-sans">
                      The server has not reported its symbol table yet.
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>

          {quotes.error ? <ErrorNote error={quotes.error} onRetry={quotes.refresh} /> : null}
          {quotes.data?.running ? (
            <p className="text-[11px] text-muted leading-relaxed">
              {quotes.data.note} A quote older than {quotes.data.quote_stale_after_seconds}s is marked stale rather
              than shown as current.
            </p>
          ) : (
            <div className="space-y-2">
              <p className="text-[11px] text-muted leading-relaxed">
                The read-only quote feed is not running, so there is no bid or ask to show. A stored bar close is
                never printed as a quote.
              </p>
              <Button variant="secondary" onClick={() => navigate('live-market')}>
                Open Live Market to start it
              </Button>
            </div>
          )}
        </Card>
      </div>

      <AccountPerformance status={status} navigate={navigate} />

      {/* Health and activity side by side: what the system says about itself, and
          what it has actually recorded doing. */}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <Card className="p-4">
        <div className="flex items-center justify-between mb-3">
          <div>
            <h2 className="text-sm font-semibold">System health</h2>
            <p className="text-xs text-zinc-400">
              Four verdicts, not two: <span className="text-muted">off</span> is a feature that is switched
              off and needs no action, <span className="text-muted">check</span> is something worth a look,
              <span className="text-muted"> down</span> is a failure.
            </p>
          </div>
          <Badge variant={status?.database?.ok ? 'success' : 'danger'}>
            {status?.database?.ok ? 'DATABASE OK' : 'DATABASE DOWN'}
          </Badge>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
          {healthReport.map((row) => (
            <div key={row.name} className="py-1.5 px-2.5 rounded bg-[#0B0D12] border border-[#1B1F2C]">
              <div className="flex items-center justify-between">
                <span className="text-zinc-300">{row.name}</span>
                <span className="flex items-center gap-2">
                  <span className="text-muted font-mono text-[11px]">{row.value ?? '—'}</span>
                  <Badge variant={HEALTH_BADGE[row.verdict].variant} title={row.why}>
                    {HEALTH_BADGE[row.verdict].label}
                  </Badge>
                </span>
              </div>
              {row.detail ? (
                <p className="text-[11px] text-muted mt-1">{row.detail}</p>
              ) : null}
            </div>
          ))}
        </div>
        </Card>

        <Card className="p-4 space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Recent operational activity</h2>
              <p className="text-xs text-zinc-400">
                The newest rows of the append-only execution event log — what the platform recorded itself doing.
              </p>
            </div>
            <Button variant="secondary" onClick={() => navigate('logs')}>
              Open audit log
            </Button>
          </div>

          {activity.error ? <ErrorNote error={activity.error} onRetry={activity.refresh} /> : null}

          <div className="space-y-2 text-xs">
            {(activity.data?.events || []).map((event) => (
              <div key={`${event.id}-${event.stage}-${event.created_at}`} className="py-1.5 px-2.5 rounded bg-[#0B0D12] border border-[#1B1F2C]">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-zinc-200 truncate">
                    {titleCase(event.stage || 'event')}
                    {event.symbol ? ` · ${event.symbol}` : ''}
                    {event.side ? ` ${event.side}` : ''}
                  </span>
                  <Badge variant={OUTCOME_TONE[event.outcome] || 'neutral'}>
                    {event.outcome || 'unknown'}
                  </Badge>
                </div>
                {event.message ? (
                  <p className="text-[11px] text-zinc-400 mt-0.5">{event.message}</p>
                ) : null}
                <div className="text-[10px] text-muted font-mono mt-0.5">
                  {timestamp(event.created_at)}
                  {event.broker ? ` · ${event.broker}` : ''}
                  {event.account_id ? ` · ${event.account_id}` : ''}
                </div>
              </div>
            ))}
            {!activity.data?.events?.length ? (
              <p className="text-muted py-4 text-center">
                {activity.loading
                  ? 'Reading the event log…'
                  : 'No execution events have been recorded yet. The log fills when an engine or the autotrader acts.'}
              </p>
            ) : null}
          </div>
        </Card>
      </div>

      <Card className="p-4">
        <div className="flex items-center justify-between mb-3">
          <div>
            <h2 className="text-sm font-semibold">Latest evaluated signals</h2>
            <p className="text-xs text-zinc-400">Persisted gate outcomes — approved and blocked alike.</p>
          </div>
          <Button variant="secondary" onClick={() => navigate('signals')}>Open signals</Button>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-2 text-xs">
          {(signals.data?.signals || []).slice(0, 4).map((signal) => (
            <div key={signal.id} className="p-2.5 rounded-lg bg-[#0B0D12] border border-[#1E2230]">
              <div className="flex items-center justify-between">
                <span className="font-semibold">{signal.symbol} · {signal.timeframe}</span>
                <Badge variant={signal.approved ? 'success' : 'warning'}>{signal.display_code}</Badge>
              </div>
              <div className="font-mono text-[11px] text-zinc-400 mt-1">
                {signal.direction} · entry {signal.entry_price} · R:R {signal.reward_risk}
              </div>
              <div className="text-[11px] text-muted mt-1 font-mono">
                {titleCase(signal.strategy)} · {signal.data_source}
              </div>
            </div>
          ))}
          {!signals.data?.signals?.length ? (
            <div className="text-muted col-span-full py-4 text-center">
              No signals have been evaluated yet. Run a scan from the Signals page.
            </div>
          ) : null}
        </div>
      </Card>
    </div>
  );
}


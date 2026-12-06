/**
 * Overview: which accounts exist and what each one may do, the account-scoped
 * performance block, and the server's own health.
 *
 * The page never blends accounts: the matrix reports each one separately, and
 * the performance block shows one at a time. A paper balance and a broker
 * balance are different money.
 */
import { useMemo } from 'react';
import { RefreshCw } from 'lucide-react';
import AccountPerformance from '../components/AccountPerformance.jsx';
import { Badge, Button, Card, ErrorNote, SectionHeader } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import {
  BROKER_DISPLAY_NAMES,
  brokerStateLabel,
  brokerStateTone,
  describeBrokerPermission,
  routingLabel,
} from '../lib/brokers.js';
import { useApi } from '../lib/hooks.js';
import { money, relativeAge, titleCase } from '../lib/format.js';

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


export default function Overview({ status, refreshStatus, navigate, notify }) {
  const signals = useApi(() => endpoints.signals(8), []);
  //: The broker verdicts are not derivable from the paper account: an adapter
  //: can be connected, unreachable or on the wrong account, and only these two
  //: endpoints know which. They are polled, so a bridge that dies mid-session
  //: shows up here instead of only on the Broker Connections page.
  const brokerHealth = useApi(() => endpoints.brokerHealth(), [], { pollMs: 20000 });
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });

  const execution = status?.execution || {};
  const routing = execution.routing || brokerHealth.data?.routing || null;
  const dualExecution = Boolean(execution.dual_execution);
  const paper = status?.paper?.account || null;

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
        subtitle="Which accounts exist, what each may do, and one account's performance at a time. Every value comes from the running API."
        badge={status ? <Badge variant="success">LIVE FROM API</Badge> : <Badge variant="warning">AWAITING API</Badge>}
        right={
          <Button
            onClick={() => {
              [signals, brokerHealth, autotrader].forEach((item) => item.refresh());
              refreshStatus();
              notify('Refreshed accounts, broker health and status');
            }}
          >
            <RefreshCw className="w-3.5 h-3.5" /> Refresh all
          </Button>
        }
      />

      <ErrorNote error={signals.error} />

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

      <AccountPerformance status={status} navigate={navigate} />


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
        <div className="space-y-2 text-xs">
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


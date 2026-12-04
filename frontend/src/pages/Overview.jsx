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
        orders: permission.label,
        ordersTone: permission.effective ? 'warning' : 'neutral',
        balance: brokerAccount ? money(brokerAccount.balance, brokerAccount.currency) : '—',
        equity: brokerAccount ? money(brokerAccount.equity, brokerAccount.currency) : '—',
        detail: health.detail || '',
      };
    };

    const liveRow = (name) => ({
      key: `${name}_live`,
      label: `${BROKER_DISPLAY_NAMES[name]} live`,
      scope: `${execution.environment || 'demo'} environment · locked by policy`,
      stateLabel: liveAuthorised ? 'AUTHORISED' : 'LOCKED',
      tone: 'danger',
      verified: false,
      verifyLabel: '',
      orders: 'REFUSED',
      ordersTone: 'neutral',
      balance: '—',
      equity: '—',
      detail: liveAuthorised
        ? `${BROKER_DISPLAY_NAMES[name]} live is authorised by configuration, but this build still cannot place a live order.`
        : `No live ${BROKER_DISPLAY_NAMES[name]} order can be placed: this build has no live execution path and the adapter refuses a live account.`,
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
              Every account this deployment can reach, and what each one may do. A broker row shows only money the
              broker reported: an adapter that is not connected shows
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
          <table className="w-full text-xs text-left">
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
                    <div className="text-[10px] text-zinc-500 font-mono">{row.scope}</div>
                  </td>
                  <td className="py-2 px-2">
                    <Badge variant={row.tone}>{row.stateLabel}</Badge>
                    {row.verifyLabel ? (
                      <div
                        className={`text-[10px] font-mono mt-0.5 ${row.verified ? 'text-emerald-400/80' : 'text-zinc-500'}`}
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
          <h2 className="text-sm font-semibold">System health</h2>
          <Badge variant={status?.database?.ok ? 'success' : 'danger'}>
            {status?.database?.ok ? 'DATABASE OK' : 'DATABASE DOWN'}
          </Badge>
        </div>
        <div className="space-y-2 text-xs">
          {[
            { name: 'Database', value: status?.database?.detail, ok: status?.database?.ok },
            { name: 'Market data', value: `${status?.market_data?.provider?.name || '—'} · ${status?.market_data?.synthetic ? 'SIMULATED' : 'live'}`, ok: status?.market_data?.fresh || status?.market_data?.synthetic },
            { name: 'Bar freshness', value: `${relativeAge(status?.market_data?.age_minutes)} (limit ${status?.market_data?.max_age_minutes ?? '—'}m)`, ok: status?.market_data?.fresh },
            { name: 'Kill switch', value: status?.kill_switch?.halted ? `ENGAGED · ${status.kill_switch.reason}` : 'released', ok: status?.kill_switch?.available !== false && !status?.kill_switch?.halted },
            { name: 'API authentication', value: status?.security?.api_auth_enabled ? 'required' : 'disabled (local dev)', ok: status?.security?.api_auth_enabled },
            { name: 'Notifications', value: status?.notifications?.channel || 'none', ok: status?.notifications?.enabled },
          ].map((row) => (
            <div key={row.name} className="flex items-center justify-between py-1.5 px-2.5 rounded bg-[#0B0D12] border border-[#1B1F2C]">
              <span className="text-zinc-300">{row.name}</span>
              <span className="flex items-center gap-2">
                <span className="text-zinc-400 font-mono text-[11px]">{row.value ?? '—'}</span>
                <Badge variant={row.ok ? 'success' : 'warning'}>{row.ok ? 'ok' : 'check'}</Badge>
              </span>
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
              <div className="text-[11px] text-zinc-500 mt-1 font-mono">
                {titleCase(signal.strategy)} · {signal.data_source}
              </div>
            </div>
          ))}
          {!signals.data?.signals?.length ? (
            <div className="text-zinc-500 col-span-full py-4 text-center">
              No signals have been evaluated yet. Run a scan from the Signals page.
            </div>
          ) : null}
        </div>
      </Card>
    </div>
  );
}


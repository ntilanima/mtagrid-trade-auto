/** Overview: one screen for the paper account plus the server's own health. */
import { useMemo } from 'react';
import { Activity, Lock, RefreshCw, ShieldCheck } from 'lucide-react';
import { EquityArea, SignedBars } from '../components/charts.jsx';
import { Badge, Button, Callout, Card, ErrorNote, Loading, SectionHeader, StatTile } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import {
  BROKER_DISPLAY_NAMES,
  ROUTABLE_BROKERS,
  brokerStateLabel,
  brokerStateTone,
  describeBrokerPermission,
  routingLabel,
} from '../lib/brokers.js';
import { useApi } from '../lib/hooks.js';
import { money, pct, ratioMetric, relativeAge, signedMoney, titleCase } from '../lib/format.js';

export default function Overview({ status, refreshStatus, navigate, notify }) {
  const account = useApi(() => endpoints.paperAccount(), []);
  const positions = useApi(() => endpoints.paperPositions(), []);
  const trades = useApi(() => endpoints.paperTrades(250), []);
  const signals = useApi(() => endpoints.signals(8), []);
  const performance = useApi(() => endpoints.paperPerformance(), []);
  //: The broker verdicts are not derivable from the paper account: an adapter
  //: can be connected, unreachable or on the wrong account, and only these two
  //: endpoints know which. They are polled, so a bridge that dies mid-session
  //: shows up here instead of only on the Broker Connections page.
  const brokerHealth = useApi(() => endpoints.brokerHealth(), [], { pollMs: 20000 });
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });

  const paper = account.data;
  const metrics = performance.data?.metrics || {};
  const closed = trades.data?.trades || [];

  //: Ratios need trades before they mean anything. ``compute_metrics`` returns
  //: 0.0 for win rate and drawdown on an empty ledger, which the tiles rendered
  //: as a measured "0.00%" beside a profit factor of "—".
  const totalTrades = Number(metrics.total_trades ?? closed.length ?? 0);
  const winRate = ratioMetric(metrics.win_rate_pct, totalTrades);
  const profitFactor = ratioMetric(metrics.profit_factor, totalTrades);
  const maxDrawdown = ratioMetric(metrics.max_drawdown_pct, totalTrades);

  const execution = status?.execution || {};
  const routing = execution.routing || brokerHealth.data?.routing || null;
  const dualExecution = Boolean(execution.dual_execution);

  /**
   * One row per account this deployment can reach: MT5 demo, cTrader demo,
   * paper and live. Nothing is inferred — a broker that is not connected
   * reports no money, and the live row is a refusal, not a balance.
   */
  const accountRows = useMemo(() => {
    const healthBrokers = brokerHealth.data?.brokers || {};
    const snapshots = Object.fromEntries(
      (autotrader.data?.brokers || []).map((item) => [item.name, item])
    );

    const rows = ROUTABLE_BROKERS.map((name) => {
      const health = healthBrokers[name] || {};
      const snapshot = snapshots[name] || {};
      const brokerAccount = snapshot.account || null;
      const state = health.state || (brokerHealth.error ? 'unavailable' : 'unknown');
      const permission = describeBrokerPermission(
        execution.brokers?.[name] || autotrader.data?.broker_permissions?.[name]
      );
      return {
        key: name,
        label: BROKER_DISPLAY_NAMES[name],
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
    });

    rows.push({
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
    });

    const liveAuthorised = Boolean(status?.live_trading?.authorised);
    rows.push({
      key: 'live',
      label: 'Live account',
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
        ? 'This build cannot place a live order; the adapters refuse a live account regardless of the setting.'
        : 'No live order can be placed: this build has no live execution path and the adapters refuse a live account.',
    });
    return rows;
  }, [status, brokerHealth.data, brokerHealth.error, autotrader.data, paper]);

  const equitySeries = useMemo(() => {
    if (!paper) return [];
    const start = Number(paper.starting_balance) || 0;
    const ordered = [...closed].sort((a, b) => new Date(a.closed_at) - new Date(b.closed_at));
    let running = start;
    const points = [{ label: 'start', equity: Number(start.toFixed(2)) }];
    ordered.forEach((trade) => {
      running += Number(trade.pnl) || 0;
      points.push({ label: new Date(trade.closed_at).toISOString().slice(5, 10), equity: Number(running.toFixed(2)) });
    });
    points.push({ label: 'now', equity: Number(Number(paper.equity).toFixed(2)) });
    return points;
  }, [closed, paper]);

  const dailyPnl = useMemo(() => {
    const buckets = new Map();
    closed.forEach((trade) => {
      const key = new Date(trade.closed_at).toISOString().slice(0, 10);
      buckets.set(key, (buckets.get(key) || 0) + Number(trade.pnl || 0));
    });
    return [...buckets.entries()]
      .sort((a, b) => a[0].localeCompare(b[0]))
      .slice(-8)
      .map(([label, value]) => ({ label: label.slice(5), value: Number(value.toFixed(2)) }));
  }, [closed]);

  const loading = account.loading && positions.loading && trades.loading;
  if (loading) return <Loading />;

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Overview"
        subtitle="Paper account, risk consumption and subsystem health. All values come from the running API."
        badge={status ? <Badge variant="success">LIVE FROM API</Badge> : <Badge variant="warning">AWAITING API</Badge>}
        right={
          <Button
            onClick={() => {
              [account, positions, trades, signals, performance, brokerHealth, autotrader].forEach((item) =>
                item.refresh()
              );
              refreshStatus();
              notify('Refreshed account, positions, trades, brokers and status');
            }}
          >
            <RefreshCw className="w-3.5 h-3.5" /> Refresh all
          </Button>
        }
      />

      <ErrorNote error={account.error || positions.error || trades.error} />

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
                    <div className="font-semibold flex items-center gap-1.5">
                      {row.key === 'live' ? <Lock className="w-3 h-3 text-rose-300" /> : null}
                      {row.label}
                    </div>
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

      {paper ? (
        <>
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Paper account</h2>
              <p className="text-xs text-zinc-400 max-w-2xl">
                Simulated fills in {paper.currency}, settled by the internal ledger. No broker balance is mixed in:
                those are reported in <span className="font-mono">Trading accounts</span> above, and this block never
                adds them together.
              </p>
            </div>
            <Badge variant="warning">SIMULATED · NOT A BROKER ACCOUNT</Badge>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-8 gap-2.5">
            <StatTile label="Paper balance" value={money(paper.balance, paper.currency)} sub={paper.currency} />
            <StatTile label="Paper equity" value={money(paper.equity, paper.currency)} tone="accent" />
            <StatTile label="Open risk" value={money(paper.open_risk, paper.currency)} sub={`${paper.open_positions} position(s)`} />
            <StatTile label="Risk / trade" value={money(paper.risk_budget_per_trade, paper.currency)} sub={`${paper.risk_per_trade_pct ?? status?.risk_policy?.risk_per_trade_pct ?? '—'}% of equity`} />
            <StatTile label="Closed trades" value={metrics.total_trades ?? closed.length} />
            <StatTile
              label="Win rate"
              value={winRate != null ? pct(winRate) : '—'}
              sub={winRate == null ? 'no closed trades' : undefined}
              tone={winRate == null ? 'neutral' : 'accent'}
            />
            <StatTile
              label="Profit factor"
              value={profitFactor != null ? profitFactor : '—'}
              sub={profitFactor == null ? 'no closed trades' : undefined}
              tone={profitFactor == null ? 'neutral' : profitFactor >= 1 ? 'positive' : 'negative'}
            />
            <StatTile
              label="Max drawdown"
              value={maxDrawdown != null ? pct(maxDrawdown) : '—'}
              sub={maxDrawdown == null ? 'no closed trades' : undefined}
              tone={maxDrawdown == null ? 'neutral' : 'warning'}
            />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            <Card className="lg:col-span-6 p-4">
              <div className="flex items-center justify-between mb-2">
                <div>
                  <h2 className="text-sm font-semibold">Paper equity curve</h2>
                  <p className="text-xs text-zinc-400">Reconstructed from closed paper trades — not a backtest.</p>
                </div>
                <Badge variant="purple">PAPER</Badge>
              </div>
              <EquityArea data={equitySeries} height={210} />
            </Card>

            <Card className="lg:col-span-3 p-4">
              <h2 className="text-sm font-semibold mb-1">Daily realised P&amp;L</h2>
              <p className="text-xs text-zinc-400 mb-2">Grouped by close date (UTC).</p>
              <SignedBars data={dailyPnl} height={200} />
            </Card>

            <Card className="lg:col-span-3 p-4 flex flex-col justify-between">
              <div>
                <h2 className="text-sm font-semibold mb-2">Risk consumption</h2>
                <div className="space-y-3 text-xs">
                  <div>
                    <div className="flex justify-between mb-1">
                      <span className="text-zinc-400">Open risk / budget</span>
                      <span className="font-mono">
                        {money(paper.open_risk, paper.currency)} / {money(paper.equity * 0.01, paper.currency)}
                      </span>
                    </div>
                    <div className="h-2 bg-[#0B0D12] rounded-full overflow-hidden border border-[#1E2230]">
                      <div
                        className="h-full bg-amber-400"
                        style={{
                          width: `${Math.min(100, Math.max(2, (Number(paper.open_risk) / Math.max(1, Number(paper.equity) * 0.01)) * 100))}%`,
                        }}
                      />
                    </div>
                    <p className="text-[11px] text-zinc-500 mt-1">Bar compares open risk with the 1% open-risk ceiling.</p>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-zinc-400">Kill switch</span>
                    <Badge variant={status?.kill_switch?.halted ? 'danger' : 'success'}>
                      {status?.kill_switch?.halted ? 'ENGAGED' : 'RELEASED'}
                    </Badge>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-zinc-400">Week realised</span>
                    <span className="font-mono">{signedMoney(status?.paper?.week_realised_pnl ?? 0, paper.currency)}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-zinc-400">Loss streak</span>
                    <span className="font-mono">{status?.paper?.consecutive_losses ?? '—'}</span>
                  </div>
                </div>
              </div>
              <Button variant="secondary" className="mt-3" onClick={() => navigate('risk')}>
                <ShieldCheck className="w-3.5 h-3.5" /> Open risk centre
              </Button>
            </Card>
          </div>
        </>
      ) : (
        <Callout tone="warning" title="Paper account unavailable">
          The API did not return an account summary. Nothing is being shown as zero.
        </Callout>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-7 p-4">
          <div className="flex items-center justify-between mb-3">
            <div>
              <h2 className="text-sm font-semibold">Open positions</h2>
              <p className="text-xs text-zinc-400">Simulated fills only; no broker order exists for them.</p>
            </div>
            <Button variant="secondary" onClick={() => navigate('terminal')}>Open terminal</Button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="py-2 pr-3">Symbol</th>
                  <th className="py-2 px-2">Side</th>
                  <th className="py-2 px-2">Lots</th>
                  <th className="py-2 px-2">Entry</th>
                  <th className="py-2 px-2">Mark</th>
                  <th className="py-2 px-2">Unrealised</th>
                  <th className="py-2 pl-2 text-right">Risk</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#181C28] font-mono">
                {(positions.data?.open_positions || []).map((position) => (
                  <tr key={position.id} className="hover:bg-[#151822]">
                    <td className="py-2 pr-3 font-sans font-semibold">{position.symbol}</td>
                    <td className={`py-2 px-2 ${position.direction === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>{position.direction}</td>
                    <td className="py-2 px-2">{position.lots}</td>
                    <td className="py-2 px-2">{position.entry_price}</td>
                    <td className="py-2 px-2">{position.mark_price ?? '—'}</td>
                    <td className={`py-2 px-2 ${position.unrealised_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                      {signedMoney(position.unrealised_pnl, paper?.currency)}
                    </td>
                    <td className="py-2 pl-2 text-right">{money(position.risk_amount, paper?.currency)}</td>
                  </tr>
                ))}
                {!positions.data?.open_positions?.length ? (
                  <tr>
                    <td colSpan="7" className="py-6 text-center text-zinc-500 font-sans">
                      No open paper positions.
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </Card>

        <Card className="lg:col-span-5 p-4">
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

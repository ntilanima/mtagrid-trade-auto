/**
 * Account-scoped performance.
 *
 * One switcher, one panel per account: the internal paper ledger, the MT5
 * account and the cTrader account. The panels are separate on purpose — a
 * paper balance and a broker balance are different money, and a single blended
 * "portfolio" figure would be a number that exists nowhere.
 *
 * Broker money is never reconstructed: it is what the adapter reported, or
 * what the ledger recorded for a position this application closed. An account
 * with no session shows em dashes, and a ratio with no sample shows one too.
 */
import { useMemo, useState } from 'react';
import { Lock, RefreshCw, ShieldCheck } from 'lucide-react';
import { EquityArea, SignedBars } from './charts.jsx';
import { Badge, Button, Callout, Card, ErrorNote, Loading, StatTile } from './ui.jsx';
import { endpoints } from '../lib/api.js';
import { BROKER_DISPLAY_NAMES, brokerStateLabel, brokerStateTone } from '../lib/brokers.js';
import { useApi } from '../lib/hooks.js';
import { money, pct, ratioMetric, signedMoney } from '../lib/format.js';

//: Every account the console can show, in the same order the API returns.
//: The id matches ``/api/autotrader/performance`` scope ids: ``paper`` and
//: ``<broker>_<environment>``. Live scopes are listed rather than hidden: an
//: account that cannot be reached should say so, not disappear.
const SCOPES = [
  { id: 'paper', label: 'Paper', kind: 'paper' },
  { id: 'ctrader_demo', label: 'cTrader demo', kind: 'broker', broker: 'ctrader', environment: 'demo' },
  { id: 'ctrader_live', label: 'cTrader live', kind: 'broker', broker: 'ctrader', environment: 'live' },
  { id: 'mt5_demo', label: 'MT5 demo', kind: 'broker', broker: 'mt5', environment: 'demo' },
  { id: 'mt5_live', label: 'MT5 live', kind: 'broker', broker: 'mt5', environment: 'live' },
];

const LIVE_NOTE =
  'A live account is not reachable from this build: the execution layer is demo-only and every adapter refuses a live account, so there is no live balance or live performance to show.';

function PanelHeader({ title, subtitle, badges, right }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <h2 className="text-sm font-semibold">{title}</h2>
        <p className="text-xs text-zinc-400 max-w-2xl">{subtitle}</p>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        {badges}
        {right}
      </div>
    </div>
  );
}

function PaperPanel({ status, navigate }) {
  const account = useApi(() => endpoints.paperAccount(), [], { pollMs: 20000 });
  const positions = useApi(() => endpoints.paperPositions(), [], { pollMs: 20000 });
  const trades = useApi(() => endpoints.paperTrades(250), [], { pollMs: 20000 });
  const performance = useApi(() => endpoints.paperPerformance(), [], { pollMs: 20000 });

  const paper = account.data;
  const metrics = performance.data?.metrics || {};
  const closed = trades.data?.trades || [];

  //: Ratios need trades before they mean anything: compute_metrics() answers
  //: 0.0 for win rate and drawdown on an empty ledger.
  const totalTrades = Number(metrics.total_trades ?? closed.length ?? 0);
  const winRate = ratioMetric(metrics.win_rate_pct, totalTrades);
  const profitFactor = ratioMetric(metrics.profit_factor, totalTrades);
  const maxDrawdown = ratioMetric(metrics.max_drawdown_pct, totalTrades);

  const equitySeries = useMemo(() => {
    if (!paper) return [];
    const start = Number(paper.starting_balance) || 0;
    const ordered = [...closed].sort((a, b) => new Date(a.closed_at) - new Date(b.closed_at));
    let running = start;
    const points = [{ label: 'start', equity: Number(start.toFixed(2)) }];
    ordered.forEach((trade) => {
      running += Number(trade.pnl) || 0;
      points.push({
        label: new Date(trade.closed_at).toISOString().slice(5, 10),
        equity: Number(running.toFixed(2)),
      });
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

  const openPositions = positions.data?.open_positions || [];

  if (account.loading && !paper) return <Loading />;

  return (
    <div className="space-y-4">
      <PanelHeader
        title="Paper account"
        subtitle={`Simulated fills in ${paper?.currency || 'USD'}, settled by the internal ledger. No broker balance is mixed in and nothing here is a broker figure.`}
        badges={<Badge variant="warning">SIMULATED · NOT A BROKER ACCOUNT</Badge>}
      />
      <ErrorNote error={account.error || positions.error || trades.error || performance.error} />

      {paper ? (
        <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-8 gap-2.5">
          <StatTile label="Paper balance" value={money(paper.balance, paper.currency)} sub={paper.currency} />
          <StatTile label="Paper equity" value={money(paper.equity, paper.currency)} tone="accent" />
          <StatTile label="Open risk" value={money(paper.open_risk, paper.currency)} sub={`${paper.open_positions} position(s)`} />
          <StatTile
            label="Risk / trade"
            value={money(paper.risk_budget_per_trade, paper.currency)}
            sub={`${paper.risk_per_trade_pct ?? status?.risk_policy?.risk_per_trade_pct ?? '—'}% of equity`}
          />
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
      ) : (
        <Callout tone="warning" title="Paper account unavailable">
          The API did not return an account summary. Nothing is being shown as zero.
        </Callout>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-6 p-4">
          <div className="flex items-center justify-between mb-2">
            <div>
              <h2 className="text-sm font-semibold">Paper equity curve</h2>
              <p className="text-xs text-zinc-400">Reconstructed from closed paper trades — not a backtest.</p>
            </div>
            <Badge variant="purple">PAPER</Badge>
          </div>
          <EquityArea data={equitySeries} height={210} label="Paper equity, reconstructed from closed paper trades" />
        </Card>

        <Card className="lg:col-span-3 p-4">
          <h2 className="text-sm font-semibold mb-1">Daily realised P&amp;L</h2>
          <p className="text-xs text-zinc-400 mb-2">Grouped by close date (UTC).</p>
          <SignedBars data={dailyPnl} height={200} label="Daily realised paper P&L by close date" />
        </Card>

        <Card className="lg:col-span-3 p-4 flex flex-col justify-between">
          <div>
            <h2 className="text-sm font-semibold mb-2">Risk consumption</h2>
            <div className="space-y-3 text-xs">
              <div>
                <div className="flex justify-between mb-1">
                  <span className="text-zinc-400">Open risk / budget</span>
                  <span className="font-mono">
                    {money(paper?.open_risk, paper?.currency)} / {money((paper?.equity || 0) * 0.01, paper?.currency)}
                  </span>
                </div>
                <div className="h-2 bg-[#0B0D12] rounded-full overflow-hidden border border-[#1E2230]">
                  <div
                    className="h-full bg-amber-400"
                    style={{
                      width: `${Math.min(100, Math.max(2, (Number(paper?.open_risk || 0) / Math.max(1, Number(paper?.equity || 0) * 0.01)) * 100))}%`,
                    }}
                  />
                </div>
                <p className="text-[11px] text-muted mt-1">Bar compares open risk with the 1% open-risk ceiling.</p>
              </div>
              <div className="flex justify-between">
                <span className="text-zinc-400">Kill switch</span>
                <Badge variant={status?.kill_switch?.halted ? 'danger' : 'success'}>
                  {status?.kill_switch?.halted ? 'ENGAGED' : 'RELEASED'}
                </Badge>
              </div>
              <div className="flex justify-between">
                <span className="text-zinc-400">Week realised</span>
                <span className="font-mono">{signedMoney(status?.paper?.week_realised_pnl ?? 0, paper?.currency)}</span>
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

      <Card className="p-4">
        <div className="flex items-center justify-between mb-3">
          <div>
            <h2 className="text-sm font-semibold">Open paper positions</h2>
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
              {openPositions.map((position) => (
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
              {!openPositions.length ? (
                <tr>
                  <td colSpan="7" className="py-6 text-center text-muted font-sans">
                    No open paper positions.
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}


/**
 * Why a scope cannot be shown, in place of numbers — not in place of the panel.
 *
 * The same tiles and charts render below with em dashes, so a live account is
 * structurally present and visibly empty rather than silently missing. What is
 * offered here is the ledger check: the live scope reads only rows recorded in
 * live mode, which is how we know the split is real rather than cosmetic.
 */
function LockedNotice({ scope }) {
  const realised = scope?.realised || {};
  const environment = scope?.environment || 'live';
  const count = realised.closed_positions ?? 0;
  return (
    <Card className="p-4 space-y-2 border-rose-500/30 bg-rose-500/5">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge variant="danger">
          <Lock className="w-3 h-3" /> {String(scope?.reason || 'LOCKED').replace(/_/g, ' ')}
        </Badge>
        <h3 className="text-xs font-semibold text-rose-100">
          No {environment} account is reachable, so every figure below is unknown rather than zero.
        </h3>
      </div>
      <ul className="text-[11px] text-zinc-400 space-y-1 list-decimal list-inside">
        <li>
          <span className="font-mono">EXECUTION_ENVIRONMENT=live</span> and{' '}
          <span className="font-mono">LIVE_TRADING_ACKNOWLEDGEMENT</span> set to the exact documented
          phrase.
        </li>
        <li>
          A live-capable adapter for this broker: a logged-in live terminal for MT5, or a live cTrader
          account with the orders scope approved.
        </li>
        <li>
          A code change. This build refuses a live account at the adapter, and the risk limits the gate
          enforces are demo-tuned.
        </li>
      </ul>
      <p className="text-[11px] text-muted">
        Ledger check: this scope reads only rows recorded in{' '}
        <span className="font-mono">{environment}</span> mode, which is why it holds {count} closed
        position{count === 1 ? '' : 's'}. A demo result can never appear here.
      </p>
      <p className="text-[11px] text-muted">{LIVE_NOTE}</p>
    </Card>
  );
}

/**
 * One broker account.
 *
 * ``scope`` is one entry from ``/api/autotrader/performance.accounts``: the
 * adapter's own account snapshot for this environment plus the ledger's
 * realised history for it. Neither is reconstructed, and when there is no
 * session in this environment the money columns say so instead of showing the
 * last number seen.
 */
function BrokerPanel({ scope, health, status }) {
  const name = scope?.broker || 'mt5';
  const environment = scope?.environment || 'demo';
  const account = scope?.account || null;
  const realised = scope?.realised || {};
  const risk = scope?.risk || {};
  const daily = risk.daily || {};
  const drawdown = risk.drawdown || {};
  const connected = Boolean(scope?.connected);
  const currency = account?.currency;
  const openPositions = scope?.open_positions || [];
  const openRisk = scope?.open_risk;
  //: A scope that cannot be reached keeps the full layout: the tiles are the
  //: same and every value is unknown. A shorter panel would read as "no such
  //: account", and a zeroed one as "flat and unprofitable".
  const locked = scope?.available === false;
  const equitySeries = scope?.equity_series || [];
  const sample = Number(realised.reported_positions || 0);

  const winRate = ratioMetric(realised.win_rate_pct, sample);
  const profitFactor = ratioMetric(realised.profit_factor, sample);
  const maxDrawdown = ratioMetric(realised.max_drawdown, sample);
  const maxDrawdownPct = ratioMetric(realised.max_drawdown_pct, sample);
  const curve = (realised.curve || []).map((point) => ({
    label: point.label,
    equity: point.value,
  }));
  const dailyBars = (realised.daily || []).map((row) => ({
    label: row.label,
    value: row.value,
  }));

  const noSession = connected
    ? undefined
    : locked
      ? 'no live session'
      : 'adapter not connected';
  const state = health?.state || (scope ? 'disconnected' : 'unknown');

  return (
    <div className="space-y-4">
      <PanelHeader
        title={`${scope?.label || BROKER_DISPLAY_NAMES[name]} account`}
        subtitle={
          locked
            ? `The ${environment} scope is part of the account model, so the full panel renders — with everything unknown. No balance, equity or performance is invented for an account this build cannot reach.`
            : connected
              ? 'Balance, equity and positions come from the adapter. Realised money comes from the execution ledger, using the amounts the broker reported for positions this application closed.'
              : 'No broker session is open, so balance, equity and positions are unknown. The realised history below is still real: it is read from the ledger, which outlives the session.'
        }
        badges={
          <>
            <Badge variant={brokerStateTone(state)}>{brokerStateLabel(state)}</Badge>
            {account?.account ? (
              <Badge variant="neutral" title="The account these figures belong to">
                {account.account}
              </Badge>
            ) : null}
            <Badge variant={environment === 'live' ? 'danger' : 'neutral'}>
              {environment.toUpperCase()}
            </Badge>
            <Badge variant={scope?.routed ? 'warning' : 'neutral'}>
              {scope?.routed ? 'ROUTED' : 'NOT ROUTED'}
            </Badge>
            <Badge variant="danger">
              <Lock className="w-3 h-3" /> LIVE LOCKED
            </Badge>
          </>
        }
      />

      {locked ? <LockedNotice scope={scope} /> : null}

      {health?.detail ? <p className="text-[11px] text-zinc-400">{health.detail}</p> : null}

      <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-9 gap-2.5">
        <StatTile
          label="Balance"
          value={account ? money(account.balance, currency) : '—'}
          sub={account ? currency : noSession}
        />
        <StatTile
          label="Equity"
          value={account ? money(account.equity, currency) : '—'}
          sub={account ? currency : noSession}
          tone="accent"
        />
        <StatTile
          label="Free margin"
          value={account ? money(account.margin_available, currency) : '—'}
          sub={account ? undefined : noSession}
        />
        <StatTile
          label="Open risk"
          value={connected && openRisk ? money(openRisk.amount, currency) : '—'}
          sub={locked ? 'no live session' : `${openPositions.length} position(s)`}
        />
        <StatTile
          label="Realised today"
          value={daily.known ? money(daily.realised_pnl, currency) : '—'}
          sub={daily.known ? `limit ${money(daily.limit, currency)}` : 'no reconciled baseline'}
          tone={daily.known && daily.realised_pnl < 0 ? 'negative' : 'neutral'}
        />
        {/* A locked scope cannot know how many live trades exist: zero rows in
            this ledger means "none recorded here", not "the account never
            traded", so the count is unknown rather than 0. */}
        <StatTile
          label="Closed trades"
          value={locked ? '—' : realised.closed_positions ?? 0}
          sub={locked ? 'no live session' : undefined}
        />
        <StatTile
          label="Win rate"
          value={winRate != null ? pct(winRate) : '—'}
          sub={winRate == null ? 'nothing reported yet' : undefined}
          tone={winRate == null ? 'neutral' : 'accent'}
        />
        <StatTile
          label="Profit factor"
          value={profitFactor != null ? profitFactor : '—'}
          sub={profitFactor == null ? 'no realised loss' : undefined}
          tone={profitFactor == null ? 'neutral' : profitFactor >= 1 ? 'positive' : 'negative'}
        />
        <StatTile
          label="Max drawdown"
          value={maxDrawdown != null ? money(maxDrawdown, currency) : '—'}
          sub={maxDrawdownPct != null ? `${pct(maxDrawdownPct)} of opening balance` : 'realised peak-to-trough'}
          tone={maxDrawdown == null ? 'neutral' : 'warning'}
        />
      </div>


      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-6 p-4">
          <div className="flex items-center justify-between mb-2">
            <div>
              <h2 className="text-sm font-semibold">Equity curve</h2>
              <p className="text-xs text-zinc-400">
                Recorded readings, one per reconciliation — the equity the broker published at that
                moment. Not reconstructed from trades, because a deposit or a deal placed in the
                terminal moves equity without leaving a ledger row.
              </p>
            </div>
            <Badge variant="neutral">{String(environment).toUpperCase()}</Badge>
          </div>
          {equitySeries.length ? (
            <EquityArea
              data={equitySeries}
              height={200}
              colour="#34D399"
              label={`Equity the ${name} ${environment} broker published at each reconciliation`}
            />
          ) : (
            <div className="h-48 grid place-items-center text-xs text-muted text-center px-4">
              {locked
                ? 'No live session, so no equity can be recorded for this scope.'
                : 'No equity readings recorded yet. One is written per reconciliation, so the curve starts filling the next time the engine syncs this account.'}
            </div>
          )}
        </Card>

        <Card className="lg:col-span-6 p-4">
          <div className="flex items-center justify-between mb-2">
            <div>
              <h2 className="text-sm font-semibold">Cumulative realised P&amp;L</h2>
              <p className="text-xs text-zinc-400">
                Ledger records only, in close order: the money the broker reported for positions this
                application closed.
              </p>
            </div>
            <Badge variant="neutral">{String(name).toUpperCase()}</Badge>
          </div>
          {curve.length ? (
            <EquityArea
              data={curve}
              height={200}
              colour="#38BDF8"
              label={`Cumulative realised P&L for ${name} ${environment}, from ledger records`}
            />
          ) : (
            <div className="h-48 grid place-items-center text-xs text-muted text-center px-4">
              {locked
                ? 'No live session, so there is no realised history for this scope.'
                : 'No closed position with a broker-reported result yet, so there is nothing to plot.'}
            </div>
          )}
        </Card>

        <Card className="lg:col-span-12 p-4">
          <h2 className="text-sm font-semibold mb-1">Realised P&amp;L by close date</h2>
          <p className="text-xs text-zinc-400 mb-2">Grouped by close date (UTC), from the ledger.</p>
          {dailyBars.length ? (
            <SignedBars
              data={dailyBars}
              height={160}
              label={`Realised P&L by close date for ${name} ${environment}`}
            />
          ) : (
            <div className="h-40 grid place-items-center text-xs text-muted text-center px-4">
              {locked
                ? 'No live session, so no daily realised P&L exists for this scope.'
                : 'No realised P&L to chart: no closed position has a broker-reported result.'}
            </div>
          )}
        </Card>
      </div>

      <Card className="p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <h2 className="text-sm font-semibold">Open positions at the broker</h2>
            <p className="text-xs text-zinc-400">
              As the adapter reports them. A position without a stop is flagged, not assumed safe.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {drawdown.known ? (
              <Badge variant={drawdown.pct >= (status?.risk_policy?.max_drawdown_pct || 100) ? 'danger' : 'neutral'}>
                EQUITY DRAWDOWN {pct(drawdown.pct)}
              </Badge>
            ) : (
              <Badge variant="neutral">DRAWDOWN UNKNOWN</Badge>
            )}
            {openRisk && !openRisk.complete ? (
              <Badge variant="danger">
                {openRisk.unprotected.length + openRisk.unpriced.length} UNPRICED/UNPROTECTED
              </Badge>
            ) : null}
          </div>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
              <tr>
                <th className="py-2 pr-3">Symbol</th>
                <th className="py-2 px-2">Side</th>
                <th className="py-2 px-2">Lots</th>
                <th className="py-2 px-2">Entry</th>
                <th className="py-2 px-2">Stop</th>
                <th className="py-2 px-2">Target</th>
                <th className="py-2 pl-2 text-right">Unrealised</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#181C28] font-mono">
              {openPositions.map((position) => (
                <tr key={position.position_id} className="hover:bg-[#151822]">
                  <td className="py-2 pr-3 font-sans font-semibold">{position.symbol}</td>
                  <td className={`py-2 px-2 ${position.side === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>{position.side}</td>
                  <td className="py-2 px-2">{position.volume}</td>
                  <td className="py-2 px-2">{position.entry_price}</td>
                  <td className={`py-2 px-2 ${position.protected ? '' : 'text-rose-400 font-semibold'}`}>
                    {position.stop_price ?? 'NONE'}
                  </td>
                  <td className="py-2 px-2">{position.target_price ?? '—'}</td>
                  <td className={`py-2 pl-2 text-right ${position.unrealised_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                    {signedMoney(position.unrealised_pnl, currency)}
                  </td>
                </tr>
              ))}
              {!openPositions.length ? (
                <tr>
                  <td colSpan="7" className="py-6 text-center text-muted font-sans">
                    {locked
                      ? 'No live session, so no positions can be read.'
                      : connected
                        ? 'No open positions at this broker.'
                        : 'No broker session, so no positions can be read.'}
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="space-y-1.5">
        {realised.note ? <p className="text-[11px] text-muted">{realised.note}</p> : null}
        {Number(realised.unreported_positions || 0) > 0 ? (
          <p className="text-[11px] text-amber-200/85">
            {realised.unreported_positions} closed position
            {realised.unreported_positions === 1 ? ' has' : 's have'} no broker-reported result.{' '}
            {realised.unreported_positions === 1 ? 'It is' : 'They are'} excluded from every figure
            above rather than counted as zero.
          </p>
        ) : null}
        {Number(realised.costs_incomplete || 0) > 0 ? (
          <p className="text-[11px] text-amber-200/85">
            {realised.costs_incomplete} position{realised.costs_incomplete === 1 ? ' is' : 's are'} missing a
            reported commission or swap, so {realised.costs_incomplete === 1 ? 'its' : 'their'} net is profit only.
          </p>
        ) : null}
        {!connected && !locked ? (
          <p className="text-[11px] text-muted">{LIVE_NOTE}</p>
        ) : null}
      </div>
    </div>
  );
}


/**
 * The account switcher.
 *
 * Only one account is shown at a time and there is no "all accounts" tab: a
 * paper balance and a broker balance are not the same currency of truth, so a
 * combined figure would be a number that exists nowhere.
 */
export default function AccountPerformance({ status, navigate }) {
  const [scope, setScope] = useState('paper');
  const [tick, setTick] = useState(0);
  const brokerPerformance = useApi(() => endpoints.autotraderPerformance(), [], {
    pollMs: 20000,
  });
  const health = useApi(() => endpoints.brokerHealth(), [], { pollMs: 30000 });

  const active = SCOPES.find((item) => item.id === scope) || SCOPES[0];

  const refreshAll = () => {
    brokerPerformance.refresh();
    health.refresh();
    // Remounting the paper panel re-reads the paper endpoints it owns.
    setTick((value) => value + 1);
  };

  let panel;
  if (active.kind === 'paper') {
    panel = <PaperPanel key={`paper-${tick}`} status={status} navigate={navigate} />;
  } else if (brokerPerformance.error && !brokerPerformance.data) {
    panel = <ErrorNote error={brokerPerformance.error} onRetry={refreshAll} />;
  } else if (brokerPerformance.loading && !brokerPerformance.data) {
    panel = <Loading />;
  } else {
    // The static SCOPES entry supplies the identity; the API supplies the
    // state. Merging keeps the tab correct even before the first response.
    const remote = brokerPerformance.data?.accounts?.[active.id] || {};
    panel = (
      <BrokerPanel
        scope={{ ...active, ...remote }}
        health={health.data?.brokers?.[active.broker]}
        status={status}
      />
    );
  }

  return (
    <div className="space-y-4">
      <Card className="p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] uppercase tracking-wider text-zinc-400 mr-1">Account</span>
            {SCOPES.map((item) => {
              const selected = item.id === active.id;
              // A dot marks the account this process actually holds a *broker*
              // session on. Paper is always available, so it never gets one —
              // the dot would then mean nothing.
              const sessionActive =
                item.kind === 'broker' &&
                Boolean(brokerPerformance.data?.accounts?.[item.id]?.active);
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setScope(item.id)}
                  aria-pressed={selected}
                  className={`px-2.5 py-1 rounded-md text-xs border transition-colors inline-flex items-center gap-1.5 ${
                    selected
                      ? 'bg-violet-500/15 text-violet-200 border-violet-500/40'
                      : 'bg-[#0B0D12] text-zinc-400 border-[#24293B] hover:text-zinc-200'
                  }`}
                >
                  {sessionActive ? (
                    <span
                      className="w-1.5 h-1.5 rounded-full bg-emerald-400"
                      title="This process holds a session on this account"
                    />
                  ) : null}
                  {item.label}
                </button>
              );
            })}
          </div>
          <div className="flex items-center gap-1.5">
            <Badge variant="neutral">ONE ACCOUNT AT A TIME</Badge>
            <Button variant="secondary" onClick={refreshAll} disabled={brokerPerformance.loading}>
              <RefreshCw className={`w-3 h-3 ${brokerPerformance.loading ? 'animate-spin' : ''}`} /> Refresh
            </Button>
          </div>
        </div>
        <p className="text-[11px] text-muted mt-1.5">
          Five accounts, one at a time: the paper ledger, and demo and live for each broker. No figure is
          added across them, and a live scope is reported as a refusal rather than a number.
        </p>
      </Card>

      {panel}
    </div>
  );
}


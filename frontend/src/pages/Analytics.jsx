/** Portfolio analytics from the paper ledger and the stored research counts. */
import { useMemo } from 'react';
import { EquityArea, SignedBars } from '../components/charts.jsx';
import { Badge, Callout, Card, ErrorNote, Loading, SectionHeader, StatTile } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { money, pct, ratioMetric, signedMoney } from '../lib/format.js';

export default function Analytics() {
  const report = useApi(() => endpoints.performanceReport(), []);
  const performance = useApi(() => endpoints.paperPerformance(), []);
  const trades = useApi(() => endpoints.paperTrades(500), []);
  const account = useApi(() => endpoints.paperAccount(), []);
  //: The broker scopes have their own equity snapshots and realised summary. This page
  //: showed only the paper ledger, so a real broker equity curve was invisible here.
  const portfolio = useApi(() => endpoints.autotraderPerformance(), []);

  const paper = account.data;
  const metrics = performance.data?.metrics || {};
  const closed = trades.data?.trades || [];
  //: Same rule as the Overview: a ratio over an empty ledger is "--", not 0.00%.
  const totalTrades = Number(metrics.total_trades ?? closed.length ?? 0);
  const winRate = ratioMetric(metrics.win_rate_pct, totalTrades);

  const bySymbol = useMemo(() => {
    const map = new Map();
    closed.forEach((trade) => {
      const entry = map.get(trade.symbol) || { symbol: trade.symbol, pnl: 0, trades: 0, wins: 0 };
      entry.pnl += Number(trade.pnl || 0);
      entry.trades += 1;
      if (Number(trade.pnl) > 0) entry.wins += 1;
      map.set(trade.symbol, entry);
    });
    return [...map.values()].sort((a, b) => b.pnl - a.pnl);
  }, [closed]);

  const ordered = useMemo(
    () => closed.slice().sort((a, b) => new Date(a.closed_at) - new Date(b.closed_at)),
    [closed],
  );
  //: Per-trade signed P&L. This used to hold the *running total*, so the "trade by trade"
  //: chart was the equity path below with a different origin — the same fact drawn twice.
  const tradeBars = useMemo(
    () =>
      ordered.map((trade) => ({
        label: new Date(trade.closed_at).toISOString().slice(5, 10),
        value: Number(Number(trade.pnl || 0).toFixed(2)),
      })),
    [ordered],
  );

  const streakSeries = useMemo(() => {
    let running = 0;
    return ordered.map((trade) => {
      running += Number(trade.pnl || 0);
      return { label: new Date(trade.closed_at).toISOString().slice(5, 10), value: Number(running.toFixed(2)) };
    });
  }, [ordered]);

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Portfolio analytics"
        subtitle="Paper-ledger attribution, research counts and each broker scope’s own equity snapshots. Nothing is merged across accounts."
        badge={<Badge variant="purple">NEVER MERGED</Badge>}
      />

      <ErrorNote error={report.error || performance.error || account.error} />
      {(report.loading && !report.data) || (performance.loading && !performance.data) ? <Loading /> : null}

      {/* The tiles used to sit in one unlabelled row, so "Closed trades 0" read as a portfolio
          total beside a page claiming every scope. Six of these are the paper ledger and two
          are deployment-wide research counts — different scopes, said out loud. */}
      <Card className="p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Paper ledger</h2>
          <span className="text-[11px] text-muted">
            simulated account · no broker figure is included here
          </span>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
          <StatTile
            label="Paper balance"
            value={paper ? money(paper.balance, paper.currency) : '—'}
            sub={paper ? paper.currency : 'account unavailable'}
          />
          <StatTile
            label="Paper equity"
            value={paper ? money(paper.equity, paper.currency) : '—'}
            sub={paper ? undefined : 'account unavailable'}
            tone="accent"
          />
          <StatTile label="Closed trades" value={metrics.total_trades ?? closed.length} />
          <StatTile
            label="Win rate"
            value={winRate != null ? pct(winRate) : '—'}
            sub={winRate == null ? 'no closed trades' : undefined}
          />
          <StatTile
            label="Profit factor"
            value={metrics.profit_factor ?? '—'}
            sub={metrics.profit_factor == null ? 'no closed trades' : undefined}
          />
          <StatTile
            label="Expectancy"
            value={totalTrades ? (metrics.expectancy ?? '—') : '—'}
            sub={totalTrades ? undefined : 'no closed trades'}
          />
        </div>
      </Card>

      <Card className="p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Research</h2>
          <span className="text-[11px] text-muted">
            deployment-wide counts, not a balance and not an account
          </span>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-2 xl:grid-cols-4 gap-2.5">
          <StatTile label="Signals stored" value={report.data?.signals?.total ?? '—'} sub={`${report.data?.signals?.approved ?? 0} approved`} />
          <StatTile label="Backtests stored" value={report.data?.backtests?.total ?? '—'} />
        </div>
      </Card>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-6 p-4">
          <h2 className="text-sm font-semibold mb-1">Paper realised P&amp;L per trade</h2>
          <p className="text-xs text-zinc-400 mb-2">Each closed paper trade, in close order. Green is a win.</p>
          <SignedBars
            data={tradeBars}
            dataKey="value"
            height={200}
            label="Signed realised P&L for each closed trade"
            emptyLabel="No closed paper trades yet."
          />
        </Card>
        <Card className="lg:col-span-6 p-4">
          <h2 className="text-sm font-semibold mb-1">Paper equity path</h2>
          <p className="text-xs text-zinc-400 mb-2">Starting balance plus realised P&amp;L.</p>
          <EquityArea
            label="Equity path: starting balance plus realised P&L"
            data={streakSeries.map((point) => ({
              label: point.label,
              equity: Number((Number(paper?.starting_balance || 0) + point.value).toFixed(2)),
            }))}
            height={200}
          />
        </Card>
      </div>

      <Card className="p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Accounts, reported separately</h2>
            <p className="text-xs text-zinc-400">
              One panel per scope. Broker figures are that broker&apos;s own snapshots and realised deals;
              they are never added to the paper ledger or to each other.
            </p>
          </div>
          <Badge variant="neutral">{portfolio.data?.order?.length ?? 0} scopes</Badge>
        </div>

        {portfolio.error ? (
          <p className="text-[11px] text-rose-300">
            Account performance unavailable: {portfolio.error.message || 'request failed'}
          </p>
        ) : null}

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {(portfolio.data?.order || []).map((scopeId) => {
            const scope = portfolio.data?.accounts?.[scopeId] || {};
            const series = scope.equity_series || [];
            const realised = scope.realised || {};
            const last = series[series.length - 1];
            return (
              <div key={scopeId} className="p-3 rounded bg-[#0B0D12] border border-[#1E2230] space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-zinc-200">
                    {scope.label || scopeId}
                  </span>
                  <Badge
                    variant={
                      scope.kind === 'paper'
                        ? 'purple'
                        : scope.available === false
                          ? 'neutral'
                          : scope.connected
                            ? 'success'
                            : 'warning'
                    }
                  >
                    {/* "NO SESSION" is broker vocabulary; the paper ledger has no session
                        and saying so invented a fault. */}
                    {scope.kind === 'paper'
                      ? 'INTERNAL LEDGER'
                      : scope.available === false
                        ? scope.reason || 'UNAVAILABLE'
                        : scope.connected
                          ? 'CONNECTED'
                          : 'NO SESSION'}
                  </Badge>
                </div>

                {series.length ? (
                  <>
                    <EquityArea
                      data={series}
                      dataKey="equity"
                      height={130}
                      label={`${scope.label || scopeId} equity snapshots`}
                    />
                    <div className="grid grid-cols-3 gap-1.5 text-[11px] font-mono">
                      <div>equity {last?.equity != null ? money(last.equity, scope.account?.currency || 'USD') : '—'}</div>
                      <div>balance {last?.balance != null ? money(last.balance, scope.account?.currency || 'USD') : '—'}</div>
                      <div className="text-muted">{series.length} snapshots</div>
                    </div>
                  </>
                ) : (
                  <p className="text-[11px] text-muted">
                    {scope.kind === 'paper'
                      ? 'The paper equity path is charted above; it is served by /api/paper/performance and never mixed with a broker figure.'
                      : `No equity snapshot recorded for this scope${scope.available === false ? ` — ${scope.reason || 'unavailable'}` : '.'}`}
                  </p>
                )}

                <div className="text-[11px] font-mono text-muted">
                  closed positions {realised.closed_positions ?? 0} · net realised{' '}
                  {realised.net_realised != null
                    ? money(realised.net_realised, realised.currency || scope.account?.currency || 'USD')
                    : 'Unavailable'}
                  {realised.unreported_positions
                    ? ` (${realised.unreported_positions} with no broker cost report)`
                    : ''}
                </div>
              </div>
            );
          })}
        </div>
      </Card>

      <Card className="p-4">
        <h2 className="text-sm font-semibold mb-2">Attribution by symbol</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
              <tr>
                <th className="py-2 pr-3">Symbol</th>
                <th className="py-2 px-2">Trades</th>
                <th className="py-2 px-2">Wins</th>
                <th className="py-2 px-2">Win rate</th>
                <th className="py-2 pl-2 text-right">Net P&amp;L</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#181C28] font-mono">
              {bySymbol.map((row) => (
                <tr key={row.symbol}>
                  <td className="py-2 pr-3 font-sans font-semibold">{row.symbol}</td>
                  <td className="py-2 px-2">{row.trades}</td>
                  <td className="py-2 px-2">{row.wins}</td>
                  <td className="py-2 px-2">{row.trades ? pct((row.wins / row.trades) * 100) : '—'}</td>
                  <td className={`py-2 pl-2 text-right ${row.pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                    {signedMoney(row.pnl, paper?.currency)}
                  </td>
                </tr>
              ))}
              {!bySymbol.length ? (
                <tr><td colSpan="5" className="py-6 text-center text-muted font-sans">No closed paper trades to attribute.</td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </Card>

      <Callout tone="info" title="Reference figure">
        The API reports {report.data?.signals?.total ?? 0} evaluated signal(s) and {report.data?.backtests?.total ?? 0}{' '}
        backtest run(s). {report.data?.note}
      </Callout>
    </div>
  );
}

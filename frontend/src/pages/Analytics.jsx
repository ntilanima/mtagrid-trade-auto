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

  const streakSeries = useMemo(() => {
    let running = 0;
    return closed
      .slice()
      .sort((a, b) => new Date(a.closed_at) - new Date(b.closed_at))
      .map((trade) => {
        running += Number(trade.pnl || 0);
        return { label: new Date(trade.closed_at).toISOString().slice(5, 10), value: Number(running.toFixed(2)) };
      });
  }, [closed]);

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Portfolio analytics"
        subtitle="Paper-ledger attribution and research counts. Nothing is merged across accounts."
        badge={<Badge variant="purple">PAPER ONLY</Badge>}
      />

      <ErrorNote error={report.error || performance.error || account.error} />
      {(report.loading && !report.data) || (performance.loading && !performance.data) ? <Loading /> : null}

      <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-8 gap-2.5">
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
        <StatTile label="Signals stored" value={report.data?.signals?.total ?? '—'} sub={`${report.data?.signals?.approved ?? 0} approved`} />
        <StatTile label="Backtests stored" value={report.data?.backtests?.total ?? '—'} />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-6 p-4">
          <h2 className="text-sm font-semibold mb-1">Cumulative realised P&amp;L</h2>
          <p className="text-xs text-zinc-400 mb-2">From closed paper trades, in close order.</p>
          <SignedBars data={streakSeries} dataKey="value" height={200} />
        </Card>
        <Card className="lg:col-span-6 p-4">
          <h2 className="text-sm font-semibold mb-1">Equity path</h2>
          <p className="text-xs text-zinc-400 mb-2">Starting balance plus realised P&amp;L.</p>
          <EquityArea
            data={streakSeries.map((point) => ({
              label: point.label,
              equity: Number((Number(paper?.starting_balance || 0) + point.value).toFixed(2)),
            }))}
            height={200}
          />
        </Card>
      </div>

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
                <tr><td colSpan="5" className="py-6 text-center text-zinc-500 font-sans">No closed paper trades to attribute.</td></tr>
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

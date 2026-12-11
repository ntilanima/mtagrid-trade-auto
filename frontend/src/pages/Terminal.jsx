/** Trade terminal: paper blotter plus the broker ledger the engine recorded. */
import { useState } from 'react';
import { Play, RefreshCw, RotateCcw } from 'lucide-react';
import { Badge, Button, ConfirmDialog, ErrorNote, Card, Loading, SectionHeader } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { money, signedMoney, timestamp } from '../lib/format.js';

const TABS = [
  { id: 'positions', label: 'Paper positions' },
  { id: 'pending', label: 'Broker pending' },
  { id: 'trades', label: 'Paper trades' },
  { id: 'ledger', label: 'Execution ledger' },
];

export default function Terminal({ meta, notify, refreshStatus }) {
  const [tab, setTab] = useState('positions');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const [tickResult, setTickResult] = useState(null);
  const [symbol, setSymbol] = useState(meta?.default_symbol || 'EURUSD');
  const [timeframe, setTimeframe] = useState(meta?.default_timeframe || 'H1');
  //: The server's list, so M1 appears here the moment the API supports it.
  const timeframes = meta?.timeframes?.length ? meta.timeframes : ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'];

  const account = useApi(() => endpoints.paperAccount(), []);
  const positions = useApi(() => endpoints.paperPositions(), []);
  const trades = useApi(() => endpoints.paperTrades(150), []);
  const autotrader = useApi(() => endpoints.autotrader(), []);

  const refreshAll = async () => {
    await Promise.all([account.refresh(), positions.refresh(), trades.refresh(), autotrader.refresh()]);
    refreshStatus();
  };

  const runTick = async () => {
    setBusy(true);
    setError(null);
    setTickResult(null);
    try {
      const result = await endpoints.paperTick(symbol, timeframe);
      setTickResult(result);
      await refreshAll();
      //: The old message said "no setup on the latest closed bar" whenever no position
      //: opened — including when the risk gate refused a real signal, when the feed was
      //: stale, and when the tick had just closed positions. Say what happened.
      const closed = result.closed?.length || 0;
      if (result.opened) {
        notify(`Paper position opened on ${result.opened.symbol}`);
      } else if (closed) {
        notify(`Tick closed ${closed} paper position${closed === 1 ? '' : 's'}`);
      } else if (result.risk && result.risk.approved === false) {
        notify(`Paper tick refused: ${result.risk.display_code}`, 'warning');
      } else if (result.signal) {
        notify(`Signal ${result.signal.direction} on ${result.signal.symbol} — ${result.risk?.display_code || 'not sized'}`, 'warning');
      } else {
        const age = result.data?.data_age_minutes;
        notify(
          `No signal on the newest ${result.data?.timeframe || timeframe} bar` +
            (age === null || age === undefined ? '' : ` (feed ${result.data?.source || '?'}, ${Number(age).toFixed(1)} min old)`),
          'warning',
        );
      }
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const reset = async () => {
    setBusy(true);
    setError(null);
    try {
      await endpoints.paperReset();
      await refreshAll();
      notify('Paper ledger reset to its starting balance');
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
      setConfirmReset(false);
    }
  };

  const paper = account.data;
  const brokerPositions = autotrader.data?.positions || [];
  const pending = autotrader.data?.pending || [];
  const ledger = autotrader.data?.history || [];
  //: "nothing is connected" was printed whenever the pending list was empty, whether or
  //: not a broker was connected.
  const connectedBrokers = (autotrader.data?.brokers || []).filter((broker) => broker.connected);

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Trade terminal"
        subtitle={`Simulated paper blotter plus whatever the execution engine actually recorded. Nothing here is a live fill. Ticks evaluate the newest closed bar from the ${meta?.provider || 'configured'} feed; a bar past the gate's age limit is refused for new entries rather than filled at an old price.`}
        badge={<Badge variant="purple">PAPER / DEMO BLOTTER</Badge>}
        right={
          //: Without flex-wrap this group was 400px wide on a 390px viewport and made the
          //: whole page scroll sideways; the tables below are inside their own scrollers
          //: and were never the cause.
          <div className="flex flex-wrap items-center gap-2">
            <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className="bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2 py-1 text-xs">
              {(meta?.symbols || ['EURUSD']).map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
            <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)} className="bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2 py-1 text-xs">
              {timeframes.map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
            <Button className="whitespace-nowrap" onClick={runTick} disabled={busy}>
              <Play className="w-3.5 h-3.5" /> {busy ? 'Working…' : 'Paper tick'}
            </Button>
            <Button className="whitespace-nowrap" variant="secondary" onClick={() => setConfirmReset(true)} disabled={busy}>
              <RotateCcw className="w-3.5 h-3.5" /> Reset paper
            </Button>
          </div>
        }
      />

      <ErrorNote error={error || account.error} onRetry={refreshAll} />

      {paper ? (
        <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-6 gap-2.5 text-xs">
          {[
            ['Balance', money(paper.balance, paper.currency)],
            ['Equity', money(paper.equity, paper.currency)],
            ['Open positions', paper.open_positions],
            ['Open risk', money(paper.open_risk, paper.currency)],
            ['Starting balance', money(paper.starting_balance, paper.currency)],
            ['Label', paper.label],
          ].map(([label, value]) => (
            <div key={label} className="p-2.5 rounded-lg bg-[#0D0F15] border border-[#1B1F2C]">
              <div className="text-[10px] uppercase tracking-wider text-muted">{label}</div>
              <div className="font-mono text-zinc-100 mt-1">{value}</div>
            </div>
          ))}
        </div>
      ) : null}

      {tickResult ? (
        <Card className="p-3 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-sm font-semibold">Last paper tick</div>
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <Badge
                variant={
                  tickResult.data?.is_synthetic ? 'warning' : tickResult.data?.stale ? 'danger' : 'success'
                }
              >
                {tickResult.data?.is_synthetic
                  ? 'SIMULATED FEED'
                  : tickResult.data?.stale
                  ? 'STALE BAR'
                  : 'FRESH BAR'}
              </Badge>
              <span className="font-mono text-muted">
                {tickResult.data?.symbol} {tickResult.data?.timeframe} ·{' '}
                {tickResult.data?.source || 'unknown feed'}
                {tickResult.data?.data_age_minutes !== null &&
                tickResult.data?.data_age_minutes !== undefined
                  ? ` · bar ${Number(tickResult.data.data_age_minutes).toFixed(1)} min old`
                  : ''}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-2 text-[11px]">
            <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase tracking-wider text-muted mb-0.5">Signal</div>
              {tickResult.signal ? (
                <div className="font-mono text-zinc-200">
                  {tickResult.signal.direction} {tickResult.signal.symbol} · {tickResult.signal.strategy}
                  <div className="text-muted">bar {timestamp(tickResult.signal.bar_time)}</div>
                </div>
              ) : (
                <div className="text-muted">none on the newest closed bar</div>
              )}
            </div>

            <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase tracking-wider text-muted mb-0.5">Risk gate</div>
              {tickResult.risk ? (
                <div>
                  <Badge variant={tickResult.risk.approved ? 'success' : 'danger'}>
                    {tickResult.risk.display_code || (tickResult.risk.approved ? 'APPROVED' : 'REFUSED')}
                  </Badge>
                  {(tickResult.risk.reasons || []).length ? (
                    <div className="text-muted mt-1">{(tickResult.risk.reasons || []).join('; ')}</div>
                  ) : null}
                  {tickResult.risk.lots ? (
                    <div className="font-mono text-zinc-300 mt-1">sized {tickResult.risk.lots} lots</div>
                  ) : null}
                </div>
              ) : (
                <div className="text-muted">not reached — no signal to size</div>
              )}
            </div>

            <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase tracking-wider text-muted mb-0.5">Positions</div>
              <div className="font-mono text-zinc-200">
                opened {tickResult.opened ? `${tickResult.opened.symbol} ${tickResult.opened.lots} @ ${tickResult.opened.entry_price}` : 0}
                <div className="text-muted">
                  closed {(tickResult.closed || []).length}
                  {(tickResult.closed || []).length
                    ? ` (${(tickResult.closed || []).map((trade) => trade.symbol).join(', ')})`
                    : ''}
                </div>
              </div>
            </div>
          </div>
        </Card>
      ) : null}

      <div className="flex flex-wrap gap-1.5 border-b border-[#1E2230] pb-3">
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setTab(item.id)}
            className={`px-3 py-1.5 rounded-lg text-xs font-medium ${
              tab === item.id ? 'bg-violet-600 text-white' : 'bg-[#11131A] text-zinc-400 border border-[#1E2230]'
            }`}
          >
            {item.label}
          </button>
        ))}
        <Button variant="ghost" className="ml-auto" onClick={refreshAll}>
          <RefreshCw className={`w-3.5 h-3.5 ${busy ? 'animate-spin' : ''}`} /> Refresh
        </Button>
      </div>

      <Card className="overflow-hidden">
        {tab === 'positions' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="py-3 px-3">Symbol</th>
                  <th className="py-3 px-2">Side</th>
                  <th className="py-3 px-2">Lots</th>
                  <th className="py-3 px-2">Entry</th>
                  <th className="py-3 px-2">Mark</th>
                  <th className="py-3 px-2">SL / TP</th>
                  <th className="py-3 px-2">Unrealised</th>
                  <th className="py-3 px-3 text-right">Opened</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#181C28] font-mono">
                {(positions.data?.open_positions || []).map((row) => (
                  <tr key={row.id} className="hover:bg-[#151822]">
                    <td className="py-2.5 px-3 font-sans font-semibold">{row.symbol}</td>
                    <td className={`py-2.5 px-2 ${row.direction === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>{row.direction}</td>
                    <td className="py-2.5 px-2">{row.lots}</td>
                    <td className="py-2.5 px-2">{row.entry_price}</td>
                    <td className="py-2.5 px-2">{row.mark_price ?? '—'}</td>
                    <td className="py-2.5 px-2 text-zinc-400">{row.stop_price} / {row.target_price}</td>
                    <td className={`py-2.5 px-2 ${row.unrealised_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{signedMoney(row.unrealised_pnl, paper?.currency)}</td>
                    <td className="py-2.5 px-3 text-right text-zinc-400">{timestamp(row.opened_at)}</td>
                  </tr>
                ))}
                {!(positions.data?.open_positions || []).length ? (
                  <tr><td colSpan="8" className="py-8 text-center text-muted font-sans">No open paper positions.</td></tr>
                ) : null}
              </tbody>
            </table>
          </div>
        ) : null}

        {tab === 'pending' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="py-3 px-3">Broker</th>
                  <th className="py-3 px-2">Order</th>
                  <th className="py-3 px-2">Symbol</th>
                  <th className="py-3 px-2">Type</th>
                  <th className="py-3 px-2">Volume</th>
                  <th className="py-3 px-2">Price</th>
                  <th className="py-3 px-3 text-right">SL / TP</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#181C28] font-mono">
                {pending.map((row) => (
                  <tr key={`${row.broker}-${row.order_id}`}>
                    <td className="py-2.5 px-3">{row.broker}</td>
                    <td className="py-2.5 px-2">{row.order_id}</td>
                    <td className="py-2.5 px-2 font-sans font-semibold">{row.symbol}</td>
                    <td className="py-2.5 px-2">{row.order_type}</td>
                    <td className="py-2.5 px-2">{row.volume}</td>
                    <td className="py-2.5 px-2">{row.price}</td>
                    <td className="py-2.5 px-3 text-right text-zinc-400">{row.stop_price ?? '—'} / {row.target_price ?? '—'}</td>
                  </tr>
                ))}
                {!pending.length ? (
                  <tr><td colSpan="7" className="py-8 text-center text-muted font-sans">
                    {connectedBrokers.length
                      ? `No pending broker orders on ${connectedBrokers.map((broker) => broker.name).join(', ')}.`
                      : 'No pending broker orders: no broker adapter is connected.'}
                  </td></tr>
                ) : null}
              </tbody>
            </table>
          </div>
        ) : null}

        {tab === 'trades' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="py-3 px-3">Symbol</th>
                  <th className="py-3 px-2">Side</th>
                  <th className="py-3 px-2">Lots</th>
                  <th className="py-3 px-2">Entry → exit</th>
                  <th className="py-3 px-2">P&amp;L</th>
                  <th className="py-3 px-2">R</th>
                  <th className="py-3 px-3 text-right">Exit reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#181C28] font-mono">
                {(trades.data?.trades || []).map((row) => (
                  <tr key={row.id}>
                    <td className="py-2.5 px-3 font-sans font-semibold">{row.symbol}</td>
                    <td className={`py-2.5 px-2 ${row.direction === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>{row.direction}</td>
                    <td className="py-2.5 px-2">{row.lots}</td>
                    <td className="py-2.5 px-2 text-zinc-300">{row.entry_price} → {row.exit_price}</td>
                    <td className={`py-2.5 px-2 ${row.pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{signedMoney(row.pnl, paper?.currency)}</td>
                    <td className="py-2.5 px-2">{row.r_multiple}</td>
                    <td className="py-2.5 px-3 text-right font-sans">
                      <Badge variant={row.pnl >= 0 ? 'success' : 'danger'}>{row.exit_reason}</Badge>
                    </td>
                  </tr>
                ))}
                {!(trades.data?.trades || []).length ? (
                  <tr><td colSpan="7" className="py-8 text-center text-muted font-sans">No closed paper trades yet.</td></tr>
                ) : null}
              </tbody>
            </table>
          </div>
        ) : null}

        {tab === 'ledger' ? (
          <div className="p-4 space-y-2">
            <p className="text-[11px] text-zinc-400">
              Every reserved order, including refusals. The reservation is committed before the broker is contacted, so
              a timeout can never become a duplicate.
            </p>
            <div className="overflow-x-auto">
              <table className="w-full text-[11px] text-left font-mono">
                <thead className="text-zinc-400 border-b border-[#1E2230]">
                  <tr>
                    <th className="p-2">Client order id</th>
                    <th className="p-2">Broker</th>
                    <th className="p-2">Symbol</th>
                    <th className="p-2">Status</th>
                    <th className="p-2">Code</th>
                    <th className="p-2">Mode</th>
                    <th className="p-2">Updated</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1E2230]">
                  {ledger.map((row) => (
                    <tr key={row.client_order_id}>
                      <td className="p-2">{row.client_order_id}</td>
                      <td className="p-2">{row.broker}</td>
                      <td className="p-2">{row.symbol}</td>
                      <td className="p-2"><Badge variant={row.status === 'filled' ? 'success' : row.status === 'rejected' ? 'danger' : 'neutral'}>{row.status}</Badge></td>
                      <td className="p-2">{row.code || '—'}</td>
                      <td className="p-2">{row.mode}</td>
                      <td className="p-2">{timestamp(row.updated_at)}</td>
                    </tr>
                  ))}
                  {!ledger.length ? (
                    <tr><td colSpan="7" className="p-4 text-center text-muted font-sans">The execution ledger is empty.</td></tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}
      </Card>

      <Card className="p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-sm font-semibold">Paper vs broker position reconciliation</div>
            <div className="text-[11px] text-zinc-400 font-mono mt-1">
              {autotrader.data?.validation?.available
                ? `${autotrader.data.validation.diff?.matched_positions ?? 0} matched · paper only ${autotrader.data.validation.diff?.paper_only?.length ?? 0} · broker only ${autotrader.data.validation.diff?.broker_only?.length ?? 0}`
                : autotrader.data?.validation?.reason || 'no paper account to compare'}
            </div>
          </div>
          <Badge
            variant={
              autotrader.data?.validation?.comparable === false
                ? 'neutral'
                : autotrader.data?.validation?.consistent
                ? 'success'
                : 'warning'
            }
          >
            {autotrader.data?.validation?.comparable === false
              ? 'SEPARATE BOOKS'
              : autotrader.data?.validation?.consistent
              ? 'CONSISTENT'
              : 'REVIEW'}
          </Badge>
        </div>
        <div className="mt-2 text-[11px] text-muted font-mono">
          Broker positions tracked by the engine: {brokerPositions.length}
        </div>
      </Card>

      <ConfirmDialog
        open={confirmReset}
        title="Reset the paper ledger?"
        message="This deletes every simulated paper position and trade and restores the starting balance. Broker records and backtests are untouched."
        confirmLabel="Reset paper ledger"
        danger
        onCancel={() => setConfirmReset(false)}
        onConfirm={reset}
      />
    </div>
  );
}

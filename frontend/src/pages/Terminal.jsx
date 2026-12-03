/** Trade terminal: paper blotter plus the broker ledger the engine recorded. */
import { useState } from 'react';
import { Pause, Play, RotateCcw } from 'lucide-react';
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
  const [symbol, setSymbol] = useState(meta?.default_symbol || 'EURUSD');
  const [timeframe, setTimeframe] = useState(meta?.default_timeframe || 'H1');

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
    try {
      const result = await endpoints.paperTick(symbol, timeframe);
      await refreshAll();
      notify(
        result.opened
          ? `Paper position opened on ${result.opened.symbol}`
          : result.signal
          ? `Signal evaluated: ${result.risk?.display_code || 'no action'}`
          : 'Tick complete: no setup on the latest closed bar'
      );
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

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Trade terminal"
        subtitle="Simulated paper blotter plus whatever the execution engine actually recorded. Nothing here is a live fill."
        badge={<Badge variant="purple">PAPER / DEMO BLOTTER</Badge>}
        right={
          <div className="flex items-center gap-2">
            <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className="bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2 py-1 text-xs">
              {(meta?.symbols || ['EURUSD']).map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
            <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)} className="bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2 py-1 text-xs">
              {['M15', 'M30', 'H1', 'H4', 'D1'].map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
            <Button onClick={runTick} disabled={busy}>
              <Play className="w-3.5 h-3.5" /> {busy ? 'Working…' : 'Paper tick'}
            </Button>
            <Button variant="secondary" onClick={() => setConfirmReset(true)} disabled={busy}>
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
              <div className="text-[10px] uppercase tracking-wider text-zinc-500">{label}</div>
              <div className="font-mono text-zinc-100 mt-1">{value}</div>
            </div>
          ))}
        </div>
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
          <Pause className="w-3.5 h-3.5" /> Refresh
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
                  <tr><td colSpan="8" className="py-8 text-center text-zinc-500 font-sans">No open paper positions.</td></tr>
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
                  <tr><td colSpan="7" className="py-8 text-center text-zinc-500 font-sans">No pending broker orders (nothing is connected).</td></tr>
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
                  <tr><td colSpan="7" className="py-8 text-center text-zinc-500 font-sans">No closed paper trades yet.</td></tr>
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
                    <tr><td colSpan="7" className="p-4 text-center text-zinc-500 font-sans">The execution ledger is empty.</td></tr>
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
          <Badge variant={autotrader.data?.validation?.consistent ? 'success' : 'warning'}>
            {autotrader.data?.validation?.consistent ? 'CONSISTENT' : 'REVIEW'}
          </Badge>
        </div>
        <div className="mt-2 text-[11px] text-zinc-500 font-mono">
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

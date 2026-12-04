/** Signals: persisted gate outcomes plus a real multi-symbol scan. */
import { useMemo, useState } from 'react';
import { CheckCircle2, Play, XCircle } from 'lucide-react';
import { Badge, Button, Card, Callout, ErrorNote, Field, Loading, SectionHeader, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { pct, timestamp, titleCase } from '../lib/format.js';

const TIMEFRAMES = ['M15', 'M30', 'H1', 'H4', 'D1'];

function gateVariant(status) {
  if (status === 'APPROVED') return 'success';
  if (status === 'NO_SIGNAL') return 'neutral';
  return 'danger';
}

export default function Signals({ meta, notify, focus }) {
  //: A handoff from another page can pre-select the symbol and timeframe, so
  //: "open these signals" lands on the same slice the operator was reading.
  const [timeframe, setTimeframe] = useState(
    focus?.timeframe || meta?.default_timeframe || 'H1'
  );
  const [symbolFilter, setSymbolFilter] = useState(focus?.symbol || 'ALL');
  const [selected, setSelected] = useState(null);
  const [scan, setScan] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [scanError, setScanError] = useState(null);
  const [filter, setFilter] = useState('ALL');

  const signals = useApi(() => endpoints.signals(200), []);
  const rows = signals.data?.signals || [];

  const filtered = useMemo(
    () =>
      rows.filter(
        (row) =>
          (filter === 'ALL' ? true : row.display_code === filter) &&
          (symbolFilter === 'ALL' ? true : row.symbol === symbolFilter)
      ),
    [rows, filter, symbolFilter]
  );
  const symbols = meta?.symbols || [];

  const inspected = selected || filtered[0] || rows[0] || null;

  const runScan = async () => {
    setScanning(true);
    setScanError(null);
    try {
      const result = await endpoints.scan(undefined, timeframe, 400);
      setScan(result);
      await signals.refresh();
      notify(`Scanned ${result.scanned} symbols: ${result.approved} approved, ${result.blocked} blocked`);
    } catch (error) {
      setScanError(error);
    } finally {
      setScanning(false);
    }
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Trading signals"
        subtitle="Every evaluated setup with the risk gate's own verdict. A blocked signal is a decision, not an error."
        right={
          <>
            <Field label="Symbol">
              <select
                value={symbolFilter}
                onChange={(event) => setSymbolFilter(event.target.value)}
                className={inputClass}
              >
                <option value="ALL">All symbols</option>
                {symbols.map((item) => (
                  <option key={item} value={item}>{item}</option>
                ))}
              </select>
            </Field>
            <Field label="Scan timeframe">
              <select value={timeframe} onChange={(event) => setTimeframe(event.target.value)} className={inputClass}>
                {TIMEFRAMES.map((item) => (
                  <option key={item} value={item}>{item}</option>
                ))}
              </select>
            </Field>
            <Button onClick={runScan} disabled={scanning}>
              <Play className="w-3.5 h-3.5" /> {scanning ? 'Scanning…' : 'Scan all symbols'}
            </Button>
          </>
        }
      />

      <ErrorNote error={scanError} />
      {scan ? (
        <Callout tone="info" title={`Scan complete · ${scan.timeframe}`}>
          {scan.scanned} symbols · {scan.signals} setup(s) · {scan.approved} approved by the gate · {scan.no_signal}{' '}
          no-signal · {scan.blocked} blocked. Execution: {scan.execution}.
        </Callout>
      ) : null}

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="text-zinc-400">Filter:</span>
        {['ALL', 'APPROVED', 'BLOCKED'].map((item) => (
          <button
            key={item}
            type="button"
            onClick={() => setFilter(item)}
            className={`px-2.5 py-1 rounded-md border text-[11px] ${
              filter === item ? 'bg-violet-600 text-white border-violet-500' : 'bg-[#0B0D12] text-zinc-400 border-[#1E2230]'
            }`}
          >
            {item}
          </button>
        ))}
        <span className="text-zinc-500 ml-auto font-mono">{filtered.length} persisted</span>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <Card className="xl:col-span-8 overflow-hidden">
          {signals.loading && !rows.length ? <Loading /> : null}
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="py-3 px-3">Symbol / TF</th>
                  <th className="py-3 px-2">Side</th>
                  <th className="py-3 px-2">Entry</th>
                  <th className="py-3 px-2">Stop / Target</th>
                  <th className="py-3 px-2">R:R</th>
                  <th className="py-3 px-2">Lots</th>
                  <th className="py-3 px-3 text-right">Gate</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#181C28] font-mono">
                {filtered.map((signal) => (
                  <tr
                    key={signal.id}
                    onClick={() => setSelected(signal)}
                    className={`cursor-pointer ${inspected?.id === signal.id ? 'bg-violet-500/10' : 'hover:bg-[#151822]'}`}
                  >
                    <td className="py-2.5 px-3 font-sans">
                      <div className="font-semibold">{signal.symbol}</div>
                      <div className="text-[11px] text-zinc-500">{signal.timeframe} · {signal.data_source}</div>
                    </td>
                    <td className={`py-2.5 px-2 font-semibold ${signal.direction === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>
                      {signal.direction}
                    </td>
                    <td className="py-2.5 px-2">{signal.entry_price}</td>
                    <td className="py-2.5 px-2 text-zinc-400">{signal.stop_price} / {signal.target_price}</td>
                    <td className="py-2.5 px-2">{signal.reward_risk}</td>
                    <td className="py-2.5 px-2">{signal.risk_lots}</td>
                    <td className="py-2.5 px-3 text-right font-sans">
                      <Badge variant={gateVariant(signal.display_code)}>{signal.display_code}</Badge>
                    </td>
                  </tr>
                ))}
                {!filtered.length && !signals.loading ? (
                  <tr>
                    <td colSpan="7" className="py-8 text-center text-zinc-500 font-sans">
                      No signals stored yet. Run a scan to evaluate every symbol.
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </Card>

        <Card className="xl:col-span-4 p-4 space-y-3">
          <div className="flex items-center justify-between border-b border-[#1E2230] pb-2">
            <h2 className="text-sm font-semibold">Signal inspector</h2>
            <Badge variant="neutral">gate audit trail</Badge>
          </div>
          {inspected ? (
            <div className="space-y-3 text-xs">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="text-sm font-semibold">
                    {inspected.symbol} · {inspected.direction} ({inspected.timeframe})
                  </div>
                  <div className="text-[11px] text-zinc-500 font-mono">
                    {titleCase(inspected.strategy)} · bar {timestamp(inspected.bar_time)}
                  </div>
                </div>
                <Badge variant={gateVariant(inspected.display_code)}>{inspected.display_code}</Badge>
              </div>

              <div className="p-2.5 rounded-lg bg-[#0B0D12] border border-[#1E2230] font-mono text-[11px] space-y-1">
                <div className="flex justify-between"><span className="text-zinc-400">Entry / R:R</span><span>{inspected.entry_price} ({inspected.reward_risk})</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Stop / Target</span><span>{inspected.stop_price} / {inspected.target_price}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Lots / risk</span><span>{inspected.risk_lots} / {inspected.risk_amount}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">ATR / RSI / ADX</span><span>{inspected.atr} / {inspected.rsi} / {inspected.adx}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Mode / execution</span><span>{inspected.mode} / {inspected.execution}</span></div>
              </div>

              <div className="space-y-1.5">
                <div className="text-[11px] uppercase tracking-wider text-zinc-400">Gate codes</div>
                {(inspected.gate_codes || []).length ? (
                  (inspected.gate_codes || []).map((code) => (
                    <div key={code} className="p-2 rounded bg-[#0B0D12] border border-rose-500/20 flex items-center gap-2">
                      <XCircle className="w-4 h-4 text-rose-400" />
                      <span className="font-mono text-[11px]">{code}</span>
                    </div>
                  ))
                ) : (
                  <div className="p-2 rounded bg-[#0B0D12] border border-emerald-500/20 flex items-center gap-2">
                    <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                    <span className="text-[11px]">No failing checks recorded.</span>
                  </div>
                )}
              </div>

              <div className="space-y-1">
                <div className="text-[11px] uppercase tracking-wider text-zinc-400">Reasons</div>
                <ul className="list-disc list-inside text-[11px] text-zinc-400 space-y-0.5">
                  {(inspected.reasons || []).map((reason) => (
                    <li key={reason}>{reason}</li>
                  ))}
                </ul>
              </div>
            </div>
          ) : (
            <p className="text-xs text-zinc-500">Select a signal to inspect its gate audit.</p>
          )}
        </Card>
      </div>

      {scan ? (
        <Card className="p-4">
          <div className="flex items-center justify-between mb-2">
            <h2 className="text-sm font-semibold">Scan results · {scan.timeframe}</h2>
            <Badge variant="purple">{scan.scanned} symbols</Badge>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-[11px] text-left font-mono">
              <thead className="bg-[#0B0D12] text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="p-2">Symbol</th>
                  <th className="p-2">Signal</th>
                  <th className="p-2">Entry</th>
                  <th className="p-2">Stop</th>
                  <th className="p-2">Target</th>
                  <th className="p-2">R:R</th>
                  <th className="p-2">Lots</th>
                  <th className="p-2 text-right">Gate</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1E2230]">
                {scan.results.map((row) => (
                  <tr key={row.symbol}>
                    <td className="p-2 font-sans font-semibold">{row.symbol}</td>
                    <td className="p-2">{row.signal ? row.signal.direction : '—'}</td>
                    <td className="p-2">{row.signal ? row.signal.entry_price : '—'}</td>
                    <td className="p-2">{row.signal ? row.signal.stop_price : '—'}</td>
                    <td className="p-2">{row.signal ? row.signal.target_price : '—'}</td>
                    <td className="p-2">{row.signal ? row.signal.reward_risk : '—'}</td>
                    <td className="p-2">{row.risk?.lots ?? '—'}</td>
                    <td className="p-2 text-right font-sans">
                      <Badge variant={gateVariant(row.risk?.status === 'APPROVED' ? 'APPROVED' : row.risk?.status)}>
                        {row.risk?.display_code || row.risk?.status}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-[11px] text-zinc-500 mt-2">
            Approved here means the risk gate would allow a paper simulation. It does not place an order, and it is
            not a prediction.
          </p>
        </Card>
      ) : null}
    </div>
  );
}

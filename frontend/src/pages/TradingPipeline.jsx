/**
 * Trading Pipeline — the lifecycle of each order, reconstructed from the durable
 * execution ledger. A stage with no execution event is "not_recorded", not green.
 */
import { useEffect, useMemo, useState } from 'react';
import { ArrowRight, RefreshCw } from 'lucide-react';
import { Badge, Button, Card, EmptyState, ErrorNote, LiveBadge, Loading, SectionHeader, StatTile, inputClass } from '../components/ui.jsx';
import { useOperationsLive } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { price, timestamp } from '../lib/format.js';

const STAGE_STYLE = {
  completed: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
  rejected: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
  blocked: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
  running: 'border-violet-500/40 bg-violet-500/10 text-violet-300',
  waiting: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
  not_recorded: 'border-zinc-700 bg-zinc-800/40 text-zinc-400',
};

const TRADE_VARIANT = {
  submitted: 'purple',
  filled: 'success',
  placed: 'success',
  accepted: 'purple',
  partial: 'warning',
  rejected: 'danger',
  closed: 'neutral',
};

function badgeFor(value) {
  return TRADE_VARIANT[value] || 'neutral';
}

export default function TradingPipeline() {
  const [filters, setFilters] = useState({ symbol: '', status: '', environment: '' });
  const [applied, setApplied] = useState({});
  const [selectedId, setSelectedId] = useState(null);

  const query = useOperationsLive(
    'pipeline',
    () => endpoints.operationsPipeline({ limit: 50, ...applied }),
    { pollMs: 30000, filters: applied },
  );
  const data = query.data;
  const trades = data?.trades || [];
  const selected = useMemo(
    () => trades.find((trade) => trade.trade_id === selectedId) || trades[0] || null,
    [trades, selectedId],
  );

  useEffect(() => {
    if (selected && selected.trade_id !== selectedId) setSelectedId(selected.trade_id);
  }, [selected, selectedId]);

  const apply = () => setApplied({ ...filters });

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Trading pipeline"
        subtitle="End-to-end trade decision and execution tracking. Every stage is reconstructed from execution_records and execution_events, never from a frontend assumption."
        badge={<Badge variant="purple">LEDGER-RECONSTRUCTED</Badge>}
        right={
          <>
            <LiveBadge state={query.live} />
            <Button variant="secondary" onClick={query.refresh}>
              <RefreshCw className="w-3.5 h-3.5" /> Refresh
            </Button>
          </>
        }
      />

      <ErrorNote error={query.error} onRetry={query.refresh} />
      {query.loading && !data ? <Loading label="Reading the execution ledger…" /> : null}

      {data ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-7 gap-2.5">
            <StatTile label="Active cycles" value={data.summary.active_cycles} tone="accent" source="LEDGER" />
            <StatTile label="Discovered (24h)" value={data.summary.opportunities_discovered} source="SIGNALS" />
            <StatTile label="Under evaluation" value={data.summary.under_evaluation} source="SIGNALS" />
            <StatTile label="Approved" value={data.summary.approved} tone="positive" source="SIGNALS" />
            <StatTile label="Rejected" value={data.summary.rejected} tone="warning" source="LEDGER" />
            <StatTile label="Executed" value={data.summary.executed} tone="positive" source="LEDGER" />
            <StatTile label="Blocked" value={data.summary.blocked} tone="warning" source="LEDGER" />
          </div>

          <Card className="p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
              <h2 className="text-sm font-semibold text-zinc-100">Decision workflow</h2>
              <span className="text-[10px] font-mono text-muted">
                a completed stage never implies approval; only EXECUTOR can send an order
              </span>
            </div>
            <div className="overflow-x-auto pb-1">
              <div className="flex items-stretch gap-1 min-w-[900px]">
                {(data.stage_order || []).map((stage, index) => {
                  const row = selected?.stages?.find((item) => item.stage === stage);
                  const status = row?.status || 'not_recorded';
                  return (
                    <div key={stage} className="flex items-center gap-1 flex-1 min-w-[96px]">
                      <div className={`flex-1 rounded-lg border px-2 py-2.5 ${STAGE_STYLE[status] || STAGE_STYLE.not_recorded}`}>
                        <div className="text-[10px] font-semibold tracking-wide">{stage}</div>
                        <div className="text-[9px] font-mono mt-0.5 opacity-80">{status.replace('_', ' ')}</div>
                      </div>
                      {index < data.stage_order.length - 1 ? <ArrowRight className="w-3 h-3 text-zinc-600 shrink-0" /> : null}
                    </div>
                  );
                })}
              </div>
            </div>
            {selected ? null : (
              <p className="text-[11px] text-muted mt-2">Select a trade below to see its stage-by-stage verdicts.</p>
            )}
          </Card>

          <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
            <Card className="xl:col-span-7 p-4">
              <div className="flex flex-wrap items-end gap-2 mb-3">
                <h2 className="text-sm font-semibold text-zinc-100 mr-auto">Trades</h2>
                <input
                  className={`${inputClass} w-28`}
                  placeholder="Symbol"
                  value={filters.symbol}
                  onChange={(event) => setFilters((old) => ({ ...old, symbol: event.target.value.toUpperCase() }))}
                />
                <select
                  className={`${inputClass} w-32`}
                  value={filters.status}
                  onChange={(event) => setFilters((old) => ({ ...old, status: event.target.value }))}
                >
                  <option value="">Any status</option>
                  <option value="submitted">submitted</option>
                  <option value="filled">filled</option>
                  <option value="rejected">rejected</option>
                  <option value="closed">closed</option>
                </select>
                <select
                  className={`${inputClass} w-28`}
                  value={filters.environment}
                  onChange={(event) => setFilters((old) => ({ ...old, environment: event.target.value }))}
                >
                  <option value="">Any env</option>
                  <option value="demo">demo</option>
                  <option value="live">live</option>
                  <option value="paper">paper</option>
                </select>
                <Button variant="secondary" onClick={apply}>Filter</Button>
              </div>
              {trades.length === 0 ? (
                <EmptyState title="No orders match">
                  The execution ledger has no rows for these filters. Nothing has been executed.
                </EmptyState>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs min-w-[560px]">
                    <thead>
                      <tr className="text-left text-[10px] uppercase tracking-wider text-muted border-b border-[#1E2230]">
                        <th className="py-2 pr-3">Instrument</th>
                        <th className="py-2 px-2">Dir</th>
                        <th className="py-2 px-2">Env</th>
                        <th className="py-2 px-2">Status</th>
                        <th className="py-2 px-2">Volume</th>
                        <th className="py-2 pl-2">Created</th>
                      </tr>
                    </thead>
                    <tbody>
                      {trades.map((trade) => (
                        <tr
                          key={trade.trade_id}
                          onClick={() => setSelectedId(trade.trade_id)}
                          className={`cursor-pointer border-b border-[#171A25] last:border-0 ${
                            selected?.trade_id === trade.trade_id ? 'bg-violet-500/10' : 'hover:bg-white/[0.02]'
                          }`}
                        >
                          <td className="py-2 pr-3 font-mono">{trade.instrument}</td>
                          <td className={`py-2 px-2 font-mono ${trade.direction === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>{trade.direction}</td>
                          <td className="py-2 px-2 font-mono uppercase">{trade.environment}</td>
                          <td className="py-2 px-2"><Badge variant={badgeFor(trade.status)}>{trade.status}</Badge></td>
                          <td className="py-2 px-2 font-mono">{trade.parameters.volume ?? '—'}</td>
                          <td className="py-2 pl-2 font-mono text-muted">{timestamp(trade.created_at).slice(5, 17)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>

            <Card className="xl:col-span-5 p-4">
              <h2 className="text-sm font-semibold text-zinc-100 mb-2">Inspection</h2>
              {selected ? (
                <div className="space-y-3 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-zinc-100">{selected.trade_id}</span>
                    <Badge variant={badgeFor(selected.status)}>{selected.status}</Badge>
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    {[
                      ['Cycle', selected.cycle_id],
                      ['Strategy', selected.strategy],
                      ['Timeframe', selected.timeframe],
                      ['Broker', selected.broker],
                      ['Account', selected.account_id || '—'],
                      ['Environment', selected.environment],
                    ].map(([label, value]) => (
                      <div key={label} className="rounded border border-[#1E2230] bg-[#0A0C12] p-2">
                        <div className="text-[9px] uppercase tracking-wide text-muted">{label}</div>
                        <div className="font-mono text-zinc-200 truncate" title={String(value)}>{String(value ?? '—')}</div>
                      </div>
                    ))}
                  </div>
                  <div className="grid grid-cols-3 gap-2">
                    <div><div className="text-[9px] text-muted">ENTRY</div><div className="font-mono">{price(selected.parameters.entry_price)}</div></div>
                    <div><div className="text-[9px] text-muted">STOP</div><div className="font-mono">{price(selected.parameters.stop_price)}</div></div>
                    <div><div className="text-[9px] text-muted">TARGET</div><div className="font-mono">{price(selected.parameters.target_price)}</div></div>
                  </div>
                  <div className="rounded border border-[#1E2230] bg-[#0A0C12] p-2 font-mono text-[10px] text-zinc-400">
                    <div>filled: {selected.execution.filled_volume ?? '—'} @ {price(selected.execution.acknowledged_price)}</div>
                    <div>commission: {selected.execution.commission ?? '—'}</div>
                    <div>code: {selected.execution.code || '—'}</div>
                    <div>message: {selected.execution.message || '—'}</div>
                  </div>
                  <div>
                    <h3 className="text-[10px] uppercase tracking-wide text-muted mb-1">Decision timeline</h3>
                    {selected.timeline.length === 0 ? (
                      <p className="text-muted">No execution events recorded for this order.</p>
                    ) : (
                      <ol className="space-y-1 max-h-56 overflow-y-auto">
                        {selected.timeline.map((event) => (
                          <li key={event.id} className="flex gap-2">
                            <span className="w-16 shrink-0 font-mono text-[9px] text-muted">{timestamp(event.created_at).slice(11, 19)}</span>
                            <span className="font-mono text-[10px] text-violet-300 w-24 shrink-0">{event.stage}</span>
                            <span className="text-[10px] text-zinc-300">{event.code || event.outcome} {event.message ? `— ${event.message}` : ''}</span>
                          </li>
                        ))}
                      </ol>
                    )}
                  </div>
                </div>
              ) : (
                <EmptyState title="No trade selected" />
              )}
            </Card>
          </div>
          <p className="text-[10px] font-mono text-muted">{data.note}</p>
        </>
      ) : null}
    </div>
  );
}

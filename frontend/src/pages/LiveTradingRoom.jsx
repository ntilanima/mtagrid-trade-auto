/**
 * Live Trading Room.
 *
 * The room renders only what the backend recorded: a durable event stream, the
 * selected account's own broker/ledger snapshot, its open book and its execution
 * tape. A disconnected socket leaves the last snapshot on screen and says so; it
 * never fabricates activity to look live.
 */
import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Pause,
  Play,
  RefreshCw,
  Wifi,
  WifiOff,
} from 'lucide-react';
import {
  Badge,
  Button,
  Callout,
  Card,
  ErrorNote,
  Loading,
  SectionHeader,
  StatTile,
} from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi, useLocalState } from '../lib/hooks.js';
import { useTradingRoomSocket } from '../lib/liveTrading.js';
import { money, price, signedMoney, timestamp } from '../lib/format.js';

const TYPE_GROUPS = [
  { id: 'all', label: 'All events' },
  { id: 'MARKET_SCAN_STARTED', label: 'Market scan started' },
  { id: 'MARKET_SCAN_COMPLETED', label: 'Market scan completed' },
  { id: 'MARKET_CONDITION_DETECTED', label: 'Market condition' },
  { id: 'STRATEGY_SELECTED', label: 'Strategy selected' },
  { id: 'SIGNAL_GENERATED', label: 'Signal generated' },
  { id: 'SIGNAL_REJECTED', label: 'Signal rejected' },
  { id: 'ANALYST_APPROVED', label: 'Analyst approved' },
  { id: 'SKEPTIC_VETOED', label: 'Skeptic vetoed' },
  { id: 'SKEPTIC_APPROVED', label: 'Skeptic approved' },
  { id: 'RISK_APPROVED', label: 'Risk approved' },
  { id: 'RISK_REJECTED', label: 'Risk rejected' },
  { id: 'ORDER_PREPARED', label: 'Order prepared' },
  { id: 'ORDER_SUBMITTED', label: 'Order submitted' },
  { id: 'ORDER_ACCEPTED', label: 'Order accepted' },
  { id: 'ORDER_FILLED', label: 'Order filled' },
  { id: 'ORDER_REJECTED', label: 'Order rejected' },
  { id: 'POSITION_OPENED', label: 'Position opened' },
  { id: 'POSITION_UPDATED', label: 'Position updated' },
  { id: 'STOP_LOSS_UPDATED', label: 'Stop loss updated' },
  { id: 'TAKE_PROFIT_UPDATED', label: 'Take profit updated' },
  { id: 'POSITION_PARTIALLY_CLOSED', label: 'Position partially closed' },
  { id: 'POSITION_CLOSED', label: 'Position closed' },
  { id: 'ENGINE_STARTED', label: 'Engine started' },
  { id: 'ENGINE_STOPPED', label: 'Engine stopped' },
  { id: 'ENGINE_RECOVERED', label: 'Engine recovered' },
  { id: 'BROKER_DISCONNECTED', label: 'Broker disconnected' },
  { id: 'BROKER_RECONNECTED', label: 'Broker reconnected' },
  { id: 'MARKET_DATA_STALE', label: 'Market data stale' },
];

const SEVERITY_TONE = {
  info: 'text-sky-300',
  warning: 'text-amber-300',
  error: 'text-rose-300',
  critical: 'text-rose-400',
};

const CONNECTION = {
  live: { label: 'STREAM CONNECTED', variant: 'success' },
  connecting: { label: 'CONNECTING', variant: 'warning' },
  offline: { label: 'STREAM DISCONNECTED', variant: 'danger' },
  'auth-required': { label: 'SIGN IN REQUIRED', variant: 'warning' },
  refused: { label: 'REFUSED', variant: 'danger' },
  'not-found': { label: 'ACCOUNT NOT FOUND', variant: 'danger' },
  idle: { label: 'IDLE', variant: 'neutral' },
};

const STAGE_LABELS = {
  SIGNAL_GENERATED: 'Signal generated',
  RISK_APPROVED: 'Risk approved',
  RISK_REJECTED: 'Risk rejected',
  ORDER_PREPARED: 'Order prepared',
  ORDER_SUBMITTED: 'Order submitted',
  ORDER_ACCEPTED: 'Order acknowledged',
  ORDER_FILLED: 'Order filled',
  ORDER_REJECTED: 'Order rejected',
  POSITION_OPENED: 'Position opened',
  POSITION_UPDATED: 'Position modified',
  STOP_LOSS_UPDATED: 'Stop loss modified',
  TAKE_PROFIT_UPDATED: 'Take profit modified',
  POSITION_PARTIALLY_CLOSED: 'Position partially closed',
  POSITION_CLOSED: 'Position closed',
};

function stateLabel(value) {
  return String(value || 'unknown').replaceAll('_', ' ').toUpperCase();
}

function metricNumber(value, state) {
  if (state === 'not_calculated') return 'Not calculated';
  if (state === 'not_reported') return 'Not reported';
  if (value === null || value === undefined) return '—';
  return value;
}

function metricText(value, state, currency, { signed = false } = {}) {
  if (state === 'not_reported') return 'Not reported';
  if (state === 'not_calculated') return 'Not calculated';
  if (state === 'not_applicable') return 'N/A';
  if (state === 'unavailable') return 'Unavailable';
  if (value === null || value === undefined) return '—';
  return signed ? signedMoney(value, currency) : money(value, currency);
}

function StatusRail({ socket, data }) {
  const status = data?.status || {};
  const stream = CONNECTION[socket.status] || CONNECTION.idle;
  const account = status.account_connection || {};
  const engine = status.engine || {};
  const execution = status.execution || {};
  const market = status.market_data || {};
  const stale = Number(market.stale || 0);
  const fresh = Number(market.fresh || 0);
  const executionOk =
    execution.available === true
      ? { label: 'AVAILABLE', variant: 'success' }
      : execution.available === false
        ? { label: 'UNAVAILABLE', variant: 'danger' }
        : { label: 'UNKNOWN', variant: 'neutral' };
  const marketState =
    market.connectivity === 'quote_feed'
      ? { label: 'QUOTE FEED', variant: 'success' }
      : market.connectivity === 'stored_historical'
        ? { label: 'STORED / HISTORICAL', variant: 'warning' }
        : market.connectivity === 'unavailable'
          ? { label: 'UNAVAILABLE', variant: 'danger' }
          : { label: 'UNKNOWN', variant: 'neutral' };
  const freshness =
    stale > 0
      ? { label: `STALE ${stale}/${stale + fresh}`, variant: 'danger' }
      : fresh > 0
        ? { label: `FRESH ${fresh}/${fresh + stale}`, variant: 'success' }
        : { label: 'UNKNOWN', variant: 'neutral' };
  const chips = [
    {
      key: 'Events',
      ...stream,
      title: 'Browser WebSocket to the durable event stream. It is not a trading state.',
    },
    {
      key: 'Account',
      label: stateLabel(account.state),
      variant: account.state === 'connected' || account.state === 'internal_ledger' ? 'success' : 'warning',
      title: account.detail || account.label || 'Selected account connection',
    },
    {
      key: 'Desired',
      label: stateLabel(engine.desired_state || 'NOT_SET'),
      variant: engine.desired_state === 'RUNNING' ? 'success' : 'neutral',
      title: 'What the operator asked the engine to do',
    },
    {
      key: 'Actual',
      label: stateLabel(engine.actual_state),
      variant:
        engine.actual_state === 'RUNNING'
          ? 'success'
          : engine.actual_state === 'ERROR'
            ? 'danger'
            : engine.actual_state === 'PAUSED'
              ? 'warning'
              : 'neutral',
      title: 'What the engine is actually doing',
    },
    { key: 'Execution', ...executionOk, title: execution.reason || execution.label || '' },
    { key: 'Market data', ...marketState, title: `Provider: ${market.provider || 'unknown'}` },
    { key: 'Freshness', ...freshness, title: 'Measured from the newest closed bar and its receive time' },
  ];
  return (
    <Card className="p-3">
      <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-7 gap-2">
        {chips.map((chip) => (
          <div key={chip.key} className="rounded border border-[#1E2230] bg-[#0B0D12] px-2 py-1.5" title={chip.title}>
            <div className="text-[9px] uppercase tracking-wider text-zinc-500">{chip.key}</div>
            <Badge variant={chip.variant}>{chip.label}</Badge>
          </div>
        ))}
      </div>
      {execution.available === false && execution.reason ? (
        <p className="mt-2 text-[10px] text-rose-300">Execution unavailable: {execution.reason}</p>
      ) : null}
      {market.stale > 0 ? (
        <p className="mt-1 text-[10px] text-amber-300">
          Stale market data: {(market.stale_symbols || []).join(', ')}
        </p>
      ) : null}
      {account.detail ? (
        <p className="mt-1 text-[10px] text-amber-300">Account: {account.detail}</p>
      ) : null}
    </Card>
  );
}


const TH = 'py-2 px-2 whitespace-nowrap';
const TD = 'py-2 px-2';

function duration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return '—';
  const total = Math.max(0, Math.floor(Number(seconds)));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours) return `${hours}h ${minutes}m`;
  if (minutes) return `${minutes}m ${total % 60}s`;
  return `${total}s`;
}

function pretty(value) {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function Detail({ value }) {
  if (value === undefined || value === null) return null;
  return (
    <pre className="mt-2 max-h-64 overflow-auto rounded bg-[#080A0F] border border-[#1E2230] p-2 text-[10px] leading-relaxed font-mono text-zinc-300">
      {pretty(value)}
    </pre>
  );
}

function EventRow({ event }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="border-b border-[#181C28] last:border-0">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="w-full text-left px-3 py-2 hover:bg-[#151822] focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500/50"
      >
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <span
            className={`w-1.5 h-1.5 rounded-full ${SEVERITY_TONE[event.severity] || 'text-zinc-400'} bg-current`}
          />
          <span className="font-mono text-zinc-500">{timestamp(event.occurred_at)}</span>
          <Badge
            variant={
              event.severity === 'info'
                ? 'neutral'
                : event.severity === 'warning'
                  ? 'warning'
                  : 'danger'
            }
          >
            {event.event_type}
          </Badge>
          {event.symbol ? <span className="font-mono text-zinc-300">{event.symbol}</span> : null}
          {event.timeframe ? <span className="font-mono text-zinc-500">{event.timeframe}</span> : null}
          {event.account_id ? (
            <span className="font-mono text-zinc-600">{String(event.account_id).slice(0, 8)}</span>
          ) : null}
          <span className="text-zinc-500">{event.source}</span>
          <span className="text-zinc-200 flex-1 min-w-[12rem]">{event.message}</span>
          {open ? (
            <ChevronDown className="w-3.5 h-3.5 text-zinc-500" />
          ) : (
            <ChevronRight className="w-3.5 h-3.5 text-zinc-500" />
          )}
        </div>
      </button>
      {open ? (
        <div className="px-3 pb-2 text-[10px] text-zinc-500">
          <div className="flex flex-wrap gap-3 font-mono">
            <span>id {event.id}</span>
            <span>event {event.event_id}</span>
            {event.engine_id ? <span>engine {event.engine_id}</span> : null}
            {event.signal_id ? <span>signal {event.signal_id}</span> : null}
            {event.plan_id ? <span>plan {event.plan_id}</span> : null}
            {event.order_id ? <span>order {event.order_id}</span> : null}
            {event.position_id ? <span>position {event.position_id}</span> : null}
          </div>
          <Detail value={event.detail} />
        </div>
      ) : null}
    </div>
  );
}



function PositionsTable({ rows, events, currency }) {
  const [expanded, setExpanded] = useState(null);
  return (
    <Card className="overflow-hidden">
      <div className="flex items-center justify-between px-4 py-3 border-b border-[#1E2230]">
        <h2 className="text-sm font-semibold">Open positions</h2>
        <Badge variant={rows.length ? 'success' : 'neutral'}>{rows.length} OPEN</Badge>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs text-left">
          <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400">
            <tr>
              <th className={`${TH} pl-3`} />
              <th className={TH}>Symbol</th>
              <th className={TH}>Side</th>
              <th className={TH}>Status</th>
              <th className={TH}>Account</th>
              <th className={TH}>Strategy</th>
              <th className={TH}>Entry</th>
              <th className={TH}>Current</th>
              <th className={TH}>SL / TP</th>
              <th className={TH}>Size</th>
              <th className={TH}>Floating</th>
              <th className={TH}>Risk</th>
              <th className={TH}>Held</th>
              <th className={`${TH} pr-3 text-right`}>Last update</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#181C28] font-mono">
            {rows.map((row) => {
              const lifecycle = events
                .filter((event) => event.position_id === row.position_id)
                .slice(0, 30);
              const open = expanded === row.position_id;
              return (
                <Fragment key={row.position_id}>
                  <tr key={row.position_id} className="hover:bg-[#151822]">
                    <td className={`${TD} pl-3`}>
                      <button
                        type="button"
                        aria-label="Show trade lifecycle"
                        onClick={() => setExpanded(open ? null : row.position_id)}
                      >
                        {open ? (
                          <ChevronDown className="w-3.5 h-3.5 text-zinc-400" />
                        ) : (
                          <ChevronRight className="w-3.5 h-3.5 text-zinc-400" />
                        )}
                      </button>
                    </td>
                    <td className={`${TD} font-sans font-semibold`}>{row.symbol}</td>
                    <td className={`${TD} ${row.side === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>
                      {row.side}
                    </td>
                    <td className={TD}>
                      <Badge variant={row.status === 'OPEN' ? 'success' : 'neutral'}>
                        {row.status || 'OPEN'}
                      </Badge>
                    </td>
                    <td className={`${TD} font-sans text-zinc-400`}>
                      {row.account_name || '—'}
                    </td>
                    <td className={`${TD} text-zinc-400`}>{row.strategy || '—'}</td>
                    <td className={TD}>{price(row.entry_price)}</td>
                    <td className={TD}>{row.current_price == null ? '—' : price(row.current_price)}</td>
                    <td className={`${TD} text-zinc-400`}>
                      {row.stop_price == null ? '—' : price(row.stop_price)} /{' '}
                      {row.target_price == null ? '—' : price(row.target_price)}
                    </td>
                    <td className={TD}>{row.volume ?? '—'}</td>
                    <td
                      className={`${TD} ${
                        Number(row.unrealised_pnl) >= 0 ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                    >
                      {signedMoney(row.unrealised_pnl, currency)}
                    </td>
                    <td className={TD}>
                      {row.current_risk == null ? '—' : money(row.current_risk, currency)}
                    </td>
                    <td className={TD}>{duration(row.holding_seconds)}</td>
                    <td className={`${TD} pr-3 text-right text-zinc-400`}>
                      {timestamp(row.last_update)}
                    </td>
                  </tr>
                  {open ? (
                    <tr key={`${row.position_id}-lifecycle`}>
                      <td colSpan="14" className="bg-[#080A0F] px-4 py-3">
                        <h3 className="text-[11px] uppercase tracking-wider text-zinc-400 mb-2">
                          Trade lifecycle · {row.position_id}
                        </h3>
                        {lifecycle.length ? (
                          <div className="space-y-1">
                            {lifecycle.map((event) => (
                              <div key={event.event_id} className="text-[11px]">
                                <span className="font-mono text-zinc-500">
                                  {timestamp(event.occurred_at)}
                                </span>{' '}
                                <Badge variant="neutral">{event.event_type}</Badge>{' '}
                                <span className="text-zinc-300">{event.message}</span>
                                <Detail value={event.detail} />
                              </div>
                            ))}
                          </div>
                        ) : (
                          <p className="text-[11px] text-zinc-500">
                            No lifecycle event is recorded for this position yet.
                          </p>
                        )}
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              );
            })}
            {!rows.length ? (
              <tr>
                <td colSpan="14" className="py-6 text-center text-muted font-sans">
                  No open position on this account. An idle book is not an error.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </Card>
  );
}



function ExecutionTape({ rows, currency }) {
  const [expanded, setExpanded] = useState(null);
  return (
    <Card className="overflow-hidden">
      <div className="flex items-center justify-between px-4 py-3 border-b border-[#1E2230]">
        <h2 className="text-sm font-semibold">Execution tape</h2>
        <Badge variant="neutral">{rows.length} RECENT</Badge>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs text-left">
          <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400">
            <tr>
              <th className={`${TH} pl-3`} />
              <th className={TH}>Label</th>
              <th className={TH}>Status</th>
              <th className={TH}>Symbol</th>
              <th className={TH}>Side</th>
              <th className={TH}>Requested</th>
              <th className={TH}>Filled</th>
              <th className={TH}>Avg price</th>
              <th className={TH}>Slippage</th>
              <th className={TH}>Spread</th>
              <th className={TH}>Commission</th>
              <th className={TH}>Time</th>
              <th className={`${TH} pr-3 text-right`}>Position</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#181C28] font-mono">
            {rows.map((row) => {
              const open = expanded === row.client_order_id;
              const lifecycle = row.lifecycle || [];
              return (
                <Fragment key={row.client_order_id}>
                  <tr className="hover:bg-[#151822]">
                    <td className={`${TD} pl-3`}>
                      <button
                        type="button"
                        aria-label="Show execution lifecycle"
                        onClick={() => setExpanded(open ? null : row.client_order_id)}
                      >
                        {open ? (
                          <ChevronDown className="w-3.5 h-3.5 text-zinc-400" />
                        ) : (
                          <ChevronRight className="w-3.5 h-3.5 text-zinc-400" />
                        )}
                      </button>
                    </td>
                    <td className={TD}>
                      <Badge variant={row.simulated ? 'purple' : 'warning'}>{row.label}</Badge>
                    </td>
                    <td className={TD}>
                      <Badge
                        variant={
                          row.status === 'filled' || row.status === 'closed'
                            ? 'success'
                            : row.status === 'rejected'
                              ? 'danger'
                              : 'warning'
                        }
                      >
                        {row.status}
                      </Badge>
                      {row.confirmed_fill ? (
                        <span className="ml-1 text-[9px] text-emerald-400">CONFIRMED</span>
                      ) : null}
                    </td>
                    <td className={`${TD} font-sans font-semibold`}>{row.symbol}</td>
                    <td className={TD}>{row.side || '—'}</td>
                    <td className={TD}>{row.volume}</td>
                    <td className={TD}>{row.filled_volume || 0}</td>
                    <td className={TD}>
                      {row.average_price == null ? '—' : price(row.average_price)}
                    </td>
                    <td className={TD}>{row.slippage == null ? '—' : row.slippage}</td>
                    <td className={TD}>{row.spread == null ? '—' : row.spread}</td>
                    <td className={TD}>
                      {row.commission == null ? '—' : money(row.commission, currency)}
                    </td>
                    <td className={`${TD} text-zinc-400`}>
                      {timestamp(row.execution_time || row.requested_at)}
                    </td>
                    <td className={`${TD} pr-3 text-right text-zinc-400`}>
                      {row.position_id || row.broker_order_id || '—'}
                    </td>
                  </tr>
                  {open ? (
                    <tr>
                      <td colSpan="13" className="bg-[#080A0F] px-4 py-3">
                        <h3 className="text-[11px] uppercase tracking-wider text-zinc-400 mb-2">
                          Signal → risk → order → position
                        </h3>
                        {lifecycle.length ? (
                          <div className="space-y-1">
                            {lifecycle.map((stage) => (
                              <div key={`${stage.event_type}-${stage.occurred_at}`} className="text-[11px]">
                                <span className="font-mono text-zinc-500">
                                  {timestamp(stage.occurred_at)}
                                </span>{' '}
                                <Badge variant="neutral">
                                  {STAGE_LABELS[stage.event_type] || stage.event_type}
                                </Badge>{' '}
                                <span className="text-zinc-300">{stage.message}</span>
                                <Detail value={stage.detail} />
                              </div>
                            ))}
                          </div>
                        ) : (
                          <p className="text-[11px] text-zinc-500">
                            No lifecycle events are linked to this order yet.
                          </p>
                        )}
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              );
            })}
            {!rows.length ? (
              <tr>
                <td colSpan="13" className="py-6 text-center text-muted font-sans">
                  No order has been submitted for this account.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </Card>
  );
}



function MarketMonitor({ rows }) {
  const [expanded, setExpanded] = useState(null);
  return (
    <Card className="overflow-hidden">
      <div className="flex items-center justify-between px-4 py-3 border-b border-[#1E2230]">
        <h2 className="text-sm font-semibold">Market monitor</h2>
        <Badge variant="neutral">{rows.length} MONITORED</Badge>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs text-left">
          <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400">
            <tr>
              <th className={`${TH} pl-3`} />
              <th className={TH}>Symbol</th>
              <th className={TH}>Class</th>
              <th className={TH}>Price / basis</th>
              <th className={TH}>Bid / Ask</th>
              <th className={TH}>Spread</th>
              <th className={TH}>TF</th>
              <th className={TH}>Regime</th>
              <th className={TH}>Strategies</th>
              <th className={TH}>Suitability</th>
              <th className={TH}>Scan</th>
              <th className={TH}>Source</th>
              <th className={TH}>Freshness</th>
              <th className={`${TH} pr-3 text-right`}>Opportunity</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#181C28] font-mono">
            {rows.map((row) => {
              const open = expanded === row.symbol;
              return (
                <Fragment key={row.symbol}>
                  <tr key={row.symbol} className={row.is_stale ? "bg-rose-950/20" : "hover:bg-[#151822]"}>
                    <td className={`${TD} pl-3`}>
                      <button
                        type="button"
                        aria-label="Show instrument analysis"
                        onClick={() => setExpanded(open ? null : row.symbol)}
                      >
                        {open ? (
                          <ChevronDown className="w-3.5 h-3.5 text-zinc-400" />
                        ) : (
                          <ChevronRight className="w-3.5 h-3.5 text-zinc-400" />
                        )}
                      </button>
                    </td>
                    <td className={`${TD} font-sans font-semibold`}>{row.symbol}</td>
                    <td className={TD}>
                      <Badge
                        variant={
                          row.data_class === 'live'
                            ? 'success'
                            : row.data_class === 'simulated'
                              ? 'warning'
                              : row.data_class === 'historical'
                                ? 'neutral'
                                : 'danger'
                        }
                      >
                        {String(row.data_class || 'unknown').toUpperCase()}
                      </Badge>
                    </td>
                    <td className={TD} title={row.price_basis || ''}>
                      {row.price == null ? '—' : price(row.price)}
                    </td>
                    <td className={`${TD} text-zinc-400`}>
                      {row.bid == null ? '—' : price(row.bid)} /{' '}
                      {row.ask == null ? '—' : price(row.ask)}
                    </td>
                    <td className={TD}>{row.spread_pips == null ? '—' : row.spread_pips}</td>
                    <td className={TD}>{row.timeframe}</td>
                    <td className={TD}>{row.regime || '—'}</td>
                    <td className={TD}>
                      {row.strategies?.length ? row.strategies.join(', ') : '—'}
                    </td>
                    <td className={TD}>{row.suitability ?? '—'}</td>
                    <td className={`${TD} text-zinc-400`}>{timestamp(row.last_scan_at)}</td>
                    <td className={TD}>
                      <Badge
                        variant={
                          row.is_synthetic
                            ? 'warning'
                            : row.data_source === 'unavailable'
                              ? 'danger'
                              : 'neutral'
                        }
                      >
                        {row.data_source}
                      </Badge>
                    </td>
                    <td className={`${TD} ${row.is_stale ? 'text-rose-300' : 'text-zinc-300'}`}>
                      <div>{row.data_freshness}</div>
                      <div className="text-[9px] text-zinc-500">
                        bar {timestamp(row.source_timestamp)} · close {timestamp(row.bar_close_at)}
                      </div>
                      <div className="text-[9px] text-zinc-500">
                        received {timestamp(row.received_at)} · quote {timestamp(row.quote_at)}
                      </div>
                      {row.stale_reason ? (
                        <div className="text-[9px] text-rose-400">{row.stale_reason}</div>
                      ) : null}
                    </td>
                    <td className={`${TD} pr-3 text-right`}>
                      <Badge
                        variant={
                          row.opportunity === 'SIGNAL'
                            ? 'success'
                            : row.opportunity === 'REJECTED'
                              ? 'warning'
                              : row.opportunity === 'NO_DATA'
                                ? 'danger'
                                : 'neutral'
                        }
                      >
                        {row.opportunity}
                      </Badge>
                    </td>
                  </tr>
                  {open ? (
                    <tr key={`${row.symbol}-analysis`}>
                      <td colSpan="14" className="bg-[#080A0F] px-4 py-3">
                        <h3 className="text-[11px] uppercase tracking-wider text-zinc-400 mb-2">
                          Recent analysis and signals
                        </h3>
                        {row.analysis?.length ? (
                          <div className="space-y-1">
                            {row.analysis.map((event) => (
                              <div key={event.event_id} className="text-[11px]">
                                <span className="font-mono text-zinc-500">
                                  {timestamp(event.occurred_at)}
                                </span>{' '}
                                <Badge variant="neutral">{event.event_type}</Badge>{' '}
                                <span className="text-zinc-300">{event.message}</span>
                                <Detail value={event.detail} />
                              </div>
                            ))}
                          </div>
                        ) : (
                          <p className="text-[11px] text-zinc-500">
                            No scan, condition or strategy event is recorded for this
                            symbol yet.
                          </p>
                        )}
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              );
            })}
            {!rows.length ? (
              <tr>
                <td colSpan="14" className="py-6 text-center text-muted font-sans">
                  No monitored instrument is configured for this account.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </Card>
  );
}



const AGENT_ROLES = ['SCOUT', 'ANALYST', 'SKEPTIC', 'RISK', 'EXECUTOR', 'LOGGER'];

function agentReading(item) {
  const event = item.last_event || {};
  const detail = event.detail || {};
  const role = String(item.role || '').toUpperCase();
  const run = detail.run || {};
  const decision = detail.decision && typeof detail.decision === 'object' ? detail.decision : null;
  const agentOutput = detail.output && typeof detail.output === 'object' ? detail.output : null;
  const output = role === 'RISK'
    ? (decision || {})
    : role === 'EXECUTOR'
      ? (detail.order || detail || {})
      : (agentOutput || run.output || {});
  const reasons = [
    ...(Array.isArray(output.reasons) ? output.reasons : []),
    ...(Array.isArray(output.notes) ? output.notes : []),
    ...(Array.isArray(run.observations) ? run.observations : []),
    ...(Array.isArray(detail.reasons) ? detail.reasons : []),
  ].filter(Boolean);
  const warnings = [
    ...(Array.isArray(output.codes) ? output.codes : []),
    ...(Array.isArray(output.warnings) ? output.warnings : []),
    ...(detail.code ? [detail.code] : []),
  ].filter(Boolean);
  const evidence = [
    ...(Array.isArray(run.evidence) ? run.evidence : []),
    ...(Array.isArray(output.evidence) ? output.evidence : []),
  ];
  const isAgent = ['SCOUT', 'ANALYST', 'SKEPTIC'].includes(role);
  const missing = !isAgent
    ? ''
    : run.status === 'SKIPPED'
      ? 'Agent skipped: no opinion is not an approval.'
      : run.status === 'ERROR' || run.status === 'TIMEOUT'
        ? run.error || run.message || 'Agent did not answer.'
        : !run.status && !Object.keys(output).length
          ? 'No structured output was recorded with this event.'
          : '';
  const decisionStatus = role === 'RISK'
    ? (decision?.approved === true ? 'APPROVED' : decision?.approved === false ? 'REJECTED' : item.status)
    : role === 'EXECUTOR'
      ? event.event_type
      : (run.status || item.status || 'recorded');
  const unique = (items) => [...new Set(items.filter(Boolean))];
  return {
    run,
    output,
    decisionStatus,
    reasons: unique(reasons).slice(0, 8),
    warnings: unique(warnings).slice(0, 8),
    evidence: unique(evidence.map((ref) => JSON.stringify(ref))).map((item) => JSON.parse(item)).slice(0, 8),
    missing,
    veto: Boolean(output.veto) || run.status === 'BLOCKED',
    plan: detail.plan_id || detail.cycle_id || item.plan_id || '—',
    signal: detail.signal_id || item.signal_id || '—',
    engine: event.engine_id || item.engine_id || '—',
  };
}

function AgentActivity({ agents }) {
  return (
    <Card className="p-4 space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold">Multi-agent activity</h2>
        <Badge variant="purple">STRUCTURED OUTPUT ONLY</Badge>
      </div>
      <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-2">
        {AGENT_ROLES.map((role) => {
          const item = agents?.[role] || {};
          const last = item.last_event;
          return (
            <div key={role} className="rounded border border-[#1E2230] bg-[#0B0D12] p-3 space-y-2">
              <div className="flex items-center justify-between">
                <h3 className="text-[11px] font-semibold tracking-wider">{role}</h3>
                <Badge
                  variant={
                    item.status === 'VETOED' || item.status === 'REJECTED'
                      ? 'danger'
                      : item.status === 'APPROVED' || item.status === 'FILLED'
                        ? 'success'
                        : item.status === 'IDLE'
                          ? 'neutral'
                          : 'warning'
                  }
                >
                  {item.status || 'IDLE'}
                </Badge>
              </div>
              {role === 'LOGGER' ? (
                <div className="text-[11px] text-zinc-400 space-y-1">
                  <div>
                    persisted events:{' '}
                    <span className="font-mono text-zinc-200">
                      {item.persisted_events ?? 0}
                    </span>
                  </div>
                  <div>last: {timestamp(item.last_event_at)}</div>
                  <p className="text-[10px] text-zinc-500">{item.note}</p>
                </div>
              ) : last ? (() => {
                const reading = agentReading(item);
                return (
                  <div className="text-[11px] space-y-1">
                    <div className="flex flex-wrap gap-1">
                      <Badge variant="neutral">{last.event_type}</Badge>
                      {last.symbol ? <span className="font-mono text-zinc-400">{last.symbol}</span> : null}
                      {reading.run.code ? <span className="font-mono text-zinc-500">{reading.run.code}</span> : null}
                    </div>
                    <div className="text-zinc-300">Decision: {reading.decisionStatus}</div>
                    <p className="text-zinc-400">{last.message}</p>
                    {reading.reasons.length ? (
                      <div>
                        <span className="text-zinc-500">Why: </span>
                        <span className="text-zinc-300">{reading.reasons.join(' · ')}</span>
                      </div>
                    ) : null}
                    {reading.warnings.length || reading.veto ? (
                      <div className="flex flex-wrap gap-1">
                        {reading.veto ? <Badge variant="danger">VETO</Badge> : null}
                        {reading.warnings.map((warning) => (
                          <Badge key={warning} variant="warning">{warning}</Badge>
                        ))}
                      </div>
                    ) : null}
                    {reading.missing ? (
                      <div className="text-amber-300">Missing: {reading.missing}</div>
                    ) : null}
                    {reading.evidence.length ? (
                      <div className="text-zinc-500">
                        Evidence: {reading.evidence.map((ref) => ref.ref || ref.source || 'ref').join(', ')}
                      </div>
                    ) : null}
                    <div className="text-[10px] font-mono text-zinc-500">
                      plan {reading.plan} · signal {reading.signal} · engine {reading.engine}
                    </div>
                    <p className="text-[10px] font-mono text-zinc-500">{timestamp(last.occurred_at)}</p>
                    <details className="text-[10px] text-zinc-500">
                      <summary className="cursor-pointer">Audit JSON</summary>
                      <Detail value={{ run: reading.run, output: reading.output }} />
                    </details>
                  </div>
                );
              })() : (
                <p className="text-[11px] text-zinc-500">
                  No {role} output has been recorded for this account yet.
                </p>
              )}
            </div>
          );
        })}
      </div>
    </Card>
  );
}

function PerformancePanel({ performance, currency }) {
  const metrics = performance || {};
  const states = metrics.metric_states || {};
  return (
    <Card className="p-4 space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold">Account performance</h2>
        <Badge variant="neutral">{metrics.source || 'ACCOUNT'}</Badge>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
        <StatTile label="Balance" value={metricText(metrics.balance, states.balance, currency)} />
        <StatTile label="Equity" value={metricText(metrics.equity, states.equity, currency)} />
        <StatTile
          label="Floating P&L"
          value={metricText(metrics.floating_pnl, states.floating_pnl, currency, { signed: true })}
          tone={Number(metrics.floating_pnl) >= 0 ? 'success' : 'danger'}
        />
        <StatTile
          label="Realised P&L"
          value={metricText(metrics.realised_pnl, states.realised_pnl, currency, { signed: true })}
          tone={Number(metrics.realised_pnl) >= 0 ? 'success' : 'danger'}
        />
        <StatTile
          label="Today"
          value={metricText(metrics.daily_pnl, states.daily_pnl, currency, { signed: true })}
          tone={Number(metrics.daily_pnl) >= 0 ? 'success' : 'danger'}
        />
        <StatTile label="Exposure" value={metricText(metrics.exposure, states.exposure, currency)} />
        <StatTile label="Trades" value={metricNumber(metrics.total_trades, states.total_trades)} />
        <StatTile label="Wins" value={metricNumber(metrics.winning_trades, states.winning_trades)} />
        <StatTile label="Losses" value={metricNumber(metrics.losing_trades, states.losing_trades)} />
        <StatTile
          label="Win rate"
          value={
            metrics.win_rate_pct == null
              ? states.win_rate_pct === 'not_calculated'
                ? 'Not calculated'
                : '—'
              : `${metrics.win_rate_pct}%`
          }
        />
        <StatTile
          label="Profit factor"
          value={
            metrics.profit_factor == null
              ? states.profit_factor === 'not_calculated'
                ? 'Not calculated'
                : '—'
              : metrics.profit_factor
          }
        />
        <StatTile
          label="Max drawdown"
          value={metricText(metrics.max_drawdown, states.max_drawdown, currency)}
        />
      </div>
      {metrics.note ? <p className="text-[11px] text-zinc-500">{metrics.note}</p> : null}
    </Card>
  );
}


const ACCOUNT_FILTERS = [
  { id: 'all', label: 'All accounts' },
  { id: 'PAPER', label: 'Paper Account' },
  { id: 'MT5 DEMO', label: 'MT5 Demo' },
  { id: 'cTRADER DEMO', label: 'cTrader Demo' },
];

function AccountsOverview({ accounts }) {
  return (
    <Card className="p-4 space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold">Accounts in the room</h2>
        <Badge variant="neutral">{accounts.length}</Badge>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-2">
        {accounts.map((account) => (
          <div key={account.id} className="rounded border border-[#1E2230] bg-[#0B0D12] p-3 space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-semibold">{account.name}</h3>
              <Badge variant={account.account_type === 'PAPER' ? 'purple' : 'warning'}>
                {account.account_type}
              </Badge>
            </div>
            <div className="grid grid-cols-2 gap-1 text-[11px] font-mono text-zinc-300">
              <div>balance {money(account.balance, account.currency)}</div>
              <div>equity {money(account.equity, account.currency)}</div>
            </div>
            <div className="flex items-center justify-between text-[10px] text-zinc-500">
              <span>engine {account.engine?.state || 'NO ENGINE'}</span>
              <span>desired {account.engine?.desired_state || '—'}</span>
            </div>
          </div>
        ))}
        {!accounts.length ? (
          <p className="text-xs text-zinc-400">
            No paper or broker demo account is registered. Create one in the account
            registry; the room cannot invent an account.
          </p>
        ) : null}
      </div>
    </Card>
  );
}

export default function LiveTradingRoom() {
  const accountsApi = useApi(() => endpoints.tradingRoomAccounts(), [], { pollMs: 30000 });
  const [typeFilter, setTypeFilter] = useLocalState('mtaagrid_room_account_filter', 'all');
  const [selected, setSelected] = useLocalState('mtaagrid_room_account_v2', '');
  const [eventType, setEventType] = useLocalState('mtaagrid_room_event_type', 'all');
  const [symbol, setSymbol] = useState('all');
  const [search, setSearch] = useState('');
  const [paused, setPaused] = useState(false);
  const [reconnectToken, setReconnectToken] = useState(0);
  const frozenRef = useRef([]);

  const allAccounts = accountsApi.data?.accounts || [];
  const accounts = useMemo(
    () =>
      typeFilter === 'all'
        ? allAccounts
        : allAccounts.filter((row) => row.account_type === typeFilter),
    [allAccounts, typeFilter],
  );

  //: Open on a real account, not the overview. "All accounts" remains an
  //: explicit choice; landing there made the room look empty even when the
  //: paper account had money, prices and agent activity.
  const preferredAccount = useMemo(() => {
    const score = (row) => {
      const stamp = row?.engine?.heartbeat_at || row?.engine?.last_market_data_at;
      const value = Date.parse(stamp || '');
      return Number.isFinite(value) ? value : 0;
    };
    const papers = allAccounts.filter((row) => row.account_type === 'PAPER');
    if (papers.length) {
      return [...papers].sort((a, b) => score(b) - score(a))[0].id;
    }
    return [...allAccounts].sort((a, b) => score(b) - score(a))[0]?.id || 'all';
  }, [allAccounts]);
  const effectiveSelected =
    selected === 'all' || allAccounts.some((row) => row.id === selected)
      ? selected
      : preferredAccount;

  useEffect(() => {
    if (allAccounts.length && selected !== effectiveSelected) {
      setSelected(effectiveSelected);
    }
  }, [allAccounts, selected, effectiveSelected, setSelected]);

  useEffect(() => {
    setPaused(false);
    frozenRef.current = [];
  }, [effectiveSelected]);

  const socket = useTradingRoomSocket(
    effectiveSelected === 'all' ? null : effectiveSelected,
    reconnectToken,
  );
  const fallback = useApi(
    () =>
      effectiveSelected === 'all'
        ? Promise.resolve(null)
        : endpoints.tradingRoomSnapshot(effectiveSelected),
    [effectiveSelected],
    { enabled: effectiveSelected !== 'all' && !socket.snapshot },
  );
  const data = socket.snapshot || fallback.data;
  const allMode = effectiveSelected === 'all' || data?.mode === 'all';
  const connection = CONNECTION[socket.status] || CONNECTION.idle;
  const events = socket.events.length ? socket.events : data?.events || [];

  const togglePause = () => {
    if (!paused) frozenRef.current = events;
    setPaused((value) => !value);
  };
  const visibleEvents = paused ? frozenRef.current : events;


  const symbols = useMemo(() => {
    const found = new Set();
    events.forEach((event) => event.symbol && found.add(event.symbol));
    (data?.market_monitor || []).forEach((row) => row.symbol && found.add(row.symbol));
    return [...found].sort();
  }, [events, data]);

  const filteredEvents = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return visibleEvents
      .filter((event) => eventType === 'all' || event.event_type === eventType)
      .filter((event) => symbol === 'all' || event.symbol === symbol)
      .filter((event) => {
        if (!needle) return true;
        return (
          String(event.message || '').toLowerCase().includes(needle) ||
          String(event.event_type || '').toLowerCase().includes(needle) ||
          String(event.symbol || '').toLowerCase().includes(needle) ||
          String(event.source || '').toLowerCase().includes(needle) ||
          JSON.stringify(event.detail || {}).toLowerCase().includes(needle)
        );
      })
      .slice(0, 300);
  }, [visibleEvents, eventType, symbol, search]);

  const livePositions = useMemo(() => {
    const cursor = data?.cursor || 0;
    const byId = new Map((data?.positions || []).map((row) => [row.position_id, { ...row }]));
    const updates = [...events].filter((event) => event.id > cursor).sort((a, b) => a.id - b.id);
    updates.forEach((event) => {
      if (!event.position_id) return;
      const existing = byId.get(event.position_id);
      if (event.event_type === 'POSITION_OPENED') {
        if (!existing) {
          const item = event.detail || {};
          byId.set(event.position_id, {
            position_id: event.position_id,
            symbol: event.symbol,
            side: item.side,
            strategy: item.strategy,
            entry_price: item.entry_price,
            current_price: item.entry_price,
            stop_price: item.stop_price,
            target_price: item.target_price,
            volume: item.lots,
            unrealised_pnl: 0,
            current_risk: item.risk_amount,
            holding_seconds: 0,
            last_update: event.occurred_at,
            status: 'OPEN',
          });
        }
      } else if (event.event_type === 'POSITION_UPDATED') {
        if (existing) {
          const item = event.detail || {};
          Object.assign(existing, {
            current_price: item.current_price ?? existing.current_price,
            unrealised_pnl: item.unrealised_pnl ?? existing.unrealised_pnl,
            stop_price: item.stop_price ?? existing.stop_price,
            target_price: item.target_price ?? existing.target_price,
            last_update: event.occurred_at,
          });
        }
      } else if (event.event_type === 'STOP_LOSS_UPDATED' && existing) {
        existing.stop_price = event.detail?.stop_price ?? existing.stop_price;
        existing.last_update = event.occurred_at;
      } else if (event.event_type === 'TAKE_PROFIT_UPDATED' && existing) {
        existing.target_price = event.detail?.target_price ?? existing.target_price;
        existing.last_update = event.occurred_at;
      } else if (event.event_type === 'POSITION_PARTIALLY_CLOSED' && existing) {
        existing.volume = event.detail?.remaining_lots ?? existing.volume;
        existing.last_update = event.occurred_at;
      } else if (event.event_type === 'POSITION_CLOSED') {
        byId.delete(event.position_id);
      }
    });
    return [...byId.values()];
  }, [data, events]);

  const liveTape = useMemo(() => {
    const cursor = data?.cursor || 0;
    const byOrder = new Map(
      (data?.execution_tape || []).map((row) => [row.client_order_id, { ...row }]),
    );
    const updates = [...events].filter((event) => event.id > cursor).sort((a, b) => a.id - b.id);
    updates.forEach((event) => {
      if (!event.order_id) return;
      const existing = byOrder.get(event.order_id);
      const item = event.detail || {};
      if (
        (event.event_type === 'ORDER_PREPARED' || event.event_type === 'ORDER_SUBMITTED') &&
        !existing
      ) {
        byOrder.set(event.order_id, {
          client_order_id: event.order_id,
          symbol: event.symbol,
          side: item.side,
          volume: item.volume,
          status: event.event_type === 'ORDER_PREPARED' ? 'prepared' : 'submitted',
          filled_volume: 0,
          label: item.label,
          simulated: item.simulated,
          requested_at: event.occurred_at,
          execution_time: null,
          confirmed_fill: false,
          order_type: item.order_type,
          average_price: null,
          commission: null,
          slippage: null,
          spread: null,
          position_id: null,
        });
      } else if (existing) {
        if (event.event_type === 'ORDER_PREPARED') {
          existing.status = 'prepared';
        } else if (event.event_type === 'ORDER_SUBMITTED') {
          existing.status = 'submitted';
        } else if (event.event_type === 'ORDER_ACCEPTED') {
          existing.status = 'accepted';
        } else if (event.event_type === 'ORDER_FILLED') {
          existing.status = 'filled';
          existing.confirmed_fill = true;
          existing.filled_volume = item.filled_volume ?? existing.filled_volume;
          existing.average_price = item.average_price ?? existing.average_price;
          existing.commission = item.commission ?? existing.commission;
          existing.slippage = item.slippage ?? existing.slippage;
          existing.spread = item.spread ?? existing.spread;
          existing.execution_time = event.occurred_at;
          existing.position_id = item.position_id || existing.position_id;
        } else if (event.event_type === 'ORDER_REJECTED') {
          existing.status = 'rejected';
          existing.code = item.code;
          existing.message = event.message;
        }
      }
    });
    return [...byOrder.values()];
  }, [data, events]);


  const liveClosed = useMemo(() => {
    const cursor = data?.cursor || 0;
    const rows = [...(data?.closed_trades || [])];
    [...events]
      .filter((event) => event.id > cursor && event.event_type === 'POSITION_CLOSED')
      .sort((a, b) => a.id - b.id)
      .forEach((event) => {
        const item = event.detail || {};
        rows.unshift({
          id: event.event_id,
          symbol: event.symbol,
          direction: item.side,
          lots: item.lots,
          exit_price: item.exit_price,
          exit_reason: item.exit_reason,
          pnl: item.pnl,
          closed_at: event.occurred_at,
        });
      });
    return rows;
  }, [data, events]);

  const liveAgents = useMemo(() => {
    const cursor = data?.cursor || 0;
    const agents = { ...(data?.agents || {}) };
    const fresh = [...events].filter((event) => event.id > cursor).sort((a, b) => a.id - b.id);
    fresh.forEach((event) => {
      const role = String(event.source || '').toUpperCase();
      if (!agents[role] || role === 'LOGGER') return;
      agents[role] = {
        ...agents[role],
        last_event: event,
        status: event.event_type.endsWith('_VETOED')
          ? 'VETOED'
          : event.event_type.endsWith('_REJECTED')
            ? 'REJECTED'
            : event.event_type.endsWith('_APPROVED')
              ? 'APPROVED'
              : event.event_type === 'ORDER_FILLED'
                ? 'FILLED'
                : event.event_type === 'MARKET_CONDITION_DETECTED'
                  ? 'DISCOVERED'
                  : 'ACTIVE',
      };
    });
    if (agents.LOGGER) {
      agents.LOGGER = {
        ...agents.LOGGER,
        status: 'PERSISTING',
        persisted_events: (agents.LOGGER.persisted_events || 0) + fresh.length,
      };
    }
    return agents;
  }, [data, events]);

  const liveMonitor = useMemo(() => {
    const cursor = data?.cursor || 0;
    const rows = (data?.market_monitor || []).map((row) => ({ ...row }));
    const bySymbol = new Map(rows.map((row) => [row.symbol, row]));
    [...events]
      .filter((event) => event.id > cursor)
      .sort((a, b) => a.id - b.id)
      .forEach((event) => {
        if (event.event_type === 'MARKET_SCAN_COMPLETED') {
          Object.entries(event.detail?.quotes || {}).forEach(([tickSymbol, quote]) => {
            const target = bySymbol.get(tickSymbol);
            if (!target || !quote) return;
            target.price = quote.price ?? target.price;
            target.bid = quote.bid ?? target.bid;
            target.ask = quote.ask ?? target.ask;
            target.last_scan_at = event.occurred_at;
          });
          return;
        }
        const row = event.symbol ? bySymbol.get(event.symbol) : null;
        if (!row) return;
        if (event.event_type === 'MARKET_CONDITION_DETECTED') {
          const regime = event.detail?.regime;
          row.regime = typeof regime === 'object' ? regime?.primary : regime;
        } else if (event.event_type === 'STRATEGY_SELECTED') {
          const strategy = event.detail?.strategy || event.detail?.key;
          if (strategy && !row.strategies?.includes(strategy)) {
            row.strategies = [...(row.strategies || []), strategy];
          }
        } else if (event.event_type === 'SIGNAL_GENERATED') {
          row.opportunity = 'SIGNAL';
        } else if (event.event_type === 'SIGNAL_REJECTED') {
          row.opportunity = 'REJECTED';
        }
      });
    return rows;
  }, [data, events]);

  const moneyData = data?.money || {};

  const liveMoney = useMemo(() => {
    const cursor = data?.cursor || 0;
    let balance = moneyData.balance;
    let daily = moneyData.daily_pnl;
    [...events]
      .filter((event) => event.id > cursor && event.event_type === 'POSITION_CLOSED')
      .forEach((event) => {
        if (typeof event.detail?.balance === 'number') balance = event.detail.balance;
        if (typeof event.detail?.pnl === 'number') {
          daily = Number(daily || 0) + event.detail.pnl;
        }
      });
    [...events]
      .filter((event) => event.id > cursor && event.event_type === 'MARKET_SCAN_COMPLETED')
      .forEach((event) => {
        if (typeof event.detail?.account_balance === 'number') {
          balance = event.detail.account_balance;
        }
      });
    const complete = livePositions.every(
      (row) => row.unrealised_pnl !== null && row.unrealised_pnl !== undefined,
    );
    const floating = complete
      ? livePositions.reduce((sum, row) => sum + Number(row.unrealised_pnl || 0), 0)
      : moneyData.floating_pnl;
    return {
      ...moneyData,
      balance,
      daily_pnl: daily,
      floating_pnl: floating,
      equity:
        balance !== null &&
        balance !== undefined &&
        floating !== null &&
        floating !== undefined
          ? Number(balance) + Number(floating)
          : moneyData.equity,
    };
  }, [data, events, livePositions, moneyData]);


  const livePerformance = useMemo(() => {
    const base = data?.performance || {};
    const pnls = liveClosed
      .map((row) => Number(row.pnl ?? row.net))
      .filter((value) => Number.isFinite(value));
    const wins = pnls.filter((value) => value > 0);
    const losses = pnls.filter((value) => value < 0);
    const grossProfit = wins.reduce((sum, value) => sum + value, 0);
    const grossLoss = Math.abs(losses.reduce((sum, value) => sum + value, 0));
    return {
      ...base,
      ...liveMoney,
      metric_states: base.metric_states || {},
      total_trades: pnls.length || base.total_trades,
      winning_trades: pnls.length ? wins.length : base.winning_trades,
      losing_trades: pnls.length ? losses.length : base.losing_trades,
      win_rate_pct: pnls.length
        ? Number(((100 * wins.length) / pnls.length).toFixed(2))
        : base.win_rate_pct,
      profit_factor: grossLoss
        ? Number((grossProfit / grossLoss).toFixed(3))
        : base.profit_factor,
    };
  }, [data, liveMoney, liveClosed]);

  const roomAccounts = data?.mode === 'all' ? data.accounts || [] : accounts;
  const currency = data?.account?.currency || data?.money?.currency || 'USD';
  const counts = data?.counts || {};
  const engine = data?.engine || {};
  const autonomous =
    data?.autonomous_state ||
    (engine.desired_state === 'RUNNING' ? 'AUTONOMOUS — STARTING' : 'DISABLED');
  const connectionLabel = data?.connection?.label || '—';

  return (
    <div className="space-y-4">
      <SectionHeader
        title="Live Trading Room"
        subtitle="Monitor the real lifecycle: scan, strategy, agents, risk, execution, position management and exits."
        badge={<Badge variant={connection.variant}>{connection.label}</Badge>}
        right={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              onClick={() => setReconnectToken((value) => value + 1)}
            >
              <RefreshCw className="w-3.5 h-3.5" /> Reconnect
            </Button>
            <Button variant="ghost" onClick={togglePause}>
              {paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
              {paused ? 'Resume feed' : 'Pause feed'}
            </Button>
          </div>
        }
      />

      <ErrorNote
        error={accountsApi.error || fallback.error || socket.error}
        onRetry={() => setReconnectToken((value) => value + 1)}
      />

      <Card className="p-3 space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[10px] uppercase tracking-wider text-zinc-500">
            Account filter
          </span>
          {ACCOUNT_FILTERS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                const nextAccounts =
                  item.id === 'all'
                    ? allAccounts
                    : allAccounts.filter((row) => row.account_type === item.id);
                const next =
                  nextAccounts.find((row) => row.account_type === 'PAPER') ||
                  nextAccounts[0];
                setTypeFilter(item.id);
                setSelected(next?.id || 'all');
              }}
              className={`px-2.5 py-1 rounded border text-[11px] ${
                typeFilter === item.id
                  ? 'border-violet-500/50 bg-violet-600/15 text-violet-200'
                  : 'border-[#252A3C] bg-[#0B0D12] text-zinc-300 hover:bg-[#151822]'
              }`}
            >
              {item.label}
            </button>
          ))}
          <label className="ml-auto flex items-center gap-2 text-[11px] text-zinc-400">
            Account
            <select
              className="bg-[#0B0D12] border border-[#252A3C] rounded px-2 py-1 text-[11px] text-zinc-200"
              value={effectiveSelected}
              onChange={(event) => setSelected(event.target.value)}
            >
              <option value="all">All accounts</option>
              {accounts.map((account) => (
                <option key={account.id} value={account.id}>
                  {account.name} · {account.account_type}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-[10px] font-mono text-zinc-500">
          <span className="flex items-center gap-1">
            {socket.status === 'live' ? (
              <Wifi className="w-3 h-3 text-emerald-400" />
            ) : (
              <WifiOff className="w-3 h-3 text-rose-400" />
            )}
            {connection.label}
          </span>
          <span>cursor {socket.cursor}</span>
          <span>last event {timestamp(socket.lastEventAt || data?.last_event_at)}</span>
          <span>accounts {allAccounts.length}</span>
          <span>feed {paused ? 'PAUSED (trading continues)' : 'DISPLAYING'}</span>
        </div>
      </Card>

      {!allMode ? <StatusRail socket={socket} data={data} /> : null}

      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-[#1E2230]">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold">Real-time activity stream</h2>
            <Badge variant={paused ? 'warning' : 'success'}>
              {paused ? 'PAUSED' : 'STREAMING'}
            </Badge>
          </div>
          <span className="text-[10px] font-mono text-zinc-500">
            {filteredEvents.length} shown · {events.length} buffered
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2 px-4 py-2 border-b border-[#1E2230] bg-[#0B0D12]">
          <select
            className="bg-[#0B0D12] border border-[#252A3C] rounded px-2 py-1 text-[11px] text-zinc-200"
            value={eventType}
            onChange={(event) => setEventType(event.target.value)}
          >
            {TYPE_GROUPS.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
          <select
            className="bg-[#0B0D12] border border-[#252A3C] rounded px-2 py-1 text-[11px] text-zinc-200"
            value={symbol}
            onChange={(event) => setSymbol(event.target.value)}
          >
            <option value="all">All symbols</option>
            {symbols.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
          <input
            className="flex-1 min-w-[12rem] bg-[#0B0D12] border border-[#252A3C] rounded px-2 py-1 text-[11px] text-zinc-200"
            placeholder="Search event type, source, message or detail…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <div className="max-h-[28rem] overflow-y-auto">
          {filteredEvents.length ? (
            filteredEvents.map((event) => <EventRow key={event.event_id} event={event} />)
          ) : (
            <div className="p-6 text-center text-xs text-zinc-400">
              {events.length
                ? 'No event matches these filters.'
                : 'No lifecycle event has been recorded yet. An autonomous engine waiting for an opportunity is healthy; the feed will fill when it scans or trades.'}
            </div>
          )}
        </div>
      </Card>

      {effectiveSelected !== 'all' && !data ? (
        <Loading label="Reading this account…" />
      ) : null}
      {allMode ? (
        <Callout tone="info" title="Select an account for the full room">
          The all-accounts view is the live stream and per-account overview. Choose
          Paper Account, MT5 Demo or cTrader Demo above to see money, positions,
          execution tape, market monitor and agent activity.
        </Callout>
      ) : null}
      {allMode ? <AccountsOverview accounts={roomAccounts} /> : null}

      {!allMode && data ? (
        <div className="space-y-3">
          <Card className="p-4 space-y-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold">
                  {data.account?.name || 'Selected account'}
                </h2>
                <p className="text-[11px] text-zinc-400">
                  {data.account?.account_type} · {connectionLabel} ·{' '}
                  {data.account?.strategy_key || 'no strategy'} · engine{' '}
                  {engine.state || 'NO ENGINE'}
                  {engine.live ? ' (live)' : ''}
                </p>
              </div>
              <Badge
                variant={
                  autonomous === 'AUTONOMOUS — ACTIVE'
                    ? 'success'
                    : autonomous === 'AUTONOMOUS — WAITING'
                      ? 'warning'
                      : autonomous === 'ERROR'
                        ? 'danger'
                        : 'neutral'
                }
              >
                {autonomous}
              </Badge>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2">
              <StatTile
                label="Balance"
                value={metricText(
                  liveMoney.balance,
                  liveMoney.metric_states?.balance,
                  currency,
                )}
              />
              <StatTile
                label="Equity"
                value={metricText(
                  liveMoney.equity,
                  liveMoney.metric_states?.equity,
                  currency,
                )}
              />
              <StatTile
                label="Free margin"
                value={metricText(
                  liveMoney.free_margin,
                  liveMoney.metric_states?.free_margin,
                  currency,
                )}
              />
              <StatTile
                label="Used margin"
                value={metricText(
                  liveMoney.used_margin,
                  liveMoney.metric_states?.used_margin,
                  currency,
                )}
              />
              <StatTile
                label="Floating P&L"
                value={metricText(
                  liveMoney.floating_pnl,
                  liveMoney.metric_states?.floating_pnl,
                  currency,
                  { signed: true },
                )}
                tone={Number(liveMoney.floating_pnl) >= 0 ? 'success' : 'danger'}
              />
              <StatTile
                label="Realised P&L"
                value={metricText(
                  liveMoney.realised_pnl,
                  liveMoney.metric_states?.realised_pnl,
                  currency,
                  { signed: true },
                )}
                tone={Number(liveMoney.realised_pnl) >= 0 ? 'success' : 'danger'}
              />
              <StatTile
                label="Daily P&L"
                value={metricText(
                  liveMoney.daily_pnl,
                  liveMoney.metric_states?.daily_pnl,
                  currency,
                  { signed: true },
                )}
                tone={Number(liveMoney.daily_pnl) >= 0 ? 'success' : 'danger'}
              />
              <StatTile label="Open positions" value={counts.open_positions ?? 0} />
              <StatTile label="Monitored" value={counts.monitored_instruments ?? 0} />
              <StatTile
                label="Last heartbeat"
                value={timestamp(data.last_heartbeat)}
              />
            </div>
            <div className="flex flex-wrap gap-3 text-[10px] font-mono text-zinc-500">
              <span>desired {engine.desired_state || '—'}</span>
              <span>last market data {timestamp(engine.last_market_data_at)}</span>
              <span>last execution {timestamp(engine.last_execution_at)}</span>
              <span>pending orders {counts.pending_orders ?? 0}</span>
              <span>cursor {data.cursor}</span>
            </div>
          </Card>

          {data.warnings?.length ? (
            <Callout tone="info" title="Room notices">
              <ul className="list-disc pl-4 space-y-1">
                {data.warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </ul>
            </Callout>
          ) : null}

          <PerformancePanel performance={livePerformance} currency={currency} />
          <PositionsTable rows={livePositions} events={events} currency={currency} />
          <ExecutionTape rows={liveTape} currency={currency} />
          <MarketMonitor rows={liveMonitor} />
          <AgentActivity agents={liveAgents} />

          <Card className="overflow-hidden">
            <div className="flex items-center justify-between px-4 py-3 border-b border-[#1E2230]">
              <h2 className="text-sm font-semibold">Closed trades</h2>
              <Badge variant="neutral">{liveClosed.length} RECENT</Badge>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400">
                  <tr>
                    <th className={`${TH} pl-3`}>Closed</th>
                    <th className={TH}>Symbol</th>
                    <th className={TH}>Side</th>
                    <th className={TH}>Volume</th>
                    <th className={TH}>Exit</th>
                    <th className={TH}>Reason</th>
                    <th className={`${TH} pr-3 text-right`}>Net</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#181C28] font-mono">
                  {liveClosed.map((row) => (
                    <tr key={row.id || row.client_order_id} className="hover:bg-[#151822]">
                      <td className={`${TD} pl-3 text-zinc-400`}>
                        {timestamp(row.closed_at)}
                      </td>
                      <td className={`${TD} font-sans font-semibold`}>{row.symbol}</td>
                      <td className={TD}>{row.direction || row.side || '—'}</td>
                      <td className={TD}>{row.lots ?? row.volume ?? '—'}</td>
                      <td className={TD}>
                        {price(row.exit_price ?? row.average_price)}
                      </td>
                      <td className={`${TD} text-zinc-400`}>{row.exit_reason || '—'}</td>
                      <td
                        className={`${TD} pr-3 text-right ${
                          Number(row.pnl ?? row.net) >= 0
                            ? 'text-emerald-400'
                            : 'text-rose-400'
                        }`}
                      >
                        {signedMoney(row.pnl ?? row.net, currency)}
                      </td>
                    </tr>
                  ))}
                  {!liveClosed.length ? (
                    <tr>
                      <td colSpan="7" className="py-6 text-center text-muted font-sans">
                        No closed trade has been recorded for this account.
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </Card>

          <Callout tone="locked" title="Monitoring never bypasses a control">
            This page reads the backend. It cannot submit, amend or close an order,
            and a paused feed pauses only the display — the engine keeps trading.
            Every event shown was written by the component that performed the action.
          </Callout>
        </div>
      ) : null}
    </div>
  );
}


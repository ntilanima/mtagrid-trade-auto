/**
 * Execution Centre — the lifecycle of every broker order.
 *
 * Read-only by design. `/api/autotrader` answers "what is the posture now?";
 * this page answers "what happened to this order?", from the append-only
 * `execution_events` log plus the ledger row.
 *
 * Two honesty rules the UI enforces:
 *  - an order recorded before the event log existed is marked as such, never
 *    dressed up with a fabricated history;
 *  - a stage is shown only when the server recorded it, so "position" appears
 *    after a broker fill, not after a request was accepted.
 */
import { useMemo, useState } from 'react';
import { AlertTriangle, ListChecks, RefreshCw } from 'lucide-react';
import { Badge, Button, Callout, Card, Drawer, ErrorNote, Loading, SectionHeader, StatTile, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { number, price, timestamp } from '../lib/format.js';

const STAGE_LABELS = {
  signal: 'Signal',
  risk: 'Risk',
  authorisation: 'Authorisation',
  submission: 'Submitted',
  acknowledgement: 'Acknowledged',
  position: 'Position',
  modification: 'Modified',
  closure: 'Closed',
  reconciliation: 'Reconciled',
};

const STAGE_TONES = {
  ok: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
  info: 'border-zinc-600/60 bg-zinc-800/40 text-zinc-300',
  pending: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
  rejected: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
  uncertain: 'border-violet-500/40 bg-violet-500/10 text-violet-300',
};

//: ``partial`` is a real ledger status (``OPEN_STATUSES`` in app/execution/state.py);
//: ``partially_filled`` was never written by anything and left a partial fill looking
//: neutral. ``reserved`` likewise had no tone at all.
const STATUS_TONES = {
  filled: 'success',
  partial: 'success',
  partially_filled: 'success',
  closed: 'neutral',
  reserved: 'warning',
  submitted: 'warning',
  accepted: 'warning',
  pending: 'warning',
  rejected: 'danger',
  uncertain: 'danger',
  timeout: 'danger',
  unknown: 'neutral',
};

//: The ledger stores 0 for "not recorded" (stop and target on the rows that predate the
//: field), and 0.00000 in a price column is indistinguishable from a real value.
function priceOrDash(value) {
  return Number(value) > 0 ? price(value) : '—';
}

function statusTone(status) {
  return STATUS_TONES[String(status || '').toLowerCase()] || 'neutral';
}

function StageTrack({ stages, seen }) {
  const order = (seen && seen.length ? seen : Object.keys(stages || {}));
  if (!order.length) {
    return <p className="text-[11px] text-muted">No lifecycle events recorded for this order.</p>;
  }
  return (
    <ol className="flex flex-wrap items-center gap-1.5">
      {order.map((stage, index) => {
        const outcome = stages?.[stage] || 'info';
        return (
          <li key={`${stage}-${index}`} className="flex items-center gap-1.5">
            <span
              className={`px-2 py-0.5 rounded border text-[10px] font-mono uppercase tracking-wide ${
                STAGE_TONES[outcome] || STAGE_TONES.info
              }`}
              title={`${STAGE_LABELS[stage] || stage}: ${outcome}`}
            >
              {STAGE_LABELS[stage] || stage}
            </span>
            {index < order.length - 1 ? <span className="text-muted text-[10px]">→</span> : null}
          </li>
        );
      })}
    </ol>
  );
}

function Detail({ label, value, mono = true }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <dt className="text-muted">{label}</dt>
      <dd className={`text-zinc-300 ${mono ? 'font-mono' : ''}`}>{value}</dd>
    </div>
  );
}

//: Realised money is signed and never defaulted: an unreported cost is an em
//: dash, because "the broker charged nothing" and "the broker did not say" are
//: different facts.
function signedAmount(value) {
  if (value === null || value === undefined) return '—';
  const amount = Number(value);
  if (!Number.isFinite(amount)) return '—';
  const sign = amount > 0 ? '+' : amount < 0 ? '−' : '';
  return `${sign}${Math.abs(amount).toFixed(2)}`;
}

function EventRow({ event, index }) {
  const outcome = STAGE_TONES[event.outcome] || STAGE_TONES.info;
  return (
    <li className="flex flex-col sm:flex-row sm:items-baseline gap-1 sm:gap-2 py-1 border-b border-[#1A1E29] last:border-0">
      <span className="text-[10px] font-mono text-muted shrink-0 w-40">
        {index}. {timestamp(event.at)}
      </span>
      <Badge variant="neutral" className={`${outcome} shrink-0`}>
        {STAGE_LABELS[event.stage] || event.stage}
      </Badge>
      <span className="text-[11px] text-zinc-300 min-w-0 break-words">
        {event.code ? <span className="font-mono text-zinc-400">{event.code} · </span> : null}
        {event.message || '—'}
      </span>
    </li>
  );
}
/**
 * The five stages a broker order passes through, summarised for the window on
 * screen.
 *
 * Each node reports what the payload proves and nothing else. A stage nothing
 * recorded says so — ``none in window``, ``log unavailable`` — rather than
 * turning green, because a green stage is read as "this happened".
 */
function PipelineStrip({ data, summary, rows }) {
  const eventsAvailable = data?.events_available !== false;
  const ledgerAvailable = data?.ledger_available !== false;
  const rejected = rows.filter((row) => String(row.status || '').toLowerCase() === 'rejected').length;
  const acknowledged = rows.filter((row) => Boolean(row.broker_order_id)).length;
  const filled = summary.filled ?? 0;
  const uncertain = summary.uncertain ?? 0;

  const nodes = [
    {
      key: 'signal',
      label: 'Signal',
      status: eventsAvailable ? 'RECORDED' : 'UNKNOWN',
      tone: eventsAvailable ? ((summary.total ?? 0) > 0 ? 'success' : 'neutral') : 'warning',
      value: eventsAvailable ? `${summary.total ?? 0} in window` : 'lifecycle log unavailable',
      detail: 'Recorded before an order exists; the row below is the reservation, not the signal.',
    },
    {
      key: 'risk',
      label: 'Risk gate',
      status: rejected ? 'REFUSED' : 'NO REFUSAL',
      tone: rejected ? 'danger' : 'success',
      value: rejected ? `${rejected} refused` : 'none in window',
      detail: 'A refusal is a decision, not an error — and nothing refused reaches a broker.',
    },
    {
      key: 'reservation',
      label: 'Ledger reservation',
      status: ledgerAvailable ? 'AVAILABLE' : 'UNKNOWN',
      tone: ledgerAvailable ? 'success' : 'warning',
      value: ledgerAvailable ? 'idempotency keys reserve' : 'ledger unavailable',
      detail: 'The key is reserved before the broker is contacted, so a retry cannot duplicate.',
    },
    {
      key: 'broker',
      label: 'Broker acknowledgement',
      status: acknowledged ? 'ACKNOWLEDGED' : 'NONE',
      tone: acknowledged ? 'success' : 'neutral',
      value: acknowledged ? `${acknowledged} with a broker order id` : 'none in window',
      detail: 'A broker order id exists only because the broker answered.',
    },
    {
      key: 'position',
      label: 'Position / closure',
      status: uncertain ? 'UNSETTLED' : filled || (summary.closed ?? 0) ? 'SETTLED' : 'NONE',
      tone: uncertain ? 'danger' : filled || (summary.closed ?? 0) ? 'success' : 'neutral',
      value: `${filled} filled · ${summary.closed ?? 0} closed`,
      detail: 'A position appears after a fill, never merely because a request was accepted.',
    },
  ];

  return (
    <Card className="p-3.5 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Boundary pipeline</h2>
        <span className="text-[10px] font-mono text-muted">
          {rows.length} row{rows.length === 1 ? '' : 's'} in this window · nothing here is predicted
        </span>
      </div>
      <ol className="grid grid-cols-1 sm:grid-cols-3 xl:grid-cols-5 gap-2">
        {nodes.map((node, index) => (
          <li key={node.key} className="p-2.5 rounded-lg bg-[#0B0D12] border border-[#1E2230] space-y-1.5">
            <div className="flex items-center justify-between gap-1">
              <span className="text-[10px] font-mono text-muted">{index + 1}</span>
              <Badge variant={node.tone}>{node.status}</Badge>
            </div>
            <div className="text-[11px] font-semibold text-zinc-200">{node.label}</div>
            <div className="text-[11px] font-mono text-zinc-400 break-words">{node.value}</div>
            <p className="text-[10px] text-muted leading-snug">{node.detail}</p>
          </li>
        ))}
      </ol>
    </Card>
  );
}

export default function ExecutionCentre({ notify }) {
  const [filters, setFilters] = useState({ broker: '', status: '', limit: 25 });
  //: The full record for one order: every ledger field plus the whole lifecycle,
  //: which a card cannot fit without turning the list into a wall of JSON.
  const [openRow, setOpenRow] = useState(null);
  const executions = useApi(
    () => endpoints.executions(filters),
    [filters.broker, filters.status, filters.limit],
    { pollMs: 15000 }
  );

  const data = executions.data;
  const summary = data?.summary || {};
  const rows = data?.executions || [];
  const unavailable = useMemo(() => Boolean(data && data.events_available === false), [data]);

  const setFilter = (key, value) => setFilters((prev) => ({ ...prev, [key]: value }));

  const refresh = async () => {
    try {
      await executions.refresh();
      notify?.('Execution timeline refreshed');
    } catch (err) {
      notify?.(err.message || 'Could not refresh the execution timeline', 'error');
    }
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Execution Centre"
        subtitle="Every broker order and the path that produced it: signal → risk → authorisation → submission → acknowledgement → position → modification → closure → reconciliation. Server-recorded and append-only."
        badge={<Badge variant="success">READ-ONLY</Badge>}
        right={
          <Button variant="secondary" onClick={refresh} disabled={executions.loading}>
            <RefreshCw className={`w-3.5 h-3.5 ${executions.loading ? 'animate-spin' : ''}`} /> Refresh
          </Button>
        }
      />

      <Callout tone="info" title="What this page can and cannot do">
        It never places, modifies or closes an order: those paths live on the Automated Trading page
        behind their own confirmation. A stage is shown only when the server recorded it, so Position
        appears after a broker fill — never merely because a request was accepted.
      </Callout>

      {unavailable ? (
        <div className="p-2.5 rounded-lg border border-amber-500/30 bg-amber-500/10 text-[11px] text-amber-200 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>
            The lifecycle log is unavailable, so orders are shown from the ledger alone and the stage
            tracker may be incomplete. Recording resumes when the event table is reachable.
          </span>
        </div>
      ) : null}

      {summary.uncertain > 0 ? (
        <div className="p-2.5 rounded-lg border border-rose-500/30 bg-rose-500/10 text-[11px] text-rose-200 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>
            <span className="font-semibold">
              {summary.uncertain} order{summary.uncertain === 1 ? '' : 's'} the broker never confirmed.
            </span>{' '}
            An uncertain submission may or may not exist at the broker, so the ledger cannot be
            trusted for those rows. Run <span className="font-mono">Reconcile</span> on Automated
            Trading before acting on this history — this page is read-only and will not guess.
          </span>
        </div>
      ) : null}

      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
        {/*: The provenance label is part of each tile: a fill is broker money, a
            refusal is the gate's decision, and neither is this page's own count. */}
        <StatTile label="Executions" value={summary.total ?? 0} source="LEDGER" />
        <StatTile label="Filled" value={summary.filled ?? 0} tone="positive" source="BROKER" />
        <StatTile label="Rejected" value={summary.rejected ?? 0} tone="negative" source="GATE" />
        <StatTile label="Open" value={summary.open ?? 0} tone="warning" source="LEDGER" />
        <StatTile label="Closed" value={summary.closed ?? 0} source="BROKER" />
        <StatTile label="Uncertain" value={summary.uncertain ?? 0} tone="negative" source="RECONCILE" />
      </div>
      {/* These counts are computed from the rows below, not from all history: the window
          selector changes them. Saying so beats leaving "Executions 10" to be read as
          "there are ten". */}
      <p className="text-[10px] text-muted -mt-3">
        Counts describe the executions shown below (window: {data?.limit ?? filters.limit}), not all
        history.
      </p>

      <PipelineStrip data={data} summary={summary} rows={rows} />

      {data?.events_durable === false ? (
        <div className="p-2.5 rounded-lg border border-amber-500/30 bg-amber-500/10 text-[11px] text-amber-200 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>
            The lifecycle log is held in memory: these events are lost when the process restarts, and
            only the ledger row survives.
          </span>
        </div>
      ) : null}


      <Card className="p-3">
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-[11px] text-zinc-400">
            <span className="block mb-1">Broker</span>
            <select
              className={inputClass}
              value={filters.broker}
              onChange={(event) => setFilter('broker', event.target.value)}
            >
              <option value="">All brokers</option>
              <option value="mt5">MetaTrader 5</option>
              <option value="ctrader">cTrader</option>
            </select>
          </label>
          <label className="text-[11px] text-zinc-400">
            <span className="block mb-1">Status</span>
            <select
              className={inputClass}
              value={filters.status}
              onChange={(event) => setFilter('status', event.target.value)}
            >
              <option value="">Any status</option>
              {(data?.status_options || []).map((status) => (
                <option key={status} value={status}>
                  {(STAGE_LABELS[status] || status).replace(/_/g, ' ')}
                </option>
              ))}
            </select>
          </label>
          <label className="text-[11px] text-zinc-400">
            <span className="block mb-1">Window</span>
            <select
              className={inputClass}
              value={filters.limit}
              onChange={(event) => setFilter('limit', Number(event.target.value))}
            >
              <option value={10}>10 executions</option>
              <option value={25}>25 executions</option>
              <option value={50}>50 executions</option>
            </select>
          </label>
          <span className="text-[11px] text-muted font-mono ml-auto">
            {data ? `${data.count} shown · ${timestamp(data.generated_at)}` : '—'}
          </span>
        </div>
      </Card>

      <ErrorNote
        error={executions.error}
        onRetry={() => {
          executions.refresh();
        }}
      />

      {executions.loading && !data ? <Loading label="Reading the execution log…" /> : null}

      {!executions.loading && data && !rows.length ? (
        <Card className="p-6 text-center space-y-1">
          <ListChecks className="w-6 h-6 text-muted mx-auto" />
          <p className="text-sm text-zinc-300">No executions match this filter.</p>
          <p className="text-[11px] text-muted">
            An order appears here as soon as the engine reserves an idempotency key for a signal.
          </p>
        </Card>
      ) : null}


      <div className="space-y-3">
        {rows.map((row) => (
          <Card key={`${row.client_order_id}-${row.broker}`} className="p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="font-mono text-sm font-semibold text-zinc-100">
                  {row.symbol || '—'}
                </span>
                <Badge
                  variant={row.side === 'buy' ? 'success' : row.side === 'sell' ? 'danger' : 'neutral'}
                >
                  {(row.side || '—').toUpperCase()}
                </Badge>
                <span className="text-[11px] font-mono text-zinc-400">
                  {Number(row.volume) > 0 ? `${number(row.volume, 2)} lots` : '—'}
                  {row.filled_volume ? ` · filled ${number(row.filled_volume, 2)}` : ''}
                </span>
                <Badge variant="purple">{row.broker || 'unknown'}</Badge>
                <Badge variant={statusTone(row.status)}>
                  {String(row.status || 'unknown').toUpperCase()}
                </Badge>
                {row.disputed ? (
                  <Badge
                    variant="danger"
                    title="reconciliation could not match this order to a broker position"
                  >
                    DISPUTED
                  </Badge>
                ) : null}
                {row.derived_from_ledger ? <Badge variant="warning">LEDGER ONLY</Badge> : null}
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <span className="text-[10px] font-mono text-muted">
                  {timestamp(row.last_at)}
                  {row.latency_ms !== null && row.latency_ms !== undefined
                    ? ` · ${number(row.latency_ms / 1000, 2)} s end-to-end`
                    : ''}
                </span>
                <Button variant="ghost" className="!px-2 !py-1" onClick={() => setOpenRow(row)}>
                  Full record
                </Button>
              </div>
            </div>

            <StageTrack stages={row.stages} seen={row.stages_seen} />

            <dl className="grid grid-cols-1 sm:grid-cols-3 gap-x-4 gap-y-1 text-[11px]">
              <Detail label="Stop" value={priceOrDash(row.stop_price)} />
              <Detail label="Target" value={priceOrDash(row.target_price)} />
              <Detail label="Average fill" value={priceOrDash(row.average_price)} />
              <Detail label="Broker order" value={row.broker_order_id || '—'} />
              <Detail label="Strategy" value={row.signal?.strategy || '—'} />
              <Detail label="Last code" value={row.code || '—'} />
              <Detail label="Commission" value={signedAmount(row.commission)} />
              <Detail label="Swap" value={signedAmount(row.swap)} />
              <Detail label="Realised P/L" value={signedAmount(row.profit)} />
            </dl>

            {row.message ? <p className="text-[11px] text-zinc-400">{row.message}</p> : null}

            {row.disputed ? (
              <p className="text-[11px] text-rose-300/90">
                Reconciliation could not match this order to a position at the broker. The status
                above is the ledger&apos;s last written state, which reconciliation does not rewrite,
                so treat the broker side of this execution as unknown until a reconcile run
                settles it.
              </p>
            ) : null}

            {row.derived_from_ledger ? (
              <p className="text-[11px] text-amber-300/80">
                No lifecycle events exist for this order (it predates the event log). The tracker is
                left empty rather than inferred.
              </p>
            ) : null}

            {row.events?.length ? (
              <details className="pt-1">
                <summary className="cursor-pointer text-[11px] text-zinc-400">
                  {row.events.length} lifecycle event{row.events.length === 1 ? '' : 's'}
                  {row.signal?.bar_time ? (
                    <span className="text-muted"> · bar {timestamp(row.signal.bar_time)}</span>
                  ) : null}
                </summary>
                <ul className="mt-1">
                  {row.events.map((event, index) => (
                    <EventRow key={event.id ?? index} event={event} index={index + 1} />
                  ))}
                </ul>
              </details>
            ) : null}

            <p className="text-[10px] font-mono text-muted truncate">{row.client_order_id}</p>
          </Card>
        ))}
      </div>

      {openRow ? (
        <Drawer
          open
          width="max-w-lg"
          title={`${openRow.symbol || '—'} · ${String(openRow.side || '—').toUpperCase()}`}
          subtitle={`${openRow.broker || 'unknown broker'} · ${openRow.client_order_id}`}
          badge={<Badge variant={statusTone(openRow.status)}>{String(openRow.status || 'unknown').toUpperCase()}</Badge>}
          onClose={() => setOpenRow(null)}
          footer={
            <Button variant="ghost" onClick={() => setOpenRow(null)}>
              Close
            </Button>
          }
        >
          <div className="space-y-1">
            <div className="text-[11px] uppercase tracking-wider text-zinc-400">Lifecycle</div>
            <StageTrack stages={openRow.stages} seen={openRow.stages_seen} />
            {openRow.derived_from_ledger ? (
              <p className="text-[11px] text-amber-300/80">
                No lifecycle events exist for this order (it predates the event log). The tracker is
                left empty rather than inferred.
              </p>
            ) : null}
          </div>

          <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5 font-mono text-[11px]">
            {[
              ['Volume', Number(openRow.volume) > 0 ? `${number(openRow.volume, 2)} lots` : '—'],
              ['Filled volume', openRow.filled_volume ? number(openRow.filled_volume, 2) : '—'],
              ['Stop', priceOrDash(openRow.stop_price)],
              ['Target', priceOrDash(openRow.target_price)],
              ['Average fill', priceOrDash(openRow.average_price)],
              ['Broker order', openRow.broker_order_id || '—'],
              ['Strategy', openRow.signal?.strategy || '—'],
              ['Last code', openRow.code || '—'],
              ['Commission', signedAmount(openRow.commission)],
              ['Swap', signedAmount(openRow.swap)],
              ['Realised P/L', signedAmount(openRow.profit)],
              ['Last event', timestamp(openRow.last_at)],
            ].map(([label, value]) => (
              <div key={label} className="flex items-baseline justify-between gap-2 border-b border-[#181C28] py-1">
                <dt className="text-muted">{label}</dt>
                <dd className="text-zinc-200 text-right break-all">{value ?? '—'}</dd>
              </div>
            ))}
          </dl>

          {openRow.message ? <p className="text-[11px] text-zinc-300">{openRow.message}</p> : null}

          {openRow.events?.length ? (
            <div className="space-y-1">
              <div className="text-[11px] uppercase tracking-wider text-zinc-400">
                {openRow.events.length} lifecycle event{openRow.events.length === 1 ? '' : 's'}
              </div>
              <ul>
                {openRow.events.map((event, index) => (
                  <EventRow key={event.id ?? index} event={event} index={index + 1} />
                ))}
              </ul>
            </div>
          ) : null}

          <div className="space-y-1">
            <div className="text-[11px] uppercase tracking-wider text-zinc-400">Stored record</div>
            <pre className="p-2 rounded-lg bg-[#0B0D12] border border-[#1E2230] text-[10px] leading-relaxed overflow-x-auto text-zinc-400">
              {JSON.stringify(openRow, null, 2)}
            </pre>
            <p className="text-[10px] text-muted">
              Append-only: this is what the ledger and the event log hold. The Execution Centre cannot
              edit an execution.
            </p>
          </div>
        </Drawer>
      ) : null}
    </div>
  );
}


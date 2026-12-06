/**
 * Command Centre — the whole deployment in one durable snapshot.
 *
 * Everything on this page comes from `/api/command-centre`, which reads the
 * platform's own records: engine states, the order ledger, the event stream, each
 * account's trading day, realised performance and the notification counters. It
 * performs no broker I/O, and the page says so instead of implying a live balance
 * it never read. Broker positions stay one click away on the account page.
 */
import { Activity, Bell, Gauge, Plus, RefreshCw, ShieldAlert, Wallet } from 'lucide-react';
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  Badge,
  Button,
  Callout,
  Card,
  EmptyState,
  ErrorNote,
  Loading,
  SectionHeader,
  StatTile,
} from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { money, signedMoney, timestamp, titleCase } from '../lib/format.js';

const STATE_TONE = {
  RUNNING: 'success',
  PAUSED: 'warning',
  ERROR: 'danger',
  STARTING: 'purple',
  STOPPING: 'warning',
  RECOVERING: 'warning',
  STOPPED: 'neutral',
};

//: The console's scopes, in the order every other page uses. They are now a
//: *fallback*: a scope with no registered account still gets a row, so the live
//: scopes — whose entire purpose is to be visibly refused — never disappear. A
//: scope that **does** have accounts is represented by one row per account, not
//: one row for all of them: two cTrader demo accounts used to collapse into a
//: single row and the second one's engine was invisible here.
const SCOPES = [
  { id: 'paper', label: 'Paper account', kind: 'paper' },
  { id: 'ctrader_demo', label: 'cTrader demo', broker: 'ctrader', environment: 'demo' },
  { id: 'ctrader_live', label: 'cTrader live', broker: 'ctrader', environment: 'live' },
  { id: 'mt5_demo', label: 'MT5 demo', broker: 'mt5', environment: 'demo' },
  { id: 'mt5_live', label: 'MT5 live', broker: 'mt5', environment: 'live' },
];

//: How a readiness reason reads. ``LIVE_TRADING_LOCKED`` is neutral rather than a
//: warning: it is this build's intended posture, not something to fix.
const READINESS_TONE = {
  READY: 'success',
  NO_SESSION: 'warning',
  NO_ROUTED_ACCOUNT: 'warning',
  LIVE_TRADING_LOCKED: 'neutral',
  LEDGER_ONLY: 'neutral',
  NOT_REGISTERED: 'neutral',
};

function readableReason(reason) {
  if (!reason) return '—';
  return String(reason).replace(/_/g, ' ');
}

/** Per-account readiness from ``/api/accounts/{id}/readiness``, or the scope's reason. */
function accountReadinessCell(scopeId, report, ready, blocked) {
  if (report && !report.error) {
    if (report.ready) {
      return {
        text: 'READY',
        tone: READINESS_TONE.READY,
        why: 'Every gate this account is checked against is open. Readiness is a diagnosis, not an order.',
      };
    }
    const failing = (report.gates || []).filter((gate) => !gate.ok);
    return {
      text: failing.length ? readableReason(failing[0].gate) : 'BLOCKED',
      tone: 'warning',
      why:
        failing.map((gate) => `${gate.gate}: ${gate.detail}`).join('; ') ||
        report.note ||
        'At least one gate is closed.',
    };
  }
  if (ready.has(scopeId)) {
    return {
      text: 'READY',
      tone: READINESS_TONE.READY,
      why: 'The server reports this account scope as ready to trade.',
    };
  }
  if (blocked[scopeId]) {
    return {
      text: readableReason(blocked[scopeId]),
      tone: READINESS_TONE[blocked[scopeId]] || 'warning',
      why: `The server reports ${blocked[scopeId]} for this account's scope.`,
    };
  }
  if (report?.error) {
    return {
      text: 'UNKNOWN',
      tone: 'warning',
      why: `Readiness could not be read: ${report.error}`,
    };
  }
  return {
    text: 'NOT REPORTED',
    tone: 'warning',
    why: 'The status payload reported neither ready nor blocked for this account.',
  };
}

/**
 * One row per **registered account**, plus one per scope that has none.
 *
 * ``/api/command-centre`` lists the accounts and their engines, ``/api/status``
 * says which *scopes* may take an order right now and
 * ``/api/accounts/{id}/readiness`` answers it for one account. All three are
 * used; an account with no readiness report falls back to its scope's reason and
 * the row says so rather than inventing a verdict.
 */
function buildAccountRows(snapshotAccounts, automation, paper, reports = {}) {
  const accounts = snapshotAccounts || [];
  const ready = new Set(automation?.accounts?.ready || []);
  const blocked = automation?.accounts?.blocked || {};
  const covered = new Set(accounts.map((account) => `${account.broker}_${account.environment}`));

  const paperRow = {
    id: 'paper',
    label: 'Paper account',
    sub: `${paper?.currency || 'USD'} · internal ledger, no broker order`,
    registered: true,
    engine: null,
    stateLabel: 'LEDGER',
    stateTone: 'neutral',
    readiness: {
      text: 'LEDGER ONLY',
      tone: READINESS_TONE.LEDGER_ONLY,
      why: 'The paper ledger never places a broker order, so it is not part of automation readiness.',
    },
    ticks: null,
    orders: null,
    heartbeat: null,
    risk: { text: '—', tone: 'neutral' },
    balance: paper ? money(paper.balance, paper.currency) : '—',
  };

  const accountRows = accounts.map((account) => {
    const engine = account.engine || null;
    const scopeId = `${account.broker}_${account.environment}`;
    const halted = Boolean(account.halted?.halted);
    return {
      id: account.id,
      label: account.name,
      //: Broker and environment are printed per row: with two accounts of one
      //: broker, the name alone no longer identifies the environment.
      sub: [
        String(account.broker || '').toUpperCase(),
        account.execution_mode && account.execution_mode !== account.environment
          ? `${account.environment} · ${account.execution_mode}`
          : account.environment,
        account.currency,
      ]
        .filter(Boolean)
        .join(' · '),
      registered: true,
      engine,
      stateLabel: engine ? engine.state : 'NO ENGINE',
      stateTone: engine ? STATE_TONE[engine.state] || 'neutral' : 'neutral',
      readiness: accountReadinessCell(scopeId, reports[account.id], ready, blocked),
      ticks: engine ? engine.ticks : null,
      orders: engine ? `${engine.orders_submitted}/${engine.orders_rejected}` : null,
      heartbeat: engine?.heartbeat_at || null,
      risk: halted
        ? { text: 'halted', tone: 'danger' }
        : Object.keys(account.policies || {}).length
          ? { text: Object.keys(account.policies).join(', '), tone: 'warning' }
          : { text: 'clear', tone: 'neutral' },
      balance: null,
    };
  });

  const scopeRows = SCOPES.filter(
    (scope) => scope.kind !== 'paper' && !covered.has(scope.id)
  ).map((scope) => ({
    id: `scope:${scope.id}`,
    label: scope.label,
    sub: `${String(scope.broker).toUpperCase()} · ${scope.environment} · no registered account`,
    registered: false,
    engine: null,
    stateLabel: 'NOT REGISTERED',
    stateTone: 'neutral',
    readiness: {
      text: 'NOT REGISTERED',
      tone: READINESS_TONE.NOT_REGISTERED,
      why: 'No account is registered for this broker and environment, so there is nothing to run.',
    },
    ticks: null,
    orders: null,
    heartbeat: null,
    risk: { text: '—', tone: 'neutral' },
    balance: null,
  }));

  return [paperRow, ...accountRows, ...scopeRows];
}

/**
 * One cell of the account matrix.
 *
 * Below ``md`` the grid collapses to two columns, so each cell carries its own
 * label; from ``md`` up the labels live in the header row and the matrix reads as
 * a table. Same markup both ways: no duplicated content, and no 6-column table
 * squeezed to 332 px on a phone.
 */
function Cell({ label, children, className = '' }) {
  return (
    <div className={`min-w-0 ${className}`}>
      <span className="text-[10px] uppercase tracking-wide text-muted mr-1.5 xl:hidden">
        {label}
      </span>
      {children}
    </div>
  );
}

function AccountMatrixRow({ row }) {
  return (
    <div className="grid grid-cols-2 gap-x-4 gap-y-1 border-t border-[#1B1F2C] py-2 text-[11px] xl:grid-cols-[1.6fr_0.85fr_1.2fr_0.4fr_0.6fr_0.85fr_0.9fr] xl:items-center">
      <div className="col-span-2 xl:col-span-1 min-w-0">
        <div className="text-zinc-200">
          {row.label}
          {row.balance ? <span className="text-muted font-mono ml-1.5">{row.balance}</span> : null}
        </div>
        <div className="text-[10px] text-muted font-mono truncate" title={row.sub}>
          {row.sub}
        </div>
      </div>
      <Cell label="engine">
        <Badge variant={row.stateTone}>{row.stateLabel}</Badge>
      </Cell>
      <Cell label="readiness">
        <Badge variant={row.readiness.tone} title={row.readiness.why}>
          {row.readiness.text}
        </Badge>
      </Cell>
      <Cell label="ticks" className="xl:text-right font-mono">
        {row.ticks ?? '—'}
      </Cell>
      <Cell label="orders" className="xl:text-right font-mono">
        {row.orders ?? '—'}
      </Cell>
      <Cell label="heartbeat" className="xl:text-right font-mono text-[10px]">
        {row.heartbeat ? timestamp(row.heartbeat) : '—'}
      </Cell>
      <Cell label="risk">
        <span
          className={`text-[11px] ${
            row.risk.tone === 'danger'
              ? 'text-rose-300'
              : row.risk.tone === 'warning'
                ? 'text-amber-300'
                : 'text-muted'
          }`}
        >
          {row.risk.text}
        </span>
      </Cell>
    </div>
  );
}

function OrdersTable({ orders }) {
  if (!orders.length) {
    return (
      <EmptyState title="No open orders">
        The ledger holds no order the platform still considers open.
      </EmptyState>
    );
  }
  return (
    <table className="w-full min-w-[620px] text-[11px] font-mono">
      <thead className="text-muted">
        <tr>
          <th className="text-left font-normal pb-1">account</th>
          <th className="text-left font-normal pb-1">symbol</th>
          <th className="text-left font-normal pb-1">side</th>
          <th className="text-right font-normal pb-1">volume</th>
          <th className="text-left font-normal pb-1">status</th>
          <th className="text-right font-normal pb-1">profit</th>
          <th className="text-right font-normal pb-1">updated</th>
        </tr>
      </thead>
      <tbody>
        {orders.map((order) => (
          <tr key={`${order.broker}-${order.client_order_id}`} className="border-t border-[#1B1F2C]">
            <td className="py-1.5 pr-2">{order.account_name || '—'}</td>
            <td className="py-1.5 pr-2">{order.symbol}</td>
            <td className="py-1.5 pr-2">{order.side}</td>
            <td className="py-1.5 pr-2 text-right">{order.volume}</td>
            <td className="py-1.5 pr-2">{order.status}</td>
            <td className="py-1.5 pr-2 text-right">
              {order.profit === null || order.profit === undefined ? '—' : signedMoney(order.profit)}
            </td>
            <td className="py-1.5 pr-2 text-right text-[10px]">{timestamp(order.updated_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}



export default function CommandCentre({ navigate }) {
  const snapshot = useApi(() => endpoints.commandCentre(), [], { pollMs: 5000 });
  //: Readiness ("why can't this account trade?") and the paper balance are not in
  //: the durable snapshot: the snapshot is built from the platform's records, and
  //: readiness is a property of the current session. /api/status opens no broker
  //: session either, so this page still touches nothing external.
  const status = useApi(() => endpoints.status(), [], { pollMs: 15000 });
  //: Per-**account** readiness. ``/api/status`` answers per *scope*, and a scope
  //: verdict is not a verdict about either of two accounts sharing it. This route
  //: opens no broker session and sends nothing, so polling it costs no broker
  //: traffic — and a failure is carried into the row instead of hiding the account.
  const readinessIds = (snapshot.data?.accounts?.items || [])
    .map((account) => account.id)
    .join(',');
  const accountReadiness = useApi(
    () => {
      const rows = snapshot.data?.accounts?.items || [];
      return Promise.all(
        rows.map(async (row) => {
          try {
            return [row.id, await endpoints.accountReadiness(row.id)];
          } catch (error) {
            return [row.id, { error: error.message || 'readiness unavailable' }];
          }
        })
      ).then((pairs) => Object.fromEntries(pairs));
    },
    [readinessIds],
    { pollMs: 15000, enabled: Boolean(readinessIds) }
  );
  const data = snapshot.data;

  if (snapshot.loading && !data) return <Loading label="Reading the command centre…" />;
  if (snapshot.error && !data) return <ErrorNote error={snapshot.error} onRetry={snapshot.refresh} />;

  const engines = data?.engines || {};
  const accounts = data?.accounts || {};
  const orders = data?.orders || { today: {}, open: [] };
  const performance = data?.performance || {};
  const deployment = data?.deployment || {};
  const notifications = data?.notifications || {};
  const series = (performance.series || []).map((point) => ({
    day: point.day.slice(5),
    net: point.net,
  }));
  const currency = 'USD';
  const automation = status.data?.automation || null;
  const accountRows = buildAccountRows(
    accounts.items,
    automation,
    status.data?.paper?.account,
    accountReadiness.data || {}
  );
  const readyCount = (automation?.accounts?.ready || []).length;

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Command centre"
        subtitle="Every registered account with its engine and its own readiness, plus a row for each scope that has no account. The snapshot is built from the platform’s own records; readiness comes from /api/accounts/{id}/readiness and /api/status. This page opens no broker session."
        badge={
          <Badge variant={deployment.global_halt?.halted ? 'danger' : 'success'}>
            {deployment.global_halt?.halted ? 'GLOBAL HALT' : 'KILL SWITCH CLEAR'}
          </Badge>
        }
        right={
          <Button variant="secondary" onClick={snapshot.refresh} disabled={snapshot.loading}>
            <RefreshCw className={`w-3.5 h-3.5 ${snapshot.loading ? 'animate-spin' : ''}`} /> Refresh
          </Button>
        }
      />

      <ErrorNote error={snapshot.error} onRetry={snapshot.refresh} />

      <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
        <StatTile
          label="Engines running"
          value={engines.running ?? 0}
          sub={`${engines.registered ?? 0} registered`}
          tone={engines.running ? 'success' : 'neutral'}
        />
        <StatTile
          label="Engine errors"
          value={engines.errors ?? 0}
          sub={`${engines.stale ?? 0} stale heartbeat(s)`}
          tone={engines.errors ? 'danger' : 'neutral'}
        />
        <StatTile
          label="Accounts"
          value={accounts.total ?? 0}
          sub={`${readyCount} ready · ${accountRows.length} matrix row(s)`}
          title={
            automation?.detail ||
            'One row per registered account, plus a row per broker/environment scope that has none. Readiness is per account where the server answers, and per scope otherwise.'
          }
        />
        <StatTile
          label="Orders today"
          value={orders.today?.total ?? 0}
          sub={`${orders.today?.rejected ?? 0} rejected · ${orders.today?.open ?? 0} open`}
        />
        <StatTile
          label="Realised (30d)"
          //: A signed formatter puts a '+' on zero, which reads as a move that did
          //: not happen. An exact zero is just zero.
          value={
            performance.net
              ? signedMoney(performance.net, currency)
              : money(0, currency)
          }
          sub={`${performance.trades ?? 0} settled`}
          tone={(performance.net ?? 0) >= 0 ? 'success' : 'danger'}
        />
        <StatTile
          label="Win rate"
          value={
            performance.win_rate === null || performance.win_rate === undefined
              ? '—'
              : `${performance.win_rate}%`
          }
          sub={`profit factor ${performance.profit_factor ?? '—'}`}
          tone="accent"
        />
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <Card className="xl:col-span-12 p-4 space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold flex items-center gap-2">
                <Gauge className="w-4 h-4 text-violet-300" /> Accounts &amp; engines
              </h2>
              <p className="text-[11px] text-muted max-w-xl">
                One row per registered account, then one row per scope with none.
                <span className="font-mono"> engine</span> comes from the durable snapshot,
                <span className="font-mono"> readiness</span> from that account&apos;s own
                <span className="font-mono"> /readiness</span> (falling back to the scope&apos;s reason from
                <span className="font-mono"> /api/status</span>). A live row refused by policy is a posture, not a
                fault.
              </p>
            </div>
            {/* On a phone this is secondary detail, so it takes its own line
                left-aligned instead of wrapping against the right edge. */}
            <span className="w-full xl:w-auto text-[10px] text-muted font-mono text-left xl:text-right">
              {engines.runner || ''}
            </span>
          </div>

          {/* A header row from md up; below md each cell labels itself, so the
              matrix never squeezes six columns into a phone's width. */}
          <div className="hidden xl:grid grid-cols-[1.6fr_0.85fr_1.2fr_0.4fr_0.6fr_0.85fr_0.9fr] gap-x-4 text-[10px] uppercase tracking-wide text-muted border-b border-[#1B1F2C] pb-1">
            <span>account</span>
            <span>engine</span>
            <span>readiness</span>
            <span className="text-right">ticks</span>
            <span className="text-right">orders</span>
            <span className="text-right">heartbeat</span>
            <span>risk</span>
          </div>
          <div>
            {accountRows.map((row) => (
              <AccountMatrixRow key={row.id} row={row} />
            ))}
          </div>

          {!accounts.total ? (
            <p className="text-[11px] text-muted">
              No account is registered yet, so every broker row below has nothing to run. Adding one now also
              registers its engine (left <span className="font-mono">STOPPED</span>), so the remaining steps are
              its credentials and its execution mode.
            </p>
          ) : null}
          <div className="flex flex-wrap gap-2 pt-1">
            <Button variant="ghost" onClick={() => navigate('settings', { tab: 'account-registry' })}>
              <Plus className="w-3.5 h-3.5" /> Add account
            </Button>
            <Button variant="ghost" onClick={() => navigate('accounts')}>
              <Wallet className="w-3.5 h-3.5" /> Accounts
            </Button>
            <Button variant="ghost" onClick={() => navigate('risk')}>
              <ShieldAlert className="w-3.5 h-3.5" /> Risk
            </Button>
            <Button variant="ghost" onClick={() => navigate('notifications')}>
              <Bell className="w-3.5 h-3.5" /> Notifications
            </Button>
          </div>
        </Card>

      </div>



      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <Card className="xl:col-span-7 p-4 space-y-3">
          <h2 className="text-sm font-semibold">Open orders (ledger)</h2>
          <p className="text-[11px] text-muted">
            What the platform reserved and submitted. Broker positions can differ — they are read from the
            account page, not from this poll.
          </p>
          <div className="overflow-x-auto">
            <OrdersTable orders={orders.open || []} />
          </div>
        </Card>

        <Card className="xl:col-span-5 p-4 space-y-3">
          <h2 className="text-sm font-semibold">Realised P&amp;L by day</h2>
          {series.length ? (
            <div className="h-48">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart
                  data={series}
                  margin={{ top: 4, right: 8, bottom: 0, left: -18 }}
                  //: Named, and out of the tab order: the same figures are on
                  //: screen as text, so the chart is a restatement, not the only
                  //: copy of the data.
                  role="img"
                  aria-label="Realised P&L by day over the last 30 days"
                  accessibilityLayer={false}
                >
                  <defs>
                    <linearGradient id="pnl" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#8b5cf6" stopOpacity={0.5} />
                      <stop offset="100%" stopColor="#8b5cf6" stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke="#1E2230" strokeDasharray="3 3" />
                  <XAxis dataKey="day" tick={{ fill: '#71717a', fontSize: 10 }} />
                  <YAxis tick={{ fill: '#71717a', fontSize: 10 }} />
                  <Tooltip
                    contentStyle={{
                      background: '#0B0D12',
                      border: '1px solid #252A3C',
                      fontSize: 11,
                    }}
                    formatter={(value) => money(value, currency)}
                  />
                  <Area type="monotone" dataKey="net" stroke="#a78bfa" fill="url(#pnl)" />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          ) : (
            <EmptyState title="No settled trades yet">
              Only orders with a broker-reported profit are charted. Rows without one are counted as
              incomplete, never as zero.
            </EmptyState>
          )}
          <p className="text-[11px] text-muted">
            {performance.trades ?? 0} settled · {performance.incomplete ?? 0} without a reported profit ·{' '}
            {performance.max_consecutive_losses ?? 0} worst loss streak
          </p>
        </Card>

        <Card className="xl:col-span-12 p-4 space-y-3">
          <h2 className="text-sm font-semibold flex items-center gap-2">
            <Activity className="w-4 h-4 text-emerald-300" /> Activity
          </h2>
          {data?.activity?.length ? (
            <ul className="space-y-1.5 text-[11px] font-mono">
              {data.activity.map((event) => (
                <li
                  key={event.id}
                  className="flex items-start justify-between gap-2 border-b border-[#1B1F2C] pb-1.5"
                >
                  <span className="text-zinc-300">
                    <span
                      className={`mr-1 ${
                        event.outcome === 'error'
                          ? 'text-rose-300'
                          : event.outcome === 'warn'
                            ? 'text-amber-300'
                            : 'text-emerald-300'
                      }`}
                    >
                      {event.stage}
                    </span>
                    {event.symbol || ''} {event.code || ''} {event.message || ''}
                  </span>
                  <span className="text-[10px] text-muted shrink-0">
                    {timestamp(event.created_at)}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState title="No activity yet">
              Execution events appear here as engines evaluate signals and the ledger records outcomes.
            </EmptyState>
          )}
        </Card>
      </div>

      <Callout tone="info" title="What this snapshot does and does not contain">
        {data?.source?.note} Notifications are monitoring only (
        {notifications.enabled
          ? `Telegram configured, ${notifications.sent} sent`
          : 'no channel configured'}
        , {notifications.suppressed ?? 0} suppressed, {notifications.failures ?? 0} failed). Live trading is{' '}
        {deployment.live_trading_enabled ? 'ENABLED' : 'locked'} in this deployment (
        {titleCase(deployment.trading_mode || 'paper')}).
      </Callout>
    </div>
  );
}

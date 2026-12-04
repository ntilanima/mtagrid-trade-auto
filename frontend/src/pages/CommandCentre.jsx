/**
 * Command Centre — the whole deployment in one durable snapshot.
 *
 * Everything on this page comes from `/api/command-centre`, which reads the
 * platform's own records: engine states, the order ledger, the event stream, each
 * account's trading day, realised performance and the notification counters. It
 * performs no broker I/O, and the page says so instead of implying a live balance
 * it never read. Broker positions stay one click away on the account page.
 */
import { Activity, Bell, Gauge, RefreshCw, ShieldAlert, Wallet } from 'lucide-react';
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

function EngineRow({ account }) {
  const engine = account.engine;
  const halted = account.halted?.halted;
  return (
    <tr className="border-t border-[#1B1F2C]">
      <td className="py-1.5 pr-2">
        <div className="text-zinc-200">{account.name}</div>
        <div className="text-[10px] text-zinc-500 font-mono">
          {account.broker.toUpperCase()} · {account.environment} · {account.execution_mode}
        </div>
      </td>
      <td className="py-1.5 pr-2">
        {engine ? (
          <Badge variant={STATE_TONE[engine.state] || 'neutral'}>{engine.state}</Badge>
        ) : (
          <span className="text-zinc-500">not registered</span>
        )}
      </td>
      <td className="py-1.5 pr-2 text-right font-mono">{engine ? engine.ticks : '—'}</td>
      <td className="py-1.5 pr-2 text-right font-mono">
        {engine ? `${engine.orders_submitted}/${engine.orders_rejected}` : '—'}
      </td>
      <td className="py-1.5 pr-2 text-right font-mono text-[10px]">
        {engine?.heartbeat_at ? timestamp(engine.heartbeat_at) : '—'}
      </td>
      <td className="py-1.5 pr-2">
        {halted ? (
          <span className="text-rose-300 text-[11px]">halted</span>
        ) : Object.keys(account.policies || {}).length ? (
          <span className="text-amber-300 text-[11px]">
            {Object.keys(account.policies).join(', ')}
          </span>
        ) : (
          <span className="text-zinc-500 text-[11px]">clear</span>
        )}
      </td>
    </tr>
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
    <table className="w-full text-[11px] font-mono">
      <thead className="text-zinc-500">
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

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Command centre"
        subtitle="Engines, accounts, orders, risk and realised performance in one durable snapshot. This page opens no broker session."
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
          sub={`${accounts.blocked ?? 0} blocked`}
        />
        <StatTile
          label="Orders today"
          value={orders.today?.total ?? 0}
          sub={`${orders.today?.rejected ?? 0} rejected · ${orders.today?.open ?? 0} open`}
        />
        <StatTile
          label="Realised (30d)"
          value={signedMoney(performance.net ?? 0, currency)}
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
        <Card className="xl:col-span-7 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold flex items-center gap-2">
              <Gauge className="w-4 h-4 text-violet-300" /> Engines
            </h2>
            <span className="text-[10px] text-zinc-500 font-mono">{engines.runner || ''}</span>
          </div>
          {accounts.items?.length ? (
            <div className="overflow-x-auto">
              <table className="w-full text-[11px]">
                <thead className="text-zinc-500">
                  <tr>
                    <th className="text-left font-normal pb-1">account</th>
                    <th className="text-left font-normal pb-1">state</th>
                    <th className="text-right font-normal pb-1">ticks</th>
                    <th className="text-right font-normal pb-1">orders</th>
                    <th className="text-right font-normal pb-1">heartbeat</th>
                    <th className="text-left font-normal pb-1">risk</th>
                  </tr>
                </thead>
                <tbody>
                  {accounts.items.map((account) => (
                    <EngineRow key={account.id} account={account} />
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState title="No accounts yet">
              Register an account in Settings → Account registry, then register and start its engine.
            </EmptyState>
          )}
          <div className="flex flex-wrap gap-2 pt-1">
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

        <Card className="xl:col-span-5 p-4 space-y-3">
          <h2 className="text-sm font-semibold">Realised P&amp;L by day</h2>
          {series.length ? (
            <div className="h-48">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={series} margin={{ top: 4, right: 8, bottom: 0, left: -18 }}>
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
          <p className="text-[11px] text-zinc-500">
            {performance.trades ?? 0} settled · {performance.incomplete ?? 0} without a reported profit ·{' '}
            {performance.max_consecutive_losses ?? 0} worst loss streak
          </p>
        </Card>
      </div>



      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <Card className="xl:col-span-7 p-4 space-y-3">
          <h2 className="text-sm font-semibold">Open orders (ledger)</h2>
          <p className="text-[11px] text-zinc-500">
            What the platform reserved and submitted. Broker positions can differ — they are read from the
            account page, not from this poll.
          </p>
          <div className="overflow-x-auto">
            <OrdersTable orders={orders.open || []} />
          </div>
        </Card>

        <Card className="xl:col-span-5 p-4 space-y-3">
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
                  <span className="text-[10px] text-zinc-500 shrink-0">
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

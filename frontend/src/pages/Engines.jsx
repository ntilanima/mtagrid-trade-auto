/**
 * Engine fleet — every registered engine, with one control surface.
 *
 * The supervisor always allowed many engines to run at once; the console only
 * ever exposed them one at a time, behind Settings → Account registry → select
 * an account. So "trade every account" was nine clicks and "stop trading" was a
 * hunt. This page is that missing surface, and it adds no authority: each button
 * maps to the same start/pause/resume/stop/restart/reconcile routes, and a bulk
 * action is attempted per engine so one account's refusal is reported rather
 * than swallowed. Nothing here can set a side, a size or a price, and stopping an
 * engine never closes a position the broker holds.
 */
import { useMemo, useState } from 'react';
import {
  AlertOctagon,
  Pause,
  Play,
  RefreshCw,
  RotateCw,
  ShieldAlert,
  Square,
  Wrench,
} from 'lucide-react';
import {
  Badge,
  Button,
  Callout,
  Card,
  ConfirmDialog,
  ErrorNote,
  Loading,
  SectionHeader,
  StatTile,
} from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { timestamp } from '../lib/format.js';

const STATE_TONE = {
  RUNNING: 'success',
  STARTING: 'purple',
  PAUSED: 'warning',
  STOPPING: 'warning',
  RECOVERING: 'warning',
  ERROR: 'danger',
  STOPPED: 'neutral',
};

const ACTIVE_STATES = ['STARTING', 'RUNNING', 'PAUSED', 'STOPPING', 'RECOVERING'];

const TH = 'py-2 px-2';
const TD = 'py-2 px-2';

/** A row of engine facts, straight from the supervisor view. */
function engineRow(engine) {
  const account = engine.account || {};
  return {
    id: engine.engine_id,
    accountId: engine.account_id,
    name: account.name || engine.account_id,
    broker: (account.broker || '').toUpperCase() || '—',
    environment: account.environment || '—',
    mode: account.execution_mode || '—',
    strategy: engine.strategy_key || '—',
    state: engine.state || 'STOPPED',
    desired: engine.desired_state || 'STOPPED',
    active: ACTIVE_STATES.includes(engine.state),
    alive: Boolean(engine.thread_alive),
    stale: Boolean(engine.stale),
    heartbeat: engine.heartbeat_at || engine.last_tick_at || null,
    ticks: engine.ticks ?? 0,
    submitted: engine.orders_submitted ?? 0,
    rejected: engine.orders_rejected ?? 0,
    lastError: engine.last_error || engine.error_state || '',
    //: A start refused by configuration (missing approval, bridge or credential)
    //: is recorded as a STOPPED engine with a "blocked: CODE: why" pause reason.
    blocked: String(engine.pause_reason || '').startsWith('blocked: '),
  };
}

/** The live market-universe scan for one engine (AUTOMATIC mode only). */
function UniversePanel({ engines }) {
  const target = engines.find((row) => row.alive) || engines[0] || null;
  const universeApi = useApi(
    () => (target ? endpoints.engineUniverse(target.id) : Promise.resolve({ available: false })),
    [target?.id],
    { pollMs: 15000, enabled: Boolean(target) },
  );
  if (!target) {
    return (
      <Card className="p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Market universe</h2>
          <Badge variant="neutral">NO ENGINE</Badge>
        </div>
        <p className="text-[11px] text-muted mt-1">
          Register and start an engine to see automatic market discovery here. Configure
          selection in Settings → Market universe.
        </p>
      </Card>
    );
  }
  const data = universeApi.data;
  const universe = data?.universe;
  if (universeApi.loading && !data) {
    return (
      <Card className="p-4">
        <Loading label="Reading the market universe…" />
      </Card>
    );
  }
  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Market universe</h2>
        <Badge variant={universe ? 'success' : 'neutral'}>
          {universe ? `${universe.counts.monitored} MONITORED` : 'NO SCAN'}
        </Badge>
      </div>
      <p className="text-[11px] text-muted">
        {target.name} · automatic discovery of the broker&apos;s own instruments. Configure selection in
        Settings → Market universe.
      </p>
      {universe ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2 text-xs">
            {[
              ['Available', universe.counts.available, 'neutral'],
              ['Eligible', universe.counts.eligible, 'success'],
              ['Monitored', universe.counts.monitored, 'purple'],
              ['Opportunities', universe.counts.opportunity, 'warning'],
              ['Blocked', universe.counts.blocked, 'danger'],
              ['In position', universe.counts.active_position, 'success'],
            ].map(([label, value, tone]) => (
              <div key={label} className="p-2.5 rounded-lg bg-[#0D0F15] border border-[#1B1F2C]">
                <div className="text-[10px] uppercase tracking-wider text-muted">{label}</div>
                <div className="mt-1">
                  <Badge variant={tone}>{value}</Badge>
                </div>
              </div>
            ))}
          </div>
          <div className="text-[11px] font-mono flex flex-wrap gap-1.5">
            {(universe.monitored || []).length ? (
              universe.monitored.map((symbol) => (
                <span
                  key={symbol}
                  className="px-2 py-0.5 rounded border border-violet-500/30 bg-violet-500/10 text-violet-200"
                >
                  {symbol}
                </span>
              ))
            ) : (
              <span className="text-muted">nothing eligible to monitor right now</span>
            )}
          </div>
          {Object.keys(universe.blocked || {}).length ? (
            <div className="text-[11px] text-muted space-y-0.5">
              {Object.entries(universe.blocked).map(([symbol, reasons]) => (
                <div key={symbol} className="font-mono">
                  <span className="text-zinc-300">{symbol}</span> — {(reasons || []).join('; ')}
                </div>
              ))}
            </div>
          ) : null}
        </>
      ) : (
        <p className="text-[11px] text-amber-200">
          {data?.note || 'The engine has not produced an automatic scan yet.'}
        </p>
      )}
    </Card>
  );
}

export default function Engines({ notify, navigate }) {
  const enginesApi = useApi(() => endpoints.engineStatus(), [], { pollMs: 5000 });
  const accountsApi = useApi(() => endpoints.accounts(), [], { pollMs: 30000 });

  const [selected, setSelected] = useState([]);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);
  const [confirm, setConfirm] = useState(null);

  const engines = useMemo(
    () => (enginesApi.data?.engines || []).map(engineRow),
    [enginesApi.data]
  );
  const accounts = accountsApi.data?.accounts || [];
  //: Registered accounts without an engine are listed as a gap: "no engine" is
  //: a fact an operator must see, not an absence to be discovered later.
  const engineAccountIds = new Set(engines.map((row) => row.accountId));
  const withoutEngine = accounts.filter((account) => !engineAccountIds.has(account.id));

  const running = engines.filter((row) => row.alive).length;
  const paused = engines.filter((row) => row.state === 'PAUSED').length;
  const errored = engines.filter((row) => row.state === 'ERROR').length;
  const stale = engines.filter((row) => row.stale).length;

  //: An explicit selection narrows a bulk action; an empty one means "all",
  //: which is what the button text says out loud.
  const targetIds = selected.length
    ? engines.filter((row) => selected.includes(row.id)).map((row) => row.accountId)
    : null;
  const scopeLabel = selected.length
    ? `${selected.length} selected`
    : `all ${engines.length} registered engine${engines.length === 1 ? '' : 's'}`;

  const toggle = (row) => {
    setSelected((current) =>
      current.includes(row.id) ? current.filter((id) => id !== row.id) : [...current, row.id]
    );
  };
  const toggleAll = () => {
    setSelected((current) => (current.length === engines.length ? [] : engines.map((row) => row.id)));
  };

  const refreshAll = async () => {
    await Promise.all([enginesApi.refresh(), accountsApi.refresh()]);
  };

  const runBulk = async (action, reason) => {
    setBusy(action);
    setError(null);
    setResult(null);
    try {
      const payload = await endpoints.enginesBulk(action, targetIds, reason);
      setResult(payload);
      await refreshAll();
      const accepted = payload.accepted?.length || 0;
      const refused = payload.refused?.length || 0;
      notify(
        `${action}: ${accepted} accepted${refused ? `, ${refused} refused` : ''}`,
        refused ? 'warning' : 'success'
      );
      if (action === 'stop') setSelected([]);
    } catch (err) {
      setError(err);
      notify(err.message || `Bulk ${action} failed`, 'error');
    } finally {
      setBusy(null);
    }
  };

  const runOne = async (action, row) => {
    setBusy(`${action}:${row.id}`);
    setError(null);
    setResult(null);
    try {
      const call = {
        start: () => endpoints.startEngine(row.id),
        pause: () => endpoints.pauseEngine(row.id),
        resume: () => endpoints.resumeEngine(row.id),
        restart: () => endpoints.restartEngine(row.id),
        reconcile: () => endpoints.reconcileEngine(row.id),
        stop: () => endpoints.stopEngine(row.id, 'operator'),
      }[action];
      const payload = await call();
      notify(payload?.note || `${row.name}: ${action} accepted`, 'success');
      await refreshAll();
    } catch (err) {
      setError(err);
      notify(err.message || `${row.name}: ${action} refused`, 'error');
    } finally {
      setBusy(null);
    }
  };

  const emergencyStop = async () => {
    setBusy('emergency');
    setError(null);
    setResult(null);
    try {
      const payload = await endpoints.emergencyStopEngines('operator emergency stop');
      notify(
        `Kill switch ${payload.halted ? 'halted' : 'NOT halted'} · ${payload.stopped.length} engine(s) stopped`,
        payload.halted ? 'success' : 'error'
      );
      await refreshAll();
    } catch (err) {
      setError(err);
      notify(err.message || 'The emergency stop was refused', 'error');
    } finally {
      setBusy(null);
    }
  };

  const disabled = busy !== null || !engines.length;

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Engine fleet"
        subtitle="One independent engine per account, on one page. Start, pause, resume, restart, reconcile or stop any of them — individually or together. Every action is a control call: none of them can set a side, a size or a price, and stopping an engine never closes a position the broker holds."
        badge={
          <Badge variant={errored ? 'danger' : running ? 'success' : 'neutral'}>
            {running} RUNNING · {engines.length} REGISTERED
          </Badge>
        }
        right={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" onClick={refreshAll} disabled={enginesApi.loading}>
              <RefreshCw className={`w-3.5 h-3.5 ${enginesApi.loading ? 'animate-spin' : ''}`} /> Refresh
            </Button>
            <Button variant="secondary" onClick={() => navigate?.('automation')}>
              Legacy autotrader
            </Button>
          </div>
        }
      />

      <ErrorNote error={error || enginesApi.error || accountsApi.error} onRetry={refreshAll} />
      {enginesApi.loading && !enginesApi.data ? <Loading label="Reading the supervisor…" /> : null}

      <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
        <StatTile
          label="Registered"
          value={engines.length}
          sub={`${withoutEngine.length} account(s) without one`}
        />
        <StatTile label="Running" value={running} tone={running ? 'positive' : 'neutral'} />
        <StatTile label="Paused" value={paused} tone={paused ? 'warning' : 'neutral'} />
        <StatTile label="Errors" value={errored} tone={errored ? 'negative' : 'neutral'} />
        <StatTile label="Stale heartbeat" value={stale} tone={stale ? 'warning' : 'neutral'} />
        <StatTile
          label="Owner"
          value={enginesApi.data?.owner || '—'}
          sub="process that owns the workers"
        />
      </div>

      <Card className="p-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Fleet control</h2>
          <span className="text-[11px] font-mono text-muted">scope: {scopeLabel}</span>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2">
          <Button variant="success" disabled={disabled} onClick={() => runBulk('start')}>
            <Play className="w-3.5 h-3.5" /> {busy === 'start' ? 'Starting…' : 'Start'}
          </Button>
          <Button variant="secondary" disabled={disabled} onClick={() => runBulk('pause')}>
            <Pause className="w-3.5 h-3.5" /> {busy === 'pause' ? 'Pausing…' : 'Pause'}
          </Button>
          <Button variant="secondary" disabled={disabled} onClick={() => runBulk('resume')}>
            <Play className="w-3.5 h-3.5" /> {busy === 'resume' ? 'Resuming…' : 'Resume'}
          </Button>
          <Button variant="secondary" disabled={disabled} onClick={() => runBulk('reconcile')}>
            <Wrench className="w-3.5 h-3.5" /> {busy === 'reconcile' ? 'Comparing…' : 'Reconcile'}
          </Button>
          <Button
            variant="ghost"
            disabled={disabled}
            onClick={() =>
              setConfirm({
                title: `Stop ${scopeLabel}?`,
                message:
                  'Every targeted engine closes its broker session and stops taking new entries. Open positions stay with the broker and are reported, never closed, by this action.',
                confirmLabel: 'Stop engines',
                danger: true,
                run: () => runBulk('stop', 'operator bulk stop'),
              })
            }
          >
            <Square className="w-3.5 h-3.5" /> {busy === 'stop' ? 'Stopping…' : 'Stop'}
          </Button>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-[11px] text-muted max-w-3xl">
            Each engine is attempted on its own: one account&apos;s refusal is reported below and does not stop the
            others. A bulk start is not a new permission — every engine still passes its own execution-mode,
            strategy, credential and environment checks.
          </p>
          <Button
            variant="danger"
            disabled={busy !== null}
            onClick={() =>
              setConfirm({
                title: 'Emergency stop every engine?',
                message:
                  'This halts the durable kill switch and stops every engine in this deployment. Releasing the halt is a separate, deliberate step in the safety panel.',
                confirmLabel: 'Emergency stop',
                danger: true,
                run: emergencyStop,
              })
            }
          >
            <AlertOctagon className="w-3.5 h-3.5" /> {busy === 'emergency' ? 'Stopping…' : 'Emergency stop'}
          </Button>
        </div>

        {result ? (
          <div className="p-2.5 rounded-lg bg-[#0B0D12] border border-[#1E2230] space-y-1.5 text-[11px]">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={result.refused?.length ? 'warning' : 'success'}>
                {String(result.action || '').toUpperCase()} · {result.accepted?.length || 0}/
                {result.requested || 0} ACCEPTED
              </Badge>
              <span className="text-muted font-mono">
                scope: {Array.isArray(result.scope) ? result.scope.join(', ') || '—' : result.scope}
              </span>
            </div>
            {(result.accepted || []).map((row) => (
              <div key={`ok-${row.engine_id}`} className="font-mono text-emerald-300">
                {row.account} · {row.state || 'accepted'}
              </div>
            ))}
            {(result.refused || []).map((row) => (
              <div key={`no-${row.engine_id}`} className="font-mono text-rose-300">
                {row.account} · {row.code}: {row.message}
              </div>
            ))}
            {!result.accepted?.length && !result.refused?.length ? (
              <div className="text-muted">No engine matched the scope, so nothing was attempted.</div>
            ) : null}
          </div>
        ) : null}
      </Card>



      <UniversePanel engines={engines} />

      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-[#1E2230]">
          <h2 className="text-sm font-semibold">Engines</h2>
          <span className="text-[11px] text-muted">
            select rows to narrow a bulk action; nothing selected means all
          </span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
              <tr>
                <th className={`${TH} pl-3`}>
                  <input
                    type="checkbox"
                    aria-label="Select every engine"
                    className="accent-violet-500"
                    checked={Boolean(engines.length) && selected.length === engines.length}
                    onChange={toggleAll}
                  />
                </th>
                <th className={TH}>Account</th>
                <th className={TH}>Broker</th>
                <th className={TH}>Mode</th>
                <th className={TH}>Strategy</th>
                <th className={TH}>State</th>
                <th className={TH}>Want</th>
                <th className={TH}>Heartbeat</th>
                <th className={TH}>Ticks</th>
                <th className={TH}>Orders</th>
                <th className={`${TH} pr-3 text-right`}>Control</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#181C28] font-mono">
              {engines.map((row) => (
                <tr key={row.id} className="hover:bg-[#151822] align-top">
                  <td className={`${TD} pl-3`}>
                    <input
                      type="checkbox"
                      aria-label={`Select ${row.name}`}
                      className="accent-violet-500"
                      checked={selected.includes(row.id)}
                      onChange={() => toggle(row)}
                    />
                  </td>
                  <td className={TD}>
                    <span className="font-sans font-semibold text-zinc-100">{row.name}</span>
                    <span className="block text-[10px] text-muted">{row.id.slice(0, 8)}…</span>
                  </td>
                  <td className={TD}>
                    {row.broker} <span className="text-muted">{row.environment}</span>
                  </td>
                  <td className={TD}>
                    <Badge variant={row.mode === 'disabled' ? 'neutral' : 'purple'}>{row.mode}</Badge>
                  </td>
                  <td className={`${TD} text-zinc-300`}>{row.strategy}</td>
                  <td className={TD}>
                    <Badge variant={STATE_TONE[row.state] || 'neutral'}>{row.state}</Badge>
                    {row.blocked ? (
                      <Badge variant="warning" className="ml-1" title={row.lastError}>
                        BLOCKED
                      </Badge>
                    ) : null}
                    {row.stale ? (
                      <Badge variant="danger" className="ml-1">
                        NO BEAT
                      </Badge>
                    ) : null}
                  </td>
                  <td className={TD}>
                    <Badge variant={row.desired === 'RUNNING' ? 'purple' : 'neutral'}>{row.desired}</Badge>
                  </td>
                  <td className={`${TD} text-zinc-400`}>
                    {row.heartbeat ? timestamp(row.heartbeat) : '—'}
                  </td>
                  <td className={TD}>{row.ticks}</td>
                  <td className={TD}>
                    <span className="text-emerald-300">{row.submitted}</span>
                    <span className="text-muted"> / </span>
                    <span className="text-rose-300">{row.rejected}</span>
                  </td>
                  <td className={`${TD} pr-3`}>
                    <div className="flex flex-wrap justify-end gap-1">
                      <Button
                        variant="secondary"
                        disabled={busy !== null || row.active || row.mode === 'disabled'}
                        title={
                          row.mode === 'disabled'
                            ? 'This account\u2019s execution mode is disabled: edit the account first.'
                            : 'Start this engine'
                        }
                        onClick={() => runOne('start', row)}
                      >
                        Start
                      </Button>
                      <Button
                        variant="ghost"
                        disabled={busy !== null || row.state !== 'RUNNING'}
                        onClick={() => runOne('pause', row)}
                      >
                        Pause
                      </Button>
                      <Button
                        variant="ghost"
                        disabled={busy !== null || row.state !== 'PAUSED'}
                        onClick={() => runOne('resume', row)}
                      >
                        Resume
                      </Button>
                      <Button
                        variant="ghost"
                        disabled={busy !== null || !row.alive}
                        onClick={() => runOne('reconcile', row)}
                      >
                        <Wrench className="w-3 h-3" /> Reconcile
                      </Button>
                      <Button
                        variant="ghost"
                        disabled={busy !== null || row.state === 'STOPPED'}
                        onClick={() => runOne('restart', row)}
                      >
                        <RotateCw className="w-3 h-3" /> Restart
                      </Button>
                      <Button
                        variant="ghost"
                        disabled={busy !== null || row.state === 'STOPPED'}
                        onClick={() => runOne('stop', row)}
                      >
                        <Square className="w-3 h-3" /> Stop
                      </Button>
                    </div>
                    {row.lastError ? (
                      <p className="text-[10px] text-rose-300 mt-1 max-w-xs break-words text-right">
                        {row.lastError}
                      </p>
                    ) : null}
                  </td>
                </tr>
              ))}
              {!engines.length && !enginesApi.loading ? (
                <tr>
                  <td colSpan="11" className="py-8 text-center text-muted font-sans">
                    No engine is registered. Add an account in Settings → Account registry, register its engine, then
                    start it here.
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </Card>


      {withoutEngine.length ? (
        <Card className="p-4 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">Accounts with no engine</h2>
            <Badge variant="warning">{withoutEngine.length} ACCOUNT(S)</Badge>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-2 text-[11px] font-mono">
            {withoutEngine.map((account) => (
              <div key={account.id} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-zinc-200 font-sans font-semibold">{account.name}</div>
                <div className="text-muted mt-0.5">
                  {account.broker} · {account.environment} · {account.execution_mode}
                </div>
              </div>
            ))}
          </div>
          <p className="text-[11px] text-muted">
            Register the engine against the account in Settings → Account registry; this page never creates one,
            because registration is where the account&apos;s strategy and risk profile are bound.
          </p>
        </Card>
      ) : null}

      <Callout tone="locked" title="Independence is the safety property">
        A failure in one engine does not touch another (constitution Article 2), so a fleet start is not one shared
        worker: it is N independent workers, each with its own broker session, strategy instance, risk profile and
        kill-switch view. A live engine additionally needs the deployment&apos;s live conjunction and that
        account&apos;s own recorded authorisation; starting it from here cannot supply either.
      </Callout>

      <ConfirmDialog
        open={Boolean(confirm)}
        title={confirm?.title}
        message={confirm?.message}
        confirmLabel={confirm?.confirmLabel}
        danger={confirm?.danger}
        onCancel={() => setConfirm(null)}
        onConfirm={() => {
          const run = confirm?.run;
          setConfirm(null);
          run?.();
        }}
      />

      <div className="flex items-center gap-2 text-[11px] text-muted">
        <ShieldAlert className="w-3.5 h-3.5" />
        Every control call is logged with an actor and lands in the durable engine record, whatever this page shows.
      </div>
    </div>
  );
}

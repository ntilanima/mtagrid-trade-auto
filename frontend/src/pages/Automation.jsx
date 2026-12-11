/**
 * Automation control surface — the only page that can change execution state.
 *
 * Every button is gated on the server's own `controls` flags, and the kill
 * switch needs a typed confirmation. There is still no "buy/sell" control: a
 * Cycle asks the server to evaluate the newest closed bar, and the server alone
 * decides whether a signal exists, how big it is and whether risk allows it.
 */
import { useState } from 'react';
import { Lock, Power, RefreshCw, ShieldCheck, Wrench } from 'lucide-react';
import { Badge, Button, Callout, Card, ConfirmDialog, ErrorNote, Field, Loading, SectionHeader, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { money, price, timestamp } from '../lib/format.js';

//: The readiness vocabulary, in words. A code the server sends that is not listed here is
//: shown as it arrives rather than guessed at.
const SCOPE_REASONS = {
  NO_SESSION: 'no broker session',
  LIVE_TRADING_LOCKED: 'live trading is locked',
  NOT_ROUTED: 'this broker is not routed',
  NOT_PERMITTED: 'this broker is not permitted',
};

//: What the loop's last outcome means. A code is evidence; the operator needs the sentence.
const OUTCOME_LABELS = {
  NO_SIGNAL: 'no signal on the newest bar',
  STALE_DATA: 'bar data is stale',
  SYNTHETIC_DATA: 'bars are simulated, not tradeable',
  KILL_SWITCH: 'kill switch engaged',
  AUTOTRADE_DISABLED: 'the signal-to-order driver is off',
  NO_ROUTED_ACCOUNT: 'no account is ready',
  'NOT_READY:IDLE': 'not ready: idle',
  'NOT_READY:HALTED': 'not ready: halted',
  ORDER_ACCEPTED: 'one order accepted',
};

function describeOutcome(code) {
  if (!code) return '—';
  return OUTCOME_LABELS[code] || String(code).replace(/_/g, ' ').toLowerCase();
}

const REASON_LABELS = {
  NO_BROKER_SESSION: 'no broker session',
  AUTOTRADE_DISABLED: 'the signal-to-order driver is off',
  NO_ROUTED_ACCOUNT: 'no account is ready to trade',
};

function describeScopeReason(code) {
  return SCOPE_REASONS[code] || String(code || '').replace(/_/g, ' ').toLowerCase() || 'blocked';
}

function sinceMinutes(iso) {
  if (!iso) return null;
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return null;
  return Math.max(0, (Date.now() - then) / 60000);
}

/**
 * The automation loop, which this page never used to show.
 *
 * The page is called Automated Trading and offered only manual buttons: whether the
 * scheduler was running, when it last evaluated a bar, and why it did not trade were all
 * in `/api/status` and none of it was rendered. "Is this trading by itself?" was
 * unanswerable from the one page that answers for automation. The data arrives as the
 * `status` prop, so this costs no extra request.
 */
function AutomationLoop({ automation }) {
  const scheduler = automation?.scheduler || null;
  if (!scheduler) {
    return (
      <Card className="p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Automation loop</h2>
          <Badge variant="neutral">NO DATA</Badge>
        </div>
        <p className="text-[11px] text-muted mt-1">
          /api/status reported no scheduler, so whether cycles run on their own is unknown from here.
        </p>
      </Card>
    );
  }

  const running = Boolean(scheduler.enabled && scheduler.running);
  const tone = running ? 'success' : scheduler.enabled ? 'warning' : 'neutral';
  const label = running ? 'RUNNING' : scheduler.enabled ? 'NOT RUNNING' : 'MANUAL ONLY';
  const minutes = sinceMinutes(scheduler.last_run_at);
  const blocked = Object.entries(automation?.accounts?.blocked || {});
  const ready = automation?.accounts?.ready || [];

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Automation loop</h2>
        <div className="flex items-center gap-2">
          <Badge variant={tone}>{label}</Badge>
          <span className="text-[11px] text-muted font-mono">every {scheduler.interval_seconds}s</span>
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5 text-xs">
        {[
          //: The counter lives on the scheduler object, so it resets with the process:
          //: "Cycles run: 1" beside a healthy loop read as "it has only just started".
          ['Cycles this process', scheduler.ticks ?? 0],
          ['Failures', scheduler.failures ?? 0],
          ['Last cycle', minutes === null ? '—' : `${Math.round(minutes)} min ago`],
          ['Last outcome', describeOutcome(scheduler.last_reason)],
          ['Orders last cycle', scheduler.last_orders ?? 0],
          ['Enabled', scheduler.enabled ? 'YES' : 'NO'],
        ].map(([name, value]) => (
          <div key={name} className="p-2.5 rounded-lg bg-[#0D0F15] border border-[#1B1F2C]">
            <div className="text-[10px] uppercase tracking-wider text-muted">{name}</div>
            <div
              className="mt-1 font-mono text-[11px] text-zinc-200"
              title={name === 'Last outcome' ? scheduler.last_reason || '' : undefined}
            >
              {String(value)}
            </div>
          </div>
        ))}
      </div>

      {automation?.detail ? (
        <p className={`text-[11px] ${running ? 'text-muted' : 'text-amber-200'}`}>{automation.detail}</p>
      ) : null}

      {!scheduler.enabled ? (
        <div className="p-2 rounded bg-amber-500/10 border border-amber-500/25 text-[11px] text-amber-200">
          Cycles do not run on their own: <span className="font-mono">AUTOTRADE_SCHEDULER_ENABLED</span> is
          false, so nothing is evaluated until you press <span className="font-mono">Cycle</span>.
        </div>
      ) : null}

      {scheduler.last_error ? (
        <div className="p-2 rounded bg-rose-500/10 border border-rose-500/25 text-[11px] text-rose-200 font-mono">
          last error: {scheduler.last_error}
        </div>
      ) : null}

      <div className="border-t border-[#1E2230] pt-2 grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px]">
        <div>
          <div className="uppercase tracking-wider text-muted text-[10px] mb-1">Ready to trade</div>
          {ready.length ? (
            <div className="flex flex-wrap gap-1">
              {ready.map((scope) => (
                <Badge key={scope} variant="success">{scope}</Badge>
              ))}
            </div>
          ) : (
            <div className="text-amber-200">no account scope is ready</div>
          )}
        </div>
        <div>
          <div className="uppercase tracking-wider text-muted text-[10px] mb-1">Blocked scopes</div>
          {blocked.length ? (
            <div className="space-y-0.5">
              {blocked.map(([scope, code]) => (
                <div key={scope} className="flex items-center justify-between gap-2 font-mono">
                  <span className="text-zinc-300">{scope}</span>
                  <span className="text-muted" title={code}>{describeScopeReason(code)}</span>
                </div>
              ))}
            </div>
          ) : (
            <div className="text-muted">none</div>
          )}
        </div>
      </div>

      {(automation?.reasons || []).length ? (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10px] uppercase tracking-wider text-muted">Cannot trade yet because</span>
          {automation.reasons.map((code) => (
            <span key={code} className="px-2 py-0.5 rounded border border-amber-500/25 bg-amber-500/10 text-[10px] text-amber-200" title={code}>
              {REASON_LABELS[code] || code}
            </span>
          ))}
        </div>
      ) : null}
    </Card>
  );
}

/**
 * The persistent autonomous trading service: the control that turns a
 * registered, enabled account into a live engine that starts on boot, recovers
 * after a failure or restart, and keeps monitoring. This is the one place the
 * operator enables autonomous trading; after that the backend owns the loop.
 */
function AutonomousServiceCard({ notify, refreshStatus }) {
  const service = useApi(() => endpoints.autonomousStatus(), [], { pollMs: 15000 });
  const [busy, setBusy] = useState(null);
  const data = service.data;
  const rows = data?.engines || [];

  const act = async (label, fn, ok) => {
    setBusy(label);
    try {
      await fn();
      await service.refresh();
      refreshStatus?.();
      notify?.(ok || `${label} completed`);
    } catch (err) {
      notify?.(err.message || `${label} failed`, 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Autonomous trading service</h2>
        <Badge variant={data?.running ? 'success' : data ? 'warning' : 'neutral'}>
          {data?.running ? 'RUNNING' : data ? 'IDLE' : 'NO DATA'}
        </Badge>
      </div>
      <p className="text-[11px] text-muted">
        The service starts every enabled account&apos;s engine on boot, keeps it running, and recovers it
        after a failure or restart. Enabling an account persists its intent across restarts — configure
        once, then the backend owns the loop.
      </p>
      {rows.length ? (
        <div className="space-y-1.5 text-xs">
          {rows.map((row) => {
            const live = Boolean(row.live);
            const desired = row.desired_state || 'STOPPED';
            const tone =
              row.state === 'ERROR'
                ? 'danger'
                : live
                  ? 'success'
                  : desired === 'RUNNING'
                    ? 'warning'
                    : 'neutral';
            return (
              <div
                key={row.engine_id}
                className="flex flex-wrap items-center justify-between gap-2 p-2 rounded bg-[#0B0D12] border border-[#1E2230]"
              >
                <div className="min-w-0">
                  <div className="font-semibold truncate">{row.account || row.engine_id}</div>
                  <div className="font-mono text-[10px] text-muted">
                    {row.state} · desired {desired} · {live ? 'live' : 'not live'}
                    {row.last_error ? ` · ${row.last_error}` : ''}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <Badge variant={tone}>{live ? 'RUNNING' : row.state}</Badge>
                  <Button
                    variant="success"
                    disabled={busy !== null || desired === 'RUNNING'}
                    onClick={() =>
                      act('Enable', () => endpoints.autonomousEnable(row.account_id), 'Autonomous trading enabled')
                    }
                  >
                    Enable
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={busy !== null || desired !== 'RUNNING'}
                    onClick={() =>
                      act('Disable', () => endpoints.autonomousDisable(row.account_id), 'Autonomous trading disabled')
                    }
                  >
                    Disable
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <p className="text-xs text-muted">
          No engine is registered yet. Add an account and strategy in Settings → Account registry first.
        </p>
      )}
      <div className="flex items-center gap-2">
        <Button
          variant="secondary"
          disabled={busy !== null}
          onClick={() => act('Reconcile', endpoints.autonomousReconcile, 'Reconciled')}
        >
          <RefreshCw className="w-3.5 h-3.5" /> Reconcile now
        </Button>
        <span className="text-[10px] text-muted">
          Starts any enabled account whose engine is not running.
        </span>
      </div>
    </Card>
  );
}


export default function Automation({ status, refreshStatus, notify }) {
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const [haltReason, setHaltReason] = useState('');
  const [releaseText, setReleaseText] = useState('');
  const [confirmRelease, setConfirmRelease] = useState(false);
  const [ticket, setTicket] = useState({ symbol: 'EURUSD', side: 'BUY', stopPips: 20, rr: 1.5, confirm: '' });
  const [ticketResult, setTicketResult] = useState(null);
  //: Which scope the next cycle targets. The request used to carry no broker at all,
  //: so a cycle silently required exactly one connected adapter and refused with
  //: BROKER_REQUIRED as soon as two were connected.
  const [cycleBroker, setCycleBroker] = useState('');
  const [cycleResult, setCycleResult] = useState(null);
  //: Which registered account a session should be opened for. The console never
  //: guesses: with two eligible accounts the server refuses with
  //: ACCOUNT_AMBIGUOUS until one is named here.
  const [connectAccount, setConnectAccount] = useState('');

  const data = autotrader.data;
  const controls = data?.controls || {};
  const authorisation = data?.authorisation || {};
  const brokers = data?.brokers || [];
  //: The registry, as the server reads it: which accounts exist, which ones may
  //: trade, and which registered account each connected session is holding.
  const registration = data?.registration || null;
  const eligibleRegistered = (registration?.accounts || []).filter((row) => row.eligible);
  const accountSources = data?.account_sources || {};
  const singleBroker = brokers.length === 1 ? brokers[0].name : undefined;
  const connectedBrokers = brokers.filter((broker) => broker.connected);
  const targetBroker =
    connectedBrokers.find((broker) => broker.name === cycleBroker)?.name ||
    connectedBrokers[0]?.name ||
    '';
  const targetScope = connectedBrokers.find((broker) => broker.name === targetBroker);
  const automation = status?.automation || null;
  //: Live routing is a conjunction, and the console reports which condition is
  //: missing rather than printing a hard-coded "LOCKED" that stopped being true
  //: when AM-1/AM-2 landed.
  const livePermitted = Boolean(status?.live_trading?.permitted);
  const liveReasons = status?.live_trading?.blocking_reasons || [];
  //: Server-stated reasons for each *disabled* control, so a greyed button can say why
  //: instead of leaving the operator to guess between three possible causes.
  const controlReasons = data?.control_reasons || {};
  //: ``all_adapters_simulated`` answers a yes/no question that reads wrong as a tile:
  //: "SIMULATED ONLY: NO" looks like "this is real trading", when it means one adapter
  //: (cTrader, in demo) can reach a broker's own demo book. Count them instead.
  const adapterStates = Object.values(authorisation.brokers || {});
  const adapterCount = adapterStates.length;
  const simulatedAdapters = adapterStates.filter((state) => state.simulated).length;
  const blockedReasons = Object.entries(controlReasons).reduce((groups, [name, reason]) => {
    if (controls[name] || name === 'open_position') return groups;
    const existing = groups.find((group) => group.reason === reason);
    if (existing) existing.names.push(name);
    else groups.push({ reason, names: [name] });
    return groups;
  }, []);
  const why = (name, whenEnabled) => (controls[name] ? whenEnabled : controlReasons[name] || 'unavailable');

  const act = async (label, fn, success) => {
    setBusy(label);
    setError(null);
    setCycleResult(null);
    try {
      await fn();
      await autotrader.refresh();
      refreshStatus();
      notify(success || `${label} completed`);
    } catch (err) {
      setError(err);
      notify(err.message || `${label} failed`, 'error');
    } finally {
      setBusy(null);
    }
  };

  const release = () => {
    if (releaseText.trim().toLowerCase() !== String(data?.mode || '').toLowerCase()) {
      notify(`Type "${data?.mode}" exactly to release the kill switch`, 'warning');
      return;
    }
    setConfirmRelease(true);
  };

  const runCycle = async () => {
    setBusy('Cycle');
    setError(null);
    setCycleResult(null);
    try {
      const result = await endpoints.autotraderCycle(
        targetBroker ? { broker: targetBroker } : {},
      );
      setCycleResult(result);
      await autotrader.refresh();
      refreshStatus();
      //: A cycle that refuses is the normal answer on a closed market; saying
      //: "Cycle evaluated" for a STALE_DATA refusal hid the reason.
      notify(
        result.executed
          ? `Cycle on ${result.broker || targetBroker}: ${result.reason}`
          : `Cycle refused: ${result.reason}`,
        result.executed ? 'success' : 'warning',
      );
    } catch (err) {
      setError(err);
      notify(err.message || 'Cycle failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  const sendTicket = async () => {
    if (ticket.confirm.trim().toLowerCase() !== 'demo') {
      notify('Type "demo" in the confirmation field to send this order', 'warning');
      return;
    }
    setBusy('Ticket');
    setError(null);
    setTicketResult(null);
    try {
      const result = await endpoints.autotraderTicket({
        symbol: ticket.symbol.trim().toUpperCase(),
        side: ticket.side,
        stop_pips: Number(ticket.stopPips),
        reward_risk: Number(ticket.rr) || undefined,
        confirmation: ticket.confirm.trim().toLowerCase(),
      });
      setTicketResult(result);
      await autotrader.refresh();
      refreshStatus();
      notify(result.accepted ? 'Demo order accepted by the broker' : 'The risk gate or broker refused the order');
    } catch (err) {
      setError(err);
      notify(err.message || 'Ticket failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  const closePosition = async (position) => {
    setBusy(`Close ${position.position_id}`);
    setError(null);
    try {
      await endpoints.autotraderClose({
        position_id: String(position.position_id),
        broker: position.broker,
        confirmation: 'demo',
      });
      await autotrader.refresh();
      refreshStatus();
      notify(`Closed ${position.symbol} ${position.position_id}`);
    } catch (err) {
      setError(err);
      notify(err.message || 'Close failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Automated trading control"
        subtitle="The loop below runs on a clock and evaluates the newest closed bar; the actions are manual overrides for the same demo account. This console never sets a side, price or volume."
        badge={
          data ? (
            <Badge variant={data.halted ? 'danger' : 'success'}>{data.halted ? 'HALTED' : 'READY'}</Badge>
          ) : (
            <Badge variant="warning">AWAITING API</Badge>
          )
        }
        right={
          <Button variant="secondary" onClick={() => autotrader.refresh()} disabled={autotrader.loading}>
            <RefreshCw className={`w-3.5 h-3.5 ${autotrader.loading ? 'animate-spin' : ''}`} /> Refresh
          </Button>
        }
      />

      <ErrorNote error={error || autotrader.error} onRetry={autotrader.refresh} />
      {autotrader.loading && !data ? <Loading /> : null}

      <ErrorNote error={status ? null : 'status is unavailable, so the automation loop below is not shown'} />
      <AutomationLoop automation={automation} />
      <AutonomousServiceCard notify={notify} refreshStatus={refreshStatus} />

      {data ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5 text-xs">
            {[
              // ``mode`` here is the *execution* mode; the research mode is the
              // deployment setting shown in the header strip.  Labelling both
              // "Mode" made paper and demo look like a contradiction.
              ['Execution mode', data.mode, data.mode === 'demo' ? 'violet' : 'warning'],
              ['Runtime', data.halted ? 'HALTED' : 'ACTIVE', data.halted ? 'danger' : 'success'],
              ['Layer', authorisation.layer_enabled ? 'ENABLED' : 'DISABLED', authorisation.layer_enabled ? 'warning' : 'neutral'],
              ['Routing', authorisation.routing, 'neutral'],
              [
                'Simulated adapters',
                `${simulatedAdapters} of ${adapterCount}`,
                simulatedAdapters === adapterCount ? 'success' : 'warning',
              ],
              ['Dual execution', authorisation.dual_execution ? 'ON' : 'OFF', authorisation.dual_execution ? 'warning' : 'success'],
            ].map(([label, value, tone]) => (
              <div key={label} className="p-2.5 rounded-lg bg-[#0D0F15] border border-[#1B1F2C]">
                <div className="text-[10px] uppercase tracking-wider text-muted">{label}</div>
                <div className="mt-1">
                  <Badge variant={tone}>{String(value).toUpperCase()}</Badge>
                </div>
              </div>
            ))}
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            <Card className="lg:col-span-7 p-4 space-y-3">
              <div className="flex items-center justify-between border-b border-[#1E2230] pb-2">
                <h2 className="text-sm font-semibold">Operator actions</h2>
                <span className="text-[11px] text-muted font-mono">
                  generated {timestamp(data.generated_at)}
                </span>
              </div>

              <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
                <select
                  value={connectAccount}
                  onChange={(event) => setConnectAccount(event.target.value)}
                  className={`${inputClass} sm:max-w-sm`}
                  disabled={busy !== null || !controls.connect}
                  aria-label="Registered account to open a session for"
                >
                  <option value="">
                    {eligibleRegistered.length === 1
                      ? `registered: ${eligibleRegistered[0].name} · ${eligibleRegistered[0].account}`
                      : 'choose a registered account'}
                  </option>
                  {eligibleRegistered.map((row) => (
                    <option key={row.account_id} value={row.account_id}>
                      {row.name} · {row.broker} {row.environment} · {row.account}
                    </option>
                  ))}
                </select>
                <span className="text-[11px] text-muted">
                  sessions come from Settings → Account registry; the deployment environment is not an account
                </span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                <Button
                  variant="success"
                  disabled={!controls.connect || busy !== null}
                  title={why('connect', 'Open a demo broker session for this registered account')}
                  onClick={() =>
                    act(
                      'Connect',
                      () => endpoints.autotraderConnect(connectAccount ? { account_id: connectAccount } : {}),
                      'Broker session opened for the registered account',
                    )
                  }
                >
                  Connect
                </Button>
                <Button
                  variant="secondary"
                  disabled={!controls.disconnect || busy !== null}
                  title={why('disconnect', 'Close the broker session; open positions stay at the broker')}
                  onClick={() => act('Disconnect', endpoints.autotraderDisconnect, 'Adapter disconnected')}
                >
                  Disconnect
                </Button>
                <Button
                  variant="secondary"
                  disabled={!controls.protect || busy !== null}
                  title={why('protect', 'Re-apply missing stop losses at the broker')}
                  onClick={() => act('Protective pass', () => endpoints.autotraderProtect(singleBroker), 'Protective pass finished')}
                >
                  <Wrench className="w-3.5 h-3.5" /> Protect
                </Button>
                <Button
                  variant="secondary"
                  disabled={!controls.reconcile || busy !== null}
                  title={why('reconcile', 'Compare the ledger against the broker book')}
                  onClick={() => act('Reconcile', () => endpoints.autotraderReconcile(singleBroker), 'Ledger reconciled')}
                >
                  Reconcile
                </Button>
                <Button
                  variant="secondary"
                  disabled={!controls.cycle || busy !== null || !targetBroker}
                  onClick={runCycle}
                  title={why(
                    'cycle',
                    targetBroker
                      ? `Evaluate the newest closed bar on ${targetBroker} and submit at most one signal`
                      : 'no connected adapter to evaluate against',
                  )}
                >
                  Cycle
                </Button>
              </div>

              <div className="p-3 rounded-lg bg-[#0B0D12] border border-[#1E2230] space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold text-zinc-200">Cycle target</div>
                  {connectedBrokers.length > 1 ? (
                    <span className="text-[10px] text-muted">
                      {connectedBrokers.length} adapters connected — pick the scope to evaluate
                    </span>
                  ) : null}
                </div>
                {connectedBrokers.length ? (
                  <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
                    <select
                      value={targetBroker}
                      onChange={(event) => setCycleBroker(event.target.value)}
                      className={`${inputClass} sm:max-w-xs`}
                      disabled={busy !== null}
                    >
                      {connectedBrokers.map((broker) => (
                        <option key={broker.name} value={broker.name}>
                          {broker.name} · {broker.environment || 'unknown'} ·{' '}
                          {broker.account?.account || 'no account id'}
                        </option>
                      ))}
                    </select>
                    <span className="text-[11px] text-muted">
                      evaluates the newest closed bar here; the risk gate sizes any order
                      against this account&apos;s equity
                    </span>
                  </div>
                ) : (
                  <p className="text-[11px] text-amber-200">
                    No adapter is connected, so there is no scope to evaluate. Press Connect first — a cycle
                    never guesses an account.
                  </p>
                )}

                {cycleResult && connectedBrokers.length ? (
                  <div className="flex flex-wrap items-center gap-2 text-[11px]">
                    <Badge variant={cycleResult.executed ? 'success' : 'warning'}>
                      {cycleResult.reason || (cycleResult.executed ? 'EXECUTED' : 'REFUSED')}
                    </Badge>
                    <span className="font-mono text-zinc-400">
                      {[cycleResult.broker, cycleResult.symbol, cycleResult.timeframe]
                        .filter(Boolean)
                        .join(' · ') || targetBroker}
                    </span>
                    <span className="text-muted">{cycleResult.detail}</span>
                  </div>
                ) : null}
              </div>

              {blockedReasons.length ? (
                <div className="p-2.5 rounded-lg bg-[#0B0D12] border border-[#1E2230] space-y-1.5">
                  <div className="text-[10px] uppercase tracking-wider text-muted">Why these are unavailable</div>
                  {blockedReasons.map((group) => (
                    <div key={group.reason} className="flex flex-wrap items-baseline gap-1.5 text-[11px]">
                      <span className="font-mono text-zinc-300">
                        {group.names.map((name) => (name === 'close' ? 'close' : name)).join(', ')}
                      </span>
                      <span className="text-muted">— {group.reason}</span>
                    </div>
                  ))}
                </div>
              ) : null}

              <div className="p-3 rounded-lg bg-[#0B0D12] border border-[#1E2230] space-y-2">
                <div className="text-xs font-semibold text-zinc-200">Halt / release</div>
                <div className="flex flex-col sm:flex-row gap-2">
                  <input
                    value={haltReason}
                    onChange={(event) => setHaltReason(event.target.value)}
                    placeholder="Reason (for the audit trail)"
                    className={inputClass}
                  />
                  <Button
                    variant="warning"
                    className="bg-amber-500/20 text-amber-200 border border-amber-500/40 hover:bg-amber-500/30"
                    disabled={!controls.halt || busy !== null}
                    onClick={() => act('Halt', () => endpoints.autotraderHalt(haltReason || 'operator'), 'Kill switch engaged')}
                  >
                    <Power className="w-3.5 h-3.5" /> Halt
                  </Button>
                </div>
                <div className="flex flex-col sm:flex-row gap-2">
                  <input
                    value={releaseText}
                    onChange={(event) => setReleaseText(event.target.value)}
                    placeholder={`Type "${data.mode}" to release`}
                    className={inputClass}
                  />
                  <Button variant="secondary" disabled={!controls.release || busy !== null} onClick={release}>
                    Release
                  </Button>
                </div>
                <p className="text-[11px] text-muted">
                  The switch is global and persisted: it can be engaged before a connection and it survives a restart.
                  Releasing it needs the typed mode name and an armed layer.
                </p>
              </div>

              {(data.warnings || []).length ? (
                <div className="space-y-1.5">
                  <div className="text-[11px] uppercase tracking-wider text-zinc-400">Server warnings</div>
                  {data.warnings.map((warning) => (
                    <div key={warning} className="p-2 rounded bg-amber-500/10 border border-amber-500/25 text-[11px] text-amber-200">
                      {warning}
                    </div>
                  ))}
                </div>
              ) : null}
            </Card>

            <Card className="lg:col-span-5 p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold">Execution permission</h2>
                <Lock className="w-3.5 h-3.5 text-rose-300" />
              </div>
              <div className="space-y-2 text-xs">
                {Object.entries(authorisation.brokers || {}).map(([broker, state]) => {
                  // Three independent facts, never collapsed into one word:
                  // routing decides whether the engine would target it at all,
                  // permission decides whether it may order, and the backend
                  // decides whether that order reaches a real book or a simulator.
                  const label = !state.routed
                    ? 'NOT ROUTED'
                    : state.effective
                      ? state.simulated
                        ? 'PERMITTED (SIM)'
                        : 'PERMITTED (DEMO BROKER)'
                      : state.reason || 'REFUSED';
                  const tone = !state.routed
                    ? 'neutral'
                    : state.effective
                      ? state.simulated
                        ? 'warning'
                        : 'violet'
                      : 'neutral';
                  return (
                    <div key={broker} className="flex items-center justify-between p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                      <span className="text-zinc-300 uppercase">{broker}</span>
                      <Badge variant={tone}>{label}</Badge>
                    </div>
                  );
                })}
                <div
                  className={`flex items-center justify-between p-2.5 rounded bg-[#0B0D12] border ${
                    livePermitted ? 'border-amber-500/25' : 'border-[#1E2230]'
                  }`}
                >
                  <span className="text-zinc-300">Live broker order routing</span>
                  <Badge variant={livePermitted ? 'warning' : 'neutral'}>
                    {livePermitted ? 'CONDITIONED' : 'LOCKED'}
                  </Badge>
                </div>
                {!livePermitted && liveReasons.length ? (
                  <ul className="text-[10px] font-mono text-amber-200/80 pl-4 list-disc">
                    {liveReasons.map((reason) => (
                      <li key={reason}>{reason}</li>
                    ))}
                  </ul>
                ) : null}
                <div className="flex items-center justify-between p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <span className="text-zinc-300">Risk gate pre-check</span>
                  <Badge variant="purple">MANDATORY</Badge>
                </div>
              </div>

              <div className="border-t border-[#1E2230] pt-3 space-y-1.5 text-xs">
                <div className="flex justify-between"><span className="text-zinc-400">Open positions</span><span className="font-mono">{data.exposure?.open_positions ?? 0}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Open volume</span><span className="font-mono">{data.exposure?.open_volume ?? 0}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Unprotected</span><span className="font-mono">{(data.exposure?.unprotected || []).length}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Paper balance</span><span className="font-mono">{money(data.validation?.paper?.balance)}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Reconciliation</span>
                  <Badge
                    variant={
                      data.validation?.comparable === false
                        ? 'neutral'
                        : data.validation?.consistent
                        ? 'success'
                        : 'warning'
                    }
                  >
                    {data.validation?.comparable === false
                      ? 'SEPARATE'
                      : data.validation?.consistent
                      ? 'CONSISTENT'
                      : 'CHECK'}
                  </Badge>
                </div>
              </div>
            </Card>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <Card className="p-4">
              <h2 className="text-sm font-semibold mb-2">Broker accounts</h2>
              {(data.accounts && Object.keys(data.accounts).length) ? (
                Object.entries(data.accounts).map(([name, account]) => (
                  <div key={name} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230] text-xs mb-2">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold uppercase">{name}</span>
                      <Badge variant={account.is_demo ? 'warning' : 'danger'}>{account.environment}</Badge>
                    </div>
                    <div className="grid grid-cols-3 gap-2 font-mono text-[11px] mt-1.5">
                      <div>bal {money(account.balance, account.currency)}</div>
                      <div>eq {money(account.equity, account.currency)}</div>
                      <div>free {money(account.margin_available, account.currency)}</div>
                    </div>
                    {account.equity_source ? (
                      <div className="text-[10px] text-muted mt-1">equity from: {account.equity_source}</div>
                    ) : null}
                    {accountSources[name] ? (
                      <div className="text-[10px] text-muted mt-1">
                        registered account: {accountSources[name].name} · {accountSources[name].account} ·{' '}
                        <span className="font-mono">{accountSources[name].account_id}</span>
                      </div>
                    ) : null}
                  </div>
                ))
              ) : (
                <p className="text-xs text-muted">Nothing is connected, so there is no account to show.</p>
              )}
            </Card>

            <Card className="p-4">
              <div className="flex items-center justify-between mb-2">
                <h2 className="text-sm font-semibold">Account registry</h2>
                <Badge variant={registration?.available ? 'success' : 'warning'}>
                  {registration?.available ? `${eligibleRegistered.length} ELIGIBLE` : 'NOTHING TO TRADE'}
                </Badge>
              </div>
              {(registration?.accounts || []).length ? (
                <div className="space-y-1.5 text-xs">
                  {registration.accounts.map((row) => (
                    <div key={row.account_id} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold">{row.name}</span>
                        <Badge variant={row.eligible ? 'success' : 'neutral'}>
                          {row.eligible ? 'ELIGIBLE' : String(row.reason).replace(/_/g, ' ').toLowerCase()}
                        </Badge>
                      </div>
                      <div className="font-mono text-[10px] text-muted mt-0.5">
                        {row.broker} · {row.environment} · {row.account || 'no number'} · {row.execution_mode} ·{' '}
                        {row.status}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-muted">
                  No account is registered, so there is no broker session to open. Add one in Settings → Account
                  registry — an account id in the deployment environment is not an account.
                </p>
              )}
              {registration?.available === false && registration?.detail ? (
                <p className="text-[10px] text-amber-200 mt-2">{registration.detail}</p>
              ) : null}
            </Card>

            <Card className="p-4">
              <h2 className="text-sm font-semibold mb-2">Execution ledger</h2>
              <div className="overflow-x-auto max-h-64 overflow-y-auto">
                <table className="w-full text-[11px] text-left font-mono">
                  <thead className="text-zinc-400 border-b border-[#1E2230] sticky top-0 bg-[#11131A]">
                    <tr>
                      <th className="p-2">Status</th>
                      <th className="p-2">Broker</th>
                      <th className="p-2">Symbol</th>
                      <th className="p-2">Side</th>
                      <th className="p-2">Vol</th>
                      <th className="p-2">Code</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1E2230]">
                    {(data.history || []).map((row) => (
                      <tr key={row.client_order_id}>
                        <td className="p-2">
                          <Badge variant={row.status === 'filled' ? 'success' : row.status === 'rejected' ? 'danger' : 'neutral'}>
                            {row.status}
                          </Badge>
                        </td>
                        <td className="p-2">{row.broker}</td>
                        <td className="p-2">{row.symbol}</td>
                        <td className="p-2">{row.side}</td>
                        <td className="p-2">{row.volume}</td>
                        <td className="p-2">{row.code || '—'}</td>
                      </tr>
                    ))}
                    {!(data.history || []).length ? (
                      <tr><td colSpan="6" className="p-4 text-center text-muted font-sans">No order has ever been reserved by this deployment.</td></tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </Card>
          </div>

          <Card className="p-4 space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold">Demo ticket</h2>
              <Badge variant={controls.ticket ? 'violet' : 'neutral'}>
                {controls.ticket ? 'ARMED' : 'DISABLED'}
              </Badge>
            </div>
            <p className="text-[11px] text-muted">
              A deliberate market order on the demo account. The price is the broker&apos;s own quote, the size comes
              from the risk gate, and the stop is mandatory (minimum 5 pips — a tighter stop would multiply the
              position size). Type <span className="font-mono">demo</span> to confirm — a click alone is not one.
            </p>
            <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
              <Field label="Symbol">
                <input
                  value={ticket.symbol}
                  onChange={(event) => setTicket({ ...ticket, symbol: event.target.value.toUpperCase() })}
                  className={inputClass}
                  placeholder="EURUSD"
                />
              </Field>
              <Field label="Side">
                <select
                  value={ticket.side}
                  onChange={(event) => setTicket({ ...ticket, side: event.target.value })}
                  className={inputClass}
                >
                  <option value="BUY">BUY</option>
                  <option value="SELL">SELL</option>
                </select>
              </Field>
              <Field label="Stop (pips)">
                <input
                  type="number"
                  min="1"
                  step="1"
                  value={ticket.stopPips}
                  onChange={(event) => setTicket({ ...ticket, stopPips: event.target.value })}
                  className={inputClass}
                />
              </Field>
              <Field label="Reward : risk">
                <input
                  type="number"
                  min="1"
                  step="0.1"
                  value={ticket.rr}
                  onChange={(event) => setTicket({ ...ticket, rr: event.target.value })}
                  className={inputClass}
                />
              </Field>
              <Field label="Type demo">
                <input
                  value={ticket.confirm}
                  onChange={(event) => setTicket({ ...ticket, confirm: event.target.value })}
                  className={inputClass}
                  placeholder="demo"
                />
              </Field>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="danger"
                disabled={!controls.ticket || busy !== null}
                title={why('ticket', 'Send one market order on the demo account, sized by the risk gate')}
                onClick={sendTicket}
              >
                Send demo order
              </Button>
              {ticketResult ? (
                <Badge variant={ticketResult.accepted ? 'success' : 'danger'}>
                  {ticketResult.reason || (ticketResult.accepted ? 'ACCEPTED' : 'REJECTED')}
                </Badge>
              ) : null}
              {ticketResult?.rejections?.length ? (
                <span className="text-[11px] text-rose-300">
                  {ticketResult.rejections.map((item) => `${item.broker}: ${item.code} ${item.message}`).join('; ')}
                </span>
              ) : null}
              {ticketResult?.risk?.lots ? (
                <span className="text-[11px] text-zinc-400 font-mono">sized {ticketResult.risk.lots} lots</span>
              ) : null}
            </div>

            <div className="border-t border-[#1E2230] pt-2">
              <div className="text-[11px] uppercase tracking-wider text-zinc-400 mb-1.5">Open broker positions</div>
              {(data.positions || []).length ? (
                <div className="space-y-1.5">
                  {data.positions.map((position) => (
                    <div
                      key={position.position_id}
                      className="flex items-center justify-between gap-2 p-2 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px] font-mono"
                    >
                      <span className="text-zinc-300">
                        {position.symbol} {position.side} {position.volume} @ {price(position.entry_price, 5)}
                        {position.stop_price ? ` · SL ${price(position.stop_price, 5)}` : ' · NO STOP'}
                      </span>
                      <Button
                        variant="secondary"
                        disabled={!controls.close || busy !== null}
                        title={why('close', 'Close this position at the broker')}
                        onClick={() => closePosition(position)}
                      >
                        Close
                      </Button>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-[11px] text-muted">No open broker position.</p>
              )}
            </div>
          </Card>

          <Callout tone="locked" title="Two ways in — neither of them can skip the risk gate">
            <span className="font-mono">Cycle</span> lets the server evaluate the newest closed bar: the strategy proposes a
            signal and the risk gate sizes it against the broker&apos;s own equity. The <span className="font-mono">Demo ticket</span>{' '}
            above is the operator&apos;s own entry, but it only carries direction and stop distance — the price is the
            broker&apos;s quote, the size is computed, and the stop is mandatory. Both paths need{' '}
            <span className="font-mono">CTRADER_DEMO_AUTOTRADE_ENABLED</span>, a connected demo broker and an armed layer;
            with that opt-in off the server answers 409 and no order can be generated.{' '}
            {livePermitted
              ? 'Live routing exists only through a live account that carries its own recorded authorisation: this page cannot supply one, and the permission matrix above is per account.'
              : 'Live routing is refused by this deployment: the missing condition is listed in the permission panel above.'}
          </Callout>
        </>
      ) : null}

      <ConfirmDialog
        open={confirmRelease}
        title="Release the kill switch?"
        message={`This re-arms new order submission for the ${data?.mode} environment. Protective management and reconciliation are unaffected.`}
        confirmLabel="Release kill switch"
        onCancel={() => setConfirmRelease(false)}
        onConfirm={() => {
          setConfirmRelease(false);
          act('Release', () => endpoints.autotraderRelease(releaseText.trim().toLowerCase()), 'Kill switch released');
          setReleaseText('');
        }}
      />
    </div>
  );
}

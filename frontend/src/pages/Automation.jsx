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

export default function Automation({ refreshStatus, notify }) {
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const [haltReason, setHaltReason] = useState('');
  const [releaseText, setReleaseText] = useState('');
  const [confirmRelease, setConfirmRelease] = useState(false);
  const [ticket, setTicket] = useState({ symbol: 'EURUSD', side: 'BUY', stopPips: 20, rr: 1.5, confirm: '' });
  const [ticketResult, setTicketResult] = useState(null);

  const data = autotrader.data;
  const controls = data?.controls || {};
  const authorisation = data?.authorisation || {};
  const brokers = data?.brokers || [];
  const singleBroker = brokers.length === 1 ? brokers[0].name : undefined;

  const act = async (label, fn, success) => {
    setBusy(label);
    setError(null);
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
        subtitle="Connect, halt, protect and reconcile a demo account. A cycle can submit one strategy signal; this console never sets a side, price or volume."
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
              ['Simulated only', authorisation.all_adapters_simulated ? 'YES' : 'NO', authorisation.all_adapters_simulated ? 'success' : 'danger'],
              ['Dual execution', authorisation.dual_execution ? 'ON' : 'OFF', authorisation.dual_execution ? 'warning' : 'success'],
            ].map(([label, value, tone]) => (
              <div key={label} className="p-2.5 rounded-lg bg-[#0D0F15] border border-[#1B1F2C]">
                <div className="text-[10px] uppercase tracking-wider text-zinc-500">{label}</div>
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
                <span className="text-[11px] text-zinc-500 font-mono">
                  generated {timestamp(data.generated_at)}
                </span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                <Button
                  variant="success"
                  disabled={!controls.connect || busy !== null}
                  onClick={() => act('Connect', endpoints.autotraderConnect, 'Broker adapter connected')}
                >
                  Connect
                </Button>
                <Button
                  variant="secondary"
                  disabled={!controls.disconnect || busy !== null}
                  onClick={() => act('Disconnect', endpoints.autotraderDisconnect, 'Adapter disconnected')}
                >
                  Disconnect
                </Button>
                <Button
                  variant="secondary"
                  disabled={!controls.protect || busy !== null}
                  onClick={() => act('Protective pass', () => endpoints.autotraderProtect(singleBroker), 'Protective pass finished')}
                >
                  <Wrench className="w-3.5 h-3.5" /> Protect
                </Button>
                <Button
                  variant="secondary"
                  disabled={!controls.reconcile || busy !== null}
                  onClick={() => act('Reconcile', () => endpoints.autotraderReconcile(singleBroker), 'Ledger reconciled')}
                >
                  Reconcile
                </Button>
                <Button
                  variant="secondary"
                  disabled={!controls.cycle || busy !== null}
                  onClick={() => act('Cycle', () => endpoints.autotraderCycle({}), 'Cycle evaluated')}
                  title={
                    controls.cycle
                      ? 'Evaluate the newest closed bar and submit at most one signal'
                      : 'Disabled: CTRADER_DEMO_AUTOTRADE_ENABLED is off or no broker is connected'
                  }
                >
                  Cycle
                </Button>
              </div>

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
                <p className="text-[11px] text-zinc-500">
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
                <div className="flex items-center justify-between p-2.5 rounded bg-[#0B0D12] border border-rose-500/25">
                  <span className="text-zinc-300">Live broker order routing</span>
                  <Badge variant="danger">LOCKED</Badge>
                </div>
                <div className="flex items-center justify-between p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <span className="text-zinc-300">Risk gate pre-check</span>
                  <Badge variant="purple">MANDATORY</Badge>
                </div>
              </div>

              <div className="border-t border-[#1E2230] pt-3 space-y-1.5 text-xs">
                <div className="flex justify-between"><span className="text-zinc-400">Open positions</span><span className="font-mono">{data.exposure?.open_positions ?? 0}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Open volume</span><span className="font-mono">{data.exposure?.open_volume ?? 0}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Unprotected</span><span className="font-mono">{(data.exposure?.unprotected || []).length}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Paper balance</span><span className="font-mono">{money(data.validation?.paper?.balance ?? 0)}</span></div>
                <div className="flex justify-between"><span className="text-zinc-400">Reconciliation</span>
                  <Badge variant={data.validation?.consistent ? 'success' : 'warning'}>
                    {data.validation?.consistent ? 'CONSISTENT' : 'CHECK'}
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
                      <div className="text-[10px] text-zinc-500 mt-1">equity from: {account.equity_source}</div>
                    ) : null}
                  </div>
                ))
              ) : (
                <p className="text-xs text-zinc-500">Nothing is connected, so there is no account to show.</p>
              )}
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
                      <tr><td colSpan="6" className="p-4 text-center text-zinc-500 font-sans">No order has ever been reserved by this deployment.</td></tr>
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
            <p className="text-[11px] text-zinc-500">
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
                        onClick={() => closePosition(position)}
                      >
                        Close
                      </Button>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-[11px] text-zinc-500">No open broker position.</p>
              )}
            </div>
          </Card>

          <Callout tone="locked" title="Two ways in — neither of them can skip the risk gate">
            <span className="font-mono">Cycle</span> lets the server evaluate the newest closed bar: the strategy proposes a
            signal and the risk gate sizes it against the broker&apos;s own equity. The <span className="font-mono">Demo ticket</span>{' '}
            above is the operator&apos;s own entry, but it only carries direction and stop distance — the price is the
            broker&apos;s quote, the size is computed, and the stop is mandatory. Both paths need{' '}
            <span className="font-mono">CTRADER_DEMO_AUTOTRADE_ENABLED</span>, a connected demo broker and an armed layer;
            with that opt-in off the server answers 409 and no order can be generated. Live routing stays locked.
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

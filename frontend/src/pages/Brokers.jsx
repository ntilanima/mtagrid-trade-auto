/**
 * Broker connections — read-only by design.
 *
 * Credentials live in the server environment and are never collected here. The
 * page reports what the adapters say, including the capabilities they do not
 * have, rather than offering a form that cannot work.
 */
import { useState } from 'react';
import { Info, Lock, Plus, RefreshCw, ShieldCheck } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, Loading, SectionHeader } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import {
  brokerStateLabel,
  brokerStateTone,
  describeBrokerPermission,
  routingLabel,
} from '../lib/brokers.js';
import { money, timestamp } from '../lib/format.js';
import Mt5Panel from '../components/Mt5Panel';

function valueOrUnavailable(value, formatter) {
  return value === null || value === undefined ? 'Unavailable' : formatter(value);
}

function HealthRow({ label, value }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <dt className="text-muted">{label}</dt>
      <dd className="text-zinc-300">{value}</dd>
    </div>
  );
}

function BrokerStateCard({ name, health, error, note }) {
  const state = health?.state || (error ? 'unavailable' : 'unknown');
  const tone = brokerStateTone(state);
  const simulated = Boolean(health?.simulated);
  return (
    <Card className="p-3.5 space-y-2">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold">{name}</h2>
          <p className="text-[11px] text-muted">
            {simulated
              ? 'simulated terminal — no broker is contacted'
              : 'reported by the adapter and the terminal/bridge'}
          </p>
        </div>
        <Badge variant={tone}>{brokerStateLabel(state)}</Badge>
      </div>
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-[11px] font-mono">
        <HealthRow label="Connected" value={health?.connected ? 'yes' : 'no'} />
        <HealthRow label="Healthy" value={health?.healthy ? 'yes' : 'no'} />
        <HealthRow
          label="Demo verified"
          value={
            //: Absent is not "no": the cTrader adapter reports no such field, and the card
            //: used to answer "no" on its behalf. A simulator's verification is also not a
            //: broker's verification, so it says which it is.
            health?.account_verified === undefined || health?.account_verified === null
              ? 'not reported'
              : simulated
                ? 'n/a (simulator)'
                : health.account_verified
                  ? 'yes'
                  : 'no'
          }
        />
        <HealthRow
          label="Bridge"
          value={
            health?.bridge_configured
              ? health?.bridge_reachable === false
                ? 'unreachable'
                : 'configured'
              : 'not configured'
          }
        />
      </dl>
      {health?.detail ? <p className="text-[11px] text-zinc-400">{health.detail}</p> : null}
      {note ? <p className="text-[11px] text-amber-200/90">{note}</p> : null}
      {error ? (
        <p className="text-[11px] text-rose-300">Health unavailable: {error.message || 'request failed'}</p>
      ) : null}
    </Card>
  );
}

export default function Brokers({ notify, status, navigate }) {
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  const health = useApi(() => endpoints.marketDataHealth(), [], { pollMs: 30000 });
  const ctrader = useApi(() => endpoints.ctraderAccount(), [], { pollMs: 30000 });
  const executionHealth = useApi(() => endpoints.brokerHealth(), [], { pollMs: 20000 });
  //: The page reported adapter and feed state but never the *accounts*. A deployment with
  //: a registered, credentialled account and a STOPPED engine looked identical to one with
  //: nothing configured — while the cTrader card said "Account: Unavailable".
  const registry = useApi(() => endpoints.accounts(), [], { pollMs: 30000 });
  const engines = useApi(() => endpoints.engines(), [], { pollMs: 30000 });
  const [busy, setBusy] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [verification, setVerification] = useState(null);

  const data = autotrader.data;
  const brokers = data?.brokers || [];
  const provider = health.data || {};
  const account = ctrader.data || {};
  const connected = Boolean(account.verified && account.connected);
  //: Routing is reported by the health probe and by the panel; either answer is
  //: the same setting. Never inferred from "which brokers are configured".
  const routing = executionHealth.data?.routing || data?.authorisation?.routing || null;
  const dualExecution = Boolean(data?.authorisation?.dual_execution);
  const accountRows = registry.data?.accounts || [];
  //: Live posture comes from the server (`/api/status.live_trading`), never from
  //: this file. The card used to assert that live trading was impossible, which
  //: AM-1 and AM-2 made false: it is now a conjunction, and the missing condition
  //: has a name.
  const livePermitted = Boolean(status?.live_trading?.permitted);
  const liveAuthorised = Boolean(status?.live_trading?.authorised);
  const liveReasons = status?.live_trading?.blocking_reasons || [];
  const engineByAccount = new Map(
    (engines.data?.engines || []).map((engine) => [engine.account_id, engine]),
  );

  const syncAccount = async () => {
    setBusy('sync');
    setActionError(null);
    try {
      const snapshot = await endpoints.ctraderSync();
      ctrader.setData(snapshot);
      notify?.(
        snapshot.verified
          ? `cTrader demo account verified · ${snapshot.account || 'masked id'}`
          : 'cTrader account sync did not verify: see the error below',
        snapshot.verified ? 'info' : 'warning'
      );
    } catch (err) {
      setActionError(err);
      notify?.(err.message || 'cTrader account sync failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  const verifyFeed = async () => {
    setBusy('verify');
    setActionError(null);
    try {
      const result = await endpoints.ctraderVerify();
      setVerification(result);
      if (result.account) ctrader.setData(result.account);
      await health.refresh();
      notify?.(
        result.market_data?.ok
          ? 'Genuine cTrader candles verified'
          : 'Market-data verification failed: no candles were substituted',
        result.market_data?.ok ? 'info' : 'warning'
      );
    } catch (err) {
      setActionError(err);
      notify?.(err.message || 'cTrader verification failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Broker connections"
        subtitle="Adapter status and capability. There is no credential form: secrets belong in the server environment, not in a browser."
        badge={<Badge variant="success">NO SECRETS IN THE UI</Badge>}
      />

      <Callout tone="info" title="Intended hybrid architecture">
        Central intelligence (market data → indicators → strategy → risk) is broker-independent. The adapter layer maps the
        same normalised intent onto MT5 or cTrader, and each adapter reports its own capability. Only demo/simulated
        execution is reachable in this build.
      </Callout>

      <Mt5Panel notify={notify} />

      <Card className="p-3 space-y-2">
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <span className="uppercase tracking-wider text-zinc-400">Actual routing</span>
          <Badge variant={routing === 'hybrid' ? 'purple' : 'neutral'}>{routingLabel(routing).toUpperCase()}</Badge>
          <Badge variant={dualExecution ? 'warning' : 'neutral'}>
            DUAL EXECUTION: {dualExecution ? 'ON' : 'OFF'}
          </Badge>
          <Badge variant={executionHealth.data?.layer_enabled ? 'warning' : 'neutral'}>
            LAYER: {executionHealth.data?.layer_enabled ? 'ENABLED' : 'DISABLED'}
          </Badge>
        </div>
        <p className="text-[11px] text-muted">
          {routing === 'hybrid'
            ? dualExecution
              ? 'Hybrid routing with dual execution on: one signal can open a position on both brokers, each with its own quote and idempotency key.'
              : 'Hybrid routing with dual execution off: the primary platform receives the order and the second broker stays idle for that signal.'
            : `Only ${routingLabel(routing)} receives orders. The other adapter is still reported below, because "reachable" and "routed" are different questions.`}
        </p>
      </Card>

      <div className="grid gap-3 sm:grid-cols-2">
        <BrokerStateCard
          name="MetaTrader 5 execution"
          health={executionHealth.data?.brokers?.mt5}
          error={executionHealth.error}
        />
        <BrokerStateCard
          name="cTrader execution"
          health={executionHealth.data?.brokers?.ctrader}
          error={executionHealth.error}
          note={
            connected && !executionHealth.data?.brokers?.ctrader?.connected
              ? 'The read-only account session below is open; execution is a separate transport and is not.'
              : null
          }
        />
      </div>

      <Card className="p-3.5 space-y-2">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Registered accounts</h2>
            <p className="text-[11px] text-muted">
              The account rows this deployment knows, with the engine registered against each. A row being
              <span className="font-mono"> verified </span> means its credentials were accepted at registration —
              it is not a live session, which is what the adapter cards above report.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant="neutral">{accountRows.length} account{accountRows.length === 1 ? '' : 's'}</Badge>
            <Badge variant="neutral">{engineByAccount.size} engine{engineByAccount.size === 1 ? '' : 's'}</Badge>
          </div>
        </div>

        {registry.error ? (
          <p className="text-[11px] text-rose-300">Account registry unavailable: {registry.error.message || 'request failed'}</p>
        ) : null}

        {accountRows.length ? (
          <div className="overflow-x-auto">
            <table className="w-full text-[11px] text-left min-w-[720px]">
              <thead className="text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="p-2">Account</th>
                  <th className="p-2">Broker / environment</th>
                  <th className="p-2">Mode</th>
                  <th className="p-2">Strategy</th>
                  <th className="p-2">Registry</th>
                  <th className="p-2">Credentials</th>
                  <th className="p-2">Engine</th>
                  <th className="p-2">Last activity</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1E2230] font-mono">
                {accountRows.map((row) => {
                  const engine = engineByAccount.get(row.id);
                  const state = engine?.state || 'NO ENGINE';
                  const tone = ['RUNNING', 'LIVE'].includes(state)
                    ? 'success'
                    : ['ERROR', 'BLOCKED'].includes(state)
                      ? 'danger'
                      : 'neutral';
                  const lastSeen = engine?.last_execution_at || engine?.last_market_data_at || engine?.heartbeat_at;
                  return (
                    <tr key={row.id}>
                      <td className="p-2">
                        <span className="font-sans font-semibold text-zinc-100">{row.name}</span>
                        <div className="text-muted">{row.account || '—'}</div>
                      </td>
                      <td className="p-2">
                        {row.broker} · {row.environment}
                      </td>
                      <td className="p-2">
                        {row.execution_mode}
                        {row.live_trading_authorised ? '' : <div className="text-muted">live not authorised</div>}
                      </td>
                      <td className="p-2">
                        {row.strategy_key}
                        <div className="text-muted">{(row.symbols || []).join(', ') || '—'}</div>
                      </td>
                      <td className="p-2">
                        <Badge variant={row.status === 'verified' ? 'success' : 'warning'}>{row.status}</Badge>
                        {row.is_enabled ? null : <div className="text-muted">disabled</div>}
                      </td>
                      <td className="p-2">{row.credentials?.present ? 'present' : 'missing'}</td>
                      <td className="p-2">
                        <Badge variant={tone}>{state}</Badge>
                        {engine?.error_state ? <div className="text-rose-300">{engine.error_state}</div> : null}
                      </td>
                      <td className="p-2 text-muted">{lastSeen ? timestamp(lastSeen) : 'never'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="space-y-2">
            <p className="text-[11px] text-amber-200">
              No account is registered. Adding one now also registers its engine (left `STOPPED`), so the
              remaining steps are its credentials and its execution mode.
            </p>
            <Button variant="secondary" onClick={() => navigate?.('settings', { tab: 'account-registry' })}>
              <Plus className="w-3.5 h-3.5" /> Add an account
            </Button>
          </div>
        )}
      </Card>

      <ErrorNote
        error={actionError || autotrader.error || health.error || ctrader.error}
        onRetry={() => {
          autotrader.refresh();
          health.refresh();
          ctrader.refresh();
        }}
      />
      {(autotrader.loading && !data) || (health.loading && !health.data) ? <Loading /> : null}

      <Card className={`p-4 space-y-3 ${connected ? 'border-emerald-500/25' : 'border-amber-500/25'}`}>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">cTrader demo account · read-only</h2>
            <p className="text-xs text-zinc-400">
              Broker-reported values from the account-only transport. Equity and margin show
              <span className="font-mono"> Unavailable </span>
              when cTrader does not publish them; the balance is never substituted.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={connected ? 'success' : account.error ? 'danger' : 'warning'}>
              {connected ? 'CONNECTED' : account.error ? 'ERROR' : 'NOT VERIFIED'}
            </Badge>
            <Button
              variant="secondary"
              onClick={syncAccount}
              disabled={busy !== null}
              title="Open a read-only cTrader account session and read the account snapshot"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${busy === 'sync' ? 'animate-spin' : ''}`} /> Sync account
            </Button>
            <Button
              onClick={verifyFeed}
              disabled={busy !== null}
              title="Fetch genuine cTrader candles and report freshness; nothing is substituted"
            >
              <ShieldCheck className="w-3.5 h-3.5" /> {busy === 'verify' ? 'Verifying…' : 'Verify market data'}
            </Button>
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-4 gap-2 text-xs font-mono">
          {[
            ['Broker', account.broker || '—'],
            ['Account', account.account || 'Unavailable'],
            ['Environment', String(account.environment || 'demo').toUpperCase()],
            ['Connection', connected ? 'Connected' : 'Disconnected'],
            ['Balance', valueOrUnavailable(account.balance, (v) => money(v, account.currency || 'USD'))],
            ['Currency', account.currency || 'Unavailable'],
            ['Equity', valueOrUnavailable(account.equity, (v) => money(v, account.currency || 'USD'))],
            ['Used margin', valueOrUnavailable(account.used_margin, (v) => money(v, account.currency || 'USD'))],
            ['Free margin', valueOrUnavailable(account.free_margin, (v) => money(v, account.currency || 'USD'))],
            ['Leverage', account.leverage ? `1:${account.leverage}` : 'Unavailable'],
            ['Last sync', account.last_sync ? timestamp(account.last_sync) : 'Never'],
            ['Money digits', account.money_digits ?? 'Unavailable'],
          ].map(([label, value]) => (
            <div key={label} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-muted font-sans">{label}</div>
              <div className="mt-1 break-words">{value}</div>
            </div>
          ))}
        </div>

        <div className="flex flex-wrap gap-1.5">
          {[
            ['API approved', account.configuration?.api_approved],
            ['Transport enabled', account.configuration?.transport_enabled],
          ].map(([label, ok]) => (
            <Badge key={label} variant={ok ? 'success' : 'danger'}>
              {label}: {ok ? 'YES' : 'NO'}
            </Badge>
          ))}
          {/* AM-2: the declaration is a value, not a "demo-only" yes/no. */}
          <Badge variant={account.configuration?.is_demo ? 'success' : 'warning'}>
            ENV: {account.configuration?.is_demo ? 'DEMO' : 'LIVE'}
          </Badge>
        </div>

        {!account.available && !account.error ? (
          <p className="text-[11px] text-amber-200/90">
            No cTrader session is open, so every value above is <span className="font-mono">Unavailable</span>{' '}
            rather than zero — the balance is never substituted. <span className="font-mono">Sync account</span>{' '}
            opens a read-only account session; <span className="font-mono">Verify market data</span> fetches genuine
            candles through it and reports their age.
          </p>
        ) : null}
        {account.error ? (
          <div className="p-2.5 rounded border border-rose-500/30 bg-rose-500/10 text-[11px] text-rose-200 font-mono">
            {account.error.code}: {account.error.message}
          </div>
        ) : null}

        {Array.isArray(account.warnings) && account.warnings.length ? (
          <ul className="text-[11px] text-amber-200/90 list-disc list-inside space-y-0.5">
            {account.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        ) : null}

        {verification?.market_data ? (
          <div
            className={`p-2.5 rounded border text-[11px] font-mono ${
              verification.market_data.ok
                ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
                : 'border-rose-500/30 bg-rose-500/10 text-rose-200'
            }`}
          >
            {verification.market_data.ok ? (
              <>
                {verification.market_data.source} · {verification.market_data.symbol}{' '}
                {verification.market_data.timeframe} · {verification.market_data.rows} closed candles · last{' '}
                {timestamp(verification.market_data.last_candle_at)} ·{' '}
                {verification.market_data.fresh ? 'fresh' : 'stale'}
              </>
            ) : (
              <>
                {verification.market_data.error?.code}: {verification.market_data.error?.message}
              </>
            )}
          </div>
        ) : null}
      </Card>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {brokers.map((broker) => {
          const permission = describeBrokerPermission(data?.broker_permissions?.[broker.name], {
            connected: Boolean(broker.connected),
          });
          return (
            <Card key={broker.name} className="p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold uppercase">{broker.name}</h2>
                  <p className="text-xs text-zinc-400">
                    {broker.connected ? `Connected · ${broker.environment}` : 'Not connected'}
                  </p>
                </div>
                <Badge variant={broker.connected ? 'success' : 'neutral'}>
                  {broker.connected ? 'CONNECTED' : 'STANDBY'}
                </Badge>
              </div>

              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <div className="text-[10px] uppercase text-muted">Orders permitted</div>
                  <div className="mt-1">
                    <Badge variant={permission.effective ? 'warning' : 'neutral'}>{permission.label}</Badge>
                  </div>
                </div>
                <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <div className="text-[10px] uppercase text-muted">Account</div>
                  <div className="font-mono mt-1">
                    {broker.account ? `${broker.account.account} · ${broker.account.currency}` : '—'}
                  </div>
                </div>
                <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <div className="text-[10px] uppercase text-muted">Balance</div>
                  <div className="font-mono mt-1">{broker.account ? money(broker.account.balance, broker.account.currency) : '—'}</div>
                </div>
                <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <div className="text-[10px] uppercase text-muted">Equity</div>
                  <div className="font-mono mt-1">{broker.account ? money(broker.account.equity, broker.account.currency) : '—'}</div>
                </div>
              </div>

              <div className="text-[11px] text-muted flex items-start gap-2">
                <Info className="w-3.5 h-3.5 mt-0.5 shrink-0" />
                Credentials, server names and tokens are configured in the server environment
                (<span className="font-mono">.env</span>) and are never requested by this console.
              </div>
            </Card>
          );
        })}

        <Card className={`p-4 space-y-3 ${livePermitted ? 'border-amber-500/25' : 'border-[#1E2230]'}`}>
          <div className="flex items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Live institutional account</h2>
              <p className="text-xs text-zinc-400">
                {livePermitted
                  ? 'Permitted by this deployment · reached only through a registered, authorised live account.'
                  : 'Not permitted by this deployment: an incomplete live conjunction refuses it.'}
              </p>
            </div>
            <Badge variant={livePermitted ? 'warning' : 'neutral'}>
              <Lock className="w-3 h-3" /> {livePermitted ? 'PERMITTED' : 'LOCKED'}
            </Badge>
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs font-mono">
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]"><div className="text-[10px] uppercase text-muted font-sans">Balance</div>—</div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]"><div className="text-[10px] uppercase text-muted font-sans">Equity</div>—</div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]"><div className="text-[10px] uppercase text-muted font-sans">Orders</div>{livePermitted ? 'CONDITIONED' : 'REFUSED'}</div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]"><div className="text-[10px] uppercase text-muted font-sans">Order path armed</div>{liveAuthorised ? 'YES' : 'NO'}</div>
          </div>
          <p className={`text-[11px] ${livePermitted ? 'text-amber-200/80' : 'text-zinc-400'}`}>
            {livePermitted
              ? 'A live balance is reported only by that account’s own session, after the account carries a recorded authorisation. An MT5 live session additionally needs MT5_BRIDGE_ALLOW_LIVE on the Windows host. Nothing on this page can widen either.'
              : 'The deployment refuses live trading until every condition holds. The gaps are listed here rather than described in prose.'}
          </p>
          {!livePermitted && liveReasons.length ? (
            <ul className="text-[11px] font-mono text-amber-200/80 space-y-0.5 pl-4 list-disc">
              {liveReasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : null}
        </Card>
      </div>

      <Card className="p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Market-data provider</h2>
          <Badge variant={provider.simulated ? 'warning' : provider.verified ? 'success' : 'danger'}>
            {provider.simulated
              ? 'SIMULATED FEED'
              : provider.verified
              ? provider.healthy
                ? 'VERIFIED LIVE FEED'
                : 'VERIFIED BUT STALE'
              : 'NOT VERIFIED'}
          </Badge>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">name: {provider.name || '—'}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">healthy: {String(provider.healthy ?? '—')}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">verified: {String(provider.verified ?? '—')}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">token valid: {String(provider.token_valid ?? '—')}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">source: {provider.source || provider.last_symbol || '—'}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">last candle: {provider.last_bar_at ? timestamp(provider.last_bar_at) : '—'}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">last sync: {provider.last_success_at ? timestamp(provider.last_success_at) : 'Never'}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">transport: {provider.transport || provider.configured_provider || '—'}</div>
        </div>
        {provider.detail ? <p className="text-[11px] text-zinc-400">{provider.detail}</p> : null}
        {provider.fallback_active ? (
          <p className="text-[11px] text-amber-200/90">{provider.fallback_reason}</p>
        ) : null}
        <p className="text-[11px] text-muted font-mono">status generated {timestamp(provider.generated_at || data?.generated_at)}</p>
      </Card>
    </div>
  );
}

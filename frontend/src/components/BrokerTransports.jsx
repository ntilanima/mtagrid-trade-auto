/**
 * Deployment transports — the connections the *server* owns, not the accounts.
 *
 * The confusion this component exists to end: a deployment shows a cTrader
 * account, an MT5 gateway and a market-data feed even when the account registry
 * is empty, because all three come from the server environment (`CTRADER_*`,
 * `MT5_*`). Reading them as "my accounts" makes deleting an account look broken,
 * so they are kept behind one disclosure whose summary says so in words.
 *
 * Presentational by design: the page owns the polling (so MT5 status is read
 * once for the account cards *and* this panel) and passes state down.
 */
import { RefreshCw, ShieldCheck } from 'lucide-react';
import { Badge, Button, Callout } from './ui.jsx';
import { money, timestamp } from '../lib/format.js';

function valueOrUnavailable(value, formatter) {
  return value === null || value === undefined ? 'Unavailable' : formatter(value);
}

function Tile({ label, value, mono = true, className = '' }) {
  return (
    <div className={`p-2.5 rounded bg-[#0B0D12] border border-[#1E2230] ${className}`}>
      <div className="text-[10px] uppercase tracking-wider text-muted">{label}</div>
      <div className={`mt-1 break-words ${mono ? 'font-mono' : ''}`}>{value}</div>
    </div>
  );
}

function Detail({ label, value }) {
  return (
    <div className="rounded-lg border border-white/5 bg-white/[0.02] px-2 py-1.5">
      <div className="uppercase tracking-wider text-[10px] text-muted">{label}</div>
      <div className="text-zinc-200 mt-0.5">{value}</div>
    </div>
  );
}

/** Gateway, terminal and session settings for MT5 — no account list. */
function Mt5TransportCard({ status, error }) {
  const permitted = Boolean(status?.permitted);
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-xs font-semibold text-zinc-200">MetaTrader 5 gateway</h4>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant={status?.enabled ? 'success' : 'neutral'}>
            {status?.enabled ? 'CONNECTOR ON' : 'CONNECTOR OFF'}
          </Badge>
          <Badge variant={status?.gateway_configured ? 'success' : 'warning'}>
            {status?.gateway_configured ? 'GATEWAY CONFIGURED' : 'GATEWAY MISSING'}
          </Badge>
          <Badge variant={status?.simulated ? 'warning' : 'neutral'}>
            {status?.simulated ? 'SIMULATED TERMINAL' : 'REAL TERMINAL'}
          </Badge>
        </div>
      </div>

      {error ? (
        <p className="text-[11px] text-rose-300">
          Status unavailable: {error.message || 'request failed'}
        </p>
      ) : null}

      {!permitted && status?.refusal ? (
        <Callout tone="warning" title="This deployment cannot open an MT5 session">
          {status.refusal}
        </Callout>
      ) : null}

      {status?.blocking?.length && !status?.gateway_configured ? (
        <ul className="text-[11px] text-amber-200/90 list-disc list-inside space-y-0.5 font-mono">
          {status.blocking.map((item) => (
            <li key={item}>needs {item}</li>
          ))}
        </ul>
      ) : null}

      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3 text-[11px]">
        <Detail
          label="Gateway"
          value={status?.gateway_configured ? 'configured' : 'not configured'}
        />
        <Detail label="Environment" value={(status?.environment || 'unset').toUpperCase()} />
        <Detail label="Live" value={status?.live_permitted ? 'permitted' : 'locked'} />
        <Detail label="Reconnect" value={status?.reconnect_enabled ? 'on' : 'off'} />
        <Detail label="Heartbeat" value={`${status?.heartbeat_interval_seconds ?? '—'} s`} />
        <Detail label="Timeout" value={`${status?.connection_timeout_seconds ?? '—'} s`} />
      </div>

      <p className="text-[11px] text-muted">
        Sessions are opened per account — use <span className="font-mono">Open session</span> on the
        account card above, where the login, server and link state belong. This card reports the
        transport those sessions travel over.
      </p>
    </div>
  );
}

/** The read-only cTrader account session: broker-reported money, never a guess. */
function CtraderReadOnlyCard({ account, connected, busy, onSync, onVerify, verification }) {
  const currency = account.currency || 'USD';
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-xs font-semibold text-zinc-200">cTrader read-only account session</h4>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant={connected ? 'success' : account.error ? 'danger' : 'warning'}>
            {connected ? 'CONNECTED' : account.error ? 'ERROR' : 'NOT SYNCED'}
          </Badge>
          <Badge variant={account.configuration?.api_approved ? 'success' : 'danger'}>
            API {account.configuration?.api_approved ? 'APPROVED' : 'NOT APPROVED'}
          </Badge>
          <Badge variant={account.configuration?.transport_enabled ? 'success' : 'warning'}>
            TRANSPORT {account.configuration?.transport_enabled ? 'ON' : 'OFF'}
          </Badge>
          <Badge variant={account.configuration?.is_demo ? 'success' : 'warning'}>
            {account.configuration?.is_demo ? 'DEMO' : 'LIVE'}
          </Badge>
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-4 gap-2 text-xs">
        <Tile label="Broker" value={account.broker || '—'} />
        <Tile label="Account" value={account.account || 'Unavailable'} />
        <Tile
          label="Balance"
          value={valueOrUnavailable(account.balance, (v) => money(v, currency))}
        />
        <Tile
          label="Equity"
          value={valueOrUnavailable(account.equity, (v) => money(v, currency))}
        />
        <Tile
          label="Used margin"
          value={valueOrUnavailable(account.used_margin, (v) => money(v, currency))}
        />
        <Tile
          label="Free margin"
          value={valueOrUnavailable(account.free_margin, (v) => money(v, currency))}
        />
        <Tile label="Leverage" value={account.leverage ? `1:${account.leverage}` : 'Unavailable'} />
        <Tile label="Last sync" value={account.last_sync ? timestamp(account.last_sync) : 'Never'} />
      </div>

      <div className="flex flex-wrap gap-1.5">
        <Button variant="secondary" onClick={onSync} disabled={busy !== null}>
          <RefreshCw className={`w-3.5 h-3.5 ${busy === 'sync' ? 'animate-spin' : ''}`} /> Sync
          account
        </Button>
        <Button onClick={onVerify} disabled={busy !== null}>
          <ShieldCheck className="w-3.5 h-3.5" />{' '}
          {busy === 'verify' ? 'Verifying…' : 'Verify market data'}
        </Button>
      </div>

      {!account.available && !account.error ? (
        <p className="text-[11px] text-amber-200/90">
          No session is open, so every money field reads{' '}
          <span className="font-mono">Unavailable</span> instead of zero — the balance is never
          substituted. <span className="font-mono">Sync account</span> opens the read-only session;
          nothing on this page can place an order through it.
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
              {verification.market_data.timeframe} · {verification.market_data.rows} closed candles ·
              last {timestamp(verification.market_data.last_candle_at)} ·{' '}
              {verification.market_data.fresh ? 'fresh' : 'stale'}
            </>
          ) : (
            <>
              {verification.market_data.error?.code}: {verification.market_data.error?.message}
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}


/** Where candles come from, and whether they were proven genuine. */
function MarketDataCard({ provider, generatedAt }) {
  const source = provider.source || provider.last_symbol || '—';
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-xs font-semibold text-zinc-200">Market-data provider</h4>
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
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <Tile label="Provider" value={provider.name || '—'} />
        <Tile label="Source" value={source} />
        <Tile
          label="Last candle"
          value={provider.last_bar_at ? timestamp(provider.last_bar_at) : '—'}
        />
        <Tile
          label="Last sync"
          value={provider.last_success_at ? timestamp(provider.last_success_at) : 'Never'}
        />
      </div>
      {provider.detail ? <p className="text-[11px] text-zinc-400">{provider.detail}</p> : null}
      {provider.fallback_active ? (
        <p className="text-[11px] text-amber-200/90">{provider.fallback_reason}</p>
      ) : null}
      <p className="text-[10px] text-muted font-mono">
        status generated {timestamp(provider.generated_at || generatedAt)}
      </p>
    </div>
  );
}

export default function BrokerTransports({
  mt5Status,
  mt5Error,
  account,
  connected,
  busy,
  onSync,
  onVerify,
  verification,
  provider,
  generatedAt,
}) {
  const transportBadges = [
    {
      key: 'mt5',
      label: mt5Status?.gateway_configured ? 'MT5 gateway ready' : 'MT5 gateway missing',
      tone: mt5Status?.gateway_configured ? 'success' : 'warning',
    },
    {
      key: 'ctrader',
      label: connected ? 'cTrader session up' : 'cTrader session idle',
      tone: connected ? 'success' : 'neutral',
    },
    {
      key: 'feed',
      label: provider?.simulated
        ? 'feed simulated'
        : provider?.verified
          ? 'feed verified'
          : 'feed unverified',
      tone: provider?.simulated ? 'warning' : provider?.verified ? 'success' : 'danger',
    },
  ];

  return (
    <details className="group bg-[#11131A] border border-[#1E2230] rounded-xl shadow-sm">
      <summary className="cursor-pointer list-none p-3.5 flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold">Deployment transports</h3>
            <Badge variant="neutral">FROM THE SERVER ENVIRONMENT</Badge>
          </div>
          <p className="text-[11px] text-muted mt-0.5 max-w-3xl">
            The broker connections this deployment runs, configured in{' '}
            <span className="font-mono">.env</span>. They are not accounts: they exist with zero
            accounts registered, and deleting an account does not remove them.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {transportBadges.map((badge) => (
            <Badge key={badge.key} variant={badge.tone}>
              {badge.label.toUpperCase()}
            </Badge>
          ))}
          <span className="text-[10px] text-muted group-open:hidden">show</span>
          <span className="text-[10px] text-muted hidden group-open:inline">hide</span>
        </div>
      </summary>

      <div className="px-3.5 pb-3.5 space-y-4 border-t border-[#1E2230] pt-3">
        <Mt5TransportCard status={mt5Status} error={mt5Error} />
        <div className="border-t border-[#1E2230] pt-3">
          <CtraderReadOnlyCard
            account={account || {}}
            connected={connected}
            busy={busy}
            onSync={onSync}
            onVerify={onVerify}
            verification={verification}
          />
        </div>
        <div className="border-t border-[#1E2230] pt-3">
          <MarketDataCard provider={provider || {}} generatedAt={generatedAt} />
        </div>
      </div>
    </details>
  );
}

/**
 * Broker connections — read-only by design.
 *
 * Credentials live in the server environment and are never collected here. The
 * page reports what the adapters say, including the capabilities they do not
 * have, rather than offering a form that cannot work.
 */
import { Info, Lock } from 'lucide-react';
import { Badge, Callout, Card, ErrorNote, Loading, SectionHeader } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { money, timestamp } from '../lib/format.js';

export default function Brokers() {
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  const health = useApi(() => endpoints.marketDataHealth(), []);

  const data = autotrader.data;
  const brokers = data?.brokers || [];
  const provider = health.data || {};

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

      <ErrorNote error={autotrader.error || health.error} onRetry={() => { autotrader.refresh(); health.refresh(); }} />
      {(autotrader.loading && !data) || (health.loading && !health.data) ? <Loading /> : null}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {brokers.map((broker) => {
          const permission = data?.broker_permissions?.[broker.name];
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
                  <div className="text-[10px] uppercase text-zinc-500">Orders permitted</div>
                  <div className="mt-1">
                    <Badge variant={permission?.permitted ? 'warning' : 'neutral'}>
                      {permission?.permitted ? 'DEMO ONLY' : permission?.reason || 'NOT CONFIGURED'}
                    </Badge>
                  </div>
                </div>
                <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <div className="text-[10px] uppercase text-zinc-500">Account</div>
                  <div className="font-mono mt-1">
                    {broker.account ? `${broker.account.account} · ${broker.account.currency}` : '—'}
                  </div>
                </div>
                <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <div className="text-[10px] uppercase text-zinc-500">Balance</div>
                  <div className="font-mono mt-1">{broker.account ? money(broker.account.balance, broker.account.currency) : '—'}</div>
                </div>
                <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <div className="text-[10px] uppercase text-zinc-500">Equity</div>
                  <div className="font-mono mt-1">{broker.account ? money(broker.account.equity, broker.account.currency) : '—'}</div>
                </div>
              </div>

              <div className="text-[11px] text-zinc-500 flex items-start gap-2">
                <Info className="w-3.5 h-3.5 mt-0.5 shrink-0" />
                Credentials, server names and tokens are configured in the server environment
                (<span className="font-mono">.env</span>) and are never requested by this console.
              </div>
            </Card>
          );
        })}

        <Card className="p-4 space-y-3 border-rose-500/25">
          <div className="flex items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Live institutional account</h2>
              <p className="text-xs text-zinc-400">Hard-locked by policy and by build capability.</p>
            </div>
            <Badge variant="danger"><Lock className="w-3 h-3" /> LOCKED</Badge>
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs font-mono">
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]"><div className="text-[10px] uppercase text-zinc-500 font-sans">Balance</div>—</div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]"><div className="text-[10px] uppercase text-zinc-500 font-sans">Equity</div>—</div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]"><div className="text-[10px] uppercase text-zinc-500 font-sans">Orders</div>REFUSED</div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]"><div className="text-[10px] uppercase text-zinc-500 font-sans">Environment</div>{data?.authorisation?.environment || 'demo'}</div>
          </div>
          <p className="text-[11px] text-rose-200/80">
            This build cannot place a live order. Enabling live trading would require a separate engineering change,
            broker approval and an explicit human authorisation — none of which exist here.
          </p>
        </Card>
      </div>

      <Card className="p-4 space-y-2">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Market-data provider</h2>
          <Badge variant={provider.simulated ? 'warning' : 'success'}>
            {provider.simulated ? 'SIMULATED FEED' : 'EXTERNAL FEED'}
          </Badge>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">name: {provider.name || '—'}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">healthy: {String(provider.healthy ?? '—')}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">token valid: {String(provider.token_valid ?? '—')}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">transport: {provider.configured_provider || provider.name || '—'}</div>
        </div>
        {provider.detail ? <p className="text-[11px] text-zinc-400">{provider.detail}</p> : null}
        <p className="text-[11px] text-zinc-500 font-mono">status generated {timestamp(data?.generated_at)}</p>
      </Card>
    </div>
  );
}

/** Risk management: the policy the server enforces, plus live consumption. */
import { Sliders } from 'lucide-react';
import { Button } from '../components/ui.jsx';
import { useApi } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { Badge, Callout, Card, ErrorNote, Loading, SectionHeader, StatTile } from '../components/ui.jsx';
import { money, pct, signedMoney, titleCase } from '../lib/format.js';

export default function Risk({ status, navigate }) {
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  const policy = status?.risk_policy;
  const paper = status?.paper?.account;
  const riskEntries = autotrader.data?.risk || {};

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Risk management"
        subtitle="Server-enforced limits. This page reports them; it cannot change them, and no request can bypass them."
        badge={<Badge variant="success">ENFORCED SERVER-SIDE</Badge>}
        right={
          <Button variant="secondary" onClick={() => navigate('settings')}>
            <Sliders className="w-3.5 h-3.5" /> Open settings
          </Button>
        }
      />

      <ErrorNote error={autotrader.error} onRetry={autotrader.refresh} />
      {autotrader.loading && !autotrader.data ? <Loading /> : null}

      {policy ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-8 gap-2.5">
            <StatTile label="Risk / trade" value={pct(policy.risk_per_trade_pct)} tone="accent" />
            <StatTile label="Daily loss cap" value={pct(policy.daily_loss_limit_pct)} tone="warning" />
            <StatTile label="Weekly loss cap" value={pct(policy.weekly_loss_limit_pct)} tone="warning" />
            <StatTile label="Max drawdown" value={pct(policy.max_drawdown_pct)} tone="warning" />
            <StatTile label="Max consecutive losses" value={policy.max_consecutive_losses} />
            <StatTile label="Max open positions" value={policy.max_open_positions} />
            <StatTile label="Currency cluster" value={policy.max_positions_per_currency} />
            <StatTile label="Min R:R" value={policy.min_reward_risk} />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            <Card className="lg:col-span-7 p-4 space-y-3">
              <h2 className="text-sm font-semibold">Paper account consumption</h2>
              {paper ? (
                <div className="space-y-3 text-xs">
                  {[
                    ['Open risk vs 1% ceiling', Number(paper.open_risk || 0), Number(paper.equity || 0) * (policy.max_open_risk_pct / 100)],
                    ['Week realised vs weekly cap', Math.abs(Math.min(0, status?.paper?.week_realised_pnl || 0)), Number(paper.starting_balance || 0) * (policy.weekly_loss_limit_pct / 100)],
                  ].map(([label, used, limit]) => (
                    <div key={label}>
                      <div className="flex justify-between mb-1">
                        <span className="text-zinc-400">{label}</span>
                        <span className="font-mono">{money(used, paper.currency)} / {money(limit, paper.currency)}</span>
                      </div>
                      <div className="h-2 bg-[#0B0D12] rounded-full overflow-hidden border border-[#1E2230]">
                        <div
                          className={`h-full ${limit > 0 && used / limit > 0.75 ? 'bg-rose-500' : 'bg-emerald-500'}`}
                          style={{ width: `${Math.min(100, Math.max(2, limit > 0 ? (used / limit) * 100 : 2))}%` }}
                        />
                      </div>
                    </div>
                  ))}
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 font-mono text-[11px]">
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">balance {money(paper.balance, paper.currency)}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">equity {money(paper.equity, paper.currency)}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">streak {status?.paper?.consecutive_losses ?? 0}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">peak eq {money(status?.paper?.peak_equity ?? 0, paper.currency)}</div>
                  </div>
                </div>
              ) : (
                <p className="text-xs text-zinc-500">No paper account summary available.</p>
              )}
            </Card>

            <Card className="lg:col-span-5 p-4 space-y-2 text-xs">
              <h2 className="text-sm font-semibold">Broker-side daily state</h2>
              {Object.keys(riskEntries).length ? (
                Object.entries(riskEntries).map(([broker, entry]) => (
                  <div key={broker} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold uppercase">{broker}</span>
                      <Badge variant={entry.daily?.status === 'breached' ? 'danger' : entry.daily?.known ? 'success' : 'warning'}>
                        {entry.daily?.status || 'unknown'}
                      </Badge>
                    </div>
                    <div className="grid grid-cols-2 gap-1 font-mono text-[11px] mt-1.5">
                      <div>opening {entry.daily?.opening_balance ?? '—'}</div>
                      <div>realised {entry.daily?.realised_pnl ?? '—'}</div>
                      <div>used {entry.daily?.used_pct != null ? pct(entry.daily.used_pct) : '—'}</div>
                      <div>remaining {entry.daily?.remaining ?? '—'}</div>
                    </div>
                  </div>
                ))
              ) : (
                <p className="text-zinc-500">No broker account is connected, so there is no broker-side risk state.</p>
              )}
              {autotrader.data?.risk?.panel ? (
                <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <div className="flex justify-between"><span className="text-zinc-400">Panel status</span><Badge variant={autotrader.data.risk.panel.status === 'breached' ? 'danger' : 'success'}>{titleCase(autotrader.data.risk.panel.status)}</Badge></div>
                  <div className="font-mono text-[11px] mt-1">worst used: {autotrader.data.risk.panel.worst_used_pct != null ? pct(autotrader.data.risk.panel.worst_used_pct) : '—'}</div>
                </div>
              ) : null}
            </Card>
          </div>

          <Card className="p-4">
            <h2 className="text-sm font-semibold mb-2">Full policy</h2>
            <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-4 gap-2 text-[11px] font-mono">
              {Object.entries(policy).map(([key, value]) => (
                <div key={key} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                  <span className="text-zinc-500">{key}</span>
                  <span className="text-zinc-200">{String(value)}</span>
                </div>
              ))}
            </div>
            <Callout tone="warning" title="Read-only by design">
              The API exposes no route that changes a risk limit. Loosening one is a reviewed code change with an updated
              test, never a click.
            </Callout>
          </Card>
        </>
      ) : (
        <Callout tone="warning" title="Risk policy unavailable">
          The status endpoint did not return a risk policy, so no limits are being displayed.
        </Callout>
      )}

      <Card className="p-4">
        <h2 className="text-sm font-semibold mb-2">Kill switch</h2>
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <Badge variant={status?.kill_switch?.halted ? 'danger' : status?.kill_switch?.available === false ? 'warning' : 'success'}>
            {status?.kill_switch?.halted ? 'ENGAGED' : status?.kill_switch?.available === false ? 'STATE UNREADABLE' : 'RELEASED'}
          </Badge>
          <span className="text-zinc-400">reason: {status?.kill_switch?.reason || '—'}</span>
          <span className="text-zinc-400">trades today: {status?.kill_switch?.trades_today ?? '—'}</span>
          <span className="text-zinc-500">
            Engage or release from Automated trading. An unreadable state is treated as halted.
          </span>
        </div>
      </Card>
    </div>
  );
}

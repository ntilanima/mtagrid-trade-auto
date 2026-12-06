/** Risk management: the policy the server enforces, plus live consumption. */
import { Sliders } from 'lucide-react';
import { Button } from '../components/ui.jsx';
import { useApi } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { Badge, Callout, Card, ErrorNote, Loading, SectionHeader, StatTile } from '../components/ui.jsx';
import { money, pct, signedMoney, titleCase } from '../lib/format.js';

export default function Risk({ status, navigate }) {
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  //: Risk is per account in this build (M5), and the account-scope halt is separate from the
  //: global kill switch shown at the bottom of this page. Both were invisible here.
  const registry = useApi(() => endpoints.accounts(), [], { pollMs: 30000 });
  const accountRows = registry.data?.accounts || [];
  const accountIds = accountRows.map((row) => row.id).join(',');
  const riskStates = useApi(
    () =>
      Promise.all(
        accountRows.map(async (row) => ({ account: row, state: await endpoints.riskState(row.id) })),
      ),
    [accountIds],
    { pollMs: 20000, enabled: accountRows.length > 0 },
  );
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
          <Button variant="secondary" onClick={() => navigate('settings', { tab: 'risk' })}>
            <Sliders className="w-3.5 h-3.5" /> Open settings
          </Button>
        }
      />

      <ErrorNote error={autotrader.error} onRetry={autotrader.refresh} />
      {autotrader.loading && !autotrader.data ? <Loading /> : null}

      {policy ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-5 gap-2.5">
            <StatTile label="Risk / trade" value={pct(policy.risk_per_trade_pct)} tone="accent" />
            <StatTile label="Daily loss cap" value={pct(policy.daily_loss_limit_pct)} tone="warning" />
            <StatTile label="Weekly loss cap" value={pct(policy.weekly_loss_limit_pct)} tone="warning" />
            <StatTile label="Max drawdown" value={pct(policy.max_drawdown_pct)} tone="warning" />
            <StatTile label="Max consecutive losses" value={policy.max_consecutive_losses} />
            {/* These two were enforced by the gate and only visible in the raw policy dump. */}
            <StatTile label="Max daily trades" value={policy.max_daily_trades} />
            <StatTile label="Max open positions" value={policy.max_open_positions} />
            <StatTile label="Max open risk" value={pct(policy.max_open_risk_pct)} tone="warning" />
            <StatTile label="Currency cluster" value={policy.max_positions_per_currency} />
            <StatTile label="Min R:R" value={policy.min_reward_risk} />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            <Card className="lg:col-span-7 p-4 space-y-3">
              <h2 className="text-sm font-semibold">Paper account consumption</h2>
              {paper ? (
                <div className="space-y-3 text-xs">
                  {[
                    [
                      `Open risk vs ${pct(policy.max_open_risk_pct)} ceiling`,
                      Number(paper.open_risk || 0),
                      Number(paper.equity || 0) * (policy.max_open_risk_pct / 100),
                    ],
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
                <p className="text-xs text-muted">No paper account summary available.</p>
              )}
            </Card>

            <Card className="lg:col-span-5 p-4 space-y-2 text-xs">
              <h2 className="text-sm font-semibold">Broker-side daily state</h2>
              {Object.keys(riskEntries).length &&
              Object.values(riskEntries).every((entry) => !entry?.daily?.known) ? (
                <p className="text-muted">
                  No broker session is connected, so the daily loss state is <span className="font-mono">unknown</span>{' '}
                  rather than zero — an unknown day blocks a submission the same way a breach does.
                </p>
              ) : null}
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
                <p className="text-muted">No broker account is connected, so there is no broker-side risk state.</p>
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
              {/* A long key (max_positions_per_currency) pushed the value past a 390px viewport;
                  these rows wrap instead of forcing the page sideways. */}
              {Object.entries(policy).map(([key, value]) => (
                <div
                  key={key}
                  className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex flex-wrap justify-between gap-x-2 gap-y-0.5"
                >
                  <span className="text-muted min-w-0 break-words">{key}</span>
                  <span className="text-zinc-200 shrink-0">{String(value)}</span>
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

      <Card className="p-4 space-y-2">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Per-account risk state</h2>
            <p className="text-[11px] text-muted">
              Risk is enforced per account. <span className="font-mono">Blocked</span> is the combined answer —
              the global kill switch <em>or</em> an account-scope halt — so a released global switch does not mean
              an account can trade.
            </p>
          </div>
          <Badge variant="neutral">{accountRows.length} account{accountRows.length === 1 ? '' : 's'}</Badge>
        </div>

        {registry.error ? (
          <p className="text-[11px] text-rose-300">Account registry unavailable: {registry.error.message || 'request failed'}</p>
        ) : null}
        {riskStates.error ? (
          <p className="text-[11px] text-rose-300">Risk state unavailable: {riskStates.error.message || 'request failed'}</p>
        ) : null}

        {(riskStates.data || []).length ? (
          <div className="overflow-x-auto">
            <table className="w-full text-[11px] text-left min-w-[760px]">
              <thead className="text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="p-2">Account</th>
                  <th className="p-2">Account halt</th>
                  <th className="p-2">Global halt</th>
                  <th className="p-2">Blocked</th>
                  <th className="p-2">Engine</th>
                  <th className="p-2">Trading day</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1E2230] font-mono">
                {(riskStates.data || []).map(({ account, state }) => {
                  const control = state.control || {};
                  const accountHalt = control.account || {};
                  const globalHalt = control.global || {};
                  const engine = state.engine || {};
                  const day = state.trading_day;
                  return (
                    <tr key={account.id}>
                      <td className="p-2">
                        <span className="font-sans font-semibold text-zinc-100">{account.name}</span>
                        <div className="text-muted">{account.broker} · {account.environment}</div>
                      </td>
                      <td className="p-2">
                        <Badge variant={accountHalt.halted ? 'danger' : 'success'}>
                          {accountHalt.halted ? 'HALTED' : 'RELEASED'}
                        </Badge>
                        {accountHalt.halted && accountHalt.halt_reason ? (
                          <div className="text-muted">{accountHalt.halt_reason}</div>
                        ) : null}
                      </td>
                      <td className="p-2">
                        <Badge variant={globalHalt.halted ? 'danger' : 'neutral'}>
                          {globalHalt.halted ? 'HALTED' : 'RELEASED'}
                        </Badge>
                      </td>
                      <td className="p-2">
                        <Badge variant={control.blocked ? 'danger' : 'success'}>
                          {control.blocked ? 'YES' : 'NO'}
                        </Badge>
                      </td>
                      <td className="p-2">
                        <Badge variant={engine.state === 'RUNNING' ? 'success' : engine.state === 'ERROR' ? 'danger' : 'neutral'}>
                          {engine.state || '—'}
                        </Badge>
                        {engine.pause_reason ? <div className="text-muted">{engine.pause_reason}</div> : null}
                        {engine.last_error ? <div className="text-rose-300">{engine.last_error}</div> : null}
                      </td>
                      <td className="p-2 text-muted">
                        {day
                          ? `${day.day || '—'} · opening ${day.opening_balance ?? '—'} · realised ${day.realised_pnl ?? '—'}`
                          : 'not started — no running engine'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-[11px] text-muted">
            {accountRows.length
              ? 'Reading per-account risk state…'
              : 'No account is registered, so there is no per-account risk state to report. Add one in Settings → Account registry.'}
          </p>
        )}
      </Card>

      <Card className="p-4">
        <h2 className="text-sm font-semibold mb-2">Kill switch</h2>
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <Badge variant={status?.kill_switch?.halted ? 'danger' : status?.kill_switch?.available === false ? 'warning' : 'success'}>
            {status?.kill_switch?.halted ? 'ENGAGED' : status?.kill_switch?.available === false ? 'STATE UNREADABLE' : 'RELEASED'}
          </Badge>
          <span className="text-zinc-400">reason: {status?.kill_switch?.reason || '—'}</span>
          <span className="text-zinc-400">trades today: {status?.kill_switch?.trades_today ?? '—'}</span>
          <span className="text-muted">
            This is the <span className="font-mono">global</span> scope. Engage or release it from Automated trading;
            an account-scope halt is separate and is shown in the table above. An unreadable state is treated as halted.
          </span>
        </div>
      </Card>
    </div>
  );
}

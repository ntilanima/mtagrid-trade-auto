/** Accounts: the paper account and whatever broker accounts the server reports. */
import { useApi } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { Badge, Card, ErrorNote, Loading, SectionHeader } from '../components/ui.jsx';
import { money, signedMoney } from '../lib/format.js';

function AccountCard({ title, subtitle, badge, badgeVariant, rows, footer }) {
  return (
    <Card className="p-4 space-y-3">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold">{title}</h2>
          <p className="text-xs text-zinc-400">{subtitle}</p>
        </div>
        <Badge variant={badgeVariant}>{badge}</Badge>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
        {rows.map(([label, value]) => (
          <div key={label} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
            <div className="text-[10px] uppercase text-zinc-500 font-sans">{label}</div>
            <div className="mt-1">{value}</div>
          </div>
        ))}
      </div>
      {footer}
    </Card>
  );
}

export default function Accounts({ status }) {
  const account = useApi(() => endpoints.paperAccount(), []);
  const autotrader = useApi(() => endpoints.autotrader(), []);
  const paper = account.data;
  const brokers = autotrader.data?.accounts || {};

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Accounts"
        subtitle="Each account keeps its own balance, risk and history. Balances are never merged, and there is no cross-account fallback."
        badge={<Badge variant="purple">ISOLATED LEDGERS</Badge>}
      />

      <ErrorNote error={account.error || autotrader.error} onRetry={() => { account.refresh(); autotrader.refresh(); }} />
      {account.loading && !paper ? <Loading /> : null}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {paper ? (
          <AccountCard
            title="Paper sandbox"
            subtitle={`Internal paper engine · account #${paper.id} · ${paper.ledger}`}
            badge={paper.label}
            badgeVariant="purple"
            rows={[
              ['Balance', money(paper.balance, paper.currency)],
              ['Equity', money(paper.equity, paper.currency)],
              ['Open risk', money(paper.open_risk, paper.currency)],
              ['Open positions', paper.open_positions],
            ]}
            footer={
              <div className="text-[11px] text-zinc-500 space-y-1">
                <div>Starting balance: {money(paper.starting_balance, paper.currency)}</div>
                <div>Week realised: {signedMoney(status?.paper?.week_realised_pnl ?? 0, paper.currency)}</div>
                <div>Backtests affect this balance: {String(paper.backtests_affect_this_balance)}</div>
                <div className="text-zinc-600">{paper.note}</div>
              </div>
            }
          />
        ) : null}

        {Object.entries(brokers).map(([name, broker]) => (
          <AccountCard
            key={name}
            title={`${name.toUpperCase()} broker account`}
            subtitle={`${broker.environment} · masked id ${broker.account}`}
            badge={broker.is_demo ? 'DEMO' : 'LIVE'}
            badgeVariant={broker.is_demo ? 'warning' : 'danger'}
            rows={[
              ['Balance', money(broker.balance, broker.currency)],
              ['Equity', money(broker.equity, broker.currency)],
              ['Free margin', money(broker.margin_available, broker.currency)],
              ['Margin level', broker.margin_level != null ? `${broker.margin_level}%` : '—'],
            ]}
            footer={
              <div className="text-[11px] text-zinc-500">
                Reconciliation and order routing are controlled from Automated trading.
              </div>
            }
          />
        ))}

        {!Object.keys(brokers).length ? (
          <Card className="p-4 space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold">Broker accounts</h2>
              <Badge variant="neutral">NONE CONNECTED</Badge>
            </div>
            <p className="text-xs text-zinc-400">
              No broker adapter is connected, so there is no broker balance to display. The console does not invent one.
            </p>
          </Card>
        ) : null}

        <AccountCard
          title="Live institutional account"
          subtitle="Locked by safety policy and unsupported by this build"
          badge="LOCKED"
          badgeVariant="danger"
          rows={[
            ['Balance', '—'],
            ['Equity', '—'],
            ['Orders', 'REFUSED'],
            ['Live authorised', status?.live_trading?.authorised ? 'YES' : 'NO'],
          ]}
          footer={<div className="text-[11px] text-rose-200/70">No live account is read, connected or traded by this deployment.</div>}
        />
      </div>
    </div>
  );
}

/**
 * Accounts: the paper account and whatever broker accounts the server reports.
 *
 * The switcher changes which isolated ledger is in focus. It is a view control
 * only: no balance is combined or copied, no account falls back to another, and
 * nothing here can open a position. Every panel is read from that account's own
 * API payload.
 */
import { useState } from 'react';
import { Plus, RefreshCw } from 'lucide-react';
import { useApi, useLocalState } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { Badge, Button, Callout, Card, ErrorNote, Loading, SectionHeader } from '../components/ui.jsx';
import { money, price, signedMoney, timestamp } from '../lib/format.js';

const FOCUS_KEY = 'mtaagrid_account_focus';

function showOrUnavailable(value, render) {
  return value === null || value === undefined ? 'Unavailable' : render(value);
}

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
            <div className="text-[10px] uppercase text-muted font-sans">{label}</div>
            <div className="mt-1">{value}</div>
          </div>
        ))}
      </div>
      {footer}
    </Card>
  );
}

function AccountSwitcher({ accounts, value, onChange }) {
  return (
    <Card className="p-2.5">
      <div className="flex flex-wrap items-center justify-between gap-1 px-1 pb-2">
        <h2 className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">Switch account</h2>
        <span className="text-[10px] font-mono text-muted">view only · ledgers stay isolated</span>
      </div>
      <div role="group" aria-label="Choose the account to inspect" className="flex gap-1.5 overflow-x-auto pb-1">
        {accounts.map((item) => {
          const active = item.id === value;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onChange(item.id)}
              aria-pressed={active}
              disabled={item.disabled}
              title={item.title || item.sub}
              className={`shrink-0 min-w-[9.5rem] text-left px-3 py-2 rounded-lg border transition focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500/60 disabled:opacity-40 disabled:cursor-not-allowed ${
                active
                  ? 'border-violet-500/50 bg-violet-600/15'
                  : 'border-[#252A3C] bg-[#0B0D12] hover:bg-[#151822]'
              }`}
            >
              <span className="flex items-center justify-between gap-2">
                <span className={`text-[11px] font-semibold ${active ? 'text-violet-200' : 'text-zinc-200'}`}>
                  {item.label}
                </span>
                <Badge variant={item.badgeVariant}>{item.tag}</Badge>
              </span>
              <span className="block text-[10px] font-mono text-muted mt-0.5 truncate">{item.sub}</span>
            </button>
          );
        })}
      </div>
    </Card>
  );
}

const TH = 'py-2.5 px-2';
const TD = 'py-2.5 px-2';

function TableCard({ title, badge, children }) {
  return (
    <Card className="overflow-hidden">
      <div className="flex items-center justify-between px-4 py-3 border-b border-[#1E2230]">
        <h2 className="text-sm font-semibold">{title}</h2>
        {badge}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs text-left">{children}</table>
      </div>
    </Card>
  );
}
function PaperPositionsTable({ rows, currency, loading }) {
  return (
    <TableCard title="Open paper positions" badge={<Badge variant="purple">{rows.length} OPEN</Badge>}>
      <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
        <tr>
          <th className={`${TH} pl-3`}>Symbol</th>
          <th className={TH}>Side</th>
          <th className={TH}>Lots</th>
          <th className={TH}>Entry</th>
          <th className={TH}>Mark</th>
          <th className={TH}>SL / TP</th>
          <th className={TH}>Unrealised</th>
          <th className={`${TH} pr-3 text-right`}>Opened</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-[#181C28] font-mono">
        {rows.map((row) => (
          <tr key={row.id} className="hover:bg-[#151822]">
            <td className={`${TD} pl-3 font-sans font-semibold`}>{row.symbol}</td>
            <td className={`${TD} ${row.direction === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>
              {row.direction}
            </td>
            <td className={TD}>{row.lots}</td>
            <td className={TD}>{price(row.entry_price)}</td>
            <td className={TD}>{row.mark_price != null ? price(row.mark_price) : '—'}</td>
            <td className={`${TD} text-zinc-400`}>
              {row.stop_price != null ? price(row.stop_price) : '—'} /{' '}
              {row.target_price != null ? price(row.target_price) : '—'}
            </td>
            <td className={`${TD} ${Number(row.unrealised_pnl) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
              {signedMoney(row.unrealised_pnl, currency)}
            </td>
            <td className={`${TD} pr-3 text-right text-zinc-400`}>{timestamp(row.opened_at)}</td>
          </tr>
        ))}
        {!rows.length ? (
          <tr>
            <td colSpan="8" className="py-6 text-center text-muted font-sans">
              {loading ? 'Loading paper positions…' : 'No open paper positions.'}
            </td>
          </tr>
        ) : null}
      </tbody>
    </TableCard>
  );
}

function BrokerPositionsTable({ brokerName, rows, currency }) {
  return (
    <TableCard
      title={`${brokerName.toUpperCase()} open positions`}
      badge={<Badge variant={rows.length ? 'warning' : 'neutral'}>{rows.length} OPEN</Badge>}
    >
      <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
        <tr>
          <th className={`${TH} pl-3`}>Symbol</th>
          <th className={TH}>Side</th>
          <th className={TH}>Volume</th>
          <th className={TH}>Entry</th>
          <th className={TH}>SL / TP</th>
          <th className={TH}>Unrealised</th>
          <th className={TH}>Protected</th>
          <th className={`${TH} pr-3 text-right`}>Opened</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-[#181C28] font-mono">
        {rows.map((row) => (
          <tr key={`${row.broker}-${row.position_id}`} className="hover:bg-[#151822]">
            <td className={`${TD} pl-3 font-sans font-semibold`}>{row.symbol}</td>
            <td className={`${TD} ${row.side === 'buy' ? 'text-emerald-400' : 'text-rose-400'}`}>{row.side}</td>
            <td className={TD}>{row.volume}</td>
            <td className={TD}>{price(row.entry_price)}</td>
            <td className={`${TD} text-zinc-400`}>
              {row.stop_price != null ? price(row.stop_price) : '—'} /{' '}
              {row.target_price != null ? price(row.target_price) : '—'}
            </td>
            <td className={`${TD} ${Number(row.unrealised_pnl) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
              {signedMoney(row.unrealised_pnl, currency)}
            </td>
            <td className={TD}>
              <Badge variant={row.protected ? 'success' : 'danger'}>{row.protected ? 'SL SET' : 'UNPROTECTED'}</Badge>
            </td>
            <td className={`${TD} pr-3 text-right text-zinc-400`}>{timestamp(row.opened_at)}</td>
          </tr>
        ))}
        {!rows.length ? (
          <tr>
            <td colSpan="8" className="py-6 text-center text-muted font-sans">
              This broker reports no open position for the account.
            </td>
          </tr>
        ) : null}
      </tbody>
    </TableCard>
  );
}
const LEDGER_TONE = {
  filled: 'success',
  rejected: 'danger',
  cancelled: 'danger',
  reserved: 'warning',
  submitted: 'purple',
};

function ExecutionLedger({ rows, brokerName }) {
  return (
    <TableCard
      title={`Execution ledger · ${brokerName.toUpperCase()}`}
      badge={<Badge variant="neutral">{rows.length} RECENT</Badge>}
    >
      <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
        <tr>
          <th className={`${TH} pl-3`}>Status</th>
          <th className={TH}>Symbol</th>
          <th className={TH}>Side</th>
          <th className={TH}>Vol</th>
          <th className={TH}>Avg price</th>
          <th className={TH}>Code</th>
          <th className={`${TH} pr-3 text-right`}>Updated</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-[#181C28] font-mono">
        {rows.map((row) => (
          <tr key={row.client_order_id} className="hover:bg-[#151822]">
            <td className={`${TD} pl-3`}>
              <Badge variant={LEDGER_TONE[row.status] || 'neutral'}>{row.status}</Badge>
            </td>
            <td className={`${TD} font-sans font-semibold`}>{row.symbol}</td>
            <td className={TD}>{row.side || '—'}</td>
            <td className={TD}>{row.volume}</td>
            <td className={TD}>{row.average_price != null ? price(row.average_price) : '—'}</td>
            <td className={`${TD} text-zinc-400`}>{row.code || '—'}</td>
            <td className={`${TD} pr-3 text-right text-zinc-400`}>{timestamp(row.updated_at)}</td>
          </tr>
        ))}
        {!rows.length ? (
          <tr>
            <td colSpan="7" className="py-6 text-center text-muted font-sans">
              No order has been reserved for this broker account.
            </td>
          </tr>
        ) : null}
      </tbody>
    </TableCard>
  );
}
export default function Accounts({ status, navigate }) {
  const account = useApi(() => endpoints.paperAccount(), []);
  const positions = useApi(() => endpoints.paperPositions(), [], { pollMs: 20000 });
  const autotrader = useApi(() => endpoints.autotrader(), [], { pollMs: 20000 });
  const ctrader = useApi(() => endpoints.ctraderAccount(), [], { pollMs: 30000 });
  const feed = useApi(() => endpoints.marketDataHealth(), [], { pollMs: 30000 });
  //: The account *registry* is not the same thing as a connected session. Without this, a
  //: deployment with a registered account and a STOPPED engine was indistinguishable on
  //: this page from one with nothing configured at all.
  const registry = useApi(() => endpoints.accounts(), [], { pollMs: 30000 });
  const engines = useApi(() => endpoints.engines(), [], { pollMs: 30000 });
  const [storedFocus, setStoredFocus] = useLocalState(FOCUS_KEY, 'paper');

  const paper = account.data;
  const paperPositions = positions.data?.open_positions || [];
  const data = autotrader.data;
  const brokers = Object.entries(data?.accounts || {});
  const configured = data?.brokers || [];
  const ledger = data?.history || [];
  const brokerPositions = data?.positions || [];
  const daily = data?.daily || {};
  const liveAuthorised = Boolean(status?.live_trading?.authorised);
  //: Reported, never assumed. Before AM-1 the console hard-coded "live is
  //: unrepresentable"; the platform now conditions it, so the page has to say
  //: what this deployment actually permits.
  const livePermitted = Boolean(status?.live_trading?.permitted);
  const liveBlockingReasons = status?.live_trading?.blocking_reasons || [];
  const ctraderAccount = ctrader.data;
  const ctraderVerified = Boolean(ctraderAccount?.verified && ctraderAccount?.connected);
  const provider = feed.data || {};
  const registered = registry.data?.accounts || [];
  const engineByAccount = new Map(
    (engines.data?.engines || []).map((engine) => [engine.account_id, engine]),
  );

  // Configured-but-disconnected adapters are listed so the operator can see why
  // there is nothing to switch to. They carry no account payload, so they are
  // rendered disabled rather than invented.
  const connectedNames = new Set(brokers.map(([name]) => name));
  //: A broker with a registered account is already represented by that account's chip below,
  //: and the registry entry is the more informative of the two (it names the account and its
  //: engine), so the bare "configured but not connected" chip is dropped for that broker.
  const registeredBrokers = new Set(registered.map((account) => account.broker));
  const offline = configured.filter(
    (broker) => !connectedNames.has(broker.name) && !registeredBrokers.has(broker.name),
  );

  const switchable = [
    ...(paper
      ? [
          {
            id: 'paper',
            label: 'Paper sandbox',
            tag: paper.label || 'PAPER',
            badgeVariant: 'purple',
            sub: `${money(paper.balance, paper.currency)} · ${paper.open_positions} open`,
            title: 'Simulated ledger. No broker order exists for it.',
          },
        ]
      : []),
    ...brokers.map(([name, broker]) => ({
      id: `broker:${name}`,
      label: `${name.toUpperCase()} broker`,
      tag: broker.is_demo ? 'DEMO' : 'LIVE',
      badgeVariant: broker.is_demo ? 'warning' : 'danger',
      sub: `${money(broker.balance, broker.currency)} · ${broker.environment}`,
      title: `Masked account ${broker.account} · ${broker.environment}`,
    })),
    //: The deployment-level cTrader adapter chip is shown only when no cTrader
    //: account is registered: once accounts exist, each one has its own chip and
    //: the adapter reading would be a second, less specific copy of the same fact.
    ...(ctraderAccount && !registered.some((row) => row.broker === 'ctrader')
      ? [
          {
            id: 'ctrader',
            label: 'cTrader demo',
            tag: ctraderVerified ? 'DEMO' : 'UNVERIFIED',
            badgeVariant: ctraderVerified ? 'warning' : 'neutral',
            sub: ctraderVerified
              ? `${money(ctraderAccount.balance, ctraderAccount.currency || 'USD')} · ${ctraderAccount.currency || '—'}`
              : 'sync from Broker connections',
            title: ctraderVerified
              ? `Masked account ${ctraderAccount.account} · read-only`
              : 'No verified broker payload yet; the console does not invent one.',
            disabled: !ctraderVerified,
          },
        ]
      : []),
    //: One chip per *registered account*, not per broker. The old list collapsed
    //: every account of a broker into a single chip (and dropped it entirely when
    //: an adapter was connected), so two cTrader demo accounts were one tab.
    ...registered.map((account) => {
      const engine = engineByAccount.get(account.id);
      return {
        id: `registry:${account.id}`,
        label: account.name,
        tag: engine?.state || 'NO ENGINE',
        badgeVariant: engine?.state === 'RUNNING' ? 'success' : 'neutral',
        sub: `${account.broker} · ${account.environment} · no session until read`,
        title: `Registered ${account.execution_mode} account${account.account ? ` ${account.account}` : ''} with engine ${engine?.state || 'not registered'}. Selecting it opens no broker session; "Read this account" does that on request.`,
      };
    }),
    ...offline.map((broker) => ({
      id: `offline:${broker.name}`,
      label: `${broker.name.toUpperCase()} broker`,
      tag: 'OFFLINE',
      badgeVariant: 'neutral',
      sub: 'configured · not connected',
      title: 'No account payload exists while the adapter is disconnected.',
      disabled: true,
    })),
    {
      id: 'live',
      label: 'Live institutional',
      tag: livePermitted ? 'PERMITTED' : 'LOCKED',
      badgeVariant: livePermitted ? 'warning' : 'neutral',
      //: The chip speaks for the *deployment*, which is the only thing this page
      //: can know without opening a session. A permitted live order still needs
      //: that account's own authorisation, shown on its own registry row.
      sub: livePermitted ? 'permitted · per-account' : 'not permitted here',
      title: livePermitted
        ? 'This deployment permits live trading. A live account is read only through its own registered session, and only after that account carries its own recorded authorisation.'
        : 'Live trading is not permitted by this deployment; open this tab to see the condition that is missing.',
    },
  ];

  // A stored choice can outlive the account it named (adapter disconnected).
  // Fall back to the first real account instead of showing an empty panel.
  const selectable = switchable.filter((item) => !item.disabled);
  const focusId = selectable.some((item) => item.id === storedFocus) ? storedFocus : selectable[0]?.id;

  const selectedBroker = focusId?.startsWith('broker:') ? focusId.slice('broker:'.length) : null;
  const broker = selectedBroker ? data?.accounts?.[selectedBroker] : null;
  const brokerDaily = selectedBroker ? daily[selectedBroker] : null;
  //: A registered account in focus. Its figures come from its *own* broker
  //: session, opened only when the operator asks — switching a tab still reads
  //: nothing and sends nothing.
  const selectedAccount = focusId?.startsWith('registry:')
    ? registered.find((row) => `registry:${row.id}` === focusId) || null
    : null;
  const selectedAccountEngine = selectedAccount ? engineByAccount.get(selectedAccount.id) : null;
  const [accountRead, setAccountRead] = useState({ id: null, data: null, error: null, loading: false });
  const readingAccount = accountRead.loading && accountRead.id === selectedAccount?.id;
  const accountSnapshot = accountRead.id === selectedAccount?.id ? accountRead.data : null;

  const readSelectedAccount = async (account) => {
    setAccountRead({ id: account.id, data: null, error: null, loading: true });
    try {
      const payload = await endpoints.accountSnapshot(account.id);
      setAccountRead({ id: account.id, data: payload, error: null, loading: false });
    } catch (error) {
      setAccountRead({ id: account.id, data: null, error, loading: false });
    }
  };

  const refreshAll = () => {
    account.refresh();
    positions.refresh();
    autotrader.refresh();
    ctrader.refresh();
    feed.refresh();
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Accounts"
        subtitle="Each account keeps its own balance, risk and history. Switch the ledger in focus without merging, copying or falling back."
        badge={<Badge variant="purple">ISOLATED LEDGERS</Badge>}
        right={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" onClick={() => navigate?.('settings', { tab: 'account-registry' })}>
              <Plus className="w-3.5 h-3.5" /> Add account
            </Button>
            <Button variant="secondary" onClick={refreshAll} disabled={account.loading || autotrader.loading}>
              <RefreshCw className={`w-3.5 h-3.5 ${account.loading || autotrader.loading ? 'animate-spin' : ''}`} /> Refresh
            </Button>
          </div>
        }
      />

      <ErrorNote
        error={account.error || autotrader.error || positions.error || ctrader.error || feed.error}
        onRetry={refreshAll}
      />
      {!paper && !account.error ? <Loading label="Loading accounts from the server…" /> : null}

      {paper ? (
        <>
          <AccountSwitcher accounts={switchable} value={focusId} onChange={setStoredFocus} />
          {focusId === 'paper' ? (
            <div className="space-y-4">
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
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] text-zinc-400">
                    <div>
                      Starting balance
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {money(paper.starting_balance, paper.currency)}
                      </span>
                    </div>
                    <div>
                      Risk budget / trade
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {money(paper.risk_budget_per_trade, paper.currency)}
                      </span>
                    </div>
                    <div>
                      Week realised
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {signedMoney(status?.paper?.week_realised_pnl ?? 0, paper.currency)}
                      </span>
                    </div>
                    <div>
                      Backtests affect balance
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {String(paper.backtests_affect_this_balance)}
                      </span>
                    </div>
                    <p className="col-span-2 sm:col-span-4 text-[11px] text-muted">{paper.note}</p>
                  </div>
                }
              />
              <PaperPositionsTable rows={paperPositions} currency={paper.currency} loading={positions.loading} />
              <Callout tone="info" title="Simulated balance, isolated ledger">
                Backtests keep their own ledger: nothing a backtest does can move this balance, and no broker balance is
                ever copied into it.
              </Callout>
            </div>
          ) : null}
          {selectedBroker && broker ? (
            <div className="space-y-4">
              <AccountCard
                title={`${selectedBroker.toUpperCase()} broker account`}
                subtitle={`${broker.environment} · masked id ${broker.account} · ${broker.currency}`}
                badge={broker.is_demo ? 'DEMO' : 'LIVE'}
                badgeVariant={broker.is_demo ? 'warning' : 'danger'}
                rows={[
                  ['Balance', money(broker.balance, broker.currency)],
                  ['Equity', money(broker.equity, broker.currency)],
                  ['Free margin', money(broker.margin_available, broker.currency)],
                  ['Margin level', broker.margin_level != null ? `${broker.margin_level}%` : '—'],
                ]}
                footer={
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] text-zinc-400">
                    <div>
                      Margin used
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {money(broker.margin_used, broker.currency)}
                      </span>
                    </div>
                    <div>
                      Leverage
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {broker.leverage ? `1:${broker.leverage}` : '—'}
                      </span>
                    </div>
                    <div>
                      Trades today
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {brokerDaily?.trades_today ?? '—'}
                      </span>
                    </div>
                    <div>
                      Realised today
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {signedMoney(brokerDaily?.realised_pnl, broker.currency)}
                      </span>
                    </div>
                  </div>
                }
              />
              <BrokerPositionsTable
                brokerName={selectedBroker}
                rows={brokerPositions.filter((row) => row.broker === selectedBroker)}
                currency={broker.currency}
              />
              <ExecutionLedger
                rows={ledger.filter((row) => row.broker === selectedBroker)}
                brokerName={selectedBroker}
              />
              <Callout tone="info" title="Nothing is routed from this page">
                Reconciliation and order routing are controlled from Automated trading. Switching the account in focus
                never triggers either.
              </Callout>
            </div>
          ) : null}
          {focusId === 'ctrader' && ctraderAccount ? (
            <div className="space-y-4">
              <AccountCard
                title="cTrader demo account"
                subtitle={`${ctraderAccount.broker || 'Broker'} · masked id ${ctraderAccount.account || '—'} · read-only`}
                badge="DEMO"
                badgeVariant="warning"
                rows={[
                  [
                    'Balance',
                    showOrUnavailable(ctraderAccount.balance, (v) =>
                      money(v, ctraderAccount.currency || 'USD')
                    ),
                  ],
                  ['Currency', ctraderAccount.currency || 'Unavailable'],
                  [
                    'Equity',
                    showOrUnavailable(ctraderAccount.equity, (v) =>
                      money(v, ctraderAccount.currency || 'USD')
                    ),
                  ],
                  ['Leverage', ctraderAccount.leverage ? `1:${ctraderAccount.leverage}` : 'Unavailable'],
                ]}
                footer={
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] text-zinc-400">
                    <div>
                      Used margin
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {showOrUnavailable(ctraderAccount.used_margin, (v) =>
                          money(v, ctraderAccount.currency || 'USD')
                        )}
                      </span>
                    </div>
                    <div>
                      Free margin
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {showOrUnavailable(ctraderAccount.free_margin, (v) =>
                          money(v, ctraderAccount.currency || 'USD')
                        )}
                      </span>
                    </div>
                    <div>
                      Last sync
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {ctraderAccount.last_sync ? timestamp(ctraderAccount.last_sync) : 'Never'}
                      </span>
                    </div>
                    <div>
                      Money digits
                      <span className="block mt-0.5 font-mono text-zinc-200">
                        {ctraderAccount.money_digits ?? 'Unavailable'}
                      </span>
                    </div>
                    {Array.isArray(ctraderAccount.warnings)
                      ? ctraderAccount.warnings.map((warning) => (
                          <p key={warning} className="col-span-2 sm:col-span-4 text-[11px] text-amber-200/80">
                            {warning}
                          </p>
                        ))
                      : null}
                  </div>
                }
              />
              <Callout tone="info" title="Read-only broker information">
                The account transport can only authenticate and read trader information plus the asset list. There is no
                order, close, cancel, funding or transfer payload in its allow-list, and nothing here is merged with the
                paper ledger.
              </Callout>
            </div>
          ) : null}

          {selectedAccount ? (
            <div className="space-y-4">
              <AccountCard
                title={selectedAccount.name}
                subtitle={`${String(selectedAccount.broker || '').toUpperCase()} · ${selectedAccount.environment} · ${selectedAccount.execution_mode} · masked ${selectedAccount.account || '—'}`}
                badge={selectedAccountEngine?.state || 'NO ENGINE'}
                badgeVariant={selectedAccountEngine?.state === 'RUNNING' ? 'success' : 'neutral'}
                rows={[
                  [
                    'Balance',
                    accountSnapshot
                      ? accountSnapshot.balance != null
                        ? money(accountSnapshot.balance, accountSnapshot.currency || selectedAccount.currency)
                        : 'Unavailable'
                      : 'Not read',
                  ],
                  [
                    'Equity',
                    accountSnapshot
                      ? accountSnapshot.equity != null
                        ? money(accountSnapshot.equity, accountSnapshot.currency || selectedAccount.currency)
                        : 'Unavailable'
                      : 'Not read',
                  ],
                  ['Open positions', accountSnapshot ? accountSnapshot.positions_count ?? 0 : '—'],
                  ['Pending orders', accountSnapshot ? accountSnapshot.pending_orders_count ?? 0 : '—'],
                ]}
                footer={
                  <div className="space-y-2 text-[11px] text-zinc-400">
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        variant="secondary"
                        onClick={() => readSelectedAccount(selectedAccount)}
                        disabled={readingAccount}
                      >
                        <RefreshCw className={`w-3.5 h-3.5 ${readingAccount ? 'animate-spin' : ''}`} />
                        {readingAccount ? 'Reading…' : 'Read this account'}
                      </Button>
                      <Button variant="ghost" onClick={() => navigate?.('settings', { tab: 'account-registry' })}>
                        Manage in the registry
                      </Button>
                    </div>
                    <p>
                      Reading opens <em>this</em> account&apos;s own broker session and closes it again. Switching tabs
                      opens nothing: no balance is combined, copied or used as a fallback.
                    </p>
                    {Array.isArray(accountSnapshot?.warnings)
                      ? accountSnapshot.warnings.map((warning) => (
                          <p key={warning} className="text-amber-200/80">
                            {warning}
                          </p>
                        ))
                      : null}
                  </div>
                }
              />
              <ErrorNote error={accountRead.error} onRetry={() => readSelectedAccount(selectedAccount)} />
            </div>
          ) : null}

          {focusId === 'live' ? (
            <div className="space-y-4">
              <AccountCard
                title="Live institutional account"
                subtitle={
                  livePermitted
                    ? 'Permitted by this deployment · each account still needs its own authorisation'
                    : 'Not permitted by this deployment'
                }
                badge={livePermitted ? 'PERMITTED' : 'LOCKED'}
                badgeVariant={livePermitted ? 'warning' : 'neutral'}
                rows={[
                  ['Balance', '—'],
                  ['Equity', '—'],
                  ['Orders', livePermitted ? 'CONDITIONED' : 'REFUSED'],
                  ['Live permitted', livePermitted ? 'YES' : 'NO'],
                  ['Order path armed', liveAuthorised ? 'YES' : 'NO'],
                ]}
                footer={
                  <div className="text-[11px] text-zinc-400">
                    {livePermitted
                      ? 'A live account is read through its own registered session and only after it carries its own recorded authorisation. Switch to that account to see its figures; this tab never invents one.'
                      : 'This deployment does not permit live trading, so no live balance, position or fill is read or displayed here. The condition that is missing is listed below.'}
                    {!livePermitted && liveBlockingReasons.length ? (
                      <ul className="mt-1 pl-4 list-disc font-mono text-amber-200/80">
                        {liveBlockingReasons.map((reason) => (
                          <li key={reason}>{reason}</li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                }
              />
              <Callout tone="locked" title="Live money is gated twice, and neither gate lives here">
                The deployment&apos;s live conjunction and a per-account authorisation are separate facts; neither can be
                created from this page. Balances from different accounts are never merged, and nothing here can place,
                amend or close an order.
              </Callout>
            </div>
          ) : null}

          {!autotrader.loading && !brokers.length ? (
            <Card className="p-4 space-y-2">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold">Broker accounts</h2>
                <Badge variant="neutral">NONE CONNECTED</Badge>
              </div>
              <p className="text-xs text-zinc-400">
                No broker adapter is connected, so there is no broker balance to display or switch to. The console does
                not invent one. A registered account can still be read on request from its own session.
              </p>
              <Button variant="secondary" onClick={() => navigate?.('settings', { tab: 'account-registry' })}>
                <Plus className="w-3.5 h-3.5" /> Add an account
              </Button>
            </Card>
          ) : null}

          <Card className="p-4 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold">Market data</h2>
              <Badge variant={provider.simulated ? 'warning' : provider.verified ? 'success' : 'danger'}>
                {provider.simulated
                  ? 'SIMULATED'
                  : provider.verified
                  ? provider.healthy
                    ? 'GENUINE cTRADER'
                    : 'GENUINE BUT STALE'
                  : 'NOT VERIFIED'}
              </Badge>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                provider: {provider.name || '—'}
              </div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                symbol: {provider.last_symbol || '—'}
              </div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                last candle: {provider.last_bar_at ? timestamp(provider.last_bar_at) : '—'}
              </div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                age: {provider.age_minutes != null ? `${provider.age_minutes} min` : '—'}
              </div>
            </div>
            {provider.detail ? <p className="text-[11px] text-zinc-400">{provider.detail}</p> : null}
            {provider.fallback_active ? (
              <p className="text-[11px] text-amber-200/90">{provider.fallback_reason}</p>
            ) : null}
          </Card>

          <Callout tone="locked" title="Switching is a view, never a transfer">
            The switcher only chooses which isolated ledger is displayed. No balance is combined, copied or used as a
            fallback: the paper ledger and each broker account are stored and reported separately, and no request from
            this page can move money or open a position.
          </Callout>
        </>
      ) : null}
    </div>
  );
}

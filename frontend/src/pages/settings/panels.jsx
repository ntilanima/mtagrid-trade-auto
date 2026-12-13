/** Panels for the settings tabs that are not a plain form. */
import { useState } from 'react';
import { Cable, Info, Lock, Plug, PlugZap, ShieldAlert, Unplug } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, Loading, StatTile } from '../../components/ui.jsx';
import { endpoints } from '../../lib/api.js';
import { useApi } from '../../lib/hooks.js';
import { money, signedMoney, timestamp } from '../../lib/format.js';

export function BrokersPanel({ document, notify }) {
  const [results, setResults] = useState({});
  const [busy, setBusy] = useState(null);
  const brokers = document.brokers || {};

  const test = async (name) => {
    setBusy(name);
    try {
      const result = await endpoints.testBroker(name);
      setResults((prev) => ({ ...prev, [name]: result }));
      notify(
        result.connected
          ? `${name.toUpperCase()} test: connected (${result.environment}${result.simulated ? ', simulated' : ''})`
          : `${name.toUpperCase()} test failed: ${result.code}`,
        result.connected ? 'info' : 'warning'
      );
    } catch (error) {
      setResults((prev) => ({ ...prev, [name]: { connected: false, code: error.code, message: error.message } }));
      notify(error.message || 'Connection test failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4">
      <Callout tone="locked" title="Credentials stay in the deployment">
        This console never accepts or returns a password, client secret or token. Credentials live in the server
        environment (<span className="font-mono">.env</span>), are redacted from logs and API responses, and are rotated by
        editing that file and restarting. A successful connection test is <strong>not</strong> execution authorisation.
      </Callout>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {Object.entries(brokers).map(([name, broker]) => {
          const result = results[name];
          return (
            <Card key={name} className="p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h3 className="text-sm font-semibold">{broker.label}</h3>
                  <p className="text-[11px] text-zinc-400">
                    {broker.environment} · credentials: {broker.credential_source}
                  </p>
                </div>
                <Badge variant={broker.credentials_present ? 'success' : 'warning'}>
                  {broker.credentials_present ? 'CREDENTIALS PRESENT' : 'NOT CONFIGURED'}
                </Badge>
              </div>

              <div className="grid grid-cols-2 gap-2 text-[11px] font-mono">
                {name === 'mt5' ? (
                  <>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">login {broker.login_masked || '—'}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">server {broker.server_configured ? 'configured' : '—'}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">backend {broker.simulated ? 'SIMULATED' : broker.bridge_configured ? 'bridge' : 'native'}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">orders {broker.orders_permitted ? 'permitted' : 'refused'}</div>
                  </>
                ) : (
                  <>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">account {broker.account_masked || '—'}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">client id {broker.client_id_present ? 'present' : '—'}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">refresh token {broker.refresh_token_present ? 'present' : '—'}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">expires {broker.token_expires_at ? broker.token_expires_at.slice(0, 16) : 'unknown'}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">scope {broker.api_approved ? 'approved' : 'not approved'}</div>
                    <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">orders {broker.orders_permitted ? 'permitted' : 'refused'}</div>
                  </>
                )}
              </div>

              <p className="text-[11px] text-muted">{broker.note}</p>

              <div className="flex flex-wrap items-center gap-2">
                <Button variant="secondary" onClick={() => test(name)} disabled={busy === name}>
                  <Plug className="w-3.5 h-3.5" /> {busy === name ? 'Testing…' : 'Test connection'}
                </Button>
                <Button variant="ghost" onClick={() => notify(`Reconnect ${name.toUpperCase()} from Automated trading once a session exists`, 'warning')}>
                  <PlugZap className="w-3.5 h-3.5" /> Reconnect
                </Button>
                <Button variant="ghost" onClick={() => notify('Disconnect is managed in Automated trading', 'warning')}>
                  <Unplug className="w-3.5 h-3.5" /> Disconnect
                </Button>
              </div>

              {result ? (
                <div className={`p-2.5 rounded border text-[11px] font-mono ${result.connected ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200' : 'border-rose-500/30 bg-rose-500/10 text-rose-200'}`}>
                  {result.connected
                    ? `connected · ${result.environment} · account ${result.account} · orders sent ${result.orders_sent}`
                    : `refused · ${result.code} · ${result.message}`}
                </div>
              ) : null}
            </Card>
          );
        })}
      </div>
    </div>
  );
}

export function AccountsPanel({ notify, navigate, status }) {
  const paper = useApi(() => endpoints.paperAccount(), []);
  const autotrader = useApi(() => endpoints.autotrader(), []);
  const brokers = autotrader.data?.accounts || {};
  //: The posture is the server's, not this file's. The card below used to say
  //: "no live account is read or traded by this build", which AM-1/AM-2 made
  //: false, so it now renders `/api/status.live_trading` and the named gaps.
  const livePermitted = Boolean(status?.live_trading?.permitted);
  const liveReasons = status?.live_trading?.blocking_reasons || [];

  return (
    <div className="space-y-4">
      <Callout tone="info" title="Balances are never mixed">
        The paper ledger, the MT5 demo account and the cTrader demo account are separate records. Nothing here copies a
        balance from one to another, and no value on this page is editable.
      </Callout>
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
        {paper.data ? (
          <Card className="p-4 space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">Paper sandbox</h3>
              <Badge variant="purple">PAPER</Badge>
            </div>
            <div className="grid grid-cols-2 gap-2 text-[11px] font-mono">
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">balance {money(paper.data.balance, paper.data.currency)}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">equity {money(paper.data.equity, paper.data.currency)}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">free {money(paper.data.free_margin, paper.data.currency)}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">used {money(paper.data.used_margin, paper.data.currency)}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">floating {signedMoney(paper.data.floating_pnl ?? 0, paper.data.currency)}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">positions {paper.data.open_positions}</div>
            </div>
            <p className="text-[11px] text-muted">Starting capital {money(paper.data.starting_balance, paper.data.currency)} · simulated only</p>
          </Card>
        ) : (
          <Card className="p-4"><Loading label="Loading paper account…" /></Card>
        )}

        {Object.entries(brokers).map(([name, account]) => (
          <Card key={name} className="p-4 space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold uppercase">{name} account</h3>
              <Badge variant={account.is_demo ? 'warning' : 'danger'}>{account.environment}</Badge>
            </div>
            <div className="grid grid-cols-2 gap-2 text-[11px] font-mono">
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">id {account.account}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">ccy {account.currency}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">balance {money(account.balance, account.currency)}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">equity {money(account.equity, account.currency)}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">free {money(account.margin_available, account.currency)}</div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">margin {account.margin_level != null ? `${account.margin_level}%` : '—'}</div>
            </div>
          </Card>
        ))}

        {!Object.keys(brokers).length ? (
          <Card className="p-4 space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">Broker accounts</h3>
              <Badge variant="neutral">NOT CONNECTED</Badge>
            </div>
            <p className="text-[11px] text-zinc-400">
              No broker adapter is connected, so no broker balance exists to show. The console does not invent one.
            </p>
            <Button variant="secondary" onClick={() => navigate('automation')}>
              <Cable className="w-3.5 h-3.5" /> Open automated trading
            </Button>
          </Card>
        ) : null}

        <Card className={`p-4 space-y-2 ${livePermitted ? 'border-amber-500/25' : 'border-[#1E2230]'}`}>
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold">Live account</h3>
            <Badge variant={livePermitted ? 'warning' : 'neutral'}>
              <Lock className="w-3 h-3" /> {livePermitted ? 'PERMITTED' : 'LOCKED'}
            </Badge>
          </div>
          <p className={`text-[11px] ${livePermitted ? 'text-amber-200/80' : 'text-zinc-400'}`}>
            {livePermitted
              ? 'This deployment permits live trading. Each live account still needs its own recorded authorisation, and an MT5 live session additionally needs MT5_BRIDGE_ALLOW_LIVE on the Windows host.'
              : 'This deployment does not permit live trading: the ten-condition conjunction is incomplete. The missing condition is listed below.'}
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
    </div>
  );
}

export function TradingModePanel({ document, status, navigate }) {
  const locked = document.locked || {};
  //: M0: these three come from the server. The live card used to be a hardcoded
  //: "LOCKED / permanently disabled" sentence, which was false on a deployment
  //: that carried LIVE_TRADING_ENABLED=true — the page contradicted the deployment
  //: values it renders two inches below. A console may report a posture; it may not
  //: assert one.
  const liveAuthorised = Boolean(locked.live_allowed);
  const livePossible = Boolean(locked.live_execution_allowed);
  const modeAllowsLive = Boolean(locked.trading_mode_allows_live);
  const blocking = Array.isArray(locked.live_blocking_reasons) ? locked.live_blocking_reasons : [];
  const conflicts = Array.isArray(locked.paper_live_conflict_reasons) ? locked.paper_live_conflict_reasons : [];
  const liveDetail = livePossible
    ? 'A live order is possible on this deployment: every AM-1 condition holds and TRADING_MODE is live. An individual account must still be live-authorised, in a live environment, with a released kill switch.'
    : liveAuthorised && !modeAllowsLive
      ? `Real money is authorised, but TRADING_MODE is "${locked.trading_mode}": live orders are refused at submission with TRADING_MODE_LOCKED.`
      : conflicts.length
        ? `Refused at boot: ${conflicts.join('; ')}`
        : `No live order can be sent. Missing: ${blocking.length ? blocking.join('; ') : 'the deployment does not permit real money'}`;
  const modes = [
    {
      id: 'paper',
      title: 'Paper trading',
      state: locked.trading_mode === 'paper' ? 'ACTIVE' : 'AVAILABLE',
      tone: locked.trading_mode === 'paper' ? 'success' : 'neutral',
      detail: 'Simulated fills on stored candles. No broker is contacted and no order exists.',
    },
    {
      id: 'demo',
      title: 'Broker demo trading',
      state: locked.execution_layer_enabled ? 'LAYER ENABLED' : 'NOT AUTHORISED',
      tone: locked.execution_layer_enabled ? 'warning' : 'neutral',
      detail: locked.execution_layer_enabled
        ? 'The execution layer is enabled for a demo environment. Orders still pass the risk gate and the permission matrix.'
        : 'The execution layer is switched off in this deployment (EXECUTION_LAYER_ENABLED=false). No demo order can be sent.',
    },
    {
      id: 'live',
      title: 'Live trading',
      state: livePossible ? 'POSSIBLE' : 'REFUSED',
      tone: livePossible ? 'danger' : 'neutral',
      detail: liveDetail,
    },
  ];


  return (
    <div className="space-y-4">
      <Callout tone="locked" title="The deployment decides, the console reports">
        Trading mode is not a browser setting. This page shows the posture the server is enforcing and explains what
        each mode would require; there is no control here that can enable execution.
      </Callout>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {modes.map((mode) => (
          <Card key={mode.id} className={`p-4 space-y-2 ${mode.id === 'live' ? 'border-rose-500/25' : ''}`}>
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">{mode.title}</h3>
              <Badge variant={mode.tone}>{mode.state}</Badge>
            </div>
            <p className="text-[11px] text-zinc-400 leading-relaxed">{mode.detail}</p>
            {mode.id === 'live' && !livePossible ? (
              <p className="text-[11px] text-rose-200/70">No live order can be sent while this card reads REFUSED.</p>
            ) : null}

          </Card>
        ))}
      </div>

      <Card className="p-4 space-y-2">
        <h3 className="text-sm font-semibold">Deployment values (read-only)</h3>
        <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-4 gap-2 text-[11px] font-mono">
          {Object.entries(locked)
            .filter(([key]) => key !== 'note')
            .map(([key, value]) => (
              <div key={key} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                <span className="text-muted truncate">{key}</span>
                <span className={String(value) === 'true' && key.includes('live') ? 'text-rose-300' : 'text-zinc-200'}>
                  {String(value)}
                </span>
              </div>
            ))}
        </div>
        <p className="text-[11px] text-muted">{locked.note}</p>
      </Card>

      <Card className="p-4 flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-zinc-400">
          Runtime restriction: you can pause order submission on the Execution permissions tab without touching the
          deployment.
        </p>
        <Button variant="secondary" onClick={() => navigate('automation')}>
          <ShieldAlert className="w-3.5 h-3.5" /> Automation controls
        </Button>
      </Card>
    </div>
  );
}

export function SecurityPanel({ document, notify }) {
  const audit = useApi(() => endpoints.settingsAudit(100), []);
  const [search, setSearch] = useState('');

  const entries = (audit.data?.entries || []).filter((row) => {
    if (!search.trim()) return true;
    const query = search.toLowerCase();
    return (
      row.setting.toLowerCase().includes(query) ||
      String(row.validation).toLowerCase().includes(query) ||
      String(row.actor).toLowerCase().includes(query)
    );
  });

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
        <StatTile label="Settings version" value={document.version} />
        <StatTile label="Audit entries" value={audit.data?.count ?? '—'} />
        <StatTile label="API auth" value={document.locked?.api_auth_enabled ? 'required' : 'disabled'} tone={document.locked?.api_auth_enabled ? 'positive' : 'warning'} />
        <StatTile label="Environment" value={document.locked?.app_env || '—'} />
      </div>

      <Callout tone="info" title="What is recorded, and what never is">
        Every accepted or rejected change stores the setting group, the redacted old and new values, the actor, the source,
        the validation result and a timestamp. Passwords, client secrets, tokens and account credentials are never part of
        the document and are never written to the log.
      </Callout>

      {!document.locked?.api_auth_enabled ? (
        <Callout tone="warning" title="Authentication is disabled in this deployment">
          That is only acceptable on a local development machine. A staging or production environment refuses to start
          without API authentication, so this is a local-only posture rather than production readiness.
        </Callout>
      ) : null}

      <Card className="p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">Change audit</h3>
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Filter by setting, actor or result"
            className="bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2 py-1.5 text-xs w-56"
          />
        </div>
        <ErrorNote error={audit.error} onRetry={audit.refresh} />
        <div className="overflow-x-auto max-h-96 overflow-y-auto">
          <table className="w-full text-[11px] text-left">
            <thead className="text-zinc-400 border-b border-[#1E2230] sticky top-0 bg-[#11131A]">
              <tr>
                <th className="p-2">When (UTC)</th>
                <th className="p-2">Group</th>
                <th className="p-2">Result</th>
                <th className="p-2">Actor</th>
                <th className="p-2">Changed</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1E2230]">
              {entries.map((row) => (
                <tr key={row.id}>
                  <td className="p-2 font-mono text-zinc-400 whitespace-nowrap">{timestamp(row.created_at)}</td>
                  <td className="p-2">{row.setting}</td>
                  <td className="p-2">
                    <Badge variant={row.validation === 'ok' ? 'success' : 'danger'}>{row.validation}</Badge>
                  </td>
                  <td className="p-2 font-mono text-zinc-400">{row.actor}</td>
                  <td className="p-2 font-mono text-zinc-300 max-w-[380px] truncate">
                    {row.new_value ? JSON.stringify(row.new_value) : '—'}
                  </td>
                </tr>
              ))}
              {!entries.length ? (
                <tr><td colSpan="5" className="p-4 text-center text-muted">No settings changes recorded yet.</td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
        <div className="flex justify-end">
          <Button variant="secondary" onClick={audit.refresh}>
            <Info className="w-3.5 h-3.5" /> Refresh audit
          </Button>
        </div>
      </Card>
    </div>
  );
}

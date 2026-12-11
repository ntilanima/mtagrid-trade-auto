/**
 * Settings centre — 17 tabs.
 *
 * Seven tabs are generated from the backend schema; the rest report state the
 * deployment owns (brokers, accounts, the account registry, the MT5 transport
 * endpoint, the scoped configuration registry, trading mode, security and audit).
 * Nothing here can enable execution; the one tab that writes a deployment setting
 * (MT5 transport) is admin-only, backed up and explicitly restart-required, and
 * every save is validated and audited server-side.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import { RefreshCw, ShieldCheck } from 'lucide-react';
import { Badge, Button, Callout, Card, ConfirmDialog, ErrorNote, Loading, SectionHeader } from '../../components/ui.jsx';
import SectionForm from './SectionForm.jsx';
import AccountRegistryPanel from './AccountRegistryPanel.jsx';
import ConfigRegistryPanel from './ConfigRegistryPanel.jsx';
import Mt5TransportPanel from './Mt5TransportPanel.jsx';
import DeploymentSecretsPanel from './DeploymentSecretsPanel.jsx';
import { AccountsPanel, BrokersPanel, SecurityPanel, TradingModePanel } from './panels.jsx';
import TelegramPanel from './TelegramPanel.jsx';
import { endpoints } from '../../lib/api.js';
import { useApi } from '../../lib/hooks.js';
import { relativeAge, timestamp } from '../../lib/format.js';

// `section` is the backend group key; it differs from the tab id for
// market-data and for the execution tab (named `restrictions` so its URL never
// trips the API's forbidden-path guard for execution routes).
const TABS = [
  { id: 'general', label: 'General', kind: 'section', section: 'general' },
  { id: 'brokers', label: 'Broker connections', kind: 'panel' },
  { id: 'accounts', label: 'Account management', kind: 'panel' },
  { id: 'account-registry', label: 'Account registry', kind: 'panel' },
  { id: 'mt5-transport', label: 'MT5 transport', kind: 'panel' },
  { id: 'deployment-secrets', label: 'Deployment secrets', kind: 'panel' },
  { id: 'config-registry', label: 'Configuration centre', kind: 'panel' },
  { id: 'trading-mode', label: 'Trading mode', kind: 'panel' },
  { id: 'routing', label: 'Broker routing', kind: 'section', section: 'routing' },
  { id: 'risk', label: 'Risk management', kind: 'section', section: 'risk' },
  { id: 'strategy', label: 'Strategy configuration', kind: 'section', section: 'strategy' },
  { id: 'market-data', label: 'Market data', kind: 'section', section: 'market_data' },
  { id: 'market-universe', label: 'Market universe', kind: 'section', section: 'market_universe' },
  { id: 'sessions', label: 'Trading sessions', kind: 'section', section: 'sessions' },
  { id: 'execution', label: 'Execution permissions', kind: 'section', section: 'restrictions' },
  { id: 'notifications', label: 'Notifications', kind: 'section', section: 'notifications' },
  { id: 'telegram', label: 'Telegram', kind: 'panel' },
  { id: 'security', label: 'Security & audit', kind: 'panel' },
];

export default function SettingsCentre({ status, meta, notify, navigate, onDirtyChange, focus }) {
  const settings = useApi(() => endpoints.settings(), []);
  //: Cross-page handoff. "Configure strategy parameters" and "Add an account"
  //: used to land on *General* regardless, because the tab was local state with
  //: no way in — so every instruction that named a tab was one click wrong.
  const requestedTab = TABS.some((item) => item.id === focus?.tab) ? focus.tab : null;
  const [tab, setTab] = useState(requestedTab || 'general');
  const [pendingTab, setPendingTab] = useState(null);
  const [dirty, setDirty] = useState(false);

  //: A later handoff (the settings page stays mounted while the operator works)
  //: is honoured the same way a click is: unsaved changes still ask first.
  useEffect(() => {
    if (!requestedTab || requestedTab === tab) return;
    if (dirty) {
      setPendingTab(requestedTab);
      return;
    }
    setTab(requestedTab);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestedTab, dirty]);

  const document = settings.data;
  const active = TABS.find((item) => item.id === tab) || TABS[0];

  const setDirtyState = useCallback(
    (value) => {
      setDirty(value);
      onDirtyChange?.(value);
    },
    [onDirtyChange]
  );

  const requestTab = (id) => {
    if (id === tab) return;
    if (dirty) {
      setPendingTab(id);
      return;
    }
    setTab(id);
  };

  const onSaved = async () => {
    setDirtyState(false);
    await settings.refresh();
  };

  const pending = document?.pending || { restart: [], reconnect: [] };
  const hasPending = (pending.restart?.length || 0) + (pending.reconnect?.length || 0) > 0;

  const marketDataExtra = useMemo(() => {
    if (active.section !== 'market_data') return null;
    return <MarketDataExtra status={status} meta={meta} notify={notify} />;
  }, [active.section, status, meta, notify]);

  const notificationsExtra = useMemo(() => {
    if (active.section !== 'notifications') return null;
    return <NotificationsExtra notify={notify} />;
  }, [active.section, notify]);

  const restrictionsExtra = useMemo(() => {
    if (active.section !== 'restrictions') return null;
    return <RestrictionsExtra document={document} status={status} navigate={navigate} />;
  }, [active.section, document, status, navigate]);

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Settings centre"
        subtitle="Runtime configuration is validated by the server, persisted in the database and audited. Deployment safety controls stay read-only."
        badge={<Badge variant="purple">SERVER-VALIDATED</Badge>}
        right={
          <Button variant="secondary" onClick={() => settings.refresh()} disabled={settings.loading}>
            <RefreshCw className={`w-3.5 h-3.5 ${settings.loading ? 'animate-spin' : ''}`} /> Reload
          </Button>
        }
      />

      <ErrorNote error={settings.error} onRetry={settings.refresh} />
      {settings.loading && !document ? <Loading label="Loading settings from the server…" /> : null}

      {document?.load_error ? (
        <Callout tone="danger" title="Some stored settings were rejected on load">
          {document.load_error} — the documented defaults are in force for those groups, and the attempt was audited.
        </Callout>
      ) : null}

      {hasPending ? (
        <Callout tone="warning" title="Some saved settings need an action">
          {pending.restart?.length ? <div>Restart required for: {pending.restart.join(', ')}.</div> : null}
          {pending.reconnect?.length ? <div>Reconnect required for: {pending.reconnect.join(', ')}.</div> : null}
        </Callout>
      ) : null}

      <div className="flex gap-2 overflow-x-auto pb-1 -mx-1 px-1">
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => requestTab(item.id)}
            className={`whitespace-nowrap px-3 py-1.5 rounded-lg text-xs font-medium border transition ${
              tab === item.id
                ? 'bg-violet-600 text-white border-violet-500'
                : 'bg-[#11131A] text-zinc-400 border-[#1E2230] hover:text-zinc-200'
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>

      {document ? (
        active.kind === 'section' ? (
          <SectionForm
            key={active.section}
            section={active.section}
            document={document}
            onSaved={onSaved}
            notify={notify}
            onDirtyChange={setDirtyState}
            extra={marketDataExtra || notificationsExtra || restrictionsExtra}
          />
        ) : active.id === 'brokers' ? (
          <BrokersPanel document={document} notify={notify} />
        ) : active.id === 'accounts' ? (
          <AccountsPanel notify={notify} navigate={navigate} status={status} />
        ) : active.id === 'account-registry' ? (
          <AccountRegistryPanel notify={notify} />
        ) : active.id === 'mt5-transport' ? (
          <Mt5TransportPanel notify={notify} />
        ) : active.id === 'deployment-secrets' ? (
          <DeploymentSecretsPanel notify={notify} />
        ) : active.id === 'config-registry' ? (
          <ConfigRegistryPanel notify={notify} />
        ) : active.id === 'trading-mode' ? (
          <TradingModePanel document={document} status={status} navigate={navigate} />
        ) : active.id === 'telegram' ? (
          <TelegramPanel notify={notify} />
        ) : (
          <SecurityPanel document={document} notify={notify} />
        )
      ) : null}

      <ConfirmDialog
        open={pendingTab !== null}
        title="Discard unsaved changes?"
        message="This tab has changes that have not been saved. Leaving now discards them."
        confirmLabel="Discard and switch"
        danger
        onCancel={() => setPendingTab(null)}
        onConfirm={() => {
          setDirtyState(false);
          if (pendingTab) setTab(pendingTab);
          setPendingTab(null);
        }}
      />
    </div>
  );
}

function MarketDataExtra({ status, meta, notify }) {
  const [symbol, setSymbol] = useState(status?.market_data?.symbol || meta?.default_symbol || 'EURUSD');
  const [timeframe, setTimeframe] = useState(status?.market_data?.timeframe || 'H1');
  const quality = useApi(() => endpoints.marketDataQuality(symbol, timeframe, 500), [symbol, timeframe]);
  const [syncing, setSyncing] = useState(false);

  const sync = async () => {
    setSyncing(true);
    try {
      const result = await endpoints.syncMarketData(symbol, timeframe, 300);
      await quality.refresh();
      notify(`Synced ${symbol} ${timeframe}: +${result.inserted} inserted, ${result.updated} updated`);
    } catch (error) {
      notify(error.message || 'Sync failed', 'error');
    } finally {
      setSyncing(false);
    }
  };

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">Current feed health</h3>
        <Button variant="secondary" onClick={sync} disabled={syncing}>
          <RefreshCw className={`w-3.5 h-3.5 ${syncing ? 'animate-spin' : ''}`} /> Sync now
        </Button>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
        <select value={symbol} onChange={(event) => setSymbol(event.target.value)} className="bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2 py-1.5 text-xs">
          {(meta?.symbols || ['EURUSD']).map((item) => (
            <option key={item} value={item}>{item}</option>
          ))}
        </select>
        <select value={timeframe} onChange={(event) => setTimeframe(event.target.value)} className="bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2 py-1.5 text-xs">
          {(meta?.timeframes || ['H1']).map((item) => (
            <option key={item} value={item}>{item}</option>
          ))}
        </select>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px] font-mono">
          age {relativeAge(status?.market_data?.age_minutes)}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px] font-mono">
          {status?.market_data?.fresh ? 'fresh' : status?.market_data?.synthetic ? 'simulated' : 'STALE'}
        </div>
      </div>
      <ErrorNote error={quality.error} onRetry={quality.refresh} />
      {quality.data ? (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">rows {quality.data.quality?.rows ?? '—'}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">missing {quality.data.quality?.missing_bars ?? '—'}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">duplicates {quality.data.quality?.duplicates ?? '—'}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">source {quality.data.source}</div>
        </div>
      ) : null}
      <p className="text-[11px] text-muted">
        A stale or invalid feed blocks entries; it is never replaced with fabricated candles. Synthetic data is always
        labelled as such.
      </p>
    </Card>
  );
}

function NotificationsExtra({ notify }) {
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState(null);

  const send = async () => {
    setSending(true);
    try {
      const response = await endpoints.testNotification();
      setResult(response);
      notify(response.delivered ? 'Test notification delivered' : 'Test message not delivered (channel disabled)', response.delivered ? 'info' : 'warning');
    } catch (error) {
      notify(error.message || 'Test failed', 'error');
    } finally {
      setSending(false);
    }
  };

  return (
    <Card className="p-4 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">Send a test message</h3>
        <Button variant="secondary" onClick={send} disabled={sending}>
          {sending ? 'Sending…' : 'Send test'}
        </Button>
      </div>
      <p className="text-[11px] text-muted">
        The test sends a monitoring message only. It cannot place, close or resize a trade. The bot token stays in the
        deployment and is never requested here.
      </p>
      {result ? (
        <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px] font-mono">
          channel {result.channel} · enabled {String(result.enabled)} · delivered {String(result.delivered)} · failures{' '}
          {result.failures}
        </div>
      ) : null}
    </Card>
  );
}

function RestrictionsExtra({ document, status, navigate }) {
  const authorisation = status?.execution || {};
  const locked = document.locked || {};
  //: M0: derived from the server. This row was hardcoded to "LOCKED", so the tab
  //: answered "can this deployment trade live?" with a constant while the same
  //: panel rendered the deployment's real live flags underneath it.
  const livePossible = Boolean(locked.live_execution_allowed);
  const rows = [
    {
      label: 'Live trading',
      value: livePossible ? 'POSSIBLE' : 'REFUSED',
      tone: livePossible ? 'danger' : 'neutral',
    },

    { label: 'Global order execution', value: document.locked?.execution_enabled ? 'ON' : 'DISABLED', tone: 'neutral' },
    {
      label: 'Demo execution (deployment)',
      value: document.locked?.execution_layer_enabled ? 'AUTHORISED' : 'NOT AUTHORISED',
      tone: document.locked?.execution_layer_enabled ? 'warning' : 'neutral',
    },
    { label: 'Paper trading', value: 'AVAILABLE', tone: 'success' },
    { label: 'Dual execution', value: document.locked?.hybrid_dual_execution ? 'ON' : 'DISABLED', tone: 'neutral' },
  ];

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
      <Card className="p-4 space-y-2">
        <h3 className="text-sm font-semibold flex items-center gap-1.5">
          <ShieldCheck className="w-4 h-4 text-violet-300" /> Permission matrix
        </h3>
        {rows.map((row) => (
          <div key={row.label} className="flex items-center justify-between p-2 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px]">
            <span className="text-zinc-300">{row.label}</span>
            <Badge variant={row.tone}>{row.value}</Badge>
          </div>
        ))}
        <div className="flex items-center justify-between p-2 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px]">
          <span className="text-zinc-300">Kill switch</span>
          <Badge variant={status?.kill_switch?.halted ? 'danger' : 'success'}>
            {status?.kill_switch?.halted ? 'ENGAGED' : 'RELEASED'}
          </Badge>
        </div>
        {/* The second kill switch. It was absent from this matrix, so the tab answered
            "can this deployment trade?" with RELEASED while every order was refused. */}
        <div className="flex items-center justify-between p-2 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px]">
          <span className="text-zinc-300">Order submission (runtime pause)</span>
          <Badge variant={status?.restrictions?.paused ? 'danger' : 'success'}>
            {status?.restrictions?.paused ? 'PAUSED' : 'OPEN'}
          </Badge>
        </div>
        {status?.restrictions?.paused ? (
          <p className="text-[11px] text-rose-300/90">
            {status.restrictions.note ||
              'Order submission is paused by the runtime settings: the engine refuses with EXECUTION_PAUSED.'}{' '}
            Clear it with <span className="font-mono">Pause order submission</span> below.
          </p>
        ) : null}
        <div className="flex items-center justify-between p-2 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px]">
          <span className="text-zinc-300">Data freshness</span>
          <Badge variant={status?.market_data?.fresh || status?.market_data?.synthetic ? 'success' : 'warning'}>
            {status?.market_data?.fresh ? 'FRESH' : status?.market_data?.synthetic ? 'SIMULATED' : 'STALE'}
          </Badge>
        </div>
        <Button variant="secondary" onClick={() => navigate('automation')}>
          Open kill switch controls
        </Button>
      </Card>

      <Card className="p-4 space-y-2">
        <h3 className="text-sm font-semibold">Broker permissions</h3>
        {Object.entries(authorisation.brokers || {}).map(([broker, state]) => (
          <div key={broker} className="flex items-center justify-between p-2 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px]">
            <span className="text-zinc-300 uppercase">{broker}</span>
            <Badge variant={!state.routed ? 'neutral' : state.effective ? 'warning' : 'neutral'}>
              {!state.routed
                ? 'NOT ROUTED'
                : state.effective
                  ? state.simulated
                    ? 'PERMITTED (SIM)'
                    : 'PERMITTED (DEMO)'
                  : state.reason}
            </Badge>
          </div>
        ))}
        <p className="text-[11px] text-muted">
          Permissions come from the deployment and its approvals. The runtime pause on this tab can only remove
          permission, never add it.
        </p>
      </Card>
    </div>
  );
}

/** Settings: server posture (read-only) plus data actions that really exist. */
import { useState } from 'react';
import { Database, RefreshCw, Trash2 } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, Field, SectionHeader, inputClass } from '../components/ui.jsx';
import { endpoints, clearApiKey } from '../lib/api.js';
import { useApi, useLocalState } from '../lib/hooks.js';
import { relativeAge, titleCase } from '../lib/format.js';

export default function Settings({ status, meta, refreshStatus, notify }) {
  const [prefs, setPrefs] = useLocalState('mtaagrid_prefs', {
    defaultTimeframe: 'H1',
    defaultSymbol: 'EURUSD',
    showSimulatedBanners: true,
  });
  const [symbol, setSymbol] = useState(meta?.default_symbol || 'EURUSD');
  const [timeframe, setTimeframe] = useState(meta?.default_timeframe || 'H1');
  const [syncing, setSyncing] = useState(false);
  const [synced, setSynced] = useState(null);
  const [error, setError] = useState(null);

  const quality = useApi(() => endpoints.marketDataQuality(symbol, timeframe, 500), [symbol, timeframe]);

  const sync = async () => {
    setSyncing(true);
    setError(null);
    try {
      const result = await endpoints.syncMarketData(symbol, timeframe, 300);
      setSynced(result);
      await quality.refresh();
      await refreshStatus();
      notify(`Market data synced: +${result.inserted} inserted, ${result.updated} updated`);
    } catch (err) {
      setError(err);
      notify(err.message || 'Sync failed', 'error');
    } finally {
      setSyncing(false);
    }
  };

  const security = status?.security || {};
  const provider = status?.market_data?.provider || {};
  const policy = status?.risk_policy || {};

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Settings"
        subtitle="Server configuration is read-only here by design: no route mutates the safety posture, the risk policy or a credential."
        badge={<Badge variant="success">READ-ONLY SERVER VIEW</Badge>}
      />

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <Card className="p-4 space-y-2">
          <h2 className="text-sm font-semibold">Deployment</h2>
          <div className="grid grid-cols-2 gap-2 text-[11px] font-mono">
            {[
              ['app', `${meta?.app || '—'} ${meta?.version || ''}`],
              ['environment', titleCase(status?.environment)],
              ['trading mode', (status?.trading_mode || '—').toUpperCase()],
              ['live authorised', String(status?.live_trading?.authorised ?? false)],
              ['api auth', security.api_auth_enabled ? 'required' : 'disabled'],
              ['rate limit', security.rate_limit_enabled ? 'enabled' : 'disabled'],
              ['security headers', security.security_headers_enabled ? 'enabled' : 'disabled'],
              ['docs published', String(security.docs_available ?? false)],
            ].map(([label, value]) => (
              <div key={label} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                <span className="text-zinc-500">{label}</span>
                <span className="text-zinc-200">{value}</span>
              </div>
            ))}
          </div>
        </Card>

        <Card className="p-4 space-y-2">
          <h2 className="text-sm font-semibold">Market data</h2>
          <div className="grid grid-cols-2 gap-2 text-[11px] font-mono">
            {[
              ['provider', provider.name || '—'],
              ['simulated', String(provider.simulated ?? '—')],
              ['healthy', String(provider.healthy ?? '—')],
              ['symbol / tf', `${status?.market_data?.symbol || '—'} / ${status?.market_data?.timeframe || '—'}`],
              ['newest bar age', relativeAge(status?.market_data?.age_minutes)],
              ['fresh', String(status?.market_data?.fresh ?? '—')],
            ].map(([label, value]) => (
              <div key={label} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                <span className="text-zinc-500">{label}</span>
                <span className="text-zinc-200">{value}</span>
              </div>
            ))}
          </div>
        </Card>
      </div>

      <Card className="p-4 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Market-data sync &amp; quality</h2>
          <Button onClick={sync} disabled={syncing}>
            <RefreshCw className={`w-3.5 h-3.5 ${syncing ? 'animate-spin' : ''}`} /> {syncing ? 'Syncing…' : 'Sync now'}
          </Button>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
          <Field label="Symbol">
            <select value={symbol} onChange={(event) => setSymbol(event.target.value)} className={inputClass}>
              {(meta?.symbols || ['EURUSD']).map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <Field label="Timeframe">
            <select value={timeframe} onChange={(event) => setTimeframe(event.target.value)} className={inputClass}>
              {(meta?.timeframes || ['H1']).map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <div className="col-span-2 text-[11px] text-zinc-500 self-end">
            Sync fetches from the configured provider only. A failure is reported, never replaced with synthetic data.
          </div>
        </div>
        <ErrorNote error={error || quality.error} onRetry={() => quality.refresh()} />
        {synced ? (
          <div className="text-[11px] font-mono text-zinc-400">
            last sync: +{synced.inserted} inserted · {synced.updated} updated · provider {synced.provider}
            {synced.is_synthetic ? ' · SIMULATED' : ''}
          </div>
        ) : null}
        {quality.data ? (
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
            {[
              ['rows', quality.data.quality?.rows],
              ['missing bars', quality.data.quality?.missing_bars],
              ['duplicates', quality.data.quality?.duplicates],
              ['validation', quality.data.quality?.validation_ok ? 'ok' : 'issues'],
            ].map(([label, value]) => (
              <div key={label} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                <span className="text-zinc-500">{label}</span>
                <span className="text-zinc-200">{String(value ?? '—')}</span>
              </div>
            ))}
          </div>
        ) : null}
      </Card>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <Card className="p-4 space-y-2">
          <h2 className="text-sm font-semibold">Console preferences (this browser)</h2>
          <Field label="Default timeframe">
            <select
              value={prefs.defaultTimeframe}
              onChange={(event) => setPrefs((prev) => ({ ...prev, defaultTimeframe: event.target.value }))}
              className={inputClass}
            >
              {(meta?.timeframes || ['H1']).map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <Field label="Default symbol">
            <select
              value={prefs.defaultSymbol}
              onChange={(event) => setPrefs((prev) => ({ ...prev, defaultSymbol: event.target.value }))}
              className={inputClass}
            >
              {(meta?.symbols || ['EURUSD']).map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <label className="flex items-center gap-2 text-xs text-zinc-300">
            <input
              type="checkbox"
              checked={prefs.showSimulatedBanners}
              onChange={(event) => setPrefs((prev) => ({ ...prev, showSimulatedBanners: event.target.checked }))}
              className="accent-violet-500"
            />
            Show the simulated-data banners
          </label>
          <div className="flex flex-wrap gap-2 pt-1">
            <Button
              variant="secondary"
              onClick={() => {
                clearApiKey();
                notify('Cleared the API key from this tab');
              }}
            >
              <Trash2 className="w-3.5 h-3.5" /> Forget API key
            </Button>
            <Button variant="secondary" onClick={() => notify('Preferences are saved automatically in this browser')}>
              <Database className="w-3.5 h-3.5" /> Storage info
            </Button>
          </div>
        </Card>

        <Card className="p-4 space-y-2">
          <h2 className="text-sm font-semibold">Risk policy (server, read-only)</h2>
          <div className="grid grid-cols-2 gap-1.5 text-[11px] font-mono max-h-56 overflow-y-auto">
            {Object.entries(policy).map(([key, value]) => (
              <div key={key} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                <span className="text-zinc-500 truncate">{key}</span>
                <span className="text-zinc-200">{String(value)}</span>
              </div>
            ))}
          </div>
        </Card>
      </div>

      <Callout tone="locked" title="Why there is no save button for the backend">
        The API exposes no route that changes execution gates, risk limits or credentials. Those are deployment
        decisions recorded in <span className="font-mono">.env</span> and reviewed like code — not browser toggles.
      </Callout>
    </div>
  );
}

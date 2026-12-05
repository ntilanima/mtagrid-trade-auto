/**
 * Configuration centre — scoped configuration with inheritance and rollback.
 *
 * Effective values come from the backend resolver (global -> broker -> account
 * -> engine -> strategy) together with the layer that supplied each field. The
 * editor only ever sends the fields that changed, and the server validates the
 * *resolved* document, so a partial override cannot create an invalid state.
 */
import { useEffect, useMemo, useState } from 'react';
import { History, RefreshCw, RotateCcw, Save, Search, Undo2 } from 'lucide-react';
import {
  Badge,
  Button,
  Callout,
  Card,
  ErrorNote,
  Loading,
  inputClass,
} from '../../components/ui.jsx';
import FieldControl, { ResetHint } from '../../components/settings/Field.jsx';
import { endpoints } from '../../lib/api.js';
import { useApi } from '../../lib/hooks.js';
import { timestamp } from '../../lib/format.js';

const SCOPES = [
  { id: 'global', label: 'Global (deployment)', hint: 'The runtime settings document. Writes go through /api/settings.' },
  { id: 'broker', label: 'Broker', hint: 'Applies to every account of that broker, in every environment.' },
  { id: 'account', label: 'Account', hint: 'One trading account. Overrides the broker and global layers.' },
  { id: 'engine', label: 'Engine', hint: 'One registered engine. Overrides its account layer.' },
  { id: 'strategy', label: 'Strategy', hint: 'One strategy key. Applies wherever that strategy runs.' },
];

const draftFrom = (fields, values) =>
  Object.fromEntries((fields || []).map((field) => [field.name, values?.[field.name]]));

export default function ConfigRegistryPanel({ notify }) {
  const sections = useApi(() => endpoints.configSections(), []);
  const accounts = useApi(() => endpoints.accounts(), []);
  const engines = useApi(() => endpoints.engines(), []);
  const strategies = useApi(() => endpoints.strategies(), []);

  const [scopeType, setScopeType] = useState('account');
  const [scopeId, setScopeId] = useState('');
  const [section, setSection] = useState('risk');
  const [draft, setDraft] = useState({});
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);
  const [search, setSearch] = useState('');

  const accountList = accounts.data?.accounts || [];
  const engineList = engines.data?.engines || [];

  const idOptions = useMemo(() => {
    if (scopeType === 'broker') return ['ctrader', 'mt5'];
    if (scopeType === 'account') return accountList.map((item) => ({ value: item.id, label: `${item.name} (${item.broker}/${item.environment})` }));
    if (scopeType === 'engine') return engineList.map((item) => ({ value: item.engine_id, label: `${item.engine_id.slice(0, 8)} · ${item.account?.name || ''}` }));
    return null;
  }, [scopeType, accountList, engineList]);

  useEffect(() => {
    if (scopeType === 'global') {
      setScopeId('*');
      return;
    }
    if (scopeType === 'strategy') {
      //: A real registry key, not the ``ema_trend`` literal this used to set: config
      //: written against a scope nothing can build is config nothing will ever read.
      const keys = (strategies.data?.strategies || []).map((item) => item.key || item);
      if (!scopeId || scopeId === '*' || !keys.includes(scopeId)) {
        if (keys.length) setScopeId(keys[0]);
      }
      return;
    }
    if (Array.isArray(idOptions)) {
      if (!idOptions.some((item) => item.value === scopeId)) {
        setScopeId(idOptions[0]?.value || '');
      }
    } else if (idOptions && !idOptions.includes(scopeId)) {
      setScopeId(idOptions[0] || 'ctrader');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scopeType, idOptions, strategies.data]);

  const canLoad = Boolean(scopeId) && Boolean(section);
  const resolved = useApi(
    () => (canLoad ? endpoints.configResolve(scopeType, scopeId, section) : Promise.resolve(null)),
    [scopeType, scopeId, section]
  );
  const revisions = useApi(
    () => (canLoad ? endpoints.configRevisions(scopeType, scopeId, section, 20) : Promise.resolve(null)),
    [scopeType, scopeId, section]
  );

  const payload = resolved.data;
  const fields = payload?.fields || [];
  const provenance = payload?.provenance || {};

  useEffect(() => {
    setDraft(draftFrom(fields, payload?.values));
    setPreview(null);
    setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resolved.data]);

  const changedKeys = useMemo(
    () =>
      fields
        .filter((field) => JSON.stringify(draft[field.name]) !== JSON.stringify(payload?.values?.[field.name]))
        .map((field) => field.name),
    [fields, draft, payload]
  );

  const visible = fields.filter((field) => {
    if (!search.trim()) return true;
    const query = search.toLowerCase();
    return (
      field.label.toLowerCase().includes(query) ||
      field.name.toLowerCase().includes(query) ||
      (field.help || '').toLowerCase().includes(query)
    );
  });

  const runPreview = async () => {
    if (!changedKeys.length) return;
    setBusy('preview');
    setError(null);
    try {
      const patch = Object.fromEntries(changedKeys.map((key) => [key, draft[key]]));
      const result = await endpoints.configPreview(scopeType, scopeId, section, patch);
      setPreview(result);
      notify(
        result.valid
          ? `Preview valid: ${result.changed.length} field(s) would change`
          : 'Preview rejected — fix the highlighted values',
        result.valid ? 'info' : 'warning'
      );
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };

  const save = async () => {
    if (!changedKeys.length) return;
    setBusy('save');
    setError(null);
    try {
      const patch = Object.fromEntries(changedKeys.map((key) => [key, draft[key]]));
      const result = await endpoints.configWrite(scopeType, scopeId, section, patch);
      notify(`${scopeType} ${section}: saved ${changedKeys.length} change(s), version ${result.version}`);
      setPreview(null);
      await Promise.all([resolved.refresh(), revisions.refresh()]);
    } catch (err) {
      setError(err);
      notify(err.message || 'The change was refused', 'error');
    } finally {
      setBusy(null);
    }
  };

  const reset = async () => {
    setBusy('reset');
    setError(null);
    try {
      await endpoints.configReset(scopeType, scopeId, section);
      notify(`${scopeType} ${section}: overrides removed`);
      setPreview(null);
      await Promise.all([resolved.refresh(), revisions.refresh()]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };

  const rollback = async (revisionId) => {
    setBusy(`rollback-${revisionId}`);
    setError(null);
    try {
      await endpoints.configRollback(scopeType, scopeId, section, revisionId);
      notify(`Rolled back to revision ${revisionId} (recorded as a new revision)`);
      await Promise.all([resolved.refresh(), revisions.refresh()]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4">
      <Card className="p-3.5 space-y-3">
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-xs">
            <span className="block text-zinc-400 mb-1">Scope</span>
            <select className={inputClass} value={scopeType} onChange={(event) => setScopeType(event.target.value)}>
              {SCOPES.map((scope) => (
                <option key={scope.id} value={scope.id}>{scope.label}</option>
              ))}
            </select>
          </label>
          <label className="text-xs flex-1 min-w-[12rem]">
            <span className="block text-zinc-400 mb-1">Scope id</span>
            {scopeType === 'strategy' ? (
              <input className={`${inputClass} font-mono`} value={scopeId} onChange={(event) => setScopeId(event.target.value)} placeholder="ema_trend_rsi_adx" />
            ) : Array.isArray(idOptions) ? (
              <select className={inputClass} value={scopeId} onChange={(event) => setScopeId(event.target.value)}>
                {idOptions.length ? null : <option value="">No option available</option>}
                {idOptions.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            ) : (
              <select className={inputClass} value={scopeId} onChange={(event) => setScopeId(event.target.value)}>
                {(idOptions || []).map((option) => (
                  <option key={option} value={option}>{option}</option>
                ))}
              </select>
            )}
          </label>
          <label className="text-xs">
            <span className="block text-zinc-400 mb-1">Section</span>
            <select className={inputClass} value={section} onChange={(event) => setSection(event.target.value)}>
              {(sections.data?.sections || []).map((item) => (
                <option key={item.key} value={item.key}>{item.label}</option>
              ))}
            </select>
          </label>
          <Button variant="secondary" onClick={() => Promise.all([resolved.refresh(), revisions.refresh()])} disabled={!canLoad || resolved.loading}>
            <RefreshCw className={`w-3.5 h-3.5 ${resolved.loading ? 'animate-spin' : ''}`} /> Reload
          </Button>
        </div>
        <p className="text-[11px] text-muted">
          {SCOPES.find((scope) => scope.id === scopeType)?.hint} Precedence: global → broker → account → engine → strategy.
        </p>
      </Card>

      <ErrorNote error={resolved.error || error} onRetry={() => resolved.refresh()} />
      {resolved.loading && !payload ? <Loading label="Resolving the effective configuration…" /> : null}

      {payload ? (
        <>
          <Card className="p-3.5 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-sm font-semibold">{payload.label}</h2>
              <Badge variant="neutral">version {payload.version ?? revisions.data?.count ?? 0}</Badge>
              <Badge variant={payload.status === 'applied' ? 'success' : 'warning'}>
                {String(payload.status || 'applied').replace(/_/g, ' ')}
              </Badge>
              <Badge variant="purple">{payload.overridden?.length || 0} OVERRIDDEN</Badge>
            </div>
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-muted absolute left-2 top-1/2 -translate-y-1/2" />
              <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search fields" className="bg-[#0B0D12] border border-[#252A3C] rounded-lg pl-7 pr-2 py-1.5 text-xs w-40" />
            </div>
          </Card>

          {scopeType === 'global' ? (
            <Callout tone="info" title="The global layer is the runtime settings document">
              A global change here is applied by the settings service (the same one the General, Risk and Strategy tabs use),
              so the two surfaces can never disagree. It is audited in both places.
            </Callout>
          ) : null}

          {payload.layers?.length ? (
            <Card className="p-3 space-y-1.5">
              <div className="text-[11px] uppercase tracking-wider text-zinc-400">Inheritance chain</div>
              {payload.layers.map((layer) => (
                <div key={`${layer.scope_type}-${layer.scope_id}`} className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono p-1.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <span className="text-zinc-300">{layer.scope_type}:{layer.scope_id}</span>
                  <span className="text-muted">{layer.fields.length} field(s) · v{layer.version} · {layer.source}</span>
                </div>
              ))}
            </Card>
          ) : null}

          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
            {visible.map((field) => (
              <div key={field.name} className="space-y-1">
                <FieldControl
                  field={field}
                  value={draft[field.name]}
                  onChange={(value) => setDraft((prev) => ({ ...prev, [field.name]: value }))}
                />
                <div className="text-[10px] text-muted font-mono truncate" title={`Effective value supplied by ${provenance[field.name] || 'default'}`}>
                  from {provenance[field.name] || 'default'}
                  {field.requires_restart ? ' · restart required to apply' : ''}
                </div>
              </div>
            ))}
            {!visible.length ? (
              <div className="col-span-full py-6 text-center text-xs text-muted">No field matches that search.</div>
            ) : null}
          </div>

          {preview ? (
            <Card className="p-3.5 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">Preview</h3>
                <Badge variant={preview.valid ? 'success' : 'danger'}>{preview.valid ? 'VALID' : 'INVALID'}</Badge>
              </div>
              {preview.valid ? (
                <div className="space-y-1 text-[11px] font-mono">
                  {preview.changed.map((key) => (
                    <div key={key} className="p-1.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                      {key}: {JSON.stringify(preview.before[key])} → {JSON.stringify(preview.after[key])}
                    </div>
                  ))}
                  {preview.requires_restart?.length ? (
                    <div className="text-amber-300">restart required: {preview.requires_restart.join(', ')}</div>
                  ) : null}
                  {preview.requires_reconnect?.length ? (
                    <div className="text-amber-300">reconnect required: {preview.requires_reconnect.join(', ')}</div>
                  ) : null}
                  <div className="text-muted">{preview.note}</div>
                </div>
              ) : (
                <ul className="text-[11px] text-rose-300 space-y-1">
                  {preview.errors.map((row) => (
                    <li key={`${row.field}-${row.message}`}>{row.field}: {row.message}</li>
                  ))}
                </ul>
              )}
            </Card>
          ) : null}

          <Card className="p-3.5 flex flex-wrap items-center justify-between gap-2 sticky bottom-3">
            <div className="text-[11px] text-muted">
              {changedKeys.length ? `${changedKeys.length} field(s) changed` : 'No pending changes'}
            </div>
            <div className="flex items-center gap-2">
              <ResetHint onReset={reset} disabled={busy === 'reset'} />
              <Button variant="secondary" onClick={runPreview} disabled={!changedKeys.length || busy === 'preview'}>
                {busy === 'preview' ? 'Checking…' : 'Preview'}
              </Button>
              <Button onClick={save} disabled={!changedKeys.length || busy === 'save'}>
                <Save className="w-3.5 h-3.5" /> {busy === 'save' ? 'Saving…' : 'Save changes'}
              </Button>
            </div>
          </Card>
        </>
      ) : null}

      {revisions.data ? (
        <Card className="overflow-hidden">
          <div className="flex items-center justify-between px-4 py-3 border-b border-[#1E2230]">
            <h3 className="text-sm font-semibold flex items-center gap-2">
              <History className="w-4 h-4 text-zinc-400" /> Configuration history
            </h3>
            <Badge variant="neutral">{revisions.data.count} REVISIONS</Badge>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="py-2.5 px-3">Version</th>
                  <th className="py-2.5 px-2">Action</th>
                  <th className="py-2.5 px-2">Actor</th>
                  <th className="py-2.5 px-2">Values</th>
                  <th className="py-2.5 px-2">When</th>
                  <th className="py-2.5 px-3 text-right">Rollback</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#181C28] font-mono">
                {revisions.data.revisions.map((revision) => (
                  <tr key={revision.id} className="hover:bg-[#151822]">
                    <td className="py-2 px-3">v{revision.version}</td>
                    <td className="py-2 px-2">
                      <Badge variant={revision.action === 'rollback' ? 'warning' : revision.action === 'reset' ? 'neutral' : 'purple'}>
                        {revision.action}
                      </Badge>
                    </td>
                    <td className="py-2 px-2 text-zinc-400">{revision.actor}</td>
                    <td className="py-2 px-2 text-zinc-400 truncate max-w-[16rem]" title={JSON.stringify(revision.values)}>
                      {revision.values ? Object.keys(revision.values).join(', ') : 'reset to inherited'}
                    </td>
                    <td className="py-2 px-2 text-muted">{timestamp(revision.created_at)}</td>
                    <td className="py-2 px-3 text-right">
                      <Button
                        variant="ghost"
                        disabled={busy === `rollback-${revision.id}`}
                        onClick={() => rollback(revision.id)}
                        title="Re-apply this revision as a new one"
                      >
                        <Undo2 className="w-3.5 h-3.5" /> {busy === `rollback-${revision.id}` ? 'Applying…' : 'Apply'}
                      </Button>
                    </td>
                  </tr>
                ))}
                {!revisions.data.revisions.length ? (
                  <tr>
                    <td colSpan="6" className="py-5 text-center text-muted font-sans">
                      No revision at this scope yet — every field still comes from the layer above.
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </Card>
      ) : null}

      <Callout tone="info" title="Rollback never rewrites history">
        Re-applying an old revision writes a new revision with those values. The record of what happened, and who did it,
        stays complete.
      </Callout>
    </div>
  );
}

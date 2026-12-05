/**
 * Activity and audit.
 *
 * Three records that used to be one-and-a-half: the **execution lifecycle** (what happened to
 * each order, from the append-only event store), the **configuration audit** (who changed which
 * setting, from what to what), and the browser-session log, which is local context and says so.
 *
 * The page previously showed process counters and the browser session while stating it was "not
 * the audit trail" — the audit trail existed (`/api/settings/audit`, `/api/command-centre/activity`)
 * and no page in the console showed it.
 */
import { useEffect, useMemo, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, Loading, SectionHeader, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { getEntries, subscribe } from '../lib/sessionLog.js';
import { timestamp } from '../lib/format.js';

const OUTCOME_TONE = { ok: 'success', info: 'neutral', pending: 'warning', rejected: 'danger', uncertain: 'danger' };

/** "key: old → new" for each field that actually changed. */
function describeChange(entry) {
  const before = entry.old_value || {};
  const after = entry.new_value || {};
  const keys = new Set([...Object.keys(before), ...Object.keys(after)]);
  const changes = [];
  keys.forEach((key) => {
    const from = JSON.stringify(before[key]);
    const to = JSON.stringify(after[key]);
    if (from === to) return;
    const render = (value) => (value === undefined ? '—' : Array.isArray(value) ? `[${value.length}]` : String(value));
    changes.push(`${key}: ${render(before[key])} → ${render(after[key])}`);
  });
  return changes;
}

export default function Logs() {
  const metrics = useApi(() => endpoints.metrics(), [], { pollMs: 30000 });
  const activity = useApi(() => endpoints.commandCentreActivity({ limit: 50 }), [], { pollMs: 30000 });
  const audit = useApi(() => endpoints.settingsAudit(50), []);
  const [tab, setTab] = useState('activity');
  const [entries, setEntries] = useState(getEntries());
  const [search, setSearch] = useState('');

  useEffect(() => subscribe(() => setEntries(getEntries())), []);

  const counters = metrics.data?.counters || {};
  const gauges = metrics.data?.gauges || {};
  const lifecycle = activity.data?.events || [];
  const changes = audit.data?.entries || [];

  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!query) return entries;
    return entries.filter(
      (entry) =>
        entry.message.toLowerCase().includes(query) ||
        entry.kind.toLowerCase().includes(query) ||
        (entry.detail || '').toLowerCase().includes(query)
    );
  }, [entries, search]);

  const TABS = [
    { id: 'activity', label: 'Execution activity', count: lifecycle.length },
    { id: 'audit', label: 'Configuration audit', count: changes.length },
    { id: 'session', label: 'This browser session', count: filtered.length },
  ];

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Activity & audit"
        subtitle="Three records, kept separate: what happened to each order, who changed which setting, and this browser session's own actions. None of them is merged into another."
        badge={<Badge variant="purple">NO SECRETS LOGGED</Badge>}
        right={
          <Button
            variant="secondary"
            onClick={() => {
              metrics.refresh();
              activity.refresh();
              audit.refresh();
            }}
          >
            <RefreshCw className={`w-3.5 h-3.5 ${metrics.loading ? 'animate-spin' : ''}`} /> Refresh
          </Button>
        }
      />

      <Callout tone="info" title="What each record is">
        <span className="font-mono">Execution activity</span> is the append-only lifecycle store the engine writes
        (reservations, submissions, closures, reconciliation). <span className="font-mono">Configuration audit</span>{' '}
        is the settings history — every accepted and rejected change, with old and new values, already redacted.{' '}
        <span className="font-mono">This browser session</span> is local context that never leaves the tab.
      </Callout>

      <ErrorNote error={metrics.error || activity.error || audit.error} />

      <Card className="p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Server counters</h2>
          <span className="text-[11px] text-muted font-mono">uptime {metrics.data?.uptime_seconds ?? '—'}s</span>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <div className="text-[10px] uppercase tracking-wider text-muted mb-1">Counters</div>
            <div className="grid grid-cols-2 gap-1.5 text-[11px] font-mono">
              {Object.entries(counters).map(([key, value]) => (
                <div key={key} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                  <span className="text-muted truncate">{key}</span>
                  <span className="text-zinc-200">{value}</span>
                </div>
              ))}
              {!Object.keys(counters).length ? (
                <div className="col-span-2 text-muted py-3 text-center text-[11px]">No counters yet.</div>
              ) : null}
            </div>
          </div>
          <div>
            <div className="text-[10px] uppercase tracking-wider text-muted mb-1">Gauges</div>
            <div className="grid grid-cols-2 gap-1.5 text-[11px] font-mono">
              {Object.entries(gauges).map(([key, value]) => (
                <div key={key} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                  <span className="text-muted truncate">{key}</span>
                  <span className={String(value) === '1' && key.includes('live') ? 'text-rose-400' : 'text-zinc-200'}>
                    {String(value)}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </Card>

      <div className="flex flex-wrap items-center gap-1.5 border-b border-[#1E2230] pb-3">
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setTab(item.id)}
            className={`px-3 py-1.5 rounded-lg text-xs font-medium ${
              tab === item.id ? 'bg-violet-600 text-white' : 'bg-[#11131A] text-zinc-400 border border-[#1E2230]'
            }`}
          >
            {item.label} <span className="font-mono text-[10px] opacity-70">{item.count}</span>
          </button>
        ))}
        {tab === 'session' ? (
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Filter messages…"
            className={`${inputClass} max-w-[230px] ml-auto`}
          />
        ) : null}
      </div>

      {tab === 'activity' ? (
        <Card className="p-4 space-y-2">
          <p className="text-[11px] text-muted">
            Newest first, straight from the lifecycle store. "Uncertain" means the ledger and the broker disagreed —
            the Execution Centre has the full timeline per order.
          </p>
          {activity.loading && !activity.data ? <Loading label="Reading the lifecycle log…" /> : null}
          <ul className="divide-y divide-[#181C28]">
            {lifecycle.map((row) => (
              <li key={row.id} className="py-2 flex flex-col sm:flex-row sm:items-baseline gap-1 sm:gap-2">
                <span className="text-[10px] font-mono text-muted shrink-0 sm:w-[9.5rem]">
                  {timestamp(row.created_at)}
                </span>
                <Badge variant={OUTCOME_TONE[row.outcome] || 'neutral'} className="shrink-0">
                  {String(row.outcome || 'info').toUpperCase()}
                </Badge>
                <span className="text-[11px] font-mono text-zinc-400 shrink-0">
                  {row.stage} · {row.broker || '—'}
                </span>
                <span className="text-[11px] text-zinc-300 min-w-0 break-words flex-1">
                  {row.code ? <span className="font-mono text-zinc-400">{row.code} · </span> : null}
                  {row.message || '—'}
                </span>
              </li>
            ))}
            {!lifecycle.length && activity.data ? (
              <li className="py-8 text-center text-xs text-muted">No lifecycle event recorded yet.</li>
            ) : null}
          </ul>
        </Card>
      ) : null}

      {tab === 'audit' ? (
        <Card className="p-4 space-y-2">
          <p className="text-[11px] text-muted">
            Every settings change, accepted or rejected, with the actor and what actually differed. Values are redacted
            before they reach this page.
          </p>
          {audit.loading && !audit.data ? <Loading label="Reading the audit log…" /> : null}
          <ul className="divide-y divide-[#181C28]">
            {changes.map((entry) => {
              const diff = describeChange(entry);
              return (
                <li key={entry.id} className="py-2 space-y-1">
                  <div className="flex flex-wrap items-baseline gap-2">
                    <span className="text-[10px] font-mono text-muted shrink-0 sm:w-[9.5rem]">
                      {timestamp(entry.created_at)}
                    </span>
                    <Badge variant={entry.validation === 'ok' ? 'success' : 'danger'}>{entry.validation}</Badge>
                    <span className="text-[11px] font-mono text-zinc-200">{entry.setting}</span>
                    <span className="text-[10px] text-muted font-mono">
                      {entry.actor} · {entry.source}
                      {entry.detail ? ` · ${entry.detail}` : ''}
                    </span>
                  </div>
                  <div className="text-[11px] font-mono text-zinc-400 pl-0 sm:pl-[9.5rem] break-words">
                    {diff.length ? diff.join(' · ') : 'no field differs — the request was a no-op or was rejected'}
                  </div>
                </li>
              );
            })}
            {!changes.length && audit.data ? (
              <li className="py-8 text-center text-xs text-muted">No configuration change recorded yet.</li>
            ) : null}
          </ul>
        </Card>
      ) : null}

      {tab === 'session' ? (
        <Card className="p-4 space-y-2">
          <p className="text-[11px] text-muted">
            Browser-only: what this console did in this tab. It is not the server's record and vanishes on reload.
          </p>
          <ul className="divide-y divide-[#1E2230] max-h-96 overflow-y-auto">
            {filtered.map((entry) => (
              <li key={entry.id} className="py-2 flex flex-col sm:flex-row sm:items-baseline gap-1 sm:gap-2">
                <span className="text-[10px] font-mono text-muted shrink-0 sm:w-[9.5rem]">{timestamp(entry.at)}</span>
                <Badge variant={entry.kind === 'error' ? 'danger' : 'neutral'} className="shrink-0">{entry.kind}</Badge>
                <span className="text-[11px] text-zinc-300 min-w-0 break-words">{entry.message}</span>
              </li>
            ))}
            {!filtered.length ? (
              <li className="py-8 text-center text-xs text-muted">No session event matches.</li>
            ) : null}
          </ul>
        </Card>
      ) : null}
    </div>
  );
}

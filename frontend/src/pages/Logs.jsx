/** Activity log: server counters (truth) plus this browser session (context). */
import { useEffect, useMemo, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, SectionHeader, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { getEntries, subscribe } from '../lib/sessionLog.js';
import { timestamp } from '../lib/format.js';

export default function Logs() {
  const metrics = useApi(() => endpoints.metrics(), [], { pollMs: 30000 });
  const [entries, setEntries] = useState(getEntries());
  const [search, setSearch] = useState('');

  useEffect(() => subscribe(() => setEntries(getEntries())), []);

  const counters = metrics.data?.counters || {};
  const gauges = metrics.data?.gauges || {};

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

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Activity & audit"
        subtitle="Two different records, kept separate: process counters from the server, and this browser session's actions."
        badge={<Badge variant="purple">NO SECRETS LOGGED</Badge>}
        right={
          <Button variant="secondary" onClick={() => metrics.refresh()}>
            <RefreshCw className={`w-3.5 h-3.5 ${metrics.loading ? 'animate-spin' : ''}`} /> Refresh counters
          </Button>
        }
      />

      <Callout tone="info" title="Where the authoritative audit lives">
        Order reservations, rejections and reconciliation are recorded server-side in{' '}
        <span className="font-mono">execution_records</span>, and the kill switch in
        <span className="font-mono"> execution_control</span>. This page is a convenience view, not the audit trail.
      </Callout>

      <ErrorNote error={metrics.error} onRetry={metrics.refresh} />

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-5 p-4 space-y-2">
          <h2 className="text-sm font-semibold">Server counters</h2>
          <div className="grid grid-cols-2 gap-1.5 text-[11px] font-mono">
            {Object.entries(counters).map(([key, value]) => (
              <div key={key} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                <span className="text-zinc-500 truncate">{key}</span>
                <span className="text-zinc-200">{value}</span>
              </div>
            ))}
            {!Object.keys(counters).length ? (
              <div className="col-span-2 text-zinc-500 py-3 text-center">No counters yet.</div>
            ) : null}
          </div>
          <h3 className="text-xs font-semibold pt-2">Gauges</h3>
          <div className="grid grid-cols-2 gap-1.5 text-[11px] font-mono">
            {Object.entries(gauges).map(([key, value]) => (
              <div key={key} className="p-2 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                <span className="text-zinc-500 truncate">{key}</span>
                <span className={String(value) === '1' && key.includes('live') ? 'text-rose-400' : 'text-zinc-200'}>{String(value)}</span>
              </div>
            ))}
          </div>
          <p className="text-[10px] text-zinc-500 font-mono pt-1">uptime {metrics.data?.uptime_seconds ?? '—'}s</p>
        </Card>

        <Card className="lg:col-span-7 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">This browser session</h2>
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Filter messages…"
              className={`${inputClass} max-w-[230px]`}
            />
          </div>
          <div className="overflow-x-auto max-h-80 overflow-y-auto">
            <table className="w-full text-[11px] text-left">
              <thead className="text-zinc-400 border-b border-[#1E2230] sticky top-0 bg-[#11131A]">
                <tr>
                  <th className="p-2">Time (UTC)</th>
                  <th className="p-2">Kind</th>
                  <th className="p-2">Message</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1E2230]">
                {filtered.map((entry) => (
                  <tr key={entry.id}>
                    <td className="p-2 font-mono text-zinc-400 whitespace-nowrap">{timestamp(entry.at)}</td>
                    <td className="p-2">
                      <Badge variant={entry.kind === 'error' ? 'danger' : 'neutral'}>{entry.kind}</Badge>
                    </td>
                    <td className="p-2 text-zinc-300">{entry.message}</td>
                  </tr>
                ))}
                {!filtered.length ? (
                  <tr><td colSpan="3" className="p-4 text-center text-zinc-500">No session events yet.</td></tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </Card>
      </div>
    </div>
  );
}

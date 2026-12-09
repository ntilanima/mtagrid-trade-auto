/**
 * Failure & Recovery — incidents derived from durable records, plus the only two
 * recovery actions this build can honestly offer: an acknowledgement (append-only)
 * and a resume *request* that changes no state. It never releases the kill switch.
 */
import { useEffect, useMemo, useState } from 'react';
import { AlertOctagon, CheckCircle2, ChevronLeft, ChevronRight, Download, History, RefreshCw, ShieldAlert } from 'lucide-react';
import { Badge, Button, Callout, Card, ConfirmDialog, EmptyState, ErrorNote, LiveBadge, Loading, SectionHeader, StatTile, inputClass } from '../components/ui.jsx';
import { useApi, useOperationsLive } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { timestamp } from '../lib/format.js';

const SEVERITY_VARIANT = { INFO: 'neutral', LOW: 'neutral', MEDIUM: 'warning', HIGH: 'danger', CRITICAL: 'danger' };
const STATUS_VARIANT = { DETECTED: 'warning', INVESTIGATING: 'purple', RESOLVED: 'success', FAILED: 'danger', RECOVERING: 'purple' };

export default function FailureRecovery() {
  const query = useOperationsLive('incidents', () => endpoints.operationsIncidents(100), {
    pollMs: 30000,
  });
  const [filters, setFilters] = useState({ severity: '', category: '', status: '', search: '' });
  const [selectedId, setSelectedId] = useState(null);
  const [busy, setBusy] = useState('');
  const [actionError, setActionError] = useState(null);
  const [confirmResume, setConfirmResume] = useState(false);
  const [historyFilters, setHistoryFilters] = useState({ action: '', actor: '' });
  const [historyPage, setHistoryPage] = useState(1);
  const [exporting, setExporting] = useState(false);

  const data = query.data;
  const incidents = data?.incidents || [];
  const filtered = useMemo(() => incidents.filter((row) => {
    if (filters.severity && row.severity !== filters.severity) return false;
    if (filters.category && row.category !== filters.category) return false;
    if (filters.status && row.status !== filters.status) return false;
    if (filters.search) {
      const haystack = `${row.incident_id} ${row.description} ${row.component}`.toLowerCase();
      if (!haystack.includes(filters.search.toLowerCase())) return false;
    }
    return true;
  }), [incidents, filters]);

  const selected = useMemo(
    () => filtered.find((row) => row.incident_id === selectedId) || filtered[0] || null,
    [filtered, selectedId],
  );

  useEffect(() => {
    if (selected && selected.incident_id !== selectedId) setSelectedId(selected.incident_id);
  }, [selected, selectedId]);

  //: The snapshot carries only the most recent global actions. The drawer reads the
  //: incident's own paginated history so a long recovery is not truncated.
  const detailQuery = useApi(
    () => selected
      ? endpoints.operationsIncident(selected.incident_id, {
          page: historyPage,
          limit: 10,
          action: historyFilters.action,
          actor: historyFilters.actor,
        })
      : Promise.resolve(null),
    [selected?.incident_id, historyPage, historyFilters.action, historyFilters.actor],
    { enabled: Boolean(selected) },
  );

  useEffect(() => {
    setHistoryPage(1);
  }, [selected?.incident_id, historyFilters.action, historyFilters.actor]);

  const act = async (label, call) => {
    setBusy(label);
    setActionError(null);
    try {
      await call();
      await Promise.all([query.refresh(), detailQuery.refresh()]);
    } catch (error) {
      setActionError(error);
    } finally {
      setBusy('');
    }
  };

  const acknowledge = (result) =>
    act(result, () => endpoints.acknowledgeIncident(selected.incident_id, { result, note: `marked ${result} from Failure & Recovery` }));

  const requestResume = () =>
    act('resume', async () => {
      await endpoints.requestRecovery({ action: 'request_resume', note: 'operator requested authorisation to resume automation' });
      setConfirmResume(false);
    });

  const exportHistory = async () => {
    if (!selected) return;
    setExporting(true);
    setActionError(null);
    try {
      //: "Full history" means every page, unfiltered, even when the drawer is filtered.
      const rows = [];
      let page = 1;
      let pages = 1;
      do {
        const body = await endpoints.operationsIncident(selected.incident_id, { page, limit: 200 });
        rows.push(...body.actions);
        pages = body.pagination.pages;
        page += 1;
      } while (page <= pages);

      const cell = (value) => {
        const text = String(value ?? '');
        return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
      };
      const header = ['recorded_at', 'incident_id', 'action_id', 'action', 'result', 'actor', 'note', 'changes_trading_state'];
      const lines = [
        header.join(','),
        ...rows.map((row) => [
          row.recorded_at,
          selected.incident_id,
          row.action_id,
          row.action,
          row.result,
          row.actor,
          row.note,
          row.changes_trading_state,
        ].map(cell).join(',')),
      ];
      const blob = new Blob([lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `incident-${selected.incident_id.replace(/[^a-z0-9._-]+/gi, '-')}-recovery.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setActionError(error);
    } finally {
      setExporting(false);
    }
  };

  const categories = [...new Set(incidents.map((row) => row.category))].sort();
  const history = detailQuery.data;
  const historyRows = history?.actions || [];
  const historyPagination = history?.pagination;

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Failure & recovery"
        subtitle="Incident detection, containment and operational recovery. Every action is recorded; none can bypass risk limits or release the live lock."
        badge={<Badge variant="warning">CONTROLLED RECOVERY</Badge>}
        right={
          <>
            <LiveBadge state={query.live} />
            <Button variant="secondary" onClick={query.refresh}>
              <RefreshCw className="w-3.5 h-3.5" /> Re-check
            </Button>
          </>
        }
      />

      <ErrorNote error={query.error || actionError} onRetry={query.refresh} />
      {query.loading && !data ? <Loading label="Reading incident records…" /> : null}

      {data ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
            <StatTile label="Active" value={data.summary.active} tone={data.summary.active ? 'warning' : 'positive'} source="INCIDENTS" />
            <StatTile label="Critical" value={data.summary.critical} tone={data.summary.critical ? 'negative' : 'neutral'} source="INCIDENTS" />
            <StatTile label="Warnings" value={data.summary.warnings} tone="warning" source="INCIDENTS" />
            <StatTile label="Resolved" value={data.summary.resolved} tone="positive" source="INCIDENTS" />
            <StatTile label="Recovery pending" value={data.summary.recovery_pending} source="INCIDENTS" />
            <StatTile label="Last incident" value={data.summary.last_incident ? timestamp(data.summary.last_incident).slice(5, 17) : '—'} source="INCIDENTS" />
          </div>

          <Callout tone="info" title="Containment is preserved">
            Broker disconnection, stale data, risk-engine failure, logger failure and database failure all
            block new entries through the existing gates. Recovery here does not resume automation or
            authorise live trading; open positions are managed separately.
          </Callout>

          <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
            <Card className="xl:col-span-7 p-4">
              <div className="flex flex-wrap items-end gap-2 mb-3">
                <h2 className="text-sm font-semibold text-zinc-100 mr-auto">Incidents</h2>
                <input
                  className={`${inputClass} w-36`}
                  placeholder="Search"
                  value={filters.search}
                  onChange={(event) => setFilters((old) => ({ ...old, search: event.target.value }))}
                />
                <select className={`${inputClass} w-28`} value={filters.severity} onChange={(event) => setFilters((old) => ({ ...old, severity: event.target.value }))}>
                  <option value="">Severity</option>
                  {['CRITICAL', 'HIGH', 'MEDIUM', 'LOW'].map((value) => <option key={value} value={value}>{value}</option>)}
                </select>
                <select className={`${inputClass} w-40`} value={filters.category} onChange={(event) => setFilters((old) => ({ ...old, category: event.target.value }))}>
                  <option value="">Category</option>
                  {categories.map((value) => <option key={value} value={value}>{value}</option>)}
                </select>
                <select className={`${inputClass} w-32`} value={filters.status} onChange={(event) => setFilters((old) => ({ ...old, status: event.target.value }))}>
                  <option value="">Status</option>
                  {['DETECTED', 'INVESTIGATING', 'RESOLVED'].map((value) => <option key={value} value={value}>{value}</option>)}
                </select>
              </div>
              {filtered.length === 0 ? (
                <EmptyState title="No incidents match">
                  No warning, error or critical record matches these filters. This does not prove the
                  system is healthy; see System Health.
                </EmptyState>
              ) : (
                <div className="overflow-x-auto max-h-[520px] overflow-y-auto">
                  <table className="w-full text-xs min-w-[640px]">
                    <thead className="sticky top-0 bg-[#11131A]">
                      <tr className="text-left text-[10px] uppercase tracking-wider text-muted border-b border-[#1E2230]">
                        <th className="py-2 pr-2">Time</th>
                        <th className="py-2 px-2">Severity</th>
                        <th className="py-2 px-2">Category</th>
                        <th className="py-2 px-2">Component</th>
                        <th className="py-2 px-2">Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filtered.map((row) => (
                        <tr
                          key={row.incident_id}
                          onClick={() => setSelectedId(row.incident_id)}
                          className={`cursor-pointer border-b border-[#171A25] last:border-0 ${
                            selected?.incident_id === row.incident_id ? 'bg-violet-500/10' : 'hover:bg-white/[0.02]'
                          }`}
                        >
                          <td className="py-2 pr-2 font-mono text-muted">{timestamp(row.timestamp).slice(5, 17)}</td>
                          <td className="py-2 px-2"><Badge variant={SEVERITY_VARIANT[row.severity] || 'neutral'}>{row.severity}</Badge></td>
                          <td className="py-2 px-2 font-mono text-[10px]">{row.category}</td>
                          <td className="py-2 px-2 truncate max-w-[140px]" title={row.component}>{row.component}</td>
                          <td className="py-2 px-2"><Badge variant={STATUS_VARIANT[row.status] || 'neutral'}>{row.status}</Badge></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>

            <Card className="xl:col-span-5 p-4">
              <div className="flex items-center gap-2 mb-2">
                <AlertOctagon className="w-4 h-4 text-rose-400" />
                <h2 className="text-sm font-semibold text-zinc-100">Investigation</h2>
              </div>
              {selected ? (
                <div className="space-y-3 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[10px] text-zinc-300 break-all">{selected.incident_id}</span>
                    <Badge variant={SEVERITY_VARIANT[selected.severity] || 'neutral'}>{selected.severity}</Badge>
                  </div>
                  <p className="text-zinc-200">{selected.description}</p>
                  <dl className="grid grid-cols-2 gap-2 text-[11px]">
                    {[
                      ['Category', selected.category],
                      ['Component', selected.component],
                      ['Engine', selected.engine_id || '—'],
                      ['Account', selected.account_id || '—'],
                      ['Detected', timestamp(selected.first_occurrence)],
                      ['Last seen', timestamp(selected.last_occurrence)],
                      ['Root cause', selected.root_cause || 'not established'],
                      ['Suspected', selected.suspected_cause || '—'],
                    ].map(([label, value]) => (
                      <div key={label} className="rounded border border-[#1E2230] bg-[#0A0C12] p-2">
                        <div className="text-[9px] uppercase text-muted">{label}</div>
                        <div className="font-mono text-zinc-200 break-words">{String(value ?? '—')}</div>
                      </div>
                    ))}
                  </dl>
                  <div className="rounded border border-[#1E2230] bg-[#0A0C12] p-2 text-[10px] font-mono text-zinc-400">
                    <div>evidence: {selected.evidence_reference}</div>
                    <div>acknowledged: {selected.acknowledgement ? `${selected.acknowledgement.result} by ${selected.acknowledgement.actor} at ${timestamp(selected.acknowledgement.acknowledged_at)}` : 'not yet'}</div>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {['investigated', 'contained', 'resolved'].map((result) => (
                      <Button
                        key={result}
                        variant={result === 'resolved' ? 'secondary' : 'secondary'}
                        disabled={busy !== '' || selected.acknowledgement?.result === result}
                        onClick={() => acknowledge(result)}
                      >
                        <CheckCircle2 className="w-3.5 h-3.5" /> Mark {result}
                      </Button>
                    ))}
                  </div>

                  <div className="border-t border-[#1E2230] pt-3 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="flex items-center gap-1.5 text-xs font-semibold text-zinc-100">
                        <History className="w-3.5 h-3.5 text-violet-400" /> Recovery actions
                      </h3>
                      <Button variant="secondary" disabled={exporting} onClick={exportHistory}>
                        <Download className="w-3.5 h-3.5" /> {exporting ? 'Exporting…' : 'Export CSV'}
                      </Button>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <select
                        aria-label="Action type"
                        className={`${inputClass} w-36`}
                        value={historyFilters.action}
                        onChange={(event) => setHistoryFilters((old) => ({ ...old, action: event.target.value }))}
                      >
                        <option value="">All actions</option>
                        <option value="acknowledge">Acknowledge</option>
                        <option value="health_recheck">Health re-check</option>
                        <option value="request_resume">Resume request</option>
                      </select>
                      <input
                        className={`${inputClass} w-36`}
                        placeholder="Filter actor"
                        value={historyFilters.actor}
                        onChange={(event) => setHistoryFilters((old) => ({ ...old, actor: event.target.value }))}
                      />
                    </div>
                    <ErrorNote error={detailQuery.error} onRetry={detailQuery.refresh} />
                    {detailQuery.loading && !history ? (
                      <p className="text-[10px] text-muted">Reading action history…</p>
                    ) : historyRows.length === 0 ? (
                      <p className="text-[10px] text-muted">No recovery action matches this incident and filter.</p>
                    ) : (
                      <ul className="space-y-1.5 max-h-56 overflow-y-auto pr-1">
                        {historyRows.map((row) => (
                          <li key={row.action_id} className="rounded border border-[#1E2230] bg-[#0A0C12] p-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="font-mono text-[9px] text-muted">{timestamp(row.recorded_at).slice(5, 17)}</span>
                              <Badge variant="purple">{row.action === 'acknowledge' ? row.result : row.action}</Badge>
                              <span className="text-[10px] text-zinc-400">by {row.actor}</span>
                            </div>
                            {row.note ? <p className="mt-1 text-[10px] text-zinc-300 break-words">{row.note}</p> : null}
                            {row.changes_trading_state ? (
                              <p className="mt-1 text-[9px] text-rose-400">CHANGED TRADING STATE</p>
                            ) : null}
                          </li>
                        ))}
                      </ul>
                    )}
                    {historyPagination && historyPagination.total > 0 ? (
                      <div className="flex items-center justify-between gap-2 text-[10px] text-muted">
                        <Button
                          variant="secondary"
                          disabled={!historyPagination.has_previous || detailQuery.loading}
                          onClick={() => setHistoryPage((page) => Math.max(1, page - 1))}
                        >
                          <ChevronLeft className="w-3.5 h-3.5" /> Previous
                        </Button>
                        <span>
                          Page {historyPagination.page} of {historyPagination.pages} · {historyPagination.total} action(s)
                        </span>
                        <Button
                          variant="secondary"
                          disabled={!historyPagination.has_next || detailQuery.loading}
                          onClick={() => setHistoryPage((page) => page + 1)}
                        >
                          Next <ChevronRight className="w-3.5 h-3.5" />
                        </Button>
                      </div>
                    ) : null}
                  </div>

                  <Button variant="secondary" disabled={busy !== ''} onClick={() => setConfirmResume(true)}>
                    <ShieldAlert className="w-3.5 h-3.5" /> Request resume authorisation
                  </Button>
                  <p className="text-[10px] text-muted">
                    A resume request is recorded only. It does not release the kill switch or authorise live trading.
                  </p>
                </div>
              ) : (
                <EmptyState title="No incident selected" />
              )}
            </Card>
          </div>

          <Card className="p-4">
            <h2 className="text-sm font-semibold text-zinc-100 mb-2">Recent recovery activity (all incidents)</h2>
            <p className="text-[10px] text-muted mb-2">The selected incident's complete, paginated history is in the investigation drawer.</p>
            {data.recovery_history.length === 0 ? (
              <p className="text-[11px] text-muted">No acknowledgement or recovery request has been recorded.</p>
            ) : (
              <ul className="space-y-1.5 text-[11px]">
                {data.recovery_history.map((row) => (
                  <li key={`${row.incident_id || 'request'}-${row.action_id}`} className="flex flex-wrap gap-2">
                    <span className="font-mono text-[9px] text-muted">{timestamp(row.recorded_at).slice(5, 17)}</span>
                    <span className="font-mono text-violet-300">{row.incident_id || row.action}</span>
                    <Badge variant="purple">{row.action === 'acknowledge' ? row.result : row.action}</Badge>
                    <span className="text-zinc-400">by {row.actor}</span>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <p className="text-[10px] font-mono text-muted">{data.source}</p>
        </>
      ) : null}

      <ConfirmDialog
        open={confirmResume}
        title="Request resume authorisation?"
        message="This records a request in the append-only audit log. It does not release the emergency stop, change risk limits or authorise live trading."
        confirmLabel="Record request"
        onConfirm={requestResume}
        onCancel={() => setConfirmResume(false)}
      />
    </div>
  );
}

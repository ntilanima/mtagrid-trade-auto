/**
 * Intelligence Desk — what the agents are doing, from their real run records.
 *
 * The backend returns durable agent runs (``agent_runs``) plus this process's live
 * memory, and says which. This page never invents a status: an agent with no run is
 * UNAVAILABLE, not IDLE or healthy.
 */
import { useMemo, useState } from 'react';
import { Bot, ShieldCheck } from 'lucide-react';
import { Badge, Card, EmptyState, ErrorNote, LiveBadge, Loading, SectionHeader, StatTile } from '../components/ui.jsx';
import { useOperationsLive } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { timestamp } from '../lib/format.js';

const STATUS_VARIANT = {
  IDLE: 'neutral',
  RUNNING: 'purple',
  COMPLETED: 'success',
  BLOCKED: 'warning',
  FAILED: 'danger',
  DEGRADED: 'warning',
  UNAVAILABLE: 'neutral',
  UNKNOWN: 'warning',
};

function StatusBadge({ status }) {
  return <Badge variant={STATUS_VARIANT[status] || 'neutral'}>{status || 'UNKNOWN'}</Badge>;
}

function ms(value) {
  if (value === null || value === undefined) return '—';
  return `${Math.round(Number(value))} ms`;
}

export default function IntelligenceDesk() {
  const query = useOperationsLive('agents', () => endpoints.operationsIntelligence(), {
    pollMs: 30000,
  });
  const [selectedName, setSelectedName] = useState('SCOUT');
  const data = query.data;
  const agents = data?.agents || [];
  const selected = useMemo(
    () => agents.find((agent) => agent.name === selectedName) || agents[0] || null,
    [agents, selectedName],
  );

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Intelligence desk"
        subtitle="Multi-agent trading intelligence and governance. Agent records come from durable agent_runs; the deterministic guards are read from execution_events."
        badge={data ? <StatusBadge status={data.overall} /> : <Badge variant="purple">SERVER-VERIFIED</Badge>}
        right={<LiveBadge state={query.live} />}
      />

      <ErrorNote error={query.error} onRetry={query.refresh} />
      {query.loading && !data ? <Loading label="Reading agent run records…" /> : null}

      {data ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
            <StatTile label="Active cycle" value={data.active_cycle_id ? data.active_cycle_id.slice(0, 14) : '—'} source="AGENT RUNS" />
            <StatTile label="Active agents" value={data.active_agents} source="RUNS + EVENTS" />
            <StatTile label="Completed" value={data.completed_tasks} tone="positive" source="RUNS + EVENTS" />
            <StatTile label="Blocked" value={data.blocked_decisions} tone="warning" source="RUNS + EVENTS" />
            <StatTile label="Failed" value={data.failed_tasks} tone={data.failed_tasks ? 'negative' : 'neutral'} source="RUNS + EVENTS" />
            <StatTile label="Last update" value={data.last_update ? timestamp(data.last_update).slice(11, 19) : '—'} source="RUNS + EVENTS" />
          </div>

          <Card className="p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
              <h2 className="text-sm font-semibold text-zinc-100">Agent overview</h2>
              <span className="text-[10px] font-mono text-muted">{data.source}</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-2.5">
              {agents.map((agent) => (
                <button
                  key={agent.name}
                  type="button"
                  onClick={() => setSelectedName(agent.name)}
                  className={`text-left rounded-lg border p-3 transition-colors ${
                    selected?.name === agent.name
                      ? 'border-violet-500/60 bg-violet-500/10'
                      : 'border-[#1E2230] bg-[#0D0F15] hover:border-violet-500/40'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex items-center gap-1.5 text-xs font-semibold text-zinc-100">
                      <Bot className="w-3.5 h-3.5 text-violet-400" /> {agent.name}
                    </span>
                    <StatusBadge status={agent.status} />
                  </div>
                  <p className="text-[11px] text-zinc-400 mt-1.5 line-clamp-2">{agent.responsibility}</p>
                  <div className="mt-2 grid grid-cols-3 gap-1 text-[10px] font-mono text-muted">
                    <span title="completed">✓ {agent.completed}</span>
                    <span title="blocked">⊘ {agent.blocked}</span>
                    <span title="failed" className={agent.failed ? 'text-rose-400' : ''}>✕ {agent.failed}</span>
                  </div>
                  <p className="text-[10px] text-muted mt-1 truncate" title={agent.current_task}>
                    {agent.current_task}
                  </p>
                </button>
              ))}
            </div>
          </Card>

          <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
            <Card className="xl:col-span-7 p-4">
              <div className="flex flex-wrap items-center gap-2 mb-3">
                <h2 className="text-sm font-semibold text-zinc-100 mr-auto">Activity stream</h2>
                <Badge variant={data.persisted ? 'success' : 'warning'}>
                  {data.persisted ? 'PERSISTED RUNS + EVENTS' : 'RUNS IN MEMORY · EVENTS PERSISTED'}
                </Badge>
                <span className="text-[10px] font-mono text-muted">{data.activity.length} most recent</span>
              </div>
              {data.activity.length === 0 ? (
                <EmptyState title="No agent or execution activity recorded">
                  Agent runs appear after a supervised cycle consults them; execution evidence
                  appears once a cycle reaches the data, risk, portfolio or execution stages.
                </EmptyState>
              ) : (
                <ol className="space-y-2 max-h-[420px] overflow-y-auto pr-1">
                  {data.activity.map((event, index) => (
                    <li key={`${event.timestamp}-${index}`} className="flex gap-2.5 text-xs">
                      <span className="w-24 shrink-0 text-[10px] font-mono text-muted">{timestamp(event.timestamp).slice(11, 19)}</span>
                      <span className="w-20 shrink-0 font-mono text-[10px] text-violet-300">{event.agent}</span>
                      <span className="min-w-0 flex-1">
                        <span className="text-zinc-200">{event.description}</span>
                        <span className="block text-[10px] font-mono text-muted truncate">
                          cycle {event.cycle_id} · {event.outcome} {event.code ? `· ${event.code}` : ''}
                          {' · '}{event.source === 'EXECUTION LEDGER' ? 'ledger' : 'agent run'}
                        </span>
                      </span>
                    </li>
                  ))}
                </ol>
              )}
            </Card>

            <Card className="xl:col-span-5 p-4">
              <h2 className="text-sm font-semibold text-zinc-100 mb-1">Inspection</h2>
              {selected ? (
                <div className="space-y-3 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-zinc-100">{selected.name}</span>
                    <StatusBadge status={selected.status} />
                  </div>
                  <p className="text-zinc-400">{selected.responsibility}</p>
                  <dl className="grid grid-cols-2 gap-2 text-[11px]">
                    <div><dt className="text-muted">Current task</dt><dd className="text-zinc-200">{selected.current_task || '—'}</dd></div>
                    <div><dt className="text-muted">Last activity</dt><dd className="text-zinc-200">{timestamp(selected.last_activity)}</dd></div>
                    <div><dt className="text-muted">Duration</dt><dd className="text-zinc-200">{ms(selected.duration_ms)}</dd></div>
                    <div><dt className="text-muted">Runs</dt><dd className="text-zinc-200">{selected.runs}</dd></div>
                    <div><dt className="text-muted">Source</dt><dd className="text-zinc-200">{selected.source}</dd></div>
                  </dl>
                  {selected.latest ? (
                    <div className="rounded-md border border-[#1E2230] bg-[#0A0C12] p-2.5 font-mono text-[10px] text-zinc-400 max-h-52 overflow-auto">
                      <div>status: {selected.latest.status}</div>
                      <div>code: {selected.latest.code || '—'}</div>
                      <div>message: {selected.latest.message || '—'}</div>
                      <div>evidence: {(selected.latest.evidence || []).length}</div>
                    </div>
                  ) : null}
                </div>
              ) : (
                <EmptyState title="No agent selected" />
              )}
            </Card>
          </div>

          <Card className="p-4 overflow-x-auto">
            <div className="flex items-center gap-2 mb-3">
              <ShieldCheck className="w-4 h-4 text-emerald-400" />
              <h2 className="text-sm font-semibold text-zinc-100">Agent authority matrix</h2>
              <span className="text-[10px] font-mono text-muted">enforced by the backend, reported here</span>
            </div>
            <table className="w-full text-xs min-w-[680px]">
              <thead>
                <tr className="text-left text-[10px] uppercase tracking-wider text-muted border-b border-[#1E2230]">
                  <th className="py-2 pr-3">Agent</th>
                  <th className="py-2 px-3">Discover</th>
                  <th className="py-2 px-3">Analyse</th>
                  <th className="py-2 px-3">Veto</th>
                  <th className="py-2 px-3">Approve risk</th>
                  <th className="py-2 px-3">Execute</th>
                </tr>
              </thead>
              <tbody>
                {(data.authority_matrix || []).map((row) => (
                  <tr key={row.agent} className="border-b border-[#171A25] last:border-0">
                    <td className="py-2 pr-3 font-mono text-zinc-200">{row.agent}</td>
                    {['discover', 'analyse', 'veto', 'approve', 'execute'].map((key) => (
                      <td key={key} className="py-2 px-3">
                        {row[key] ? <Badge variant={key === 'execute' ? 'warning' : 'success'}>{key === 'execute' ? 'APPROVED ONLY' : 'YES'}</Badge> : <span className="text-muted">No</span>}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </>
      ) : null}
    </div>
  );
}

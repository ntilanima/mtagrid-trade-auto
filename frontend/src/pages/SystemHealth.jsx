/**
 * System Health — infrastructure and feed observability.
 *
 * The overall state is computed by the backend. UNKNOWN is rendered as UNKNOWN; it is
 * never folded into HEALTHY. Metrics the host does not collect (CPU/memory/disk) are
 * shown as unavailable, not as zero.
 */
import { Activity, AlertTriangle, CalendarClock, Database, RefreshCw, ShieldCheck } from 'lucide-react';
import { Badge, Button, Card, Callout, EmptyState, ErrorNote, LiveBadge, Loading, SectionHeader, StatTile } from '../components/ui.jsx';
import { useOperationsLive } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { timestamp } from '../lib/format.js';

const STATES = {
  HEALTHY: 'success',
  DEGRADED: 'warning',
  CRITICAL: 'danger',
  OFFLINE: 'danger',
  UNKNOWN: 'warning',
  IDLE: 'neutral',
  UNAVAILABLE: 'neutral',
};

function StateBadge({ state }) {
  return <Badge variant={STATES[state] || 'neutral'}>{state || 'UNKNOWN'}</Badge>;
}

function ServiceCard({ service }) {
  return (
    <div className="rounded-lg border border-[#1E2230] bg-[#0D0F15] p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-zinc-100">{service.name.replace(/_/g, ' ')}</span>
        <StateBadge state={service.state} />
      </div>
      <p className="text-[10px] text-zinc-400 mt-1.5 break-words">{service.detail || '—'}</p>
      <p className="text-[9px] font-mono text-muted mt-1">source: {service.source || 'server'}</p>
    </div>
  );
}

export default function SystemHealth() {
  const query = useOperationsLive('health', () => endpoints.operationsHealth(), {
    pollMs: 30000,
  });
  const data = query.data;
  const market = data?.market_data;
  const performance = data?.performance;
  const calendar = data?.calendar;

  return (
    <div className="space-y-5">
      <SectionHeader
        title="System health"
        subtitle="Trading infrastructure and operational observability. Unknown is a state, never healthy."
        badge={data ? <StateBadge state={data.overall} /> : <Badge variant="purple">SERVER-VERIFIED</Badge>}
        right={
          <>
            <LiveBadge state={query.live} />
            <Button variant="secondary" onClick={query.refresh}>
              <RefreshCw className="w-3.5 h-3.5" /> Re-check
            </Button>
          </>
        }
      />

      <ErrorNote error={query.error} onRetry={query.refresh} />
      {query.loading && !data ? <Loading label="Running health checks…" /> : null}

      {data ? (
        <>
          {data.overall === 'UNKNOWN' ? (
            <Callout tone="warning" title="Health cannot be established">
              One or more checks could not be evaluated. This is not reported as healthy.
            </Callout>
          ) : null}

          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
            <StatTile label="Overall" value={data.overall} tone={data.overall === 'HEALTHY' ? 'positive' : data.overall === 'CRITICAL' ? 'negative' : 'warning'} source="SERVER" />
            <StatTile label="Environment" value={String(data.environment).toUpperCase()} source="SERVER" />
            <StatTile label="Trading mode" value={String(data.trading_mode).toUpperCase()} source="SERVER" />
            <StatTile label="Engines" value={data.automation?.engines ?? '—'} source="SUPERVISOR" />
            <StatTile label="Active incidents" value={data.incidents.active} tone={data.incidents.active ? 'warning' : 'positive'} source="INCIDENTS" />
            <StatTile label="Uptime" value={performance?.uptime_seconds != null ? `${Math.round(performance.uptime_seconds)}s` : '—'} source="METRICS" />
          </div>

          <Card className="p-4">
            <div className="flex items-center gap-2 mb-3">
              <Activity className="w-4 h-4 text-violet-400" />
              <h2 className="text-sm font-semibold text-zinc-100">Services</h2>
              <span className="text-[10px] font-mono text-muted">checked {timestamp(data.generated_at)}</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-2.5">
              {data.services.map((service) => <ServiceCard key={service.name} service={service} />)}
            </div>
          </Card>

          <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
            <Card className="xl:col-span-7 p-4">
              <div className="flex items-center gap-2 mb-3">
                <Database className="w-4 h-4 text-violet-400" />
                <h2 className="text-sm font-semibold text-zinc-100">Market data</h2>
              </div>
              {market ? (
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs">
                  {[
                    ['Provider', market.provider],
                    ['Symbol', market.symbol],
                    ['Timeframe', market.timeframe],
                    ['Latest bar', market.latest_bar ? timestamp(market.latest_bar) : '—'],
                    ['Bar age', market.age_minutes != null ? `${market.age_minutes} min` : 'unknown'],
                    ['Max age', market.max_age_minutes != null ? `${market.max_age_minutes} min` : '—'],
                    ['Fresh', market.fresh ? 'YES' : 'NO'],
                    ['Synthetic', market.synthetic ? 'YES (labelled)' : 'NO'],
                  ].map(([label, value]) => (
                    <div key={label} className="rounded border border-[#1E2230] bg-[#0A0C12] p-2">
                      <div className="text-[9px] uppercase tracking-wide text-muted">{label}</div>
                      <div className="font-mono text-zinc-200 break-words">{String(value ?? '—')}</div>
                    </div>
                  ))}
                </div>
              ) : (
                <EmptyState title="Market data unavailable">The health check could not read the feed.</EmptyState>
              )}
              <div className="mt-3">
                <h3 className="text-[10px] uppercase tracking-wide text-muted mb-1">Broker feeds</h3>
                {data.brokers.length === 0 ? (
                  <p className="text-[11px] text-muted">No broker has a registered account, so there is no feed to compare.</p>
                ) : (
                  <div className="space-y-1.5">
                    {data.brokers.map((broker) => (
                      <div key={broker.broker} className="flex items-center justify-between gap-2 text-[11px]">
                        <span className="font-mono text-zinc-200">{broker.broker}</span>
                        <span className="text-zinc-400">{broker.detail}</span>
                        <StateBadge state={broker.healthy ? 'HEALTHY' : broker.state === 'no_registered_account' ? 'IDLE' : 'DEGRADED'} />
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </Card>

            <Card className="xl:col-span-5 p-4">
              <div className="flex items-center gap-2 mb-3">
                <CalendarClock className="w-4 h-4 text-violet-400" />
                <h2 className="text-sm font-semibold text-zinc-100">Economic calendar</h2>
                {calendar ? <StateBadge state={calendar.status?.available ? 'HEALTHY' : 'DEGRADED'} /> : null}
              </div>
              {calendar ? (
                <>
                  <div className="grid grid-cols-2 gap-2 text-[11px]">
                    <div className="rounded border border-[#1E2230] bg-[#0A0C12] p-2">
                      <div className="text-[9px] uppercase text-muted">Provider</div>
                      <div className="font-mono">{calendar.status?.provider}</div>
                    </div>
                    <div className="rounded border border-[#1E2230] bg-[#0A0C12] p-2">
                      <div className="text-[9px] uppercase text-muted">Status</div>
                      <div className="font-mono">{calendar.status?.available ? 'available' : calendar.status?.reason || 'unavailable'}</div>
                    </div>
                  </div>
                  <p className="text-[10px] text-muted mt-2">
                    These are the events SCOUT sees. A missing calendar is reported as unavailable, never as “no events”.
                  </p>
                  <h3 className="text-[10px] uppercase tracking-wide text-muted mt-3 mb-1">High impact · next 48h</h3>
                  {calendar.upcoming_high_impact.length === 0 ? (
                    <p className="text-[11px] text-muted">
                      {calendar.status?.available ? 'No high-impact event in the window.' : 'No event data: the feed is unavailable.'}
                    </p>
                  ) : (
                    <ul className="space-y-1 max-h-44 overflow-y-auto text-[11px]">
                      {calendar.upcoming_high_impact.map((event) => (
                        <li key={event.id} className="flex items-center justify-between gap-2">
                          <span className="truncate text-zinc-200">{event.title}</span>
                          <span className="font-mono text-muted shrink-0">{event.currency} · {timestamp(event.scheduled_at).slice(5, 17)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </>
              ) : (
                <EmptyState title="Calendar status unavailable" />
              )}
            </Card>
          </div>

          <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
            <Card className="xl:col-span-5 p-4">
              <h2 className="text-sm font-semibold text-zinc-100 mb-2">Infrastructure performance</h2>
              <div className="grid grid-cols-2 gap-2 text-[11px]">
                {[
                  ['CPU', performance?.cpu_percent],
                  ['Memory', performance?.memory_percent],
                  ['Disk', performance?.disk_percent],
                  ['API uptime', performance?.uptime_seconds != null ? `${Math.round(performance.uptime_seconds)}s` : null],
                ].map(([label, value]) => (
                  <div key={label} className="rounded border border-[#1E2230] bg-[#0A0C12] p-2">
                    <div className="text-[9px] uppercase text-muted">{label}</div>
                    <div className="font-mono text-zinc-200">{value == null ? 'unavailable' : String(value)}</div>
                  </div>
                ))}
              </div>
              <p className="text-[10px] text-muted mt-2">{performance?.note}</p>
              <div className="mt-3 max-h-40 overflow-auto font-mono text-[10px] text-zinc-400">
                {(performance?.counters ? Object.entries(performance.counters) : []).map(([key, value]) => (
                  <div key={key} className="flex justify-between gap-2"><span className="truncate">{key}</span><span>{value}</span></div>
                ))}
              </div>
            </Card>

            <Card className="xl:col-span-7 p-4">
              <div className="flex items-center gap-2 mb-2">
                <AlertTriangle className="w-4 h-4 text-amber-400" />
                <h2 className="text-sm font-semibold text-zinc-100">Health history</h2>
              </div>
              {data.history.length === 0 ? (
                <EmptyState title="No recorded health events">Warning-or-worse notifications appear here when they occur.</EmptyState>
              ) : (
                <ol className="space-y-1.5 max-h-64 overflow-y-auto text-[11px]">
                  {data.history.map((event) => (
                    <li key={event.id} className="flex gap-2">
                      <span className="w-24 shrink-0 font-mono text-[9px] text-muted">{timestamp(event.occurred_at).slice(5, 17)}</span>
                      <Badge variant={event.severity === 'critical' ? 'danger' : event.severity === 'error' ? 'danger' : 'warning'}>{event.severity}</Badge>
                      <span className="text-zinc-300 truncate" title={event.message}>{event.event} — {event.message}</span>
                    </li>
                  ))}
                </ol>
              )}
            </Card>
          </div>

          <div className="flex items-center gap-2 text-[10px] font-mono text-muted">
            <ShieldCheck className="w-3.5 h-3.5 text-emerald-400" />
            live authorised: {String(data.automation.live_authorised)} · trading mode: {data.trading_mode} · environment: {data.environment}
          </div>
        </>
      ) : null}
    </div>
  );
}

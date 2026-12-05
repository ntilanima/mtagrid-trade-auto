/**
 * Calendar and trading sessions.
 *
 * The backend has **no economic-events provider**, so this page shows no events: an invented
 * list of "sample" rows was worse than nothing, because a calendar that looks populated gets
 * read. What the platform does know is the session policy the risk gate applies — UTC session
 * windows, trading days, a daily window and the weekend block — and none of that was visible
 * anywhere in the console.
 *
 * The verdict comes from `/api/status.session`, computed by the same `session_allows()` the
 * gate calls, so the console cannot disagree with the engine about whether trading is allowed.
 */
import { Badge, Callout, Card, ErrorNote, SectionHeader } from '../components/ui.jsx';
import { timestamp } from '../lib/format.js';

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

export default function CalendarPage({ status, error, onRefresh }) {
  const session = status?.session || null;

  const enforced = Boolean(session?.enforced);
  const allowed = Boolean(session?.allowed);
  const tone = !session ? 'neutral' : !enforced ? 'warning' : allowed ? 'success' : 'danger';
  const label = !session ? 'UNKNOWN' : !enforced ? 'FILTER DISABLED' : allowed ? 'ALLOWED' : 'BLOCKED';

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Economic calendar"
        subtitle="No economic-events provider is configured, so this page shows no events. It reports the trading-session policy the risk gate applies, straight from /api/status."
        badge={<Badge variant="neutral">NO EVENT PROVIDER</Badge>}
      />

      <ErrorNote error={error} onRetry={onRefresh} />

      <Callout tone="warning" title="There is no events feed">
        The console used to list five rows marked &#34;sample placeholder&#34;. They were removed:
        a calendar that looks populated gets read, and those rows were never fetched or dated.
        Adding real events needs a provider (a calendar API with credentials) plus a store; until
        then this page reports only what the platform is sure of.
      </Callout>

      {!session ? (
        <Card className="p-4">
          <p className="text-xs text-muted">
            /api/status did not report a session policy, so nothing can be said about whether
            trading is currently allowed.
          </p>
        </Card>
      ) : (
        <>
          <Card className="p-4 space-y-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold">Session verdict</h2>
                <p className="text-[11px] text-muted">
                  Evaluated by the same function the risk gate calls, at{' '}
                  {session.weekday_name} {timestamp(session.now)}.
                </p>
              </div>
              <Badge variant={tone}>{label}</Badge>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
              <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted">Entry allowed now</div>
                <div className="mt-1">{allowed ? 'yes' : 'no'}</div>
              </div>
              <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted">Reason</div>
                <div className="mt-1 break-words">{session.reason}</div>
              </div>
              <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted">Weekend now</div>
                <div className="mt-1">{session.weekend_now ? 'yes' : 'no'}</div>
              </div>
              <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted">Next session open</div>
                <div className="mt-1">
                  {session.next_open ? timestamp(session.next_open) : enforced ? '—' : 'n/a — filter off'}
                </div>
              </div>
            </div>

            <p className={`text-[11px] ${enforced ? 'text-muted' : 'text-amber-200'}`}>{session.note}</p>
          </Card>

          <Card className="p-4 space-y-2">
            <h2 className="text-sm font-semibold">Sessions</h2>
            <p className="text-[11px] text-muted">
              UTC windows. A session being open does not permit an entry on its own — the filter
              only counts the ones enabled below.
            </p>
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left min-w-[420px]">
                <thead className="text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
                  <tr>
                    <th className="py-2 pr-3">Session</th>
                    <th className="py-2 px-2">UTC window</th>
                    <th className="py-2 px-2">Enabled</th>
                    <th className="py-2 pl-2 text-right">Open now</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#181C28] font-mono">
                  {(session.sessions || []).map((item) => (
                    <tr key={item.name}>
                      <td className="py-2 pr-3 font-sans font-semibold text-zinc-200">
                        {item.name.replace('_', ' ')}
                      </td>
                      <td className="py-2 px-2">{item.window}</td>
                      <td className="py-2 px-2">
                        <Badge variant={item.enabled ? 'neutral' : 'warning'}>
                          {item.enabled ? 'IN FILTER' : 'EXCLUDED'}
                        </Badge>
                      </td>
                      <td className="py-2 pl-2 text-right">
                        <Badge variant={item.open_now ? 'success' : 'neutral'}>
                          {item.open_now ? 'OPEN' : 'CLOSED'}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>

          <Card className="p-4 space-y-2">
            <h2 className="text-sm font-semibold">Policy in force</h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs font-mono">
              <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted">Filter enforced</div>
                <div className="mt-1">
                  <Badge variant={enforced ? 'success' : 'warning'}>{enforced ? 'YES' : 'NO'}</Badge>
                </div>
              </div>
              <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted">Block weekend entries</div>
                <div className="mt-1">
                  <Badge variant={session.block_weekend ? (enforced ? 'success' : 'warning') : 'neutral'}>
                    {session.block_weekend ? (enforced ? 'ON' : 'ON — NOT IN FORCE') : 'OFF'}
                  </Badge>
                </div>
              </div>
              <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted">Trading days</div>
                <div className="mt-1">
                  {(session.trading_days || []).map((day) => DAYS[day]).join(', ')}
                </div>
              </div>
              <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted">Daily window</div>
                <div className="mt-1">
                  {session.window?.start}–{session.window?.end} UTC
                </div>
              </div>
            </div>
            <p className="text-[11px] text-muted">
              These are settings, and this page cannot change them: open Settings → Trading
              sessions to edit the policy.
            </p>
          </Card>
        </>
      )}
    </div>
  );
}

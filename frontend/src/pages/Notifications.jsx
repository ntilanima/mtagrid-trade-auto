/**
 * Notifications: what the server actually emitted, and what it would send.
 *
 * This page used to offer a **browser-local inbox**: a button that appended a row to React
 * state, persisted nothing and sent nothing — while the backend had held a durable event log
 * all along (`/api/notifications/events`, 369 rows at the time of writing, each with severity,
 * category, account and a delivery record). The local list is gone: a log that exists in one
 * tab is worse than no log, because it looks like history.
 */
import { useState } from 'react';
import { BellRing, Send } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, Field, Loading, SectionHeader, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { timestamp } from '../lib/format.js';

const SEVERITY_TONE = { info: 'neutral', warning: 'warning', error: 'danger', critical: 'danger' };
const DELIVERY_TONE = { delivered: 'success', failed: 'danger', skipped: 'neutral', pending: 'warning' };

export default function Notifications({ status }) {
  const channel = status?.notifications || {};
  const [filters, setFilters] = useState({ severity: '', category: '', delivery_status: '', limit: 25 });
  const events = useApi(
    () => endpoints.notificationEvents(filters),
    [filters.severity, filters.category, filters.delivery_status, filters.limit],
    { pollMs: 30000 },
  );

  const [previewEvent, setPreviewEvent] = useState('risk_rejected');
  const [previewMessage, setPreviewMessage] = useState('Signal refused by the risk gate');
  const [preview, setPreview] = useState(null);
  const [previewError, setPreviewError] = useState(null);
  const [previewing, setPreviewing] = useState(false);

  const setFilter = (key, value) => setFilters((prev) => ({ ...prev, [key]: value }));

  const runPreview = async () => {
    setPreviewing(true);
    setPreviewError(null);
    try {
      setPreview(await endpoints.notificationPreview(previewEvent, previewMessage));
    } catch (err) {
      setPreviewError(err);
    } finally {
      setPreviewing(false);
    }
  };

  const rows = events.data?.events || [];
  const severities = events.data?.severities || ['info', 'warning', 'error', 'critical'];
  const categories = events.data?.categories || [];

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Notifications"
        subtitle="Monitoring events the server recorded, with how each delivery fared. There is no command channel: nothing here can open, close or resize anything."
        badge={<Badge variant="purple">MONITORING ONLY</Badge>}
      />

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-5 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold">Delivery channel</h2>
            <Badge variant={channel.enabled ? 'success' : 'neutral'}>{channel.enabled ? 'ENABLED' : 'DISABLED'}</Badge>
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs font-mono">
            {[
              ['Channel', channel.channel || 'none'],
              ['Monitoring only', String(channel.monitoring_only ?? true)],
              ['Sent', channel.sent ?? 0],
              ['Suppressed', channel.suppressed ?? 0],
              ['Failures', channel.failures ?? 0],
              ['Events defined', (channel.events || []).length],
            ].map(([label, value]) => (
              <div key={label} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-muted font-sans">{label}</div>
                <div className="mt-1">{value}</div>
              </div>
            ))}
          </div>
          <p className="text-[11px] text-muted">
            {channel.enabled
              ? 'A channel is configured; delivery is reported per event below.'
              : 'No channel is configured, so every event is recorded and delivery is skipped — the log is the audit trail, not the message.'}
          </p>
          <Callout tone="info" title="There is no command channel">
            Telegram is outbound only. A message cannot halt, release, resize or open anything; the switch lives in the
            API and requires an authenticated request.
          </Callout>
        </Card>

        <Card className="lg:col-span-7 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">Preview a message</h2>
            <Badge variant="neutral">NOTHING IS SENT</Badge>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <Field label="Event">
              <select
                value={previewEvent}
                onChange={(event) => setPreviewEvent(event.target.value)}
                className={inputClass}
              >
                {(channel.events || []).map((name) => (
                  <option key={name} value={name}>{name}</option>
                ))}
              </select>
            </Field>
            <Field label="Message">
              <input
                value={previewMessage}
                onChange={(event) => setPreviewMessage(event.target.value)}
                className={inputClass}
                placeholder="What the alert would say"
              />
            </Field>
          </div>
          <Button variant="secondary" onClick={runPreview} disabled={previewing || !previewMessage.trim()}>
            <Send className="w-3.5 h-3.5" /> {previewing ? 'Rendering…' : 'Render preview'}
          </Button>
          <ErrorNote error={previewError} />
          {preview ? (
            <pre className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230] text-[11px] whitespace-pre-wrap break-words text-zinc-200">
              {preview.text}
            </pre>
          ) : (
            <p className="text-[11px] text-muted">
              The preview renders the message exactly as the notifier would, using the same template — and sends nothing.
            </p>
          )}
        </Card>
      </div>

      <Card className="p-4 space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Recorded events</h2>
            <p className="text-[11px] text-muted">
              Newest first. A delivery that was skipped or failed is still here, with the reason —
              the log outlives the message.
            </p>
          </div>
          <Badge variant="neutral">{events.data?.count ?? rows.length} shown</Badge>
        </div>

        <div className="flex flex-wrap items-end gap-2">
          <label className="text-[11px] text-zinc-400">
            <span className="block mb-1">Severity</span>
            <select className={inputClass} value={filters.severity} onChange={(e) => setFilter('severity', e.target.value)}>
              <option value="">Any severity</option>
              {severities.map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </label>
          <label className="text-[11px] text-zinc-400">
            <span className="block mb-1">Category</span>
            <select className={inputClass} value={filters.category} onChange={(e) => setFilter('category', e.target.value)}>
              <option value="">Any category</option>
              {categories.map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </label>
          <label className="text-[11px] text-zinc-400">
            <span className="block mb-1">Delivery</span>
            <select className={inputClass} value={filters.delivery_status} onChange={(e) => setFilter('delivery_status', e.target.value)}>
              <option value="">Any delivery</option>
              <option value="delivered">Delivered</option>
              <option value="skipped">Skipped</option>
              <option value="failed">Failed</option>
            </select>
          </label>
          <label className="text-[11px] text-zinc-400">
            <span className="block mb-1">Window</span>
            <select className={inputClass} value={filters.limit} onChange={(e) => setFilter('limit', Number(e.target.value))}>
              <option value={25}>25 events</option>
              <option value={50}>50 events</option>
              <option value={100}>100 events</option>
            </select>
          </label>
        </div>

        <ErrorNote error={events.error} onRetry={events.refresh} />
        {events.loading && !events.data ? <Loading label="Reading the event log…" /> : null}

        <ul className="divide-y divide-[#181C28]">
          {rows.map((row) => (
            <li key={row.id} className="py-2 flex flex-col sm:flex-row sm:items-baseline gap-1 sm:gap-2">
              <span className="text-[10px] font-mono text-muted shrink-0 sm:w-[9.5rem]">
                {timestamp(row.occurred_at)}
              </span>
              <Badge variant={SEVERITY_TONE[row.severity] || 'neutral'} className="shrink-0">
                {String(row.severity || 'info').toUpperCase()}
              </Badge>
              <span className="text-[11px] font-mono text-zinc-400 shrink-0">{row.event}</span>
              <span className="text-[11px] text-zinc-300 min-w-0 break-words flex-1">{row.message}</span>
              <Badge variant={DELIVERY_TONE[row.delivery?.status] || 'neutral'} className="shrink-0">
                {String(row.delivery?.status || 'unknown').toUpperCase()}
              </Badge>
              {row.delivery?.error ? (
                <span className="text-[10px] font-mono text-rose-300 min-w-0 break-words">{row.delivery.error}</span>
              ) : null}
            </li>
          ))}
          {!rows.length && events.data ? (
            <li className="py-8 text-center text-xs text-muted">
              <BellRing className="w-5 h-5 mx-auto mb-1 text-muted" />
              No event matches this filter.
            </li>
          ) : null}
        </ul>
      </Card>
    </div>
  );
}

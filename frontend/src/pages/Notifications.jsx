/** Notifications: what the server can actually deliver, plus a local inbox. */
import { useState } from 'react';
import { BellRing, Send } from 'lucide-react';
import { Badge, Button, Callout, Card, SectionHeader } from '../components/ui.jsx';
import { timestamp } from '../lib/format.js';

export default function Notifications({ status, notify }) {
  const channel = status?.notifications || {};
  const [inbox, setInbox] = useState([]);

  const addLocal = () => {
    setInbox((prev) => [
      { id: Date.now(), title: 'Local console test', detail: 'Rendered in the browser only; no message was sent.', at: new Date().toISOString() },
      ...prev,
    ]);
    notify('Added a local test entry (nothing was sent)');
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Notifications"
        subtitle="The server emits monitoring events over Telegram when configured. This page never handles a bot token."
        badge={<Badge variant="purple">MONITORING ONLY</Badge>}
      />

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-7 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold">Delivery channel</h2>
            <Badge variant={channel.enabled ? 'success' : 'neutral'}>{channel.enabled ? 'ENABLED' : 'DISABLED'}</Badge>
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs font-mono">
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500 font-sans">Channel</div>
              <div className="mt-1">{channel.channel || 'none'}</div>
            </div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500 font-sans">Monitoring only</div>
              <div className="mt-1">{String(channel.monitoring_only ?? true)}</div>
            </div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500 font-sans">Sent</div>
              <div className="mt-1">{channel.sent ?? 0}</div>
            </div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500 font-sans">Failures</div>
              <div className="mt-1">{channel.failures ?? 0}</div>
            </div>
          </div>

          <div>
            <div className="text-[11px] uppercase tracking-wider text-zinc-400 mb-1.5">Events the server can emit</div>
            <div className="flex flex-wrap gap-1.5">
              {(channel.events || []).map((event) => (
                <Badge key={event} variant="neutral" className="font-mono">{event}</Badge>
              ))}
            </div>
          </div>

          <Callout tone="info" title="There is no command channel">
            Telegram is outbound only. A message cannot halt, release, resize or open anything; the switch lives in the
            API and requires an authenticated request.
          </Callout>
        </Card>

        <Card className="lg:col-span-5 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold">Local console inbox</h2>
            <Button variant="secondary" onClick={addLocal}>
              <Send className="w-3.5 h-3.5" /> Add test
            </Button>
          </div>
          <p className="text-[11px] text-zinc-500">
            Browser-only list for operator notes. It is not persisted and never sends anything.
          </p>
          <div className="space-y-2">
            {inbox.map((item) => (
              <div key={item.id} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230] text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold">{item.title}</span>
                  <span className="text-[10px] font-mono text-zinc-500">{timestamp(item.at)}</span>
                </div>
                <p className="text-zinc-400 mt-0.5">{item.detail}</p>
              </div>
            ))}
            {!inbox.length ? (
              <div className="py-6 text-center text-xs text-zinc-500">
                <BellRing className="w-5 h-5 mx-auto mb-1 text-zinc-600" />
                Nothing local yet.
              </div>
            ) : null}
          </div>
        </Card>
      </div>
    </div>
  );
}

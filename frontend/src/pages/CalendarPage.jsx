/**
 * Economic calendar.
 *
 * There is no calendar endpoint in the backend, so this page contains a clearly
 * labelled SAMPLE list. It is presentation scaffolding, not data.
 */
import { useState } from 'react';
import { Badge, Callout, Card, SectionHeader } from '../components/ui.jsx';

const SAMPLE_EVENTS = [
  { id: 1, date: 'Sample', time: '—', currency: 'GBP', event: 'UK Services PMI (sample placeholder)', importance: 'Medium' },
  { id: 2, date: 'Sample', time: '—', currency: 'EUR', event: 'Eurozone PPI (sample placeholder)', importance: 'Medium' },
  { id: 3, date: 'Sample', time: '—', currency: 'USD', event: 'Initial jobless claims (sample placeholder)', importance: 'High' },
  { id: 4, date: 'Sample', time: '—', currency: 'JPY', event: 'Household spending (sample placeholder)', importance: 'High' },
  { id: 5, date: 'Sample', time: '—', currency: 'USD', event: 'Non-farm payrolls (sample placeholder)', importance: 'High' },
];

export default function CalendarPage() {
  const [importance, setImportance] = useState('ALL');
  const rows = SAMPLE_EVENTS.filter((event) => (importance === 'ALL' ? true : event.importance === importance));

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Economic calendar"
        subtitle="Session awareness. The backend has no calendar provider yet, so every row here is a labelled placeholder."
        badge={<Badge variant="warning">SAMPLE DATA</Badge>}
      />

      <Callout tone="warning" title="Not market data">
        These entries are static placeholders shipped with the console. They are not fetched, not dated, and must not be
        used to time a trade. The backend models weekends only; public holidays appear as data gaps.
      </Callout>

      <Card className="p-3.5 flex flex-wrap gap-3 text-xs">
        <label className="flex items-center gap-2 text-zinc-300">
          Importance
          <select value={importance} onChange={(event) => setImportance(event.target.value)} className="bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2 py-1">
            {['ALL', 'High', 'Medium', 'Low'].map((item) => (
              <option key={item} value={item}>{item}</option>
            ))}
          </select>
        </label>
      </Card>

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
              <tr>
                <th className="py-3 px-3">Date</th>
                <th className="py-3 px-2">Currency</th>
                <th className="py-3 px-3">Event</th>
                <th className="py-3 px-3 text-right">Impact</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#181C28]">
              {rows.map((event) => (
                <tr key={event.id}>
                  <td className="py-2.5 px-3 font-mono text-zinc-400">{event.date}</td>
                  <td className="py-2.5 px-2 font-mono font-semibold text-violet-300">{event.currency}</td>
                  <td className="py-2.5 px-3 text-zinc-200">{event.event}</td>
                  <td className="py-2.5 px-3 text-right">
                    <Badge variant={event.importance === 'High' ? 'danger' : event.importance === 'Medium' ? 'warning' : 'neutral'}>
                      {event.importance}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

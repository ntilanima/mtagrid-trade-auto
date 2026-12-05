/**
 * Where do the numbers on this page come from?
 *
 * Four sources, one axis:
 *
 *  - **shared** — the stored series every scope without its own subscription reads;
 *  - **cTrader** — bars through a cTrader account's session;
 *  - **MT5** — bars through an MT5 account's session;
 *  - **paper** — the ledger fills against the shared series, so these are those bars.
 *
 * Demo and live are listed once per broker, not once per scope: they share a venue, so
 * a separate "cTrader live" row would promise a distinction the feed does not make —
 * and live is refused by policy here anyway. Choosing a broker reads through the
 * account registered for it, which is the demo account on this deployment.
 *
 * The shared *provider* is a deployment setting and lives in Settings → Market data;
 * this dialog only reports it.
 */
import { useState } from 'react';
import { Cable, Settings2 } from 'lucide-react';
import { Badge, Button, Modal } from './ui.jsx';

export default function MarketDataSource({ provider, sources = [], selected, onSelect, onOpenSettings }) {
  const [open, setOpen] = useState(false);
  const active = sources.find((item) => item.key === selected) || sources[0] || null;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[11px] font-mono bg-[#0B0D12] hover:bg-[#12151E] border border-[#1E2230] text-zinc-300"
        title="Which bars the numbers on this page come from."
      >
        <Cable className="w-3 h-3 text-violet-300" />
        {active ? active.name : 'unknown source'}
        <span className="text-muted">· change</span>
      </button>

      <Modal open={open} title="Where should these numbers come from?" onClose={() => setOpen(false)}>
        <div className="space-y-3 text-xs">
          <div className="space-y-1">
            {sources.map((item) => {
              const isSelected = item.key === selected;
              return (
                <button
                  key={item.key}
                  type="button"
                  disabled={!item.available}
                  onClick={() => {
                    if (!item.available) return;
                    onSelect?.(item.key);
                    setOpen(false);
                  }}
                  className={`w-full text-left flex items-start gap-2 p-2.5 rounded-lg border ${
                    isSelected
                      ? 'border-violet-500/50 bg-violet-500/10'
                      : item.available
                        ? 'border-[#1E2230] bg-[#0B0D12] hover:bg-[#12151E]'
                        : 'border-[#1E2230] bg-[#0B0D12] opacity-60'
                  }`}
                >
                  <span className="font-mono text-zinc-300">
                    {isSelected ? '●' : item.available ? '○' : '·'}
                  </span>
                  <span>
                    <span className="text-zinc-200">{item.name}</span>
                    <span className="block text-[11px] text-muted">{item.note}</span>
                    {!item.available && item.short ? (
                      <span className="block text-[11px] text-amber-300/90 mt-0.5">{item.short}</span>
                    ) : null}
                  </span>
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[#1E2230]">
            <span className="text-[11px] text-muted">
              Shared provider is{' '}
              <Badge variant="neutral" className="font-mono">
                {provider || 'unknown'}
              </Badge>
            </span>
            {onOpenSettings ? (
              <Button variant="ghost" onClick={onOpenSettings}>
                <Settings2 className="w-3.5 h-3.5" /> Settings → Market data
              </Button>
            ) : null}
          </div>
        </div>
      </Modal>
    </>
  );
}

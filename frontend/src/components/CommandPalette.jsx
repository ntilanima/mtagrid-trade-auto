/**
 * Jump-to-page palette (⌘/Ctrl + K).
 *
 * It can only **navigate**. There is deliberately no command for "place",
 * "close", "halt", "release" or "connect": a keyboard accelerator that changes
 * trading state would be a control surface nobody audited, and every one of
 * those actions already lives behind the server's own `controls` flags on its
 * own page, with its own confirmation. A palette that cannot widen an
 * authorisation is safe to make fast.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { CornerDownLeft, Search } from 'lucide-react';
import { Badge } from './ui.jsx';

export default function CommandPalette({ open, items = [], current, onClose, onNavigate }) {
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const inputRef = useRef(null);
  const panelRef = useRef(null);
  const restoreRef = useRef(null);
  const optionRefs = useRef([]);

  //: Every open starts from an empty query: a palette that remembers the last
  //: search shows a filtered list the operator did not ask for this time.
  useEffect(() => {
    if (!open) return;
    setQuery('');
    setActive(0);
  }, [open]);

  const results = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return items;
    return items.filter(
      (item) =>
        item.label.toLowerCase().includes(needle) ||
        item.id.includes(needle) ||
        String(item.group || '').toLowerCase().includes(needle)
    );
  }, [items, query]);

  const groups = useMemo(() => {
    const order = [];
    const byGroup = new Map();
    results.forEach((item, index) => {
      const key = item.group || 'OTHER';
      if (!byGroup.has(key)) {
        byGroup.set(key, []);
        order.push(key);
      }
      byGroup.get(key).push({ item, index });
    });
    return order.map((key) => ({ group: key, entries: byGroup.get(key) }));
  }, [results]);

  //: Opening moves focus into the dialog and locks the page behind it; closing
  //: hands focus back to whatever had it. Escape closes, Tab cannot leave.
  useEffect(() => {
    if (!open) return undefined;
    restoreRef.current = document.activeElement;
    inputRef.current?.focus();
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose?.();
        return;
      }
      if (event.key !== 'Tab' || !panelRef.current) return;
      const focusable = panelRef.current.querySelectorAll(
        'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
      );
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.body.style.overflow = previousOverflow;
      if (restoreRef.current && typeof restoreRef.current.focus === 'function') {
        restoreRef.current.focus();
      }
    };
  }, [open, onClose]);

  //: Keep the highlighted row visible when the list is longer than the panel.
  useEffect(() => {
    optionRefs.current[active]?.scrollIntoView({ block: 'nearest' });
  }, [active]);

  if (!open) return null;

  const choose = (item) => {
    if (!item) return;
    onNavigate?.(item.id);
    onClose?.();
  };

  const onInputKeyDown = (event) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActive((index) => (results.length ? (index + 1) % results.length : 0));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActive((index) => (results.length ? (index - 1 + results.length) % results.length : 0));
    } else if (event.key === 'Home') {
      event.preventDefault();
      setActive(0);
    } else if (event.key === 'End') {
      event.preventDefault();
      setActive(Math.max(0, results.length - 1));
    } else if (event.key === 'Enter') {
      event.preventDefault();
      choose(results[active]);
    }
  };

  const activeItem = results[active];

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/70 backdrop-blur-sm p-4 pt-[12vh]"
      onClick={() => onClose?.()}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label="Jump to a page"
        onClick={(event) => event.stopPropagation()}
        className="w-full max-w-lg bg-[#11131A] border border-[#262B3D] rounded-xl shadow-2xl overflow-hidden"
      >
        <div className="flex items-center gap-2.5 px-3.5 py-2.5 border-b border-[#1E2230]">
          <Search className="w-4 h-4 text-violet-400 shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setActive(0);
            }}
            onKeyDown={onInputKeyDown}
            placeholder="Jump to a page…"
            className="w-full bg-transparent text-xs text-zinc-100 placeholder:text-muted focus:outline-none"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-list"
            aria-autocomplete="list"
            aria-activedescendant={activeItem ? `palette-option-${activeItem.id}` : undefined}
          />
          <kbd className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#0B0D12] border border-[#252A3C] text-muted shrink-0">
            esc
          </kbd>
        </div>

        <ul
          id="palette-list"
          role="listbox"
          aria-label="Console pages"
          className="max-h-[52vh] overflow-y-auto p-1.5"
        >
          {results.length ? (
            groups.map(({ group, entries }) => (
              <li key={group} role="presentation">
                <div className="px-2.5 pt-2 pb-1 text-[10px] font-mono uppercase tracking-widest text-muted">
                  {group}
                </div>
                <ul role="presentation">
                  {entries.map(({ item, index }) => {
                    const Icon = item.icon;
                    const isActive = index === active;
                    return (
                      <li key={item.id} role="presentation">
                        <button
                          ref={(node) => {
                            optionRefs.current[index] = node;
                          }}
                          id={`palette-option-${item.id}`}
                          type="button"
                          role="option"
                          aria-selected={isActive}
                          onMouseEnter={() => setActive(index)}
                          onClick={() => choose(item)}
                          className={`w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg text-xs text-left ${
                            isActive ? 'bg-violet-600/20 text-violet-100' : 'text-zinc-300 hover:bg-[#151822]'
                          }`}
                        >
                          <span className="flex items-center gap-2.5 min-w-0">
                            <Icon
                              className={`w-3.5 h-3.5 shrink-0 ${isActive ? 'text-violet-300' : 'text-zinc-400'}`}
                            />
                            <span className="truncate">{item.label}</span>
                          </span>
                          <span className="flex items-center gap-1.5 shrink-0">
                            {current === item.id ? <Badge variant="neutral">current</Badge> : null}
                            {isActive ? <CornerDownLeft className="w-3 h-3 text-violet-300" /> : null}
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </li>
            ))
          ) : (
            <li role="presentation" className="px-3 py-6 text-center text-xs text-muted">
              No page matches “{query.trim()}”.
            </li>
          )}
        </ul>

        <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2 border-t border-[#1E2230] text-[10px] font-mono text-muted">
          <span>↑ ↓ to move · ↵ to open</span>
          {/* Stated, not implied: the palette navigates and does nothing else. */}
          <span>navigation only — no trading action is reachable from here</span>
        </div>
      </div>
    </div>
  );
}

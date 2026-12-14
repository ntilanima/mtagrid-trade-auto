/** Shared presentation primitives (no business logic, no data fetching). */
import { useEffect, useRef } from 'react';
import { AlertTriangle, CheckCircle2, Info, Lock, X } from 'lucide-react';

export function Card({ children, className = '', ...rest }) {
  return (
    <div
      className={`bg-[#11131A] border border-[#1E2230] rounded-xl shadow-sm ${className}`}
      {...rest}
    >
      {children}
    </div>
  );
}

const BADGE_STYLES = {
  neutral: 'bg-zinc-800/80 text-zinc-300 border-zinc-700/70',
  purple: 'bg-violet-500/15 text-violet-300 border-violet-500/30',
  success: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  danger: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  warning: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
};

export function Badge({ children, variant = 'neutral', className = '', ...rest }) {
  return (
    <span
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium border ${
        BADGE_STYLES[variant] || BADGE_STYLES.neutral
      } ${className}`}
      {...rest}
    >
      {children}
    </span>
  );
}

const LIVE_STYLES = {
  live: { variant: 'success', label: 'LIVE' },
  connecting: { variant: 'warning', label: 'CONNECTING' },
  offline: { variant: 'warning', label: 'POLLING' },
  'auth-required': { variant: 'danger', label: 'SIGN IN' },
  refused: { variant: 'danger', label: 'BLOCKED' },
  idle: { variant: 'neutral', label: 'IDLE' },
};

/** Connection state for the read-only live operations socket. */
export function LiveBadge({ state }) {
  const style = LIVE_STYLES[state] || LIVE_STYLES.idle;
  return (
    <Badge variant={style.variant} title="Live operations channel">
      {style.label}
    </Badge>
  );
}

export function SectionHeader({ title, subtitle, right, badge }) {
  return (
    <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3 pb-4 border-b border-[#1E2230]">
      <div>
        <div className="flex items-center gap-2.5 flex-wrap">
          <h1 className="text-lg sm:text-xl font-semibold tracking-tight text-zinc-100">{title}</h1>
          {badge ?? <Badge variant="purple">SERVER-VERIFIED CONTROLS</Badge>}
        </div>
        {subtitle ? <p className="text-xs sm:text-sm text-zinc-400 mt-0.5 max-w-3xl">{subtitle}</p> : null}
      </div>
      {right ? <div className="flex items-center gap-2 flex-wrap">{right}</div> : null}
    </div>
  );
}

export function StatTile({ label, value, sub, tone = 'neutral', mono = true, title, source }) {
  const toneClass = {
    positive: 'text-emerald-400',
    negative: 'text-rose-400',
    warning: 'text-amber-400',
    accent: 'text-violet-400',
    neutral: 'text-zinc-100',
  }[tone];
  //: A paired value ("1.08227 / 1.08275") is twice as wide as a single number. At
  //: one fixed size it wrapped mid-value in a six-column grid, which reads as two
  //: unrelated numbers rather than one comparison — so long values drop a step at
  //: every width. Measured: 17 characters of mono text needs ~143 px, and a tile in
  //: the 6-column layout offers ~155 px of inner width.
  const dense = String(value ?? '').length > 12;
  const valueSize = dense ? 'text-sm' : 'text-base sm:text-lg';
  return (
    <div className="bg-[#0D0F15] border border-[#1B1F2C] rounded-lg p-3.5" title={title}>
      <div className="flex items-start justify-between gap-2">
        <div className="text-[11px] uppercase tracking-wider text-zinc-400 font-medium">{label}</div>
        {/*: Where the number came from. A tile that says ``SERVER RULE`` cannot be
            read as a measurement, and a ``SIMULATED`` tile cannot be mistaken for
            broker money — the label travels with the figure instead of living in a
            footnote the reader may never reach (Article 4.2). */}
        {source ? (
          <span
            className="text-[9px] font-mono uppercase tracking-wide text-muted border border-[#242938] rounded px-1 py-0.5 shrink-0"
            title={`Source: ${source}`}
          >
            {source}
          </span>
        ) : null}
      </div>
      <div className={`${valueSize} font-semibold mt-1 ${toneClass} ${mono ? 'font-mono tabular' : ''}`}>
        {value}
      </div>
      {sub ? <div className="text-[11px] text-muted mt-0.5 font-mono tabular">{sub}</div> : null}
    </div>
  );
}

/**
 * One utilisation bar: how much of a server-enforced cap is in use.
 *
 * An unknown reading is drawn as unknown. A missing cap or a missing
 * consumption is **not** 0%: an empty bar would claim "nothing used" about a
 * figure the payload did not report (CONSTITUTION Article 4.2 — unknown is a
 * state, never zero).
 */
export function UsageBar({ label, used, limit, format = (value) => String(value), note, source }) {
  const usedNumber = Number(used);
  const limitNumber = Number(limit);
  const known =
    used !== null &&
    used !== undefined &&
    limit !== null &&
    limit !== undefined &&
    Number.isFinite(usedNumber) &&
    Number.isFinite(limitNumber) &&
    limitNumber > 0;
  const ratio = known ? (Math.max(0, usedNumber) / limitNumber) * 100 : null;
  const pctUsed = ratio === null ? null : Math.min(100, ratio);
  const level = pctUsed === null ? 'neutral' : pctUsed >= 95 ? 'danger' : pctUsed >= 80 ? 'warning' : 'success';
  const bar = {
    success: 'bg-emerald-500',
    warning: 'bg-amber-400',
    danger: 'bg-rose-500',
    neutral: 'bg-zinc-600',
  }[level];
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-baseline justify-between gap-2 text-[11px]">
        <span className="flex items-center gap-1.5 text-zinc-300">
          {label}
          {source ? <span className="text-[9px] font-mono uppercase tracking-wide text-muted">{source}</span> : null}
        </span>
        <span className="font-mono text-zinc-400">
          {known ? (
            <>
              <strong className="text-zinc-200">{format(usedNumber)}</strong> / {format(limitNumber)}
            </>
          ) : (
            'unknown'
          )}
          {pctUsed !== null ? <span className="text-muted"> · {pctUsed.toFixed(0)}%</span> : null}
        </span>
      </div>
      <div
        className="h-2 rounded-full bg-[#0B0D12] border border-[#1E2230] overflow-hidden"
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pctUsed === null ? undefined : Math.round(pctUsed)}
        aria-valuetext={pctUsed === null ? 'unknown' : `${Math.round(pctUsed)} percent of ${label}`}
      >
        <div
          className={`h-full ${bar}`}
          style={{ width: `${pctUsed === null ? 0 : Math.max(1, pctUsed)}%` }}
        />
      </div>
      {note ? <div className="text-[10px] text-muted">{note}</div> : null}
    </div>
  );
}

export function Field({ label, hint, children }) {
  return (
    <label className="block text-xs">
      <span className="block text-zinc-400 mb-1">{label}</span>
      {children}
      {hint ? <span className="block text-[11px] text-muted mt-1">{hint}</span> : null}
    </label>
  );
}

export const inputClass =
  'w-full bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2.5 py-1.5 text-zinc-100 text-xs focus:border-violet-500/60';

export function Button({ children, variant = 'primary', className = '', ...rest }) {
  const styles = {
    primary: 'bg-violet-600 hover:bg-violet-500 text-white',
    secondary: 'bg-[#181B26] hover:bg-[#222636] text-zinc-200 border border-[#2A2F42]',
    danger: 'bg-rose-600 hover:bg-rose-500 text-white',
    success: 'bg-emerald-600 hover:bg-emerald-500 text-white',
    ghost: 'bg-transparent hover:bg-[#181B26] text-zinc-300 border border-transparent',
  }[variant];
  return (
    <button
      type="button"
      className={`px-3 py-1.5 rounded-lg text-xs font-medium transition disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center gap-1.5 ${styles} ${className}`}
      {...rest}
    >
      {children}
    </button>
  );
}

export function Callout({ tone = 'info', title, children }) {
  const map = {
    info: { cls: 'border-sky-500/30 bg-sky-500/10 text-sky-200', Icon: Info },
    warning: { cls: 'border-amber-500/30 bg-amber-500/10 text-amber-200', Icon: AlertTriangle },
    danger: { cls: 'border-rose-500/30 bg-rose-500/10 text-rose-200', Icon: AlertTriangle },
    success: { cls: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200', Icon: CheckCircle2 },
    locked: { cls: 'border-violet-500/30 bg-violet-500/10 text-violet-200', Icon: Lock },
  }[tone];
  const Icon = map.Icon;
  return (
    <div className={`p-3 rounded-lg border text-[11px] leading-relaxed ${map.cls}`}>
      <div className="flex items-start gap-2">
        <Icon className="w-4 h-4 shrink-0 mt-0.5" />
        <div>
          {title ? <div className="font-semibold text-xs">{title}</div> : null}
          <div className={title ? 'mt-0.5 opacity-90' : 'opacity-90'}>{children}</div>
        </div>
      </div>
    </div>
  );
}

export function EmptyState({ title, children }) {
  return (
    <div className="py-8 px-4 text-center text-xs text-muted">
      <div className="font-semibold text-zinc-300 mb-1">{title}</div>
      {children}
    </div>
  );
}

export function Loading({ label = 'Loading from the server…' }) {
  return <div className="py-10 text-center text-xs text-muted">{label}</div>;
}

export function ErrorNote({ error, onRetry }) {
  if (!error) return null;
  return (
    <div className="p-3 rounded-lg border border-rose-500/30 bg-rose-500/10 text-[11px] text-rose-200 flex items-start justify-between gap-3">
      <span>{error.message || String(error)}</span>
      {onRetry ? (
        <button type="button" onClick={onRetry} className="underline shrink-0">
          Retry
        </button>
      ) : null}
    </div>
  );
}

/**
 * Keyboard and focus behaviour shared by every covering dialog.
 *
 * A dialog that covers the page is modal: it must say so, take focus while it
 * is open, keep Tab inside it, close on Escape and hand focus back. ``Drawer``
 * already did this by hand; ``Modal`` and ``ConfirmDialog`` did not, so a
 * keyboard user could tab into the page behind a blocking prompt.
 */
function useDialogFocus(open, onClose) {
  const panelRef = useRef(null);
  const restoreRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    restoreRef.current = document.activeElement;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const panel = panelRef.current;
    const focusable = () =>
      panel
        ? panel.querySelectorAll(
            'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
          )
        : [];
    const first = focusable()[0];
    (first || panel)?.focus?.();
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose?.();
        return;
      }
      if (event.key !== 'Tab' || !panel) return;
      const nodes = focusable();
      if (!nodes.length) return;
      const head = nodes[0];
      const tail = nodes[nodes.length - 1];
      if (event.shiftKey && document.activeElement === head) {
        event.preventDefault();
        tail.focus();
      } else if (!event.shiftKey && document.activeElement === tail) {
        event.preventDefault();
        head.focus();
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

  return panelRef;
}

export function ConfirmDialog({ open, title, message, confirmLabel, danger, onConfirm, onCancel }) {
  const panelRef = useDialogFocus(open, onCancel);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4">
      <div
        ref={panelRef}
        role="alertdialog"
        aria-modal="true"
        aria-label={typeof title === 'string' ? title : 'Confirm'}
        tabIndex={-1}
        className="w-full max-w-md bg-[#12151E] border border-[#262B3D] rounded-xl p-5 shadow-2xl space-y-4"
      >
        <div className="flex items-start gap-3">
          <div className={`p-2 rounded-lg ${danger ? 'bg-rose-500/15 text-rose-400' : 'bg-violet-500/15 text-violet-400'}`}>
            <AlertTriangle className="w-5 h-5" />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-zinc-100">{title}</h3>
            <p className="text-xs text-zinc-400 mt-1 leading-relaxed">{message}</p>
          </div>
        </div>
        <div className="flex justify-end gap-2 pt-2 border-t border-[#1E2230]">
          <Button variant="secondary" onClick={onCancel}>
            Cancel
          </Button>
          <Button variant={danger ? 'danger' : 'primary'} onClick={onConfirm}>
            {confirmLabel || 'Confirm'}
          </Button>
        </div>
      </div>
    </div>
  );
}

export function Modal({ open, title, onClose, children, wide = false }) {
  const panelRef = useDialogFocus(open, onClose);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={typeof title === 'string' ? title : 'Dialog'}
        tabIndex={-1}
        className={`w-full ${wide ? 'max-w-2xl' : 'max-w-md'} max-h-[85vh] flex flex-col bg-[#11131A] border border-[#262B3D] rounded-xl shadow-2xl overflow-hidden`}
      >
        <div className="flex items-center justify-between px-4 py-3 border-b border-[#1E2230]">
          <span className="text-xs font-semibold text-zinc-200">{title}</span>
          <button type="button" onClick={onClose} className="text-zinc-400 hover:text-zinc-200" aria-label="Close">
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="p-4 overflow-y-auto text-xs text-zinc-300">{children}</div>
      </div>
    </div>
  );
}

/**
 * A right-hand detail sheet.
 *
 * Same contract as ``Modal`` — it covers the page, so it must say so, trap
 * focus, close on Escape and hand focus back — but it does not hide the list
 * behind it: the operator keeps the row in view while reading the record. The
 * page behind must not scroll at the same time, or a phone moves both under one
 * finger.
 */
export function Drawer({ open, title, subtitle, badge, onClose, children, footer, width = 'max-w-md' }) {
  const panelRef = useRef(null);
  const closeRef = useRef(null);
  const restoreRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    restoreRef.current = document.activeElement;
    closeRef.current?.focus();
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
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
      //: Focus goes back to the row that opened the sheet, not to the page top.
      if (restoreRef.current && typeof restoreRef.current.focus === 'function') {
        restoreRef.current.focus();
      }
    };
  }, [open, onClose]);

  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/70 backdrop-blur-sm" onClick={() => onClose?.()}>
      <aside
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={typeof title === 'string' ? title : 'Details'}
        onClick={(event) => event.stopPropagation()}
        className={`w-full ${width} h-full bg-[#11131A] border-l border-[#262B3D] shadow-2xl flex flex-col`}
      >
        <div className="flex items-start justify-between gap-3 px-4 py-3 border-b border-[#1E2230]">
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-sm font-semibold text-zinc-100 truncate">{title}</span>
              {badge}
            </div>
            {subtitle ? <div className="text-[11px] text-muted mt-0.5">{subtitle}</div> : null}
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={() => onClose?.()}
            className="text-zinc-400 hover:text-zinc-200 shrink-0"
            aria-label="Close details"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-4 py-3 text-xs text-zinc-300 space-y-3">{children}</div>
        {footer ? (
          <div className="px-4 py-3 border-t border-[#1E2230] flex flex-wrap items-center gap-2">{footer}</div>
        ) : null}
      </aside>
    </div>
  );
}


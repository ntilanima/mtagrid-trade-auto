/** Shared presentation primitives (no business logic, no data fetching). */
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

export function StatTile({ label, value, sub, tone = 'neutral', mono = true, title }) {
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
      <div className="text-[11px] uppercase tracking-wider text-zinc-400 font-medium">{label}</div>
      <div className={`${valueSize} font-semibold mt-1 ${toneClass} ${mono ? 'font-mono tabular' : ''}`}>
        {value}
      </div>
      {sub ? <div className="text-[11px] text-muted mt-0.5 font-mono tabular">{sub}</div> : null}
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

export function ConfirmDialog({ open, title, message, confirmLabel, danger, onConfirm, onCancel }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4">
      <div className="w-full max-w-md bg-[#12151E] border border-[#262B3D] rounded-xl p-5 shadow-2xl space-y-4">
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
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
      <div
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

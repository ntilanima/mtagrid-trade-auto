/** One settings input, rendered from the backend's field metadata. */
import { AlertTriangle, RotateCcw } from 'lucide-react';

const control =
  'w-full bg-[#0B0D12] border border-[#252A3C] rounded-lg px-2.5 py-1.5 text-xs text-zinc-100 focus:border-violet-500/60';

export default function Field({ field, value, onChange, error, disabled = false }) {
  const invalid = Boolean(error);
  const ring = invalid ? 'border-rose-500/60' : '';

  const renderControl = () => {
    switch (field.kind) {
      case 'boolean':
        return (
          <button
            type="button"
            role="switch"
            aria-checked={Boolean(value)}
            disabled={disabled}
            onClick={() => onChange(!value)}
            className={`relative inline-flex h-5 w-9 items-center rounded-full transition ${
              value ? 'bg-violet-600' : 'bg-[#2A2F42]'
            } ${disabled ? 'opacity-50' : ''}`}
          >
            <span
              className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white transition ${
                value ? 'translate-x-4.5 ml-0.5' : 'translate-x-0.5'
              }`}
              style={{ transform: value ? 'translateX(18px)' : 'translateX(2px)' }}
            />
          </button>
        );
      case 'select':
        return (
          <select
            value={value ?? ''}
            disabled={disabled}
            onChange={(event) => onChange(event.target.value)}
            className={`${control} ${ring}`}
          >
            {(field.options || []).map((option) => (
              <option key={option} value={option}>
                {String(option).replace(/_/g, ' ')}
              </option>
            ))}
          </select>
        );
      case 'time':
        return (
          <input
            type="time"
            value={value ?? '00:00'}
            disabled={disabled}
            onChange={(event) => onChange(event.target.value)}
            className={`${control} font-mono ${ring}`}
          />
        );
      case 'list':
        return field.options?.length ? (
          <div className="flex flex-wrap gap-1.5">
            {field.options.map((option) => {
              const selected = (value || []).includes(option);
              return (
                <button
                  key={option}
                  type="button"
                  disabled={disabled}
                  onClick={() => {
                    const current = new Set(value || []);
                    if (current.has(option)) current.delete(option);
                    else current.add(option);
                    onChange([...current]);
                  }}
                  className={`px-2 py-1 rounded-md text-[11px] border ${
                    selected
                      ? 'bg-violet-500/20 text-violet-200 border-violet-500/40'
                      : 'bg-[#0B0D12] text-zinc-400 border-[#1E2230]'
                  }`}
                >
                  {String(option).replace(/_/g, ' ')}
                </button>
              );
            })}
          </div>
        ) : (
          <input
            type="text"
            disabled={disabled}
            value={(value || []).join(', ')}
            onChange={(event) =>
              onChange(
                event.target.value
                  .split(',')
                  .map((item) => item.trim())
                  .filter(Boolean)
              )
            }
            className={`${control} font-mono ${ring}`}
          />
        );
      case 'number':
        return (
          <div className="flex items-center gap-2">
            <input
              type="number"
              value={value ?? ''}
              min={field.min ?? undefined}
              max={field.max ?? undefined}
              step={field.step ?? 'any'}
              disabled={disabled}
              onChange={(event) =>
                onChange(event.target.value === '' ? '' : Number(event.target.value))
              }
              className={`${control} font-mono ${ring}`}
            />
            {field.unit ? <span className="text-[11px] text-zinc-500 shrink-0">{field.unit}</span> : null}
          </div>
        );
      default:
        return (
          <input
            type="text"
            value={value ?? ''}
            disabled={disabled}
            onChange={(event) => onChange(event.target.value)}
            className={`${control} ${ring}`}
          />
        );
    }
  };

  return (
    <div className="p-3 rounded-lg bg-[#0D0F15] border border-[#1B1F2C] space-y-1.5">
      <div className="flex items-start justify-between gap-2">
        <label className="text-xs font-medium text-zinc-200">{field.label}</label>
        <span className="flex items-center gap-1 shrink-0">
          {field.requires_restart ? (
            <span className="text-[9px] uppercase tracking-wide px-1.5 py-0.5 rounded border border-amber-500/30 bg-amber-500/10 text-amber-300">
              restart
            </span>
          ) : null}
          {field.requires_reconnect ? (
            <span className="text-[9px] uppercase tracking-wide px-1.5 py-0.5 rounded border border-sky-500/30 bg-sky-500/10 text-sky-300">
              reconnect
            </span>
          ) : null}
        </span>
      </div>
      <div data-setting={field.key}>{renderControl()}</div>
      {field.help ? <p className="text-[11px] text-zinc-500 leading-snug">{field.help}</p> : null}
      {field.kind === 'number' && (field.min != null || field.max != null) ? (
        <p className="text-[10px] text-zinc-600 font-mono">
          allowed {field.min ?? '−∞'} … {field.max ?? '+∞'}
        </p>
      ) : null}
      {invalid ? (
        <p className="text-[11px] text-rose-300 flex items-start gap-1">
          <AlertTriangle className="w-3 h-3 mt-0.5 shrink-0" /> {error}
        </p>
      ) : null}
    </div>
  );
}

export function ResetHint({ onReset, disabled }) {
  return (
    <button
      type="button"
      onClick={onReset}
      disabled={disabled}
      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#181B26] hover:bg-[#222636] text-zinc-300 border border-[#2A2F42] text-xs disabled:opacity-50"
    >
      <RotateCcw className="w-3.5 h-3.5" /> Restore defaults
    </button>
  );
}

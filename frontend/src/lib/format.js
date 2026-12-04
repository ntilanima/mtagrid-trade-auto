/** Formatting helpers shared by every page. */

export function money(value, currency = 'USD', digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency,
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(Number(value));
}

export function signedMoney(value, currency = 'USD') {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  const formatted = money(Math.abs(Number(value)), currency);
  return `${Number(value) >= 0 ? '+' : '−'}${formatted}`;
}

export function pct(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return `${Number(value).toFixed(digits)}%`;
}

export function number(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return Number(value).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function price(value, digits = 5) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return Number(value).toFixed(digits);
}

export function timestamp(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('en-GB', {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    timeZone: 'UTC',
    timeZoneName: 'short',
  });
}

export function shortTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' });
}

export function relativeAge(minutes) {
  if (minutes === null || minutes === undefined) return 'unknown';
  const value = Number(minutes);
  if (value < 1) return '< 1 min';
  if (value < 90) return `${Math.round(value)} min`;
  if (value < 60 * 48) return `${(value / 60).toFixed(1)} h`;
  return `${(value / 1440).toFixed(1)} d`;
}

export function titleCase(value) {
  return String(value || '')
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function toneForNumber(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return 'neutral';
  return Number(value) > 0 ? 'positive' : Number(value) < 0 ? 'negative' : 'neutral';
}

/**
 * A performance ratio is undefined before there are trades.
 *
 * ``compute_metrics`` answers ``0.0`` for win rate and drawdown on an empty
 * trade list, which is arithmetically defensible and operationally a lie:
 * ``0.00%`` reads as a measured result, while ``profit_factor`` next to it
 * correctly says ``—``. This returns ``null`` so every caller renders the same
 * em dash and can explain why.
 */
export function ratioMetric(value, totalTrades) {
  if (!totalTrades) return null;
  if (value === null || value === undefined || Number.isNaN(Number(value))) return null;
  return Number(value);
}

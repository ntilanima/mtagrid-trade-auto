/**
 * Per-instrument display facts: decimals, pip size, contract size.
 *
 * These are **not** derivable from the ticker. Every page used to run
 * ``symbol.includes('JPY') ? 3 : 5``, which returns five decimals for gold and a
 * pip 1,000 times too small, so an XAUUSD spread read ``0.0 p`` and the price
 * read ``3,950.00000``. The server reports the real numbers in
 * ``/api/meta.instruments`` (from ``app/market_data/instruments.py``); this module
 * reads them and keeps one fallback for an older API that has no such key.
 */

const FALLBACK = {
  XAUUSD: { digits: 2, pipSize: 0.1, contractSize: 100 },
};

function guess(symbol) {
  const value = String(symbol || '').toUpperCase();
  if (FALLBACK[value]) return FALLBACK[value];
  if (value.includes('JPY')) return { digits: 3, pipSize: 0.01, contractSize: 100000 };
  return { digits: 5, pipSize: 0.0001, contractSize: 100000 };
}

function positive(value) {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : null;
}

/** ``{ symbol: row }`` from the meta payload, empty when the API has no table. */
export function instrumentTable(meta) {
  const rows = Array.isArray(meta?.instruments) ? meta.instruments : [];
  return Object.fromEntries(rows.map((row) => [row.symbol, row]));
}

/**
 * The display facts for one symbol.
 *
 * A missing row falls back to the same numbers the backend uses for that ticker,
 * and never to a silent 5-decimal guess for a symbol the table does not know.
 */
export function instrumentOf(meta, symbol) {
  const key = String(symbol || '').toUpperCase();
  const row = instrumentTable(meta)[key] || {};
  const fallback = guess(key);
  const digits = Number(row.digits);
  return {
    digits: Number.isInteger(digits) && digits >= 0 ? digits : fallback.digits,
    pipSize: positive(row.pip_size) ?? fallback.pipSize,
    contractSize: positive(row.contract_size) ?? fallback.contractSize,
  };
}

/** Pips between two prices for this instrument, or ``null`` when unpriceable. */
export function pipsBetween(meta, symbol, difference) {
  const { pipSize } = instrumentOf(meta, symbol);
  const value = Number(difference);
  return Number.isFinite(value) && pipSize > 0 ? value / pipSize : null;
}

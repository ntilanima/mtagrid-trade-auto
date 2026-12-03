/**
 * Watchlist built from stored candles.
 *
 * The API exposes candles, not tick quotes, so this page is explicit: it shows
 * the last stored close and a window change, and labels the table as indicative
 * rather than pretending to be a live bid/ask stream.
 */
import { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, Loading, SectionHeader } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { price, relativeAge, timestamp, titleCase, toneForNumber } from '../lib/format.js';

function summarise(symbol, payload, timeframe = 'H1') {
  const rows = payload?.candles || [];
  if (!rows.length) return { symbol, rows: 0 };
  const last = rows[rows.length - 1];
  const first = rows[0];
  const changePct = first.close ? ((last.close - first.close) / first.close) * 100 : null;
  const trueRanges = rows.slice(1).map((row, index) => {
    const previous = rows[index];
    return Math.max(row.high - row.low, Math.abs(row.high - previous.close), Math.abs(row.low - previous.close));
  });
  const atr = trueRanges.length ? trueRanges.reduce((sum, value) => sum + value, 0) / trueRanges.length : null;
  return {
    symbol,
    timeframe,
    rows: rows.length,
    last: last.close,
    changePct,
    atrPct: atr && last.close ? (atr / last.close) * 100 : null,
    source: payload.source,
    synthetic: payload.is_synthetic,
    lastAt: last.timestamp,
    ageMinutes: payload.quality?.last_bar_age_minutes,
    gaps: payload.quality?.missing_bars,
    validationOk: payload.quality?.validation_ok,
  };
}

export default function LiveMarket({ meta, navigate, notify }) {
  const symbols = meta?.symbols || [];
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    if (!symbols.length) return;
    setLoading(true);
    setError(null);
    try {
      const results = await Promise.all(
        symbols.map(async (symbol) => {
          const payload = await endpoints.candles(symbol, 'H1', 24);
          return summarise(symbol, payload);
        })
      );
      setRows(results);
    } catch (err) {
      setError(err);
      setRows([]);
    } finally {
      setLoading(false);
    }
  }, [symbols.join(',')]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Live market watchlist"
        subtitle="Last stored H1 close per symbol, with a 24-bar change and ATR proxy. Indicative only — the API does not expose tick bid/ask without a broker feed."
        badge={<Badge variant="warning">INDICATIVE</Badge>}
        right={
          <Button
            onClick={() => {
              load();
              notify('Reloaded the watchlist from stored candles');
            }}
            disabled={loading}
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Reload quotes
          </Button>
        }
      />

      <Callout tone="info" title="Why there is no bid/ask here">
        Spread requires a broker quote. Until an adapter is connected, this console shows the newest stored candle and
        says so, rather than inventing a two-sided price.
      </Callout>

      <ErrorNote error={error} onRetry={load} />
      {loading && !rows.length ? <Loading label="Loading candles for each symbol…" /> : null}

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
              <tr>
                <th className="py-3 px-4">Symbol</th>
                <th className="py-3 px-3">Last close</th>
                <th className="py-3 px-3">24-bar change</th>
                <th className="py-3 px-3">ATR %</th>
                <th className="py-3 px-3">Bar age</th>
                <th className="py-3 px-3">Last candle (UTC)</th>
                <th className="py-3 px-3">Gaps</th>
                <th className="py-3 px-3">Source</th>
                <th className="py-3 px-3">Quality</th>
                <th className="py-3 px-4 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#181C28] font-mono">
              {rows.map((row) => (
                <tr key={row.symbol} className="hover:bg-[#151822]">
                  <td className="py-3 px-4 font-sans font-semibold">{row.symbol}</td>
                  <td className="py-3 px-3">{row.last != null ? price(row.last, row.symbol.includes('JPY') ? 3 : 5) : '—'}</td>
                  <td className={`py-3 px-3 ${row.changePct >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                    {row.changePct != null ? `${row.changePct >= 0 ? '+' : ''}${row.changePct.toFixed(2)}%` : '—'}
                  </td>
                  <td className="py-3 px-3">{row.atrPct != null ? `${row.atrPct.toFixed(2)}%` : '—'}</td>
                  <td className="py-3 px-3 text-zinc-400">{relativeAge(row.ageMinutes)}</td>
                  <td className="py-3 px-3 text-zinc-400">{row.lastAt ? timestamp(row.lastAt) : '—'}</td>
                  <td className="py-3 px-3 text-zinc-400">{row.gaps ?? '—'}</td>
                  <td className="py-3 px-3 text-zinc-400 font-sans">{row.source}</td>
                  <td className="py-3 px-3 font-sans">
                    <Badge variant={row.validationOk ? 'success' : 'warning'}>
                      {row.validationOk ? 'ok' : 'issues'}
                    </Badge>
                    {row.synthetic ? <Badge variant="warning" className="ml-1">SIM</Badge> : null}
                  </td>
                  <td className="py-3 px-4 text-right font-sans">
                    <Button variant="secondary" onClick={() => navigate('intelligence')}>
                      Inspect chart
                    </Button>
                  </td>
                </tr>
              ))}
              {!rows.length && !loading ? (
                <tr>
                  <td colSpan="10" className="py-8 text-center text-zinc-500 font-sans">
                    No stored candles yet. Run a market-data sync from Settings → Data.
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs">
        {[
          ['Symbols tracked', symbols.length],
          ['Rows loaded', rows.reduce((sum, row) => sum + (row.rows || 0), 0)],
          ['Simulated sources', rows.filter((row) => row.synthetic).length],
          ['Quality issues', rows.filter((row) => row.validationOk === false).length],
        ].map(([label, value]) => (
          <div key={label} className="p-3 rounded-lg bg-[#0D0F15] border border-[#1B1F2C]">
            <div className="text-[11px] uppercase tracking-wider text-zinc-400">{label}</div>
            <div className={`text-lg font-semibold font-mono mt-1 ${toneForNumber(value) === 'negative' ? 'text-rose-400' : 'text-zinc-100'}`}>
              {value}
            </div>
          </div>
        ))}
      </div>

      <p className="text-[11px] text-zinc-500">
        Timeframe shown: H1 · source column is the provenance stored with each candle ({titleCase('source')}).
      </p>
    </div>
  );
}

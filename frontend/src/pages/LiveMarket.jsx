/**
 * Market board: what is moving, on the one feed this deployment has.
 *
 * Three honest limits shape this page, and each is stated rather than papered over:
 *
 *  - **No bid/ask.** The API serves stored candles, not two-sided quotes, so there is
 *    no spread to show. The last close is the newest stored bar, labelled as such.
 *  - **One feed, five scopes.** The board reads the deployment's feed; it is not a
 *    per-account quote sheet.
 *  - **H1 bars, not ticks.** "Live" means it refreshes on a timer and says when it last
 *    did — polling a bar feed makes the newest bar visible, nothing more.
 *
 * What it adds over a plain list: a 24-bar sparkline per symbol, ordering by how much is
 * moving rather than alphabetically, and a chart link that carries the symbol clicked.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDownRight, ArrowUpRight, Pause, Play, Radio, RefreshCw, Square } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, Loading, SectionHeader } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { instrumentOf } from '../lib/instruments.js';
import { price, relativeAge, timestamp } from '../lib/format.js';

const POLL_MS = 30000;
const WINDOW_BARS = 24;

/** 24 closes as a line. Deterministic SVG: no charting dependency, no invented points. */
function Sparkline({ closes, up }) {
  const width = 92;
  const height = 26;
  if (!closes || closes.length < 2) return <span className="text-muted">—</span>;
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const span = max - min || 1;
  const step = width / (closes.length - 1);
  const path = closes
    .map((value, index) => {
      const x = index * step;
      const y = height - ((value - min) / span) * (height - 2) - 1;
      return `${index === 0 ? 'M' : 'L'} ${x.toFixed(1)} ${y.toFixed(1)}`;
    })
    .join(' ');
  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={`${WINDOW_BARS}-bar price path`}
    >
      <path d={path} fill="none" stroke={up ? '#34D399' : '#F43F5E'} strokeWidth="1.5" strokeLinejoin="round" />
    </svg>
  );
}

function summarise(symbol, payload) {
  const rows = payload?.candles || [];
  if (!rows.length) return { symbol, rows: 0 };
  const last = rows[rows.length - 1];
  const first = rows[0];
  const changePct = first.close ? ((last.close - first.close) / first.close) * 100 : null;
  const trueRanges = rows.slice(1).map((row, index) => {
    const previous = rows[index];
    return Math.max(
      row.high - row.low,
      Math.abs(row.high - previous.close),
      Math.abs(row.low - previous.close)
    );
  });
  const atr = trueRanges.length
    ? trueRanges.reduce((sum, value) => sum + value, 0) / trueRanges.length
    : null;
  return {
    symbol,
    rows: rows.length,
    closes: rows.map((row) => row.close),
    last: last.close,
    changePct,
    atrPct: atr && last.close ? (atr / last.close) * 100 : null,
    source: payload.source,
    synthetic: payload.is_synthetic,
    lastAt: last.timestamp,
    ageMinutes: payload.quality?.last_bar_age_minutes,
    gaps: payload.quality?.missing_bars,
    validationOk: payload.quality?.validation_ok,
    //: The server's verdict, not a threshold re-invented here.
    stale: Boolean(payload.stale),
    maxAgeMinutes: payload.max_age_minutes,
  };
}

export default function LiveMarket({ meta, navigate, notify }) {
  const symbols = useMemo(() => meta?.symbols || [], [meta]);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [live, setLive] = useState(true);
  const [updatedAt, setUpdatedAt] = useState(null);
  const mounted = useRef(true);
  //: The live feed is a separate, read-only broker session. Polling it is cheap
  //: (in-memory snapshot) and never opens anything: only the buttons do.
  const feed = useApi(() => endpoints.quotes(), [], { pollMs: 3000 });
  //: "Live" now means the quote feed is running — not that the bars refreshed.
  const quoteFeed = feed.data || {};
  const quotes = quoteFeed.quotes || {};
  const [feedBusy, setFeedBusy] = useState(false);

  const load = useCallback(
    async ({ quiet = false } = {}) => {
      if (!symbols.length) return;
      if (!quiet) setLoading(true);
      setError(null);
      try {
        const results = await Promise.all(
          symbols.map(async (symbol) => {
            const payload = await endpoints.candles(symbol, 'H1', WINDOW_BARS);
            return summarise(symbol, payload);
          })
        );
        if (!mounted.current) return;
        setRows(results);
        setUpdatedAt(Date.now());
      } catch (err) {
        if (!mounted.current) return;
        setError(err);
        if (!quiet) setRows([]);
      } finally {
        if (mounted.current) setLoading(false);
      }
    },
    [symbols]
  );

  useEffect(() => {
    mounted.current = true;
    load();
    return () => {
      mounted.current = false;
    };
  }, [load]);

  //: A page called "live" that never refreshes is a snapshot with a misleading name.
  //: The bar is H1, so a 30-second poll surfaces a new bar within half a minute of it
  //: landing — and the header always says when it last looked.
  useEffect(() => {
    if (!live) return undefined;
    const timer = setInterval(() => load({ quiet: true }), POLL_MS);
    return () => clearInterval(timer);
  }, [live, load]);

  //: Movers first: the question a market board answers is "what is moving", not
  //: "what starts with A".
  const ordered = useMemo(
    () =>
      [...rows].sort(
        (a, b) => Math.abs(b.changePct ?? -Infinity) - Math.abs(a.changePct ?? -Infinity)
      ),
    [rows]
  );
  const top = ordered.find((row) => row.rows > 0) || null;
  const staleRows = ordered.filter((row) => row.stale);
  const allStale = ordered.length > 0 && staleRows.length === ordered.length;

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Live market"
        subtitle="A real bid/ask when the read-only quote feed is running, and the newest stored H1 bar close when it is not. Every number says which of the two it is."
        badge={
          live ? (
            <Badge variant="success">LIVE QUOTES</Badge>
          ) : (
            <Badge variant="warning">BAR CLOSES · NOT LIVE</Badge>
          )
        }
        right={
          <div className="flex items-center gap-2">
            <Button
              variant={quoteFeed.running ? 'secondary' : 'primary'}
              disabled={feedBusy}
              onClick={async () => {
                setFeedBusy(true);
                try {
                  if (quoteFeed.running) {
                    await endpoints.stopQuotes();
                    notify?.('Quote feed stopped');
                  } else {
                    await endpoints.startQuotes(symbols);
                    notify?.('Quote feed starting — read-only cTrader session');
                  }
                  feed.refresh();
                } catch (exc) {
                  notify?.(`Quote feed refused: ${exc?.message || exc}`, 'error');
                } finally {
                  setFeedBusy(false);
                }
              }}
            >
              {quoteFeed.running ? <Square className="w-3.5 h-3.5" /> : <Radio className="w-3.5 h-3.5" />}
              {feedBusy ? 'Working…' : quoteFeed.running ? 'Stop quotes' : 'Start quotes'}
            </Button>
            <Button variant="secondary" onClick={() => setLive((value) => !value)}>
              {live ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
              {live ? 'Pause bars' : 'Resume bars'}
            </Button>
            <Button
              onClick={() => {
                load();
                feed.refresh();
                notify?.('Reloaded bars and quotes');
              }}
              disabled={loading}
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Reload
            </Button>
          </div>
        }
      />

      <p className="text-[11px] text-muted">
        {quoteFeed.running ? (
          <>
            Quotes come from a <strong className="text-zinc-300">read-only</strong> cTrader demo session
            that holds the newest bid/ask in memory ({quoteFeed.count} of {quoteFeed.symbols?.length ?? 0}{' '}
            symbols priced). It cannot place, amend, close or cancel anything.
          </>
        ) : (
          <>
            Not a live quote stream: these are the newest <strong>stored</strong> H1 bar closes, re-read
            every 30 s. Start the quote feed for a real bid/ask — it opens a read-only broker session and
            places nothing.
          </>
        )}
      </p>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted">
        <span className="inline-flex items-center gap-1.5">
          <span className={`w-1.5 h-1.5 rounded-full ${live ? 'bg-emerald-400' : 'bg-zinc-500'}`} />
          {live ? `refreshing every ${POLL_MS / 1000}s` : 'paused'}
        </span>
        <span>
          {updatedAt ? `last looked ${relativeAge((Date.now() - updatedAt) / 60000)} ago` : 'not loaded yet'}
        </span>
        <span>one feed for all five account scopes — a market board, not a per-account quote sheet</span>
      </div>

      <ErrorNote error={error} onRetry={load} />
      {allStale ? (
        <Callout tone="danger" title="Every stored bar on this board is stale">
          The newest bar behind every row is older than the {ordered[0]?.maxAgeMinutes ?? '—'}-minute
          limit, so a cycle reading them would refuse with <span className="font-mono">STALE_DATA</span>.
          Either the market is closed or the feed has stopped. The bid/ask column is separate: those are
          the broker's own spots from the live session, with their own age in the tick column.
        </Callout>
      ) : staleRows.length ? (
        <Callout tone="warning" title={`${staleRows.length} of ${ordered.length} symbols are stale`}>
          {staleRows.map((row) => row.symbol).join(', ')} — the newest bar is older than the limit, so a
          cycle reading them would refuse with <span className="font-mono">STALE_DATA</span>.
        </Callout>
      ) : null}
      {loading && !rows.length ? <Loading label="Loading candles for each symbol…" /> : null}

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-xs text-left">
            <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
              <tr>
                <th className="py-3 px-4">Symbol</th>
                <th className="py-3 px-3">{WINDOW_BARS}-bar path</th>
                <th className="py-3 px-3">Price</th>
                <th className="py-3 px-3 text-right">Change</th>
                <th className="py-3 px-3 text-right">Spread</th>
                <th className="py-3 px-3">Tick age</th>
                <th className="py-3 px-3">Bar age</th>
                <th className="py-3 px-3">Source</th>
                <th className="py-3 px-4 text-right">Chart</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#181C28] font-mono">
              {ordered.map((row) => {
                const up = (row.changePct ?? 0) >= 0;
                //: A quote exists only when the read-only feed priced this symbol;
                //: otherwise the row is a bar close and says so.
                const quote = quotes[row.symbol] || null;
                //: Decimals and pip size from the server's instrument table: gold
                //: is two decimals at 0.10 a pip, so the ticker cannot decide this.
                const spec = instrumentOf(meta, row.symbol);
                return (
                  <tr key={row.symbol} className="hover:bg-[#151822]">
                    <td className="py-2.5 px-4 font-sans font-semibold">
                      {row.symbol}
                      {row.synthetic ? <Badge variant="warning" className="ml-2">SIM</Badge> : null}
                      {row.validationOk === false ? <Badge variant="danger" className="ml-2">ISSUES</Badge> : null}
                      {row.stale ? <Badge variant="warning" className="ml-2">BAR STALE</Badge> : null}
                    </td>
                    <td className="py-2.5 px-3">
                      <Sparkline closes={row.closes} up={up} />
                    </td>
                    <td className="py-2.5 px-3">
                      {quote ? (
                        //: A real two-sided price, with the pair it belongs to stated —
                        //: never a single number that could be mistaken for a close.
                        <span className="font-mono">
                          <span className="text-rose-300">{price(quote.bid, spec.digits)}</span>
                          <span className="text-muted"> / </span>
                          <span className="text-emerald-300">{price(quote.ask, spec.digits)}</span>
                        </span>
                      ) : row.last != null ? (
                        <span className="font-mono">
                          {price(row.last, spec.digits)}
                          <span className="block text-[10px] text-muted">bar close</span>
                        </span>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td
                      className={`py-2.5 px-3 text-right ${
                        row.changePct == null ? 'text-muted' : up ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                    >
                      {row.changePct == null ? (
                        '—'
                      ) : (
                        <span className="inline-flex items-center gap-1 justify-end">
                          {up ? <ArrowUpRight className="w-3 h-3" /> : <ArrowDownRight className="w-3 h-3" />}
                          {`${up ? '+' : ''}${row.changePct.toFixed(2)}%`}
                        </span>
                      )}
                    </td>
                    <td className="py-2.5 px-3 text-right font-mono">
                      {quote
                        ? `${(quote.spread / spec.pipSize).toFixed(1)} p`
                        : '—'}
                    </td>
                    <td className={`py-2.5 px-3 font-mono ${quote?.stale ? 'text-amber-300' : 'text-zinc-400'}`}>
                      {quote ? `${quote.age_seconds.toFixed(0)}s` : '—'}
                    </td>
                    <td className="py-2.5 px-3 text-zinc-400">{relativeAge(row.ageMinutes)}</td>
                    <td className="py-2.5 px-3 text-zinc-400 font-sans">
                      {quote ? 'bid/ask' : row.source || '—'}
                      <span className="block text-[10px] text-muted">
                        {quote ? 'read-only feed' : row.lastAt ? timestamp(row.lastAt) : '—'}
                      </span>
                    </td>
                    <td className="py-2.5 px-4 text-right font-sans">
                      {/* Carries the symbol: "inspect this chart" must open this symbol,
                          not the page's default. */}
                      <Button
                        variant="secondary"
                        onClick={() => navigate?.('intelligence', { symbol: row.symbol, timeframe: 'H1' })}
                      >
                        Inspect
                      </Button>
                    </td>
                  </tr>
                );
              })}
              {!ordered.length && !loading ? (
                <tr>
                  <td colSpan="9" className="py-8 text-center text-muted font-sans">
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
          [
            'Top mover',
            top
              ? `${top.symbol} ${top.changePct != null ? `${top.changePct >= 0 ? '+' : ''}${top.changePct.toFixed(2)}%` : ''}`
              : '—',
          ],
          ['Simulated feeds', rows.filter((row) => row.synthetic).length],
          ['Quality issues', rows.filter((row) => row.validationOk === false).length],
        ].map(([label, value]) => (
          <div key={label} className="p-3 rounded-lg bg-[#0D0F15] border border-[#1B1F2C]">
            <div className="text-[11px] uppercase tracking-wider text-zinc-400">{label}</div>
            <div className="text-sm sm:text-lg font-semibold font-mono mt-1 text-zinc-100">{value}</div>
          </div>
        ))}
      </div>

      <Callout tone="info" title="Why there is no bid/ask here">
        A spread needs a broker quote. The API serves bar closes, so this board shows the newest stored
        candle and says so rather than inventing a two-sided price. A per-account quote board would need
        a quote endpoint on each adapter; until then every scope reads this same feed.
      </Callout>
    </div>
  );
}

/** Market intelligence: real candles, real indicator series, advisory-only note. */
import { useMemo, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { CandlestickChart } from '../components/charts.jsx';
import { Badge, Button, Callout, Card, ErrorNote, Field, Loading, SectionHeader, StatTile, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { price, relativeAge, titleCase } from '../lib/format.js';

const TIMEFRAMES = ['M5', 'M15', 'M30', 'H1', 'H4', 'D1'];

export default function Intelligence({ meta, notify }) {
  const symbols = meta?.symbols || ['EURUSD', 'GBPUSD', 'USDJPY'];
  const [symbol, setSymbol] = useState(meta?.default_symbol || 'EURUSD');
  const [timeframe, setTimeframe] = useState(meta?.default_timeframe || 'H1');
  const [limit, setLimit] = useState(400);
  const [overlays, setOverlays] = useState({ ema20: true, ema50: true, ema200: true });
  const [explainRequested, setExplainRequested] = useState(false);

  const data = useApi(() => endpoints.indicators(symbol, timeframe, limit), [symbol, timeframe, limit]);
  const explain = useApi(
    () => endpoints.explain(symbol, timeframe, limit),
    [symbol, timeframe, explainRequested],
    { enabled: explainRequested }
  );

  const candles = data.data?.series || [];
  const snapshot = data.data?.indicators || {};
  const quality = data.data?.quality || {};
  const digits = symbol.includes('JPY') ? 3 : 5;

  const supportResistance = useMemo(
    () => ({ support: snapshot.support, resistance: snapshot.resistance }),
    [snapshot.support, snapshot.resistance]
  );

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Market intelligence"
        subtitle="Candles, EMA/RSI/MACD/ADX series and an advisory note. The note explains; it can never approve or place a trade."
        badge={<Badge variant="warning">ADVISORY ONLY</Badge>}
        right={
          <Button variant="secondary" onClick={() => data.refresh()}>
            Reload candles
          </Button>
        }
      />

      <Card className="p-3.5">
        <div className="grid grid-cols-1 sm:grid-cols-4 gap-3">
          <Field label="Symbol">
            <select value={symbol} onChange={(event) => setSymbol(event.target.value)} className={inputClass}>
              {symbols.map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <Field label="Timeframe">
            <select value={timeframe} onChange={(event) => setTimeframe(event.target.value)} className={inputClass}>
              {TIMEFRAMES.map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <Field label="Bars">
            <select value={limit} onChange={(event) => setLimit(Number(event.target.value))} className={inputClass}>
              {[200, 300, 400, 600, 900].map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <Field label="Overlays">
            <div className="flex flex-wrap gap-1.5 pt-1">
              {['ema20', 'ema50', 'ema200'].map((key) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setOverlays((prev) => ({ ...prev, [key]: !prev[key] }))}
                  className={`px-2 py-1 rounded-md text-[11px] border ${
                    overlays[key]
                      ? 'bg-violet-500/20 text-violet-200 border-violet-500/40'
                      : 'bg-[#0B0D12] text-zinc-400 border-[#1E2230]'
                  }`}
                >
                  {key.toUpperCase()}
                </button>
              ))}
            </div>
          </Field>
        </div>
      </Card>

      <ErrorNote error={data.error} onRetry={data.refresh} />
      {data.loading && !data.data ? <Loading /> : null}

      {data.data ? (
        <>
          <Card className="p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
              <div>
                <h2 className="text-sm font-semibold">
                  {symbol} · {timeframe} price action
                </h2>
                <p className="text-[11px] text-zinc-400 font-mono">
                  source {data.data.source} · {data.data.rows} rows · quality{' '}
                  {quality.validation_ok ? 'ok' : 'issues'} · gaps {quality.missing_bars ?? 0} · newest bar{' '}
                  {relativeAge(quality.last_bar_age_minutes)} old
                  {data.data.is_synthetic ? ' · SIMULATED FEED' : ''}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <Badge variant={data.data.is_synthetic ? 'warning' : 'success'}>
                  {data.data.is_synthetic ? 'SIMULATED DATA' : 'BROKER / STORED DATA'}
                </Badge>
                <Badge variant="neutral">close {price(candles[candles.length - 1]?.close, digits)}</Badge>
              </div>
            </div>
            <CandlestickChart
              candles={candles}
              overlays={overlays}
              digits={digits}
              entry={candles[candles.length - 1]?.close}
              stop={supportResistance.support}
              target={supportResistance.resistance}
            />
          </Card>

          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
            <StatTile label="EMA 20 / 50" value={`${price(snapshot.ema20, digits)} / ${price(snapshot.ema50, digits)}`} sub={`EMA200 ${price(snapshot.ema200, digits)}`} tone="accent" />
            <StatTile label="RSI 14" value={snapshot.rsi14?.toFixed?.(1) ?? '—'} sub="50 = neutral" />
            <StatTile label="ADX 14" value={snapshot.adx14?.toFixed?.(1) ?? '—'} sub="≥ 20 trending" tone={(snapshot.adx14 || 0) >= 20 ? 'positive' : 'neutral'} />
            <StatTile label="ATR 14" value={price(snapshot.atr14, digits)} sub="absolute range" />
            <StatTile label="MACD hist" value={snapshot.macd_hist?.toFixed?.(6) ?? '—'} tone={(snapshot.macd_hist || 0) >= 0 ? 'positive' : 'negative'} />
            <StatTile label="Bollinger width" value={snapshot.bb_width ? `${(snapshot.bb_width * 100).toFixed(2)}%` : '—'} sub="volatility proxy" />
          </div>
        </>
      ) : null}

      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <Card className="xl:col-span-8 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold">Deterministic indicator facts</h2>
            <Badge variant="purple">RULES, NOT PREDICTIONS</Badge>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500">Support</div>
              <div className="font-mono text-zinc-200 mt-0.5">{price(supportResistance.support, digits)}</div>
            </div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500">Resistance</div>
              <div className="font-mono text-zinc-200 mt-0.5">{price(supportResistance.resistance, digits)}</div>
            </div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500">DI+ / DI−</div>
              <div className="font-mono text-zinc-200 mt-0.5">
                {snapshot.plus_di?.toFixed?.(1) ?? '—'} / {snapshot.minus_di?.toFixed?.(1) ?? '—'}
              </div>
            </div>
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500">Stoch RSI K / D</div>
              <div className="font-mono text-zinc-200 mt-0.5">
                {snapshot.stoch_rsi_k?.toFixed?.(1) ?? '—'} / {snapshot.stoch_rsi_d?.toFixed?.(1) ?? '—'}
              </div>
            </div>
          </div>
          <Callout tone="info" title="How to read this page">
            These are the same indicators the strategy and the risk gate consume. Nothing on this page is a
            recommendation, and the advisory note below cannot change an order, a limit or a stop.
          </Callout>
        </Card>

        <Card className="xl:col-span-4 p-4 space-y-2.5">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold flex items-center gap-1.5">
              <Sparkles className="w-4 h-4 text-violet-400" /> Advisory note
            </h2>
            <Badge variant="warning">CANNOT TRADE</Badge>
          </div>
          <Button
            variant="primary"
            className="w-full"
            onClick={() => {
              setExplainRequested(true);
              notify('Requested the advisory note');
            }}
          >
            Generate advisory note
          </Button>
          <ErrorNote error={explain.error} />
          {explain.data ? (
            <div className="space-y-2 text-xs">
              <div className="flex justify-between text-[11px] text-zinc-500 font-mono">
                <span>as of {explain.data.as_of}</span>
                <span>{explain.data.data_source}</span>
              </div>
              <p className="text-zinc-300 leading-relaxed">{explain.data.summary}</p>
              {[
                ['Trend', explain.data.trend],
                ['Momentum', explain.data.momentum],
                ['Volatility', explain.data.volatility],
                ['Structure', explain.data.structure],
              ].map(([label, value]) => (
                <div key={label} className="flex justify-between gap-2 p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                  <span className="text-zinc-500">{label}</span>
                  <span className="font-mono text-zinc-200 text-right">{titleCase(value)}</span>
                </div>
              ))}
              <ul className="list-disc list-inside text-[11px] text-zinc-400 space-y-0.5">
                {(explain.data.observations || []).map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
              <p className="text-[11px] text-zinc-500">{explain.data.disclaimer}</p>
            </div>
          ) : (
            <p className="text-[11px] text-zinc-500">
              {explain.loading ? 'Generating…' : 'Not generated yet.'}
            </p>
          )}
        </Card>
      </div>
    </div>
  );
}

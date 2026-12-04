/**
 * Market intelligence: real candles, real indicator series, advisory-only note.
 *
 * Two rules this page keeps:
 *
 *  - it never draws a trade. The chart shows support/resistance levels from a
 *    swing-pivot rule, labelled as such; entry/stop/target exist only on pages
 *    that are actually previewing an order.
 *  - it states provenance and freshness, because "quality ok" is not the same
 *    claim as "this feed is verified and the bar is current".
 */
import { useMemo, useState } from 'react';
import { AlertTriangle, Sparkles } from 'lucide-react';
import { CandlestickChart } from '../components/charts.jsx';
import { Badge, Button, Callout, Card, ErrorNote, Field, Loading, SectionHeader, StatTile, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { pct, price, relativeAge, timestamp, titleCase } from '../lib/format.js';

const WINDOW_OPTIONS = [80, 120, 200];

/** Provenance wording, driven by what the API asserts, not by tone. */
function provenanceBadge(provenance = {}) {
  if (provenance.is_synthetic) {
    return { label: 'SIMULATED FEED', variant: 'warning' };
  }
  if (provenance.provider_verified) {
    return { label: 'VERIFIED BROKER FEED', variant: 'success' };
  }
  return { label: 'UNVERIFIED FEED', variant: 'danger' };
}

export default function Intelligence({ meta, notify, navigate, focus }) {
  const symbols = meta?.symbols || ['EURUSD', 'GBPUSD', 'USDJPY'];
  const timeframes = meta?.timeframes?.length ? meta.timeframes : ['M5', 'M15', 'M30', 'H1', 'H4', 'D1'];
  const [symbol, setSymbol] = useState(focus?.symbol || meta?.default_symbol || 'EURUSD');
  const [timeframe, setTimeframe] = useState(focus?.timeframe || meta?.default_timeframe || 'H1');
  const [limit, setLimit] = useState(400);
  const [windowSize, setWindowSize] = useState(80);
  const [overlays, setOverlays] = useState({ ema20: true, ema50: true, ema200: true });
  const [explainRequested, setExplainRequested] = useState(false);

  const data = useApi(() => endpoints.indicators(symbol, timeframe, limit), [symbol, timeframe, limit]);
  const explain = useApi(
    () => endpoints.explain(symbol, timeframe, limit),
    [symbol, timeframe, explainRequested],
    { enabled: explainRequested }
  );

  const dataset = data.data;
  const candles = dataset?.series || [];
  const snapshot = dataset?.indicators || {};
  const quality = dataset?.quality || {};
  const provenance = dataset?.provenance || {};
  const freshness = dataset?.freshness || {};
  const levels = dataset?.levels || {};
  const warnings = dataset?.warnings || [];
  const digits = symbol.includes('JPY') ? 3 : 5;

  const badge = provenanceBadge(provenance);
  const chartLevels = useMemo(
    () =>
      [
        levels.resistance?.price != null
          ? { price: levels.resistance.price, label: 'RESISTANCE', tone: 'resistance' }
          : null,
        levels.support?.price != null
          ? { price: levels.support.price, label: 'SUPPORT', tone: 'support' }
          : null,
      ].filter(Boolean),
    [levels.resistance?.price, levels.support?.price]
  );

  const generate = () => {
    if (explainRequested) {
      explain.refresh();
      notify?.('Regenerating the advisory note');
    } else {
      setExplainRequested(true);
      notify?.('Requested the advisory note');
    }
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Market intelligence"
        subtitle="Candles, EMA/RSI/MACD/ADX series and an advisory note. The note explains; it can never approve or place a trade."
        badge={<Badge variant="warning">ADVISORY ONLY</Badge>}
        right={
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={() => navigate?.('signals', { symbol, timeframe })}>
              Open signals
            </Button>
            <Button variant="secondary" onClick={() => data.refresh()}>
              Reload candles
            </Button>
          </div>
        }
      />

      <Card className="p-3.5">
        <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
          <Field label="Symbol">
            <select value={symbol} onChange={(event) => setSymbol(event.target.value)} className={inputClass}>
              {symbols.map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <Field label="Timeframe">
            <select value={timeframe} onChange={(event) => setTimeframe(event.target.value)} className={inputClass}>
              {timeframes.map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <Field label="Bars fetched">
            <select value={limit} onChange={(event) => setLimit(Number(event.target.value))} className={inputClass}>
              {[200, 300, 400, 600, 900].map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <Field label="Chart window">
            <select value={windowSize} onChange={(event) => setWindowSize(Number(event.target.value))} className={inputClass}>
              {WINDOW_OPTIONS.map((item) => (
                <option key={item} value={item}>{item} bars</option>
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
      {data.loading && !dataset ? <Loading /> : null}


      {dataset ? (
        <>
          {freshness.stale ? (
            <Callout tone="danger" title="Stale data — the risk gate would refuse an entry">
              The newest {timeframe} bar is {relativeAge(freshness.age_minutes)} old, above the{' '}
              {Math.round(freshness.max_age_minutes ?? 0)}-minute limit. A cycle reading this would be
              refused with <span className="font-mono">STALE_DATA</span>; nothing here is tradable until a
              newer bar arrives.
            </Callout>
          ) : null}

          <Card className="p-4">
            <div className="flex flex-wrap items-start justify-between gap-2 mb-3">
              <div>
                <h2 className="text-sm font-semibold">
                  {symbol} · {timeframe} price action
                </h2>
                <p className="text-[11px] text-zinc-400 font-mono">
                  source {dataset.source} · provider {provenance.provider || '—'} · {dataset.rows} rows · gaps{' '}
                  {quality.missing_bars ?? 0} · coverage {quality.coverage_pct ?? '—'}% · newest bar{' '}
                  {relativeAge(freshness.age_minutes)} old (limit{' '}
                  {freshness.max_age_minutes != null ? Math.round(freshness.max_age_minutes) : '—'}m)
                </p>
                <p className="text-[11px] text-zinc-500 font-mono mt-0.5">
                  snapshot as of {snapshot.bar_time ? timestamp(snapshot.bar_time) : '—'}
                  {dataset.synced ? ' · synced just now' : ' · served from stored bars'}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Badge
                  variant={badge.variant}
                  title={
                    provenance.is_synthetic
                      ? 'The feed is simulated: these are generated prices, not broker quotes.'
                      : provenance.provider_verified
                        ? 'The provider has been verified to serve genuine broker bars.'
                        : 'The provider is configured but NOT verified: no genuine trendbars have been fetched yet.'
                  }
                >
                  {badge.label}
                </Badge>
                <Badge variant="neutral">close {price(candles[candles.length - 1]?.close, digits)}</Badge>
              </div>
            </div>

            {warnings.length ? (
              <ul className="mb-3 space-y-0.5 text-[11px] text-amber-200/90">
                {warnings.map((warning) => (
                  <li key={warning} className="flex items-start gap-1.5">
                    <AlertTriangle className="w-3 h-3 mt-0.5 shrink-0" />
                    {warning}
                  </li>
                ))}
              </ul>
            ) : null}

            <CandlestickChart
              candles={candles}
              overlays={overlays}
              digits={digits}
              levels={chartLevels}
              window={windowSize}
            />

            <p className="text-[11px] text-zinc-500 font-mono mt-2">
              showing {Math.min(windowSize, candles.length)} of {dataset.series_returned ?? candles.length}{' '}
              indicator bars returned ({dataset.rows ?? 0} candles fetched) · levels are confirmed swing
              pivots, not orders
            </p>
          </Card>

          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
            <StatTile label="EMA 20 / 50" value={`${price(snapshot.ema20, digits)} / ${price(snapshot.ema50, digits)}`} sub={`EMA200 ${price(snapshot.ema200, digits)}`} tone="accent" />
            <StatTile label="RSI 14" value={snapshot.rsi14?.toFixed?.(1) ?? '—'} sub="50 = neutral" />
            <StatTile label="ADX 14" value={snapshot.adx14?.toFixed?.(1) ?? '—'} sub="≥ 20 trending" tone={(snapshot.adx14 || 0) >= 20 ? 'positive' : 'neutral'} />
            <StatTile label="ATR 14" value={price(snapshot.atr14, digits)} sub="absolute range" />
            <StatTile label="MACD hist" value={snapshot.macd_hist?.toFixed?.(6) ?? '—'} tone={(snapshot.macd_hist || 0) >= 0 ? 'positive' : 'negative'} />
            <StatTile label="Bollinger width" value={snapshot.bb_width ? pct(snapshot.bb_width * 100) : '—'} sub="volatility proxy" />
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5">
            <StatTile label="MACD / signal" value={`${snapshot.macd?.toFixed?.(6) ?? '—'} / ${snapshot.macd_signal?.toFixed?.(6) ?? '—'}`} />
            <StatTile label="BB upper / lower" value={`${price(snapshot.bb_upper, digits)} / ${price(snapshot.bb_lower, digits)}`} sub={`mid ${price(snapshot.bb_middle, digits)}`} />
            <StatTile label="EMA 100" value={price(snapshot.ema100, digits)} sub="slower context" />
            <StatTile label="Avg volume 20" value={snapshot.avg_volume20 != null ? Number(snapshot.avg_volume20).toFixed(0) : '—'} sub="bars, broker units" />
            <StatTile
              label="To support"
              value={levels.support?.pips != null ? `${levels.support.pips} pips` : '—'}
              sub={levels.support?.side ? `${levels.support.side} price` : 'unknown'}
              tone={levels.support?.side === 'above' ? 'warning' : 'neutral'}
            />
            <StatTile
              label="To resistance"
              value={levels.resistance?.pips != null ? `${levels.resistance.pips} pips` : '—'}
              sub={levels.resistance?.side ? `${levels.resistance.side} price` : 'unknown'}
              tone={levels.resistance?.side === 'below' ? 'warning' : 'neutral'}
            />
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
            {[
              ['Support', price(levels.support?.price, digits), levels.support?.basis],
              ['Resistance', price(levels.resistance?.price, digits), levels.resistance?.basis],
            ].map(([label, value, basis]) => (
              <div key={label} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                <div className="text-[10px] uppercase text-zinc-500">{label}</div>
                <div className="font-mono text-zinc-200 mt-0.5">{value}</div>
                <div className="text-[10px] text-zinc-500 mt-1">{basis || 'basis unavailable'}</div>
              </div>
            ))}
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
            These are the same indicators the strategy and the risk gate consume. The support and
            resistance lines are swing pivots this rule found in this data — a level says where price
            turned before, not where an order should end, and nothing here is a recommendation.
          </Callout>

          <div className="text-[11px] text-zinc-500 space-y-1">
            <p>
              data quality: {quality.validation_ok ? 'structurally valid' : 'structural issues found'} ·
              duplicates {quality.duplicates ?? 0} · OHLC errors {(quality.ohlc_errors || []).length}
            </p>
            <p>
              gap model: {quality.session?.model || 'FX week'} (Sunday{' '}
              {quality.session?.open_sunday_utc_hour ?? 21}:00 → Friday{' '}
              {quality.session?.close_friday_utc_hour ?? 21}:00 UTC); weekends excluded, public holidays
              not modelled
            </p>
            {(quality.issues || []).length ? (
              <ul className="list-disc list-inside text-amber-200/85">
                {quality.issues.map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
              </ul>
            ) : null}
          </div>
        </Card>


        <Card className="xl:col-span-4 p-4 space-y-2.5">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold flex items-center gap-1.5">
              <Sparkles className="w-4 h-4 text-violet-400" /> Advisory note
            </h2>
            <Badge variant="warning">CANNOT TRADE</Badge>
          </div>
          <Button variant="primary" className="w-full" onClick={generate} disabled={explain.loading}>
            {explain.loading
              ? 'Generating…'
              : explain.data
                ? 'Regenerate advisory note'
                : 'Generate advisory note'}
          </Button>
          <ErrorNote error={explain.error} />
          {explain.data ? (
            <div className="space-y-2 text-xs">
              <div className="flex flex-wrap justify-between gap-1 text-[11px] text-zinc-500 font-mono">
                <span>as of {timestamp(explain.data.as_of)}</span>
                <span>{explain.data.data_source}</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <Badge variant={explain.data.provider_verified ? 'success' : 'danger'}>
                  {explain.data.provider_verified ? 'verified feed' : 'unverified feed'}
                </Badge>
                <Badge variant={explain.data.stale ? 'danger' : 'neutral'}>
                  {explain.data.stale ? 'stale bar' : 'fresh bar'}
                </Badge>
                <Badge variant={explain.data.is_synthetic ? 'warning' : 'neutral'}>
                  {explain.data.is_synthetic ? 'simulated' : 'broker data'}
                </Badge>
                <Badge variant="neutral">{explain.data.bars ?? 0} bars</Badge>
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
              <p className="text-[10px] text-zinc-600 font-mono">
                advisory_only {String(explain.data.advisory_only)} · can_execute{' '}
                {String(explain.data.can_execute)} · can_approve_trades{' '}
                {String(explain.data.can_approve_trades)}
                {explain.data.generated_at ? ` · generated ${timestamp(explain.data.generated_at)}` : ''}
              </p>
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


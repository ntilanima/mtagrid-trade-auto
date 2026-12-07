/** Charts. Every series comes from the caller; nothing here invents prices. */
import { useMemo, useState } from 'react';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { price as fmtPrice, shortTime } from '../lib/format.js';

/**
 * Props that give a recharts chart an accessible identity.
 *
 * Recharts makes its SVG focusable and announces it as an "application" when the
 * accessibility layer is on, which leaves a keyboard user on an unnamed element
 * with no way to know what it is. These charts are a visual restatement of
 * figures that are also on screen as text, so they are labelled images rather
 * than interactive applications: named for a screen reader, not a tab stop.
 */
function chartA11y(label) {
  return { role: 'img', 'aria-label': label, accessibilityLayer: false };
}

const TOOLTIP_STYLE = {
  backgroundColor: '#12151E',
  borderColor: '#272C3F',
  fontSize: '12px',
  color: '#F4F4F5',
};

/**
 * Candlestick chart drawn as SVG.
 *
 * Candles need exact OHLC placement plus EMA overlays; a small deterministic
 * SVG has no runtime charting dependency and cannot interpolate a price the
 * backend never sent.
 */
/**
 * Candles with optional overlays and horizontal levels.
 *
 * ``entry``/``stop``/``target`` are for a page that really is previewing an
 * order (the trade terminal). An analysis page passes ``levels`` instead: a
 * swing pivot is support or resistance, not a stop, and drawing it as STOP
 * turns an observation into an instruction.
 */
export function CandlestickChart({
  candles = [],
  overlays = {},
  height = 260,
  digits = 5,
  entry,
  stop,
  target,
  levels = [],
  window: windowSize = 80,
  //: The RSI column the series carries, if any. ``/api/candles`` has none and
  //: ``/api/analysis/indicators`` returns ``rsi14`` — the pane is drawn only when
  //: the data is actually there, so a chart fed bare bars never shows an empty
  //: pane that reads as a measurement (CONSTITUTION Article 4.2).
  rsiKey = 'rsi14',
  showLastPrice = true,
}) {
  const [hover, setHover] = useState(null);
  const data = candles.slice(-windowSize);

  // A candle needs a finite open/high/low/close to be drawable.  Feeding the
  // SVG a NaN coordinate renders every <line> and <rect> invisible, which is
  // indistinguishable from "no data" — so anything without a full bar is
  // filtered out and the placeholder is shown instead.
  const hasBar = (c) =>
    [c.open, c.high, c.low, c.close].every((value) => Number.isFinite(Number(value)));

  const bounds = useMemo(() => {
    if (!data.length) return null;
    const values = [];
    data.forEach((c) => {
      [c.open, c.high, c.low, c.close].forEach((value) => {
        const number = Number(value);
        if (Number.isFinite(number)) values.push(number);
      });
      ['ema20', 'ema50', 'ema200'].forEach((key) => {
        const number = Number(c[key]);
        if (c[key] !== null && Number.isFinite(number)) values.push(number);
      });
    });
    if (!values.length) return null;
    const min = Math.min(...values);
    const max = Math.max(...values);
    const pad = (max - min || max * 0.001 || 0.0001) * 0.08;
    return { min: min - pad, max: max + pad };
  }, [data]);

  if (!data.length || !bounds) {
    return (
      <div className="h-56 grid place-items-center text-xs text-muted border border-dashed border-[#252A3C] rounded-lg">
        No candles available for this selection.
      </div>
    );
  }

  const width = 720;
  const chartRight = 640;
  const top = 16;
  //: A relative-strength pane is drawn only when the series carries one. The
  //: price pane gives up exactly the height the pane takes plus the time axis,
  //: so the candle scale stays honest instead of being squeezed under an overlay.
  const hasRsi = data.some((candle) => Number.isFinite(Number(candle[rsiKey])));
  const timeAxis = 14;
  const rsiBand = hasRsi ? 52 : 0;
  const bottom = height - timeAxis - (hasRsi ? rsiBand + 8 : 8);
  const plot = bottom - top;
  const rsiTop = bottom + 8;
  const rsiBottom = rsiTop + rsiBand;
  const step = (chartRight - 48) / Math.max(1, data.length);
  const bodyWidth = Math.max(3, step * 0.55);
  const y = (value) => bottom - ((value - bounds.min) / (bounds.max - bounds.min)) * plot;
  //: 0–100 mapped into the pane and clamped: a short series can produce an RSI
  //: outside the axis, and 103 is still "at the top", not "off the chart".
  const rsiY = (value) => rsiBottom - (Math.min(100, Math.max(0, Number(value))) / 100) * rsiBand;
  const lastRow = data[data.length - 1];
  const lastClose = Number(lastRow?.close);
  const firstClose = Number(data[0]?.close);
  const windowChangePct =
    Number.isFinite(firstClose) && firstClose ? ((lastClose - firstClose) / firstClose) * 100 : null;

  const lineFor = (key) => {
    const points = data
      .map((c, i) => (Number.isFinite(c[key]) ? `${48 + i * step + step / 2},${y(c[key])}` : null))
      .filter(Boolean)
      .join(' ');
    return points || null;
  };

  const active = hover != null ? data[hover] : data[data.length - 1];
  const gridLines = Array.from({ length: 5 }, (_, i) => {
    const value = bounds.max - (i / 4) * (bounds.max - bounds.min);
    return { value, y: y(value) };
  });

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2 rounded-lg bg-[#0B0D12] border border-[#1C202E] text-[11px] font-mono">
        <span className="text-zinc-400">
          {shortTime(active.timestamp)} · O <strong className="text-zinc-200">{fmtPrice(active.open, digits)}</strong>
        </span>
        <span className="text-zinc-400">H <strong className="text-emerald-400">{fmtPrice(active.high, digits)}</strong></span>
        <span className="text-zinc-400">L <strong className="text-rose-400">{fmtPrice(active.low, digits)}</strong></span>
        <span className="text-zinc-400">C <strong className="text-violet-300">{fmtPrice(active.close, digits)}</strong></span>
        {Number.isFinite(Number(active[rsiKey])) ? (
          <span className="text-zinc-400">
            RSI(14) <strong className="text-violet-300">{Number(active[rsiKey]).toFixed(1)}</strong>
          </span>
        ) : null}
        {windowChangePct !== null ? (
          <span className="text-zinc-400">
            window{' '}
            <strong className={windowChangePct >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
              {windowChangePct >= 0 ? '+' : ''}
              {windowChangePct.toFixed(2)}%
            </strong>
          </span>
        ) : null}
        {/* One string, true on every device: a breakpoint cannot tell a phone from
            a touch tablet, and guessing "hover" at 768px is advice that device
            cannot take. */}
        <span className="text-muted">hover or tap a bar to inspect</span>
      </div>

      <div className="w-full overflow-x-auto bg-[#0B0D12] border border-[#1C202E] rounded-lg p-2">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="w-full min-w-[520px] select-none"
          role="img"
          aria-label={hasRsi ? 'Candlestick chart with RSI pane' : 'Candlestick chart'}
          onMouseLeave={() => setHover(null)}
        >
          {gridLines.map((line) => (
            <g key={line.value}>
              <line x1="44" y1={line.y} x2={chartRight} y2={line.y} stroke="#191D2A" strokeDasharray="3 3" />
              <text x={chartRight + 6} y={line.y + 3} fill="#71717A" fontSize="9.5" fontFamily="monospace">
                {fmtPrice(line.value, digits)}
              </text>
            </g>
          ))}

          {(levels || []).map((level, index) => {
            const value = Number(level?.price);
            if (!Number.isFinite(value)) return null;
            const tone =
              level.tone === 'support'
                ? '#34D399'
                : level.tone === 'resistance'
                  ? '#FB7185'
                  : '#A78BFA';
            return (
              <g key={`level-${level.label || index}`}>
                <line
                  x1="44"
                  y1={y(value)}
                  x2={chartRight}
                  y2={y(value)}
                  stroke={tone}
                  strokeWidth="1"
                  strokeDasharray="2 4"
                  opacity="0.75"
                />
                <text x="48" y={y(value) - 3} fill={tone} fontSize="9" fontFamily="monospace">
                  {level.label || 'LEVEL'} {fmtPrice(value, digits)}
                </text>
              </g>
            );
          })}

          {[entry, stop, target].map((level, index) => {
            if (!Number.isFinite(Number(level))) return null;
            const colour = index === 0 ? '#C4B5FD' : index === 1 ? '#FB7185' : '#34D399';
            const label = index === 0 ? 'ENTRY' : index === 1 ? 'STOP' : 'TARGET';
            return (
              <g key={label}>
                <line x1="44" y1={y(Number(level))} x2={chartRight} y2={y(Number(level))} stroke={colour} strokeWidth="1" strokeDasharray="6 3" opacity="0.8" />
                <text x="48" y={y(Number(level)) - 3} fill={colour} fontSize="9" fontFamily="monospace">
                  {label} {fmtPrice(level, digits)}
                </text>
              </g>
            );
          })}

          {overlays.ema20 && lineFor('ema20') ? <polyline fill="none" stroke="#A78BFA" strokeWidth="1.5" points={lineFor('ema20')} /> : null}
          {overlays.ema50 && lineFor('ema50') ? <polyline fill="none" stroke="#38BDF8" strokeWidth="1.5" points={lineFor('ema50')} /> : null}
          {overlays.ema200 && lineFor('ema200') ? (
            <polyline fill="none" stroke="#F59E0B" strokeWidth="1.5" strokeDasharray="4 2" points={lineFor('ema200')} />
          ) : null}

          {data.map((candle, index) => {
            if (!hasBar(candle)) return null;
            const cx = 48 + index * step + step / 2;
            const bull = candle.close >= candle.open;
            const colour = bull ? '#10B981' : '#F43F5E';
            const topY = y(Math.max(candle.open, candle.close));
            const bodyHeight = Math.max(2, Math.abs(y(Math.min(candle.open, candle.close)) - topY));
            return (
              <g key={candle.timestamp || index} onMouseEnter={() => setHover(index)} className="cursor-crosshair">
                <rect x={cx - step / 2} y={top} width={step} height={plot} fill={hover === index ? 'rgba(139,92,246,0.08)' : 'transparent'} />
                <line x1={cx} y1={y(candle.high)} x2={cx} y2={y(candle.low)} stroke={colour} strokeWidth="1.2" />
                <rect x={cx - bodyWidth / 2} y={topY} width={bodyWidth} height={bodyHeight} fill={colour} rx="1" />
              </g>
            );
          })}

          {Number.isFinite(lastClose) && showLastPrice ? (
            <g pointerEvents="none">
              <line
                x1="44"
                y1={y(lastClose)}
                x2={chartRight}
                y2={y(lastClose)}
                stroke="#A78BFA"
                strokeOpacity="0.5"
                strokeDasharray="2 3"
              />
              <text x={chartRight + 6} y={y(lastClose) + 3} fill="#C4B5FD" fontSize="9.5" fontFamily="monospace">
                {fmtPrice(lastClose, digits)}
              </text>
            </g>
          ) : null}

          {hasRsi ? (
            <g>
              <line x1="44" y1={rsiTop} x2={chartRight} y2={rsiTop} stroke="#242938" />
              {[70, 30].map((level) => (
                <g key={`rsi-${level}`}>
                  <line
                    x1="44"
                    y1={rsiY(level)}
                    x2={chartRight}
                    y2={rsiY(level)}
                    stroke="#242938"
                    strokeDasharray="2 3"
                  />
                  <text x={chartRight + 6} y={rsiY(level) + 3} fill="#71717A" fontSize="9" fontFamily="monospace">
                    {level}
                  </text>
                </g>
              ))}
              <polyline
                fill="none"
                stroke="#C4B5FD"
                strokeWidth="1.3"
                points={data
                  .map((candle, index) =>
                    Number.isFinite(Number(candle[rsiKey]))
                      ? `${48 + index * step + step / 2},${rsiY(candle[rsiKey]).toFixed(1)}`
                      : null
                  )
                  .filter(Boolean)
                  .join(' ')}
              />
              <text x="44" y={rsiTop - 3} fill="#71717A" fontSize="9" fontFamily="monospace">
                RSI
              </text>
            </g>
          ) : null}

          {/*: The crosshair is the only thing on this chart that answers a
              pointer, and it reads the same row the strip above shows. */}
          {hover != null && Number.isFinite(Number(active?.close)) ? (
            <g pointerEvents="none">
              <line
                x1={48 + hover * step + step / 2}
                y1={top}
                x2={48 + hover * step + step / 2}
                y2={height - timeAxis}
                stroke="#94A3B8"
                strokeOpacity="0.35"
                strokeDasharray="2 2"
              />
              <line
                x1="44"
                y1={y(active.close)}
                x2={chartRight}
                y2={y(active.close)}
                stroke="#94A3B8"
                strokeOpacity="0.3"
                strokeDasharray="2 2"
              />
              <circle
                cx={48 + hover * step + step / 2}
                cy={y(active.close)}
                r="3"
                fill="#C4B5FD"
                stroke="#0B0D12"
                strokeWidth="1.2"
              />
            </g>
          ) : null}

          {[0, Math.floor(data.length / 2), data.length - 1].map((index) => (
            <text key={index} x={48 + index * step + step / 2} y={height - 4} textAnchor="middle" fill="#9CA3AF" fontSize="9.5" fontFamily="monospace">
              {shortTime(data[index].timestamp)}
            </text>
          ))}
        </svg>
      </div>

      <div className="flex flex-wrap gap-3 text-[10px] text-muted font-mono">
        <span className="text-violet-400">— EMA20</span>
        <span className="text-sky-400">— EMA50</span>
        <span className="text-amber-400">-- EMA200</span>
        {hasRsi ? <span className="text-violet-300">— RSI(14)</span> : null}
        {Number.isFinite(lastClose) ? <span className="text-violet-300">-- last {fmtPrice(lastClose, digits)}</span> : null}
        <span>candles: {data.length} shown of {candles.length}</span>
      </div>
    </div>
  );
}

export function EquityArea({
  data,
  dataKey = 'equity',
  colour = '#8B5CF6',
  height = 200,
  label = 'Equity curve',
}) {
  if (!data?.length) {
    return <div className="h-48 grid place-items-center text-xs text-muted">No equity history yet.</div>;
  }
  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data} {...chartA11y(label)}>
          <defs>
            <linearGradient id={`grad-${dataKey}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="5%" stopColor={colour} stopOpacity={0.35} />
              <stop offset="95%" stopColor={colour} stopOpacity={0} />
            </linearGradient>
          </defs>
          <CartesianGrid strokeDasharray="3 3" stroke="#1C202E" />
          <XAxis dataKey="label" stroke="#71717A" fontSize={10} />
          <YAxis stroke="#71717A" fontSize={10} domain={['auto', 'auto']} width={64} />
          <Tooltip contentStyle={TOOLTIP_STYLE} />
          <Area type="monotone" dataKey={dataKey} stroke={colour} strokeWidth={2} fill={`url(#grad-${dataKey})`} />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

export function SignedBars({
  data,
  dataKey = 'value',
  labelKey = 'label',
  height = 200,
  label = 'Signed value per period',
  emptyLabel = 'No daily P&L yet.',
}) {
  if (!data?.length) {
    return <div className="h-48 grid place-items-center text-xs text-muted">{emptyLabel}</div>;
  }
  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} {...chartA11y(label)}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1C202E" />
          <XAxis dataKey={labelKey} stroke="#71717A" fontSize={10} />
          <YAxis stroke="#71717A" fontSize={10} width={56} />
          <Tooltip contentStyle={TOOLTIP_STYLE} />
          <ReferenceLine y={0} stroke="#3F3F46" />
          <Bar dataKey={dataKey} radius={[3, 3, 0, 0]}>
            {data.map((entry, index) => (
              <Cell key={index} fill={Number(entry[dataKey]) >= 0 ? '#10B981' : '#F43F5E'} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function SimpleLine({
  data,
  dataKey,
  labelKey = 'label',
  colour = '#38BDF8',
  height = 200,
  label = 'Line series over time',
}) {
  if (!data?.length) {
    return <div className="h-48 grid place-items-center text-xs text-muted">No series to plot.</div>;
  }
  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} {...chartA11y(label)}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1C202E" />
          <XAxis dataKey={labelKey} stroke="#71717A" fontSize={10} />
          <YAxis stroke="#71717A" fontSize={10} width={56} domain={['auto', 'auto']} />
          <Tooltip contentStyle={TOOLTIP_STYLE} />
          <Line type="monotone" dataKey={dataKey} stroke={colour} strokeWidth={2} dot={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

/**
 * Strategy centre.
 *
 * The backend exposes exactly one implemented strategy. This page shows that
 * fact, its documented parameters, and the prototype concepts clearly separated
 * as NOT implemented. Toggles that cannot change server behaviour are not shown.
 */
import { useApi } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { Badge, Button, Callout, Card, ErrorNote, SectionHeader } from '../components/ui.jsx';
import { titleCase } from '../lib/format.js';

const CONCEPTS = [
  {
    name: 'RSI Reversal',
    description: 'Mean reversion at RSI extremes near structure, inside a range regime.',
    indicators: ['RSI 14', 'Bollinger Bands', 'Support / resistance'],
    blocked: 'No implementation or tests in this repository.',
  },
  {
    name: 'MACD Momentum',
    description: 'Impulse shifts via MACD histogram expansion and zero-line crossings.',
    indicators: ['MACD 12/26/9', 'EMA 200', 'ATR 14'],
    blocked: 'No implementation or tests in this repository.',
  },
  {
    name: 'Breakout',
    description: 'Volatility expansion out of a tight consolidation range.',
    indicators: ['Bollinger bandwidth', 'ATR 14', 'Session high/low'],
    blocked: 'Concept only; requires a session calendar that the backend does not model yet.',
  },
  {
    name: 'Trend pullback',
    description: 'Controlled counter-trend retracement inside an established trend.',
    indicators: ['EMA 20', 'EMA 50', 'Stochastic RSI'],
    blocked: 'Not implemented; the implemented trend strategy is EMA/RSI/ADX only.',
  },
  {
    name: 'Multi-indicator confirmation',
    description: 'Requires trend, momentum and volatility to agree on the signal bar.',
    indicators: ['EMA 50', 'RSI 14', 'MACD', 'ADX 14'],
    blocked: 'Concept only; scoring exists but is not wired into an execution path.',
  },
  {
    name: 'Hybrid regime switch',
    description: 'Switches between trend following and mean reversion on ADX.',
    indicators: ['ADX 14', 'EMA 50', 'RSI 14', 'ATR 14'],
    blocked: 'Concept only; no regime classifier in the codebase.',
  },
];

export default function Strategies({ meta, navigate, notify }) {
  const backtests = useApi(() => endpoints.backtests(), []);
  const latest = (backtests.data?.runs || [])[0] || null;
  const params = latest?.params?.config || null;

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Strategy centre"
        subtitle="One deterministic strategy is implemented and tested. Everything else on this page is an unevaluated concept."
        badge={<Badge variant="success">1 IMPLEMENTED</Badge>}
        right={
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={() => navigate('settings')}>
              Configure in settings
            </Button>
            <Button variant="secondary" onClick={() => navigate('backtesting')}>
              Open backtesting lab
            </Button>
          </div>
        }
      />

      <ErrorNote error={backtests.error} onRetry={backtests.refresh} />

      <Card className="p-4 border-violet-500/40 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-sm font-semibold">{titleCase(meta?.strategy || 'ema_trend_rsi_adx')}</h2>
              <Badge variant="success">IMPLEMENTED</Badge>
              <Badge variant="purple">DETERMINISTIC</Badge>
            </div>
            <p className="text-xs text-zinc-400 mt-1 max-w-3xl">
              EMA 50/200 trend filter with an EMA50 reclaim trigger, RSI(14) momentum window, ADX(14) strength floor,
              1.5 × ATR stop and a 2R target. Evaluated on closed bars only; the same inputs always produce the same
              signal.
            </p>
          </div>
          <Button variant="secondary" onClick={() => navigate('intelligence')}>Inspect indicators</Button>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
          {[
            ['EMA fast / slow', `${params?.ema_fast ?? 50} / ${params?.ema_slow ?? 200}`],
            ['RSI window (buy)', params ? `${params.rsi_buy_range?.[0]}–${params.rsi_buy_range?.[1]}` : '50–68'],
            ['ADX floor', params?.adx_min ?? 20],
            ['ATR stop multiple', params?.atr_stop_mult ?? 1.5],
            ['Reward target', `${params?.reward_risk_target ?? 2.0}R`],
            ['Pullback lookback', `${params?.pullback_lookback ?? 8} bars`],
            ['Required history', `${meta?.strategy ? 260 : 260} bars`],
            ['Parameter source', params ? 'latest backtest run' : 'documented defaults'],
          ].map(([label, value]) => (
            <div key={label} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-[10px] uppercase text-zinc-500">{label}</div>
              <div className="font-mono text-zinc-200 mt-0.5">{value}</div>
            </div>
          ))}
        </div>

        <Callout tone="warning" title="Changing parameters is a code change, not a toggle">
          The API has no endpoint that mutates strategy parameters, so this console deliberately offers no such
          control. Parameter experiments belong in the backtesting lab, and a result there is not evidence of edge.
        </Callout>
      </Card>

      <div>
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-sm font-semibold">Prototype concepts (not implemented)</h2>
          <Badge variant="neutral">{CONCEPTS.length} entries</Badge>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {CONCEPTS.map((concept) => (
            <Card key={concept.name} className="p-4 space-y-2">
              <div className="flex items-start justify-between gap-2">
                <h3 className="text-sm font-semibold">{concept.name}</h3>
                <Badge variant="warning">NOT IMPLEMENTED</Badge>
              </div>
              <p className="text-xs text-zinc-400">{concept.description}</p>
              <div className="text-[11px] text-zinc-500">
                <span className="text-zinc-400">Indicators:</span> {concept.indicators.join(', ')}
              </div>
              <div className="text-[11px] text-amber-200/80 bg-amber-500/10 border border-amber-500/25 rounded p-2">
                {concept.blocked}
              </div>
              <Button
                variant="secondary"
                className="w-full"
                onClick={() =>
                  notify('Not implemented: this concept cannot be enabled from the console', 'warning')
                }
              >
                Why can&apos;t I enable it?
              </Button>
            </Card>
          ))}
        </div>
      </div>
    </div>
  );
}

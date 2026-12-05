/**
 * What the strategy concludes about this market, and why.
 *
 * The page could already show indicators; it could not show the *judgement* those
 * indicators feed. This panel runs the same scan the engines run
 * (`POST /api/analysis/scan`) and reports three things the operator cannot get
 * anywhere else on one screen: the gate's verdict, the evidence behind it with each
 * factor's contribution, and the blockers that stopped it.
 *
 * It never approves or places anything. The verdict comes from the server's own
 * risk gate, and the panel repeats the gate's `execution: NONE` rather than
 * paraphrasing it.
 */
import { AlertTriangle, Ban, ScanSearch, ShieldQuestion } from 'lucide-react';
import { Badge, Button, Card, ErrorNote, Loading, StatTile } from './ui.jsx';
import { pct } from '../lib/format.js';

const DIRECTION = {
  LONG: { variant: 'success', label: 'LONG' },
  SHORT: { variant: 'danger', label: 'SHORT' },
  HOLD: { variant: 'neutral', label: 'HOLD' },
};

/** A signed contribution reads faster than a bare number. */
function contribution(value, digits = 2) {
  const number = Number(value ?? 0);
  return `${number > 0 ? '+' : ''}${number.toFixed(digits)}`;
}

function signedTone(value) {
  const number = Number(value ?? 0);
  if (number > 0) return 'text-emerald-300';
  if (number < 0) return 'text-rose-300';
  return 'text-muted';
}

export default function MarketVerdict({ symbol, timeframe, onRun, running, data, error }) {
  const result = data?.results?.[0] || null;
  const setup = result?.setup || null;
  const risk = result?.risk || null;
  const direction = DIRECTION[setup?.direction] || DIRECTION.HOLD;

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold flex items-center gap-2">
            <ScanSearch className="w-4 h-4 text-violet-300" /> What the strategy concludes
          </h2>
          <p className="text-[11px] text-muted max-w-2xl">
            The same scan a cycle runs: the strategy's evidence, the risk gate's verdict and the
            reasons for both. Read-only — this page cannot approve or place anything.
          </p>
        </div>
        <Button variant="secondary" onClick={onRun} disabled={running}>
          <ScanSearch className="w-3.5 h-3.5" />
          {running ? 'Evaluating…' : result ? 'Evaluate again' : `Evaluate ${symbol} ${timeframe}`}
        </Button>
      </div>

      <ErrorNote error={error} />
      {running && !result ? <Loading label="Running the scan the engines run…" /> : null}

      {!result && !running && !error ? (
        <p className="text-[11px] text-muted">
          Not evaluated yet. Evaluating writes one signal row per scan, exactly as a scheduled cycle
          would — the gates decide, and nothing is sent to a broker.
        </p>
      ) : null}

      {result ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
            <StatTile
              label="Setup"
              value={direction.label}
              sub={`confidence ${Number(setup?.confidence ?? 0).toFixed(2)} (ordinal)`}
              tone={setup?.direction === 'LONG' ? 'positive' : setup?.direction === 'SHORT' ? 'negative' : 'neutral'}
              title="confidence is ordinal 0–1, not a probability"
            />
            <StatTile label="Factors available" value={setup?.available_factors ?? '—'} sub="at this bar" />
            <StatTile
              label="Gate verdict"
              value={risk?.display_code || '—'}
              sub={risk?.approved ? 'approved for paper' : 'no order path'}
              tone={risk?.approved ? 'positive' : 'warning'}
            />
            <StatTile label="Execution" value="NONE" sub={result.execution || 'research only'} />
          </div>

          {result.data?.stale ? (
            <p className="text-[11px] text-rose-300/90 flex items-start gap-1.5">
              <AlertTriangle className="w-3 h-3 mt-0.5 shrink-0" />
              <span>
                This verdict is on a {Math.round(result.data.data_age_minutes ?? 0)}-minute-old bar, so a
                live cycle would refuse it as <span className="font-mono">STALE_DATA</span> regardless of
                the evidence.
              </span>
            </p>
          ) : null}

          {setup?.blockers?.length ? (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] uppercase tracking-wide text-muted mr-1 inline-flex items-center gap-1">
                <Ban className="w-3 h-3" /> blockers
              </span>
              {setup.blockers.map((blocker) => (
                <Badge key={blocker} variant="warning" className="font-mono">
                  {blocker}
                </Badge>
              ))}
            </div>
          ) : null}

          {risk?.reasons?.length ? (
            <ul className="text-[11px] text-zinc-300 space-y-0.5">
              {risk.reasons.map((reason) => (
                <li key={reason} className="flex items-start gap-1.5">
                  <ShieldQuestion className="w-3 h-3 mt-0.5 shrink-0 text-muted" />
                  {reason}
                </li>
              ))}
            </ul>
          ) : null}

          {setup?.evidence?.length ? (
            <div>
              <div className="hidden sm:grid grid-cols-[1fr_5rem_6rem_2fr] gap-x-3 text-[10px] uppercase tracking-wide text-muted border-b border-[#1B1F2C] pb-1">
                <span>factor</span>
                <span className="text-right">direction</span>
                <span className="text-right">contribution</span>
                <span>detail</span>
              </div>
              <div className="divide-y divide-[#181C28]">
                {setup.evidence.map((item) => (
                  <div
                    key={item.factor}
                    className="grid grid-cols-2 sm:grid-cols-[1fr_5rem_6rem_2fr] gap-x-3 gap-y-0.5 py-1.5 text-[11px]"
                  >
                    <span className="font-mono text-zinc-200 col-span-2 sm:col-span-1">{item.factor}</span>
                    <span className={`sm:text-right font-mono ${signedTone(item.direction)}`}>
                      <span className="text-[10px] uppercase text-muted mr-1 sm:hidden">dir</span>
                      {item.direction > 0 ? '↑ up' : item.direction < 0 ? '↓ down' : '· flat'}
                    </span>
                    <span className={`sm:text-right font-mono ${signedTone(item.contribution)}`}>
                      <span className="text-[10px] uppercase text-muted mr-1 sm:hidden">cont</span>
                      {contribution(item.contribution)}
                    </span>
                    <span className="text-muted col-span-2 sm:col-span-1">{item.detail}</span>
                  </div>
                ))}
              </div>
              <p className="text-[10px] text-muted mt-1.5 font-mono">
                weighted score {Number(setup.score ?? 0).toFixed(3)} · agreement{' '}
                {pct(Number(setup.agreement ?? 0) * 100, 0)} · dampener {setup.dampener ?? '—'} ·
                volatility percentile {setup.volatility_percentile ?? '—'}
              </p>
            </div>
          ) : null}
        </>
      ) : null}
    </Card>
  );
}

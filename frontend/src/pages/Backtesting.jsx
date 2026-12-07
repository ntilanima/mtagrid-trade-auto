/** Backtesting lab: real runs, honest metrics, no profitability claim. */
import { useState } from 'react';
import { FlaskConical, Play } from 'lucide-react';
import { EquityArea } from '../components/charts.jsx';
import { Badge, Button, Callout, Card, ErrorNote, Field, SectionHeader, inputClass } from '../components/ui.jsx';
import { endpoints } from '../lib/api.js';
import { useApi } from '../lib/hooks.js';
import { money, pct, timestamp } from '../lib/format.js';

//: Fallback only — the server's ``meta.timeframes`` is the list, so a timeframe
//: added to the backend appears here without a second edit.
const FALLBACK_TIMEFRAMES = ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'];

export default function Backtesting({ meta, notify }) {
  const timeframes = meta?.timeframes?.length ? meta.timeframes : FALLBACK_TIMEFRAMES;
  const runs = useApi(() => endpoints.backtests(), []);
  //: The API has always accepted ``strategy`` and refused unknown keys with a code — the
  //: page simply never offered the choice, so all 20 stored runs were one strategy.
  const strategies = useApi(() => endpoints.strategies(), []);
  //: "Source" means whose bars: the paper/shared series, a registered account's own broker
  //: feed (MT5 or cTrader), or a generated series.
  const accounts = useApi(() => endpoints.accounts(), []);
  const [result, setResult] = useState(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState(null);
  const [form, setForm] = useState({
    strategy: '',
    source: 'paper',
    symbol: meta?.default_symbol || 'EURUSD',
    timeframe: meta?.default_timeframe || 'H1',
    limit: 2000,
    starting_balance: '',
    spread_pips: '',
    commission_per_lot: '',
  });

  const update = (key, value) => setForm((prev) => ({ ...prev, [key]: value }));
  const strategyOptions = strategies.data?.strategies || [];
  const accountOptions = accounts.data?.accounts || [];
  //: Empty means "whatever the server defaults to", which is the registry's first entry; the
  //: selector shows that key rather than an empty box so the operator sees what will run.
  const strategyKey = form.strategy || strategyOptions[0]?.key || '';

  const run = async () => {
    setRunning(true);
    setError(null);
    try {
      const payload = {
        ...(strategyKey ? { strategy: strategyKey } : {}),
        ...(form.source.startsWith('account:')
          ? { account_id: form.source.slice('account:'.length) }
          : form.source === 'synthetic'
            ? { source: 'synthetic' }
            : { source: 'deployment' }),
        symbol: form.symbol,
        timeframe: form.timeframe,
        limit: Number(form.limit),
      };
      if (form.starting_balance !== '') payload.starting_balance = Number(form.starting_balance);
      if (form.spread_pips !== '') payload.spread_pips = Number(form.spread_pips);
      if (form.commission_per_lot !== '') payload.commission_per_lot = Number(form.commission_per_lot);
      const response = await endpoints.runBacktest(payload);
      setResult(response);
      await runs.refresh();
      notify(`Backtest finished: ${response.metrics.total_trades} trades · ${response.data_source}`);
    } catch (err) {
      setError(err);
    } finally {
      setRunning(false);
    }
  };

  const loadRun = async (id) => {
    setRunning(true);
    setError(null);
    try {
      setResult(await endpoints.backtest(id));
    } catch (err) {
      setError(err);
    } finally {
      setRunning(false);
    }
  };

  const metrics = result?.metrics || {};
  const curve = (result?.equity_curve || []).map((point) => ({
    label: point.timestamp?.slice(5, 10),
    equity: point.equity,
  }));

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Backtesting lab"
        subtitle={`Historical simulation of any registered strategy — ${strategyOptions.length || 'the'} in the registry. A backtest is research: it is not evidence of future profit.`}
        badge={<Badge variant="warning">SIMULATION ONLY</Badge>}
      />

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-4 p-4 space-y-3">
          <h2 className="text-sm font-semibold">Run configuration</h2>
          <Field label="Strategy" hint={strategyOptions.find((item) => item.key === strategyKey)?.name}>
            <select
              value={strategyKey}
              onChange={(e) => update('strategy', e.target.value)}
              className={inputClass}
              disabled={!strategyOptions.length}
            >
              {strategyOptions.length ? (
                strategyOptions.map((item) => (
                  <option key={item.key} value={item.key}>{item.key}</option>
                ))
              ) : (
                <option value="">loading strategies…</option>
              )}
            </select>
          </Field>
          <Field
            label="Source (whose bars)"
            hint={
              form.source.startsWith('account:')
                ? 'read through that account’s own broker session — it can differ from the shared series'
                : form.source === 'synthetic'
                  ? 'generated bars, labelled as such in the stored run'
                  : 'the shared stored series the paper engine trades'
            }
          >
            <select
              value={form.source}
              onChange={(e) => update('source', e.target.value)}
              className={inputClass}
            >
              <option value="paper">Paper · shared series</option>
              {accountOptions.map((account) => (
                <option key={account.id} value={`account:${account.id}`}>
                  {account.broker.toUpperCase()} · {account.name} · {account.environment}
                </option>
              ))}
              <option value="synthetic">Synthetic · generated</option>
            </select>
          </Field>
          <Field label="Symbol">
            <select value={form.symbol} onChange={(e) => update('symbol', e.target.value)} className={inputClass}>
              {(meta?.symbols || ['EURUSD']).map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </select>
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Timeframe">
              <select value={form.timeframe} onChange={(e) => update('timeframe', e.target.value)} className={inputClass}>
                {timeframes.map((item) => (
                  <option key={item} value={item}>{item}</option>
                ))}
              </select>
            </Field>
            <Field label="Bars (300–20 000)">
              <input type="number" min="300" max="20000" value={form.limit} onChange={(e) => update('limit', e.target.value)} className={inputClass} />
            </Field>
          </div>
          <div className="grid grid-cols-3 gap-2">
            <Field label="Start balance">
              <input type="number" placeholder="config" value={form.starting_balance} onChange={(e) => update('starting_balance', e.target.value)} className={inputClass} />
            </Field>
            <Field label="Spread pips">
              <input type="number" step="0.1" placeholder="config" value={form.spread_pips} onChange={(e) => update('spread_pips', e.target.value)} className={inputClass} />
            </Field>
            <Field label="Commission / lot">
              <input type="number" step="0.5" placeholder="config" value={form.commission_per_lot} onChange={(e) => update('commission_per_lot', e.target.value)} className={inputClass} />
            </Field>
          </div>
          <Button className="w-full" onClick={run} disabled={running}>
            <Play className="w-3.5 h-3.5" /> {running ? 'Running…' : 'Run backtest'}
          </Button>
          <p className="text-[11px] text-muted">
            Empty fields fall back to the server configuration. The backtest uses its own ledger and never moves the
            paper balance.
          </p>
          <ErrorNote error={error} />
        </Card>

        <Card className="lg:col-span-8 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">
                {result ? `${result.symbol} · ${result.timeframe} · ${result.strategy}` : 'No run loaded'}
              </h2>
              <p className="text-[11px] text-zinc-400 font-mono">
                {result
                  ? `${result.data_source} · ${result.bars} bars · ${result.label} · paper account modified: ${result.paper_account_modified}`
                  : 'Configure a run on the left, or load a stored run below.'}
              </p>
            </div>
            {result ? <Badge variant={result.data_source === 'synthetic' ? 'warning' : 'success'}>{result.data_source}</Badge> : null}
          </div>

          {result ? (
            <>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
                {[
                  ['Trades', metrics.total_trades],
                  ['Win rate', metrics.win_rate_pct != null ? pct(metrics.win_rate_pct) : '—'],
                  ['Profit factor', metrics.profit_factor ?? '—'],
                  ['Expectancy (R)', metrics.expectancy_r ?? '—'],
                  ['Max drawdown', metrics.max_drawdown_pct != null ? pct(metrics.max_drawdown_pct) : '—'],
                  ['Net profit', money(metrics.net_profit)],
                  ['Largest planned loss', metrics.largest_planned_loss != null ? money(metrics.largest_planned_loss) : '—'],
                  ['Budget breaches', metrics.risk_budget_breaches],
                ].map(([label, value]) => (
                  <div key={label} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
                    <div className="text-[10px] uppercase text-muted font-sans">{label}</div>
                    <div className="text-zinc-100 mt-0.5">{value ?? '—'}</div>
                  </div>
                ))}
              </div>

              <EquityArea data={curve} height={190} label="Backtest equity curve" />

              {result.params ? (
                <details className="text-[11px]">
                  <summary className="cursor-pointer text-zinc-400">
                    Run parameters — what makes this run reproducible
                  </summary>
                  <div className="mt-1.5 grid grid-cols-2 sm:grid-cols-4 gap-1.5 font-mono">
                    {Object.entries(result.params.config || {}).map(([key, value]) => (
                      <div key={key} className="p-1.5 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                        <span className="text-muted min-w-0 break-words">{key}</span>
                        <span className="text-zinc-200 shrink-0">
                          {Array.isArray(value) ? value.join('–') : String(value)}
                        </span>
                      </div>
                    ))}
                    {[
                      ['spread_pips', result.params.spread_pips],
                      ['commission_per_lot', result.params.commission_per_lot],
                      ['starting_balance_source', result.params.starting_balance_source],
                      ['risk_per_trade_pct', result.params.risk_per_trade_pct],
                    ].map(([key, value]) => (
                      <div key={key} className="p-1.5 rounded bg-[#0B0D12] border border-[#1E2230] flex justify-between gap-2">
                        <span className="text-muted min-w-0 break-words">{key}</span>
                        <span className="text-zinc-200 shrink-0">{value ?? '—'}</span>
                      </div>
                    ))}
                  </div>
                </details>
              ) : null}

              <div className="overflow-x-auto max-h-56 overflow-y-auto">
                <table className="w-full text-[11px] text-left font-mono">
                  <thead className="text-zinc-400 border-b border-[#1E2230] sticky top-0 bg-[#11131A]">
                    <tr>
                      <th className="p-2">Entry</th>
                      <th className="p-2">Dir</th>
                      <th className="p-2">Entry px</th>
                      <th className="p-2">Exit px</th>
                      <th className="p-2">Lots</th>
                      <th className="p-2">P&amp;L</th>
                      <th className="p-2">R</th>
                      <th className="p-2 text-right">Reason</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1E2230]">
                    {(result.trades || []).slice(0, 60).map((trade, index) => (
                      <tr key={`${trade.entry_time}-${index}`}>
                        <td className="p-2">{timestamp(trade.entry_time)}</td>
                        <td className="p-2">{trade.direction}</td>
                        <td className="p-2">{trade.entry_price}</td>
                        <td className="p-2">{trade.exit_price}</td>
                        <td className="p-2">{trade.lots}</td>
                        <td className={`p-2 ${trade.pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{trade.pnl}</td>
                        <td className="p-2">{trade.r_multiple}</td>
                        <td className="p-2 text-right font-sans">
                          <Badge variant={trade.pnl >= 0 ? 'success' : 'danger'}>{trade.exit_reason}</Badge>
                        </td>
                      </tr>
                    ))}
                    {!(result.trades || []).length ? (
                      <tr><td colSpan="8" className="p-4 text-center text-muted font-sans">No trades were taken in this window.</td></tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </>
          ) : (
            <div className="py-16 text-center text-xs text-muted">
              <FlaskConical className="w-6 h-6 mx-auto mb-2 text-muted" />
              Nothing loaded yet.
            </div>
          )}
        </Card>
      </div>

      <Callout tone="warning" title="How to read a backtest">
        Check <span className="font-mono">data_source</span> (synthetic or stored broker bars), the trade count, the max
        planned-loss ratio (must be ≤ 1.0) and the budget breaches (must be 0). A handful of trades is not evidence of
        an edge; see <span className="font-mono">docs/BACKTEST_VALIDATION.md</span> for the validation ladder.
      </Callout>

      <Card className="p-4">
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-sm font-semibold">Stored runs</h2>
          <Badge variant="neutral">{runs.data?.count ?? 0}</Badge>
        </div>
        <ErrorNote error={runs.error} onRetry={runs.refresh} />
        <div className="overflow-x-auto">
          <table className="w-full text-[11px] text-left font-mono">
            <thead className="text-zinc-400 border-b border-[#1E2230]">
              <tr>
                <th className="p-2">#</th>
                <th className="p-2">Symbol</th>
                <th className="p-2">TF</th>
                <th className="p-2">Strategy</th>
                <th className="p-2">Source</th>
                <th className="p-2">Trades</th>
                <th className="p-2">Net</th>
                <th className="p-2">Created</th>
                <th className="p-2 text-right">Load</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1E2230]">
              {(runs.data?.runs || []).map((row) => (
                <tr key={row.id}>
                  <td className="p-2">{row.id}</td>
                  <td className="p-2">{row.symbol}</td>
                  <td className="p-2">{row.timeframe}</td>
                  <td className="p-2">{row.strategy || '—'}</td>
                  <td className="p-2">{row.data_source}</td>
                  <td className="p-2">{row.metrics?.total_trades ?? '—'}</td>
                  <td className={`p-2 ${(row.metrics?.net_profit || 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                    {row.metrics?.net_profit ?? '—'}
                  </td>
                  <td className="p-2">{timestamp(row.created_at)}</td>
                  <td className="p-2 text-right font-sans">
                    <Button variant="secondary" onClick={() => loadRun(row.id)} disabled={running}>Load</Button>
                  </td>
                </tr>
              ))}
              {!(runs.data?.runs || []).length ? (
                <tr><td colSpan="8" className="p-4 text-center text-muted font-sans">No stored runs.</td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

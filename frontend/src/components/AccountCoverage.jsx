/**
 * Who can act on this market.
 *
 * Market Intelligence has no account dimension of its own — one shared feed, one
 * set of bars — so the honest question it can answer about the five scopes is
 * "which of them is even looking at this symbol and timeframe, and could it act
 * right now?". Both halves come from the server: the engines from the durable
 * command-centre snapshot, readiness from /api/status.
 *
 * A scope with no engine on this pair, and a scope whose engine is stopped, are
 * different facts and are shown as different facts.
 */
import { Users } from 'lucide-react';
import { Badge, Card } from './ui.jsx';

//: Same five scopes, same order, as Overview, Command Centre and the account tabs.
const SCOPES = [
  { id: 'paper', label: 'Paper account', kind: 'paper' },
  { id: 'ctrader_demo', label: 'cTrader demo', broker: 'ctrader', environment: 'demo' },
  { id: 'ctrader_live', label: 'cTrader live', broker: 'ctrader', environment: 'live' },
  { id: 'mt5_demo', label: 'MT5 demo', broker: 'mt5', environment: 'demo' },
  { id: 'mt5_live', label: 'MT5 live', broker: 'mt5', environment: 'live' },
];

const ENGINE_TONE = { RUNNING: 'success', PAUSED: 'warning', ERROR: 'danger', STOPPED: 'neutral' };

const READINESS_TONE = {
  READY: 'success',
  NO_SESSION: 'warning',
  NO_ROUTED_ACCOUNT: 'warning',
  LIVE_TRADING_LOCKED: 'neutral',
};

export function buildCoverage(snapshot, automation, symbol, timeframe) {
  //: Engines carry ``symbols``/``timeframes``; account items carry the registry
  //: fields but not what the engine watches. Reading the pair from the account item
  //: reported "not this pair" for an engine that watches it, so both lists are used
  //: and matched on broker + environment.
  const engines = new Map(
    (snapshot?.engines?.items || []).map((engine) => [
      `${engine.account?.broker}_${engine.account?.environment}`,
      engine,
    ])
  );
  const accounts = new Map(
    (snapshot?.accounts?.items || []).map((account) => [
      `${account.broker}_${account.environment}`,
      account,
    ])
  );
  const ready = new Set(automation?.accounts?.ready || []);
  const blocked = automation?.accounts?.blocked || {};

  return SCOPES.map((scope) => {
    if (scope.kind === 'paper') {
      return {
        id: scope.id,
        label: scope.label,
        watching: null,
        note: 'the internal ledger never places a broker order',
        engine: null,
        readiness: { text: 'LEDGER ONLY', tone: 'neutral' },
        accountId: null,
        broker: null,
        environment: null,
      };
    }

    const engine = engines.get(scope.id) || null;
    const account = accounts.get(scope.id) || null;
    const symbols = engine?.symbols || [];
    const timeframes = engine?.timeframes || [];
    //: ``null`` means "no engine exists", which is not the same as "an engine
    //: exists but ignores this pair".
    const watching = engine ? symbols.includes(symbol) && timeframes.includes(timeframe) : null;

    const readiness = ready.has(scope.id)
      ? { text: 'READY', tone: 'success' }
      : blocked[scope.id]
        ? {
            text: String(blocked[scope.id]).replace(/_/g, ' '),
            tone: READINESS_TONE[blocked[scope.id]] || 'warning',
          }
        : { text: 'NOT REPORTED', tone: 'neutral' };

    return {
      id: scope.id,
      label: scope.label,
      watching,
      note: engine
        ? `${symbols.join(', ') || 'no symbols'} · ${timeframes.join(', ') || 'no timeframes'}`
        : account
          ? 'registered, no engine'
          : 'no registered account',
      engine: engine ? engine.state : null,
      readiness,
      accountId: account ? account.id : null,
      broker: scope.broker,
      environment: scope.environment,
    };
  });
}

export default function AccountCoverage({ rows, symbol, timeframe }) {
  const watchers = rows.filter((row) => row.watching === true);
  const running = watchers.filter((row) => row.engine === 'RUNNING');
  const ready = rows.filter((row) => row.readiness.text === 'READY');

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold flex items-center gap-2">
            <Users className="w-4 h-4 text-violet-300" /> Who can act on {symbol} {timeframe}
          </h2>
          <p className="text-[11px] text-muted max-w-2xl">
            The same bars reach every scope, so the question is which scopes are watching this pair and
            which could trade it right now. <span className="font-mono">watches</span> comes from the
            registered engines; <span className="font-mono">readiness</span> from{' '}
            <span className="font-mono">/api/status</span>.
          </p>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <Badge variant={watchers.length ? 'purple' : 'neutral'}>{watchers.length} of 5 watching</Badge>
          <Badge variant={ready.length ? 'success' : 'neutral'}>{ready.length} ready</Badge>
          <Badge variant={running.length ? 'success' : 'neutral'}>{running.length} engine running</Badge>
        </div>
      </div>

      <div>
        <div className="hidden sm:grid grid-cols-[1.1fr_0.8fr_1.1fr_1.4fr_1fr] gap-x-3 text-[10px] uppercase tracking-wide text-muted border-b border-[#1B1F2C] pb-1">
          <span>scope</span>
          <span>engine</span>
          <span>on this pair</span>
          <span>configured for</span>
          <span>readiness</span>
        </div>
        <div className="divide-y divide-[#181C28]">
          {rows.map((row) => (
            <div
              key={row.id}
              className="grid grid-cols-2 sm:grid-cols-[1.1fr_0.8fr_1.1fr_1.4fr_1fr] gap-x-3 gap-y-1 py-2 text-[11px] sm:items-center"
            >
              <span className="text-zinc-200 col-span-2 sm:col-span-1">{row.label}</span>
              <span>
                <span className="text-[10px] uppercase text-muted mr-1 sm:hidden">engine</span>
                {row.engine ? (
                  <Badge variant={ENGINE_TONE[row.engine] || 'neutral'}>{row.engine}</Badge>
                ) : (
                  <span className="text-muted">{row.watching === null ? '—' : 'none'}</span>
                )}
              </span>
              <span>
                <span className="text-[10px] uppercase text-muted mr-1 sm:hidden">pair</span>
                {row.watching === true ? (
                  <Badge variant="purple">watching</Badge>
                ) : row.watching === false ? (
                  <span className="text-muted">not this pair</span>
                ) : (
                  <span className="text-muted">—</span>
                )}
              </span>
              <span className="text-muted col-span-2 sm:col-span-1 font-mono text-[10px]">
                {row.note}
              </span>
              <span>
                <span className="text-[10px] uppercase text-muted mr-1 sm:hidden">readiness</span>
                <Badge variant={row.readiness.tone}>{row.readiness.text}</Badge>
              </span>
            </div>
          ))}
        </div>
      </div>
    </Card>
  );
}

/**
 * Strategy centre, read from the registry.
 *
 * This page used to describe one strategy from memory — "One deterministic strategy is
 * implemented", with parameters typed into the file. The registry serves two now, with
 * their bounds, defaults, versions and timeframes, so prose is the wrong source: it said
 * "1" when the engine could build "2", and nothing here could tell you whether the value
 * an engine actually uses matches what the strategy declares.
 *
 * What the page shows, all of it from the server:
 *
 *  - every registered strategy, with the parameters it declares (bounds, defaults, kind);
 *  - the *active* runtime value beside each declared default, so a difference is visible;
 *  - which accounts have an engine registered against each strategy, and in what state;
 *  - any stored strategy key the registry does not know — an engine with one cannot start.
 *
 * There is no separate roadmap list any more. It used to carry five concepts marked "not
 * implemented" — RSI reversal, MACD momentum, breakout, multi-indicator confirmation and
 * hybrid regime switching — which are now registered strategies with parameters, tests and
 * an assignment path, so they appear in the list above like any other. Prose claiming a
 * strategy does not exist is as misleading as prose claiming it does.
 */
import { useApi } from '../lib/hooks.js';
import { endpoints } from '../lib/api.js';
import { Badge, Button, Card, Callout, ErrorNote, Loading, SectionHeader } from '../components/ui.jsx';

/** A declared bound rendered honestly: "2 – 400 (step 1)", or "unbounded". */
function describeBounds(parameter) {
  const { min, max, step } = parameter;
  if (min == null && max == null) return 'unbounded';
  const range = `${min ?? '−∞'} – ${max ?? '∞'}`;
  return step ? `${range} (step ${step})` : range;
}

function ParameterRow({ parameter, active }) {
  const configured = active != null && String(active) !== String(parameter.default);
  return (
    <div className="grid grid-cols-2 sm:grid-cols-[1.4fr_0.8fr_1fr_1fr_1fr] gap-x-3 gap-y-0.5 py-1.5 border-t border-[#181C28] text-[11px]">
      <span className="col-span-2 sm:col-span-1">
        <span className="text-zinc-200">{parameter.label}</span>
        <span className="block text-[10px] text-muted font-mono">{parameter.name}</span>
      </span>
      <span className="text-muted font-mono">
        <span className="text-[10px] uppercase mr-1 sm:hidden">type</span>
        {parameter.kind}
      </span>
      <span className="font-mono text-zinc-300">
        <span className="text-[10px] uppercase text-muted mr-1 sm:hidden">default</span>
        {String(parameter.default)}
      </span>
      <span className="font-mono">
        <span className="text-[10px] uppercase text-muted mr-1 sm:hidden">active</span>
        {active == null ? (
          <span className="text-muted">—</span>
        ) : (
          <span className={configured ? 'text-amber-300' : 'text-zinc-300'}>
            {String(active)}
            {configured ? ' ·' : ''}
          </span>
        )}
      </span>
      <span className="text-muted font-mono col-span-2 sm:col-span-1">
        <span className="text-[10px] uppercase mr-1 sm:hidden">bounds</span>
        {describeBounds(parameter)}
      </span>
    </div>
  );
}

export default function Strategies({ navigate, notify }) {
  const registry = useApi(() => endpoints.strategies(), []);
  const settings = useApi(() => endpoints.settings(), []);
  const engineSnapshot = useApi(() => endpoints.commandCentre(), [], { pollMs: 20000 });

  const strategies = registry.data?.strategies || [];
  //: The runtime section holds one value per parameter, interpreted by whichever
  //: strategy the account names — so it is shown beside the declared default, not as a
  //: second source of truth.
  const activeValues = Object.fromEntries(
    (settings.data?.sections?.strategy?.fields || []).map((field) => [field.name, field.value])
  );
  const engines = engineSnapshot.data?.engines?.items || [];
  const registeredKeys = new Set(strategies.map((item) => item.key));
  const unregistered = engines.filter((engine) => !registeredKeys.has(engine.strategy_key));

  const usersOf = (key) =>
    engines.filter((engine) => engine.strategy_key === key).map((engine) => ({
      name: engine.account?.name || engine.account_id,
      state: engine.state,
    }));

  return (
    <div className="space-y-5">
      <SectionHeader
        title="Strategy centre"
        subtitle="Every strategy the engine can build, with the parameters each one declares and the value the runtime currently holds. Read from the registry, not from prose."
        badge={<Badge variant={strategies.length ? 'success' : 'warning'}>{strategies.length || '—'} REGISTERED</Badge>}
        right={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" onClick={() => navigate('settings', { tab: 'strategy' })}>
              Configure in settings
            </Button>
            <Button variant="secondary" onClick={() => navigate('backtesting')}>
              Backtesting lab
            </Button>
          </div>
        }
      />

      <ErrorNote error={registry.error || settings.error} onRetry={registry.refresh} />
      {registry.loading && !strategies.length ? <Loading label="Reading the strategy registry…" /> : null}

      {unregistered.length ? (
        <Callout tone="danger" title="An engine names a strategy the registry does not have">
          {unregistered.map((engine) => (
            <span key={engine.engine_id} className="block font-mono text-[11px]">
              {engine.account?.name || engine.account_id}: strategy_key {JSON.stringify(engine.strategy_key)} — it
              cannot build a strategy, so it cannot start.
            </span>
          ))}
        </Callout>
      ) : null}

      {strategies.map((spec) => {
        const users = usersOf(spec.key);
        return (
          <Card key={spec.key} className="p-4 space-y-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <h2 className="text-sm font-semibold">{spec.name}</h2>
                  <Badge variant="success">IMPLEMENTED</Badge>
                  <Badge variant="purple" className="font-mono">v{spec.version}</Badge>
                  {(spec.tags || []).map((tag) => (
                    <Badge key={tag} variant="neutral">
                      {tag}
                    </Badge>
                  ))}
                </div>
                <p className="text-[11px] text-muted font-mono mt-0.5">{spec.key}</p>
                <p className="text-xs text-zinc-400 mt-1 max-w-3xl">{spec.description}</p>
              </div>
              <div className="flex flex-wrap gap-2">
                <Button
                  variant="secondary"
                  onClick={() => navigate('intelligence')}
                >
                  Inspect indicators
                </Button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted">
              <span>
                timeframes{' '}
                <span className="font-mono text-zinc-300">{(spec.supported_timeframes || []).join(', ') || '—'}</span>
              </span>
              <span>
                needs <span className="font-mono text-zinc-300">{spec.min_history}</span> bars of history
              </span>
              <span>
                reads <span className="font-mono text-zinc-300">{(spec.required_data || []).join(', ') || '—'}</span>
              </span>
              <span>
                in use by{' '}
                {users.length ? (
                  users.map((user) => (
                    <span key={user.name} className="font-mono text-zinc-300">
                      {user.name} ({user.state})
                    </span>
                  ))
                ) : (
                  <span className="text-zinc-300">no engine</span>
                )}
              </span>
            </div>

            <div>
              <div className="hidden sm:grid grid-cols-[1.4fr_0.8fr_1fr_1fr_1fr] gap-x-3 text-[10px] uppercase tracking-wide text-muted border-b border-[#1B1F2C] pb-1">
                <span>parameter</span>
                <span>type</span>
                <span>declared default</span>
                <span>active value</span>
                <span>bounds</span>
              </div>
              {(spec.parameters || []).map((parameter) => (
                <ParameterRow
                  key={parameter.name}
                  parameter={parameter}
                  active={activeValues[parameter.name]}
                />
              ))}
            </div>

            <p className="text-[11px] text-muted">
              An amber active value differs from the declared default. The runtime holds one value per
              parameter and each strategy reads only the ones it declares, so a field belonging to another
              strategy is ignored rather than applied.
            </p>
          </Card>
        );
      })}
    </div>
  );
}

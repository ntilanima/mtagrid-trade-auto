/**
 * The safety strip. Every value here comes from /api/status.
 *
 * It never infers a control state: if the server cannot answer, the panel says
 * so and tells the operator to treat the deployment as halted, which is the
 * same fail-closed posture the backend takes.
 */
import { AlertTriangle, Lock, RefreshCw, ShieldCheck } from 'lucide-react';
import { Badge, Button, Card } from './ui.jsx';
import { ROUTABLE_BROKERS, routingLabel } from '../lib/brokers.js';
import { relativeAge, titleCase } from '../lib/format.js';

function Cell({ label, value, tone = 'neutral', icon, title }) {
  const toneClass = {
    neutral: 'text-zinc-300 border-[#222636]',
    danger: 'text-rose-300 border-rose-500/30',
    warning: 'text-amber-300 border-amber-500/30',
    success: 'text-emerald-300 border-emerald-500/30',
    violet: 'text-violet-300 border-violet-500/30',
  }[tone];
  return (
    <div
      className={`px-2.5 py-1.5 rounded bg-[#0B0D12] border flex items-center justify-between gap-1.5 ${toneClass}`}
      title={title}
    >
      <span className="text-zinc-400">{label}</span>
      <span className="font-mono font-semibold inline-flex items-center gap-1">
        {icon}
        {value}
      </span>
    </div>
  );
}

export default function SafetyPanel({ status, error, loading, onRefresh }) {
  const live = status?.live_trading;
  const execution = status?.execution;
  const killSwitch = status?.kill_switch;
  const market = status?.market_data;
  const security = status?.security;
  const halted = Boolean(killSwitch?.halted);
  const unavailable = killSwitch?.available === false || Boolean(error);
  const liveAuthorised = Boolean(live?.authorised);
  const authDisabled = security ? security.api_auth_enabled === false : false;
  const stale = market && market.synthetic === false && market.fresh === false;
  //: "Armed" is not enough: the layer can be enabled while routing, an approval
  //: or an adapter state leaves no broker able to take the order. Naming the
  //: brokers that would actually receive one is the honest version of the cell.
  const effectiveBrokers = ROUTABLE_BROKERS.filter(
    (name) => execution?.brokers?.[name]?.effective
  );
  const layerValue = !execution?.layer_enabled
    ? 'DISABLED'
    : !execution?.permits_orders
      ? 'REFUSED'
      : `ARMED · ${effectiveBrokers.length ? effectiveBrokers.map((n) => n.toUpperCase()).join('+') : 'NO BROKER ROUTED'}`;
  const routing = execution?.routing;

  return (
    <Card className="p-3.5 sm:p-4 border-violet-500/25 bg-gradient-to-r from-[#11131C] via-[#131420] to-[#11131A]">
      <div className="flex flex-col xl:flex-row xl:items-center xl:justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <div className="p-2 rounded-lg bg-violet-500/15 text-violet-300 border border-violet-500/30 shrink-0">
            <ShieldCheck className="w-4 h-4" />
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              {/* A heading, not a span: this is the first labelled section of
                  every page, and an outline that starts at the page title hides
                  it from anyone navigating by headings. */}
              <h2 className="text-xs font-semibold uppercase tracking-wider text-zinc-200">
                Execution safety &amp; architecture boundary
              </h2>
              <Badge variant="purple">server-enforced</Badge>
            </div>
            <p className="text-[11px] text-zinc-400 mt-0.5 max-w-xl">
              Analysis → signals → risk approval → execution. The browser enforces nothing: every value
              below is read from <span className="font-mono">/api/status</span>.
            </p>
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-2 xl:grid-cols-4 gap-2 text-[11px] min-w-0">
          <Cell
            label="Environment"
            value={`${titleCase(status?.environment || '—').toUpperCase()} · ${(status?.trading_mode || '—').toUpperCase()}`}
            tone={status?.environment === 'production' ? 'violet' : 'neutral'}
            title="Deployment environment and the trading mode it enforces"
          />
          <Cell
            label="Live trading"
            value={liveAuthorised ? 'AUTHORISED' : 'LOCKED'}
            tone={liveAuthorised ? 'danger' : 'danger'}
            icon={<Lock className="w-3 h-3" />}
          />
          <Cell
            label="Execution layer"
            value={layerValue}
            tone={execution?.layer_enabled ? (effectiveBrokers.length ? 'warning' : 'neutral') : 'neutral'}
          />
          <Cell
            label="Kill switch"
            value={unavailable ? 'UNREADABLE' : halted ? 'ENGAGED' : 'RELEASED'}
            tone={unavailable || halted ? 'danger' : 'success'}
          />
        </div>
      </div>

      <div className="mt-3 pt-2.5 border-t border-[#1E2230] flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono">
        <div className="flex items-center gap-2 flex-wrap">
          <span className={authDisabled ? 'text-amber-300' : 'text-zinc-400'}>
            API AUTH: {security ? (security.api_auth_enabled ? 'REQUIRED' : 'DISABLED (LOCAL DEV)') : 'UNKNOWN'}
          </span>
          <span className="text-muted">|</span>
          <span className={stale ? 'text-rose-400 font-semibold' : 'text-zinc-400'}>
            DATA: {market?.provider?.name || 'unknown'}
            {market?.synthetic ? ' · SIMULATED' : ''}
            {market?.latest_bar ? ` · newest ${market.timeframe} bar ${relativeAge(market.age_minutes)} old` : ''}
            {stale ? ' — STALE, ENTRIES BLOCKED' : ''}
          </span>
          <span className="text-muted">|</span>
          <span className={routing === 'hybrid' ? 'text-violet-300' : 'text-zinc-400'}>
            ROUTING: {routingLabel(routing).toUpperCase()} · DUAL {execution?.dual_execution ? 'ON' : 'OFF'}
          </span>
          <span className="text-muted">|</span>
          <span
            className="text-muted"
            title={status?.risk_policy ? `${status.risk_policy.risk_per_trade_pct}% per trade, ${status.risk_policy.daily_loss_limit_pct}% daily loss limit, ${status.risk_policy.max_drawdown_pct}% maximum drawdown` : 'risk policy unavailable'}
          >
            RISK {status?.risk_policy ? `${status.risk_policy.risk_per_trade_pct} / ${status.risk_policy.daily_loss_limit_pct} / ${status.risk_policy.max_drawdown_pct}%` : '—'}
          </span>
        </div>
        <Button variant="secondary" onClick={onRefresh} disabled={loading}>
          <RefreshCw className={`w-3 h-3 ${loading ? 'animate-spin' : ''}`} /> Refresh
        </Button>
      </div>

      {error ? (
        <div className="mt-2.5 p-2.5 rounded-lg border border-rose-500/30 bg-rose-500/10 text-[11px] text-rose-200 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>
            Safety posture unavailable ({error.message}). Treat this deployment as <strong>halted</strong> until the
            status endpoint answers.
          </span>
        </div>
      ) : null}

      {halted && !unavailable ? (
        <div className="mt-2.5 p-2.5 rounded-lg border border-rose-500/30 bg-rose-500/10 text-[11px] text-rose-200">
          Trading is halted ({killSwitch.reason || 'operator'}). New orders and paper entries are refused; protective
          management and reconciliation keep working.
        </div>
      ) : null}

      {liveAuthorised ? (
        <div className="mt-2.5 p-2.5 rounded-lg border border-rose-500/40 bg-rose-500/15 text-[11px] text-rose-100 font-semibold">
          LIVE TRADING IS AUTHORISED by server configuration. This build does not support live execution and the
          adapters refuse a live account — stop and review before continuing.
        </div>
      ) : null}
    </Card>
  );
}

/**
 * MtaaGrid Auto — operator console shell.
 *
 * Navigation, correlation with the backend's safety posture, and the API-key
 * prompt live here. No page can act on the broker unless the server says the
 * control is enabled, and the shell re-reads that verdict every 15 seconds.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Bell,
  Bot,
  Cable,
  Calendar,
  CandlestickChart,
  ChevronLeft,
  ChevronRight,
  Cpu,
  FlaskConical,
  LayoutDashboard,
  LineChart,
  ListChecks,
  Lock,
  LogOut,
  Menu,
  PieChart,
  Radar,
  Radio,
  ScrollText,
  Server,
  Settings as SettingsIcon,
  ShieldAlert,
  UserRound,
  Wallet,
  X,
} from 'lucide-react';
import LoginDialog from './components/LoginDialog.jsx';
import LockScreen from './components/LockScreen.jsx';
import SafetyPanel from './components/SafetyPanel.jsx';
import { Badge, Button, Card, Modal, inputClass } from './components/ui.jsx';
import {
  api,
  clearTokens,
  endpoints,
  getApiKey,
  getRefreshToken,
  getStoredUser,
  hasUserToken,
  setApiKey,
  clearApiKey,
  setTokens,
} from './lib/api.js';
import { routingLabel } from './lib/brokers.js';
import { useApi } from './lib/hooks.js';
import { logEvent } from './lib/sessionLog.js';

import CommandCentre from './pages/CommandCentre.jsx';
import Engines from './pages/Engines.jsx';
import Overview from './pages/Overview.jsx';
import Intelligence from './pages/Intelligence.jsx';
import LiveMarket from './pages/LiveMarket.jsx';
import Signals from './pages/Signals.jsx';
import Strategies from './pages/Strategies.jsx';
import Automation from './pages/Automation.jsx';
import ExecutionCentre from './pages/ExecutionCentre.jsx';
import Terminal from './pages/Terminal.jsx';
import Brokers from './pages/Brokers.jsx';
import Accounts from './pages/Accounts.jsx';
import Risk from './pages/Risk.jsx';
import Backtesting from './pages/Backtesting.jsx';
import Analytics from './pages/Analytics.jsx';
import CalendarPage from './pages/CalendarPage.jsx';
import Notifications from './pages/Notifications.jsx';
import Logs from './pages/Logs.jsx';
import Settings from './pages/Settings.jsx';

const AUTOMATION_CHIP = {
  ready: { label: 'AUTOMATION READY', variant: 'success' },
  idle: { label: 'AUTOMATION IDLE', variant: 'neutral' },
  halted: { label: 'TRADING HALTED', variant: 'danger' },
};

const BROKER_LABEL = { mt5: 'MT5', ctrader: 'cTrader' };

/** "cTrader+MT5 DEMO" from the ready scope ids, or NO ORDER PATH. */
function orderPathLabel(ready = []) {
  if (!ready.length) return 'NO ORDER PATH';
  const brokers = [...new Set(ready.map((id) => id.split('_')[0]))].map(
    (broker) => BROKER_LABEL[broker] || broker.toUpperCase()
  );
  const environments = [...new Set(ready.map((id) => id.split('_')[1]))].map((env) =>
    env.toUpperCase()
  );
  return `${brokers.join('+')} ${environments.join('/')} `;
}

/**
 * One line per account for the chip tooltip.
 *
 * Paper is listed but marked as not part of readiness: the header must speak
 * for all five accounts, not just the ledger.
 */
function accountsSummary(automation) {
  const accounts = automation?.accounts || {};
  const ready = new Set(accounts.ready || []);
  const blocked = accounts.blocked || {};
  const lines = ['paper: internal ledger (never places a broker order)'];
  const scopeIds = Object.keys(blocked).concat([...ready]);
  for (const id of scopeIds) {
    lines.push(`${id}: ${ready.has(id) ? 'ready' : blocked[id]}`);
  }
  const scheduler = automation?.scheduler;
  if (scheduler) {
    lines.push(
      scheduler.running
        ? `loop: running every ${scheduler.interval_seconds}s (${scheduler.ticks} ticks, last ${scheduler.last_reason || 'pending'})`
        : scheduler.enabled
          ? 'loop: enabled but not running'
          : 'loop: disabled (manual cycles only)'
    );
  }
  return lines.join('\n');
}

const NAV_ITEMS = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'command-centre', label: 'Command Centre', icon: Radar },
  { id: 'engines', label: 'Engine Fleet', icon: Server },
  { id: 'intelligence', label: 'Market Intelligence', icon: LineChart },
  { id: 'live-market', label: 'Live Market', icon: Activity },
  { id: 'signals', label: 'Trading Signals', icon: Radio },
  { id: 'strategies', label: 'Strategy Center', icon: Cpu },
  { id: 'automation', label: 'Automated Trading', icon: Bot },
  { id: 'execution', label: 'Execution Centre', icon: ListChecks },
  { id: 'terminal', label: 'Trade Terminal', icon: CandlestickChart },
  { id: 'brokers', label: 'Broker Connections', icon: Cable },
  { id: 'accounts', label: 'Accounts', icon: Wallet },
  { id: 'risk', label: 'Risk Management', icon: ShieldAlert },
  { id: 'backtesting', label: 'Backtesting', icon: FlaskConical },
  { id: 'analytics', label: 'Portfolio Analytics', icon: PieChart },
  { id: 'calendar', label: 'Economic Calendar', icon: Calendar },
  { id: 'notifications', label: 'Notifications', icon: Bell },
  { id: 'logs', label: 'Activity & Audit Logs', icon: ScrollText },
  { id: 'settings', label: 'Settings', icon: SettingsIcon },
];

//: The first nav item is the home page. Overview answers "where do I stand?"
//: before any page answers "what is every knob set to?".
const DEFAULT_PAGE = NAV_ITEMS[0].id;
const PAGE_IDS = new Set(NAV_ITEMS.map((item) => item.id));

/**
 * The page named by the URL hash, or the home page.
 *
 * There is no router: the hash is the only navigation state that survives a
 * reload, and the installed PWA's shortcuts (`/app/#risk`) are exactly such a
 * URL. An unknown or empty hash opens the home page rather than a blank panel.
 */
function pageFromHash() {
  const id = window.location.hash.replace(/^#\/?/, '').toLowerCase();
  return PAGE_IDS.has(id) ? id : DEFAULT_PAGE;
}

export default function App() {
  //: The console opens on Overview, or on whatever page the URL names — an
  //: installed shortcut (`/app/#risk`) and a reload both land where the operator
  //: expects instead of silently resetting to home.
  const [page, setPage] = useState(pageFromHash);
  //: Cross-page handoff ("open these signals for EURUSD H1"). Kept in one place
  //: so a page can preselect, and cleared when navigation carries no context.
  const [focus, setFocus] = useState(null);
  const navigate = useCallback((next, params) => {
    setFocus(params || null);
    setPage(next);
    // Assigning the hash pushes a history entry, so the browser's Back button
    // returns to the previous page. Navigating to the page already shown must not
    // push a second identical entry.
    const target = `#${next}`;
    if (window.location.hash !== target) window.location.hash = target;
  }, []);

  //: The URL and the page follow each other in both directions: a shortcut or the
  //: browser's Back button changes the page, and the address bar never claims a
  //: page that is not on screen.
  useEffect(() => {
    const onHashChange = () => {
      setFocus(null);
      setPage(pageFromHash());
    };
    window.addEventListener('hashchange', onHashChange);
    const home = pageFromHash();
    if (window.location.hash !== `#${home}`) {
      window.history.replaceState(null, '', `#${home}`);
    }
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const drawerRef = useRef(null);
  const drawerCloseRef = useRef(null);

  //: A drawer covering the page must be dismissable from the keyboard, and must
  //: take focus while it is open: otherwise Tab walks the header the drawer is
  //: covering, and Escape does nothing on a phone with a keyboard attached.
  useEffect(() => {
    if (!mobileOpen) return undefined;
    drawerCloseRef.current?.focus();
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        setMobileOpen(false);
        return;
      }
      if (event.key !== 'Tab' || !drawerRef.current) return;
      //: Keep Tab inside the open drawer rather than letting it reach the page
      //: underneath, which the operator cannot see.
      const focusable = drawerRef.current.querySelectorAll(
        'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
      );
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [mobileOpen]);
  const [toast, setToast] = useState(null);
  const [keyDialog, setKeyDialog] = useState(false);
  const [keyDraft, setKeyDraft] = useState('');
  //: A user session, when this deployment has one. ``authEpoch`` re-runs the
  //: shell's queries after a sign-in or sign-out so every page refetches with
  //: the credential it now holds.
  const [authEpoch, setAuthEpoch] = useState(0);
  const [session, setSession] = useState(() => (hasUserToken() ? getStoredUser() : null));
  const [loginDialog, setLoginDialog] = useState(false);
  //: Whether this tab holds the deployment API key (machine authority). It is a
  //: separate credential from a user token and keeps the console unlocked.
  const [apiKeyPresent, setApiKeyPresent] = useState(() => Boolean(getApiKey()));
  //: Which form the lock screen should open: 'login' or 'register'.
  const [authIntent, setAuthIntent] = useState('login');

  //: Public and unauthenticated on purpose: the console cannot decide which
  //: sign-in surface to draw from a 401 it has not yet received.
  const posture = useApi(() => endpoints.authPosture(), [authEpoch]);
  const signedIn = Boolean(session && hasUserToken());
  const postureReady = !posture.loading;
  const postureFailed = Boolean(posture.error);
  const apiKeyRequired = Boolean(posture.data?.api_key_required);
  //: Locked until a credential is present. While locked the protected queries are
  //: disabled, so a signed-out browser does not poll /api/status for 401s behind
  //: the lock screen.
  const credentialPresent = signedIn || apiKeyPresent;
  const locked = credentialPresent
    ? false
    : postureReady
      ? apiKeyRequired || postureFailed
      : true;
  const status = useApi(() => endpoints.status(), [authEpoch], {
    pollMs: 15000,
    enabled: !locked,
  });
  const meta = useApi(() => endpoints.meta(), [authEpoch], { enabled: !locked });

  const notify = useCallback((message, tone = 'info') => {
    logEvent(tone === 'error' ? 'error' : 'console', message);
    setToast({ message, tone, at: Date.now() });
    window.clearTimeout(notify._timer);
    notify._timer = window.setTimeout(() => setToast(null), 3600);
  }, []);

  const authRequired = apiKeyRequired || status.authRequired || meta.authRequired;
  const authPosture = posture.data || meta.data?.auth || status.data?.security || {};
  const userLoginAvailable = Boolean(authPosture.user_login_available);

  //: Two sign-in surfaces, never both: a deployment with user accounts gets the
  //: password form, one without gets the API-key prompt. Wait for the public
  //: posture answer before choosing: ``/api/status`` and ``/api/meta`` answer 401
  //: before any credential, and reacting to that alone opened the API-key prompt
  //: a moment before the login form — leaving both dialogs on screen, with the
  //: key prompt on top. Each branch now closes the other.
  useEffect(() => {
    if (posture.loading) return;
    if (userLoginAvailable && !signedIn) {
      setKeyDialog(false);
      setLoginDialog(true);
    } else if (authRequired && !userLoginAvailable) {
      setLoginDialog(false);
      setKeyDialog(true);
    }
  }, [posture.loading, authRequired, userLoginAvailable, signedIn]);

  const signIn = useCallback(
    (payload) => {
      setTokens(payload);
      setSession(payload?.user || getStoredUser());
      setLoginDialog(false);
      setKeyDialog(false);
      setAuthEpoch((value) => value + 1);
    },
    []
  );

  const signOut = useCallback(async () => {
    const refreshToken = getRefreshToken();
    try {
      //: Best effort: a session that cannot be told to end is still cleared
      //: locally, and the server revokes it on the next replay or expiry.
      if (refreshToken) await endpoints.authLogout(refreshToken);
    } catch {
      /* the token is dropped below either way */
    }
    clearTokens();
    setSession(null);
    setAuthEpoch((value) => value + 1);
    if (userLoginAvailable) {
      setAuthIntent('login');
      setLoginDialog(true);
    }
    notify('Signed out');
  }, [notify, userLoginAvailable]);

  const wallet = useMemo(() => status.data?.paper?.account || null, [status.data]);
  const halted = Boolean(status.data?.kill_switch?.halted);
  const liveAuthorised = Boolean(status.data?.live_trading?.authorised);
  //: Readiness comes from /api/status.automation, which resolves it from the
  //: broker account scopes. It is never inferred from the paper ledger, and a
  //: released kill switch alone does not make it "ready".
  const automation = status.data?.automation || null;
  const readyScopes = automation?.accounts?.ready || [];
  const accountMoney = automation?.accounts?.money || {};
  const automationState = AUTOMATION_CHIP[automation?.state]
    ? automation.state
    : halted
      ? 'halted'
      : 'idle';

  const applyKey = async () => {
    if (!keyDraft.trim()) return;
    setApiKey(keyDraft.trim());
    setApiKeyPresent(true);
    setKeyDialog(false);
    setKeyDraft('');
    //: Flipping ``enabled`` re-runs the protected queries; refreshing the public
    //: posture keeps the lock decision honest.
    await posture.refresh();
    notify('API key applied for this session');
  };

  const pageProps = {
    status: status.data,
    meta: meta.data,
    refreshStatus: status.refresh,
    notify,
    navigate,
    focus,
    apiKeyPresent: apiKeyPresent || !authRequired,
  };

  const renderPage = () => {
    switch (page) {
      case 'command-centre':
        return <CommandCentre {...pageProps} />;
      case 'engines':
        return <Engines {...pageProps} />;
      case 'overview':
        return <Overview {...pageProps} />;
      case 'intelligence':
        return <Intelligence {...pageProps} />;
      case 'live-market':
        return <LiveMarket {...pageProps} />;
      case 'signals':
        return <Signals {...pageProps} />;
      case 'strategies':
        return <Strategies {...pageProps} />;
      case 'automation':
        return <Automation {...pageProps} />;
      case 'execution':
        return <ExecutionCentre {...pageProps} />;
      case 'terminal':
        return <Terminal {...pageProps} />;
      case 'brokers':
        return <Brokers {...pageProps} />;
      case 'accounts':
        return <Accounts {...pageProps} />;
      case 'risk':
        return <Risk {...pageProps} />;
      case 'backtesting':
        return <Backtesting {...pageProps} />;
      case 'analytics':
        return <Analytics {...pageProps} />;
      case 'calendar':
        return <CalendarPage {...pageProps} />;
      case 'notifications':
        return <Notifications {...pageProps} />;
      case 'logs':
        return <Logs {...pageProps} />;
      case 'settings':
        return <Settings {...pageProps} />;
      default:
        return <Overview {...pageProps} />;
    }
  };

  const toastNode = toast ? (
    <div
      //: Announced rather than only drawn: the toast is the sole confirmation
      //: that a click did something, so a screen-reader user must hear it.
      role="status"
      aria-live="polite"
      className="fixed bottom-4 right-4 z-50 px-3.5 py-2.5 rounded-xl bg-[#151924] border border-violet-500/40 shadow-xl text-xs text-zinc-100 flex items-center gap-2 max-w-sm"
    >
      <span className={`w-2 h-2 rounded-full ${toast.tone === 'warning' ? 'bg-amber-400' : toast.tone === 'error' ? 'bg-rose-400' : 'bg-violet-400'}`} />
      <span>{toast.message}</span>
    </div>
  ) : null;

  const loginNode = (
    <LoginDialog
      key={authIntent}
      open={loginDialog}
      initialMode={authIntent}
      posture={authPosture}
      onSignedIn={signIn}
      onClose={() => setLoginDialog(false)}
      onUseApiKey={() => {
        setLoginDialog(false);
        setKeyDialog(true);
      }}
      notify={notify}
    />
  );

  const keyNode = (
    <Modal open={keyDialog} title="API key required" onClose={() => setKeyDialog(false)}>
      <div className="space-y-3">
        <p>
          This deployment requires <span className="font-mono">X-API-Key</span> authentication. The key is held only
          in this browser tab&apos;s session storage and is sent with each request to the same origin.
        </p>
        <input
          type="password"
          value={keyDraft}
          onChange={(event) => setKeyDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') applyKey();
          }}
          placeholder="paste the API key"
          className={inputClass}
          autoFocus
        />
        <div className="flex justify-between gap-2">
          <Button
            variant="ghost"
            onClick={() => {
              clearApiKey();
              setApiKeyPresent(false);
              setKeyDialog(false);
            }}
          >
            Clear stored key
          </Button>
          <Button variant="primary" onClick={applyKey}>
            Use key
          </Button>
        </div>
        <p className="text-[11px] text-muted">
          Health and readiness probes stay public; every <span className="font-mono">/api</span> route does not.
        </p>
      </div>
    </Modal>
  );

  //: The console is a lock screen until a credential exists. No data page mounts
  //: behind it, and the protected queries stay disabled while it is shown.
  if (locked) {
    return (
      <div className="min-h-screen bg-[#090A0F] text-zinc-100">
        <LockScreen
          posture={authPosture}
          loading={posture.loading}
          error={posture.error}
          onSignIn={() => {
            setAuthIntent('login');
            setLoginDialog(true);
          }}
          onRegister={() => {
            setAuthIntent('register');
            setLoginDialog(true);
          }}
          onUseApiKey={() => setKeyDialog(true)}
        />
        {toastNode}
        {loginNode}
        {keyNode}
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-[#090A0F] text-zinc-100 flex flex-col">
      <header className="sticky top-0 z-30 h-14 bg-[#0D0F16]/95 backdrop-blur-md border-b border-[#1C202E] px-3 sm:px-5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2.5 min-w-0">
          <button
            type="button"
            onClick={() => setMobileOpen((v) => !v)}
            className="lg:hidden p-1.5 rounded-lg bg-[#151822] text-zinc-300 border border-[#24293B]"
            aria-label="Toggle navigation"
            aria-expanded={mobileOpen}
            aria-controls="console-nav"
          >
            {mobileOpen ? <X className="w-4 h-4" /> : <Menu className="w-4 h-4" />}
          </button>
          <button
            type="button"
            onClick={() => navigate(DEFAULT_PAGE)}
            title={`${NAV_ITEMS[0].label} (home)`}
            aria-label={`Go to ${NAV_ITEMS[0].label}`}
            className="w-7 h-7 rounded-lg bg-violet-600/20 border border-violet-500/40 grid place-items-center text-violet-300 font-bold text-xs font-mono hover:bg-violet-600/30"
          >
            MG
          </button>
          <div className="min-w-0">
            <div className="text-sm font-semibold leading-none truncate">MtaaGrid Auto</div>
            <div className="text-[10px] text-muted font-mono mt-0.5 hidden sm:block">
              {meta.data?.version ? `v${meta.data.version}` : 'operator console'} ·{' '}
              {routingLabel(status.data?.execution?.routing)}
            </div>
          </div>
          <div className="hidden md:flex items-center gap-1.5 ml-2">
            <Badge
              variant={AUTOMATION_CHIP[automationState].variant}
              title={`${automation?.detail || 'Automation state unavailable from /api/status.'}

${accountsSummary(automation)}`}
            >
              {AUTOMATION_CHIP[automationState].label}
              {automation?.scheduler?.running ? ' · LOOP' : ''}
            </Badge>
            <Badge
              variant={readyScopes.length ? 'purple' : 'neutral'}
              title={
                readyScopes.length
                  ? `Accounts that can take an order right now: ${readyScopes.join(', ')}`
                  : 'No account can take an order: see the automation chip for the missing prerequisite.'
              }
            >
              {orderPathLabel(readyScopes).trim()}
            </Badge>
            {status.data?.restrictions?.paused ? (
              <Badge
                variant="danger"
                title={
                  status.data.restrictions.note ||
                  'Order submission is paused by the runtime settings (EXECUTION_PAUSED).'
                }
              >
                ORDERS PAUSED
              </Badge>
            ) : null}
            <Badge variant="warning">{liveAuthorised ? 'LIVE AUTHORISED' : 'LIVE LOCKED'}</Badge>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <div className="hidden sm:flex items-center gap-1.5">
            <div
              className="flex items-center gap-2 px-2.5 py-1 rounded-lg bg-[#131620] border border-[#252A3C] text-[11px] font-mono"
              title="Paper account balance (simulated). No broker account balance is included here."
            >
              <Wallet className="w-3.5 h-3.5 text-violet-300" />
              {wallet ? (
                <>
                  <span className="text-[10px] uppercase text-amber-300/80">paper</span>
                  {`${wallet.balance.toLocaleString('en-US', { maximumFractionDigits: 2 })} ${wallet.currency}`}
                </>
              ) : (
                '—'
              )}
            </div>
            {Object.entries(accountMoney)
              .sort(([a], [b]) => {
                // Same order as the account tabs, so the header and the page agree.
                const order = ['paper', 'ctrader_demo', 'ctrader_live', 'mt5_demo', 'mt5_live'];
                return order.indexOf(a) - order.indexOf(b);
              })
              .map(([scopeId, account]) => {
              const [broker, environment] = scopeId.split('_');
              return (
                <div
                  key={scopeId}
                  className="hidden xl:flex items-center gap-2 px-2.5 py-1 rounded-lg bg-[#131620] border border-[#252A3C] text-[11px] font-mono"
                  title={`${BROKER_LABEL[broker] || broker} ${environment} account ${account.account} — reported by the adapter, not added to any other figure.`}
                >
                  <span className="text-[10px] uppercase text-sky-300/80">
                    {BROKER_LABEL[broker] || broker} {environment}
                  </span>
                  {`${Number(account.balance).toLocaleString('en-US', { maximumFractionDigits: 2 })} ${account.currency}`}
                </div>
                );
              })}
          </div>
          {signedIn ? (
            <button
              type="button"
              onClick={signOut}
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-[#131620] hover:bg-[#1B1F2D] border border-[#252A3C] text-[11px] text-zinc-300"
              title={`Signed in as ${session?.email || 'user'} (${session?.role || 'role unknown'}) — click to sign out`}
            >
              <UserRound className="w-4 h-4 text-violet-300" />
              <span className="hidden xl:inline font-mono max-w-[10rem] truncate">{session?.email}</span>
              <span className="hidden sm:inline text-[10px] uppercase text-muted">{session?.role}</span>
              <LogOut className="w-3.5 h-3.5 text-zinc-400" />
            </button>
          ) : userLoginAvailable ? (
            <button
              type="button"
              onClick={() => {
                setAuthIntent('login');
                setLoginDialog(true);
              }}
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-violet-600/20 hover:bg-violet-600/30 border border-violet-500/40 text-[11px] text-violet-200"
              title="Sign in with your own account instead of the deployment API key"
            >
              <UserRound className="w-4 h-4" />
              <span className="hidden sm:inline">Sign in</span>
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => navigate('notifications')}
            className="relative p-2 rounded-lg bg-[#131620] hover:bg-[#1B1F2D] border border-[#252A3C] text-zinc-300"
            aria-label="Notifications"
          >
            <Bell className="w-4 h-4" />
            {status.data?.notifications?.enabled ? (
              <span className="absolute top-1.5 right-1.5 w-2 h-2 rounded-full bg-emerald-400" />
            ) : null}
          </button>
          <button
            type="button"
            onClick={() => navigate('settings')}
            className="p-2 rounded-lg bg-[#131620] hover:bg-[#1B1F2D] border border-[#252A3C] text-zinc-300"
            aria-label="Settings"
          >
            <SettingsIcon className="w-4 h-4" />
          </button>
        </div>
      </header>

      <div className="flex-1 flex relative">
        <aside
          className={`hidden lg:flex flex-col shrink-0 bg-[#0B0D13] border-r border-[#1A1E2B] transition-all ${collapsed ? 'w-16' : 'w-60'}`}
        >
          <nav className="flex-1 py-3 px-2 space-y-0.5 overflow-y-auto">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const active = page === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => navigate(item.id)}
                  title={collapsed ? item.label : undefined}
                  className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-xs font-medium ${
                    active
                      ? 'bg-violet-600/20 text-violet-200 border border-violet-500/35'
                      : 'text-zinc-400 hover:text-zinc-100 hover:bg-[#131620]'
                  }`}
                >
                  <Icon className={`w-4 h-4 shrink-0 ${active ? 'text-violet-400' : ''}`} />
                  {collapsed ? null : <span className="truncate">{item.label}</span>}
                </button>
              );
            })}
          </nav>
          <div className="p-2 border-t border-[#1A1E2B]">
            <button
              type="button"
              onClick={() => setCollapsed((c) => !c)}
              className="w-full flex items-center justify-center gap-1.5 py-1.5 rounded-lg bg-[#12151E] hover:bg-[#191D29] text-zinc-400 text-xs"
            >
              {collapsed ? <ChevronRight className="w-4 h-4" /> : <><ChevronLeft className="w-4 h-4" /> <span>Collapse</span></>}
            </button>
          </div>
        </aside>

        {mobileOpen ? (
          <div className="lg:hidden fixed inset-0 z-40 flex">
            <div
              //: A drawer that covers the page is a modal, and a modal that does
              //: not say so leaves a screen-reader user reading the page behind
              //: it. Escape closes it, and focus moves to the close button so the
              //: next Tab stays inside the drawer instead of walking the hidden
              //: header behind it.
              ref={drawerRef}
              id="console-nav"
              role="dialog"
              aria-modal="true"
              aria-label="Navigation"
              className="w-64 bg-[#0B0D13] border-r border-[#1E2230] p-3 space-y-1 overflow-y-auto"
            >
              <div className="flex items-center justify-between pb-2 mb-2 border-b border-[#1E2230]">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">Navigation</h2>
                <button
                  ref={drawerCloseRef}
                  type="button"
                  onClick={() => setMobileOpen(false)}
                  className="text-zinc-400"
                  aria-label="Close navigation"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => {
                      navigate(item.id);
                      setMobileOpen(false);
                    }}
                    className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium ${
                      page === item.id ? 'bg-violet-600/20 text-violet-200 border border-violet-500/35' : 'text-zinc-400'
                    }`}
                  >
                    <Icon className="w-4 h-4" />
                    {item.label}
                  </button>
                );
              })}
            </div>
            <div className="flex-1 bg-black/65" onClick={() => setMobileOpen(false)} />
          </div>
        ) : null}

        <main className="flex-1 min-w-0 p-3 sm:p-5 space-y-5">
          <SafetyPanel
            status={status.data}
            error={status.error}
            loading={status.loading}
            onRefresh={status.refresh}
          />
          {renderPage()}
          <footer className="pt-4 border-t border-[#181C28] flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-[11px] text-muted">
            <span>
              MtaaGrid Auto · every figure is served by the API; live money needs the ten-condition conjunction and a
              per-account authorisation.
            </span>
            <span className="font-mono">
              <Lock className="w-3 h-3 inline" />{' '}
              {status.data?.live_trading?.authorised
                ? 'live trading authorised by this deployment'
                : 'live trading not permitted'}{' '}
              · {status.data?.environment || 'unknown environment'}
            </span>
          </footer>
        </main>
      </div>

      {toastNode}

      {loginNode}

      {keyNode}
    </div>
  );
}

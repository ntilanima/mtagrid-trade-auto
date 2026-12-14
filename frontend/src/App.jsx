/**
 * MtaaGrid Auto — operator console shell.
 *
 * Navigation, correlation with the backend's safety posture, and the API-key
 * prompt live here. No page can act on the broker unless the server says the
 * control is enabled, and the shell re-reads that verdict every 15 seconds.
 */
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertOctagon,
  Bell,
  Bot,
  Brain,
  Cable,
  Calendar,
  CandlestickChart,
  ChevronLeft,
  ChevronRight,
  Cpu,
  FlaskConical,
  GitBranch,
  HeartPulse,
  LayoutDashboard,
  LineChart,
  ListChecks,
  Lock,
  LogOut,
  Menu,
  MonitorPlay,
  PieChart,
  Radar,
  Radio,
  ScrollText,
  Search,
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
import CommandPalette from './components/CommandPalette.jsx';
import { Badge, Button, Card, Loading, Modal, inputClass } from './components/ui.jsx';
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
import { useApi, useLocalState } from './lib/hooks.js';
import { logEvent } from './lib/sessionLog.js';

//: Pages load on demand. One 1.3 MB bundle meant every phone downloaded all 24
//: screens, Recharts included, before the lock screen could answer. Each page is
//: now its own chunk; a syntax or import error in one page fails only that page.
const CommandCentre = lazy(() => import('./pages/CommandCentre.jsx'));
const LiveTradingRoom = lazy(() => import('./pages/LiveTradingRoom.jsx'));
const Engines = lazy(() => import('./pages/Engines.jsx'));
const Overview = lazy(() => import('./pages/Overview.jsx'));
const Intelligence = lazy(() => import('./pages/Intelligence.jsx'));
const LiveMarket = lazy(() => import('./pages/LiveMarket.jsx'));
const Signals = lazy(() => import('./pages/Signals.jsx'));
const Strategies = lazy(() => import('./pages/Strategies.jsx'));
const Automation = lazy(() => import('./pages/Automation.jsx'));
const ExecutionCentre = lazy(() => import('./pages/ExecutionCentre.jsx'));
const Terminal = lazy(() => import('./pages/Terminal.jsx'));
const Brokers = lazy(() => import('./pages/Brokers.jsx'));
const Accounts = lazy(() => import('./pages/Accounts.jsx'));
const Risk = lazy(() => import('./pages/Risk.jsx'));
const Backtesting = lazy(() => import('./pages/Backtesting.jsx'));
const Analytics = lazy(() => import('./pages/Analytics.jsx'));
const CalendarPage = lazy(() => import('./pages/CalendarPage.jsx'));
const Notifications = lazy(() => import('./pages/Notifications.jsx'));
const Logs = lazy(() => import('./pages/Logs.jsx'));
const Settings = lazy(() => import('./pages/Settings.jsx'));
const IntelligenceDesk = lazy(() => import('./pages/IntelligenceDesk.jsx'));
const TradingPipeline = lazy(() => import('./pages/TradingPipeline.jsx'));
const SystemHealth = lazy(() => import('./pages/SystemHealth.jsx'));
const FailureRecovery = lazy(() => import('./pages/FailureRecovery.jsx'));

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
  //: ``group`` is presentation only, but it is the same list every surface reads:
  //: the sidebar, the mobile drawer, the jump palette and the PWA shortcuts all
  //: come from here, so a page cannot exist in one and be missing from another.
  { id: 'overview', label: 'Overview', icon: LayoutDashboard, group: 'CORE' },
  { id: 'command-centre', label: 'Command Centre', icon: Radar, group: 'CORE' },
  { id: 'live-trading-room', label: 'Live Trading Room', icon: MonitorPlay, group: 'CORE' },
  { id: 'intelligence-desk', label: 'Intelligence Desk', icon: Brain, group: 'INTELLIGENCE' },
  { id: 'trading-pipeline', label: 'Trading Pipeline', icon: GitBranch, group: 'INTELLIGENCE' },
  { id: 'engines', label: 'Engine Fleet', icon: Server, group: 'CORE' },
  { id: 'intelligence', label: 'Market Intelligence', icon: LineChart, group: 'MARKET' },
  { id: 'live-market', label: 'Live Market', icon: Activity, group: 'MARKET' },
  { id: 'calendar', label: 'Economic Calendar', icon: Calendar, group: 'MARKET' },
  { id: 'signals', label: 'Trading Signals', icon: Radio, group: 'STRATEGY' },
  { id: 'strategies', label: 'Strategy Center', icon: Cpu, group: 'STRATEGY' },
  { id: 'automation', label: 'Automated Trading', icon: Bot, group: 'EXECUTION' },
  { id: 'execution', label: 'Execution Centre', icon: ListChecks, group: 'EXECUTION' },
  { id: 'terminal', label: 'Trade Terminal', icon: CandlestickChart, group: 'EXECUTION' },
  { id: 'brokers', label: 'Broker Connections', icon: Cable, group: 'INFRASTRUCTURE' },
  { id: 'accounts', label: 'Accounts', icon: Wallet, group: 'INFRASTRUCTURE' },
  { id: 'risk', label: 'Risk Management', icon: ShieldAlert, group: 'CONTROL' },
  { id: 'backtesting', label: 'Backtesting', icon: FlaskConical, group: 'ANALYTICS' },
  { id: 'analytics', label: 'Portfolio Analytics', icon: PieChart, group: 'ANALYTICS' },
  { id: 'system-health', label: 'System Health', icon: HeartPulse, group: 'SYSTEM' },
  { id: 'failure-recovery', label: 'Failure & Recovery', icon: AlertOctagon, group: 'SYSTEM' },
  { id: 'notifications', label: 'Notifications', icon: Bell, group: 'SYSTEM' },
  { id: 'logs', label: 'Activity & Audit Logs', icon: ScrollText, group: 'SYSTEM' },
  { id: 'settings', label: 'Settings', icon: SettingsIcon, group: 'SYSTEM' },
];

//: Sidebar reading order. A NAV_ITEMS entry whose group is not listed here is
//: still rendered (appended), so a new page cannot become invisible while
//: somebody remembers to add a label.
const NAV_GROUPS = [
  'CORE',
  'INTELLIGENCE',
  'MARKET',
  'STRATEGY',
  'EXECUTION',
  'INFRASTRUCTURE',
  'CONTROL',
  'ANALYTICS',
  'SYSTEM',
];

/** ``[{ group, items }]``, in reading order, empty groups dropped. */
function groupNavItems(items) {
  const known = NAV_GROUPS.map((group) => ({
    group,
    items: items.filter((item) => (item.group || 'OTHER') === group),
  }));
  const extras = [
    ...new Set(
      items.map((item) => item.group || 'OTHER').filter((group) => !NAV_GROUPS.includes(group))
    ),
  ].map((group) => ({ group, items: items.filter((item) => (item.group || 'OTHER') === group) }));
  return [...known, ...extras].filter((entry) => entry.items.length);
}

//: Severities an operator has to act on. ``info`` is recorded and listed on the
//: Notifications page, but a count that included it would never reach zero.
const ALERT_SEVERITIES = new Set(['warning', 'error', 'critical']);

/**
 * How many recorded alerts are newer than the last time this browser opened
 * Notifications.
 *
 * There is no server-side "read" state, and inventing one would be a second
 * truth: the event log is append-only. So the marker is local context — the same
 * category as the session log — and the tooltip says so.
 */
function newAlertCount(events, seenAt) {
  const rows = Array.isArray(events) ? events : [];
  const seenMs = Date.parse(seenAt || '');
  return rows.filter((row) => {
    const actionable =
      ALERT_SEVERITIES.has(String(row?.severity || '')) || row?.delivery?.status === 'failed';
    if (!actionable) return false;
    if (!Number.isFinite(seenMs)) return true;
    const at = Date.parse(row?.occurred_at || '');
    return Number.isFinite(at) ? at > seenMs : false;
  }).length;
}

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

/**
 * The navigation list, drawn once for the sidebar and once for the mobile
 * drawer.
 *
 * Two copies of this markup drifted before: the desktop sidebar and the phone
 * drawer each filtered and rendered ``NAV_ITEMS``, so a change to one was a bug
 * in the other. Grouping is why it is a component now.
 */
function NavLinks({ collapsed = false, current, onNavigate, alerts = 0 }) {
  return (
    <>
      {groupNavItems(NAV_ITEMS).map(({ group, items }, groupIndex) => (
        <div key={group} className={groupIndex === 0 ? 'space-y-0.5' : 'space-y-0.5 pt-1'}>
          {collapsed ? (
            <div className="mx-2 my-1.5 border-t border-[#1A1E2B]" aria-hidden="true" />
          ) : (
            <div className="px-2.5 pt-1.5 pb-1 text-[10px] font-mono uppercase tracking-widest text-muted">
              {group}
            </div>
          )}
          {items.map((item) => {
            const Icon = item.icon;
            const active = current === item.id;
            //: The same number on the sidebar row and on the bell, from one count.
            const badge = item.id === 'notifications' ? alerts : 0;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onNavigate(item.id)}
                title={collapsed ? item.label : undefined}
                aria-current={active ? 'page' : undefined}
                aria-label={
                  badge ? `${item.label} — ${badge} new alert${badge === 1 ? '' : 's'}` : undefined
                }
                className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-xs font-medium ${
                  active
                    ? 'bg-violet-600/20 text-violet-200 border border-violet-500/35'
                    : 'text-zinc-400 hover:text-zinc-100 hover:bg-[#131620] border border-transparent'
                }`}
              >
                <Icon className={`w-4 h-4 shrink-0 ${active ? 'text-violet-400' : ''}`} />
                {collapsed ? null : <span className="truncate">{item.label}</span>}
                {badge && !collapsed ? (
                  <span className="ml-auto font-mono text-[10px] px-1.5 py-0.5 rounded-md bg-violet-600/25 text-violet-200 border border-violet-500/40">
                    {badge > 9 ? '9+' : badge}
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>
      ))}
    </>
  );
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
  //: The jump palette. It only navigates, so it needs no authorisation and can
  //: be opened from anywhere — unlike anything that changes trading state.
  const [paletteOpen, setPaletteOpen] = useState(false);
  //: When this browser last opened Notifications. Local context, not a server
  //: read flag: the event log is append-only and has no such column.
  const [alertsSeenAt, setAlertsSeenAt] = useLocalState('mtg.alerts.seenAt', '');
  const drawerRef = useRef(null);
  const drawerCloseRef = useRef(null);

  //: ⌘/Ctrl + K toggles the palette. Escape is handled inside the palette: a
  //: global handler that closed whatever was open would also dismiss a dialog
  //: the operator opened from somewhere else.
  useEffect(() => {
    const onKeyDown = (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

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
  //: The server's own event log, read for one number: how many alerts are newer
  //: than this browser's last visit to Notifications. Nothing is marked read on
  //: the server, because the log has no read state to mark.
  const alertFeed = useApi(() => endpoints.notificationEvents({ limit: 50 }), [authEpoch], {
    pollMs: 60000,
    enabled: !locked,
  });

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

  //: One count, two places: the bell and the sidebar's Notifications row.
  const alertCount = useMemo(
    () => newAlertCount(alertFeed.data?.events, alertsSeenAt),
    [alertFeed.data, alertsSeenAt]
  );

  //: Opening Notifications moves the marker for this browser. It is written only
  //: when there is something to mark, and only once the page has the data to look
  //: at, so the badge cannot clear before the list it claims to have shown exists.
  useEffect(() => {
    if (page !== 'notifications' || !alertFeed.data || !alertCount) return;
    setAlertsSeenAt(new Date().toISOString());
  }, [page, alertFeed.data, alertCount, setAlertsSeenAt]);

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
      case 'live-trading-room':
        return <LiveTradingRoom {...pageProps} />;
      case 'intelligence-desk':
        return <IntelligenceDesk {...pageProps} />;
      case 'trading-pipeline':
        return <TradingPipeline {...pageProps} />;
      case 'system-health':
        return <SystemHealth {...pageProps} />;
      case 'failure-recovery':
        return <FailureRecovery {...pageProps} />;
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
            onClick={() => setPaletteOpen(true)}
            className="hidden md:inline-flex items-center gap-2 px-2.5 py-1.5 rounded-lg bg-[#131620] hover:bg-[#1B1F2D] border border-[#252A3C] text-[11px] text-zinc-400 hover:text-zinc-200"
            title="Jump to a page (Ctrl or ⌘ + K). Navigation only."
            aria-label="Jump to a page"
          >
            <Search className="w-3.5 h-3.5 text-violet-300" />
            <span className="hidden xl:inline">Jump to…</span>
            <kbd className="hidden xl:inline text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#0B0D12] border border-[#252A3C] text-muted">
              ⌘K
            </kbd>
          </button>
          <button
            type="button"
            onClick={() => navigate('notifications')}
            className="relative p-2 rounded-lg bg-[#131620] hover:bg-[#1B1F2D] border border-[#252A3C] text-zinc-300"
            aria-label={alertCount ? `Notifications — ${alertCount} new alert${alertCount === 1 ? '' : 's'}` : 'Notifications'}
            title={
              alertCount
                ? `${alertCount} alert${alertCount === 1 ? '' : 's'} since you last opened Notifications (this browser only).`
                : 'Notifications'
            }
          >
            <Bell className="w-4 h-4" />
            {alertCount ? (
              <span className="absolute -top-1 -right-1 min-w-[1rem] h-4 px-1 rounded-full bg-violet-600 text-[10px] font-mono grid place-items-center text-white">
                {alertCount > 9 ? '9+' : alertCount}
              </span>
            ) : status.data?.notifications?.enabled ? (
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
            <NavLinks collapsed={collapsed} current={page} onNavigate={navigate} alerts={alertCount} />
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
              <NavLinks
                current={page}
                alerts={alertCount}
                onNavigate={(id) => {
                  navigate(id);
                  setMobileOpen(false);
                }}
              />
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
          <Suspense fallback={<Loading label="Loading this page…" />}>
            {renderPage()}
          </Suspense>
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

      <CommandPalette
        open={paletteOpen}
        items={NAV_ITEMS}
        current={page}
        onClose={() => setPaletteOpen(false)}
        onNavigate={(id) => navigate(id)}
      />

      {loginNode}

      {keyNode}
    </div>
  );
}

/**
 * The public face of the console, shown whenever the browser holds no credential.
 *
 * This is the "lock screen": it explains what the platform is, states that live
 * trading is gated by the deployment's configuration and per-account
 * authorisation, and offers sign-in / account creation /
 * API-key entry. The console shell is never rendered behind it, so no data page
 * mounts before authentication.
 *
 * It is presentation only: the API enforces every rule. A button here can open a
 * sign-in form, never a trading action.
 */
import { Activity, KeyRound, Lock, LogIn, Server, ShieldCheck, Smartphone, UserPlus } from 'lucide-react';
import { Badge, Button, Callout } from './ui.jsx';

const FEATURES = [
  {
    icon: Server,
    title: 'Many accounts, many brokers',
    text: 'Register cTrader and MT5 accounts; each one runs its own engine.',
  },
  {
    icon: ShieldCheck,
    title: 'Risk gate before every order',
    text: 'Size, exposure, drawdown and session rules are enforced server-side.',
  },
  {
    icon: Smartphone,
    title: 'Telegram-verified access',
    text: 'Sign-in is a password plus a one-time Telegram code. Your phone is confirmed by Telegram.',
  },
  {
    icon: Activity,
    title: 'Audit, not vibes',
    text: 'Orders, settings and logins are recorded; live trading is gated by server configuration, not this page.',
  },
];

export default function LockScreen({ posture, loading, error, onSignIn, onRegister, onUseApiKey }) {
  const ready = Boolean(posture);
  const unreachable = Boolean(error);
  const userLogin = Boolean(posture?.user_login_available);
  const canRegister = Boolean(posture?.registration_available);
  const telegramLogin = Boolean(posture?.telegram_login_required);

  return (
    <div className="min-h-screen bg-[#090A0F] text-zinc-100 flex flex-col">
      <header className="h-14 px-3 sm:px-6 border-b border-[#1C202E] flex items-center justify-between">
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-lg bg-violet-600/20 border border-violet-500/40 grid place-items-center text-violet-300 font-bold text-xs font-mono">
            MG
          </div>
          <div>
            <div className="text-sm font-semibold leading-none">MtaaGrid Auto</div>
            <div className="text-[10px] text-muted font-mono mt-0.5">operator console</div>
          </div>
        </div>
        <Badge variant="neutral">
          <Lock className="w-3 h-3" /> LOCKED
        </Badge>
      </header>

      <main className="flex-1 w-full max-w-6xl mx-auto px-4 sm:px-6 py-10 grid lg:grid-cols-[1.1fr_0.9fr] gap-8 items-start">
        <section className="space-y-5">
          <Badge variant="purple">SECURE SIGN-IN</Badge>
          <h1 className="text-3xl sm:text-4xl font-semibold tracking-tight leading-tight">
            Automated FX trading,
            <br />
            under lock and key.
          </h1>
          <p className="text-sm text-zinc-300 leading-relaxed max-w-xl">
            MtaaGrid Auto runs independent trading engines across your broker accounts. The console is private:
            sign in to see accounts, risk and engines. Live trading is never a browser setting.
          </p>

          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" onClick={onSignIn} disabled={!ready || !userLogin}>
              <LogIn className="w-3.5 h-3.5" /> Sign in
            </Button>
            {canRegister ? (
              <Button variant="secondary" onClick={onRegister}>
                <UserPlus className="w-3.5 h-3.5" /> Create an account
              </Button>
            ) : null}
            <Button variant="ghost" onClick={onUseApiKey}>
              <KeyRound className="w-3.5 h-3.5" /> Use an API key
            </Button>
          </div>

          {!ready ? (
            <p className="text-[11px] text-muted">Contacting the server…</p>
          ) : !userLogin ? (
            <Callout tone="info" title="This deployment uses an API key">
              User sign-in is off here. Use the deployment API key to open the console.
            </Callout>
          ) : null}

          <Callout tone="locked" title="Live trading is not a browser control">
            A verified login cannot enable live trading. That needs the deployment conjunction and a recorded
            per-account authorisation.
          </Callout>

          {telegramLogin ? (
            <p className="text-[11px] text-muted flex items-center gap-1.5">
              <Smartphone className="w-3.5 h-3.5 text-sky-300" /> Sign-in is password + a Telegram one-time code sent
              to your linked chat.
            </p>
          ) : null}
        </section>

        <section className="grid sm:grid-cols-2 gap-3">
          {FEATURES.map(({ icon: Icon, title, text }) => (
            <div key={title} className="p-4 rounded-xl bg-[#0D0F15] border border-[#1B1F2C] space-y-1.5">
              <Icon className="w-4 h-4 text-violet-300" />
              <h2 className="text-xs font-semibold">{title}</h2>
              <p className="text-[11px] text-muted leading-snug">{text}</p>
            </div>
          ))}
        </section>
      </main>

      <footer className="px-4 sm:px-6 py-4 border-t border-[#181C28] text-[11px] text-muted flex flex-wrap items-center justify-between gap-2">
        <span>{unreachable ? 'The server is unreachable; reload to try again.' : loading ? 'Checking the deployment…' : 'Every figure is served by the API; nothing here is fabricated.'}</span>
        <span className="font-mono flex items-center gap-3">
          <span className="flex items-center gap-1">
            <Lock className="w-3 h-3" /> live trading gated
          </span>
          {posture?.telegram_verification_required ? (
            <span className="flex items-center gap-1">
              <ShieldCheck className="w-3 h-3" /> Telegram verification
            </span>
          ) : null}
        </span>
      </footer>
    </div>
  );
}

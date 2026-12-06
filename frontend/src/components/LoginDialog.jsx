/**
 * Sign-in for a deployment that has user accounts (``AUTH_USERS_ENABLED``).
 *
 * The console has always accepted one credential: the deployment API key. That
 * is machine authority — it cannot say *who* acted, and every client shares it.
 * A user token is identity plus a role, re-checked server-side on every request
 * (``docs/AUTH.md``). This dialog exists only when the server reports that a
 * login is actually usable, so a deployment with users switched off keeps the
 * API-key prompt and never sees a form nobody can satisfy.
 *
 * No credential here can widen what the platform may do: live trading is read
 * from the process environment, not from a role.
 */
import { useState } from 'react';
import { KeyRound, LogIn } from 'lucide-react';
import { Button, Callout, Field, Modal, inputClass } from './ui.jsx';
import { endpoints } from '../lib/api.js';

const CODE_MESSAGES = {
  CREDENTIALS_INVALID: 'That email and password do not match an account.',
  ACCOUNT_LOCKED: 'Too many failed attempts: this account is locked for a while.',
  ACCOUNT_DISABLED: 'This account is disabled.',
  AUTH_DISABLED: 'User login is switched off on this deployment.',
  ROLE_REQUIRED: 'This session may read but not change anything.',
};

function defaultDeviceName() {
  try {
    const platform = navigator.userAgentData?.platform || navigator.platform || 'web';
    return `${platform} browser`;
  } catch {
    return 'web browser';
  }
}

function deviceFingerprint() {
  //: A stable, non-secret identifier for this browser profile: it lets an
  //: operator revoke one device without rotating the deployment key. It is not
  //: a security factor, and the server treats it as a label.
  try {
    const key = 'mtaagrid_device_fp';
    const existing = window.localStorage.getItem(key);
    if (existing) return existing;
    const generated = `web-${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36)}`;
    window.localStorage.setItem(key, generated);
    return generated;
  } catch {
    return 'web-unknown';
  }
}


export default function LoginDialog({ open, posture, onSignedIn, onUseApiKey, notify }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [deviceName, setDeviceName] = useState(defaultDeviceName);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const usable = Boolean(posture?.user_login_available);

  const submit = async () => {
    if (!email.trim() || !password) {
      setError('An email address and a password are both required.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const payload = await endpoints.authLogin({
        email: email.trim(),
        password,
        device_fingerprint: deviceFingerprint(),
        device_name: deviceName,
        device_platform: 'web',
      });
      setPassword('');
      onSignedIn?.(payload);
      notify?.(`Signed in as ${payload.user?.email || email.trim()}`);
    } catch (err) {
      setError(CODE_MESSAGES[err.code] || err.message || 'Sign-in failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={open} title="Sign in to MtaaGrid Auto" onClose={() => onUseApiKey?.()}>
      <div className="space-y-3">
        {!usable ? (
          <Callout tone="warning" title="No user login on this deployment">
            <span className="font-mono">AUTH_USERS_ENABLED</span> is off (or no signing secret is set), so there is no
            password to check. Use the API key instead, or follow <span className="font-mono">docs/AUTH.md</span> §5 to
            create the first user.
          </Callout>
        ) : (
          <p className="text-[11px] text-zinc-400">
            Your token carries an identity and a role, and the role is re-checked on every request. It cannot enable
            live trading: that is a deployment decision, not a permission a login holds.
          </p>
        )}

        <Field label="Email">
          <input
            className={inputClass}
            type="email"
            autoComplete="username"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && usable) submit();
            }}
            placeholder="ops@example.com"
            autoFocus
          />
        </Field>
        <Field label="Password">
          <input
            className={inputClass}
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && usable) submit();
            }}
            placeholder="your password"
          />
        </Field>
        <Field label="This device" hint="A label for revoking this browser without touching any other">
          <input
            className={inputClass}
            value={deviceName}
            onChange={(event) => setDeviceName(event.target.value)}
            placeholder="workstation browser"
          />
        </Field>

        {error ? (
          <div className="p-2.5 rounded-lg border border-rose-500/30 bg-rose-500/10 text-[11px] text-rose-200">
            {error}
          </div>
        ) : null}

        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <Button variant="ghost" onClick={() => onUseApiKey?.()}>
            <KeyRound className="w-3.5 h-3.5" /> Use an API key instead
          </Button>
          <Button variant="primary" onClick={submit} disabled={busy || !usable}>
            <LogIn className="w-3.5 h-3.5" /> {busy ? 'Signing in…' : 'Sign in'}
          </Button>
        </div>

        <p className="text-[11px] text-muted">
          Eight failed attempts lock the account for fifteen minutes. A wrong password and an unknown address answer
          identically, so this form cannot be used to discover which addresses exist.
        </p>
      </div>
    </Modal>
  );
}

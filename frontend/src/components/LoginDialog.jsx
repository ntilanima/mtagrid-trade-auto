/**
 * Sign-in, self-registration, Telegram linking and Telegram verification.
 *
 * Every human sign-in is password + a Telegram one-time code. A new account is
 * linked from this dialog: the server returns a t.me deep link carrying a
 * single-use token, the person presses Start, and the dialog detects it by
 * polling the link status. No numeric chat id is typed.
 *
 * Nothing here can widen what the platform may do: live trading is read from the
 * process environment, never from a login or a code.
 */
import { useEffect, useState } from 'react';
import { ExternalLink, KeyRound, LogIn, ShieldCheck, UserPlus } from 'lucide-react';
import { Button, Callout, Field, Modal, inputClass } from './ui.jsx';
import { endpoints } from '../lib/api.js';

const CODE_MESSAGES = {
  CREDENTIALS_INVALID: 'That email and password do not match an account.',
  ACCOUNT_LOCKED: 'Too many failed attempts: this account is locked for a while.',
  ACCOUNT_DISABLED: 'This account is disabled.',
  AUTH_DISABLED: 'User login is switched off on this deployment.',
  ROLE_REQUIRED: 'This session may read but not change anything.',
  ACCOUNT_UNVERIFIED: 'Verify this account with the code Telegram sent before signing in.',
  REGISTRATION_DISABLED: 'Self-registration is switched off on this deployment.',
  EMAIL_TAKEN: 'That email address already has an account. Try signing in instead.',
  EMAIL_INVALID: 'Enter a valid email address.',
  PASSWORD_REJECTED: 'Choose a password of at least 12 characters.',
  TELEGRAM_NOT_LINKED: 'This account has no Telegram linked yet. Link it to continue.',
  TELEGRAM_NOT_CONFIGURED: 'The Telegram auth bot is not configured on this server.',
  VERIFICATION_INVALID: 'That code is not valid.',
  VERIFICATION_EXPIRED: 'That code has expired; request a new one.',
  VERIFICATION_REQUIRED: 'Enter the six-digit code.',
  VERIFICATION_LOCKED: 'Too many incorrect codes; request a new one.',
  VERIFICATION_NOT_REQUESTED: 'No code was requested for this account; request one.',
  RESEND_TOO_SOON: 'Wait a moment before requesting another code.',
  LINK_INVALID: 'That link is no longer valid. Start again.',
  LINK_EXPIRED: 'That link expired. Start again.',
  PHONE_REQUIRED: 'Enter your phone number with its country code.',
  PHONE_INVALID: 'Enter a phone number with its country code, e.g. +254712345678.',
  PHONE_MISMATCH: 'The number Telegram shared does not match the one on this account.',
  RECOVERY_UNAVAILABLE: 'Account recovery is not available here; ask an operator to reset the password.',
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
  //: A stable, non-secret label so one browser can be revoked on its own.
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

const TITLE = {
  login: 'Sign in to MtaaGrid Auto',
  register: 'Create a MtaaGrid Auto account',
  link: 'Link your Telegram',
  verify: 'Enter your Telegram code',
  forgot: 'Reset your password',
  recover: 'Recover your email',
};

function Notice({ children }) {
  return (
    <div className="p-2.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-[11px] text-emerald-200">
      {children}
    </div>
  );
}

export default function LoginDialog({ open, posture, onSignedIn, onUseApiKey, onClose, initialMode = 'login', notify }) {
  const [mode, setMode] = useState(initialMode);
  const [codeKind, setCodeKind] = useState('register');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [phone, setPhone] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [forgotStep, setForgotStep] = useState('email');
  const [deviceName, setDeviceName] = useState(defaultDeviceName);
  const [code, setCode] = useState('');
  const [linkToken, setLinkToken] = useState('');
  const [deepLink, setDeepLink] = useState('');
  const [botUsername, setBotUsername] = useState('');
  const [linkStage, setLinkStage] = useState('start');
  const [secondsLeft, setSecondsLeft] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const usable = Boolean(posture?.user_login_available);
  const canRegister = Boolean(posture?.registration_available);
  const needsVerification = Boolean(posture?.telegram_verification_required);
  const loginNeedsTelegram = Boolean(posture?.telegram_login_required);
  const recoveryAvailable = Boolean(posture?.password_reset_available);

  const switchTo = (next) => {
    setMode(next);
    setError('');
    setNotice('');
    if (next === 'forgot') setForgotStep('email');
  };

  const fail = (err, fallback) =>
    setError(CODE_MESSAGES[err.code] || err.message || fallback);

  const device = () => ({
    device_fingerprint: deviceFingerprint(),
    device_name: deviceName,
    device_platform: 'web',
  });

  //: Poll Telegram (through our own status endpoint) until Start is pressed.
  useEffect(() => {
    if (mode !== 'link' || !linkToken) return undefined;
    let cancelled = false;
    let timer = null;
    const tick = async () => {
      try {
        const status = await endpoints.authLinkStatus(linkToken);
        if (cancelled) return;
        if (status.linked) {
          cancelled = true;
          if (timer) window.clearInterval(timer);
          setLinkToken('');
          setLinkStage('start');
          setPassword('');
          const corrected = status.phone_corrected
            ? ' Your phone number was updated to the one Telegram verified.'
            : '';
          if (status.verification_sent) {
            setCodeKind('register');
            setMode('verify');
            setNotice(`Telegram linked. Enter the code it just sent you.${corrected}`);
          } else if (status.login_code_sent) {
            setCodeKind('login');
            setMode('verify');
            setNotice(`Telegram linked. Enter the login code it just sent you.${corrected}`);
          } else {
            setMode('login');
            setNotice(`Telegram linked. Sign in with your password.${corrected}`);
          }
        } else {
          if (status.stage) setLinkStage(status.stage);
          if (typeof status.expires_in === 'number') {
            setSecondsLeft(status.expires_in);
          }
        }
      } catch (err) {
        if (cancelled) return;
        if (
          err.code === 'LINK_EXPIRED' ||
          err.code === 'LINK_INVALID' ||
          err.code === 'PHONE_MISMATCH' ||
          err.code === 'PHONE_INVALID'
        ) {
          cancelled = true;
          if (timer) window.clearInterval(timer);
          setError(CODE_MESSAGES[err.code] || err.message);
        }
      }
    };
    tick();
    timer = window.setInterval(tick, 2500);
    return () => {
      cancelled = true;
      if (timer) window.clearInterval(timer);
    };
  }, [mode, linkToken]);

  const beginLink = async () => {
    if (!email.trim() || !password) {
      setError('An email address and a password are both required.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const link = await endpoints.authLinkStart({
        email: email.trim(),
        password,
      });
      setLinkToken(link.token);
      setDeepLink(link.deep_link);
      setBotUsername(link.bot_username);
      setLinkStage('start');
      setSecondsLeft(link.expires_in || 0);
      setMode('link');
    } catch (err) {
      fail(err, 'Could not start the Telegram link.');
    } finally {
      setBusy(false);
    }
  };

  const submitLogin = async () => {
    if (!email.trim() || !password) {
      setError('An email address and a password are both required.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const payload = await endpoints.authLogin({
        email: email.trim(),
        password,
        ...device(),
      });
      if (payload.challenge === 'telegram') {
        //: Keep the password for "resend"; the second step does not need it.
        setCodeKind('login');
        setMode('verify');
        setNotice(
          payload.delivered
            ? 'Enter the code Telegram just sent you.'
            : 'The code could not be delivered. Try again, or link Telegram.'
        );
        return;
      }
      setPassword('');
      onSignedIn?.(payload);
      notify?.(`Signed in as ${payload.user?.email || email.trim()}`);
    } catch (err) {
      if (err.code === 'ACCOUNT_UNVERIFIED') {
        setCodeKind('register');
        setMode('verify');
        setNotice('Verify this account with the code Telegram sent you.');
      } else if (err.code === 'TELEGRAM_NOT_LINKED') {
        await beginLink();
      } else {
        fail(err, 'Sign-in failed.');
      }
    } finally {
      setBusy(false);
    }
  };

  const submitRegister = async () => {
    if (!email.trim() || !password) {
      setError('An email address and a password are both required.');
      return;
    }
    if (password.length < 12) {
      setError('Choose a password of at least 12 characters.');
      return;
    }
    if (!phone.trim()) {
      setError('A phone number with its country code is required.');
      return;
    }
    const phoneDigits = phone.replace(/\D/g, '');
    if (phoneDigits.length < 7 || phoneDigits.length > 15) {
      setError('Enter a phone number with its country code, e.g. +254712345678.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const payload = await endpoints.authRegister({
        email: email.trim(),
        password,
        display_name: displayName.trim(),
        phone: phone.trim(),
      });
      setPassword('');
      if (payload.link?.token) {
        setLinkToken(payload.link.token);
        setDeepLink(payload.link.deep_link);
        setBotUsername(payload.link.bot_username);
        setLinkStage('start');
        setSecondsLeft(payload.link.expires_in || 0);
        setMode('link');
        setNotice('Open Telegram, press Start, and this page will detect it.');
      } else if (payload.verification?.required) {
        setCodeKind('register');
        setMode('verify');
        setNotice('Enter the code Telegram sent you.');
      } else {
        setMode('login');
        setNotice('Account created. Sign in to continue.');
      }
      notify?.('Account created');
    } catch (err) {
      fail(err, 'Registration failed.');
    } finally {
      setBusy(false);
    }
  };

  const submitVerify = async () => {
    if (!email.trim() || !code.trim()) {
      setError('Enter the code Telegram sent you.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      if (codeKind === 'login') {
        const payload = await endpoints.authLoginVerify({
          email: email.trim(),
          code: code.trim(),
          ...device(),
        });
        setPassword('');
        setCode('');
        onSignedIn?.(payload);
        notify?.(`Signed in as ${payload.user?.email || email.trim()}`);
      } else {
        await endpoints.authVerifyTelegram({
          email: email.trim(),
          code: code.trim(),
        });
        setCode('');
        setMode('login');
        setNotice('Account verified. Sign in; Telegram will send a login code.');
        notify?.('Account verified');
      }
    } catch (err) {
      fail(err, 'Verification failed.');
    } finally {
      setBusy(false);
    }
  };

  const resend = async () => {
    setBusy(true);
    setError('');
    try {
      if (codeKind === 'login') {
        const payload = await endpoints.authLogin({
          email: email.trim(),
          password,
          ...device(),
        });
        setNotice(
          payload.delivered
            ? 'A new login code was sent.'
            : 'The new code could not be delivered.'
        );
      } else {
        const payload = await endpoints.authResendVerification({
          email: email.trim(),
        });
        setNotice(
          payload.delivered
            ? 'A new code was sent.'
            : 'If the account needs verification, a new code was sent.'
        );
      }
    } catch (err) {
      fail(err, 'Could not resend the code.');
    } finally {
      setBusy(false);
    }
  };

  const requestReset = async () => {
    if (!email.trim()) {
      setError('Enter the email address on the account.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await endpoints.authPasswordForgot({ email: email.trim() });
      setForgotStep('reset');
      setNotice(
        'If that account is linked to Telegram, a reset code was sent to its chat.'
      );
    } catch (err) {
      fail(err, 'Could not start the reset.');
    } finally {
      setBusy(false);
    }
  };

  const submitReset = async () => {
    if (!code.trim() || !newPassword) {
      setError('Enter the code Telegram sent and choose a new password.');
      return;
    }
    if (newPassword.length < 12) {
      setError('Choose a password of at least 12 characters.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await endpoints.authPasswordReset({
        email: email.trim(),
        code: code.trim(),
        password: newPassword,
      });
      setCode('');
      setNewPassword('');
      setPassword('');
      setMode('login');
      setNotice(
        'Password reset. Sign in with the new password; Telegram will send a login code.'
      );
      notify?.('Password reset');
    } catch (err) {
      fail(err, 'Could not reset the password.');
    } finally {
      setBusy(false);
    }
  };

  const submitRecover = async () => {
    if (!phone.trim()) {
      setError('Enter the phone number on the account.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await endpoints.authEmailRecover({ phone: phone.trim() });
      setNotice(
        'If that number belongs to a linked account, its email was sent to the Telegram chat.'
      );
    } catch (err) {
      fail(err, 'Could not start email recovery.');
    } finally {
      setBusy(false);
    }
  };

  const submit = () => {
    if (mode === 'register') return submitRegister();
    if (mode === 'verify') return submitVerify();
    if (mode === 'forgot') return forgotStep === 'email' ? requestReset() : submitReset();
    if (mode === 'recover') return submitRecover();
    return submitLogin();
  };

  const submitLabel = busy
    ? 'Working…'
    : mode === 'register'
      ? 'Create account'
      : mode === 'verify'
        ? 'Verify code'
        : mode === 'forgot'
          ? forgotStep === 'email'
            ? 'Send reset code'
            : 'Reset password'
          : mode === 'recover'
            ? 'Send my email'
            : 'Sign in';

  const onEnter = (event) => {
    if (event.key === 'Enter' && usable) submit();
  };

  return (
    <Modal open={open} title={TITLE[mode] || TITLE.login} onClose={() => (onClose ? onClose() : onUseApiKey?.())}>
      <div className="space-y-3">
        {!usable ? (
          <Callout tone="warning" title="No user login on this deployment">
            <span className="font-mono">AUTH_USERS_ENABLED</span> is off (or no signing secret is set), so there is no
            password to check. Use the API key instead, or follow <span className="font-mono">docs/AUTH.md</span> §5 to
            create the first user.
          </Callout>
        ) : null}

        {usable && mode === 'login' ? (
          <p className="text-[11px] text-zinc-400">
            {loginNeedsTelegram
              ? 'Sign in with your password; Telegram sends a one-time code to the chat linked to your account.'
              : 'Your token carries an identity and a role, re-checked on every request. It cannot enable live trading.'}
          </p>
        ) : null}

        {mode === 'register' ? (
          <p className="text-[11px] text-zinc-400">
            Create an account, then link it to Telegram.
            {needsVerification
              ? ' The account cannot sign in until Telegram is linked and the code is confirmed.'
              : ''}
          </p>
        ) : null}

        {mode === 'verify' ? (
          <p className="text-[11px] text-zinc-400">
            {codeKind === 'login'
              ? 'Enter the code Telegram sent you. It expires and is single-use.'
              : 'Enter the six-digit code Telegram sent you to verify this account.'}
          </p>
        ) : null}

        {mode === 'forgot' ? (
          <p className="text-[11px] text-zinc-400">
            {forgotStep === 'email'
              ? 'Enter the email on the account. If it is linked to Telegram, a reset code is sent to that chat.'
              : 'Enter the reset code from Telegram and choose a new password. Every existing session is revoked.'}
          </p>
        ) : null}

        {mode === 'recover' ? (
          <p className="text-[11px] text-zinc-400">
            Enter the phone number on the account. If it belongs to a linked account, its registered email is sent to
            the Telegram chat.
          </p>
        ) : null}

        {notice ? <Notice>{notice}</Notice> : null}

        {mode !== 'link' && mode !== 'recover' && !(mode === 'forgot' && forgotStep === 'reset') ? (
          <Field label="Email">
            <input
              className={inputClass}
              type="email"
              autoComplete="username"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              onKeyDown={onEnter}
              placeholder="you@example.com"
              autoFocus={mode !== 'verify'}
            />
          </Field>
        ) : null}

        {mode === 'login' || mode === 'register' ? (
          <Field label="Password">
            <input
              className={inputClass}
              type="password"
              autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              onKeyDown={onEnter}
              placeholder={mode === 'register' ? 'at least 12 characters' : 'your password'}
            />
          </Field>
        ) : null}

        {mode === 'register' ? (
          <>
            <Field label="Display name" hint="Optional">
              <input
                className={inputClass}
                value={displayName}
                onChange={(event) => setDisplayName(event.target.value)}
                placeholder="Your name"
              />
            </Field>
            <Field
              label="Phone number"
              hint="Required. With country code, e.g. +254712345678 — Telegram will confirm it."
            >
              <input
                className={inputClass}
                type="tel"
                inputMode="tel"
                autoComplete="tel"
                value={phone}
                onChange={(event) => setPhone(event.target.value)}
                placeholder="+254712345678"
              />
            </Field>
          </>
        ) : null}

        {mode === 'verify' ? (
          <>
            <Field label="Telegram code">
              <input
                className={inputClass}
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                value={code}
                onChange={(event) => setCode(event.target.value.replace(/\D/g, ''))}
                onKeyDown={onEnter}
                placeholder="000000"
                autoFocus
              />
            </Field>
            <div>
              <Button variant="ghost" onClick={resend} disabled={busy}>
                Send a new code
              </Button>
            </div>
          </>
        ) : null}

        {mode === 'forgot' && forgotStep === 'reset' ? (
          <>
            <p className="text-[11px] text-muted">
              Reset code sent to <span className="font-mono">{email}</span> if that account is linked to
              Telegram.
            </p>
            <Field label="Reset code">
              <input
                className={inputClass}
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                value={code}
                onChange={(event) => setCode(event.target.value.replace(/\D/g, ''))}
                onKeyDown={onEnter}
                placeholder="000000"
                autoFocus
              />
            </Field>
            <Field label="New password" hint="At least 12 characters">
              <input
                className={inputClass}
                type="password"
                autoComplete="new-password"
                value={newPassword}
                onChange={(event) => setNewPassword(event.target.value)}
                onKeyDown={onEnter}
                placeholder="at least 12 characters"
              />
            </Field>
            <div>
              <Button variant="ghost" onClick={requestReset} disabled={busy}>
                Send a new code
              </Button>
            </div>
          </>
        ) : null}

        {mode === 'recover' ? (
          <Field
            label="Phone number"
            hint="The number on the account, with country code. The email is sent to the linked Telegram chat."
          >
            <input
              className={inputClass}
              type="tel"
              inputMode="tel"
              autoComplete="tel"
              value={phone}
              onChange={(event) => setPhone(event.target.value)}
              onKeyDown={onEnter}
              placeholder="+254712345678"
              autoFocus
            />
          </Field>
        ) : null}

        {mode === 'link' ? (
          <>
            <p className="text-[11px] text-zinc-300">
              {linkStage === 'phone' ? (
                <>
                  Now tap <strong>Share phone number</strong> in the Telegram chat. The number is verified by
                  Telegram, not typed.
                </>
              ) : (
                <>
                  Open Telegram and press <strong>Start</strong> on{' '}
                  {botUsername ? <span className="font-mono">@{botUsername}</span> : 'the auth bot'}. This page
                  detects it automatically.
                </>
              )}
            </p>
            {deepLink && linkStage !== 'phone' ? (
              <Button
                variant="primary"
                onClick={() => window.open(deepLink, '_blank', 'noopener,noreferrer')}
              >
                <ExternalLink className="w-3.5 h-3.5" /> Open Telegram
              </Button>
            ) : null}
            <p className="text-[11px] text-muted">
              {linkStage === 'phone' ? 'Waiting for the phone number…' : 'Waiting for Telegram…'}{' '}
              {secondsLeft > 0 ? `link expires in ~${Math.ceil(secondsLeft / 60)} min` : ''}
            </p>
          </>
        ) : null}

        {mode === 'login' ? (
          <Field label="This device" hint="A label for revoking this browser without touching any other">
            <input
              className={inputClass}
              value={deviceName}
              onChange={(event) => setDeviceName(event.target.value)}
              placeholder="workstation browser"
            />
          </Field>
        ) : null}

        {error ? (
          <div className="p-2.5 rounded-lg border border-rose-500/30 bg-rose-500/10 text-[11px] text-rose-200">
            {error}
          </div>
        ) : null}

        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <Button variant="ghost" onClick={() => onUseApiKey?.()}>
            <KeyRound className="w-3.5 h-3.5" /> Use an API key instead
          </Button>
          {mode !== 'link' ? (
            <Button variant="primary" onClick={submit} disabled={busy || !usable}>
              {mode === 'register' ? (
                <UserPlus className="w-3.5 h-3.5" />
              ) : mode === 'verify' ? (
                <ShieldCheck className="w-3.5 h-3.5" />
              ) : (
                <LogIn className="w-3.5 h-3.5" />
              )}
              {submitLabel}
            </Button>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {mode === 'login' && canRegister ? (
            <Button variant="ghost" onClick={() => switchTo('register')}>
              <UserPlus className="w-3.5 h-3.5" /> Create an account
            </Button>
          ) : null}
          {mode === 'login' && recoveryAvailable ? (
            <>
              <Button variant="ghost" onClick={() => switchTo('forgot')}>
                Forgot password?
              </Button>
              <Button variant="ghost" onClick={() => switchTo('recover')}>
                Forgot email?
              </Button>
            </>
          ) : null}
          {mode !== 'login' ? (
            <Button
              variant="ghost"
              onClick={() => {
                setLinkToken('');
                switchTo('login');
              }}
            >
              Back to sign in
            </Button>
          ) : null}
        </div>

        <p className="text-[11px] text-muted">
          Eight failed attempts lock the account for fifteen minutes. A wrong password and an unknown address answer
          identically. No login can enable live trading.
        </p>
      </div>
    </Modal>
  );
}

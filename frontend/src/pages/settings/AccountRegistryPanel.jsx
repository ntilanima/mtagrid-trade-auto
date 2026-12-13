/**
 * Account registry — add and configured broker accounts from the browser.
 *
 * Every control calls a working endpoint. Credentials are write-only: the form
 * sends values once and the API answers with field *names* and a last-four
 * hint, never a value. Live authorisation is presented for what it is in this
 * build: a recorded request that the deployment cannot activate.
 */
import { useMemo, useState } from 'react';
import { KeyRound, Plus, RefreshCw, ShieldAlert, Trash2, Wifi } from 'lucide-react';
import {
  Badge,
  Button,
  Callout,
  Card,
  ErrorNote,
  Field,
  Loading,
  inputClass,
} from '../../components/ui.jsx';
import { endpoints } from '../../lib/api.js';
import { useApi } from '../../lib/hooks.js';
import { timestamp } from '../../lib/format.js';

const EMPTY_FORM = {
  name: '',
  broker: 'ctrader',
  environment: 'demo',
  currency: 'USD',
  account_number: '',
  execution_mode: 'paper',
  strategy_key: '',
  risk_profile: 'default',
  symbols: 'EURUSD,GBPUSD',
  timeframes: 'H1',
  paper_starting_balance: '',
};

const splitList = (value) =>
  String(value || '')
    .split(',')
    .map((item) => item.trim().toUpperCase())
    .filter(Boolean);

function CreateAccountForm({ options, onCreated, notify }) {
  //: The key starts empty and is filled from the API's strategy list: the form used to
  //: carry ``ema_trend``, which the registry has never known, so an untouched form
  //: produced an account whose engine could never start.
  const strategies = options?.strategies || [];
  const [form, setForm] = useState(() => ({
    ...EMPTY_FORM,
    strategy_key: options?.default_strategy || '',
  }));
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState({});
  const [error, setError] = useState(null);

  const set = (key, value) =>
    setForm((prev) => {
      const next = { ...prev, [key]: value };
      //: A paper account has no broker side: choosing the PAPER broker fixes the
      //: environment to demo and the execution mode to paper, and leaving it
      //: clears a paper-only mode that the next broker cannot run.
      if (key === 'broker') {
        if (value === 'paper') {
          next.environment = 'demo';
          next.execution_mode = 'paper';
        } else if (prev.broker === 'paper') {
          next.execution_mode = 'disabled';
        }
      }
      if (key === 'environment' && next.broker === 'paper') {
        next.environment = 'demo';
      }
      return next;
    });
  const modes = (options?.execution_modes || ['disabled', 'paper']).filter((mode) => {
    if (form.broker === 'paper') return mode === 'paper' || mode === 'disabled';
    if (form.environment === 'demo') return mode !== 'live';
    return mode !== 'demo';
  });

  const submit = async () => {
    setBusy(true);
    setErrors({});
    setError(null);
    try {
      const created = await endpoints.createAccount({
        ...form,
        symbols: splitList(form.symbols),
        timeframes: splitList(form.timeframes),
        leverage: 0,
        settings:
          form.execution_mode === 'paper' && form.paper_starting_balance !== ''
            ? { paper_starting_balance: Number(form.paper_starting_balance) }
            : {},
      });
      notify(`Account ${created.name} created${created.engine ? ' · engine registered (STOPPED)' : ''}`);
      setForm(EMPTY_FORM);
      onCreated(created);
    } catch (err) {
      if (err.errors?.length) {
        const mapped = {};
        err.errors.forEach((row) => {
          mapped[String(row.field).split('.').pop()] = row.message;
        });
        setErrors(mapped);
        notify(err.message || 'The account was rejected', 'warning');
      } else {
        setError(err);
        notify(err.message || 'Could not create the account', 'error');
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="p-4 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Add a trading account</h2>
        <Badge variant="neutral">no code change required</Badge>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
        <Field label="Name" hint={errors.name}>
          <input className={inputClass} value={form.name} onChange={(e) => set('name', e.target.value)} placeholder="cTrader demo 1" />
        </Field>
        <Field label="Broker" hint={errors.broker}>
          <select className={inputClass} value={form.broker} onChange={(e) => set('broker', e.target.value)}>
            {(options?.brokers || ['ctrader', 'mt5']).map((broker) => (
              <option key={broker} value={broker}>{broker.toUpperCase()}</option>
            ))}
          </select>
        </Field>
        <Field label="Environment" hint={errors.environment || (form.broker === 'paper' ? 'paper is always demo' : '')}>
          <select
            className={inputClass}
            value={form.environment}
            disabled={form.broker === 'paper'}
            onChange={(e) => set('environment', e.target.value)}
          >
            {(options?.environments || ['demo', 'live']).map((env) => (
              <option key={env} value={env}>{env.toUpperCase()}</option>
            ))}
          </select>
        </Field>
        <Field label="Currency" hint={errors.currency}>
          <input className={`${inputClass} font-mono`} value={form.currency} onChange={(e) => set('currency', e.target.value.toUpperCase())} maxLength={5} />
        </Field>
        <Field label="Broker account number" hint={errors.account_number}>
          <input className={`${inputClass} font-mono`} value={form.account_number} onChange={(e) => set('account_number', e.target.value)} placeholder="stored masked" />
        </Field>
        <Field label="Execution mode" hint={errors.execution_mode}>
          <select className={inputClass} value={form.execution_mode} onChange={(e) => set('execution_mode', e.target.value)}>
            {modes.map((mode) => (
              <option key={mode} value={mode}>{mode}</option>
            ))}
          </select>
        </Field>
        <Field label="Strategy" hint={errors.strategy_key || 'registered strategies only'}>
          <select className={inputClass} value={form.strategy_key} onChange={(e) => set('strategy_key', e.target.value)}>
            {strategies.length === 0 ? (
              <option value="">loading strategies…</option>
            ) : (
              strategies.map((key) => (
                <option key={key} value={key}>{key}</option>
              ))
            )}
          </select>
        </Field>
        <Field label="Risk profile" hint={errors.risk_profile}>
          <input className={inputClass} value={form.risk_profile} onChange={(e) => set('risk_profile', e.target.value)} />
        </Field>
        <Field label="Symbols" hint={errors.symbols || 'comma separated'}>
          <input className={`${inputClass} font-mono`} value={form.symbols} onChange={(e) => set('symbols', e.target.value)} />
        </Field>
        <Field label="Timeframes" hint={errors.timeframes || 'comma separated'}>
          <input className={`${inputClass} font-mono`} value={form.timeframes} onChange={(e) => set('timeframes', e.target.value)} />
        </Field>
        {form.execution_mode === 'paper' ? (
          <Field label="Starting paper capital" hint={errors.paper_starting_balance || 'explicit simulated capital' }>
            <input
              type="number"
              min="0"
              step="0.01"
              className={`${inputClass} font-mono`}
              value={form.paper_starting_balance}
              onChange={(e) => set('paper_starting_balance', e.target.value)}
              placeholder="e.g. 5000"
            />
          </Field>
        ) : null}
      </div>
      {form.broker === 'paper' ? (
        <Callout tone="info" title="PAPER is an internal virtual broker">
          The account gets its own virtual capital, immutable ledger, positions and autonomous engine. No credentials are
          needed, no session is opened, and no order can ever leave the platform. It can be funded and defunded from the
          Accounts page with simulated credits and debits only.
        </Callout>
      ) : null}
      <ErrorNote error={error} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-muted">
          Environment is part of the account identity: it cannot be edited later. A demo account can never run a live
          execution mode, and vice versa. Creating the account also registers its engine — left STOPPED, because
          nothing starts by itself.
        </p>
        <Button onClick={submit} disabled={busy || !form.name.trim()}>
          <Plus className="w-3.5 h-3.5" /> {busy ? 'Creating…' : 'Create account'}
        </Button>
      </div>
    </Card>
  );
}

function CredentialForm({ account, options, onSaved, notify }) {
  const fields = options?.credential_fields?.[account.broker] || [];
  const [values, setValues] = useState({});
  const [acknowledge, setAcknowledge] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const payload = Object.fromEntries(
        Object.entries(values).filter(([, value]) => String(value || '').trim())
      );
      if (!Object.keys(payload).length) {
        notify('Enter at least one credential field', 'warning');
        return;
      }
      const result = await endpoints.writeCredentials(account.id, payload, acknowledge);
      setValues({});
      setAcknowledge(false);
      notify(`Stored ${result.credentials.fields.length} encrypted field(s)`);
      await onSaved();
    } catch (err) {
      setError(err);
      notify(err.message || 'Credentials were refused', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">Credentials</h3>
        <Badge variant={account.credentials.present ? 'success' : 'warning'}>
          {account.credentials.present ? `STORED ${account.credentials.hint || ''}` : 'NOT STORED'}
        </Badge>
      </div>
      {account.credentials.present ? (
        <p className="text-[11px] text-zinc-400 font-mono">
          fields: {(account.credentials.fields || []).join(', ') || '—'} · updated{' '}
          {timestamp(account.credentials.updated_at)} by {account.credentials.updated_by || '—'}
        </p>
      ) : null}
      {options?.credential_storage_configured === false ? (
        <Callout tone="warning" title="Credential storage is not configured">
          Set <span className="font-mono">CREDENTIAL_ENCRYPTION_KEY</span> in the deployment and restart. Until then the server
          refuses to store a secret rather than storing one in clear text.
        </Callout>
      ) : null}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {fields.map((field) => (
          <Field key={field} label={field.replace(/_/g, ' ')}>
            <input
              type="password"
              autoComplete="new-password"
              className={`${inputClass} font-mono`}
              value={values[field] || ''}
              onChange={(event) => setValues((prev) => ({ ...prev, [field]: event.target.value }))}
              placeholder="write-only"
            />
          </Field>
        ))}
      </div>
      {account.environment === 'live' ? (
        <label className="flex items-start gap-2 text-[11px] text-amber-200/90">
          <input type="checkbox" className="mt-0.5 accent-violet-500" checked={acknowledge} onChange={(e) => setAcknowledge(e.target.checked)} />
          <span>I understand this stores live-account credentials. It is a risk acknowledgement, not execution authorisation.</span>
        </label>
      ) : null}
      <ErrorNote error={error} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-muted">
          Values are encrypted before storage and never returned by any endpoint. Only field names and a last-four hint are
          shown here.
        </p>
        <Button onClick={submit} disabled={busy}>
          <KeyRound className="w-3.5 h-3.5" /> {busy ? 'Storing…' : 'Store credentials'}
        </Button>
      </div>
    </Card>
  );
}

/**
 * What still stands between this account and a running engine.
 *
 * The registry could create an account and then leave the operator to discover
 * three separate steps — credentials, OAuth, engine registration — with nothing
 * saying which were done. Creation now registers the engine itself
 * (``routes_accounts.create_account``), and this panel lists the remaining work
 * in order. Every value is read from the account payload: a step is ticked
 * because the server said so, never because a click happened.
 */
function BringUpChecklist({ account, onChanged, notify }) {
  const [busy, setBusy] = useState(false);
  const engine = account.engine || null;
  const steps = [
    {
      id: 'registered',
      done: true,
      title: 'Account in the registry',
      detail: `${(account.broker || '').toUpperCase()} · ${account.environment} · ${account.currency}`,
    },
    {
      id: 'engine',
      done: Boolean(engine),
      title: 'Engine record registered',
      detail: engine
        ? `${engine.state} · ${engine.engine_id.slice(0, 8)} · nothing starts by itself`
        : 'not registered — the account cannot start until it is',
    },
    {
      id: 'credentials',
      done: Boolean(account.credentials?.present),
      title: account.broker === 'ctrader' ? 'cTrader OAuth tokens' : 'MT5 login, password and server',
      detail: account.credentials?.present
        ? `stored ${account.credentials.hint || ''}`.trim()
        : 'write-only; store them below',
    },
    {
      id: 'session',
      done: account.status === 'verified',
      title: 'Broker session verified',
      detail: account.verification_detail || (account.status === 'verified' ? 'verified' : 'not checked yet'),
    },
    {
      id: 'mode',
      done: account.execution_mode !== 'disabled',
      title: 'Execution mode / enabled',
      detail:
        account.execution_mode === 'disabled'
          ? 'disabled — the engine refuses to start'
          : `${account.execution_mode} · ${account.is_enabled ? 'enabled' : 'disabled'}`,
    },
    {
      id: 'authorisation',
      done: account.environment === 'live' ? Boolean(account.live_trading_authorised) : true,
      title: account.environment === 'live' ? 'Live authorisation recorded' : 'Demo: no live authorisation needed',
      detail:
        account.environment === 'live'
          ? account.live_trading_authorised
            ? 'authorised'
            : 'request it below; it activates only when the deployment permits live trading'
          : 'a demo account cannot place a real-money order',
    },
  ];
  const remaining = steps.filter((step) => !step.done).length;

  const registerEngine = async () => {
    setBusy(true);
    try {
      await endpoints.registerEngine(account.id);
      notify?.('Engine registered (STOPPED)', 'success');
      await onChanged?.();
    } catch (error) {
      notify?.(error.message || 'The engine could not be registered', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">Bring-up checklist</h3>
          <p className="text-[11px] text-muted">
            Steps in the order they block each other. Each tick comes from the account payload, not from this
            panel&apos;s own memory.
          </p>
        </div>
        <Badge variant={remaining ? 'warning' : 'success'}>
          {remaining ? `${remaining} STEP(S) LEFT` : 'READY TO START'}
        </Badge>
      </div>
      <ol className="space-y-1.5 text-[11px]">
        {steps.map((step) => (
          <li key={step.id} className="flex items-start gap-2">
            <span
              className={`mt-0.5 font-mono ${step.done ? 'text-emerald-300' : 'text-amber-300'}`}
              aria-hidden="true"
            >
              {step.done ? '✓' : '✗'}
            </span>
            <span className="min-w-0">
              <span className={step.done ? 'text-zinc-200' : 'text-zinc-300'}>{step.title}</span>
              <span className="block text-[10px] text-muted font-mono break-words">{step.detail}</span>
            </span>
          </li>
        ))}
      </ol>
      {!engine ? (
        <Button variant="secondary" onClick={registerEngine} disabled={busy}>
          {busy ? 'Registering…' : 'Register the engine'}
        </Button>
      ) : null}
    </Card>
  );
}

function AccountDetail({ account, options, onChanged, notify }) {
  const [busy, setBusy] = useState(null);
  const [result, setResult] = useState(null);
  const [confirmName, setConfirmName] = useState('');
  const [acknowledgement, setAcknowledgement] = useState('');

  const run = async (kind, action) => {
    setBusy(kind);
    try {
      const payload = await action();
      setResult({ kind, payload });
      await onChanged();
      return payload;
    } catch (error) {
      setResult({ kind, payload: { code: error.code, detail: error.message } });
      notify(error.message || 'The request was refused', 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-3">
      <Card className="p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">{account.name}</h2>
            <p className="text-[11px] text-zinc-400 font-mono">
              {(account.broker || '').toUpperCase()} · {account.environment} · {account.currency} · masked {account.account || '—'}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant={account.environment === 'live' ? 'danger' : 'warning'}>{account.environment.toUpperCase()}</Badge>
            <Badge variant={account.is_enabled ? 'success' : 'neutral'}>{account.is_enabled ? 'ENABLED' : 'DISABLED'}</Badge>
            <Badge variant={account.execution_mode === 'disabled' ? 'neutral' : 'purple'}>{account.execution_mode}</Badge>
            <Badge variant={account.live_trading_authorised ? 'danger' : 'neutral'}>
              {account.live_trading_authorised ? 'LIVE AUTHORISED' : 'LIVE LOCKED'}
            </Badge>
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">strategy {account.strategy_key}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">risk {account.risk_profile}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">symbols {account.symbols.length}</div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">engines {account.engine ? account.engine.state : 'not registered'}</div>
        </div>
        <p className="text-[11px] text-muted">{account.verification_detail || 'No verification has been attempted.'}</p>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            disabled={busy === 'verify'}
            onClick={() => run('verify', () => endpoints.verifyAccount(account.id))}
          >
            <Wifi className="w-3.5 h-3.5" /> {busy === 'verify' ? 'Checking…' : 'Check credentials'}
          </Button>
          <Button
            variant="secondary"
            disabled={busy === 'engine' || Boolean(account.engine)}
            onClick={() => run('engine', () => endpoints.registerEngine(account.id))}
          >
            {account.engine ? 'Engine registered' : busy === 'engine' ? 'Registering…' : 'Register engine'}
          </Button>
          {account.environment === 'live' ? (
            <Button
              variant="ghost"
              disabled={busy === 'revoke' || !account.live_trading_authorised}
              onClick={() => run('revoke', () => endpoints.revokeLiveAuthorisation(account.id))}
            >
              <ShieldAlert className="w-3.5 h-3.5" /> Revoke live authorisation
            </Button>
          ) : null}
        </div>

        {result ? (
          <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300">
            {result.payload?.code ? `${result.payload.code}: ` : ''}
            {result.payload?.detail || result.payload?.note || 'done'}
          </div>
        ) : null}
      </Card>

      <BringUpChecklist account={account} onChanged={onChanged} notify={notify} />

      <AccountEditForm
        key={account.id}
        account={account}
        options={options}
        onSaved={onChanged}
        notify={notify}
      />

      {account.environment === 'live' ? (
        <Card className="p-4 space-y-2">
          <div className="flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 text-amber-300" />
            <h3 className="text-sm font-semibold">Live authorisation request</h3>
          </div>
          <p className="text-[11px] text-zinc-400">
            State: <span className="font-mono">{account.live_authorisation_state}</span>. The acknowledgement is checked
            server-side. Activation needs this deployment to permit live trading:{' '}
            {options?.live_trading_permitted_by_deployment
              ? 'it does, so this request activates the account.'
              : 'it does not, so this request is recorded without activating.'}
          </p>
          {!options?.live_trading_permitted_by_deployment && (options?.live_blocking_reasons || []).length ? (
            <ul className="text-[11px] font-mono text-amber-200/80 space-y-0.5 pl-4 list-disc">
              {(options.live_blocking_reasons || []).map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : null}
          <div className="flex flex-wrap items-center gap-2">
            <input
              className={`${inputClass} flex-1 min-w-[16rem] font-mono`}
              value={acknowledgement}
              onChange={(event) => setAcknowledgement(event.target.value)}
              placeholder="I ACCEPT THE RISK OF REAL-MONEY LOSS"
            />
            <Button
              variant="secondary"
              disabled={busy === 'authorise' || !acknowledgement.trim()}
              onClick={() => run('authorise', () => endpoints.requestLiveAuthorisation(account.id, acknowledgement))}
            >
              {busy === 'authorise' ? 'Submitting…' : 'Request authorisation'}
            </Button>
          </div>
        </Card>
      ) : null}

      <CredentialForm account={account} options={options} onSaved={onChanged} notify={notify} />

      <EngineControlPanel account={account} notify={notify} onChanged={onChanged} />

      <RiskPanel account={account} notify={notify} onChanged={onChanged} />

      <BrokerSessionPanel account={account} options={options} notify={notify} onChanged={onChanged} />

      <Card className="p-4 space-y-2">
        <h3 className="text-sm font-semibold">Retire this account</h3>
        <p className="text-[11px] text-zinc-400">
          Retiring removes the registry record and destroys its encrypted credentials. A position the broker holds is
          never closed by this action.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <input
            className={`${inputClass} flex-1 min-w-[12rem]`}
            value={confirmName}
            onChange={(event) => setConfirmName(event.target.value)}
            placeholder={`type "${account.name}" to confirm`}
          />
          <Button
            variant="ghost"
            disabled={busy === 'retire' || confirmName !== account.name}
            onClick={() => run('retire', () => endpoints.retireAccount(account.id, confirmName))}
          >
            <Trash2 className="w-3.5 h-3.5" /> Retire
          </Button>
        </div>
      </Card>
    </div>
  );
}


/**
 * Editing an account after it exists.
 *
 * The registry could create, verify, authorise and retire an account but never
 * change one — so "point this account at another strategy" meant retiring it and
 * creating a replacement, losing its history in the console. The PATCH route and
 * its immutable-field rule already existed; this form is the missing surface.
 *
 * Broker and environment are part of the account's identity and are shown, not
 * edited: the server refuses them (``IMMUTABLE_FIELD``) because a demo record
 * silently becoming a live one is exactly the accident the constitution bans.
 */
function AccountEditForm({ account, options, onSaved, notify }) {
  const [form, setForm] = useState(() => ({
    name: account.name,
    account_number: account.account_number || '',
    currency: account.currency || 'USD',
    leverage: account.leverage ?? 0,
    strategy_key: account.strategy_key || '',
    risk_profile: account.risk_profile || 'default',
    symbols: (account.symbols || []).join(','),
    timeframes: (account.timeframes || []).join(','),
    execution_mode: account.execution_mode || 'disabled',
    is_enabled: Boolean(account.is_enabled),
    paper_starting_balance:
      account.settings?.paper_starting_balance ?? '',
  }));
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState({});
  const [error, setError] = useState(null);

  const set = (key, value) => setForm((prev) => ({ ...prev, [key]: value }));
  const modes = (options?.execution_modes || ['disabled', 'paper']).filter((mode) =>
    account.environment === 'demo' ? mode !== 'live' : mode !== 'demo'
  );
  const strategies = options?.strategies || [];

  const submit = async () => {
    const currentSymbols = (account.symbols || []).join(',');
    const currentTimeframes = (account.timeframes || []).join(',');
    const patch = {};
    if (form.name.trim() !== account.name) patch.name = form.name.trim();
    if (form.account_number.trim() !== (account.account_number || '')) {
      patch.account_number = form.account_number.trim();
    }
    if (form.currency.toUpperCase() !== account.currency) {
      patch.currency = form.currency.toUpperCase();
    }
    if (Number(form.leverage || 0) !== Number(account.leverage || 0)) {
      patch.leverage = Number(form.leverage || 0);
    }
    if (form.strategy_key && form.strategy_key !== account.strategy_key) {
      patch.strategy_key = form.strategy_key;
    }
    if (form.risk_profile.trim() !== account.risk_profile) {
      patch.risk_profile = form.risk_profile.trim();
    }
    const symbols = splitList(form.symbols);
    if (symbols.join(',') !== currentSymbols) patch.symbols = symbols;
    const timeframes = splitList(form.timeframes);
    if (timeframes.join(',') !== currentTimeframes) patch.timeframes = timeframes;
    if (form.execution_mode !== account.execution_mode) {
      patch.execution_mode = form.execution_mode;
    }
    if (Boolean(form.is_enabled) !== Boolean(account.is_enabled)) {
      patch.is_enabled = Boolean(form.is_enabled);
    }
    if (
      form.paper_starting_balance !== '' &&
      Number(form.paper_starting_balance) !==
        Number(account.settings?.paper_starting_balance ?? 0)
    ) {
      patch.settings = {
        ...(account.settings || {}),
        paper_starting_balance: Number(form.paper_starting_balance),
      };
    }

    if (!Object.keys(patch).length) {
      notify('Nothing changed', 'warning');
      return;
    }

    setBusy(true);
    setErrors({});
    setError(null);
    try {
      const updated = await endpoints.updateAccount(account.id, patch);
      notify(
        `Saved ${(updated.changed || Object.keys(patch)).join(', ') || Object.keys(patch).join(', ')}`
      );
      await onSaved();
    } catch (err) {
      if (err.errors?.length) {
        const mapped = {};
        err.errors.forEach((row) => {
          mapped[String(row.field).split('.').pop()] = row.message;
        });
        setErrors(mapped);
        notify(err.message || 'The change was rejected', 'warning');
      } else {
        setError(err);
        notify(err.message || 'Could not update the account', 'error');
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">Edit this account</h3>
        <Badge variant="neutral">environment and broker are fixed</Badge>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
        <Field label="Name" hint={errors.name}>
          <input className={inputClass} value={form.name} onChange={(e) => set('name', e.target.value)} />
        </Field>
        <Field label="Broker account number" hint={errors.account_number}>
          <input
            className={`${inputClass} font-mono`}
            value={form.account_number}
            onChange={(e) => set('account_number', e.target.value)}
            placeholder="stored masked"
          />
        </Field>
        <Field label="Currency" hint={errors.currency}>
          <input
            className={`${inputClass} font-mono`}
            maxLength={5}
            value={form.currency}
            onChange={(e) => set('currency', e.target.value.toUpperCase())}
          />
        </Field>
        <Field label="Leverage" hint={errors.leverage || '0 = broker default'}>
          <input
            type="number"
            min="0"
            step="1"
            className={`${inputClass} font-mono`}
            value={form.leverage}
            onChange={(e) => set('leverage', e.target.value)}
          />
        </Field>
        <Field label="Strategy" hint={errors.strategy_key || 'registered strategies only'}>
          <select
            className={inputClass}
            value={form.strategy_key}
            onChange={(e) => set('strategy_key', e.target.value)}
          >
            {strategies.length === 0 ? <option value="">loading strategies…</option> : null}
            {strategies.map((key) => (
              <option key={key} value={key}>
                {key}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Risk profile" hint={errors.risk_profile}>
          <input
            className={inputClass}
            value={form.risk_profile}
            onChange={(e) => set('risk_profile', e.target.value)}
          />
        </Field>
        <Field label="Execution mode" hint={errors.execution_mode || 'what this engine may do'}>
          <select
            className={inputClass}
            value={form.execution_mode}
            onChange={(e) => set('execution_mode', e.target.value)}
          >
            {modes.map((mode) => (
              <option key={mode} value={mode}>
                {mode}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Enabled" hint="Disabling also sets the execution mode to disabled">
          <label className="flex items-center gap-2 text-[11px] text-zinc-300">
            <input
              type="checkbox"
              className="accent-violet-500"
              checked={Boolean(form.is_enabled)}
              onChange={(e) => set('is_enabled', e.target.checked)}
            />
            this account may be started
          </label>
        </Field>
        <Field label="Symbols" hint={errors.symbols || 'comma separated'}>
          <input
            className={`${inputClass} font-mono`}
            value={form.symbols}
            onChange={(e) => set('symbols', e.target.value)}
          />
        </Field>
        <Field label="Timeframes" hint={errors.timeframes || 'comma separated'}>
          <input
            className={`${inputClass} font-mono`}
            value={form.timeframes}
            onChange={(e) => set('timeframes', e.target.value)}
          />
        </Field>
        {form.execution_mode === 'paper' ? (
          <Field
            label="Starting paper capital"
            hint={errors.paper_starting_balance || 'locked once the ledger has trades'}
          >
            <input
              type="number"
              min="0"
              step="0.01"
              className={`${inputClass} font-mono`}
              value={form.paper_starting_balance}
              onChange={(e) => set('paper_starting_balance', e.target.value)}
            />
          </Field>
        ) : null}
      </div>

      {account.environment === 'live' ? (
        <Callout tone="warning" title="A live execution mode needs two separate things">
          This deployment&apos;s live conjunction <em>and</em> this account&apos;s own recorded authorisation. Choosing{' '}
          <span className="font-mono">live</span> without them is refused by the server, and the refusal names the
          condition that is missing.
        </Callout>
      ) : null}

      <ErrorNote error={error} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-muted">
          Only changed fields are sent, the server validates the result and every write is audited. Starting or
          stopping the engine is a separate control: changing a strategy does not restart one.
        </p>
        <Button onClick={submit} disabled={busy}>
          {busy ? 'Saving…' : 'Save changes'}
        </Button>
      </div>
    </Card>
  );
}


/**
 * Trading-engine control for one account.
 *
 * Every button maps to a durable state transition on the server, and the text
 * next to them says what the action does *not* do: stopping an engine closes its
 * broker session, never its positions. The panel polls the supervisor view so a
 * crashed or stale engine is visible without a refresh.
 */
function EngineControlPanel({ account, notify, onChanged }) {
  const status = useApi(() => endpoints.engineStatus(), [account.id], { pollMs: 5000 });
  const [busy, setBusy] = useState(null);
  const [confirmStop, setConfirmStop] = useState(false);

  const engines = status.data?.engines || [];
  const engine = engines.find((item) => item.account_id === account.id) || account.engine || null;

  const act = async (kind, action) => {
    setBusy(kind);
    try {
      const payload = await action();
      notify?.(payload?.note || `${kind} accepted`, 'success');
      await status.refresh();
      await onChanged?.();
    } catch (error) {
      notify?.(error.message || 'The control request was refused', 'error');
    } finally {
      setBusy(null);
    }
  };

  if (!engine) {
    return (
      <Card className="p-4 space-y-2">
        <h3 className="text-sm font-semibold">Trading engine</h3>
        <p className="text-[11px] text-zinc-400">
          No engine is registered for this account. Register one above to start, pause and monitor an
          independent worker for it.
        </p>
      </Card>
    );
  }

  const state = engine.state || 'STOPPED';
  const variant =
    state === 'RUNNING' ? 'success' : state === 'ERROR' ? 'danger' : state === 'PAUSED' ? 'warning' : 'neutral';
  const active = ['STARTING', 'RUNNING', 'PAUSED', 'STOPPING', 'RECOVERING'].includes(state);
  const lastError = engine.last_error || engine.error_state || '';

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">Trading engine</h3>
          <p className="text-[11px] text-zinc-400 font-mono">
            {engine.engine_id} · owner {engine.owner || 'none'} · every {engine.interval_seconds || 60}s
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant={variant}>{state}</Badge>
          <Badge variant={engine.desired_state === 'RUNNING' ? 'purple' : 'neutral'}>
            WANT {engine.desired_state || 'STOPPED'}
          </Badge>
          {engine.stale ? <Badge variant="danger">NO HEARTBEAT</Badge> : null}
          <Badge variant={engine.thread_alive ? 'success' : 'neutral'}>
            {engine.thread_alive ? 'WORKER LIVE' : 'NO WORKER'}
          </Badge>
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">ticks {engine.ticks || 0}</div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">orders {engine.orders_submitted || 0}</div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">rejected {engine.orders_rejected || 0}</div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          beat {engine.heartbeat_at ? timestamp(engine.heartbeat_at) : '—'}
        </div>
      </div>

      <p className="text-[11px] text-zinc-400">
        {engine.reconcile_status || 'No reconciliation has run yet.'}
      </p>
      {lastError ? (
        <p className="text-[11px] text-rose-300 font-mono break-words">last error: {lastError}</p>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          disabled={busy !== null || active || account.execution_mode === 'disabled'}
          onClick={() => act('start', () => endpoints.startEngine(engine.engine_id))}
        >
          Start
        </Button>
        <Button
          variant="secondary"
          disabled={busy !== null || state !== 'RUNNING'}
          onClick={() => act('pause', () => endpoints.pauseEngine(engine.engine_id))}
        >
          Pause
        </Button>
        <Button
          variant="secondary"
          disabled={busy !== null || state !== 'PAUSED'}
          onClick={() => act('resume', () => endpoints.resumeEngine(engine.engine_id))}
        >
          Resume
        </Button>
        <Button
          variant="secondary"
          disabled={busy !== null || state === 'STOPPED'}
          onClick={() => act('restart', () => endpoints.restartEngine(engine.engine_id))}
        >
          Restart
        </Button>
        <Button
          variant="secondary"
          disabled={busy !== null || !engine.thread_alive}
          onClick={() => act('reconcile', () => endpoints.reconcileEngine(engine.engine_id))}
        >
          Reconcile
        </Button>
        {confirmStop ? (
          <div className="flex items-center gap-1.5">
            <Button
              variant="ghost"
              disabled={busy !== null}
              onClick={async () => {
                await act('stop', () => endpoints.stopEngine(engine.engine_id, 'operator'));
                setConfirmStop(false);
              }}
            >
              Confirm stop
            </Button>
            <Button variant="ghost" disabled={busy !== null} onClick={() => setConfirmStop(false)}>
              Cancel
            </Button>
          </div>
        ) : (
          <Button
            variant="ghost"
            disabled={busy !== null || state === 'STOPPED'}
            onClick={() => setConfirmStop(true)}
          >
            Stop engine
          </Button>
        )}
      </div>
      <p className="text-[11px] text-muted">
        Stopping closes this engine's broker session and stops new entries. It never closes a position the
        broker holds. An engine left running by a restart is reported as stopped and must be started again by
        hand.
      </p>
      <ErrorNote error={status.error} onRetry={status.refresh} />
    </Card>
  );
}


/**
 * Risk and exposure for one account.
 *
 * The trading day (opening balance, high-water equity, realised P&L, streak) is
 * what the engine measures; the policies are the limits that pause it on their
 * own. Exposure is fetched on demand because it opens a broker session — and its
 * failures are shown, not hidden behind a zero.
 */
function RiskPanel({ account, notify, onChanged }) {
  const risk = useApi(() => endpoints.riskState(account.id), [account.id], { pollMs: 15000 });
  const [exposure, setExposure] = useState({ data: null, error: null, loading: false });
  const [confirmName, setConfirmName] = useState('');
  const [busy, setBusy] = useState(null);

  const day = risk.data?.trading_day || null;
  const policies = risk.data?.policies || {};
  const control = risk.data?.control || {};
  const currency = risk.data?.currency || account.currency || '';

  const measure = async () => {
    setExposure({ data: null, error: null, loading: true });
    try {
      const payload = await endpoints.exposure(account.id);
      setExposure({ data: payload, error: null, loading: false });
    } catch (error) {
      setExposure({ data: null, error, loading: false });
    }
  };

  const act = async (kind, action) => {
    setBusy(kind);
    try {
      const payload = await action();
      notify?.(`${kind} accepted`, 'success');
      await risk.refresh();
      await onChanged?.();
      return payload;
    } catch (error) {
      notify?.(error.message || `The ${kind} request was refused`, 'error');
      return null;
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">Risk and exposure</h3>
          <p className="text-[11px] text-zinc-400">
            Measured from this account's own broker facts. Realised P&L is the broker's deal history; the
            opening balance and equity high-water mark are recorded by the engine.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant={control.blocked ? 'danger' : 'success'}>
            {control.blocked ? 'ACCOUNT HALTED' : 'ORDERS ALLOWED'}
          </Badge>
          {risk.data?.engine?.state ? (
            <Badge variant="neutral">ENGINE {risk.data.engine.state}</Badge>
          ) : null}
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          open {day ? moneyOrDash(day.opening_balance, currency) : '—'}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          high {day ? moneyOrDash(day.high_water_equity, currency) : '—'}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          realised {day ? moneyOrDash(day.realised_pnl, currency) : '—'}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          losses in a row {day ? day.consecutive_losses : '—'} · trades {day ? day.trades_closed : '—'}
        </div>
      </div>

      {Object.keys(policies).length ? (
        <div className="p-2.5 rounded border border-rose-900/40 bg-[#1A0F14] space-y-1">
          <p className="text-[11px] font-semibold text-rose-300">Policies fired today</p>
          {Object.entries(policies).map(([code, message]) => (
            <p key={code} className="text-[11px] font-mono text-rose-200 break-words">
              {code}: {message}
            </p>
          ))}
        </div>
      ) : (
        <p className="text-[11px] text-muted">
          No protective policy has fired today. Daily, weekly and monthly loss limits, drawdown from the
          high-water mark, the consecutive-loss limit, stale data and a lost session each pause the engine.
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          disabled={exposure.loading}
          onClick={measure}
        >
          {exposure.loading ? 'Reading the broker…' : 'Measure exposure'}
        </Button>
        <Button
          variant="ghost"
          disabled={busy !== null || control.blocked}
          onClick={() => act('halt', () => endpoints.riskHalt(account.id, 'operator risk halt'))}
        >
          Halt this account
        </Button>
        {control.blocked ? (
          <div className="flex flex-wrap items-center gap-1.5">
            <input
              className={`${inputClass} min-w-[12rem]`}
              value={confirmName}
              onChange={(event) => setConfirmName(event.target.value)}
              placeholder={`type "${account.name}" to release`}
            />
            <Button
              variant="ghost"
              disabled={busy !== null || confirmName !== account.name}
              onClick={async () => {
                const payload = await act('release', () =>
                  endpoints.riskRelease(account.id, confirmName)
                );
                if (payload) setConfirmName('');
              }}
            >
              Release halt
            </Button>
          </div>
        ) : null}
      </div>
      <p className="text-[11px] text-muted">
        A halt refuses this account's orders and pauses its engine. It never closes a position. Releasing
        clears today's policy flags; if the loss that triggered them still stands, the engine pauses again on
        its next tick.
      </p>

      {exposure.error ? <ErrorNote error={exposure.error} onRetry={measure} /> : null}
      {exposure.data ? <ExposureTable payload={exposure.data} /> : null}
      <ErrorNote error={risk.error} onRetry={risk.refresh} />
    </Card>
  );
}


function ExposureTable({ payload }) {
  const report = payload.exposure || {};
  const limits = payload.limits || {};
  const currencies = Object.entries(limits.by_currency || {});
  const symbols = Object.entries(limits.by_symbol || {});

  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          gross {moneyOrDash(report.gross_notional, report.currency)}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          net {moneyOrDash(report.net_notional, report.currency)}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          gross × {report.gross_leverage ?? '—'} equity
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          cap {moneyOrDash(limits.gross?.limit, report.currency)}
        </div>
      </div>

      {currencies.length ? (
        <table className="w-full text-[11px] font-mono">
          <thead className="text-muted">
            <tr>
              <th className="text-left font-normal">leg</th>
              <th className="text-right font-normal">notional</th>
              <th className="text-right font-normal">cap</th>
              <th className="text-right font-normal">used</th>
            </tr>
          </thead>
          <tbody>
            {currencies.map(([code, row]) => (
              <tr key={code} className={row.ok ? '' : 'text-rose-300'}>
                <td>{code}</td>
                <td className="text-right">{moneyOrDash(row.used, report.currency)}</td>
                <td className="text-right">{moneyOrDash(row.limit, report.currency)}</td>
                <td className="text-right">{row.used_pct}%</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}

      {symbols.length ? (
        <p className="text-[11px] text-muted font-mono">
          by symbol:{' '}
          {symbols
            .map(([symbol, row]) => `${symbol} ${moneyOrDash(row.used, report.currency)}`)
            .join(' · ')}
        </p>
      ) : null}

      {payload.unmeasured?.length ? (
        <p className="text-[11px] text-amber-300">
          Unmeasured: {payload.unmeasured.join(', ')} — not in the instrument table, so these positions are
          excluded from the totals instead of being guessed.
        </p>
      ) : null}
      <p className="text-[11px] text-muted">{payload.spec_source}</p>
    </div>
  );
}


function moneyOrDash(value, currency) {
  if (value === null || value === undefined) return '—';
  return `${Number(value).toLocaleString('en-US', { maximumFractionDigits: 2 })}${currency ? ` ${currency}` : ''}`;
}

/** The account's own broker session: OAuth, snapshot, symbols, reconcile. */
function BrokerSessionPanel({ account, options, notify, onChanged }) {
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const [status, setStatus] = useState(null);
  const [link, setLink] = useState(null);
  const [code, setCode] = useState('');
  //: A live account's first credential blob is written by the exchange itself,
  //: so the risk acknowledgement has to travel with *this* call. Without it the
  //: server answers LIVE_ACKNOWLEDGEMENT_REQUIRED and live onboarding stops at
  //: the last step.
  const [acknowledgeLive, setAcknowledgeLive] = useState(false);
  const [exchange, setExchange] = useState(null);
  const [snapshot, setSnapshot] = useState(null);
  const [discovery, setDiscovery] = useState(null);
  const [symbols, setSymbols] = useState(null);
  const [reconciliation, setReconciliation] = useState(null);
  const [book, setBook] = useState(null);
  const [deals, setDeals] = useState(null);
  const [readiness, setReadiness] = useState(null);
  const [health, setHealth] = useState(null);

  const loadStatus = async () => {
    setBusy('status');
    setError(null);
    try {
      setStatus(await endpoints.oauthStatus());
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };

  const getLink = async () => {
    setBusy('link');
    setError(null);
    try {
      const result = await endpoints.oauthAuthorisation(account.id, 'trading');
      setLink(result);
      notify('Authorisation link created — open it, approve, then paste the code');
      if (result.url) window.open(result.url, '_blank', 'noopener,noreferrer');
    } catch (err) {
      setError(err);
      notify(err.message || 'Could not create the authorisation link', 'error');
    } finally {
      setBusy(null);
    }
  };

  const sendCode = async () => {
    if (!code.trim()) return;
    if (account.environment === 'live' && !acknowledgeLive) {
      notify('Tick the live risk acknowledgement before exchanging a live code', 'warning');
      return;
    }
    setBusy('exchange');
    setError(null);
    try {
      const result = await endpoints.oauthExchange(
        account.id,
        code.trim(),
        true,
        acknowledgeLive
      );
      setExchange(result);
      setCode('');
      setAcknowledgeLive(false);
      notify(
        result.verification?.verified
          ? 'Tokens stored and the session verified'
          : `Tokens stored; verification: ${result.verification?.code || 'not requested'}`,
        result.verification?.verified ? 'info' : 'warning'
      );
      await onChanged();
    } catch (err) {
      setError(err);
      notify(err.message || 'The code was refused', 'error');
    } finally {
      setBusy(null);
    }
  };

  const refreshToken = async () => {
    setBusy('refresh');
    setError(null);
    try {
      const result = await endpoints.oauthRefresh(account.id);
      setExchange({ token: result.token });
      notify(`Token refreshed; expires ${result.token?.expires_at?.slice(0, 16) || 'unknown'}`);
      await onChanged();
    } catch (err) {
      setError(err);
      notify(err.message || 'Refresh failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  const run = async (kind, action, setter, label) => {
    setBusy(kind);
    setError(null);
    try {
      setter(await action());
      notify(label);
    } catch (err) {
      setError(err);
      notify(err.message || `${kind} failed`, 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">Broker session</h3>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant={account.status === 'verified' ? 'success' : 'warning'}>
            {account.status === 'verified' ? 'VERIFIED' : 'NOT VERIFIED'}
          </Badge>
          <Badge variant="neutral">read-only</Badge>
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          balance {moneyOrDash(account.last_balance, account.currency)}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          equity {moneyOrDash(account.last_equity, account.currency)}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          margin used {moneyOrDash(account.last_margin_used, account.currency)}
        </div>
        <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
          observed {account.last_snapshot_at ? timestamp(account.last_snapshot_at) : 'never'}
        </div>
      </div>
      <p className="text-[11px] text-muted">
        {account.last_snapshot_note || account.verification_detail || 'No broker reading has been taken yet.'} A dash means the
        broker did not publish the value; it is never filled in with zero.
      </p>

      {account.broker === 'mt5' ? (
        <Callout
          tone={
            account.environment === 'live' && !options?.live_trading_permitted_by_deployment
              ? 'warning'
              : 'info'
          }
          title="Read through the deployment's MT5 bridge"
        >
          <p>
            This account is read through the bridge at{' '}
            <span className="font-mono">MT5_BRIDGE_URL</span> — a Windows gateway or a provider bridge, whichever this
            deployment declares (Settings → MT5 transport). If the server says{' '}
            <span className="font-mono">MT5_GATEWAY_NOT_CONFIGURED</span>, no bridge is configured yet.
          </p>
          {account.environment === 'live' ? (
            <p className="mt-1">
              A live session needs four things together:{' '}
              <span className="font-mono">MT5_LIVE_TRADING_ENABLED</span>, this deployment&apos;s live conjunction,{' '}
              <span className="font-mono">MT5_BRIDGE_ALLOW_LIVE=true</span> on the Windows host, and a recorded
              authorisation for <em>this</em> account.{' '}
              {options?.live_trading_permitted_by_deployment
                ? 'This deployment permits live trading; the account-level items above still decide it.'
                : 'This deployment does not permit live trading yet, so the session is refused by policy rather than by the gateway.'}
            </p>
          ) : (
            <p className="mt-1">A demo session opens without any of the live switches.</p>
          )}
          {account.environment === 'live' &&
          !options?.live_trading_permitted_by_deployment &&
          (options?.live_blocking_reasons || []).length ? (
            <ul className="mt-1 pl-4 list-disc font-mono">
              {(options.live_blocking_reasons || []).map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : null}
        </Callout>
      ) : null}

      <>
          <div className="flex flex-wrap items-center gap-2">
            {account.broker === 'ctrader' ? (
              <>
                <Button variant="secondary" onClick={loadStatus} disabled={busy === 'status'}>
                  <ShieldAlert className="w-3.5 h-3.5" /> {busy === 'status' ? 'Checking…' : 'OAuth status'}
                </Button>
                <Button variant="secondary" onClick={getLink} disabled={busy === 'link'}>
                  <KeyRound className="w-3.5 h-3.5" /> {busy === 'link' ? 'Creating…' : 'Authorisation link'}
                </Button>
              </>
            ) : null}
            <Button
              variant="secondary"
              onClick={() => run('snapshot', () => endpoints.accountSnapshot(account.id), setSnapshot, 'Snapshot refreshed')}
              disabled={busy === 'snapshot'}
            >
              <RefreshCw className={`w-3.5 h-3.5 ${busy === 'snapshot' ? 'animate-spin' : ''}`} /> Snapshot
            </Button>
            <Button
              variant="ghost"
              onClick={() => run('discovery', () => endpoints.accountDiscovery(account.id), setDiscovery, 'Account list read')}
              disabled={busy === 'discovery'}
            >
              {busy === 'discovery' ? 'Reading…' : 'Discover accounts'}
            </Button>
            <Button
              variant="ghost"
              onClick={() => run('symbols', () => endpoints.accountSymbols(account.id, account.symbols), setSymbols, 'Symbols read')}
              disabled={busy === 'symbols'}
            >
              {busy === 'symbols' ? 'Reading…' : 'Symbols'}
            </Button>
            <Button
              variant="ghost"
              onClick={() => run('book', () => endpoints.accountPositions(account.id), setBook, 'Positions read')}
              disabled={busy === 'book'}
            >
              {busy === 'book' ? 'Reading…' : 'Positions'}
            </Button>
            <Button
              variant="ghost"
              onClick={() => run('deals', () => endpoints.accountDeals(account.id, 7), setDeals, 'Deal history read')}
              disabled={busy === 'deals'}
            >
              {busy === 'deals' ? 'Reading…' : 'Deals'}
            </Button>
            <Button
              variant="ghost"
              onClick={() => run('reconcile', () => endpoints.accountReconciliation(account.id), setReconciliation, 'Reconciliation complete')}
              disabled={busy === 'reconcile'}
            >
              {busy === 'reconcile' ? 'Comparing…' : 'Reconcile'}
            </Button>
            <Button
              variant="ghost"
              onClick={() => run('health', () => endpoints.accountSession(account.id), setHealth, 'Session diagnostics read')}
              disabled={busy === 'health'}
            >
              {busy === 'health' ? 'Checking…' : 'Session'}
            </Button>
            <Button
              variant="ghost"
              onClick={() => run('readiness', () => endpoints.accountReadiness(account.id), setReadiness, 'Readiness evaluated')}
              disabled={busy === 'readiness'}
            >
              {busy === 'readiness' ? 'Evaluating…' : 'Readiness'}
            </Button>
            {account.broker === 'ctrader' ? (
              <Button variant="ghost" onClick={refreshToken} disabled={busy === 'refresh'}>
                {busy === 'refresh' ? 'Refreshing…' : 'Refresh token'}
              </Button>
            ) : null}
          </div>

          {link ? (
            <div className="space-y-2 p-2.5 rounded border border-[#252A3C] bg-[#0B0D12]">
              <p className="text-[11px] text-zinc-400">
                Open this link, approve access, then paste the returned <span className="font-mono">code</span> below within
                about a minute. State <span className="font-mono">{link.state?.slice(0, 10)}…</span>
              </p>
              <a className="text-[11px] font-mono text-violet-300 break-all" href={link.url} target="_blank" rel="noreferrer">
                {link.url}
              </a>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  className={`${inputClass} flex-1 min-w-[14rem] font-mono`}
                  value={code}
                  onChange={(event) => setCode(event.target.value)}
                  placeholder="paste the authorisation code"
                />
                <Button
                  onClick={sendCode}
                  disabled={
                    busy === 'exchange' ||
                    !code.trim() ||
                    (account.environment === 'live' && !acknowledgeLive)
                  }
                >
                  {busy === 'exchange' ? 'Exchanging…' : 'Exchange code'}
                </Button>
              </div>
              {account.environment === 'live' ? (
                <label className="flex items-start gap-2 text-[11px] text-amber-200/90">
                  <input
                    type="checkbox"
                    className="mt-0.5 accent-violet-500"
                    checked={acknowledgeLive}
                    onChange={(event) => setAcknowledgeLive(event.target.checked)}
                  />
                  <span>
                    I understand this exchange stores live-account credentials. It is a risk acknowledgement, not
                    execution authorisation — the account still needs its own recorded authorisation and this
                    deployment&apos;s live conjunction before any order can exist.
                  </span>
                </label>
              ) : null}
            </div>
          ) : null}

          {status ? (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                client id {status.client_id_configured ? 'configured' : 'missing'}
              </div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                secret {status.client_secret_configured ? 'configured' : 'missing'}
              </div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                redirect {status.redirect_uri_configured ? 'configured' : 'missing'}
              </div>
              <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
                pending flows {status.pending_flows}
              </div>
            </div>
          ) : null}

          {account.broker === 'ctrader' && exchange ? (
            <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
              <div>token: {exchange.token ? `expires ${String(exchange.token.expires_at).slice(0, 16)}` : 'stored'}</div>
              {exchange.verification ? (
                <div>
                  verification: {exchange.verification.status || 'unknown'} · {exchange.verification.code || exchange.verification.detail}
                </div>
              ) : null}
            </div>
          ) : null}
        </>


      <ErrorNote error={error} />

      {snapshot ? (
        <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
          <div>
            {snapshot.account} · {snapshot.environment} · {snapshot.currency || 'currency unknown'}
          </div>
          <div>
            balance {moneyOrDash(snapshot.balance, snapshot.currency)} · equity{' '}
            {moneyOrDash(snapshot.equity, snapshot.currency)} ({snapshot.equity_source})
          </div>
          <div>
            positions {snapshot.positions_count} · pending {snapshot.pending_orders_count} · symbols {snapshot.symbols_count ?? '—'}
          </div>
          {(snapshot.warnings || []).map((warning) => (
            <div key={warning} className="text-amber-300">{warning}</div>
          ))}
        </div>
      ) : null}

      {discovery ? (
        <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
          <div>{discovery.discovered.length} account(s) on this token · registered match: {String(discovery.matches_registered)}</div>
          {discovery.discovered.map((row) => (
            <div key={row.account_id} className="text-zinc-400">
              {row.account} · {row.environment}
            </div>
          ))}
        </div>
      ) : null}

      {symbols ? (
        <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
          {symbols.symbols.map((row) => (
            <div key={row.symbol} className={row.listed ? 'text-zinc-300' : 'text-amber-300'}>
              {row.symbol}: {row.listed ? `id ${row.symbol_id} · ${row.digits ?? '—'} digits · lot ${row.lot_size_cents ?? '—'}` : row.detail}
            </div>
          ))}
        </div>
      ) : null}


      {book ? (
        <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
          <div>
            {book.count} open position(s), {book.pending_count} pending order(s)
          </div>
          {book.positions.map((row) => (
            <div key={row.position_id} className="flex flex-wrap gap-2 text-zinc-400">
              <span className="text-zinc-200">{row.symbol || `#${row.symbol_id}`}</span>
              <span className={row.side === 'buy' ? 'text-emerald-400' : 'text-rose-400'}>{row.side}</span>
              <span>{row.lots != null ? `${row.lots} lots` : `${row.volume_units} units`}</span>
              <span>entry {row.entry_price ?? '—'}</span>
              <span>SL {row.stop_price ?? '—'}</span>
              <span>TP {row.target_price ?? '—'}</span>
              <span className={row.protection ? 'text-emerald-400' : 'text-amber-300'}>
                {row.protection ? 'protected' : 'UNPROTECTED'}
              </span>
            </div>
          ))}
          {book.pending_orders.map((row) => (
            <div key={row.order_id} className="text-muted">
              pending {row.order_type} {row.side} {row.symbol || `#${row.symbol_id}`} at {row.price ?? '—'}
            </div>
          ))}
        </div>
      ) : null}

      {deals ? (
        <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
          <div>{deals.deals.length} realised deal(s) in the last {deals.days} day(s)</div>
          {deals.deals.slice(0, 10).map((row) => (
            <div key={row.deal_id} className="text-zinc-400">
              #{row.deal_id} {row.side} {row.volume} @ {row.price} · profit {row.profit ?? '—'} · commission{' '}
              {row.commission ?? '—'} · swap {row.swap ?? '—'}
            </div>
          ))}
        </div>
      ) : null}

      {health ? (
        <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
          <div>
            {health.host}:{health.port} · authenticated {String(health.authenticated)} · order capable{' '}
            {String(health.order_capable)} · requests {health.requests_sent}
          </div>
          <div className="text-muted">
            allowed payload types: {(health.allowed_request_types || []).join(', ')}
          </div>
        </div>
      ) : null}

      {readiness ? (
        <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
          <div>
            ready {String(readiness.ready)} · simulated {String(readiness.simulated)}
          </div>
          {(readiness.gates || []).map((gate) => (
            <div key={gate.gate} className={gate.ok ? 'text-emerald-300' : 'text-amber-300'}>
              {gate.gate}: {gate.ok ? 'ok' : 'blocked'} — {gate.detail}
            </div>
          ))}
          <div className="text-muted">{readiness.note}</div>
        </div>
      ) : null}

      {reconciliation ? (
        <div className="p-2.5 rounded border border-[#252A3C] bg-[#0B0D12] text-[11px] font-mono text-zinc-300 space-y-1">
          <div>clean: {String(reconciliation.clean)} · scope: {reconciliation.ledger_scope}</div>
          <div>broker-only: {reconciliation.broker_only.length} · local-only: {reconciliation.local_only.length}</div>
          <div>unprotected: {reconciliation.unprotected.length}</div>
        </div>
      ) : null}
    </Card>
  );
}

export default function AccountRegistryPanel({ notify }) {
  const accounts = useApi(() => endpoints.accounts(), [], { pollMs: 30000 });
  const options = useApi(() => endpoints.accountOptions(), []);
  const connections = useApi(() => endpoints.connections(), [], { pollMs: 60000 });
  const [selectedId, setSelectedId] = useState(null);
  const [emergency, setEmergency] = useState({ confirming: false, busy: false });

  const list = accounts.data?.accounts || [];
  const summary = accounts.data?.summary || {};
  const selected = useMemo(
    () => list.find((item) => item.id === selectedId) || list[0] || null,
    [list, selectedId]
  );

  const refreshAll = async () => {
    await Promise.all([accounts.refresh(), connections.refresh()]);
  };

  return (
    <div className="space-y-4">
      <Card className="p-3.5 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="purple">{summary.accounts || 0} ACCOUNTS</Badge>
          <Badge variant="warning">{summary.demo_accounts || 0} DEMO</Badge>
          <Badge variant={(summary.live_accounts || 0) > 0 ? 'danger' : 'neutral'}>
            {summary.live_accounts || 0} LIVE
          </Badge>
          <Badge variant="neutral">{summary.credentials_stored || 0} WITH CREDENTIALS</Badge>
          <Badge variant="neutral">{summary.engines || 0} ENGINES</Badge>
        </div>
        <Button variant="secondary" onClick={refreshAll} disabled={accounts.loading}>
          <RefreshCw className={`w-3.5 h-3.5 ${accounts.loading ? 'animate-spin' : ''}`} /> Refresh
        </Button>
      </Card>

      <Card className="p-3.5 flex flex-wrap items-start justify-between gap-2 border border-rose-900/40">
        <div className="space-y-1 max-w-xl">
          <h3 className="text-sm font-semibold flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 text-rose-300" /> Emergency stop
          </h3>
          <p className="text-[11px] text-zinc-400">
            Halts the durable kill switch and stops every engine in this deployment. Open positions stay with the
            broker and are reported, never closed, by this action. Releasing the halt is a separate, deliberate step
            in the safety panel.
          </p>
        </div>
        {emergency.confirming ? (
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              variant="danger"
              disabled={emergency.busy}
              onClick={async () => {
                setEmergency({ confirming: true, busy: true });
                try {
                  const result = await endpoints.emergencyStopEngines('operator emergency stop');
                  notify?.(
                    `Kill switch ${result.halted ? 'halted' : 'NOT halted'} · ${result.stopped.length} engine(s) stopped`,
                    result.halted ? 'success' : 'error'
                  );
                  await refreshAll();
                } catch (error) {
                  notify?.(error.message || 'The emergency stop was refused', 'error');
                } finally {
                  setEmergency({ confirming: false, busy: false });
                }
              }}
            >
              {emergency.busy ? 'Stopping…' : 'Confirm emergency stop'}
            </Button>
            <Button
              variant="ghost"
              disabled={emergency.busy}
              onClick={() => setEmergency({ confirming: false, busy: false })}
            >
              Cancel
            </Button>
          </div>
        ) : (
          <Button variant="ghost" onClick={() => setEmergency({ confirming: true, busy: false })}>
            Emergency stop all engines
          </Button>
        )}
      </Card>

      <Callout tone="info" title="What this registry does and does not do">
        Accounts and their scoped configuration are real and durable. A per-account broker session opens with that
        account's own encrypted credentials, reads only (snapshot, positions, deals, symbols) and can never send an
        order. Live accounts are refused here unless this deployment permits live trading <em>and</em> the account
        itself has been authorised above.
      </Callout>

      <ErrorNote error={accounts.error || options.error || connections.error} onRetry={refreshAll} />
      {accounts.loading && !accounts.data ? <Loading label="Loading accounts…" /> : null}

      <CreateAccountForm options={options.data} notify={notify} onCreated={async (created) => {
        setSelectedId(created.id);
        await refreshAll();
      }} />

      {list.length ? (
        <Card className="overflow-hidden">
          <div className="flex items-center justify-between px-4 py-3 border-b border-[#1E2230]">
            <h2 className="text-sm font-semibold">Registered accounts</h2>
            <span className="text-[10px] font-mono text-muted">select to inspect</span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-[#0B0D12] text-[11px] uppercase text-zinc-400 border-b border-[#1E2230]">
                <tr>
                  <th className="py-2.5 px-3">Name</th>
                  <th className="py-2.5 px-2">Broker</th>
                  <th className="py-2.5 px-2">Environment</th>
                  <th className="py-2.5 px-2">Currency</th>
                  <th className="py-2.5 px-2">Mode</th>
                  <th className="py-2.5 px-2">Credentials</th>
                  <th className="py-2.5 px-2">Engine</th>
                  <th className="py-2.5 px-3 text-right">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#181C28] font-mono">
                {list.map((account) => (
                  <tr
                    key={account.id}
                    onClick={() => setSelectedId(account.id)}
                    className={`cursor-pointer ${selected?.id === account.id ? 'bg-violet-600/10' : 'hover:bg-[#151822]'}`}
                  >
                    <td className="py-2.5 px-3 font-sans font-semibold">{account.name}</td>
                    <td className="py-2.5 px-2">{(account.broker || '').toUpperCase()}</td>
                    <td className="py-2.5 px-2">{account.environment}</td>
                    <td className="py-2.5 px-2">{account.currency}</td>
                    <td className="py-2.5 px-2">{account.execution_mode}</td>
                    <td className="py-2.5 px-2">
                      <Badge variant={account.credentials.present ? 'success' : 'neutral'}>
                        {account.credentials.present ? account.credentials.hint || 'stored' : 'none'}
                      </Badge>
                    </td>
                    <td className="py-2.5 px-2">{account.engine ? account.engine.state : '—'}</td>
                    <td className="py-2.5 px-3 text-right text-zinc-400">{timestamp(account.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      ) : (
        <Card className="p-4 text-xs text-zinc-400">
          No account is registered yet. Adding one writes a database row — no Python change is needed.
        </Card>
      )}

      {selected ? (
        <AccountDetail account={selected} options={options.data} onChanged={refreshAll} notify={notify} />
      ) : null}

      <Card className="p-4 space-y-2">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">Broker connections</h3>
          <Badge variant="neutral">{`${connections.data?.count ?? 0} CONFIGURED`}</Badge>
        </div>
        <p className="text-[11px] text-zinc-400">
          A connection records which broker and which environment an account belongs to. Creating an account with no
          connection id provisions a default one for that broker/environment pair.
        </p>
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-2 text-[11px] font-mono">
          {(connections.data?.connections || []).map((connection) => (
            <div key={connection.id} className="p-2.5 rounded bg-[#0B0D12] border border-[#1E2230]">
              <div className="text-zinc-200">{connection.name}</div>
              <div className="text-muted mt-0.5">
                {connection.broker}/{connection.environment} · {connection.status}
              </div>
            </div>
          ))}
          {!(connections.data?.connections || []).length ? (
            <div className="text-muted">No connection yet — the first account creates one.</div>
          ) : null}
        </div>
      </Card>
    </div>
  );
}

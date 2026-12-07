/**
 * Deployment secrets — the admin's rotation panel.
 *
 * Write-only by construction: the server answers with a fingerprint and a
 * last-four hint, never a value, and this panel never stores what was typed after
 * it is submitted. Every change is a **file** write, so the panel repeats the
 * server's `restart_required` instead of claiming the value is live.
 *
 * The refusal list is rendered, not hidden: a key that decides whether live money
 * may move (`LIVE_TRADING_ENABLED` and its siblings) is not editable from a
 * browser, and the admin can read *why* rather than find a missing input.
 */
import { useState } from 'react';
import { AlertTriangle, KeyRound, RefreshCw, ShieldCheck } from 'lucide-react';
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

export default function DeploymentSecretsPanel({ notify }) {
  const posture = useApi(() => endpoints.deploymentSecrets(), [], { pollMs: 60000 });
  const [draft, setDraft] = useState({});
  const [plan, setPlan] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);

  const rows = posture.data?.secrets || [];
  const protectedRows = posture.data?.protected || [];
  const changeable = posture.data?.changeable_here !== false;
  const dirtyKeys = Object.keys(draft).filter((key) => String(draft[key] || '').length);

  const submit = async (apply) => {
    setBusy(apply ? 'apply' : 'check');
    setError(null);
    try {
      const result = await endpoints.setDeploymentSecret({
        changes: Object.fromEntries(dirtyKeys.map((key) => [key, draft[key]])),
        apply,
      });
      setPlan(result);
      if (apply) {
        //: The typed values are dropped as soon as the server has them; the panel
        //: shows fingerprints from here on.
        setDraft({});
        posture.refresh();
        notify('Deployment secrets written; restart required');
      } else {
        notify(result.ok ? 'Change validated; nothing written' : 'Change refused');
      }
    } catch (err) {
      setPlan(err.detail?.plan || null);
      setError(err);
      notify(err.message || 'The change was refused', 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4">
      <Callout tone="locked" title="Write-only, admin-only, restart-required">
        {posture.data?.note ||
          'Values are never returned. A change is written to the environment file with a backup and takes effect when the process restarts.'}
      </Callout>

      {posture.error ? <ErrorNote error={posture.error} onRetry={posture.refresh} /> : null}
      {error ? <ErrorNote error={error} /> : null}
      {!changeable && posture.data ? (
        <Callout tone="warning" title="This deployment cannot rewrite its environment file">
          {posture.data.reason} — change the file on the host instead.
        </Callout>
      ) : null}

      {posture.loading && !posture.data ? <Loading label="Reading the secret register…" /> : null}

      {plan ? (
        <Card className="p-3 space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant={plan.ok ? 'success' : 'danger'}>
              {plan.ok ? 'PLAN OK' : 'REFUSED'}
            </Badge>
            {plan.applied ? <Badge variant="warning">WRITTEN · RESTART REQUIRED</Badge> : null}
            {plan.backup ? (
              <span className="font-mono text-[11px] text-muted">backup {plan.backup}</span>
            ) : null}
          </div>
          {plan.detail ? <p className="text-[11px] text-zinc-400">{plan.detail}</p> : null}
          {(plan.blockers || []).map((blocker) => (
            <p key={blocker} className="text-[11px] text-rose-300">
              {blocker}
            </p>
          ))}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 text-[11px] font-mono">
            {Object.entries(plan.changes || {}).map(([key, row]) => (
              <div
                key={key}
                className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-[#0B0D12] border border-[#1B1F2C]"
              >
                <span className="text-zinc-300">{key}</span>
                <span
                  className={
                    row.action === 'refused'
                      ? 'text-rose-300'
                      : row.changed
                        ? 'text-amber-300'
                        : 'text-muted'
                  }
                >
                  {row.action === 'refused'
                    ? `refused: ${row.reason}`
                    : `${row.action} · ${row.next_fingerprint || '—'}`}
                </span>
              </div>
            ))}
          </div>
        </Card>
      ) : null}

      <Card className="p-3 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-zinc-200">
            <KeyRound className="w-3.5 h-3.5 text-violet-300" /> Rotatable secrets
          </div>
          <Button variant="secondary" onClick={() => posture.refresh()}>
            <RefreshCw className="w-3.5 h-3.5" /> Refresh
          </Button>
        </div>

        <div className="space-y-2.5">
          {rows.map((row) => (
            <div
              key={row.key}
              className="p-2.5 rounded-lg bg-[#0B0D12] border border-[#1B1F2C] space-y-1.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-mono text-[11px] text-zinc-200">{row.key}</span>
                <span className="flex items-center gap-1.5">
                  <Badge variant={row.configured ? 'success' : 'neutral'}>
                    {row.configured ? 'SET' : 'EMPTY'}
                  </Badge>
                  {row.fingerprint ? (
                    <span className="text-[10px] font-mono text-muted">{row.fingerprint}</span>
                  ) : null}
                  <Badge variant="neutral">{row.in_file ? 'ENV FILE' : 'PROCESS'}</Badge>
                </span>
              </div>
              <Field label={row.label} hint={row.help}>
                <input
                  type={row.kind === 'secret' ? 'password' : 'text'}
                  value={draft[row.key] ?? ''}
                  onChange={(event) =>
                    setDraft((current) => ({ ...current, [row.key]: event.target.value }))
                  }
                  placeholder={row.configured ? 'leave blank to keep' : 'not set'}
                  autoComplete="off"
                  spellCheck={false}
                  className={inputClass}
                />
              </Field>
            </div>
          ))}
          {!rows.length && !posture.loading ? (
            <p className="text-xs text-muted">The server reported no rotatable secrets.</p>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-[#1E2230]">
          <Button
            variant="secondary"
            onClick={() => submit(false)}
            disabled={!changeable || !dirtyKeys.length || Boolean(busy)}
          >
            {busy === 'check' ? 'Validating…' : 'Validate change'}
          </Button>
          <Button
            onClick={() => submit(true)}
            disabled={!changeable || !dirtyKeys.length || Boolean(busy)}
          >
            {busy === 'apply' ? 'Writing…' : 'Write to environment file'}
          </Button>
          <span className="text-[11px] text-muted">
            {dirtyKeys.length
              ? `${dirtyKeys.length} key(s) staged · a blank value clears the key`
              : 'Type a new value to stage a change'}
          </span>
        </div>
      </Card>

      <Card className="p-3 space-y-2">
        <div className="flex items-center gap-2 text-xs font-semibold text-rose-200">
          <AlertTriangle className="w-3.5 h-3.5" /> Not editable from a browser
        </div>
        <p className="text-[11px] text-muted">
          These decide whether real money can move, or would let a browser session mint its own
          authority. They are refused by name, not merely absent from the list.
        </p>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 text-[11px]">
          {protectedRows.map((row) => (
            <div
              key={row.key}
              className="flex items-start justify-between gap-2 px-2 py-1 rounded bg-[#140E12] border border-rose-500/20"
            >
              <span className="font-mono text-rose-200">{row.key}</span>
              <span className="text-muted text-right">{row.reason}</span>
            </div>
          ))}
        </div>
        <p className="text-[11px] text-muted flex items-center gap-1.5">
          <ShieldCheck className="w-3.5 h-3.5 text-emerald-400" />
          Rotation is audited and announced on Telegram; the values are never logged.
        </p>
      </Card>
    </div>
  );
}

/**
 * MT5 transport — where every MT5 session connects (admin only).
 *
 * This is the one browser-writable setting that decides an endpoint, and it is a
 * **process** setting: the server edits its environment file, keeps a timestamped
 * backup, and answers `restart_required`. This panel shows that answer rather than
 * implying the change is live. It never displays the bearer token — only a
 * fingerprint — and it refuses to look operable when the deployment's file is not
 * writable (a read-only container), pointing at the CLI instead.
 */
import { useState } from 'react';
import { AlertTriangle, RefreshCw, ShieldCheck } from 'lucide-react';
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

export default function Mt5TransportPanel({ notify }) {
  const posture = useApi(() => endpoints.mt5Transport(), [], { pollMs: 30000 });
  const [url, setUrl] = useState('');
  const [token, setToken] = useState('');
  const [plan, setPlan] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);

  const submit = async (payload, label) => {
    setBusy(label);
    setError(null);
    try {
      const result = await endpoints.setMt5Transport(payload);
      setPlan(result);
      notify(
        result.applied
          ? 'Written. Restart the API (and any running engines) for it to apply.'
          : result.ok
            ? 'Check passed — nothing was written.'
            : 'Check found blockers — nothing was written.',
        result.applied ? 'warning' : result.ok ? 'info' : 'warning'
      );
      if (result.applied) {
        setToken('');
        await posture.refresh();
      }
    } catch (caught) {
      setPlan(caught?.plan || null);
      setError(caught);
      notify(caught.message || 'The change was refused', 'error');
    } finally {
      setBusy(null);
    }
  };

  if (posture.error) {
    return <ErrorNote error={posture.error} onRetry={posture.refresh} />;
  }
  if (!posture.data) return <Loading label="Reading the MT5 transport" />;

  const data = posture.data;
  const canWrite = Boolean(data.writable);

  return (
    <div className="space-y-4">
      <Callout tone="locked" title="Deployment-wide, and admin-only">
        This changes where <span className="font-mono">every</span> MT5 session and engine connects. It is written to the
        deployment&apos;s environment file, so it cannot take effect in a running process: the server keeps a timestamped
        backup and answers <span className="font-mono">restart_required</span>. It never enables live trading — the
        conjunction, the per-account authorisation and the kill switch still decide that.
      </Callout>

      <Card className="p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">Current transport</h3>
          <div className="flex items-center gap-2">
            <Badge variant={data.transport === 'configured' ? 'success' : 'warning'}>
              {data.transport === 'configured' ? 'CONFIGURED' : 'NOT CONFIGURED'}
            </Badge>
            {data.restart_pending ? <Badge variant="warning">RESTART PENDING</Badge> : null}
            <Button variant="secondary" onClick={posture.refresh}>
              <RefreshCw className="w-3.5 h-3.5" /> Refresh
            </Button>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px] font-mono">
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
            in effect: {data.effective.url || '—'} · token {data.effective.token_fingerprint || '—'}
          </div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
            in file: {data.file.url || '—'} · token {data.file.token_fingerprint || '—'}
          </div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
            simulated {String(data.effective.simulated)} · mt5 {data.mt5_enabled ? 'enabled' : 'off'}
          </div>
          <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
            env file {data.env_file} · {data.writable ? 'writable' : 'not writable'}
          </div>
        </div>

        {data.restart_pending ? (
          <p className="text-[11px] text-amber-300">
            The file differs from what this process loaded. A restart applies it; running engines keep the endpoint they
            started with.
          </p>
        ) : null}
        <p className="text-[11px] text-muted">{data.note}</p>
      </Card>

      {!canWrite ? (
        <Callout tone="warning" title="This deployment cannot rewrite its own environment">
          <p>
            {data.writable_detail}. This is expected in a read-only container: change the host file instead, then restart.
          </p>
          <p className="mt-1 font-mono text-[11px]">
            python scripts/declare_live_transport.py --broker mt5 --apply
          </p>
        </Callout>
      ) : (
        <Card className="p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">Point MT5 at a bridge</h3>
            <Badge variant="neutral">admin role required</Badge>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <Field label="Bridge URL" hint="https, or http to a loopback/private host">
              <input
                className={inputClass}
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                placeholder="https://mt5.example.com"
                autoComplete="off"
              />
            </Field>
            <Field label="Bridge token" hint="write-only; never returned">
              <input
                className={inputClass}
                type="password"
                value={token}
                onChange={(event) => setToken(event.target.value)}
                placeholder="the token the bridge was started with"
                autoComplete="new-password"
              />
            </Field>
          </div>
          <p className="text-[11px] text-muted">
            Saving also sets <span className="font-mono">MT5_SIMULATED=false</span>; otherwise the legacy adapter would
            keep using the simulator while this URL sat unused.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={() => submit({ url, token }, 'check')} disabled={Boolean(busy)}>
              <ShieldCheck className="w-3.5 h-3.5" /> Check (writes nothing)
            </Button>
            <Button onClick={() => submit({ url, token, apply: true }, 'apply')} disabled={Boolean(busy)}>
              Write and require a restart
            </Button>
            <Button
              variant="secondary"
              onClick={() => submit({ clear: true, apply: true }, 'clear')}
              disabled={Boolean(busy)}
            >
              Clear the transport
            </Button>
          </div>
          <ErrorNote error={error} />
        </Card>
      )}

      {plan ? (
        <Card className="p-4 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">Result</h3>
            <Badge variant={plan.ok ? (plan.applied ? 'warning' : 'success') : 'warning'}>
              {plan.applied ? 'WRITTEN · RESTART REQUIRED' : plan.ok ? 'CHECK PASSED' : 'REFUSED'}
            </Badge>
          </div>
          {plan.blockers?.length ? (
            <ul className="text-[11px] text-amber-300 space-y-1">
              {plan.blockers.map((item) => (
                <li key={item} className="flex gap-1">
                  <AlertTriangle className="w-3 h-3 mt-0.5 shrink-0" /> {item}
                </li>
              ))}
            </ul>
          ) : null}
          {plan.notes?.length ? (
            <ul className="text-[11px] text-zinc-400 space-y-1">
              {plan.notes.map((item) => (
                <li key={item}>· {item}</li>
              ))}
            </ul>
          ) : null}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px] font-mono">
            <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
              url {plan.next?.url || '—'} · token {plan.next?.token_fingerprint || '—'}
            </div>
            <div className="p-2 rounded bg-[#0B0D12] border border-[#1E2230]">
              simulated {String(plan.next?.simulated)} · backup {plan.backup || 'none needed'}
            </div>
          </div>
          {plan.applied && plan.restart_required ? (
            <p className="text-[11px] text-amber-300">
              Restart the API (and any running engine) for the change to apply: {plan.engine_impact}
            </p>
          ) : null}
        </Card>
      ) : null}
    </div>
  );
}

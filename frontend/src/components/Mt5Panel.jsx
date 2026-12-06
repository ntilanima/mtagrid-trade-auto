import { useEffect, useState } from 'react';
import { endpoints } from '../lib/api';
import { Badge, Card, Callout } from './ui';

/**
 * MT5 connector panel.
 *
 * Reads and session control only. There is no order control anywhere in this
 * component, because there is no MT5 order route to call: execution belongs to a
 * per-account engine with `execution_mode=demo`, and the server refuses every
 * order-shaped path.
 */
export default function Mt5Panel({ notify }) {
  const [status, setStatus] = useState(null);
  const [accounts, setAccounts] = useState([]);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);

  const load = async () => {
    try {
      const body = await endpoints.mt5Status();
      setStatus(body);
      setError(null);
    } catch (err) {
      setError(err);
    }
    try {
      const body = await endpoints.mt5Accounts();
      setAccounts(body.accounts || []);
    } catch {
      setAccounts([]);
    }
  };

  useEffect(() => {
    load();
    const timer = setInterval(load, 10000);
    return () => clearInterval(timer);
  }, []);

  const act = async (key, fn, message) => {
    setBusy(key);
    try {
      await fn();
      notify?.(message, 'info');
      await load();
    } catch (err) {
      notify?.(err.message || 'MT5 action failed', 'error');
    } finally {
      setBusy(null);
    }
  };

  const permitted = Boolean(status?.permitted);
  const links = status?.links || [];

  return (
    <Card className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">MetaTrader 5 connector</h3>
          <p className="text-[11px] text-muted">
            Demo and live sessions. A connection is reported only after the account proves it is the
            environment the session declared.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={status?.enabled ? 'success' : 'neutral'}>
            MT5: {status?.enabled ? 'ENABLED' : 'OFF'}
          </Badge>
          <Badge variant={permitted ? 'success' : 'warning'}>
            ENV: {(status?.environment || 'unset').toUpperCase()}
          </Badge>
          <Badge variant={status?.live_permitted ? 'warning' : 'neutral'}>
            LIVE: {status?.live_permitted ? 'PERMITTED' : 'LOCKED'}
          </Badge>
        </div>
      </div>

      {!permitted && status ? (
        <Callout tone="warning" title="Connector is not permitted to open a session">
          {status.refusal}
        </Callout>
      ) : null}

      {error ? (
        <p className="text-[11px] text-rose-400">
          Status unavailable: {error.message || 'request failed'}
        </p>
      ) : null}

      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3 text-[11px]">
        <Detail label="Gateway" value={status?.gateway_configured ? 'configured' : 'not configured'} />
        <Detail label="Terminal" value={status?.simulated ? 'simulated' : 'real'} />
        <Detail label="Reconnect" value={status?.reconnect_enabled ? 'on' : 'off'} />
        <Detail label="Heartbeat" value={`${status?.heartbeat_interval_seconds ?? '—'} s`} />
        <Detail label="Timeout" value={`${status?.connection_timeout_seconds ?? '—'} s`} />
        <Detail label="Open links" value={String(links.length)} />
      </div>

      <div className="space-y-2">
        {accounts.length === 0 ? (
          <p className="text-[11px] text-muted">
            No MT5 account is registered. Add one in Settings → Account registry (broker <code>mt5</code>,
            environment <code>demo</code> or <code>live</code>), then store its login, password and server.
          </p>
        ) : (
          accounts.map((account) => (
            <div
              key={account.id}
              className="rounded-lg border border-white/5 bg-white/[0.02] p-2.5 space-y-1.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-medium">{account.name}</span>
                  <Badge variant={account.environment === 'demo' ? 'success' : 'warning'}>
                    {account.environment.toUpperCase()}
                  </Badge>
                  <Badge variant={account.credentials_present ? 'neutral' : 'warning'}>
                    {account.credentials_present ? 'credentials stored' : 'no credentials'}
                  </Badge>
                </div>
                <Badge variant={account.link?.verified ? 'success' : 'neutral'}>
                  {account.link?.state || 'DISCONNECTED'}
                </Badge>
              </div>
              <div className="grid gap-1 sm:grid-cols-2 lg:grid-cols-4 text-[11px] text-zinc-400">
                <span>server: {account.link?.server || '—'}</span>
                <span>login: {account.link?.login || account.account_number || '—'}</span>
                <span>balance: {account.last_balance ?? 'not published'}</span>
                <span>equity: {account.last_equity ?? 'not published'}</span>
              </div>
              {account.link?.last_error ? (
                <p className="text-[11px] text-rose-400">
                  {account.link.state}: {account.link.last_error}
                </p>
              ) : null}
              <div className="flex flex-wrap gap-2 pt-1">
                <button
                  type="button"
                  disabled={!permitted || busy === `open-${account.id}`}
                  onClick={() =>
                    act(
                      `open-${account.id}`,
                      () => endpoints.mt5OpenSession(account.id),
                      'MT5 session verified'
                    )
                  }
                  className="rounded border border-white/10 px-2 py-1 text-[11px] disabled:opacity-40"
                >
                  Open session
                </button>
                <button
                  type="button"
                  disabled={busy === `close-${account.id}`}
                  onClick={() =>
                    act(
                      `close-${account.id}`,
                      () => endpoints.mt5CloseSession(account.id),
                      'MT5 session closed'
                    )
                  }
                  className="rounded border border-white/10 px-2 py-1 text-[11px] disabled:opacity-40"
                >
                  Close session
                </button>
              </div>
            </div>
          ))
        )}
      </div>

      <p className="text-[10px] text-muted">
        This panel reads and controls sessions only. It cannot place, modify or close a trade: order routes do not
        exist in this build, and the safety middleware refuses every order-shaped request.
      </p>
    </Card>
  );
}

function Detail({ label, value }) {
  return (
    <div className="rounded-lg border border-white/5 bg-white/[0.02] px-2 py-1.5">
      <div className="uppercase tracking-wider text-muted">{label}</div>
      <div className="text-zinc-200">{value}</div>
    </div>
  );
}

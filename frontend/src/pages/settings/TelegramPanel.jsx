/**
 * Telegram connection settings.
 *
 * The bot token is a credential, so it is write-only here: the server encrypts
 * it (the same Fernet cipher as broker credentials), never returns it, validates
 * it against Telegram before saving and redacts it from every audit row. Nothing
 * on this panel can place, close or resize an order — it configures a messaging
 * and account-verification channel only.
 */
import { useEffect, useState } from 'react';
import { MessageCircle, RefreshCw, Search, Send, ShieldCheck, Trash2 } from 'lucide-react';
import { Badge, Button, Callout, Card, ErrorNote, Field, inputClass, Loading, StatTile } from '../../components/ui.jsx';
import { endpoints } from '../../lib/api.js';
import { useApi } from '../../lib/hooks.js';

export default function TelegramPanel({ notify }) {
  const state = useApi(() => endpoints.telegramSettings(), []);
  const data = state.data;

  const [botToken, setBotToken] = useState('');
  const [verificationToken, setVerificationToken] = useState('');
  const [chatId, setChatId] = useState('');
  const [verificationEnabled, setVerificationEnabled] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [detecting, setDetecting] = useState(false);
  const [foundChats, setFoundChats] = useState([]);
  const [testResult, setTestResult] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!data) return;
    setChatId(data.chat_id || '');
    setVerificationEnabled(Boolean(data.verification_enabled));
    setBotToken('');
    setVerificationToken('');
  }, [data]);

  const save = async () => {
    setSaving(true);
    setError(null);
    //: Only send a field the operator actually changed. An empty *token* box means
    //: "keep the stored token"; for the chat id the same rule has to hold, or a
    //: save that only changed the verification toggle silently erases the chat and
    //: every later test answers "not configured". Erasing is the Clear button.
    const payload = { verification_enabled: verificationEnabled };
    if (botToken.trim()) payload.bot_token = botToken.trim();
    if (verificationToken.trim()) payload.verification_token = verificationToken.trim();
    if (chatId.trim() !== (data?.chat_id || '')) payload.chat_id = chatId.trim();
    try {
      await endpoints.telegramSave(payload);
      setBotToken('');
      setVerificationToken('');
      await state.refresh();
      notify('Telegram settings saved');
    } catch (err) {
      setError(err);
      notify(err.message || 'Could not save Telegram settings', 'error');
    } finally {
      setSaving(false);
    }
  };

  /**
   * Ask Telegram which chats have actually messaged this bot.
   *
   * A bot cannot open a conversation: until the operator presses **Start** in the
   * bot, `sendMessage` answers `chat not found`, which is indistinguishable from a
   * typo in the id. This reads the ids Telegram already knows, so the number is
   * copied rather than guessed.
   */
  const detectChat = async () => {
    setDetecting(true);
    setError(null);
    setFoundChats([]);
    try {
      const result = await endpoints.telegramChats();
      setFoundChats(result.chats || []);
      if (result.chats?.length === 1) setChatId(result.chats[0].id);
      if (!result.chats?.length) {
        notify(result.message || 'No chat has messaged the bot yet — press Start in it first', 'warning');
      }
    } catch (err) {
      setError(err);
      notify(err.message || 'Could not read the bot’s chats', 'error');
    } finally {
      setDetecting(false);
    }
  };

  const sendTest = async () => {
    setTesting(true);
    setError(null);
    try {
      const result = await endpoints.telegramTest();
      setTestResult(result);
      notify(
        result.delivered
          ? 'Test message delivered'
          : `Not delivered: ${result.message || result.code}`,
        result.delivered ? 'info' : 'warning'
      );
    } catch (err) {
      setError(err);
      notify(err.message || 'Test failed', 'error');
    } finally {
      setTesting(false);
    }
  };

  const reset = async () => {
    setSaving(true);
    setError(null);
    try {
      await endpoints.telegramReset();
      await state.refresh();
      notify('Telegram overrides cleared; deployment values restored');
    } catch (err) {
      setError(err);
      notify(err.message || 'Could not clear overrides', 'error');
    } finally {
      setSaving(false);
    }
  };

  if (state.loading && !data) {
    return <Loading label="Loading Telegram settings…" />;
  }

  return (
    <div className="space-y-4">
      <ErrorNote error={state.error || error} onRetry={state.refresh} />

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
        <StatTile label="Message bot" value={data?.configured ? 'CONFIGURED' : 'NOT SET'} tone={data?.configured ? 'positive' : 'warning'} />
        <StatTile label="Message bot source" value={data?.token_source || 'none'} />
        <StatTile label="Notification chat id" value={data?.chat_id || '—'} />
        <StatTile label="Account verification" value={data?.verification_enabled ? 'ON' : 'OFF'} tone={data?.verification_enabled ? 'positive' : 'neutral'} />
      </div>

      <Callout tone="info" title="The bot token is a credential, handled like one">
        It is encrypted at rest with the same cipher as broker credentials, never returned by the API, validated against
        Telegram before it is saved, and redacted from every audit row. Nothing here can place, close or resize an order.
      </Callout>

      <Card className="p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold flex items-center gap-1.5">
            <MessageCircle className="w-4 h-4 text-sky-300" /> Telegram bot
          </h3>
          <div className="flex items-center gap-2">
            {data?.bot_username ? <Badge variant="success">@{data.bot_username}</Badge> : null}
            <Badge variant={data?.configured ? 'success' : 'warning'}>{data?.bot_token_masked || 'no token'}</Badge>
          </div>
        </div>

        <Field label="Message bot token" hint="The bot that sends monitoring notifications. Write-only; leave blank to keep the current token. Create one with @BotFather.">
          <input
            className={inputClass}
            type="password"
            value={botToken}
            onChange={(event) => setBotToken(event.target.value)}
            placeholder={data?.configured ? 'leave blank to keep the current token' : '123456:ABC-DEF…'}
            autoComplete="off"
          />
        </Field>

        <Field
          label="Notification chat id"
          hint="Numeric id this bot may message. A bot cannot start a conversation: press Start in @mtaagridautobot from the phone that should receive alerts, then use Detect chat id — Telegram's own answer beats a guessed number."
        >
          <input
            className={inputClass}
            inputMode="numeric"
            value={chatId}
            onChange={(event) => setChatId(event.target.value)}
            placeholder="123456789, or -100… for a group"
          />
        </Field>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" onClick={detectChat} disabled={detecting}>
            <Search className="w-3.5 h-3.5" /> {detecting ? 'Asking Telegram…' : 'Detect chat id'}
          </Button>
          {foundChats.length ? (
            <span className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
              found:
              {foundChats.map((chat) => (
                <button
                  key={`${chat.id}-${chat.type}`}
                  type="button"
                  onClick={() => setChatId(String(chat.id))}
                  className="px-1.5 py-0.5 rounded border border-[#2A2F42] bg-[#12151E] font-mono text-[11px] text-zinc-200 hover:border-violet-500/60"
                  title={`${chat.type}${chat.name ? ` · ${chat.name}` : ''}`}
                >
                  {chat.id}
                </button>
              ))}
            </span>
          ) : null}
        </div>
        {!foundChats.length && !detecting ? (
          <p className="text-[11px] text-muted">
            Nothing found means the bot has <span className="text-zinc-300">never been started</span>:
            open @mtaagridautobot, press <span className="font-mono">Start</span> (or send{' '}
            <span className="font-mono">/start</span>), then press Detect again. Telegram answers a
            bot that messages first with <span className="font-mono">chat not found</span>.
          </p>
        ) : null}

        <Field label="Auth bot token" hint="The bot that sends account verification codes. Optional; leave blank to reuse the message bot.">
          <input
            className={inputClass}
            type="password"
            value={verificationToken}
            onChange={(event) => setVerificationToken(event.target.value)}
            placeholder="leave blank to reuse the bot above"
            autoComplete="off"
          />
        </Field>
        <p className="text-[11px] text-muted">
          Auth bot:{' '}
          {data?.verification_bot_configured
            ? `${data.verification_bot_masked} · ${data.verification_token_source}`
            : 'not configured — falls back to the bot above'}
        </p>

        <div className="flex flex-wrap items-center justify-between gap-2 p-2.5 rounded-lg bg-[#0B0D12] border border-[#1E2230]">
          <div>
            <p className="text-xs font-medium text-zinc-200 flex items-center gap-1.5">
              <ShieldCheck className="w-3.5 h-3.5 text-emerald-300" /> Require Telegram verification for new accounts
            </p>
            <p className="text-[11px] text-muted">
              A self-registered account cannot sign in until it enters the one-time code. This is identity, not trading authority.
            </p>
          </div>
          <Button variant={verificationEnabled ? 'primary' : 'secondary'} onClick={() => setVerificationEnabled((value) => !value)}>
            {verificationEnabled ? 'Enabled' : 'Disabled'}
          </Button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={save} disabled={saving}>
            <Send className="w-3.5 h-3.5" /> {saving ? 'Saving…' : 'Save Telegram settings'}
          </Button>
          <Button variant="secondary" onClick={sendTest} disabled={testing || !data?.configured || !data?.chat_id}>
            <Send className="w-3.5 h-3.5" /> {testing ? 'Sending…' : 'Send test message'}
          </Button>
          <Button variant="ghost" onClick={() => state.refresh()} disabled={saving}>
            <RefreshCw className="w-3.5 h-3.5" /> Reload
          </Button>
          <Button variant="ghost" onClick={reset} disabled={saving}>
            <Trash2 className="w-3.5 h-3.5" /> Clear overrides
          </Button>
        </div>

        {testResult ? (
          <div
            className={`p-2.5 rounded border text-[11px] font-mono ${testResult.delivered ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200' : 'border-amber-500/30 bg-amber-500/10 text-amber-200'}`}
          >
            delivered {String(testResult.delivered)} · code {testResult.code || '—'} · orders sent {testResult.orders_sent}
            {testResult.message ? (
              <span className="block mt-1 font-sans text-[11px] opacity-90">
                Telegram says: {testResult.message}
              </span>
            ) : null}
            {testResult.hint ? (
              <span className="block mt-1 font-sans text-[11px] font-medium">
                Fix: {testResult.hint}
              </span>
            ) : null}
          </div>
        ) : null}

        <p className="text-[11px] text-muted">{data?.note}</p>
        {data?.updated_at ? (
          <p className="text-[11px] text-muted">
            Last changed {data.updated_at} by {data.updated_by || 'operator'}.
          </p>
        ) : null}
      </Card>
    </div>
  );
}

/**
 * Generic section editor.
 *
 * The fields, bounds, labels and flags all come from /api/settings, so the form
 * cannot drift from the backend's validation. Nothing is saved until the
 * operator presses Save, and only changed fields are sent.
 */
import { useEffect, useMemo, useState } from 'react';
import { Save, Search } from 'lucide-react';
import { Badge, Button, Card, Callout, ErrorNote } from '../../components/ui.jsx';
import Field, { ResetHint } from '../../components/settings/Field.jsx';
import { api, endpoints } from '../../lib/api.js';

const draftFrom = (fields) =>
  Object.fromEntries(fields.map((field) => [field.name, field.value]));

export default function SectionForm({ section, document, onSaved, notify, extra, onDirtyChange }) {
  const fields = document.sections[section]?.fields || [];
  // Initialise synchronously: rendering empty inputs for one frame would look
  // like a wiped configuration and would register as "dirty" if typed into.
  const [draft, setDraft] = useState(() => draftFrom(fields));
  const [saving, setSaving] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [errors, setErrors] = useState({});
  const [error, setError] = useState(null);
  const [search, setSearch] = useState('');
  const [advanced, setAdvanced] = useState(false);

  useEffect(() => {
    setDraft(draftFrom(fields));
    setErrors({});
    setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [document.version, section]);

  const dirtyKeys = useMemo(
    () => fields.filter((field) => JSON.stringify(draft[field.name]) !== JSON.stringify(field.value)).map((f) => f.name),
    [fields, draft]
  );
  const isDirty = dirtyKeys.length > 0;

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  const visible = fields.filter((field) => {
    if (field.advanced && !advanced) return false;
    if (!search.trim()) return true;
    const query = search.toLowerCase();
    return (
      field.label.toLowerCase().includes(query) ||
      (field.help || '').toLowerCase().includes(query) ||
      field.name.toLowerCase().includes(query)
    );
  });

  const save = async () => {
    if (!isDirty) return;
    setSaving(true);
    setErrors({});
    setError(null);
    const payload = Object.fromEntries(dirtyKeys.map((key) => [key, draft[key]]));
    try {
      const result = await api.put(`/api/settings/${section}`, payload);
      notify(`${document.sections[section]?.label || section}: saved ${dirtyKeys.length} change(s)`);
      await onSaved(result);
    } catch (err) {
      if (err.errors?.length) {
        const mapped = {};
        err.errors.forEach((row) => {
          const key = String(row.field).split('.').pop();
          mapped[key] = row.message;
        });
        setErrors(mapped);
        notify('Some values were rejected — see the field messages', 'warning');
      } else {
        setError(err);
        notify(err.message || 'Could not save settings', 'error');
      }
    } finally {
      setSaving(false);
    }
  };

  const reset = async () => {
    setResetting(true);
    setError(null);
    try {
      const result = await api.post(`/api/settings/${section}/reset`);
      notify(`${document.sections[section]?.label || section}: restored defaults`);
      await onSaved(result);
    } catch (err) {
      setError(err);
    } finally {
      setResetting(false);
    }
  };

  const restartPending = (document.pending?.restart || []).includes(section);
  const reconnectPending = (document.pending?.reconnect || []).includes(section);

  return (
    <div className="space-y-4">
      <Card className="p-3.5">
        <div className="flex flex-col sm:flex-row sm:items-center gap-3 justify-between">
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-sm font-semibold">{document.sections[section]?.label}</h2>
              <Badge variant="neutral">version {document.version}</Badge>
              {restartPending ? <Badge variant="warning">restart required</Badge> : null}
              {reconnectPending ? <Badge variant="warning">reconnect required</Badge> : null}
              {isDirty ? <Badge variant="purple">unsaved changes</Badge> : null}
            </div>
            <p className="text-[11px] text-zinc-500 mt-0.5">
              Values are validated by the server; the console cannot store an unsafe one.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-zinc-500 absolute left-2 top-1/2 -translate-y-1/2" />
              <input
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search settings"
                className="bg-[#0B0D12] border border-[#252A3C] rounded-lg pl-7 pr-2 py-1.5 text-xs w-40"
              />
            </div>
            <label className="flex items-center gap-1.5 text-[11px] text-zinc-400">
              <input
                type="checkbox"
                checked={advanced}
                onChange={(event) => setAdvanced(event.target.checked)}
                className="accent-violet-500"
              />
              advanced
            </label>
          </div>
        </div>
      </Card>

      <ErrorNote error={error} />

      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
        {visible.map((field) => (
          <Field
            key={field.name}
            field={field}
            value={draft[field.name]}
            error={errors[field.name]}
            onChange={(value) => setDraft((prev) => ({ ...prev, [field.name]: value }))}
          />
        ))}
        {!visible.length ? (
          <div className="col-span-full py-6 text-center text-xs text-zinc-500">No field matches that search.</div>
        ) : null}
      </div>

      {extra}

      <Card className="p-3.5 flex flex-wrap items-center justify-between gap-2 sticky bottom-3">
        <div className="text-[11px] text-zinc-500">
          {isDirty ? `${dirtyKeys.length} field(s) changed` : 'No pending changes'}
        </div>
        <div className="flex items-center gap-2">
          <ResetHint onReset={reset} disabled={resetting || saving} />
          <Button
            variant="secondary"
            onClick={() => {
              setDraft(draftFrom(fields));
              setErrors({});
            }}
            disabled={!isDirty || saving}
          >
            Cancel
          </Button>
          <Button onClick={save} disabled={!isDirty || saving}>
            <Save className="w-3.5 h-3.5" /> {saving ? 'Saving…' : 'Save changes'}
          </Button>
        </div>
      </Card>

      {section === 'restrictions' ? (
        <Callout tone="locked" title="A restriction, not a permission">
          This switch can only stop order submission. Enabling execution or live trading is a deployment decision
          (environment) that no browser control can change.
        </Callout>
      ) : null}
    </div>
  );
}

"use client";

import { useState, useTransition } from "react";
import { run, type Job, type Outcome } from "@/app/admin/integration-actions";
import { PageTitle } from "@/components/ui";
import {
  recipientFault, type AlertSettings, type Card, type CheckResult, type Control, type Digest, type MoneyBadge, type PaymentSettings, type PublicAccess,
  type Recipient, type SettingField, type SettingGroup, type Step, type Value,
} from "@/lib/integrations";

const STATES = { ready: "✓ Ready", attention: "! Needs attention", off: "– Not used" };
const BADGES = { live: "bg-rose-700 text-white", test: "bg-amber-300 text-amber-950", off: "bg-slate-500 text-white" };
const label = "block text-xs font-semibold text-slate-600";
const KEPT = "Saved. Leave empty to keep it";

type Body = Record<string, unknown>;
type Note = { ok: boolean | null; text: string };

/** One section's calls: the password or a yes is asked for when the server wants it, then the call is repeated. */
function useCalls() {
  const [note, setNote] = useState<Note | null>(null);
  const [asked, setAsked] = useState<{ job: Job; body: Body; outcome: Outcome; then?: (data: Body) => Note } | null>(null);
  const [busy, start] = useTransition();

  function call(job: Job, body: Body, then?: (data: Body) => Note, password?: string) {
    setNote(null);
    start(async () => {
      const outcome = await run(job, body, password);
      if (outcome.ask) return setAsked({ job, body: outcome.agreed ?? body, outcome, then });
      setAsked(null);
      if (outcome.error) setNote({ ok: false, text: outcome.error });
      else setNote(then ? then(outcome.data ?? {}) : { ok: true, text: "Saved." });
    });
  }

  const panel = (
    <div aria-live="polite" className="space-y-3">
      {asked?.outcome.ask === "password" && (
        <form className="flex flex-wrap items-end gap-2 rounded-xl bg-surface p-3"
          onSubmit={(e) => {
            e.preventDefault();
            call(asked.job, asked.body, asked.then, String(new FormData(e.currentTarget).get("password") || ""));
          }}>
          <label className={`${label} min-w-56 flex-1`}>{asked.outcome.message}
            <input name="password" type="password" className="input mt-1" autoComplete="current-password" autoFocus required />
          </label>
          <button className="btn-ghost" disabled={busy}>Confirm</button>
          <button type="button" className="btn-ghost" onClick={() => { setAsked(null); setNote({ ok: null, text: "Nothing was changed." }); }}>Cancel</button>
        </form>
      )}
      {asked?.outcome.ask === "yes" && (
        <div className="space-y-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-950">
          <p>{asked.outcome.message}</p>
          <div className="flex gap-2">
            <button type="button" className="btn-ghost" disabled={busy} onClick={() => call(asked.job, asked.body, asked.then)}>Yes, save it</button>
            <button type="button" className="btn-ghost" onClick={() => { setAsked(null); setNote({ ok: null, text: "Nothing was changed." }); }}>Cancel</button>
          </div>
        </div>
      )}
      {busy && <p className="text-sm text-muted">Working…</p>}
      {note && !busy && (
        <p className={`whitespace-pre-line text-sm font-medium ${note.ok === false ? "text-rose-700" : note.ok ? "text-emerald-700" : "text-slate-600"}`}>{note.text}</p>
      )}
    </div>
  );
  return { call, busy, panel };
}

function tested(data: Body): Note {
  const ok = data.ok !== false;
  return { ok, text: String((ok ? data.message : data.error || data.message) || "Test sent. Check that it arrived.") };
}

function Copy({ text, name }: { text: string; name: string }) {
  const [said, setSaid] = useState("Copy");
  function copy() {
    // Browsers offer the clipboard only over https or on the server itself.
    if (!navigator.clipboard) return setSaid("Select it and press Ctrl+C");
    navigator.clipboard.writeText(text).then(() => setSaid("Copied"), () => setSaid("Select it and press Ctrl+C"));
  }
  return <button type="button" className="btn-ghost shrink-0 px-3 py-2 text-xs" aria-label={`Copy: ${name}`} disabled={!text} onClick={copy}>{said}</button>;
}

function CopyLine({ name, text, none }: { name: string; text: string; none: string }) {
  return (
    <div>
      <span className={label}>{name}</span>
      <div className="mt-1 flex items-center gap-2">
        <code className="min-w-0 flex-1 select-all break-all rounded-[9px] bg-surface px-3 py-2.5 text-xs">{text || none}</code>
        <Copy text={text} name={name} />
      </div>
    </div>
  );
}

function Badge({ badge }: { badge: MoneyBadge }) {
  return <span className={`pill ${BADGES[badge.id]}`}>{badge.label}</span>;
}

function Steps({ steps }: { steps: Step[] }) {
  return (
    <ol className="space-y-1.5 text-sm">
      {steps.map((s, i) => (
        <li key={s.step} className="flex gap-2">
          <span aria-label={s.done === null ? "to check" : s.done ? "done" : "to do"} className={s.done ? "text-emerald-700" : "text-muted"}>
            {s.done === null ? "•" : s.done ? "✓" : "○"}
          </span>
          <span className="break-words">{i + 1}. {s.text}</span>
        </li>
      ))}
    </ol>
  );
}

function Section({ id, title, note, children }: { id: string; title: string; note: string; children: React.ReactNode }) {
  return (
    <section id={id} className="card scroll-mt-32">
      <div className="card-head"><h2>{title}</h2></div>
      <div className="space-y-4 p-[22px]"><p className="text-sm text-muted">{note}</p>{children}</div>
    </section>
  );
}

function Check({ name, checked, children }: { name: string; checked: boolean; children: React.ReactNode }) {
  return <label className="flex items-center gap-2 text-sm"><input type="checkbox" name={name} defaultChecked={checked} />{children}</label>;
}

// --------------------------------------------------------------- mobile money
function Payments({ data }: { data: PaymentSettings }) {
  const { call, busy, panel } = useCalls();
  function save(f: FormData) {
    const body: Body = {
      payments_mobile_provider: f.get("provider"), clickpesa_client_id: String(f.get("client") || "").trim(),
      clickpesa_live_enabled: f.get("live") === "on", clickpesa_bank_enabled: f.get("bank") === "on", payments_live_provider_confirmed: f.get("ready") === "on",
    };
    if (f.get("key")) body.clickpesa_api_key = String(f.get("key"));
    if (f.get("checksum")) body.clickpesa_checksum_key = String(f.get("checksum"));
    call("savePayments", body);
  }
  return (
    <Section id="payments" title="Mobile money" note="Collected through ClickPesa. Keys stay on the parking server and are never shown again.">
      <form key={JSON.stringify(data)} className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); save(new FormData(e.currentTarget)); }}>
        <label className={label}>Mobile money
          <select name="provider" className="input mt-1" defaultValue={data.payments_mobile_provider}>
            <option value="simulated">Off: no payment by phone or bank</option>
            <option value="test">Test money: nobody is charged, the exit still opens</option>
            <option value="clickpesa">ClickPesa</option>
          </select>
        </label>
        <label className={label}>Client ID<input name="client" className="input mt-1" defaultValue={data.clickpesa_client_id} autoComplete="off" /></label>
        <label className={label}>API key
          <input name="key" type="password" className="input mt-1" autoComplete="new-password" placeholder={data.clickpesa_api_key_set ? KEPT : "Not set"} />
        </label>
        <label className={label}>Checksum key
          <input name="checksum" type="password" className="input mt-1" autoComplete="new-password" placeholder={data.clickpesa_checksum_key_set ? KEPT : "Not set"} />
        </label>
        <div className="space-y-2 sm:col-span-2">
          <Check name="live" checked={data.clickpesa_live_enabled}>Collect real money with ClickPesa</Check>
          <Check name="ready" checked={data.payments_live_provider_confirmed}>I confirm this site is ready to take real payments</Check>
          <Check name="bank" checked={Boolean(data.clickpesa_bank_enabled)}>Offer bank payment with a control number</Check>
        </div>
        <div className="flex flex-wrap gap-2 sm:col-span-2">
          <button className="btn-ghost" disabled={busy}>Save mobile money</button>
          <button type="button" className="btn-ghost" disabled={busy} onClick={() => call("testPayments", {}, tested)}>Test connection</button>
        </div>
      </form>
      {panel}
      <CopyLine name="Callback address for ClickPesa" text={data.webhook_url} none="Set a public address under Internet access first" />
      <Steps steps={data.checklist} />
    </Section>
  );
}

// ------------------------------------------------------------ internet access
function checkNote(result: CheckResult | null): Note | null {
  if (!result) return null;
  return { ok: result.ok, text: result.rows.map((r) => `${r.ok === null ? "?" : r.ok ? "✓" : "✗"} ${r.name}: ${r.text}`).join("\n") };
}

function Access({ data }: { data: PublicAccess }) {
  const { call, busy, panel } = useCalls();
  const usable = !!data.address && !data.problem;
  const last = checkNote(data.last_check);
  return (
    <Section id="access" title="Internet access"
      note="Lets drivers pay with their phone and lets ClickPesa report payments. Only the payment pages are published. Without it, cash and the kiosks work as usual.">
      <form key={data.address} className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => { e.preventDefault(); call("saveAddress", { public_base_url: String(new FormData(e.currentTarget).get("address") || "").trim() }); }}>
        <label className={`${label} min-w-64 flex-1`}>Public address
          <input name="address" className="input mt-1" defaultValue={data.address} placeholder="https://pay.yourdomain.com" disabled={data.address_in_file} />
        </label>
        <button className="btn-ghost" disabled={busy || data.address_in_file}>Save address</button>
      </form>
      {data.address_in_file && <p className="text-sm text-muted">The address is set in the server&apos;s zirp.env file. Change it there, or remove it to use this page.</p>}
      {data.address && data.problem && <p className="text-sm font-medium text-amber-800">{data.problem}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn-ghost" disabled={busy || !usable || data.locked} onClick={() => call("lockAddress", {})}>
          {data.locked ? "Only the payment pages are allowed" : "Allow only the payment pages"}
        </button>
        <button type="button" className="btn-ghost" disabled={busy || !usable}
          onClick={() => call("checkAddress", {}, () => ({ ok: null, text: "Checked:" }))}>
          Check from the internet
        </button>
      </div>
      {panel}
      {last && <p className={`whitespace-pre-line text-sm ${last.ok === false ? "text-rose-700" : "text-slate-700"}`}>{last.text}</p>}
      <CopyLine name="ClickPesa callback address" text={data.callback_url} none="Save a public address first" />
      <Steps steps={data.steps} />
      {data.recipes.map((r) => (
        <details key={r.id} className="rounded-xl border border-line p-4">
          <summary className="cursor-pointer text-sm font-bold">{r.title}</summary>
          <p className="mt-3 whitespace-pre-line text-sm">{r.text}</p>
          <div className="mt-3 flex items-start gap-2">
            <pre className="min-w-0 flex-1 select-all overflow-x-auto rounded-[9px] bg-surface p-3 text-xs">{r.copy}</pre>
            <Copy text={r.copy} name={r.title} />
          </div>
        </details>
      ))}
      <details className="text-sm text-muted">
        <summary className="cursor-pointer">What the public name can reach, and nothing else</summary>
        <pre className="mt-2 overflow-x-auto text-xs">{data.public_paths.join("\n")}</pre>
      </details>
    </Section>
  );
}

// -------------------------------------------------------------- e-mail and SMS
function Settings({ group, fields }: { group: SettingGroup; fields: SettingField[] }) {
  const { call, busy, panel } = useCalls();
  const [changed, setChanged] = useState<Record<string, Value>>({});
  const [hint, setHint] = useState("");
  const [to, setTo] = useState("");
  const value = (name: string) => (name in changed ? changed[name] : fields.find((f) => f.name === name)?.value ?? null);
  const put = (values: Record<string, Value>) => setChanged((old) => {
    const next = { ...old, ...values };
    // Typed back to what is saved (or a secret left empty): nothing to send.
    for (const f of fields) if (f.name in next && (f.secret ? next[f.name] === "" : next[f.name] === f.value)) delete next[f.name];
    return next;
  });
  const open = Object.keys(changed).length > 0;

  function editor(f: SettingField) {
    const id = `set-${f.name}`;
    const now = value(f.name);
    if (f.kind === "bool") {
      return <label key={f.name} className="flex items-center gap-2 text-sm sm:col-span-2">
        <input type="checkbox" checked={now === true} onChange={(e) => put({ [f.name]: e.target.checked })} />{f.label}</label>;
    }
    return (
      <div key={f.name}>
        <label className={label} htmlFor={id}>{f.label}</label>
        {f.choices.length > 0 ? (
          <select id={id} className="input mt-1" value={String(now ?? "")} onChange={(e) => put({ [f.name]: e.target.value })}>
            {f.choices.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
          </select>
        ) : (
          <input id={id} className="input mt-1" type={f.secret ? "password" : f.kind === "text" ? "text" : "number"} autoComplete={f.secret ? "new-password" : "off"}
            placeholder={f.secret ? (f.set ? KEPT : "Not set") : ""} value={String(now ?? "")}
            onChange={(e) => put({ [f.name]: f.kind === "text" || e.target.value === "" ? e.target.value : Number(e.target.value) })} />
        )}
        {f.help && <p className="mt-1 text-xs text-muted">{f.help}</p>}
      </div>
    );
  }

  return (
    <Section id={group.id} title={group.title} note={group.note}>
      {group.presets.length > 0 && (
        <label className={label}>Fill in for
          <select className="input mt-1" defaultValue="" onChange={(e) => {
            const preset = group.presets.find((p) => p.label === e.target.value);
            setHint(preset?.note ?? "");
            if (preset) put(preset.values);
          }}>
            <option value="">Choose your mail provider</option>
            {group.presets.map((p) => <option key={p.label}>{p.label}</option>)}
          </select>
        </label>
      )}
      {hint && <p className="text-sm text-muted">{hint}</p>}
      <form className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => {
        e.preventDefault();
        call("saveSettings", { changes: changed }, () => { setChanged({}); return { ok: true, text: "Saved. Send a test to be sure." }; });
      }}>
        {fields.filter((f) => f.when.length === 0 || value(f.when[0]) === f.when[1]).map(editor)}
        <div className="sm:col-span-2"><button className="btn-ghost" disabled={busy || !open}>Save {group.title}</button></div>
      </form>
      <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); call("testSettings", { group: group.id, to: to.trim() }, tested); }}>
        <label className={`${label} min-w-56 flex-1`}>{group.test_to}
          <input className="input mt-1" value={to} onChange={(e) => setTo(e.target.value)} required />
        </label>
        <button className="btn-ghost" disabled={busy || open}>{group.test}</button>
      </form>
      {open && <p className="text-xs text-muted">The test uses the saved settings. Save your changes first.</p>}
      {panel}
    </Section>
  );
}

// ----------------------------------------------------------- alert recipients
function Alerts({ data }: { data: AlertSettings }) {
  const { call, busy, panel } = useCalls();
  const [rows, setRows] = useState<Recipient[]>(data.recipients);
  const faults = rows.map((row, i) => recipientFault(row)
    || (rows.slice(0, i).some((r) => r.channel === row.channel && r.to.trim() === row.to.trim()) ? "This one is already on the list." : ""));
  const put = (at: number, part: Partial<Recipient>) => setRows(rows.map((row, i) => (i === at ? { ...row, ...part } : row)));
  return (
    <Section id="alerts" title="Alert recipients" note="Who is told when a barrier is opened by hand, a free exit happens, or a gate command fails.">
      <form className="space-y-4" onSubmit={(e) => {
        e.preventDefault();
        const f = new FormData(e.currentTarget);
        call("saveAlerts", { enabled: f.get("enabled") === "on", notify_zero_fee: f.get("zero") === "on", notify_failed_commands: f.get("failed") === "on", recipients: rows });
      }}>
        <Check name="enabled" checked={data.enabled}>Send alerts</Check>
        <Check name="zero" checked={data.notify_zero_fee}>Also alert on free (zero-fee) exits</Check>
        <Check name="failed" checked={data.notify_failed_commands}>Also alert when a gate command fails</Check>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-sm">
            <thead className="text-left text-xs text-muted"><tr><th>On</th><th>Send by</th><th>Address</th><th>Name</th><th /></tr></thead>
            <tbody>
              {rows.map((row, i) => (
                <tr key={i} className="align-top">
                  <td className="py-3 pr-2"><input type="checkbox" aria-label={`Recipient ${i + 1}: on`} checked={row.enabled !== false} onChange={(e) => put(i, { enabled: e.target.checked })} /></td>
                  <td className="p-1"><select className="input" aria-label={`Recipient ${i + 1}: send by`} value={row.channel} onChange={(e) => put(i, { channel: e.target.value as Recipient["channel"] })}>
                    <option value="sms">SMS</option><option value="email">E-mail</option><option value="webhook">Webhook</option></select></td>
                  <td className="p-1"><input className="input" aria-label={`Recipient ${i + 1}: address`} aria-invalid={!!faults[i]} value={row.to} onChange={(e) => put(i, { to: e.target.value })} />
                    {faults[i] && <p className="mt-1 text-xs font-medium text-rose-700">{faults[i]}</p>}</td>
                  <td className="p-1"><input className="input" aria-label={`Recipient ${i + 1}: name`} maxLength={80} value={row.name} onChange={(e) => put(i, { name: e.target.value })} /></td>
                  <td className="whitespace-nowrap p-1">
                    <button type="button" className="btn-ghost px-3" disabled={busy || !!faults[i]} onClick={() => call("testAlert", { channel: row.channel, to: row.to.trim() }, tested)}>Send test</button>{" "}
                    <button type="button" className="btn-ghost px-3" onClick={() => setRows(rows.filter((_, at) => at !== i))}>Remove</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn-ghost" onClick={() => setRows([...rows, { channel: "sms", to: "", name: "", enabled: true }])}>Add recipient</button>
          <button className="btn-ghost" disabled={busy || faults.some(Boolean)}>Save alerts</button>
        </div>
      </form>
      {panel}
    </Section>
  );
}

// --------------------------------------------------------------- owner digest
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

function OwnerDigest({ data }: { data: Digest }) {
  const { call, busy, panel } = useCalls();
  const [rows, setRows] = useState<Recipient[]>(data.recipients);
  const faults = rows.map((row, i) => recipientFault({ ...row, channel: "email" })
    || (rows.slice(0, i).some((r) => r.to.trim().toLowerCase() === row.to.trim().toLowerCase()) ? "This one is already on the list." : ""));
  const put = (at: number, part: Partial<Recipient>) => setRows(rows.map((row, i) => (i === at ? { ...row, ...part } : row)));
  const saved = (row: Recipient) => data.recipients.some((r) => r.to === row.to.trim());
  return (
    <Section id="digest" title="Owner digest"
      note="A short e-mail with the money, the cash, the cars and what needs attention. It has no plates and no photos. The daily one is about the day before, the weekly one about the seven days before.">
      {data.problem && <p className="text-sm font-medium text-amber-800">{data.problem}</p>}
      <form className="space-y-4" onSubmit={(e) => {
        e.preventDefault();
        const f = new FormData(e.currentTarget);
        call("saveDigest", {
          daily: f.get("daily") === "on", weekly: f.get("weekly") === "on", time: String(f.get("time") || "07:00").slice(0, 5), weekday: Number(f.get("weekday")),
          link: String(f.get("link") || "").trim(), recipients: rows.map((r) => ({ to: r.to.trim(), name: r.name, enabled: r.enabled !== false })),
        });
      }}>
        <Check name="daily" checked={data.daily}>Every day</Check>
        <Check name="weekly" checked={data.weekly}>Every week</Check>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={label}>Send at, by the site&apos;s clock<input name="time" type="time" className="input mt-1" defaultValue={data.time} required /></label>
          <label className={label}>Day of the weekly one
            <select name="weekday" className="input mt-1" defaultValue={data.weekday}>{WEEKDAYS.map((day, i) => <option key={day} value={i}>{day}</option>)}</select>
          </label>
          <label className={`${label} sm:col-span-2`}>Address of the back office, for the link in the e-mail
            <input name="link" className="input mt-1" defaultValue={data.link} placeholder={data.default_link} />
          </label>
        </div>
        <ul className="space-y-3">
          {rows.map((row, i) => (
            <li key={i} className="grid gap-2 rounded-xl border border-line p-3 sm:grid-cols-[auto_1fr_1fr_auto] sm:items-start">
              <label className="flex items-center gap-2 text-sm sm:pt-3"><input type="checkbox" checked={row.enabled !== false} onChange={(e) => put(i, { enabled: e.target.checked })} />On</label>
              <div>
                <input className="input" aria-label={`Digest recipient ${i + 1}: e-mail address`} placeholder="owner@example.com" aria-invalid={!!faults[i]} value={row.to} onChange={(e) => put(i, { to: e.target.value })} />
                {faults[i] && <p className="mt-1 text-xs font-medium text-rose-700">{faults[i]}</p>}
              </div>
              <input className="input" aria-label={`Digest recipient ${i + 1}: name`} placeholder="Who it is" maxLength={80} value={row.name} onChange={(e) => put(i, { name: e.target.value })} />
              <div className="flex flex-wrap gap-2">
                <button type="button" className="btn-ghost px-3" disabled={busy || !!faults[i] || !saved(row)} title={saved(row) ? undefined : "Save first"}
                  onClick={() => call("sampleDigest", { to: row.to.trim() }, tested)}>Send a sample now</button>
                <button type="button" className="btn-ghost px-3" onClick={() => setRows(rows.filter((_, at) => at !== i))}>Remove</button>
              </div>
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn-ghost" onClick={() => setRows([...rows, { channel: "email", to: "", name: "", enabled: true }])}>Add recipient</button>
          <button className="btn-ghost" disabled={busy || faults.some(Boolean)}>Save digest</button>
        </div>
      </form>
      {panel}
      <div className="text-sm text-muted">
        {data.next.daily && <p>Next daily one: {data.next.daily}</p>}
        {data.next.weekly && <p>Next weekly one: {data.next.weekly}</p>}
        <p>{data.last}</p>
      </div>
    </Section>
  );
}

export default function Integrations({ cards, payments, control, alerts, access, digest }: {
  cards: Card[]; payments: PaymentSettings; control: Control; alerts: AlertSettings; access: PublicAccess; digest: Digest;
}) {
  return (
    <>
      <PageTitle title="Integrations" subtitle="Connections to other services. Parking, cash and the gates work without them." />
      {/* Below the header, which is sticky too: whether money is real must never scroll away. */}
      <div className="sticky top-[60px] z-[5] mb-4 flex items-center gap-2 bg-surface py-2 text-sm font-semibold">Mobile money <Badge badge={payments.badge} /></div>
      <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {cards.map((c) => (
          <a key={c.id} href={`#${c.id}`} className="card block p-5 hover:border-brand-500/40">
            <div className="font-bold">{c.title}</div>
            <div className="mt-1 text-sm font-semibold">{STATES[c.state]}</div>
            {c.badge && <div className="mt-2"><Badge badge={c.badge} /></div>}
            <p className="mt-2 text-sm text-muted">{c.text}</p>
          </a>
        ))}
      </div>
      <div className="space-y-5">
        <Payments data={payments} />
        <Access data={access} />
        {control.groups.map((g) => <Settings key={g.id} group={g} fields={control.fields.filter((f) => f.group === g.id)} />)}
        <Alerts data={alerts} />
        <OwnerDigest data={digest} />
      </div>
    </>
  );
}

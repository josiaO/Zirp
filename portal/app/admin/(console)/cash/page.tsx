import { CloseActions, CountForm } from "@/components/admin/CashForms";
import { Figure, Panel } from "@/components/admin/ManagerParts";
import type { Close, DayReport } from "@/lib/cash";
import { money } from "@/lib/format";
import { longDay } from "@/lib/manager";
import { api } from "@/lib/zirp";

export const dynamic = "force-dynamic";
export const metadata = { title: "Daily close" };

const STATUS = {
  approved: ["Approved", "bg-emerald-50 text-emerald-800"], waiting: ["Waiting for approval", "bg-amber-50 text-amber-900"], corrected: ["Corrected", "bg-slate-100 text-slate-700"],
} as const;

export default async function DailyClose({ searchParams }: { searchParams: Promise<{ day?: string }> }) {
  const { day } = await searchParams;
  const asked = /^20\d\d-[01]\d-[0-3]\d$/.test(day || "") && !Number.isNaN(Date.parse(day!)) ? day! : "";
  const all = await api<DayReport>(`/cash-closes${asked ? `?day=${asked}` : ""}`, { auth: true });
  const mine = all.uncounted.filter((row) => row.own), others = all.uncounted.filter((row) => !row.own);
  const off = (value: number) => (value ? `${money(Math.abs(value), all.currency)} ${value < 0 ? "short" : "over"}` : "No difference");

  const close = (row: Close) => (
    <li key={row.id} className={`py-4 ${row.status === "corrected" ? "opacity-70" : ""}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-semibold">{row.name}{row.site && `, ${row.site}`}</span>
        <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${STATUS[row.status][1]}`}>{STATUS[row.status][0]}</span>
      </div>
      <p className="text-xs text-muted">{row.corrects ? "Correction. " : ""}{row.payments} payments, {row.since_label && `${row.since_label} to `}{row.until_label}</p>
      <dl className="mt-2 grid grid-cols-3 gap-2 text-sm">
        {([["Expected", row.expected.label], ["Counted", row.counted.label], ["Difference", off(row.difference.value)]] as const).map(([name, value]) => (
          <div key={name}><dt className="text-xs text-muted">{name}</dt><dd className={`font-semibold tabular-nums ${name === "Difference" && row.difference.value && row.status !== "corrected" ? "text-rose-700" : ""}`}>{value}</dd></div>
        ))}
      </dl>
      <p className="mt-2 text-xs text-muted">
        {row.counted_by && `Counted by ${row.counted_by}, ${row.counted_label}. `}
        {row.approved_label ? `Approved by ${row.approved_by}, ${row.approved_label}. ` : ""}
        {row.change_due.value ? `Change given by the attendant: ${row.change_due.label}. ` : ""}
        {row.note && `“${row.note}”`}
      </p>
      {row.refusal && <p className="mt-1 text-xs text-amber-900">{row.refusal}</p>}
      {(row.may_approve || row.may_correct) && <CloseActions id={row.id} mayApprove={row.may_approve} mayCorrect={row.may_correct} />}
    </li>
  );

  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-extrabold tracking-tight">Daily close</h1>
      <Panel title="Your cash">
        {mine.length === 0 ? <p className="text-sm text-muted">You have no cash to count.</p> : (
          <ul className="space-y-4">{mine.map((row) => (
            <li key={row.site_id}>
              <p className="mb-3 text-sm">{row.site && `${row.site}: `}{row.payments} cash payments since {row.since_label}. Count the cash and enter the amount.</p>
              <CountForm who="me" site={row.site_id} />
            </li>))}</ul>
        )}
      </Panel>
      {all.waiting.length > 0 && <Panel title="Other days, waiting for approval"><ul className="divide-y divide-line">{all.waiting.map(close)}</ul></Panel>}
      {all.all && (
        <Panel title="Not counted yet" note="They took cash and have not entered a count.">
          {others.length === 0 ? <p className="text-sm text-muted">Everybody has counted.</p> : (
            <ul className="divide-y divide-line">{others.map((row) => (
              <li key={`${row.who} ${row.site_id}`} className="py-3">
                <div className="flex justify-between gap-3 text-sm">
                  <span><span className="font-semibold">{row.name}{row.site && `, ${row.site}`}</span>
                    <span className="block text-xs text-muted">{row.payments} payments since {row.since_label}</span></span>
                  <span className="whitespace-nowrap font-semibold tabular-nums">{row.expected?.label}</span>
                </div>
                <details>
                  <summary className="cursor-pointer py-1 text-xs font-semibold text-brand-600">{row.who.startsWith("kiosk:") ? "Count the cash box" : "Count for them"}</summary>
                  <div className="mt-2"><CountForm who={row.who} site={row.site_id} /></div>
                </details>
              </li>))}</ul>
          )}
        </Panel>
      )}
      <Panel title={longDay(all.day)}>
        <form className="mb-4 flex items-end gap-2">
          <label className="block text-xs font-semibold text-slate-600">Day<input type="date" name="day" className="input mt-1" defaultValue={all.day} max={all.today} /></label>
          <button className="btn-ghost">Show</button>
        </form>
        <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
          <Figure label="Expected" value={all.totals.expected.label} /><Figure label="Counted" value={all.totals.counted.label} />
          <Figure label="Difference" value={off(all.totals.difference.value)} /><Figure label="To approve" value={all.totals.to_approve} />
        </div>
        {all.closes.length === 0 ? <p className="mt-4 text-sm text-muted">No closes on this day.</p> : <ul className="mt-2 divide-y divide-line">{all.closes.map(close)}</ul>}
      </Panel>
    </div>
  );
}

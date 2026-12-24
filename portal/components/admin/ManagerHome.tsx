import Link from "next/link";
import { money, when } from "@/lib/format";
import { hour, listOf, longDay, day, query, type Attention, type Period, type SiteCard, type Summary, visitor } from "@/lib/manager";
import { api } from "@/lib/zirp";
import Chart from "./Charts";
import { Fresh } from "./Fresh";
import { Bars, Compared, Counts, Figure, LevelPill, LevelSign, Panel, PeriodTabs, SiteTabs } from "./ManagerParts";

const FIRST_LINES = 5;
const number = (value: number) => value.toLocaleString("en-US");

/** Is the money right, what needs me, how is the business doing: app/services/manager_view.py put on one page. */
export default async function ManagerHome({ period, site, mayAnswerApplications }: { period: Period; site: string; mayAnswerApplications: boolean }) {
  const all = await api<Summary>(`/manager/summary?${new URLSearchParams({ period, ...(site ? { site } : {}) })}`, { auth: true });
  const { money: cash, leaks, traffic, subscriptions } = all;
  const list = (kind: string) => listOf(kind, period, all.site);

  function goal(line: Attention): string {
    if (line.link.page === "site") return `#site-${line.link.site ?? ""}`;
    return line.link.kind === "applications" && mayAnswerApplications ? "/admin/applications" : listOf(line.link.kind, undefined, all.site);
  }
  const attention = (line: Attention, index: number) => (
    <li key={index}>
      <Link href={goal(line)} prefetch={false} className="flex items-center gap-3 px-4 py-2.5 transition hover:bg-brand-50">
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-semibold leading-snug">{line.text}</span>
          <span className="block text-xs text-muted">{line.age && <>For {line.age} · </>}{line.who} handles this</span>
        </span>
        <span aria-hidden className="text-lg text-muted">›</span>
      </Link>
    </li>
  );

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3">
        <LevelSign level={all.status.level} />
        <h1 className="min-w-0 flex-1 text-lg font-extrabold leading-tight tracking-tight sm:text-2xl">{all.status.text}</h1>
        <Fresh asOf={all.as_of} />
      </div>
      {all.stale.map((text) => <p key={text} role="alert" className="rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-900">{text}</p>)}
      <SiteTabs path="/admin" values={{ period, site }} sites={all.all_sites} />

      {all.attention.length > 0 && (
        <section className="card">
          <h2 className="px-4 pb-1 pt-3 font-bold">Needs your attention</h2>
          <ul className="divide-y divide-line">{all.attention.slice(0, FIRST_LINES).map(attention)}</ul>
          {all.attention.length > FIRST_LINES && (
            <details className="border-t border-line">
              <summary className="cursor-pointer px-4 py-2.5 text-sm font-semibold text-brand-600">Show all {all.attention.length}</summary>
              <ul className="divide-y divide-line">{all.attention.slice(FIRST_LINES).map(attention)}</ul>
            </details>
          )}
        </section>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <section className="card p-4 sm:p-5">
          <h2 className="text-sm font-bold text-muted">Money today</h2>
          <Link href={listOf("payments", "today", all.site)} prefetch={false} className="mt-0.5 block text-[2.4rem] font-extrabold leading-tight tracking-tight">
            {cash.today.label}
          </Link>
          <p className="mt-1 text-sm"><Compared change={cash.today.yesterday} than="yesterday by now" none="Nothing yesterday by this time" good /></p>
          <p className="text-sm">
            <Compared change={cash.today.usual} than="usual for this weekday" none="Usual for this weekday: known after four weeks" good />
          </p>
          <div className="mt-3 grid grid-cols-2 gap-2">
            <Figure label="This week" value={cash.week.label} href={listOf("payments", "week", all.site)}>
              <Compared change={cash.week.before} than="last week by now" none="Nothing last week by now" good />
            </Figure>
            <Figure label="This month" value={cash.month.label} href={listOf("payments", "month", all.site)}>
              <Compared change={cash.month.before} than="last month by now" none="Nothing last month by now" good />
            </Figure>
            <Figure label="Cash at risk" value={cash.at_risk.label}><span className="text-muted">Not yet counted and approved</span></Figure>
            <Figure label="Last daily close" value={cash.last_close ? cash.last_close.difference.value
              ? `${money(Math.abs(cash.last_close.difference.value), all.currency)} ${cash.last_close.difference.value < 0 ? "short" : "over"}` : "No difference" : "None yet"}>
              <span className="text-muted">{cash.last_close ? `${cash.last_close.name}, ${cash.last_close.when_label}` : "No count was approved"}</span>
            </Figure>
          </div>
          {cash.at_risk.held.length > 0 && (
            <details className="mt-2">
              <summary className="cursor-pointer py-1 text-xs font-semibold text-brand-600">Who holds the cash</summary>
              <ul className="divide-y divide-line text-sm">
                {cash.at_risk.held.map((row) => (
                  <li key={row.name} className="flex justify-between gap-3 py-2">
                    <span>{row.name}<span className="block text-xs text-muted">{row.counted_before ? "Since the last count" : "Never counted; last 30 days"}{row.since && `, from ${when(row.since)}`}{row.waiting && `; ${row.waiting.label} is counted and waits for approval`}</span></span>
                    <span className="whitespace-nowrap font-semibold">{row.label}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>

        <Panel title="Money, last 30 days" note={<>The last day is today, so far. <Link href={`/admin/trends${query({ site: all.site })}`} className="font-semibold text-brand-600">See trends</Link></>}>
          <Chart title="Money collected per day, last 30 days" mark="More than 30% away from the usual for that weekday" points={all.line.days.map((iso, index) => (
            { label: day(iso), name: longDay(iso), value: all.line.amounts[index], text: money(all.line.amounts[index], all.currency), marked: all.line.unusual[index] }))} />
        </Panel>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{all.sites.map((card) => <SiteStatus key={card.id} card={card} several={all.all_sites.length > 1} />)}</div>

      <div className="pt-3">
        <h2 className="mb-2 text-xl font-extrabold tracking-tight">The business</h2>
        <PeriodTabs path="/admin" values={{ period, site }} />
      </div>
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        <Figure label="Collected" value={cash.period.label} href={list("payments")}><Compared change={cash.period.before} than="the period before" good /></Figure>
        <Figure label="Entries" value={number(traffic.entries.value)} href={list("entries")}><Compared change={traffic.entries} than="the period before" /></Figure>
        <Figure label="Exits" value={number(traffic.exits.value)} href={list("exits")}>
          <span className="text-muted">{traffic.exits.by_supervisor ? `${number(traffic.exits.by_supervisor)} closed by a supervisor` : "None closed by a supervisor"}</span>
        </Figure>
        <Figure label="Average stay" value={traffic.average_stay.label || "No exits"}>{traffic.average_stay.value !== null && <Compared change={traffic.average_stay} than="the period before" />}</Figure>
        <Figure label="Failed payments" value={number(cash.period.failed)} href={list("failed")} />
        <Figure label="Money taken back" value={cash.period.reversed.label} href={list("reversed")}><span className="text-muted">{number(cash.period.reversed.count)} payments</span></Figure>
        <Figure label="Subscription income" value={cash.period.subscriptions.label}><span className="text-muted">Part of the money collected</span></Figure>
        <Figure label="Active subscriptions" value={number(subscriptions.active)} href={listOf("subscriptions_active", undefined, all.site)} />
        <Figure label="New subscriptions" value={number(subscriptions.new)} href={list("subscriptions_new")} />
        <Figure label="Ending in 14 days" value={number(subscriptions.ending)} href={listOf("subscriptions_ending", undefined, all.site)} />
        <Figure label="Ended without renewal" value={number(subscriptions.ended)} href={listOf("subscriptions_ended", undefined, all.site)}><span className="text-muted">In the last 30 days</span></Figure>
        <Figure label="Exits by ticket" value={number(leaks.ticket_exits.reduce((sum, row) => sum + row.count, 0))} href={list("ticket_exits")} />
      </div>
      <div className="grid gap-4 lg:grid-cols-3">
        <Panel title="Entries and exits by gate">
          <Table empty="No gates are set up." heads={["Entries", "Exits"]} rows={traffic.gates.map((row) => ({ name: row.name, counts: [row.entries, row.exits] }))} total />
        </Panel>
        <Panel title="Who parked" note="Entries by kind of visitor">
          <Bars rows={traffic.visitors.map((row) => ({ name: visitor(row.kind), value: row.count, text: number(row.count) }))} empty="No entries in this period." />
        </Panel>
        <Panel title="Gate decisions">
          <Bars empty="" rows={[["Opened automatically", traffic.decisions.opened_automatically], ["Opened by an operator", traffic.decisions.opened_by_operator],
            ["Held: not paid, no receipt", traffic.decisions.held], ["Barrier commands failed", traffic.decisions.commands_failed]].map(([name, count]) => (
            { name: String(name), value: Number(count), text: number(Number(count)) }))} />
        </Panel>
        {([["By method", cash.period.methods], ["By who took it", cash.period.taken_by], ["By entry gate", cash.period.gates]] as const).map(([title, rows]) => (
          <Panel key={title} title={title}><Bars rows={rows.map((row) => ({ name: row.name, value: row.value, text: row.label }))} empty="No money in this period." /></Panel>
        ))}
      </div>

      <div className="pt-3">
        <h2 className="text-xl font-extrabold tracking-tight">Where money could leak</h2>
        <p className="mt-0.5 text-sm text-muted">{leaks.estimate_note}</p>
      </div>
      <div className="grid gap-2 sm:grid-cols-3">
        <Figure label="Free exits" value={number(leaks.free.count)} href={list("free")}>
          <span className="text-muted">{leaks.free.without_amount ? `${number(leaks.free.without_amount)} stayed past the free time${estimate(leaks.free.estimate)}` : "All within the free time"}</span>
        </Figure>
        <Figure label="Opened by hand" value={number(leaks.manual.count)} href={list("manual")}>
          <span className="text-muted">Owed {leaks.manual.owed?.label}{leaks.manual.without_amount ? `; ${number(leaks.manual.without_amount)} without an amount${estimate(leaks.manual.estimate)}` : ""}</span>
        </Figure>
        <Figure label="Unpaid exits" value={number(leaks.unpaid.count)} href={list("unpaid")}><span className="text-muted">Owed {leaks.unpaid.owed?.label}</span></Figure>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Opened by hand, by person"><Bars rows={counted(leaks.by_person)} empty="Nothing was opened by hand." /></Panel>
        <Panel title="Opened by hand, by reason" note="Words used three times or more. The rest is in each item."><Bars rows={counted(leaks.by_reason)} empty="Nothing was opened by hand." /></Panel>
        <Panel title="By hour of the day" note="Free exits, openings by hand and unpaid exits together">
          <Chart kind="columns" height={120} title="Free exits, openings by hand and unpaid exits by hour of the day" points={leaks.by_hour.free.map((free, at) => {
            const [manual, unpaid] = [leaks.by_hour.manual[at], leaks.by_hour.unpaid[at]];
            return { label: hour(at), name: `${hour(at)} to ${hour((at + 1) % 24)}`, value: free + manual + unpaid, text: number(free + manual + unpaid), more: `${free} free, ${manual} by hand, ${unpaid} unpaid` };
          })} />
        </Panel>
        <Panel title="By gate">
          <Table empty="Nothing at any gate." heads={["Free", "By hand", "Unpaid"]} rows={leaks.by_gate.map((row) => ({ name: row.name, counts: [row.free, row.manual, row.unpaid] }))} />
        </Panel>
        <Panel title="Plates corrected by a person" note={<>Many corrections at one gate can mean a dirty or moved camera. <Link href={list("corrections")} prefetch={false} className="font-semibold text-brand-600">Open the list</Link></>}>
          <Bars rows={leaks.plate_reading.map((row) => ({ name: `${row.name}, ${number(row.corrected)} of ${number(row.reads)} reads`, value: row.percent, text: `${row.percent}%` }))} empty="No plates were read." />
        </Panel>
      </div>
      <Counts rows={COUNTED.map(([name, key]) => [name, all.help[key]])} />
    </div>
  );
}

/** The names on this page, and the server's word for each. */
const COUNTED: [string, string][] = [
  ["Money today", "today"], ["This week", "week"], ["This month", "month"], ["Cash at risk", "at_risk"], ["Last daily close", "last_close"],
  ["Money, last 30 days", "line"], ["Good, Needs attention, Down", "status"], ["Cars inside", "inside"], ["Unpaid inside", "unpaid_inside"],
  ["Collected", "payments"], ["Entries", "entries"], ["Exits", "exits"], ["Average stay", "average_stay"], ["Failed payments", "failed"],
  ["Money taken back", "reversed"], ["Subscription income", "subscription_income"], ["Active subscriptions", "subscriptions_active"],
  ["New subscriptions", "subscriptions_new"], ["Ending in 14 days", "subscriptions_ending"], ["Ended without renewal", "subscriptions_ended"],
  ["Exits by ticket", "ticket_exits"], ["Entries and exits by gate", "gates"], ["Who parked", "visitors"], ["Gate decisions", "decisions"],
  ["By method", "methods"], ["By who took it", "taken_by"], ["By entry gate", "money_gates"], ["Free exits", "free"], ["Opened by hand", "manual"],
  ["Unpaid exits", "unpaid"], ["Opened by hand, by reason", "by_reason"], ["Plates corrected by a person", "plate_reading"],
];

const estimate = (value: { value: number; label: string } | null | undefined) => (value?.value ? `, estimate ${value.label}` : "");
const counted = (rows: { name: string; count: number }[]) => rows.map((row) => ({ name: row.name, value: row.count, text: number(row.count) }));

/** Counts for every gate, side by side. */
function Table({ heads, rows, empty, total = false }: { heads: string[]; rows: { name: string; counts: number[] }[]; empty: string; total?: boolean }) {
  if (!rows.length) return <p className="py-2 text-sm text-muted">{empty}</p>;
  const cells = (counts: number[]) => counts.map((count, index) => <td key={index} className="py-2 pl-2 text-right font-semibold tabular-nums">{number(count)}</td>);
  return (
    <table className="w-full text-sm">
      <thead className="text-xs text-muted"><tr><th className="py-1 text-left font-normal">Gate</th>{heads.map((name) => <th key={name} className="whitespace-nowrap py-1 pl-2 text-right font-normal">{name}</th>)}</tr></thead>
      <tbody className="divide-y divide-line">
        {rows.map((row) => <tr key={row.name}><th scope="row" className="py-2 text-left font-normal">{row.name}</th>{cells(row.counts)}</tr>)}
        {total && rows.length > 1 && <tr><th scope="row" className="py-2 text-left font-semibold">All gates</th>{cells(heads.map((_, index) => rows.reduce((sum, row) => sum + row.counts[index], 0)))}</tr>}
      </tbody>
    </table>
  );
}

function SiteStatus({ card, several }: { card: SiteCard; several: boolean }) {
  const own = several ? card.id : null;
  const full = card.full_percent;
  return (
    <section id={`site-${card.id}`} className="card scroll-mt-20 p-4 target:ring-2 target:ring-brand-500 sm:p-5">
      <div className="flex items-start justify-between gap-3"><h2 className="min-w-0 break-words font-bold">{card.name}</h2><LevelPill level={card.status} /></div>
      {card.reasons.length < 2 ? <p className="mt-1 text-sm">{card.reason}</p>
        : <ul className="mt-1 list-disc space-y-0.5 pl-4 text-sm">{card.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
      <div className="mt-3 grid grid-cols-2 gap-2">
        <Figure label="Cars inside" value={number(card.inside)} href={listOf("inside", undefined, own)}>
          {full !== null && <span className="text-muted">of {number(card.capacity!)} spaces, {full}% full</span>}
        </Figure>
        <Figure label="Unpaid inside" value={number(card.unpaid_inside)} href={listOf("unpaid_inside", undefined, own)}><span className="text-muted">May still pay</span></Figure>
      </div>
      {full !== null && (
        <div aria-hidden className="mt-3 h-2 overflow-hidden rounded-full bg-brand-100">
          <div className="h-full rounded-full bg-brand-500" style={{ width: `${Math.min(100, full)}%` }} />
        </div>
      )}
    </section>
  );
}

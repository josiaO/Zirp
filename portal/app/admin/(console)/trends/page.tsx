import Link from "next/link";
import { notFound, redirect } from "next/navigation";
import Chart from "@/components/admin/Charts";
import { Fresh } from "@/components/admin/Fresh";
import { Bars, Compared, Counts, Figure, Panel, SiteTabs } from "@/components/admin/ManagerParts";
import { money } from "@/lib/format";
import { asNumber, day, hour, listOf, longDay, query, stay, type Trends, visitor } from "@/lib/manager";
import { ApiError, api } from "@/lib/zirp";

export const dynamic = "force-dynamic";

const PATH = "/admin/trends";
const number = (value: number) => value.toLocaleString("en-US");

export default async function TrendsPage({ searchParams }: { searchParams: Promise<{ days?: string; site?: string }> }) {
  const search = await searchParams;
  const [days, site] = [search.days === "90" ? "90" : "30", asNumber(search.site)];
  const all = await api<Trends>(`/manager/trends?${new URLSearchParams({ days, ...(site ? { site } : {}) })}`, { auth: true }).catch((err) => {
    if (err instanceof ApiError && err.status === 403) redirect("/admin");
    if (err instanceof ApiError && err.status === 404) notFound();
    throw err;
  });
  const { busy, subscriptions } = all;
  const visitors = all.visitors.reduce((sum, row) => sum + row.count, 0);
  const daily = (values: (number | null)[], text: (value: number | null) => string, marks?: boolean[]) =>
    all.labels.map((iso, index) => ({ label: day(iso), name: longDay(iso), value: values[index], text: text(values[index]), marked: marks?.[index] }));
  const hourly = (values: number[]) => values.map((value, at) => ({ label: hour(at), name: `${hour(at)} to ${hour((at + 1) % 24)}`, value, text: number(value) }));
  const full = busy.usually_full_hours;
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3"><h1 className="text-2xl font-extrabold tracking-tight">Trends</h1><Fresh asOf={all.as_of} /></div>
      <div className="flex flex-wrap gap-x-4 gap-y-2">
        <nav aria-label="Period" className="flex gap-1.5">
          {["30", "90"].map((span) => (
            <Link key={span} href={PATH + query({ days: span === "30" ? null : span, site })} prefetch={false} scroll={false} aria-current={span === days ? "true" : undefined}
              className={`rounded-full border px-3 py-1.5 text-[13px] font-semibold ${span === days ? "border-navy bg-navy text-white" : "border-line bg-white text-slate-700 hover:bg-brand-50"}`}>{span} days</Link>
          ))}
        </nav>
        <SiteTabs path={PATH} values={{ days: days === "30" ? null : days, site }} sites={all.all_sites} />
      </div>

      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        <Figure label="Money, last 7 full days" value={all.week.money.label}><Compared change={all.week.money.before} than="the 7 days before" good /></Figure>
        <Figure label="Money, last 30 full days" value={all.month.money.label}><Compared change={all.month.money.before} than="the 30 days before" good /></Figure>
        <Figure label="Entries, last 7 full days" value={number(all.week.entries.value)}><Compared change={all.week.entries} than="the 7 days before" /></Figure>
        <Figure label="Entries, last 30 full days" value={number(all.month.entries.value)}><Compared change={all.month.entries} than="the 30 days before" /></Figure>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Money per day" note="All money collected. The last day is today, so far.">
          <Chart title="Money collected per day" mark="More than 30% away from the usual for that weekday" points={daily(all.money, (value) => money(value, all.currency), all.unusual)} />
        </Panel>
        <Panel title="Entries per day"><Chart title="Entries per day" points={daily(all.entries, (value) => number(value ?? 0))} /></Panel>
        <Panel title="Average stay" note="In hours, for cars that left that day">
          <Chart title="Average stay in hours per day" points={daily(all.average_stay.map((value) => (value === null ? null : value / 3600)), (value) => stay(value === null ? null : Math.round(value * 3600)))} />
        </Panel>
        <Panel title="Money per entry" note="Without subscriptions, for casual cars">
          <Chart title="Money per casual entry, per day" points={daily(all.money_per_entry, (value) => (value === null ? "No casual entries" : money(value, all.currency)))} />
        </Panel>
        <Panel title="Busiest hours" note={busy.peak_hour === null ? "No entries yet." : `Most entries between ${hour(busy.peak_hour)} and ${hour((busy.peak_hour + 1) % 24)}. All days added up, without today.`}>
          <Chart kind="columns" title="Entries by hour of the day" points={hourly(busy.hours)} />
        </Panel>
        <Panel title="Busiest days" note={busy.peak_day ? `${busy.peak_day} is the busiest. Average entries per day, without today.` : "No entries yet."}>
          <Chart kind="columns" title="Average entries by weekday" points={busy.weekdays.map((row) => ({ label: row.name.slice(0, 3), name: row.name, value: row.entries, text: number(row.entries) }))} />
        </Panel>
        <Panel title="Cars inside by hour" note={full === null ? "Average, without today. Set “Parking spaces” on the desktop to see how full the site is." : full.length ? `Usually 90% full or more at ${full.map(hour).join(", ")}.` : "Average, without today. Usually never 90% full."}>
          <Chart kind="columns" title="Average number of cars inside by hour of the day" limit={busy.capacity ? { value: busy.capacity, name: `${number(busy.capacity)} spaces` } : undefined} points={hourly(busy.inside_by_hour)} />
        </Panel>
        <Panel title="Visitors" note="By entries in these days">
          <Bars empty="No entries yet." rows={all.visitors.filter((row) => row.count).map((row) => (
            { name: `${visitor(row.kind)}, ${number(row.count)}`, value: row.count, text: `${Math.round((100 * row.count) / visitors)}%` }))} />
        </Panel>
      </div>

      <h2 className="pt-3 text-xl font-extrabold tracking-tight">Subscriptions</h2>
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-5">
        <Figure label={`Income in ${days} days`} value={subscriptions.income.label} />
        <Figure label={`New in ${days} days`} value={number(subscriptions.new)} />
        <Figure label="Active now" value={number(subscriptions.active)} href={listOf("subscriptions_active", undefined, all.site)} />
        <Figure label="Ending in 14 days" value={number(subscriptions.ending)} href={listOf("subscriptions_ending", undefined, all.site)} />
        <Figure label="Ended, not renewed" value={number(subscriptions.ended)} href={listOf("subscriptions_ended", undefined, all.site)}><span className="text-muted">In the last 30 days</span></Figure>
      </div>
      <Counts rows={([["Money per day", "line"], ["Entries per day", "entries_per_day"], ["Average stay", "average_stay"], ["Money per entry", "money_per_entry"],
        ["Busiest hours", "busy_hours"], ["Busiest days", "busy_days"], ["Cars inside by hour", "inside_by_hour"], ["Visitors", "visitors"],
        ["Subscription income", "subscription_income"], ["New subscriptions", "subscriptions_new"], ["Active now", "subscriptions_active"],
        ["Ending in 14 days", "subscriptions_ending"], ["Ended, not renewed", "subscriptions_ended"]] as const).map(([name, key]) => [name, all.help[key]])} />
    </div>
  );
}

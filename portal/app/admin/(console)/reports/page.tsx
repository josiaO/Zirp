import { DownloadButtons, SiteReportForm } from "@/components/admin/ReportForms";
import { PageTitle, Stat } from "@/components/ui";
import { money } from "@/lib/format";
import { DAY, LISTS, type ReportOptions } from "@/lib/reports";
import { api, type ReportSummary } from "@/lib/zirp";

export const dynamic = "force-dynamic";
export const metadata = { title: "Reports" };

const FILTERS = ["site", "gate", "taker", "method"] as const;
type Search = Partial<Record<"start" | "end" | (typeof FILTERS)[number], string>>;
const field = "block text-xs font-semibold text-slate-600";

export default async function Reports({ searchParams }: { searchParams: Promise<Search> }) {
  const sp = await searchParams;
  const options = await api<ReportOptions>("/reports/options", { auth: true });
  const { today } = options;
  // Plain dates: the server reads them as whole days at the site.
  const day = (value: string | undefined, other: string) => (DAY.test(value || "") && !Number.isNaN(Date.parse(value!)) ? value! : other);
  const start = day(sp.start, new Date(Date.parse(today) - 6 * 86400_000).toISOString().slice(0, 10));
  const end = day(sp.end, today);
  const chosen = Object.fromEntries(FILTERS.filter((name) => sp[name]).map((name) => [name, String(sp[name])]));
  const query = { start, end, ...chosen };
  const report = await api<ReportSummary>(`/reports/summary?${new URLSearchParams(query)}`, { auth: true });
  const hours = Math.floor((report.average_stay_seconds || 0) / 3600);
  const minutes = Math.round(((report.average_stay_seconds || 0) % 3600) / 60);
  const choice = (name: (typeof FILTERS)[number], label: string, every: string, rows: { value: string; text: string }[]) => (
    <label className={field}>{label}
      <select name={name} defaultValue={chosen[name] || ""} className="input mt-1 py-2 text-sm">
        <option value="">{every}</option>
        {rows.map((row) => <option key={row.value} value={row.value}>{row.text}</option>)}
      </select>
    </label>
  );
  return (
    <div className="space-y-6">
      <PageTitle title="Reports" subtitle={`${start} to ${end}, site time`} />
      {options.site_reports && (
        <div className="grid gap-4 md:grid-cols-2">
          <SiteReportForm kind="daily-close" value={today} max={today} sites={options.sites} />
          <SiteReportForm kind="monthly" value={today.slice(0, 7)} max={today.slice(0, 7)} sites={options.sites} />
        </div>
      )}
      <section className="card p-5">
        <h2 className="font-bold">Any period</h2>
        <form className="mt-3 grid grid-cols-2 items-end gap-3 md:grid-cols-4">
          <label className={field}>From<input type="date" name="start" defaultValue={start} className="input mt-1 py-2 text-sm" /></label>
          <label className={field}>To<input type="date" name="end" defaultValue={end} className="input mt-1 py-2 text-sm" /></label>
          {options.sites.length > 1 && choice("site", "Site", "All sites", options.sites.map((row) => ({ value: String(row.id), text: row.name })))}
          {choice("gate", "Gate", "All gates", options.gates.map((row) => ({ value: String(row.id), text: row.name })))}
          {choice("taker", "Taken by", "Everyone", options.people.map((row) => ({ value: row.key, text: row.name })))}
          {choice("method", "Method", "All methods", options.methods.map((name) => ({ value: name, text: name })))}
          <button className="btn-primary">Show</button>
        </form>
        {(chosen.taker || chosen.method) && <p className="mt-3 text-xs text-muted">Taken by and method apply to the money only. Cars are counted for everyone.</p>}
        {chosen.gate && <p className="mt-1 text-xs text-muted">Money belongs to the gate the car came in by.</p>}
        <form className="mt-4 flex flex-wrap items-end gap-3 border-t border-line pt-4">
          {Object.entries(query).map(([name, value]) => <input key={name} type="hidden" name={name} value={value} />)}
          <label className={field}>List to download
            <select name="kind" className="input mt-1 py-2 text-sm">{Object.entries(LISTS).map(([kind, name]) => <option key={kind} value={kind}>{name}</option>)}</select>
          </label>
          <DownloadButtons csv="/api/zirp/reports/export.csv" pdf="/api/zirp/reports/export.pdf" />
        </form>
      </section>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Collected" value={report.collected_label || money(report.collected, report.currency)} tone="good" />
        <Stat label="Entries / exits" value={`${report.entries} / ${report.exits}`} />
        <Stat label="Unpaid casual" value={report.unpaid_casual} tone={report.unpaid_casual ? "warn" : "good"} />
        <Stat label="Average stay" value={`${hours} h ${minutes} min`} />
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        {report.sections?.map((section) => (
          <section key={section.title} className="card p-5">
            <h2 className="font-bold">{section.title}</h2>
            <ul className="mt-3 divide-y divide-slate-100 text-sm">
              {section.rows.map((row) => (
                <li key={row.label} className="flex justify-between gap-3 py-2">
                  <span className="text-muted">{row.label}</span>
                  <span className="text-right font-semibold">{row.value}</span>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </div>
  );
}

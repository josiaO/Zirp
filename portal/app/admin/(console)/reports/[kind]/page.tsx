import Link from "next/link";
import { notFound } from "next/navigation";
import { SiteReportForm } from "@/components/admin/ReportForms";
import { Panel } from "@/components/admin/ManagerParts";
import { DAY, SITE_REPORTS, type ReportOptions, type SiteReport, type SiteReportKind } from "@/lib/reports";
import { api } from "@/lib/zirp";

export const dynamic = "force-dynamic";
export const metadata = { title: "Report" };

type Props = { params: Promise<{ kind: string }>; searchParams: Promise<{ day?: string; month?: string; site?: string }> };

export default async function SiteReportPage({ params, searchParams }: Props) {
  const { kind } = await params, asked = await searchParams;
  if (!Object.hasOwn(SITE_REPORTS, kind)) notFound();
  const { field } = SITE_REPORTS[kind as SiteReportKind];
  const options = await api<ReportOptions>("/reports/options", { auth: true });
  const newest = field === "day" ? options.today : options.today.slice(0, 7);
  const given = asked[field] || "";
  const known = field === "day" ? DAY.test(given) && !Number.isNaN(Date.parse(given)) : /^20\d\d-(0[1-9]|1[0-2])$/.test(given);
  const value = known && given <= newest ? given : newest;
  const site = /^[1-9]\d{0,8}$/.test(asked.site || "") ? asked.site : undefined;
  const report = await api<SiteReport>(`/reports/${kind}?${new URLSearchParams({ [field]: value, ...(site ? { site } : {}) })}`, { auth: true });
  return (
    <div className="space-y-4">
      <div>
        <Link href="/admin/reports" className="text-sm font-semibold text-brand-600">← Reports</Link>
        <h1 className="mt-1 text-2xl font-extrabold tracking-tight">{report.title}</h1>
        <p className="text-sm text-muted">{report.site}, {report.period}. Amounts in {report.currency}.</p>
      </div>
      <SiteReportForm kind={kind as SiteReportKind} value={value} max={newest} sites={options.sites} site={site} open />
      {report.sections.map((section) => {
        const cell = (index: number) => `${section.columns[index]?.number ? "text-right tabular-nums whitespace-nowrap" : "text-left"} px-2 py-2 first:pl-0 last:pr-0`;
        return (
          <Panel key={section.title} title={section.title} note={section.note || undefined}>
            {section.rows.length === 0 ? <p className="text-sm text-muted">Nothing in this period.</p> : (
              <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={section.title}>
                <table className="w-full text-sm">
                  <thead><tr className="border-b border-line text-xs text-muted">
                    {section.columns.map((column, index) => <th key={index} scope="col" className={`${cell(index)} font-semibold`}>{column.label}</th>)}</tr></thead>
                  <tbody className="divide-y divide-line">{section.rows.map((row, number) => (
                    <tr key={number}>{row.map((text, index) => <td key={index} className={cell(index)}>{text}</td>)}</tr>))}</tbody>
                  {section.total && <tfoot><tr className="border-t-2 border-slate-400 font-bold">{section.total.map((text, index) => <td key={index} className={cell(index)}>{text}</td>)}</tr></tfoot>}
                </table>
              </div>
            )}
          </Panel>
        );
      })}
    </div>
  );
}

import { SITE_REPORTS, type SiteReportKind } from "@/lib/reports";

/** Plain form buttons: a download needs no script. ``format`` is read by the site reports, the lists have an address for each. */
export function DownloadButtons({ csv, pdf }: { csv: string; pdf: string }) {
  return (
    <>
      <button className="btn-ghost" formAction={pdf} name="format" value="pdf">PDF</button>
      <button className="btn-ghost" formAction={csv} name="format" value="csv">CSV</button>
    </>
  );
}

export function SiteReportForm({ kind, value, max, sites, site, open = false }: {
  kind: SiteReportKind; value: string; max: string; sites: { id: number; name: string }[]; site?: string; open?: boolean;
}) {
  const report = SITE_REPORTS[kind], file = `/api/zirp/reports/${kind}`;
  return (
    <form action={`/admin/reports/${kind}`} className="card p-5">
      {!open && <><h2 className="font-bold">{report.title}</h2><p className="mt-1 text-sm text-muted">{report.text}</p></>}
      <div className={`flex flex-wrap items-end gap-3 ${open ? "" : "mt-3"}`}>
        <label className="block text-xs font-semibold text-slate-600">{report.label}
          <input type={report.input} name={report.field} defaultValue={value} max={max} required className="input mt-1 py-2 text-sm" /></label>
        {sites.length > 1 && (
          <label className="block text-xs font-semibold text-slate-600">Site
            <select name="site" defaultValue={site || "0"} className="input mt-1 py-2 text-sm">
              <option value="0">All sites</option>
              {sites.map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}
            </select></label>
        )}
        <button className="btn-primary sm:w-auto">Show</button>
        <DownloadButtons csv={file} pdf={file} />
      </div>
    </form>
  );
}

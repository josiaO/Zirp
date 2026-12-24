import Link from "next/link";
import { PERIODS, query, type Change, type Level } from "@/lib/manager";
import { Pending } from "./Fresh";

const LOOKS: Record<Level, { sign: string; name: string; dot: string; soft: string }> = {
  good: { sign: "✓", name: "Good", dot: "bg-ok", soft: "bg-emerald-100 text-emerald-800" },
  attention: { sign: "!", name: "Needs attention", dot: "bg-amber-600", soft: "bg-amber-100 text-amber-900" },
  down: { sign: "×", name: "Down", dot: "bg-rose-600", soft: "bg-rose-100 text-rose-800" },
};

export function LevelSign({ level }: { level: Level }) {
  return <span aria-hidden className={`grid h-9 w-9 shrink-0 place-items-center rounded-full text-lg font-extrabold text-white ${LOOKS[level].dot}`}>{LOOKS[level].sign}</span>;
}

export function LevelPill({ level }: { level: Level }) {
  return <span className={`pill whitespace-nowrap ${LOOKS[level].soft}`}><span aria-hidden>{LOOKS[level].sign}</span> {LOOKS[level].name}</span>;
}

/** "▲ 12% more than yesterday by now". Colour only where more is better. */
export function Compared({ change, than, none, good = false }: { change: Change | null; than: string; none?: string; good?: boolean }) {
  if (!change || change.percent === null) return <span className="text-muted">{none || `Nothing to compare: ${than} had none`}</span>;
  const { percent } = change;
  if (percent === 0) return <span className="text-muted">The same as {than}</span>;
  const tone = !good ? "text-ink" : percent > 0 ? "text-emerald-700" : "text-rose-700";
  return (
    <span className="text-muted">
      <b className={`whitespace-nowrap ${tone}`}><span aria-hidden>{percent > 0 ? "▲" : "▼"}</span> {Math.abs(percent).toLocaleString("en-US")}%</b>
      {" "}{percent > 0 ? "more" : "less"} than {than}
    </span>
  );
}

function Tabs({ name, options }: { name: string; options: { href: string; label: string; on: boolean }[] }) {
  return (
    <nav aria-label={name} className="flex flex-wrap gap-1.5">
      {options.map((option) => (
        <Link key={option.label} href={option.href} scroll={false} prefetch={false} aria-current={option.on ? "true" : undefined}
          className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-3 py-1.5 text-[13px] font-semibold transition ${
            option.on ? "border-navy bg-navy text-white" : "border-line bg-white text-slate-700 hover:bg-brand-50"}`}>
          {option.label}<Pending />
        </Link>
      ))}
    </nav>
  );
}

type Values = Record<string, string | number | null | undefined>;

export function PeriodTabs({ path, values }: { path: string; values: Values & { period: string } }) {
  return <Tabs name="Period" options={Object.entries(PERIODS).map(([period, label]) => (
    { href: path + query({ ...values, period, page: null }), label, on: period === values.period }))} />;
}

/** Only where there is something to choose. */
export function SiteTabs({ path, values, sites }: { path: string; values: Values; sites: { id: number; name: string }[] }) {
  if (sites.length < 2) return null;
  return <Tabs name="Site" options={[{ id: 0, name: "All sites" }, ...sites].map((site) => (
    { href: path + query({ ...values, site: site.id || null, page: null }), label: site.name, on: String(site.id || "") === String(values.site || "") }))} />;
}

/** Names with a bar and one number each: the longest first, the rest behind "show all". */
export function Bars({ rows, empty }: { rows: { name: string; value: number; text: string }[]; empty: string }) {
  if (!rows.length) return <p className="py-2 text-sm text-muted">{empty}</p>;
  const largest = Math.max(1, ...rows.map((row) => row.value));
  const line = (row: (typeof rows)[number]) => (
    <li key={row.name} className="py-1.5">
      <div className="flex justify-between gap-3 text-sm">
        <span className="min-w-0 break-words">{row.name}</span><span className="whitespace-nowrap font-semibold tabular-nums">{row.text}</span>
      </div>
      <div aria-hidden className="mt-1 h-1.5 rounded-r bg-brand-500" style={{ width: `${Math.max(row.value > 0 ? 1 : 0, (row.value / largest) * 100)}%` }} />
    </li>
  );
  return (
    <>
      <ul>{rows.slice(0, 5).map(line)}</ul>
      {rows.length > 5 && (
        <details><summary className="cursor-pointer py-1 text-xs font-semibold text-brand-600">Show all {rows.length}</summary><ul>{rows.slice(5).map(line)}</ul></details>
      )}
    </>
  );
}

export function Panel({ title, note, children, className = "" }: { title: string; note?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    // Not .card: it would cut off a chart's readout.
    <section className={`min-w-0 rounded-[17px] border border-line bg-white p-4 shadow-[0_8px_28px_rgba(19,38,74,.04)] sm:p-5 ${className}`}>
      <h2 className="font-bold">{title}</h2>
      {note && <p className="mt-0.5 text-xs text-muted">{note}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

/** A number that opens the list behind it. */
export function Figure({ label, value, href, children }: { label: string; value: React.ReactNode; href?: string; children?: React.ReactNode }) {
  const body = (
    <>
      <span className="block text-xs text-muted">{label}{href && <span aria-hidden> ›</span>}</span>
      <span className="mt-0.5 block text-lg font-extrabold tracking-tight">{value}</span>
      {children && <span className="mt-0.5 block text-xs">{children}</span>}
    </>
  );
  const look = "block min-w-0 rounded-xl border border-line bg-white px-3 py-2.5";
  return href ? <Link href={href} prefetch={false} className={`${look} transition hover:bg-brand-50`}>{body}</Link> : <div className={look}>{body}</div>;
}

/** What the numbers on this page count, in the server's words. Folded: a phone has no hover text. */
export function Counts({ rows }: { rows: [string, string | undefined][] }) {
  return (
    <details className="card">
      <summary className="cursor-pointer px-4 py-3 font-bold">What each number counts</summary>
      <dl className="divide-y divide-line border-t border-line text-sm">
        {rows.filter(([, words]) => words).map(([name, words]) => (
          <div key={name} className="gap-4 px-4 py-2.5 sm:flex"><dt className="font-semibold sm:w-56 sm:shrink-0">{name}</dt><dd className="text-muted">{words}</dd></div>
        ))}
      </dl>
    </details>
  );
}

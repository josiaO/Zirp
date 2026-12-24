import Link from "next/link";
import { notFound, redirect } from "next/navigation";
import { PeriodTabs } from "@/components/admin/ManagerParts";
import { Empty } from "@/components/ui";
import { asNumber, asPeriod, query, type ItemRow, type Items } from "@/lib/manager";
import { ApiError, api, type Me } from "@/lib/zirp";

export const dynamic = "force-dynamic";

const PATH = "/admin/details";
type Search = { kind?: string; period?: string; site?: string; page?: string };

/** The list behind a number, 50 at a time. No plate is on it; one item at a time has it. */
export default async function Details({ searchParams }: { searchParams: Promise<Search> }) {
  const search = await searchParams;
  const kind = /^[a-z_]{1,40}$/.test(search.kind || "") ? search.kind! : notFound();
  const [period, site, page] = [asPeriod(search.period), asNumber(search.site), asNumber(search.page) || "1"];
  const [list, me] = await Promise.all([
    api<Items>(`/manager/items?${new URLSearchParams({ kind, period, page, ...(site ? { site } : {}) })}`, { auth: true }),
    api<Me>("/auth/me", { auth: true }),
  ]).catch((err) => {
    if (err instanceof ApiError && err.status === 403) redirect("/admin");
    if (err instanceof ApiError && [404, 422].includes(err.status)) notFound();
    throw err;
  });
  const opens = me.permissions.some((p) => p === "*" || p === "manager.plates");
  const values = { kind, period, site };
  const turn = (to: number, label: string) => <Link className="btn-ghost" prefetch={false} href={PATH + query({ ...values, page: to })}>{label}</Link>;
  return (
    <div className="space-y-4">
      <div>
        <Link href={`/admin${query({ period, site })}`} className="text-sm font-semibold text-brand-600">‹ Overview</Link>
        <h1 className="mt-1 text-2xl font-extrabold tracking-tight">{list.title} <span className="text-muted">{list.total.toLocaleString("en-US")}</span></h1>
        <p className="text-sm text-muted">{list.explain}{list.by_period ? "" : " As it stands now."}</p>
      </div>
      {list.by_period && <PeriodTabs path={PATH} values={values} />}
      {list.rows.length === 0 ? <Empty text={list.total ? "This page is empty now." : "Nothing on this list."} /> : (
        <>
          <ul className="card divide-y divide-line">
            {list.rows.map((row) => (
              <li key={row.id}>
                {/* A plain link: the app must not fetch an item ahead of a click, since each look is written down. */}
                {opens ? <a href={`${PATH}/${kind}/${row.id}${query({ period, site, page })}`} className="flex items-center gap-3 px-4 py-3 transition hover:bg-brand-50"><Row row={row} /><span aria-hidden className="text-lg text-muted">›</span></a>
                  : <div className="flex items-center gap-3 px-4 py-3"><Row row={row} /></div>}
              </li>
            ))}
          </ul>
          {opens && <p className="text-xs text-muted">Opening an item shows its plate and photo, and your name is written in the audit log.</p>}
        </>
      )}
      {(list.pages > 1 || list.page > 1) && (
        <nav aria-label="Pages" className="flex items-center justify-between gap-3 text-sm">
          <span className="w-24">{list.page > 1 && turn(Math.min(list.page - 1, list.pages), "‹ Back")}</span>
          <span className="text-muted">Page {list.page.toLocaleString("en-US")} of {list.pages.toLocaleString("en-US")}</span>
          <span className="w-24 text-right">{list.page < list.pages && turn(list.page + 1, "Next ›")}</span>
        </nav>
      )}
    </div>
  );
}

function Row({ row }: { row: ItemRow }) {
  const facts = [row.when_label, row.gate, row.who, row.method, row.stay_label && `stayed ${row.stay_label}`,
    row.visitor && row.visitor !== "CASUAL" && row.visitor.toLowerCase(), row.cars && `${row.cars} ${row.cars === 1 ? "car" : "cars"}`,
    row.from_label && `from ${row.from_label}`].filter(Boolean);
  return (
    <>
      <span className="min-w-0 flex-1 text-sm">
        <span className="block font-semibold">{row.what}</span>
        <span className="block text-xs text-muted">{facts.join(" · ")}</span>
      </span>
      <span className="max-w-[45%] text-right text-sm">
        {row.amount_label && <span className="block whitespace-nowrap font-semibold tabular-nums">{row.amount_label}</span>}
        <span className="block text-xs text-muted">{row.owed ? `Owes ${row.owed_label}` : row.state}</span>
      </span>
    </>
  );
}

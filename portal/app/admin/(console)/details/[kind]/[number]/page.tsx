import { notFound } from "next/navigation";
import { Empty } from "@/components/ui";
import { asNumber, asPeriod, query, type Item } from "@/lib/manager";
import { ApiError, api } from "@/lib/zirp";

export const dynamic = "force-dynamic";

/** One item with its plate and photo. The server writes down who looked before it answers. */
export default async function OneItem({ params, searchParams }: {
  params: Promise<{ kind: string; number: string }>; searchParams: Promise<{ period?: string; site?: string; page?: string }>;
}) {
  const [{ kind, number }, from] = await Promise.all([params, searchParams]);
  if (!/^[a-z_]{1,40}$/.test(kind) || !asNumber(number)) notFound();
  const list = `/admin/details${query({ kind, period: asPeriod(from.period), site: asNumber(from.site), page: asNumber(from.page) })}`;
  const back = <a href={list} className="text-sm font-semibold text-brand-600">‹ Back to the list</a>;
  let item: Item;
  try {
    item = await api<Item>(`/manager/items/${kind}/${number}`, { auth: true });
  } catch (err) {
    const words = err instanceof ApiError && ({ 403: "Your role does not show plates and photos.", 404: "This item is not on that list any more." } as Record<number, string>)[err.status];
    if (!words) throw err;
    return <div className="space-y-4">{back}<Empty text={words} /></div>;
  }
  const { visit } = item;
  const facts: [string, React.ReactNode][] = [
    ["When", item.when_label], ["Gate", item.gate], ["Who", item.who], ["Method", item.method], ["Amount", item.amount_label],
    ["Still owed", item.owed ? item.owed_label : null], ["State", item.state], ["Reason", item.reason], ["Supervisor's note", item.note],
    ["Read by the camera as", item.read_as], ["Reference", item.reference], ["Cars", item.cars], ["From", item.from_label], ["Until", item.until_label],
    ["Entered", item.entry_label], ["Left", item.exit_label], ["Stayed", visit?.stay_label],
    ["Fee of the visit", visit && visit.amount_label !== item.amount_label ? visit.amount_label : null],
  ];
  return (
    <div className="mx-auto max-w-2xl space-y-4">
      {back}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div><p className="text-sm text-muted">{item.title}</p><h1 className="text-2xl font-extrabold tracking-tight">{item.what}</h1></div>
        {item.plate && <span className="plate text-lg">{item.plate}</span>}
      </div>
      {item.photo ? <img src={item.photo} alt="The car at the gate" className="card w-full object-contain" />
        : <p className="rounded-xl bg-white px-4 py-3 text-sm text-muted">There is no photo of this.</p>}
      <dl className="card divide-y divide-line text-sm">
        {facts.filter(([, value]) => value).map(([name, value]) => (
          <div key={name} className="flex justify-between gap-4 px-4 py-2.5"><dt className="text-muted">{name}</dt><dd className="min-w-0 break-words text-right font-semibold">{value}</dd></div>
        ))}
      </dl>
      {item.openings && item.openings.length > 0 && (
        <section className="card p-4">
          <h2 className="font-bold">Every time in the last 30 days</h2>
          <ul className="mt-2 divide-y divide-line text-sm">
            {item.openings.map((row, index) => (
              <li key={index} className="py-2"><b>{row.when_label}</b><span className="block text-muted">{[row.gate, row.who, row.reason].filter(Boolean).join(" · ")}</span></li>
            ))}
          </ul>
        </section>
      )}
      <p className="text-xs text-muted">That you opened this item is written in the audit log.</p>
    </div>
  );
}

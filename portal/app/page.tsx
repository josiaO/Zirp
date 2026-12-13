import { redirect } from "next/navigation";
import AccountLinks from "@/components/AccountLinks";
import { money } from "@/lib/format";
import type { Plan } from "@/lib/subscriptions";
import { api, siteName } from "@/lib/zirp";

// The portal's front page. Receipt QR codes open /p/<token> directly and never
// show this page, so monthly parking is offered here and not on receipts.
export const dynamic = "force-dynamic";

async function openReceipt(formData: FormData) {
  "use server";
  const raw = String(formData.get("code") || "").trim();
  // Accept a full receipt link pasted from a message, or the bare code.
  const code = raw.split("/").filter(Boolean).pop() || "";
  if (code) redirect(`/p/${encodeURIComponent(code)}`);
}

const UNIT_SW: Record<string, string> = { DAY: "siku", WEEK: "wiki", MONTH: "mwezi", YEAR: "mwaka" };

export default async function Home() {
  let plans: Plan[] = [];
  try {
    plans = await api<Plan[]>("/api/public/subscription-plans?purpose=apply");
  } catch {
    plans = [];
  }
  return (
    <main className="mx-auto flex min-h-dvh max-w-md flex-col justify-center px-5 py-8">
      <div className="card overflow-hidden">
        <div className="bg-gradient-to-br from-brand-600 to-brand-900 px-6 py-8 text-white">
          <img src="/zirp-logo.png" alt="" className="mb-4 h-12 w-12 rounded-2xl bg-white p-1.5" />
          <h1 className="text-2xl font-extrabold">{siteName()}</h1>
          <p className="mt-1 text-sm text-white/80">Pay your parking with mobile money · Lipa maegesho kwa simu</p>
        </div>
        <form action={openReceipt} className="space-y-3 p-6">
          <label htmlFor="code" className="text-sm font-medium text-slate-700">
            Ticket code · Namba ya tiketi
          </label>
          <input id="code" name="code" className="input" placeholder="Scan the QR or type the code" autoComplete="off" required />
          <button className="btn-primary">Open receipt · Fungua risiti</button>
          <p className="text-center text-xs text-muted">Scan the QR code on your parking ticket to open it directly.</p>
        </form>
      </div>

      <section id="monthly" className="card mt-4 overflow-hidden">
        <div className="border-b border-line px-6 py-5">
          <div className="eyebrow">VIP · VVIP · Season</div>
          <h2 className="mt-1 text-lg font-extrabold">Monthly parking account · Akaunti ya maegesho ya mwezi</h2>
          <p className="mt-1 text-sm text-muted">
            Park every day without paying at the exit: for you, your family&apos;s cars or your company&apos;s fleet.
            Apply once; when the parking office approves, you pay online for the months and cars you choose.
          </p>
          <p className="mt-1 text-xs text-muted">
            Egesha kila siku bila kulipa getini. Omba mara moja; ofisi ikikubali, utalipia mtandaoni miezi na magari unayochagua.
          </p>
        </div>
        {plans.length > 0 && (
          <ul className="divide-y divide-line">
            {plans.map((p) => (
              <li key={p.id}>
                <a href={`/apply?plan=${p.id}`} className="flex items-center justify-between gap-3 px-6 py-3 transition hover:bg-brand-50">
                  <span className="min-w-0">
                    <span className="block font-bold">{p.name}</span>
                    {p.description && <span className="block truncate text-xs text-muted">{p.description}</span>}
                  </span>
                  <span className="shrink-0 text-right text-sm">
                    <b>{money(p.price_per_unit, p.currency)}</b>
                    <span className="block text-[11px] text-muted">per car / {p.unit_label} · kwa gari / {UNIT_SW[p.unit] || p.unit_label}</span>
                  </span>
                </a>
              </li>
            ))}
          </ul>
        )}
        <div className="space-y-4 px-6 py-5">
          <a href="/apply" className="btn-primary">Create a parking account · Fungua akaunti</a>
          <AccountLinks />
        </div>
      </section>

      <p className="mt-6 text-center text-xs text-muted">
        Staff? <a href="/admin" className="font-semibold text-brand-600">Back office</a>
      </p>
    </main>
  );
}

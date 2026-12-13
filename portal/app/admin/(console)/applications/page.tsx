import Link from "next/link";
import { api } from "@/lib/zirp";
import { money, prettyPhone, when } from "@/lib/format";
import { tier } from "@/lib/subscriptions";
import { PaymentLink, PlanForm, ReviewForms, type AccessPlan, type StaffPlan } from "@/components/admin/SubscriptionForms";

export const dynamic = "force-dynamic";
export const metadata = { title: "Applications" };

type Application = {
  id: number; reference: string; status: string; applicant_name: string; requested_plan: string; approved_plan: string;
  created_at: string | null; reviewed_at: string | null; review_note: string; phone: string; email: string;
  applicant_type: string; company_name: string; has_business_inside: boolean; business_name: string;
  business_location: string; requested_plan_id: number | null; plates: string[]; reason: string; payment_link_token: string;
};

const TABS = [
  { key: "waiting", label: "Waiting", status: "SUBMITTED" },
  { key: "approved", label: "Approved", status: "APPROVED" },
  { key: "declined", label: "Declined", status: "DECLINED" },
  { key: "plans", label: "Plans", status: "" },
] as const;

const UNIT: Record<string, string> = { DAY: "day", WEEK: "week", MONTH: "month", YEAR: "year" };

export default async function Applications({ searchParams }: { searchParams: Promise<{ tab?: string }> }) {
  const { tab: raw } = await searchParams;
  const tab = TABS.find((t) => t.key === raw) ?? TABS[0];
  const [apps, plans, access] = await Promise.all([
    api<Application[]>("/subscription-applications", { auth: true }),
    api<StaffPlan[]>("/subscription-plans", { auth: true }),
    api<AccessPlan[]>("/access-plans", { auth: true }).catch(() => [] as AccessPlan[]),
  ]);
  const count = (status: string) => (status ? apps.filter((a) => a.status === status).length : plans.length);
  const shown = apps.filter((a) => a.status === tab.status);

  return (
    <>
      <div className="mb-6 overflow-hidden rounded-[20px] hero-glow text-white">
        <div className="flex flex-wrap items-end justify-between gap-4 px-6 py-6">
          <div>
            <span className="text-[11px] font-bold uppercase tracking-[.16em] text-gold-100">VIP · VVIP · Season</span>
            <h1 className="mt-1 text-2xl font-extrabold tracking-tight">Monthly parking applications</h1>
            <p className="mt-1 text-sm text-white/70">Review requests from the website, approve them and send the payment link.</p>
          </div>
          <div className="rounded-2xl bg-white/10 px-4 py-3 text-sm backdrop-blur">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-white/60">Customers apply at</div>
            <div className="mt-1 [&_a]:text-white [&_button]:border-white/30 [&_button]:bg-transparent [&_button]:text-white">
              <PaymentLink path="/apply" />
            </div>
          </div>
        </div>
      </div>

      <div className="mb-5 flex gap-1 overflow-x-auto rounded-full border border-line bg-white p-1 shadow-sm sm:inline-flex">
        {TABS.map((t) => {
          const on = t.key === tab.key;
          const n = count(t.status);
          return (
            <Link key={t.key} href={`/admin/applications?tab=${t.key}`}
              className={`flex items-center gap-2 whitespace-nowrap rounded-full px-4 py-2 text-sm font-semibold transition ${on ? "bg-navy text-white" : "text-slate-600 hover:bg-surface"}`}>
              {t.label}
              <span className={`rounded-full px-2 text-xs font-bold ${on ? "bg-white/20" : t.key === "waiting" && n ? "bg-gold text-white" : "bg-surface"}`}>{n}</span>
            </Link>
          );
        })}
      </div>

      {tab.key === "plans" ? (
        <PlansView plans={plans} access={access} />
      ) : shown.length === 0 ? (
        <EmptyState tab={tab.key} hasPlans={plans.length > 0} />
      ) : (
        <div className="space-y-4">
          {tab.key === "waiting" && plans.filter((p) => p.enabled).length === 0 && (
            <div className="rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
              Add at least one plan before approving. <Link href="/admin/applications?tab=plans" className="font-bold underline">Set up plans →</Link>
            </div>
          )}
          {shown.map((a) => <ApplicationCard key={a.id} a={a} plans={plans} />)}
        </div>
      )}
    </>
  );
}

function ApplicationCard({ a, plans }: { a: Application; plans: StaffPlan[] }) {
  const company = a.applicant_type === "COMPANY";
  const title = company ? a.company_name : a.applicant_name;
  const initials = title.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]?.toUpperCase()).join("") || "?";
  const plan = a.approved_plan || a.requested_plan;
  return (
    <article className="card rise">
      <div className="flex flex-wrap items-start gap-4 p-5">
        <div className={`grid h-12 w-12 shrink-0 place-items-center rounded-2xl text-base font-extrabold text-white ${company ? "bg-brand-600" : "bg-gold"}`}>
          {initials}
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-extrabold tracking-tight">{title}</h2>
            <StatusPill status={a.status} />
            {plan ? <PlanTag name={plan} /> : <span className="chip">No plan chosen</span>}
          </div>
          <div className="mt-0.5 text-sm text-muted">
            {company ? `${a.applicant_name} · Company` : "Personal"} · {a.reference} · {when(a.created_at)}
          </div>
        </div>
      </div>

      <div className="grid gap-5 border-t border-line px-5 py-4 md:grid-cols-3">
        <Info label="Contact">
          <a href={`tel:${a.phone}`} className="block font-semibold text-brand-600">📞 {prettyPhone(a.phone)}</a>
          {a.email && <a href={`mailto:${a.email}`} className="block truncate text-brand-600">✉️ {a.email}</a>}
        </Info>
        <Info label="Business in the mall">
          {a.has_business_inside ? (
            <span><b>{a.business_name}</b>{a.business_location && <span className="text-muted"> · {a.business_location}</span>}</span>
          ) : (
            <span className="text-muted">No business inside</span>
          )}
        </Info>
        <Info label={`Cars (${a.plates.length})`}>
          <div className="flex flex-wrap gap-1.5">{a.plates.map((p) => <span key={p} className="plate">{p}</span>)}</div>
        </Info>
      </div>

      <div className="px-5 pb-4">
        <blockquote className="rounded-2xl bg-surface px-4 py-3 text-sm italic text-slate-700">“{a.reason}”</blockquote>
      </div>

      {a.status === "SUBMITTED" && (
        <div className="border-t border-line bg-brand-50/40 p-5">
          <ReviewForms id={a.id} plans={plans} requestedPlanId={a.requested_plan_id} plates={a.plates} />
        </div>
      )}
      {a.status === "APPROVED" && (
        <div className="border-t border-line bg-emerald-50/50 px-5 py-4">
          <div className="text-xs font-semibold uppercase tracking-wider text-emerald-800">Payment link · approved {when(a.reviewed_at)}</div>
          <div className="mt-1.5">{a.payment_link_token ? <PaymentLink path={`/m/${a.payment_link_token}`} /> : <span className="text-sm text-muted">Link removed</span>}</div>
          {a.review_note && <p className="mt-2 text-sm text-slate-600">Note: {a.review_note}</p>}
        </div>
      )}
      {a.status === "DECLINED" && (
        <div className="border-t border-line px-5 py-4 text-sm text-slate-600">
          <span className="font-semibold">Declined {when(a.reviewed_at)}:</span> {a.review_note}
        </div>
      )}
    </article>
  );
}

function PlansView({ plans, access }: { plans: StaffPlan[]; access: AccessPlan[] }) {
  return (
    <div className="space-y-5">
      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        {plans.map((p) => {
          const look = tier(p.name);
          return (
            <article key={p.id} className={`card flex flex-col ${!p.enabled ? "opacity-60" : ""}`}>
              <div className={`px-5 py-5 ${look === "vvip" ? "bg-gradient-to-br from-navy to-navy-700 text-white" : look === "vip" ? "bg-gold-50" : "bg-brand-50"}`}>
                <div className="flex items-center justify-between gap-2">
                  <PlanTag name={p.name} />
                  <span className={`text-[11px] font-semibold ${look === "vvip" ? "text-white/70" : "text-muted"}`}>
                    {!p.enabled ? "Hidden" : p.online ? "Pay online" : "Pay at office"}
                  </span>
                </div>
                <div className="mt-3 text-2xl font-extrabold tracking-tight">{money(p.price_per_unit, p.currency)}</div>
                <div className={`text-xs ${look === "vvip" ? "text-white/70" : "text-muted"}`}>per car per {UNIT[p.unit] || p.unit.toLowerCase()} · {p.min_units}–{p.max_units} {UNIT[p.unit] || ""}s</div>
              </div>
              <div className="flex-1 space-y-2 px-5 py-4 text-sm">
                {p.description && <p className="text-slate-600">{p.description}</p>}
                <div className="flex flex-wrap gap-1.5">
                  {(p.length_discounts ?? []).map((d) => <span key={`l${d.min}`} className="chip">⏳ {d.min}+ {UNIT[p.unit] || ""}s: {d.percent} % off</span>)}
                  {(p.car_discounts ?? []).map((d) => <span key={`c${d.min}`} className="chip">🚗 {d.min}+ cars: {d.percent} % off</span>)}
                  {!p.length_discounts_text && !p.car_discounts_text && <span className="text-xs text-muted">No discounts</span>}
                </div>
              </div>
              <details className="group border-t border-line">
                <summary className="cursor-pointer list-none px-5 py-3 text-sm font-semibold text-brand-600 hover:bg-brand-50">
                  <span className="group-open:hidden">Edit plan ▾</span><span className="hidden group-open:inline">Close ▴</span>
                </summary>
                <div className="px-5 pb-5"><PlanForm plan={p} access={access} /></div>
              </details>
            </article>
          );
        })}
      </div>
      <details className="card group" open={plans.length === 0}>
        <summary className="flex cursor-pointer list-none items-center gap-3 px-5 py-4">
          <span className="grid h-9 w-9 place-items-center rounded-full bg-navy text-lg font-bold text-white">+</span>
          <span>
            <span className="block font-extrabold">Add a plan</span>
            <span className="block text-sm text-muted">For example VIP at 150,000 per car per month, 5 % off from 3 months.</span>
          </span>
        </summary>
        <div className="border-t border-line p-5"><PlanForm access={access} /></div>
      </details>
    </div>
  );
}

function PlanTag({ name }: { name: string }) {
  const look = tier(name);
  const cls = look === "vvip" ? "bg-navy text-gold-100 ring-1 ring-gold/60" : look === "vip" ? "bg-gold text-white" : "bg-brand-600 text-white";
  return <span className={`rounded-md px-2 py-0.5 text-[11px] font-extrabold uppercase tracking-wider ${cls}`}>{name}</span>;
}

function Info({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0 text-sm">
      <div className="mb-1 text-[11px] font-bold uppercase tracking-wider text-muted">{label}</div>
      {children}
    </div>
  );
}

function EmptyState({ tab, hasPlans }: { tab: string; hasPlans: boolean }) {
  const text = {
    waiting: ["All caught up", "No applications are waiting. New ones from the website appear here."],
    approved: ["No approved applications yet", "Approved customers and their payment links appear here."],
    declined: ["Nothing declined", "Applications you decline appear here with your reason."],
  }[tab] ?? ["Nothing here", ""];
  return (
    <div className="card px-6 py-14 text-center">
      <div className="mx-auto grid h-16 w-16 place-items-center rounded-full bg-brand-100 text-3xl">{tab === "waiting" ? "✨" : "🗂️"}</div>
      <h2 className="mt-4 text-lg font-extrabold">{text[0]}</h2>
      <p className="mx-auto mt-1 max-w-sm text-sm text-muted">{text[1]}</p>
      {!hasPlans && (
        <Link href="/admin/applications?tab=plans" className="btn-primary mx-auto mt-5 w-auto px-6">Set up your plans first</Link>
      )}
    </div>
  );
}

function StatusPill({ status }: { status: string }) {
  const look: Record<string, [string, string]> = {
    SUBMITTED: ["Waiting for review", "bg-amber-100 text-amber-800"],
    APPROVED: ["Approved", "bg-emerald-100 text-emerald-800"],
    DECLINED: ["Declined", "bg-slate-200 text-slate-600"],
  };
  const [label, cls] = look[status] ?? [status, "bg-slate-100 text-slate-700"];
  return <span className={`pill ${cls}`}>{label}</span>;
}

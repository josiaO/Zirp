"use client";

import { useActionState, useEffect, useState } from "react";
import { approveApplication, declineApplication, savePlan, type FormState } from "@/app/admin/subscription-actions";

export type StaffPlan = {
  id: number; name: string; description: string; access_plan_id: number | null; unit: string;
  price_per_unit: number; currency: string; min_units: number; max_units: number;
  length_discounts_text: string; car_discounts_text: string; online: boolean; enabled: boolean; sort_order: number;
  length_discounts?: { min: number; percent: number }[]; car_discounts?: { min: number; percent: number }[];
};
export type AccessPlan = { id: number; name: string; kind: string };

function Message({ state }: { state: FormState }) {
  if (state.error) return <p className="text-sm font-medium text-rose-600">{state.error}</p>;
  if (state.ok) return <p className="text-sm font-medium text-emerald-700">{state.ok}</p>;
  return null;
}

/** A payment link as a full address staff can copy and send. */
export function PaymentLink({ path }: { path: string }) {
  const [origin, setOrigin] = useState("");
  const [copied, setCopied] = useState(false);
  useEffect(() => setOrigin(window.location.origin), []);
  const url = path.startsWith("http") ? path : `${origin}${path}`;
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <a href={url} target="_blank" rel="noreferrer" className="break-all font-mono text-xs text-brand-600 underline">{url}</a>
      <button type="button" className="btn-ghost px-2 py-1 text-xs"
        onClick={() => navigator.clipboard?.writeText(url).then(() => setCopied(true))}>{copied ? "Copied" : "Copy"}</button>
    </div>
  );
}

const field = "block text-xs font-semibold text-slate-600";

export function PlanForm({ plan, access }: { plan?: StaffPlan; access: AccessPlan[] }) {
  const [state, action, pending] = useActionState(savePlan, {});
  return (
    <form action={action} className="grid gap-3 sm:grid-cols-2">
      <input type="hidden" name="id" value={plan?.id ?? 0} />
      <label className={field}>Name
        <input name="name" className="input mt-1" defaultValue={plan?.name ?? ""} placeholder="VIP" required />
      </label>
      <label className={field}>Gate access as
        <select name="access_plan_id" className="input mt-1" defaultValue={plan?.access_plan_id ?? ""}>
          <option value="">Same as plan name</option>
          {access.map((a) => <option key={a.id} value={a.id}>{a.name} ({a.kind})</option>)}
        </select>
      </label>
      <label className={`${field} sm:col-span-2`}>Description shown to drivers
        <input name="description" className="input mt-1" defaultValue={plan?.description ?? ""} placeholder="Reserved area near the entrance" />
      </label>
      <label className={field}>Price per car (TZS)
        <input name="price_per_unit" className="input mt-1" inputMode="numeric" defaultValue={plan?.price_per_unit ?? ""} placeholder="150000" required />
      </label>
      <label className={field}>Per
        <select name="unit" className="input mt-1" defaultValue={plan?.unit ?? "MONTH"}>
          <option value="DAY">Day</option><option value="WEEK">Week</option>
          <option value="MONTH">Month</option><option value="YEAR">Year</option>
        </select>
      </label>
      <label className={field}>Shortest period
        <input name="min_units" type="number" min={1} className="input mt-1" defaultValue={plan?.min_units ?? 1} />
      </label>
      <label className={field}>Longest period
        <input name="max_units" type="number" min={1} className="input mt-1" defaultValue={plan?.max_units ?? 12} />
      </label>
      <label className={field}>Discount for longer periods
        <input name="length_discounts" className="input mt-1" defaultValue={plan?.length_discounts_text ?? ""} placeholder="3:5, 12:15" />
        <span className="mt-1 block font-normal text-muted">3:5 = 5 % off from 3 months; 12:15 = 15 % off from 12</span>
      </label>
      <label className={field}>Discount for more cars
        <input name="car_discounts" className="input mt-1" defaultValue={plan?.car_discounts_text ?? ""} placeholder="2:10, 5:20" />
        <span className="mt-1 block font-normal text-muted">2:10 = 10 % off from 2 cars</span>
      </label>
      <label className={field}>Order in the list
        <input name="sort_order" type="number" className="input mt-1" defaultValue={plan?.sort_order ?? 0} />
      </label>
      <div className="flex flex-col justify-end gap-2 text-sm">
        <label className="flex items-center gap-2"><input type="checkbox" name="online" defaultChecked={plan?.online ?? true} /> Drivers can pay online</label>
        <label className="flex items-center gap-2"><input type="checkbox" name="enabled" defaultChecked={plan?.enabled ?? true} /> Offered on the portal</label>
      </div>
      <div className="flex flex-wrap items-center gap-3 sm:col-span-2">
        <button className="btn-primary w-auto px-6" disabled={pending}>{pending ? "Saving…" : plan ? "Save plan" : "Add plan"}</button>
        <Message state={state} />
      </div>
    </form>
  );
}

export function ReviewForms({ id, plans, requestedPlanId, plates }: { id: number; plans: StaffPlan[]; requestedPlanId: number | null; plates: string[] }) {
  const [approved, approve, approving] = useActionState(approveApplication, {});
  const [declined, decline, declining] = useActionState(declineApplication, {});
  const offered = plans.filter((p) => p.enabled);
  if (approved.link) {
    return (
      <div className="space-y-2 rounded-xl bg-emerald-50 p-3">
        <Message state={approved} />
        <p className="text-xs text-muted">The applicant gets this link by SMS when the public address is set. You can also send it yourself:</p>
        <PaymentLink path={approved.link} />
      </div>
    );
  }
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <form action={approve} className="space-y-2 rounded-xl border border-emerald-200 bg-emerald-50/50 p-3">
        <input type="hidden" name="id" value={id} />
        <label className={field}>Approve for plan
          <select name="plan_id" className="input mt-1" defaultValue={requestedPlanId ?? offered[0]?.id ?? ""} required>
            {offered.length === 0 && <option value="">Add a plan first (below)</option>}
            {offered.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <label className={field}>Cars to register (one per line)
          <textarea name="plates" className="input mt-1 font-mono" rows={Math.min(6, Math.max(2, plates.length))} defaultValue={plates.join("\n")} />
        </label>
        <label className={field}>Note (optional)
          <input name="note" className="input mt-1" />
        </label>
        <button className="btn-primary" disabled={approving || offered.length === 0}>{approving ? "Approving…" : "Approve and create payment link"}</button>
        <Message state={approved} />
      </form>
      <form action={decline} className="space-y-2 rounded-xl border border-slate-200 p-3">
        <input type="hidden" name="id" value={id} />
        <label className={field}>Reason for declining (sent to the applicant by SMS)
          <textarea name="note" className="input mt-1" rows={3} required minLength={3} />
        </label>
        <button className="btn-ghost w-full" disabled={declining}>{declining ? "Declining…" : "Decline"}</button>
        <Message state={declined} />
      </form>
    </div>
  );
}

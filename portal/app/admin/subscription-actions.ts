"use server";

import { redirect } from "next/navigation";
import { revalidatePath } from "next/cache";
import { ApiError, api } from "@/lib/zirp";

/** Back office: review VIP / VVIP / Season applications and set the plans. */
export type FormState = { ok?: string; error?: string; link?: string };

const PAGE = "/admin/applications";

async function call<T>(path: string, method: string, body: unknown): Promise<{ data?: T; error?: string }> {
  try {
    const data = await api<T>(path, { method, auth: true, headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    revalidatePath(PAGE);
    revalidatePath("/admin");
    return { data };
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) redirect("/admin/login");
    if (err instanceof ApiError && err.status === 403) return { error: "Your account is not allowed to change subscriptions." };
    return { error: err instanceof Error ? err.message : "Could not save." };
  }
}

const text = (f: FormData, k: string) => String(f.get(k) ?? "").trim();
const int = (f: FormData, k: string) => Number.parseInt(text(f, k), 10);

export async function savePlan(_: FormState, f: FormData): Promise<FormState> {
  const id = int(f, "id");
  const access = int(f, "access_plan_id");
  const body = {
    name: text(f, "name"),
    description: text(f, "description"),
    access_plan_id: Number.isFinite(access) && access > 0 ? access : null,
    unit: text(f, "unit") || "MONTH",
    price_per_unit: Number(text(f, "price_per_unit").replaceAll(",", "")),
    min_units: int(f, "min_units") || 1,
    max_units: int(f, "max_units") || 12,
    length_discounts: text(f, "length_discounts"),
    car_discounts: text(f, "car_discounts"),
    online: f.get("online") === "on",
    enabled: f.get("enabled") === "on",
    sort_order: int(f, "sort_order") || 0,
  };
  if (!body.name) return { error: "Give the plan a name, e.g. VIP." };
  if (!(body.price_per_unit > 0)) return { error: "Enter a price above zero." };
  const res = id > 0
    ? await call(`/subscription-plans/${id}`, "PATCH", body)
    : await call("/subscription-plans", "POST", body);
  return res.error ? { error: res.error } : { ok: id > 0 ? `Plan “${body.name}” saved.` : `Plan “${body.name}” added.` };
}

export async function approveApplication(_: FormState, f: FormData): Promise<FormState> {
  const plates = text(f, "plates").split(/[\s,;]+/).map((p) => p.trim()).filter(Boolean);
  const plan = int(f, "plan_id");
  if (!(plan > 0)) return { error: "Choose the plan to approve." };
  const res = await call<{ link: string }>(`/subscription-applications/${int(f, "id")}/approve`, "POST",
    { plan_id: plan, plates, note: text(f, "note") });
  return res.error ? { error: res.error } : { ok: "Approved. Payment link created.", link: res.data?.link };
}

export async function declineApplication(_: FormState, f: FormData): Promise<FormState> {
  const note = text(f, "note");
  if (note.length < 3) return { error: "Give the applicant a short reason." };
  const res = await call(`/subscription-applications/${int(f, "id")}/decline`, "POST", { note });
  return res.error ? { error: res.error } : { ok: "Declined. The applicant was told." };
}

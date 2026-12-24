"use server";

import { redirect } from "next/navigation";
import { revalidatePath } from "next/cache";
import { ApiError, api } from "@/lib/zirp";
import type { Close } from "@/lib/cash";

/** Daily close: count, approve and correct. The rules are the server's (app/services/cash_close.py). */
export type CashState = { ok?: string; error?: string };

const text = (form: FormData, key: string) => String(form.get(key) ?? "").trim();

async function send(path: string, body: unknown, done: (row: Close) => string): Promise<CashState> {
  try {
    const row = await api<Close>(path, { method: "POST", auth: true, headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    revalidatePath("/admin", "layout");
    return { ok: done(row) };
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) redirect("/admin/login");
    return { error: err instanceof Error ? err.message : "Could not save." };
  }
}

/** "12,500" as "12500"; null when it is not an amount. */
function amount(form: FormData): string | null {
  const value = text(form, "amount").replace(/[\s,]/g, "");
  return /^\d{1,10}(\.\d{1,2})?$/.test(value) ? value : null;
}
const NOT_AN_AMOUNT = "Enter the counted amount as a number, for example 125,000.";

export async function countCash(_: CashState, form: FormData): Promise<CashState> {
  const counted = amount(form), note = text(form, "note"), who = text(form, "who") || "me";
  if (counted === null) return { error: NOT_AN_AMOUNT };
  if (who !== "me" && note.length < 5) return { error: "Say why you count for somebody else, in a few words." };
  return send("/cash-closes", { who, counted_amount: counted, note, site: Number(text(form, "site")) || null },
    (row) => `Saved: counted ${row.counted.label}, expected ${row.expected.label}. Another person has to approve it.`);
}

const id = (form: FormData) => { const value = text(form, "id"); return /^[1-9]\d{0,9}$/.test(value) ? value : "0"; };

export async function approveCash(_: CashState, form: FormData): Promise<CashState> {
  return send(`/cash-closes/${id(form)}/approve`, {}, () => "Approved.");
}

export async function correctCash(_: CashState, form: FormData): Promise<CashState> {
  const counted = amount(form), reason = text(form, "reason");
  if (counted === null) return { error: NOT_AN_AMOUNT };
  if (reason.length < 5) return { error: "Write a reason of at least a few words." };
  return send(`/cash-closes/${id(form)}/correct`, { counted_amount: counted, reason }, () => "Saved. Another person has to approve the correction.");
}

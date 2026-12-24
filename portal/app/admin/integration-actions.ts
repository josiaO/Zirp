"use server";

import { redirect } from "next/navigation";
import { revalidatePath } from "next/cache";
import { ApiError, api } from "@/lib/zirp";

/** The only calls this page can make. Who may make them is decided by the Site Service. */
const JOBS = {
  savePayments: ["PATCH", "/settings/payments"],
  testPayments: ["POST", "/settings/payments/test"],
  saveSettings: ["PATCH", "/settings/control"],
  testSettings: ["POST", "/settings/control/test"],
  saveAlerts: ["PUT", "/settings/alerts"],
  testAlert: ["POST", "/settings/alerts/test"],
  saveDigest: ["PATCH", "/settings/digest"],
  sampleDigest: ["POST", "/settings/digest/sample"],
  saveAddress: ["PATCH", "/settings/site"],
  lockAddress: ["POST", "/settings/public-access/lock"],
  checkAddress: ["POST", "/settings/public-access/check"],
} as const;
export type Job = keyof typeof JOBS;

export type Outcome = {
  data?: Record<string, unknown>;
  error?: string;
  /** The server did nothing yet: it wants the password again, or a yes. */
  ask?: "password" | "yes";
  message?: string;
  /** The body to send once the person agreed. */
  agreed?: Record<string, unknown>;
};

export async function run(job: Job, body: Record<string, unknown>, password?: string): Promise<Outcome> {
  if (!Object.hasOwn(JOBS, job)) return { error: "Not available through the portal." };
  const [method, path] = JOBS[job];
  // The site form has more in it; from here only the public address may change.
  const sent = job === "saveAddress" ? { public_base_url: String(body.public_base_url ?? "") } : body;
  const json = { auth: true, headers: { "content-type": "application/json" } };
  try {
    if (password) await api("/auth/confirm", { ...json, method: "POST", body: JSON.stringify({ password }) });
    const data = await api<Record<string, unknown>>(path, { ...json, method, body: JSON.stringify(sent) });
    revalidatePath("/admin/integrations");
    return { data };
  } catch (err) {
    if (!(err instanceof ApiError)) return { error: "Could not save." };
    if (err.status === 401) redirect("/admin/login");
    if (err.info.code === "reauth_required" || err.info.code === "wrong_password") return { ask: "password", message: err.message };
    if (err.info.code === "live_money_confirmation_required") {
      return { ask: "yes", message: err.message,
        agreed: { ...sent, confirm_live: { provider: String(err.info.provider ?? ""), webhook_url: String(err.info.webhook_url ?? "") } } };
    }
    if (err.status === 409 && job === "saveSettings") {
      return { ask: "yes", message: err.message.replace("Please confirm. ", ""), agreed: { ...sent, confirmed: true } };
    }
    return { error: err.message };
  }
}

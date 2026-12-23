"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { revalidatePath } from "next/cache";
import { ApiError, TOKEN_COOKIE, api, apiUrl, secureCookies, visitorHeaders } from "@/lib/zirp";

export type LoginState = { error?: string; codeWanted?: boolean; username?: string };

export async function login(_: LoginState, formData: FormData): Promise<LoginState> {
  const username = String(formData.get("username") || "").trim();
  const password = String(formData.get("password") || "");
  const code = String(formData.get("code") || "").trim();
  if (!username || !password) return { error: "Enter your username and password." };
  let res: Response;
  const visitor = await visitorHeaders();
  try {
    res = await fetch(`${apiUrl()}/auth/login`, {
      method: "POST",
      headers: { ...visitor, "content-type": "application/json" },
      body: JSON.stringify({ username, password, code }),
      cache: "no-store",
    });
  } catch {
    return { error: "The parking server is not reachable." };
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok || !body.token) {
    const detail = body.detail;
    if (detail?.code === "second_factor_required" || detail?.code === "second_factor_wrong") {
      return { error: detail.message, codeWanted: true, username };
    }
    return { error: typeof detail === "string" ? detail : "Wrong username or password.", username };
  }
  if (body.must_change_password) {
    await fetch(`${apiUrl()}/auth/logout`, { method: "POST", headers: { ...visitor, authorization: `Bearer ${body.token}` } }).catch(() => null);
    return { error: "This password was only for signing in once. Sign in to the Zirp desktop first and choose your own password.", username };
  }
  (await cookies()).set(TOKEN_COOKIE, body.token, {
    httpOnly: true,
    sameSite: "lax",
    secure: await secureCookies(),
    path: "/",
    maxAge: 12 * 60 * 60,
  });
  redirect("/admin");
}

export async function logout() {
  const jar = await cookies();
  const token = jar.get(TOKEN_COOKIE)?.value;
  if (token) {
    await fetch(`${apiUrl()}/auth/logout`, { method: "POST", headers: { ...(await visitorHeaders()), authorization: `Bearer ${token}` } }).catch(() => null);
  }
  jar.delete(TOKEN_COOKIE);
  redirect("/admin/login");
}

export async function reconcileNow(): Promise<void> {
  try {
    await api("/payments/reconcile", { method: "POST", auth: true });
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) redirect("/admin/login");
  }
  revalidatePath("/admin/payments");
}

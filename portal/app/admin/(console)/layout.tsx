import Link from "next/link";
import { redirect } from "next/navigation";
import AdminNav from "@/components/admin/AdminNav";
import { ApiError, api, siteName, type Me } from "@/lib/zirp";
import { logout } from "../actions";

export const dynamic = "force-dynamic";

export default async function ConsoleLayout({ children }: { children: React.ReactNode }) {
  let me: Me;
  try {
    me = await api<Me>("/auth/me", { auth: true });
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) redirect("/admin/login");
    return (
      <main className="grid min-h-dvh place-items-center px-6 text-center">
        <div>
          <h1 className="text-xl font-bold">Parking server not reachable</h1>
          <p className="mt-2 text-sm text-muted">Check that the Zirp Site Service is running and ZIRP_API_URL is correct.</p>
        </div>
      </main>
    );
  }
  // New applications waiting for review, shown as a count on the tab.
  const may = (...wanted: string[]) => me.permissions.some((p) => p === "*" || wanted.includes(p));
  const waiting = may("subscribers.view") ? await api<unknown[]>("/subscription-applications?status=SUBMITTED", { auth: true })
    .then((rows) => rows.length).catch(() => 0) : 0;
  const name = me.full_name || me.username;
  return (
    <div className="min-h-dvh">
      <header className="sticky top-0 z-10 bg-navy text-white shadow-[0_6px_20px_rgba(11,30,67,.18)]">
        <div className="mx-auto flex max-w-6xl items-center gap-2 px-4 py-3 sm:gap-4">
          <Link href="/admin" className="flex shrink-0 items-center gap-2.5 font-extrabold tracking-tight">
            <img src="/zirp-logo.png" alt="" className="h-9 w-9 rounded-xl bg-white p-1" />
            <span className="hidden sm:inline">{siteName()}</span>
          </Link>
          <AdminNav items={[
            ...(may("manager.view", "dashboard.view", "cameras.view") ? [{ href: "/admin", label: "Overview", also: "/admin/details" }] : []),
            ...(may("manager.view") ? [{ href: "/admin/trends", label: "Trends" }] : []),
            ...(may("subscribers.view") ? [{ href: "/admin/applications", label: "Applications", count: waiting }] : []),
            ...(may("sessions.view", "fees.view") ? [{ href: "/admin/sessions", label: "Sessions" }] : []),
            ...(may("payments.view", "fees.view") ? [{ href: "/admin/payments", label: "Payments" }] : []),
            ...(may("payments.create", "cash.approve") ? [{ href: "/admin/cash", label: "Daily close" }] : []),
            ...(may("dashboard.view", "fees.view", "payments.view", "reports.view") ? [{ href: "/admin/reports", label: "Reports" }] : []),
            ...(may("settings.manage") ? [{ href: "/admin/integrations", label: "Integrations" }] : []),
          ]} />
          <form action={logout} className="flex shrink-0 items-center gap-3">
            <span className="hidden items-center gap-2 text-xs text-white/75 md:flex">
              <span className="grid h-7 w-7 place-items-center rounded-full bg-white/15 text-[11px] font-bold text-white">
                {name.slice(0, 1).toUpperCase()}
              </span>
              {name}
            </span>
            <button className="whitespace-nowrap rounded-full border border-white/25 px-2.5 py-1.5 text-xs font-semibold text-white/90 transition hover:bg-white/10">Sign out</button>
          </form>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-6">{children}</main>
    </div>
  );
}

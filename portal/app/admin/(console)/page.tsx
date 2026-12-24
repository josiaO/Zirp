import { headers } from "next/headers";
import { redirect } from "next/navigation";
import DeskOverview from "@/components/admin/DeskOverview";
import ManagerHome from "@/components/admin/ManagerHome";
import { asNumber, asPeriod } from "@/lib/manager";
import { api, secureCookies, type Me } from "@/lib/zirp";

export const dynamic = "force-dynamic";

/** The Manager view for everyone who may see it, else the desk's overview. */
export default async function Overview({ searchParams }: { searchParams: Promise<{ period?: string; site?: string }> }) {
  const me = await api<Me>("/auth/me", { auth: true });
  const may = (...wanted: string[]) => me.permissions.some((p) => p === "*" || wanted.includes(p));
  const manager = may("manager.view");
  if (!manager && !may("dashboard.view", "cameras.view")) redirect("/admin/reports");
  const { period, site } = await searchParams;
  const host = ((await headers()).get("host") || "").replace(/:\d+$/, "");
  const openCookie = !["localhost", "127.0.0.1", "[::1]"].includes(host) && !(await secureCookies());
  return (
    <>
      {openCookie && (
        <div role="alert" className="mb-5 rounded-2xl bg-amber-50 p-4 text-sm text-amber-900">
          <b>Your sign-in here is not encrypted.</b> Someone on the same network could copy it. Serve this portal over https and set
          the site&apos;s public address to https; also remove ZIRP_SECURE_COOKIES=false from the portal&apos;s settings if it is there.
        </div>
      )}
      {manager
        ? <ManagerHome period={asPeriod(period)} site={asNumber(site)} mayAnswerApplications={may("subscribers.view")} />
        : <DeskOverview />}
    </>
  );
}

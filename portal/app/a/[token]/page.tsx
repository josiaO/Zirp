import { ApiError, api, siteName } from "@/lib/zirp";
import { S, day } from "@/lib/subscriptions";

export const dynamic = "force-dynamic";
export const metadata = { title: "Your parking application" };

type Status = {
  reference: string;
  status: string;
  applicant_name: string;
  requested_plan: string;
  approved_plan: string;
  created_at: string | null;
  reviewed_at: string | null;
  review_note: string;
  payment_link_token: string;
};

/* Applicant's own status page (secret link shown after applying). Bilingual, no client code. */
export default async function ApplicationStatus({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  let row: Status | null = null;
  let missing = false;
  try {
    row = await api<Status>(`/api/public/subscription-applications/${encodeURIComponent(token)}`);
  } catch (err) {
    missing = err instanceof ApiError && err.status === 404;
  }
  const en = S.en;
  const sw = S.sw;
  if (!row) {
    return (
      <main className="mx-auto flex min-h-dvh max-w-md flex-col items-center justify-center px-6 text-center">
        <h1 className="text-xl font-bold">{missing ? en.notFoundTitle : "Please try again"}</h1>
        <p className="mt-2 text-sm text-muted">{missing ? en.notFoundText : en.offline}</p>
      </main>
    );
  }
  const tone =
    row.status === "APPROVED" ? "bg-emerald-100 text-emerald-800" : row.status === "DECLINED" ? "bg-rose-100 text-rose-800" : "bg-amber-100 text-amber-800";
  return (
    <main className="mx-auto max-w-md px-4 py-8">
      <div className="card overflow-hidden">
        <div className="bg-gradient-to-br from-brand-600 to-brand-900 px-6 py-6 text-white">
          <div className="text-sm text-white/80">{siteName()}</div>
          <h1 className="text-xl font-extrabold">{en.statusTitle} · {sw.statusTitle}</h1>
        </div>
        <div className="space-y-3 p-6 text-sm">
          <div className="flex items-center justify-between">
            <span className="font-mono font-bold">{row.reference}</span>
            <span className={`pill ${tone}`}>{en.status[row.status] ?? row.status} · {sw.status[row.status] ?? row.status}</span>
          </div>
          <div>{row.applicant_name}</div>
          <div className="text-muted">{row.approved_plan ? `${en.approvedFor} · ${sw.approvedFor}` : en.plan}: <b className="text-slate-800">{row.approved_plan || row.requested_plan}</b></div>
          <div className="text-xs text-muted">{day(row.created_at)}</div>
          {row.review_note && (
            <div className="rounded-xl bg-slate-50 p-3">
              <div className="text-xs text-muted">{en.officeNote} · {sw.officeNote}</div>
              <div>{row.review_note}</div>
            </div>
          )}
          {row.status === "APPROVED" && row.payment_link_token && (
            <a href={`/m/${row.payment_link_token}`} className="btn-primary block text-center">
              {en.payNow} · {sw.payNow}
            </a>
          )}
        </div>
      </div>
    </main>
  );
}

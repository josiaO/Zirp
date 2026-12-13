import ApplyForm from "@/components/ApplyForm";
import { api, siteName } from "@/lib/zirp";
import type { Plan } from "@/lib/subscriptions";

export const dynamic = "force-dynamic";
export const metadata = { title: "Apply for VIP / VVIP / Season parking" };

export default async function ApplyPage({ searchParams }: { searchParams: Promise<{ plan?: string }> }) {
  const { plan } = await searchParams;
  let plans: Plan[] = [];
  try {
    plans = await api<Plan[]>("/api/public/subscription-plans?purpose=apply");
  } catch {
    plans = [];
  }
  return <ApplyForm plans={plans} siteName={siteName()} initialPlanId={Number(plan) || 0} />;
}

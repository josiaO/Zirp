import SubscribeView from "@/components/SubscribeView";
import { ApiError, api, siteName } from "@/lib/zirp";
import { S, type AccountPage } from "@/lib/subscriptions";

export const dynamic = "force-dynamic";
export const metadata = { title: "My parking subscription" };

export default async function SubscriptionPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  let page: AccountPage | null = null;
  let missing = false;
  try {
    page = await api<AccountPage>(`/api/public/subscriptions/${encodeURIComponent(token)}`);
  } catch (err) {
    missing = err instanceof ApiError && err.status === 404;
  }
  if (!page) {
    return (
      <main className="mx-auto flex min-h-dvh max-w-md flex-col items-center justify-center px-6 text-center">
        <img src="/zirp-logo.png" alt="" className="mb-5 h-14 w-14 rounded-2xl bg-white p-2 shadow" />
        <h1 className="text-xl font-bold">{missing ? S.en.notFoundTitle : "Please try again"}</h1>
        <p className="mt-2 text-sm text-muted">
          {missing ? `${S.en.notFoundText} / ${S.sw.notFoundText}` : `${S.en.offline} / ${S.sw.offline}`}
        </p>
      </main>
    );
  }
  return <SubscribeView token={token} initial={page} siteName={siteName()} />;
}

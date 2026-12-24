import Integrations from "@/components/admin/Integrations";
import { Empty, PageTitle } from "@/components/ui";
import { ApiError, api } from "@/lib/zirp";
import type { AlertSettings, Card, Control, Digest, PaymentSettings, PublicAccess } from "@/lib/integrations";

export const dynamic = "force-dynamic";

export default async function IntegrationsPage() {
  try {
    const [{ cards }, payments, control, alerts, access, digest] = await Promise.all([
      api<{ cards: Card[] }>("/settings/integrations", { auth: true }),
      api<PaymentSettings>("/settings/payments", { auth: true }),
      api<Control>("/settings/control", { auth: true }),
      api<AlertSettings>("/settings/alerts", { auth: true }),
      api<PublicAccess>("/settings/public-access", { auth: true }),
      api<Digest>("/settings/digest", { auth: true }),
    ]);
    // Only what this page shows goes to the browser.
    const groups = control.groups.filter((g) => g.id === "email" || g.id === "sms");
    const fields = control.fields.filter((f) => groups.some((g) => g.id === f.group));
    return <Integrations cards={cards} payments={payments} control={{ groups, fields }} alerts={alerts} access={access} digest={digest} />;
  } catch (err) {
    if (!(err instanceof ApiError)) throw err;
    return (
      <>
        <PageTitle title="Integrations" />
        <Empty text={err.status === 403 ? "Your account is not allowed to change settings." : err.message} />
      </>
    );
  }
}

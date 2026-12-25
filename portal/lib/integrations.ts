/** What the Site Service sends for the Integrations page (app/api/{public_access,payment_settings,control_center,alerts,digest}.py). */

export type MoneyBadge = { id: "live" | "test" | "off"; label: string };
export type Card = { id: string; title: string; state: "ready" | "attention" | "off"; text: string; badge?: MoneyBadge };
export type Step = { step: string; done: boolean | null; text: string };

export type PaymentSettings = {
  payments_mobile_provider: string;
  clickpesa_client_id: string;
  clickpesa_api_key_set: boolean;
  clickpesa_checksum_key_set: boolean;
  clickpesa_live_enabled: boolean;
  clickpesa_bank_enabled?: boolean;
  payments_live_provider_confirmed: boolean;
  badge: MoneyBadge;
  reason: string;
  webhook_url: string;
  checklist: Step[];
};

export type Value = string | number | boolean | null;
export type SettingField = {
  name: string; group: string; label: string; help: string; kind: "text" | "bool" | "int" | "float";
  choices: { value: string; label: string }[]; when: [] | [string, Value]; secret: boolean; set: boolean | null; value: Value;
};
export type SettingGroup = {
  id: string; title: string; note: string; test: string; test_to: string;
  presets: { label: string; note: string; values: Record<string, Value> }[];
};
export type Control = { groups: SettingGroup[]; fields: SettingField[] };

export type Recipient = { channel: "sms" | "email" | "webhook"; to: string; name: string; enabled?: boolean };
export type AlertSettings = { enabled: boolean; notify_zero_fee: boolean; notify_failed_commands: boolean; recipients: Recipient[] };

export type Digest = {
  daily: boolean; weekly: boolean; time: string; weekday: number; recipients: Recipient[]; link: string; default_link: string;
  next: { daily: string | null; weekly: string | null }; last: string; problem: string;
};

export type CheckResult = { ok: boolean | null; message: string; rows: { name: string; ok: boolean | null; text: string }[] };
export type PublicAccess = {
  address: string; problem: string; locked: boolean; address_in_file: boolean; callback_url: string; public_paths: string[];
  steps: Step[]; recipes: { id: string; title: string; text: string; copy: string }[]; last_check: CheckResult | null;
};

/** What is wrong with a recipient, or "". The server checks again and has the last word. */
export function recipientFault(row: Recipient): string {
  const to = row.to.trim();
  if (!to) return "Type the address.";
  if (row.channel === "sms") {
    const digits = to.replace(/[^\d]/g, "");
    return digits.length >= 9 && digits.length <= 15 ? "" : "Not a phone number. Write for example +255700000000";
  }
  if (row.channel === "email") return /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(to) ? "" : "Not an e-mail address. Write for example manager@example.com";
  return /^https?:\/\/\S+$/.test(to) ? "" : "Must start with https://";
}

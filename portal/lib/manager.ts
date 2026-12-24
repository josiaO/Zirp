/** What the Manager view endpoints answer (app/api/manager.py), and the links between its pages. */

export type Money = { value: number; label: string };
export type Change = { before: number; percent: number | null };
export type MoneyChange = Change & { label: string };
type Part = Money & { name: string; count: number };
type Named = { name: string; count: number };
type Way = { count: number; owed?: Money; without_amount?: number; estimate?: Money | null };
type Site = { id: number; name: string };

export type Attention = {
  kind: string; text: string; who: string; count: number; since: string | null; age: string | null;
  link: { page: "items"; kind: string } | { page: "site"; site: number | null };
};

export type SiteCard = Site & {
  status: Level; reason: string; reasons: string[]; inside: number; unpaid_inside: number;
  capacity: number | null; full_percent: number | null; stale: string[];
};

export type Level = "good" | "attention" | "down";

export type Summary = {
  period: Period; site: number | null; all_sites: Site[]; generated_at: string; as_of: string; currency: string;
  status: { level: Level; text: string };
  stale: string[];
  attention: Attention[];
  money: {
    today: Money & { yesterday: MoneyChange | null; usual: MoneyChange | null };
    week: Money & { before: MoneyChange | null };
    month: Money & { before: MoneyChange | null };
    period: Money & {
      count: number; before: MoneyChange | null; methods: Part[]; taken_by: Part[]; gates: Part[];
      subscriptions: Money; reversed: Money & { count: number }; failed: number;
    };
    at_risk: Money & { held: (Part & { since: string | null; counted_before: boolean; waiting: Money | null })[] };
    last_close: null | { when_label: string; name: string; counted: Money; expected: Money; difference: Money };
  };
  line: { days: string[]; amounts: number[]; unusual: boolean[] };
  sites: SiteCard[];
  traffic: {
    entries: Change & { value: number };
    exits: Change & { value: number; by_supervisor: number };
    average_stay: Change & { value: number | null; label: string | null };
    gates: { name: string; entries: number; exits: number }[];
    visitors: { kind: string; count: number }[];
    decisions: Record<"opened_automatically" | "opened_by_operator" | "held" | "commands_failed", number>;
  };
  leaks: {
    free: Way; manual: Way; unpaid: Way; typical_fee: Money | null; estimate_note: string;
    by_person: Named[]; by_reason: Named[]; by_way: Named[];
    by_gate: { name: string; free: number; manual: number; unpaid: number }[];
    by_hour: { free: number[]; manual: number[]; unpaid: number[] };
    plate_reading: { name: string; reads: number; corrected: number; percent: number }[];
    ticket_exits: Named[];
  };
  subscriptions: Record<"active" | "new" | "ending" | "ended", number>;
  help: Record<string, string>;
};

export type Trends = {
  days: number; site: number | null; all_sites: Site[]; as_of: string; currency: string;
  labels: string[]; money: number[]; unusual: boolean[]; entries: number[];
  average_stay: (number | null)[]; money_per_entry: (number | null)[];
  week: { money: Money & { before: MoneyChange | null }; entries: Change & { value: number } };
  month: { money: Money & { before: MoneyChange | null }; entries: Change & { value: number } };
  busy: {
    hours: number[]; peak_hour: number | null; weekdays: { name: string; entries: number }[]; peak_day: string | null;
    inside_by_hour: number[]; capacity: number | null; usually_full_hours: number[] | null;
  };
  visitors: { kind: string; count: number }[];
  subscriptions: { income: Money } & Record<"active" | "new" | "ending" | "ended", number>;
  help: Record<string, string>;
};

export type ItemRow = {
  id: number; when_label: string; what: string; gate: string | null; who: string | null; state: string | null;
  amount: number | null; amount_label: string | null; owed?: number; owed_label?: string; stay_label?: string;
  visitor?: string; method?: string; cars?: number; from_label?: string | null; until_label?: string | null;
};

export type Items = {
  kind: string; title: string; explain: string; period: Period; by_period: boolean; site: number | null;
  total: number; page: number; pages: number; rows: ItemRow[];
};

/** One item, with what a list never shows. */
export type Item = ItemRow & {
  kind: string; title: string; plate: string | null; photo: string | null;
  visit?: ItemRow; entry_label?: string; exit_label?: string | null;
  reason?: string; note?: string | null; read_as?: string | null; reference?: string;
  openings?: { when_label: string; gate: string | null; who: string | null; reason: string }[];
};

export const PERIODS = { today: "Today", "7d": "7 days", "30d": "30 days", week: "This week", month: "This month" } as const;
export type Period = keyof typeof PERIODS;

/** From the address bar, so it may be anything. */
export const asPeriod = (value: string | undefined): Period => (value && Object.hasOwn(PERIODS, value) ? (value as Period) : "today");
export const asNumber = (value: string | undefined): string => (/^[1-9]\d{0,9}$/.test(value || "") ? value! : "");

/** A query string without what is empty or the default. */
export function query(values: Record<string, string | number | null | undefined>): string {
  const found = Object.entries(values).filter(([key, value]) => value && !(key === "period" && value === "today") && !(key === "page" && String(value) === "1"));
  return found.length ? `?${new URLSearchParams(found.map(([key, value]) => [key, String(value)]))}` : "";
}

/** "VIP" stays as it is; "SUBSCRIBER" becomes "Subscriber". */
export const visitor = (kind: string) => (/^V+IP$/.test(kind) ? kind : `${kind.slice(0, 1).toUpperCase()}${kind.slice(1).toLowerCase().replaceAll("_", " ")}`);

export const listOf = (kind: string, period?: string, site?: number | null) => `/admin/details${query({ kind, period, site })}`;

/** "2026-12-24" as "24 Dec". A day, not a moment: no time zone may move it. */
export const day = (iso: string) => new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-GB", { timeZone: "UTC", day: "numeric", month: "short" });
export const longDay = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-GB", { timeZone: "UTC", weekday: "long", day: "numeric", month: "short" });
export const hour = (number: number) => `${String(number).padStart(2, "0")}:00`;

export const stay = (seconds: number | null) =>
  seconds === null ? "No exits" : `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`;

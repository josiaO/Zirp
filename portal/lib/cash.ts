import type { Money } from "./manager";

/** GET /cash-closes (app/services/cash_close.py). */
export type Close = {
  id: number; who: string; name: string; site: string | null; status: "approved" | "waiting" | "corrected"; counts: boolean; corrects: number | null;
  since_label: string | null; until_label: string; payments: number; expected: Money; counted: Money; difference: Money; change_due: Money; note: string;
  counted_by: string; counted_label: string; approved_by: string; approved_label: string | null;
  may_approve: boolean; may_correct: boolean; refusal: string | null;
};
export type Uncounted = {
  who: string; name: string; own: boolean; site_id: number; site: string | null; payments: number; since_label: string; counted_before: boolean; expected: Money | null;
};
export type DayReport = {
  day: string; today: string; currency: string; all: boolean; uncounted: Uncounted[]; closes: Close[]; waiting: Close[];
  totals: { closes: number; expected: Money; counted: Money; difference: Money; to_approve: number };
};

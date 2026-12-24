/** GET /reports/options and the two site reports (app/services/reports_desk.py, site_reports.py). */
export type ReportOptions = {
  today: string;
  sites: { id: number; name: string }[];
  gates: { id: number; name: string; site: number | null }[];
  people: { key: string; name: string }[];
  methods: string[];
  site_reports: boolean;
};

export type SiteReport = {
  id: string; title: string; site: string; period: string; made: string; currency: string;
  sections: { title: string; note: string; columns: { label: string; number: boolean }[]; rows: string[][]; total: string[] | null }[];
};

export const SITE_REPORTS = {
  "daily-close": { title: "Daily close report", field: "day", input: "date", label: "Day", text: "Money, cash counts, cars and gates of one day." },
  monthly: { title: "Monthly report", field: "month", input: "month", label: "Month", text: "The same for a month, day by day, with subscriptions." },
} as const;
export type SiteReportKind = keyof typeof SITE_REPORTS;

export const DAY = /^20\d\d-[01]\d-[0-3]\d$/;

export const LISTS = {
  overview: "Overview", payments: "Payments", outstanding: "Cars still inside or owing", daily: "Takings by day", operators: "Cash by operator",
  accuracy: "Plate reading accuracy", exceptions: "Manual actions and corrections", seasons: "Season tickets",
};

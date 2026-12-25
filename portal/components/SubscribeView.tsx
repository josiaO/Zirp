"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { money, normaliseTzPhone, prettyPhone } from "@/lib/format";
import { STRINGS } from "@/lib/i18n";
import { S, day, discountText, initialLang, unitWord, type AccountPage, type Lang, type Quote } from "@/lib/subscriptions";

/*
 * Private subscription page (/m/<token>) for an approved account. The customer
 * chooses a plan, a length and how many of their cars may be inside together;
 * the server prices every change (the page never computes a price itself) and
 * collects with a mobile-money prompt. The page polls until the payment is
 * verified server-side.
 */

type Flow = "idle" | "sending" | "waiting" | "paid" | "failed";

export default function SubscribeView({ token, initial, siteName }: { token: string; initial: AccountPage; siteName: string }) {
  const [lang, setLang] = useState<Lang>("en");
  const t = S[lang];
  const [page, setPage] = useState<AccountPage>(initial);
  const account = page.account;
  const carCount = Math.max(1, account.cars.length);
  const startPlan = page.plans.find((p) => p.id === account.approved_plan_id) ?? page.plans[0];
  const [planId, setPlanId] = useState<number>(startPlan?.id ?? 0);
  const plan = page.plans.find((p) => p.id === planId) ?? page.plans[0];
  const [units, setUnits] = useState<number>(plan?.min_units ?? 1);
  const [cars, setCars] = useState<number>(Math.min(carCount, Math.max(1, account.paid_seats || 1)));
  const [quote, setQuote] = useState<Quote | null>(null);
  const [quoteError, setQuoteError] = useState("");
  const [phone, setPhone] = useState("");
  const [flow, setFlow] = useState<Flow>("idle");
  const [error, setError] = useState("");
  const [sentTo, setSentTo] = useState("");
  const startedIntent = useRef<number | null>(null);
  const paidUntilBefore = useRef<string | null>(account.paid_until);

  useEffect(() => {
    setLang(initialLang());
    const saved = window.localStorage.getItem("zirp-phone");
    if (saved) setPhone(saved);
  }, []);
  const switchLang = (next: Lang) => {
    setLang(next);
    window.localStorage.setItem("zirp-lang", next);
  };

  // Keep the length inside the chosen plan's limits.
  useEffect(() => {
    if (!plan) return;
    setUnits((u) => Math.min(plan.max_units, Math.max(plan.min_units, u)));
  }, [plan]);

  // Server-side price for every change (debounced).
  useEffect(() => {
    if (!plan) return;
    const id = window.setTimeout(async () => {
      try {
        const q = new URLSearchParams({ plan_id: String(plan.id), units: String(units), cars: String(cars) });
        const res = await fetch(`/api/public/subscriptions/${encodeURIComponent(token)}/quote?${q}`, { cache: "no-store" });
        const body = await res.json().catch(() => ({}));
        if (!res.ok) {
          setQuote(null);
          setQuoteError(typeof body.detail === "string" ? body.detail : t.offline);
          return;
        }
        setQuote(body as Quote);
        setQuoteError("");
      } catch {
        setQuoteError(t.offline);
      }
    }, 200);
    return () => window.clearTimeout(id);
  }, [plan, units, cars, token, t.offline]);

  const refresh = useCallback(async () => {
    try {
      const res = await fetch(`/api/public/subscriptions/${encodeURIComponent(token)}`, { cache: "no-store" });
      if (!res.ok) return;
      const next = (await res.json()) as AccountPage;
      setPage(next);
      if (startedIntent.current !== null && next.intent?.id === startedIntent.current) {
        const status = next.intent.status;
        if (status === "SUCCEEDED" || next.account.paid_until !== paidUntilBefore.current) setFlow("paid");
        else if (["FAILED", "EXPIRED", "BLOCKED", "MISMATCH"].includes(status)) setFlow("failed");
      }
    } catch {
      /* keep polling */
    }
  }, [token]);

  useEffect(() => {
    if (flow !== "waiting") return;
    const id = window.setInterval(refresh, 2500);
    return () => window.clearInterval(id);
  }, [flow, refresh]);

  const normalised = useMemo(() => normaliseTzPhone(phone), [phone]);
  const testMode = page.payment_mode === "MOCK";

  async function pay(e: React.FormEvent) {
    e.preventDefault();
    if (!plan || !quote) return;
    if (!normalised) return setError(t.phoneInvalid);
    setError("");
    setFlow("sending");
    window.localStorage.setItem("zirp-phone", phone);
    paidUntilBefore.current = page.account.paid_until;
    try {
      const res = await fetch(`/api/public/subscriptions/${encodeURIComponent(token)}/pay`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ plan_id: plan.id, units, cars, phone: normalised }),
      });
      const body = await res.json().catch(() => ({}));
      if (res.status === 429) {
        setFlow("idle");
        return setError(t.tooMany.replace("{s}", String(body.retry_after_seconds ?? 60)));
      }
      if (!res.ok || body.ok === false) {
        setFlow("idle");
        return setError(typeof body.detail === "string" ? body.detail : body.error || t.offline);
      }
      startedIntent.current = body.intent?.id ?? null;
      setSentTo(prettyPhone(phone));
      setFlow("waiting");
    } catch {
      setFlow("idle");
      setError(t.offline);
    }
  }

  const stepper = (value: number, set: (n: number) => void, min: number, max: number, label: string) => (
    <div className="flex items-center gap-3">
      <button type="button" className="btn-ghost h-11 w-11 shrink-0 text-xl" onClick={() => set(Math.max(min, value - 1))} disabled={value <= min} aria-label="−">−</button>
      <div className="min-w-0 flex-1 text-center">
        <div className="text-2xl font-extrabold">{value}</div>
        <div className="text-xs text-muted">{label}</div>
      </div>
      <button type="button" className="btn-ghost h-11 w-11 shrink-0 text-xl" onClick={() => set(Math.min(max, value + 1))} disabled={value >= max} aria-label="+">+</button>
    </div>
  );

  return (
    <div className="min-h-dvh">
      <header className="sticky top-0 z-10 bg-navy text-white shadow">
        <div className="mx-auto flex h-12 max-w-md items-center justify-between px-4">
          <div className="flex min-w-0 items-center gap-2">
            <img src="/zirp-logo.png" alt="" className="h-7 w-7 rounded-md bg-white/95 object-contain p-0.5" />
            <span className="truncate text-[15px] font-extrabold tracking-tight">{siteName}</span>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {testMode && <span className="rounded bg-amber-400 px-1.5 py-0.5 text-[10px] font-extrabold text-navy" title={t.testMode}>TEST</span>}
            <div className="flex rounded-full bg-white/10 p-0.5 text-[10px] font-bold">
              {(["en", "sw"] as Lang[]).map((code) => (
                <button key={code} type="button" onClick={() => switchLang(code)}
                  className={`rounded-full px-2 py-0.5 ${lang === code ? "bg-white text-navy" : "text-white/70"}`}>
                  {code.toUpperCase()}
                </button>
              ))}
            </div>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-md space-y-4 px-4 py-5">
        <section className="card p-4">
          <div className="eyebrow">{t.myParking}</div>
          <h1 className="text-xl font-extrabold tracking-tight">{account.name}</h1>
          <div className="mt-3 grid grid-cols-2 gap-3 text-sm">
            <div>
              <div className="text-xs text-muted">{t.paidUntil}</div>
              <div className={`font-bold ${account.paid_until ? "text-emerald-700" : "text-amber-700"}`}>
                {account.paid_until ? day(account.paid_until) : t.notPaid}
              </div>
            </div>
            <div>
              <div className="text-xs text-muted">{t.cars}</div>
              <div className="font-mono text-xs font-semibold">{account.cars.join(" · ") || "—"}</div>
            </div>
          </div>
          {account.active && (
            <p className="mt-2 text-xs text-muted">{account.active.plan_name}: {account.paid_seats} {t.insideAtOnce}</p>
          )}
          {account.upcoming.length > 0 && (
            <p className="mt-1 text-xs text-muted">{t.upcoming}: {account.upcoming.map((u) => `${u.plan_name} ${day(u.starts_at)}–${day(u.ends_at)}`).join(", ")}</p>
          )}
        </section>

        {flow === "paid" ? (
          <section className="card p-6 text-center">
            <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-emerald-100 text-2xl text-emerald-700">✓</div>
            <h2 className="text-lg font-extrabold">{t.paid}</h2>
            <p className="mt-1 text-sm">{t.paidUntil}: <b>{day(page.account.paid_until)}</b></p>
          </section>
        ) : page.plans.length === 0 || !plan ? (
          <p className="card p-6 text-center text-sm text-muted">{t.noPlans}</p>
        ) : (
          <form onSubmit={pay} className="space-y-4">
            <section className="card space-y-2 p-4">
              <div className="text-sm font-semibold">{t.choosePlan}</div>
              {page.plans.map((p) => (
                <label key={p.id} className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 ${planId === p.id ? "border-brand-600 bg-brand-50" : "border-slate-200"}`}>
                  <input type="radio" name="plan" className="mt-1" checked={planId === p.id} onChange={() => setPlanId(p.id)} disabled={flow !== "idle" && flow !== "failed"} />
                  <span className="min-w-0">
                    <span className="block font-bold">
                      {p.name}
                      {p.id === account.approved_plan_id && <span className="pill ml-2 bg-emerald-100 text-emerald-800">{t.approvedFor}</span>}
                    </span>
                    <span className="block text-sm text-slate-700">{money(p.price_per_unit, p.currency)} {t.perCarPer} {unitWord(p, 1, lang)}</span>
                    {p.description && <span className="block text-xs text-muted">{p.description}</span>}
                  </span>
                </label>
              ))}
              {account.approved_plan_id && planId !== account.approved_plan_id && (
                <p className="rounded-xl bg-amber-50 p-2 text-xs text-amber-800">{t.otherPlanNote}</p>
              )}
            </section>

            <section className="card space-y-4 p-4">
              <div>
                <div className="mb-2 text-sm font-semibold">{t.howLong}</div>
                {stepper(units, setUnits, plan.min_units, plan.max_units, unitWord(plan, units, lang))}
                {plan.length_discounts.length > 0 && (
                  <p className="mt-2 text-center text-xs text-emerald-700">{discountText(plan.length_discounts, unitWord(plan, 2, lang))}</p>
                )}
              </div>
              {carCount > 1 && (
                <div>
                  <div className="mb-2 text-sm font-semibold">{t.howManyCars}</div>
                  {stepper(cars, setCars, 1, carCount, cars >= carCount ? t.allCars : cars === 1 ? t.oneCar : t.cars)}
                  {plan.car_discounts.length > 0 && (
                    <p className="mt-2 text-center text-xs text-emerald-700">{discountText(plan.car_discounts, t.cars.toLowerCase())}</p>
                  )}
                </div>
              )}
            </section>

            <section className="card p-4">
              {quoteError ? (
                <p className="text-sm text-rose-700">{quoteError}</p>
              ) : quote ? (
                <div className="space-y-1 text-sm">
                  <div className="flex justify-between"><span>{t.price}</span><span>{money(quote.subtotal, quote.currency)}</span></div>
                  {quote.length_discount > 0 && (
                    <div className="flex justify-between text-emerald-700"><span>{quote.length_percent}% {t.discount}</span><span>−{money(quote.length_discount, quote.currency)}</span></div>
                  )}
                  {quote.car_discount > 0 && (
                    <div className="flex justify-between text-emerald-700"><span>{quote.car_percent}% {t.discount}</span><span>−{money(quote.car_discount, quote.currency)}</span></div>
                  )}
                  <div className="flex justify-between border-t pt-2 text-lg font-extrabold"><span>{t.total}</span><span>{money(quote.total, quote.currency)}</span></div>
                  {quote.starts_at && <p className="text-xs text-muted">{t.covers}: {day(quote.starts_at)} – {day(quote.ends_at)}</p>}
                </div>
              ) : (
                <p className="text-sm text-muted">…</p>
              )}
            </section>

            <section className="card space-y-3 p-4">
              <p role="note" className="rounded-xl border-2 border-red-600 bg-red-50 px-3 py-2 text-[13px] font-extrabold leading-snug text-red-700">⚠ {STRINGS[lang].pinWarning}</p>
              {testMode && <p className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-1.5 text-xs font-bold text-amber-800">{STRINGS[lang].testBanner}</p>}
              <div className="text-sm font-semibold">{t.payWith}</div>
              <input className="input" value={phone} onChange={(e) => setPhone(e.target.value)} inputMode="tel" placeholder="0712 345 678"
                autoComplete="tel" disabled={flow === "sending" || flow === "waiting"} />
              {flow === "waiting" && <p className="rounded-xl bg-brand-50 p-3 text-sm text-brand-700">{t.waiting} ({sentTo})</p>}
              {flow === "failed" && <p className="rounded-xl bg-rose-50 p-3 text-sm text-rose-700">{t.failed}</p>}
              {error && <p className="rounded-xl bg-rose-50 p-3 text-sm text-rose-700">{error}</p>}
              <button className="btn-primary w-full" disabled={!quote || flow === "sending" || flow === "waiting"}>
                {t.pay} {quote ? money(quote.total, quote.currency) : ""}
              </button>
              {testMode && <p className="text-center text-xs text-amber-700">{t.testMode}</p>}
            </section>
          </form>
        )}
      </main>
    </div>
  );
}

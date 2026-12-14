"use client";

import { useEffect, useState } from "react";
import { money, normaliseTzPhone } from "@/lib/format";
import { S, discountText, tier, type Lang, type Plan, initialLang, unitWord } from "@/lib/subscriptions";

/*
 * Public application for VIP / VVIP / Season parking. Nothing is bought here:
 * the parking office reviews the application; once approved, the applicant
 * pays on a private link. Owning a business inside is asked, never required.
 */

const TIER_CARD = {
  vvip: { on: "border-navy ring-2 ring-gold/60 bg-gradient-to-br from-navy to-navy-700 text-white", off: "border-navy/20 bg-gradient-to-br from-navy to-navy-700 text-white/90 hover:ring-2 hover:ring-gold/40", badge: "bg-gold text-white", sub: "text-white/70" },
  vip: { on: "border-gold ring-2 ring-gold/50 bg-gold-50", off: "border-gold/30 bg-gold-50/60 hover:border-gold/60", badge: "bg-gold text-white", sub: "text-slate-600" },
  std: { on: "border-brand-500 ring-2 ring-brand-500/30 bg-brand-50", off: "border-line bg-white hover:border-brand-500/40", badge: "bg-brand-600 text-white", sub: "text-slate-600" },
};

export default function ApplyForm({ plans, siteName, initialPlanId = 0 }: { plans: Plan[]; siteName: string; initialPlanId?: number }) {
  const [lang, setLang] = useState<Lang>("en");
  const t = S[lang];
  // 0 = not sure: the office picks the plan when approving.
  const [planId, setPlanId] = useState<number>(plans.some((p) => p.id === initialPlanId) ? initialPlanId : 0);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [type, setType] = useState<"PERSONAL" | "COMPANY">("PERSONAL");
  const [company, setCompany] = useState("");
  const [hasBusiness, setHasBusiness] = useState<boolean | null>(null);
  const [businessName, setBusinessName] = useState("");
  const [businessLocation, setBusinessLocation] = useState("");
  const [plates, setPlates] = useState<string[]>([""]);
  const [reason, setReason] = useState("");
  const [website, setWebsite] = useState("");   // honeypot, hidden from people
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sent, setSent] = useState<{ reference: string; status_token: string } | null>(null);
  const [origin, setOrigin] = useState("");

  useEffect(() => {
    setLang(initialLang());
    setOrigin(window.location.origin);
  }, []);
  const switchLang = (next: Lang) => {
    setLang(next);
    window.localStorage.setItem("zirp-lang", next);
  };

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const normalised = normaliseTzPhone(phone);
    if (!normalised) return setError(t.phoneInvalid);
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/public/subscription-applications", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          applicant_name: name, phone: normalised, email, applicant_type: type, company_name: company,
          has_business_inside: hasBusiness === true, business_name: businessName, business_location: businessLocation,
          requested_plan_id: planId || null, plates: plates.map((p) => p.trim()).filter(Boolean), reason, website,
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (res.status === 429) return setError(t.tooMany.replace("{s}", "600"));
      if (!res.ok) return setError(typeof body.detail === "string" ? body.detail : t.offline);
      setSent(body);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch {
      setError(t.offline);
    } finally {
      setBusy(false);
    }
  }

  const header = (
    <header className="sticky top-0 z-20 bg-navy/95 text-white backdrop-blur">
      <div className="mx-auto flex h-14 max-w-xl items-center justify-between px-4">
        <a href="/" className="flex min-w-0 items-center gap-2.5">
          <img src="/zirp-logo.png" alt="" className="h-8 w-8 rounded-lg bg-white/95 object-contain p-0.5" />
          <span className="truncate text-[15px] font-extrabold tracking-tight">{siteName}</span>
        </a>
        <div className="flex rounded-full bg-white/10 p-0.5 text-[11px] font-bold">
          {(["en", "sw"] as Lang[]).map((code) => (
            <button key={code} type="button" onClick={() => switchLang(code)}
              className={`rounded-full px-2.5 py-1 transition ${lang === code ? "bg-white text-navy" : "text-white/70 hover:text-white"}`}>
              {code.toUpperCase()}
            </button>
          ))}
        </div>
      </div>
    </header>
  );

  if (sent) {
    const link = `${origin}/a/${sent.status_token}`;
    return (
      <div className="min-h-dvh">
        {header}
        <main className="rise mx-auto max-w-xl space-y-4 px-4 py-8">
          <div className="card text-center">
            <div className="hero-glow px-6 pb-8 pt-10 text-white">
              <div className="mx-auto mb-4 grid h-16 w-16 place-items-center rounded-full bg-white/15 ring-8 ring-white/5">
                <svg viewBox="0 0 24 24" className="h-8 w-8" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
              </div>
              <h1 className="text-2xl font-extrabold">{t.sentTitle}</h1>
              <p className="mt-2 text-sm text-white/75">{t.reference}</p>
              <p className="mt-1 inline-block rounded-lg bg-white/10 px-3 py-1 font-mono text-lg font-bold tracking-widest">{sent.reference}</p>
            </div>
            <div className="space-y-3 p-6">
              <p className="text-sm text-slate-700">{t.sentText}</p>
              <a href={`/a/${sent.status_token}`} className="block break-all rounded-xl border border-line bg-surface px-3 py-2.5 font-mono text-xs text-brand-600">{link}</a>
              <a href={`/a/${sent.status_token}`} className="btn-primary">{t.statusTitle} →</a>
            </div>
          </div>
          <NextSteps title={t.whatNext} steps={t.nextSteps} />
        </main>
      </div>
    );
  }

  return (
    <div className="min-h-dvh pb-10">
      {header}
      <section className="hero-glow text-white">
        <div className="mx-auto max-w-xl px-5 pb-16 pt-8">
          <span className="inline-flex items-center gap-1.5 rounded-full bg-white/10 px-3 py-1 text-[11px] font-bold uppercase tracking-[.14em] text-gold-100">
            <span className="h-1.5 w-1.5 rounded-full bg-gold" /> {t.heroTag}
          </span>
          <h1 className="mt-3 text-[26px] font-extrabold leading-tight tracking-tight">{t.heroTitle}</h1>
          <p className="mt-2 text-sm text-white/75">{t.applyIntro}</p>
          <ul className="mt-5 grid gap-2 text-sm">
            {t.benefits.map((b) => (
              <li key={b} className="flex items-center gap-2.5">
                <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-gold/90 text-[11px] text-white">✓</span>
                <span className="text-white/90">{b}</span>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <main className="mx-auto -mt-10 max-w-xl px-4">
        <form onSubmit={submit} className="space-y-4">
          <Step n={1} title={t.stepPlan}>
            <div className="grid gap-2.5">
              {plans.map((p) => {
                const look = TIER_CARD[tier(p.name)];
                const on = planId === p.id;
                return (
                  <label key={p.id} className={`relative flex cursor-pointer items-center gap-3 rounded-2xl border p-4 transition ${on ? look.on : look.off}`}>
                    <input type="radio" name="plan" className="sr-only" checked={on} onChange={() => setPlanId(p.id)} />
                    <span className={`grid h-5 w-5 shrink-0 place-items-center rounded-full border-2 ${on ? "border-current" : "border-current/30"}`}>
                      {on && <span className="h-2.5 w-2.5 rounded-full bg-current" />}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-2">
                        <span className={`rounded-md px-2 py-0.5 text-[11px] font-extrabold uppercase tracking-wider ${look.badge}`}>{p.name}</span>
                        {p.online === false && <span className={`text-[11px] ${look.sub}`}>{t.deskOnly}</span>}
                      </span>
                      {p.description && <span className={`mt-1 block text-sm ${look.sub}`}>{p.description}</span>}
                      {p.length_discounts.length > 0 && (
                        <span className={`mt-1 block text-xs font-semibold ${tier(p.name) === "vvip" ? "text-gold-100" : "text-ok"}`}>
                          {discountText(p.length_discounts, unitWord(p, 2, lang))}
                        </span>
                      )}
                    </span>
                    <span className="shrink-0 text-right">
                      <span className="block text-lg font-extrabold leading-none">{money(p.price_per_unit, p.currency)}</span>
                      <span className={`mt-1 block text-[11px] ${look.sub}`}>{t.perCarPer} {unitWord(p, 1, lang)}</span>
                    </span>
                  </label>
                );
              })}
              <label className={`flex cursor-pointer items-center gap-3 rounded-2xl border border-dashed p-4 transition ${planId === 0 ? "border-brand-500 bg-brand-50" : "border-line bg-white hover:bg-brand-50/50"}`}>
                <input type="radio" name="plan" className="sr-only" checked={planId === 0} onChange={() => setPlanId(0)} />
                <span className={`grid h-5 w-5 shrink-0 place-items-center rounded-full border-2 ${planId === 0 ? "border-brand-600" : "border-slate-300"}`}>
                  {planId === 0 && <span className="h-2.5 w-2.5 rounded-full bg-brand-600" />}
                </span>
                <span>
                  <span className="block font-bold">{t.notSure}</span>
                  <span className="block text-sm text-muted">{t.notSureNote}</span>
                </span>
              </label>
            </div>
          </Step>

          <Step n={2} title={t.stepYou}>
            <div className="flex gap-2">
              <button type="button" className={`choice ${type === "PERSONAL" ? "choice-on" : "choice-off"}`} onClick={() => setType("PERSONAL")}>👤 {t.personal}</button>
              <button type="button" className={`choice ${type === "COMPANY" ? "choice-on" : "choice-off"}`} onClick={() => setType("COMPANY")}>🏢 {t.company}</button>
            </div>
            {type === "COMPANY" && (
              <Field label={t.companyName}>
                <input className="input" value={company} onChange={(e) => setCompany(e.target.value)} required maxLength={160} autoComplete="organization" />
              </Field>
            )}
            <Field label={t.name}>
              <input className="input" value={name} onChange={(e) => setName(e.target.value)} required minLength={3} maxLength={160} autoComplete="name" />
            </Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={t.phone}>
                <input className="input" value={phone} onChange={(e) => setPhone(e.target.value)} required inputMode="tel" placeholder="0712 345 678" autoComplete="tel" />
              </Field>
              <Field label={t.email}>
                <input className="input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} maxLength={160} autoComplete="email" />
              </Field>
            </div>
            <div className="rounded-2xl bg-surface p-3.5">
              <div className="text-sm font-semibold">{t.business}</div>
              <div className="mt-2 flex gap-2">
                <button type="button" className={`choice ${hasBusiness === true ? "choice-on" : "choice-off"}`} onClick={() => setHasBusiness(true)}>{t.yes}</button>
                <button type="button" className={`choice ${hasBusiness === false ? "choice-on" : "choice-off"}`} onClick={() => setHasBusiness(false)}>{t.no}</button>
              </div>
              <p className="mt-2 text-xs text-muted">{t.businessNote}</p>
              {hasBusiness && (
                <div className="rise mt-3 grid gap-3 sm:grid-cols-2">
                  <Field label={t.businessName}>
                    <input className="input" value={businessName} onChange={(e) => setBusinessName(e.target.value)} required maxLength={160} />
                  </Field>
                  <Field label={t.businessLocation}>
                    <input className="input" value={businessLocation} onChange={(e) => setBusinessLocation(e.target.value)} maxLength={80} />
                  </Field>
                </div>
              )}
            </div>
          </Step>

          <Step n={3} title={t.stepCars} hint={t.plates}>
            <div className="space-y-2">
              {plates.map((plate, i) => (
                <div key={i} className="flex items-center gap-2">
                  <div className="relative flex-1">
                    <span className="pointer-events-none absolute inset-y-0 left-3 grid place-items-center text-lg">🚗</span>
                    <input className="input font-mono text-base font-bold uppercase tracking-[.15em]" style={{ paddingLeft: "2.75rem" }} value={plate} maxLength={12} placeholder="T 123 ABC"
                      required={i === 0} aria-label={`${t.stepCars} ${i + 1}`}
                      onChange={(e) => setPlates(plates.map((p, j) => (j === i ? e.target.value.toUpperCase() : p)))} />
                  </div>
                  {plates.length > 1 && (
                    <button type="button" className="grid h-11 w-11 shrink-0 place-items-center rounded-xl border border-line bg-white text-slate-500 transition hover:bg-rose-50 hover:text-rose-600"
                      aria-label={t.removeCar} onClick={() => setPlates(plates.filter((_, j) => j !== i))}>✕</button>
                  )}
                </div>
              ))}
            </div>
            {plates.length < 20 && (
              <button type="button" className="w-full rounded-xl border border-dashed border-brand-500/40 py-2.5 text-sm font-semibold text-brand-600 transition hover:bg-brand-50"
                onClick={() => setPlates([...plates, ""])}>+ {t.addCar}</button>
            )}
          </Step>

          <Step n={4} title={t.stepWhy}>
            <textarea className="input min-h-28" value={reason} onChange={(e) => setReason(e.target.value)} required minLength={10} maxLength={2000}
              placeholder={t.reasonHint} aria-label={t.reason} />
          </Step>

          <input tabIndex={-1} autoComplete="off" aria-hidden="true" className="hidden" value={website} onChange={(e) => setWebsite(e.target.value)} name="website" />
          {error && <p className="rise rounded-2xl border border-rose-200 bg-rose-50 p-3.5 text-sm font-medium text-rose-700">{error}</p>}
          <button className="btn-primary py-4 text-base shadow-[0_10px_24px_rgba(11,30,67,.25)]" disabled={busy}>{busy ? t.sending : `${t.submit} →`}</button>
          <p className="text-center text-xs text-muted">🔒 {t.privacy}</p>
          <NextSteps title={t.whatNext} steps={t.nextSteps} />
        </form>
      </main>
    </div>
  );
}

function Step({ n, title, hint, children }: { n: number; title: string; hint?: string; children: React.ReactNode }) {
  return (
    <section className="card rise p-5">
      <div className="mb-4 flex items-center gap-3">
        <span className="step-dot">{n}</span>
        <div>
          <h2 className="text-base font-extrabold tracking-tight">{title}</h2>
          {hint && <p className="text-xs text-muted">{hint}</p>}
        </div>
      </div>
      <div className="space-y-3">{children}</div>
    </section>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-[13px] font-semibold text-slate-700">{label}</span>
      {children}
    </label>
  );
}

function NextSteps({ title, steps }: { title: string; steps: string[] }) {
  return (
    <section className="rounded-2xl border border-line bg-white/60 p-5">
      <h3 className="text-xs font-extrabold uppercase tracking-[.14em] text-muted">{title}</h3>
      <ol className="mt-3 space-y-3">
        {steps.map((s, i) => (
          <li key={s} className="flex items-start gap-3 text-sm">
            <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-brand-100 text-xs font-bold text-brand-700">{i + 1}</span>
            <span className="pt-0.5 text-slate-700">{s}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

"use client";

import { useState } from "react";
import { normaliseTzPhone } from "@/lib/format";

/*
 * "I already have an account": the links are texted to the phone number the
 * account or application was made with. The answer is the same whether or not
 * the number has an account, so nobody can probe who parks here.
 */
export default function AccountLinks() {
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState("");

  async function send(e: React.FormEvent) {
    e.preventDefault();
    const normalised = normaliseTzPhone(phone);
    if (!normalised) return setError("Enter a mobile number, e.g. 0712 345 678 · Weka namba ya simu");
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/public/subscription-links", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ phone: normalised }),
      });
      if (res.status === 429) return setError("Too many attempts. Try again later · Jaribu tena baadaye");
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        return setError(typeof body.detail === "string" ? body.detail : "Please try again · Jaribu tena");
      }
      setDone(true);
    } catch {
      setError("Cannot reach the parking server · Imeshindwa kufikia seva");
    } finally {
      setBusy(false);
    }
  }

  if (done) {
    return (
      <p className="rounded-xl bg-emerald-50 p-3 text-sm text-emerald-800">
        If this number has an account or application, we have sent its link by SMS.
        <span className="block text-xs">Kama namba hii ina akaunti au ombi, tumetuma kiungo kwa SMS.</span>
      </p>
    );
  }
  return (
    <form onSubmit={send} className="space-y-2">
      <label htmlFor="links-phone" className="text-sm font-medium text-slate-700">
        Already applied? Get your link by SMS · Umeshaomba? Pata kiungo kwa SMS
      </label>
      <div className="flex gap-2">
        <input id="links-phone" className="input" value={phone} onChange={(e) => setPhone(e.target.value)}
          inputMode="tel" placeholder="0712 345 678" autoComplete="tel" required />
        <button className="btn-ghost shrink-0" disabled={busy}>{busy ? "…" : "Send · Tuma"}</button>
      </div>
      {error && <p className="text-xs text-red-600">{error}</p>}
    </form>
  );
}

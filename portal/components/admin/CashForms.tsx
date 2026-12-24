"use client";

import { useActionState } from "react";
import { approveCash, correctCash, countCash, type CashState } from "@/app/admin/cash-actions";

const label = "block text-xs font-semibold text-slate-600";

function Message({ state }: { state: CashState }) {
  const text = state.error || state.ok;
  return <p role="status" className={text ? `text-sm font-medium ${state.error ? "text-rose-600" : "text-emerald-700"}` : "sr-only"}>{text}</p>;
}

function Amount() {
  return <label className={label}>Counted amount<input name="amount" className="input mt-1" inputMode="decimal" autoComplete="off" required placeholder="125,000" /></label>;
}

/** Your own cash, or that of somebody who cannot count it. */
export function CountForm({ who, site }: { who: string; site: number }) {
  const [state, action, pending] = useActionState(countCash, {});
  const own = who === "me";
  return (
    <form action={action} className="grid gap-3 sm:grid-cols-[180px_1fr_auto] sm:items-end">
      <input type="hidden" name="who" value={who} /><input type="hidden" name="site" value={site} />
      <Amount />
      <label className={label}>{own ? "Note (optional)" : "Why you count it"}<input name="note" className="input mt-1" maxLength={400} required={!own} /></label>
      <button className="btn-primary" disabled={pending}>{pending ? "Saving…" : own ? "Save my count" : "Save count"}</button>
      <div className="sm:col-span-3"><Message state={state} /></div>
    </form>
  );
}

export function CloseActions({ id, mayApprove, mayCorrect }: { id: number; mayApprove: boolean; mayCorrect: boolean }) {
  const [approved, approve, approving] = useActionState(approveCash, {});
  const [corrected, correct, correcting] = useActionState(correctCash, {});
  return (
    <div className="mt-3 space-y-2">
      {mayApprove && <form action={approve}><input type="hidden" name="id" value={id} /><button className="btn-primary" disabled={approving}>{approving ? "Saving…" : "Approve"}</button></form>}
      <Message state={approved} />
      {mayCorrect && (
        <details>
          <summary className="cursor-pointer py-1 text-xs font-semibold text-brand-600">Correct this count</summary>
          <form action={correct} className="mt-2 grid gap-3 sm:grid-cols-[180px_1fr_auto] sm:items-end">
            <input type="hidden" name="id" value={id} />
            <Amount />
            <label className={label}>Reason<input name="reason" className="input mt-1" maxLength={400} required /></label>
            <button className="btn-ghost" disabled={correcting}>{correcting ? "Saving…" : "Save correction"}</button>
          </form>
        </details>
      )}
      <Message state={corrected} />
    </div>
  );
}

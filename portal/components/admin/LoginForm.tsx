"use client";

import { useActionState, useEffect, useState } from "react";
import { login, type LoginState } from "@/app/admin/actions";

export default function LoginForm({ secure }: { secure: boolean }) {
  // Only the browser knows how it got here. Over plain http it would drop the
  // cookie without a word, and the sign-in page would just come back.
  const [cannotKeep, setCannotKeep] = useState(false);
  useEffect(() => { setCannotKeep(secure && !window.isSecureContext); }, [secure]);
  const [state, action, pending] = useActionState<LoginState, FormData>(login, {});
  return (
    <main className="flex min-h-dvh items-center justify-center bg-gradient-to-br from-brand-900 via-brand-700 to-brand-500 px-5">
      <form action={action} className="card w-full max-w-sm space-y-4 p-7">
        <div className="flex items-center gap-3">
          <img src="/zirp-logo.png" alt="" className="h-10 w-10 rounded-xl bg-white p-1 shadow" />
          <div>
            <h1 className="text-lg font-bold">Back office</h1>
            <p className="text-xs text-muted">Sign in with your Zirp account</p>
          </div>
        </div>
        <div>
          <label className="text-sm font-medium text-slate-700" htmlFor="username">Username</label>
          <input id="username" name="username" className="input mt-1 py-3 text-base" autoComplete="username" defaultValue={state.username} required />
        </div>
        <div>
          <label className="text-sm font-medium text-slate-700" htmlFor="password">Password</label>
          <input id="password" name="password" type="password" className="input mt-1 py-3 text-base" autoComplete="current-password" required />
        </div>
        {state.codeWanted && (
          <div>
            <label className="text-sm font-medium text-slate-700" htmlFor="code">Code from your phone, or a recovery code</label>
            <input id="code" name="code" className="input mt-1 py-3 text-base" autoComplete="one-time-code" autoFocus />
          </div>
        )}
        {cannotKeep && (
          <p className="rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-900">
            This page was opened without https, so the browser will not keep you signed in. Open it with its https address, or on the
            server itself at http://localhost:{typeof window === "undefined" ? "" : window.location.port || "80"}/admin.
          </p>
        )}
        {state.error && <p className="rounded-xl bg-rose-50 px-3 py-2 text-sm text-rose-700">{state.error}</p>}
        <button className="btn-primary" disabled={pending || cannotKeep}>{pending ? "Signing in…" : "Sign in"}</button>
      </form>
    </main>
  );
}

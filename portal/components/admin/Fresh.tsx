"use client";

import { useLinkStatus } from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useTransition } from "react";

/**
 * "Data as of", with a button to read again. Coming back to a page left open
 * for a minute reads again by itself; it never does so while nobody looks.
 */
export function Fresh({ asOf }: { asOf: string }) {
  const router = useRouter();
  const [busy, start] = useTransition();
  const read = useRef(0);
  useEffect(() => { read.current = Date.now(); }, [asOf]);
  useEffect(() => {
    const back = () => {
      if (document.visibilityState === "visible" && Date.now() - read.current > 60_000) start(() => router.refresh());
    };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, [router]);
  return (
    <button type="button" onClick={() => start(() => router.refresh())} disabled={busy}
      className="shrink-0 rounded-full border border-line bg-white px-3 py-1.5 text-xs font-semibold text-muted transition hover:bg-brand-50">
      {busy ? "Reading…" : <>Data as of {asOf} <span aria-hidden>↻</span><span className="sr-only">, read again</span></>}
    </button>
  );
}

/** Inside a link: a sign that the page is on its way. */
export function Pending() {
  const { pending } = useLinkStatus();
  return <span aria-hidden className={`h-1.5 w-1.5 rounded-full bg-current transition-opacity ${pending ? "animate-pulse opacity-100" : "hidden"}`} />;
}

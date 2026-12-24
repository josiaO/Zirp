"use client";

/** One page failed; the menu stays. What went wrong is in the server's log, not here. */
export default function PageFailed({ retry }: { error: unknown; retry: () => void }) {
  return (
    <div className="card p-8 text-center">
      <h1 className="text-lg font-bold">This page could not be read</h1>
      <p className="mt-1 text-sm text-muted">The parking server did not answer as expected. Nothing was changed.</p>
      <button type="button" className="btn-ghost mt-4" onClick={() => retry()}>Try again</button>
    </div>
  );
}

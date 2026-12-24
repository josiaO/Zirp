"use client";

import { useState } from "react";

export type ChartPoint = {
  /** On the axis. */
  label: string;
  /** In the readout and the table; else the label. */
  name?: string;
  value: number | null;
  /** The value, written out. */
  text: string;
  marked?: boolean;
  more?: string;
};

type Props = {
  /** What is drawn, for people who cannot see it. */
  title: string;
  points: ChartPoint[];
  kind?: "line" | "columns";
  /** What a marked point means. */
  mark?: string;
  /** A limit drawn across, such as the number of parking spaces. */
  limit?: { value: number; name: string };
  height?: number;
};

/** Zero, half and the top, with a top that halves into a round number. */
function topOf(largest: number): number {
  if (largest <= 2) return 2;
  const power = 10 ** Math.floor(Math.log10(largest));
  return [1, 2, 4, 6, 8, 10].map((step) => step * power).find((step) => step >= largest) ?? largest;
}

const short = (value: number) => value.toLocaleString("en-US", { notation: value >= 10_000 ? "compact" : "standard", maximumFractionDigits: 1 });

/**
 * One series over days or hours. The server draws it, so it is there before
 * any script runs; the script only adds the readout under a finger, the mouse
 * or the arrow keys. The same numbers are in the table below it.
 */
export default function Chart({ title, points, kind = "line", mark, limit, height = 150 }: Props) {
  const [at, setAt] = useState<number | null>(null);
  const top = topOf(Math.max(limit?.value ?? 0, ...points.map((point) => point.value ?? 0)));
  const count = points.length;
  const x = (index: number) => ((index + 0.5) / count) * 100;
  const y = (value: number) => 100 - (value / top) * 100;
  let line = "";
  points.forEach((point, index) => {
    if (point.value !== null) line += `${index && points[index - 1].value !== null ? "L" : "M"}${x(index)} ${y(point.value)}`;
  });
  const last = points.findLastIndex((point) => point.value !== null);
  const every = count <= 8 ? 1 : Math.ceil(count / 4);
  const shown = at === null ? null : points[at];
  const alone = (index: number) => points[index - 1]?.value == null && points[index + 1]?.value == null;

  function follow(event: React.PointerEvent<HTMLDivElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    setAt(Math.min(count - 1, Math.max(0, Math.floor(((event.clientX - box.left) / box.width) * count))));
  }
  function step(event: React.KeyboardEvent) {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (event.key === "Escape") setAt(null);
    if (!move) return;
    event.preventDefault();
    setAt((now) => Math.min(count - 1, Math.max(0, (now ?? (move > 0 ? -1 : count)) + move)));
  }

  return (
    <figure className="m-0">
      <div className="flex gap-2">
        <div className="relative w-9 shrink-0 text-right text-[11px] tabular-nums text-muted" style={{ height }} aria-hidden>
          {[top, top / 2, 0].map((value) => (
            <span key={value} className="absolute right-0 -translate-y-1/2 leading-none" style={{ top: `${y(value)}%` }}>{short(value)}</span>
          ))}
        </div>
        <div className="min-w-0 flex-1">
          <div role="img" tabIndex={0} aria-label={`${title}. The numbers are in the table below.`}
            className="relative cursor-crosshair touch-pan-y rounded-sm outline-offset-4" style={{ height }}
            onPointerMove={follow} onPointerDown={follow} onPointerLeave={(event) => event.pointerType === "mouse" && setAt(null)}
            onKeyDown={step} onBlur={() => setAt(null)}>
            {[0, 50, 100].map((place) => <span key={place} className="absolute inset-x-0 h-px bg-line" style={{ top: `${place}%` }} />)}
            {kind === "columns" ? points.map((point, index) => (
              <span key={index} className={`absolute bottom-0 max-w-6 -translate-x-1/2 rounded-t ${at === index ? "bg-brand-900" : "bg-brand-500"}`}
                style={{ left: `${x(index)}%`, width: `calc(${100 / count}% - 2px)`, height: `${((point.value ?? 0) / top) * 100}%` }} />
            )) : (
              <>
                <svg className="absolute inset-0 h-full w-full overflow-visible" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden>
                  <path d={line} fill="none" stroke="var(--color-brand-500)" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round"
                    vectorEffect="non-scaling-stroke" />
                </svg>
                {points.map((point, index) => point.value !== null && (point.marked || index === last || index === at || alone(index)) && (
                  <span key={index} className={`absolute h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 ring-2 ring-white ${
                    point.marked ? "rotate-45 bg-gold" : "rounded-full bg-brand-500"}`}
                    style={{ left: `${x(index)}%`, top: `${y(point.value)}%` }} />
                ))}
              </>
            )}
            {limit && (
              <span className="absolute inset-x-0 border-t-[1.5px] border-dashed border-muted" style={{ top: `${y(limit.value)}%` }}>
                <span className="absolute right-0 top-0.5 bg-white/85 px-1 text-[11px] text-muted">{limit.name}</span>
              </span>
            )}
            {shown && at !== null && (
              <>
                {kind === "line" && <span className="pointer-events-none absolute inset-y-0 w-px bg-muted/60" style={{ left: `${x(at)}%` }} />}
                <span role="status" className={`pointer-events-none absolute -top-2 z-10 w-max max-w-[11rem] rounded-lg border border-line bg-white px-2.5 py-1.5 text-xs shadow-lg ${
                  at < count / 2 ? "translate-x-2" : "-translate-x-[calc(100%+.5rem)]"}`} style={{ left: `${x(at)}%` }}>
                  <b className="block text-sm">{shown.text}</b>
                  <span className="block text-muted">{shown.name || shown.label}</span>
                  {shown.marked && mark && <span className="block text-muted">{mark}</span>}
                  {shown.more && <span className="block text-muted">{shown.more}</span>}
                </span>
              </>
            )}
          </div>
          <div className="relative mt-1.5 h-4 text-[11px] text-muted" aria-hidden>
            {points.map((point, index) => (count - 1 - index) % every === 0 && (
              <span key={index} className={`absolute whitespace-nowrap ${index === count - 1 && count > 12 ? "-translate-x-full" : index < count * 0.05 ? "" : "-translate-x-1/2"}`}
                style={{ left: `${index === count - 1 && count > 12 ? 100 : x(index)}%` }}>{point.label}</span>
            ))}
          </div>
        </div>
      </div>
      {mark && points.some((point) => point.marked) && (
        <figcaption className="mt-2 flex items-center gap-2 text-xs text-muted"><span className="h-2 w-2 rotate-45 bg-gold" /> {mark}</figcaption>
      )}
      <details className="mt-2 text-sm">
        <summary className="inline-block cursor-pointer py-1 text-xs font-semibold text-brand-600">Show as a table</summary>
        <div className="mt-1 max-h-64 overflow-y-auto">
          <table className="w-full"><caption className="sr-only">{title}</caption>
            <tbody className="divide-y divide-line">
              {points.map((point, index) => (
                <tr key={index}>
                  <th scope="row" className="py-1.5 text-left font-normal text-muted">{point.name || point.label}{point.marked && " ◆"}</th>
                  <td className="py-1.5 text-right tabular-nums">{point.text}{point.more && <span className="block text-xs text-muted">{point.more}</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

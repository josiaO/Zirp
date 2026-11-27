"""Per-camera report of plate reads from the latency trace.

Reads the ``recognition.read`` and ``capture.calibration_check`` records the
Site Service writes (logs/latency-trace-site-service.jsonl*) and prints, per
camera: what each camera picture led to, how long detection and OCR took, how
sure the reads were, why pictures were refused, and every read stored while
the calibration says its plate was outside the zone.

    python tools/recognition_report.py --since "2026-11-27 16:00" --until "2026-11-27 17:00"
    python tools/recognition_report.py --minutes 60
"""

from __future__ import annotations

import argparse
import collections
import datetime
import glob
import json
import os
import statistics
import sys


def _trace_files(folder: str) -> list[str]:
    return sorted(glob.glob(os.path.join(folder, "latency-trace-site-service.jsonl*")), key=os.path.getmtime)


def _records(folder: str, start: float, end: float):
    for path in _trace_files(folder):
        if os.path.getmtime(path) < start:
            continue
        with open(path, encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                if '"recognition.read"' not in line and '"capture.calibration_check"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if start <= float(row.get("ts") or 0) <= end:
                    yield row


def _median(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(values), 1) if values else None


def report(folder: str, start: float, end: float) -> str:
    reads = collections.defaultdict(list)
    checks = collections.defaultdict(list)
    for row in _records(folder, start, end):
        (reads if row["stage"] == "recognition.read" else checks)[row.get("camera")].append(row)
    lines = [f"Plate reads {datetime.datetime.fromtimestamp(start):%Y-%m-%d %H:%M} - "
             f"{datetime.datetime.fromtimestamp(end):%H:%M}"]
    for camera in sorted(set(reads) | set(checks), key=lambda c: (c is None, c)):
        rows = reads.get(camera, [])
        lines.append(f"\nCamera {camera}: {len(rows)} pictures read")
        outcomes = collections.Counter(r.get("outcome") for r in rows)
        lines.append("  outcomes: " + ", ".join(f"{k} {v}" for k, v in outcomes.most_common()))
        read = [r for r in rows if r.get("confidence") is not None]
        if read:
            lines.append(f"  times (median ms): detector {_median([r.get('detector_ms') for r in rows])}, "
                         f"crop {_median([r.get('crop_ms') for r in read])}, OCR {_median([r.get('ocr_ms') for r in read])}, "
                         f"whole read {_median([r.get('total_ms') for r in rows])}")
            low = sum(1 for r in read if float(r["confidence"]) < 0.9)
            lines.append(f"  confidence: median {_median([r['confidence'] for r in read])}, below 0.90: {low} of {len(read)}")
        reasons = collections.Counter(reason for r in rows for reason in (r.get("refused_reasons") or []))
        if reasons:
            lines.append("  refused because: " + ", ".join(f"{k} {v}" for k, v in reasons.most_common(5)))
        unreadable = collections.Counter(
            str(seen.get("why")).split(" < ")[0] for r in rows for seen in (r.get("ocr_rejected") or []))
        if unreadable:
            lines.append("  plate box found, OCR text refused: " + ", ".join(f"{k} {v}" for k, v in unreadable.most_common(5)))
        stored_out = [c for c in checks.get(camera, []) if c.get("verdict") == "stored" and c.get("in_zone") is False]
        verdicts = collections.Counter(c.get("verdict") for c in checks.get(camera, []))
        if verdicts:
            lines.append("  final check before storing: " + ", ".join(f"{k} {v}" for k, v in verdicts.items()))
        for c in stored_out:
            when = datetime.datetime.fromtimestamp(float(c["ts"])).strftime("%H:%M:%S")
            lines.append(f"  STORED OUTSIDE THE ZONE at {when}: place {c.get('place')}, advisory {c.get('advisory')}, "
                         f"calibration v{c.get('calibration_version')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--logs", default=os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), "SmartParkEdge", "logs"))
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--minutes", type=float, default=60.0)
    args = parser.parse_args(argv)
    parse = lambda text: datetime.datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()
    end = parse(args.until) if args.until else datetime.datetime.now().timestamp()
    start = parse(args.since) if args.since else end - args.minutes * 60
    print(report(args.logs, start, end))
    return 0


if __name__ == "__main__":
    sys.exit(main())

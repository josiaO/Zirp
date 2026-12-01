"""Android cash kiosk simulator: drive /kiosk/v1 without the hardware.

It behaves like the kiosk is meant to: a durable journal file is written
before every report, every unreported note is replayed on start-up, and the
same idempotency (operation id + device sequence number) is reused on retry.
Use it to test a Site Service, the recovery path, and the supervisor screens
before the validator protocol is known.

Examples (the credential is read from ZIRP_KIOSK_CREDENTIAL, never argv):

    python tools/kiosk_sim/kiosk_sim.py --server http://127.0.0.1:8000 \
        --device-id kiosk-0123456789ab pay T000TEST --notes 5000,5000

    # stack the 2nd note, then "lose power" before reporting it
    python tools/kiosk_sim/kiosk_sim.py ... pay T000TEST --notes 5000,5000 --crash-after-stack 2
    # next start replays the journal and reports the stacked note exactly once
    python tools/kiosk_sim/kiosk_sim.py ... replay

Standard library only, so it runs on the embedded Python of an installation.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_JOURNAL = Path.home() / ".zirp-kiosk-sim" / "journal.json"
RETRY_SECONDS = 60


class Api:
    def __init__(self, server: str, device_id: str, credential: str):
        self.server = server.rstrip("/")
        self.device_id = device_id
        self.credential = credential
        self.token = ""

    def _send(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.server + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except ValueError:
                return exc.code, {}

    def sign_in(self) -> None:
        status, body = self._send("POST", "/kiosk/auth", {"device_id": self.device_id, "credential": self.credential})
        if status != 200:
            raise SystemExit(f"sign-in failed: {status} {body}")
        self.token = body["token"]

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        status, out = self._send(method, path, body)
        if status == 401:
            self.sign_in()
            status, out = self._send(method, path, body)
        return status, out


class Journal:
    """The kiosk's durable record. Written (and flushed to disk) before every report."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data = json.loads(path.read_text()) if path.exists() else {"last_seq": 0, "notes": []}

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def next_seq(self) -> int:
        self.data["last_seq"] += 1
        return self.data["last_seq"]

    def add(self, op: str, seq: int, value: int, state: str) -> dict:
        entry = {"operation_id": op, "device_seq": seq, "denomination": value, "state": state}
        self.data["notes"].append(entry)
        self.save()
        return entry

    def unconfirmed(self) -> list[dict]:
        return [n for n in self.data["notes"] if n["state"] in {"STACKED", "REPORTED"}]


def report(api: Api, journal: Journal, entry: dict, *, patience: float) -> dict | None:
    entry["state"] = "REPORTED"
    journal.save()
    deadline = time.monotonic() + patience
    delay = 1.0
    while True:
        try:
            status, out = api.call("POST", f"/kiosk/v1/cash-operations/{entry['operation_id']}/notes",
                                   {"device_seq": entry["device_seq"], "denomination": entry["denomination"]})
        except OSError as exc:
            status, out = 0, {"error": str(exc)}
        if status == 200:
            entry["state"] = "ACKED"
            entry["transaction_id"] = out.get("transaction_id")
            journal.save()
            return out
        if status == 409:
            print(f"  note #{entry['device_seq']} conflict: {out}; marked UNCERTAIN")
            entry["state"] = "UNCERTAIN"
            journal.save()
            return None
        if time.monotonic() > deadline:
            print(f"  server unreachable for {patience:.0f}s: CREDIT SLIP (not a receipt) "
                  f"op {entry['operation_id'][:8]} note #{entry['device_seq']} TZS {entry['denomination']:,}")
            return None
        print(f"  note #{entry['device_seq']} not confirmed ({status}); retrying in {delay:.0f}s")
        time.sleep(delay)
        delay = min(delay * 2, 10.0)


def replay(api: Api, journal: Journal, patience: float) -> None:
    pending = journal.unconfirmed()
    print(f"journal replay: {len(pending)} unconfirmed note(s)")
    for entry in pending:
        out = report(api, journal, entry, patience=patience)
        if out:
            print(f"  note #{entry['device_seq']} credited {out['credited']}, change {out['change_due']}, "
                  f"duplicate={out['duplicate']}")


def pay(api: Api, journal: Journal, query: str, notes: list[int], crash_after: int | None, patience: float) -> None:
    replay(api, journal, patience)
    status, info = api.call("GET", "/kiosk/v1/device")
    if status == 200 and info.get("last_note_seq", 0) > journal.data["last_seq"]:
        journal.data["last_seq"] = info["last_note_seq"]       # reinstalled kiosk: continue the server's count
        journal.save()
    status, visit = api.call("GET", "/kiosk/v1/visits/lookup?" + urllib.parse.urlencode({"q": query}))
    if status != 200:
        raise SystemExit(f"lookup failed: {status} {visit}")
    print(f"{visit['plate']}: due {visit['amount_due']}, paid {visit['amount_paid']}, remaining {visit['remaining']}")
    if not visit["cash_allowed"]:
        print("nothing to pay")
        return
    op = uuid.uuid4().hex
    status, opened = api.call("POST", "/kiosk/v1/cash-operations", {"operation_id": op, "visit_id": visit["visit_id"]})
    if status not in (200, 201):
        raise SystemExit(f"open failed: {status} {opened}")
    remaining = opened["remaining"]
    for n, value in enumerate(notes, 1):
        if remaining <= 0:
            print("balance covered; validator disabled")
            break
        if value not in opened["allowed_denominations"]:
            print(f"  validator would refuse TZS {value:,} (not allowed)")
            continue
        seq = journal.next_seq()
        journal.add(op, seq, value, "ESCROW")
        entry = journal.data["notes"][-1]
        entry["state"] = "STACKED"
        journal.save()
        if crash_after and n == crash_after:
            print(f"  simulated power loss after stacking note #{seq}")
            sys.exit(3)
        out = report(api, journal, entry, patience=patience)
        if out is None:
            return
        remaining = out["remaining"]
        print(f"  note #{seq} TZS {value:,}: credited {out['credited']:,}, change {out['change_due']:,}, "
              f"remaining {remaining:,}")
    status, done = api.call("POST", f"/kiosk/v1/cash-operations/{op}/complete",
                            {"reason": "settled" if remaining == 0 else "driver_cancelled"})
    print("\n".join(done.get("receipt", {}).get("lines", [])) or done)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--server", required=True)
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--journal", type=Path, default=DEFAULT_JOURNAL)
    parser.add_argument("--patience", type=float, default=RETRY_SECONDS,
                        help="seconds to retry before printing a credit slip")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pay")
    p.add_argument("query", help="receipt QR text or plate")
    p.add_argument("--notes", default="10000", help="comma-separated TZS notes to insert")
    p.add_argument("--crash-after-stack", type=int, default=None)
    sub.add_parser("replay")
    args = parser.parse_args(argv)

    credential = os.environ.get("ZIRP_KIOSK_CREDENTIAL", "")
    if not credential:
        raise SystemExit("set ZIRP_KIOSK_CREDENTIAL to the device credential")
    api = Api(args.server, args.device_id, credential)
    api.sign_in()
    journal = Journal(args.journal)
    if args.cmd == "replay":
        replay(api, journal, args.patience)
    else:
        pay(api, journal, args.query, [int(v) for v in args.notes.split(",") if v.strip()],
            args.crash_after_stack, args.patience)
    return 0


if __name__ == "__main__":
    sys.exit(main())

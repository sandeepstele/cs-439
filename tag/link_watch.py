#!/usr/bin/env python3
"""Look for the CS439 tag's packets with the scanner, optionally driving the emitter.

The tag needs no data connection: it replays its packet from power-up, so it
can run from a charger. Each window reads the carrier at 2410 MHz before and
after, then captures channel 37 filtered on the tag's address and counts
packets with a valid CRC-24 and the exact expected PDU.

Scanner only (emitter on its saved power-up schedule): windows are labelled
by the measured carrier state, so the schedule's off gaps are the
carrier-off control.

    python3 tag/link_watch.py --port <scanner> --seconds 90

With the emitter on USB too, the script sets the carrier itself, phase by
phase (a steady carrier, then off as the control); unpowering the tag gives
the tag-off control:

    python3 tag/link_watch.py --port <scanner> --emitter <emitter> --phases on:60,off:20
"""
import argparse
import json
from pathlib import Path
import re
import sys
import time

import serial

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scanner"))
from decode import decode_adv, parse_rx  # noqa: E402

CARRIER_ON_DBM = -70     # avg at 2410 MHz above this: carrier on
CARRIER_OFF_DBM = -90    # below this: carrier off
CARRIER_ON = ["cancel", "start_channel 10", "output_power pos3dBm", "start_tx_carrier"]


class Shell:
    """One Zephyr shell port; every exchange is kept for the log."""

    def __init__(self, port, name, log):
        self.s = serial.Serial(port, 115200, timeout=0.2)
        self.name, self.log = name, log
        time.sleep(0.3)
        self.s.reset_input_buffer()
        self.cmd("", 0.5)

    def cmd(self, line, wait_s, done=None):
        """Send one line; read until regex `done` matches or `wait_s` passes."""
        self.s.write((line + "\r\n").encode())
        self.s.flush()
        end = time.monotonic() + wait_s
        buf = b""
        while time.monotonic() < end:
            buf += self.s.read(self.s.in_waiting or 1)
            if done and re.search(done, buf.decode(errors="replace"), re.M):
                break
        text = buf.decode(errors="replace").replace("\r", "")
        self.log.append(f"[{self.name}] > {line}\n{text}\n")
        return text

    def close(self):
        self.s.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True, help="scanner shell port (ends in 5 on an nRF5340 DK)")
    ap.add_argument("--emitter", help="emitter shell port; the script then sets the carrier per phase")
    ap.add_argument("--phases", default="on:60,off:20",
                    help="with --emitter: carrier state:seconds, comma separated")
    ap.add_argument("--seconds", type=float, default=90, help="without --emitter: run length")
    ap.add_argument("--rx-ms", type=int, default=3000)
    ap.add_argument("--label", default="")
    ap.add_argument("--log", type=Path)
    a = ap.parse_args()
    meta = json.loads((ROOT / "tag/esp32/tag_pattern.json").read_text())
    expected = meta["pdu_hex"]
    flt = meta["address"].replace(":", "").lower()
    raw_log = []

    scanner = Shell(a.port, "scanner", raw_log)
    emitter = Shell(a.emitter, "emitter", raw_log) if a.emitter else None
    if emitter:
        emitter.cmd("auto_off", 4)
        phases = [(p.split(":")[0], float(p.split(":")[1])) for p in a.phases.split(",")]
    else:
        phases = [("watch", a.seconds)]

    def carrier():
        t = scanner.cmd("watch 10 300", 3, r"^CH \d+ .*over \d+ ms")
        m = re.search(r"avg (-?\d+) dBm", t)
        return int(m.group(1)) if m else None

    print(f"label={a.label!r} filter={flt} expected PDU {expected}")
    print(" phase    t(s)  carrier(dBm)  state  captured  crc_ok  exact  rssi")
    totals = {}
    t0 = time.monotonic()
    try:
        for phase, seconds in phases:
            if emitter:
                for line in (CARRIER_ON if phase == "on" else ["cancel"]):
                    emitter.cmd(line, 1.0)
                time.sleep(0.5)
            tp = time.monotonic()
            while time.monotonic() - tp < seconds:
                c1 = carrier()
                r = parse_rx(scanner.cmd(f"rx 37 {a.rx_ms} 200 {flt}", a.rx_ms / 1000 + 3, r"^END")) or {"pkts": []}
                c2 = carrier()
                state = ("on" if None not in (c1, c2) and min(c1, c2) > CARRIER_ON_DBM else
                         "off" if None not in (c1, c2) and max(c1, c2) < CARRIER_OFF_DBM else "mixed")
                dec = [decode_adv(p["raw"], 37) for p in r["pkts"]]
                ok = sum(d["crc_ok"] for d in dec)
                exact = sum(d["crc_ok"] and bytes(d["pdu"]).hex() == expected for d in dec)
                rssi = [p["rssi"] for p in r["pkts"]]
                rs = f"{sum(rssi) / len(rssi):.0f}" if rssi else "-"
                key = f"{phase}/{state}"
                tot = totals.setdefault(key, [0, 0, 0, 0])
                tot[0] += 1
                tot[1] += len(dec)
                tot[2] += ok
                tot[3] += exact
                print(f" {phase:6s} {time.monotonic() - t0:6.0f}  {c1!s:>5}/{c2!s:<5}  {state:>5}  "
                      f"{len(dec):8d}  {ok:6d}  {exact:5d}  {rs:>4}", flush=True)
    finally:
        if emitter:
            emitter.cmd("cancel", 1.0)
            emitter.close()
        scanner.close()
    print("totals (phase/measured carrier: windows, captured, crc_ok, exact CS439):")
    for k, v in totals.items():
        print(f"  {k:14s} {v[0]:4d} {v[1]:6d} {v[2]:6d} {v[3]:6d}")
    if a.log:
        a.log.parent.mkdir(parents=True, exist_ok=True)
        a.log.write_text("".join(raw_log))
        print("raw replies:", a.log)


if __name__ == "__main__":
    main()

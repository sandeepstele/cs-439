#!/usr/bin/env python3
"""Summarise every link_*.log from a bench day into one JSON table.

Each log holds the scanner's raw replies in the order the board sent them:
`watch 10 300` (carrier at 2410 MHz), `rx 37 ...` (packets filtered on the
tag's address), `watch 10 300` again, and in the first run also `burst`.
Replies are paired by order, not by the command echo, so a log whose reader
lagged by one reply still classifies correctly: each capture takes the carrier
reading just before and just after it.

    python3 tag/report/analyse_runs.py tag/runs/2026-10-25 > tag/report/runs_summary.json
"""
import json
from pathlib import Path
import re
import statistics as st
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scanner"))
from decode import ble_crc24, decode_adv, parse_rx  # noqa: E402

ON_DBM, OFF_DBM = -70, -90

# What was physically true during each run (from the bench session, 2026-10-25).
RUNS = [
    ("link_first_look", "18:11", "First look", "Setup in progress; emitter on power bank (20 s on / 10 s off)", "tag"),
    ("link_second_look", "18:13", "Second look", "Boards being moved; tag power not confirmed", "setup"),
    ("link_check3", "18:20", "Tag on Mac USB", "Layout still changing; emitter power bank cutting out", "setup"),
    ("link_check4", "18:25", "First stable run", "Emitter on power bank, tag on Mac USB, scanner on Mac", "tag"),
    ("link_tag_off", "18:28", "Control: tag unplugged", "Same layout; tag USB unplugged", "control"),
    ("link_tag_replug", "18:30", "Tag plugged back in", "Tag replugged; its position shifted", "tag"),
    ("link_antenna_on", "18:35", "Antenna fitted", "SMA antenna on; tag handled", "tag"),
    ("link_antenna_off", "18:36", "Antenna removed", "SMA antenna unscrewed; tag handled", "tag"),
    ("link_vctl_gnd", "18:41", "Control: switch stopped", "Vctl wire moved from GPIO 7 to GND; antenna off", "control"),
    ("link_state_check", "18:44", "During rewiring", "Vctl wire being moved back", "setup"),
    ("link_check_again", "18:46", "Switch restored", "Vctl back on GPIO 7; antenna off", "tag"),
    ("link_report_run", "18:58", "Report run", "Layout untouched since the previous runs; 90 s", "tag"),
]


def windows(text, expected):
    """Yield one dict per rx capture with the carrier readings around it."""
    events = []
    for m in re.finditer(r"^CH \d+ \d+ MHz peak (-?\d+) dBm avg (-?\d+) dBm", text, re.M):
        events.append((m.start(), "ch", int(m.group(2))))
    for m in re.finditer(r"^RX ch=.*?^END", text, re.M | re.S):
        events.append((m.start(), "rx", parse_rx(m.group(0))))
    events.sort(key=lambda e: e[0])
    out = []
    for k, (_, kind, val) in enumerate(events):
        if kind != "rx":
            continue
        before = next((v for _, kd, v in reversed(events[:k]) if kd == "ch"), None)
        after = next((v for _, kd, v in events[k + 1:] if kd == "ch"), None)
        state = ("on" if None not in (before, after) and min(before, after) > ON_DBM else
                 "off" if None not in (before, after) and max(before, after) < OFF_DBM else "mixed")
        decs = [(p, decode_adv(p["raw"], 37)) for p in val["pkts"]]
        exact = [p for p, d in decs if d["crc_ok"] and bytes(d["pdu"]).hex() == expected]
        # bit errors of damaged copies, against the expected PDU + CRC
        exp_bytes = list(bytes.fromhex(expected))
        ref = exp_bytes + ble_crc24(exp_bytes)
        bits = []
        for p, d in decs:
            if not (d["crc_ok"] and bytes(d["pdu"]).hex() == expected):
                got = (d["pdu"] + d["crc_rx"])[:len(ref)]
                got += [0] * (len(ref) - len(got))
                bits.append(sum(bin(a ^ b).count("1") for a, b in zip(got, ref)))
        out.append({"carrier_before": before, "carrier_after": after, "state": state,
                    "ms": val["ms"], "seen": val["seen"], "captured": len(decs),
                    "crc_ok": sum(d["crc_ok"] for _, d in decs), "exact": len(exact),
                    "rssi": [p["rssi"] for p, _ in decs], "t_us": [p["t"] for p, _ in decs],
                    "damaged_bit_errors": bits})
    return out


def main():
    day = Path(sys.argv[1])
    meta = json.loads((ROOT / "tag/esp32/tag_pattern.json").read_text())
    expected = meta["pdu_hex"]
    runs, gaps = [], []
    for name, clock, title, cond, kind in RUNS:
        path = day / f"{name}.log"
        if not path.exists():
            continue
        ws = windows(path.read_text(), expected)
        for w in ws:
            gaps += [b - a for a, b in zip(w["t_us"], w["t_us"][1:])]
        agg = {}
        for state in ("on", "mixed", "off"):
            sel = [w for w in ws if w["state"] == state]
            rs = [r for w in sel for r in w["rssi"]]
            agg[state] = {"windows": len(sel), "captured": sum(w["captured"] for w in sel),
                          "crc_ok": sum(w["crc_ok"] for w in sel), "exact": sum(w["exact"] for w in sel),
                          "rssi_min": min(rs) if rs else None, "rssi_max": max(rs) if rs else None,
                          "rssi_median": st.median(rs) if rs else None}
        car_on = [c for w in ws if w["state"] == "on" for c in (w["carrier_before"], w["carrier_after"])]
        runs.append({"log": f"{name}.log", "time": clock, "title": title, "condition": cond, "kind": kind,
                     "carrier_on_dbm": [min(car_on), max(car_on)] if car_on else None,
                     "totals": agg, "series": [{k: w[k] for k in ("state", "captured", "exact", "carrier_before", "carrier_after")}
                                               for w in ws],
                     "damaged_bit_errors": [b for w in ws for b in w["damaged_bit_errors"]]})
    # the tag replays every ~100-110 ms; consecutive captures are one or more replays apart
    single = sorted(g for g in gaps if 80_000 <= g <= 130_000)
    summary = {"expected_pdu": expected, "address": meta["address"],
               "replay_gap_us": {"n": len(single), "median": st.median(single) if single else None,
                                 "min": single[0] if single else None, "max": single[-1] if single else None},
               "runs": runs}
    json.dump(summary, sys.stdout, indent=1)
    print(file=sys.stderr)
    print(f"{'log':24s} {'kind':8s} {'on: win cap ok exact':>22s}  {'off: win cap':>13s}  rssi(on)", file=sys.stderr)
    for r in runs:
        on, off = r["totals"]["on"], r["totals"]["off"]
        print(f"{r['log']:24s} {r['kind']:8s} {on['windows']:5d} {on['captured']:4d} {on['crc_ok']:4d} {on['exact']:5d}"
              f"  {off['windows']:6d} {off['captured']:4d}   {on['rssi_min']}..{on['rssi_max']}", file=sys.stderr)
    print("replay gap:", summary["replay_gap_us"], file=sys.stderr)


if __name__ == "__main__":
    main()

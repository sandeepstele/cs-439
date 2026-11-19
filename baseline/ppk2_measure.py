#!/usr/bin/env python3
"""Measure average and peak current with a Nordic Power Profiler Kit II.

Ampere-meter mode (default) only measures the current flowing from VIN to VOUT;
it never drives a voltage, so it is safe with any wiring that has its own supply.
Source mode (--source-mv) makes the PPK2 supply VOUT itself; use it only when
VOUT goes to the board's 3V3 and nothing else powers the board.

Usage:
    python ppk2_measure.py --seconds 30 --label "tag replaying"
    python ppk2_measure.py --seconds 30 --source-mv 3300 --label baseline

Prints mean, median, 1st/99th percentile and peak current, and (for source mode)
power. Appends one line per run to ppk2_results.csv next to this script.
Needs: pip install ppk2-api numpy
"""
import argparse, csv, os, time
import numpy as np
from ppk2_api.ppk2_api import PPK2_API

HERE = os.path.dirname(os.path.abspath(__file__))


def open_ppk2():
    for port in PPK2_API.list_devices():
        try:
            p = PPK2_API(port, timeout=1, write_timeout=1, exclusive=True)
            p.get_modifiers()          # the data interface returns calibration values
            if p.modifiers.get("IA") is not None:
                return p, port
            p.ser.close()
        except Exception:
            continue
    raise SystemExit("no PPK2 found")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--settle", type=float, default=3, help="seconds to discard at the start")
    ap.add_argument("--source-mv", type=int, help="source mode at this voltage (default: ampere-meter mode)")
    ap.add_argument("--vin-mv", type=int, default=3300, help="supply voltage for the power figure in ampere mode")
    ap.add_argument("--label", default="")
    ap.add_argument("--keep-on", action="store_true", help="leave DUT power on afterwards")
    a = ap.parse_args()

    ppk, port = open_ppk2()
    if a.source_mv:
        ppk.use_source_meter()
        ppk.set_source_voltage(a.source_mv)
        volts = a.source_mv / 1000
    else:
        ppk.use_ampere_meter()
        # the API needs the expected input voltage for its current calibration;
        # 3.3 V matches the board's own rail, so it is harmless even if driven
        ppk.set_source_voltage(a.vin_mv)
        volts = a.vin_mv / 1000
    ppk.toggle_DUT_power("ON")
    ppk.start_measuring()

    chunks, t0 = [], time.time()
    while time.time() - t0 < a.settle + a.seconds:
        data = ppk.get_data()
        if data:
            samples, _ = ppk.get_samples(data)
            if time.time() - t0 >= a.settle:
                chunks.append(np.asarray(samples, dtype=float))
        time.sleep(0.001)
    ppk.stop_measuring()
    if not a.keep_on:
        ppk.toggle_DUT_power("OFF")

    ua = np.concatenate(chunks) if chunks else np.array([np.nan])
    ma = ua / 1000
    res = dict(label=a.label, mode=f"source {a.source_mv} mV" if a.source_mv else "ampere",
               seconds=a.seconds, samples=len(ma), mean_mA=np.mean(ma), median_mA=np.median(ma),
               p1_mA=np.percentile(ma, 1), p99_mA=np.percentile(ma, 99), peak_mA=np.max(ma),
               mean_mW=np.mean(ma) * volts)
    print(f"[{res['label']}] {res['mode']}, {res['samples']} samples over {a.seconds:.0f} s")
    print(f"  mean {res['mean_mA']:.2f} mA   median {res['median_mA']:.2f} mA   "
          f"p1 {res['p1_mA']:.2f}   p99 {res['p99_mA']:.2f}   peak {res['peak_mA']:.2f} mA")
    print(f"  mean power {res['mean_mW']:.1f} mW at {volts:.2f} V")
    out = os.path.join(HERE, "ppk2_results.csv")
    new = not os.path.exists(out)
    with open(out, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["time"] + list(res))
        if new:
            w.writeheader()
        w.writerow({"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    **{k: (f"{v:.3f}" if isinstance(v, float) else v) for k, v in res.items()}})


if __name__ == "__main__":
    main()

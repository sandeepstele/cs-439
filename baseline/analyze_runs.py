#!/usr/bin/env python3
"""Analyse every saved trace the same way and summarise repeat runs.

Events: samples above a threshold, merged when closer than `merge_ms` (one BLE
event = bursts on three channels). Energy per event = sum of (current - quiet)
over the event plus 1 ms each side, times 3.3 V. Quiet = median of samples
below the threshold.

    python analyze_runs.py
"""
import glob, os
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DT, V = 1e-4, 3.3
FLOOR_MW = None   # set from the tag_stopped runs
GROUPS = {   # label prefix -> (threshold mA, merge ms, bits per packet)
    "tag_replaying": (32, 5, 256),
    "tag_stopped": (32, 5, 256),
    "ble": (150, 10, 288),
}


def analyse(path, thr, merge_ms):
    b = np.load(path)["mA_0p1ms"].astype(float)
    q = np.median(b[b < thr])
    hi = b > thr
    st = np.flatnonzero(np.diff(hi.astype(int)) == 1) + 1
    en = np.flatnonzero(np.diff(hi.astype(int)) == -1) + 1
    ev = []
    for s in st:
        e = en[en > s][0] if np.any(en > s) else len(b)
        if ev and (s - ev[-1][1]) * DT * 1e3 < merge_ms:
            ev[-1][1] = e
        else:
            ev.append([s, e])
    ev = [(s, e) for s, e in ev if (e - s) * DT < 0.05]          # drop 205 ms packet rebuilds
    ej = [(b[max(0, s - 10):e + 10] - q).sum() * DT * V / 1e3 for s, e in ev]   # joules
    secs = len(b) * DT
    return dict(mean_mA=b.mean(), median_mA=np.median(b), quiet_mA=q, rate=len(ev) / secs,
                event_uJ=np.median(ej) * 1e6 if ej else 0.0)


def group_of(label):
    for g in GROUPS:
        if g in label:
            return g
    return None


def main():
    rows = {}
    for path in sorted(glob.glob(os.path.join(HERE, "traces", "*.npz"))):
        label = os.path.basename(path)[:-4]
        g = group_of(label)
        if not g:
            continue
        thr, merge, _ = GROUPS[g]
        rows.setdefault(g, []).append((label, analyse(path, thr, merge)))
    floor = np.mean([r["median_mA"] for _, r in rows["tag_stopped"]]) * V
    print(f"floor (tag stopped, median current) = {floor:.1f} mW\n")
    print(f"{'run':28s} {'mean mA':>8s} {'quiet mA':>9s} {'pkt/s':>6s} {'uJ/pkt':>8s} {'nJ/bit pkt':>11s} {'uJ/bit total':>13s}")
    summary = {}
    for g in ("tag_replaying", "tag_stopped", "ble"):
        bits = GROUPS[g][2]
        for label, r in rows.get(g, []):
            per_pkt = r["event_uJ"] * 1e3 / bits if r["rate"] else float("nan")
            total = (r["mean_mA"] * V - floor) / (r["rate"] * bits) * 1e3 if r["rate"] else float("nan")
            r["nj_bit"], r["uj_bit_total"] = per_pkt, total
            print(f"{label:28s} {r['mean_mA']:8.2f} {r['quiet_mA']:9.2f} {r['rate']:6.2f} {r['event_uJ']:8.1f} "
                  f"{per_pkt:11.1f} {total:13.2f}")
        vals = [r for _, r in rows.get(g, [])]
        summary[g] = {k: (np.mean([v[k] for v in vals]), np.std([v[k] for v in vals], ddof=1) if len(vals) > 1 else 0)
                      for k in ("mean_mA", "quiet_mA", "rate", "event_uJ", "nj_bit", "uj_bit_total")}
        print()
    print("mean +- sd over runs:")
    for g, s in summary.items():
        print(f"  {g:14s} " + "  ".join(f"{k} {m:.3g}+-{sd:.2g}" for k, (m, sd) in s.items()))


if __name__ == "__main__":
    main()

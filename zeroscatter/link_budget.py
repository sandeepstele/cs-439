#!/usr/bin/env python3
"""Rough link budget: Pico pin (ZeroScatter) against the HMC550AE switch tag.

Received sideband = emitter power + gains - path loss(emitter->tag)
                    + modulation gain - path loss(tag->receiver),
modulation gain per sideband = (|dGamma| / pi)^2 for square-wave switching.

|dGamma| = 0.039 is ZeroScatterPico's measured RP2350 pin (output high vs
input with pull-down, 2.4 GHz band). Open/short is the ideal switch limit (2);
a hand-soldered breakout will be worse by an unknown amount.

The floor model comes from this bench (2026-10-06): 2402 MHz reads about
-94 dBm with the emitter off and -83 to -85 dBm with the receiver 30 cm from
a +3 dBm carrier; the lift disappears once the carrier at the receiver is
below about -47 dBm. Emitter, tag and receiver are assumed to be in a line,
so the carrier travels d1 + d2. Antenna gains are 0 dBi. Free-space only:
near-field, multipath and orientation can easily move these by 10 dB.

    python3 zeroscatter/link_budget.py            # Markdown tables
"""
import math

F_HZ = 2.41e9
TAGS = {"Pico pin (|dG| 0.039)": 0.039, "switch, ideal open/short": 2.0}
EMITTERS = {"nRF5340-DK +3 dBm": 3.0, "nRF52840-DK +8 dBm": 8.0}
QUIET, LOADED, CARRIER_LOADED, CARRIER_GONE = -94.0, -84.0, -25.0, -47.0


def fspl(d):
    return 20 * math.log10(4 * math.pi * d * F_HZ / 3e8)


def gmod(dgamma):
    return 20 * math.log10(dgamma / math.pi)


def floor(carrier_dbm):
    frac = (carrier_dbm - CARRIER_GONE) / (CARRIER_LOADED - CARRIER_GONE)
    return QUIET + (LOADED - QUIET) * min(1.0, max(0.0, frac))


def table(p_cw, dgamma, d1, d2s):
    rows = []
    for d2 in d2s:
        sig = p_cw - fspl(d1) + gmod(dgamma) - fspl(d2)
        fl = floor(p_cw - fspl(d1 + d2))
        rows.append((d2, sig, fl, sig - fl))
    return rows


def verdict(margin):
    return "likely" if margin >= 8 else "marginal" if margin >= 0 else "unlikely"


def main():
    d2s = [0.1, 0.2, 0.3, 0.5, 1.0, 2.0]
    print(f"Modulation gain per sideband: " + ", ".join(
        f"{k} {gmod(v):+.1f} dB" for k, v in TAGS.items()))
    for em, p in EMITTERS.items():
        for d1 in (0.05, 0.10):
            print(f"\n### {em}, emitter-to-tag {d1 * 100:.0f} cm\n")
            print("| tag-to-receiver | " + " | ".join(TAGS) + " | floor (est.) |")
            print("|---|" + "---|" * (len(TAGS) + 1))
            cols = {k: table(p, v, d1, d2s) for k, v in TAGS.items()}
            for i, d2 in enumerate(d2s):
                cells = [f"{cols[k][i][1]:.0f} dBm ({verdict(cols[k][i][3])})" for k in TAGS]
                print(f"| {d2 * 100:.0f} cm | " + " | ".join(cells) + f" | {cols[next(iter(TAGS))][i][2]:.0f} dBm |")
    print("\nVerdict: likely >= 8 dB above the estimated floor, marginal 0-8 dB, unlikely below.")


if __name__ == "__main__":
    main()

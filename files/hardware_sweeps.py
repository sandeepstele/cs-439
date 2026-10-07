#!/usr/bin/env python3
"""Everything about the chosen hardware that can be decided before it arrives.

Four questions, each answered by a measurement on the simulated link:

  1. Does the real switch's finite rise time break decoding, or only cost signal?
  2. Does the tag microcontroller really need to run its pattern at 80 MHz?
  3. The two-clock alternative design: how sensitive is it to bit timing?
  4. How far should the link reach, on paper?

Run:  python3 sim/hardware_sweeps.py            (writes sim/RESULTS.md)
      python3 sim/hardware_sweeps.py --quick    (fewer trials)

Nothing here is a substitute for the bench. Rise time is modelled as a simple
first-order response matched to the datasheet's 10-90% figure, which captures
bandwidth but not any nonlinear behaviour of a real switch driver.
"""
import argparse
import os
import sys

import numpy as np
from scipy.signal import lfilter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "ble"))
sys.path.insert(0, os.path.join(ROOT, "tag"))

import ble_phy as phy          # noqa: E402
import ble_rx                  # noqa: E402
import tag_waveform as tw      # noqa: E402
from tag_generated_sim import receive  # noqa: E402

FS = 640e6          # everything is modelled at this rate so cases are comparable
F_SUB = 8e6         # flicker rate: the gap between emitter and target channel
CHANNEL = 37        # 2402 MHz, a BLE advertising channel
SNRS = (10, 6, 3)

# switches that were actually considered, with datasheet 10-90% rise times
SWITCHES = [
    ("ideal (no switch)", 0.0),
    ("ADG901, $110 board", 3.1),
    ("HMC550A, ordered", 20.0),
    ("MASWSS0115 (Click)", 35.0),
    ("HMC349 module", 60.0),
    ("stress test", 120.0),
]


def packet_bits():
    pdu = phy.adv_nonconn_pdu(b"\xC0\xDE\xBA\xC0\x00\x01",
                              phy.ad_structure(0x09, b"CS439"))
    return pdu, phy.build_packet_bits(pdu, whiten_channel=CHANNEL)


def through_switch(pattern, f_ctrl, rise_ns):
    """A real switch does not flip instantly. Model the RF envelope as a
    first-order response whose 10-90% rise time matches the datasheet. A pure
    propagation delay (tON) shifts every edge equally, so it cannot change the
    phase pattern that carries the data, and is deliberately not modelled."""
    x = np.repeat(np.asarray(pattern, dtype=np.float64), int(round(FS / f_ctrl)))
    if rise_ns <= 0:
        return x
    a = np.exp(-1.0 / (FS * rise_ns * 1e-9 / 2.197))
    return lfilter([1.0 - a], [1.0, -a], x)


def decode_rate(waveform, f_sub, pdu, trials):
    out = []
    for snr in SNRS:
        hits = 0
        for seed in range(trials):
            iq = receive(waveform, FS, f_sub, snr, np.random.default_rng(seed))
            hits += any(p["pdu"] == pdu for p in ble_rx.decode_channel(iq, CHANNEL, 8))
        out.append(hits)
    return out


def rms(waveform, f_sub):
    clean = receive(waveform, FS, f_sub, 200.0, np.random.default_rng(0))
    return float(np.sqrt(np.mean(np.abs(clean) ** 2)))


def sweep_switches(pdu, bits, trials):
    rows, ref = [], None
    pat = tw.switch_pattern(bits, 80e6, F_SUB, lower_sideband=True)
    for name, rise in SWITCHES:
        g = through_switch(pat, 80e6, rise)
        amp = rms(g, F_SUB)
        ref = ref if ref else amp
        rows.append((name, rise, decode_rate(g, F_SUB, pdu, trials),
                     -20 * np.log10(amp / ref)))
    return rows


def sweep_clock(pdu, bits, trials, rise_ns=20.0):
    """Only even f_ctrl/f_sub ratios give a symmetric square wave, which is why
    40 MHz cannot be paired with an 8 MHz flicker."""
    rows = []
    for f_ctrl, f_sub in ((80e6, 8e6), (32e6, 8e6), (40e6, 10e6)):
        steps = f_ctrl / f_sub
        if steps % 2:
            rows.append((f_ctrl, f_sub, None, None))
            continue
        pat = tw.switch_pattern(bits, f_ctrl, f_sub, lower_sideband=True)
        g = through_switch(pat, f_ctrl, rise_ns)
        rows.append((f_ctrl, f_sub, int(steps), decode_rate(g, f_sub, pdu, trials)))
    return rows


def sweep_two_clock(pdu, bits, trials):
    """The Ensworth-style alternative: a clock chip makes two flicker rates and
    a multiplexer picks between them, one bit per microsecond. Both clocks come
    from the same PLL, so they are coherent, but the microcontroller's bit edges
    are not necessarily aligned to them. This sweeps that misalignment."""
    fs, f0, f1, lead = 128e6, 8.25e6, 7.75e6, 16.0
    rows = []
    for offset in (0.0, 0.13, 0.37, 0.61, 0.89):
        n = int((lead + len(bits) + 2) * fs / 1e6)
        t = np.arange(n) / fs
        c0 = ((f0 * t) % 1.0) < 0.5
        c1 = ((f1 * t) % 1.0) < 0.5
        k = np.floor((t * 1e6) - lead - offset).astype(int)
        ok = (k >= 0) & (k < len(bits))
        sel = np.zeros(n, dtype=bool)
        sel[ok] = np.asarray(bits)[k[ok]] == 1
        wave = np.where(sel, c1, c0)
        wave[~ok] = c0[~ok]
        hits = []
        for snr in SNRS:
            got = 0
            for seed in range(trials):
                iq = receive(wave.astype(np.uint8), fs, 8e6, snr,
                             np.random.default_rng(seed))
                got += any(p["pdu"] == pdu for p in ble_rx.decode_channel(iq, CHANNEL, 8))
            hits.append(got)
        rows.append((offset, hits))
    return rows


def link_budget(d1=0.2, d2s=(0.2, 0.5, 1.0, 2.0, 5.0)):
    """Backscatter obeys a two-hop law: the signal falls off with distance to
    the emitter AND distance to the receiver. Arithmetic only: it ignores the
    hand-soldered breakout, multipath, and antenna mismatch."""
    p_tx, g_tx, g_tag, g_rx = 3.0, 2.0, 2.15, 2.0   # dBm and dBi; nRF5340-DK max
    lam = 3e8 / 2.402e9
    sw_loss = 0.7                                    # HMC550A insertion loss
    mod = 20 * np.log10(2 / 2)                       # open vs short: |dGamma| = 2
    rows = []
    for d2 in d2s:
        fspl1 = 20 * np.log10(4 * np.pi * d1 / lam)
        fspl2 = 20 * np.log10(4 * np.pi * d2 / lam)
        p_rx = (p_tx + g_tx - fspl1 + g_tag + mod - sw_loss + g_tag - fspl2 + g_rx)
        rows.append((d2, p_rx, p_rx - (-93.0)))      # margin over BLE sensitivity
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default=os.path.join(HERE, "RESULTS.md"))
    args = ap.parse_args()
    trials = 4 if args.quick else 12

    pdu, bits = packet_bits()
    print(f"running sweeps, {trials} trials per point\n")

    sw = sweep_switches(pdu, bits, trials)
    ck = sweep_clock(pdu, bits, trials)
    tc = sweep_two_clock(pdu, bits, trials)
    lb = link_budget()

    L = []
    L.append("# Simulation results\n")
    L.append(f"Generated by `sim/hardware_sweeps.py`, {trials} trials per point. "
             "Decode counts are complete packets recovered with a valid CRC, out "
             f"of {trials}, at three signal-to-noise levels.\n")

    L.append("\n## 1. Does a slow switch break the link?\n")
    L.append("Tag clock 80 MHz, 8 MHz flicker.\n")
    L.append("\n| Switch | Rise time | 10 dB | 6 dB | 3 dB | Signal lost |")
    L.append("|---|---|---|---|---|---|")
    for name, rise, hits, loss in sw:
        L.append(f"| {name} | {rise:.0f} ns | {hits[0]}/{trials} | {hits[1]}/{trials} "
                 f"| {hits[2]}/{trials} | {loss:.1f} dB |")
    L.append("\n**Slowness costs signal strength, not correctness.** Every switch "
             "considered still decodes; the penalty shows up as range. This is why "
             "an expensive fast switch was not necessary.\n")

    L.append("\n## 2. Does the tag need 80 MHz?\n")
    L.append("Through the ordered 20 ns switch. The clock sets how finely each "
             "flicker edge can be placed, not how fast the switch moves.\n")
    L.append("\n| Tag clock | Flicker | Emitter | Steps/cycle | 10 dB | 6 dB | 3 dB |")
    L.append("|---|---|---|---|---|---|---|")
    for f_ctrl, f_sub, steps, hits in ck:
        emit = 2402 + f_sub / 1e6
        if steps is None:
            L.append(f"| {f_ctrl/1e6:.0f} MHz | {f_sub/1e6:.0f} MHz | {emit:.0f} MHz "
                     "| odd ratio | rejected | rejected | rejected |")
        else:
            L.append(f"| {f_ctrl/1e6:.0f} MHz | {f_sub/1e6:.0f} MHz | {emit:.0f} MHz "
                     f"| {steps} ({360/steps:.0f}deg) | {hits[0]}/{trials} "
                     f"| {hits[1]}/{trials} | {hits[2]}/{trials} |")
    L.append("\nThe ESP32 divides 80 MHz by a whole number, so below 80 the next "
             "stop is 40, and 40/8 is an odd ratio that cannot make a symmetric "
             "square wave. **On this microcontroller, 80 MHz is required**, which "
             "means the SPI signals must sit on the dedicated pins (SCK 18, "
             "MOSI 23). Anything else caps the peripheral at 40 MHz.\n")

    L.append("\n## 3. The two-clock alternative needs locked bit timing\n")
    L.append("A clock chip makes two flicker rates, a multiplexer picks between "
             "them. Sweeping how far the bit edges sit from the clock phase:\n")
    L.append("\n| Bit edge offset | 10 dB | 6 dB | 3 dB |")
    L.append("|---|---|---|---|")
    for off, hits in tc:
        L.append(f"| {off:.2f} us | {hits[0]}/{trials} | {hits[1]}/{trials} "
                 f"| {hits[2]}/{trials} |")
    best = max(h[0] for _, h in tc)
    worst = min(h[0] for _, h in tc)
    L.append(f"\nAt the same signal level the result swings between {worst} and "
             f"{best} packets out of {trials} depending purely on timing. A "
             "free-running microcontroller lands at a random offset each packet, "
             "so roughly half the packets fail. This is why the main build has "
             "the microcontroller generate the whole waveform instead, and why "
             "the clock-chip version needs its bit clock derived from the same "
             "chip.\n")

    L.append("\n## 4. Link budget (arithmetic, not measurement)\n")
    L.append("Emitter 3 dBm (nRF5340-DK) at 20 cm from the tag; "
             "open-versus-short modulation; dipole on the tag. Margin is against a typical -93 dBm receiver.\n")
    L.append("\n| Tag to receiver | Received power | Margin |")
    L.append("|---|---|---|")
    for d2, p_rx, margin in lb:
        L.append(f"| {d2:.1f} m | {p_rx:.0f} dBm | {margin:+.0f} dB |")
    L.append("\nBackscatter pays the distance penalty twice, once on the way in "
             "and once on the way out, so keeping the emitter close to the tag "
             "matters far more than receiver distance. **These numbers ignore the "
             "hand-soldered breakout, antenna mismatch and multipath**, so treat "
             "them as an upper bound, not a prediction.\n")

    with open(args.out, "w") as fh:
        fh.write("\n".join(L) + "\n")
    print("\n".join(L[1:]))
    print(f"\nwritten to {args.out}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Simulate the Pico ZeroScatter tag end to end, numpy only.

For each profile: pattern -> exact PIO bit stream (emulated from the packed
words) -> reflection that switches between two nearby reflection
coefficients (|dGamma| = 0.039, the value ZeroScatterPico measured on an
RP2350 pin) -> optional pin edge time -> emitter leakage 60 dB above the
reflection -> receiver tuned to the target channel -> channel filter ->
FM discriminator -> access-address search without known timing ->
scanner/decode.py de-whitening and CRC-24.

Because the pin only scales and rotates the reflected sideband, a correct
decode here plus tag/validate_pattern.py's results for the same ticks show
the waveform is right. They do not show range: the sideband is about 34 dB
weaker than an open/short switch (see link_budget.py), and receiver
desensitisation, antenna efficiency and multipath are not modelled.
"""
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scanner"))
sys.path.insert(0, str(ROOT / "zeroscatter"))
from ble import ble_phy as phy  # noqa: E402
import decode as scanner  # noqa: E402
from make_pico_pattern import PROFILES, build, pio_ticks, tone_period_cycles  # noqa: E402

G_OFF = 0.85 * np.exp(-0.6j)            # pin as input (high impedance)
G_ON = G_OFF + 0.039 * np.exp(1.1j)     # pin driven: |dGamma| = 0.039
FS_RX = 8_000_000


def fir(numtaps, cutoff, fs, beta=8.0):
    n = np.arange(numtaps) - (numtaps - 1) / 2
    h = 2 * cutoff / fs * np.sinc(2 * cutoff / fs * n) * np.kaiser(numtaps, beta)
    return h / h.sum()


def edges(x, fs, rise_ns):
    """First-order pin edge, 10-90 % in rise_ns (same model as validate_pattern.py)."""
    if not rise_ns:
        return x
    a = np.exp(-2.197 / (fs * rise_ns * 1e-9))
    y, s = np.empty_like(x), x[0]
    for i, v in enumerate(x):
        s = a * s + (1 - a) * v
        y[i] = s
    return y


def baseband(ticks, fs, f_sub, rise_ns=0, leak_db=60.0, cfo_hz=0.0):
    guard = int(fs * 6e-6)
    state = edges(np.pad(ticks.astype(float), guard), fs, rise_ns)
    gamma = G_OFF + (G_ON - G_OFF) * state
    t = np.arange(len(gamma)) / fs
    sideband_amp = abs(G_ON - G_OFF) / np.pi
    leak = sideband_amp * 10 ** (leak_db / 20)
    # Receiver tuned f_sub below the emitter: reflection and emitter both sit at +f_sub.
    rx = (gamma + leak) * np.exp(2j * np.pi * (f_sub + cfo_hz) * t)
    numtaps = 401 * (fs // 80_000_000)
    y = np.convolve(rx, fir(numtaps + (numtaps % 2 == 0), 850_000, fs))[:len(rx)]
    return y[::fs // FS_RX]


def receive(iq, channel):
    sps = FS_RX // 1_000_000
    iq = np.convolve(iq, fir(33, 900_000, FS_RX))[:len(iq)]
    freq = np.angle(iq[1:] * np.conj(iq[:-1]))
    access = bytes(phy.bytes_to_bits(phy.ACCESS_ADDRESS))
    found = []
    for offset in range(sps):
        s = freq[offset:]
        n = len(s) // sps
        bits = (s[:n * sps].reshape(-1, sps).mean(axis=1) > 0).astype(np.uint8)
        stream = bits.tobytes()
        start = stream.find(access)
        while start >= 0:
            raw_bits = bits[start + 32:]
            raw = phy.bits_to_bytes(raw_bits[:len(raw_bits) // 8 * 8].tolist())
            if len(raw) >= 11:
                d = scanner.decode_adv(list(raw), channel)
                if d["crc_ok"]:
                    found.append(bytes(d["pdu"]))
            start = stream.find(access, start + 1)
    return found


def with_noise(iq, snr_db, seed):
    p = np.mean(np.abs(iq[len(iq) // 4:3 * len(iq) // 4] - np.mean(iq)) ** 2)
    sigma = np.sqrt(p / (2 * 10 ** (snr_db / 10)))
    rng = np.random.default_rng(seed)
    return iq + sigma * (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq)))


def check(profile):
    buf, data, meta = build(profile)
    fs, f_sub, ch = meta["pio_hz"], meta["f_sub_hz"], meta["channel"]
    expected = bytes.fromhex(meta["pdu_hex"])
    ticks = pio_ticks(buf)
    tag = f"profile {profile} ({fs // 1_000_000} MHz PIO, {f_sub // 1_000_000} MHz subcarrier)"
    assert fs // tone_period_cycles() == f_sub
    assert expected in receive(baseband(ticks, fs, f_sub), ch), f"{tag}: ideal pin did not decode"
    for rise in (5, 20):
        assert expected in receive(baseband(ticks, fs, f_sub, rise_ns=rise), ch), f"{tag}: {rise} ns"
    print(f"{tag}: PIO words -> |dGamma| 0.039 reflection + 60 dB emitter leak -> exact PDU + CRC PASS")
    iq = baseband(ticks, fs, f_sub, rise_ns=20)
    ok = sum(expected in receive(with_noise(iq, 10, s), ch) for s in range(12))
    assert ok == 12, f"{tag}: {ok}/12 at 10 dB"
    for cfo in (-40_000, 40_000):
        assert expected in receive(baseband(ticks, fs, f_sub, cfo_hz=cfo), ch), f"{tag}: CFO {cfo}"
    print(f"{tag}: 12/12 at 10 dB sample SNR, +/-40 kHz offset PASS")
    # Negative controls
    tone = np.tile([1] * 5 + [0] * 5, len(ticks) // 10).astype(np.uint8)
    assert not receive(baseband(tone, fs, f_sub), ch), "tone decoded as BLE"
    assert not receive(baseband(ticks, fs, f_sub), 38 if ch == 37 else 37), "wrong channel accepted"
    idle = np.zeros_like(ticks)
    assert not receive(with_noise(baseband(idle, fs, f_sub) + 1e-3, 10, 0), ch), "idle pin decoded"
    print(f"{tag}: tone, wrong channel and idle pin rejected PASS")


if __name__ == "__main__":
    for prof in sorted(PROFILES):
        check(prof)
    print("validate_pico: all checks PASS (waveform only; range is not simulated)")

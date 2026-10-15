"""Sampled BLE 1M GFSK phase, BT=0.5, modulation index h=0.5.

Bluetooth LE Radio Physical Layer 3.1: one = positive frequency deviation.
https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/Core-62/out/en/low-energy-controller/radio-physical-layer-specification.html
"""
import numpy as np


def phase(bits, fs=80_000_000):
    sps = int(fs // 1_000_000)
    if fs % 1_000_000 or sps < 8:
        raise ValueError("sample clock must be a multiple of 1 MHz, >=8 MHz")
    data = np.asarray(bits)
    if not len(data) or np.any((data != 0) & (data != 1)):
        raise ValueError("expected nonempty binary data")
    nrz = np.repeat(2.0 * data - 1.0, sps)
    # Unit-area Gaussian impulse response; B is the 3 dB power bandwidth.
    # Symmetric offline convolution avoids introducing a symbol delay.
    t = np.arange(-2 * sps, 2 * sps + 1) / sps
    kernel = np.exp(-2.0 * (np.pi * 0.5 * t) ** 2 / np.log(2.0))
    kernel /= kernel.sum()
    shaped = np.convolve(np.pad(nrz, (2 * sps, 2 * sps), mode="edge"),
                         kernel, mode="valid")
    increments = 2 * np.pi * 250_000.0 * shaped / fs
    # Phase at each tick boundary; zero-order hold starts at that boundary.
    return np.concatenate(([0.0], np.cumsum(increments[:-1])))


def _self_test():
    for bit, sign in [(0, -1), (1, 1)]:
        p = phase([bit] * 8)
        deviation = np.diff(p).mean() * 80_000_000 / (2 * np.pi)
        assert abs(deviation - sign * 250_000) < 0.001
    print("gfsk: frequency sign and deviation PASS")


if __name__ == "__main__":
    _self_test()

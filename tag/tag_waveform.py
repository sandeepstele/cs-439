"""Generate switch samples. SPI sends each stored byte MSB first.

The real waveform cos(2*pi*f_sub*t - phi_BLE) has a negative-frequency
component exp(-j*2*pi*f_sub*t + j*phi_BLE). Translating a carrier DOWN by
f_sub therefore preserves the desired BLE phase. Using +phi in the cosine
would invert every demodulated BLE bit on the lower sideband.
"""
import numpy as np
from ble.gfsk import phase


def switch_pattern(bits, f_ctrl=80_000_000, f_sub=8_000_000):
    if f_sub <= 0 or f_ctrl % f_sub or (f_ctrl // f_sub) % 2:
        raise ValueError("control/subcarrier ratio must be an even integer")
    if f_sub < 8_000_000:
        raise ValueError("bench configuration requires >=8 MHz carrier separation")
    trajectory = phase(bits, f_ctrl)
    angle = 2 * np.pi * f_sub * np.arange(len(trajectory)) / f_ctrl - trajectory
    return (np.cos(angle) >= 0).astype(np.uint8)


def pack(pattern):
    pattern = np.asarray(pattern)
    if np.any((pattern != 0) & (pattern != 1)) or len(pattern) % 8:
        raise ValueError("SPI pattern must contain whole octets of binary ticks")
    return np.packbits(pattern, bitorder="big").tobytes()


def unpack(data):
    return np.unpackbits(np.frombuffer(data, dtype=np.uint8), bitorder="big")


def _self_test():
    assert pack([1, 0, 0, 0, 0, 0, 0, 1]) == b"\x81"
    assert pack(unpack(b"\x96\x01")) == b"\x96\x01"
    for clock, sub in [(40_000_000, 8_000_000), (80_000_000, 0)]:
        try:
            switch_pattern([0, 1] * 8, clock, sub)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid clock accepted")
    print("tag_waveform: SPI packing and clock guards PASS")


if __name__ == "__main__":
    _self_test()

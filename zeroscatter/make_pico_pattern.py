#!/usr/bin/env python3
"""Pattern files for the Raspberry Pi Pico 2 ZeroScatter tag.

Reuses the CS439 packet generator (tag/make_tag_pattern.py), which already
matches the Bluetooth SIG sample data and decodes in simulation. Only the
packing changes. The Pico's PIO shifts each 32-bit word out most significant
bit first, one bit per PIO clock, and the DMA reads words from memory
little-endian, so every group of 4 bytes is stored reversed. One zero word is
appended so the pin is left as an input (high impedance) after each packet.

    python3 zeroscatter/make_pico_pattern.py               # profile A (default)
    python3 zeroscatter/make_pico_pattern.py --profile B   # 16 MHz subcarrier

Profile A: PIO at 80 MHz, 8 MHz subcarrier, emitter 2410 MHz. This is the
exact waveform the ESP32-C6 tag replays (byte-identical before packing).
Profile B: PIO at 160 MHz, 16 MHz subcarrier, emitter 2418 MHz. Same 10
timing steps per subcarrier cycle; the carrier sits twice as far from
channel 37, which should reduce the receiver desensitisation seen on the bench.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ble import ble_phy as phy  # noqa: E402
from tag.make_tag_pattern import generate  # noqa: E402
from tag.tag_waveform import unpack  # noqa: E402

PROFILES = {
    "A": dict(pio_hz=80_000_000, f_sub=8_000_000, sysclk_hz=160_000_000),
    "B": dict(pio_hz=160_000_000, f_sub=16_000_000, sysclk_hz=160_000_000),
}
ESP32_PATTERN = ROOT / "tag/esp32/tag_pattern.bin"


def to_pio_words(data):
    """SPI-order bytes (MSB first) -> words for DMA + PIO, plus one idle word."""
    if len(data) % 4:
        raise ValueError("pattern length must be a whole number of 32-bit words")
    out = bytearray()
    for i in range(0, len(data), 4):
        out += data[i:i + 4][::-1]
    return bytes(out) + bytes(4)


def pio_ticks(buf):
    """Emulate the hardware: DMA reads little-endian words, OUT shifts left."""
    words = np.frombuffer(buf, dtype="<u4")
    shifts = np.arange(31, -1, -1, dtype=np.uint32)
    return ((words[:, None] >> shifts) & 1).astype(np.uint8).reshape(-1)


def tone_period_cycles():
    """The tone program is set(pindirs,1)[4]; set(pindirs,0)[4]."""
    return (1 + 4) + (1 + 4)


def build(profile="A", name="CS439", address=phy.DEFAULT_ADDRESS, channel=37):
    p = PROFILES[profile]
    if p["sysclk_hz"] % p["pio_hz"]:
        raise ValueError("PIO clock must divide the system clock exactly")
    if p["pio_hz"] // tone_period_cycles() != p["f_sub"]:
        raise ValueError("tone program period does not match the subcarrier")
    _, data, meta = generate(name, address, channel, p["pio_hz"], p["f_sub"])
    buf = to_pio_words(data)
    ticks = pio_ticks(buf)
    intended = unpack(data)
    if not (np.array_equal(ticks[:len(intended)], intended) and not ticks[len(intended):].any()):
        raise AssertionError("PIO packing changes the intended switching ticks")
    meta.update(profile=profile, pio_hz=p["pio_hz"], sysclk_hz=p["sysclk_hz"],
                pio_words=len(buf) // 4, pin_states="output = 1, input = 0",
                pico_bin_sha256=hashlib.sha256(buf).hexdigest(),
                emitter_mhz=meta["emitter_hz"] // 1_000_000,
                emitter_start_channel=meta["emitter_hz"] // 1_000_000 - 2400,
                scanner_filter=address.replace(":", "").lower())
    return buf, data, meta


def _self_test():
    assert to_pio_words(bytes([0x80, 0, 0, 1]))[:4] == bytes([1, 0, 0, 0x80])
    t = pio_ticks(to_pio_words(bytes([0x80, 0, 0, 1])))
    assert t[0] == 1 and t[31] == 1 and t[1:31].sum() == 0 and not t[32:].any()
    for prof in PROFILES:
        buf, data, meta = build(prof)
        assert len(buf) == len(data) + 4
    _, data, _ = build("A")
    if ESP32_PATTERN.exists():
        assert data == ESP32_PATTERN.read_bytes(), "profile A differs from the ESP32 tag pattern"
    print("make_pico_pattern: packing, PIO emulation and tone period PASS"
          + (" (profile A == validated ESP32 pattern)" if ESP32_PATTERN.exists() else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", choices=sorted(PROFILES), default="A")
    ap.add_argument("--name", default="CS439")
    ap.add_argument("--address", default=phy.DEFAULT_ADDRESS)
    ap.add_argument("--channel", type=int, choices=[37, 38, 39], default=37)
    ap.add_argument("--out-dir", type=Path, default=ROOT / "zeroscatter/pico")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        _self_test()
        return
    buf, data, meta = build(a.profile, a.name, a.address, a.channel)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "pattern.bin").write_bytes(buf)
    (a.out_dir / "pattern.json").write_text(json.dumps(meta, indent=2) + "\n")
    same = a.profile == "A" and ESP32_PATTERN.exists() and data == ESP32_PATTERN.read_bytes()
    print(f"profile {a.profile}: {meta['ticks']} ticks at {meta['pio_hz'] // 1_000_000} MHz = "
          f"{meta['airtime_us']:.1f} us, {meta['pio_words']} words ({len(buf)} bytes)")
    print(f"PDU {meta['pdu_hex']}  CRC {meta['crc_hex']}")
    print(f"emitter: start_channel {meta['emitter_start_channel']} ({meta['emitter_mhz']} MHz); "
          f"scanner: rx {meta['channel']} filter {meta['scanner_filter']}")
    if same:
        print("same switching ticks as the validated ESP32-C6 tag pattern")
    print(f"wrote {a.out_dir / 'pattern.bin'} and pattern.json")


if __name__ == "__main__":
    main()

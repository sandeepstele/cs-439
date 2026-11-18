#!/usr/bin/env python3
"""Check the tag's on-chip packet builder (files/tag_packet.h) against Python.

Compiles the header with the host C compiler, builds packets and switch
patterns for several names on channels 37 and 38, and compares them with
tag/make_tag_pattern.py's output tick for tick. Ticks where the ideal waveform
sits exactly on a zero crossing (ties, see tag_packet.h) may differ; every other
tick must match. Each C pattern is then decoded by the simulated receiver in
tag/validate_pattern.py.

    python3 tag/check_c_generator.py

Needs numpy, scipy and a C compiler (cc). The firmware repeats the comparison
on the chip at every boot, against its compiled-in Python pattern.
"""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np  # noqa: E402
from ble import ble_phy as phy  # noqa: E402
from tag.make_tag_pattern import generate  # noqa: E402
from tag.tag_waveform import pack, switch_pattern  # noqa: E402
from tag.validate_pattern import recovered  # noqa: E402

NAMES = ["CS439", "CS439 24.5C", "CS439 -3.0C", "A", "hello world 123", "Z" * 26]
CHANNELS = [37, 38]

DRIVER = r"""
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include "tag_packet.h"
static tp_tables tables;
static const uint8_t ADDR[6] = {0x01, 0x02, 0x03, 0x04, 0x05, 0xc6};
int main(int argc, char **argv) {
  tp_init(&tables);
  uint8_t packet[TP_MAX_PACKET], pattern[TP_MAX_PATTERN_BYTES], ties[TP_MAX_PATTERN_BYTES];
  uint8_t extra[TP_TEMP_AD_LEN];
  size_t len = argc > 4 ? (tp_temp_ad((int16_t)atoi(argv[4]), extra),
                           tp_build_packet_ad(argv[1], extra, sizeof extra, ADDR, atoi(argv[2]), packet))
                        : tp_build_packet(argv[1], ADDR, atoi(argv[2]), packet);
  if (!len) { fprintf(stderr, "rejected\n"); return 2; }
  clock_t c0 = clock();
  size_t bytes = tp_build_pattern(&tables, packet, len, pattern, ties);
  double ms = 1000.0 * (clock() - c0) / CLOCKS_PER_SEC;
  for (size_t i = 0; i < len; ++i) printf("%02x", packet[i]);
  printf(" %.3f\n", ms);
  FILE *f = fopen(argv[3], "wb");
  fwrite(pattern, 1, bytes, f);
  fwrite(ties, 1, bytes, f);
  fclose(f);
  return 0;
}
"""


def build(tmp):
    src, exe = tmp / "driver.c", tmp / "driver"
    src.write_text(DRIVER)
    subprocess.run(["cc", "-std=c99", "-O2", "-ffp-contract=off", "-I", str(ROOT / "files"),
                    str(src), "-o", str(exe), "-lm"], check=True)
    return exe


def c_pattern(exe, tmp, name, channel, centi=None):
    out = tmp / "pattern.bin"
    args = [str(exe), name, str(channel), str(out)] + ([str(centi)] if centi is not None else [])
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode:
        return None, None, None
    packet_hex, ms = r.stdout.split()
    raw = out.read_bytes()
    return packet_hex, (raw[:len(raw) // 2], raw[len(raw) // 2:]), float(ms)


def _self_test():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        exe = build(tmp)
        fails = 0
        for ch in CHANNELS:
            for name in NAMES:
                _, py_data, meta = generate(name, phy.DEFAULT_ADDRESS, ch, 80_000_000, 8_000_000)
                packet_hex, (c_data, ties), ms = c_pattern(exe, tmp, name, ch)
                same_packet = packet_hex == meta["packet_hex"]
                bits = lambda b: np.unpackbits(np.frombuffer(b, np.uint8))
                differ = bits(c_data) != bits(py_data)
                at_ties = int(np.count_nonzero(differ & (bits(ties) == 1)))
                elsewhere = int(np.count_nonzero(differ)) - at_ties
                got = [r for r in recovered(c_data, ch, rise_ns=20) if r["name"] == name]
                ok = same_packet and len(c_data) == len(py_data) and elsewhere == 0 and got
                fails += not ok
                print(f"  {'PASS' if ok else 'FAIL'}  ch{ch} {name!r:24} packet {'same' if same_packet else 'DIFFERENT'}, "
                      f"{len(c_data)} bytes; of {len(c_data) * 8} ticks {elsewhere} differ, {at_ties} differ at ties "
                      f"({int(bits(ties).sum())} ties); receiver {'decodes it' if got else 'FAILS'}; {ms:.2f} ms")
        # name plus Environmental Sensing service data carrying a temperature
        for ch, name, centi in [(37, "CS439", 2437), (37, "CS439", -350), (38, "CS439", 0), (37, "T" * 20, 3000)]:
            ad = phy.ad_structure(1, b"\x04") + phy.ad_structure(9, name.encode()) + \
                phy.ad_structure(0x16, b"\x1a\x18" + centi.to_bytes(2, "little", signed=True))
            pdu = phy.adv_nonconn_pdu(phy.DEFAULT_ADDRESS, ad)
            packet = phy.build_packet(pdu, ch)
            py_data = pack(switch_pattern(phy.bytes_to_bits(packet)))
            packet_hex, (c_data, ties), ms = c_pattern(exe, tmp, name, ch, centi)
            bits = lambda b: np.unpackbits(np.frombuffer(b, np.uint8))
            differ = bits(c_data) != bits(py_data)
            elsewhere = int(np.count_nonzero(differ & (bits(ties) == 0)))
            got = [r for r in recovered(c_data, ch, rise_ns=20) if r["name"] == name and r["crc_ok"]]
            ok = packet_hex == packet.hex() and elsewhere == 0 and got
            fails += not ok
            print(f"  {'PASS' if ok else 'FAIL'}  ch{ch} {name!r:24} + temperature {centi / 100:+.2f} C: packet "
                  f"{'same' if packet_hex == packet.hex() else 'DIFFERENT'}, {elsewhere} ticks differ outside ties; "
                  f"receiver {'decodes it' if got else 'FAILS'}")
        too_long = c_pattern(exe, tmp, "N" * 21, 37, 100)[0] is None
        fails += not too_long
        print(f"  {'PASS' if too_long else 'FAIL'}  rejects a 21-character name with service data (over 31 AD bytes)")
        for bad in ["", "x" * 27, "café"]:
            rejected = c_pattern(exe, tmp, bad, 37)[0] is None
            fails += not rejected
            print(f"  {'PASS' if rejected else 'FAIL'}  rejects {bad!r:30}")
    print("check_c_generator: " + ("ALL PASS" if not fails else f"{fails} FAILED"))
    return fails == 0


if __name__ == "__main__":
    sys.exit(0 if _self_test() else 1)

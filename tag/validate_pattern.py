#!/usr/bin/env python3
"""Validate actual packed SPI bytes through a simulated lower-sideband receiver.

This receiver starts with time-domain switch levels, models optional switch
rise time, mixes the lower sideband to baseband and applies a causal channel
filter. It locates the access address without being given packet timing or
payload. Byte decoding and CRC checking use the existing scanner decoder.
This establishes software consistency, not RF conformance or measured range.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

import numpy as np
from scipy.signal import firwin, lfilter, resample_poly

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ble import ble_phy as phy
from ble.gfsk import _self_test as gfsk_test
from tag.tag_waveform import unpack, pack, switch_pattern, _self_test as waveform_test
from tag.make_tag_pattern import generate
sys.path.insert(0, str(ROOT / "scanner"))
import decode as scanner


def lower_sideband(data, fs=80_000_000, f_sub=8_000_000, rise_ns=0):
    ticks = unpack(data)
    guard = int(fs * 6e-6)
    # Open/short reflection idealization: opposite real reflection coefficients.
    reflection = np.pad(2.0 * ticks - 1.0, (guard, guard), constant_values=0)
    if rise_ns:
        a = np.exp(-2.197 / (fs * rise_ns * 1e-9))
        reflection = lfilter([1 - a], [1, -a], reflection)
    time = np.arange(len(reflection)) / fs
    mixed = reflection * np.exp(2j * np.pi * f_sub * time)
    filt = firwin(401, 850_000, fs=fs, window=("kaiser", 8.0))
    return resample_poly(lfilter(filt, [1.0], mixed), 1, 10), fs / 10


def receive(iq, fs, channel):
    sps = int(round(fs / 1_000_000))
    # Receiver bandwidth limits signal AND added noise before discrimination.
    iq = lfilter(firwin(33, 900_000, fs=fs), [1.0], iq)
    # No transmitter phase trajectory, packet offset or expected PDU is used.
    frequency = np.angle(iq[1:] * np.conj(iq[:-1]))
    access = np.asarray(phy.bytes_to_bits(phy.ACCESS_ADDRESS))
    results = []
    for offset in range(sps):
        samples = frequency[offset:]
        count = len(samples) // sps
        bits = (samples[:count*sps].reshape(-1, sps).mean(axis=1) > 0).astype(np.uint8)
        for start in range(max(0, len(bits) - 32)):
            if not np.array_equal(bits[start:start+32], access):
                continue
            raw_bits = bits[start+32:]
            raw = phy.bits_to_bytes(raw_bits[:len(raw_bits)//8*8].tolist())
            if len(raw) < 11:
                continue
            decoded = scanner.decode_adv(list(raw), channel)
            if decoded["crc_ok"]:
                results.append(decoded)
    return results


def recovered(data, channel=37, rise_ns=20, snr_db=None, seed=0, cfo_hz=0):
    iq, fs = lower_sideband(data, rise_ns=rise_ns)
    if cfo_hz:
        iq *= np.exp(2j * np.pi * cfo_hz * np.arange(len(iq)) / fs)
    if snr_db is not None:
        # Complex sample SNR at the receiver output, before discrimination.
        power = np.mean(np.abs(iq[len(iq)//4:3*len(iq)//4])**2)
        sigma = np.sqrt(power / (2 * 10**(snr_db / 10)))
        rng = np.random.default_rng(seed)
        iq += sigma * (rng.standard_normal(len(iq)) + 1j*rng.standard_normal(len(iq)))
    return receive(iq, fs, channel)


def validate(header):
    text = header.read_text()
    array = text.split("static const uint8_t tag_pattern[TAG_PATTERN_BYTES] = {", 1)[1]
    data = bytes(int(x, 16) for x in re.findall(r"0x([0-9a-fA-F]{2})", array))
    metadata = json.loads(header.with_suffix(".json").read_text())
    assert data == header.with_suffix(".bin").read_bytes(), "header differs from packed .bin"
    assert hashlib.sha256(data).hexdigest() == metadata["pattern_sha256"]
    assert len(data) == metadata["pattern_bytes"]
    assert len(data)*8 == metadata["ticks"]
    # These are the physically supported settings tested by this harness.
    assert metadata["f_ctrl_hz"] == 80_000_000 and metadata["f_sub_hz"] == 8_000_000
    for macro, key in [("TAG_PATTERN_BITS", "ticks"), ("TAG_PATTERN_TICKS", "ticks"),
                       ("TAG_PATTERN_BYTES", "pattern_bytes"), ("TAG_F_CTRL_HZ", "f_ctrl_hz"),
                       ("TAG_F_SUB_HZ", "f_sub_hz"), ("TAG_CHANNEL", "channel")]:
        assert int(re.search(rf"^#define {macro} (\d+)u$", text, re.M)[1]) == metadata[key]
    expected = bytes.fromhex(metadata["pdu_hex"])
    channel = metadata["channel"]
    regenerated, regenerated_data, regenerated_metadata = generate(
        metadata["name"], metadata["address"], channel,
        metadata["f_ctrl_hz"], metadata["f_sub_hz"])
    assert regenerated == text and regenerated_data == data and regenerated_metadata == metadata
    expected_ticks = switch_pattern(phy.bytes_to_bits(phy.build_packet(expected, channel)))
    assert np.array_equal(unpack(data), expected_ticks), "SPI byte order changes intended ticks"
    results = recovered(data, channel, rise_ns=0)
    assert any(bytes(p["pdu"]) == expected for p in results), "ideal switch did not decode"
    results = recovered(data, channel, rise_ns=20)
    assert any(bytes(p["pdu"]) == expected and p["name"] == metadata["name"] and
               p["addr"].upper() == metadata["address"] for p in results), "20 ns switch did not decode"
    print("generated header -> packed SPI -> lower sideband -> scanner decoder: exact PDU + CRC PASS")
    successes = 0
    for seed in range(12):
        results = recovered(data, channel, snr_db=10, seed=seed)
        successes += any(bytes(p["pdu"]) == expected for p in results)
    assert successes == 12, f"only {successes}/12 packets at 10 dB sample SNR"
    print("20 ns switch + 10 dB baseband sample SNR: 12/12 seeded trials PASS")
    for cfo in [-40_000, 40_000]:
        assert any(bytes(p["pdu"]) == expected for p in recovered(data, channel, cfo_hz=cfo))
    print("carrier offsets -40/+40 kHz: PASS")
    assert not recovered(data, 38 if channel == 37 else 37), "wrong whitening channel accepted"
    # Conjugation emulates the wrong GFSK sign on the selected sideband.
    iq, fs = lower_sideband(data)
    assert not receive(np.conj(iq), fs, channel), "wrong sideband sign accepted"
    reversed_bytes = np.packbits(unpack(data).reshape(-1,8)[:, ::-1], bitorder="big").tobytes()
    assert not np.array_equal(unpack(reversed_bytes), expected_ticks)
    # Byte reversal can retain a decodable fundamental in this oversampled
    # waveform; CRC failure is not a reliable packing-order test. Check exact
    # ticks above, and separately require rejection of a corrupted BLE payload.
    corrupt = bytearray(phy.build_packet(expected, channel))
    corrupt[15] ^= 0x04
    assert not recovered(pack(switch_pattern(phy.bytes_to_bits(corrupt))), channel)
    tone = pack(np.tile([1]*5+[0]*5, metadata["ticks"] // 10))
    assert not recovered(tone, channel), "placeholder decoded as BLE"
    print("SPI packing: header reproduces every intended tick PASS")
    print("negative controls (channel, phase sign, payload corruption, placeholder): rejected PASS")
    return metadata


def _self_test():
    phy._self_test()
    gfsk_test()
    waveform_test()
    scanner._self_test()
    for name, address, ch, clock, sub in [
            ("", phy.DEFAULT_ADDRESS, 37, 80_000_000, 8_000_000),
            ("X" * 27, phy.DEFAULT_ADDRESS, 37, 80_000_000, 8_000_000),
            ("CS439", "00:00:00:00:00:01", 37, 80_000_000, 8_000_000),
            ("CS439", phy.DEFAULT_ADDRESS, 39, 80_000_000, 8_000_000),
            ("CS439", phy.DEFAULT_ADDRESS, 37, 40_000_000, 8_000_000)]:
        try:
            generate(name, address, ch, clock, sub)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid generator input accepted")
    print("generator guards (name, static address, emitter range, clock ratio): PASS")
    # Vary payload length and whitening channel, independently of main artifact.
    for channel in phy.CHANNEL_MHZ:
        pdu = phy.named_pdu("A" if channel == 37 else "X" * 26)
        data = pack(switch_pattern(phy.build_packet_bits(pdu, channel)))
        assert any(bytes(p["pdu"]) == pdu for p in recovered(data, channel))
    print("short/max-length names and channels 37/38/39: PASS")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--header", type=Path, default=ROOT / "tag/esp32/tag_pattern.h")
    args = ap.parse_args()
    _self_test()
    metadata = validate(args.header)
    print(f"ALL PASS: {metadata['name']}, {metadata['address']}, {metadata['airtime_us']} us")
    print("Simulation is not a measurement of GPIO timing, RF output or receiver compatibility.")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Reset the USB-connected tag, capture startup and exercise replay controls.

Requires the RF switch disconnected during initial bring-up. No flash writes.
Leaves the tag running the BLE packet pattern, even if a control check fails.
"""
import argparse
import json
from pathlib import Path
import re
import time

import serial

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", required=True)
    ap.add_argument("--log", type=Path, required=True)
    args = ap.parse_args()
    metadata = json.loads((ROOT / "tag/esp32/tag_pattern.json").read_text())
    log = []

    def record(message):
        print(message, end="" if message.endswith("\n") else "\n", flush=True)
        log.append(message if message.endswith("\n") else message + "\n")

    with serial.Serial(port=None, baudrate=115200, timeout=0.05) as dev:
        dev.port = args.port
        dev.dtr = False
        dev.rts = False
        dev.open()

        def read_for(seconds):
            end = time.monotonic() + seconds
            data = bytearray()
            while time.monotonic() < end:
                data.extend(dev.read(dev.in_waiting or 1))
            text = data.decode("utf-8", errors="replace").replace("\r", "")
            if text:
                record(text)
            return text

        def command(cmd):
            record("> " + cmd)
            dev.write((cmd + "\n").encode())
            dev.flush()
            return read_for(0.3)

        def status(cmd="status"):
            text = command(cmd)
            matches = re.findall(r"STATUS enabled=(\d) mode=(\w+) replays=(\d+)", text)
            assert matches, f"no status response for {cmd}"
            enabled, mode, count = matches[-1]
            return int(enabled), mode, int(count)

        try:
            dev.reset_input_buffer()
            dev.rts = True
            time.sleep(0.15)
            dev.rts = False
            startup = read_for(7)
            assert "ESP-ROM:esp32c6" in startup, "unexpected chip startup"
            assert "actual 80000 kHz" in startup and "clock OK" in startup
            assert metadata["pattern_sha256"] in startup, "running pattern differs from generated pattern"
            expected_size = f"{metadata['pattern_bytes']} bytes, {metadata['airtime_us']:.1f} us"
            assert metadata["address"] in startup and expected_size in startup
            assert not any(x in startup for x in ["FAIL:", "WRONG CLOCK", "Guru Meditation"])
            enabled, mode, count = status("stop")
            assert enabled == 0
            time.sleep(0.35)
            assert status() == (enabled, mode, count), "replay counter advanced while stopped"
            assert status("tone")[:2] == (0, "tone")
            _, _, before = status("start")
            _, mode, after = status()
            assert mode == "tone" and after > before, "tone replays did not advance"
            assert status("packet")[:2] == (1, "packet")
            record("PASS: startup identity/clock/hash; stop freezes counter; tone/start/packet controls.")
        finally:
            # Return to the normal packet mode for the next bench step.
            command("packet")
            command("start")
            args.log.parent.mkdir(parents=True, exist_ok=True)
            args.log.write_text("".join(log))


if __name__ == "__main__":
    main()

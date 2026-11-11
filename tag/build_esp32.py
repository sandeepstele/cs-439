#!/usr/bin/env python3
"""Stage the canonical sketch and build using the installed Arduino ESP32 core."""
import argparse
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
FQBN = "esp32:esp32:esp32c6:FlashMode=dio,UploadSpeed=460800"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--log", type=Path)
    args = ap.parse_args()
    sketch = ROOT / "tag/esp32"
    if not (sketch / "tag_pattern.h").exists():
        ap.error("run tag/make_tag_pattern.py first")
    shutil.copyfile(ROOT / "files/tag_esp32.ino", sketch / "esp32.ino")
    shutil.copyfile(ROOT / "files/tag_packet.h", sketch / "tag_packet.h")
    cmd = ["arduino-cli", "compile", "--fqbn", FQBN,
           "--build-path", str(sketch / "build"), str(sketch)]
    print(" ".join(cmd), flush=True)
    if args.log:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        with args.log.open("w") as out:
            result = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT)
        print(args.log.read_text())
    else:
        result = subprocess.run(cmd)
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()

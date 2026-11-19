# BLE power baseline

`ble_baseline/ble_baseline.ino` runs on the same ESP32-C6 and sends the same
information as the backscatter tag, but with the chip's **own Bluetooth radio**,
the ordinary way. Measure both with the power meter to compare.

| | Backscatter tag (`tag/esp32`) | This baseline |
|---|---|---|
| Radio | off (Wi-Fi and BT off) | Bluetooth on, default TX power |
| Content | name CS439 + temperature (0x181A) | name CS439-BLE + temperature (0x181A) |
| Rate | every ~100 ms (+0-10 ms) | every 100 ms |
| Channels | 37 only (via the emitter) | 37, 38, 39 |
| Sleep | none | none |

Not optimised on purpose: library defaults, no sleep modes, default CPU clock.

## Build and flash

The BLE library needs the larger app partition (`huge_app`):

```sh
cd ~/Downloads/439/baseline
arduino-cli compile --fqbn "esp32:esp32:esp32c6:FlashMode=dio,UploadSpeed=460800,PartitionScheme=huge_app" \
  --build-path ble_baseline/build ble_baseline
arduino-cli upload --fqbn "esp32:esp32:esp32c6:FlashMode=dio,UploadSpeed=460800,PartitionScheme=huge_app" \
  --input-dir ble_baseline/build -p /dev/cu.usbserial-1140 ble_baseline
```

Check it works: nRF Connect or the Mac should list **CS439-BLE**.

## Put the tag firmware back afterwards

```sh
cd ~/Downloads/439
python3 tag/build_esp32.py
arduino-cli upload --fqbn "esp32:esp32:esp32c6:FlashMode=dio,UploadSpeed=460800" \
  --input-dir tag/esp32/build -p /dev/cu.usbserial-1140 tag/esp32
```

## Measuring

Use the same USB port, cable and meter for every run, wait ~10 s after boot, then
average over at least 60 s.

1. **Tag, replaying** (`temp` mode, the default).
2. **Tag, stopped** (type `stop`): the board with nothing happening. This is the
   floor: CPU, USB-serial chip, power LED.
3. **BLE baseline.**

What to report: the difference from the floor. A USB meter measures the whole
dev board (USB-serial chip, regulator, LED), which can be most of the reading, so
`(1) - (2)` is the tag's cost and `(3) - (2)` is the radio's cost.

Caution: neither sketch sleeps, so the CPU draws about the same in both. This
compares "radio on" against "radio off on the same board"; it does not show the
microwatt figures of custom backscatter chips.

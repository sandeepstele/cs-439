# Band scanner: second nRF5340-DK

Custom Zephyr app on the network core (`src/main.c`). Steps 2400-2480 MHz in
1 MHz steps, sits in RX on each channel for a dwell time, and reports peak and
average RSSI. Peak-hold is what catches bursty signals such as BLE adverts and,
later, the tag's sideband. The app core runs Nordic's `remote_shell` (same
plumbing as `radio_test`), so the shell appears on the DK's VCOM2.

RSSI is the raw `-RSSISAMPLE` dBm, uncorrected, as Nordic's DTM reports it.
Use it for peaks and on/off comparisons, not absolute power.

## Build and flash

Scanner DK is serial **960186346**. The emitter DK is 960100672; do not mix them up.

```
cd /opt/nordic/ncs/v3.3.0
nrfutil sdk-manager toolchain launch --ncs-version v3.3.0 -- \
  west build -p always -b nrf5340dk/nrf5340/cpunet \
  -d ~/Downloads/439/scanner/build ~/Downloads/439/scanner

DLL=~/Applications/SEGGER/JLink_V982/libjlinkarm.dylib
B=~/Downloads/439/scanner/build
nrfutil device program --jlink-dll $DLL --serial-number 960186346 --core Network \
  --firmware $B/scanner/zephyr/zephyr.hex --options chip_erase_mode=ERASE_ALL,verify=VERIFY_READ
nrfutil device program --jlink-dll $DLL --serial-number 960186346 --core Application \
  --firmware $B/remote_shell/zephyr/zephyr.hex --options chip_erase_mode=ERASE_ALL,verify=VERIFY_READ
nrfutil device reset --jlink-dll $DLL --serial-number 960186346
```

## Flash log (run on a power-only cable, read out later)

Every power-up starts a new **session** and appends one record every 2 s:
peak and average RSSI for all 81 channels over that window (about 11 sweeps
at 2 ms dwell). The log partition is the top 160 KB of the network core's
flash (the overlay caps code at 96 KB so the two can't collide), which holds
952 records, about 32 minutes. When full it stops; nothing is overwritten.
A reset or power cut keeps the log (checked: reset mid-run started session 2
and kept session 1).

Typical run:

1. On the Mac: `python3 scanner/scan.py --erase` (recording stays off).
2. Move the scanner to a power-only cable. Session 1 starts at power-up.
3. Later, back on the data cable (this power-up becomes session 2):
   `python3 scanner/scan.py --dump run1.csv`. That stops recording, downloads
   every record to CSV and prints, per session, a 2410 MHz on/off trace
   (one character per 2 s), the on vs off average at 2410 and 2402 MHz, and
   which channel rose most when the emitter was on.

## Use

From the Mac (needs pyserial):

```
python3 scanner/scan.py                          # 10 peak-hold sweeps, 2 ms dwell
python3 scanner/scan.py --sweeps 50 --dwell 5000
python3 scanner/scan.py --watch 2 --ms 2000      # 2402 MHz only
python3 scanner/scan.py --status                 # log fill
python3 scanner/scan.py --dump run1.csv          # download + analyse
python3 scanner/scan.py --erase
python3 scanner/scan.py --self-test
```

Or by hand: `screen /dev/cu.usbmodem0009601863465 115200`, then
`scan [dwell_us] [sweeps] [start] [end]`, `watch <ch> [ms]`, or
`log_status`, `log_stop`, `log_start`, `log_dump`, `log_erase`.

## First room scan (2026-10-06, emitter off)

20 sweeps, 2 ms dwell. Peaks at 2402, 2426 and 2480 MHz (BLE advertising
channels 37/38/39) up to -28 dBm; raised average from about 2413 to 2460 MHz
(Wi-Fi); 2410 MHz averages -94 dBm with bursts to -61 dBm from neighbours.

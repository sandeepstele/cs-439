# Emitter: nRF5340-DK constant carrier on 2410 MHz

Nordic's `radio_test` sample from nRF Connect SDK v3.3.0. The radio runs on
the network core; sysbuild adds `remote_shell` on the application core, which
forwards the shell to the DK's USB serial port.

## Two builds

- `build/`: stock `radio_test`; carrier only when you type the commands.
- `app/` (use this one): the same sample copied into the repo plus
  `app/src/autostart.c`, which starts the carrier on its own 2 s after
  power-up, cycles **10 s on / 10 s off**, and stops for good after **30 min**.
  So the emitter needs only a power cable, and every scanner capture contains
  its own on/off comparison. `auto_off` in the shell stops the cycle.

Build `app/` with the same command as below, with `-d ~/Downloads/439/emitter/app/build
~/Downloads/439/emitter/app`, and flash `app/build/app/zephyr/zephyr.hex`
(network core) and `app/build/remote_shell/zephyr/zephyr.hex` (application core).

## Build (stock)

```
cd /opt/nordic/ncs/v3.3.0
nrfutil sdk-manager toolchain launch --ncs-version v3.3.0 -- \
  west build -p always -b nrf5340dk/nrf5340/cpunet \
  -d ~/Downloads/439/emitter/build nrf/samples/peripheral/radio_test
```

`build/` is regenerable and can be deleted.

## Flash

J-Link is unpacked to `~/Applications/SEGGER/JLink_V982` (no admin install),
so every `nrfutil device` call needs `--jlink-dll`. DK serial number 960100672.

```
DLL=~/Applications/SEGGER/JLink_V982/libjlinkarm.dylib
B=~/Downloads/439/emitter/build
nrfutil device program --jlink-dll $DLL --serial-number 960100672 --core Network \
  --firmware $B/radio_test/zephyr/zephyr.hex --options chip_erase_mode=ERASE_ALL,verify=VERIFY_READ
nrfutil device program --jlink-dll $DLL --serial-number 960100672 --core Application \
  --firmware $B/remote_shell/zephyr/zephyr.hex --options chip_erase_mode=ERASE_ALL,verify=VERIFY_READ
nrfutil device reset --jlink-dll $DLL --serial-number 960100672
```

`nrfutil` prints nothing when not attached to a terminal; exit code 0 means it
worked. Add `--json` to see the result.

## Run

The shell is on the third of the DK's three serial ports (VCOM2), 115200 baud:

```
screen /dev/cu.usbmodem0009601006725 115200
```

```
output_power pos3dBm
start_channel 10          # MHz above 2400, so 10 = 2410 MHz
start_tx_carrier
cancel                    # stop
```

Quit `screen` with Ctrl-A then K.

## Verified on the bench (2026-10-06)

Read back from the network core's registers with `devmem` while the carrier
was on (addresses from `nrf5340_network.h` in the SDK):

| Register | Address | Value | Meaning |
|---|---|---|---|
| RADIO.FREQUENCY | 0x41008508 | 0x0A | 2400 + 10 = 2410 MHz |
| RADIO.MODE | 0x41008510 | 3 | BLE 1M |
| RADIO.STATE | 0x41008550 | 0x0A | TXIDLE: transmitter enabled, no packet, i.e. unmodulated carrier |
| RADIO.TXPOWER | 0x4100850C | 0 | 0 dBm at the radio |
| VREQCTRL.VREGRADIO.VREQH | 0x41004500 | 1 | high-voltage mode requested (+3 dB) |
| VREQCTRL.VREGRADIO.VREQHREADY | 0x41004508 | 1 | and active, so +3 dBm total |

After `cancel`, STATE reads 0 (disabled).

**Not yet verified:** the RF output itself. This shows the radio is configured
for 2410 MHz at +3 dBm; it does not show energy at 2410 MHz. That needs a band
scanner (bringup.md gate 5).

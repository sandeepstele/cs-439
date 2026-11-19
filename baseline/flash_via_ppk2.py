#!/usr/bin/env python3
"""Flash the C6 while the PPK2 powers it through J5.

With the PPK2 across J5, esptool's usual reset trick fails, and every time the
serial port is reopened the RTS/DTR edges reset the chip back into normal boot.
So this does it in one process: hold BOOT (GPIO 9) low through DTR, power-cycle
the chip with the PPK2 so it starts in download mode, then hand the already-open
port to esptool and write the merged image at 0x0. Finally it power-cycles the
chip again with BOOT released so the new firmware runs.

    python flash_via_ppk2.py ble_baseline/build/ble_baseline.ino.merged.bin
    python flash_via_ppk2.py ../tag/esp32/build/esp32.ino.merged.bin
Needs: pip install esptool ppk2-api pyserial
"""
import sys, time
import serial
from esptool.cmds import detect_chip, write_flash, attach_flash
from ppk2_api.ppk2_api import PPK2_API

def _find_c6():
    """The C6's CP2102N (VID 0x10C4), wherever macOS put it."""
    from serial.tools import list_ports
    for d in list_ports.comports():
        if d.vid == 0x10C4 and d.device.startswith("/dev/cu."):
            return d.device
    raise SystemExit("C6 (CP2102N) not found")


PORT = _find_c6()


def ppk2():
    for port in PPK2_API.list_devices():
        p = PPK2_API(port, timeout=1, write_timeout=1, exclusive=True)
        p.get_modifiers()
        if p.modifiers.get("IA") is not None:
            p.use_ampere_meter(); p.set_source_voltage(3300)
            return p
        p.ser.close()
    raise SystemExit("no PPK2")


def main():
    image = sys.argv[1]
    ppk = ppk2()
    s = serial.Serial()
    s.port, s.baudrate, s.timeout = PORT, 115200, 0.1
    s.dtr = False; s.rts = False
    s.open()
    s.dtr = True; s.rts = False                     # BOOT low, EN high
    ppk.toggle_DUT_power("OFF"); time.sleep(1.0)
    s.reset_input_buffer()
    ppk.toggle_DUT_power("ON"); time.sleep(0.6)
    banner = s.read(4096).decode(errors="replace")
    s.dtr = False
    if "DOWNLOAD" not in banner:
        raise SystemExit("chip did not enter download mode:\n" + banner)
    print("download mode")
    esp = detect_chip(port=s, connect_mode="no-reset")
    esp = esp.run_stub()
    esp.change_baud(460800)
    attach_flash(esp)
    write_flash(esp, [(0x0, image)])
    esp._port.close()
    # run the new firmware: power-cycle with BOOT released
    ppk.toggle_DUT_power("OFF"); time.sleep(1.0); ppk.toggle_DUT_power("ON")
    print("flashed and restarted")


if __name__ == "__main__":
    main()

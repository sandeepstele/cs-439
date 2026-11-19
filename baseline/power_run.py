#!/usr/bin/env python3
"""One power measurement of the C6 with the PPK2 in ampere-meter mode (J5).

Records the chip current for --seconds, finds the transmission bursts (current
above the quiet level), and reports mean current, mean power, burst rate and
energy per burst. Results go to power_results.csv; a 0.1 ms-binned trace goes
to traces/<label>.npz.

The C6 console is opened with DTR and RTS released: opening it with them
asserted holds the chip in reset (that is what made it look dead).

    python power_run.py --label tag_replaying --seconds 30
    python power_run.py --label tag_stopped --seconds 30 --cmd stop
"""
import argparse, csv, os, time
import numpy as np
import serial
from ppk2_api.ppk2_api import PPK2_API

HERE = os.path.dirname(os.path.abspath(__file__))
def _find_c6():
    """The C6's CP2102N (VID 0x10C4), wherever macOS put it."""
    from serial.tools import list_ports
    for d in list_ports.comports():
        if d.vid == 0x10C4 and d.device.startswith("/dev/cu."):
            return d.device
    raise SystemExit("C6 (CP2102N) not found")


PORT = _find_c6()
VOLTS = 3.3


def console():
    s = serial.Serial()
    s.port, s.baudrate, s.timeout = PORT, 115200, 0.2
    s.dtr = False; s.rts = False
    s.open()
    return s


def open_ppk2():
    for port in PPK2_API.list_devices():
        p = PPK2_API(port, timeout=1, write_timeout=1, exclusive=True)
        p.get_modifiers()
        if p.modifiers.get("IA") is not None:      # the data interface
            return p
        p.ser.close()
    raise SystemExit("no PPK2")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--cmd", help="console command to send first, e.g. stop / start")
    ap.add_argument("--settle", type=float, default=3)
    ap.add_argument("--boot", type=float, default=6, help="seconds to wait for the C6 to boot")
    a = ap.parse_args()

    # setting the PPK2 mode power-cycles the C6, so power up first and let it boot
    # opening the console pulses EN (a reset), and setting the PPK2 mode can
    # power-cycle the C6: do both first, then let it boot
    con = console()
    ppk = open_ppk2()
    ppk.use_ampere_meter(); ppk.set_source_voltage(3300); ppk.toggle_DUT_power("ON")
    time.sleep(a.boot)
    boot_log = con.read(65536).decode(errors="replace")
    print("booted:", "yes" if "MODE" in boot_log or "advertising" in boot_log else "no boot text seen")
    if a.cmd:
        con.write((a.cmd + "\n").encode()); time.sleep(0.5)
        print("console:", con.read(4096).decode(errors="replace").strip()[-200:])
    ppk.start_measuring()
    chunks, t0 = [], time.time()
    while time.time() - t0 < a.settle + a.seconds:
        d = ppk.get_data()
        if d and time.time() - t0 >= a.settle:
            chunks.append(np.asarray(ppk.get_samples(d)[0], dtype=float))
        time.sleep(0.001)
    ppk.stop_measuring()
    log = con.read(65536).decode(errors="replace")
    con.close()

    ma = np.concatenate(chunks) / 1000.0
    fs = len(ma) / a.seconds                       # samples per second (~100 kS/s)
    k = max(1, int(round(fs / 10000)))             # 0.1 ms bins
    n = len(ma) // k * k
    b = ma[:n].reshape(-1, k).mean(1)
    dt = 1e-4
    quiet = np.percentile(b, 20)
    hi = b > quiet + 5.0                           # bursts: > 5 mA above the quiet level
    starts = np.flatnonzero(np.diff(hi.astype(int)) == 1) + 1
    ends = np.flatnonzero(np.diff(hi.astype(int)) == -1) + 1
    # merge bursts closer than 2 ms (one BLE event covers three channels)
    ev = []
    for s_ in starts:
        e_ = ends[ends > s_][0] if np.any(ends > s_) else len(b)
        if ev and s_ - ev[-1][1] < 20:
            ev[-1][1] = e_
        else:
            ev.append([s_, e_])
    durs = np.array([(e - s) * dt for s, e in ev]) if ev else np.array([0.0])
    extra_mj = np.array([(b[s:e] - quiet).sum() * dt * VOLTS for s, e in ev]) if ev else np.array([0.0])
    res = dict(label=a.label, seconds=a.seconds, mean_mA=ma.mean(), quiet_mA=quiet, peak_mA=b.max(),
               mean_mW=ma.mean() * VOLTS, events=len(ev), events_per_s=len(ev) / a.seconds,
               burst_ms=float(np.median(durs) * 1e3), burst_extra_uJ=float(np.median(extra_mj) * 1e3))
    print(f"[{a.label}] mean {res['mean_mA']:.2f} mA = {res['mean_mW']:.1f} mW | quiet {quiet:.2f} mA | "
          f"peak {res['peak_mA']:.1f} mA | {len(ev)} bursts ({res['events_per_s']:.2f}/s), "
          f"median {res['burst_ms']:.2f} ms, {res['burst_extra_uJ']:.1f} uJ above quiet")
    if log.strip():
        print("console:", log.strip().splitlines()[-1][:160])
    os.makedirs(os.path.join(HERE, "traces"), exist_ok=True)
    np.savez_compressed(os.path.join(HERE, "traces", a.label + ".npz"), mA_0p1ms=b.astype(np.float32))
    out = os.path.join(HERE, "power_results.csv")
    new = not os.path.exists(out)
    with open(out, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["time"] + list(res))
        if new:
            w.writeheader()
        w.writerow({"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    **{k_: (f"{v:.4f}" if isinstance(v, float) else v) for k_, v in res.items()}})


if __name__ == "__main__":
    main()

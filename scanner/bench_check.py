"""Automated bench check: both boards, emitter, scanner, detector.

    python3 tools/bench_check.py            # full check, about 2 minutes
    python3 tools/bench_check.py --quick    # skips the power-linearity sweep
    python3 tools/bench_check.py --markdown report.md

Needs both boards plugged in (scanner and emitter firmware 1.1+; nRF5340 DK or
nRF52840 DK) and pyserial. Works on macOS, Linux and Windows. The emitter
transmits during the check (carrier on --carrier MHz, and BLE reference adverts
on 2402 MHz) and is left off afterwards.
Close the browser GUI first: a serial port can be open in one program only.
"""
import argparse
import re
import statistics as stat
import sys
import time

ANSI = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
PROMPT = re.compile(r"(scanner|radio_test):~\$ ?$")
NRF53_POWERS = [3, 2, 1, 0, -1, -2, -3, -4, -5, -6, -7, -8, -12, -16, -20, -40]


def pname(d):
    return f"pos{d}dBm" if d >= 0 else f"neg{-d}dBm"


def radio_regs(soc):
    """Radio register addresses as seen from the core running radio_test."""
    if "nrf53" in (soc or "nrf5340"):
        return {"STATE": 0x41008550, "FREQ": 0x41008508}
    return {"STATE": 0x40001550, "FREQ": 0x40001508}


def spur_scan(on, off, ech, span=10, guard=3):
    """Largest on-minus-off rise near the carrier, relative to the median rise."""
    cs = [c for c in range(max(0, ech - span), min(80, ech + span) + 1) if abs(c - ech) > guard]
    rise = {c: on[c] - off[c] for c in cs}
    lift = sorted(rise.values())[len(cs) // 2]
    wc = max(cs, key=lambda c: rise[c] - lift)
    return lift, rise[wc] - lift, wc
RAMP_US = 13   # measured: radio-generated packets read ~13 us longer than air time


class Board:
    def __init__(self, port):
        import serial
        self.s = serial.Serial(port, 115200, timeout=0.05)
        self.port = port
        self.s.write(b"\r\n")
        time.sleep(0.4)
        self.s.read(100000)

    def cmd(self, line, timeout=10.0):
        self.s.write(line.encode() + b"\r\n")
        buf, t0 = "", time.time()
        while time.time() - t0 < timeout:
            buf += self.s.read(100000).decode(errors="replace")
            clean = ANSI.sub("", buf).replace("\r", "")
            i = clean.find(line)
            if i >= 0 and "\n" in clean[i + len(line):] and PROMPT.search(clean):
                return clean[i + len(line):]
        raise TimeoutError(f"{self.port}: no reply to {line!r}")


def find_boards():
    import serial
    from serial.tools import list_ports
    found = {}
    ports = sorted({p.device.replace("/dev/tty.", "/dev/cu.") for p in list_ports.comports()
                    if p.vid in (0x1366, 0x1915) or "usbmodem" in p.device or "ttyACM" in p.device})
    for port in ports:
        try:
            with serial.Serial(port, 115200, timeout=0.2) as s:
                s.write(b"\r\n")
                time.sleep(0.4)
                t = ANSI.sub("", s.read(4096).decode(errors="replace"))
        except (OSError, serial.SerialException):
            continue
        if "scanner:~$" in t:
            found.setdefault("scanner", port)
        elif "radio_test:~$" in t:
            found.setdefault("emitter", port)
    return found


def avg_line(text):
    return [int(v) for v in re.search(r"^AVG 0((?: -?\d+)+)", text, re.M).group(1).split()]


def kv(text, key):
    m = re.search(rf"\b{key}=(-?\d+)", text)
    return int(m.group(1)) if m else None


class Report:
    def __init__(self):
        self.rows = []

    def add(self, name, ok, detail):
        verdict = {True: "PASS", False: "FAIL", None: "INFO"}[ok]
        self.rows.append((verdict, name, detail))
        print(f"  {verdict:4s}  {name}: {detail}", flush=True)

    def markdown(self):
        out = ["| Result | Check | Detail |", "|---|---|---|"]
        out += [f"| {v} | {n} | {d} |" for v, n, d in self.rows]
        return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="skip the power-linearity sweep")
    ap.add_argument("--carrier", type=int, default=2410, help="emitter carrier frequency, MHz")
    ap.add_argument("--observe", type=int, default=2402, help="frequency whose floor is reported, MHz")
    ap.add_argument("--markdown", help="also write the report as a Markdown table")
    a = ap.parse_args()
    emit_mhz = a.carrier
    ech, tch = emit_mhz - 2400, a.observe - 2400
    if not 0 <= ech <= 80:
        sys.exit(f"emitter frequency {emit_mhz} MHz is outside 2400-2480")

    rep = Report()
    print("Looking for boards...")
    ports = find_boards()
    rep.add("Boards found", len(ports) == 2,
            ", ".join(f"{r} on {p}" for r, p in sorted(ports.items())) or "none")
    if len(ports) < 2:
        return rep, a
    sc, em = Board(ports["scanner"]), Board(ports["emitter"])

    si, ei = sc.cmd("info"), em.cmd("info")
    sv = re.search(r"fw=(\S+)", si)
    ev = re.search(r"fw=(\S+)", ei)
    board = lambda t: (re.search(r"board=(\S+)", t) or [None, "nrf5340dk"])[1].split("/")[0]
    rep.add("Firmware", bool(sv and ev),
            f"scanner {sv.group(1) if sv else '?'} ({board(si)}), "
            f"emitter {ev.group(1) if ev else 'pre-1.1 (no info)'} ({board(ei)})")
    if not ev:
        return rep, a
    soc = (re.search(r"soc=(\S+)", ei) or [None, "nrf5340"])[1]
    m = re.search(r"powers=([-\d,]+)", ei)
    powers = [int(x) for x in m.group(1).split(",")] if m else NRF53_POWERS
    p0 = 3 if 3 in powers else powers[0]
    regs = radio_regs(soc)

    def off():
        em.cmd("auto_off"); em.cmd("ref_adv stop"); em.cmd("cancel")

    def carrier(dbm, ch=ech):
        em.cmd("cancel"); em.cmd(f"output_power {pname(dbm)}")
        em.cmd(f"start_channel {ch}"); em.cmd("start_tx_carrier")

    def reg(addr):
        return int(re.search(r"Read value (0x[0-9a-f]+)", em.cmd(f"devmem {addr:#x}")).group(1), 16)

    def sweep(sweeps=4):
        return avg_line(sc.cmd(f"scan 2000 {sweeps} 0 80", 30))

    try:
        off()
        # 1. Emitter configures the radio as asked
        carrier(p0)
        st, fr = reg(regs["STATE"]), reg(regs["FREQ"])
        rep.add("Emitter carrier registers", st == 10 and 2400 + (fr & 0x7F) == emit_mhz,
                f"STATE={st} (10 = carrier), FREQUENCY={2400 + (fr & 0x7F)} MHz")

        # 2-4. A/B: carrier visible, narrow, no line at the target
        offs, ons = [], []
        for _ in range(3):
            em.cmd("cancel"); offs.append(sweep())
            carrier(p0); ons.append(sweep())
        em.cmd("cancel")
        off_m = [stat.mean(c) for c in zip(*offs)]
        on_m = [stat.mean(c) for c in zip(*ons)]
        rise = [x - y for x, y in zip(on_m, off_m)]
        rep.add("Scanner sees the carrier", rise[ech] > 30,
                f"{emit_mhz} MHz rises {rise[ech]:+.1f} dB (on {on_m[ech]:.1f} dBm)")
        # width relative to the carrier itself, independent of the room's noise floor
        skirt = max(on_m[c] for c in (ech - 4, ech + 4) if 0 <= c <= 80)
        sep = on_m[ech] - skirt
        rep.add("Carrier is narrow", sep >= 40,
                f"4 MHz away: {sep:.1f} dB below the carrier ({skirt:.1f} dBm)")
        lift, worst, wc = spur_scan(on_m, off_m, ech)
        rep.add("No spurious within ±10 MHz", worst < 6,
                f"largest excess {worst:+.1f} dB at {2400 + wc} MHz over a uniform {lift:+.1f} dB rise")
        rep.add(f"Floor at {a.observe} MHz with carrier on", None,
                f"{on_m[tch]:.1f} dBm (off {off_m[tch]:.1f} dBm)")

        # 5. Power linearity
        if not a.quick:
            steps = [d for i, d in enumerate([powers[0], 0, -4, -8, -12, -16, -20, -40])
                     if d in powers and d not in [powers[0], 0, -4, -8, -12, -16, -20, -40][:i]]
            got = []
            for d in steps:
                carrier(d)
                got.append(int(re.search(r"avg (-?\d+)", sc.cmd(f"watch {ech} 400")).group(1)))
            em.cmd("cancel")
            errs = [g - (got[0] + d - steps[0]) for g, d in zip(got, steps)]
            rep.add("Scanner RSSI linearity", max(map(abs, errs)) <= 3,
                    f"{got[0]} to {got[-1]} dBm for {steps[0]:+d} to {steps[-1]} dBm set; "
                    f"worst error {max(errs, key=abs):+d} dB")

        # 6. Reference adverts through the packet detector
        r = em.cmd("ref_adv 12 50 0 BENCH-REF")
        air = kv(r, "airtime_us") or 240
        expect = air + RAMP_US
        b = sc.cmd(f"burst 2 5000 -45 {expect} 16", 20)   # adverts are on 2402 MHz
        em.cmd("ref_adv stop")
        b0 = sc.cmd(f"burst 2 3000 -45 {expect} 16", 20)
        n_on = int(re.search(r"MATCH .*count=(\d+)", b).group(1))
        n_off = int(re.search(r"MATCH .*count=(\d+)", b0).group(1)) * 5 / 3
        sent_est = 5000 / 55
        found = n_on - n_off
        lens = [int(m.group(1)) for m in re.finditer(r"^B \d+ (\d+) (-?\d+)", b, re.M)
                if abs(int(m.group(1)) - expect) <= 16]
        rep.add("Packet detector finds reference adverts", found >= 0.5 * sent_est,
                f"{found:.0f} extra matches vs ~{sent_est:.0f} sent; "
                f"measured length {stat.median(lens) if lens else '-'} us for {air} us air time")
        off()

        # 7. Packet decoder: reference adverts must decode with a valid CRC
        if "rx" in (re.search(r"features=(\S+)", si) or [None, ""])[1].split(","):
            sys.path.insert(0, __import__("os").path.dirname(__file__))
            import decode
            em.cmd("ref_adv 10 50 0 BENCH-REF")
            r = decode.parse_rx(sc.cmd("rx 37 3000 200 BENCH-REF", 30))
            off()
            decs = [decode.decode_adv(p["raw"], 37) for p in r["pkts"]] if r else []
            good = [d for d in decs if d["crc_ok"] and d["name"] == "BENCH-REF"]
            rep.add("Packet decoder: reference adverts", len(decs) >= 20 and len(good) == len(decs),
                    f"{len(good)} of {len(decs)} captured packets decoded with a valid CRC "
                    f"(~55 sent; {r['seen'] if r else '?'} packets on air)")

        # 8. Scanner log alive
        ls = sc.cmd("log_status")
        m = re.search(r"records=(\d+)/(\d+)", ls)
        rep.add("Scanner flash log", bool(m), f"{m.group(1)}/{m.group(2)} records" if m else ls.strip())
    finally:
        try:
            off()
        except Exception:
            pass
    return rep, a


if __name__ == "__main__":
    rep, a = main()
    fails = sum(v == "FAIL" for v, _, _ in rep.rows)
    print(f"\n{len(rep.rows) - fails}/{len(rep.rows)} checks without failure; emitter left off.")
    if a.markdown:
        open(a.markdown, "w").write(rep.markdown())
        print(f"Report written to {a.markdown}")
    sys.exit(1 if fails else 0)

#!/usr/bin/env python3
"""Bench run for the Pico ZeroScatter tag: power A/B, then decode with controls.

Boards: emitter nRF5340-DK (radio_test + bench firmware), scanner nRF5340-DK
(scanner firmware 1.3+), Raspberry Pi Pico 2 running zeroscatter/pico/main.py.
Needs pyserial. Close the browser GUI first: a port can be open in one program.

    python3 zeroscatter/run_controls.py --note "d1=5cm d2=20cm"
    python3 zeroscatter/run_controls.py --rounds 5 --ms 3000 --power 3
    python3 zeroscatter/run_controls.py --tag c6           # backup: ESP32-C6 + HMC550AE tag
    python3 zeroscatter/run_controls.py --self-test        # no hardware

1. Power A/B: carrier on, tag `tone` vs `off`, swept scans. A real reflection
   raises 2402 MHz more than its neighbours; desensitisation raises them all.
2. Decode, each round:  carrier on + tag packet   -> CS439 packets expected
                         carrier on + tag off      -> none (not the emitter)
                         carrier off + tag packet  -> none (tag is not radiating)
   Packets count only with a valid CRC-24 and the exact expected PDU.
Writes zeroscatter/runs/<time>/report.md plus the raw scanner replies.
"""
import argparse
import json
from pathlib import Path
import re
import statistics as stat
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scanner"))
from decode import decode_adv, parse_rx  # noqa: E402

CONDITIONS = [("carrier on, tag packet", True, "packet", True),
              ("carrier on, tag off", True, "off", False),
              ("carrier off, tag packet", False, "packet", False)]


class TagPort:
    """The Pico's USB serial port; replies are lines starting with 'ZS'."""

    def __init__(self, port):
        import serial
        self.s = serial.Serial(port, 115200, timeout=0.05)
        self.port = port
        self.s.write(b"\r\n")
        time.sleep(0.3)
        self.s.read(100000)

    def cmd(self, line, timeout=3.0):
        self.s.write(line.encode() + b"\r\n")
        buf, t0 = "", time.time()
        while time.time() - t0 < timeout:
            buf += self.s.read(100000).decode(errors="replace")
            zs = [x for x in buf.replace("\r", "").split("\n") if x.startswith("ZS ")]
            if zs and buf.endswith("\n"):
                return zs[-1]
        raise TimeoutError(f"{self.port}: no reply to {line!r}")


def find_tag(skip):
    import serial
    from serial.tools import list_ports
    for p in list_ports.comports():
        dev = p.device.replace("/dev/tty.", "/dev/cu.")
        if dev in skip or not (p.vid == 0x2E8A or "usbmodem" in dev or "ttyACM" in dev):
            continue
        try:
            t = TagPort(dev)
            if "mode=" in t.cmd("status", 1.5):
                return t
        except (OSError, serial.SerialException, TimeoutError):
            continue
    return None


def c6_status_to_zs(text, meta):
    """Turn the ESP32-C6 tag's STATUS line into the Pico's ZS format."""
    m = re.findall(r"STATUS enabled=(\d) mode=(\w+) replays=(\d+)", text)
    if not m:
        return None
    enabled, mode, replays = m[-1]
    mode = mode if enabled == "1" else "off"
    return (f"ZS mode={mode} replays={replays} emitter_mhz={meta['emitter_mhz']} "
            f"addr={meta['address']} tag=esp32c6")


class C6Port:
    """Backup tag: ESP32-C6 + HMC550AE (files/tag_esp32.ino), commands start/stop/tone/packet/status.
    Opened with DTR/RTS low, as tag/check_serial.py does, so the board is not reset."""

    def __init__(self, port, meta):
        import serial
        self.s = serial.Serial(port=None, baudrate=115200, timeout=0.05)
        self.s.port, self.s.dtr, self.s.rts = port, False, False
        self.s.open()
        self.port, self.meta = port, meta
        time.sleep(0.3)
        self.s.read(100000)

    def _raw(self, line, timeout=2.0):
        self.s.write((line + "\n").encode())
        buf, t0 = "", time.time()
        while time.time() - t0 < timeout:
            buf += self.s.read(100000).decode(errors="replace").replace("\r", "")
            if "STATUS enabled=" in buf and buf.endswith("\n"):
                return buf
        raise TimeoutError(f"{self.port}: no STATUS reply to {line!r}")

    def cmd(self, line, timeout=3.0):
        if line == "off":
            text = self._raw("stop")
        elif line in ("packet", "tone"):
            self._raw(line)
            text = self._raw("start")
        else:
            text = self._raw("status")
        return c6_status_to_zs(text, self.meta)


def find_c6(meta):
    from serial.tools import list_ports
    for p in list_ports.comports():
        dev = p.device.replace("/dev/tty.", "/dev/cu.")
        if p.vid in (0x10C4, 0x303A) or "usbserial" in dev or "ttyUSB" in dev:
            try:
                t = C6Port(dev, meta)
                if t.cmd("status"):
                    return t
            except Exception:
                continue
    return None


def c6_meta(path):
    meta = json.loads(path.read_text())
    meta.setdefault("emitter_mhz", meta["emitter_hz"] // 1_000_000)
    meta.setdefault("scanner_filter", meta["address"].replace(":", "").lower())
    meta.setdefault("profile", "ESP32-C6 + HMC550AE switch")
    return meta


def kv(text, key):
    m = re.search(rf"\b{key}=(\S+)", text)
    return m.group(1) if m else None


class Bench:
    def __init__(self, em, sc, tag, meta, power, ms):
        self.em, self.sc, self.tag, self.meta, self.power, self.ms = em, sc, tag, meta, power, ms
        self.ech = meta["emitter_mhz"] - 2400
        self.tch = meta["target_hz"] // 1_000_000 - 2400

    def carrier(self, on):
        self.em.cmd("cancel")
        if on:
            p = f"pos{self.power}dBm" if self.power >= 0 else f"neg{-self.power}dBm"
            self.em.cmd(f"output_power {p}")
            self.em.cmd(f"start_channel {self.ech}")
            self.em.cmd("start_tx_carrier")

    def prepare(self):
        self.beacon_was_on = "enabled=1" in self.em.cmd("beacon status")
        for c in ("auto_off", "ref_adv stop", "beacon off", "cancel"):
            self.em.cmd(c)

    def restore(self):
        self.carrier(False)
        self.tag.cmd("off")
        if getattr(self, "beacon_was_on", False):
            self.em.cmd("beacon on")

    def sweep(self):
        line = re.search(r"^AVG 0((?: -?\d+)+)", self.sc.cmd("scan 2000 4 0 80", 30), re.M)
        return [int(v) for v in line.group(1).split()]

    def power_ab(self, rounds):
        rise_t, rise_n = [], []
        neighbours = [c for c in range(self.tch - 6, self.tch + 7)
                      if 0 <= c <= 80 and abs(c - self.tch) >= 2 and abs(c - self.ech) >= 3]
        self.carrier(True)
        for _ in range(rounds):
            self.tag.cmd("off")
            off = self.sweep()
            self.tag.cmd("tone")
            on = self.sweep()
            rise_t.append(on[self.tch] - off[self.tch])
            rise_n.append(stat.mean(on[c] - off[c] for c in neighbours))
        self.tag.cmd("off")
        self.carrier(False)
        excess = stat.mean(rise_t) - stat.mean(rise_n)
        return dict(target_rise_db=stat.mean(rise_t), neighbour_rise_db=stat.mean(rise_n),
                    excess_db=excess, neighbours=[2400 + c for c in neighbours],
                    verdict="reflection seen" if excess >= 3 else "not distinguishable")

    def capture(self, carrier_on, mode):
        self.carrier(carrier_on)
        self.tag.cmd(mode)
        time.sleep(0.3)
        r0 = int(kv(self.tag.cmd("status"), "replays") or 0)
        flt = self.meta["scanner_filter"]
        text = self.sc.cmd(f"rx {self.meta['channel']} {self.ms} 200 {flt}", self.ms / 1000 + 15)
        r1 = int(kv(self.tag.cmd("status"), "replays") or 0)
        r = parse_rx(text) or {"pkts": [], "ch": self.meta["channel"], "seen": None}
        want = list(bytes.fromhex(self.meta["pdu_hex"]))
        good = [p for p in r["pkts"] if (lambda d: d["crc_ok"] and d["pdu"] == want)(decode_adv(p["raw"], r["ch"]))]
        return text, dict(captured=len(r["pkts"]), valid=len(good), replays=r1 - r0 if mode == "packet" else 0,
                          rssi=[p["rssi"] for p in good], seen=r.get("seen"))

    def controls(self, rounds, outdir):
        rows = {name: dict(captured=0, valid=0, replays=0, rssi=[]) for name, *_ in CONDITIONS}
        for k in range(rounds):
            for name, carrier_on, mode, _ in CONDITIONS:
                text, res = self.capture(carrier_on, mode)
                (outdir / f"rx_r{k + 1}_{mode}_{'carrier' if carrier_on else 'nocarrier'}.txt").write_text(text)
                row = rows[name]
                for key in ("captured", "valid", "replays"):
                    row[key] += res[key]
                row["rssi"] += res["rssi"]
                print(f"  round {k + 1}  {name:26s} valid {res['valid']:3d}  captured {res['captured']:3d}"
                      f"  replays {res['replays']}", flush=True)
        self.restore()
        return rows


def report(meta, args, ab, rows, tag_status):
    out = [f"# ZeroScatter bench run, {time.strftime('%Y-%m-%d %H:%M')}", "",
           f"Note: {args.note or '-'}", "",
           f"Tag: `{tag_status}`", "",
           f"Profile {meta.get('profile', '?')}: emitter {meta['emitter_mhz']} MHz at {args.power:+d} dBm, "
           f"target channel {meta['channel']}, expected PDU `{meta['pdu_hex']}`, "
           f"{args.rounds} rounds of {args.ms} ms per condition.", ""]
    if ab:
        out += ["## Power A/B (tag tone vs off, carrier on)", "",
                f"2402 MHz rose {ab['target_rise_db']:+.1f} dB; neighbours {ab['neighbours']} rose "
                f"{ab['neighbour_rise_db']:+.1f} dB; excess {ab['excess_db']:+.1f} dB: **{ab['verdict']}**.", ""]
    if rows:
        out += ["## Decode with controls", "",
                "| Condition | Valid CS439 packets | Captured (address match) | Tag replays | PRR | Median RSSI |",
                "|---|---|---|---|---|---|"]
        for name, *_ in CONDITIONS:
            r = rows[name]
            prr = f"{r['valid'] / r['replays']:.1%}" if r["replays"] else "-"
            rssi = f"{stat.median(r['rssi']):.0f} dBm" if r["rssi"] else "-"
            out.append(f"| {name} | {r['valid']} | {r['captured']} | {r['replays'] or '-'} | {prr} | {rssi} |")
        main_ok = rows[CONDITIONS[0][0]]["valid"] > 0
        clean = all(rows[n]["valid"] == 0 for n, *_ in CONDITIONS[1:])
        out += ["", "**Backscatter demonstrated**" if main_ok and clean else
                "**Not demonstrated**: " + ("no valid packets with carrier + tag. " if not main_ok else "")
                + ("a control produced packets. " if not clean else ""), ""]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", choices=["pico", "c6"], default="pico",
                    help="pico = ZeroScatter Pico 2; c6 = backup ESP32-C6 + HMC550AE switch tag")
    ap.add_argument("--pattern", type=Path, help="pattern.json (default depends on --tag)")
    ap.add_argument("--power", type=int, default=3, help="emitter dBm (nRF5340: up to +3)")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--ms", type=int, default=3000, help="capture window; keep packets per window under 200")
    ap.add_argument("--no-ab", action="store_true")
    ap.add_argument("--no-decode", action="store_true")
    ap.add_argument("--note", default="", help="geometry etc., copied into the report")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    from bench_check import Board, find_boards
    if a.tag == "c6":
        a.pattern = a.pattern or ROOT / "tag/esp32/tag_pattern.json"
        meta = c6_meta(a.pattern)
        if not a.no_ab:
            print("Power A/B skipped: the C6 replays a 208 us burst every ~100 ms, too brief for "
                  "swept averages. Use the GUI Packets tab on channel 37 instead.")
            a.no_ab = True
    else:
        a.pattern = a.pattern or ROOT / "zeroscatter/pico/pattern.json"
        meta = json.loads(a.pattern.read_text())
    ports = find_boards()
    if set(ports) != {"scanner", "emitter"}:
        sys.exit(f"need emitter and scanner, found {ports or 'none'}")
    tag = find_c6(meta) if a.tag == "c6" else find_tag(set(ports.values()))
    if not tag:
        sys.exit("tag not found: " + ("is the C6 plugged in (CP2102N port)?" if a.tag == "c6" else
                                      "is main.py running on the Pico? (it replies to `status` with ZS ...)"))
    status = tag.cmd("status")
    if kv(status, "emitter_mhz") != str(meta["emitter_mhz"]) or kv(status, "addr") != meta["address"]:
        sys.exit(f"tag pattern does not match {a.pattern}: {status}")
    bench = Bench(Board(ports["emitter"]), Board(ports["scanner"]), tag, meta, a.power, a.ms)
    outdir = ROOT / "zeroscatter/runs" / time.strftime("%Y-%m-%d_%H%M%S")
    outdir.mkdir(parents=True, exist_ok=True)
    print(f"emitter {ports['emitter']}, scanner {ports['scanner']}, tag {tag.port}")
    bench.prepare()
    ab = rows = None
    try:
        if not a.no_ab:
            print("Power A/B ...", flush=True)
            ab = bench.power_ab(a.rounds)
            print(f"  excess at {meta['target_hz'] // 1_000_000} MHz: {ab['excess_db']:+.1f} dB ({ab['verdict']})")
        if not a.no_decode:
            print("Decode with controls ...", flush=True)
            rows = bench.controls(a.rounds, outdir)
    finally:
        bench.restore()
    text = report(meta, a, ab, rows, status)
    (outdir / "report.md").write_text(text)
    (outdir / "summary.json").write_text(json.dumps(dict(ab=ab, rows=rows, args=vars(a) | {"pattern": str(a.pattern)}), indent=2))
    print("\n" + text + f"Written to {outdir}")


# ---- offline self-test with simulated boards --------------------------------------
def _self_test():
    sys.path.insert(0, str(ROOT))
    from ble import ble_phy as phy
    meta = json.loads((ROOT / "zeroscatter/pico/pattern.json").read_text())
    raw = phy.build_packet(bytes.fromhex(meta["pdu_hex"]), meta["channel"])[5:]
    raw = (raw + bytes(42))[:42].hex()

    class World:
        carrier = False
        mode = "off"
        replays = 0

    w = World()

    class Em:
        def cmd(self, line, timeout=10):
            if line == "start_tx_carrier":
                w.carrier = True
            elif line == "cancel":
                w.carrier = False
            return "BEACON enabled=1\n" if line == "beacon status" else "\n"

    class Sc:
        def cmd(self, line, timeout=10):
            if line.startswith("scan"):
                vals = [-90] * 81
                if w.carrier:
                    vals = [v + 3 for v in vals]
                    if w.mode == "tone":
                        vals[meta["target_hz"] // 1_000_000 - 2400] += 8
                return "AVG 0 " + " ".join(map(str, vals)) + "\n"
            n = 30 if (w.carrier and w.mode == "packet") else 0
            w.replays += 50 if w.mode == "packet" else 0
            pk = "".join(f"P {i * 20000} -78 {raw}\n" for i in range(n))
            return f"RX ch=37 mhz=2402 ms=3000 count={n} dropped=0 len=42 seen={n} filter=x\n{pk}END\n"

    class Tg:
        port = "fake"

        def cmd(self, line, timeout=3):
            if line in ("packet", "tone", "off"):
                w.mode = line
            return f"ZS mode={w.mode} replays={w.replays} emitter_mhz={meta['emitter_mhz']} addr={meta['address']}"

    b = Bench(Em(), Sc(), Tg(), meta, 3, 3000)
    b.prepare()
    ab = b.power_ab(2)
    assert ab["verdict"] == "reflection seen" and abs(ab["excess_db"] - 8) < 1e-9, ab
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        rows = b.controls(1, Path(d))
    assert rows[CONDITIONS[0][0]]["valid"] == 30 and rows[CONDITIONS[0][0]]["replays"] == 50
    assert rows[CONDITIONS[1][0]]["valid"] == 0 and rows[CONDITIONS[2][0]]["valid"] == 0
    text = report(meta, argparse.Namespace(note="selftest", power=3, rounds=1, ms=3000), ab, rows, "ZS fake")
    assert "**Backscatter demonstrated**" in text and "60.0%" in text, text
    # A control that leaks must fail the verdict
    rows[CONDITIONS[2][0]]["valid"] = 1
    assert "a control produced packets" in report(meta, argparse.Namespace(note="", power=3, rounds=1, ms=3000), ab, rows, "")
    cm = c6_meta(ROOT / "tag/esp32/tag_pattern.json")
    z = c6_status_to_zs("replayed 25 waveforms (packet)\nSTATUS enabled=1 mode=packet replays=58\n", cm)
    assert z.startswith("ZS mode=packet replays=58") and kv(z, "emitter_mhz") == "2410", z
    assert kv(c6_status_to_zs("STATUS enabled=0 mode=tone replays=7\n", cm), "mode") == "off"
    assert cm["scanner_filter"] == "c60504030201" and cm["pdu_hex"] == meta["pdu_hex"]
    print("run_controls self-test: A/B maths, packet matching, PRR, control verdicts, C6 adapter PASS")


if __name__ == "__main__":
    main()

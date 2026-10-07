"""Host side of the nRF5340 band scanner: run a sweep, print a text spectrum.

    python3 scanner/scan.py                       # 10 peak-hold sweeps, 2 ms dwell
    python3 scanner/scan.py --sweeps 50 --dwell 5000
    python3 scanner/scan.py --watch 10 --ms 2000  # one channel (MHz above 2400)
    python3 scanner/scan.py --status              # flash log fill
    python3 scanner/scan.py --dump run1.csv       # download + analyse the log
    python3 scanner/scan.py --erase

Needs pyserial (bench tool only; nothing in sim/ or ble/ depends on it).
"""
import argparse
import re
import time

PORT = "/dev/cu.usbmodem0009601863465"   # scanner DK 960186346, VCOM2
PROMPT = "scanner:~$"
ANSI = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")


def shell(port, cmd, timeout):
    """Send one shell command, return its output once the prompt comes back."""
    import serial
    with serial.Serial(port, 115200, timeout=0.2) as s:
        s.write(b"\r\n")
        time.sleep(0.3)
        s.read(65536)
        s.write(cmd.encode() + b"\r\n")
        buf, t0 = "", time.time()
        while time.time() - t0 < timeout:
            buf += s.read(65536).decode(errors="replace")
            clean = ANSI.sub("", buf)
            if clean.count(PROMPT) >= 1 and clean.rstrip().endswith(PROMPT.rstrip()):
                return clean
        raise TimeoutError(f"no prompt after {timeout} s:\n{ANSI.sub('', buf)}")


def parse(text):
    """Return {'MAX': {ch: dBm}, 'AVG': {ch: dBm}} from a scan reply."""
    out = {}
    for kind in ("MAX", "AVG"):
        m = re.search(rf"^{kind} (\d+)((?: -?\d+)+)\s*$", text, re.M)
        if m:
            first = int(m.group(1))
            vals = [int(v) for v in m.group(2).split()]
            out[kind] = {first + i: v for i, v in enumerate(vals)}
    return out


def render(spec, marks=(2, 10, 26, 80)):
    """Text bar per channel; marks are channels to label (adv 37 = 2, etc)."""
    peak, avg = spec["MAX"], spec["AVG"]
    floor = min(peak.values())
    lines = []
    for ch in sorted(peak):
        bar = "#" * max(0, (peak[ch] - floor) // 2)
        tag = "  <" if ch in marks else ""
        lines.append(f"{2400 + ch} MHz  peak {peak[ch]:4d}  avg {avg[ch]:4d}  {bar}{tag}")
    top = sorted(peak, key=lambda c: -peak[c])[:5]
    lines.append("strongest: " + ", ".join(f"{2400 + c} MHz ({peak[c]} dBm)" for c in top))
    return "\n".join(lines)


def parse_dump(text):
    """Records from `log_dump`: list of (session, t_ms, sweeps, peak[], avg[]) in dBm."""
    recs = []
    for m in re.finditer(r"^R (\d+) (\d+) (\d+) ([0-9a-f]+) ([0-9a-f]+)\s*$", text, re.M):
        peak = [-b for b in bytes.fromhex(m.group(4))]
        avg = [-b for b in bytes.fromhex(m.group(5))]
        recs.append((int(m.group(1)), int(m.group(2)), int(m.group(3)), peak, avg))
    return recs


def save_csv(recs, path):
    with open(path, "w") as f:
        f.write("session,t_s,sweeps," + ",".join(f"peak_{2400 + c}" for c in range(81))
                + "," + ",".join(f"avg_{2400 + c}" for c in range(81)) + "\n")
        for s, t, n, peak, avg in recs:
            f.write(f"{s},{t / 1000:.1f},{n}," + ",".join(map(str, peak)) + ","
                    + ",".join(map(str, avg)) + "\n")


def analyse(recs, emit_ch=10, target_ch=2, jump_db=10):
    """Per session: split records into emitter on/off by the average at
    emit_ch, then compare emit_ch and target_ch between the two states."""
    lines = []
    for s in sorted({r[0] for r in recs}):
        rs = [r for r in recs if r[0] == s]
        dur = (rs[-1][1] - rs[0][1]) / 1000 + 2
        e_avg = [r[4][emit_ch] for r in rs]
        floor = sorted(e_avg)[len(e_avg) // 4]          # lower quartile = "off"
        on = [r for r in rs if r[4][emit_ch] >= floor + jump_db]
        off = [r for r in rs if r[4][emit_ch] < floor + jump_db]
        trace = "".join("#" if r in on else "." for r in rs)
        lines.append(f"session {s}: {len(rs)} records, ~{dur:.0f} s")
        lines.append(f"  {2400 + emit_ch} MHz on/off (one char per 2 s): {trace}")
        if on and off:
            def mean(rows, ch, k):
                return sum(r[k][ch] for r in rows) / len(rows)
            lines.append(f"  {2400 + emit_ch} MHz avg: on {mean(on, emit_ch, 4):6.1f} dBm, "
                         f"off {mean(off, emit_ch, 4):6.1f} dBm")
            lines.append(f"  {2400 + target_ch} MHz avg: on {mean(on, target_ch, 4):6.1f} dBm, "
                         f"off {mean(off, target_ch, 4):6.1f} dBm  (should not change)")
            # strongest channel while on, by average
            best = max(range(81), key=lambda c: mean(on, c, 4) - mean(off, c, 4))
            lines.append(f"  biggest on-minus-off rise: {2400 + best} MHz "
                         f"(+{mean(on, best, 4) - mean(off, best, 4):.1f} dB)")
        else:
            lines.append(f"  no on/off contrast at {2400 + emit_ch} MHz "
                         f"(nothing {jump_db} dB above the floor)")
    return "\n".join(lines)


def _self_test():
    reply = ("scan 2000 1 0 3\r\nMAX 0 -90 -40 -88 -91\r\nAVG 0 -96 -60 -95 -97\r\n"
             + PROMPT + " ")
    spec = parse(reply)
    assert spec["MAX"] == {0: -90, 1: -40, 2: -88, 3: -91}, spec
    assert spec["AVG"][1] == -60, spec
    text = render(spec)
    assert "strongest: 2401 MHz (-40 dBm)" in text, text

    # Synthetic log: emitter at ch 10 toggling every 5 records, ch 2 steady.
    def rec(s, i, on):
        avg = [95] * 81
        avg[10] = 50 if on else 95
        return (f"R {s} {i * 2000} 11 " + bytes([40] * 81).hex() + " "
                + bytes(avg).hex())
    dump = "\n".join(rec(3, i, (i // 5) % 2 == 1) for i in range(20))
    recs = parse_dump("DUMP 20 ch 0-80\n" + dump + "\nEND\n")
    assert len(recs) == 20 and recs[5][4][10] == -50 and recs[0][3][0] == -40
    report = analyse(recs)
    assert ".....#####.....#####" in report, report
    assert "2410 MHz avg: on  -50.0 dBm, off  -95.0 dBm" in report, report
    assert "biggest on-minus-off rise: 2410 MHz (+45.0 dB)" in report, report
    print("scan.py self-test passed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=PORT)
    ap.add_argument("--dwell", type=int, default=2000, help="us per channel per sweep")
    ap.add_argument("--sweeps", type=int, default=10)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=80)
    ap.add_argument("--watch", type=int, help="single channel, MHz above 2400")
    ap.add_argument("--ms", type=int, default=1000)
    ap.add_argument("--status", action="store_true", help="log fill and state")
    ap.add_argument("--dump", metavar="CSV", help="stop logging, download, save, analyse")
    ap.add_argument("--erase", action="store_true", help="erase the log")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        _self_test()
    elif a.status:
        print([l for l in shell(a.port, "log_status", 5).splitlines() if l.startswith("LOG")][0])
    elif a.erase:
        print(shell(a.port, "log_erase", 30).splitlines()[1])
    elif a.dump:
        print([l for l in shell(a.port, "log_stop", 10).splitlines() if l.startswith("LOG")][0])
        recs = parse_dump(shell(a.port, "log_dump", 180))
        save_csv(recs, a.dump)
        print(f"{len(recs)} records saved to {a.dump}\n")
        print(analyse(recs))
    elif a.watch is not None:
        print(shell(a.port, f"watch {a.watch} {a.ms}", a.ms / 1000 + 5).splitlines()[1])
    else:
        n_ch = a.end - a.start + 1
        secs = n_ch * a.sweeps * (a.dwell + 150) / 1e6 + 5
        reply = shell(a.port, f"scan {a.dwell} {a.sweeps} {a.start} {a.end}", secs)
        print(render(parse(reply)))

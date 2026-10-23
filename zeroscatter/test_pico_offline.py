#!/usr/bin/env python3
"""Run zeroscatter/pico/main.py under CPython with stand-ins for the Pico.

Checks the PIO programs (instructions, delays, shift and autopull settings),
the pattern load and hash, pad register bits, DMA set-up, the clock self-test
arithmetic and every serial command. It cannot check MicroPython itself or
the RP2350's real timing; that is what the board's own `selftest` is for.
"""
import contextlib
import io
import json
from pathlib import Path
import sys
import types

HERE = Path(__file__).resolve().parent
MAIN = HERE / "pico" / "main.py"
# Pattern files: zeroscatter/pico by default; ZS_PATTERN_DIR selects another profile.
PICO = Path(__import__("os").environ.get("ZS_PATTERN_DIR", HERE / "pico"))
CLOCK = {"us": 0, "ms": 0, "slow": 1.0}
LOG = {"dma": [], "pack": None}


# ---- stand-in rp2 -------------------------------------------------------------
class Instr:
    def __init__(self, op, dest=None, value=None):
        self.op, self.dest, self.value, self.delay = op, dest, value, 0

    def __getitem__(self, delay):
        self.delay = delay
        return self


class Program:
    def __init__(self, kw, instrs):
        self.kw, self.instrs = kw, instrs


def asm_pio(**kw):
    def deco(fn):
        instrs = []
        g = fn.__globals__

        def emit(op):
            def f(dest=None, value=None):
                ins = Instr(op, dest, value)
                instrs.append(ins)
                return ins
            return f
        names = {"wrap_target": emit("wrap_target"), "wrap": emit("wrap"),
                 "out": emit("out"), "set": emit("set"), "pindirs": "pindirs", "pins": "pins"}
        saved = {k: g[k] for k in names if k in g}
        g.update(names)
        try:
            fn()
        finally:
            for k in names:
                g.pop(k, None)
            g.update(saved)
        return Program(kw, instrs)
    return deco


class StateMachine:
    def __init__(self, sm_id, prog, freq=None, out_base=None, set_base=None):
        self.id, self.prog, self.freq = sm_id, prog, freq
        self.out_base, self.set_base = out_base, set_base
        self.on, self.execs = False, []

    def active(self, v=None):
        if v is None:
            return self.on
        self.on = bool(v)

    def exec(self, s):
        self.execs.append(s)

    def tx_fifo(self):
        return 0


class DMA:
    def __init__(self):
        self.busy = False

    def pack_ctrl(self, **kw):
        LOG["pack"] = kw
        return 0x1234

    def config(self, read, write, count, ctrl, trigger):
        LOG["dma"].append(dict(read=read, write=write, count=count, ctrl=ctrl, trigger=trigger))
        pio_mhz = TAG_PIO_HZ[0] / 1e6
        CLOCK["us"] += round(count * 32 / pio_mhz * CLOCK["slow"])

    def active(self):
        return self.busy


rp2 = types.ModuleType("rp2")
rp2.asm_pio, rp2.StateMachine, rp2.DMA = asm_pio, StateMachine, DMA
rp2.PIO = types.SimpleNamespace(IN_LOW=0, IN_HIGH=1, OUT_LOW=2, OUT_HIGH=3,
                                SHIFT_LEFT=0, SHIFT_RIGHT=1, JOIN_TX=1, JOIN_RX=2)
TAG_PIO_HZ = [80_000_000]

# ---- stand-in machine and time ---------------------------------------------------
class Mem32(dict):
    def __missing__(self, key):
        return 0x116          # RP2350 pad reset value: ISO, IE, PDE, DRIVE 4 mA


machine = types.ModuleType("machine")
machine._freq = 150_000_000
machine.freq = lambda f=None: machine._freq if f is None else setattr(machine, "_freq", f)
machine.Pin = lambda n: ("Pin", n)
machine.mem32 = Mem32()

ftime = types.ModuleType("time")
ftime.ticks_us = lambda: CLOCK["us"]
ftime.ticks_ms = lambda: CLOCK["ms"]
ftime.ticks_diff = lambda a, b: a - b
ftime.ticks_add = lambda a, b: a + b


def load_main():
    saved = {k: sys.modules.get(k) for k in ("rp2", "machine", "time")}
    sys.modules.update(rp2=rp2, machine=machine, time=ftime)
    sys.implementation._machine = "Raspberry Pi Pico2 with RP2350"
    ns = {"__name__": "zs_main"}
    try:
        exec(compile(MAIN.read_text(), str(MAIN), "exec"), ns)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return ns


def run(tag, line):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        tag.handle(line)
    return out.getvalue()


def main():
    ns = load_main()
    pkt, tone = ns["zs_packet"], ns["zs_tone"]
    body = [(i.op, i.dest, i.value, i.delay) for i in pkt.instrs]
    assert body == [("wrap_target", None, None, 0), ("out", "pindirs", 1, 0), ("wrap", None, None, 0)], body
    assert pkt.kw["autopull"] and pkt.kw["pull_thresh"] == 32
    assert pkt.kw["out_shiftdir"] == rp2.PIO.SHIFT_LEFT and pkt.kw["fifo_join"] == rp2.PIO.JOIN_TX
    sets = [(i.dest, i.value, i.delay) for i in tone.instrs if i.op == "set"]
    assert sets == [("pindirs", 1, 4), ("pindirs", 0, 4)]
    assert sum(1 + d for _, _, d in sets) == 10
    print("PIO programs: 1 bit per clock, MSB first, autopull 32; tone = 10 cycles PASS")

    cfg = json.loads((PICO / "pattern.json").read_text())
    TAG_PIO_HZ[0] = cfg["pio_hz"]
    import os
    cwd = os.getcwd()
    os.chdir(PICO)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            tag = ns["Tag"]()
    finally:
        os.chdir(cwd)
    assert machine._freq == cfg["sysclk_hz"] and tag.sysclk % tag.pio_hz == 0
    assert tag.sha_ok is True
    raw = (PICO / "pattern.bin").read_bytes()
    assert tag.buf.tobytes() == raw and len(tag.buf) == cfg["pio_words"]
    assert tag.sm_pkt.freq == tag.sm_tone.freq == cfg["pio_hz"]
    assert tag.sm_pkt.out_base == tag.sm_pkt.set_base == tag.sm_tone.set_base == ("Pin", 6)
    assert LOG["pack"] == dict(size=2, inc_write=False, treq_sel=0)
    pad = machine.mem32[ns["PADS"] + 4 + 4 * 6]
    assert ns["PADS"] == 0x40038000
    assert pad & 1 and pad & (1 << 6) and (pad >> 4) & 3 == 3 and pad & (1 << 2)
    assert not pad & (1 << 8) and not pad & (1 << 7) and not pad & (1 << 3)
    assert tag.sm_pkt.execs[-1] == "set(pins, 0)"
    print("Tag init: clock, pattern + SHA-256, pin GP6, DMA pacing, pad 12 mA fast slew pull-down PASS")

    out = run(tag, "selftest")
    assert "clock OK" in out and "effective_mhz={:.2f}".format(cfg["pio_hz"] / 1e6) in out, out
    CLOCK["slow"] = 2.0
    assert "CLOCK WRONG" in run(tag, "selftest")
    CLOCK["slow"] = 1.0
    big = LOG["dma"][-1]
    assert big["count"] == 10 * cfg["pio_words"] and big["write"] == 0x50200010
    print("selftest: reports the PIO clock, flags a halved clock PASS")

    assert "mode=packet" in run(tag, "packet") and tag.sm_pkt.on and not tag.sm_tone.on
    n0 = len(LOG["dma"])
    CLOCK["ms"] += 1
    tag.tick()
    d = LOG["dma"][-1]
    assert len(LOG["dma"]) == n0 + 1 and d["read"] is tag.buf and d["count"] == cfg["pio_words"]
    tag.tick()
    assert len(LOG["dma"]) == n0 + 1, "sent again before the interval"
    CLOCK["ms"] += tag.interval_ms
    tag.tick()
    assert len(LOG["dma"]) == n0 + 2 and tag.replays == 2
    print("packet mode: one DMA replay per interval PASS")

    assert "mode=tone" in run(tag, "tone") and tag.sm_tone.on and not tag.sm_pkt.on
    assert "mode=off" in run(tag, "off") and not tag.sm_tone.on and not tag.sm_pkt.on
    assert tag.sm_pkt.execs[-1] == "set(pindirs, 0)"
    assert "interval_ms=50" in run(tag, "interval 50")
    assert "ERR" in run(tag, "interval 2") and "ERR" in run(tag, "drive 5") and "ERR" in run(tag, "bogus")
    run(tag, "level high")
    assert tag.sm_pkt.execs[-1] == "set(pins, 1)"
    run(tag, "drive 4")
    run(tag, "pull none")
    pad = machine.mem32[ns["PADS"] + 4 + 4 * 6]
    assert (pad >> 4) & 3 == 1 and not pad & (1 << 2)
    s = run(tag, "status")
    for key in ("replays=2", "level=high", "drive_ma=4", "pull=none", "emitter_mhz={}".format(cfg["emitter_mhz"]),
                "addr={}".format(cfg["address"]), "pattern_ok=True"):
        assert key in s, (key, s)
    assert "commands:" in run(tag, "help")
    print("commands: packet tone off interval level drive pull status help PASS")
    print("test_pico_offline: all checks PASS (stand-ins only; run `selftest` on the board)")


if __name__ == "__main__":
    main()

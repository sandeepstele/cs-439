# ZeroScatter BLE tag for the Raspberry Pi Pico 2 (RP2350), MicroPython.
#
# A 2.4 GHz antenna is wired straight to one GPIO. Switching that pin between
# output (driven) and input (high impedance) changes its RF impedance, so the
# pin itself is the backscatter modulator: no RF switch, no capacitors, and
# the Pico 2 has no radio. (Dadkhah et al., WiSNeT 2019; Reyes et al., IEEE
# RFID 2024; ZeroScatterPico, UW 2026.)
#
# PIO state machine 0 replays pattern.bin, one bit per PIO clock, through
# OUT PINDIRS: 1 = output, 0 = input. The pattern is the CS439 advertisement
# built by zeroscatter/make_pico_pattern.py. State machine 1 makes a plain
# subcarrier (no data) for the power A/B test.
#
# Commands on the USB serial port (one per line), replies start with "ZS":
#   status | packet | tone | off | interval <ms> | level low|high
#   drive 2|4|8|12 | pull down|none | selftest | help
import array
import json
import select
import sys
import time

import machine
import rp2
from machine import Pin, mem32

PIN = 6                        # GP6 = physical pin 9; physical pin 8 is GND
PIO0_TXF0 = 0x50200010         # PIO0 base + TXF0, same on RP2040 and RP2350
DREQ_PIO0_TX0 = 0
PADS = 0x40038000 if "RP2350" in getattr(sys.implementation, "_machine", "") else 0x4001C000
DRIVE_CODE = {2: 0, 4: 1, 8: 2, 12: 3}


@rp2.asm_pio(out_init=rp2.PIO.IN_LOW, set_init=rp2.PIO.IN_LOW,
             out_shiftdir=rp2.PIO.SHIFT_LEFT, autopull=True, pull_thresh=32,
             fifo_join=rp2.PIO.JOIN_TX)
def zs_packet():
    wrap_target()
    out(pindirs, 1)            # one switching tick per PIO clock
    wrap()


@rp2.asm_pio(set_init=rp2.PIO.IN_LOW)
def zs_tone():
    wrap_target()
    set(pindirs, 1)[4]         # 5 cycles driven
    set(pindirs, 0)[4]         # 5 cycles input: period 10 cycles = f_sub
    wrap()


def say(*parts):
    print("ZS", *parts)


class Tag:
    def __init__(self, cfg_path="pattern.json", bin_path="pattern.bin"):
        with open(cfg_path) as f:
            self.cfg = json.load(f)
        c = self.cfg
        self.pio_hz, self.f_sub = c["pio_hz"], c["f_sub_hz"]
        try:
            machine.freq(c["sysclk_hz"])
        except ValueError:
            pass
        self.sysclk = machine.freq()
        if self.sysclk % self.pio_hz:
            raise RuntimeError("system clock {} Hz is not a multiple of the PIO clock {} Hz"
                               .format(self.sysclk, self.pio_hz))
        self.buf = array.array("I", bytes(4 * c["pio_words"]))
        with open(bin_path, "rb") as f:
            n = f.readinto(self.buf)
        if n != 4 * c["pio_words"]:
            raise RuntimeError("pattern.bin has {} bytes, expected {}".format(n, 4 * c["pio_words"]))
        self.sha_ok = self._check_sha(c.get("pico_bin_sha256", ""))
        pin = Pin(PIN)
        self.sm_pkt = rp2.StateMachine(0, zs_packet, freq=self.pio_hz, out_base=pin, set_base=pin)
        self.sm_tone = rp2.StateMachine(1, zs_tone, freq=self.pio_hz, set_base=pin)
        self.dma = rp2.DMA()
        self.ctrl = self.dma.pack_ctrl(size=2, inc_write=False, treq_sel=DREQ_PIO0_TX0)
        self.mode, self.interval_ms, self.replays = "off", 20, 0
        self.level, self.drive, self.pull = "low", 12, "down"
        self.apply_pad()
        self.apply_level()
        self.next_ms = time.ticks_ms()

    def _check_sha(self, want):
        try:
            import hashlib
            import binascii
            h = hashlib.sha256(bytes(self.buf)).digest()
            return binascii.hexlify(h).decode() == want
        except ImportError:
            return None

    # ---- pad and pin -------------------------------------------------------
    def apply_pad(self):
        addr = PADS + 4 + 4 * PIN
        v = mem32[addr] & 0xFFFFFFFF
        v &= ~((1 << 8) | (1 << 7) | (3 << 4) | (1 << 3) | (1 << 2))  # ISO OD DRIVE PUE PDE
        v |= 1 | (1 << 6) | (DRIVE_CODE[self.drive] << 4)               # SLEWFAST, IE, drive
        if self.pull == "down":
            v |= 1 << 2
        mem32[addr] = v

    def apply_level(self):
        # Value the pin drives while it is an output. "low" is the default:
        # it is harmless even if the two antenna wires touch.
        self.sm_pkt.exec("set(pins, 1)" if self.level == "high" else "set(pins, 0)")

    def release(self):
        self.sm_pkt.active(0)
        self.sm_tone.active(0)
        self.sm_pkt.exec("set(pindirs, 0)")

    # ---- modes ---------------------------------------------------------------
    def set_mode(self, mode):
        while self.dma.active():
            pass
        self.release()
        if mode == "packet":
            self.sm_pkt.active(1)
            self.next_ms = time.ticks_ms()
        elif mode == "tone":
            self.sm_tone.active(1)
        self.mode = mode

    def send(self):
        self.dma.config(read=self.buf, write=PIO0_TXF0, count=len(self.buf),
                        ctrl=self.ctrl, trigger=True)
        self.replays += 1

    def tick(self):
        if self.mode != "packet":
            return
        now = time.ticks_ms()
        if time.ticks_diff(now, self.next_ms) >= 0 and not self.dma.active():
            self.send()
            self.next_ms = time.ticks_add(self.next_ms, self.interval_ms)
            if time.ticks_diff(now, self.next_ms) > 0:
                self.next_ms = time.ticks_add(now, self.interval_ms)

    def selftest(self, repeats=10):
        """Time a long gapless replay: bits per microsecond = PIO clock in MHz."""
        previous = self.mode
        self.set_mode("off")
        big = array.array("I")
        for _ in range(repeats):
            big.extend(self.buf)
        self.sm_pkt.active(1)
        t0 = time.ticks_us()
        self.dma.config(read=big, write=PIO0_TXF0, count=len(big), ctrl=self.ctrl, trigger=True)
        while self.dma.active():
            pass
        while self.sm_pkt.tx_fifo():
            pass
        dt = time.ticks_diff(time.ticks_us(), t0)
        self.release()
        mhz = len(big) * 32 / dt
        ok = abs(mhz * 1e6 - self.pio_hz) < 0.03 * self.pio_hz
        say("selftest bits={} us={} effective_mhz={:.2f} expected_mhz={} {}".format(
            len(big) * 32, dt, mhz, self.pio_hz // 1_000_000, "clock OK" if ok else "CLOCK WRONG"))
        self.set_mode(previous)
        return ok

    # ---- commands --------------------------------------------------------------
    def status(self):
        c = self.cfg
        say("mode={} replays={} interval_ms={} level={} drive_ma={} pull={} pin=GP{} "
            "sysclk={} pio_hz={} f_sub={} emitter_mhz={} channel={} name={} addr={} "
            "profile={} pattern_ok={}".format(
                self.mode, self.replays, self.interval_ms, self.level, self.drive, self.pull,
                PIN, self.sysclk, self.pio_hz, self.f_sub, c["emitter_mhz"], c["channel"],
                c["name"], c["address"], c.get("profile", "?"), self.sha_ok))

    def handle(self, line):
        words = line.split()
        if not words:
            return
        cmd, arg = words[0].lower(), (words[1].lower() if len(words) > 1 else "")
        if cmd in ("packet", "tone", "off"):
            self.set_mode(cmd)
        elif cmd == "interval" and arg.isdigit() and 5 <= int(arg) <= 10000:
            self.interval_ms = int(arg)
        elif cmd == "level" and arg in ("low", "high"):
            self.level = arg
            self.apply_level()
        elif cmd == "drive" and arg.isdigit() and int(arg) in DRIVE_CODE:
            self.drive = int(arg)
            self.apply_pad()
        elif cmd == "pull" and arg in ("down", "none"):
            self.pull = arg
            self.apply_pad()
        elif cmd == "selftest":
            self.selftest()
            return
        elif cmd == "status":
            pass
        elif cmd == "help":
            say("commands: status packet tone off interval <ms> level low|high "
                "drive 2|4|8|12 pull down|none selftest")
            return
        else:
            say("ERR unknown or bad argument:", line)
            return
        self.status()


def run():
    tag = Tag()
    say("ZeroScatter BLE tag: antenna on GP{} (pin 9) and GND (pin 8)".format(PIN))
    tag.selftest()
    tag.set_mode("packet")
    tag.status()
    poll = select.poll()
    poll.register(sys.stdin, select.POLLIN)
    line = ""
    try:
        while True:
            tag.tick()
            for _ in poll.poll(1):
                ch = sys.stdin.read(1)
                if ch in ("\r", "\n"):
                    tag.handle(line.strip())
                    line = ""
                else:
                    line += ch
    finally:
        tag.release()


if __name__ == "__main__":
    run()

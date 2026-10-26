"""Capture and decode BLE advertising packets with the scanner board.

    python3 tools/decode.py                          # 3 s on channel 37, everything
    python3 tools/decode.py --filter MYTAG           # only packets containing "MYTAG"
    python3 tools/decode.py --filter d7:40:9e:56:44:87 --expect 42148744...  # bit errors vs expected PDU
    python3 tools/decode.py --file capture.txt       # decode a saved `rx` reply
    python3 tools/decode.py --self-test              # no hardware

The scanner (firmware 1.3+) matches the advertising access address and returns
the raw on-air bytes; de-whitening and the CRC-24 check happen here, so damaged
packets are kept and shown. Same algorithms as the browser interface.
"""
import argparse
import re
import sys
import time

PDU_TYPES = ["ADV_IND", "ADV_DIRECT_IND", "ADV_NONCONN_IND", "SCAN_REQ", "SCAN_RSP",
             "CONNECT_IND", "ADV_SCAN_IND", "ADV_EXT_IND"]
AD_NAMES = {0x01: "Flags", 0x02: "UUID16 (part)", 0x03: "UUID16", 0x06: "UUID128 (part)",
            0x07: "UUID128", 0x08: "Short name", 0x09: "Complete name", 0x0A: "TX power",
            0x16: "Service data", 0x19: "Appearance", 0xFF: "Manufacturer data"}
CH_MHZ = {37: 2402, 38: 2426, 39: 2480}


def ble_whiten(data, ch):
    """BLE whitening (x^7 + x^4 + 1, channel-seeded); its own inverse."""
    r = [1, (ch >> 5) & 1, (ch >> 4) & 1, (ch >> 3) & 1, (ch >> 2) & 1, (ch >> 1) & 1, ch & 1]
    out = []
    for b in data:
        o = 0
        for i in range(8):
            bit = r[6]
            o |= (((b >> i) & 1) ^ bit) << i
            r = [bit, r[0], r[1], r[2], r[3] ^ bit, r[4], r[5]]
        out.append(o)
    return out


def ble_crc24(data, init=0x555555):
    """BLE CRC-24 over header + payload, in on-air byte order."""
    state = int(f"{init:024b}"[::-1], 2)
    for b in data:
        cur = b
        for _ in range(8):
            nb = (state ^ cur) & 1
            cur >>= 1
            state >>= 1
            if nb:
                state |= 1 << 23
                state ^= 0x5A6000
    return [state & 0xFF, (state >> 8) & 0xFF, (state >> 16) & 0xFF]


def parse_ad(data):
    out, i = [], 0
    while i < len(data):
        n = data[i]
        if n == 0:
            break
        if i + 1 + n > len(data):
            out.append({"offset": i, "bad": True, "len": n})
            break
        t, v = data[i + 1], data[i + 2:i + 1 + n]
        if t in (0x08, 0x09):
            text = '"' + "".join(chr(c) if 32 <= c < 127 else "?" for c in v) + '"'
        elif t == 0xFF and len(v) >= 2:
            text = f"company 0x{v[1]:02x}{v[0]:02x}, {bytes(v[2:]).hex()}"
        else:
            text = bytes(v).hex()
        out.append({"offset": i, "len": n, "type": t, "name": AD_NAMES.get(t, f"AD 0x{t:02x}"),
                    "value": v, "text": text})
        i += 1 + n
    return out


def decode_adv(raw, ch):
    """Decode on-air bytes that follow the access address (still whitened)."""
    d = ble_whiten(raw, ch)
    typ, length = d[0] & 0x0F, d[1]
    len_ok = 6 <= length <= 37 and 2 + length + 3 <= len(raw)
    L = max(0, min(length, len(raw) - 5))
    pdu, crc_rx = d[:2 + L], d[2 + L:5 + L]
    crc_calc = ble_crc24(pdu)
    payload = pdu[2:]
    ad = parse_ad(payload[6:]) if typ in (0, 2, 4, 6) else []
    name = next((a["text"][1:-1] for a in ad if a.get("type") in (0x08, 0x09)), "")
    return {"type": PDU_TYPES[typ] if typ < 8 else f"type {typ}", "txadd": (d[0] >> 6) & 1,
            "len": length, "len_ok": len_ok, "addr": ":".join(f"{b:02x}" for b in reversed(payload[:6])),
            "ad": ad, "name": name, "pdu": pdu, "crc_rx": crc_rx, "crc_calc": crc_calc,
            "crc_ok": len_ok and crc_rx == crc_calc}


def bit_errors(dec, expected):
    exp = expected + ble_crc24(expected)
    got = dec["pdu"] + dec["crc_rx"]
    n = max(len(exp), len(got))
    pad = lambda a: a + [0] * (n - len(a))
    return sum(bin(x ^ y).count("1") for x, y in zip(pad(got), pad(exp)))


def parse_rx(text):
    h = re.search(r"RX ch=(\d+) mhz=(\d+) ms=(\d+) count=(\d+) dropped=(\d+)", text)
    if not h:
        return None
    seen = re.search(r" seen=(\d+)", text)
    pkts = [{"t": int(m.group(1)), "rssi": int(m.group(2)), "raw": list(bytes.fromhex(m.group(3)))}
            for m in re.finditer(r"^P (\d+) (-?\d+) ([0-9a-f]+)\s*$", text, re.M)]
    return {"ch": int(h.group(1)), "ms": int(h.group(3)), "dropped": int(h.group(5)),
            "seen": int(seen.group(1)) if seen else None, "pkts": pkts}


def filter_arg(f):
    """The board's filter argument, built as the GUI's rxFilterArg does: a 12-digit address with
    colons or dashes removed, or text (matched exactly, including case). None if unusable: the
    shell splits arguments at spaces, and the board takes at most 31 characters."""
    f = (f or "").strip()
    if not f:
        return ""
    a = f.replace(":", "").replace("-", "")
    if re.fullmatch(r"[0-9a-fA-F]{12}", a):
        return a.lower()
    return f if re.fullmatch(r"\S{1,31}", f) else None


def capture(port, ch, ms, flt):
    import serial
    ansi = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
    cmd = f"rx {ch} {ms} 200" + (f" {flt}" if flt else "")
    with serial.Serial(port, 115200, timeout=0.1) as s:
        s.write(b"\r\n")
        time.sleep(0.4)
        s.read(100000)
        s.write(cmd.encode() + b"\r\n")
        buf, t0 = "", time.time()
        while time.time() - t0 < ms / 1000 + 15:
            buf += s.read(100000).decode(errors="replace")
            if re.search(r"^END\s*$", ansi.sub("", buf).replace("\r", ""), re.M):
                break
    return ansi.sub("", buf).replace("\r", "")


def report(r, expected=None, ok_only=False):
    rows = [(p, decode_adv(p["raw"], r["ch"])) for p in r["pkts"]]
    if ok_only:
        rows = [x for x in rows if x[1]["crc_ok"]]
    ok = sum(d["crc_ok"] for _, d in rows)
    extra = f", {r['seen']} on air" if r.get("seen") is not None else ""
    print(f"{len(rows)} packets on channel {r['ch']}{extra}; {ok} with a valid CRC")
    print(f"{'t ms':>8} {'RSSI':>5} {'CRC':4} {'type':16} {'address':17}  content" + ("   bit errors" if expected else ""))
    for p, d in rows:
        content = f'"{d["name"]}"' if d["name"] else ", ".join(a.get("name", "?") for a in d["ad"]) or "-"
        be = f"   {bit_errors(d, expected)}" if expected else ""
        print(f"{p['t'] / 1000:8.1f} {p['rssi']:5d} {'OK' if d['crc_ok'] else 'FAIL':4} {d['type']:16} {d['addr']}  {content}{be}")


def _self_test():
    sample = [0x42, 0x14, 1, 2, 3, 4, 5, 0xC6, 2, 1, 4, 10, 9] + list(b"BENCH-REF")
    air = ble_whiten(sample + ble_crc24(sample), 37) + [0x55] * (42 - len(sample) - 3)
    d = decode_adv(air, 37)
    assert d["crc_ok"] and d["name"] == "BENCH-REF" and d["addr"] == "c6:05:04:03:02:01", d
    assert bit_errors(d, sample) == 0
    bad = list(air)
    bad[10] ^= 0x04
    assert not decode_adv(bad, 37)["crc_ok"] and bit_errors(decode_adv(bad, 37), sample) == 1
    for f in ("c6:05:04:03:02:01", "C6-05-04-03-02-01", "c60504030201"):
        assert filter_arg(f) == "c60504030201", f
    assert filter_arg("BENCH-REF") == "BENCH-REF" and filter_arg("") == ""
    assert filter_arg("my tag") is None and filter_arg("x" * 32) is None
    print("decode.py self-test passed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ch", type=int, default=37, choices=[37, 38, 39])
    ap.add_argument("--ms", type=int, default=3000)
    ap.add_argument("--filter", default="", help="address (aa:bb:.., aa-bb-.. or 12 hex digits) or text (exact, case-sensitive), applied on the board")
    ap.add_argument("--expect", help="expected PDU hex (header + payload): report bit errors")
    ap.add_argument("--ok-only", action="store_true")
    ap.add_argument("--file", help="decode a saved rx reply instead of capturing")
    ap.add_argument("--port")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        _self_test()
        sys.exit(0)
    if a.file:
        text = open(a.file).read()
    else:
        sys.path.insert(0, __import__("os").path.dirname(__file__))
        from scan import find_scanner
        flt = filter_arg(a.filter)
        if flt is None:
            sys.exit("--filter: a 12-digit address, or up to 31 characters of text without spaces")
        text = capture(a.port or find_scanner(), a.ch, a.ms, flt)
    r = parse_rx(text)
    if not r:
        sys.exit("no capture in the reply (scanner firmware 1.3 or later is needed)")
    exp = list(bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", a.expect))) if a.expect else None
    report(r, exp, a.ok_only)

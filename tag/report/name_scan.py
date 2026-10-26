"""Capture channel 37 by NAME text (any address) and list who sends it."""
import sys, time, re, collections
sys.path.insert(0, "/Users/sandeep/Downloads/439/tag"); sys.path.insert(0, "/Users/sandeep/Downloads/439/scanner")
from link_watch import Shell
from decode import decode_adv, parse_rx
port, seconds, label, logpath = sys.argv[1], float(sys.argv[2]), sys.argv[3], sys.argv[4]
log = []; sc = Shell(port, "scanner", log)
def carrier():
    m = re.search(r"avg (-?\d+) dBm", sc.cmd("watch 10 300", 3, r"^CH \d+ .*over \d+ ms")); return int(m.group(1)) if m else None
seen = collections.Counter(); t0 = time.monotonic()
print(f"[{label}] filter by payload text, any address")
while time.monotonic() - t0 < seconds:
    c1 = carrier()
    for flt in ("CS439", "BENCH"):
        r = parse_rx(sc.cmd(f"rx 37 2500 200 {flt}", 6, r"^END")) or {"pkts": []}
        for p in r["pkts"]:
            d = decode_adv(p["raw"], 37)
            seen[(flt, d["addr"], d["name"] or "(name damaged)", "CRC OK" if d["crc_ok"] else "CRC fail", "carrier on" if (c1 or -200) > -70 else "carrier off")] += 1
    c2 = carrier()
    print(f"  t={time.monotonic()-t0:5.0f}s carrier {c1}/{c2} dBm", flush=True)
sc.close(); open(logpath, "w").write("".join(log))
print("packets by (filter, address, name, CRC, carrier):")
for k, v in sorted(seen.items(), key=lambda kv: -kv[1]): print(f"  {v:4d}  {k}")
if not seen: print("  none")

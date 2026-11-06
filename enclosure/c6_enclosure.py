#!/usr/bin/env python3
"""3D-printed enclosure for the CS439 tag: ESP32-C6-DevKitC-1 v1.2 and its wiring.

The board sits upside down: components face the floor, header pins and jumpers
face up into a tall cavity that also holds the folded wires and breakouts.

    python3 c6_enclosure.py               # write STL, STEP
    python3 c6_enclosure.py --self-test   # collision checks only

Needs cadquery, so unlike the rest of this project it is not numpy-only.
Change the numbers under "Measure on your parts" and re-run; everything follows.

Coordinates, in mm, with the board in its installed (flipped) position:
  x  across the board, 0..25.4 (the flip turns Espressif's x into 25.4 - x)
  y  along the board, 0 at the USB edge of the PCB, 51.8 at the PCB's far edge
  z  up, 0 at the bottom of the case

Sources for the board numbers: Espressif esp32-c6-devkitc-1-dimensions_v1.2.dxf
and esp32-c6-devkitc-1-pcb-layout_v1.2.pdf.
"""
import sys
from pathlib import Path

import cadquery as cq

HERE = Path(__file__).resolve().parent

# ---- From Espressif's v1.2 drawing -------------------------------------------
PCB_W = 25.40
PCB_L = 51.80
MODULE_W = 18.00
MODULE_OVERHANG = 6.35          # module past the PCB's far edge
BOARD_L = PCB_L + MODULE_OVERHANG   # 58.15
USB_SLOT_X = (1.18, 9.82, 15.58, 24.22)   # shell slots, Espressif's x
USB_CX = ((USB_SLOT_X[0] + USB_SLOT_X[1]) / 2, (USB_SLOT_X[2] + USB_SLOT_X[3]) / 2)   # 5.50, 19.90
RESET_XY = (7.70, 12.775)       # centre of the button's pads, Espressif's x
BOOT_XY = (17.70, 12.775)
HEADER_X = (1.27, 24.13)
HEADER_Y = (12.125, 50.225)     # first and last pin of the 16-pin rows
PITCH = 2.54

# ---- Measure on your parts (assumed values, not from the drawing) ------------
USB_H = 3.2             # USB-C shell height above the PCB; module is about the same
PCB_T = 1.6
PLUG_W, PLUG_H = 12.35, 6.5   # moulded grip of the cable: the cutout must pass it
HEADER_BODY_H = 2.5
JUMPER_H = 14.0         # plastic housing of a Dupont jumper
SMA_HOLE_D = 6.7        # 1/4-36 thread is 6.35 mm; printed holes come out small
SMA_Z = 18.0            # height of the SMA hole on the end wall
ABOVE_PCB = 24.0        # free height over the pins' side of the board: wires go here

# ---- Case ---------------------------------------------------------------------
WALL = 2.0              # SMA thread must pass through this, so keep it thin
FLOOR = 1.6
LID_T = 1.6
STANDOFF = 1.6          # pads under the USB shells and module; lets the plug cutout fit
FIT_SIDE_PCB = 0.15     # PCB edge to wall, below the PCB's top face
FIT_SIDE_UPPER = 0.5    # above it, for header bodies that may overhang the PCB edge
FIT_END = 0.25          # module tip to the far wall
FIT_LID = 0.15          # lid skirt to wall
CUT_W, CUT_H = 12.6, 7.0
SKIRT_H = 4.0
SKIRT_T = 1.2
BUTTON_HOLE_D = 3.2
CORNER_R = 2.5

Z_PCB_BOTTOM = FLOOR + STANDOFF + USB_H     # the face with the components
Z_PCB_TOP = Z_PCB_BOTTOM + PCB_T            # the face with the pins
H = Z_PCB_TOP + ABOVE_PCB                   # top of the base's walls
USB_PAST_PCB = 0.40             # the shells stick out this far past the PCB edge
Y_IN0 = -USB_PAST_PCB - 0.10    # USB wall, clear of the shells as the board drops in
Y_IN1 = BOARD_L + FIT_END
Y_STOP = -0.05                  # strip on that wall: where the PCB edge stops
X0, X1 = -FIT_SIDE_UPPER - WALL, PCB_W + FIT_SIDE_UPPER + WALL
Y0, Y1 = Y_IN0 - WALL, Y_IN1 + WALL
USB_Z = Z_PCB_BOTTOM - USB_H / 2
SNAP_Z = H - 2.0
RIB_Z = Z_PCB_BOTTOM + 0.3      # far ribs stop just above the module's overhang
RIB_X = (PCB_W / 2 - 7.0, PCB_W / 2 + 7.0)
USB_RIB_Z = Z_PCB_TOP + 0.2     # USB rib stops just above the PCB
USB_RIB_X = PCB_W / 2           # centred: clear of the shell solder at x = 9.82 and 15.58
STRIP_X = (11.8, 13.6)          # inside the pillar between the two cutouts


def flip(x):
    """Espressif's x, as seen once the board is upside down."""
    return PCB_W - x


USB_X = {"UART": flip(USB_CX[0]), "USB": flip(USB_CX[1])}


def box(x0, x1, y0, y1, z0, z1):
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def rounded(x0, x1, y0, y1, z0, z1, r):
    return box(x0, x1, y0, y1, z0, z1).edges("|Z").fillet(r)


def make_base():
    b = rounded(X0, X1, Y0, Y1, 0, H, CORNER_R).faces("<Z").chamfer(0.6)
    b = b.cut(box(-FIT_SIDE_PCB, PCB_W + FIT_SIDE_PCB, Y_IN0, Y_IN1, FLOOR, Z_PCB_TOP))
    b = b.cut(rounded(-FIT_SIDE_UPPER, PCB_W + FIT_SIDE_UPPER, Y_IN0, Y_IN1, Z_PCB_TOP, H + 1, 1.0))

    # pads the board rests on: its USB shells and module, with the rest clear of the floor
    for x in USB_X.values():
        b = b.union(box(x - 4.2, x + 4.2, 0.6, 7.5, FLOOR - 0.1, FLOOR + STANDOFF))
    b = b.union(box(flip(20.4), flip(5.0), 36.0, 56.0, FLOOR - 0.1, FLOOR + STANDOFF))

    # strip the PCB edge stops against when a cable is pulled out
    b = b.union(box(STRIP_X[0], STRIP_X[1], Y_IN0 - 0.1, Y_STOP, FLOOR - 0.1, Z_PCB_TOP))

    # USB cutouts, big enough for the cable's moulded grip to reach the connector
    for x in USB_X.values():
        cut = (cq.Workplane("XZ", origin=(x, Y0 - 1, USB_Z)).rect(CUT_W, CUT_H).extrude(-(1 + WALL + 0.2))
               .edges("|Y").fillet(0.6))
        b = b.cut(cut)

    # SMA, RESET and BOOT
    b = b.cut(cq.Workplane("XZ", origin=(PCB_W / 2, Y1 + 1, SMA_Z)).circle(SMA_HOLE_D / 2).extrude(1 + WALL + 1))
    for bx, by in (RESET_XY, BOOT_XY):
        b = b.cut(cq.Workplane("XY", origin=(flip(bx), by, -1)).circle(BUTTON_HOLE_D / 2).extrude(FLOOR + 2))

    # lid snap grooves, and a notch to open the lid with a fingernail
    for gx0, gx1 in ((-FIT_SIDE_UPPER - 0.5, -FIT_SIDE_UPPER + 0.1), (PCB_W + FIT_SIDE_UPPER - 0.1, PCB_W + FIT_SIDE_UPPER + 0.5)):
        b = b.cut(box(gx0, gx1, 21.0, 37.0, SNAP_Z - 0.8, SNAP_Z + 0.8))
    b = b.cut(box(PCB_W / 2 - 4, PCB_W / 2 + 4, Y0 - 1, Y_IN0 + 1, H - 1.2, H + 1))

    # labels, as they read from outside; the flip swaps the ports left to right
    for name, x in USB_X.items():
        label = cq.Workplane("XZ", origin=(x, Y0, USB_Z + CUT_H / 2 + 3.2)).text(name, 3.6, -0.4, combine=False, kind="bold")
        b = b.cut(label)
    return b


def make_lid(ridges=True):
    """In its closed position; print_lid() turns it over for printing."""
    lid = rounded(X0, X1, Y0, Y1, H, H + LID_T, CORNER_R).faces(">Z").chamfer(0.6)
    sx0, sx1 = -FIT_SIDE_UPPER + FIT_LID, PCB_W + FIT_SIDE_UPPER - FIT_LID
    sy0, sy1 = Y_IN0 + FIT_LID, Y_IN1 - FIT_LID
    skirt = rounded(sx0, sx1, sy0, sy1, H - SKIRT_H, H + 0.1, 0.9)
    skirt = skirt.cut(rounded(sx0 + SKIRT_T, sx1 - SKIRT_T, sy0 + SKIRT_T, sy1 - SKIRT_T, H - SKIRT_H - 1, H, 0.5))
    lid = lid.union(skirt)

    # ribs that hold the board down once the lid is shut: two on the module's overhang,
    # one on the PCB at the USB end
    for x in RIB_X:
        lid = lid.union(box(x - 1.6, x + 1.6, sy1 - 2.4, sy1, RIB_Z, H + 0.1))
    lid = lid.union(box(USB_RIB_X - 1.6, USB_RIB_X + 1.6, sy0, sy0 + 2.4, USB_RIB_Z, H + 0.1))

    # snap ridges, one on each long side
    h = 0.35
    for sign, xs in ((-1, sx0), (1, sx1)) if ridges else ():
        prof = [(xs - sign * 0.1, SNAP_Z - 0.7), (xs + sign * h, SNAP_Z - 0.1), (xs + sign * h, SNAP_Z + 0.1), (xs - sign * 0.1, SNAP_Z + 0.7)]
        lid = lid.union(cq.Workplane("XZ", origin=(0, 36.0, 0)).polyline(prof).close().extrude(14.0))
    return lid


def print_lid(lid):
    """Plate on the bed, skirt and ribs up."""
    return lid.rotate((0, 0, 0), (1, 0, 0), 180).translate((0, Y0 + Y1, H + LID_T))


def make_board():
    """The board in place, with a jumper on every pin: the worst case for fit."""
    parts = {
        "pcb": box(0, PCB_W, 0, PCB_L, Z_PCB_BOTTOM, Z_PCB_TOP),
        "module": box(PCB_W / 2 - MODULE_W / 2, PCB_W / 2 + MODULE_W / 2, PCB_L + MODULE_OVERHANG - 25.5, BOARD_L,
                      Z_PCB_BOTTOM - USB_H, Z_PCB_BOTTOM),
    }
    for i, x in enumerate(USB_X.values()):
        parts[f"usb{i}"] = box(x - 4.47, x + 4.47, -USB_PAST_PCB, 7.0, Z_PCB_BOTTOM - USB_H, Z_PCB_BOTTOM)
    y0, y1 = HEADER_Y[0] - PITCH / 2, HEADER_Y[1] + PITCH / 2
    for i, x in enumerate(HEADER_X):
        fx = flip(x)
        parts[f"header{i}"] = box(fx - PITCH / 2, fx + PITCH / 2, y0, y1, Z_PCB_TOP, Z_PCB_TOP + HEADER_BODY_H)
        parts[f"jumpers{i}"] = box(fx - PITCH / 2, fx + PITCH / 2, y0, y1, Z_PCB_TOP + HEADER_BODY_H,
                                   Z_PCB_TOP + HEADER_BODY_H + JUMPER_H)
    return parts


def make_plugs():
    return [box(x - PLUG_W / 2, x + PLUG_W / 2, -40, -USB_PAST_PCB, USB_Z - PLUG_H / 2, USB_Z + PLUG_H / 2) for x in USB_X.values()]


def make_sma():
    """1/4-36 bulkhead body through the end wall, with a 10 mm washer and nut inside."""
    body = cq.Workplane("XZ", origin=(PCB_W / 2, Y1 + 8, SMA_Z)).circle(3.175).extrude(20)
    nut = cq.Workplane("XZ", origin=(PCB_W / 2, Y_IN1, SMA_Z)).circle(5.0).extrude(3)
    return body, nut


def overlap(a, b):
    """Volume shared by two solids, in mm^3."""
    try:
        s = a.intersect(b)
        return sum(v.Volume() for v in s.vals())
    except ValueError:
        return 0.0


def _self_test(base=None, lid=None):
    base = base or make_base()
    lid = lid or make_lid()
    limit = 1e-3
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        fails += not ok
        print(f"  {'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}")

    print(f"outer {X1 - X0:.1f} x {Y1 - Y0:.1f} x {H + LID_T:.1f} mm; board {BOARD_L:.2f} x {PCB_W:.2f} mm")
    for name, part in make_board().items():
        for pname, p in (("base", base), ("lid", lid)):
            v = overlap(p, part)
            if v > limit:
                check(f"{name} clear of {pname}", False, f"{v:.3f} mm^3 overlap")
    check("board and jumpers clear of base and lid", fails == 0)
    board = make_board()
    v = max(overlap(base, p.translate((0, 0, z))) for p in board.values() for z in (0.5, 2, 4, 8, 16, 24, 30))
    check("board drops straight in, jumpers attached", v <= limit, f"{v:.3f} mm^3 overlap")
    plain = make_lid(ridges=False)
    v = max(max(overlap(plain, p.translate((0, 0, -z))) for p in board.values()) for z in (0.5, 2, 4, 8, 16, 24))
    v2 = max(overlap(plain.translate((0, 0, z)), base) for z in (0.5, 2, 4, 8, 16, 24))
    check("lid closes straight down over board and base", max(v, v2) <= limit, f"{max(v, v2):.3f} mm^3 overlap")
    for name, p in zip(USB_X, make_plugs()):
        v = overlap(base, p)
        check(f"{name} plug passes the cutout", v <= limit, f"{PLUG_W} x {PLUG_H} mm grip, {v:.3f} mm^3 overlap")
    body, nut = make_sma()
    check("SMA body passes the hole", overlap(base, body) <= limit)
    check("SMA nut clear of the lid's ribs", overlap(lid, nut) <= limit)
    v = overlap(base, lid)
    check("closed lid clear of base", v <= limit, f"{v:.3f} mm^3 overlap")
    print(f"  INFO  module back at z={Z_PCB_BOTTOM:.1f}, far ribs end at z={RIB_Z:.1f}; PCB top at z={Z_PCB_TOP:.1f}, "
          f"USB rib ends at z={USB_RIB_Z:.1f}; jumper tops at "
          f"z={Z_PCB_TOP + HEADER_BODY_H + JUMPER_H:.1f}, roof at z={H:.1f}, skirt from z={H - SKIRT_H:.1f}")
    print("c6_enclosure self-test " + ("passed" if not fails else f"FAILED ({fails})"))
    return fails == 0


def export(base, lid):
    tol = dict(tolerance=0.02, angularTolerance=0.15)
    cq.exporters.export(base, str(HERE / "c6_tag_base.stl"), **tol)
    cq.exporters.export(print_lid(lid), str(HERE / "c6_tag_lid.stl"), **tol)
    fit = base.intersect(box(X0 - 1, X1 + 1, Y0 - 1, 11.0, -1, Z_PCB_TOP + 7))
    cq.exporters.export(fit, str(HERE / "c6_tag_fit_test.stl"), **tol)
    whole = cq.Compound.makeCompound(base.vals() + lid.vals())
    cq.exporters.export(cq.Workplane(obj=whole), str(HERE / "c6_tag_enclosure.step"))


if __name__ == "__main__":
    base, lid = make_base(), make_lid()
    ok = _self_test(base, lid)
    if "--self-test" in sys.argv:
        sys.exit(0 if ok else 1)
    export(base, lid)
    print("written to", HERE)
    sys.exit(0 if ok else 1)

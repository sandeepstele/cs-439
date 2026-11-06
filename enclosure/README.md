# Tag enclosure

Case for the ESP32-C6-DevKitC-1 v1.2 tag. The board sits upside down: components
face the floor, pins and jumpers face up into a tall space for the folded wires.

Outer size 30.4 × 62.9 × 33.6 mm. The board is 25.4 × 58.15 mm.

| File | What it is |
|---|---|
| `c6_tag_fit_test.stl` | USB end only. Print this first. |
| `c6_tag_base.stl` | Case body |
| `c6_tag_lid.stl` | Lid |
| `c6_tag_enclosure.step` | Both parts, editable in Fusion, FreeCAD or Onshape |
| `c6_enclosure.py` | Source. Every size is a named number at the top. |
| `preview_*.png` | Renders |

## Print

Ready-to-print G-code is in `gcode/`. It works only on an Original Prusa i3
MK3S or MK3S+ with a 0.4 mm nozzle and PLA, and uses 0.2 mm layers, 3 walls, 20 %
infill and no supports. For any other printer or filament, re-slice it.

| File | Time | Filament |
|---|---|---|
| `gcode/fit_test_MK3S_PLA.gcode` | 20 min | 2.4 g |
| `gcode/base_MK3S_PLA.gcode` | 1 h 31 min | 17.1 g |
| `gcode/lid_MK3S_PLA.gcode` | 36 min | 5.5 g |

Times and weights are PrusaSlicer's estimates. Use the STL files as they are
oriented: base floor down, lid plate down. Avoid carbon-fibre, metal-filled or
conductive filament, because the case sits next to the antenna.

To re-slice from the command line:

    PrusaSlicer --load gcode/mk3s_pla.ini --export-gcode --output out.gcode c6_tag_base.stl

`mk3s_pla.ini` is Prusa's MK3S, 0.20mm QUALITY and Generic PLA presets, flattened.
Avoid `--printer-profile`: with a bare data folder it silently fell back to a
generic printer. Check `printer_model` in the G-code if you slice another way.

## Measure first

These are not on Espressif's drawing. Check them on your parts, or change the
named number in `c6_enclosure.py`.

| Part | Assumed | Number |
|---|---|---|
| USB-C shell height above the PCB | 3.2 mm | `USB_H` |
| Cable's moulded grip | up to 12.35 × 6.5 mm | `PLUG_W`, `PLUG_H` |
| SMA | panel-mount jack, 1/4-36 thread, fits a 6.7 mm hole and a 2 mm wall | `SMA_HOLE_D`, `WALL` |
| Dupont jumper housing | 14 mm | `JUMPER_H` |
| Room needed for wires and breakouts | 24 mm above the PCB | `ABOVE_PCB` |

## Fit test

Slide the C6's USB end into `c6_tag_fit_test.stl` and plug in a cable. The cable
should seat fully. If the walls are tight on the PCB, raise `FIT_SIDE_PCB`.

## Assembly

1. Fit the SMA through the end wall and tighten the nut.
2. Lower the C6 straight in, pins up, USB ports toward the cutouts.
3. Fold the wires and breakouts into the space above it. Between the two jumper
   rows the space is 20 mm wide and 24 mm tall. Insulate the breakouts so bare
   joints cannot touch each other or the header pins.
4. Press the lid on until both sides click. Its three ribs hold the board down.
   Open it with a fingernail in the notch at the USB end.

RESET and BOOT are reached through the two floor holes, with a toothpick.
Seen from below with the USB end nearest you, RESET is on the left.

Folding the wires moves the RF path, and this tag is sensitive to position, so
re-run `zeroscatter/run_controls.py --tag c6` once it is closed.

## Change a size

    pip install cadquery
    python3 c6_enclosure.py --self-test    # fit checks only
    python3 c6_enclosure.py                # checks, then writes STL and STEP

The self-test puts a model of the board in the case, with a jumper on every pin,
and checks that it drops in, that the lid closes, and that a plug and an SMA fit.
It uses the assumed sizes above, so it does not replace the fit test.

Board sizes come from Espressif's v1.2 dimension drawing and PCB layout.

#!/usr/bin/env python3
"""Create the current electrical schematic as editable SVG.

Run from any directory. This is an electrical drawing, not an adapter layout.
Pin assignments: Analog Devices HMC550AE datasheet, pin descriptions, p.5.
https://www.analog.com/media/en/technical-documentation/data-sheets/hmc550ae.pdf
"""
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
PWR, CTL, RF, GND = "#b93038", "#1465b3", "#7041aa", "#303943"
svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1400" height="1000" viewBox="0 0 1400 1000">',
       '<title>Revised BLE backscatter tag circuit: ESP32-C6 and HMC550AE</title>',
       '<desc>Electrical schematic with C1 1000 pF between supply and ground, C2 20 pF in series from RF1 to the antenna, and C3 20 pF between RF2 and ground. Physical adapter pad placement is not specified.</desc>',
       '<style>text{font-family:Arial,Helvetica,sans-serif;fill:#172330} .wire{fill:none;stroke-width:3;stroke-linejoin:round;stroke-linecap:round}</style>',
       '<rect width="1400" height="1000" fill="white"/>']


def text(x, y, value, size=17, color="#172330", weight="normal", anchor="start"):
    svg.append(f'<text x="{x}" y="{y}" font-size="{size}" style="fill:{color}" font-weight="{weight}" text-anchor="{anchor}">{escape(value)}</text>')


def rect(x, y, w, h, fill="white", stroke="#c9d1d9", radius=10):
    svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="2"/>')


def wire(points, color=GND):
    svg.append(f'<polyline class="wire" points="{points}" stroke="{color}"/>')


def dot(x, y, color=GND):
    svg.append(f'<circle cx="{x}" cy="{y}" r="4.5" fill="{color}"/>')


def ground(x, y):
    wire(f'{x},{y} {x},{y+12}')
    for dy, half in [(12, 16), (20, 10), (28, 4)]:
        wire(f'{x-half},{y+dy} {x+half},{y+dy}')


def cap_h(x, y, name):
    wire(f'{x},{y-17} {x},{y+17}', RF)
    wire(f'{x+14},{y-17} {x+14},{y+17}', RF)
    text(x+7, y-31, name, 19, RF, 'bold', 'middle')


text(40, 48, 'BLE BACKSCATTER TAG — REVISED CIRCUIT', 29, weight='bold')
text(40, 78, 'ESP32-C6 + HMC550AE SPST switch | Three ceramic capacitors | Revision: 2026-10-15', 18)
rect(40, 98, 1320, 54, '#fff6dc', '#e7c976')
text(58, 122, 'Electrical connections are defined below. Adapter pad locations are NOT yet verified.', 18, weight='bold')
text(58, 142, 'Moving capacitors onto suitable isolated pads does not change the circuit; keep RF connections short.', 15)

rect(40, 174, 1320, 493, '#fbfcfe')
rect(75, 225, 225, 310, '#edf5fc', '#1465b3')
text(95, 254, 'ESP32-C6', 22, CTL, 'bold')
text(95, 277, 'USB-powered controller', 15)
text(287, 306, '3V3', 18, PWR, 'bold', 'end')
text(287, 396, 'GPIO 7 / MOSI', 17, CTL, 'bold', 'end')
text(287, 456, 'GND', 18, GND, 'bold', 'end')
text(287, 506, 'GPIO 6 / SCK', 17, '#65717c', 'normal', 'end')
text(95, 527, 'Wi-Fi / Bluetooth radios off', 14)
wire('300,310 650,310', PWR)
text(330, 296, '3.3 V supply', 16, PWR)
wire('300,400 650,400', CTL)
text(330, 425, 'SPI2 DMA waveform, 80 Mbit/s', 15, CTL)
wire('300,460 335,460 335,590 1200,590')
wire('300,510 319,510', '#8e99a4')
wire('314,505 324,515', '#8e99a4')
wire('314,515 324,505', '#8e99a4')
text(350, 516, 'Leave unconnected', 15, '#65717c')

# C1 decoupling uses a local ground symbol to avoid crossing control wires.
dot(460, 310, PWR)
wire('460,310 460,332', PWR)
wire('442,332 478,332', PWR)
wire('442,346 478,346', PWR)
wire('460,346 460,357')
ground(460, 357)
text(490, 340, 'C1  1000 pF', 19, PWR, 'bold')
text(490, 361, '1 nF · pin 4 to GND', 15)

rect(650, 235, 230, 270, 'white', '#303943')
text(765, 265, 'U1  HMC550AE', 21, weight='bold', anchor='middle')
text(765, 286, 'SPST RF switch', 16, anchor='middle')
text(663, 316, '4  Vdd', 17, PWR)
text(663, 406, '6  Vctl', 17, CTL)
text(866, 332, 'RF1  1', 17, RF, anchor='end')
text(866, 431, 'RF2  3', 17, RF, anchor='end')
text(700, 486, '5 GND', 15, anchor='middle')
text(818, 486, '2 GND', 15, anchor='middle')
wire('700,505 700,590')
wire('818,505 818,590')
dot(700, 590)
dot(818, 590)

# RF1 feeds one arm only through the series DC-blocking capacitor.
wire('880,340 980,340', RF)
cap_h(980, 340, 'C2  20 pF')
wire('994,340 1200,340', RF)
dot(1200, 340, RF)
wire('1200,340 1200,218', RF)
text(1220, 239, 'Arm A', 18, RF, 'bold')
text(1220, 262, '30 mm wire', 16)
text(1030, 367, 'Series DC block', 15, RF)

# Antenna arms form two distinct feed nodes, not a short across the feed.
dot(1200, 388, RF)
wire('1200,388 1200,515', RF)
wire('1200,388 1150,388 1150,590')
dot(1150, 590)
text(1220, 469, 'Arm B', 18, RF, 'bold')
text(1220, 492, '30 mm wire', 16)
text(1220, 515, 'to GND', 16)
text(1220, 369, 'Feed gap', 13, '#65717c')

# RF2 is an approximate RF short through C3, not a direct DC short.
wire('880,430 980,430', RF)
cap_h(980, 430, 'C3  20 pF')
wire('994,430 1060,430 1060,590')
dot(1060, 590)
text(910, 482, 'RF2 → C3 → GND', 16, RF)
text(910, 505, 'Keep C3 in series.', 15)

ground(390, 590)
text(675, 626, 'All GND symbols connect together: C6 GND, pins 2/5, C1, C3 and arm B.', 16, GND, anchor='middle')
text(675, 650, 'External carrier: 2410 MHz  •  Switch pattern: 8 MHz subcarrier  •  Target: 2402 MHz / BLE ch. 37', 15, anchor='middle')

rect(40, 687, 655, 242, 'white')
text(60, 720, 'WHERE EACH CAPACITOR CONNECTS', 19, weight='bold')
text(60, 748, 'Part', 16, weight='bold')
text(235, 748, 'First terminal', 16, weight='bold')
text(450, 748, 'Second terminal', 16, weight='bold')
wire('60,760 675,760', '#dce2e8')
for y, part, a, b, col in [
        (787, 'C1  1000 pF', 'Pin 4 / 3V3', 'GND', PWR),
        (824, 'C2  20 pF', 'Pin 1 / RF1', 'Antenna arm A', RF),
        (861, 'C3  20 pF', 'Pin 3 / RF2', 'GND', RF)]:
    text(60, y, part, 17, col, 'bold')
    text(235, y, a, 17)
    text(450, y, b, 17)
text(60, 901, 'Ceramic capacitors: either orientation; keep all three near U1.', 16)

rect(715, 687, 645, 242, '#f4f8fc')
text(735, 720, 'BEFORE CHOOSING SOLDER PADS', 19, weight='bold')
text(735, 750, '• Put U1 on a compatible six-pad SOT-23 adapter.', 17)
text(735, 780, '• Each capacitor must bridge its two specified nodes.', 17)
text(735, 810, '• Spare pads may be joined by existing copper traces.', 17)
text(735, 840, '• Check those traces with a meter; keep RF leads short.', 17)
text(735, 870, '• Physical placement needs photos of both adapter sides.', 17)
text(735, 903, 'Symbol positions here are NOT the package pin orientation.', 16, '#9b3036', 'bold')

text(40, 957, 'Unplug USB before assembly. Power the switch from C6 3V3; connect GPIO 7 only with the switch supply present.', 16)
text(40, 981, 'Reference: Analog Devices HMC550AE datasheet, pin descriptions p.5. Open and short are both reflective load states.', 14, '#65717c')
svg.append('</svg>')
for filename in ['circuit_diagram.svg', 'wiring_c6.svg']:
    (HERE / filename).write_text('\n'.join(svg) + '\n')
print(HERE / 'circuit_diagram.svg')

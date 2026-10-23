# ZeroScatter BLE: a Bluetooth backscatter tag with no RF parts

Three boards, nothing else:

| Role | Board | What it does |
|---|---|---|
| Emitter | nRF5340-DK (existing bench firmware) | Plain carrier, no data, at 2410 MHz |
| Tag | **Raspberry Pi Pico 2** + two 30 mm wires | Reflects the carrier; its pin is the modulator |
| Receiver | nRF5340-DK (existing scanner firmware) | Captures channel 37, de-whitens, checks CRC-24 |

The tag has **no radio, no RF switch, no capacitors and no breakout board**.
A wire antenna goes straight onto one GPIO. Switching that pin between
*output* and *input* changes its impedance at 2.4 GHz, so the reflection
changes. The Pico's PIO does this at 80 MHz timing to trace the same CS439
advertisement your ESP32-C6 tag replays (byte-identical pattern). The Pico 2
(not the Pico 2 W) has no radio on the board at all.

## 1. Project formulation

**Title.** ZeroScatter BLE on a microcontroller pin: a BLE backscatter tag with
zero added RF components.

**Question.** Can a standard microcontroller pin, with only a wire antenna,
produce a BLE advertisement that a commodity BLE radio receives with a valid
CRC, using a +3 dBm commodity Nordic radio as the carrier?

**Approach.** The idea is from the ZeroScatter line of work at UW (Reynolds
group): a tri-state pin presents two different RF impedances depending on
its direction [1–3]. Their BLE demonstrations used an FPGA with a +30 dBm
signal generator [2], and a Pico 2 with a +20 dBm carrier and two-frequency
FSK received by an iPhone [3]. This project changes three things:

1. **Waveform.** Phase-shaped GFSK (the IBLE approach [5]) instead of two-tone
   FSK, reusing this repo's validated packet generator.
2. **Carrier.** A +3 dBm Nordic dev kit instead of lab signal generators.
3. **Evidence.** Bit-level decode with CRC-24 on our own scanner, plus negative
   controls that rule out the emitter and the tag radiating on its own.

All code is open. As far as I found, no ZeroScatter code has been released.

**Expected result.** A pin reflects far less than a switch. ZeroScatterPico
measured |ΔΓ| = 0.039 on an RP2350 pin [3], against up to 2 for open/short.
That makes the pin about 34 dB weaker. `link_budget.py` predicts
reception at **10–30 cm** with the emitter 5–10 cm from the tag, against
metres for the switch. That is enough to demonstrate, not to deploy.

**What counts as success.** CS439 packets with a valid CRC and the exact PDU,
received with carrier + tag running. In both controls (carrier on with the
tag stopped, and tag running with the carrier off) there must be none.

## 2. What is here

| File | Purpose |
|---|---|
| `pico/main.py` | MicroPython firmware: PIO + DMA replay, tone, self-test, serial commands |
| `pico/pattern.bin`, `pattern.json` | Profile A pattern (80 MHz PIO, 8 MHz subcarrier, emitter 2410 MHz) |
| `pico/profile_B/` | Profile B (160 MHz PIO, 16 MHz subcarrier, emitter 2418 MHz) |
| `make_pico_pattern.py` | Builds the pattern from `tag/make_tag_pattern.py`; repacks for PIO |
| `validate_pico.py` | Simulation: PIO bits → pin reflection → receiver → `scanner/decode.py` |
| `test_pico_offline.py` | Runs `main.py` in normal Python against stand-in Pico hardware |
| `run_controls.py` | Bench run: power A/B, decode with controls, Markdown report (`--tag c6` for the switch tag) |
| `link_budget.py` | Pin vs switch, nRF5340 vs nRF52840, by distance |
| `BACKUP_PLAN.md` | Fallback levels, when to switch, how to present each one |

Software checks, no hardware needed (numpy only):

```sh
python3 zeroscatter/make_pico_pattern.py --self-test
python3 zeroscatter/validate_pico.py
python3 zeroscatter/test_pico_offline.py
python3 zeroscatter/run_controls.py --self-test
python3 zeroscatter/link_budget.py
```

**Profiles.** A is the default and uses exactly the ESP32 tag's waveform.
B doubles everything: the carrier sits 16 MHz from channel 37 instead of
8 MHz, which should reduce the receiver desensitisation measured on this bench.
It keeps the same 10 timing steps per cycle. To use B, copy the files from
`pico/profile_B/` instead and start the emitter on channel 18.

## 3. Build the tag

**Buy:** Raspberry Pi Pico 2 (RP2350, about $5). Plain Pico 2, not the W.

**Antenna:** two pieces of solid-core wire, about 30 mm each.

```
   Pico 2, USB at the top            wire A: 30 mm, solder into pin 9 (GP6)
   pin 8  = GND  ●──────────────────  wire B: 30 mm, solder into pin 8 (GND)
   pin 9  = GP6  ●──────────────────  run them out in opposite directions,
                                      in a straight line, away from the USB cable
```

Pin 8 is GND and pin 9 is GP6 on the left-hand header, counting from the USB
end. Two through-hole joints are the only soldering. The default state drives
the pin **low**, so the wires touching is harmless. If you switch to `level
high`, keep them apart.

**Firmware:**

1. Download MicroPython for **RPI_PICO2** from micropython.org (the ARM build).
2. Hold BOOTSEL, plug in the USB cable, and drag the `.uf2` onto the drive that appears.
3. Install the copy tool and copy the three files:

```sh
pip install mpremote
mpremote cp zeroscatter/pico/main.py zeroscatter/pico/pattern.bin zeroscatter/pico/pattern.json :
mpremote reset
mpremote            # attach to its serial output; Ctrl-] to leave
```

On start it prints a self-test and its status. Type `help` for commands:

| Command | Effect |
|---|---|
| `status` | mode, replay count, clock, pin settings, pattern hash check |
| `packet` | replay the CS439 advertisement every `interval` ms (default 20) |
| `tone` | plain 8 MHz switching, no data, for the power A/B test |
| `off` | pin left as an input |
| `selftest` | times a gapless replay; must print `clock OK` near 80 MHz |
| `level low/high` | value the pin drives while it is an output |
| `drive 2/4/8/12` | pad drive strength in mA (default 12, fast slew) |
| `pull down/none` | pull resistor while it is an input |

## 4. Bench procedure

Each gate has one test and one pass criterion. Don't move on until it passes.

| Gate | Test | Pass |
|---|---|---|
| G0 | Software checks above. Also `tag/validate_pattern.py` in the Mac venv (needs scipy) | all PASS |
| G1 | Pico alone: `selftest` | `clock OK`, 77.6–82.4 MHz |
| G2 | Emitter + scanner: existing bench check, Decode tab self-test | 9/9, reference adverts CRC OK |
| G3 | **Power A/B**: `run_controls.py --no-decode`, or the GUI A/B tab with observe 2402 | 2402 rises ≥ 3 dB more than its neighbours with `tone` |
| G4 | First packet: Decode tab, channel 37, filter `c60504030201`, expected PDU `42100102030405c602010406094353343339` | at least one CRC OK, 0 bit errors |
| G5 | `run_controls.py` (both controls) and unplugging the Pico | packets only with carrier + tag |
| G6 | Measurements below | report written |

**Starting geometry.** Put the tag 5 cm from the emitter DK's antenna (the PCB
antenna at the board edge). Put the scanner about 20 cm away on the far side
of the tag, in a line. Keep the wire dipole parallel to the DK antennas. Fix
the setup to the bench with tape so runs are repeatable.

**If G3 fails** (nothing rises), try these in order:

1. Move the tag to 2–3 cm from the emitter antenna.
2. Rotate the dipole 90°.
3. `level high`.
4. `drive 12` (the default).
5. Profile B.
6. The nRF52840-DK as emitter, at +8 dBm. Its bench firmware builds but has not been verified on hardware.

If it still fails, the pin's reflection is too weak at this power, and that
is a result. Report it with the A/B numbers, and use the HMC550AE tag
(already soldered, same pattern) as the working comparison.

**Seeing the pin on the scope.** In the default setting both states read 0 V,
because the pin is either driven low or pulled low. Use `level high` with
`tone` to see a 3.3 V, 8 MHz square wave on GP6.

## 5. Measurements (G6)

Each line is one `run_controls.py` call with `--note`. Each writes
`zeroscatter/runs/<time>/report.md` with the raw scanner replies.

1. **Packet reception rate vs distance.** Emitter-to-tag fixed at 5 cm;
   tag-to-scanner 10, 20, 30, 50 cm; 3 rounds × 3 s each. PRR = valid packets
   / tag replays.
2. **Pin settings.** Level low/high × drive 2/12 mA at one distance. Which
   state pair reflects more is an open question; [3] used output-high vs input.
3. **Subcarrier.** Profile A (8 MHz) vs B (16 MHz) at one marginal distance.
   Tests whether moving the carrier away from the channel buys range.
4. **Optional comparison:** the HMC550AE tag at the same positions. The gap
   is the price of having no RF parts.

## 6. Plan

| Week | Work |
|---|---|
| 1 | Pico arrives. G0–G2. Solder the wires, G1 self-test, scope check with `level high` |
| 2 | G3 power A/B (adjust geometry), G4 first packet, G5 controls |
| 3 | G6 measurements, write-up, demo: scanner shows CS439, unplug Pico, it stops |

## 7. Status and honesty

Verified in software:

- The pattern is the same as the ESP32 tag's, which matches Bluetooth SIG sample data.
- The PIO packing reproduces every switching tick exactly.
- A simulated |ΔΓ| = 0.039 pin reflection decodes with a valid CRC in both profiles, including at 10 dB SNR and with ±40 kHz offsets.
- A tone, the wrong channel and an idle pin are all rejected.
- The firmware passes against stand-in hardware.

Not verified, because no Pico has run this yet:

- MicroPython's behaviour on the real board.
- The 160 MHz clock. The RP2350 is rated for 150 MHz, so this is a mild overclock. Fallback: set `sysclk_hz` to 80000000 in `pattern.json`.
- The real |ΔΓ| of a header pin with a wire antenna, which may differ from [3]'s PCB.
- Receiver desensitisation at these distances.
- Any range.

The link budget is free-space arithmetic using this bench's measured floor,
and it ignores near-field coupling at 5 cm.

## References

1. A. Dadkhah, J. Rosenthal, M. S. Reynolds, "ZeroScatter: Zero-Added-Component Backscatter Communication using Existing Digital I/O Pins," IEEE WiSNeT, 2019.
2. S. Reyes, C. Fong, J. Rosenthal, M. S. Reynolds, "ZeroScatter BLE: All-Digital, Fully Synthesizable BLE Backscatter Communication in Verilog RTL for FPGA-Based Devices," IEEE RFID, 2024, pp. 7–10. doi:10.1109/RFID62091.2024.10582510
3. K. Ho, S. Zhang (advisor M. S. Reynolds), "ZeroScatterPico: BLE Backscatter Using Only Raspberry Pi Pico Digital I/O Pins," UW ECE, 2026. https://www.ece.uw.edu/wp-content/uploads/2026/03/Stanley_Zhang_ZeroScatterPico_BLE_Backscatter_Using_Only_Raspberry_Pi_Pico_Digital_IO_Pins.pdf
4. J. F. Ensworth, M. S. Reynolds, "BLE-Backscatter: Ultra-Low-Power IoT Nodes Compatible With Bluetooth 4.0 Low Energy (BLE) Smartphones and Tablets," IEEE TMTT 65(9), 2017.
5. M. Zhang, J. Zhao, S. Chen, W. Gong, "Commodity-Level BLE Backscatter," ACM MobiSys, 2021.

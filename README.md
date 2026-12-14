<p align="center">
  <img src=".github/assets/banner.svg" alt="Bluetooth Without a Radio: a BLE backscatter tag" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Bluetooth_LE-0082FC?style=for-the-badge&logo=bluetooth&logoColor=white" alt="Bluetooth LE">
  <img src="https://img.shields.io/badge/ESP32--C6-E7352C?style=for-the-badge&logo=espressif&logoColor=white" alt="ESP32-C6">
  <img src="https://img.shields.io/badge/nRF5340_%2F_Zephyr-00A9CE?style=for-the-badge&logo=nordicsemiconductor&logoColor=white" alt="nRF5340 / Zephyr">
  <img src="https://img.shields.io/badge/Arduino-00878F?style=for-the-badge&logo=arduino&logoColor=white" alt="Arduino">
  <img src="https://img.shields.io/badge/C-00599C?style=for-the-badge&logo=c&logoColor=white" alt="C">
  <br>
  <img src="https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/NumPy-013243?style=for-the-badge&logo=numpy&logoColor=white" alt="NumPy">
  <img src="https://img.shields.io/badge/SciPy-8CAAE6?style=for-the-badge&logo=scipy&logoColor=white" alt="SciPy">
  <img src="https://img.shields.io/badge/JavaScript_·_Web_Serial-F7DF1E?style=for-the-badge&logo=javascript&logoColor=black" alt="JavaScript and Web Serial">
  <img src="https://img.shields.io/badge/MicroPython_·_Pico_2-A22846?style=for-the-badge&logo=raspberrypi&logoColor=white" alt="MicroPython on Raspberry Pi Pico 2">
  <img src="https://img.shields.io/badge/LaTeX-008080?style=for-the-badge&logo=latex&logoColor=white" alt="LaTeX">
</p>

<p align="center">
  An unmodified iPhone lists this tag as a Bluetooth device named <b>CS439</b>, yet the tag never transmits.<br>
  Its Wi-Fi and Bluetooth radios are switched off. It reflects a plain 2410&nbsp;MHz tone and times every<br>
  reflection so that the copy landing on 2402&nbsp;MHz is a valid BLE advertisement.
</p>

<p align="center">
  <a href="#how-it-works"><b>How it works</b></a> ·
  <a href="#hardware"><b>Hardware</b></a> ·
  <a href="#results"><b>Results</b></a> ·
  <a href="#quick-start"><b>Quick start</b></a>
</p>

<p align="center">
  <img src=".github/assets/results.svg" alt="514 bit-exact packets with 0 in every control; 84 percent best delivery; 49 times less energy per bit; Source 15 cm from the Tag" width="100%">
</p>

<table>
  <tr>
    <td width="50%" align="center"><img src=".github/assets/phone.jpg" alt="nRF Connect on an iPhone listing CS439 with Environmental Sensing service data"></td>
    <td width="50%" align="center"><img src=".github/assets/bench.jpg" alt="The bench: two nRF5340 DKs and the ESP32-C6 tag with its RF switch"></td>
  </tr>
  <tr>
    <td align="center"><sub>nRF Connect on an iPhone: <code>CS439</code> with its temperature as service data</sub></td>
    <td align="center"><sub>The bench: Source, Tag and Listener</sub></td>
  </tr>
</table>

---

## How it works

<p align="center">
  <img src=".github/assets/system.png" alt="Only the Source transmits: Source, Tag and Listener" width="100%">
</p>

Three devices, and only one of them transmits.

1. **Source** (nRF5340 DK) sends an unmodulated tone at 2410&nbsp;MHz, +3&nbsp;dBm.
2. **Tag** (ESP32-C6 + HMC550AE RF switch) flips its antenna between an open and a short eight million times a second. Switching at 8&nbsp;MHz puts copies of the tone 8&nbsp;MHz below and above it. The lower copy lands on **2402&nbsp;MHz, BLE advertising channel 37**, where every phone already listens.
3. **Listener** (any phone, or a second nRF5340 DK running the capture firmware) receives an ordinary BLE advertisement and checks its CRC like any other.

<p align="center">
  <img src=".github/assets/spectrum.png" alt="Switching at 8 MHz moves a copy of the 2410 MHz tone to 2402 MHz" width="100%">
</p>

**From square wave to BLE packet.** BLE uses Gaussian frequency-shift keying (GFSK), so the frequency glides by ±250&nbsp;kHz instead of jumping. A switch can only be on or off, so the tag encodes the data in *when* each edge happens. Each edge moves later or earlier in 12.5&nbsp;ns steps, set by an 80&nbsp;MHz SPI clock, so the reflected copy follows the phase of a real GFSK packet. This phase-synthesis approach comes from IBLE. The dedicated-carrier setup comes from Ensworth and Reynolds.

| | Value | Why |
|---|---|---|
| Target channel | 2402 MHz, advertising channel 37 | phones already scan it |
| Source tone | 2410 MHz | target + subcarrier |
| Subcarrier | 8 MHz | puts the Source's tone outside the receiver's channel |
| Pattern clock | 80 MHz (SPI2 + DMA) | 10 ticks per 8 MHz cycle, 36° phase steps |
| Packet | 32 bytes, 256 µs | name `CS439` + temperature as Environmental Sensing service data (0x181A, 0.01 °C) |

### Software pipeline

```mermaid
flowchart LR
    A["ble_phy.py<br/>PDU, CRC-24, whitening"] --> B["gfsk.py<br/>GFSK phase"]
    B --> C["tag_waveform.py<br/>edge timing, 12.5 ns steps"]
    C --> D["make_tag_pattern.py<br/>C header"]
    D --> E["ESP32-C6<br/>SPI2 + DMA at 80 MHz"]
    F["tag_packet.h<br/>same generator in C, on the chip"] --> E
    F -.-|"check_c_generator.py: tick-for-tick comparison"| C
```

The tag builds each packet on the chip, so it can send live data: here, its own temperature. `check_c_generator.py` compares the C generator with the Python one across 16 packets. The packets are identical, and the switching patterns differ only at exact zero-crossing ties.

---

## Hardware

<p align="center">
  <img src=".github/assets/schematic.png" alt="Schematic: ESP32-C6 GPIO 7 drives the HMC550AE control pin; RF1 to the antenna through 20 pF, RF2 to ground through 20 pF" width="100%">
</p>

| Part | Role |
|---|---|
| **ESP32-C6-DevKitC** | Tag controller. SPI2 + DMA stream the switch pattern on GPIO 7; Wi-Fi and Bluetooth are off |
| **HMC550AE** SPST RF switch | The modulator: 20 ns edges, about $8 |
| 2 × 20 pF C0G, 1 × 1000 pF | DC blocks on RF1/RF2, Vdd decoupling |
| SOT-23 breakout, headers | Mounting the switch |
| **nRF5340 DK** | Source: constant carrier from Nordic's `radio_test`, 2410 MHz, +3 dBm |
| **nRF5340 DK** | Listener: capture firmware that also keeps damaged packets, for bit-error counts |

Parts added to the development boards cost about **$25**. Switches rejected on the way: PE4259 (limited to 25 kHz switching) and the ADG901 evaluation board ($110).

<details>
<summary><b>Three things that will bite you</b></summary>

1. **80 MHz SPI needs the IO_MUX pins.** If any SPI signal goes through the GPIO matrix, the whole bus drops to 40 MHz, and 40/8 = 5 ticks per cycle cannot make a symmetric square wave. On the C6 that means MOSI on GPIO 7, with SCK on GPIO 6 assigned but left unconnected.
2. **Vctl must never exceed Vdd + 0.2 V.** Power the switch from the board's own 3.3 V so the two rise together.
3. **The HMC550AE is ESD class 1A**, the most sensitive grade. Ground yourself.

</details>

---

## Results

| | |
|---|---|
| **First link** | 514 bit-exact packets out of 735 captured, over 12 runs. **0 packets** in 51 carrier-off windows, with the tag unplugged, and with the switch's control wire grounded |
| **Commodity receivers** | An iPhone (nRF Connect) listed `CS439` at −89 to −98 dBm, and macOS's own Bluetooth stack listed it too. Both drop packets with a bad CRC |
| **Live data** | 2,408 valid temperature packets over 104 windows (about 81 % of those sent), 2,643 readings between 19 and 20 °C |
| **Placement** | With the same firmware, delivery ranged from 0 to 84 % depending on placement. A strong carrier at the Listener raised its noise floor by up to 20 dB |
| **Distance** | Source to Tag: reliable at 15 cm, occasional at 10 cm, failed at 20 cm. Tag to Listener: worked at 10, 15 and 20 cm, the farthest tried |
| **Energy** | 26.3 mA against 115.0 mA for the same ESP32-C6 using its own BLE radio: about **49× less energy per bit sent**. The Source's power is not counted |

<p align="center">
  <img src=".github/assets/gui_table.png" alt="Listener tool: CRC result and bit errors per packet" width="70%"><br>
  <sub>The Listener tool reports every packet: CRC result and number of wrong bits</sub>
</p>

---

## Quick start

The software checks need only Python with NumPy and SciPy (and a C compiler for the last one). No hardware is required.

```bash
git clone https://github.com/sandeepstele/cs-439.git
cd cs-439
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python ble/ble_phy.py              # CRC-24, whitening and packet assembly against published vectors
python ble/gfsk.py                 # GFSK modulator
python -m tag.tag_waveform         # BLE bits -> switch pattern, SPI packing and clock guards
python tag/validate_pattern.py     # the packed pattern decodes in simulation
python tag/check_c_generator.py    # the on-chip C generator matches Python (needs cc)
```

To run the hardware:

| Step | Guide |
|---|---|
| Build and flash the tag (Arduino ESP32 core) | [`tag/README.md`](tag/README.md) |
| Flash the Source (nRF Connect SDK) | [`emitter/README.md`](emitter/README.md) |
| Flash the Listener and use its host tools | [`scanner/README.md`](scanner/README.md) |
| Open the bench GUI in Chrome (Web Serial) | [`gui/README.md`](gui/README.md) |

---

## Repository layout

```
ble/              BLE link layer: whitening, CRC-24, advertising PDU, GFSK
tag/              pattern generator, validation, build and bench tools
files/            tag firmware: ESP32-C6 sketch and the on-chip packet generator
emitter/          Source firmware for the nRF5340 DK (2410 MHz carrier)
scanner/          Listener firmware and host tools (spectrum scan, packet capture, decoder)
gui/              browser bench GUI over Web Serial: spectrum, decode, live temperature
baseline/         power measurement tools: the tag against the same chip's own BLE radio
zeroscatter/      alternative tag on a Raspberry Pi Pico 2 with no RF parts (not yet run on hardware)
enclosure/        CadQuery script for a 3D-printable case for the tag
```

---

## Built on

| Work | What this project takes from it |
|---|---|
| Ensworth and Reynolds, IEEE RFID 2015 and IEEE TMTT 2017 | BLE backscatter with a dedicated carrier; an unmodified iPad received it at up to 13 m with a +23 dBm carrier |
| IBLE, ACM MobiSys 2021 | Building the signal from GFSK phase instead of switching between two tones |
| RBLE (IEEE INFOCOM 2020), FreeRider (ACM CoNEXT 2017), PassiveBLE (ACM MobiCom 2025) | Related BLE backscatter designs |
| Interscatter, ACM SIGCOMM 2016 | Single-sideband backscatter, the next step for this tag |

As far as I could find, none of these released their code. This repository is an open implementation built from parts a student can buy.

## Limitations

- **Distance is known only coarsely:** three distances per side, with no packet counts.
- **Placement matters a lot:** results depend on where the boards sit, and the logged sessions did not record the layout.
- **The antenna's role is untested:** it was never compared in a fixed position.
- **The energy figures exclude the Source,** and neither firmware sleeps.
- **The scope is narrow:** one advertising channel and advertisements only, on a development board.

---

<p align="center">
  <b>Sandeep Satheesh</b><br>
  <sub>CS 439: Wireless Networking · Fall 2026</sub>
</p>

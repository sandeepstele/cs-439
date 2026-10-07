# Backscatter Bench (browser GUI)

One self-contained page that talks to both nRF5340-DKs straight from the
browser over Web Serial. No server-side code, no installs.

```
cd ~/Downloads/439 && python3 -m http.server 8439 --bind 127.0.0.1 --directory gui
```

Open <http://localhost:8439> in **Chrome, Edge or Brave** (Safari and Firefox
have no Web Serial). Click **Connect a board…** once per DK. Each DK shows
three ports; pick the one ending in **5** (VCOM2). The page tells scanner and
emitter apart by their shell prompt, and reconnects to granted ports on reload.

A serial port can only be open in one program, so close the page before using
`scanner/scan.py` or `screen`, and vice versa.

## Panels

- **Spectrum:** live peak-hold sweeps, average, max-hold, saved baseline,
  waterfall. Markers at the target, emitter and image frequencies from the
  project panel.
- **Key channels:** target / emitter / image / adv 38 / adv 39, with Δ vs baseline.
- **A/B test:** toggles the emitter, sweeps in each state, averages, and says
  whether the target channel rises more than its neighbours (a real line) or
  only with them (floor lift). Leaves the carrier off.
- **Single-channel monitor:** peak and average per window over time.
- **Scanner flash log:** status, stop/start, download + the same on/off
  analysis as `scan.py`, CSV export, erase.
- **Emitter:** radio STATE / FREQUENCY / TXPOWER / VREQH read back every 2 s;
  carrier on/off, channel, power, stop auto-cycle.
- **Project parameters:** emitter frequency and `start_channel`, ticks per
  cycle, phase resolution, packet air time, pattern size, with the warnings
  from CLAUDE.md (odd ratios, sub-8 MHz, out-of-range channel).
- **Link budget:** the arithmetic of `link_budget()` in `sim/hardware_sweeps.py`,
  plus a comparison against the target floor measured by the A/B test.

The page runs its own self-test on load (parsers, analysis, calculator, and
the link budget against `sim/RESULTS.md` §4); a failure shows in the header.

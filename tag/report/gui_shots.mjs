// Screenshots of the bench GUI driven against the real scanner board.
//
// Headless Chrome cannot answer Web Serial's port chooser, so this script gives
// the page a navigator.serial whose single port is bridged to the scanner over
// node-serialport. Everything else is the unmodified gui/index.html, served by
// serve.sh on http://localhost:8439, talking to the real board.
//
//   node gui_shots.mjs <scanner port> <output dir>
// Needs puppeteer-core and serialport (npm install puppeteer-core serialport).
import puppeteer from "puppeteer-core";
import { SerialPort } from "serialport";
import { mkdirSync, writeFileSync } from "node:fs";

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const [PORT, OUT] = process.argv.slice(2);
const URL = "http://localhost:8439/";
const PDU = "42100102030405c602010406094353343339";
const FILTER = "c60504030201";
mkdirSync(OUT, { recursive: true });
const sleep = ms => new Promise(r => setTimeout(r, ms));
const notes = {};

const browser = await puppeteer.launch({
  executablePath: CHROME, headless: true,
  defaultViewport: { width: 1500, height: 1000, deviceScaleFactor: 2 },
});
const page = await browser.newPage();
let sp = null;
await page.exposeFunction("__serialOpen", () => new Promise((res, rej) => {
  sp = new SerialPort({ path: PORT, baudRate: 115200 }, err => (err ? rej(new Error(err.message)) : res(true)));
  sp.on("data", d => page.evaluate(b => window.__serialPush(b), Array.from(d)).catch(() => {}));
}));
await page.exposeFunction("__serialWrite", bytes => new Promise(res => sp.write(Buffer.from(bytes), () => res(true))));
await page.exposeFunction("__serialClose", () => new Promise(res => (sp && sp.isOpen ? sp.close(() => res(true)) : res(true))));
await page.evaluateOnNewDocument(() => {
  let ctrl = null;
  window.__serialPush = bytes => { if (ctrl) ctrl.enqueue(new Uint8Array(bytes)); };
  const port = {
    readable: null, writable: null,
    async open() {
      await window.__serialOpen();
      this.readable = new ReadableStream({ start(c) { ctrl = c; }, cancel() { ctrl = null; } });
      this.writable = new WritableStream({ write(chunk) { return window.__serialWrite(Array.from(chunk)); } });
    },
    async close() { await window.__serialClose(); },
    getInfo() { return { usbVendorId: 0x1366, usbProductId: 0x1051 }; },
    addEventListener() {}, removeEventListener() {},
  };
  Object.defineProperty(navigator, "serial", {
    value: { requestPort: async () => port, getPorts: async () => [], addEventListener() {}, removeEventListener() {} },
  });
});

const setVal = (id, v) => page.evaluate((id, v) => {
  const el = document.getElementById(id);
  if (el.type === "checkbox") el.checked = v; else el.value = v;
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
}, id, v);
const click = id => page.evaluate(id => document.getElementById(id).click(), id);
const tab = name => page.evaluate(n => document.querySelector(`[data-tab="${n}"]`).click(), name);
const shot = async (sel, name) => {
  const el = await page.$(sel);
  await el.screenshot({ path: `${OUT}/${name}.png` });
  console.log("saved", name);
};

try {
  await page.goto(URL + "?tab=monitor", { waitUntil: "networkidle0" });
  await click("btnConnScanner");
  await page.waitForFunction(() => /connected\s+fw/.test(document.getElementById("stScanner").textContent), { timeout: 20000 });
  notes.scanner = await page.$eval("#stScanner", e => e.textContent.trim());
  console.log("scanner:", notes.scanner);

  // 1. Monitor: power at 2410 MHz over time shows the emitter's 20 s on / 10 s off carrier.
  await setVal("wF", 2410); await setVal("wMs", 500);
  await click("btnWatch"); await sleep(48000); await click("btnWatch"); await sleep(1500);
  notes.monitor = await page.$eval("#wStats", e => e.textContent.trim());
  await shot('section[data-panel="monitor"]', "gui_monitor_2410");

  // 2. Spectrum around carrier and target, max hold over ~40 s (two carrier periods).
  await tab("spectrum"); await sleep(500);
  await click("btnZoom"); await sleep(300);
  await click("btnRun"); await sleep(40000); await click("btnRun"); await sleep(3000);
  notes.spectrum = await page.$eval("#sweepMeta", e => e.textContent.trim());
  await shot('section[data-panel="spectrum"]', "gui_spectrum_zoom");

  // 3. Decode: capture channel 37 filtered on the tag's address, compare with the expected PDU.
  await tab("decode"); await sleep(500);
  await setVal("dxCh", "37"); await setVal("dxMs", 3000); await setVal("dxFilter", FILTER);
  await setVal("dxOkOnly", false); await setVal("dxExp", PDU);
  let best = null;
  for (let i = 0; i < 10; i++) {
    await click("btnDx");
    await sleep(800);
    await page.waitForFunction(() => !document.getElementById("btnDx").disabled, { timeout: 30000 });
    await sleep(500);
    const rows = await page.$$eval("#dxTable tbody tr[data-i]", trs => trs.map(tr => {
      const td = [...tr.querySelectorAll("td")].map(x => x.textContent.trim());
      return { i: +tr.dataset.i, crc: td[3], bits: td[td.length - 1] };
    }));
    const exact = rows.filter(r => r.crc === "OK" && r.bits === "0");
    console.log(`capture ${i + 1}: ${rows.length} rows, ${exact.length} exact`);
    if (!best || exact.length > best.exact) best = { exact: exact.length, rows: rows.length, i: i + 1 };
    if (exact.length >= 6 && rows.length >= 8) {
      await page.evaluate(n => document.querySelector(`#dxTable tbody tr[data-i="${n}"]`).click(), exact[0].i);
      await sleep(800);
      notes.decode = { capture: i + 1, rows: rows.length, exact: exact.length,
        summary: await page.$eval("#dxSummary", e => e.innerText.trim()) };
      break;
    }
  }
  notes.decodeBest = best;
  await shot('section[data-panel="decode"]', "gui_decode_tag");
  await shot("#dxDetail", "gui_decode_packet_diagram");
  await page.screenshot({ path: `${OUT}/gui_full_page.png`, fullPage: true });
} catch (e) {
  console.error("FAILED:", e.message);
  notes.error = e.message;
} finally {
  try { await page.evaluate(() => document.getElementById("btnConnScanner").click()); await sleep(800); } catch (e) {}
  if (sp && sp.isOpen) await new Promise(r => sp.close(() => r()));
  await browser.close();
  writeFileSync(`${OUT}/gui_shots_notes.json`, JSON.stringify(notes, null, 2));
  console.log(JSON.stringify(notes, null, 2));
}

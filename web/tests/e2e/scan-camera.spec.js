// The camera path end to end: Chromium's fake camera plays a video of a real EAN-13 barcode,
// and the Scan page must read it and open the product. Run twice: with the browser's own
// BarcodeDetector, and with it removed (as on iPhone Safari) so the zxing-wasm ponyfill does
// the work under the production CSP.
import { mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, test } from '@playwright/test';
import { mockApi } from './mock-api.js';

const CODE = '0012345678905'; // a valid EAN-13 (UPC-A 012345678905), Wai Wai in the mock API

// --- draw the barcode into a Y4M video (the format Chromium's fake camera reads)
const L = ['0001101', '0011001', '0010011', '0111101', '0100011', '0110001', '0101111', '0111011', '0110111', '0001011'];
const G = L.map((c) => [...c].map((b) => (b === '1' ? '0' : '1')).reverse().join(''));
const R = L.map((c) => [...c].map((b) => (b === '1' ? '0' : '1')).join(''));
const PARITY = ['LLLLLL', 'LLGLGG', 'LLGGLG', 'LLGGGL', 'LGLLGG', 'LGGLLG', 'LGGGLL', 'LGLGLG', 'LGLGGL', 'LGGLGL'];

function eanModules(code) {
  const d = [...code].map(Number);
  let bits = '101';
  for (let i = 1; i <= 6; i += 1) bits += (PARITY[d[0]][i - 1] === 'L' ? L : G)[d[i]];
  bits += '01010';
  for (let i = 7; i <= 12; i += 1) bits += R[d[i]];
  return `${bits}101`;
}

function y4m(code, { w = 1280, h = 720, module = 4, frames = 12 } = {}) {
  const bits = eanModules(code);
  const y = Buffer.alloc(w * h, 235); // white
  const x0 = Math.floor((w - bits.length * module) / 2);
  const top = Math.floor(h * 0.3);
  const bottom = Math.floor(h * 0.7);
  for (let row = top; row < bottom; row += 1) {
    for (let i = 0; i < bits.length; i += 1) {
      if (bits[i] === '1') y.fill(16, row * w + x0 + i * module, row * w + x0 + (i + 1) * module);
    }
  }
  const chroma = Buffer.alloc((w / 2) * (h / 2), 128);
  const frame = Buffer.concat([Buffer.from('FRAME\n'), y, chroma, chroma]);
  return Buffer.concat([Buffer.from(`YUV4MPEG2 W${w} H${h} F10:1 Ip A1:1 C420jpeg\n`), ...Array(frames).fill(frame)]);
}

const dir = join(tmpdir(), 'packcheck-scan');
mkdirSync(dir, { recursive: true });
const video = join(dir, 'barcode.y4m');
writeFileSync(video, y4m(CODE, { w: 1280, h: 720, module: 2 })); // a small, distant-looking barcode

test.use({
  launchOptions: {
    args: [
      '--use-fake-device-for-media-stream',
      '--use-fake-ui-for-media-stream',
      `--use-file-for-fake-video-capture=${video}`,
    ],
  },
  permissions: ['camera'],
});

for (const [label, removeNative] of [['browser BarcodeDetector', false], ['zxing-wasm ponyfill (iPhone path)', true]]) {
  test(`camera scan opens the product: ${label}`, async ({ page }) => {
    await mockApi(page);
    if (removeNative) await page.addInitScript(() => { delete window.BarcodeDetector; });
    await page.goto('/#/scan');
    await expect(page).toHaveURL(new RegExp(`#/p/${CODE}`), { timeout: 15_000 });
    expect(page.cspViolations).toEqual([]);
  });
}

test('a reader that keeps failing says so instead of spinning forever', async ({ page }) => {
  await mockApi(page);
  await page.addInitScript(() => {
    window.BarcodeDetector = class {
      static async getSupportedFormats() { return ['ean_13', 'ean_8', 'upc_a', 'upc_e']; }
      async detect() { throw new Error('decoder unavailable'); }
    };
  });
  await page.clock.install(); // drive the 250 ms polling with a fake clock: no real waiting
  await page.goto('/#/scan');
  await expect(page.getByRole('status')).toContainText('Looking for a barcode', { timeout: 20_000 });
  await page.clock.runFor(5_000); // 20 polls, all failing
  await expect(page.getByRole('status')).toContainText("couldn't start in this browser");
});

test('no barcode in view: after a few seconds, tips on what helps', async ({ page }) => {
  await mockApi(page);
  await page.addInitScript(() => {
    window.BarcodeDetector = class {
      static async getSupportedFormats() { return ['ean_13', 'ean_8', 'upc_a', 'upc_e']; }
      async detect() { return []; } // the camera works, nothing readable yet
    };
  });
  await page.clock.install();
  await page.goto('/#/scan');
  await expect(page.getByRole('status')).toContainText('Looking for a barcode', { timeout: 20_000 });
  await page.clock.runFor(7_000); // past the 6 s hint threshold
  await expect(page.getByRole('status')).toContainText('15–20 cm away');
});

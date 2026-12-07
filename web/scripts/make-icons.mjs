// Renders the app icons (PWA manifest + iPhone home screen) from the logo in public/favicon.svg,
// with the Playwright Chromium the browser tests already use: no image tool or new dependency.
// Run after changing the logo: node scripts/make-icons.mjs   (the PNGs are committed)
import { mkdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { chromium } from '@playwright/test';

const TILE = '#FFD93D'; // the logo's yellow tile, matching the manifest's background_color
const logo = readFileSync(new URL('../public/favicon.svg', import.meta.url), 'utf8');
// The logo's marks without its rounded tile, for icons where the platform does the shaping
const marks = logo.replace(/<rect[^>]*\/>/, '').replace(/<svg[^>]*>|<\/svg>/g, '');

const icons = [
  // "any": the logo as drawn (rounded tile, transparent corners)
  { file: 'icon-192.png', size: 192, svg: logo },
  { file: 'icon-512.png', size: 512, svg: logo },
  // "maskable": full-bleed yellow, marks inside the central 80% safe zone, so Android can crop it
  // to a circle, squircle or square without cutting the eyes
  {
    file: 'icon-maskable-512.png',
    size: 512,
    svg: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" fill="${TILE}"/><g transform="translate(6.4 6.4) scale(0.8)">${marks}</g></svg>`,
  },
  // iPhone rounds the corners itself and shows transparency as black: full-bleed, no rounding
  {
    file: 'apple-touch-icon.png',
    size: 180,
    svg: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" fill="${TILE}"/><g transform="translate(6.4 6.4) scale(0.8)">${marks}</g></svg>`,
  },
];

const out = new URL('../public/icons/', import.meta.url);
mkdirSync(out, { recursive: true });
const browser = await chromium.launch();
const page = await browser.newPage();
for (const { file, size, svg } of icons) {
  await page.setViewportSize({ width: size, height: size });
  const sized = svg.replace('<svg ', `<svg width="${size}" height="${size}" `);
  await page.setContent(`<style>html,body{margin:0;background:transparent}</style>${sized}`);
  // fileURLToPath, not .pathname: the repo path has spaces, which .pathname keeps as %20
  await page.locator('svg').screenshot({ path: fileURLToPath(new URL(file, out)), omitBackground: true });
  console.log(`icons/${file} (${size}px)`);
}
await browser.close();

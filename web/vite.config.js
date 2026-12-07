import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';

// M6b PWA: files from public/ that belong to the app shell (cached at service-worker install)
const PUBLIC_SHELL = [
  '/favicon.svg',
  '/manifest.webmanifest',
  '/fonts/bricolage-grotesque-latin.woff2',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-512.png',
  '/icons/apple-touch-icon.png',
];
// Built files NOT precached: the barcode decoder (~990 KB, iPhone scanning only, cached on first
// scan) and source maps
const LAZY = /ponyfill|zxing|\.wasm$|\.map$/;

/** Writes dist/sw.js from src/sw.js with this build's file list and a version that changes
 *  whenever any shell file changes: built file names carry content hashes, and the public files
 *  (icons, font, favicon, manifest) don't, so their BYTES are hashed too (M6b review: a new icon
 *  alone left sw.js identical, so installed apps never saw it). No dependency needed.
 *  `root` is the web/ folder (a parameter so the unit test can use a scratch copy). */
export function serviceWorker({ root = new URL('./', import.meta.url) } = {}) {
  const file = (p) => fileURLToPath(new URL(p, root));
  return {
    name: 'packcheck-service-worker',
    apply: 'build',
    enforce: 'post', // after Vite's own plugins have put index.html into the bundle
    generateBundle(_options, bundle) {
      const missing = PUBLIC_SHELL.filter((p) => !existsSync(file(`public${p}`)));
      if (missing.length) this.error(`service worker shell lists missing public files: ${missing.join(', ')}`);
      if (!bundle['index.html']) this.error('index.html is not in the bundle yet');
      const built = Object.keys(bundle)
        .filter((f) => f !== 'index.html' && !LAZY.test(f))
        .map((f) => `/${f}`)
        .sort();
      const precache = ['/', ...built, ...PUBLIC_SHELL];
      const hash = createHash('sha256').update(precache.join('\n')).update(String(bundle['index.html'].source));
      for (const p of PUBLIC_SHELL) hash.update(readFileSync(file(`public${p}`)));
      const version = hash.digest('hex').slice(0, 12);
      const template = readFileSync(file('src/sw.js'), 'utf8');
      const slots = ["const VERSION = '__VERSION__';", 'const PRECACHE = __PRECACHE__;'];
      if (!slots.every((s) => template.includes(s))) this.error('src/sw.js lost a build slot');
      const source = template
        .replace(slots[0], `const VERSION = ${JSON.stringify(version)};`)
        .replace(slots[1], `const PRECACHE = ${JSON.stringify(precache, null, 2)};`);
      this.emitFile({ type: 'asset', fileName: 'sw.js', source });
    },
  };
}

export default defineConfig({
  build: { target: 'es2022', sourcemap: true },
  plugins: [serviceWorker()],
  test: { include: ['tests/unit/**/*.test.js'] },
});

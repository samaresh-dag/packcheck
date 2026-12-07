// M6b: PackCheck as an installable app (QUALITY_BAR row M6b). The service worker is ON here.
import { expect, test } from '@playwright/test';
import { cpSync, existsSync, mkdtempSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { extname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import AxeBuilder from '@axe-core/playwright';
import { API, mockApi } from './mock-api.js';

test.use({ serviceWorkers: 'allow' });

// `ready` can resolve a moment before clients.claim() hands the page to the worker: wait for
// the controller itself (it must arrive without a reload, or the first visit isn't offline-ready)
const controlled = async (page) => {
  await page.waitForFunction(() => navigator.serviceWorker.controller !== null, null, { timeout: 10_000 });
  return true;
};

test('installable: manifest, icons and a service worker that controls the page', async ({ page, request }) => {
  await mockApi(page);
  await page.goto('/');
  const href = await page.locator('link[rel="manifest"]').getAttribute('href');
  const res = await request.get(href);
  expect(res.ok()).toBe(true);
  const m = await res.json();
  expect(m).toMatchObject({ short_name: 'PackCheck', start_url: '/', display: 'standalone', scope: '/' });
  expect(m.icons.map((i) => `${i.sizes} ${i.purpose}`)).toEqual(
    expect.arrayContaining(['192x192 any', '512x512 any', '512x512 maskable']),
  );
  for (const src of [...m.icons.map((i) => i.src), '/icons/apple-touch-icon.png']) {
    const icon = await request.get(src);
    expect(icon.headers()['content-type'], src).toBe('image/png');
  }
  await expect(page.locator('link[rel="apple-touch-icon"]')).toHaveCount(1);
  expect(await controlled(page)).toBe(true); // clients.claim(): offline-ready on the first visit
});

test('offline: the app still opens, and says plainly that data needs the internet', async ({ page, context }) => {
  await mockApi(page);
  await page.goto('/');
  expect(await controlled(page)).toBe(true);
  // The fake API is answered by the test harness even "offline": make it fail like a dead line
  const dead = (route) => route.abort('internetdisconnected');
  await page.route(`${API}/**`, dead);
  await context.setOffline(true);
  await page.reload();
  await expect(page.locator('.site-header .logo')).toBeVisible(); // the cached shell, not a browser error
  await page.goto('/#/p/8906000000037');
  // within 2 s: no ~7 s of silent supabase-js retries (offlineFastFetch)
  await expect(page.getByRole('alert')).toContainText("You're offline", { timeout: 2_000 });
  await context.setOffline(false);
  await page.unroute(`${API}/**`, dead);
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect(page.locator('h1')).toContainText('High Protein Paneer'); // back online: live data
});

test('product data is never served from the service worker cache', async ({ page }) => {
  await mockApi(page);
  await page.goto('/');
  await controlled(page);
  const cached = await page.evaluate(async () => {
    const urls = [];
    for (const key of await caches.keys()) {
      for (const req of await (await caches.open(key)).keys()) urls.push(req.url);
    }
    return urls;
  });
  expect(cached.length).toBeGreaterThan(5);
  expect(cached.every((u) => u.startsWith('http://localhost:4173/'))).toBe(true);
  expect(cached.some((u) => /supabase|rest\/v1/.test(u))).toBe(false);
});

test('the footer offers "Install app" when the browser can install, and opens its dialog', async ({ page }) => {
  await mockApi(page);
  await page.goto('/');
  await expect(page.getByRole('button', { name: 'Install app' })).toHaveCount(0);
  await page.evaluate(() => {
    const e = new Event('beforeinstallprompt', { cancelable: true });
    e.prompt = () => { window.__prompted = true; };
    e.userChoice = Promise.resolve({ outcome: 'accepted' });
    window.dispatchEvent(e);
  });
  await page.getByRole('button', { name: 'Install app' }).click();
  expect(await page.evaluate(() => window.__prompted)).toBe(true);
  await expect(page.getByRole('button', { name: 'Install app' })).toHaveCount(0);
});

test.describe('iPhone Safari', () => {
  test.use({ userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1' });
  test('gets the same "Install app" button, which opens a step-by-step guide', async ({ page }) => {
    await mockApi(page);
    await page.goto('/');
    await page.getByRole('button', { name: 'Install app' }).click();
    const guide = page.getByRole('dialog', { name: 'Install PackCheck' });
    await expect(guide).toBeVisible();
    await expect(guide.getByRole('listitem')).toHaveCount(3);
    await expect(guide).toContainText('Add to Home Screen');
    const a11y = await new AxeBuilder({ page }).include('#install-guide').analyze();
    expect(a11y.violations).toEqual([]);
    await guide.getByRole('button', { name: 'Got it' }).click();
    await expect(guide).toBeHidden();
    expect(page.cspViolations).toEqual([]);
  });
});

// A deploy, for real: a small server switches from build 1 (dist/) to build 2 (a copy whose
// service worker has a new version). page.route can't stand in for it: the browser's own check
// for a new sw.js bypasses Playwright routing. The server answers unknown paths like Cloudflare
// Pages WITHOUT a 404.html (home page, status 200), the worst case for a service worker.
test.describe('deploys', () => {
  let server;
  let base;
  let root;
  const dist = fileURLToPath(new URL('../../dist/', import.meta.url));
  const build2 = mkdtempSync(join(tmpdir(), 'packcheck-build2-'));
  const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.png': 'image/png',
    '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.webmanifest': 'application/manifest+json' };

  test.beforeAll(async () => {
    cpSync(dist, build2, { recursive: true });
    const sw = readFileSync(join(build2, 'sw.js'), 'utf8');
    writeFileSync(join(build2, 'sw.js'), sw.replace(/const VERSION = "[0-9a-f]+";/, 'const VERSION = "deploy2";'));
    root = dist;
    server = createServer((req, res) => {
      const path = new URL(req.url, 'http://x').pathname;
      let file = join(root, path === '/' ? 'index.html' : path);
      if (!existsSync(file) || statSync(file).isDirectory()) file = join(root, 'index.html'); // SPA-style 200
      res.writeHead(200, { 'content-type': TYPES[extname(file)] ?? 'application/octet-stream', 'cache-control': 'no-cache' });
      res.end(readFileSync(file));
    });
    await new Promise((ok) => server.listen(0, ok));
    base = `http://localhost:${server.address().port}`;
  });
  test.afterAll(() => server?.close());

  const keys = (page) => page.evaluate(async () => (await caches.keys()).filter((k) => k.startsWith('packcheck-')).sort());

  test('a deploy reaches the app without breaking an open tab', async ({ context }) => {
    root = dist;
    const tab = await context.newPage();
    await tab.goto(`${base}/`);
    await controlled(tab);
    const [v1] = (await keys(tab)).filter((k) => k.includes('shell'));

    root = build2; // deploy
    await tab.evaluate(async () => (await navigator.serviceWorker.getRegistration()).update());
    // expect.poll, not waitForFunction: an async predicate returns a Promise, which is truthy at once
    await expect.poll(() => tab.evaluate(async () => Boolean((await navigator.serviceWorker.getRegistration()).waiting)),
      { timeout: 10_000 }).toBe(true);
    expect((await keys(tab)).filter((k) => k.includes('shell'))).toEqual([v1, 'packcheck-shell-deploy2'].sort());

    // the open tab keeps working on its own build: a view it hasn't loaded yet still loads
    await tab.goto(`${base}/#/about`);
    await expect(tab.getByRole('heading', { level: 1 })).toBeVisible();

    // every old tab closes: Chrome activates build 2's worker (asked directly: no page may be
    // open, or it would be a client of the old one); the next open runs build 2, old caches gone
    await tab.close();
    await expect.poll(async () => {
      for (const w of context.serviceWorkers()) {
        const [v, state] = await w.evaluate(() => [VERSION, self.serviceWorker?.state]).catch(() => []);
        if (v === 'deploy2') return state;
      }
      return 'not yet';
    }, { timeout: 10_000 }).toBe('activated');
    const next = await context.newPage();
    await next.goto(`${base}/`);
    await expect.poll(async () => {
      const k = await keys(next);
      return k.includes('packcheck-shell-deploy2') && k.every((x) => x.endsWith('-deploy2'));
    }, { timeout: 10_000 }).toBe(true); // only build 2's shell (and runtime) caches are left
    expect(await next.evaluate(async () => (await navigator.serviceWorker.getRegistration()).waiting)).toBeNull();
    root = dist;
  });

  test('a missing script answered with a 200 home page is never cached as that script', async ({ context }) => {
    root = dist;
    const tab = await context.newPage();
    await tab.goto(`${base}/`);
    await controlled(tab);
    const got = await tab.evaluate(async () => {
      const res = await fetch('/assets/ponyfill-OLDHASH.js'); // e.g. an old tab after a dependency bump
      await new Promise((r) => setTimeout(r, 300));
      const cached = [];
      for (const k of await caches.keys()) for (const r of await (await caches.open(k)).keys()) cached.push(r.url);
      return { type: res.headers.get('content-type'), cached: cached.some((u) => u.includes('OLDHASH')) };
    });
    expect(got).toEqual({ type: 'text/html', cached: false });
  });
});

test('installability: Chrome reports no errors for the manifest and service worker', async ({ page, context }) => {
  await mockApi(page);
  await page.goto('/');
  await controlled(page);
  const cdp = await context.newCDPSession(page);
  const { installabilityErrors } = await cdp.send('Page.getInstallabilityErrors');
  expect(installabilityErrors).toEqual([]);
});

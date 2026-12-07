// M6b: PackCheck as an installable app (QUALITY_BAR row M6b). The service worker is ON here.
import { expect, test } from '@playwright/test';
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
  test('gets the Add to Home Screen tip instead of a button', async ({ page }) => {
    await mockApi(page);
    await page.goto('/');
    await expect(page.locator('#install-slot')).toContainText('Add to Home Screen');
  });
});

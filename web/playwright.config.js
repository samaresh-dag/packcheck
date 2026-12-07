import { defineConfig, devices } from '@playwright/test';
import { API, KEY } from './tests/e2e/mock-api.js';

// The real production build, served by `vite preview`, pointed at a fake Supabase host that
// every test intercepts. Phone-sized Chromium by default (QUALITY_BAR M6: mobile width).
export default defineConfig({
  testDir: 'tests/e2e',
  fullyParallel: true,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? 'github' : 'list',
  use: {
    baseURL: 'http://localhost:4173',
    ...devices['Pixel 7'],
    trace: 'retain-on-failure',
    // The service worker (M6b) would answer some requests itself, out of page.route's sight; the
    // app tests keep it off, and tests/e2e/pwa.spec.js turns it on to test it.
    serviceWorkers: 'block',
  },
  webServer: {
    command: 'npm run build && npm run preview',
    url: 'http://localhost:4173',
    reuseExistingServer: !process.env.CI,
    env: { VITE_SUPABASE_URL: API, VITE_SUPABASE_KEY: KEY },
    timeout: 120_000,
  },
});

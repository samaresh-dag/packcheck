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
  },
  webServer: {
    command: 'npm run build && npm run preview',
    url: 'http://localhost:4173',
    reuseExistingServer: !process.env.CI,
    env: { VITE_SUPABASE_URL: API, VITE_SUPABASE_KEY: KEY },
    timeout: 120_000,
  },
});

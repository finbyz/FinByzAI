import { defineConfig } from '@playwright/test'

// Studio smoke tests run against the Vite dev server with the hub API mocked in the test.
export default defineConfig({
  testDir: './e2e',
  use: { launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH || undefined }, baseURL: 'http://127.0.0.1:8099', trace: 'retain-on-failure' },
  webServer: { command: 'npx vite --port 8099 --host 127.0.0.1', url: 'http://127.0.0.1:8099/ai', reuseExistingServer: true, timeout: 60_000 },
})

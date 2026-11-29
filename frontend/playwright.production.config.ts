import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './production-e2e', workers: 1, retries: 0, reporter: 'list',
  outputDir: '../.local/verification/browser',
  use: { baseURL: 'http://127.0.0.1:8787', trace: 'off', screenshot: 'off' },
  projects: [360, 1280].map(width => ({ name: `production-${width}`, use: { browserName: 'chromium', viewport: { width, height: 900 } } })),
});

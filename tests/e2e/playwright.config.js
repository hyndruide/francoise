// @ts-check
const { defineConfig, devices } = require('@playwright/test');

const PORT = 18300;

module.exports = defineConfig({
  testDir: './specs',
  fullyParallel: false, // one shared fake bridge: keep conversation state predictable
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: `http://127.0.0.1:${PORT}/`,
    trace: 'retain-on-failure',
  },
  webServer: {
    command: `python3 fake_server.py ${PORT}`,
    url: `http://127.0.0.1:${PORT}/api/auth/status`,
    reuseExistingServer: !process.env.CI,
    timeout: 30_000,
  },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'] }, grepInvert: /@mobile/ },
    { name: 'mobile', use: { ...devices['Pixel 7'] }, grep: /@mobile/ },
  ],
});

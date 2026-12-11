// Browser tests for Tiepoint's main flows. They run against the real API server
// (which also serves the built web app) and a stand-in NodeODM node, with every
// request to another site blocked, so they need no internet and no real node.
//
//   npm run build            # the server serves gios-react/dist
//   npm run test:e2e         # starts the mock node and the server, then runs the tests
//
// PYTHON picks the interpreter for the server and mock node (default python3).
import { defineConfig, devices } from '@playwright/test';

const PORT = Number(process.env.E2E_PORT || 8765);
const NODE_PORT = Number(process.env.MOCK_NODEODM_PORT || 3901);
const PYTHON = process.env.PYTHON || 'python3';

export default defineConfig({
  testDir: './e2e',
  outputDir: './test-results',
  fullyParallel: false,
  workers: 1, // the tests share one server and its job list
  retries: process.env.CI ? 1 : 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    viewport: { width: 1440, height: 900 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [
    { name: 'setup', testMatch: /auth\.setup\.js/ },
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 }, storageState: 'e2e/.auth/admin.json' },
      dependencies: ['setup'],
      testIgnore: /auth\.setup\.js/,
    },
  ],
  webServer: [
    {
      command: `${PYTHON} e2e/mock_nodeodm.py --port ${NODE_PORT} --token e2e-token`,
      url: `http://127.0.0.1:${NODE_PORT}/info?token=e2e-token`,
      reuseExistingServer: !process.env.CI,
      timeout: 60_000,
    },
    {
      command: 'bash e2e/start-backend.sh',
      url: `http://127.0.0.1:${PORT}/health`,
      env: {
        PYTHON,
        E2E_PORT: String(PORT),
        MOCK_NODEODM_PORT: String(NODE_PORT),
        // Keep the server off the internet so the tests behave the same everywhere;
        // the mock node on 127.0.0.1 is still reachable.
        HTTP_PROXY: 'http://127.0.0.1:9',
        HTTPS_PROXY: 'http://127.0.0.1:9',
        http_proxy: 'http://127.0.0.1:9',
        https_proxy: 'http://127.0.0.1:9',
        NO_PROXY: '127.0.0.1,localhost',
        no_proxy: '127.0.0.1,localhost',
      },
      reuseExistingServer: !process.env.CI,
      timeout: 180_000,
    },
  ],
});

import { defineConfig } from '@playwright/test'
import { defineBddConfig } from 'playwright-bdd'
import { PAGES } from './platform.ts'

export default defineConfig({
  testDir: defineBddConfig({ features: 'features/*.feature', steps: 'steps/*.ts' }),
  globalSetup: './start.ts',
  globalTeardown: './stop.ts',
  // All the scenarios use the same platform, and a fake GitHub with one issue at a time.
  workers: 1,
  // A scenario that only passes the second time is a problem to correct.
  retries: 0,
  forbidOnly: !!process.env.CI,
  // After a worker is killed, Kafka waits 45 seconds before it gives the task to another one.
  timeout: 240_000,
  // The source reads the issues every 10 seconds, and then a worker does the whole run.
  expect: { timeout: 90_000 },
  reporter: [['list', { printSteps: true }], ['html', { open: 'never' }]],
  use: { baseURL: PAGES, trace: 'retain-on-failure' },
})

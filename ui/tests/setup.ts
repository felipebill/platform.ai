import { vi } from 'vitest'

/** jsdom has no sizes. The tests that need one say it. */
class NoSizes implements ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= NoSizes

/** It is in every page and asks the server too. Its own test has the real one. */
vi.mock('../src/components/PauseBar.vue', () => ({ default: { render: () => null } }))

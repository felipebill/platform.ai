import { reactive } from 'vue'

const KEY = 'platform.ai sections'

function load(): Record<string, boolean> {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(KEY) ?? '{}')
    return saved && typeof saved === 'object' ? { ...saved } : {}
  } catch {
    // A browser can refuse the storage, and the page works without it.
    return {}
  }
}

/** What the person opened or closed, by the name of the section, for all the runs. */
export const choices = reactive(load())

export function choose(name: string, isOpen: boolean) {
  choices[name] = isOpen
  try {
    localStorage.setItem(KEY, JSON.stringify(choices))
  } catch {
    // It still works until the page closes.
  }
}

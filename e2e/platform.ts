import { execFileSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'

// The ports of compose.yml.
export const PAGES = 'http://127.0.0.1:14100'
const FAKE = 'http://127.0.0.1:14000'

const run = (command: string, ...args: string[]) =>
  execFileSync(command, args, {
    cwd: import.meta.dirname,
    encoding: 'utf8',
    maxBuffer: 100 * 1024 * 1024,
    stdio: ['ignore', 'pipe', 'inherit'],
  })
const compose = (...args: string[]) => run('docker', 'compose', '--progress', 'quiet', '--profile', 'events', ...args)

export function start() {
  // Another run that was killed could have left its data.
  remove()
  choosePipeline('simple')
  try {
    process.env.PLATFORM_COMMIT = run('git', 'rev-parse', 'HEAD').trim()
    // Only this service has the build, and the others use its image.
    compose('build', '--quiet', 'source')
    compose('up', '--detach', '--wait', '--quiet-pull', 'postgres', 'redis', 'kafka', 'fake')
    compose('up', '--detach', '--wait', 'source', 'worker', 'ui')
  } catch (error) {
    // Playwright does not call the end when the start fails.
    stop()
    throw error
  }
}

export function stop() {
  mkdirSync(new URL('test-results/', import.meta.url), { recursive: true })
  writeFileSync(new URL('test-results/containers.log', import.meta.url), logsOf())
  remove()
}

/** For the next run. The source and the workers read the file each time. */
export function choosePipeline(name: string) {
  // Docker would create the folder with another owner.
  mkdirSync(new URL('.flow/', import.meta.url), { recursive: true })
  writeFileSync(new URL('.flow/flow.yaml', import.meta.url), `pipeline: ${name}\n`)
}

/** Without time to end its step. The id of the container is the name of the worker in the pages. */
export const killWorker = (id: string) => run('docker', 'kill', id)
/** The ones that a scenario killed start again, and nothing happens to the others. */
export const startWorkers = () => compose('up', '--detach', '--no-recreate', '--wait', 'worker')

const remove = () => compose('down', '--volumes', '--remove-orphans', '--timeout', '5')

export const logsOf = (...services: string[]) => compose('logs', '--no-color', '--timestamps', ...services)

export interface Issue {
  number: number
  title: string
}
export interface GitHub {
  /** The name of each tool that wrote, in order. */
  writes: string[]
  pull_requests: { number: number; title: string; html_url: string }[]
  calls_of_the_coder: number
  /** Whether the review that waits has started. */
  is_reviewing: boolean
}

async function ask<T>(path: string, method = 'GET'): Promise<T> {
  const answer = await fetch(`${FAKE}/e2e/${path}`, { method })
  if (!answer.ok) throw new Error(`the fake GitHub answered ${answer.status} to ${path}`)
  return (await answer.json()) as T
}

/** A GitHub without issues, where nothing was written yet and nothing goes wrong. */
export const resetGitHub = () => ask('reset', 'POST')
/** A new issue with the label "agent". */
export const addIssue = () => ask<Issue>('issues', 'POST')
export const readGitHub = () => ask<GitHub>('state')
export const tellGitHub = (what: 'refuse-branches' | 'accept-branches' | 'hold-review' | 'release-review') => ask(what, 'POST')

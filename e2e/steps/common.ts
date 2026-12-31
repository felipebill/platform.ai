import { expect } from '@playwright/test'
import { createBdd, test as base } from 'playwright-bdd'
import { addIssue, choosePipeline, type Issue, logsOf, readGitHub, resetGitHub, startWorkers } from '../platform.ts'

/** What the steps of one scenario share. */
export const test = base.extend<{ scenario: { issue?: Issue } }>({
  // Playwright needs the braces to know that it uses no other fixture.
  // eslint-disable-next-line no-empty-pattern
  scenario: async ({}, use) => use({}),
})
export const { Given, When, Then } = createBdd(test)

async function prepare(amount: number, pipeline: string) {
  await resetGitHub()
  choosePipeline(pipeline)
  startWorkers()
  // A container that starts and stops again also counts as running, so ask what each worker said.
  const ready = () => new Set(logsOf('worker').split('\n').filter((line) => line.includes('Waiting for tasks')).map((line) => line.split(' ')[0]))
  await expect.poll(() => ready().size, 'workers that wait for tasks').toBe(amount)
}

Given('the platform is running with {int} workers', async ({}, amount: number) => prepare(amount, 'simple'))
Given('the platform is running with {int} workers and the pipeline {string}', async ({}, amount: number, pipeline: string) => prepare(amount, pipeline))

When('the owner adds the label "agent" to an issue', async ({ scenario }) => {
  scenario.issue = await addIssue()
})

Then('the page of the run shows it as finished', async ({ page, scenario }) => {
  const { title } = scenario.issue!
  await page.goto('/')
  await page.getByRole('link', { name: title, exact: true }).click({ timeout: 90_000 })
  const header = page.locator('header', { has: page.getByRole('heading', { name: title, exact: true }) })
  await expect(header.getByText('Finished', { exact: true })).toBeVisible()
})

Then('the page links to the only pull request of the issue', async ({ page }) => {
  const { pull_requests, writes } = await readGitHub()
  expect(pull_requests).toHaveLength(1)
  // Each write once: a second branch or commit would be work that nobody asked for.
  expect(writes).toEqual(['create_branch', 'push_files', 'create_pull_request', 'issue_write'])
  const { number, html_url } = pull_requests[0]!
  await expect(page.getByRole('link', { name: `pull request #${number}` })).toHaveAttribute('href', html_url)
})

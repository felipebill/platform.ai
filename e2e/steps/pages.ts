import { expect, type Page } from '@playwright/test'
import { killWorker, readGitHub, tellGitHub } from '../platform.ts'
import { Given, Then, When } from './common.ts'

/** The plan of this scenario. The page also has the ones of the others, which already have an answer. */
const planOf = (page: Page, title: string) => page.getByRole('article', { name: title, exact: true })
const taskOf = (page: Page, part: string, title: string) =>
  page.getByRole('region', { name: part }).getByRole('listitem').filter({ hasText: title })

Given('GitHub refuses to create branches', () => tellGitHub('refuse-branches'))
Given('the review of the change takes long', () => tellGitHub('hold-review'))
When('GitHub works again', () => tellGitHub('accept-branches'))

Then('the plan {string} waits in the page Approvals', async ({ page, scenario }, summary: string) => {
  await page.goto('/approvals')
  const plan = planOf(page, scenario.issue!.title).filter({ hasText: summary })
  await expect(plan.getByRole('button', { name: 'Approve the plan' })).toBeVisible()
})

Then('nothing was written to the repository', async () => {
  expect((await readGitHub()).writes).toEqual([])
})

When('the person rejects the plan with the reason {string}', async ({ page, scenario }, reason: string) => {
  const plan = planOf(page, scenario.issue!.title)
  await plan.getByLabel('Message for the agent').fill(reason)
  await plan.getByRole('button', { name: 'Reject and ask for another' }).click()
  await expect(plan.getByRole('status').filter({ hasText: 'Rejected by' })).toBeVisible()
})

When('the person approves the plan', async ({ page, scenario }) => {
  const plan = planOf(page, scenario.issue!.title)
  await plan.getByRole('button', { name: 'Approve the plan' }).click()
  // Until the answer is saved, the other pages still link to the plan and not to the run.
  await expect(plan.getByRole('status').filter({ hasText: 'Approved by' })).toBeVisible()
})

Then('the task is in the part Failed of the page Queue', async ({ page, scenario }) => {
  await page.goto('/queue')
  await expect(taskOf(page, 'Failed', scenario.issue!.title)).toContainText('GitHub refuses the branch')
})

When('the person presses "Run again"', async ({ page, scenario }) => {
  await taskOf(page, 'Failed', scenario.issue!.title).getByRole('button', { name: 'Run again' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'is in the queue again' })).toBeVisible()
})

When('the worker that has the run is killed during the review', async ({ page, scenario }) => {
  await expect.poll(async () => (await readGitHub()).is_reviewing, 'the review started').toBe(true)
  await page.goto('/queue')
  killWorker(await taskOf(page, 'With a worker', scenario.issue!.title).locator('.worker code').innerText())
  await tellGitHub('release-review')
})

Then('the attempts show two different workers', async ({ page }) => {
  await page.getByRole('heading', { name: 'Attempts of the run' }).click()
  const workers = page.locator('.attempts dt', { hasText: /^Worker$/ }).locator('+ dd')
  await expect(workers).toHaveCount(2)
  expect(new Set(await workers.allInnerTexts()).size).toBe(2)
})

Then('the change was written by the model only once', async () => {
  // One call to read the file, and one to write the change.
  expect((await readGitHub()).calls_of_the_coder).toBe(2)
})

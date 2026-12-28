import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// Create a snapshot from the Versions page and see it in the list. Versioning is
// off by default; enabling it is a settings concern, so it is turned on via the
// API here (not the thing under test) and the snapshot journey runs through the UI.
test('create a snapshot and see it listed', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-versions-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'v.png')
  const on = await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: 'manual' } })
  expect(on.status()).toBe(200)

  await page.goto(`/datasets/${ds.id}/versions`)
  await page.getByRole('button', { name: 'Create Snapshot', exact: false }).first().click()

  const snapName = `snap-${Date.now()}`
  await page.getByPlaceholder('e.g. Before quality scoring').fill(snapName)
  // The modal's submit button (also "Create Snapshot").
  await page.getByRole('button', { name: 'Create Snapshot', exact: true }).click()

  // Manual snapshots run as a background job; a version card (with its Restore
  // button) appears once it completes. Anchor on Restore — the snapshot name
  // text also appears transiently in the job-progress line, which would be
  // ambiguous. A fresh dataset has exactly one version afterwards.
  await expect(page.getByRole('button', { name: 'Restore' })).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText(snapName).first()).toBeVisible()
})

// A clean restore through the confirm modal ends on the success toast. The
// toast is chosen from the job's `result_data.failed_count` (GPT-025): a restore
// that lost files also ends `completed`, and warns instead.
test('restore a snapshot and see it complete', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-restore-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'r.png')
  const on = await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: 'manual' } })
  expect(on.status()).toBe(200)

  const snap = await request.post(`/api/v1/datasets/${ds.id}/versions`, { data: { name: 'before' } })
  expect(snap.status()).toBe(200)
  const { job_id } = await snap.json()
  await expect.poll(async () => {
    const job = await (await request.get(`/api/v1/jobs/${job_id}`)).json()
    return job.status
  }, { timeout: 30_000 }).toBe('completed')

  await page.goto(`/datasets/${ds.id}/versions`)
  await page.getByRole('button', { name: 'Restore', exact: true }).first().click()
  const dialog = page.getByRole('dialog', { name: 'Restore snapshot' })
  await dialog.getByRole('button', { name: 'Restore', exact: true }).click()

  await expect(page.getByText('Restore complete', { exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText(/with problems/)).toHaveCount(0)
})

// All five versioning write actions that previously showed generic fallback
// toasts must surface FastAPI's 409 busy detail via apiErrorDetail.
test('versioning write actions surface 409 busy reason in error toast', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-ver-409-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'b.png')
  const on = await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: 'auto' } })
  expect(on.status()).toBe(200)

  const snap = await request.post(`/api/v1/datasets/${ds.id}/versions`, { data: { name: 'base' } })
  expect(snap.status()).toBe(200)
  const ver = await snap.json()

  const br = await request.post(`/api/v1/datasets/${ds.id}/versions/branches`, {
    data: { name: 'other', include_snapshot: false },
  })
  expect(br.status()).toBe(200)
  const otherBranch = await br.json()

  const busy = (tag: string) => ({
    status: 409,
    contentType: 'application/json',
    body: JSON.stringify({ detail: `Dataset is busy (${tag}). Try again when the job finishes.` }),
  })

  await page.route(`**/api/v1/datasets/${ds.id}/versions/${ver.id}`, async (route) => {
    if (route.request().method() === 'PATCH') {
      await route.fulfill(busy('pin check'))
    } else {
      await route.continue()
    }
  })
  await page.route(`**/api/v1/datasets/${ds.id}/versions`, async (route) => {
    if (route.request().method() === 'POST') {
      await route.fulfill(busy('snapshot check'))
    } else {
      await route.continue()
    }
  })
  await page.route(`**/api/v1/datasets/${ds.id}/versions/${ver.id}/restore`, (route) =>
    route.fulfill(busy('restore check')),
  )
  await page.route(`**/api/v1/datasets/${ds.id}/versions/branches`, async (route) => {
    if (route.request().method() === 'POST') {
      await route.fulfill(busy('create branch check'))
    } else {
      await route.continue()
    }
  })
  await page.route(`**/api/v1/datasets/${ds.id}/versions/branches/${otherBranch.id}/checkout`, (route) =>
    route.fulfill(busy('checkout check')),
  )

  await page.goto(`/datasets/${ds.id}/versions`)
  await expect(page.getByText('base', { exact: true })).toBeVisible()

  // 1. Pin snapshot
  await page.getByTitle('Pin', { exact: true }).first().click()
  await expect(page.getByText('Dataset is busy (pin check). Try again when the job finishes.')).toBeVisible()

  // 2. Create snapshot
  await page.getByRole('button', { name: 'Create Snapshot', exact: false }).first().click()
  const snapDialog = page.getByRole('dialog', { name: 'Create snapshot' })
  await snapDialog.getByRole('button', { name: 'Create Snapshot', exact: true }).click()
  await expect(page.getByText('Dataset is busy (snapshot check). Try again when the job finishes.')).toBeVisible()
  await snapDialog.getByRole('button', { name: 'Cancel', exact: true }).click()

  // 3. Restore snapshot
  await page.getByRole('button', { name: 'Restore', exact: true }).first().click()
  const restoreDialog = page.getByRole('dialog', { name: 'Restore snapshot' })
  await restoreDialog.getByRole('button', { name: 'Restore', exact: true }).click()
  await expect(page.getByText('Dataset is busy (restore check). Try again when the job finishes.')).toBeVisible()
  await restoreDialog.getByRole('button', { name: 'Cancel', exact: true }).click()

  // 4. Create branch
  const branchSelect = page.locator('select.select').first()
  await branchSelect.selectOption('__new__')
  await page.getByPlaceholder('Branch name').fill('blocked-branch')
  await page.getByRole('button', { name: 'Create', exact: true }).click()
  await page.getByRole('button', { name: 'No, skip snapshot', exact: true }).click()
  await expect(page.getByText('Dataset is busy (create branch check). Try again when the job finishes.')).toBeVisible()
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()

  // 5. Checkout branch
  await branchSelect.selectOption(otherBranch.id)
  await page.getByRole('button', { name: 'No, skip snapshot', exact: true }).click()
  await expect(page.getByText('Dataset is busy (checkout check). Try again when the job finishes.')).toBeVisible()
})

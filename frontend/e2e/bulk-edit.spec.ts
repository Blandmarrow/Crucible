import { test, expect } from '@playwright/test'
import { clickBarAction, createDatasetViaApi, uploadViaApi } from './helpers'

// Find & Replace across a whole dataset from the Bulk Edit page. Uses the
// "All images in dataset" scope so no gallery selection (shift-click / dnd) is
// involved — that selection surface is the flakiest and is deliberately avoided.
test('bulk find & replace across the dataset', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-bulk-${Date.now()}`)
  const a = await uploadViaApi(request, ds.id, 'a.png')
  const b = await uploadViaApi(request, ds.id, 'b.png')

  // Seed captions via API (caption editing itself is covered by caption-edit.spec).
  for (const fn of [a, b]) {
    const list = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
    const img = list.find((i: { filename: string }) => i.filename === fn)
    const r = await request.put(`/api/v1/captions/image/${img.id}`, { data: { caption_text: 'cat, dog' } })
    expect(r.status()).toBe(200)
  }

  await page.goto(`/datasets/${ds.id}/bulk-edit`)
  // "Edit Captions" tab is the default. Choose the Find & Replace operation.
  await page.getByRole('button', { name: 'Find & Replace' }).click()
  await page.getByPlaceholder('Text to find', { exact: false }).fill('cat')
  await page.getByPlaceholder('Replacement text', { exact: false }).fill('fox')
  await page.getByRole('button', { name: 'Apply', exact: true }).click()

  // Assert the persistent result badge, not the auto-dismissing toast.
  await expect(page.getByText('2 updated')).toBeVisible()

  // Cross-check through the API: both captions were rewritten.
  const list = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
  for (const img of list) {
    const cap = await (await request.get(`/api/v1/captions/image/${img.id}`)).json()
    expect(cap.caption_text).toBe('fox, dog')
  }
})

// Clear (issue #24): empties every caption in scope after a confirm, and the
// image left uncaptioned is counted as skipped, not updated.
test('bulk clear captions across the dataset', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-bulk-clear-${Date.now()}`)
  const a = await uploadViaApi(request, ds.id, 'a.png')
  await uploadViaApi(request, ds.id, 'b.png')
  const list = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
  const img = list.find((i: { filename: string }) => i.filename === a)
  const put = await request.put(`/api/v1/captions/image/${img.id}`, { data: { caption_text: 'cat, dog' } })
  expect(put.status()).toBe(200)

  await page.goto(`/datasets/${ds.id}/bulk-edit`)
  await page.getByRole('button', { name: 'Clear', exact: true }).click()
  await page.getByRole('button', { name: 'Apply', exact: true }).click()

  // Nothing is sent until the confirm.
  const confirm = page.getByRole('dialog', { name: 'Clear captions?' })
  await expect(confirm).toBeVisible()
  const before = await (await request.get(`/api/v1/captions/image/${img.id}`)).json()
  expect(before.caption_text).toBe('cat, dog')
  await confirm.getByRole('button', { name: 'Clear captions' }).click()

  await expect(page.getByText('1 updated')).toBeVisible()
  await expect(page.getByText('1 skipped')).toBeVisible()
  for (const row of list) {
    const cap = await (await request.get(`/api/v1/captions/image/${row.id}`)).json()
    expect(cap.caption_text).toBe('')
  }
})

// An invalid regex used to come back as a 200 `{affected: 0}`: the toolbar's
// modal closed, the selection was cleared and the toast said "No captions
// matched", the same response a valid pattern that matched nothing gets
// (GPT-031). It is a 400 now, shown with the server's reason, and the modal, the
// pattern and the selection all stay so the typo can be fixed in place.
test('an invalid bulk-caption regex is reported and keeps the modal and selection', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-bulk-regex-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'x.png')
  const [img] = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
  const put = await request.put(`/api/v1/captions/image/${img.id}`, { data: { caption_text: 'a red square' } })
  expect(put.status()).toBe(200)

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByTestId('select-all-btn').click()
  await expect(page.getByText('1 selected')).toBeVisible()
  await clickBarAction(page, 'Edit')
  const dialog = page.getByRole('dialog', { name: 'Edit Captions — 1 Image' })
  await dialog.getByRole('button', { name: 'Find & Replace' }).click()
  const find = dialog.getByPlaceholder('Text to find', { exact: false })
  await find.fill('(')
  await dialog.getByPlaceholder('Replacement text', { exact: false }).fill('X')
  await dialog.getByLabel('Use regular expression').check()

  const resp = page.waitForResponse((r) => r.url().includes('/bulk-edit'))
  await dialog.getByRole('button', { name: 'Apply' }).click()
  expect((await resp).status()).toBe(400)

  await expect(page.getByText(/^Invalid regex: /)).toBeVisible()
  await expect(page.getByText('No captions matched — nothing was changed')).toHaveCount(0)
  await expect(dialog).toBeVisible()
  await expect(find).toHaveValue('(')
  await expect(page.getByText('1 selected', { exact: true })).toBeVisible()
  const cap = (await (await request.get(`/api/v1/captions/image/${img.id}`)).json()).caption_text
  expect(cap).toBe('a red square')

  // The control: a valid pattern that matches nothing still reads as "no match".
  await find.fill('zzz+')
  await dialog.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByText('No captions matched — nothing was changed')).toBeVisible()
})

// Choosing "Exclude images with quality flags" with 0 flags picked must disable
// Upscale and Apply LUT submit buttons so they cannot run on the whole dataset (N18).
test('0-flag scope disables Upscale and Apply LUT submit buttons', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-bulk-flags-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')

  // Provide one model / LUT each so only formDisabled controls submit availability.
  await page.route('**/api/v1/upscaling/models', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([{ name: 'Fake4x', path: '/fake/4x.pth', scale: 4 }]),
    }),
  )
  await page.route('**/api/v1/lut/models', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([{ name: 'WarmFilm', path: '/fake/warm.cube', format: '.cube' }]),
    }),
  )

  await page.goto(`/datasets/${ds.id}/bulk-edit`)

  // Switch to "Exclude images with quality flags" (0 flags selected -> formDisabled is true).
  await page.getByLabel('Exclude images with quality flags').check()

  // Upscale tab: even after selecting a model, Run Upscale stays disabled until a flag is picked.
  await page.getByRole('button', { name: 'Upscale', exact: true }).click()
  await page.locator('select').first().selectOption('/fake/4x.pth')
  const runUpscale = page.getByRole('button', { name: 'Run Upscale' })
  await expect(runUpscale).toBeDisabled()

  await page.getByRole('button', { name: 'Blurry', exact: true }).click()
  await expect(runUpscale).toBeEnabled()

  // Clear flag again, switch to Apply LUT, select LUT -> still disabled until a flag is picked.
  await page.getByRole('button', { name: 'Blurry', exact: true }).click()
  await page.getByRole('button', { name: 'Apply LUT', exact: true }).click()
  await page.locator('select').first().selectOption('/fake/warm.cube')
  const applyLut = page.getByRole('button', { name: 'Apply LUT' }).last()
  await expect(applyLut).toBeDisabled()

  await page.getByRole('button', { name: 'Blurry', exact: true }).click()
  await expect(applyLut).toBeEnabled()
})

// Global gallery selection persists across datasets, so Bulk Edit must scope its
// "Currently selected" count and submitted image_ids to the active dataset only (N17).
test('cross-dataset selection stays scoped to the active dataset on Bulk Edit', async ({ page, request }) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-bulk-scope-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-bulk-scope-b-${stamp}`)
  await uploadViaApi(request, dsA.id, 'a.png')
  await uploadViaApi(request, dsB.id, 'b.png')

  const [imgA] = await (await request.get('/api/v1/images/', { params: { dataset_id: dsA.id } })).json()
  const [imgB] = await (await request.get('/api/v1/images/', { params: { dataset_id: dsB.id } })).json()
  expect((await request.put(`/api/v1/captions/image/${imgA.id}`, { data: { caption_text: 'cat' } })).status()).toBe(200)
  expect((await request.put(`/api/v1/captions/image/${imgB.id}`, { data: { caption_text: 'cat' } })).status()).toBe(200)

  // Select dsA's image in dsA's gallery.
  await page.goto(`/datasets/${dsA.id}/gallery`)
  await page.getByTestId('select-all-btn').click()
  await expect(page.getByText('1 selected')).toBeVisible()

  // Navigate client-side (keeping in-memory selectionStore) to dsB's gallery -> Bulk Edit.
  await page.getByTestId('sidebar-datasets-link').click()
  await page.getByTestId(`dataset-card-${dsB.id}`).click()
  await expect(page.getByTestId('select-all-btn')).toBeVisible()
  await page.getByRole('link', { name: 'Bulk Edit' }).click()

  // dsB has 0 selected images even though dsA has 1 selected in the global store.
  const selectedRadioZero = page.getByRole('radio', { name: 'Currently selected (0 images)' })
  await expect(selectedRadioZero).toBeDisabled()

  // Now also select dsB's image (global selection holds 1 from dsA + 1 from dsB = 2 total).
  await page.getByRole('link', { name: 'Gallery' }).click()
  await page.getByTestId('select-all-btn').click()
  await expect(page.getByText('2 selected')).toBeVisible()
  await page.getByRole('link', { name: 'Bulk Edit' }).click()

  // Bulk Edit on dsB must show only 1 selected image and mutate only dsB's image.
  const selectedRadioOne = page.getByRole('radio', { name: 'Currently selected (1 image)' })
  await expect(selectedRadioOne).toBeEnabled()
  await selectedRadioOne.check()
  await expect(page.getByText('1 image will be affected')).toBeVisible()

  await page.getByRole('button', { name: 'Find & Replace' }).click()
  await page.getByPlaceholder('Text to find', { exact: false }).fill('cat')
  await page.getByPlaceholder('Replacement text', { exact: false }).fill('fox')
  await page.getByRole('button', { name: 'Apply', exact: true }).click()
  await expect(page.getByText('1 updated')).toBeVisible()

  const capA = (await (await request.get(`/api/v1/captions/image/${imgA.id}`)).json()).caption_text
  const capB = (await (await request.get(`/api/v1/captions/image/${imgB.id}`)).json()).caption_text
  expect(capA).toBe('cat')
  expect(capB).toBe('fox')
})

import { test, expect, type Page } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// The detail view's own Back (`usePaneNavigate`'s `back`). Where the URL follows the page
// it pops the history entry, so the browser's Back is not left one press behind on a
// duplicate gallery entry; after a deep link there is nothing of the app's to pop, so it
// goes to the gallery in place instead of leaving the app. React Router's
// `history.state.idx` tells the two apart: a pop returns to the gallery's number, a
// replace stays one above it.

const idx = (page: Page) => page.evaluate(() => (window.history.state as { idx: number }).idx)

async function datasetWithImage(request: import('@playwright/test').APIRequestContext) {
  const ds = await createDatasetViaApi(request, `detail-back-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')
  return ds
}

test('Back pops to the gallery it came from', async ({ page, request }) => {
  const ds = await datasetWithImage(request)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  const galleryIdx = await idx(page)

  await page.getByTestId('gallery-tile').first().click()
  await expect(page).toHaveURL(/\/image\//)
  await page.getByRole('button', { name: 'Back' }).click()

  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery`))
  expect(await idx(page)).toBe(galleryIdx)
})

test('Back after a deep link goes to the gallery and stays in the app', async ({ page, request }) => {
  const ds = await datasetWithImage(request)
  const r = await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
  const [img] = (await r.json()) as { id: string }[]

  await page.goto(`/datasets/${ds.id}/image/${img.id}`)
  expect(await idx(page)).toBe(0)
  await page.getByRole('button', { name: 'Back' }).click()

  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery`))
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  expect(await idx(page)).toBe(0)
})

test('Back in the first pane pops too', async ({ page, request }) => {
  const ds = await datasetWithImage(request)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await page.getByRole('button', { name: 'Enter split view' }).click()
  const pane = page.getByTestId('pane-leaf')
  await expect(pane).toHaveCount(1)
  const galleryIdx = await idx(page)

  await pane.getByTestId('gallery-tile').first().click()
  await expect(page).toHaveURL(/\/image\//)
  await pane.getByRole('button', { name: 'Back' }).click()

  await expect(pane.getByTestId('gallery-tile')).toHaveCount(1)
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery`))
  expect(await idx(page)).toBe(galleryIdx)
})

test('Back in another pane leaves the URL and its history alone', async ({ page, request }) => {
  const ds = await datasetWithImage(request)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await page.getByRole('button', { name: 'Enter split view' }).click()
  await page.getByRole('button', { name: 'Split horizontal (side by side)' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  const right = panes.nth(1)
  await right.locator('select').nth(0).selectOption('gallery')
  await right.locator('select').nth(1).selectOption(ds.id)
  await expect(right.getByTestId('gallery-tile')).toHaveCount(1)
  const galleryIdx = await idx(page)

  await right.getByTestId('gallery-tile').first().click()
  await expect(right.getByRole('button', { name: 'Back' })).toBeVisible()
  await right.getByRole('button', { name: 'Back' }).click()

  await expect(right.getByTestId('gallery-tile')).toHaveCount(1)
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery$`))
  expect(await idx(page)).toBe(galleryIdx)
})

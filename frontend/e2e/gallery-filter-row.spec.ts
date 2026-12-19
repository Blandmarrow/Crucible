import { test, expect, type APIRequestContext } from '@playwright/test'
import {
  addImagesButton, createDatasetViaApi, filtersButton, openAddImages, openFilters, pngBuffer, uploadViaApi,
} from './helpers'
// The app's own debounce window: these specs wait out the gallery's persist timer.
import { PERSIST_DEBOUNCE_MS } from '../src/constants/storage'

// The gallery's tidy filter row (M12 review pass, ruling 7): search, sort and captions on
// the row; every other filter behind "Filters · N", each pinnable to the row per dataset;
// engaged filters that are not pinned as removable chips; Upload, Import and Rescan
// behind "Add images".

const blob = (page: import('@playwright/test').Page, id: string) =>
  page.evaluate((k) => JSON.parse(localStorage.getItem(k) ?? 'null'), `gallery-state-${id}`)

async function countIn(request: APIRequestContext, datasetId: string, subfolder: string): Promise<number> {
  const r = await request.get('/api/v1/images/count', { params: { dataset_id: datasetId, subfolder } })
  expect(r.status(), await r.text()).toBe(200)
  return (await r.json()).count
}

test('Filters counts what is engaged, and chips and Clear all take filters off', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `filter-row-chips-${Date.now()}`)
  for (const n of ['keep-a.png', 'other-b.png']) await uploadViaApi(request, ds.id, n)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)

  // Nothing engaged: a bare "Filters", and none of its controls on the row.
  await expect(filtersButton(page)).toHaveText(/^Filters$/)
  await expect(page.getByRole('combobox', { name: 'Quality', exact: true })).toHaveCount(0)

  await page.getByPlaceholder('Search filename or caption…').fill('keep')
  const panel = await openFilters(page)
  await panel.getByRole('combobox', { name: 'Quality', exact: true }).selectOption('is_blurry')
  await panel.getByPlaceholder('Objects: cat, dog…').fill('cat')
  // Objects counts its *committed* value, one debounce window behind the typing.
  await expect(filtersButton(page)).toHaveText(/^Filters · 2$/)
  await page.keyboard.press('Escape')
  await expect(panel).toHaveCount(0)

  // Each engaged filter that is not pinned is a chip on the row.
  const qualityX = page.getByRole('button', { name: 'Remove filter: Flagged: blurry' })
  const objectsX = page.getByRole('button', { name: 'Remove filter: Objects: cat' })
  await expect(qualityX).toBeVisible()
  await expect(objectsX).toBeVisible()

  await qualityX.click()
  await expect(qualityX).toHaveCount(0)
  await expect(filtersButton(page)).toHaveText(/^Filters · 1$/)

  // Clear all takes the rest off and leaves search alone.
  await page.getByRole('button', { name: 'Clear all filters' }).click()
  await expect(objectsX).toHaveCount(0)
  await expect(filtersButton(page)).toHaveText(/^Filters$/)
  await expect(page.getByRole('button', { name: 'Clear all filters' })).toHaveCount(0)
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('keep')
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  // And it stays cleared: the Objects draft was cleared with its committed half, so the
  // debounce has nothing to re-commit (PM-012).
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await expect(filtersButton(page)).toHaveText(/^Filters$/)
  expect(await blob(page, ds.id)).toMatchObject({ qualityFilter: '', detectionLabel: '', search: 'keep' })
})

test('a pin shows the real control on the row, survives a reload and stays with its dataset', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const a = await createDatasetViaApi(request, `filter-row-pin-A-${Date.now()}`)
  const b = await createDatasetViaApi(request, `filter-row-pin-B-${Date.now()}`)
  await uploadViaApi(request, a.id, 'a.png')
  await uploadViaApi(request, b.id, 'b.png')
  await page.goto(`/datasets/${a.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  const panel = await openFilters(page)
  const pin = panel.getByRole('button', { name: 'Pin to row: Quality' })
  await expect(pin).toHaveAttribute('aria-pressed', 'false')
  await pin.click()
  await expect(pin).toHaveAttribute('aria-pressed', 'true')
  // One control, one place: pinned, it leaves the panel for the row.
  await expect(panel.getByRole('combobox', { name: 'Quality', exact: true })).toHaveCount(0)
  await expect(panel.getByRole('region', { name: 'Quality' }).getByText('On the filter row.')).toBeVisible()
  await page.keyboard.press('Escape')

  const quality = page.getByRole('combobox', { name: 'Quality', exact: true })
  await expect(quality).toBeVisible()
  await quality.selectOption('is_noisy')
  // Shown by its own control, so no chip — but it still counts.
  await expect(page.getByRole('button', { name: 'Remove filter: Flagged: noisy' })).toHaveCount(0)
  await expect(filtersButton(page)).toHaveText(/^Filters · 1$/)

  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  expect(await blob(page, a.id)).toMatchObject({ pins: ['quality', 'content'], qualityFilter: 'is_noisy' })
  await page.reload()
  await expect(page.getByRole('combobox', { name: 'Quality', exact: true })).toHaveValue('is_noisy')

  // Unpinning a default-pinned filter stays off across reloads.
  const panelA2 = await openFilters(page)
  await panelA2.getByRole('button', { name: 'Pin to row: Content group' }).click()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('content-group-select')).toHaveCount(0)
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  expect(await blob(page, a.id)).toMatchObject({ pins: ['quality'], defaultPinsSeen: ['content'] })
  await page.reload()
  await expect(page.getByTestId('content-group-select')).toHaveCount(0)

  // Pins are per dataset: B has never pinned Quality, and starts with default Content group pinned.
  await page.goto(`/datasets/${b.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await expect(page.getByRole('combobox', { name: 'Quality', exact: true })).toHaveCount(0)
  await expect(page.getByTestId('content-group-select')).toBeVisible()
  const panelB = await openFilters(page)
  await expect(panelB.getByRole('button', { name: 'Pin to row: Quality' })).toHaveAttribute('aria-pressed', 'false')
  await expect(panelB.getByRole('button', { name: 'Pin to row: Content group' })).toHaveAttribute('aria-pressed', 'true')
})

// Reset used to `removeItem` the whole blob and leave the debounced save to write it back
// 350 ms later. A reload inside that window (the page has no `pagehide` listener) found no
// blob at all and lost the pins with the filters. Now Reset writes the cleared state at once.
test('Reset sort and filters keeps the pins, and a reload straight after it keeps the reset', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 10)
  const ds = await createDatasetViaApi(request, `filter-row-reset-${Date.now()}`)
  for (const n of ['keep-a.png', 'other-b.png']) await uploadViaApi(request, ds.id, n)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)

  await (await openFilters(page)).getByRole('button', { name: 'Pin to row: Objects' }).click()
  await page.keyboard.press('Escape')
  const objects = page.getByPlaceholder('Objects: cat, dog…')
  await expect(objects).toBeVisible()
  await objects.fill('cat')
  await page.getByPlaceholder('Search filename or caption…').fill('keep')
  await expect(page.getByTestId('gallery-tile')).toHaveCount(0)
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  expect(await blob(page, ds.id)).toMatchObject({ pins: ['objects', 'content'], detectionLabel: 'cat', search: 'keep' })

  // Reset, then reload at once, well inside the debounce window.
  await (await openFilters(page)).getByRole('button', { name: 'Reset sort and filters' }).click()
  expect(await blob(page, ds.id)).toMatchObject({ pins: ['objects', 'content'], detectionLabel: '', search: '' })
  await page.reload()
  // Pinned still, and still reset: no filter came back from the old blob.
  await expect(objects).toBeVisible()
  await expect(objects).toHaveValue('')
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('')
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)

  // And the debounce has nothing to put back afterwards (PM-012).
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await expect(objects).toHaveValue('')
  expect(await blob(page, ds.id)).toMatchObject({ pins: ['objects', 'content'], detectionLabel: '', search: '' })
})

test('a blob from before default pins turns on Content group once and leaves other filters unpinned', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `filter-row-old-blob-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')
  await page.addInitScript((key) => {
    if (localStorage.getItem(key) === null) {
      localStorage.setItem(key, JSON.stringify({ page: 1, sortIdx: 0, captionedFilter: 'all', qualityFilter: 'is_blurry', scrollTop: 0 }))
    }
  }, `gallery-state-${ds.id}`)
  await page.goto(`/datasets/${ds.id}/gallery`)

  await expect(page.getByRole('button', { name: 'Remove filter: Flagged: blurry' })).toBeVisible()
  await expect(page.getByRole('combobox', { name: 'Quality', exact: true })).toHaveCount(0)
  await expect(page.getByTestId('content-group-select')).toBeVisible()
  await expect(filtersButton(page)).toHaveText(/^Filters · 1$/)
})

test('in a narrow split pane the panel drops to one column and stays inside the pane', async ({ page, request }) => {
  await page.setViewportSize({ width: 820, height: 720 })
  const ds = await createDatasetViaApi(request, `filter-row-split-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await page.getByRole('button', { name: 'Enter split view' }).click()
  await page.getByRole('button', { name: 'Split horizontal (side by side)' }).click()
  const left = page.getByTestId('pane-leaf').nth(0)

  const panel = await openFilters(left)
  const paneBox = (await left.boundingBox())!
  const panelBox = (await panel.boundingBox())!
  expect(panelBox.x).toBeGreaterThanOrEqual(paneBox.x - 1)
  expect(panelBox.x + panelBox.width).toBeLessThanOrEqual(paneBox.x + paneBox.width + 1)

  // One column: the sections stack rather than sit side by side.
  const quality = (await panel.getByRole('region', { name: 'Quality' }).boundingBox())!
  const license = (await panel.getByRole('region', { name: 'License' }).boundingBox())!
  expect(Math.abs(quality.x - license.x)).toBeLessThan(2)
  expect(license.y).toBeGreaterThan(quality.y)
})

test('Add images uploads into the chosen subfolder', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `filter-row-add-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'seed.png', 'poses')
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  const panel = await openAddImages(page)
  await panel.getByTitle('Upload to subfolder').selectOption('poses')
  const chooser = page.waitForEvent('filechooser')
  await panel.getByRole('button', { name: 'Upload files…' }).click()
  // Choosing an item closes the panel; the chooser still reports back, to the toolbar's input.
  await expect(panel).toHaveCount(0)
  await (await chooser).setFiles({ name: 'new.png', mimeType: 'image/png', buffer: pngBuffer() })

  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await expect.poll(() => countIn(request, ds.id, 'poses')).toBe(2)
  await expect(addImagesButton(page)).toHaveText(/^Add images$/)
})

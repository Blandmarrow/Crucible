import { test, expect, type Page, type Locator } from '@playwright/test'
import {
  barMoreButton, createDatasetViaApi, resetSelectionBarViaApi, selectionBar, uploadViaApi,
} from './helpers'

// The gallery's selection bar (review pass ruling 6): docked below the grid rather than
// floating over it, showing the actions the user picked in their order, with whatever
// does not fit the pane's width in More under "Didn't fit". The choice is one for every
// dataset and lives on the server, so every test puts it back.

const DEFAULTS = ['Caption', 'Check captions', 'Score', 'Edit', 'Labels', 'Attributes', 'Move to', 'Compare', 'Ask the analyst', 'Group examples']

test.afterEach(async ({ request }) => {
  await resetSelectionBarViaApi(request)
})

async function galleryWith(page: Page, request: Parameters<typeof createDatasetViaApi>[0], n: number, tag: string) {
  const ds = await createDatasetViaApi(request, `bar-${tag}-${Date.now()}`)
  for (let i = 0; i < n; i++) await uploadViaApi(request, ds.id, `img${String(i).padStart(2, '0')}.png`)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(n)
  return ds
}

/** The action buttons on the bar itself, in order: everything but More, Delete and ×. */
async function onBar(scope: Page | Locator): Promise<string[]> {
  const names = await selectionBar(scope).getByRole('button').evaluateAll((els) =>
    els.map((el) => (el.textContent ?? '').trim()),
  )
  return names.filter((n) => n && !/^(More|⋯)/.test(n) && n !== 'Delete')
}

test('the bar docks below the grid and never covers the last row', async ({ page, request }) => {
  await galleryWith(page, request, 24, 'dock')
  await page.getByTestId('select-all-btn').click()
  await expect(page.getByText('24 selected')).toBeVisible()

  const bar = selectionBar(page)
  const last = page.getByTestId('gallery-tile').last()
  await last.scrollIntoViewIfNeeded()
  const barBox = await bar.boundingBox()
  const tileBox = await last.boundingBox()
  expect(barBox && tileBox).toBeTruthy()
  // Scrolled fully into view, the last tile ends above the bar: a bar floating over
  // the grid would sit on top of it.
  expect(tileBox!.y + tileBox!.height).toBeLessThanOrEqual(barBox!.y + 1)

  // One row: the bar does not wrap however many actions there are.
  expect(barBox!.height).toBeLessThan(70)
})

test('customizing the bar hides and reorders actions, and survives a reload', async ({ page, request }) => {
  await galleryWith(page, request, 2, 'custom')
  await page.getByTestId('select-all-btn').click()
  const bar = selectionBar(page)
  await expect(bar).toBeVisible()

  await barMoreButton(page).click()
  await bar.getByRole('menuitem', { name: 'Customize bar…' }).click()
  const dialog = page.getByRole('dialog', { name: 'Customize the selection bar' })
  await expect(dialog).toBeVisible()

  await dialog.getByRole('checkbox', { name: 'Show Caption on the bar' }).uncheck()
  // Walk Edit to the top. Focus stays on the button as its row moves.
  const up = dialog.getByRole('button', { name: 'Move Edit up' })
  for (let i = 0; i < 3; i++) await up.click()

  // Delete on a focused ↑ must not open the delete confirm behind the dialog.
  await up.focus()
  await page.keyboard.press('Delete')
  await expect(page.getByRole('button', { name: 'Delete All' })).toHaveCount(0)

  // Each edit saves as it is made; Done only closes. Wait for the last edit to land.
  await dialog.getByRole('button', { name: 'Done' }).click()
  await expect(dialog).toHaveCount(0)
  await expect.poll(async () => {
    const stored = (await (await request.get('/api/v1/app-data/selection-bar')).json()).value
    return stored ? [stored.shown[0], stored.shown.includes('caption')] : null
  }).toEqual(['edit', false])

  const expectChoice = async () => {
    await expect.poll(async () => {
      const names = await onBar(page)
      return names[0] === 'Edit' && !names.includes('Caption')
    }).toBe(true)
    await barMoreButton(page).click()
    await expect(bar.getByRole('group', { name: 'More actions' }).getByRole('menuitem', { name: 'Caption', exact: true })).toBeVisible()
    await page.keyboard.press('Escape')
  }
  await expectChoice()

  await page.reload()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await page.getByTestId('select-all-btn').click()
  await expectChoice()

  const stored = await (await request.get('/api/v1/app-data/selection-bar')).json()
  expect(stored.value.v).toBe(1)
  expect(stored.value.shown[0]).toBe('edit')
  expect(stored.value.shown).not.toContain('caption')
})

test('reset to default puts the default actions back', async ({ page, request }) => {
  // A full order, as a real save always is: an id the saved order leaves out reads as
  // an action added since, which shows if it shows by default.
  const order = ['compare', 'caption', 'check-captions', 'score', 'edit', 'labels', 'attributes', 'move-to', 'ask-analyst', 'content-examples', 'merge-tags', 'upscale',
    'lut', 'detect', 'crop', 'remove-wm', 're-extract', 'thumbnails', 'provenance', 'move-to-dataset', 'copy-to-dataset']
  await request.put('/api/v1/app-data/selection-bar', { data: { value: { v: 1, order, shown: ['compare'] } } })
  await galleryWith(page, request, 2, 'reset')
  await page.getByTestId('select-all-btn').click()
  await expect.poll(() => onBar(page)).toEqual(['Compare'])

  await barMoreButton(page).click()
  await selectionBar(page).getByRole('menuitem', { name: 'Customize bar…' }).click()
  const dialog = page.getByRole('dialog', { name: 'Customize the selection bar' })
  await dialog.getByRole('button', { name: 'Reset to default' }).click()
  await dialog.getByRole('button', { name: 'Done' }).click()

  // The bar shows a prefix of the defaults (the rest did not fit), in default order.
  await expect.poll(async () => {
    const names = await onBar(page)
    return names.length > 0 && names.every((n, i) => n === DEFAULTS[i])
  }).toBe(true)
  await expect.poll(async () => (await (await request.get('/api/v1/app-data/selection-bar')).json()).value).toBeNull()
})

test('a narrow split pane moves what does not fit into More, in order', async ({ page, request }) => {
  const a = await createDatasetViaApi(request, `bar-split-A-${Date.now()}`)
  const b = await createDatasetViaApi(request, `bar-split-B-${Date.now()}`)
  await uploadViaApi(request, a.id, 'a.png')
  await uploadViaApi(request, b.id, 'b.png')
  await page.goto(`/datasets/${a.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await page.getByRole('button', { name: 'Enter split view' }).click()
  await page.getByRole('button', { name: 'Split horizontal (side by side)' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  const left = panes.nth(0)
  await left.getByTestId('select-all-btn').click()
  await expect(left.getByText('1 selected')).toBeVisible()

  const shown = await onBar(left)
  await barMoreButton(left).click()
  const didntFit = await selectionBar(left).getByRole('group', { name: "Didn't fit" }).getByRole('menuitem')
    .evaluateAll((els) => els.map((el) => (el.textContent ?? '').trim()))
  // Half of the window cannot hold all ten defaults beside Delete.
  expect(didntFit.length).toBeGreaterThan(0)
  // What is on the bar, then what did not fit, is exactly the defaults in order.
  expect([...shown, ...didntFit]).toEqual(DEFAULTS)

  // The menu opens upward, over the grid, and stays inside the pane.
  const menu = selectionBar(left).getByRole('menu')
  const menuBox = await menu.boundingBox()
  const paneBox = await left.boundingBox()
  const barBox = await selectionBar(left).boundingBox()
  expect(menuBox!.y + menuBox!.height).toBeLessThanOrEqual(barBox!.y + barBox!.height)
  expect(menuBox!.y).toBeGreaterThanOrEqual(paneBox!.y - 1)
})

test('a very narrow pane goes compact and keeps Delete and × in reach', async ({ page, request }) => {
  await page.setViewportSize({ width: 820, height: 720 })
  const a = await createDatasetViaApi(request, `bar-tiny-A-${Date.now()}`)
  await uploadViaApi(request, a.id, 'a.png')
  await page.goto(`/datasets/${a.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await page.getByRole('button', { name: 'Enter split view' }).click()
  await page.getByRole('button', { name: 'Split horizontal (side by side)' }).click()
  const left = page.getByTestId('pane-leaf').nth(0)
  await left.getByTestId('select-all-btn').click()
  const bar = selectionBar(left)
  await expect(bar).toBeVisible()

  // Compact: More is "⋯ N" on screen but keeps its name, and Delete is icon-only.
  await expect(barMoreButton(left)).toHaveText(/^⋯/)
  const del = bar.getByRole('button', { name: 'Delete', exact: true })
  const clear = bar.getByRole('button', { name: 'Clear selection' })
  const paneBox = (await left.boundingBox())!
  for (const control of [del, clear]) {
    const box = (await control.boundingBox())!
    expect(box.x + box.width).toBeLessThanOrEqual(paneBox.x + paneBox.width + 1)
  }
  await del.click()
  await expect(page.getByRole('button', { name: 'Delete All' })).toBeVisible()
  await page.keyboard.press('Escape')
})

test('Delete pressed inside the More menu does not open the delete confirm', async ({ page, request }) => {
  await galleryWith(page, request, 2, 'menukey')
  await page.getByTestId('select-all-btn').click()
  await barMoreButton(page).click()
  const item = selectionBar(page).getByRole('menuitem').first()
  await item.focus()
  await page.keyboard.press('Delete')
  await expect(page.getByRole('button', { name: 'Delete All' })).toHaveCount(0)
})

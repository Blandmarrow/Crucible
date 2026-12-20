import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

test('DatasetsPage cards are keyboard-reachable, reveal actions on focus, and open on Enter', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-ds-${Date.now()}`)
  await page.goto('/datasets')

  const card = page.getByTestId(`dataset-card-${ds.id}`)
  await expect(card).toBeVisible()
  await expect(card).toHaveAttribute('tabindex', '0')

  // Focus the card and verify Tab reaches its nested Edit button, revealing
  // hover-only actions via :focus-within.
  await card.focus()
  await expect(card).toBeFocused()
  await page.keyboard.press('Tab')
  const editBtn = card.getByTitle('Edit')
  await expect(editBtn).toBeFocused()
  // `.ds-row-actions` uses a 150ms opacity transition; Playwright auto-retries toHaveCSS.
  await expect(card.locator('.ds-row-actions')).toHaveCSS('opacity', '1')

  // Focus-visible ring is rendered on keyboard-focused controls.
  const outlineStyle = await editBtn.evaluate((el) => getComputedStyle(el).outlineStyle)
  expect(outlineStyle).not.toBe('none')

  // ArrowRight steps across the dataset card's action buttons; Escape returns to the card.
  await page.keyboard.press('ArrowRight')
  await expect(card.getByTitle('Duplicate')).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(editBtn).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(card).toBeFocused()

  // TopBar buttons also support ArrowRight/ArrowLeft.
  const shortcutsBtn = page.getByRole('button', { name: 'Keyboard shortcuts' })
  await shortcutsBtn.focus()
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('button', { name: 'Enter split view' })).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(shortcutsBtn).toBeFocused()

  // Return focus to the card and press Enter to open its gallery.
  await card.focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery`))
})

test('Sidebar and DatasetsPage support arrow-key navigation', async ({ page, request }) => {
  const stamp = Date.now()
  const ds1 = await createDatasetViaApi(request, `e2e-kb-nav-a-${stamp}`)
  const ds2 = await createDatasetViaApi(request, `e2e-kb-nav-b-${stamp}`)
  await page.goto('/datasets')

  const cards = page.locator('[data-dataset-id]')
  await expect(page.getByTestId(`dataset-card-${ds1.id}`)).toBeVisible()
  await expect(page.getByTestId(`dataset-card-${ds2.id}`)).toBeVisible()

  // ArrowRight from idle body focus moves onto the first dataset card; ArrowRight steps
  // to the second card.
  await page.keyboard.press('ArrowRight')
  await expect(cards.nth(0)).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(cards.nth(1)).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(cards.nth(0)).toBeFocused()

  // Sidebar arrow keys step through nav links and Enter navigates.
  const nav = page.getByRole('navigation', { name: 'Primary navigation' })
  const datasetsLink = nav.getByRole('link', { name: 'Datasets' })
  await datasetsLink.focus()
  await page.keyboard.press('ArrowDown')
  await expect(nav.getByRole('link', { name: 'Booru Browser' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(nav.getByRole('link', { name: 'File Browser' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/file-browser/)
})

test('newly migrated modals trap focus, close on Escape, and block background arrows', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-modals-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')
  await uploadViaApi(request, ds.id, 'b.png')

  // 1. File Browser MkdirModal
  await page.goto('/file-browser')
  const newFolderBtn = page.getByRole('button', { name: 'New Folder' })
  await newFolderBtn.click()
  const mkdirDialog = page.getByRole('dialog', { name: 'New Folder' })
  await expect(mkdirDialog).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(mkdirDialog).toHaveCount(0)
  await expect(newFolderBtn).toBeFocused()

  // 2. StatsPage SettingsDrawer
  await page.goto(`/datasets/${ds.id}/stats`)
  const settingsBtn = page.getByRole('button', { name: /Display|Settings/i }).first()
  if (await settingsBtn.isVisible()) {
    await settingsBtn.click()
    const drawer = page.getByRole('dialog', { name: 'Display settings' })
    await expect(drawer).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(drawer).toHaveCount(0)
  }

  // 3. ImageDetailPage Run Detection modal blocks ArrowRight navigation behind it
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await page.getByTestId('gallery-tile').first().click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/image/`))
  const firstUrl = page.url()

  const detectBtn = page.getByRole('button', { name: 'Run Detection', exact: true })
  await detectBtn.click()
  const detectDialog = page.getByRole('dialog', { name: 'Run Detection' })
  await expect(detectDialog).toBeVisible()

  await page.keyboard.press('ArrowRight')
  expect(page.url()).toBe(firstUrl)

  await page.keyboard.press('Escape')
  await expect(detectDialog).toHaveCount(0)
  await expect(detectBtn).toBeFocused()
})

test('File Browser supports arrows, Enter, F2 rename, and Backspace', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-fs-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'sample.png')
  const folder = ds.folder_path.split(/[\\/]/).pop()!

  await page.goto('/file-browser')
  const dsRow = page.getByTestId('fs-row').filter({ hasText: folder }).first()
  await expect(dsRow).toBeVisible()

  // Focus the dataset folder row and press Enter to open it.
  await dsRow.focus()
  await page.keyboard.press('Enter')

  const imagesRow = page.getByTestId('fs-row').filter({ hasText: 'images' }).first()
  await expect(imagesRow).toBeVisible()

  // Navigate to the images folder with Enter.
  await imagesRow.focus()
  await page.keyboard.press('Enter')

  const fileRow = page.getByTestId('fs-row').filter({ hasText: 'sample.png' }).first()
  await expect(fileRow).toBeVisible()
  await expect(fileRow).toBeFocused()

  // ArrowDown / Home triggers live preview for the media file.
  await page.keyboard.press('Home')
  await expect(page.locator('img[alt="sample.png"]')).toBeVisible()

  // F2 starts inline rename (replaces the filename span with an input); Escape cancels
  // and returns focus to the row.
  await page.keyboard.press('F2')
  const renameInput = page.locator('[data-testid="fs-row"] input')
  await expect(renameInput).toBeVisible()
  await expect(renameInput).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(renameInput).toHaveCount(0)
  await expect(fileRow).toBeFocused()

  // Backspace returns to the parent dataset folder.
  await page.keyboard.press('Backspace')
  await expect(page.getByTestId('fs-row').filter({ hasText: 'images' }).first()).toBeVisible()
})

test('Gallery grid supports roving arrows, Space, Shift+Arrow range, Ctrl+A, and Enter', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-gal-${Date.now()}`)
  for (const name of ['a.png', 'b.png', 'c.png', 'd.png']) {
    await uploadViaApi(request, ds.id, name)
  }

  await page.goto(`/datasets/${ds.id}/gallery`)
  const tiles = page.getByTestId('gallery-tile')
  await expect(tiles).toHaveCount(4)

  // Body-level ArrowRight moves focus straight onto the first tile.
  await page.keyboard.press('ArrowRight')
  await expect(tiles.nth(0)).toBeFocused()

  // ArrowRight steps to tile 1, Space toggles its selection.
  await page.keyboard.press('ArrowRight')
  await expect(tiles.nth(1)).toBeFocused()
  await page.keyboard.press('Space')
  await expect(tiles.nth(1)).toHaveAttribute('data-selected', 'true')
  await expect(page.getByText('1 selected')).toBeVisible()

  // Shift+ArrowRight extends the selection range to tile 2.
  await page.keyboard.press('Shift+ArrowRight')
  await expect(tiles.nth(2)).toBeFocused()
  await expect(tiles.nth(1)).toHaveAttribute('data-selected', 'true')
  await expect(tiles.nth(2)).toHaveAttribute('data-selected', 'true')
  await expect(page.getByText('2 selected')).toBeVisible()

  // Ctrl+A selects every tile on the page.
  await page.keyboard.press('Control+a')
  await expect(page.getByText('4 selected')).toBeVisible()

  // Enter opens the focused tile in ImageDetailPage; wait for the lazy page to mount,
  // then verify Backspace returns to Gallery.
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/image/`))
  await expect(page.getByTitle('Back (Backspace)')).toBeVisible()
  await page.keyboard.press('Backspace')
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery`))
})

test('Split-pane Backquote cycles panes, focus activates panes, and arrows stay isolated', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-split-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'first.png')
  await uploadViaApi(request, ds.id, 'second.png')

  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)

  // Enter split view and split horizontally: left = gallery, right = image detail.
  await page.getByRole('button', { name: 'Enter split view' }).click()
  await page.getByRole('button', { name: 'Split horizontal (side by side)' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  const left = panes.nth(0)
  const right = panes.nth(1)

  // Open first image in the right pane.
  await right.getByTestId('gallery-tile').first().click()
  await expect(right.getByTitle('Next image (→)')).toBeVisible()
  await expect(right).toHaveAttribute('data-active', 'true')

  // Backquote (` / §) switches active pane to left without clicking.
  await page.keyboard.press('Backquote')
  await expect(left).toHaveAttribute('data-active', 'true')

  // ArrowRight enters the left gallery's grid without advancing the right detail pane.
  const rightHeadingBefore = await right.getByText(/first\.png|second\.png/).first().textContent()
  await page.keyboard.press('ArrowRight')
  await expect(left.getByTestId('gallery-tile').first()).toBeFocused()
  const rightHeadingAfter = await right.getByText(/first\.png|second\.png/).first().textContent()
  expect(rightHeadingAfter).toBe(rightHeadingBefore)

  // Shift+Backquote cycles back to the right pane and ArrowRight steps its image.
  await page.keyboard.press('Shift+Backquote')
  await expect(right).toHaveAttribute('data-active', 'true')
  await page.keyboard.press('ArrowRight')
  await expect(right.getByText(rightHeadingBefore === 'first.png' ? 'second.png' : 'first.png').first()).toBeVisible()
})

test('Global ? modal, g chords, and text-input guards work cleanly', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-global-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')

  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  // `?` toggles the Keyboard shortcuts modal open and closed.
  await page.keyboard.press('?')
  const modal = page.getByRole('dialog', { name: 'Keyboard shortcuts' })
  await expect(modal).toBeVisible()
  await page.keyboard.press('?')
  await expect(modal).toHaveCount(0)

  // TopBar button opens it and Escape restores focus to the button.
  const topBtn = page.getByRole('button', { name: 'Keyboard shortcuts' })
  await topBtn.click()
  await expect(modal).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(modal).toHaveCount(0)
  await expect(topBtn).toBeFocused()

  // Typing `gf?` inside the gallery search input must NOT trigger shortcuts.
  const searchInput = page.getByPlaceholder(/Search/i).first()
  await searchInput.click()
  await page.keyboard.type('gf?')
  await expect(modal).toHaveCount(0)
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery`))
  await searchInput.fill('')
  await searchInput.blur()

  // `g` then `f` navigates to File Browser; `g` then `d` navigates to Datasets.
  await page.keyboard.press('g')
  await page.keyboard.press('f')
  await expect(page).toHaveURL(/\/file-browser/)

  await page.keyboard.press('g')
  await page.keyboard.press('d')
  await expect(page).toHaveURL(/\/datasets$/)
})

test('ImageDetailPage Space yields to focused buttons and g-chord second key does not toggle labels', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-detail-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'pic.png')

  // Create a label bound to 'f' (second key of `g f` File Browser chord).
  const lblName = `e2e-kb-lbl-${Date.now()}`
  const created = await request.post('/api/v1/labels/', {
    data: { name: lblName, color: '#10b981', hotkey: 'f' },
  })
  expect(created.status(), await created.text()).toBe(201)
  const lbl = await created.json()

  try {
    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByTestId('gallery-tile').first().click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/image/`))
    const imageId = page.url().split('/').pop()!

    // Pressing Space while focused on a toolbar button must activate the button,
    // NOT silently toggle image selection instead.
    const detectBtn = page.getByRole('button', { name: 'Run Detection', exact: true })
    await detectBtn.focus()
    await page.keyboard.press('Space')
    await expect(page.getByRole('dialog', { name: 'Run Detection' })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog', { name: 'Run Detection' })).toHaveCount(0)
    await expect(page.getByTitle('Select (Space)')).toBeVisible()

    // Pressing `g` then `f` navigates to File Browser without toggling the 'f' label.
    await page.keyboard.press('g')
    await page.keyboard.press('f')
    await expect(page).toHaveURL(/\/file-browser/)

    const imgRes = await request.get(`/api/v1/images/${imageId}`)
    const imgData = await imgRes.json()
    expect(imgData.label_ids ?? []).not.toContain(lbl.id)
  } finally {
    await request.delete(`/api/v1/labels/${lbl.id}`)
  }
})

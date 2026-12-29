import { test, expect, type Locator, type Page } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

/** Press `key` `presses` times and assert focus stays inside `dialog`. */
async function expectTabTrapped(page: Page, dialog: Locator, presses = 10, key = 'Tab') {
  for (let i = 0; i < presses; i++) {
    await page.keyboard.press(key)
    const inside = await dialog.evaluate((el) => el.contains(document.activeElement))
    expect(inside, `focus left dialog after ${i + 1} × ${key}`).toBe(true)
  }
}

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

  // Sidebar arrow keys step through nav links (Datasets -> Recent Datasets -> Utility Dock),
  // ArrowRight enters page content, and Enter navigates.
  const nav = page.getByRole('navigation', { name: 'Primary navigation' })
  const datasetsLink = nav.getByTestId('sidebar-datasets-link')
  await datasetsLink.focus()
  await page.keyboard.press('ArrowRight')
  await expect(cards.nth(0)).toBeFocused()

  const booruLink = nav.getByRole('link', { name: 'Booru Browser' })
  await booruLink.focus()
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
  await expectTabTrapped(page, mkdirDialog, 6, 'Tab')
  await expectTabTrapped(page, mkdirDialog, 4, 'Shift+Tab')
  await page.keyboard.press('Escape')
  await expect(mkdirDialog).toHaveCount(0)
  await expect(newFolderBtn).toBeFocused()

  // 2. StatsPage SettingsDrawer
  await page.goto(`/datasets/${ds.id}/stats`)
  const settingsBtn = page.getByRole('button', { name: 'Display settings' })
  await expect(settingsBtn).toBeVisible()
  await settingsBtn.click()
  const drawer = page.getByRole('dialog', { name: 'Display settings' })
  await expect(drawer).toBeVisible()
  await expectTabTrapped(page, drawer, 8, 'Tab')
  await page.keyboard.press('Escape')
  await expect(drawer).toHaveCount(0)
  await expect(settingsBtn).toBeFocused()

  // 3. ImageDetailPage Run Detection modal traps focus and blocks ArrowRight behind it
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await page.getByTestId('gallery-tile').first().click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/image/`))
  await expect(page.getByTitle('Next image (→)')).toBeEnabled()
  const firstUrl = page.url()

  const detectBtn = page.getByRole('button', { name: 'Run Detection', exact: true })
  await detectBtn.click()
  const detectDialog = page.getByRole('dialog', { name: 'Run Detection' })
  await expect(detectDialog).toBeVisible()
  await expectTabTrapped(page, detectDialog, 8, 'Tab')

  await page.keyboard.press('ArrowRight')
  expect(page.url()).toBe(firstUrl)

  await page.keyboard.press('Escape')
  await expect(detectDialog).toHaveCount(0)
  await expect(detectBtn).toBeFocused()

  // Once closed, ArrowRight advances to the second image.
  await page.keyboard.press('ArrowRight')
  await expect(page).not.toHaveURL(firstUrl)
})

test('File Browser supports arrows, Enter, F2 rename, and Backspace', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-fs-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'alpha.png')
  await uploadViaApi(request, ds.id, 'beta.png')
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

  const alphaRow = page.getByTestId('fs-row').filter({ hasText: 'alpha.png' }).first()
  const betaRow = page.getByTestId('fs-row').filter({ hasText: 'beta.png' }).first()
  await expect(alphaRow).toBeVisible()
  await expect(alphaRow).toBeFocused()

  // ArrowDown / ArrowUp move across rows and live-preview each media file.
  await page.keyboard.press('ArrowDown')
  await expect(betaRow).toBeFocused()
  await expect(page.locator('img[alt="beta.png"]')).toBeVisible()

  await page.keyboard.press('ArrowUp')
  await expect(alphaRow).toBeFocused()
  await expect(page.locator('img[alt="alpha.png"]')).toBeVisible()

  // F2 starts inline rename (replaces the filename span with an input); Escape cancels
  // and returns focus to the row.
  await page.keyboard.press('F2')
  const renameInput = page.locator('[data-testid="fs-row"] input')
  await expect(renameInput).toBeVisible()
  await expect(renameInput).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(renameInput).toHaveCount(0)
  await expect(alphaRow).toBeFocused()

  // Confirming an F2 rename keeps focus on the renamed row after refetch.
  await page.keyboard.press('F2')
  await expect(renameInput).toBeFocused()
  await renameInput.fill('zeta.png')
  await page.keyboard.press('Enter')
  const zetaRow = page.getByTestId('fs-row').filter({ hasText: 'zeta.png' }).first()
  await expect(zetaRow).toBeVisible()
  await expect(zetaRow).toBeFocused()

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
  const rightHeadingBefore = (await right.getByText(/first\.png|second\.png/).first().textContent())?.trim() ?? ''
  expect(rightHeadingBefore).toMatch(/^(first|second)\.png$/)
  await page.keyboard.press('ArrowRight')
  await expect(left.getByTestId('gallery-tile').first()).toBeFocused()
  const rightHeadingAfter = (await right.getByText(/first\.png|second\.png/).first().textContent())?.trim() ?? ''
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

test('ImageDetailPage Space yields to focused buttons and g-chord / label-hotkey priority holds', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-detail-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'pic.png')

  // Create labels bound to 'f' (second key of `g f`) and 'g' (first key of `g` chords).
  const stamp = Date.now()
  const createdF = await request.post('/api/v1/labels/', {
    data: { name: `e2e-kb-lbl-f-${stamp}`, color: '#10b981', hotkey: 'f' },
  })
  expect(createdF.status(), await createdF.text()).toBe(201)
  const lblF = await createdF.json()

  const createdG = await request.post('/api/v1/labels/', {
    data: { name: `e2e-kb-lbl-g-${stamp}`, color: '#3b82f6', hotkey: 'g' },
  })
  expect(createdG.status(), await createdG.text()).toBe(201)
  const lblG = await createdG.json()
  let deletedG = false

  try {
    const labelsLoaded = page.waitForResponse((r) => r.url().includes('/api/v1/labels/') && r.status() === 200)
    await page.goto(`/datasets/${ds.id}/gallery`)
    await labelsLoaded
    await page.getByTestId('gallery-tile').first().click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/image/`))
    const labelBlock = page.getByRole('group', { name: 'Labels' })
    await expect(labelBlock).toBeVisible()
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

    // When a label is bound to 'g', pressing `g` toggles that label and does NOT arm
    // the `g` chord — so pressing `f` right after stays on Image Detail (toggling 'f').
    await page.keyboard.press('g')
    await expect(labelBlock.getByText(lblG.name)).toBeVisible()
    await page.keyboard.press('f')
    await expect(labelBlock.getByText(lblF.name)).toBeVisible()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/image/${imageId}`))
    // Toggle 'f' back off so the assertion below tests the clean `g f` chord path.
    await page.keyboard.press('f')
    await expect(labelBlock.getByText(lblF.name)).toHaveCount(0)

    // Remove the 'g' label and reload so the `g` chord is free again, then verify
    // `g` then `f` navigates to File Browser without toggling the 'f' label.
    await request.delete(`/api/v1/labels/${lblG.id}`)
    deletedG = true
    const labelsReloaded = page.waitForResponse((r) => r.url().includes('/api/v1/labels/') && r.status() === 200)
    await page.reload()
    await labelsReloaded
    await expect(labelBlock).toBeVisible()

    await page.keyboard.press('g')
    await page.keyboard.press('f')
    await expect(page).toHaveURL(/\/file-browser/)

    const imgRes = await request.get(`/api/v1/images/${imageId}`)
    const imgData = await imgRes.json()
    expect(imgData.label_ids ?? []).not.toContain(lblF.id)
  } finally {
    await request.delete(`/api/v1/labels/${lblF.id}`)
    if (!deletedG) await request.delete(`/api/v1/labels/${lblG.id}`)
  }
})

test('ImportFolderModal keeps focus trapped after picking a subfolder and Escape closes only the dropdown', async ({ page, request }) => {
  await createDatasetViaApi(request, `e2e-kb-import-${Date.now()}`)
  await page.goto('/datasets')

  await page.getByRole('button', { name: 'Import folder' }).filter({ hasText: 'Import folder' }).click()
  const dialog = page.getByRole('dialog', { name: 'Import from folder' })
  await expect(dialog).toBeVisible()

  const subfolderBrowse = dialog.getByRole('button', { name: 'Browse…' }).nth(1)
  await subfolderBrowse.click()
  const rootOption = dialog.getByRole('button', { name: '(root)' })
  await expect(rootOption).toBeVisible()

  // Escape closes only the subfolder dropdown and returns focus to Browse….
  await page.keyboard.press('Escape')
  await expect(rootOption).toHaveCount(0)
  await expect(dialog).toBeVisible()
  await expect(subfolderBrowse).toBeFocused()

  // Selecting (root) restores focus inside the modal so Tab stays trapped.
  await subfolderBrowse.click()
  await rootOption.focus()
  await page.keyboard.press('Enter')
  await expect(rootOption).toHaveCount(0)
  await expect(subfolderBrowse).toBeFocused()
  await expectTabTrapped(page, dialog, 12, 'Tab')

  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
})

test('TopBar omits inert Notifications button; dataset Sidebar roving arrows reach switcher & Automate; brand links to /datasets', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-kb-sidebar-${Date.now()}`)
  const { version } = await (await request.get('/api/v1/health')).json()
  const expectedNotes = `https://github.com/Blandmarrow/Crucible/releases/tag/v${version}`

  await page.goto(`/datasets/${ds.id}/stats`)
  await expect(page.getByTestId('sidebar-dataset-switcher')).toBeVisible()

  // F-03: No inert Notifications button in TopBar.
  await expect(page.getByRole('button', { name: 'Notifications' })).toHaveCount(0)
  await expect(page.locator('header button[title="Notifications"]')).toHaveCount(0)

  // F-08: Sidebar ArrowDown/ArrowUp includes dataset switcher and Automate toggle,
  // and skips the overlaid "Open the analyst beside this page" button.
  const nav = page.getByRole('navigation', { name: 'Primary navigation' })
  const datasetsLink = nav.getByTestId('sidebar-datasets-link')
  const switcherBtn = nav.getByTestId('sidebar-dataset-switcher')
  const automateBtn = nav.getByTestId('sidebar-group-automate')

  await datasetsLink.focus()
  await page.keyboard.press('ArrowDown')
  await expect(switcherBtn).toBeFocused()
  await page.keyboard.press('ArrowUp')
  await expect(datasetsLink).toBeFocused()

  // From Analyst link, ArrowDown steps straight to Captioning (skipping the side-by-side icon button).
  const analystLink = nav.getByRole('link', { name: 'Analyst' })
  const captioningLink = nav.getByRole('link', { name: 'Captioning' })
  await analystLink.focus()
  await page.keyboard.press('ArrowDown')
  await expect(captioningLink).toBeFocused()

  // Continue ArrowDown past Bulk Edit and Consolidate Tags to reach the Automate toggle button.
  await page.keyboard.press('ArrowDown')
  await expect(nav.getByRole('link', { name: 'Bulk Edit' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(nav.getByRole('link', { name: 'Consolidate Tags' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(automateBtn).toBeFocused()
  await page.keyboard.press('ArrowUp')
  await expect(nav.getByRole('link', { name: 'Consolidate Tags' })).toBeFocused()

  // F-08: Sidebar brand wordmark links to /datasets while sibling version link keeps its GitHub href.
  const versionLink = page.getByTestId('sidebar-version')
  await expect(versionLink).toHaveAttribute('href', expectedNotes)
  const brandLink = page.getByTestId('sidebar-brand-link')
  await expect(brandLink).toBeVisible()
  await brandLink.click()
  await expect(page).toHaveURL(/\/datasets$/)
  await expect(versionLink).toHaveAttribute('href', expectedNotes)
})

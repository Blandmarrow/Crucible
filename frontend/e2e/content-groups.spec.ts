import { test, expect } from '@playwright/test'
import { execFileSync } from 'child_process'
import { clickBarAction, createDatasetViaApi, e2eDbPath, uploadViaApi } from './helpers'

// M12 batch H2b + Decision 22: Auto and user-chosen Custom content groups across Health
// and Gallery. e2e has no torch, so CLIP vectors are planted straight into the throwaway DB
// and Custom mode is exercised end-to-end via example-only groups (zero GPU required).

const A = 24
const B = 12

/** `{image id: [cluster, caption]}`: a unit vector near axis `cluster`, as 768 float16s. */
function plantVectors(db: string, rows: Record<string, [number, string]>) {
  const py = `import json, random, sqlite3, struct, sys
c = sqlite3.connect(sys.argv[1])
rnd = random.Random(0)
for iid, (cluster, caption) in json.loads(sys.argv[2]).items():
    v = [0.0] * 768
    v[cluster] = 1.0
    for j in range(3, 768):
        v[j] = rnd.gauss(0, 0.01)
    n = sum(x * x for x in v) ** 0.5
    blob = struct.pack('<768e', *[x / n for x in v])
    c.execute('update images set clip_embedding = ?, caption_text = ? where id = ?', (blob, caption, iid))
c.commit()`
  const python = process.platform === 'win32' ? 'python' : 'python3'
  execFileSync(python, ['-I', '-c', py, db, JSON.stringify(rows)])
}

test('content groups (auto): group on Health, open one in the gallery, narrow it, regroup', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-content-${Date.now()}`)
  const names = [
    ...Array.from({ length: A }, (_, i) => `a${String(i).padStart(2, '0')}.png`),
    ...Array.from({ length: B }, (_, i) => `b${String(i).padStart(2, '0')}.png`),
  ]
  for (const n of names) await uploadViaApi(request, ds.id, n)

  // No vectors yet: prompts to add CLIP vectors on Quality (under Health Tab 3: Content Groups).
  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByTestId('content-groups-tab-btn').click()
  const section = page.getByTestId('content-section')
  await expect(section.getByTestId('content-too-few')).toContainText('No CLIP vectors yet')
  await expect(section.getByRole('button', { name: 'Add CLIP vectors on Quality' })).toBeVisible()

  const list = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '100' } })).json()
  const rows: Record<string, [number, string]> = {}
  for (const img of list as { id: string; filename: string }[]) {
    rows[img.id] = img.filename.startsWith('a')
      ? [0, '1girl, red hair, smile']
      : [1, 'a castle on a hill at sunset']
  }
  plantVectors(e2eDbPath(ds.folder_path), rows)

  await page.reload()
  await expect(section.getByTestId('content-not-grouped')).toContainText('36 of 36 images have a CLIP vector')
  await section.getByRole('button', { name: 'Group images' }).click()

  const groups = section.getByTestId('content-group')
  await expect(groups).toHaveCount(2)
  await expect(section.getByTestId('content-coverage')).toContainText('36 of 36 images grouped')
  await expect(groups.nth(0).getByTestId('content-group-count')).toHaveText(`${A} images`)
  await expect(groups.nth(1).getByTestId('content-group-count')).toHaveText(`${B} images`)
  await expect(groups.nth(0).getByTestId('content-group-name')).toContainText('red hair')
  await expect(groups.nth(1).getByTestId('content-group-name')).toContainText('castle')

  // Opened, a row shows both ends of the group and why it has its name.
  await groups.nth(0).locator('button[aria-expanded]').click()
  await expect(groups.nth(0).getByText(/Named from the tags/)).toBeVisible()
  await groups.nth(0).getByRole('button', { name: 'Least typical', exact: true }).click()
  await expect(groups.nth(0).getByRole('button', { name: 'Least typical', exact: true })).toHaveAttribute('aria-pressed', 'true')

  // Show in gallery: Content group is pinned by default, and the main Sort dropdown
  // gains Most typical first / Least typical first (defaulting to Most typical first).
  await groups.nth(1).getByRole('button', { name: /^Show in gallery/ }).click()
  const groupSelect = page.getByTestId('content-group-select')
  await expect(groupSelect).toBeVisible()
  await expect(groupSelect.locator('option:checked')).toContainText('castle')
  const sortSelect = page.getByRole('combobox', { name: 'Sort', exact: true })
  await expect(sortSelect).toHaveValue('__content_most__')

  const tiles = page.getByTestId('gallery-tile')
  await expect(tiles).toHaveCount(B)
  const mostOrder = await tiles.allTextContents()
  for (const name of mostOrder) expect(name).toMatch(/b\d\d\.png/)

  // Switching to Least typical first in the main Sort dropdown reverses the exact ranked order.
  await sortSelect.selectOption('__content_least__')
  await expect.poll(async () => tiles.allTextContents()).toEqual([...mostOrder].reverse())

  // Picking a regular sort switches out of group rank order cleanly.
  await sortSelect.selectOption({ label: 'Name A-Z' })
  await expect.poll(async () => tiles.allTextContents()).toEqual([...mostOrder].sort())

  // Back to Most typical first, then Typical narrows to a quarter, ceil(12 / 4) = 3, and back.
  await sortSelect.selectOption('__content_most__')
  const typical = page.getByTestId('content-typical')
  await typical.selectOption('most')
  await expect(tiles).toHaveCount(3)
  await typical.selectOption('least')
  await expect(sortSelect).toHaveValue('__content_least__')
  await expect(tiles).toHaveCount(3)
  await typical.selectOption('all')
  await expect(tiles).toHaveCount(B)

  // Recompute on Health replaces the groups: returning to Gallery bounds-checks the stale id,
  // clears the filter with a toast, restores the normal Sort dropdown, and shows all 36 images.
  await page.getByRole('link', { name: 'Health', exact: true }).click()
  await page.getByTestId('content-groups-tab-btn').click()
  const regroup = section.getByRole('button', { name: 'Recompute' })
  const before = await groups.nth(1).getByTestId('content-group-name').textContent()
  const regrouped = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/') && r.request().method() === 'POST')
  await regroup.click()
  expect((await regrouped).status()).toBe(200)
  await expect(regroup).toBeEnabled()
  await expect(groups.nth(1).getByTestId('content-group-name')).toHaveText(before ?? '')
  await page.getByRole('link', { name: /^Gallery/ }).click()
  await expect(page.getByText('Content group was replaced by a regroup.')).toBeVisible()
  await expect(groupSelect).toHaveValue('')
  await expect(sortSelect.locator('option[value="__content_most__"]')).toHaveCount(0)
  await expect(tiles).toHaveCount(A + B)
})

test('content groups (custom): add examples from selection bar, edit in modal, pin filter, survive auto regroup', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-custom-content-${Date.now()}`)
  const names = [
    ...Array.from({ length: 12 }, (_, i) => `a${String(i).padStart(2, '0')}.png`),
    ...Array.from({ length: 12 }, (_, i) => `b${String(i).padStart(2, '0')}.png`),
    ...Array.from({ length: 8 }, (_, i) => `c${String(i).padStart(2, '0')}.png`),
  ]
  for (const n of names) await uploadViaApi(request, ds.id, n)

  const list = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '100' } })).json()
  const rows: Record<string, [number, string]> = {}
  for (const img of list as { id: string; filename: string }[]) {
    const cluster = img.filename.startsWith('a') ? 0 : img.filename.startsWith('b') ? 1 : 2
    rows[img.id] = [cluster, '']
  }
  plantVectors(e2eDbPath(ds.folder_path), rows)

  // 1. Content group is pinned to the filter row by default. Prime customConfig cache as
  //    empty by opening and closing the modal first (regression for stale-cache overwrite
  //    after Save & Regroup in AddToContentGroupModal).
  await page.goto(`/datasets/${ds.id}/gallery`)
  const tiles = page.getByTestId('gallery-tile')
  await expect(tiles).toHaveCount(32)

  await page.getByTestId('content-edit-groups').click()
  const modal = page.getByRole('dialog', { name: 'Content groups' })
  await expect(modal).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(modal).toBeHidden()

  // Select two 'a' images -> Group examples (shown on selection bar by default) -> create
  // "Alpha" with Save & Regroup (1-group default strictness must be Balanced).
  await page.getByTestId('select-a00.png').click()
  await page.getByTestId('select-a01.png').click()
  await clickBarAction(page, 'Group examples')

  await page.getByTestId('add-examples-new-name').fill('Alpha')
  const firstRun = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'POST')
  await page.getByTestId('add-examples-run').click()
  expect((await firstRun).status()).toBe(200)
  await expect(page.getByText('Added 2 examples to "Alpha" and regrouped')).toBeVisible()

  // 2. Open Edit groups… from the pinned filter row and confirm fresh "Alpha" survived.
  await page.getByTestId('content-edit-groups').click()

  await expect(modal).toBeVisible()
  await expect(modal.getByTestId('content-mode-custom')).toHaveAttribute('aria-pressed', 'true')
  await expect(modal.getByLabel('Group 1 name')).toHaveValue('Alpha')
  await expect(modal.getByTestId('strictness-off')).toBeDisabled()
  await expect(modal.getByTestId('strictness-balanced')).toHaveAttribute('aria-pressed', 'true')

  // Add a second group "Beta" and open the dataset picker. Pressing Escape inside the picker
  // must return to the group editor rather than closing the entire modal.
  await modal.getByTestId('add-custom-group').click()
  await modal.getByLabel('Group 2 name').fill('Beta')
  await modal.getByTestId('pick-examples-1').click()

  const picker = modal.getByTestId('example-picker')
  await expect(picker).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(picker).toBeHidden()
  await expect(modal).toBeVisible()
  await expect(modal.getByLabel('Group 2 name')).toHaveValue('Beta')

  await modal.getByTestId('pick-examples-1').click()
  await expect(picker).toBeVisible()
  await picker.getByPlaceholder('Search filename or caption…').fill('b0')
  await expect(picker.getByRole('button', { name: 'a00.png' })).toHaveCount(0)
  await picker.getByRole('button', { name: 'b00.png' }).click()
  await picker.getByRole('button', { name: 'b01.png' }).click()
  await picker.getByRole('button', { name: /^Done \(2\)/ }).click()

  // Pause Beta and run only Alpha, then verify Beta stayed saved as paused.
  await modal.getByTestId('toggle-custom-group-1').uncheck()
  await expect(modal.getByTestId('content-custom-submit')).toContainText('Group images (1 of 2)')
  const pausedRun = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'POST')
  await modal.getByTestId('content-custom-submit').click()
  expect((await pausedRun).status()).toBe(200)
  await expect(modal).toBeHidden()

  const select = page.getByTestId('content-group-select')
  await expect(select.locator('option', { hasText: 'Beta' })).toHaveCount(0)
  await page.getByTestId('content-edit-groups').click()
  await expect(modal).toBeVisible()
  await expect(modal.getByTestId('toggle-custom-group-1')).not.toBeChecked()
  await modal.getByTestId('toggle-custom-group-1').check()

  // Set strictness to Balanced so the orthogonal 'c' cluster lands in Other / Unmatched.
  await modal.getByTestId('strictness-balanced').click()
  const customRun = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'POST')
  await modal.getByTestId('content-custom-submit').click()
  expect((await customRun).status()).toBe(200)
  await expect(modal).toBeHidden()

  // 3. Switch between Alpha, Beta, and Other / Unmatched directly on the pinned filter row.
  const sortSelect = page.getByRole('combobox', { name: 'Sort', exact: true })
  await expect(select).toBeVisible()
  await select.selectOption({ label: 'Alpha (12)' })
  await expect(tiles).toHaveCount(12)
  await expect(sortSelect).toHaveValue('__content_most__')

  // Save & Regroup from SelectionToolbar while filtered on Alpha must remap to Alpha without
  // firing a false "replaced by a regroup" toast.
  await page.getByTestId('select-a02.png').click()
  await clickBarAction(page, 'Group examples')
  const remapRun = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'POST')
  await page.getByTestId('add-examples-run').click()
  expect((await remapRun).status()).toBe(200)
  await expect(page.getByText('Content group was replaced by a regroup.')).toHaveCount(0)
  await expect(tiles).toHaveCount(12)

  // Narrow Alpha to Most typical 25% -> ceil(12 / 4) = 3.
  await page.getByTestId('content-typical').selectOption('most')
  await expect(tiles).toHaveCount(3)
  await page.getByTestId('content-typical').selectOption('all')

  await select.selectOption({ label: 'Beta (12)' })
  await expect(tiles).toHaveCount(12)

  await select.selectOption({ label: 'Other / Unmatched (8)' })
  await expect(tiles).toHaveCount(8)
  await expect(page.getByTestId('content-typical').locator('option[value="most"]')).toHaveText('Clearest 25%')
  await expect(sortSelect.locator('option[value="__content_most__"]')).toHaveText('Clearest first')
  for (const name of await tiles.allTextContents()) expect(name).toMatch(/c\d\d\.png/)

  // Unpinning Content group shows a chip plus the inline Typical selector (Sort stays in the main dropdown).
  await page.getByRole('button', { name: /^Filters/ }).click()
  await page.getByRole('button', { name: 'Pin to row: Content group' }).click()
  await page.getByRole('button', { name: 'Done' }).click()
  await expect(page.getByRole('button', { name: /Remove filter: Content: Other \/ Unmatched/ })).toBeVisible()
  await expect(page.getByTestId('content-typical')).toBeVisible()
  await expect(sortSelect).toHaveValue('__content_most__')

  // 4. Verify Health shows the custom overview with Other pinned last, one-click Recompute stays
  //    in Custom mode, and Auto regroup preserves the saved custom config.
  await page.getByRole('link', { name: 'Health', exact: true }).click()
  await page.getByTestId('content-groups-tab-btn').click()
  const section = page.getByTestId('content-section')
  await expect(section.getByTestId('content-mode-badge')).toContainText('Custom · Other: Balanced')
  const hGroups = section.getByTestId('content-group')
  await expect(hGroups).toHaveCount(3)
  await expect(hGroups.nth(0).getByTestId('content-group-name')).toHaveText('Alpha')
  await expect(hGroups.nth(1).getByTestId('content-group-name')).toHaveText('Beta')
  await expect(hGroups.nth(2).getByTestId('content-group-name')).toHaveText('Other / Unmatched')
  await expect(hGroups.nth(2)).toHaveAttribute('data-kind', 'other')

  const healthRegroup = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'POST')
  await section.getByRole('button', { name: 'Recompute' }).click()
  expect((await healthRegroup).status()).toBe(200)
  await expect(section.getByTestId('content-mode-badge')).toContainText('Custom · Other: Balanced')

  // Switch to Independent mode: Off strictness is disabled and Health shows Custom (Independent).
  await section.getByTestId('health-edit-groups').click()
  await modal.getByTestId('custom-mode-independent').click()
  await expect(modal.getByTestId('strictness-off')).toBeDisabled()
  const indepRun = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'POST')
  await modal.getByTestId('content-custom-submit').click()
  expect((await indepRun).status()).toBe(200)
  await expect(modal).toBeHidden()
  await expect(section.getByTestId('content-mode-badge')).toContainText('Custom (Independent) · Cutoff: Balanced')

  // Switch to Auto regroup via the shared modal and verify saved custom config survives.
  await section.getByTestId('health-edit-groups').click()
  await modal.getByTestId('content-mode-auto').click()
  await modal.getByTestId('content-auto-submit').click()
  await expect(modal).toBeHidden()
  await expect(section.getByTestId('content-mode-badge')).toHaveText('Auto')

  await section.getByTestId('health-edit-groups').click()
  await modal.getByTestId('content-mode-custom').click()
  await expect(modal.getByLabel('Group 1 name')).toHaveValue('Alpha')
  await modal.getByTestId('custom-group-row').nth(1).getByRole('button').click()
  await expect(modal.getByLabel('Group 2 name')).toHaveValue('Beta')

  // Exclude phrases field saves via Save draft and reloads back into the modal.
  await modal.getByTestId('custom-group-row').nth(1).getByRole('button').click()
  await expect(modal.getByLabel('Group 2 name')).toHaveValue('Beta')
  await modal.getByTestId('exclude-phrases-1').fill('glasses, background')
  const savedCfg = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'PUT')
  await modal.getByRole('button', { name: 'Save draft' }).click()
  expect((await savedCfg).status()).toBe(200)
  // Saving a draft must keep Group 2 selected instead of resetting back to Group 1.
  await expect(modal.getByLabel('Group 2 name')).toHaveValue('Beta')
  await page.keyboard.press('Escape')
  await expect(modal).toBeHidden()
  await section.getByTestId('health-edit-groups').click()
  await modal.getByTestId('content-mode-custom').click()
  await modal.getByTestId('custom-group-row').nth(1).getByRole('button').click()
  await expect(modal.getByTestId('exclude-phrases-1')).toHaveValue('glasses, background')

  // Clear active groups returns Health to the ungrouped state while keeping drafts saved.
  const clearedActive = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/') && r.request().method() === 'DELETE')
  await modal.getByTestId('content-clear-groups').click()
  expect((await clearedActive).status()).toBe(200)
  await page.keyboard.press('Escape')
  await expect(modal).toBeHidden()
  await expect(section.getByTestId('content-not-grouped')).toBeVisible()

  // Delete down to 0 groups and Save draft clears the saved config cleanly.
  await section.getByTestId('health-custom-groups').click()
  await expect(modal.getByTestId('custom-group-row')).toHaveCount(2)
  await modal.getByTestId('delete-custom-group').click()
  await expect(modal.getByTestId('custom-group-row')).toHaveCount(1)
  await modal.getByTestId('delete-custom-group').click()
  await expect(modal.getByTestId('custom-group-row')).toHaveCount(0)
  const savedEmpty = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'PUT')
  await modal.getByRole('button', { name: 'Save draft' }).click()
  expect((await savedEmpty).status()).toBe(200)
  await expect(page.getByText('Custom groups cleared')).toBeVisible()
  // Saving an empty draft must not resurrect a blank group row.
  await expect(modal.getByTestId('custom-group-row')).toHaveCount(0)
})

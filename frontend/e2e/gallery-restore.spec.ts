import { test, expect } from '@playwright/test'
import { createDatasetViaApi, openFilters, uploadVideoViaApi, uploadViaApi } from './helpers'
// The app's own debounce window, not a copy of it: this spec waits out the
// gallery's persist timer, so a change to that timer must move the wait with it.
// `npm run typecheck:e2e` is what keeps this cross-tree import compiling.
import { PERSIST_DEBOUNCE_MS } from '../src/constants/storage'

// Leaving the gallery for the detail view and coming back must land on the page
// the user was on, not page 1.
test('gallery returns to the page it was left on', async ({ page, request }) => {
  // The two waits below are derived from the debounce; the per-test budget has to
  // be too, or raising the window trips Playwright's 30 s default instead of the
  // assertion and the spec fails for the wrong reason.
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `restore-${Date.now()}`)
  for (const n of ['a.png', 'b.png', 'c.png', 'd.png']) {
    await uploadViaApi(request, ds.id, n)
  }

  // Two images per page, so page 2 exists without seeding a hundred files.
  await page.addInitScript(() => localStorage.setItem('gallery-page-size', '2'))
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)

  await page.getByRole('button', { name: 'Next →' }).click()
  await expect(page.getByText('Page 2')).toBeVisible()
  // Wait out the debounced persist (3× the window is the margin this spec has
  // always used), then check both halves: the write landed, and the mount
  // effects that run inside that window did not reset the page behind it.
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  expect(
    await page.evaluate(
      (k) => JSON.parse(localStorage.getItem(k)!).page,
      `gallery-state-${ds.id}`,
    ),
  ).toBe(2)
  await expect(page.getByText('Page 2')).toBeVisible()

  await page.getByTestId('gallery-tile').first().click()
  await expect(page.getByRole('button', { name: 'Back' })).toBeVisible()
  await page.getByRole('button', { name: 'Back' }).click()

  await expect(page.getByText('Page 2')).toBeVisible()
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await expect(page.getByText('Page 2')).toBeVisible()
})

// The sidebar tree's open branches are `expandedPaths`, and GalleryPage unmounts on
// every trip to the detail view — so they have to ride in the persisted blob or the
// tree comes back fully collapsed.
test('gallery keeps its subfolder tree expanded across a round trip', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `sf-expand-${Date.now()}`)
  // Both levels: `list_subfolders` derives rows from the images (plus declared paths),
  // so an upload to the leaf alone leaves `alpha` with no row to expand.
  await uploadViaApi(request, ds.id, 'a.png', 'alpha')
  await uploadViaApi(request, ds.id, 'b.png', 'alpha/inner')

  await page.goto(`/datasets/${ds.id}/gallery`)
  // The child starts hidden: nothing has selected it, so no ancestor is open.
  await expect(page.getByTitle('alpha', { exact: true })).toBeVisible()
  await expect(page.getByTitle('alpha/inner', { exact: true })).toHaveCount(0)

  await page.getByRole('button', { name: 'Expand alpha' }).click()
  await expect(page.getByTitle('alpha/inner', { exact: true })).toBeVisible()

  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await page.getByTestId('gallery-tile').first().click()
  await expect(page.getByRole('button', { name: 'Back' })).toBeVisible()
  await page.getByRole('button', { name: 'Back' }).click()

  await expect(page.getByTitle('alpha/inner', { exact: true })).toBeVisible()
})

// The other half: a folder selected before the tree was drawn — restored from the blob
// here, a `?subfolder=` deep link in the wild — must have its ancestors opened for it,
// or the row that is highlighted as active is not on screen at all. This is the half of
// the activeSubfolder effect that stays unconditional: the ancestors go in on every run,
// including a restore, while the selected path itself only goes in on a real change (see
// the round-trip collapse test below).
test('a restored subfolder selection opens the branch containing it', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `sf-ancestors-${Date.now()}`)
  // Both levels: `list_subfolders` derives rows from the images (plus declared paths),
  // so an upload to the leaf alone leaves `alpha` with no row to expand.
  await uploadViaApi(request, ds.id, 'a.png', 'alpha')
  await uploadViaApi(request, ds.id, 'b.png', 'alpha/inner')

  // Deliberately no `expandedPaths`: the selection alone has to reveal the row.
  await page.addInitScript(
    (key) => {
      localStorage.setItem(
        key,
        JSON.stringify({ page: 1, sortIdx: 0, captionedFilter: null, scrollTop: 0, activeSubfolder: 'alpha/inner' }),
      )
    },
    `gallery-state-${ds.id}`,
  )

  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTitle('alpha/inner', { exact: true })).toBeVisible()
})

// Clicking a folder opens it, not only the branch above it — the half the ancestors rule
// does not cover, and the one a user notices first.
test('clicking a subfolder reveals what is filed inside it', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `sf-open-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png', 'alpha')
  await uploadViaApi(request, ds.id, 'b.png', 'alpha/inner')

  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTitle('alpha', { exact: true })).toBeVisible()
  await expect(page.getByTitle('alpha/inner', { exact: true })).toHaveCount(0)

  // The label, not the arrow: this is the selection doing the expanding.
  await page.getByTitle('alpha', { exact: true }).click()
  await expect(page.getByTitle('alpha/inner', { exact: true })).toBeVisible()

  // And collapsing the folder you are standing in has to stick — the effect fires on the
  // change of selection, not for as long as it is selected.
  await page.getByRole('button', { name: 'Collapse alpha' }).click()
  await expect(page.getByTitle('alpha/inner', { exact: true })).toHaveCount(0)
})

// …and it has to stick across a round trip too, which a dep array alone does not give
// you: an effect fires on **mount** whether or not its dep moved, and GalleryPage unmounts
// on every trip to the detail view, so the return trip used to re-add `activeSubfolder`
// and re-open the folder the user had just closed. The blob was right; the effect
// overrode it.
test('collapsing the folder you are standing in survives a round trip', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `sf-collapse-${Date.now()}`)
  // Three populated levels: `list_subfolders` derives rows from the images, and the test
  // needs a row *below* the collapsed one to watch disappear.
  await uploadViaApi(request, ds.id, 'a.png', 'alpha')
  await uploadViaApi(request, ds.id, 'b.png', 'alpha/inner')
  await uploadViaApi(request, ds.id, 'c.png', 'alpha/inner/deep')

  // Deliberately no `?subfolder=`: routed Back is `navigate(-1)`, which restores the query
  // string, and a deep link is *meant* to open the folder it names.
  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByTitle('alpha', { exact: true }).click()
  await page.getByTitle('alpha/inner', { exact: true }).click()
  await expect(page.getByTitle('alpha/inner/deep', { exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'Collapse alpha/inner' }).click()
  await expect(page.getByTitle('alpha/inner/deep', { exact: true })).toHaveCount(0)

  // The blob records the collapse — this half never broke, so assert it separately from
  // what the page does with it on the way back.
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  const saved = await page.evaluate(
    (k) => JSON.parse(localStorage.getItem(k)!) as { activeSubfolder: string; expandedPaths: string[] },
    `gallery-state-${ds.id}`,
  )
  expect(saved.activeSubfolder).toBe('alpha/inner')
  expect(saved.expandedPaths).toContain('alpha')
  expect(saved.expandedPaths).not.toContain('alpha/inner')

  await page.getByTestId('gallery-tile').first().click()
  await expect(page.getByRole('button', { name: 'Back' })).toBeVisible()
  await page.getByRole('button', { name: 'Back' }).click()

  // Both halves at once: the ancestor reopened, so the active row is reachable…
  await expect(page.getByTitle('alpha/inner', { exact: true })).toBeVisible()
  // …and the collapse the user asked for held.
  await expect(page.getByTitle('alpha/inner/deep', { exact: true })).toHaveCount(0)
})

// A deep link is an arrival, not a restore, so it opens the folder it names even though a
// mount is exactly when the round-trip rule above says not to. The `seenSubfolder` seed is
// what tells the two apart; drop its `linkedSubfolder !== undefined` clause and this fails.
test('a subfolder deep link opens the folder it names', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `sf-link-open-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png', 'alpha')
  await uploadViaApi(request, ds.id, 'b.png', 'alpha/inner')

  // Seeded closed, and already naming `alpha` — so a seed that took the blob's value would
  // see no change and leave the branch shut.
  await page.addInitScript(
    (key) => {
      localStorage.setItem(
        key,
        JSON.stringify({ page: 1, sortIdx: 0, captionedFilter: null, scrollTop: 0, activeSubfolder: 'alpha', expandedPaths: [] }),
      )
    },
    `gallery-state-${ds.id}`,
  )

  await page.goto(`/datasets/${ds.id}/gallery?subfolder=alpha`)
  await expect(page.getByTitle('alpha/inner', { exact: true })).toBeVisible()
})

// A subfolder deep link (the extraction-history panel's "N frames" row) must clear
// a lineage filter restored from the previous session, the mirror of what the
// `?source_video_id=` link does to a restored subfolder. Without it the two filters
// intersect and the panel's own link opens an empty grid.
test('subfolder deep link clears a restored lineage filter', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `lineage-link-${Date.now()}`)
  // A real video row, so the gallery's stale-id guard does not clear the filter for
  // us and let the test pass without the fix.
  const video = await uploadVideoViaApi(request, ds.id)
  await uploadViaApi(request, ds.id, 'filed.png', 'shots')

  await page.addInitScript(
    ([key, id]) => {
      localStorage.setItem(
        key,
        JSON.stringify({ page: 1, sortIdx: 0, captionedFilter: null, scrollTop: 0, frameVideoId: id }),
      )
    },
    [`gallery-state-${ds.id}`, video.id] as const,
  )

  await page.goto(`/datasets/${ds.id}/gallery?subfolder=shots`)

  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await expect(page.getByText('No images found. Upload or adjust filters.')).toHaveCount(0)
  // The control lives in the Filters panel; a cleared filter shows no chip either.
  await expect(page.getByText(/^Frames from /)).toHaveCount(0)
  const filters = await openFilters(page)
  await expect(filters.getByLabel('Filter by source video')).toHaveValue('')
})

// The other three gallery filters — the score chips, the search box and the detection
// label — used to be held in plain component state, so every trip to the detail view
// dropped them while `page` and `scrollTop`, sampled against the *filtered* list, came
// back. The three tests below cover the debounced write path, the unmount-flush path,
// and the restore-side validation, in that order.
//
// Constraint on all of them: e2e cannot give an image a non-null score (no HTTP write
// path, no torch in the e2e image), and NULL fails every comparison — so a score filter
// matches zero images here. Assert on the chip and the blob, never on grid contents.

test('a score-range chip survives a remount', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `score-restore-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')

  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  const filters = await openFilters(page)
  await filters.getByRole('button', { name: 'Score filter' }).click()
  await filters.getByPlaceholder('min', { exact: true }).fill('5')
  await filters.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByTitle('Remove filter')).toHaveCount(1)

  // Adding a chip moves no *other* persisted field — `applyScoreFilter` calls
  // `resetPage()`, a no-op on `page` when it is already 1 — so this is the assertion
  // that the write was scheduled by `scoreFilters` being in the effect's dep array.
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  const stored = await page.evaluate(
    (k) => JSON.parse(localStorage.getItem(k)!).scoreFilters,
    `gallery-state-${ds.id}`,
  )
  // **Strings**, and an empty `max`. This is what catches anyone persisting
  // `scoreFiltersParam` instead of the state array: that form is numbers, and it has
  // already collapsed the ""-vs-0 distinction `scoreChipLabel` reads by truthiness.
  expect(stored).toEqual([{ field: 'aesthetic_score', min: '5', max: '' }])

  // A reload rather than a tile click: with the filter on there is no tile to click,
  // which is also why this is the case that covers the debounced write.
  await page.reload()
  await expect(page.getByTitle('Remove filter')).toHaveCount(1)
  await expect(page.getByText('No images found. Upload or adjust filters.')).toBeVisible()
})

// The reported gesture, the unmount-flush write path, and the PM-012 guard in one
// journey: a search that survives Back *and* keeps the page it was left on. The page
// number is the second-order half — it was computed against the filtered list, so
// restoring it without the filter lands on page N of a wider one.
test('a search survives Back without resetting the page', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `search-restore-${Date.now()}`)
  // The two decoys are what make the footer discriminate: 6 images / 3 pages
  // unfiltered against 4 / 2 filtered, so a lost filter cannot read as a pass.
  for (const n of ['keep-a.png', 'keep-b.png', 'keep-c.png', 'keep-d.png', 'other-e.png', 'other-f.png']) {
    await uploadViaApi(request, ds.id, n)
  }

  await page.addInitScript(() => localStorage.setItem('gallery-page-size', '2'))
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByText('Page 1 of 3 · 6 images')).toBeVisible()

  await page.getByPlaceholder('Search filename or caption…').fill('keep')
  await expect(page.getByText('Page 1 of 2 · 4 images')).toBeVisible()

  await page.getByRole('button', { name: 'Next →' }).click()
  await expect(page.getByText('Page 2 of 2 · 4 images')).toBeVisible()

  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  const saved = await page.evaluate(
    (k) => JSON.parse(localStorage.getItem(k)!) as { page: number; search: string },
    `gallery-state-${ds.id}`,
  )
  expect(saved.page).toBe(2)
  expect(saved.search).toBe('keep')

  await page.getByTestId('gallery-tile').first().click()
  await expect(page.getByRole('button', { name: 'Back' })).toBeVisible()
  await page.getByRole('button', { name: 'Back' }).click()

  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('keep')
  await expect(page.getByText('Page 2 of 2 · 4 images')).toBeVisible()
  // The load-bearing assertion. PM-012's failure restores correctly and *then* throws
  // it away: the mount debounce fires 350 ms later, commits a `search` that disagrees
  // with the input, and resets the page — which the persist effect then writes back, so
  // the loss is permanent rather than a flicker. Seeding both halves of the pair is the
  // whole of the fix.
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('keep')
  await expect(page.getByText('Page 2 of 2 · 4 images')).toBeVisible()
})

// The blob outlives the build that wrote it, and a score entry naming a field this build
// no longer has is worse than an unknown license id: the backend `continue`s past it and
// its `except … pass` abandons the rest of the list, so the chip stays on screen applying
// nothing *and* the entries after it stop being applied while their chips stay lit.
// `sanitizeScoreFilters`' entire contract is that exactly the one good entry survives.
test('a malformed stored score filter is dropped', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `score-sanitize-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')

  await page.addInitScript(
    (key) => {
      localStorage.setItem(
        key,
        JSON.stringify({
          page: 1, sortIdx: 0, captionedFilter: null, scrollTop: 0,
          detectionLabel: 'cat',
          scoreFilters: [
            { field: 'aesthetic_score', min: '5', max: '' },   // the one keeper
            { field: 'no_such_score', min: '1', max: '' },     // field this build lacks
            { field: 'blur_score', min: 'abc', max: '' },      // bound that is not a number
            { field: 'noise_score', min: '', max: '' },        // no bound at all
            null,
            'nonsense',
          ],
        }),
      )
    },
    `gallery-state-${ds.id}`,
  )

  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTitle('Remove filter')).toHaveCount(1)
  // Same seeding rule as `search`, so the detection label rides along here rather than
  // getting a journey of its own.
  await expect(page.getByRole('button', { name: 'Remove filter: Objects: cat' })).toBeVisible()
  const filters = await openFilters(page)
  await expect(filters.getByPlaceholder('Objects: cat, dog…')).toHaveValue('cat')
})

// Persisting the three turned a cosmetic omission in `handleResetFilters` into a visible
// one: a filter it forgets stays in state, the debounced persist writes it back over the
// cleared blob 350 ms later, and Reset undoes itself on screen. The delayed half of
// this test is the one that fails in that case — and clearing only the *committed* half of
// a debounced pair fails it the same way, since the input's own timer re-commits.
test('Reset sort and filters clears all three and they stay cleared', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 8)
  const ds = await createDatasetViaApi(request, `reset-filters-${Date.now()}`)
  for (const n of ['keep-a.png', 'other-b.png']) await uploadViaApi(request, ds.id, n)

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByPlaceholder('Search filename or caption…').fill('keep')
  const filters = await openFilters(page)
  await filters.getByPlaceholder('Objects: cat, dog…').fill('cat')
  await filters.getByRole('button', { name: 'Score filter' }).click()
  await filters.getByPlaceholder('min', { exact: true }).fill('5')
  await filters.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByTitle('Remove filter')).toHaveCount(1)
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await filters.getByRole('button', { name: 'Reset sort and filters' }).click()
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('')
  await expect(filters.getByPlaceholder('Objects: cat, dog…')).toHaveValue('')
  await expect(page.getByTitle('Remove filter')).toHaveCount(0)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)

  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('')
  await expect(page.getByTitle('Remove filter')).toHaveCount(0)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  expect(
    await page.evaluate((k) => JSON.parse(localStorage.getItem(k)!), `gallery-state-${ds.id}`),
  ).toMatchObject({ search: '', detectionLabel: '', scoreFilters: [] })
})

// Switching a pane's dataset is the one gesture that changes `datasetId` under a *live*
// GalleryPage. The blob is read only in `useState` initializers, so without the
// `key={view.datasetId}` in `PageRenderer` the previous dataset's filters stayed on
// screen and the persist effect — whose dep array does include `datasetId` — wrote them
// straight into the new dataset's key, destroying what it remembered. Both halves are
// asserted: B's blob survives, and it is what the pane shows.
test('switching a pane to another dataset re-seeds its filters instead of leaking them', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 8)
  const a = await createDatasetViaApi(request, `pane-swap-a-${Date.now()}`)
  const b = await createDatasetViaApi(request, `pane-swap-b-${Date.now()}`)
  await uploadViaApi(request, a.id, 'keep-a.png')
  await uploadViaApi(request, b.id, 'other-b.png')

  // B arrives with a filter of its own, so a pass needs the restore to happen — not
  // merely the leak to be absent.
  await page.addInitScript(
    (key) => {
      localStorage.setItem(
        key,
        JSON.stringify({ page: 1, sortIdx: 0, captionedFilter: null, scrollTop: 0, search: 'other' }),
      )
    },
    `gallery-state-${b.id}`,
  )

  await page.goto(`/datasets/${a.id}/gallery`)
  await page.getByPlaceholder('Search filename or caption…').fill('keep')
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  // A second filter of a different shape — B's blob names no `scoreFilters`, so this is
  // the half that checks a filter the new dataset does *not* carry actually clears.
  const filters = await openFilters(page)
  await filters.getByRole('button', { name: 'Score filter' }).click()
  await filters.getByPlaceholder('min', { exact: true }).fill('5')
  await filters.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByTitle('Remove filter')).toHaveCount(1)
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.getByRole('button', { name: 'Enter split view' }).click()
  await page.getByRole('button', { name: 'Split horizontal (side by side)' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  const left = panes.nth(0)

  // Index 1 is the pane header's dataset select (index 0 is its page select); `.last()`
  // would pick up one of the gallery toolbar's own selects instead.
  await left.locator('select').nth(1).selectOption(b.id)

  await expect(left.getByPlaceholder('Search filename or caption…')).toHaveValue('other')
  await expect(left.getByTitle('Remove filter')).toHaveCount(0)

  // The destructive write landed one debounce window after the switch, so the blobs are
  // only trustworthy after waiting it out.
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  const blobs = await page.evaluate(
    ([ka, kb]) => [
      JSON.parse(localStorage.getItem(ka)!).search,
      JSON.parse(localStorage.getItem(kb)!).search,
    ],
    [`gallery-state-${a.id}`, `gallery-state-${b.id}`] as const,
  )
  expect(blobs).toEqual(['keep', 'other'])

  // …and A survives the round trip, which is what "not clobbered" has to mean on screen
  // rather than only in storage.
  await left.locator('select').nth(1).selectOption(a.id)
  await expect(left.getByPlaceholder('Search filename or caption…')).toHaveValue('keep')
  await expect(left.getByTitle('Remove filter')).toHaveCount(1)
})

// The × the search box gained alongside the persistence — the one-click way out of a
// filter that now survives a restart. It clears both halves of the pair synchronously,
// which is what makes the debounce stay quiet afterwards.
test('the search box × clears the query and returns to page 1', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `search-clear-${Date.now()}`)
  for (const n of ['keep-a.png', 'keep-b.png', 'keep-c.png', 'keep-d.png', 'other-e.png', 'other-f.png']) {
    await uploadViaApi(request, ds.id, n)
  }
  await page.addInitScript(() => localStorage.setItem('gallery-page-size', '2'))
  await page.goto(`/datasets/${ds.id}/gallery`)

  await page.getByPlaceholder('Search filename or caption…').fill('keep')
  await expect(page.getByText('Page 1 of 2 · 4 images')).toBeVisible()
  await page.getByRole('button', { name: 'Next →' }).click()
  await expect(page.getByText('Page 2 of 2 · 4 images')).toBeVisible()

  // Scoped to the wrapper: the detection-label input's clear button carries the same title.
  await page.locator('.search-wrap').getByTitle('Clear').click()
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('')
  await expect(page.getByText('Page 1 of 3 · 6 images')).toBeVisible()
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await expect(page.getByText('Page 1 of 3 · 6 images')).toBeVisible()
})

function encodeFilterLinkParam(label: string, spec: Record<string, unknown>): string {
  return Buffer.from(JSON.stringify({ label, spec }), 'utf-8').toString('base64url')
}

// Decision 25 Step 9: a `?filter=` link replaces the user's filters, so the gallery keeps
// them and offers "Back to my filters". Must survive a reload both before and after
// restoring, and seed both halves of each debounced pair so PM-012 does not reset `page`.
test('Back to my filters restores pre-link filters and page across reloads without PM-012 regression', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 10)
  const ds = await createDatasetViaApi(request, `back-to-filters-${Date.now()}`)
  // Include a non-matching decoy inside `alpha` so the footer changes from 5 -> 4
  // only once the 350 ms search debounce has actually committed (before clicking Next).
  for (const n of ['keep-a.png', 'keep-b.png', 'keep-c.png', 'keep-d.png', 'decoy-e.png']) {
    await uploadViaApi(request, ds.id, n, 'alpha')
  }
  const shortName = await uploadViaApi(request, ds.id, 'other-short.png')
  await uploadViaApi(request, ds.id, 'other-long.png')
  const listed: { id: string; filename: string }[] = await (
    await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '50' } })
  ).json()
  const shortId = listed.find((i) => i.filename === shortName)!.id
  await request.put(`/api/v1/captions/image/${shortId}`, {
    data: { caption_text: 'fox' },
  })

  await page.addInitScript(() => localStorage.setItem('gallery-page-size', '2'))
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByText('Page 1 of 4 · 7 images')).toBeVisible()

  await page.getByTitle('alpha', { exact: true }).click()
  await expect(page.getByText('Page 1 of 3 · 5 images')).toBeVisible()
  await page.getByPlaceholder('Search filename or caption…').fill('keep')
  await expect(page.getByText('Page 1 of 2 · 4 images')).toBeVisible()
  await page.getByRole('button', { name: 'Next →' }).click()
  await expect(page.getByText('Page 2 of 2 · 4 images')).toBeVisible()
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  // Open a Health-style `?filter=` link over the active filters.
  const link = encodeFilterLinkParam('Very short captions', { captioned: true, caption_tokens_max: 5 })
  await page.goto(`/datasets/${ds.id}/gallery?filter=${link}`)
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery$`))
  await expect(page.getByTestId('link-filter')).toContainText('Very short captions')
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toBeVisible()
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('')
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  // Immediate reload (no wait): the consume effect flushed `writeSavedState`, so both the
  // link chip and the saved pre-link filters survive.
  await page.reload()
  await expect(page.getByTestId('link-filter')).toContainText('Very short captions')
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toBeVisible()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  // Restore previous filters: search, subfolder, and page 2 come back together.
  await page.getByRole('button', { name: 'Back to my filters' }).click()
  await expect(page.getByTestId('link-filter')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toHaveCount(0)
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('keep')
  await expect(page.getByText('Page 2 of 2 · 4 images')).toBeVisible()

  // PM-012 guard: waiting out the debounce must not reset page 2 back to page 1.
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('keep')
  await expect(page.getByText('Page 2 of 2 · 4 images')).toBeVisible()

  // Reloading after restore keeps the restored filters and page, without bringing the button back.
  await page.reload()
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('keep')
  await expect(page.getByText('Page 2 of 2 · 4 images')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toHaveCount(0)
})

// Control-only links (no `link-filter` chip) and consecutive links must still return to the
// user's original filters, including `detectionLabel` (the second debounced pair) and score chips.
test('Back to my filters works for control-only and consecutive links and restores Objects and scores', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 10)
  const ds = await createDatasetViaApi(request, `back-to-filters-chain-${Date.now()}`)
  const a = await uploadViaApi(request, ds.id, 'alpha-one.png')
  await uploadViaApi(request, ds.id, 'beta-two.png')
  const listed: { id: string; filename: string }[] = await (
    await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '50' } })
  ).json()
  const aId = listed.find((i) => i.filename === a)!.id
  await request.put(`/api/v1/captions/image/${aId}`, {
    data: { caption_text: 'a captioned image' },
  })

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByPlaceholder('Search filename or caption…').fill('alpha')
  const filters = await openFilters(page)
  await filters.getByPlaceholder('Objects: cat, dog…').fill('cat')
  await filters.getByRole('button', { name: 'Score filter' }).click()
  await filters.getByPlaceholder('min', { exact: true }).fill('5')
  await filters.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByTitle('Remove filter')).toHaveCount(1)
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  // First link: control-only (`captioned: false`), so no `link-filter` chip renders.
  const firstLink = encodeFilterLinkParam('Images with no caption', { captioned: false })
  await page.goto(`/datasets/${ds.id}/gallery?filter=${firstLink}`)
  await expect(page.getByTestId('link-filter')).toHaveCount(0)
  await expect(page.getByLabel('Captions')).toHaveValue('false')
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toBeVisible()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  // Second link before restoring: must keep the user's original filters, not overwrite with link 1.
  const secondLink = encodeFilterLinkParam('Low resolution', { short_side_max: 512 })
  await page.goto(`/datasets/${ds.id}/gallery?filter=${secondLink}`)
  await expect(page.getByTestId('link-filter')).toContainText('Low resolution')
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toBeVisible()

  await page.getByRole('button', { name: 'Back to my filters' }).click()
  await expect(page.getByTestId('link-filter')).toHaveCount(0)
  await expect(page.getByLabel('Captions')).toHaveValue('')
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('alpha')
  await expect(page.getByRole('button', { name: 'Remove filter: Objects: cat' })).toBeVisible()
  await expect(page.getByTitle('Remove filter')).toHaveCount(1)

  // Wait out debounce and reload immediately: both debounced inputs and score chip must hold.
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  await page.reload()
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('alpha')
  await expect(page.getByRole('button', { name: 'Remove filter: Objects: cat' })).toBeVisible()
  await expect(page.getByTitle('Remove filter')).toHaveCount(1)
  const restoredPanel = await openFilters(page)
  await expect(restoredPanel.getByPlaceholder('Objects: cat, dog…')).toHaveValue('cat')
})

// No spurious button when arriving from an unfiltered gallery, and × discards saved filters.
test('Back to my filters stays hidden when unfiltered and can be dismissed', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `back-to-filters-dismiss-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'only.png')

  const link = encodeFilterLinkParam('Low resolution', { short_side_max: 512 })
  await page.goto(`/datasets/${ds.id}/gallery?filter=${link}`)
  await expect(page.getByTestId('link-filter')).toContainText('Low resolution')
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toHaveCount(0)

  // Now set a filter, apply a link over it, and dismiss the saved filters.
  await page.getByRole('button', { name: 'Remove filter: Low resolution' }).click()
  await page.getByPlaceholder('Search filename or caption…').fill('only')
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${link}`)
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toBeVisible()
  await page.getByRole('button', { name: 'Dismiss saved filters' }).click()
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toHaveCount(0)

  // Immediate reload: dismissal wrote through `writeSavedState`, so it stays gone.
  await page.reload()
  await expect(page.getByRole('button', { name: 'Back to my filters' })).toHaveCount(0)
})

// Opening consecutive links from an unfiltered gallery — whether chip-based or control-only
// (like `{ captioned: false }`, which renders no chip) — must never treat the first link's
// filters as the user's own.
test('consecutive links from an unfiltered gallery offer no Back button', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const ds = await createDatasetViaApi(request, `back-unfiltered-chain-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'one.png')

  const lowRes = encodeFilterLinkParam('Low resolution', { short_side_max: 512 })
  const shortCap = encodeFilterLinkParam('Short captions', { caption_tokens_max: 5 })
  const uncaptioned = encodeFilterLinkParam('Uncaptioned', { captioned: false })

  await page.goto(`/datasets/${ds.id}/gallery?filter=${lowRes}`)
  await expect(page.getByTestId('link-filter')).toContainText('Low resolution')
  await expect(page.getByTestId('restore-previous-filters')).toHaveCount(0)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${shortCap}`)
  await expect(page.getByTestId('link-filter')).toContainText('Short captions')
  await expect(page.getByTestId('restore-previous-filters')).toHaveCount(0)

  // Control-only link (no chip) followed by another link must stay silent too.
  await page.goto(`/datasets/${ds.id}/gallery?filter=${uncaptioned}`)
  await expect(page.getByTestId('link-filter')).toHaveCount(0)
  await expect(page.getByLabel('Captions')).toHaveValue('false')
  await expect(page.getByTestId('restore-previous-filters')).toHaveCount(0)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${lowRes}`)
  await expect(page.getByTestId('link-filter')).toContainText('Low resolution')
  await expect(page.getByTestId('restore-previous-filters')).toHaveCount(0)
})

// Clearing everything a link set returns ownership of the view to the user, so new filters
// built afterwards replace any older saved snapshot on the next link.
test('clearing a link and setting new filters replaces the saved filters on the next link', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 10)
  const ds = await createDatasetViaApi(request, `back-replace-save-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'one.png')

  const lowRes = encodeFilterLinkParam('Low resolution', { short_side_max: 512 })
  const shortCap = encodeFilterLinkParam('Short captions', { caption_tokens_max: 5 })

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByPlaceholder('Search filename or caption…').fill('oldquery')
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${lowRes}`)
  await expect(page.getByTestId('link-filter')).toBeVisible()
  await page.getByRole('button', { name: 'Clear all filters' }).click()
  await page.getByPlaceholder('Search filename or caption…').fill('newquery')
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${shortCap}`)
  await expect(page.getByTestId('link-filter')).toContainText('Short captions')
  await page.getByTestId('restore-previous-filters').click()
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('newquery')
})

// If the user clears a link and leaves no filters active before opening the next link,
// the older saved snapshot is kept so nothing is lost.
test('clearing a link with no new filters keeps the older saved filters', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 10)
  const ds = await createDatasetViaApi(request, `back-keep-save-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'one.png')

  const lowRes = encodeFilterLinkParam('Low resolution', { short_side_max: 512 })
  const shortCap = encodeFilterLinkParam('Short captions', { caption_tokens_max: 5 })

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByPlaceholder('Search filename or caption…').fill('oldquery')
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${lowRes}`)
  await expect(page.getByTestId('link-filter')).toBeVisible()
  await page.getByRole('button', { name: 'Clear all filters' }).click()
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${shortCap}`)
  await expect(page.getByTestId('link-filter')).toContainText('Short captions')
  await page.getByTestId('restore-previous-filters').click()
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('oldquery')
})

// Narrowing a link's view (adding filters while the link is still active) does not turn
// it into the user's own view — a second link still keeps the original saved filters.
test('narrowing a link keeps the original saved filters across a second link', async ({ page, request }) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 10)
  const ds = await createDatasetViaApi(request, `back-narrow-guard-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'one.png')

  const lowRes = encodeFilterLinkParam('Low resolution', { short_side_max: 512 })
  const shortCap = encodeFilterLinkParam('Short captions', { caption_tokens_max: 5 })

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByPlaceholder('Search filename or caption…').fill('original')
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${lowRes}`)
  await expect(page.getByTestId('link-filter')).toBeVisible()
  await page.getByPlaceholder('Search filename or caption…').fill('narrowed')
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${shortCap}`)
  await expect(page.getByTestId('link-filter')).toContainText('Short captions')
  await page.getByTestId('restore-previous-filters').click()
  await expect(page.getByPlaceholder('Search filename or caption…')).toHaveValue('original')
})

// Restoring a saved Custom order view after reloading must not trigger the custom-order
// initializer against the outgoing link's images still sitting in `imagesRef`.
test('Back to my filters into Custom order writes no sort_order to the link images', async ({ page, request }) => {
  test.setTimeout(60_000)
  const ds = await createDatasetViaApi(request, `back-custom-order-${Date.now()}`)
  for (const n of ['a1.png', 'a2.png']) await uploadViaApi(request, ds.id, n, 'alpha')
  const rootName = await uploadViaApi(request, ds.id, 'root.png')
  const list = async () =>
    (await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '50' } })).json()) as
      { id: string; filename: string; sort_order: number | null }[]
  const root = async () => (await list()).find((i) => i.filename === rootName)!
  await request.put(`/api/v1/captions/image/${(await root()).id}`, { data: { caption_text: 'fox' } })

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByTitle('alpha', { exact: true }).click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await page.getByLabel('Sort').selectOption({ label: 'Custom order' })
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${encodeFilterLinkParam('Captioned', { captioned: true })}`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await page.getByLabel('Sort').selectOption({ label: 'Name A-Z' })
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  // Reload clears the cached folder query so the link's list stays on screen until the
  // restored folder's fetch lands.
  await page.reload()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await page.getByTestId('restore-previous-filters').click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  expect((await root()).sort_order).toBeNull()
})

// Moving the saved subfolder to another dataset drops it from `previousFilters` (and
// hides the button when that folder was the only saved filter).
test('moving the saved subfolder to another dataset drops it from Back to my filters', async ({ page, request }) => {
  test.setTimeout(60_000)
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `back-move-ds-${stamp}`)
  await createDatasetViaApi(request, `back-move-target-${stamp}`)
  await uploadViaApi(request, ds.id, 'a1.png', 'alpha')
  await uploadViaApi(request, ds.id, 'root.png')

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByTitle('alpha', { exact: true }).click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)

  const lowRes = encodeFilterLinkParam('Low resolution', { short_side_max: 512 })
  await page.goto(`/datasets/${ds.id}/gallery?filter=${lowRes}`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)

  await page.getByTitle('alpha', { exact: true }).click({ button: 'right' })
  await page.getByText('Move to another dataset…').click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: `back-move-target-${stamp}` }).click()
  await dialog.getByRole('button', { name: /^Move/ }).click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await expect(page.getByTestId('restore-previous-filters')).toHaveCount(0)
})

// Finding 34: React 19 detaches refs before `useEffect` cleanups run, so reading
// `scrollRef.current?.scrollTop` on unmount always saved 0. Navigating immediately
// (without waiting out the debounce timer) must persist and restore non-zero scrollTop.
test('gallery restores non-zero scroll position after immediate navigation to detail view and Back', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const ds = await createDatasetViaApi(request, `scroll-restore-${Date.now()}`)
  for (let i = 0; i < 24; i++) {
    await uploadViaApi(request, ds.id, `img-${String(i).padStart(2, '0')}.png`)
  }

  await page.setViewportSize({ width: 1280, height: 500 })
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(24)

  const scroller = page.getByTestId('gallery-grid').locator('..')
  const scrolledTop = await scroller.evaluate(
    (el) =>
      new Promise<number>((resolve) => {
        el.scrollTop = el.scrollHeight
        requestAnimationFrame(() => requestAnimationFrame(() => resolve(el.scrollTop)))
      }),
  )
  expect(scrolledTop).toBeGreaterThan(150)

  // Click the last tile (already visible at the bottom of the scrolled container)
  // immediately without waiting out PERSIST_DEBOUNCE_MS so only the unmount cleanup saves it.
  await page.getByTestId('gallery-tile').last().click()
  await expect(page.getByRole('button', { name: 'Back' })).toBeVisible()

  const persistedScrollTop = await page.evaluate(
    (k) => (JSON.parse(localStorage.getItem(k)!) as { scrollTop: number }).scrollTop,
    `gallery-state-${ds.id}`,
  )
  expect(persistedScrollTop).toBeGreaterThan(100)

  await page.getByRole('button', { name: 'Back' }).click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(24)
  await expect
    .poll(() => scroller.evaluate((el) => el.scrollTop), { timeout: 10_000 })
    .toBeGreaterThan(100)
})

import { test, expect } from '@playwright/test'
import { createDatasetViaApi, expandFinding, texturedPng, uploadViaApi } from './helpers'
import { GALLERY_DEFAULT_CAPTION_KEY } from '../src/constants/storage'

// The Health page (M12 phase 1): open the report, dismiss a finding with a reason,
// see it move to Dismissed and into the notes, then open another finding's images.
test('health report: dismiss a finding and open another one\'s images', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-health-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'h1.png')
  await uploadViaApi(request, ds.id, 'h2.png')

  await page.goto(`/datasets/${ds.id}/health`)
  await expect(page.getByRole('heading', { name: 'Health', exact: true })).toBeVisible()

  // Fresh uploads have no captions, and no goal is set.
  const uncaptioned = page.getByTestId('finding-uncaptioned')
  await expect(uncaptioned).toBeVisible()
  await expect(uncaptioned).toContainText('2 of 2 images')
  await expect(page.getByTestId('finding-no_goal')).toBeVisible()

  // Its accessible name carries the finding's title, so a screen reader can tell rows apart.
  await uncaptioned.getByRole('button', { name: 'Dismiss: Images with no caption' }).click()
  const dialog = page.getByRole('dialog', { name: /Dismiss/ })
  await dialog.getByLabel('Reason').fill('captions come from the next run')
  await dialog.getByRole('button', { name: 'Dismiss', exact: true }).click()
  await expect(dialog).toHaveCount(0)

  await expect(page.getByTestId('finding-uncaptioned')).toHaveCount(0)
  const dismissed = page.getByTestId('dismissed')
  await dismissed.getByRole('button', { name: /^Dismissed/ }).click()
  await expect(dismissed).toContainText('captions come from the next run')
  // The dismissal is a preference note.
  const preferences = page.getByRole('region', { name: 'Preferences' })
  await expect(preferences.getByTestId('note-item')).toContainText('captions come from the next run')

  // Another finding's images, in the modal. The uploads are 16 px, under the default target.
  const lowRes = page.getByTestId('finding-low_resolution')
  await lowRes.getByRole('button', { name: 'Show images' }).click()
  const modalTitle = page.getByRole('heading', { level: 3, name: /below the target resolution/ })
  await expect(modalTitle).toBeVisible()
  // The modal's own count line, under its title (the row above says "2 of 2 images").
  await expect(modalTitle.locator('xpath=..')).toContainText('2 images')
  await expect(page.locator('img[src*="/thumbnail"]')).toHaveCount(2)

  // Restoring the dismissal brings the finding back.
  await page.keyboard.press('Escape')
  await dismissed.getByRole('button', { name: 'Restore' }).click()
  await expect(page.getByTestId('finding-uncaptioned')).toBeVisible()
})

// The page's layout (review pass step 5): a tile filters the findings to one severity
// and back, the goal is edited in place, and the notes rail switches scope by its tabs.
test('tiles filter by severity, the goal edits in place, the notes tabs switch scope', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-health-layout-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'l1.png')
  await page.goto(`/datasets/${ds.id}/health`)

  // An uncaptioned upload is a warning; no goal is info.
  await expect(page.getByTestId('finding-uncaptioned')).toBeVisible()
  await expect(page.getByTestId('finding-no_goal')).toBeVisible()
  const warnings = page.getByRole('button', { name: /^Warnings/ })
  await warnings.click()
  await expect(warnings).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByTestId('finding-uncaptioned')).toBeVisible()
  await expect(page.getByTestId('finding-no_goal')).toHaveCount(0)
  // Picking the active tile again goes back to All.
  await warnings.click()
  await expect(page.getByRole('button', { name: /^All findings/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByTestId('finding-no_goal')).toBeVisible()

  // The goal, in place: a bad target refuses, a good goal clears "No goal set".
  const goal = page.getByTestId('goal-card')
  await goal.getByRole('button', { name: 'Edit goal' }).click()
  await goal.getByLabel('Goal').fill('SDXL style LoRA of foxes')
  await goal.getByLabel('Target').fill('10')
  await expect(goal.getByTestId('target-invalid')).toBeVisible()
  await expect(goal.getByRole('button', { name: 'Save' })).toBeDisabled()
  await goal.getByLabel('Target').fill('')
  await goal.getByRole('button', { name: 'Save' }).click()
  await expect(goal.getByTestId('goal-text')).toContainText('SDXL style LoRA of foxes')
  await expect(page.getByTestId('finding-no_goal')).toHaveCount(0)
  await page.reload()
  await expect(page.getByTestId('goal-text')).toContainText('SDXL style LoRA of foxes')

  // The rail shows one scope at a time.
  const rail = page.getByRole('complementary', { name: 'Notes' })
  await expect(rail.getByRole('region', { name: 'Preferences' })).toBeVisible()
  await rail.getByRole('tab', { name: 'About me' }).click()
  await expect(rail.getByRole('region', { name: 'About me' })).toBeVisible()
  await expect(rail.getByRole('region', { name: 'Preferences' })).toHaveCount(0)
})

// The Health sidebar entry and the badge's source: a report built for a dataset
// stores its counts, and the Datasets card shows the worst level.
test('a built report puts a health badge on the dataset card', async ({ page, request }) => {
  const name = `e2e-health-badge-${Date.now()}`
  const ds = await createDatasetViaApi(request, name)
  await uploadViaApi(request, ds.id, 'b.png')
  // Building the report (here through the API) writes the card's summary.
  const report = await (await request.get(`/api/v1/datasets/${ds.id}/health`)).json()
  expect(report.summary.warn).toBeGreaterThan(0)

  await page.goto('/datasets')
  const card = page.getByTestId(`dataset-card-${ds.id}`)
  await expect(card.getByTestId('health-badge')).toContainText('warning')
})

// The `?filter=` deep link (M12 phase 1c): a finding opens its images in the
// gallery. Its caption-token filter has no toolbar control, so it lands as a chip.
// One short and one long caption make the link discriminate: a gallery that dropped
// the filter would show both tiles.
test('Open in gallery applies the finding as a chip, once, and strips the link', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-health-link-${Date.now()}`)
  const short = await uploadViaApi(request, ds.id, 'short.png')
  const long = await uploadViaApi(request, ds.id, 'long.png')
  const listed = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
  const idOf = (name: string) => listed.find((i: { filename: string }) => i.filename === name).id
  await request.put(`/api/v1/captions/image/${idOf(short)}`, { data: { caption_text: 'fox' } })
  await request.put(`/api/v1/captions/image/${idOf(long)}`, {
    data: { caption_text: 'a red fox standing in deep snow beside a frozen river at dusk' },
  })

  await page.goto(`/datasets/${ds.id}/health`)
  const shortRow = page.getByTestId('finding-short_captions')
  await expect(shortRow).toContainText('1 of 2 images')
  await expandFinding(shortRow)
  await shortRow.getByRole('button', { name: 'Open in gallery: Very short captions' }).click()

  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery$`))
  await expect(page.getByTestId('link-filter')).toContainText('Very short captions')
  await expect(page.locator('img[src*="/thumbnail"]')).toHaveCount(1)

  // Removing the chip shows the rest, and a reload does not bring the link back.
  // The remembered state is written on a debounce and a reload runs no unmount
  // flush, so wait until the blob no longer holds the chip before reloading.
  await page.getByRole('button', { name: 'Remove filter: Very short captions' }).click()
  await expect(page.locator('img[src*="/thumbnail"]')).toHaveCount(2)
  await expect.poll(() => page.evaluate((key) => {
    const raw = localStorage.getItem(key)
    return raw === null ? 'unwritten' : JSON.stringify(JSON.parse(raw).linkFilter ?? null)
  }, `gallery-state-${ds.id}`)).toBe('null')
  await page.reload()
  await expect(page.getByTestId('link-filter')).toHaveCount(0)
  await expect(page.locator('img[src*="/thumbnail"]')).toHaveCount(2)
})

// A link that fails validation is ignored whole, and still stripped.
test('a malformed ?filter= link changes nothing', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-health-badlink-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'x.png')
  await page.goto(`/datasets/${ds.id}/gallery?filter=not-a-link`)
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery$`))
  await expect(page.getByTestId('link-filter')).toHaveCount(0)
  await expect(page.locator('img[src*="/thumbnail"]')).toHaveCount(1)
})

// A finding's "any caption" survives a round trip to the detail view even when the
// Settings default caption filter says otherwise: a remembered "all" used to be
// stored as "never chosen", so the default replaced it on the way back and a
// captioned image dropped out of the finding's grid.
test('a link keeps its images across the detail view round trip', async ({ page, request }) => {
  await page.addInitScript((key) => localStorage.setItem(key, 'uncaptioned'), GALLERY_DEFAULT_CAPTION_KEY)
  const ds = await createDatasetViaApi(request, `e2e-health-trip-${Date.now()}`)
  const a = await uploadViaApi(request, ds.id, 'a.png')
  await uploadViaApi(request, ds.id, 'b.png')
  const listed = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
  const aId = listed.find((i: { filename: string }) => i.filename === a).id
  await request.put(`/api/v1/captions/image/${aId}`, { data: { caption_text: 'a captioned image of a fox' } })

  // Both uploads are 16 px, under the default target, captioned or not.
  await page.goto(`/datasets/${ds.id}/health`)
  const lowRes = page.getByTestId('finding-low_resolution')
  await expandFinding(lowRes)
  await lowRes.getByRole('button', { name: /^Open in gallery: Images below the target resolution/ }).click()
  await expect(page.getByTestId('link-filter')).toContainText('below the target resolution')
  await expect(page.locator('img[src*="/thumbnail"]')).toHaveCount(2)

  await page.locator('img[src*="/thumbnail"]').first().click()
  await expect(page).toHaveURL(/\/image\//)
  await page.goBack()
  await expect(page.getByTestId('link-filter')).toContainText('below the target resolution')
  await expect(page.locator('img[src*="/thumbnail"]')).toHaveCount(2)
})

// A link whose keys a toolbar control can show lands in that control, with no chip.
test('a link the caption select can hold sets the select and shows no chip', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-health-ctl-${Date.now()}`)
  const a = await uploadViaApi(request, ds.id, 'a.png')
  await uploadViaApi(request, ds.id, 'b.png')
  const listed = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
  const aId = listed.find((i: { filename: string }) => i.filename === a).id
  await request.put(`/api/v1/captions/image/${aId}`, { data: { caption_text: 'a captioned image of a fox' } })

  await page.goto(`/datasets/${ds.id}/health`)
  const uncaptioned = page.getByTestId('finding-uncaptioned')
  await expandFinding(uncaptioned)
  await uncaptioned.getByRole('button', { name: 'Open in gallery: Images with no caption' }).click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery$`))
  await expect(page.getByTestId('link-filter')).toHaveCount(0)
  await expect(page.locator('img[src*="/thumbnail"]')).toHaveCount(1)
})

// The `?filter=` keys that land in controls rather than the chip: a subfolder and a
// label id list (written to the controls, not the chip), as the analyst chat builds them.
function filterLinkValue(label: string, spec: Record<string, unknown>): string {
  return Buffer.from(JSON.stringify({ label, spec }), 'utf-8').toString('base64url')
}

test('subfolder and label links narrow the grid; a bad label_filter is refused', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-health-ctl2-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'root.png')
  await uploadViaApi(request, ds.id, 'in-a.png', 'sub-a')
  await uploadViaApi(request, ds.id, 'in-b.png', 'sub-b')
  const mk = await request.post('/api/v1/labels/', { data: { name: `lbl-${Date.now()}` } })
  expect(mk.status(), await mk.text()).toBe(201)
  const label = await mk.json()
  const listed = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id, subfolder: 'sub-b' } })).json()
  const bId = listed[0].id
  const as = await request.post('/api/v1/labels/assign', { data: { image_ids: [bId], add: [label.id] } })
  expect(as.status(), await as.text()).toBe(200)
  const tiles = page.getByTestId('gallery-tile')

  await page.goto(`/datasets/${ds.id}/gallery?filter=${filterLinkValue('Subfolder A', { subfolder: 'sub-a' })}`)
  await expect(tiles).toHaveCount(1)
  await expect(page.getByTestId('link-filter')).toHaveCount(0)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${filterLinkValue('Labelled', { label_filter: JSON.stringify([label.id]) })}`)
  await expect(tiles).toHaveCount(1)
  await expect(page.getByTestId('link-filter')).toHaveCount(0)

  await page.goto(`/datasets/${ds.id}/gallery?filter=${filterLinkValue('Bad', { label_filter: 'not json' })}`)
  await expect(page.getByText("That link's filter could not be applied")).toBeVisible()

  // A link whose labels were all deleted since must not open every image: refused when
  // the labels are already known, or said so when they load after it applied.
  const del = await request.delete(`/api/v1/labels/${label.id}`)
  expect(del.ok(), await del.text()).toBeTruthy()
  await page.goto(`/datasets/${ds.id}/gallery?filter=${filterLinkValue('Labelled', { label_filter: JSON.stringify([label.id]) })}`)
  await expect(page.getByText(/could not be applied|labels this filter named have been deleted/)).toBeVisible()
})

// Decision 25 Step 15: changing blur_threshold marks Health out of date without changing
// stored flags; one confirmed click in ReflagModal updates them from stored scores, and
// a snapshot-backed re-flag loads cleanly on Versions with the Pre-reflag badge.
test('changing blur threshold marks Health out of date and Re-flag flips stored flags', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-health-reflag-${Date.now()}`)
  const upload = await request.post('/api/v1/images/upload', {
    params: { dataset_id: ds.id, subfolder: '' },
    multipart: {
      files: { name: 'textured.png', mimeType: 'image/png', buffer: texturedPng() },
    },
  })
  expect(upload.status(), await upload.text()).toBe(201)

  // Save original threshold settings so we restore them cleanly after the test.
  const origThresholds = await (await request.get('/api/v1/settings/thresholds')).json()
  try {
    // Score technical (GPU-free, OpenCV) at a high blur threshold so the textured image
    // starts flagged blurry, then read its real non-zero blur_score.
    await request.patch('/api/v1/settings/thresholds', {
      data: { blur_threshold: 50000.0, versioning_mode: 'auto' },
    })
    const scoreResp = await request.post('/api/v1/quality/score', {
      data: { dataset_id: ds.id, run_aesthetic: false, run_technical: true },
    })
    expect(scoreResp.status(), await scoreResp.text()).toBe(200)
    const { job_id: scoreJobId } = await scoreResp.json()
    await expect.poll(async () => {
      const jobs = await (await request.get(`/api/v1/jobs/?dataset_id=${ds.id}`)).json()
      return jobs.find((j: { id: string }) => j.id === scoreJobId)?.status
    }, { timeout: 15_000 }).toBe('completed')

    const listed = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
    const blurScore = Number(listed[0].blur_score)
    expect(blurScore).toBeGreaterThan(1)
    const lowThreshold = Math.max(1, Math.floor(blurScore / 2))
    const highThreshold = Math.ceil(blurScore * 2)

    await page.goto(`/datasets/${ds.id}/health`)
    const blurryCard = page.getByTestId('finding-blurry')
    await expect(blurryCard).toBeVisible()
    await expect(page.getByTestId('outdated-flags-banner')).toHaveCount(0)

    // Lower blur_threshold below the image's score so re-flagging flips is_blurry 1 -> 0.
    await request.patch('/api/v1/settings/thresholds', { data: { blur_threshold: lowThreshold } })
    await page.reload()

    const banner = page.getByTestId('outdated-flags-banner')
    await expect(banner).toBeVisible()
    await expect(banner).toContainText('Blur:')
    await expect(banner).toContainText(`50000 → ${lowThreshold}`)
    await expect(banner).toContainText('1 → 0 flagged')
    await expect(blurryCard).toContainText('Out of date')

    // Keep "Take a snapshot first" ticked (default) and confirm re-flag.
    await blurryCard.getByRole('button', { name: 'Re-flag: Blurry images' }).click()
    const modal = page.getByRole('dialog', { name: 'Re-flag from stored scores' })
    await expect(modal).toBeVisible()
    await expect(modal).toContainText(`50000 → ${lowThreshold}`)
    const snapToggle = modal.getByRole('checkbox', { name: /Take a snapshot first/ })
    await expect(snapToggle).toBeChecked()
    await modal.getByRole('button', { name: 'Re-flag now' }).click()
    await expect(modal).toHaveCount(0)

    await expect(page.getByText('1 image changed flags')).toBeVisible()
    await expect(page.getByTestId('outdated-flags-banner')).toHaveCount(0)
    await expect(blurryCard).toHaveCount(0)

    // Versions page loads cleanly after a pre-reflag snapshot and shows the Pre-reflag badge.
    await page.goto(`/datasets/${ds.id}/versions`)
    await expect(page.getByText('Pre-reflag')).toBeVisible()

    // Raise threshold back above blur_score (0 -> 1) and opt out of taking a snapshot.
    await request.patch('/api/v1/settings/thresholds', { data: { blur_threshold: highThreshold } })
    await page.goto(`/datasets/${ds.id}/health`)
    await expect(page.getByTestId('outdated-flags-banner')).toBeVisible()
    await page.getByRole('button', { name: 'Re-flag from stored scores…' }).click()
    const modal2 = page.getByRole('dialog', { name: 'Re-flag from stored scores' })
    const snapToggle2 = modal2.getByRole('checkbox', { name: /Take a snapshot first/ })
    await snapToggle2.uncheck()
    await expect(snapToggle2).not.toBeChecked()
    await modal2.getByRole('button', { name: 'Re-flag now' }).click()
    await expect(modal2).toHaveCount(0)

    await expect(page.getByTestId('outdated-flags-banner')).toHaveCount(0)
    await expect(page.getByTestId('finding-blurry')).toBeVisible()
    const versionsAfter = await (await request.get(`/api/v1/datasets/${ds.id}/versions`)).json()
    expect(versionsAfter).toHaveLength(1)
  } finally {
    await request.patch('/api/v1/settings/thresholds', {
      data: {
        blur_threshold: origThresholds.blur_threshold,
        versioning_mode: origThresholds.versioning_mode,
      },
    })
  }
})

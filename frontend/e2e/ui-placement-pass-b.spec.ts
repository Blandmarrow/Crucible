import { test, expect, type APIRequestContext } from '@playwright/test'
import { execFileSync } from 'child_process'
import { createDatasetViaApi, e2eDbPath, expandFinding, uploadViaApi } from './helpers'

// M13 UI Placement Pass B: Curation Surfaces (Gallery, ImageDetail, Health 3-Tab Scaling, Analyst Polish)
// + Regression coverage for Pass B Review Findings 1–10.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

function encodeLink(spec: Record<string, unknown>, label = 'Quota set'): string {
  return Buffer.from(JSON.stringify({ label, spec }), 'utf-8').toString('base64url')
}

function runPy(db: string, code: string, payload: unknown) {
  const python = process.platform === 'win32' ? 'python' : 'python3'
  execFileSync(python, ['-I', '-c', code, db, JSON.stringify(payload)])
}

async function seedStructuredDataset(request: APIRequestContext, prefix: string) {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const ds = await createDatasetViaApi(request, `e2e-pass-b-${prefix}-${stamp}`)
  for (const name of ['a1.png', 'a2.png', 'b1.png', 'b2.png']) {
    await uploadViaApi(request, ds.id, name)
  }
  const imgs: { id: string; filename: string }[] = await (
    await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '20' } })
  ).json()

  const axSubject = await (
    await request.post(`/api/v1/datasets/${ds.id}/attributes/axes`, {
      data: {
        key: 'subject',
        display_name: 'Subject',
        kind: 'single',
        sort_order: 0,
        rubric: 'Scenery vs character',
        allowed_values: [
          { key: 'scenery', label: 'Scenery' },
          { key: 'character', label: 'Character' },
        ],
      },
    })
  ).json()

  const axAngle = await (
    await request.post(`/api/v1/datasets/${ds.id}/attributes/axes`, {
      data: {
        key: 'camera',
        display_name: 'Camera',
        kind: 'multi',
        sort_order: 1,
        rubric: 'Camera framing',
        allowed_values: [
          { key: 'front', label: 'Front' },
          { key: 'side', label: 'Side' },
        ],
      },
    })
  ).json()

  const byName = Object.fromEntries(imgs.map((i) => [i.filename, i.id]))
  await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
    data: { image_ids: [byName['a1.png'], byName['a2.png']], axis_id: axSubject.id, set_values: ['scenery'] },
  })
  await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
    data: { image_ids: [byName['b1.png'], byName['b2.png']], axis_id: axSubject.id, set_values: ['character'] },
  })
  await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
    data: { image_ids: [byName['a1.png'], byName['b1.png']], axis_id: axAngle.id, set_values: ['front'] },
  })
  await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
    data: { image_ids: [byName['a2.png'], byName['b2.png']], axis_id: axAngle.id, set_values: ['side'] },
  })

  return { ds, imgs, byName, axSubject, axAngle }
}

async function createVisionProvider(request: APIRequestContext, name: string): Promise<string> {
  const res = await request.post('/api/v1/providers/', {
    data: {
      name,
      base_url: `${LLM}/v1`,
      default_model: 'fake-vision',
      send_images: true,
    },
  })
  expect(res.status(), await res.text()).toBeLessThan(300)
  const providerId: string = (await res.json()).id
  const probe = await request.post(`/api/v1/providers/${providerId}/probe-vision`, {
    data: { model: 'fake-vision' },
  })
  expect(probe.status(), await probe.text()).toBeLessThan(300)
  return providerId
}

test('Gallery: zero-push emerald Set Pill + Popover, removable attr/stale chips, card tags, CLIP est. & 5-Primitive Legend', async ({
  page,
  request,
}) => {
  // 1. 0-axis silence check on a fresh dataset
  const emptyDs = await createDatasetViaApi(request, `e2e-pass-b-zero-${Date.now()}`)
  await uploadViaApi(request, emptyDs.id, 'plain.png')
  await page.goto(`/datasets/${emptyDs.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await expect(page.getByTestId('gallery-attributes-filter-trigger')).toHaveCount(0)
  await expect(page.getByTestId('gallery-attr-stale-chip')).toHaveCount(0)
  await expect(page.getByTestId('card-attr-tags')).toHaveCount(0)
  await expect(page.getByTestId('card-attr-stale-dot')).toHaveCount(0)

  // 2. Structured dataset with a stale image & quota set
  const { ds, byName, axSubject } = await seedStructuredDataset(request, 'gallery')

  // Mark a1.png pixel-stale and a2.png model rubric-stale directly in the throwaway DB
  runPy(
    e2eDbPath(ds.folder_path),
    `import json, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
p = json.loads(sys.argv[2])
c.execute("UPDATE images SET pixel_tag = 'edited-a1' WHERE id = ?", (p['a1'],))
c.execute(
    "UPDATE image_attributes SET source = 'model', model = 'fake-vlm', confidence = 0.88, rubric_hash = 'old-rubric' WHERE image_id = ? AND axis_id = ?",
    (p['a2'], p['ax_subject']),
)
c.commit()`,
    { a1: byName['a1.png'], a2: byName['a2.png'], ax_subject: axSubject.id },
  )

  const solved = await (
    await request.post(`/api/v1/datasets/${ds.id}/attributes/quota-solve`, {
      data: { target_total: 2 },
    })
  ).json()

  // Visit Gallery normally first and record grid top Y for zero-vertical-push check
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)
  const baselineTop = (await page.getByTestId('gallery-tile').first().boundingBox())!.y

  // 1-line .attr-tag visible on cards & .on-media stale dot on stale cards
  await expect(page.getByTestId('card-attr-tags')).toHaveCount(4)
  await expect(page.getByTestId('card-attr-stale-dot')).toHaveCount(2)

  // Conditional amber Stale (2) toggle chip filters to 2 stale images and toggles back off
  const staleChip = page.getByTestId('gallery-attr-stale-chip')
  await expect(staleChip).toBeVisible()
  await expect(staleChip).toContainText('Stale (2)')
  await staleChip.click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await staleChip.click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)

  // Removable attribute filter chip from AttributesFilterPopover
  await page.getByTestId('gallery-attributes-filter-trigger').click()
  await page.getByTestId('attr-filter-subject-scenery').click()
  await page.keyboard.press('Escape')
  const attrChip = page.getByTestId('attr-filter-chip-subject')
  await expect(attrChip).toBeVisible()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await attrChip.locator('button').click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)

  // 5-Primitive Organization Legend inside Gallery ? PageGuide
  await page.getByRole('button', { name: 'About Gallery' }).click()
  const legend = page.getByTestId('page-guide-legend')
  await expect(legend).toBeVisible()
  for (const primitive of ['Subfolders', 'Labels', 'Structured Attributes', 'Content Groups (CLIP est.)', 'Image Sets']) {
    await expect(legend).toContainText(primitive)
  }
  await page.keyboard.press('Escape')

  // Inline emerald Set Pill has zero vertical grid shift vs baseline (within 4px tolerance)
  const spec = { image_set: solved.set_id, image_set_part: 'keep' }
  await page.goto(`/datasets/${ds.id}/gallery?filter=${encodeLink(spec)}`)
  await expect(page.getByTestId('link-filter')).toHaveAttribute('data-set', 'true')
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  const setTop = (await page.getByTestId('gallery-tile').first().boundingBox())!.y
  expect(Math.abs(setTop - baselineTop)).toBeLessThanOrEqual(4)

  // Set Scope Popover switches Keep -> Runner-ups and exits cleanly
  await page.getByTestId('link-filter').locator('.gallery-set-pill-trigger').click()
  const pop = page.getByTestId('image-set-popover')
  await expect(pop).toBeVisible()
  await expect(pop.getByTestId('image-set-part-keep')).toContainText('Keep (2)')
  await expect(pop.getByTestId('image-set-part-runner_up')).toContainText('Runner-ups (2)')
  await pop.getByTestId('image-set-part-runner_up').click()
  await expect(page.getByTestId('link-filter')).toContainText('Runner-ups (2)')
  await pop.getByTestId('image-set-exit-btn').click()
  await expect(page.getByTestId('link-filter')).toHaveCount(0)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)

  // Right-click ContextMenu on ImageCard -> Open beside opens split view
  await page.getByTestId('gallery-tile').first().click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Open beside' }).click()
  await expect(page.getByTestId('pane-leaf')).toHaveCount(2)
  await page.getByTitle('Exit split view').click()

  // Settings -> Gallery toggle hides .attr-tag on cards
  await page.goto('/settings?tab=gallery')
  await page.getByTestId('toggle-gallery-card-attributes').locator('input').uncheck()
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)
  await expect(page.getByTestId('card-attr-tags')).toHaveCount(0)
  // Restore toggle for subsequent tests
  await page.goto('/settings?tab=gallery')
  await page.getByTestId('toggle-gallery-card-attributes').locator('input').check()
})

test('Gallery Set Popover (Findings 5 & 6): active scope count, focus preservation & live runner-ups label into Ask the analyst', async ({
  page,
  request,
}) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const ds = await createDatasetViaApi(request, `e2e-pass-b-set-scope-${stamp}`)
  for (const name of ['s1.png', 's2.png', 's3.png']) {
    await uploadViaApi(request, ds.id, name)
  }
  const axRes = await request.post(`/api/v1/datasets/${ds.id}/attributes/axes`, {
    data: {
      key: 'subject',
      display_name: 'Subject',
      kind: 'single',
      allowed_values: [
        { key: 'scenery', label: 'Scenery' },
        { key: 'character', label: 'Character' },
      ],
    },
  })
  expect(axRes.status(), await axRes.text()).toBeLessThan(300)
  const ax = await axRes.json()
  const imgs: { id: string; filename: string }[] = await (
    await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '20' } })
  ).json()
  await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
    data: { image_ids: imgs.map((i) => i.id), axis_id: ax.id, set_values: ['scenery'] },
  })

  // 3 total members: Keep (2) + Runner-ups (1), member_count = 3.
  const solved = await (
    await request.post(`/api/v1/datasets/${ds.id}/attributes/quota-solve`, {
      data: { target_total: 2 },
    })
  ).json()
  expect(solved.selected_count).toBe(2)
  expect(solved.runner_up_count).toBe(1)

  const provRes = await request.post('/api/v1/providers/', {
    data: { name: `Set Scope Prov ${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(provRes.status(), await provRes.text()).toBeLessThan(300)
  const providerId: string = (await provRes.json()).id
  await request.post(`/api/v1/datasets/${ds.id}/chats`, {
    data: { title: 'Set scope chat', provider_id: providerId },
  })

  try {
    const spec = { image_set: solved.set_id, image_set_part: 'keep' }
    await page.goto(`/datasets/${ds.id}/gallery?filter=${encodeLink(spec, 'fixed set: kept images from quota set')}`)
    await expect(page.getByTestId('gallery-tile')).toHaveCount(2)

    // Finding 5: Popover shows "2 images in active scope" on Keep (not total member_count 3).
    await page.getByTestId('link-filter').locator('.gallery-set-pill-trigger').click()
    const pop = page.getByTestId('image-set-popover')
    await expect(pop).toBeVisible()
    await expect(pop).toContainText('2 images in active scope')
    await expect(pop).not.toContainText('3 images in active scope')

    // Finding 6: Switching Keep -> Runner-ups keeps the part button mounted with focus preserved
    // and updates the pill label to runner-ups.
    const runnerUpBtn = pop.getByTestId('image-set-part-runner_up')
    await runnerUpBtn.click()
    await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
    await expect(pop).toBeVisible()
    await expect(runnerUpBtn).toBeFocused()
    await expect(runnerUpBtn).toHaveAttribute('aria-pressed', 'true')
    await expect(pop).toContainText('1 image in active scope')
    await expect(page.getByTestId('link-filter')).toContainText(/runner-ups/i)
    await expect(page.getByTestId('link-filter')).not.toContainText(/kept images/i)

    // Close popover and click "Ask the analyst" — attached filter carries runner-ups label (not kept images).
    await page.keyboard.press('Escape')
    await expect(pop).toHaveCount(0)
    await page.getByTestId('ask-analyst-filter').click()
    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const chatPane = panes.nth(1)
    const attached = chatPane.getByTestId('chat-attached-filter')
    await expect(attached).toBeVisible()
    await expect(attached).toContainText(/runner-ups/i)
    await expect(attached).not.toContainText(/kept images/i)
    await page.getByTitle('Exit split view').click()
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('Gallery Split View (Findings 3 & 10): live stale chip on Replace crop and Stale (0) stays visible while filter active', async ({
  page,
  request,
}) => {
  const { ds } = await seedStructuredDataset(request, 'split-stale')

  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)
  // Initially 0 stale images -> chip is hidden.
  await expect(page.getByTestId('gallery-attr-stale-chip')).toHaveCount(0)

  // Open first tagged image beside Gallery via context menu.
  await page.getByTestId('gallery-tile').first().click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Open beside' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  const galleryPane = panes.nth(0)
  const detailPane = panes.nth(1)

  // Finding 3: Run synchronous Replace crop in ImageDetail pane -> Gallery stale chip updates live without reload.
  await detailPane.getByRole('button', { name: 'Crop', exact: true }).click()
  await expect(detailPane.getByText('of 32×32')).toBeVisible()
  await detailPane.getByLabel('Replace', { exact: true }).check()
  await detailPane.getByRole('button', { name: 'Apply Crop', exact: true }).click()

  const staleChip = galleryPane.getByTestId('gallery-attr-stale-chip')
  await expect(staleChip).toBeVisible({ timeout: 10_000 })
  await expect(staleChip).toContainText('Stale (1)')
  await expect(galleryPane.getByTestId('card-attr-stale-dot')).toHaveCount(1)

  // Finding 10: Activate stale filter, verify image so stale_image_count drops to 0,
  // chip stays visible as "Stale (0)" with aria-pressed="true", and clicking turns the filter off.
  await staleChip.click()
  await expect(staleChip).toHaveAttribute('aria-pressed', 'true')
  await expect(galleryPane.getByTestId('gallery-tile')).toHaveCount(1)

  await detailPane.getByTestId('image-attr-verify-all-btn').click()
  await expect(detailPane.getByTestId('image-attr-stale-callout')).toHaveCount(0)
  await expect(galleryPane.getByTestId('gallery-tile')).toHaveCount(0)
  await expect(staleChip).toBeVisible()
  await expect(staleChip).toContainText('Stale (0)')
  await expect(staleChip).toHaveAttribute('aria-pressed', 'true')

  // Clicking Stale (0) exits the stale filter and restores all 4 tiles; chip now hides.
  await staleChip.click()
  await expect(galleryPane.getByTestId('gallery-tile')).toHaveCount(4)
  await expect(staleChip).toHaveCount(0)
  await page.getByTitle('Exit split view').click()
})

test('ImageDetail: AttributesPanel provenance, staleness reason callout, Mark verified, and 1-click override', async ({
  page,
  request,
}) => {
  const { ds, byName, axSubject } = await seedStructuredDataset(request, 'detail')

  // Seed a2.png with an AI rubric-stale tag on subject
  runPy(
    e2eDbPath(ds.folder_path),
    `import json, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
p = json.loads(sys.argv[2])
c.execute(
    "UPDATE image_attributes SET source = 'model', model = 'fake-vlm', confidence = 0.93, rubric_hash = 'old-rubric' WHERE image_id = ? AND axis_id = ?",
    (p['a2'], p['ax_subject']),
)
c.commit()`,
    { a2: byName['a2.png'], ax_subject: axSubject.id },
  )

  await page.goto(`/datasets/${ds.id}/image/${byName['a2.png']}`)
  const panel = page.getByTestId('image-attributes-panel')
  await expect(panel).toBeVisible()
  await expect(panel.getByTestId('image-attr-coverage')).toContainText('2 / 2 tagged')
  await expect(panel.getByTestId('image-attr-source-subject')).toContainText('AI')
  await expect(panel.getByTestId('image-attr-source-subject')).toContainText('93%')
  await expect(panel.getByTestId('image-attr-source-camera')).toContainText('Manual')

  const callout = panel.getByTestId('image-attr-stale-callout')
  await expect(callout).toBeVisible()
  await expect(callout).toContainText('rubric changed')

  // Mark verified flips source to Manual and clears staleness callout
  await panel.getByTestId('image-attr-verify-all-btn').click()
  await expect(panel.getByTestId('image-attr-stale-callout')).toHaveCount(0)
  await expect(panel.getByTestId('image-attr-source-subject')).toContainText('Manual')

  // 1-click manual override switches subject to character
  await panel.getByTestId('image-attr-subject-character').click()
  await expect(panel.getByTestId('image-attr-subject-character')).toHaveClass(/primary/)
})

test('Health 3-Tab Scaling (incl. Finding 9): Stale Attributes finding, Attributes collapsible panels, target input & Content Groups', async ({
  page,
  request,
}) => {
  const { ds, byName, axSubject } = await seedStructuredDataset(request, 'health3')

  // Make a1.png pixel-stale and a2.png rubric-stale
  runPy(
    e2eDbPath(ds.folder_path),
    `import json, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
p = json.loads(sys.argv[2])
c.execute("UPDATE images SET pixel_tag = 'edited-a1' WHERE id = ?", (p['a1'],))
c.execute(
    "UPDATE image_attributes SET source = 'model', model = 'fake-vlm', rubric_hash = 'old-rubric' WHERE image_id = ? AND axis_id = ?",
    (p['a2'], p['ax_subject']),
)
c.commit()`,
    { a1: byName['a1.png'], a2: byName['a2.png'], ax_subject: axSubject.id },
  )

  await page.goto(`/datasets/${ds.id}/health`)
  await expect(page.getByTestId('health-tab-btn')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('attributes-tab-btn')).toBeVisible()
  await expect(page.getByTestId('content-groups-tab-btn')).toBeVisible()
  // Content section moved off Tab 1
  await expect(page.getByTestId('content-section')).toHaveCount(0)

  // Tab 1: Stale Attributes warning finding with pixel/rubric breakdown & Re-tag stale… pre-scoped modal
  const staleFinding = page.getByTestId('finding-stale_attributes')
  await expect(staleFinding).toBeVisible()
  await expandFinding(staleFinding)
  await expect(staleFinding).toContainText('pixel-edited')
  await expect(staleFinding).toContainText('rubric-changed')
  await staleFinding.getByTestId('finding-retag-stale').click()
  await expect(page.getByTestId('batch-tagger-scope-banner')).toContainText('Stale attributes only')
  await page.keyboard.press('Escape')

  // Tab 2: Attributes 3 collapsible panels (Structured Axes search/filter/table, sticky 2D Matrix Swap/Shading/Shortfalls)
  await page.getByTestId('attributes-tab-btn').click()
  await expect(page.getByTestId('health-attributes-tab')).toBeVisible()

  // Session storage persistence across reload
  await page.reload()
  await expect(page.getByTestId('attributes-tab-btn')).toHaveAttribute('aria-selected', 'true')

  // Search + filter + Compact table toggle
  await page.getByTestId('attr-axes-search').fill('Camera')
  await expect(page.getByTestId('attr-axis-card-camera')).toBeVisible()
  await expect(page.getByTestId('attr-axis-card-subject')).toHaveCount(0)
  await page.getByTestId('attr-axes-search').fill('')
  await page.getByTestId('attr-axes-view-table').click()
  await expect(page.getByTestId('attr-axis-card-subject')).toBeVisible()

  // 2D Cross-Axis Matrix Swap + Quota target shading + Shortfalls only
  await page.getByTestId('crosstab-swap-btn').click()
  await page.getByTestId('crosstab-shading-toggle').check()
  const targetInput = page.getByTestId('crosstab-target-input')
  await expect(targetInput).toBeVisible()

  // Finding 9: Clearing Target/cell and typing "25" yields "25" (not "125").
  await targetInput.click()
  await targetInput.fill('')
  await expect(targetInput).toHaveValue('')
  await targetInput.pressSequentially('25')
  await targetInput.blur()
  await expect(targetInput).toHaveValue('25')

  await page.getByTestId('crosstab-shortfalls-toggle').check()

  // Tab 3: Content Groups has dashed CLIP est. identity
  await page.getByTestId('content-groups-tab-btn').click()
  await expect(page.getByTestId('content-section')).toBeVisible()
  await expect(page.getByTestId('content-section')).toContainText('Fast Unsupervised Estimate')
})

test('Health Findings auto-refresh (Finding 2): Re-tag stale clears finding automatically without reload', async ({
  page,
  request,
}) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const providerId = await createVisionProvider(request, `Retag AutoRefresh ${stamp}`)
  try {
    const { ds, byName, axSubject } = await seedStructuredDataset(request, 'health-retag')

    // Mark a1 & a2 attributes as model-sourced and stale (a1 pixel-edited, a2 rubric-changed)
    // so batch re-tagging clears all stale rows cleanly.
    runPy(
      e2eDbPath(ds.folder_path),
      `import json, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
p = json.loads(sys.argv[2])
c.execute(
    "UPDATE image_attributes SET source = 'model', model = 'fake-vision', confidence = 0.85 WHERE image_id IN (?, ?)",
    (p['a1'], p['a2']),
)
c.execute("UPDATE images SET pixel_tag = 'edited-a1' WHERE id = ?", (p['a1'],))
c.execute(
    "UPDATE image_attributes SET rubric_hash = 'old-rubric' WHERE image_id = ? AND axis_id = ?",
    (p['a2'], p['ax_subject']),
)
c.commit()`,
      { a1: byName['a1.png'], a2: byName['a2.png'], ax_subject: axSubject.id },
    )

    await page.goto(`/datasets/${ds.id}/health`)
    await expect(page.getByTestId('health-tab-btn')).toHaveAttribute('aria-selected', 'true')

    const staleFinding = page.getByTestId('finding-stale_attributes')
    await expect(staleFinding).toBeVisible()
    await expandFinding(staleFinding)
    await staleFinding.getByTestId('finding-retag-stale').click()

    await expect(page.getByTestId('batch-tagger-scope-banner')).toContainText('Stale attributes only')
    await page.getByTestId('tagger-provider-select').selectOption(providerId)
    await page.getByTestId('tagger-mode-full').click()
    await page.getByTestId('tagger-batch-mode').selectOption('1x1')
    await expect(page.getByTestId('tagger-estimate-panel')).toContainText('2 images to tag', { timeout: 10_000 })

    await page.getByTestId('tagger-start-btn').click()

    // Stay on Health -> Findings without clicking Check again or reloading:
    // finding-stale_attributes must disappear automatically when attribute_tag completes.
    await expect(staleFinding).toHaveCount(0, { timeout: 30_000 })
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('AttributesTab per-axis stale tagger (Finding 7): scopes estimate with attr_filter present for that axis', async ({
  page,
  request,
}) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const providerId = await createVisionProvider(request, `PerAxis Scope ${stamp}`)
  try {
    const ds = await createDatasetViaApi(request, `e2e-pass-b-axis-scope-${stamp}`)
    for (const name of ['x1.png', 'x2.png', 'x3.png']) {
      await uploadViaApi(request, ds.id, name)
    }
    const imgs: { id: string; filename: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '20' } })
    ).json()
    const byName = Object.fromEntries(imgs.map((i) => [i.filename, i.id]))

    const axSubject = await (
      await request.post(`/api/v1/datasets/${ds.id}/attributes/axes`, {
        data: {
          key: 'subject',
          display_name: 'Subject',
          kind: 'single',
          sort_order: 0,
          allowed_values: [
            { key: 'scenery', label: 'Scenery' },
            { key: 'character', label: 'Character' },
          ],
        },
      })
    ).json()
    const axCamera = await (
      await request.post(`/api/v1/datasets/${ds.id}/attributes/axes`, {
        data: {
          key: 'camera',
          display_name: 'Camera',
          kind: 'single',
          sort_order: 1,
          allowed_values: [
            { key: 'front', label: 'Front' },
            { key: 'side', label: 'Side' },
          ],
        },
      })
    ).json()

    // x1: tagged on subject (stale) + camera (fresh).
    // x2: UNTAGGED on subject, tagged on camera (stale) -> attr_stale=true globally, but NOT present on subject!
    // x3: tagged on both (fresh).
    await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
      data: { image_ids: [byName['x1.png'], byName['x3.png']], axis_id: axSubject.id, set_values: ['scenery'] },
    })
    await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
      data: { image_ids: [byName['x1.png'], byName['x2.png'], byName['x3.png']], axis_id: axCamera.id, set_values: ['front'] },
    })

    runPy(
      e2eDbPath(ds.folder_path),
      `import json, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
p = json.loads(sys.argv[2])
c.execute(
    "UPDATE image_attributes SET source = 'model', model = 'fake-vision', rubric_hash = 'old-sub' WHERE image_id = ? AND axis_id = ?",
    (p['x1'], p['ax_subject']),
)
c.execute(
    "UPDATE image_attributes SET source = 'model', model = 'fake-vision', rubric_hash = 'old-cam' WHERE image_id = ? AND axis_id = ?",
    (p['x2'], p['ax_camera']),
)
c.commit()`,
      { x1: byName['x1.png'], x2: byName['x2.png'], ax_subject: axSubject.id, ax_camera: axCamera.id },
    )

    await page.goto(`/datasets/${ds.id}/health`)
    await page.getByTestId('attributes-tab-btn').click()
    await expect(page.getByTestId('attr-axis-stale-subject')).toContainText('1 stale')

    const estReqPromise = page.waitForRequest(
      (req) => req.method() === 'POST' && req.url().includes(`/api/v1/datasets/${ds.id}/attributes/tag-runs/estimate`),
    )
    await page.getByTestId('attr-axis-stale-subject').click()

    const estReq = await estReqPromise
    const estBody = estReq.postDataJSON() as {
      scope_spec?: { attr_stale?: boolean; attr_filter?: string }
      axis_ids?: string[]
    }
    expect(estBody.scope_spec?.attr_stale).toBe(true)
    expect(estBody.scope_spec?.attr_filter).toBeTruthy()
    expect(JSON.parse(estBody.scope_spec!.attr_filter!)).toEqual([{ axis: 'subject', op: 'present' }])
    expect(estBody.axis_ids).toEqual([axSubject.id])

    // Must count only x1 (1 image tagged on subject), NOT x2 (untagged on subject, stale on camera).
    const estPanel = page.getByTestId('tagger-estimate-panel')
    await expect(estPanel).toBeVisible({ timeout: 10_000 })
    await expect(estPanel).toContainText('1 images to tag')
    await page.keyboard.press('Escape')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('Analyst Polish (incl. Finding 4): conditional GPU/Plan status strip, scoped 409 + auto-clear, PlanCard badges & Settings deep-link', async ({
  page,
  request,
}) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const ds = await createDatasetViaApi(request, `e2e-pass-b-chat-${stamp}`)
  await uploadViaApi(request, ds.id, 'c1.png')

  const localProv = await (
    await request.post('/api/v1/providers/', {
      data: { name: `Local Engine ${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-chat', send_images: true },
    })
  ).json()
  for (const kind of ['probe-tools', 'probe-vision']) {
    const p = await request.post(`/api/v1/providers/${localProv.id}/${kind}`, { data: {} })
    expect(p.status(), await p.text()).toBeLessThan(300)
  }

  const remoteProv = await (
    await request.post('/api/v1/providers/', {
      data: {
        name: `Remote API ${stamp}`,
        base_url: 'https://api.example.com/v1',
        default_model: 'gpt-fake',
        is_billed: true,
      },
    })
  ).json()

  const chat = await (
    await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { title: 'GPU polish test', provider_id: localProv.id },
    })
  ).json()

  try {
    // 1. Hidden when local server is idle (FULL, no urgent_status, no active plan)
    let runtimeMode: 'idle' | 'shrunk' | 'gpu_busy' = 'idle'
    await page.route('**/api/v1/providers/runtime-status', async (route) => {
      if (runtimeMode === 'idle') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            handoff_enabled: true,
            has_local_providers: true,
            exclusive_holds: [],
            gpu_claims: [],
            servers: [{ label: 'Local Engine', base_url: `${LLM}/v1`, mode: 'full', reserve_mib: null, unloading_reason: '' }],
            local_slot_wait: { waiting_interactive: 0, waiting_background: 0, held: 0, draining: false, in_grace: false },
            urgent_status: null,
          }),
        })
      } else if (runtimeMode === 'shrunk') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            handoff_enabled: true,
            has_local_providers: true,
            exclusive_holds: [],
            gpu_claims: ['aesthetic_scorer'],
            servers: [{ label: 'Local Engine', base_url: `${LLM}/v1`, mode: 'shrunk', reserve_mib: 4096, unloading_reason: '' }],
            local_slot_wait: { waiting_interactive: 0, waiting_background: 0, held: 0, draining: false, in_grace: false },
            urgent_status: null,
          }),
        })
      } else {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            handoff_enabled: true,
            has_local_providers: true,
            exclusive_holds: ['comfyui'],
            gpu_claims: [],
            servers: [{ label: 'Local Engine', base_url: `${LLM}/v1`, mode: 'unloading', reserve_mib: null, unloading_reason: 'ComfyUI' }],
            local_slot_wait: { waiting_interactive: 0, waiting_background: 0, held: 0, draining: false, in_grace: false },
            urgent_status: { kind: 'gpu_busy', label: 'GPU busy · ComfyUI' },
          }),
        })
      }
    })

    await page.goto(`/datasets/${ds.id}/chat`)
    await expect(page.getByLabel('Chat title')).toHaveValue('GPU polish test')
    await expect(page.getByTestId('chat-status-strip')).toHaveCount(0)

    // 2. Visible when local server is SHRUNK (provider-agnostic label)
    runtimeMode = 'shrunk'
    await page.reload()
    await expect(page.getByTestId('chat-status-strip')).toBeVisible()
    await expect(page.getByTestId('chat-status-gpu')).toContainText('Local Engine: SHRUNK')

    // 3. Hidden when switched to a remote provider (even while local server is shrunk!)
    await page.getByLabel('Provider').selectOption(remoteProv.id)
    await expect(page.getByTestId('chat-status-strip')).toHaveCount(0)

    // 4. Finding 4: Scoped 409 handling + automatic clear when runtime-status releases the hold.
    runtimeMode = 'idle'
    await page.getByLabel('Provider').selectOption(localProv.id)
    await page.reload()
    await expect(page.getByTestId('chat-status-strip')).toHaveCount(0)

    let mock409Kind: 'non_gpu' | 'gpu_busy' = 'non_gpu'
    await page.route(`**/api/v1/chats/${chat.id}/messages`, async (route) => {
      if (route.request().method() === 'POST') {
        if (mock409Kind === 'non_gpu') {
          await route.fulfill({
            status: 409,
            contentType: 'application/json',
            body: JSON.stringify({ detail: 'A reply is already being written for this chat.' }),
          })
        } else {
          await route.fulfill({
            status: 409,
            contentType: 'application/json',
            headers: { 'x-crucible-error-code': 'gpu_busy' },
            body: JSON.stringify({ detail: 'Local Engine is temporarily unloaded while ComfyUI is using the GPU.' }),
          })
        }
      } else {
        await route.continue()
      }
    })

    // 4(a) Non-GPU 409 (no x-crucible-error-code: gpu_busy header) must NOT render GPU busy.
    const box = page.getByLabel('Message')
    const nonGpuResp = page.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().endsWith(`/api/v1/chats/${chat.id}/messages`),
    )
    await box.fill('hello non-gpu 409')
    await box.press('Enter')
    expect((await nonGpuResp).status()).toBe(409)
    await expect(page.getByText('A reply is already being written for this chat.')).toBeVisible()
    await expect(page.getByTestId('chat-status-gpu')).toHaveCount(0)

    // 4(b) GPU-busy 409 (with x-crucible-error-code: gpu_busy) while runtime-status reports an active hold DOES render GPU busy.
    runtimeMode = 'gpu_busy'
    mock409Kind = 'gpu_busy'
    const gpuBusyResp = page.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().endsWith(`/api/v1/chats/${chat.id}/messages`),
    )
    await box.fill('hello gpu busy 409')
    await box.press('Enter')
    expect((await gpuBusyResp).status()).toBe(409)
    const gpuPill = page.getByTestId('chat-status-gpu')
    await expect(gpuPill).toBeVisible()
    await expect(gpuPill).toContainText('GPU busy')
    await expect(gpuPill).toContainText('ComfyUI')
    await expect(gpuPill.getByRole('button', { name: 'Dismiss GPU busy notice' })).toBeVisible()

    // 4(c) Once runtime-status clears the hold, GPU busy auto-clears without clicking dismiss.
    runtimeMode = 'idle'
    await expect(page.getByTestId('chat-status-gpu')).toHaveCount(0, { timeout: 10_000 })
    await expect(page.getByTestId('chat-status-strip')).toHaveCount(0)
    await page.unroute(`**/api/v1/chats/${chat.id}/messages`)

    // 5. PlanCard tier badges (Tier 0 · Auto / Tier 1 · Reversible) & Settings -> Analyst direct deep-link
    await box.fill('[[fake:plan-tier1]] build a tier1 plan')
    await box.press('Enter')
    const card = page.getByTestId('plan-card').last()
    await expect(card).toBeVisible({ timeout: 15_000 })
    await expect(card).toContainText('Tier 0 · Auto')
    await expect(card).toContainText('Tier 1 · Reversible')

    // 6. Narrow split pane check: open Gallery beside Analyst, verify 32px PaneHeader & Chats toggle
    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const chatPane = panes.nth(1)
    await expect(chatPane.getByTestId('chat-threads-toggle')).toBeVisible()
    const scrollOverflow = await chatPane.evaluate((el) => el.scrollWidth - el.clientWidth)
    expect(scrollOverflow).toBeLessThanOrEqual(2)
    await page.getByTitle('Exit split view').click()

    // Navigate back to chat and verify Settings -> Analyst deep-link
    await page.goto(`/datasets/${ds.id}/chat`)
    const cardAfter = page.getByTestId('plan-card').last()
    await expect(cardAfter).toBeVisible({ timeout: 10_000 })
    await cardAfter.getByRole('button', { name: 'Settings → Analyst' }).click()
    await expect(page).toHaveURL(/\/settings\?tab=analyst/)
    await expect(page.getByRole('button', { name: 'Analyst', exact: true })).toHaveClass(/active/)
  } finally {
    await request.delete(`/api/v1/providers/${localProv.id}`)
    await request.delete(`/api/v1/providers/${remoteProv.id}`)
  }
})

test('Analyst Plan Token Meter & Phase Divider (Findings 1 & 8): real LlmUsage count and conditional GPU handoff divider', async ({
  page,
  request,
}) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const ds = await createDatasetViaApi(request, `e2e-pass-b-plan-meta-${stamp}`)
  await uploadViaApi(request, ds.id, 'p1.png')

  const localProv = await (
    await request.post('/api/v1/providers/', {
      data: { name: `Local Plan Prov ${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-chat', send_images: true },
    })
  ).json()
  const remoteProv = await (
    await request.post('/api/v1/providers/', {
      data: {
        name: `Remote Plan Prov ${stamp}`,
        base_url: 'https://api.example.com/v1',
        default_model: 'gpt-fake',
        is_billed: true,
      },
    })
  ).json()

  const localChat = await (
    await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { title: 'Local plan meta chat', provider_id: localProv.id },
    })
  ).json()
  const remoteChat = await (
    await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { title: 'Remote plan meta chat', provider_id: remoteProv.id },
    })
  ).json()

  const thresholdsBefore = await (await request.get('/api/v1/settings/thresholds')).json()

  try {
    // Seed a paused local plan with recorded LlmUsage (30,000 + 2,000 = 32,000 tok) and
    // ensure_scores -> tag_attributes steps, plus a matching remote plan with the same step transition.
    runPy(
      e2eDbPath(ds.folder_path),
      `import json, sqlite3, sys, uuid
c = sqlite3.connect(sys.argv[1])
p = json.loads(sys.argv[2])
now = '2026-12-28 00:00:00'

def seed_plan(chat_id, prov_id, status, title, with_usage):
    cur = c.execute(
        "INSERT INTO chat_messages (chat_id, seq, role, content, status, tokens_estimated, created_at, updated_at) VALUES (?, 0, 'assistant', 'Staged plan.', 'complete', 0, ?, ?)",
        (chat_id, now, now),
    )
    msg_id = cur.lastrowid
    plan_id = str(uuid.uuid4())
    c.execute(
        """INSERT INTO analyst_plans (
            id, chat_id, message_id, dataset_id, title, goal, status, provider_id, model,
            privacy_snapshot, axes_rubric_hashes, allow_tier1, max_tokens_budget,
            estimated_tokens, current_step_index, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 'Score then tag', ?, ?, 'fake-chat', '{}', '{}', 0, 50000, 10000, 1, ?, ?)""",
        (plan_id, chat_id, msg_id, p['dataset_id'], title, status, prov_id, now, now),
    )
    c.execute(
        """INSERT INTO analyst_plan_steps (
            id, plan_id, step_index, kind, tier, title, status, params_json, created_at, updated_at
        ) VALUES (?, ?, 0, 'ensure_scores', 0, 'Score images', 'done', '{}', ?, ?)""",
        (str(uuid.uuid4()), plan_id, now, now),
    )
    c.execute(
        """INSERT INTO analyst_plan_steps (
            id, plan_id, step_index, kind, tier, title, status, params_json, created_at, updated_at
        ) VALUES (?, ?, 1, 'tag_attributes', 0, 'Tag subject attribute', 'pending', '{}', ?, ?)""",
        (str(uuid.uuid4()), plan_id, now, now),
    )
    if with_usage:
        c.execute(
            """INSERT INTO llm_usage (
                day, chat_id, provider_id, tokens_in, tokens_out, estimated, billed, source, plan_id, created_at
            ) VALUES ('2026-12-28', ?, ?, 30000, 2000, 0, 0, 'plan_job', ?, ?)""",
            (chat_id, prov_id, plan_id, now),
        )

seed_plan(p['local_chat_id'], p['local_prov_id'], 'paused', 'Local Handoff Plan', True)
seed_plan(p['remote_chat_id'], None, 'draft', 'Remote Handoff Plan', False)
c.commit()`,
      {
        dataset_id: ds.id,
        local_chat_id: localChat.id,
        local_prov_id: localProv.id,
        remote_chat_id: remoteChat.id,
      },
    )

    // Ensure llm_gpu_handoff is OFF first.
    const offRes = await request.patch('/api/v1/settings/thresholds', { data: { llm_gpu_handoff: false } })
    expect(offRes.status(), await offRes.text()).toBe(200)

    await page.goto(`/datasets/${ds.id}/chat`)
    // Open the local chat thread explicitly.
    await page.getByRole('button', { name: /Local plan meta chat/ }).click()
    await expect(page.getByLabel('Chat title')).toHaveValue('Local plan meta chat')

    // Finding 1: chat-status-plan displays the real recorded LlmUsage (32,000), not 0 / 50,000 tok.
    const planMeter = page.getByTestId('chat-status-plan')
    await expect(planMeter).toBeVisible()
    await expect(planMeter).toContainText('32,000 / 50,000 tok')
    await expect(planMeter).not.toContainText(/(?:^|\D)0 \/ 50,000 tok/)
    await expect(page.getByTestId('plan-token-counter')).toContainText('32,000 / 50,000 tokens')

    // Finding 8a: Local provider with llm_gpu_handoff OFF -> no phase divider.
    await expect(page.getByTestId('plan-card')).toBeVisible()
    await expect(page.getByTestId('plan-phase-divider')).toHaveCount(0)

    // Finding 8b: Enable llm_gpu_handoff ON -> local provider renders plan-phase-divider.
    const onRes = await request.patch('/api/v1/settings/thresholds', { data: { llm_gpu_handoff: true } })
    expect(onRes.status(), await onRes.text()).toBe(200)
    await page.reload()
    await page.getByRole('button', { name: /Local plan meta chat/ }).click()
    await expect(page.getByLabel('Chat title')).toHaveValue('Local plan meta chat')
    await expect(page.getByTestId('plan-phase-divider')).toHaveCount(1)
    await expect(page.getByTestId('plan-phase-divider')).toContainText('Automatic GPU handoff')

    // Finding 8c: Remote provider with llm_gpu_handoff ON -> plan-phase-divider is NOT rendered.
    await page.getByRole('button', { name: /Remote plan meta chat/ }).click()
    await expect(page.getByLabel('Chat title')).toHaveValue('Remote plan meta chat')
    await expect(page.getByTestId('plan-card')).toBeVisible()
    await expect(page.getByTestId('plan-phase-divider')).toHaveCount(0)
  } finally {
    await request.patch('/api/v1/settings/thresholds', {
      data: { llm_gpu_handoff: thresholdsBefore.llm_gpu_handoff },
    })
    await request.delete(`/api/v1/providers/${localProv.id}`)
    await request.delete(`/api/v1/providers/${remoteProv.id}`)
  }
})

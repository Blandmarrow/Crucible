import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { clickBarAction, createDatasetViaApi, uploadViaApi } from './helpers'

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

/** 4 images, axis `subject` (scenery, character); the first two are tagged scenery. */
async function createTaggedDataset(request: APIRequestContext, tag: string) {
  const ds = await createDatasetViaApi(request, `e2e-attr-${tag}-${Date.now()}-${Math.floor(Math.random() * 1e4)}`)
  for (let i = 0; i < 4; i++) await uploadViaApi(request, ds.id, `img_${i}.png`)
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
  expect(axRes.ok(), await axRes.text()).toBeTruthy()
  const ax = await axRes.json()
  const rows: { id: string; filename: string }[] = await (
    await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '20' } })
  ).json()
  const ids = rows.filter((r) => /img_[01]/.test(r.filename)).map((r) => r.id)
  const assignRes = await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
    data: { image_ids: ids, axis_id: ax.id, set_values: ['scenery'] },
  })
  expect(assignRes.ok(), await assignRes.text()).toBeTruthy()
  return { ds, ax, rows }
}

/** A `?filter=` link, encoded as `encodeFilterLink` does. */
const encodeLink = (spec: object) => Buffer.from(JSON.stringify({ label: 'x', spec }), 'utf-8').toString('base64url')

async function filterScenery(page: Page, dsId: string) {
  await page.goto(`/datasets/${dsId}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)
  await page.getByTestId('gallery-attributes-filter-trigger').click()
  await page.getByTestId('attr-filter-subject-scenery').click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await page.keyboard.press('Escape')
}

test('dataset attributes: axis CRUD, bulk & detail edit, faceted filter, cross-tab, quota solver, save-as-label, and export-this-set', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const ds = await createDatasetViaApi(request, `e2e-attrs-${stamp}`)
  const labelName = `QuotaSet-${stamp}`

  try {
    for (let i = 0; i < 6; i++) {
      await uploadViaApi(request, ds.id, `img_${String(i).padStart(2, '0')}.png`)
    }

    // 1. With 0 axes: Gallery hides the Attributes filter popover and Detail hides AttributesPanel.
    await page.goto(`/datasets/${ds.id}/gallery`)
    await expect(page.getByTestId('gallery-tile')).toHaveCount(6)
    await expect(page.getByTestId('gallery-attributes-filter-trigger')).toHaveCount(0)

    const listed: { id: string; filename: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '20' } })
    ).json()
    const img0 = listed.find((i) => i.filename === 'img_00.png')!
    await page.goto(`/datasets/${ds.id}/image/${img0.id}`)
    await expect(page.getByRole('group', { name: 'Labels' })).toBeVisible()
    await expect(page.getByTestId('image-attributes-panel')).toHaveCount(0)

    // 2. Create two attribute axes from Health -> Attributes tab.
    await page.goto(`/datasets/${ds.id}/health`)
    await page.getByTestId('attributes-tab-btn').click()
    await expect(page.getByTestId('attr-empty-state')).toBeVisible()

    // Axis 1: Subject (single: scenery, character)
    await page.getByTestId('attr-new-axis-btn').click()
    await page.getByTestId('axis-display-name').fill('Subject')
    await page.getByTestId('axis-val-label-0').fill('Scenery')
    await page.getByTestId('axis-val-label-1').fill('Character')
    await page.getByTestId('axis-save-btn').click()
    await expect(page.getByTestId('attr-axis-card-subject')).toBeVisible()

    // Axis 2: Camera Angle (single: front, side)
    await page.getByTestId('attr-new-axis-btn').click()
    await page.getByTestId('axis-display-name').fill('Camera Angle')
    await page.getByTestId('axis-val-label-0').fill('Front')
    await page.getByTestId('axis-val-label-1').fill('Side')
    await page.getByTestId('axis-save-btn').click()
    await expect(page.getByTestId('attr-axis-card-camera_angle')).toBeVisible()

    // 3. Assign attributes via Gallery SelectionToolbar bulk modal.
    await page.goto(`/datasets/${ds.id}/gallery`)
    await expect(page.getByTestId('gallery-attributes-filter-trigger')).toBeVisible()

    // Select first 3 images -> set Subject = Scenery.
    for (let i = 0; i < 3; i++) {
      await page.getByTestId(`select-img_${String(i).padStart(2, '0')}.png`).click()
    }
    await clickBarAction(page, 'Attributes')
    await page.getByTestId('bulk-attr-val-scenery').click()
    await page.getByTestId('bulk-attr-apply').click()
    await page.getByRole('button', { name: 'Clear selection' }).click()

    // Select last 3 images -> set Subject = Character.
    for (let i = 3; i < 6; i++) {
      await page.getByTestId(`select-img_${String(i).padStart(2, '0')}.png`).click()
    }
    await clickBarAction(page, 'Attributes')
    await page.getByTestId('bulk-attr-val-character').click()
    await page.getByTestId('bulk-attr-apply').click()
    await page.getByRole('button', { name: 'Clear selection' }).click()

    // Faceted Attributes popover filters gallery cleanly (6 -> 3 scenery).
    await page.getByTestId('gallery-attributes-filter-trigger').click()
    await page.getByTestId('attr-filter-subject-scenery').click()
    await expect(page.getByTestId('gallery-tile')).toHaveCount(3)
    await page.getByTestId('attr-filter-clear').click()
    await expect(page.getByTestId('gallery-tile')).toHaveCount(6)

    // 4. ImageDetailPage AttributesPanel edits an image, persists, and preserves
    //    collapsed state across arrow-key navigation.
    await page.getByTestId('gallery-tile').filter({ hasText: 'img_00.png' }).click()
    await expect(page.getByTestId('image-attributes-panel')).toBeVisible()
    await page.getByTestId('image-attr-camera_angle-front').click()
    await expect(page.getByTestId('image-attr-camera_angle-front')).toHaveClass(/primary/)
    await page.reload()
    await expect(page.getByTestId('image-attr-camera_angle-front')).toHaveClass(/primary/)
    const attrToggle = page.getByTestId('image-attributes-toggle')
    await expect(attrToggle).toHaveAttribute('aria-expanded', 'true')
    await attrToggle.click()
    await expect(attrToggle).toHaveAttribute('aria-expanded', 'false')
    await expect(page.getByTestId('image-attr-camera_angle-front')).toHaveCount(0)
    const beforeAttrUrl = page.url()
    const nextAttrBtn = page.getByTitle('Next image (→)')
    await page.keyboard.press((await nextAttrBtn.isEnabled()) ? 'ArrowRight' : 'ArrowLeft')
    await expect(page).not.toHaveURL(beforeAttrUrl)
    await expect(page.getByTestId('image-attributes-toggle')).toHaveAttribute('aria-expanded', 'false')
    await page.getByTestId('image-attributes-toggle').click()
    await expect(page.getByTestId('image-attributes-toggle')).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByTestId('image-attr-camera_angle-front')).toBeVisible()

    // 5. Health -> Attributes 2-axis cross-tab click-through opens filtered Gallery.
    await page.goto(`/datasets/${ds.id}/health`)
    await page.getByTestId('attributes-tab-btn').click()
    await expect(page.getByTestId('attr-crosstab-card')).toBeVisible()
    await page.getByTestId('crosstab-cell-scenery-front').click()
    await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

    // 6. Quota Solver modal -> Open Keep Set -> Save as Label + Export this Set.
    await page.goto(`/datasets/${ds.id}/health`)
    await page.getByTestId('attributes-tab-btn').click()
    await page.getByTestId('attr-quota-solver-btn').click()
    await page.getByTestId('quota-target-total').fill('4')
    await page.getByTestId('quota-min-0').fill('2')
    await page.getByTestId('quota-add-constraint').click()
    await page.getByTestId('quota-row-1').locator('select').nth(1).selectOption('character')
    await page.getByTestId('quota-min-1').fill('2')
    await page.getByTestId('quota-solve-btn').click()

    await expect(page.getByTestId('quota-result-panel')).toBeVisible()
    await expect(page.getByTestId('quota-open-keep-btn')).toContainText('Open Keep Set (4)')
    await page.getByTestId('quota-open-keep-btn').click()

    // In Gallery: inline emerald Set Pill with 4 tiles + Set Scope Popover actions.
    await expect(page.getByTestId('link-filter')).toHaveAttribute('data-set', 'true')
    await expect(page.getByTestId('gallery-tile')).toHaveCount(4)

    await page.getByTestId('link-filter').locator('.gallery-set-pill-trigger').click()
    await expect(page.getByTestId('image-set-popover')).toBeVisible()
    await page.getByTestId('image-set-save-as-label-btn').click()
    await page.getByTestId('image-set-label-name-input').fill(labelName)
    await page.getByTestId('image-set-label-save-confirm').click()
    await expect(page.getByTestId('image-set-label-name-input')).toHaveCount(0)

    const labelsRes = await request.get('/api/v1/labels/')
    const allLabels: { id: string; name: string }[] = await labelsRes.json()
    const createdLabel = allLabels.find((l) => l.name === labelName)
    expect(createdLabel).toBeTruthy()
    const labeledCount = await (
      await request.get('/api/v1/images/count', {
        params: { dataset_id: ds.id, label_filter: JSON.stringify([createdLabel!.id]) },
      })
    ).json()
    expect(labeledCount.count).toBe(4)

    // Export this Set pre-selects the fixed image set on ExportPage.
    if (await page.getByTestId('image-set-popover').count() === 0) {
      await page.getByTestId('link-filter').locator('.gallery-set-pill-trigger').click()
    }
    await page.getByTestId('image-set-export-btn').click()
    await expect(page.getByTestId('export-image-set-banner')).toBeVisible()
    await expect(page.getByTestId('export-attributes-filter')).toBeVisible()
  } finally {
    const labelsRes = await request.get('/api/v1/labels/')
    if (labelsRes.ok()) {
      const allLabels: { id: string; name: string }[] = await labelsRes.json()
      const left = allLabels.find((l) => l.name === labelName)
      if (left) await request.delete(`/api/v1/labels/${left.id}`)
    }
  }
})

test('export with an attribute filter succeeds (200)', async ({ page, request }, info) => {
  const { ds } = await createTaggedDataset(request, 'export')
  await page.goto(`/datasets/${ds.id}/export`)
  await page.getByTestId('attr-filter-subject-scenery').click()
  await page.getByPlaceholder('C:\\training\\my_dataset').fill(info.outputPath('out'))
  const posted = page.waitForResponse((r) => r.request().method() === 'POST' && /\/api\/v1\/export\//.test(r.url()))
  await page.getByRole('button', { name: 'Build export' }).click()
  expect((await posted).status()).toBe(200)
})

test('typing a value label sequentially slugifies the full key until key is edited', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-attr-slug-${Date.now()}-${Math.floor(Math.random() * 1e4)}`)
  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByTestId('attributes-tab-btn').click()
  await page.getByTestId('attr-new-axis-btn').click()

  await page.getByTestId('axis-val-label-0').pressSequentially('Wide Shot')
  await expect(page.getByTestId('axis-val-key-0')).toHaveValue('wide_shot')

  // Editing the key manually locks it against further label edits.
  await page.getByTestId('axis-val-key-0').fill('custom_wide')
  await page.getByTestId('axis-val-label-0').pressSequentially(' Extra')
  await expect(page.getByTestId('axis-val-key-0')).toHaveValue('custom_wide')

  // Adding a new value row also starts with keyTouched=false.
  await page.getByTestId('axis-add-value').click()
  await page.getByTestId('axis-val-label-2').pressSequentially('Close Up')
  await expect(page.getByTestId('axis-val-key-2')).toHaveValue('close_up')
})

test('gallery attribute filter survives opening an image and going Back', async ({ page, request }) => {
  const { ds } = await createTaggedDataset(request, 'back')
  await filterScenery(page, ds.id)
  await page.getByTestId('gallery-tile').first().click()
  await expect(
    page.getByTitle('Back (Backspace)').or(page.getByRole('button', { name: 'Back (Backspace)' })).first(),
  ).toBeVisible()
  await page.goBack()
  await expect(page.getByTestId('gallery-tile').first()).toBeVisible()
  await page.waitForTimeout(1000)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
})

test('"Back to my filters" clears an attribute filter brought by a link', async ({ page, request }) => {
  const { ds } = await createTaggedDataset(request, 'restore')
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)
  await page.getByPlaceholder(/search/i).first().fill('img')
  await page.waitForTimeout(800)
  const spec = { attr_filter: JSON.stringify([{ axis: 'subject', op: 'in', values: ['scenery'] }]) }
  await page.goto(`/datasets/${ds.id}/gallery?filter=${encodeLink(spec)}`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await page.getByTestId('restore-previous-filters').click()
  await expect(page.getByTestId('gallery-tile')).toHaveCount(4)
})

test('Clear set works in split view on Export page', async ({ page, request }) => {
  const { ds } = await createTaggedDataset(request, 'clearset')
  const solved = await (
    await request.post(`/api/v1/datasets/${ds.id}/attributes/quota-solve`, { data: { target_total: 2 } })
  ).json()
  const spec = { image_set: solved.set_id, image_set_part: 'keep' }
  await page.goto(`/datasets/${ds.id}/gallery?filter=${encodeLink(spec)}`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  await page.getByRole('button', { name: 'Enter split view' }).click()
  await page.getByRole('button', { name: 'Split horizontal (side by side)' }).click()
  const left = page.getByTestId('pane-leaf').nth(0)
  await left.getByTestId('link-filter').locator('.gallery-set-pill-trigger').click()
  await left.getByTestId('image-set-export-btn').click()
  await expect(left.getByTestId('export-image-set-banner')).toBeVisible()
  await left.getByTestId('export-clear-image-set').click()
  await page.waitForTimeout(500)
  await expect(left.getByTestId('export-image-set-banner')).toHaveCount(0)
})

test('deleting a tag run asks for confirmation before removing it', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const provRes = await request.post('/api/v1/providers/', {
    data: { name: `e2e-attr-del-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(provRes.status(), await provRes.text()).toBeLessThan(300)
  const providerId: string = (await provRes.json()).id

  try {
    const probeRes = await request.post(`/api/v1/providers/${providerId}/probe-vision`, {
      data: { model: 'fake-vision' },
    })
    expect(probeRes.status(), await probeRes.text()).toBeLessThan(300)

    const { ds } = await createTaggedDataset(request, 'delrun')
    const startRes = await request.post(`/api/v1/datasets/${ds.id}/attributes/tag-runs`, {
      data: {
        provider_id: providerId,
        model: 'fake-vision',
        mode: 'calibration',
        batch_mode: '1x1',
        calibration_size: 1,
        overwrite_manual: true,
        overwrite_fresh: true,
      },
    })
    expect(startRes.status(), await startRes.text()).toBeLessThan(300)
    const started: { run_id: string; job_id: string } = await startRes.json()
    expect(started.run_id).toBeTruthy()
    expect(started.job_id).toBeTruthy()

    await expect.poll(async () => {
      const job = await (await request.get(`/api/v1/jobs/${started.job_id}`)).json()
      return job.status as string
    }, { timeout: 30_000 }).not.toMatch(/^(pending|running)$/)

    await expect.poll(async () => {
      const runs: { id: string; running: boolean }[] = await (
        await request.get(`/api/v1/datasets/${ds.id}/attributes/tag-runs`)
      ).json()
      const row = runs.find((r) => r.id === started.run_id)
      return row ? !row.running : false
    }, { timeout: 15_000 }).toBe(true)

    await page.goto(`/datasets/${ds.id}/health`)
    await page.getByTestId('attributes-tab-btn').click()
    const runRow = page.getByTestId(`attr-tag-run-${started.run_id}`)
    await expect(runRow).toBeVisible()

    // Cancel keeps the tag run.
    await page.getByTestId(`attr-delete-run-${started.run_id}`).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await expect(dialog).toContainText('calibration review results and corrections')
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(runRow).toBeVisible()

    // Confirm removes the tag run.
    await page.getByTestId(`attr-delete-run-${started.run_id}`).click()
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: 'Delete tag run' }).click()
    await expect(runRow).toHaveCount(0)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('editing QuotaSolverModal inputs clears the previous result', async ({ page, request }) => {
  const { ds } = await createTaggedDataset(request, 'quota-clear')
  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByTestId('attributes-tab-btn').click()
  await page.getByTestId('attr-quota-solver-btn').click()

  await page.getByTestId('quota-target-total').fill('2')
  await page.getByTestId('quota-min-0').fill('1')
  await page.getByTestId('quota-solve-btn').click()
  await expect(page.getByTestId('quota-result-panel')).toBeVisible()

  await page.getByTestId('quota-target-total').fill('3')
  await expect(page.getByTestId('quota-result-panel')).toHaveCount(0)

  await page.getByTestId('quota-solve-btn').click()
  await expect(page.getByTestId('quota-result-panel')).toBeVisible()

  await page.getByTestId('quota-min-0').fill('2')
  await expect(page.getByTestId('quota-result-panel')).toHaveCount(0)
})

test('going Back from a cross-tab click returns to the Attributes tab', async ({ page, request }) => {
  const { ds, rows } = await createTaggedDataset(request, 'tab-back')
  const ax2Res = await request.post(`/api/v1/datasets/${ds.id}/attributes/axes`, {
    data: {
      key: 'camera_angle',
      display_name: 'Camera Angle',
      kind: 'single',
      allowed_values: [
        { key: 'front', label: 'Front' },
        { key: 'side', label: 'Side' },
      ],
    },
  })
  expect(ax2Res.ok(), await ax2Res.text()).toBeTruthy()
  const ax2 = await ax2Res.json()
  const img0 = rows.find((r) => r.filename === 'img_0.png')!
  const assignRes = await request.post(`/api/v1/datasets/${ds.id}/attributes/assign`, {
    data: { image_ids: [img0.id], axis_id: ax2.id, set_values: ['front'] },
  })
  expect(assignRes.ok(), await assignRes.text()).toBeTruthy()

  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByTestId('attributes-tab-btn').click()
  await expect(page.getByTestId('attr-crosstab-card')).toBeVisible()

  await page.getByTestId('crosstab-cell-scenery-front').click()
  await expect(page).toHaveURL(/\/gallery/)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

  await page.goBack()
  await expect(page).toHaveURL(/\/health/)
  await expect(page.getByTestId('attributes-tab-btn')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('health-attributes-tab')).toBeVisible()
  await expect(page.getByTestId('attr-crosstab-card')).toBeVisible()
})

test('QuotaSolverModal NumberFields allow clearing/typing without snapping and clamp out-of-range on blur', async ({ page, request }) => {
  const { ds } = await createTaggedDataset(request, 'quota-numfield')
  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByTestId('attributes-tab-btn').click()
  await page.getByTestId('attr-quota-solver-btn').click()

  const targetInput = page.getByTestId('quota-target-total')
  await targetInput.click()
  await targetInput.fill('')
  await targetInput.pressSequentially('500')
  await expect(targetInput).toHaveValue('500')

  const dedupeInput = page.getByTestId('quota-dedupe-sim')
  await dedupeInput.click()
  await dedupeInput.fill('')
  await dedupeInput.pressSequentially('0.85')
  await expect(dedupeInput).toHaveValue('0.85')

  // Out-of-range values clamp on blur.
  await targetInput.fill('0')
  await targetInput.blur()
  await expect(targetInput).toHaveValue('1')

  await targetInput.fill('200000')
  await targetInput.blur()
  await expect(targetInput).toHaveValue('100000')

  await dedupeInput.fill('0.2')
  await dedupeInput.blur()
  await expect(dedupeInput).toHaveValue('0.5')

  await dedupeInput.fill('1.5')
  await dedupeInput.blur()
  await expect(dedupeInput).toHaveValue('1')
})

test('QuotaSolverModal Add quota picks next unused pair, solves immediately with 200, disables when exhausted, and guards manual duplicates', async ({ page, request }) => {
  const { ds } = await createTaggedDataset(request, 'quota-unused')
  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByTestId('attributes-tab-btn').click()
  await page.getByTestId('attr-quota-solver-btn').click()

  const addBtn = page.getByTestId('quota-add-constraint')
  const solveBtn = page.getByTestId('quota-solve-btn')

  // Initial row covers subject=scenery; Add quota picks subject=character.
  await expect(page.getByTestId('quota-row-0').locator('select').nth(1)).toHaveValue('scenery')
  await expect(addBtn).toBeEnabled()
  await addBtn.click()

  await expect(page.getByTestId('quota-row-1').locator('select').nth(1)).toHaveValue('character')
  // Both allowed values of the single axis are now covered -> Add quota disables with an explanatory title.
  await expect(addBtn).toBeDisabled()
  await expect(addBtn).toHaveAttribute('title', /All attribute values/)

  // Solving immediately without touching dropdowns succeeds with HTTP 200.
  const solveResp = page.waitForResponse(
    (r) => r.request().method() === 'POST' && r.url().includes(`/api/v1/datasets/${ds.id}/attributes/quota-solve`),
  )
  await solveBtn.click()
  expect((await solveResp).status()).toBe(200)
  await expect(page.getByTestId('quota-result-panel')).toBeVisible()

  // Manually creating a duplicate via dropdown shows an inline warning and disables Solve until resolved.
  await page.getByTestId('quota-row-1').locator('select').nth(1).selectOption('scenery')
  await expect(page.getByTestId('quota-duplicate-warning')).toBeVisible()
  await expect(solveBtn).toBeDisabled()

  await page.getByTestId('quota-row-1').locator('select').nth(1).selectOption('character')
  await expect(page.getByTestId('quota-duplicate-warning')).toHaveCount(0)
  await expect(solveBtn).toBeEnabled()
})

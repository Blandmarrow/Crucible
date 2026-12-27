import { test, expect } from '@playwright/test'
import { clickBarAction, createDatasetViaApi, uploadViaApi } from './helpers'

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

    // 4. ImageDetailPage AttributesPanel edits an image and persists.
    await page.goto(`/datasets/${ds.id}/image/${img0.id}`)
    await expect(page.getByTestId('image-attributes-panel')).toBeVisible()
    await page.getByTestId('image-attr-camera_angle-front').click()
    await expect(page.getByTestId('image-attr-camera_angle-front')).toHaveClass(/primary/)
    await page.reload()
    await expect(page.getByTestId('image-attr-camera_angle-front')).toHaveClass(/primary/)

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

    // In Gallery: fixed set chip with 4 tiles + Save as Label + Export this Set.
    await expect(page.getByTestId('link-filter')).toHaveAttribute('data-set', 'true')
    await expect(page.getByTestId('gallery-tile')).toHaveCount(4)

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

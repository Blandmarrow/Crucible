import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, solidPng } from './helpers'

async function uploadPng(
  request: APIRequestContext,
  datasetId: string,
  name: string,
  buffer: Buffer,
): Promise<void> {
  const r = await request.post('/api/v1/images/upload', {
    params: { dataset_id: datasetId },
    multipart: {
      files: { name, mimeType: 'image/png', buffer },
    },
  })
  expect(r.status(), await r.text()).toBe(201)
}

// M13 Phase 4 PR 3 — Plan-and-Run Auto Mode UI (PlanCard, VisualAuditReviewModal,
// Settings → Analyst controls, Tier 0 curation + backfill, budget cap pause/resume,
// and Tier 1 double opt-in + pre-plan snapshot + per-step Undo).

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

const ALL_PRIVACY = {
  numbers: true,
  identity: true,
  notes: true,
  tags: true,
  captions: true,
  file_names: true,
  sources: true,
  prompts: true,
  images: true,
}

async function createProbedProvider(
  request: APIRequestContext,
  name: string,
  opts: { billed?: boolean } = {},
): Promise<string> {
  const res = await request.post('/api/v1/providers/', {
    data: {
      name,
      base_url: `${LLM}/v1`,
      default_model: 'fake-chat',
      send_images: true,
      is_billed: !!opts.billed,
      ...(opts.billed ? { analyst_privacy: ALL_PRIVACY } : {}),
    },
  })
  expect(res.status(), await res.text()).toBeLessThan(300)
  const providerId: string = (await res.json()).id
  for (const kind of ['probe-tools', 'probe-vision']) {
    const p = await request.post(`/api/v1/providers/${providerId}/${kind}`, { data: {} })
    expect(p.status(), await p.text()).toBeLessThan(300)
  }
  return providerId
}

async function withThresholdOverrides(
  request: APIRequestContext,
  patch: Record<string, unknown>,
  body: () => Promise<void>,
) {
  const before = await (await request.get('/api/v1/settings/thresholds')).json()
  const set = await request.patch('/api/v1/settings/thresholds', { data: patch })
  expect(set.status(), await set.text()).toBe(200)
  try {
    await body()
  } finally {
    const restore: Record<string, unknown> = {}
    for (const k of Object.keys(patch)) restore[k] = before[k]
    await request.patch('/api/v1/settings/thresholds', { data: restore })
  }
}

test('plan-and-run: Tier 0 curation chain pauses for audit review, supports live overrides, runs backfill, and locks audit', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const name = `e2e-plan-tier0-${Date.now()}`
  const providerId = await createProbedProvider(request, name)
  const ds = await createDatasetViaApi(request, name)
  try {
    // 2 character images (red + blue) and 2 scenery images (2x green).
    // Quota selects 2 character (both red & blue) + 1 scenery (1 green), leaving 1 green runner-up.
    // Visual audit drops the red image; Decision C pauses before backfill for review;
    // backfill then replaces the dropped image with the green runner-up and locks overrides.
    await uploadPng(request, ds.id, 'r1.png', solidPng(220, 30, 30))
    await uploadPng(request, ds.id, 'b1.png', solidPng(30, 60, 220))
    await uploadPng(request, ds.id, 'g1.png', solidPng(30, 200, 50))
    await uploadPng(request, ds.id, 'g2.png', solidPng(40, 210, 60))

    const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(chatRes.status(), await chatRes.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:plan]] Build a balanced 3-image set and visually audit it.')
    await box.press('Enter')

    const firstReply = page.getByTestId('chat-reply').first()
    await expect(firstReply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    await expect(firstReply.getByTestId('chat-tool-call')).toHaveCount(2)
    await expect(firstReply.getByTestId('chat-tool-call').nth(0)).toContainText('Read the plan-and-run guide')
    await expect(firstReply.getByTestId('chat-tool-call').nth(1)).toContainText('Drafting a curation plan')

    const card = firstReply.getByTestId('plan-card')
    await expect(card).toHaveAttribute('data-status', 'draft')
    await expect(card.getByTestId('plan-steps').locator('> li')).toHaveCount(5)
    // Finding 8: server-authored step details render on draft steps (quota + audit goal).
    await expect(card.getByTestId('plan-step-details-2')).toContainText('3')
    await expect(card.getByTestId('plan-step-details-3')).toContainText('drop-red')

    // Approve & Run the Tier 0 plan. Decision C pauses before backfill when audit drops/flags images.
    await card.getByTestId('plan-approve-btn').click()
    await expect(card).toHaveAttribute('data-status', 'paused', { timeout: 45_000 })
    await expect(card.getByTestId('plan-audit-review-panel')).toBeVisible()
    await expect(card.getByTestId('plan-step-3')).toHaveAttribute('data-status', 'done')
    await expect(card.getByTestId('plan-step-4')).toHaveAttribute('data-status', 'pending')
    await expect(card.getByTestId('plan-step-3')).toContainText('1 drop')
    await expect(card.getByTestId('plan-audit-review-counts')).toContainText('1 drop')

    // Open Visual Audit Review modal, verify 1-line reasons, stable order (Finding 9),
    // and live Plan Card count sync (Finding 4).
    await card.getByTestId('plan-review-audit-btn').click()
    const modal = page.getByRole('dialog', { name: 'Visual audit review' })
    await expect(modal).toBeVisible()
    await expect(modal).toContainText('Strong red color cast outlier')

    const itemLocators = modal.locator('[data-verdict]')
    const orderBefore = await itemLocators.evaluateAll((els) =>
      els.map((el) => el.getAttribute('data-testid')),
    )
    expect(orderBefore.length).toBe(3)

    const droppedCard = modal.locator('[data-verdict="drop"]').first()
    await expect(droppedCard).toBeVisible()
    await droppedCard.getByRole('button', { name: 'Keep' }).click()
    await expect(modal).toContainText('overridden')
    await expect(modal).toContainText('0 drop')

    // Finding 9: overridden row does not jump to the end of the list.
    const orderAfter = await itemLocators.evaluateAll((els) =>
      els.map((el) => el.getAttribute('data-testid')),
    )
    expect(orderAfter).toEqual(orderBefore)

    await modal.getByRole('button', { name: 'Close' }).click()
    await expect(modal).toHaveCount(0)

    // Finding 4: Plan Card counts synced immediately with the override.
    await expect(card.getByTestId('plan-audit-review-counts')).toContainText('0 drop')
    await expect(card.getByTestId('plan-step-3')).toContainText('0 drop')

    // Reset the override so backfill actually replaces the dropped red image.
    await card.getByTestId('plan-review-audit-btn').click()
    await expect(modal).toBeVisible()
    await modal.getByRole('button', { name: 'Reset' }).click()
    await expect(modal).toContainText('1 drop')
    await modal.getByRole('button', { name: 'Close' }).click()
    await expect(card.getByTestId('plan-audit-review-counts')).toContainText('1 drop')

    // Continue to Backfill -> completes all 5 steps.
    await card.getByTestId('plan-resume-btn').click()
    await expect(card).toHaveAttribute('data-status', 'completed', { timeout: 45_000 })
    for (let i = 0; i < 5; i++) {
      await expect(card.getByTestId(`plan-step-${i}`)).toHaveAttribute('data-status', 'done')
    }
    await expect(card.getByTestId('plan-step-4')).toContainText('replaced 1 dropped')

    // Async completion wakeup appended an assistant summary message automatically.
    await expect(page.getByTestId('chat-reply')).toHaveCount(3, { timeout: 20_000 })

    // Decision C: after backfill has run, the audit modal is read-only with a lock banner.
    await card.getByTestId('plan-review-audit-btn').click()
    await expect(modal).toBeVisible()
    await expect(modal.getByTestId('audit-overrides-locked')).toBeVisible()
    await expect(modal.locator('[data-testid^="audit-override-"]')).toHaveCount(0)
    await modal.getByRole('button', { name: 'Close' }).click()

    // Save the final emitted set as a label directly from the Plan Card and verify images got it.
    await card.getByTestId('plan-save-label-toggle-4').click()
    await card.getByTestId('plan-save-label-input').fill('plan-final-set')
    await card.getByTestId('plan-save-label-confirm').click()
    await expect(card.getByTestId('plan-save-label-input')).toHaveCount(0)

    const labels = (await (await request.get('/api/v1/labels/')).json()) as {
      id: string
      name: string
    }[]
    const finalLabel = labels.find((l) => l.name === 'plan-final-set')
    expect(finalLabel).toBeTruthy()
    const imgs = (await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
    ).json()) as { label_ids?: string[] }[]
    expect(imgs.filter((im) => (im.label_ids ?? []).includes(finalLabel!.id)).length).toBe(3)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
    const labels = (await (await request.get('/api/v1/labels/')).json()) as { id: string; name: string }[]
    const created = labels.find((l) => l.name === 'plan-final-set')
    if (created) await request.delete(`/api/v1/labels/${created.id}`)
  }
})

test('plan-and-run: budget-capped plan pauses on cap, raises cap on Plan Card, and resumes cleanly', async ({
  page,
  request,
}) => {
  const name = `e2e-plan-budget-${Date.now()}`
  const providerId = await createProbedProvider(request, name, { billed: true })
  const ds = await createDatasetViaApi(request, name)
  try {
    await uploadPng(request, ds.id, 'r1.png', solidPng(220, 30, 30))
    await uploadPng(request, ds.id, 'g1.png', solidPng(30, 200, 50))
    await uploadPng(request, ds.id, 'b1.png', solidPng(30, 60, 220))

    const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(chatRes.status(), await chatRes.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:plan-audit]] Audit these 3 images.')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').first()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const card = reply.getByTestId('plan-card')
    await expect(card).toHaveAttribute('data-status', 'draft')

    // Set a tiny per-plan cap so visual_audit hits paused_budget after the first image.
    await card.getByTestId('plan-draft-budget-input').fill('10')
    await card.getByTestId('plan-approve-btn').click()

    await expect(card).toHaveAttribute('data-status', 'paused_budget', { timeout: 30_000 })
    // Step 0 (make_set) is already done and will not re-run.
    await expect(card.getByTestId('plan-step-0')).toHaveAttribute('data-status', 'done')
    await expect(card.getByTestId('plan-pause-reason')).toBeVisible()

    // Raise the cap directly on the Plan Card and resume to completion.
    await card.getByTestId('plan-extend-budget-input').fill('200000')
    await card.getByTestId('plan-resume-extend-btn').click()

    await expect(card).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
    await expect(card.getByTestId('plan-step-1')).toHaveAttribute('data-status', 'done')
    await expect(card.getByTestId('plan-step-1')).toContainText('1 drop')
    await expect(card.getByTestId('plan-step-1')).toContainText('1 flag')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('plan-and-run: Tier 1 double opt-in via Settings -> Analyst, pre-plan snapshot, and per-step Undo', async ({
  page,
  request,
}) => {
  const name = `e2e-plan-tier1-${Date.now()}`
  const providerId = await createProbedProvider(request, name)
  const ds = await createDatasetViaApi(request, name)
  await withThresholdOverrides(
    request,
    {
      versioning_mode: 'manual',
      analyst_snapshot_before_action: true,
      analyst_plan_allow_tier1: false,
      analyst_plan_budget_tokens: 500_000,
    },
    async () => {
      try {
        await uploadPng(request, ds.id, 't1.png', solidPng(20, 180, 90))
        await uploadPng(request, ds.id, 't2.png', solidPng(50, 90, 210))

        const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
          data: { provider_id: providerId },
        })
        expect(chatRes.status(), await chatRes.text()).toBe(201)

        await page.goto(`/datasets/${ds.id}/chat`)
        const box = page.getByLabel('Message')
        await box.fill('[[fake:plan-tier1]] Pick 2 images and label them plan-curated.')
        await box.press('Enter')

        const reply = page.getByTestId('chat-reply').first()
        await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
        const card = reply.getByTestId('plan-card')
        await expect(card).toHaveAttribute('data-status', 'draft')

        // Global setting is OFF: checkbox is disabled, hint points to Settings -> Analyst,
        // and Approve & Run is disabled. Finding 8: Tier 1 action details are shown beside checkbox.
        await expect(card.getByTestId('plan-tier1-checkbox')).toBeDisabled()
        await expect(card.getByTestId('plan-tier1-disabled-hint')).toContainText('Settings → Analyst')
        await expect(card.getByTestId('plan-tier1-steps-summary')).toContainText('plan-curated')
        await expect(card.getByTestId('plan-step-details-1')).toContainText('plan-curated')
        await expect(card.getByTestId('plan-approve-btn')).toBeDisabled()

        // Navigate to Settings -> Analyst, change plan budget, and enable Tier 1.
        await page.goto('/settings')
        await page.getByRole('button', { name: 'Analyst', exact: true }).click()
        const planSettings = page.getByTestId('analyst-plan-settings')
        await expect(planSettings).toBeVisible()

        const budgetInput = planSettings.getByLabel('Default per-plan budget (tokens)')
        await budgetInput.fill('300000')
        await budgetInput.blur()
        await planSettings.getByRole('button', { name: 'Save plan budget' }).click()
        await expect(planSettings.getByRole('button', { name: 'Save plan budget' })).toBeDisabled()

        const tier1Toggle = planSettings.getByRole('checkbox')
        await expect(tier1Toggle).not.toBeChecked()
        await Promise.all([
          page.waitForResponse(
            (r) =>
              r.url().includes('/api/v1/settings/thresholds') &&
              r.request().method() === 'PATCH' &&
              r.status() === 200,
          ),
          tier1Toggle.check(),
        ])
        await expect(tier1Toggle).toBeChecked()

        // Verify persistence across reload.
        await page.reload()
        await page.getByRole('button', { name: 'Analyst', exact: true }).click()
        await expect(page.getByTestId('analyst-plan-settings').getByRole('checkbox')).toBeChecked()

        // Back in chat: Tier 1 checkbox is enabled, STILL starts unchecked, and Approve stays
        // disabled until ticked.
        await page.goto(`/datasets/${ds.id}/chat`)
        const cardAfter = page.getByTestId('plan-card').first()
        const optInBox = cardAfter.getByTestId('plan-tier1-checkbox')
        await expect(optInBox).toBeEnabled()
        await expect(optInBox).not.toBeChecked()
        await expect(cardAfter.getByTestId('plan-approve-btn')).toBeDisabled()

        await optInBox.check()
        await expect(cardAfter.getByTestId('plan-approve-btn')).toBeEnabled()
        await cardAfter.getByTestId('plan-approve-btn').click()

        await expect(cardAfter).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
        await expect(cardAfter.getByTestId('plan-pre-snapshot')).toBeVisible()
        await expect(cardAfter.getByTestId('plan-step-undo-1')).toBeVisible()

        // Verify label was applied to both images.
        const labelsBefore = (await (await request.get('/api/v1/labels/')).json()) as {
          id: string
          name: string
        }[]
        const curatedLabel = labelsBefore.find((l) => l.name === 'plan-curated')
        expect(curatedLabel).toBeTruthy()
        const imgsBefore = (await (
          await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
        ).json()) as { label_ids?: string[] }[]
        expect(imgsBefore.filter((im) => (im.label_ids ?? []).includes(curatedLabel!.id)).length).toBe(2)

        // Click Undo directly on the Plan Card step and confirm labels are reversed.
        await cardAfter.getByTestId('plan-step-undo-1').click()
        await expect(cardAfter.getByTestId('plan-step-undone-1')).toBeVisible({ timeout: 15_000 })

        const imgsAfter = (await (
          await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
        ).json()) as { label_ids?: string[] }[]
        expect(imgsAfter.filter((im) => (im.label_ids ?? []).includes(curatedLabel!.id)).length).toBe(0)
      } finally {
        await request.delete(`/api/v1/providers/${providerId}`)
        const left = (await (await request.get('/api/v1/labels/')).json()) as { id: string; name: string }[]
        const leftover = left.find((l) => l.name === 'plan-curated')
        if (leftover) await request.delete(`/api/v1/labels/${leftover.id}`)
      }
    },
  )
})

test('plan-and-run: calibration hitting token cap on slow summary shows cap controls, blocks modal promote, and raises cap cleanly', async ({
  page,
  request,
}) => {
  test.setTimeout(90_000)
  const name = `e2e-plan-cal-cap-${Date.now()}`
  const providerId = await createProbedProvider(request, name, { billed: true })
  const ds = await createDatasetViaApi(request, name)
  try {
    // Upload 61 tiny PNGs (> 60 calibration threshold) in quick batches so tag_attributes pauses for calibration.
    const green = solidPng(30, 190, 60)
    const blue = solidPng(40, 80, 210)
    for (let start = 0; start < 61; start += 15) {
      const batch: Promise<void>[] = []
      for (let i = start; i < Math.min(61, start + 15); i++) {
        batch.push(uploadPng(request, ds.id, `img_${String(i).padStart(2, '0')}.png`, i % 2 === 0 ? green : blue))
      }
      await Promise.all(batch)
    }

    const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(chatRes.status(), await chatRes.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:plan-cal-cap]] Tag all images with calibration.')
    await box.press('Enter')

    const firstReply = page.getByTestId('chat-reply').first()
    await expect(firstReply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const card = firstReply.getByTestId('plan-card')
    await expect(card).toHaveAttribute('data-status', 'draft')

    // 2,000-token cap: stays under cap during 3-image calibration (~150 tokens), then
    // crosses cap when the slow summary reply bills 3,500 tokens.
    await card.getByTestId('plan-draft-budget-input').fill('2000')
    await card.getByTestId('plan-approve-btn').click()

    await expect(card).toHaveAttribute('data-status', 'awaiting_calibration', { timeout: 45_000 })
    // Finding 3: slow summary arrives automatically without reload and pushes tokens_used past cap.
    await expect(page.getByTestId('chat-reply').nth(1)).toContainText(
      'Slow plan summary arrived cleanly after pause.',
      { timeout: 25_000 },
    )

    // Finding 1: Plan Card exposes cap extension controls in awaiting_calibration.
    await expect(card.getByTestId('plan-extend-budget-input')).toBeVisible({ timeout: 15_000 })
    await expect(card.getByTestId('plan-promote-calibration-btn')).toContainText('Raise cap')

    // Calibration modal disables Promote with inline reason while cap is reached.
    await card.getByTestId('plan-review-calibration-btn').click()
    const calModal = page.getByRole('dialog', { name: 'Calibration review' })
    await expect(calModal).toBeVisible()
    await expect(calModal.getByTestId('calibration-promote-btn')).toBeDisabled()
    await expect(calModal.getByTestId('calibration-promote-blocked')).toContainText('token cap')
    await calModal.getByRole('button', { name: 'Close' }).click()

    // Raise cap & Run Full directly on the Plan Card -> full tagging completes cleanly.
    await card.getByTestId('plan-extend-budget-input').fill('500000')
    await card.getByTestId('plan-promote-calibration-btn').click()
    await expect(card).toHaveAttribute('data-status', 'completed', { timeout: 60_000 })
    await expect(card.getByTestId('plan-step-1')).toHaveAttribute('data-status', 'done')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('plan-and-run: Export this Set from a make_set step previews all N images', async ({
  page,
  request,
}) => {
  const name = `e2e-plan-make-set-${Date.now()}`
  const providerId = await createProbedProvider(request, name)
  const ds = await createDatasetViaApi(request, name)
  try {
    await uploadPng(request, ds.id, 'm1.png', solidPng(20, 180, 90))
    await uploadPng(request, ds.id, 'm2.png', solidPng(50, 90, 210))
    await uploadPng(request, ds.id, 'm3.png', solidPng(180, 140, 40))
    // ExportPage defaults "Captioned only" to checked, so caption all 3 images so the
    // preview reflects only the image_set filter (without image_set_part).
    const listed = (await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
    ).json()) as { id: string; filename: string }[]
    for (const img of listed) {
      const put = await request.put(`/api/v1/captions/image/${img.id}`, {
        data: { caption_text: `caption for ${img.filename}`, caption_style: 'natural' },
      })
      expect(put.status(), await put.text()).toBe(200)
    }

    const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(chatRes.status(), await chatRes.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:plan-make-set]] Build a 3-image fixed set.')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').first()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const card = reply.getByTestId('plan-card')
    await card.getByTestId('plan-approve-btn').click()
    await expect(card).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })

    // Finding 2: Export this Set omits image_set_part for make_set so Export preview counts all 3.
    await card.getByTestId('plan-export-set-0').click()
    const exportPane = page.getByTestId('pane-leaf').nth(1)
    const willExportCard = exportPane.locator('.stat-card', { hasText: 'Will export' })
    await expect(willExportCard.locator('.sv')).toHaveText('3', { timeout: 15_000 })
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('plan-and-run: slow summary after audit-review pause shows Writing summary and arrives without reload', async ({
  page,
  request,
}) => {
  const name = `e2e-plan-slow-pause-${Date.now()}`
  const providerId = await createProbedProvider(request, name)
  const ds = await createDatasetViaApi(request, name)
  try {
    // 2 red + 1 blue + 1 green so any 3-image quota pick out of 4 includes at least 1 red
    // image, guaranteeing a drop in visual_audit and triggering the Decision C review pause.
    await uploadPng(request, ds.id, 'r1.png', solidPng(220, 30, 30))
    await uploadPng(request, ds.id, 'r2.png', solidPng(230, 25, 25))
    await uploadPng(request, ds.id, 'b1.png', solidPng(30, 60, 220))
    await uploadPng(request, ds.id, 'g1.png', solidPng(30, 200, 50))

    const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(chatRes.status(), await chatRes.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:plan-slow-pause]] Select 3 images and audit for red outliers.')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').first()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const card = reply.getByTestId('plan-card')
    await card.getByTestId('plan-approve-btn').click()

    await expect(card).toHaveAttribute('data-status', 'paused', { timeout: 45_000 })
    // Finding 3: Writing summary badge appears while the slow paused summary is in flight,
    // then the complete summary arrives automatically without reloading.
    await expect(card.getByTestId('plan-wakeup-pending')).toBeVisible({ timeout: 5_000 })
    await expect(page.getByTestId('chat-reply').nth(1)).toContainText(
      'Slow plan summary arrived cleanly after pause.',
      { timeout: 20_000 },
    )
    await expect(card.getByTestId('plan-wakeup-pending')).toHaveCount(0, { timeout: 10_000 })
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('plan-and-run: Tier 1 caption edit shows exact draft details, refreshes open detail pane, and reports skipped captions on Undo', async ({
  page,
  request,
}) => {
  const name = `e2e-plan-caption-edit-${Date.now()}`
  const providerId = await createProbedProvider(request, name)
  const ds = await createDatasetViaApi(request, name)
  await withThresholdOverrides(
    request,
    {
      versioning_mode: 'manual',
      analyst_snapshot_before_action: true,
      analyst_plan_allow_tier1: true,
    },
    async () => {
      try {
        await uploadPng(request, ds.id, 'c1.png', solidPng(30, 180, 90))
        await uploadPng(request, ds.id, 'c2.png', solidPng(50, 90, 210))
        const listed = (await (
          await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
        ).json()) as { id: string; filename: string }[]
        const img1 = listed.find((i) => i.filename === 'c1.png')!
        const img2 = listed.find((i) => i.filename === 'c2.png')!
        for (const [id, text] of [
          [img1.id, 'a cat on a mat'],
          [img2.id, 'another cat here'],
        ]) {
          const put = await request.put(`/api/v1/captions/image/${id}`, {
            data: { caption_text: text, caption_style: 'natural' },
          })
          expect(put.status(), await put.text()).toBe(200)
        }

        const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
          data: { provider_id: providerId },
        })
        expect(chatRes.status(), await chatRes.text()).toBe(201)

        // Open image 1 detail view and open Analyst chat beside it in split view.
        await page.goto(`/datasets/${ds.id}/image/${img1.id}`)
        const captionBox = page.getByPlaceholder('Natural language description', { exact: false })
        await expect(captionBox).toHaveValue('a cat on a mat')

        await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
        const panes = page.getByTestId('pane-leaf')
        await expect(panes).toHaveCount(2)
        const chatPane = panes.nth(1)

        const msgBox = chatPane.getByLabel('Message')
        await msgBox.fill('[[fake:plan-caption-edit]] Replace cat with dog in captions.')
        await msgBox.press('Enter')

        const reply = chatPane.getByTestId('chat-reply').first()
        await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
        const card = reply.getByTestId('plan-card')
        await expect(card).toHaveAttribute('data-status', 'draft')

        // Finding 8: exact server-authored action/args/scope shown on step row and beside Tier 1 checkbox
        // even though the model's step title is generic ("Update captions").
        await expect(card.getByTestId('plan-step-details-0')).toContainText('cat')
        await expect(card.getByTestId('plan-step-details-0')).toContainText('dog')
        await expect(card.getByTestId('plan-tier1-steps-summary')).toContainText('cat')
        await expect(card.getByTestId('plan-tier1-steps-summary')).toContainText('dog')

        await card.getByTestId('plan-tier1-checkbox').check()
        await card.getByTestId('plan-approve-btn').click()
        await expect(card).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })

        // Finding 5: open detail pane's caption refreshes automatically without reloading.
        await expect(panes.nth(0).getByPlaceholder('Natural language description', { exact: false })).toHaveValue(
          'a dog on a mat',
          { timeout: 15_000 },
        )

        // Manually edit image 2's caption so Undo skips it and returns an undo_summary noting the skip.
        const manualEdit = await request.put(`/api/v1/captions/image/${img2.id}`, {
          data: { caption_text: 'hand edited caption', caption_style: 'natural' },
        })
        expect(manualEdit.status(), await manualEdit.text()).toBe(200)

        // Finding 11: clicking Undo shows undo_summary naming the skipped caption and restores image 1.
        await card.getByTestId('plan-step-undo-0').click()
        await expect(card.getByTestId('plan-step-undone-0')).toBeVisible({ timeout: 15_000 })
        await expect(card.getByTestId('plan-step-undo-summary-0')).toContainText(/skipped|left/i)
        await expect(panes.nth(0).getByPlaceholder('Natural language description', { exact: false })).toHaveValue(
          'a cat on a mat',
          { timeout: 15_000 },
        )
      } finally {
        await request.delete(`/api/v1/providers/${providerId}`)
      }
    },
  )
})

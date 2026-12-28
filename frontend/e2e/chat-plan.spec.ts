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

test('plan-and-run: Tier 0 curation chain runs end-to-end with visual audit review and backfill', async ({
  page,
  request,
}) => {
  const name = `e2e-plan-tier0-${Date.now()}`
  const providerId = await createProbedProvider(request, name)
  const ds = await createDatasetViaApi(request, name)
  try {
    // 2 character images (red + blue) and 2 scenery images (2x green).
    // Quota selects 2 character (both red & blue) + 1 scenery (1 green), leaving 1 green runner-up.
    // Visual audit drops the red image; backfill replaces it with the green runner-up.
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

    // Approve & Run the Tier 0 plan.
    await card.getByTestId('plan-approve-btn').click()
    await expect(card).toHaveAttribute('data-status', 'completed', { timeout: 45_000 })

    // All 5 steps completed, including visual audit drop + immutable backfill.
    for (let i = 0; i < 5; i++) {
      await expect(card.getByTestId(`plan-step-${i}`)).toHaveAttribute('data-status', 'done')
    }
    await expect(card.getByTestId('plan-step-3')).toContainText('1 drop')
    await expect(card.getByTestId('plan-step-4')).toContainText('replaced 1 dropped')

    // Async completion wakeup appended an assistant summary message automatically.
    await expect(page.getByTestId('chat-reply')).toHaveCount(2, { timeout: 20_000 })

    // Open Visual Audit Review modal, verify 1-line reasons, and override the dropped image to Keep.
    await card.getByTestId('plan-review-audit-btn').click()
    const modal = page.getByRole('dialog', { name: 'Visual audit review' })
    await expect(modal).toBeVisible()
    await expect(modal).toContainText('Strong red color cast outlier')
    const droppedCard = modal.locator('[data-verdict="drop"]').first()
    await expect(droppedCard).toBeVisible()
    await droppedCard.getByRole('button', { name: 'Keep' }).click()
    await expect(modal).toContainText('overridden')
    await expect(modal).toContainText('0 drop')
    await modal.getByRole('button', { name: 'Close' }).click()
    await expect(modal).toHaveCount(0)

    // Save the final emitted set as a label directly from the Plan Card.
    await card.getByTestId('plan-save-label-toggle-4').click()
    await card.getByTestId('plan-save-label-input').fill('plan-final-set')
    await card.getByTestId('plan-save-label-confirm').click()
    await expect(card.getByTestId('plan-save-label-input')).toHaveCount(0)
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
    const labels = (await (await request.get('/api/v1/labels/')).json()) as { id: string; name: string }[]
    const created = labels.find((l) => l.name === 'plan-final-set')
    if (created) await request.delete(`/api/v1/labels/${created.id}`)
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
        // and Approve & Run is disabled.
        await expect(card.getByTestId('plan-tier1-checkbox')).toBeDisabled()
        await expect(card.getByTestId('plan-tier1-disabled-hint')).toContainText('Settings → Analyst')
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

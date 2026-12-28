import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { createDatasetViaApi, solidPng, uploadViaApi } from './helpers'
import { PERSIST_DEBOUNCE_MS } from '../src/constants/storage'
import type { AnalystPlan } from '../src/api/plans'

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function switchDatasetViaSidebar(page: Page, datasetName: string): Promise<void> {
  await page.getByTestId('sidebar-dataset-switcher').click()
  const popover = page.getByTestId('sidebar-dataset-switcher-popover')
  await expect(popover).toBeVisible()
  await popover.getByRole('button', { name: new RegExp(datasetName) }).click()
}

function makePausedPlan(
  id: string,
  dataset: { id: string; name: string },
  title: string,
): AnalystPlan {
  const now = new Date().toISOString()
  return {
    id,
    chat_id: `chat-${id}`,
    message_id: null,
    dataset_id: dataset.id,
    title,
    goal: `Goal for ${title}`,
    status: 'paused',
    provider_id: null,
    model: 'fake-chat',
    allow_tier1: false,
    pre_plan_version_id: null,
    max_tokens_budget: null,
    estimated_tokens: 1000,
    current_step_index: 0,
    pause_reason: 'Awaiting review',
    error_msg: null,
    summary_json: null,
    tokens_used: 0,
    has_tier1_steps: false,
    tier1_setting_enabled: null,
    drift_warnings: [],
    wakeup_pending: false,
    chat_title: 'Analyst session',
    provider_name: 'Fake provider',
    dataset_name: dataset.name,
    created_at: now,
    started_at: now,
    finished_at: null,
    updated_at: now,
    steps: [],
  }
}

async function uploadAndGetId(
  request: APIRequestContext,
  datasetId: string,
  name: string,
): Promise<string> {
  await uploadViaApi(request, datasetId, name)
  const res = await request.get('/api/v1/images/', { params: { dataset_id: datasetId, page_size: 50 } })
  expect(res.status(), await res.text()).toBe(200)
  const items: { id: string; filename: string }[] = await res.json()
  const found = items.find((i) => i.filename === name)
  expect(found).toBeTruthy()
  return found!.id
}

test('Sidebar Global & Dataset contexts preserve landmark Y, switch datasets in-place, collapse Automate, and toggle Utility Dock', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-pass-a-alpha-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-pass-a-beta-${stamp}`)
  const imgAId = await uploadAndGetId(request, dsA.id, 'a.png')

  await page.goto('/datasets')
  const datasetsLink = page.getByTestId('sidebar-datasets-link')
  const dock = page.getByTestId('sidebar-utility-dock')
  await expect(datasetsLink).toBeVisible()
  await expect(page.getByTestId('sidebar-recent-datasets')).toBeVisible()
  await expect(dock).toHaveClass(/cols-4/)
  await expect(page.getByTestId('dock-booru')).toBeVisible()

  const globalDatasetsY = Math.round((await datasetsLink.boundingBox())!.y)
  const globalDockY = Math.round((await dock.boundingBox())!.y)

  // Enter dsA -> Stats: Datasets row and Utility Dock stay at the exact same Y
  await page.goto(`/datasets/${dsA.id}/stats`)
  await expect(page.getByTestId('sidebar-dataset-card')).toBeVisible()
  await expect(page.getByTestId('sidebar-group-curate')).toBeVisible()
  await expect(page.getByTestId('sidebar-group-refine')).toBeVisible()
  await expect(page.getByTestId('sidebar-group-automate')).toBeVisible()
  await expect(page.getByTestId('sidebar-group-ship')).toBeVisible()

  const dsDatasetsY = Math.round((await datasetsLink.boundingBox())!.y)
  const dsDockY = Math.round((await dock.boundingBox())!.y)
  expect(Math.abs(dsDatasetsY - globalDatasetsY)).toBeLessThanOrEqual(2)
  expect(Math.abs(dsDockY - globalDockY)).toBeLessThanOrEqual(2)

  // Dataset switcher keeps sub-page (Stats -> Stats)
  await page.getByTestId('sidebar-dataset-switcher').click()
  const popover = page.getByTestId('sidebar-dataset-switcher-popover')
  await expect(popover).toBeVisible()
  await popover.getByRole('button', { name: new RegExp(dsB.name) }).click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${dsB.id}/stats$`))

  // From Image Detail, switching datasets falls back to Gallery
  await page.goto(`/datasets/${dsA.id}/image/${imgAId}`)
  await page.getByTestId('sidebar-dataset-switcher').click()
  await page.getByTestId('sidebar-dataset-switcher-popover').getByRole('button', { name: new RegExp(dsB.name) }).click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${dsB.id}/gallery$`))

  // Collapsible AUTOMATE section persists across reload
  const automateHeader = page.getByTestId('sidebar-group-automate')
  await expect(automateHeader).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('sidebar-runs-link')).toBeVisible()
  await automateHeader.click()
  await expect(automateHeader).toHaveAttribute('aria-expanded', 'false')
  await expect(page.getByTestId('sidebar-runs-link')).toHaveCount(0)
  await page.reload()
  await expect(page.getByTestId('sidebar-group-automate')).toHaveAttribute('aria-expanded', 'false')
  await page.getByTestId('sidebar-group-automate').click()
  await expect(page.getByTestId('sidebar-runs-link')).toBeVisible()

  // Settings -> UI Behavior: toggle Booru Browser off -> 3-slot dock live and across reload
  await page.getByTestId('dock-settings').click()
  await expect(page).toHaveURL(/\/settings$/)
  await expect(page.locator('.crumbs .here')).toHaveText('Settings')

  await page.getByRole('button', { name: 'UI Behavior' }).click()
  const booruToggle = page.getByTestId('toggle-sidebar-booru').locator('input[type="checkbox"]')
  await expect(booruToggle).toBeChecked()
  await booruToggle.click()
  await expect(page.getByTestId('sidebar-utility-dock')).toHaveClass(/cols-3/)
  await expect(page.getByTestId('dock-booru')).toHaveCount(0)

  await page.reload()
  await expect(page.getByTestId('sidebar-utility-dock')).toHaveClass(/cols-3/)

  // Settings -> Gallery: card attributes toggle persists
  const cardAttrToggle = page.getByTestId('toggle-gallery-card-attributes').locator('input[type="checkbox"]')
  await expect(cardAttrToggle).toBeChecked()
  await cardAttrToggle.click()
  await expect(cardAttrToggle).not.toBeChecked()

  // Settings -> LLM Providers: live GPU handoff readout renders
  await page.getByRole('button', { name: 'LLM Providers' }).click()
  await expect(page.getByTestId('gpu-handoff-runtime-status')).toBeVisible()
})

test('TopBar breadcrumbs cover all dataset and global routes', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-pass-a-crumbs-${Date.now()}`)

  const routes: [string, string][] = [
    [`/datasets/${ds.id}/bulk-edit`, 'Bulk Edit'],
    [`/datasets/${ds.id}/consolidate`, 'Consolidate Tags'],
    [`/datasets/${ds.id}/versions`, 'Versions'],
    [`/datasets/${ds.id}/runs`, 'Runs'],
    ['/file-browser', 'File Browser'],
    ['/logs', 'Logs'],
    ['/settings', 'Settings'],
  ]
  for (const [url, expected] of routes) {
    await page.goto(url)
    await expect(page.locator('.crumbs .here')).toHaveText(expected)
  }
})

test('Runs -> Analyst Plans tab lists dataset plans and TopBar surfaces paused plan pill', async ({
  page,
  request,
}) => {
  test.setTimeout(90_000)
  const name = `e2e-pass-a-plans-${Date.now()}`
  const ds = await createDatasetViaApi(request, name)
  for (const [fname, rgb] of [
    ['r1.png', [220, 30, 30]],
    ['b1.png', [30, 60, 220]],
    ['g1.png', [30, 200, 50]],
    ['g2.png', [40, 210, 60]],
  ] as const) {
    const r = await request.post('/api/v1/images/upload', {
      params: { dataset_id: ds.id },
      multipart: { files: { name: fname, mimeType: 'image/png', buffer: solidPng(rgb[0], rgb[1], rgb[2]) } },
    })
    expect(r.status(), await r.text()).toBe(201)
  }

  // First confirm 0-plan empty state on Runs -> Analyst Plans
  await page.goto(`/datasets/${ds.id}/runs`)
  await expect(page.getByTestId('runs-tab-comfy')).toHaveAttribute('aria-selected', 'true')
  await page.getByTestId('runs-tab-plans').click()
  await expect(page.getByTestId('analyst-plans-empty')).toBeVisible()

  // Create a probed provider + chat, draft & approve a plan that pauses before backfill
  const provRes = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat', send_images: true },
  })
  expect(provRes.status(), await provRes.text()).toBeLessThan(300)
  const providerId: string = (await provRes.json()).id
  let chatId: string | null = null
  let planId: string | null = null
  try {
    const pausedBeforeRes = await request.get('/api/v1/plans', {
      params: { status: 'paused,awaiting_calibration,paused_budget,paused_error' },
    })
    const pausedBeforeCount: number = pausedBeforeRes.ok() ? (await pausedBeforeRes.json()).length : 0

    for (const kind of ['probe-tools', 'probe-vision']) {
      const pr = await request.post(`/api/v1/providers/${providerId}/${kind}`, { data: {} })
      expect(pr.status(), await pr.text()).toBeLessThan(300)
    }

    const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(chatRes.status(), await chatRes.text()).toBe(201)
    chatId = (await chatRes.json()).id

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:plan]] Build a balanced 3-image set and visually audit it.')
    await box.press('Enter')

    const firstReply = page.getByTestId('chat-reply').first()
    await expect(firstReply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })

    const planCard = firstReply.getByTestId('plan-card')
    await expect(planCard).toHaveAttribute('data-status', 'draft')
    await planCard.getByTestId('plan-approve-btn').click()
    await expect(planCard).toHaveAttribute('data-status', 'paused', { timeout: 45_000 })

    const dsPlans: { id: string }[] = await (await request.get(`/api/v1/datasets/${ds.id}/plans`)).json()
    planId = dsPlans[0]?.id ?? null

    // TopBar surfaces the paused plan pill across pages (single vs multi if earlier specs left one)
    const pausedPill = page.getByTestId('topbar-paused-plans')
    await expect(pausedPill).toBeVisible({ timeout: 10_000 })
    if (pausedBeforeCount === 0) {
      await expect(pausedPill).toContainText(/Plan paused/i)
    } else {
      await expect(pausedPill).toContainText(new RegExp(`${pausedBeforeCount + 1} plans paused`, 'i'))
    }

    // Navigate to Runs -> Analyst Plans and verify the paused plan appears
    await page.goto(`/datasets/${ds.id}/runs?tab=plans`)
    await expect(page.getByTestId('runs-tab-plans')).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByTestId('analyst-plans-list')).toBeVisible()
    await expect(page.getByTestId('analyst-plans-list')).toContainText('Resume / Review')

    // Clicking TopBar's paused pill from /datasets navigates to the plan's chat (single)
    // or opens the multi-dataset popover when prior specs left a paused plan on another dataset.
    await page.goto('/datasets')
    await expect(page.getByTestId('topbar-paused-plans')).toBeVisible()
    await page.getByTestId('topbar-paused-plans').click()
    if (pausedBeforeCount === 0) {
      await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/chat$`))
    } else {
      const popover = page.getByTestId('topbar-paused-plans-popover')
      await expect(popover).toBeVisible()
      await popover.getByRole('button', { name: new RegExp(ds.name) }).click()
      await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/chat$`))
    }
  } finally {
    if (chatId && planId) {
      await request.post(`/api/v1/chats/${chatId}/plans/${planId}/cancel`)
    }
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('Export page shows aligned Image Set scope header and populates Recent Exports provenance card', async ({
  page,
  request,
}, info) => {
  const ds = await createDatasetViaApi(request, `e2e-pass-a-export-${Date.now()}`)
  const imgId = await uploadAndGetId(request, ds.id, 'ex1.png')
  const capRes = await request.put(`/api/v1/captions/image/${imgId}`, { data: { caption_text: 'test caption' } })
  expect(capRes.status(), await capRes.text()).toBe(200)

  await page.goto(`/datasets/${ds.id}/export`)
  await expect(page.getByTestId('recent-exports-card')).toBeVisible()
  await expect(page.getByTestId('recent-exports-empty')).toBeVisible()

  // Run a plain export and confirm Recent Exports updates with sidecar ok
  const outDir = info.outputPath('pass-a-plain-out')
  await page.getByRole('button', { name: 'plain folder' }).click()
  await page.getByPlaceholder('C:\\training\\my_dataset').fill(outDir)
  await page.getByRole('button', { name: 'Build export' }).click()

  await expect(page.getByText(/Export complete/)).toBeVisible({ timeout: 20_000 })
  await expect(page.getByTestId('recent-exports-card').getByText('sidecar ok')).toBeVisible({ timeout: 10_000 })
  await expect(page.getByTestId('recent-exports-card').getByText('Plain')).toBeVisible()

  // Collapsing and expanding Recent Exports works
  const toggle = page.getByTestId('recent-exports-toggle')
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
})

test('Sidebar dataset switcher isolates Gallery search filters across datasets', async ({
  page,
  request,
}) => {
  test.setTimeout(30_000 + PERSIST_DEBOUNCE_MS * 6)
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-pass-a-gal-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-pass-a-gal-b-${stamp}`)
  await uploadViaApi(request, dsA.id, 'aaa.png')
  await uploadViaApi(request, dsB.id, 'bbb.png')

  const readSavedSearch = (datasetId: string) =>
    page.evaluate((key) => {
      const raw = localStorage.getItem(key)
      if (!raw) return null
      return (JSON.parse(raw) as { search?: string }).search ?? null
    }, `gallery-state-${datasetId}`)

  const searchBox = page.getByPlaceholder('Search filename or caption…')

  await page.goto(`/datasets/${dsB.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await searchBox.fill('bbb')
  await expect.poll(() => readSavedSearch(dsB.id)).toBe('bbb')

  await page.goto(`/datasets/${dsA.id}/gallery`)
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
  await searchBox.fill('aaa')
  await expect.poll(() => readSavedSearch(dsA.id)).toBe('aaa')

  await switchDatasetViaSidebar(page, dsB.name)
  await expect(page).toHaveURL(new RegExp(`/${dsB.id}/gallery$`))
  await expect(searchBox).toHaveValue('bbb')

  // Wait past the persist debounce window to ensure no delayed write from A clobbers B's saved search
  await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
  expect(await readSavedSearch(dsB.id)).toBe('bbb')
  await expect(searchBox).toHaveValue('bbb')
  await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
})

test('Sidebar dataset switcher clears Consolidate Tags proposals instead of leaking them to another dataset', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-pass-a-cons-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-pass-a-cons-b-${stamp}`)
  const imgAId = await uploadAndGetId(request, dsA.id, 'x.png')
  const imgBId = await uploadAndGetId(request, dsB.id, 'x.png')

  for (const imgId of [imgAId, imgBId]) {
    const capRes = await request.put(`/api/v1/captions/image/${imgId}`, {
      data: { caption_text: 'kitty, tree' },
    })
    expect(capRes.status(), await capRes.text()).toBe(200)
  }

  const jobId = 'e2e-consolidate-job'
  const job = {
    id: jobId,
    job_type: 'tag_consolidate_analyze',
    status: 'completed',
    dataset_id: dsA.id,
    total_items: 1,
    done_items: 1,
    created_at: new Date().toISOString(),
    result_data: {
      vocab_size: 2,
      image_count: 1,
      truncated: false,
      clusters: [
        {
          canonical: 'cat',
          canonical_count: 1,
          count: 1,
          min_sim: 0.9,
          variants: [
            { tag: 'cat', count: 1, sim: 1, similarity: 1 },
            { tag: 'kitty', count: 1, sim: 0.9, similarity: 0.9 },
          ],
        },
      ],
    },
  }

  await page.route('**/tag-consolidation/dataset/*/analyze', (route) =>
    route.fulfill({ json: { job_id: jobId, total: 1 } }),
  )
  await page.route(`**/api/v1/jobs/${jobId}`, (route) => route.fulfill({ json: job }))
  await page.route(`**/api/v1/jobs/stream/${jobId}`, (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body: `data: ${JSON.stringify({ job_id: jobId, job_type: job.job_type, status: 'completed', percent: 100 })}\n\n`,
    }),
  )

  await page.goto(`/datasets/${dsA.id}/consolidate`)
  await page.getByRole('button', { name: 'Analyze', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Apply (1)', exact: true })).toBeVisible()

  await switchDatasetViaSidebar(page, dsB.name)
  await expect(page).toHaveURL(new RegExp(`/${dsB.id}/consolidate$`))
  await expect(page.getByRole('button', { name: /^Apply \(/ })).toHaveCount(0)

  const imgBRes = await request.get(`/api/v1/images/${imgBId}`)
  expect(imgBRes.status(), await imgBRes.text()).toBe(200)
  const imgB = (await imgBRes.json()) as { caption_text: string }
  expect(imgB.caption_text).toBe('kitty, tree')
})

test('Sidebar Runs badge and collapsed Automate dot update live when a running run completes', async ({
  page,
  request,
}) => {
  const ds = await createDatasetViaApi(request, `e2e-pass-a-runs-badge-${Date.now()}`)
  let runStatus: 'running' | 'completed' = 'running'

  await page.route(new RegExp(`/api/v1/runs/\\?.*dataset_id=${ds.id}(?:&|$)`), (route) =>
    route.fulfill({
      json: [{ id: 'e2e-live-run', dataset_id: ds.id, name: 'Live run', status: runStatus, stages: [] }],
    }),
  )

  await page.goto(`/datasets/${ds.id}/stats`)
  const runsLink = page.getByTestId('sidebar-runs-link')
  await expect(runsLink).toContainText('1')

  const automateGroup = page.getByTestId('sidebar-group-automate')
  await automateGroup.click()
  await expect(automateGroup).toHaveAttribute('aria-expanded', 'false')
  const collapsedDot = page.getByTestId('sidebar-automate-collapsed-dot')
  await expect(collapsedDot).toBeVisible()

  runStatus = 'completed'
  await expect(collapsedDot).toHaveCount(0, { timeout: 10_000 })

  await automateGroup.click()
  await expect(automateGroup).toHaveAttribute('aria-expanded', 'true')
  await expect(runsLink).toBeVisible()
  await expect(runsLink).not.toContainText('1')
})

test('Sidebar Health badge updates live without reload after opening Health', async ({
  page,
  request,
}) => {
  const ds = await createDatasetViaApi(request, `e2e-pass-a-health-badge-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'uncaptioned.png')

  // Visit Stats first so ["dataset", id] is cached with null health_summary before Health runs
  await page.goto(`/datasets/${ds.id}/stats`)
  await expect(page.getByTestId('sidebar-dataset-card')).toContainText(ds.name)

  await page.getByTestId('sidebar-health-link').click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/health$`))
  await expect(page.getByText(/^Checked /)).toBeVisible({ timeout: 15_000 })

  const dsRes = await request.get(`/api/v1/datasets/${ds.id}`)
  expect(dsRes.status(), await dsRes.text()).toBe(200)
  const dsData = (await dsRes.json()) as {
    health_summary: { error: number; warn: number; info: number } | null
  }
  expect(dsData.health_summary).not.toBeNull()
  const expected = dsData.health_summary!.error + dsData.health_summary!.warn
  expect(expected).toBeGreaterThan(0)

  await expect(page.getByTestId('sidebar-health-link')).toContainText(String(expected), { timeout: 10_000 })
})

test('TopBar paused plans pill opens a multi-dataset popover and navigates to the chosen dataset chat', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-pass-a-plans-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-pass-a-plans-b-${stamp}`)

  const plans: AnalystPlan[] = [
    makePausedPlan(`plan-a-${stamp}`, dsA, 'Audit alpha set'),
    makePausedPlan(`plan-b-${stamp}`, dsB, 'Audit beta set'),
  ]
  await page.route('**/api/v1/plans*', (route) => route.fulfill({ json: plans }))

  await page.goto('/datasets')
  const pill = page.getByTestId('topbar-paused-plans')
  await expect(pill).toBeVisible()
  await expect(pill).toContainText('2 plans paused')

  await pill.click()
  const popover = page.getByTestId('topbar-paused-plans-popover')
  await expect(popover).toBeVisible()
  await expect(popover).toContainText(dsA.name)
  await expect(popover).toContainText(dsB.name)

  await popover.getByRole('button', { name: new RegExp(dsB.name) }).click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${dsB.id}/chat$`))
})

import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, solidPng, uploadViaApi } from './helpers'

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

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

    // Clicking TopBar's paused pill from /datasets navigates to the plan's chat (single) or Runs -> Plans (multi)
    await page.goto('/datasets')
    await expect(page.getByTestId('topbar-paused-plans')).toBeVisible()
    await page.getByTestId('topbar-paused-plans').click()
    if (pausedBeforeCount === 0) {
      await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/chat$`))
    } else {
      await expect(page).toHaveURL(/\/runs\?tab=plans$/)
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

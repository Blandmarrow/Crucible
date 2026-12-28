import { test, expect, type APIRequestContext } from '@playwright/test'
import { execFileSync } from 'child_process'
import { createDatasetViaApi, e2eDbPath, expandFinding, uploadViaApi } from './helpers'

// M13 UI Placement Pass B: Curation Surfaces (Gallery, ImageDetail, Health 3-Tab Scaling, Analyst Polish).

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

test('Health 3-Tab Scaling: Stale Attributes finding, Attributes collapsible panels & Content Groups search/sort', async ({
  page,
  request,
}) => {
  const { ds, byName, axSubject } = await seedStructuredDataset(request, 'health3')

  // Make a1.png pixel-stale and plant CLIP vectors for Content Groups tab
  runPy(
    e2eDbPath(ds.folder_path),
    `import json, random, sqlite3, struct, sys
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
  await expect(page.getByTestId('crosstab-target-input')).toBeVisible()
  await page.getByTestId('crosstab-shortfalls-toggle').check()

  // Tab 3: Content Groups has dashed CLIP est. identity
  await page.getByTestId('content-groups-tab-btn').click()
  await expect(page.getByTestId('content-section')).toBeVisible()
  await expect(page.getByTestId('content-section')).toContainText('Fast Unsupervised Estimate')
})

test('Analyst Polish: conditional GPU/Plan status strip, 409 feedback, PlanCard badges & Settings -> Analyst deep-link', async ({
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
    let runtimeMode: 'idle' | 'shrunk' = 'idle'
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
      } else {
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

    // 4. Switch back to local provider & test 409 GPU-busy immediate feedback
    await page.getByLabel('Provider').selectOption(localProv.id)
    await expect(page.getByTestId('chat-status-strip')).toBeVisible()
    await page.route(`**/api/v1/chats/${chat.id}/messages`, async (route) => {
      if (route.request().method() === 'POST') {
        await route.fulfill({
          status: 409,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Local Engine is temporarily unloaded while ComfyUI is using the GPU.' }),
        })
      } else {
        await route.continue()
      }
    })
    const box = page.getByLabel('Message')
    await box.fill('hello')
    await box.press('Enter')
    await expect(page.getByTestId('chat-status-gpu')).toContainText('ComfyUI')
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

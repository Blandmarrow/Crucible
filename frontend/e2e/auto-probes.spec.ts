import { test, expect } from '@playwright/test'
import { execFileSync } from 'child_process'
import { createDatasetViaApi, e2eDbPath, uploadViaApi } from './helpers'

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

function setVisionProbe(db: string, providerId: string, payload: Record<string, unknown>) {
  const py = `import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("UPDATE openai_providers SET vision_probe = ? WHERE id = ?", (sys.argv[3], sys.argv[2]))
c.commit()`
  const python = process.platform === 'win32' ? 'python' : 'python3'
  execFileSync(python, ['-I', '-c', py, db, providerId, JSON.stringify(payload)])
}

test('settings Check all verifies tools, logprobs, and vision in one click', async ({ page, request }) => {
  const stamp = Date.now()
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-probe-all-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id

  try {
    await page.goto('/settings')
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()

    await expect(page.getByTestId(`provider-tools-${providerId}`).getByTestId('tool-check-verdict')).toHaveText('not checked')
    await expect(page.getByTestId(`provider-logprobs-${providerId}`).getByTestId('logprobs-check-verdict')).toHaveText('not checked')
    await expect(page.getByTestId(`provider-vision-${providerId}`).getByTestId('vision-check-verdict')).toHaveText('not checked')

    const btn = page.getByTestId(`provider-probe-all-${providerId}`)
    await expect(btn).toHaveText('Check all')
    await btn.click()

    await expect(page.getByTestId(`provider-tools-${providerId}`).getByTestId('tool-check-verdict')).toHaveText('supported', { timeout: 20_000 })
    await expect(page.getByTestId(`provider-logprobs-${providerId}`).getByTestId('logprobs-check-verdict')).toHaveText('returns logprobs', { timeout: 20_000 })
    await expect(page.getByTestId(`provider-vision-${providerId}`).getByTestId('vision-check-verdict')).toHaveText('sees images', { timeout: 20_000 })
    await expect(btn).toHaveText('Re-check all')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('check-on-first-use auto-probes caption check and analyst chat without manual checks', async ({ page, request }) => {
  const stamp = Date.now()
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-auto-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id

  try {
    const ds = await createDatasetViaApi(request, `e2e-auto-${stamp}`)
    await uploadViaApi(request, ds.id, 'a.png')
    const imgs: { id: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '10' } })
    ).json()
    await request.put(`/api/v1/captions/image/${imgs[0].id}`, { data: { caption_text: 'a red square' } })

    // 1) Caption check runs straight away on an unchecked model and updates both verdicts.
    await page.goto(`/datasets/${ds.id}/captioning`)
    await page.getByRole('tab', { name: 'Check captions' }).click()
    const panel = page.getByTestId('check-captions')
    await expect(panel.getByTestId('check-auto-probe-note')).toContainText('automatically')
    await panel.getByRole('button', { name: 'Check captions', exact: true }).click()
    await expect(panel.getByTestId('check-captions-result')).toContainText('1 yes', { timeout: 30_000 })
    await expect(panel.getByTestId('logprobs-check-verdict')).toHaveText('returns logprobs', { timeout: 10_000 })
    await expect(panel.getByTestId('vision-check-verdict')).toHaveText('sees images', { timeout: 10_000 })

    // 2) Analyst chat on the still-unprobed tool model auto-probes tools on the first message.
    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    const box = page.getByLabel('Message')
    await box.fill('Hello analyst')
    await box.press('Enter')
    await expect(page.getByTestId('chat-reply').last()).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    await expect.poll(async () => {
      const provs = await (await request.get('/api/v1/providers/')).json()
      const p = provs.find((x: { id: string }) => x.id === providerId)
      return p?.tools_probe?.['fake-vision']?.ok
    }, { timeout: 15_000 }).toBe(true)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('settings renders capped vision provider without crashing after lowering max_image_px', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const ds = await createDatasetViaApi(request, `e2e-capped-px-${stamp}`)
  const r = await request.post('/api/v1/providers/', {
    data: {
      name: `e2e-capped-px-${stamp}`,
      base_url: `${LLM}/v1`,
      default_model: 'fake-vision',
      max_image_px: 1024,
    },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id

  const pageErrors: Error[] = []
  page.on('pageerror', (err) => pageErrors.push(err))

  try {
    // Seed a capped vision verdict (max_image_px is null on capped entries) then lower max_image_px.
    setVisionProbe(e2eDbPath(ds.folder_path), providerId, {
      'fake-vision': {
        ok: true,
        checked_at: '2026-12-31T00:00:00+00:00',
        detail: 'Passed only at 256 px (1,024 px failed).',
        image_tokens: null,
        image_tokens_512: null,
        max_image_px: null,
        vision_regime: 'unmeasured',
        recommended_batch_mode: '1x1',
        probe_px: 256,
        capped_by_probe: true,
        failed_px: 1024,
      },
    })
    const patch = await request.patch(`/api/v1/providers/${providerId}`, {
      data: { max_image_px: 512 },
    })
    expect(patch.status(), await patch.text()).toBe(200)

    await page.goto('/settings')
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()

    const vision = page.getByTestId(`provider-vision-${providerId}`)
    const staleNote = vision.getByTestId('vision-check-stale-px')
    await expect(staleNote).toBeVisible()
    await expect(staleNote).toContainText('1,024')
    await expect(staleNote).toContainText('512')
    await expect(staleNote).toContainText('256 px cap')
    await expect(vision.getByTestId('vision-check-capped-warning')).toHaveCount(0)

    const checkBtn = vision.getByRole('button', { name: 'Check vision', exact: true })
    await expect(checkBtn).toBeVisible()
    await expect(checkBtn).toBeEnabled()
    expect(pageErrors).toEqual([])

    // Re-checking from Settings clears the stale cap note and stores a normal passing verdict.
    await checkBtn.click()
    await expect(staleNote).toHaveCount(0, { timeout: 20_000 })
    await expect(vision.getByTestId('vision-check-verdict')).toHaveText('sees images')
    expect(pageErrors).toEqual([])
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('batch tag modal offers a fresh unchecked vision model and auto-probes on start', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const r = await request.post('/api/v1/providers/', {
    data: {
      name: `e2e-batch-unchecked-${stamp}`,
      base_url: `${LLM}/v1`,
      default_model: 'fake-vision',
      send_images: true,
    },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id

  try {
    const ds = await createDatasetViaApi(request, `e2e-batch-unchecked-${stamp}`)
    await uploadViaApi(request, ds.id, 'img_0.png')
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

    await page.goto(`/datasets/${ds.id}/health`)
    await page.getByTestId('attributes-tab-btn').click()
    await page.getByTestId('attr-batch-tag-btn').click()

    await page.getByTestId('tagger-provider-select').selectOption(providerId)
    const modelSelect = page.getByTestId('tagger-model-select')
    await expect(modelSelect).toHaveValue('fake-vision')
    await expect(modelSelect).not.toContainText('No eligible vision models')
    await expect(page.getByTestId('tagger-auto-probe-hint')).toBeVisible({ timeout: 10_000 })

    const startBtn = page.getByTestId('tagger-start-btn')
    await expect(startBtn).toBeEnabled()
    await startBtn.click()

    // Step 0 auto-probes vision and completes the calibration tag run.
    await expect.poll(async () => {
      const provs = await (await request.get('/api/v1/providers/')).json()
      const p = provs.find((x: { id: string }) => x.id === providerId)
      return p?.vision_probe?.['fake-vision']?.ok
    }, { timeout: 25_000 }).toBe(true)

    await expect.poll(async () => {
      const runs: { status: string; running: boolean }[] = await (
        await request.get(`/api/v1/datasets/${ds.id}/attributes/tag-runs`)
      ).json()
      return runs.length > 0 && !runs[0].running && ['calibration_ready', 'completed'].includes(runs[0].status)
    }, { timeout: 25_000 }).toBe(true)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

import { test, expect } from '@playwright/test'
import type { APIRequestContext } from '@playwright/test'
import {
  createDatasetViaApi,
  expandFinding,
  resetCaptioningWorkflowViaApi,
  uploadViaApi,
} from './helpers'

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function waitForJobCompleted(request: APIRequestContext, jobId: string) {
  await expect
    .poll(
      async () => {
        const r = await request.get(`/api/v1/jobs/${jobId}`)
        expect(r.status(), await r.text()).toBe(200)
        return (await r.json()).status as string
      },
      { timeout: 30_000 },
    )
    .toBe('completed')
}

test.describe('Captioning Answered "no" scope, Verify & Prune preset, and negation hygiene', () => {
  const createdProviderIds: string[] = []

  test.beforeEach(async ({ request }) => {
    await resetCaptioningWorkflowViaApi(request)
  })

  test.afterEach(async ({ request }) => {
    await resetCaptioningWorkflowViaApi(request)
    for (const id of createdProviderIds.splice(0)) {
      await request.delete(`/api/v1/providers/${id}`).catch(() => {})
    }
  })

  test('Answered "no" scope shows live count, enables Include current caption, and submits caption_match: "no" on /run and /pipeline', async ({ page, request }) => {
    const stamp = Date.now()
    const provName = `e2e-scope-no-${stamp}`
    const provRes = await request.post('/api/v1/providers/', {
      data: { name: provName, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
    })
    expect(provRes.status(), await provRes.text()).toBeLessThan(300)
    const providerId: string = (await provRes.json()).id
    createdProviderIds.push(providerId)

    const ds = await createDatasetViaApi(request, `e2e-scope-no-${stamp}`)
    for (const name of ['a.png', 'b.png', 'c.png']) await uploadViaApi(request, ds.id, name)
    const imgs: { id: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '10' } })
    ).json()
    expect(imgs).toHaveLength(3)

    const captions = ['a red square', 'a blue square [[fake:no]]', 'a green square']
    for (let i = 0; i < imgs.length; i++) {
      const put = await request.put(`/api/v1/captions/image/${imgs[i].id}`, {
        data: { caption_text: captions[i] },
      })
      expect(put.status(), await put.text()).toBeLessThan(300)
    }

    // Run caption check against the fake LLM so b.png receives a current "no" verdict.
    const checkStart = await request.post('/api/v1/captioning/check', {
      data: { dataset_id: ds.id, provider_id: providerId, model: 'fake-vision' },
    })
    expect(checkStart.status(), await checkStart.text()).toBe(200)
    const checkBody = await checkStart.json()
    expect(checkBody.job_id).toBeTruthy()
    await waitForJobCompleted(request, checkBody.job_id)

    await page.goto(`/datasets/${ds.id}/captioning`)
    await expect(page.getByRole('tab', { name: 'Write captions' })).toHaveAttribute('aria-selected', 'true')

    // Pick our OpenAI-compatible provider for Step 1.
    await page.getByRole('button', { name: new RegExp(provName) }).first().click()

    // Live count on the Answered "no" radio is 1.
    const answeredNoRadio = page.getByRole('radio', { name: /Answered "no"/ })
    await expect(answeredNoRadio).toBeVisible()
    await expect(answeredNoRadio.locator('xpath=ancestor::label[1]')).toContainText('1')

    // Under Uncaptioned only + Overwrite, "Include current caption" is disabled.
    await page.getByRole('radio', { name: /Uncaptioned only/ }).check()
    const includeCurrent = page.getByLabel('Include current caption')
    await expect(includeCurrent).toBeDisabled()

    // Switching to Answered "no" updates the run count to 1 and enables Include current caption.
    await answeredNoRadio.check()
    await expect(page.getByTestId('caption-run-count')).toContainText('1 image to caption')
    await expect(includeCurrent).toBeEnabled()

    // Capture single-step /run payload.
    await page.route('**/api/v1/captioning/run', async (route) => {
      await route.fulfill({ json: { job_id: null, message: 'No images to caption' } })
    })
    const [runReq] = await Promise.all([
      page.waitForRequest('**/api/v1/captioning/run'),
      page.getByRole('button', { name: 'Run captioning' }).click(),
    ])
    const runBody = runReq.postDataJSON() as Record<string, unknown>
    expect(runBody.caption_match).toBe('no')
    expect(runBody.overwrite).toBe(true)

    // Add Step 2 and capture /pipeline payload.
    const pipelineRegion = page.getByRole('region', { name: 'Pipeline' })
    const pipelineToggle = pipelineRegion.getByRole('button', { name: /^Pipeline/i })
    if ((await pipelineToggle.getAttribute('aria-expanded')) !== 'true') {
      await pipelineToggle.click()
    }
    await page.getByRole('button', { name: /\+ Add Pipeline Step/i }).click()
    await page.getByRole('button', { name: new RegExp(provName) }).last().click()

    await page.route('**/api/v1/captioning/pipeline', async (route) => {
      await route.fulfill({ json: { job_id: null, message: 'No images to caption' } })
    })
    const [pipelineReq] = await Promise.all([
      page.waitForRequest('**/api/v1/captioning/pipeline'),
      page.getByRole('button', { name: /Run Pipeline/ }).click(),
    ])
    const pipelineBody = pipelineReq.postDataJSON() as Record<string, unknown>
    expect(pipelineBody.caption_match).toBe('no')
    expect(pipelineBody.overwrite).toBe(true)
  })

  test('built-in Verify & Prune preset loads prompt, enables previous caption, respects Disable thinking for temperature 0, and has no delete button', async ({ page, request }) => {
    const stamp = Date.now()
    const provName = `e2e-vp-${stamp}`
    const provRes = await request.post('/api/v1/providers/', {
      data: { name: provName, base_url: 'http://127.0.0.1:1/v1', default_model: 'vl' },
    })
    expect(provRes.status(), await provRes.text()).toBeLessThan(300)
    createdProviderIds.push((await provRes.json()).id)

    const ds = await createDatasetViaApi(request, `e2e-vp-${stamp}`)
    await uploadViaApi(request, ds.id, 'p1.png')

    await page.goto(`/datasets/${ds.id}/captioning`)
    await page.getByRole('button', { name: new RegExp(provName) }).first().click()
    await page.getByRole('radio', { name: /Re-caption all/ }).check()

    // Step 1: Verify & Prune chip is present, shows "· audit", and has no delete "×" button.
    const step1ChipBtn = page.getByRole('button', { name: /Verify & Prune/ }).first()
    await expect(step1ChipBtn).toBeVisible()
    await expect(step1ChipBtn).toContainText('· audit')
    const step1Chip = step1ChipBtn.locator('xpath=ancestor::span[contains(@class, "chip")][1]')
    await expect(step1Chip.getByRole('button', { name: 'Delete preset' })).toHaveCount(0)

    // With Disable thinking unchecked, temperature stays blank after loading Verify & Prune.
    const step1Temp = page.getByLabel('Temperature').first()
    const step1DisableThinking = page.getByLabel(/Disable thinking/).first()
    await expect(step1DisableThinking).not.toBeChecked()
    await expect(step1Temp).toHaveValue('')

    await step1ChipBtn.click()
    await expect(page.getByText('Loaded "Verify & Prune"')).toBeVisible()
    await expect(step1ChipBtn).toHaveAttribute('aria-pressed', 'true')
    const step1Prompt = page.getByPlaceholder('Leave blank to use the style preset prompt…')
    await expect(step1Prompt).toHaveValue(/Audit every claim against the image\./)
    await expect(step1Prompt).toHaveValue(/\{previous_caption\}/)
    await expect(page.getByLabel('Include current caption')).toBeChecked()
    await expect(step1Temp).toHaveValue('')

    // With Disable thinking checked, clicking Verify & Prune sets temperature to 0.
    await step1DisableThinking.check()
    await step1ChipBtn.click()
    await expect(step1Temp).toHaveValue('0')

    // Pipeline Step 2: same Verify & Prune behavior, read-only chip, enables Include previous caption.
    const pipelineRegion = page.getByRole('region', { name: 'Pipeline' })
    const pipelineToggle = pipelineRegion.getByRole('button', { name: /^Pipeline/i })
    if ((await pipelineToggle.getAttribute('aria-expanded')) !== 'true') {
      await pipelineToggle.click()
    }
    await page.getByRole('button', { name: /\+ Add Pipeline Step/i }).click()
    await page.getByRole('button', { name: new RegExp(provName) }).last().click()

    const step2ChipBtn = page.getByRole('button', { name: /Verify & Prune/ }).last()
    await expect(step2ChipBtn).toBeVisible()
    const step2Chip = step2ChipBtn.locator('xpath=ancestor::span[contains(@class, "chip")][1]')
    await expect(step2Chip.getByRole('button', { name: 'Delete preset' })).toHaveCount(0)

    const step2Temp = page.locator('[id^="step-"][id$="-temp"]').first()
    const step2DisableThinking = page.getByLabel(/Disable thinking/).last()
    const step2Prompt = page.getByPlaceholder('Optional additional instructions…').first()
    await expect(step2DisableThinking).not.toBeChecked()
    await expect(step2Temp).toHaveValue('')

    await step2ChipBtn.click()
    await expect(step2ChipBtn).toHaveAttribute('aria-pressed', 'true')
    await expect(step2Prompt).toHaveValue(/Audit every claim against the image\./)
    await expect(step2Prompt).toHaveValue(/\{previous_caption\}/)
    await expect(page.getByLabel('Include previous caption').first()).toBeChecked()
    await expect(step2Temp).toHaveValue('')

    await step2DisableThinking.check()
    await step2ChipBtn.click()
    await expect(step2Temp).toHaveValue('0')
  })

  test('Health caption_negations finding renders, opens flagged images in Gallery, and Fix opens Captioning in Write mode', async ({ page, request }) => {
    const stamp = Date.now()
    const ds = await createDatasetViaApi(request, `e2e-neg-${stamp}`)
    for (const name of ['clean.png', 'negated.png', 'tags.png']) {
      await uploadViaApi(request, ds.id, name)
    }
    const imgs: { id: string; filename: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '10' } })
    ).json()
    const byName = Object.fromEntries(imgs.map((i) => [i.filename, i.id]))

    const putCaption = async (filename: string, caption_text: string) => {
      const r = await request.put(`/api/v1/captions/image/${byName[filename]}`, {
        data: { caption_text },
      })
      expect(r.status(), await r.text()).toBeLessThan(300)
    }
    await putCaption('clean.png', 'A sunlit stone courtyard with potted ferns.')
    await putCaption('negated.png', 'A quiet meadow at dusk with no visible architecture and there are no people.')
    await putCaption('tags.png', '1girl, solo, outdoors, no humans, blue sky')

    // Leave Captioning in Check mode so we prove the Health fix button forces Write mode.
    await page.goto(`/datasets/${ds.id}/captioning`)
    await page.getByRole('tab', { name: 'Check captions' }).click()
    await expect(page.getByRole('tab', { name: 'Check captions' })).toHaveAttribute('aria-selected', 'true')

    // Health page lists the caption_negations warning for only the prose negation image.
    await page.goto(`/datasets/${ds.id}/health`)
    const finding = page.getByTestId('finding-caption_negations')
    await expect(finding).toBeVisible()
    await expect(finding).toContainText('Captions with negative phrasing')
    await expect(finding).toContainText('1 of 3 images')

    // Open in gallery filters down to the single flagged image with its badge.
    await expandFinding(finding)
    await finding.getByRole('button', { name: /Open in gallery/ }).click()
    await expect(page).toHaveURL(/\/gallery/)
    const tiles = page.getByTestId('gallery-tile')
    await expect(tiles).toHaveCount(1)
    await expect(tiles.first()).toContainText('negated.png')
    await expect(tiles.first().locator('[title="Negative phrasing"]')).toBeVisible()

    // Confirm API query quality_flag=has_negations agrees.
    const flagged: { id: string }[] = await (
      await request.get('/api/v1/images/', {
        params: { dataset_id: ds.id, quality_flag: 'has_negations' },
      })
    ).json()
    expect(flagged.map((i) => i.id)).toEqual([byName['negated.png']])

    // Returning to Health and clicking Fix opens Captioning directly in Write mode.
    await page.goto(`/datasets/${ds.id}/health`)
    const findingAgain = page.getByTestId('finding-caption_negations')
    await expect(findingAgain).toBeVisible()
    await findingAgain.getByRole('button', { name: 'Re-caption or edit them' }).click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/captioning$`))
    await expect(page.getByRole('tab', { name: 'Write captions' })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('tab', { name: 'Check captions' })).toHaveAttribute('aria-selected', 'false')
  })
})

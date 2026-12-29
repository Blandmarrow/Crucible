import { test, expect } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'
import { PERSIST_DEBOUNCE_MS } from '../src/constants/storage'
import { createDatasetViaApi, resetCaptioningWorkflowViaApi, uploadViaApi } from './helpers'

// The Captioning page's remembered setup lives on the server. The server outlives a
// browser context, so every test starts from and leaves behind "never saved".

const PROMPT_FIELD = 'Leave blank to use the style preset prompt…'

const savedWorkflow = async (request: APIRequestContext) =>
  (await (await request.get('/api/v1/app-data/captioning-workflow')).json()).value

async function captioningDataset(request: APIRequestContext, name: string) {
  const ds = await createDatasetViaApi(request, `${name}-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')
  return ds.id as string
}

async function seedStorage(page: Page, key: string, value: string) {
  await page.addInitScript(([k, v]) => localStorage.setItem(k, v), [key, value])
}

test.describe('the remembered captioning setup', () => {
  test.beforeEach(async ({ request }) => {
    await resetCaptioningWorkflowViaApi(request)
  })

  test.afterEach(async ({ request }) => {
    await resetCaptioningWorkflowViaApi(request)
  })

  test('a prompt typed in one browser appears in another with empty storage', async ({ page, browser, request }) => {
    const datasetId = await captioningDataset(request, 'wf-share')
    await page.goto(`/datasets/${datasetId}/captioning`)
    await page.getByPlaceholder(PROMPT_FIELD).fill('describe the lighting')
    await expect.poll(async () => (await savedWorkflow(request))?.customPrompt).toBe('describe the lighting')

    const context = await browser.newContext()
    const other = await context.newPage()
    await other.goto(`/datasets/${datasetId}/captioning`)
    await expect(other.getByPlaceholder(PROMPT_FIELD)).toHaveValue('describe the lighting')
    await context.close()
  })

  test('leaving straight after typing still saves', async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-flush')
    await page.goto(`/datasets/${datasetId}/captioning`)
    await page.getByPlaceholder(PROMPT_FIELD).fill('typed then left')
    await page.goto('/settings')
    await expect.poll(async () => (await savedWorkflow(request))?.customPrompt).toBe('typed then left')
  })

  test('opening the page without editing saves nothing', async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-null')
    await page.goto(`/datasets/${datasetId}/captioning`)
    await expect(page.getByPlaceholder(PROMPT_FIELD)).toBeVisible()
    await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
    await page.goto('/settings')
    await page.waitForTimeout(PERSIST_DEBOUNCE_MS)

    // NULL is what lets Settings' caption defaults apply.
    expect(await savedWorkflow(request)).toBeNull()
  })

  test('a failed load offers Retry and never shows the page on defaults', async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-retry')
    const put = await request.put('/api/v1/app-data/captioning-workflow', { data: { value: { customPrompt: 'keep me' } } })
    expect(put.status()).toBe(200)

    await page.route('**/app-data/captioning-workflow', (route) => route.fulfill({ status: 500, body: '{}' }))
    await page.goto(`/datasets/${datasetId}/captioning`)
    await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible({ timeout: 15_000 })
    await expect(page.getByPlaceholder(PROMPT_FIELD)).toHaveCount(0)

    await page.unroute('**/app-data/captioning-workflow')
    await page.getByRole('button', { name: 'Retry' }).click()
    await expect(page.getByPlaceholder(PROMPT_FIELD)).toHaveValue('keep me')
    await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
    expect((await savedWorkflow(request)).customPrompt).toBe('keep me')
  })

  test('Reset on the page clears the saved prompt', async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-reset')
    await request.put('/api/v1/app-data/captioning-workflow', { data: { value: { customPrompt: 'old prompt' } } })

    await page.goto(`/datasets/${datasetId}/captioning`)
    await expect(page.getByPlaceholder(PROMPT_FIELD)).toHaveValue('old prompt')
    await page.getByRole('button', { name: 'Reset to defaults' }).click()
    await page.getByRole('button', { name: 'Reset', exact: true }).click()
    await expect(page.getByPlaceholder(PROMPT_FIELD)).toHaveValue('')

    // Really NULL, not a saved copy of the defaults, or Settings' defaults stop applying.
    await expect.poll(() => savedWorkflow(request)).toBeNull()
    await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
    expect(await savedWorkflow(request)).toBeNull()

    // And the page is still saving: the reset must not swallow the next edit.
    await page.getByPlaceholder(PROMPT_FIELD).fill('after the reset')
    await expect.poll(async () => (await savedWorkflow(request))?.customPrompt).toBe('after the reset')
  })

  test("applying this browser's default model is not saved for everyone", async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-default-model')
    await seedStorage(page, 'caption-default-model', 'florence2_large')

    await page.goto(`/datasets/${datasetId}/captioning`)
    // Waited for rather than assumed: until the models have loaded, nothing has been
    // applied, and this test would pass without reaching the path it's about.
    await expect(page.locator('.model-row.sel')).toContainText('Florence-2-large')
    // N20: Florence-2 ignores custom prompts, so its prompt textarea is hidden.
    await expect(page.getByPlaceholder(PROMPT_FIELD)).toHaveCount(0)
    await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
    expect(await savedWorkflow(request)).toBeNull()

    // An edit still saves, and carries the applied model with it.
    await page.getByRole('button', { name: 'short', exact: true }).click()
    await expect.poll(async () => (await savedWorkflow(request))?.style).toBe('short')
    expect((await savedWorkflow(request)).selectedModel).toBe('florence2_large')
  })

  test('a remembered model missing here is not cleared for everyone', async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-missing-model')
    await request.put('/api/v1/app-data/captioning-workflow', {
      data: { value: { selectedModel: 'ollama:not-running-here', customPrompt: 'keep me' } },
    })

    await page.goto(`/datasets/${datasetId}/captioning`)
    await expect(page.getByPlaceholder(PROMPT_FIELD)).toHaveValue('keep me')
    await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
    expect((await savedWorkflow(request)).selectedModel).toBe('ollama:not-running-here')
  })

  test('a second pane starts from what the first just saved, not what it first read', async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-panes')
    await page.goto(`/datasets/${datasetId}/captioning`)
    await page.getByPlaceholder(PROMPT_FIELD).fill('typed before splitting')
    await expect.poll(async () => (await savedWorkflow(request))?.customPrompt).toBe('typed before splitting')

    await page.getByRole('button', { name: 'Enter split view' }).click()
    await page.getByRole('button', { name: 'Split horizontal (side by side)' }).click()
    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)

    // Index 0 of a pane header's selects is its page select.
    for (const i of [0, 1]) {
      const select = panes.nth(i).locator('select').first()
      await select.selectOption('captioning')
      await expect(panes.nth(i).getByPlaceholder(PROMPT_FIELD)).toHaveValue('typed before splitting')
    }
    await page.waitForTimeout(PERSIST_DEBOUNCE_MS * 3)
    expect((await savedWorkflow(request)).customPrompt).toBe('typed before splitting')
  })

  test('Reset in Settings clears the saved setup', async ({ page, request }) => {
    await request.put('/api/v1/app-data/captioning-workflow', { data: { value: { customPrompt: 'old prompt' } } })
    await page.goto('/settings')
    await page.getByRole('button', { name: 'Captioning', exact: true }).click()
    await page.getByRole('button', { name: 'Reset remembered Captioning configuration' }).click()
    await expect.poll(() => savedWorkflow(request)).toBeNull()
  })

  test('a list that fails to load does not read as having no presets', async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-presets-fail')

    // The SPA's 200 HTML, as a server older than the frontend answers. It must not crash
    // or show "No presets saved yet." (docs/dev/app-stored-data.md).
    await page.route('**/api/v1/app-data/presets', (route) =>
      route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html>' }))
    await page.goto(`/datasets/${datasetId}/captioning`)

    await expect(page.getByText("Couldn't load presets.")).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText('No presets saved yet.')).toHaveCount(0)
  })

  test('ResolutionPicker restores custom dimensions, warns above maxImagePx, and stays visible for Step 1 in pipeline mode', async ({ page, request }) => {
    const datasetId = await captioningDataset(request, 'wf-res-picker')
    const provRes = await request.post('/api/v1/providers/', {
      data: {
        name: 'SmallCapProvider',
        base_url: 'http://127.0.0.1:1234/v1',
        default_model: 'vl-small',
        max_image_px: 512,
      },
    })
    expect(provRes.status(), await provRes.text()).toBe(201)
    const provider = await provRes.json()

    try {
      // Seed a custom non-preset Target Resolution and the low-cap provider.
      const put = await request.put('/api/v1/app-data/captioning-workflow', {
        data: {
          value: {
            selectedModel: `openai_compat:${provider.id}`,
            targetWidth: 640,
            targetHeight: 896,
          },
        },
      })
      expect(put.status()).toBe(200)

      await page.goto(`/datasets/${datasetId}/captioning`)

      // N5: custom dimensions restore directly into Custom mode with both W/H inputs visible.
      const widthInput = page.getByPlaceholder('W', { exact: true })
      const heightInput = page.getByPlaceholder('H', { exact: true })
      await expect(widthInput).toHaveValue('640')
      await expect(heightInput).toHaveValue('896')

      // 1.5: 896 > provider's 512 px cap triggers the inline downscale warning naming the cap and provider.
      const warning = page.getByTestId('resolution-cap-warning')
      await expect(warning).toBeVisible()
      await expect(warning).toContainText('512 px')
      await expect(warning).toContainText('SmallCapProvider')

      // N5: Adding a pipeline step keeps Step 1's Target resolution visible with "(Step 1)" label.
      await page.getByRole('button', { name: '+ Add Pipeline Step' }).click()
      await expect(page.getByRole('heading', { name: 'Target resolution (Step 1)' })).toBeVisible()

      // Lowering target resolution within the cap hides the warning.
      const step1Select = page.locator('.form-row', { hasText: 'Target resolution (Step 1)' }).locator('select')
      await step1Select.selectOption('512x512')
      await expect(warning).toHaveCount(0)

      // N5: Reset to defaults clears custom dimensions back to Original.
      await page.getByRole('button', { name: 'Reset to defaults' }).click()
      await page.getByRole('button', { name: 'Reset', exact: true }).click()
      await expect(widthInput).toHaveCount(0)
      await expect(page.locator('.form-row', { hasText: 'Target resolution' }).locator('select')).toHaveValue('original')

      // N5: Selecting a WD14 tagger hides Target resolution completely.
      await page.locator('.model-row', { hasText: /WD SwinV2/i }).first().click()
      await expect(page.getByRole('heading', { name: /^Target resolution/ })).toHaveCount(0)
    } finally {
      await request.delete(`/api/v1/providers/${provider.id}`)
    }
  })
})

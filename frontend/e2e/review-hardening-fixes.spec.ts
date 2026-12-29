import { test, expect } from '@playwright/test'
import { createDatasetViaApi, resetCaptioningWorkflowViaApi, uploadViaApi } from './helpers'

test.describe('Review hardening UI fixes (#7, #8, #9, #11)', () => {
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

  test('Image Detail AI panel seeds fresh cleanup defaults and keeps Save backup off by default (#7)', async ({ page, request }) => {
    const ds = await createDatasetViaApi(request, `e2e-seed-${Date.now()}`)
    await uploadViaApi(request, ds.id, 's1.png')
    const [img] = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '1' } })).json()

    const provRes = await request.post('/api/v1/providers/', {
      data: { name: `local-seed-${Date.now()}`, base_url: 'http://127.0.0.1:1/v1', default_model: 'vl' },
    })
    const prov = await provRes.json()
    createdProviderIds.push(prov.id)

    // Initial workflow: stripThinking off, saveBackup off.
    await request.put('/api/v1/app-data/captioning-workflow', {
      data: { value: { stripThinking: false, saveBackup: false, temperature: null, disableThinking: false } },
    })

    await page.goto(`/datasets/${ds.id}/image/${img.id}`)
    await page.getByRole('button', { name: /Generate with AI/ }).click()
    await page.getByText(prov.name, { exact: true }).click()
    await page.getByTestId('detail-ai-post-toggle').click()
    await expect(page.getByLabel('Strip thinking blocks')).not.toBeChecked()
    await expect(page.getByLabel('Save .txt.bak backup')).not.toBeChecked()

    // Close panel, update saved Captioning workflow on the server (turning on both
    // stripThinking and saveBackup, plus temperature=0.4 and disableThinking=true),
    // and reopen immediately without reloading the page.
    await page.getByRole('button', { name: /Generate with AI/ }).click()
    await request.put('/api/v1/app-data/captioning-workflow', {
      data: { value: { stripThinking: true, saveBackup: true, temperature: 0.4, disableThinking: true } },
    })

    await page.getByRole('button', { name: /Generate with AI/ }).click()
    await expect(page.getByLabel('Strip thinking blocks')).toBeChecked()
    // Save backup stays off by default outside the Captioning page.
    await expect(page.getByLabel('Save .txt.bak backup')).not.toBeChecked()
    await expect(page.locator('#detail-ai-temp')).toHaveValue('0.4')
    await expect(page.getByLabel('Disable thinking')).toBeChecked()
  })

  test('Gallery Caption dialog blocks Send images off, surfaces 409 detail, and shows temp/thinking/cap controls (#8, #9)', async ({ page, request }) => {
    const ds = await createDatasetViaApi(request, `e2e-tb-${Date.now()}`)
    await uploadViaApi(request, ds.id, 't1.png')

    const remoteName = `cloud-off-${Date.now()}`
    const localName = `local-cap-${Date.now()}`
    const rRemote = await request.post('/api/v1/providers/', {
      data: { name: remoteName, base_url: 'https://api.example.com/v1', default_model: 'vl' },
    })
    const remoteProv = await rRemote.json()
    createdProviderIds.push(remoteProv.id)

    const rLocal = await request.post('/api/v1/providers/', {
      data: { name: localName, base_url: 'http://127.0.0.1:1/v1', default_model: 'vl', max_image_px: 512 },
    })
    const localProv = await rLocal.json()
    createdProviderIds.push(localProv.id)

    await request.put('/api/v1/app-data/captioning-workflow', {
      data: { value: { stripHedges: true, saveBackup: true, temperature: 0.7, disableThinking: true } },
    })

    await page.goto(`/datasets/${ds.id}/gallery`)
    await expect(page.getByTestId('gallery-tile').first()).toBeVisible()
    await page.getByTestId('gallery-tile').first().click({ modifiers: ['Shift'] })
    await page.getByRole('button', { name: 'Caption', exact: true }).click()

    // Remote provider with Send images off is marked and disabled.
    const remoteCard = page.getByRole('button', { name: new RegExp(remoteName) })
    await expect(remoteCard).toContainText('Send images off')
    await expect(remoteCard).toHaveAttribute('aria-disabled', 'true')

    // Pick local provider -> seeded cleanup/temp/thinking controls appear, Save backup stays off.
    await page.getByRole('button', { name: new RegExp(localName) }).click()
    await expect(page.locator('#toolbar-caption-temp')).toHaveValue('0.7')
    await expect(page.getByLabel('Disable thinking')).toBeChecked()
    await page.getByTestId('toolbar-caption-post-toggle').click()
    await expect(page.getByLabel('Strip hedging phrases')).toBeChecked()
    await expect(page.getByLabel('Save .txt.bak backup')).not.toBeChecked()

    // Pick 1024x1024 (> 512 max_image_px) -> cap warning appears.
    const modal = page.getByRole('dialog')
    await modal.locator('select').filter({ hasText: 'Original (no crop)' }).selectOption({ label: '1024 × 1024 (1:1)' })
    await expect(modal.getByText(/downscaled to 512 px/i)).toBeVisible()

    // Server 409 detail is surfaced verbatim in the error toast.
    await page.route('**/api/v1/captioning/run', (route) =>
      route.fulfill({ status: 409, json: { detail: 'Daily billed token budget reached (1,200 / 1,000).' } }),
    )
    await page.getByRole('button', { name: 'Start Captioning' }).click()
    await expect(page.getByText('Daily billed token budget reached (1,200 / 1,000).')).toBeVisible()
  })

  test('PipelineStepCard preserves typed decimals like 0.05 and 1.05 (#11)', async ({ page, request }) => {
    const ds = await createDatasetViaApi(request, `e2e-pipe-${Date.now()}`)
    await uploadViaApi(request, ds.id, 'p1.png')
    const localName = `pipe-prov-${Date.now()}`
    const rLocal = await request.post('/api/v1/providers/', {
      data: { name: localName, base_url: 'http://127.0.0.1:1/v1', default_model: 'vl' },
    })
    const localProv = await rLocal.json()
    createdProviderIds.push(localProv.id)

    await page.goto(`/datasets/${ds.id}/captioning`)
    await expect(page.getByRole('region', { name: 'Pipeline' })).toBeVisible()
    // Expand Pipeline section if collapsed, then add step 2.
    const pipelineHeader = page.getByRole('region', { name: 'Pipeline' }).getByRole('button', { name: /^Pipeline/i })
    if ((await pipelineHeader.getAttribute('aria-expanded')) !== 'true') {
      await pipelineHeader.click()
    }
    const addStepBtn = page.getByRole('button', { name: /\+ Add Pipeline Step/i })
    await expect(addStepBtn).toBeVisible()
    await addStepBtn.click()

    const stepCard = page.locator('[id^="step-"][id$="-temp"]').first()
    // Select our OpenAI-compatible provider inside step 2.
    const step2ModelBtn = page.getByRole('button', { name: new RegExp(localName) }).last()
    await step2ModelBtn.click()
    await expect(stepCard).toBeVisible()

    await stepCard.click()
    await stepCard.pressSequentially('0.05')
    await expect(stepCard).toHaveValue('0.05')
    await stepCard.blur()
    await expect(stepCard).toHaveValue('0.05')

    await stepCard.fill('')
    await stepCard.click()
    await stepCard.pressSequentially('1.05')
    await expect(stepCard).toHaveValue('1.05')
    await stepCard.blur()
    await expect(stepCard).toHaveValue('1.05')
  })
})

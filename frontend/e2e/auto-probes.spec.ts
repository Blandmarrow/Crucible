import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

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

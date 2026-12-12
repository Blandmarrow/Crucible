import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// F3: the analyst asks to see images (`view_images`) against the fake LLM
// (backend/tests/fake_llm.py). The model passes both the tool check and the vision
// check; `[[fake:view]]` then calls the tool, and the reply shows the images it saw.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('analyst view_images: the call shows the images that went, and the model saw them', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-view-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    for (const kind of ['probe-tools', 'probe-vision']) {
      const p = await request.post(`/api/v1/providers/${providerId}/${kind}`, { data: {} })
      expect(p.status(), await p.text()).toBeLessThan(300)
    }
    const ds = await createDatasetViaApi(request, `e2e-view-${stamp}`)
    await uploadViaApi(request, ds.id, 'view0.png')
    await uploadViaApi(request, ds.id, 'view1.png')

    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: `e2e-view-${stamp}` })
    await expect(page.getByLabel('Provider')).toHaveValue(providerId)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:view]] look')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const call = reply.locator('[data-testid="chat-tool-call"][data-tool="view_images"]')
    await expect(call).toHaveCount(1)
    await expect(call.locator('summary')).toHaveText('Looked at sample images')
    await call.locator('summary').click()
    const chips = call.getByTestId('chat-tool-images')
    await expect(chips.locator('[data-testid^="image-ref-"]').first()).toBeVisible()
    await expect(chips.locator('img').first()).toBeVisible()
    await expect(reply).toContainText('I see: image')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

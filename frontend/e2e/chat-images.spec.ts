import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// The analyst chat's images (M12 batch F1) against the fake LLM (backend/tests/fake_llm.py,
// served by e2e/serve-llm.mjs): Settings -> LLM Providers checks that the provider's model
// sees images (the fake reads the drawn shape's pixels), a check on another model lists under
// it as "Other models checked", and "What gets sent" then shows the Images
// box as a real toggle with a line saying whether images could go to this model.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function fakeProvider(request: APIRequestContext, name: string): Promise<string> {
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  return (await r.json()).id
}

test('analyst images: the vision check makes images sendable, and the Images box turns them off', async ({ page, request }) => {
  const name = `e2e-vision-${Date.now()}`
  const providerId = await fakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'v1.png')

    // Settings -> LLM Providers: the local provider sends images, so it has the check.
    await page.goto('/settings')
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    const vision = page.getByTestId(`provider-vision-${providerId}`)
    await expect(vision.getByTestId('vision-check-verdict')).toHaveText('not checked')
    await vision.getByRole('button', { name: 'Check vision' }).click()
    await expect(vision.getByTestId('vision-check-verdict')).toHaveText('sees images')
    await expect(vision).toContainText('Passed: the model named')
    // Only the default model is checked, so there is no "Other models checked" line yet.
    await expect(page.getByTestId(`provider-vision-others-${providerId}`)).toHaveCount(0)

    // A check on another model (as a chat on its own model, or the Captioning page, runs
    // one) is saved under that model, and Settings lists it under the default model's check.
    for (const kind of ['vision', 'logprobs']) {
      const probe = await request.post(`/api/v1/providers/${providerId}/probe-${kind}`, { data: { model: 'fake-vision' } })
      expect(probe.status(), await probe.text()).toBeLessThan(300)
    }
    await page.reload()
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    await expect(page.getByTestId(`provider-vision-others-${providerId}`))
      .toHaveText('Other models checked: fake-vision (sees images).')
    await expect(page.getByTestId(`provider-logprobs-others-${providerId}`))
      .toHaveText('Other models checked: fake-vision (returns logprobs).')
    // The default model keeps its own badge: still checked for vision, not for logprobs.
    await expect(vision.getByTestId('vision-check-verdict')).toHaveText('sees images')
    await expect(page.getByTestId(`provider-logprobs-${providerId}`).getByTestId('logprobs-check-verdict'))
      .toHaveText('not checked')

    // A chat on it: What gets sent offers the Images box, ticked and sendable.
    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: name })
    await expect(page.getByLabel('Provider')).toHaveValue(providerId)
    await page.getByRole('button', { name: 'What gets sent' }).click()
    const dialog = page.getByRole('dialog', { name: 'What gets sent' })
    const images = dialog.getByRole('checkbox', { name: /^Images/ })
    await expect(images).toBeEnabled()
    await expect(images).toBeChecked()
    await expect(dialog.getByTestId('context-images')).toHaveText('Can be sent to this model.')

    // Untick it: the chat's own choice, and the line says why nothing is sent.
    await images.uncheck()
    await expect(images).not.toBeChecked()
    await expect(dialog.getByTestId('context-images')).toHaveText('Not sent: Images is off.')

    // It persists: close and reopen.
    await dialog.getByRole('button', { name: 'Close' }).click()
    await page.getByRole('button', { name: 'What gets sent' }).click()
    const again = page.getByRole('dialog', { name: 'What gets sent' })
    await expect(again.getByRole('checkbox', { name: /^Images/ })).not.toBeChecked()
    await expect(again.getByTestId('context-images')).toHaveText('Not sent: Images is off.')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

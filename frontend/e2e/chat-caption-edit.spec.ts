import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// The analyst's caption edit (M12 follow-up batch E), against the fake LLM's
// `caption-edit` reply: `replace_text "cat" "dog" all`. The card shows the caption before
// and after; it runs at Confirm with no job and no snapshot, and its own Undo puts the
// caption back. See docs/dev/analyst/caption-edits.md.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('analyst chat: a caption edit shows its change, runs at once, and Undo puts it back', async ({ page, request }) => {
  const name = `e2e-chat-caption-edit-${Date.now()}`
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'a1.png')
    const listed = await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
    expect(listed.status(), await listed.text()).toBe(200)
    const imageId: string = (await listed.json())[0].id
    const put = await request.put(`/api/v1/captions/image/${imageId}`, { data: { caption_text: 'a cat, category' } })
    expect(put.status(), await put.text()).toBe(200)
    const caption = async () => (await (await request.get(`/api/v1/captions/image/${imageId}`)).json()).caption_text
    const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(created.status(), await created.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:caption-edit]] Can you tidy the captions?')
    await box.press('Enter')
    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('Replace "cat" with "dog" in 1 caption')
    // Whole words only: "category" stays, and the example marks just the change.
    await expect(card.getByTestId('action-example')).toHaveCount(1)
    await expect(card.getByTestId('action-example-gone')).toHaveText('cat')
    await expect(card.getByTestId('action-example-added')).toHaveText('dog')
    await expect(card.getByTestId('action-snapshot-plan')).toContainText('You can undo this action from this card')

    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done')
    await expect(card.getByTestId('action-summary')).toContainText('Replaced "cat" with "dog" in 1 caption')
    expect(await caption()).toBe('a dog, category')

    await card.getByRole('button', { name: 'Undo' }).click()
    await expect(card).toHaveAttribute('data-status', 'undone')
    await expect(card.getByTestId('action-undone')).toContainText('Put back 1 caption')
    expect(await caption()).toBe('a cat, category')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

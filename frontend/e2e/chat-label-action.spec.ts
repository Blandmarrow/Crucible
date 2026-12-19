import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// The analyst's label action (M12 follow-up batch D2), against the fake LLM's
// `label-action` reply: `add_label "needs review" [[finding:uncaptioned]]`. It runs at
// Confirm with no job and no snapshot, creates the label, and its own Undo on the card
// takes it back, deleting the label it created since nothing else uses it. See
// docs/dev/analyst/action-kinds.md § add_label and remove_label.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`
// Labels are app-wide: a name of its own, so no other spec sees it.
const LABEL = 'needs review'

test('analyst chat: a label action runs at once, and Undo takes it back', async ({ page, request }) => {
  const name = `e2e-chat-label-${Date.now()}`
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'a1.png')
    const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(created.status(), await created.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:label-action]] What should I fix?')
    await box.press('Enter')
    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText(`Add the label "${LABEL}" to 1 image`)
    // A new label is named as one, and the card says Undo stands in for a snapshot.
    await expect(card.getByTestId('action-note')).toContainText('Creates the new label')
    await expect(card.getByTestId('action-snapshot-plan')).toContainText('You can undo this action from this card')
    await expect(card.getByTestId('action-thumbnails').locator('img')).toHaveCount(1)

    // Inline: done when Confirm answers, with no job.
    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done')
    await expect(card.getByTestId('action-summary')).toContainText(`Added the label "${LABEL}" to 1 image`)
    const labels = await (await request.get('/api/v1/labels/')).json()
    expect(labels.some((l: { name: string }) => l.name === LABEL)).toBe(true)

    await card.getByRole('button', { name: 'Undo' }).click()
    await expect(card).toHaveAttribute('data-status', 'undone')
    await expect(card.getByTestId('action-undone')).toContainText('The label it created is deleted')
    await expect(card.getByRole('button', { name: 'Undo' })).toHaveCount(0)
    const after = await (await request.get('/api/v1/labels/')).json()
    expect(after.some((l: { name: string }) => l.name === LABEL)).toBe(false)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
    // If a step failed before Undo, take the label away so no other spec sees it.
    const left = await (await request.get('/api/v1/labels/')).json()
    for (const l of left as { id: string; name: string }[]) {
      if (l.name === LABEL) await request.delete(`/api/v1/labels/${l.id}`)
    }
  }
})

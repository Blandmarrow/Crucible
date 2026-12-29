import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// Note proposals in the analyst chat (M12 phase 2d), against the fake LLM: "Ask it to
// note this" sends the narrow follow-up, and the fake's `notes` reply shows its block as
// suggestions to accept, undo and reject, never as text. See
// docs/dev/analyst/proposals.md.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('analyst chat: suggested notes are accepted, undone and rejected', async ({ page, request }) => {
  const name = `e2e-chat-notes-${Date.now()}`
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'n1.png')
    const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(created.status(), await created.text()).toBe(201)
    const notes = async () =>
      (await (await request.get(`/api/v1/datasets/${ds.id}/notes`)).json()).items as { id: string; section: string; text: string }[]

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')

    // A plain reply offers to ask for notes; that sends the narrow follow-up.
    await box.fill('What matters most?')
    await box.press('Enter')
    await expect(page.getByTestId('chat-reply').last()).toHaveAttribute('data-status', 'complete')
    await page.getByRole('button', { name: 'Ask it to note this' }).click()
    await expect(page.getByTestId('chat-user-message').last()).toContainText('crucible-notes block')
    await expect(page.getByTestId('chat-reply').last()).toHaveAttribute('data-status', 'complete')

    // The fake's notes reply: its block shows as two suggestions, never as text.
    await box.fill('[[fake:notes]] Note what we agreed')
    await box.press('Enter')
    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    await expect(reply).not.toContainText('crucible-notes')
    const suggestions = reply.getByTestId('proposal')
    await expect(suggestions).toHaveCount(2)
    await expect(suggestions.nth(0)).toContainText('Dropped images under 768px')
    await expect(page.getByRole('button', { name: 'Ask it to note this' })).toHaveCount(0)

    await suggestions.nth(0).getByRole('button', { name: 'Accept' }).click()
    await expect(suggestions.nth(0)).toHaveAttribute('data-status', 'accepted')
    await expect.poll(async () => (await notes()).map((n) => n.text)).toContain('Dropped images under 768px; the LoRA trains at 1024.')

    await suggestions.nth(0).getByRole('button', { name: 'Undo' }).click()
    await expect(suggestions.nth(0)).toHaveAttribute('data-status', 'pending')
    await expect.poll(async () => (await notes()).length).toBe(0)

    await suggestions.nth(1).getByRole('button', { name: 'Reject' }).click()
    await expect(suggestions.nth(1)).toHaveAttribute('data-status', 'rejected')
    expect((await notes()).length).toBe(0)

    // Accepted again, then edited by hand: the server would refuse its Undo, so the row
    // offers none and says why.
    await suggestions.nth(0).getByRole('button', { name: 'Accept' }).click()
    await expect(suggestions.nth(0)).toHaveAttribute('data-status', 'accepted')
    await expect(suggestions.nth(0)).toHaveAttribute('data-undoable', 'true')
    const added = (await notes()).find((n) => n.text.startsWith('Dropped images under 768px'))
    expect(added).toBeTruthy()
    const edited = await request.patch(`/api/v1/datasets/${ds.id}/notes/${added!.id}`, {
      data: { text: 'Dropped images under 768px; the LoRA trains at 1024. Checked by hand.' },
    })
    expect(edited.status(), await edited.text()).toBe(200)
    await page.reload()
    await expect(suggestions.nth(0)).toHaveAttribute('data-undoable', 'false')
    await expect(suggestions.nth(0).getByRole('button', { name: 'Undo' })).toHaveCount(0)
    await expect(suggestions.nth(0)).toContainText('That note has been edited since')

    // The note is on the Health page with the others.
    await page.goto(`/datasets/${ds.id}/health`)
    await expect(page.getByRole('region', { name: 'Decisions' }).getByTestId('note-item')).toContainText('Dropped images under 768px')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('analyst chat: a suggested setting is accepted, shown on the Health page, and undone', async ({ page, request }) => {
  const name = `e2e-chat-settings-${Date.now()}`
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 's1.png')
    const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(created.status(), await created.text()).toBe(201)
    const dataset = async () => (await (await request.get(`/api/v1/datasets/${ds.id}`)).json()) as { goal: string; target_resolution: number | null; caption_token_limit: number | null }

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:settings]] Set it up')
    await box.press('Enter')
    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    await expect(reply.getByRole('region', { name: 'Suggested changes' })).toBeVisible()
    const resolution = reply.getByTestId('proposal').filter({ hasText: 'target resolution' })
    await expect(resolution).toContainText('1024px short side')
    await expect(reply.getByTestId('proposal').filter({ hasText: 'default license' })).toContainText('1 image uses')

    // The caption token limit: accepted, then undone, like any other setting.
    const tokens = reply.getByTestId('proposal').filter({ hasText: 'caption token limit' })
    await expect(tokens).toContainText('512 tokens')
    await tokens.getByRole('button', { name: 'Accept' }).click()
    await expect(tokens).toHaveAttribute('data-status', 'accepted')
    await expect.poll(async () => (await dataset()).caption_token_limit).toBe(512)
    await tokens.getByRole('button', { name: 'Undo' }).click()
    await expect(tokens).toHaveAttribute('data-status', 'pending')
    await expect.poll(async () => (await dataset()).caption_token_limit).toBeNull()

    await resolution.getByRole('button', { name: 'Accept' }).click()
    await expect(resolution).toHaveAttribute('data-status', 'accepted')
    await expect.poll(async () => (await dataset()).target_resolution).toBe(1024)

    await resolution.getByRole('button', { name: 'Undo' }).click()
    await expect(resolution).toHaveAttribute('data-status', 'pending')
    await expect.poll(async () => (await dataset()).target_resolution).toBeNull()

    // Accepted again, the goal card on the Health page shows it.
    await resolution.getByRole('button', { name: 'Accept' }).click()
    await expect(resolution).toHaveAttribute('data-status', 'accepted')
    await expect(resolution).toHaveAttribute('data-undoable', 'true')

    // Changed by hand since, the row offers no Undo, as the server would refuse it;
    // changed back, the Undo returns.
    const setResolution = async (value: number) => {
      const res = await request.patch(`/api/v1/datasets/${ds.id}`, { data: { target_resolution: value } })
      expect(res.status(), await res.text()).toBe(200)
      await page.reload()
    }
    await setResolution(896)
    await expect(resolution).toHaveAttribute('data-undoable', 'false')
    await expect(resolution.getByRole('button', { name: 'Undo' })).toHaveCount(0)
    await expect(resolution).toContainText('That setting has been changed since')
    // Set back, the Undo works again. Clicked rather than looked at: before the dataset
    // loads after the reload, the row shows an Undo whatever the value.
    await setResolution(1024)
    await resolution.getByRole('button', { name: 'Undo' }).click()
    await expect(resolution).toHaveAttribute('data-status', 'pending')
    await expect.poll(async () => (await dataset()).target_resolution).toBeNull()
    await resolution.getByRole('button', { name: 'Accept' }).click()
    await expect(resolution).toHaveAttribute('data-status', 'accepted')

    await page.goto(`/datasets/${ds.id}/health`)
    await expect(page.getByTestId('goal-target-resolution')).toHaveText(/target 1024 px$/)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

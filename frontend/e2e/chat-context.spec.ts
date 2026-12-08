import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// The analyst chat's context meter (M12) against the fake LLM (backend/tests/fake_llm.py):
// a context size typed in Settings → LLM Providers, the meter under the message box
// moving from unknown to ok, tight and over while Send stays on (a warning, never a
// refusal), and the two endings that name the context instead of blaming Max tokens.
// The fake reports no context size by default, so the meter starts at "unknown"; the
// server-reported sizes are covered in backend/tests/test_context_window.py.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('analyst chat: the context meter warns, and an overflow is named', async ({ page, request }) => {
  const name = `e2e-context-${Date.now()}`
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat', max_tokens: 256 },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'c1.png')

    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: name })

    // Nothing reports a size yet: the estimate alone, and where to set one.
    const meter = page.getByTestId('chat-context-meter')
    await expect(meter).toHaveAttribute('data-state', 'unknown')
    await expect(meter).toContainText('Settings → LLM Providers')
    const chats: { id: string }[] = await (await request.get(`/api/v1/datasets/${ds.id}/chats`)).json()
    expect(chats).toHaveLength(1)
    const box = page.getByLabel('Message')
    const draft = 'How full is it?'
    const preview = await (await request.post(`/api/v1/chats/${chats[0].id}/preview-context`, { data: { draft } })).json()
    const size = preview.context.prompt + 100
    expect(size).toBeGreaterThanOrEqual(512)

    // Settings → LLM Providers, in a second tab so the chat keeps its place: type a size
    // that fits the request but not the reply.
    const settings = await page.context().newPage()
    await settings.goto('/settings')
    await settings.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    await settings.getByText(name).first().locator('xpath=ancestor::*[.//button[normalize-space()="Edit"]][1]')
      .getByRole('button', { name: 'Edit', exact: true }).click()
    const field = settings.getByLabel('Context size')
    await expect(field).toHaveValue('0')
    await field.fill(String(size))
    await field.blur()
    await settings.getByRole('button', { name: 'Update', exact: true }).click()
    await expect(settings.getByText('Provider updated')).toBeVisible()
    await settings.close()
    const stored = await (await request.get('/api/v1/providers/')).json()
    expect(stored.find((p: { id: string }) => p.id === providerId).context_tokens).toBe(size)

    // Back in the chat, the draft refetches the preview: tight, then over with a long
    // draft, and Send still on.
    await box.fill(draft)
    await expect(meter).toHaveAttribute('data-state', 'tight')
    await expect(meter).toContainText('The reply may be cut off')
    await box.fill('x'.repeat(4000))
    await expect(meter).toHaveAttribute('data-state', 'over')
    await expect(meter.getByRole('alert')).toContainText('more than the model\'s context')
    const send = page.getByRole('button', { name: 'Send', exact: true })
    await expect(send).toBeEnabled()

    // A reply cut off well under Max tokens: the context, not Max tokens, is blamed. It
    // comes first: a failed reply leaves history, which then joins the two user
    // messages around it, and the fake would read the earlier marker again.
    await box.fill('[[fake:context-full]]')
    await send.click()
    await expect(box).toHaveValue('')
    const cut = page.getByTestId('chat-reply').last()
    await expect(cut).toHaveAttribute('data-status', 'complete')
    await expect(cut.getByTestId('chat-ended-early')).toContainText('context')
    await expect(cut.getByTestId('chat-ended-early')).not.toContainText('cut off by the provider\'s Max tokens')

    // A server that refuses a request too big for its context: named, not "refused".
    // Send comes back once the stored reply has replaced its stream.
    await box.fill('[[fake:overflow]]')
    await expect(send).toBeEnabled()
    await send.click()
    await expect(box).toHaveValue('')
    await expect(page.getByTestId('chat-reply')).toHaveCount(2)
    const refused = page.getByTestId('chat-reply').last()
    await expect(refused).toHaveAttribute('data-status', 'error')
    await expect(refused.getByTestId('chat-error')).toContainText('too big for the model\'s context')

    // 0 detects again.
    const back = await request.patch(`/api/v1/providers/${providerId}`, { data: { context_tokens: 0 } })
    expect((await back.json()).context_tokens).toBeNull()
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

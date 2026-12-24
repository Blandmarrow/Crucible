import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// Decision 25 Step 11: `move_to_folder` analyst action against the fake LLM's
// `folder-action` reply. Counts uncaptioned images into `[[filter:1]]`, proposes
// `move_to_folder "curated/picks" filter:1`, confirms inline with no snapshot,
// manually moves one image to another folder, and runs Undo — verifying the untouched
// image returns to its original folder while the user-moved image stays put.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('analyst chat: move_to_folder runs inline and Undo leaves user-moved images alone', async ({ page, request }) => {
  const name = `e2e-step11-folder-${Date.now()}`
  const provRes = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(provRes.status(), await provRes.text()).toBeLessThan(300)
  const providerId: string = (await provRes.json()).id
  try {
    const probeTools = await request.post(`/api/v1/providers/${providerId}/probe-tools`, {
      data: { model: 'fake-chat' },
    })
    expect(probeTools.status(), await probeTools.text()).toBe(200)

    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'f1.png', 'ep01')
    await uploadViaApi(request, ds.id, 'f2.png', 'ep02')

    const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(chatRes.status(), await chatRes.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:folder-action]] Move these to curated/picks')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 20_000 })
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('Move 2 images to "curated/picks/"')
    await expect(card.getByTestId('action-scope')).toContainText('filter 1')
    await expect(card.getByTestId('action-note').filter({ hasText: 'Creates the new folder' })).toHaveCount(1)
    await expect(card.getByTestId('action-snapshot-plan')).toContainText('You can undo this action from this card')
    await expect(card.getByTestId('action-thumbnails').locator('img')).toHaveCount(2)

    // Inline: completes on Confirm with no job or snapshot.
    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done')
    await expect(card.getByTestId('action-summary')).toContainText('Moved 2 images to "curated/picks/".')

    const readFolders = async () => {
      const list: { id: string; filename: string; subfolder: string }[] = await (
        await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '20' } })
      ).json()
      return Object.fromEntries(list.map((img) => [img.filename, img]))
    }

    const afterMove = await readFolders()
    expect(afterMove['f1.png'].subfolder).toBe('curated/picks')
    expect(afterMove['f2.png'].subfolder).toBe('curated/picks')

    // User moves f2.png manually to another folder before clicking Undo.
    const manual = await request.post('/api/v1/images/batch/move-subfolder', {
      data: { image_ids: [afterMove['f2.png'].id], subfolder: 'manual-keep', rename_on_move: false },
    })
    expect(manual.status(), await manual.text()).toBe(200)

    await card.getByRole('button', { name: 'Undo' }).click()
    await expect(card).toHaveAttribute('data-status', 'undone')
    await expect(card.getByTestId('action-undone')).toContainText(
      'Moved 1 image back to its previous folder; 1 was moved since and left where it is.',
    )
    await expect(card.getByRole('button', { name: 'Undo' })).toHaveCount(0)

    const afterUndo = await readFolders()
    expect(afterUndo['f1.png'].subfolder).toBe('ep01')
    expect(afterUndo['f2.png'].subfolder).toBe('manual-keep')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

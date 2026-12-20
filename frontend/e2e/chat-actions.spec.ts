import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// Action cards in the analyst chat (M12 phase 4b), against the fake LLM's `actions`
// reply: `score unscored_technical` and `score unscored_aesthetic`. Confirmed with
// versioning on, an action takes a snapshot, queues its score job and shows both; with
// versioning off, the card says why and Confirm stays off. See
// docs/dev/analyst/action-card.md § The card.
//
// Technical scoring runs CPU-only OpenCV without torch; the journey still accepts
// either terminal state (`completed` or `failed`) so it focuses on the card
// reporting the job's end rather than scorer availability. Scoring itself is
// covered in backend/tests/test_chat_actions.py and e2e/quality.spec.ts.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

/** Run `body` with the app-wide versioning mode set, and put the old one back after:
 *  the setting is shared by every spec on this backend. */
async function withVersioning(request: APIRequestContext, mode: string, body: () => Promise<void>) {
  const before = (await (await request.get('/api/v1/settings/thresholds')).json()).versioning_mode as string
  const set = await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: mode } })
  expect(set.status(), await set.text()).toBe(200)
  try {
    await body()
  } finally {
    await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: before } })
  }
}

async function chatWithActions(request: APIRequestContext, name: string) {
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  const ds = await createDatasetViaApi(request, name)
  await uploadViaApi(request, ds.id, 'a1.png')
  const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
  expect(created.status(), await created.text()).toBe(201)
  return { providerId, datasetId: ds.id as string }
}

test('analyst chat: a confirmed action takes a snapshot, then scores', async ({ page, request }) => {
  const name = `e2e-chat-actions-${Date.now()}`
  await withVersioning(request, 'manual', async () => {
    const { providerId, datasetId } = await chatWithActions(request, name)
    try {
      await page.goto(`/datasets/${datasetId}/chat`)
      const box = page.getByLabel('Message')
      await box.fill('[[fake:actions]] What should I fix?')
      await box.press('Enter')
      const reply = page.getByTestId('chat-reply').last()
      await expect(reply).toHaveAttribute('data-status', 'complete')
      // The block shows as two cards, never as text.
      await expect(reply).not.toContainText('crucible-actions')
      const cards = reply.getByTestId('action-card')
      await expect(cards).toHaveCount(2)
      const technical = cards.nth(0)
      const aesthetic = cards.nth(1)
      await expect(technical).toContainText('Score 1 image with no technical score')
      await expect(technical.getByTestId('action-checks')).toContainText('technical check')
      // The setting is on by default, so the card says a snapshot comes first.
      await expect(technical.getByTestId('action-snapshot-plan')).toContainText('A snapshot is taken first')

      // "Show images" opens the scope as it is now.
      await technical.getByRole('button', { name: 'Show images' }).click()
      await expect(page.getByRole('heading', { name: 'Score 1 image with no technical score' })).toBeVisible()
      await expect(page.getByRole('img', { name: 'a1.png' })).toBeVisible()
      // The modal's close button, not the image's delete button (also "×").
      await page.locator('button.icon-btn', { hasText: '×' }).click()
      await expect(page.getByRole('img', { name: 'a1.png' })).toHaveCount(0)

      // An unscored scope pre-selects no aesthetic model: Confirm waits for a pick.
      const confirmAesthetic = aesthetic.getByRole('button', { name: 'Confirm' })
      await expect(confirmAesthetic).toBeDisabled()
      await aesthetic.getByRole('combobox').selectOption('v2_5')
      await expect(confirmAesthetic).toBeEnabled()
      // Rejected and brought back, it is pending again; rejected, it stays so.
      await aesthetic.getByRole('button', { name: 'Reject' }).click()
      await expect(aesthetic).toHaveAttribute('data-status', 'rejected')
      await aesthetic.getByRole('button', { name: 'Undo' }).click()
      await expect(aesthetic).toHaveAttribute('data-status', 'pending')
      await aesthetic.getByRole('button', { name: 'Reject' }).click()
      await expect(aesthetic).toHaveAttribute('data-status', 'rejected')

      // Confirmed: the snapshot first, then the score job, whose end the card follows.
      await technical.getByRole('button', { name: 'Confirm' }).click()
      await expect(technical).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
      await expect(technical.getByTestId('action-snapshot')).toContainText('Snapshot taken')
      await expect(technical.getByTestId('action-score-job')).toHaveAttribute('data-status', /^(completed|failed)$/, { timeout: 30_000 })
      // Run once: a confirmed card offers no second Confirm.
      await expect(technical.getByRole('button', { name: 'Confirm' })).toHaveCount(0)

      // The snapshot is on the Versions page, marked as the analyst's. The page opens
      // beside the chat, in a new pane, and the chat stays where it was: before the
      // fix it replaced the chat (the user's ruling of 2026-12-09).
      await technical.getByRole('button', { name: 'Versions' }).click()
      const panes = page.getByTestId('pane-leaf')
      await expect(panes).toHaveCount(2)
      await expect(panes.nth(0).getByTestId('action-card')).toHaveCount(2)
      await expect(panes.nth(1).getByText('Analyst action', { exact: true })).toBeVisible()
      await expect(panes.nth(1).getByText('Taken by the analyst before: Score 1 image with no technical score.')).toBeVisible()
    } finally {
      await request.delete(`/api/v1/providers/${providerId}`)
    }
  })
})

test('analyst chat: with versioning off, an action is refused before it runs', async ({ page, request }) => {
  const name = `e2e-chat-actions-off-${Date.now()}`
  await withVersioning(request, 'off', async () => {
    const { providerId, datasetId } = await chatWithActions(request, name)
    try {
      await page.goto(`/datasets/${datasetId}/chat`)
      const box = page.getByLabel('Message')
      await box.fill('[[fake:actions]] What should I fix?')
      await box.press('Enter')
      const reply = page.getByTestId('chat-reply').last()
      await expect(reply).toHaveAttribute('data-status', 'complete')
      const technical = reply.getByTestId('action-card').first()
      await expect(technical.getByTestId('action-refusal')).toContainText('Versioning is off')
      await expect(technical.getByRole('button', { name: 'Confirm' })).toBeDisabled()
      await expect(technical).toHaveAttribute('data-status', 'pending')
      const versions = await (await request.get(`/api/v1/datasets/${datasetId}/versions`)).json()
      expect(versions).toHaveLength(0)
    } finally {
      await request.delete(`/api/v1/providers/${providerId}`)
    }
  })
})

// A finished action refreshes what it may have changed. `move_to_rejects` files images
// under a `rejects/` folder that may be new, and the job's end event does not say which
// action ran, so every action's end refreshes the folder list. The flag findings that
// action takes need real scores, which this runner cannot make; the journey stands in
// for it by filing the image through the API, which the page's cache never hears of,
// and then running the score action: its end must bring the new folder into the gallery
// beside the chat.
test('analyst chat: a finished action refreshes the folder list beside it', async ({ page, request }) => {
  const name = `e2e-chat-actions-refresh-${Date.now()}`
  await withVersioning(request, 'manual', async () => {
    const { providerId, datasetId } = await chatWithActions(request, name)
    try {
      await page.goto(`/datasets/${datasetId}/gallery`)
      await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
      const panes = page.getByTestId('pane-leaf')
      await expect(panes).toHaveCount(2)
      const gallery = panes.nth(0)
      const chat = panes.nth(1)
      await expect(gallery.locator('img[src*="/thumbnail"]')).toHaveCount(1)

      const box = chat.getByLabel('Message')
      await box.fill('[[fake:actions]] What should I fix?')
      await box.press('Enter')
      const reply = chat.getByTestId('chat-reply').last()
      await expect(reply).toHaveAttribute('data-status', 'complete')
      const technical = reply.getByTestId('action-card').first()
      await expect(technical.getByRole('button', { name: 'Confirm' })).toBeEnabled()

      const listed = await (await request.get('/api/v1/images/', { params: { dataset_id: datasetId } })).json()
      const moved = await request.post('/api/v1/images/batch/move-subfolder', {
        data: { image_ids: [listed[0].id], subfolder: 'rejects', rename_on_move: false },
      })
      expect(moved.status(), await moved.text()).toBe(200)
      await expect(gallery.locator('.subfolder-row', { hasText: 'rejects' })).toHaveCount(0)

      await technical.getByRole('button', { name: 'Confirm' }).click()
      await expect(technical).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
      await expect(gallery.locator('.subfolder-row', { hasText: 'rejects' })).toBeVisible()
    } finally {
      await request.delete(`/api/v1/providers/${providerId}`)
    }
  })
})

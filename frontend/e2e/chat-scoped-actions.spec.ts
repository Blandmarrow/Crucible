import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// Decision 25 Step 10: `score`, `check_captions`, and `move_to_rejects` on a `[[filter:N]]`.
// Against the fake LLM's `filter-actions` reply, the analyst counts subfolder `batch1` into
// `[[filter:1]]` and proposes all three actions on it:
// 1) `score filter:1` starts with no checks ticked (Confirm disabled); ticking Aesthetic
//    reveals the conditional Aesthetic model picker; switching to Technical enables Confirm
//    and queues scoring behind a snapshot.
// 2) `check_captions filter:1` checks the 2 captioned images in `batch1` (leaving `other`
//    untouched) and reports `1 of 2 captions may not match.` on the card.
// 3) `move_to_rejects filter:1` moves only `batch1` into `rejects/batch1/` with
//    `gate_rejected: true` and `gate_reasons: ["analyst_rejected"]`.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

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

test('analyst chat: score, check_captions, and move_to_rejects run on a [[filter:N]]', async ({ page, request }) => {
  const name = `e2e-step10-scoped-${Date.now()}`
  await withVersioning(request, 'auto', async () => {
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
      const probeLogprobs = await request.post(`/api/v1/providers/${providerId}/probe-logprobs`, {
        data: { model: 'fake-chat' },
      })
      expect(probeLogprobs.status(), await probeLogprobs.text()).toBe(200)
      const probeVision = await request.post(`/api/v1/providers/${providerId}/probe-vision`, {
        data: { model: 'fake-chat' },
      })
      expect(probeVision.status(), await probeVision.text()).toBe(200)

      const ds = await createDatasetViaApi(request, name)
      await uploadViaApi(request, ds.id, 'b1.png', 'batch1')
      await uploadViaApi(request, ds.id, 'b2.png', 'batch1')
      await uploadViaApi(request, ds.id, 'other.png', 'other')
      const imgs: { id: string; filename: string }[] = await (
        await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '20' } })
      ).json()
      const byName = Object.fromEntries(imgs.map((i) => [i.filename, i]))
      const b1 = byName['b1.png']
      const b2 = byName['b2.png']
      const other = byName['other.png']
      expect(b1 && b2 && other).toBeTruthy()

      for (const [id, caption] of [
        [b1.id, 'a matching caption'],
        [b2.id, '[[fake:no]] wrong caption'],
        [other.id, 'outside batch1'],
      ] as const) {
        const put = await request.put(`/api/v1/captions/image/${id}`, { data: { caption_text: caption } })
        expect(put.status(), await put.text()).toBeLessThan(300)
      }

      const chat = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
      expect(chat.status(), await chat.text()).toBe(201)

      await page.goto(`/datasets/${ds.id}/chat`)
      const box = page.getByLabel('Message')
      await box.fill('[[fake:filter-actions]] Act on batch1')
      await box.press('Enter')

      const reply = page.getByTestId('chat-reply').last()
      await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 20_000 })
      const cards = reply.getByTestId('action-card')
      await expect(cards).toHaveCount(3)

      // 1. Score on filter:1 — multi-select checks + conditional Aesthetic model picker.
      const scoreCard = cards.nth(0)
      await expect(scoreCard).toContainText('Score 2 images')
      await expect(scoreCard.getByTestId('action-scope')).toContainText('filter 1')
      const scoreConfirm = scoreCard.getByRole('button', { name: 'Confirm' })
      await expect(scoreConfirm).toBeDisabled()
      await expect(scoreCard.getByRole('combobox')).toHaveCount(0)

      // Ticking Aesthetic reveals the model picker and keeps Confirm off until picked.
      await scoreCard.getByTestId('action-choice-checks-aesthetic').check()
      const aestheticSelect = scoreCard.getByRole('combobox')
      await expect(aestheticSelect).toBeVisible()
      await expect(scoreConfirm).toBeDisabled()
      await aestheticSelect.selectOption('laion')
      await expect(scoreConfirm).toBeEnabled()

      // Switching to Technical hides the model picker and updates the live checks summary.
      await scoreCard.getByTestId('action-choice-checks-aesthetic').uncheck()
      await expect(scoreCard.getByRole('combobox')).toHaveCount(0)
      await expect(scoreConfirm).toBeDisabled()
      await scoreCard.getByTestId('action-choice-checks-technical').check()
      await expect(scoreCard.getByTestId('action-checks')).toContainText('technical check')
      await expect(scoreCard.getByTestId('action-checks')).toContainText('re-checks duplicates')
      await expect(scoreConfirm).toBeEnabled()

      await scoreConfirm.click()
      await expect(scoreCard).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
      await expect(scoreCard.getByTestId('action-score-job')).toHaveAttribute(
        'data-status', /^(completed|failed)$/, { timeout: 30_000 },
      )

      // 2. Check captions on filter:1 — checks only batch1 (2 images) against fake LLM.
      const checkCard = cards.nth(1)
      await expect(checkCard).toContainText('Check 2 captions against their images')
      await expect(checkCard.getByTestId('action-scope')).toContainText('filter 1')
      const checkSelect = checkCard.getByRole('combobox')
      await checkSelect.selectOption(`${providerId}:fake-chat`)
      await checkCard.getByRole('button', { name: 'Confirm' }).click()
      await expect(checkCard).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
      const checkJobLine = checkCard.getByTestId('action-check-job')
      await expect(checkJobLine).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
      await expect(checkJobLine).toContainText('1 of 2 captions may not match.')

      // Verify `other.png` outside filter:1 was not checked.
      const otherAfterCheck = await (await request.get(`/api/v1/images/${other.id}`)).json()
      expect(otherAfterCheck.caption_match_verdict).toBeNull()

      // 3. Move to rejects on filter:1 — files under rejects/batch1 with analyst_rejected.
      const rejectsCard = cards.nth(2)
      await expect(rejectsCard).toContainText('Move 2 images to rejects/')
      await expect(rejectsCard.getByTestId('action-scope')).toContainText('filter 1')
      await expect(rejectsCard).toContainText('rejects/batch1/')
      await rejectsCard.getByRole('button', { name: 'Confirm' }).click()
      await expect(rejectsCard).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
      await expect(rejectsCard.getByTestId('action-summary')).toContainText('Moved 2 images to rejects/ and flagged them.')

      for (const id of [b1.id, b2.id]) {
        const img = await (await request.get(`/api/v1/images/${id}`)).json()
        expect(img.subfolder).toBe('rejects/batch1')
        expect(img.quality_flags.gate_rejected).toBe(true)
        expect(img.quality_flags.gate_reasons).toEqual(['analyst_rejected'])
      }
      const otherAfterMove = await (await request.get(`/api/v1/images/${other.id}`)).json()
      expect(otherAfterMove.subfolder).toBe('other')
      expect(otherAfterMove.quality_flags?.gate_rejected).toBeFalsy()
    } finally {
      await request.delete(`/api/v1/providers/${providerId}`)
    }
  })
})

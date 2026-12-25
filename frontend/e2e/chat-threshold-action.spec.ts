import { deflateSync } from 'node:zlib'
import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// Decision 25 Step 16: `set_threshold` analyst action against the fake LLM's
// `threshold-action` reply. Scores one solid PNG and one high-contrast checkerboard PNG
// at blur_threshold=50000, receives `set_threshold blur_threshold 150`, verifies the
// shared-threshold notice and exact before -> after count, confirms inline, opens
// Step 15's ReflagModal via "Re-flag this dataset…", and verifies Undo restores 50000.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

function crc32(buf: Buffer): number {
  let c = 0xffffffff
  for (let i = 0; i < buf.length; i++) {
    c ^= buf[i]
    for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (c & 1 ? 0xedb88320 : 0)
  }
  return (c ^ 0xffffffff) >>> 0
}

function pngChunk(type: string, data: Buffer): Buffer {
  const head = Buffer.alloc(4)
  head.writeUInt32BE(data.length, 0)
  const tag = Buffer.from(type, 'ascii')
  const crcBuf = Buffer.alloc(4)
  crcBuf.writeUInt32BE(crc32(Buffer.concat([tag, data])), 0)
  return Buffer.concat([head, tag, data, crcBuf])
}

/** 16x16 medium-contrast checkerboard PNG: Laplacian variance ~1,600 (between 150 and 50,000). */
function texturedPng(): Buffer {
  const w = 16
  const h = 16
  const raw = Buffer.alloc(h * (1 + w * 3))
  for (let y = 0; y < h; y++) {
    const row = y * (1 + w * 3)
    raw[row] = 0
    for (let x = 0; x < w; x++) {
      const v = (x + y) % 2 === 0 ? 130 : 120
      const p = row + 1 + x * 3
      raw[p] = v
      raw[p + 1] = v
      raw[p + 2] = v
    }
  }
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(w, 0)
  ihdr.writeUInt32BE(h, 4)
  ihdr[8] = 8
  ihdr[9] = 2
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', deflateSync(raw)),
    pngChunk('IEND', Buffer.alloc(0)),
  ])
}

test('analyst chat: set_threshold previews count, saves globally, opens ReflagModal, and Undoes', async ({ page, request }) => {
  const name = `e2e-step16-threshold-${Date.now()}`
  const origThresholds = await (await request.get('/api/v1/settings/thresholds')).json()
  const provRes = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(provRes.status(), await provRes.text()).toBeLessThan(300)
  const providerId: string = (await provRes.json()).id

  try {
    await request.patch('/api/v1/settings/thresholds', {
      data: { blur_threshold: 50000.0, versioning_mode: 'off' },
    })

    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'flat.png')
    const upTex = await request.post('/api/v1/images/upload', {
      params: { dataset_id: ds.id, subfolder: '' },
      multipart: {
        files: { name: 'sharp.png', mimeType: 'image/png', buffer: texturedPng() },
      },
    })
    expect(upTex.status(), await upTex.text()).toBe(201)

    // Score technical (GPU-free, OpenCV) at 50000 so both images start flagged blurry.
    const scoreResp = await request.post('/api/v1/quality/score', {
      data: { dataset_id: ds.id, run_aesthetic: false, run_technical: true },
    })
    expect(scoreResp.status(), await scoreResp.text()).toBe(200)
    const { job_id: scoreJobId } = await scoreResp.json()
    await expect.poll(async () => {
      const jobs = await (await request.get(`/api/v1/jobs/?dataset_id=${ds.id}`)).json()
      return jobs.find((j: { id: string }) => j.id === scoreJobId)?.status
    }, { timeout: 15_000 }).toBe('completed')

    const chatRes = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(chatRes.status(), await chatRes.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:threshold-action]] Suggest a better blur threshold')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 20_000 })
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('Set blur threshold to 150')
    await expect(card.getByTestId('action-note').filter({ hasText: 'shared by every dataset' })).toHaveCount(1)
    await expect(card.getByTestId('action-note').filter({ hasText: 'would flag 1 image outside rejects/' })).toHaveCount(1)
    await expect(card.getByTestId('action-snapshot-plan')).toContainText('does not modify images')

    // Confirm updates the global threshold inline without changing stored flags yet.
    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done')
    await expect(card.getByTestId('action-summary')).toContainText(
      'Set blur threshold from 50000 to 150 (shared by all datasets).',
    )
    const afterConfirm = await (await request.get('/api/v1/settings/thresholds')).json()
    expect(afterConfirm.blur_threshold).toBe(150)

    // Open Step 15's ReflagModal directly from the finished threshold card.
    await card.getByTestId('action-reflag-threshold').click()
    const modal = page.getByRole('dialog', { name: 'Re-flag from stored scores' })
    await expect(modal).toBeVisible()
    await expect(modal).toContainText('50000 → 150')
    await expect(modal).toContainText('2 → 1')
    await modal.getByRole('button', { name: 'Re-flag now' }).click()
    await expect(modal).toHaveCount(0)

    // Verify sharp.png flipped is_blurry -> false while flat.png stayed blurry.
    const imgs: { filename: string; quality_flags: { is_blurry?: boolean } }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
    ).json()
    const byName = Object.fromEntries(imgs.map((i) => [i.filename, i]))
    expect(byName['sharp.png'].quality_flags.is_blurry).toBe(false)
    expect(byName['flat.png'].quality_flags.is_blurry).toBe(true)

    // Undo restores blur_threshold back to 50000.
    await card.getByRole('button', { name: 'Undo' }).click()
    await expect(card).toHaveAttribute('data-status', 'undone')
    await expect(card.getByTestId('action-undone')).toContainText(
      'Restored blur threshold to 50000 (shared by all datasets).',
    )
    await expect(card.getByTestId('action-reflag-threshold')).toHaveCount(0)
    const afterUndo = await (await request.get('/api/v1/settings/thresholds')).json()
    expect(afterUndo.blur_threshold).toBe(50000)
  } finally {
    await request.patch('/api/v1/settings/thresholds', {
      data: {
        blur_threshold: origThresholds.blur_threshold,
        versioning_mode: origThresholds.versioning_mode,
      },
    })
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

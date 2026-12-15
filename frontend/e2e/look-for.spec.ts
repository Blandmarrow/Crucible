import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { deflateSync } from 'node:zlib'
import { createDatasetViaApi } from './helpers'

// M12 batch G2b: the gallery's "Look for…" dialog against the fake LLM
// (backend/tests/fake_llm.py). Asked whether an image shows a bare colour ("red"), the fake
// answers by the image's centre pixel, so one run gets yeses and noes. e2e has no torch,
// so the run is unordered: the trial is 25 of the 27 images in a fixed shuffle.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
  return c >>> 0
})
function crc32(buf: Buffer): number {
  let c = 0xffffffff
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}
function chunk(type: string, data: Buffer): Buffer {
  const len = Buffer.alloc(4)
  len.writeUInt32BE(data.length)
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data])
  const crc = Buffer.alloc(4)
  crc.writeUInt32BE(crc32(body))
  return Buffer.concat([len, body, crc])
}
/** A 16x16 PNG of one colour. */
function solidPng(r: number, g: number, b: number): Buffer {
  const size = 16
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(size, 0)
  ihdr.writeUInt32BE(size, 4)
  ihdr[8] = 8 // bit depth
  ihdr[9] = 2 // truecolour
  const row = Buffer.concat([Buffer.from([0]), Buffer.from(Array.from({ length: size }, () => [r, g, b]).flat())])
  const raw = Buffer.concat(Array.from({ length: size }, () => row))
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr), chunk('IDAT', deflateSync(raw)), chunk('IEND', Buffer.alloc(0)),
  ])
}

async function setup(request: APIRequestContext, red: number, blue: number) {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-look-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  const ds = await createDatasetViaApi(request, `e2e-look-${stamp}`)
  const files = [
    ...Array.from({ length: red }, (_, i) => ({ name: `red${i}.png`, buffer: solidPng(220, 20, 20) })),
    ...Array.from({ length: blue }, (_, i) => ({ name: `blue${i}.png`, buffer: solidPng(20, 20, 220) })),
  ]
  for (const f of files) {
    const up = await request.post('/api/v1/images/upload', {
      params: { dataset_id: ds.id, subfolder: '' },
      multipart: { files: { name: f.name, mimeType: 'image/png', buffer: f.buffer } },
    })
    expect(up.status(), await up.text()).toBe(201)
  }
  return { ds, providerId }
}

/** Captioning page: pass the logprobs check, which also remembers the choice the dialog uses. */
async function passLogprobs(page: Page, datasetId: string) {
  await page.goto(`/datasets/${datasetId}/captioning`)
  await page.getByRole('tab', { name: 'Check captions' }).click()
  const panel = page.getByTestId('check-captions')
  await panel.getByRole('button', { name: 'Check logprobs' }).click()
  await expect(panel.getByTestId('logprobs-check-verdict')).toHaveText('returns logprobs')
  await panel.getByRole('button', { name: /fake-vision/ }).first().click()
}

test('look for: a trial, the rest, a label and the matches in the gallery', async ({ page, request }) => {
  const { ds, providerId } = await setup(request, 9, 18)
  try {
    await passLogprobs(page, ds.id)
    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByTestId('look-for-btn').click()
    const dialog = page.getByRole('dialog', { name: 'Look for' })
    await expect(dialog.getByTestId('look-for-scope')).toContainText('27 images in the whole dataset')
    await expect(dialog.getByTestId('look-for-model')).toContainText('fake-vision')
    // No vector anywhere, or (in CI) no torch at all: either way the dialog says the run is
    // a fixed shuffle.
    await expect(dialog.getByTestId('look-for-no-vector').or(dialog.getByTestId('look-for-no-clip'))).toBeVisible()

    await dialog.getByTestId('look-for-phrase').fill('red')
    await dialog.getByTestId('look-for-start').click()

    const results = page.getByRole('dialog', { name: 'Look for: results' })
    await expect(results.getByTestId('look-for-progress')).toContainText('Done', { timeout: 30_000 })
    await expect(results.getByTestId('look-for-counts')).toContainText('2 not asked yet')

    await results.getByTestId('look-for-rest').click()
    await expect(results.getByTestId('look-for-counts')).toHaveText(/^9 yes · 18 no of 27 images$/, { timeout: 30_000 })
    await expect(results.getByTestId('look-for-yeses').locator('img')).toHaveCount(9)

    // Add as label: the phrase is the default name.
    await expect(results.getByTestId('look-for-label-name')).toHaveValue('red')
    await results.getByTestId('look-for-label-add').click()
    await expect(page.getByText(/Made the label "red": 9 images newly labelled/)).toBeVisible()

    // The matches open as a gallery filter.
    await results.getByTestId('look-for-open').click()
    await expect(results).toHaveCount(0)
    await expect(page.getByTestId('link-filter')).toContainText('Found "red"')
    await expect(page.getByTestId('gallery-tile')).toHaveCount(9)
    for (const name of await page.getByTestId('gallery-tile').allTextContents()) expect(name).not.toContain('blue')

    // The run is listed, and reopens on its results.
    await page.getByTestId('link-filter').getByRole('button').click()
    await page.getByTestId('look-for-btn').click()
    await expect(dialog.getByTestId('look-for-recent')).toContainText('"red"')
    await dialog.getByTestId('look-for-recent').getByRole('button').first().click()
    await expect(results.getByTestId('look-for-counts')).toContainText('9 yes')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('look for: a reword keeps the fields and the exclusion goes in', async ({ page, request }) => {
  const { ds, providerId } = await setup(request, 1, 1)
  try {
    await passLogprobs(page, ds.id)
    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByTestId('look-for-btn').click()
    const dialog = page.getByRole('dialog', { name: 'Look for' })
    await dialog.getByTestId('look-for-phrase').fill('blue')
    await dialog.getByTestId('look-for-exclude').fill('red things')
    // Two images: no trial, one job over both.
    await dialog.getByRole('button', { name: 'Look at 2 images' }).click()
    const results = page.getByRole('dialog', { name: 'Look for: results' })
    await expect(results.getByTestId('look-for-counts')).toHaveText(/^1 yes · 1 no of 2 images$/, { timeout: 30_000 })
    await expect(results).toContainText('Not counting red things')
    await results.getByTestId('look-for-reword').click()
    await expect(dialog.getByTestId('look-for-phrase')).toHaveValue('blue')
    await expect(dialog.getByTestId('look-for-exclude')).toHaveValue('red things')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

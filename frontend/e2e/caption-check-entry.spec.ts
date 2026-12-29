import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { clickBarAction, createDatasetViaApi, uploadViaApi } from './helpers'

// M12: the caption check's two other entry points, against the fake LLM
// (backend/tests/fake_llm.py): the gallery toolbar's "Check captions" dialog and the
// image detail page's button. A caption holding [[fake:no]] gets a "no" verdict.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`
const CHOICE_KEY = 'caption-check-choice'

async function setup(request: APIRequestContext, captions: (string | null)[]) {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-entry-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  const ds = await createDatasetViaApi(request, `e2e-entry-${stamp}`)
  const names = captions.map((_, i) => `img${i}.png`)
  for (const n of names) await uploadViaApi(request, ds.id, n)
  const imgs: { id: string }[] = await (
    await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '10' } })
  ).json()
  expect(imgs).toHaveLength(captions.length)
  for (let i = 0; i < captions.length; i++) {
    const text = captions[i]
    if (text === null) continue
    const put = await request.put(`/api/v1/captions/image/${imgs[i].id}`, { data: { caption_text: text } })
    expect(put.status(), await put.text()).toBeLessThan(300)
  }
  return { ds, imgs, providerId }
}

/** Captioning page: pass logprobs + vision checks, which also remembers the choice in this browser. */
async function passLogprobs(page: Page, datasetId: string) {
  await page.goto(`/datasets/${datasetId}/captioning`)
  await page.getByRole('tab', { name: 'Check captions' }).click()
  const panel = page.getByTestId('check-captions')
  await panel.getByRole('button', { name: 'Check logprobs' }).click()
  await expect(panel.getByTestId('logprobs-check-verdict')).toHaveText('returns logprobs')
  await panel.getByRole('button', { name: 'Check vision' }).click()
  await expect(panel.getByTestId('vision-check-verdict')).toHaveText('sees images')
  // The choice is saved on the first pick, so make one explicitly.
  await panel.getByRole('button', { name: /fake-vision/ }).first().click()
}

test('gallery dialog: counts, skip then ask again, verdicts land', async ({ page, request }) => {
  const { ds, imgs, providerId } = await setup(request, ['a red square', 'a blue square [[fake:no]]', null])
  try {
    await passLogprobs(page, ds.id)

    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByTestId('select-all-btn').click()
    await expect(page.getByText('3 selected')).toBeVisible()
    await clickBarAction(page, 'Check captions')
    const dialog = page.getByRole('dialog', { name: 'Check 3 captions' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByTestId('check-dialog-summary')).toContainText('fake-vision')
    await expect(dialog.getByTestId('check-dialog-uncaptioned')).toContainText('1 has no caption')
    // Nothing answered yet, so no "ask again" box.
    await expect(dialog.getByTestId('check-dialog-again')).toHaveCount(0)
    await dialog.getByRole('button', { name: 'Check 2 captions' }).click()
    await expect(dialog).toHaveCount(0)

    await expect.poll(async () => {
      const no: { id: string }[] = await (
        await request.get('/api/v1/images/', { params: { dataset_id: ds.id, caption_match: 'no' } })
      ).json()
      return no.map((i) => i.id)
    }, { timeout: 30_000 }).toEqual([imgs[1].id])

    // Both answers are current now: skipped by default, asked again when ticked.
    await clickBarAction(page, 'Check captions')
    await expect(dialog.getByText('Off: those 2 are skipped, 0 are asked.')).toBeVisible()
    await expect(dialog.getByTestId('check-dialog-nothing')).toBeVisible()
    await dialog.getByTestId('check-dialog-again').check()
    await expect(dialog.getByRole('button', { name: 'Check 2 captions' })).toBeEnabled()

    await page.goto(`/datasets/${ds.id}/image/${imgs[0].id}`)
    await expect(page.getByTestId('caption-check-line')).toContainText('Caption check: yes')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('detail button: checks the one image', async ({ page, request }) => {
  const { ds, imgs, providerId } = await setup(request, ['a blue square [[fake:no]]'])
  try {
    await passLogprobs(page, ds.id)
    await page.goto(`/datasets/${ds.id}/image/${imgs[0].id}`)
    const button = page.getByTestId('caption-check-button')
    await expect(button).toHaveText('Check this caption')
    // Aligned full-width with Save and Merge redundant tags (not pushed to the right
    // by an empty flex-1 verdict placeholder).
    const saveBox = (await page.getByRole('button', { name: 'Save', exact: true }).boundingBox())!
    const checkBox = (await button.boundingBox())!
    expect(Math.abs(checkBox.x - saveBox.x)).toBeLessThanOrEqual(2)
    expect(Math.abs(checkBox.width - saveBox.width)).toBeLessThanOrEqual(2)
    await button.click()
    await expect(page.getByTestId('caption-check-line')).toContainText('Caption check: no', { timeout: 30_000 })
    await expect(page.getByTestId('caption-check-button')).toHaveText('Check again')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('detail button: no remembered choice opens the Captioning page in Check mode', async ({ page, request }) => {
  const { ds, imgs, providerId } = await setup(request, ['a green square'])
  try {
    await page.goto(`/datasets/${ds.id}/image/${imgs[0].id}`)
    // Write mode last, so landing in Check mode is the button's doing.
    await page.evaluate(([k, m]) => { localStorage.removeItem(k); localStorage.setItem(m, 'write') }, [CHOICE_KEY, 'captioning-mode'])
    await page.reload()
    await page.getByTestId('caption-check-button').click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/captioning`))
    await expect(page.getByRole('tab', { name: 'Check captions' })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByTestId('check-captions')).toBeVisible()
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

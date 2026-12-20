import { test, expect } from '@playwright/test'
import { createDatasetViaApi, pngBuffer, uploadViaApi } from './helpers'

// The Quality page's GPU-free surface: its panels, the subfolder scope select,
// the duplicates query, and technical-only scoring (OpenCV, no torch).
test('quality page renders its panels and scopes to a subfolder', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-quality-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'root.png')
  // A second image in a subfolder: the scope select only renders once a
  // non-root subfolder exists.
  const r = await request.post('/api/v1/images/upload', {
    params: { dataset_id: ds.id, subfolder: 'sub' },
    multipart: { files: { name: 'nested.png', mimeType: 'image/png', buffer: pngBuffer() } },
  })
  expect(r.status(), await r.text()).toBe(201)

  // The duplicates query is fired on mount and has no visible surface when the
  // dataset is clean — assert the request itself resolved.
  const duplicates = page.waitForResponse(
    (res) => res.url().includes('/api/v1/quality/duplicates/') && res.request().method() === 'GET',
  )

  await page.goto(`/datasets/${ds.id}/quality`)
  await expect(page.getByRole('heading', { name: 'Score images' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Run quality analysis' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Style similarity' })).toBeVisible()

  expect((await duplicates).status()).toBe(200)
  // No duplicates were flagged, so the group panel stays absent.
  await expect(page.getByRole('heading', { name: 'Duplicate groups' })).toHaveCount(0)

  // Default scoring selection: aesthetic + technical on, the rest off.
  const scorer = (label: string) =>
    page.locator('label').filter({ hasText: label }).getByRole('checkbox')
  await expect(scorer('Aesthetic score')).toBeChecked()
  await expect(scorer('Technical · OpenCV')).toBeChecked()
  await expect(scorer('NSFW detection · Marqo')).not.toBeChecked()

  // The aesthetic model picker: a per-run choice with a sticky default. It is a
  // sub-row rather than a control inside the checkbox's `<label>`, which is what
  // keeps `scorer('Aesthetic score')` above unambiguous.
  const model = page.getByLabel('Aesthetic model')
  await expect(model).toHaveValue('laion')
  await model.selectOption('v2_5')

  // The per-layer DINOv2 option is conditional on DINOv2 itself being selected.
  await expect(page.getByText('DINOv2 per-layer embeds')).toHaveCount(0)
  await scorer('DINOv2 embeddings').check()
  await expect(page.getByText('DINOv2 per-layer embeds')).toBeVisible()

  // Subfolder scope. Matched by its content, not by DOM order: `.first()`
  // survived only by coincidence, and the page now renders a second select.
  const scope = page.locator('select').filter({ hasText: 'All subfolders' })
  await expect(scope).toContainText('sub (1)')
  await scope.selectOption('sub')
  await expect(scope).toHaveValue('sub')

  // The picker is sticky: it rides the same global QUALITY_WORKFLOW blob as the
  // scoring toggles, so a reload keeps it…
  await page.reload()
  await expect(page.getByLabel('Aesthetic model')).toHaveValue('v2_5')

  // …and *Reset to defaults* puts it back to LAION.
  await page.getByRole('button', { name: 'Reset to defaults' }).click()
  await expect(page.getByLabel('Aesthetic model')).toHaveValue('laion')
})

// The style-similarity panel's prerequisite: it reads embeddings a *scoring* run
// writes, and every mode answers 400 when the column it reads is empty. This
// dataset has none, which makes the whole check deterministic and GPU-free — and
// it is the cheapest end-to-end proof of GET /quality/embedding-coverage.
test('style similarity defaults to layer 7 and refuses to run without embeddings', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-style-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')

  const coverage = page.waitForResponse(
    (res) => res.url().includes('/api/v1/quality/embedding-coverage/') && res.request().method() === 'GET',
  )

  await page.goto(`/datasets/${ds.id}/quality`)
  // Collapsed by default, and the query is `enabled`-gated on it being open.
  await page.getByRole('button', { name: 'Expand style similarity' }).click()
  expect((await coverage).status()).toBe(200)

  // The layer select only renders for dino/combined, so pick a mode first. This
  // proves the initial default; the reset-on-CLIP effect is not exercised here.
  await page.getByRole('button', { name: 'CLIP + DINOv2', exact: true }).click()

  // Layer 7, not "Layer 12"/final. The final embedding is a separate option
  // because it is a different vector, not a relabelling of layer 12.
  const layer = page.locator('select').filter({ hasText: 'Final embedding' })
  await expect(layer).toHaveValue('7')

  // Nothing in this dataset has CLIP or per-layer DINOv2 embeddings, so the run
  // would be a guaranteed 400 — the page says so instead of letting it fail.
  await expect(page.getByTestId('style-embedding-warning')).toBeVisible()
  const score = page.getByRole('button', { name: /Score similarity/ })
  await expect(score).toBeDisabled()
  await expect(score).toHaveAttribute('title', /would fail/)
})

// "Score what's missing" is the resume path: the same run, narrowed to images
// missing a check's result or marked stale. The POST is answered here rather than
// by the backend, so no scorer runs (they need torch); what is checked is the
// request the button sends and the page's answer to "nothing left".
test("score what's missing sends only_unscored and reports nothing left", async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-quality-missing-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'a.png')

  let body: Record<string, unknown> | null = null
  await page.route('**/api/v1/quality/score', async (route) => {
    body = route.request().postDataJSON()
    await route.fulfill({ json: { job_id: null, message: 'Nothing left to score' } })
  })

  await page.goto(`/datasets/${ds.id}/quality`)
  await page.getByRole('button', { name: "Score what's missing" }).click()
  await expect(page.getByText('Nothing left to score')).toBeVisible()
  expect(body).toMatchObject({ dataset_id: ds.id, only_unscored: true })
  expect(body).not.toHaveProperty('only_mismatched')
})

// Technical-only scoring runs OpenCV on CPU and must not import torch or
// aesthetic_scorer. CI installs opencv-python-headless without torch, so this
// exercises the real backend job end to end.
test('technical-only scoring completes without torch and records technical scores', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-quality-tech-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'sample.png')

  await page.goto(`/datasets/${ds.id}/quality`)
  const scorer = (label: string) =>
    page.locator('label').filter({ hasText: label }).getByRole('checkbox')
  await scorer('Aesthetic score').uncheck()
  await expect(scorer('Technical · OpenCV')).toBeChecked()

  const scoreRes = page.waitForResponse(
    (res) => res.url().includes('/api/v1/quality/score') && res.request().method() === 'POST',
  )
  await page.getByRole('button', { name: 'Run scoring' }).click()
  const posted = await scoreRes
  expect(posted.status()).toBe(200)
  const { job_id: jobId } = await posted.json()
  expect(jobId).toBeTruthy()

  // Poll the real job row until terminal, then verify scores landed on the image.
  await expect
    .poll(
      async () => {
        const r = await request.get(`/api/v1/jobs/${jobId}`)
        expect(r.status()).toBe(200)
        return (await r.json()).status
      },
      { timeout: 30_000 },
    )
    .toBe('completed')

  const listRes = await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
  expect(listRes.status()).toBe(200)
  const items = await listRes.json()
  expect(items).toHaveLength(1)
  expect(typeof items[0].blur_score).toBe('number')
  expect(typeof items[0].luminance_score).toBe('number')
  expect(items[0].aesthetic_score).toBeNull()
})

// CSS-variable colour tokens with Tailwind slash-opacity modifiers (bg-accent/10,
// bg-accent/30) must emit real CSS via color-mix() rather than silently dropping.
test('accent opacity utilities render visible backgrounds on selected rows and references', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-accent-tint-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'ref.png')
  const listRes = await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
  expect(listRes.status()).toBe(200)
  const items = await listRes.json()
  const imgId: string = items[0].id

  // 1. StyleReferencePicker's bg-accent/30 overlay on a selected dataset reference.
  await page.goto(`/datasets/${ds.id}/quality`)
  await page.getByRole('button', { name: 'Expand style similarity' }).click()
  const refBtn = page.getByRole('button', { name: 'ref.png' })
  await expect(refBtn).toBeVisible()
  await refBtn.click()
  const overlay = refBtn.locator('div.bg-accent\\/30')
  await expect(overlay).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  await expect(overlay).not.toHaveCSS('background-color', 'rgb(16, 185, 129)')

  // 2. ImageDetailPage's bg-accent/10 tint on the selected AI caption model row.
  // Auto-retrying `toHaveCSS` avoids racing the row's 150 ms `transition-colors`.
  await page.goto(`/datasets/${ds.id}/image/${imgId}`)
  await page.getByRole('button', { name: /Generate with AI/ }).click()
  const modelRow = page.getByRole('button', { name: /Florence-2-large/ })
  await modelRow.click()
  await expect(modelRow).toHaveAttribute('aria-pressed', 'true')
  await expect(modelRow).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  await expect(modelRow).not.toHaveCSS('background-color', 'rgb(16, 185, 129)')
})

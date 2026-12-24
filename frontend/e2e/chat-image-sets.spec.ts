import { test, expect, type APIRequestContext } from '@playwright/test'
import { execFileSync } from 'child_process'
import { clickBarAction, createDatasetViaApi, e2eDbPath, uploadViaApi } from './helpers'

// Decision 25 Step 6: visual search numbers its full match as a fixed image set
// (`[[filter:N]]`), opens in the gallery with Crucible's recipe chip, narrows with
// normal gallery filters, takes `add_label` across the entire match (larger than
// `search_visual`'s preview limit), and shows as gone in the gallery when the chat
// is deleted.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

function plantOrthogonalVectors(db: string, rows: Record<string, number>) {
  const py = `import json, sqlite3, struct, sys
c = sqlite3.connect(sys.argv[1])
for iid, axis in json.loads(sys.argv[2]).items():
    v = [0.0] * 768
    v[axis] = 1.0
    blob = struct.pack('<768e', *v)
    c.execute('update images set clip_embedding = ? where id = ?', (blob, iid))
c.commit()`
  const python = process.platform === 'win32' ? 'python' : 'python3'
  execFileSync(python, ['-I', '-c', py, db, JSON.stringify(rows)])
}

async function createFakeProvider(request: APIRequestContext, name: string): Promise<string> {
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  const toolsProbe = await request.post(`/api/v1/providers/${providerId}/probe-tools`, { data: {} })
  expect(toolsProbe.status(), await toolsProbe.text()).toBeLessThan(300)
  expect((await toolsProbe.json()).ok).toBe(true)
  return providerId
}

test('analyst step 6: visual search fixed set opens in gallery, narrows, takes add_label, and shows gone on chat delete', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const name = `e2e-step6-${stamp}`
  const providerId = await createFakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    // 14 images in cluster A (axis 0) + 6 in cluster B (axis 1).
    const filenames = [
      ...Array.from({ length: 14 }, (_, i) => `a${String(i).padStart(2, '0')}.png`),
      ...Array.from({ length: 6 }, (_, i) => `b${String(i).padStart(2, '0')}.png`),
    ]
    for (const f of filenames) await uploadViaApi(request, ds.id, f)

    const listed: { id: string; filename: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '100' } })
    ).json()
    expect(listed).toHaveLength(20)
    const vectors: Record<string, number> = {}
    for (const img of listed) {
      vectors[img.id] = img.filename.startsWith('a') ? 0 : 1
    }
    plantOrthogonalVectors(e2eDbPath(ds.folder_path), vectors)

    // Caption 4 of the cluster A images so gallery Captions filter narrows 14 -> 4.
    for (const img of listed.filter((i) => /^a0[0-3]\.png$/.test(i.filename))) {
      const cap = await request.put(`/api/v1/captions/image/${img.id}`, {
        data: { caption_text: 'a captioned cluster-a image', caption_style: 'natural' },
      })
      expect(cap.ok(), await cap.text()).toBeTruthy()
    }

    const createdChat = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(createdChat.status(), await createdChat.text()).toBe(201)

    // Select a00.png in gallery and open analyst chat beside it (image:1 = a00.png).
    await page.goto(`/datasets/${ds.id}/gallery`)
    await expect(page.getByTestId('gallery-tile')).toHaveCount(20)
    await page.getByTestId('select-a00.png').click()
    await clickBarAction(page, 'Ask the analyst')

    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const gallery = panes.nth(0)
    const chat = panes.nth(1)

    // Send [[fake:visual-set]] (calls search_visual with limit=4 -> full match = 14).
    const box = chat.getByLabel('Message')
    await box.fill('[[fake:visual-set]] Find every image like image 1 and label them.')
    await chat.getByRole('button', { name: 'Send' }).click()

    const reply = chat.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })

    // Chat chip shows fixed set recipe and full 14-image count.
    const setChip = reply.getByTestId('filter-ref-1').first()
    await expect(setChip).toHaveAttribute('data-set', 'true')
    await expect(setChip).toContainText('14 images')
    await expect(setChip).toContainText('fixed set: visual search like image 1 (balanced)')

    // Clicking the chip opens the fixed set in the gallery beside the chat.
    await setChip.click()
    const galleryChip = gallery.getByTestId('link-filter')
    await expect(galleryChip).toHaveAttribute('data-set', 'true')
    await expect(galleryChip).toContainText('fixed set: visual search like 1 example image (balanced)')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(14)

    // Normal gallery filters narrow the fixed set further (14 -> 4 captioned).
    await gallery.getByLabel('Captions').selectOption('true')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(4)
    await gallery.getByLabel('Captions').selectOption('')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(14)

    // Confirm `add_label "cluster-a" filter:1` on the whole 14-image set.
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('14 images')
    await expect(card).toContainText('fixed set: visual search like image 1 (balanced)')
    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done')

    // Verify all 14 cluster-A images got the label via API.
    const labels: { id: string; name: string }[] = await (await request.get('/api/v1/labels/')).json()
    const clusterLabel = labels.find((l) => l.name === 'cluster-a')
    expect(clusterLabel).toBeTruthy()
    const labeledCount = await (
      await request.get('/api/v1/images/count', {
        params: { dataset_id: ds.id, label_filter: JSON.stringify([clusterLabel!.id]) },
      })
    ).json()
    expect(labeledCount.count).toBe(14)

    // Deleting the chat cascades its sets -> gallery chip shows gone and matches 0 images.
    await chat.getByRole('button', { name: 'Delete this chat' }).click()
    await page.getByRole('dialog').getByRole('button', { name: /Delete/i }).click()
    await expect(galleryChip).toHaveAttribute('data-set-gone', 'true')
    await expect(galleryChip).toContainText('Fixed set · gone (matches nothing)')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(0)
  } finally {
    const labelsRes = await request.get('/api/v1/labels/')
    if (labelsRes.ok()) {
      const allLabels: { id: string; name: string }[] = await labelsRes.json()
      const left = allLabels.find((l) => l.name === 'cluster-a')
      if (left) await request.delete(`/api/v1/labels/${left.id}`)
    }
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

function plantNearDuplicateData(
  db: string,
  videoId: string,
  datasetId: string,
  rows: { id: string; axis: number; cos: number; blur: number; isDup?: boolean; dupOf?: string }[],
) {
  const py = `import json, math, sqlite3, struct, sys
c = sqlite3.connect(sys.argv[1])
vid, ds_id = sys.argv[2], sys.argv[3]
c.execute(
    "insert into videos (id, dataset_id, filename, original_filename, file_path, created_at, updated_at) values (?, ?, ?, ?, ?, '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
    (vid, ds_id, 'ep01.mp4', 'ep01.mp4', 'videos/ep01.mp4'),
)
for idx, r in enumerate(json.loads(sys.argv[4])):
    v = [0.0] * 768
    v[r['axis']] = r['cos']
    if r['cos'] < 1.0:
        v[r['axis'] + 20 + idx] = math.sqrt(max(0.0, 1.0 - r['cos'] * r['cos']))
    blob = struct.pack('<768e', *v)
    flags = json.dumps({'is_duplicate': True, 'duplicate_of': r['dupOf']}) if r.get('isDup') else '{}'
    c.execute(
        'update images set clip_embedding = ?, blur_score = ?, source_video_id = ?, source_timestamp_ms = ?, quality_flags = ? where id = ?',
        (blob, r['blur'], vid, (idx + 1) * 1000, flags, r['id']),
    )
c.commit()`
  const python = process.platform === 'win32' ? 'python' : 'python3'
  execFileSync(python, ['-I', '-c', py, db, videoId, datasetId, JSON.stringify(rows)])
}

test('analyst step 7: find_near_duplicates returns extras & all-members fixed sets, opens extras in gallery, labels only extras, and shows gone on chat delete', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const name = `e2e-step7-${stamp}`
  const providerId = await createFakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    for (const f of ['nd01.png', 'nd02.png', 'nd03.png', 'nd04.png', 'nd05.png', 'nd06.png']) {
      await uploadViaApi(request, ds.id, f)
    }

    const listed: { id: string; filename: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '100' } })
    ).json()
    const byName = Object.fromEntries(listed.map((i) => [i.filename, i.id]))
    plantNearDuplicateData(e2eDbPath(ds.folder_path), `vid-${stamp}`, ds.id, [
      // Unflagged 3-image group: nd01 keep (blur 220), nd02 & nd03 extras (cos 0.99)
      { id: byName['nd01.png'], axis: 0, cos: 1.0, blur: 220 },
      { id: byName['nd02.png'], axis: 0, cos: 0.99, blur: 110 },
      { id: byName['nd03.png'], axis: 0, cos: 0.99, blur: 95 },
      // Distinct frame
      { id: byName['nd04.png'], axis: 1, cos: 1.0, blur: 150 },
      // Already-flagged duplicate pair (skipped by default)
      { id: byName['nd05.png'], axis: 2, cos: 1.0, blur: 180 },
      { id: byName['nd06.png'], axis: 2, cos: 0.995, blur: 100, isDup: true, dupOf: byName['nd05.png'] },
    ])

    const createdChat = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(createdChat.status(), await createdChat.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/gallery`)
    await expect(page.getByTestId('gallery-tile')).toHaveCount(6)
    await page.getByTestId('select-nd01.png').click()
    await clickBarAction(page, 'Ask the analyst')

    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const gallery = panes.nth(0)
    const chat = panes.nth(1)

    await chat.getByLabel('Message').fill('[[fake:near-dupes]] Find unflagged near-duplicates and label the extras.')
    await chat.getByRole('button', { name: 'Send' }).click()

    const reply = chat.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })

    // Collapsible tool summary uses our custom human-readable description.
    await expect(reply.getByTestId('chat-tool-call')).toContainText('Searched for near-duplicates (CLIP ≥ 0.96)')

    // Both fixed-set chips render with Crucible's labels and counts.
    const extrasChip = reply.getByTestId('filter-ref-1').first()
    await expect(extrasChip).toHaveAttribute('data-set', 'true')
    await expect(extrasChip).toContainText('2 images')
    await expect(extrasChip).toContainText('fixed set: extras from near-duplicates (CLIP ≥ 0.96)')

    const allChip = reply.getByTestId('filter-ref-2').first()
    await expect(allChip).toHaveAttribute('data-set', 'true')
    await expect(allChip).toContainText('3 images')
    await expect(allChip).toContainText('fixed set: near-duplicates (CLIP ≥ 0.96)')

    // Clicking the extras chip opens only the 2 extra copies in the gallery.
    await extrasChip.click()
    const galleryChip = gallery.getByTestId('link-filter')
    await expect(galleryChip).toHaveAttribute('data-set', 'true')
    await expect(galleryChip).toContainText('fixed set: extras from near-duplicates (CLIP ≥ 0.96)')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(2)

    // Confirming add_label labels only the 2 extras (kept nd01.png stays unlabeled).
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('2 images')
    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done')

    const labels: { id: string; name: string }[] = await (await request.get('/api/v1/labels/')).json()
    const ndLabel = labels.find((l) => l.name === 'near-dup-extra')
    expect(ndLabel).toBeTruthy()
    const labeledImgs: { filename: string }[] = await (
      await request.get('/api/v1/images/', {
        params: { dataset_id: ds.id, label_filter: JSON.stringify([ndLabel!.id]) },
      })
    ).json()
    expect(labeledImgs.map((i) => i.filename).sort()).toEqual(['nd02.png', 'nd03.png'])

    // Deleting the chat cascades its set -> gallery chip marks gone and matches 0 images.
    await chat.getByRole('button', { name: 'Delete this chat' }).click()
    await page.getByRole('dialog').getByRole('button', { name: /Delete/i }).click()
    await expect(galleryChip).toHaveAttribute('data-set-gone', 'true')
    await expect(galleryChip).toContainText('Fixed set · gone (matches nothing)')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(0)
  } finally {
    const labelsRes = await request.get('/api/v1/labels/')
    if (labelsRes.ok()) {
      const allLabels: { id: string; name: string }[] = await labelsRes.json()
      const left = allLabels.find((l) => l.name === 'near-dup-extra')
      if (left) await request.delete(`/api/v1/labels/${left.id}`)
    }
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

function plantMakeSetScores(
  db: string,
  rows: { id: string; subfolder: string; aesthetic: number; blur: number; watermark?: boolean }[],
) {
  const py = `import json, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
for r in json.loads(sys.argv[2]):
    flags = json.dumps({'has_watermark': True}) if r.get('watermark') else '{}'
    c.execute(
        'update images set subfolder = ?, aesthetic_score = ?, aesthetic_model = ?, blur_score = ?, quality_flags = ? where id = ?',
        (r['subfolder'], r['aesthetic'], 'laion', r['blur'], flags, r['id']),
    )
c.commit()`
  const python = process.platform === 'win32' ? 'python' : 'python3'
  execFileSync(python, ['-I', '-c', py, db, JSON.stringify(rows)])
}

test('analyst step 8: make_set combines filters with ranking and per-folder cap, opens in gallery, labels set, and shows gone on chat delete', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const name = `e2e-step8-${stamp}`
  const providerId = await createFakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    const specs = [
      { file: 'sa01.png', subfolder: 'scene_a', aesthetic: 8.8, blur: 240, watermark: true },
      { file: 'sa02.png', subfolder: 'scene_a', aesthetic: 8.2, blur: 200 },
      { file: 'sa03.png', subfolder: 'scene_a', aesthetic: 7.6, blur: 170 },
      { file: 'sa04.png', subfolder: 'scene_a', aesthetic: 7.1, blur: 130 },
      { file: 'sb01.png', subfolder: 'scene_b', aesthetic: 8.5, blur: 90 },
      { file: 'sb02.png', subfolder: 'scene_b', aesthetic: 8.4, blur: 210 },
      { file: 'sb03.png', subfolder: 'scene_b', aesthetic: 7.9, blur: 185 },
      { file: 'sb04.png', subfolder: 'scene_b', aesthetic: 7.3, blur: 140 },
    ]
    for (const s of specs) await uploadViaApi(request, ds.id, s.file)

    const listed: { id: string; filename: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '100' } })
    ).json()
    const byName = Object.fromEntries(listed.map((i) => [i.filename, i.id]))
    plantMakeSetScores(
      e2eDbPath(ds.folder_path),
      specs.map((s) => ({
        id: byName[s.file],
        subfolder: s.subfolder,
        aesthetic: s.aesthetic,
        blur: s.blur,
        watermark: s.watermark,
      })),
    )

    const createdChat = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(createdChat.status(), await createdChat.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/gallery`)
    await expect(page.getByTestId('gallery-tile')).toHaveCount(8)
    await page.getByTestId('select-sa02.png').click()
    await clickBarAction(page, 'Ask the analyst')

    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const gallery = panes.nth(0)
    const chat = panes.nth(1)

    await chat.getByLabel('Message').fill('[[fake:make-set]] Build top 2 sharpest per folder without watermarks.')
    await chat.getByRole('button', { name: 'Send' }).click()

    const reply = chat.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })

    // Collapsible tool call renders the custom make_set summary.
    const makeSetCall = reply.locator('[data-testid="chat-tool-call"][data-tool="make_set"]')
    await expect(makeSetCall).toContainText('Built an image set (top 2 per folder by blur)')

    // Fixed set chip shows Crucible's structured make_set recipe and 4-image count.
    const setChip = reply.getByTestId('filter-ref-5').first()
    await expect(setChip).toHaveAttribute('data-set', 'true')
    await expect(setChip).toContainText('4 images')
    await expect(setChip).toContainText('top 2 per folder by blur')
    await expect(setChip).toContainText('excluding flagged has_watermark')

    // Clicking the chip opens only the 4 selected images in the gallery.
    await setChip.click()
    const galleryChip = gallery.getByTestId('link-filter')
    await expect(galleryChip).toHaveAttribute('data-set', 'true')
    await expect(galleryChip).toContainText('top 2 per folder by blur')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(4)

    // Confirming add_label labels only the 4 exact curated images.
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('4 images')
    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done')

    const labels: { id: string; name: string }[] = await (await request.get('/api/v1/labels/')).json()
    const curatedLabel = labels.find((l) => l.name === 'curated')
    expect(curatedLabel).toBeTruthy()
    const labeledImgs: { filename: string }[] = await (
      await request.get('/api/v1/images/', {
        params: { dataset_id: ds.id, label_filter: JSON.stringify([curatedLabel!.id]) },
      })
    ).json()
    expect(labeledImgs.map((i) => i.filename).sort()).toEqual(['sa02.png', 'sa03.png', 'sb02.png', 'sb03.png'])

    // Deleting the chat cascades its set -> gallery chip marks gone and matches 0 images.
    await chat.getByRole('button', { name: 'Delete this chat' }).click()
    await page.getByRole('dialog').getByRole('button', { name: /Delete/i }).click()
    await expect(galleryChip).toHaveAttribute('data-set-gone', 'true')
    await expect(galleryChip).toContainText('Fixed set · gone (matches nothing)')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(0)
  } finally {
    const labelsRes = await request.get('/api/v1/labels/')
    if (labelsRes.ok()) {
      const allLabels: { id: string; name: string }[] = await labelsRes.json()
      const left = allLabels.find((l) => l.name === 'curated')
      if (left) await request.delete(`/api/v1/labels/${left.id}`)
    }
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

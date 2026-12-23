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

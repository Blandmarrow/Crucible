import { test, expect } from '@playwright/test'
import { execFileSync } from 'child_process'
import { createDatasetViaApi, e2eDbPath, uploadViaApi } from './helpers'

// M12 batch H2b: the Health page's Content section and the gallery's Typical filter.
// e2e has no torch, so the CLIP vectors are planted straight into the throwaway DB: two
// tight clusters of 24 and 12 around orthogonal directions, which the count rule's k (2 for
// 36 vectors) recovers. The groups are named from the captions, planted the same way.
// The algorithm itself is pinned by backend/tests/test_content_groups.py.

const A = 24
const B = 12

/** `{image id: [cluster, caption]}`: a unit vector near axis `cluster`, as 768 float16s. */
function plantVectors(db: string, rows: Record<string, [number, string]>) {
  const py = `import json, random, sqlite3, struct, sys
c = sqlite3.connect(sys.argv[1])
rnd = random.Random(0)
for iid, (cluster, caption) in json.loads(sys.argv[2]).items():
    v = [0.0] * 768
    v[cluster] = 1.0
    for j in range(3, 768):
        v[j] = rnd.gauss(0, 0.01)
    n = sum(x * x for x in v) ** 0.5
    blob = struct.pack('<768e', *[x / n for x in v])
    c.execute('update images set clip_embedding = ?, caption_text = ? where id = ?', (blob, caption, iid))
c.commit()`
  const python = process.platform === 'win32' ? 'python' : 'python3'
  execFileSync(python, ['-I', '-c', py, db, JSON.stringify(rows)])
}

test('content groups: group on Health, open one in the gallery, narrow it, regroup', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-content-${Date.now()}`)
  const names = [
    ...Array.from({ length: A }, (_, i) => `a${String(i).padStart(2, '0')}.png`),
    ...Array.from({ length: B }, (_, i) => `b${String(i).padStart(2, '0')}.png`),
  ]
  for (const n of names) await uploadViaApi(request, ds.id, n)

  // No vectors yet: too few to group, with the way to add them.
  await page.goto(`/datasets/${ds.id}/health`)
  const section = page.getByTestId('content-section')
  await expect(section.getByTestId('content-too-few')).toContainText('Too few CLIP vectors to group')
  await expect(section.getByRole('button', { name: 'Add CLIP vectors on Quality' })).toBeVisible()

  const list = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '100' } })).json()
  const rows: Record<string, [number, string]> = {}
  for (const img of list as { id: string; filename: string }[]) {
    rows[img.id] = img.filename.startsWith('a')
      ? [0, '1girl, red hair, smile']
      : [1, 'a castle on a hill at sunset']
  }
  plantVectors(e2eDbPath(ds.folder_path), rows)

  await page.reload()
  await expect(section.getByTestId('content-not-grouped')).toContainText('36 of 36 images have a CLIP vector')
  await section.getByRole('button', { name: 'Group images' }).click()

  const groups = section.getByTestId('content-group')
  await expect(groups).toHaveCount(2)
  await expect(section.getByTestId('content-coverage')).toContainText('36 of 36 images grouped')
  await expect(groups.nth(0).getByTestId('content-group-count')).toHaveText(`${A} images`)
  await expect(groups.nth(1).getByTestId('content-group-count')).toHaveText(`${B} images`)
  await expect(groups.nth(0).getByTestId('content-group-name')).toContainText('red hair')
  await expect(groups.nth(1).getByTestId('content-group-name')).toContainText('castle')

  // Opened, a row shows both ends of the group and why it has its name.
  await groups.nth(0).locator('button[aria-expanded]').click()
  await expect(groups.nth(0).getByText(/Named from the tags/)).toBeVisible()
  await groups.nth(0).getByRole('button', { name: 'Least typical', exact: true }).click()
  await expect(groups.nth(0).getByRole('button', { name: 'Least typical', exact: true })).toHaveAttribute('aria-pressed', 'true')

  // Show in gallery: the group as a link chip, its images only.
  await groups.nth(1).getByRole('button', { name: /^Show in gallery/ }).click()
  const chip = page.getByTestId('link-filter')
  await expect(chip).toContainText('Content: ')
  await expect(chip).toContainText('castle')
  const tiles = page.getByTestId('gallery-tile')
  await expect(tiles).toHaveCount(B)
  for (const name of await tiles.allTextContents()) expect(name).toMatch(/b\d\d\.png/)

  // Typical narrows it to a quarter, ceil(12 / 4) = 3, and back.
  const typical = page.getByTestId('content-typical')
  await typical.selectOption('most')
  await expect(tiles).toHaveCount(3)
  await typical.selectOption('least')
  await expect(tiles).toHaveCount(3)
  await typical.selectOption('all')
  await expect(tiles).toHaveCount(B)

  // Regroup replaces the groups: the gallery's chip, kept in the gallery's saved state,
  // says so instead of an unexplained empty grid. In-app links, not page loads: the
  // gallery saves its state on unmount, which a reload skips.
  await page.getByRole('link', { name: 'Health', exact: true }).click()
  const regroup = section.getByRole('button', { name: 'Regroup' })
  const before = await groups.nth(1).getByTestId('content-group-name').textContent()
  const regrouped = page.waitForResponse((r) => r.url().includes('/api/v1/content-groups/') && r.request().method() === 'POST')
  await regroup.click()
  expect((await regrouped).status()).toBe(200)
  await expect(regroup).toBeEnabled()
  await expect(groups.nth(1).getByTestId('content-group-name')).toHaveText(before ?? '')
  await page.getByRole('link', { name: /^Gallery/ }).click()
  await expect(page.getByTestId('link-filter')).toContainText('castle')
  await expect(page.getByTestId('content-replaced')).toBeVisible()
  // The grid follows: a replaced group matches nothing.
  await expect(tiles).toHaveCount(0)
})

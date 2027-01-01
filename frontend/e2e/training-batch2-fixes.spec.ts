import { test, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { createDatasetViaApi, findPython, solidPng } from './helpers'

function writeLossDb(dbPath: string, rows: Array<{ step: number; loss: number; wt?: number }>): void {
  const script = `
import json, sqlite3, sys
db_path, raw = sys.argv[1], sys.argv[2]
rows = json.loads(raw)
con = sqlite3.connect(db_path)
con.execute("PRAGMA journal_mode=WAL")
con.execute("CREATE TABLE metric_keys (key TEXT PRIMARY KEY)")
con.execute("CREATE TABLE metrics (step INTEGER, key TEXT, value_real REAL)")
if any(r.get("wt") is not None for r in rows):
    con.execute("CREATE TABLE steps (step INTEGER PRIMARY KEY, wall_time REAL)")
con.execute("INSERT INTO metric_keys VALUES ('loss/loss')")
for r in rows:
    con.execute("INSERT INTO metrics VALUES (?, 'loss/loss', ?)", (r["step"], r["loss"]))
    if r.get("wt") is not None:
        con.execute("INSERT INTO steps VALUES (?, ?)", (r["step"], r["wt"]))
con.commit()
con.close()
`
  execFileSync(findPython(), ['-c', script, dbPath, JSON.stringify(rows)], { stdio: 'pipe' })
}

function writeAiToolkitFixture(
  runDir: string,
  opts: {
    runName: string
    targetSteps: number
    checkpoints: number[]
    lossRows: Array<{ step: number; loss: number; wt?: number }>
  },
): void {
  const samplesDir = path.join(runDir, 'samples')
  fs.mkdirSync(samplesDir, { recursive: true })
  const cfg = [
    'job: extension',
    'config:',
    `  name: ${opts.runName}`,
    '  process:',
    '    - model:',
    '        name_or_path: org/flux-dev',
    '        arch: flux',
    '      train:',
    `        steps: ${opts.targetSteps}`,
    '        lr: 0.0001',
    '      sample:',
    '        prompts:',
    '          - "studio portrait"',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), cfg, 'utf-8')
  if (opts.lossRows.length > 0) {
    writeLossDb(path.join(runDir, 'loss_log.db'), opts.lossRows)
  }
  for (let i = 0; i < opts.checkpoints.length; i++) {
    const padded = String(opts.checkpoints[i]).padStart(9, '0')
    fs.writeFileSync(path.join(runDir, `${opts.runName}_${padded}.safetensors`), Buffer.alloc(16))
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_0.png`),
      solidPng(60 + i * 35, 130, 195),
    )
  }
}

// Findings 2, 5a, 5b: server-computed current_step across selection states & AI-Toolkit
// finished runs, ±σ band hidden below 318 rows, and Y-axis widening on noisy logs.
test('Findings 2 & 5: consistent current_step and ±σ band threshold + noisy Y-axis widening', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b2f-prog-band-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2f-25-'))

  try {
    // 1. Finished AI-Toolkit run: log ends at 1999, checkpoint at 2000 -> shows 2,000 / 2,000 (100%).
    const dirDone = path.join(tmpRoot, 'aitk-done')
    const rows200 = Array.from({ length: 200 }, (_, i) => ({
      step: i === 199 ? 1999 : (i + 1) * 10,
      loss: Number((0.4 - i * 0.001 + (i % 2 ? 0.02 : -0.02)).toFixed(4)),
    }))
    writeAiToolkitFixture(dirDone, {
      runName: `done-${stamp}`,
      targetSteps: 2000,
      checkpoints: [1000, 2000],
      lossRows: rows200,
    })

    // 2. No-loss run with checkpoint 500 and target 2000 (3rd run, unselected on initial load).
    const dirNoLoss = path.join(tmpRoot, 'no-loss')
    writeAiToolkitFixture(dirNoLoss, {
      runName: `noloss-${stamp}`,
      targetSteps: 2000,
      checkpoints: [500],
      lossRows: [],
    })

    // 3. Noisy 400-row run with large σ relative to mean spread.
    const dirNoisy = path.join(tmpRoot, 'noisy')
    const noisyRows = Array.from({ length: 400 }, (_, i) => ({
      step: i + 1,
      loss: Number((0.14 - (i / 400) * 0.02 + (i % 2 === 0 ? 0.09 : -0.09)).toFixed(4)),
    }))
    writeAiToolkitFixture(dirNoisy, {
      runName: `noisy-${stamp}`,
      targetSteps: 400,
      checkpoints: [200, 400],
      lossRows: noisyRows,
    })

    const rNoLoss = (
      await (
        await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
          data: { trainer: 'aitoolkit', source_dir: dirNoLoss, name: `noloss-${stamp}` },
        })
      ).json()
    ) as { id: string }
    const rDone = (
      await (
        await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
          data: { trainer: 'aitoolkit', source_dir: dirDone, name: `done-${stamp}` },
        })
      ).json()
    ) as { id: string }
    const rNoisy = (
      await (
        await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
          data: { trainer: 'aitoolkit', source_dir: dirNoisy, name: `noisy-${stamp}` },
        })
      ).json()
    ) as { id: string }

    await page.goto(`/datasets/${ds.id}/training`)

    // Finding 2a: finished AI-Toolkit run displays 2,000 / 2,000 (100%) on Cards and 2,000/2,000 in Table.
    await expect(page.getByTestId(`run-progress-${rDone.id}`)).toContainText('2,000 / 2,000 (100%)')
    // Finding 2d: unselected no-loss run already displays 500 / 2,000 (25%) before clicking A/B.
    await expect(page.getByTestId(`run-progress-${rNoLoss.id}`)).toContainText('500 / 2,000 (25%)')
    await page.getByRole('tab', { name: 'Compact table' }).click()
    await expect(page.locator('table.training-tbl').getByTestId(`run-progress-${rDone.id}`)).toContainText('2,000/2,000')
    await page.getByRole('tab', { name: 'Cards' }).click()

    // Finding 5a: select ONLY the 200-row run as A & B -> ±σ band toggle is NOT offered.
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.getByLabel('Run A').selectOption(rDone.id)
    await cmp.getByLabel('Run B').selectOption(rDone.id)
    await expect(page.getByTestId('training-loss-std-toggle')).toHaveCount(0)

    // Finding 5b: select the 400-row noisy run -> toggle ±σ band ON -> 0 vertices clipped at top/bottom.
    await cmp.getByLabel('Run A').selectOption(rNoisy.id)
    const stdToggle = page.getByTestId('training-loss-std-toggle')
    await expect(stdToggle).toBeVisible()
    await stdToggle.click()
    const polyPts = (
      await page.locator('svg.training-loss-svg').getByTestId('training-loss-std-band-A').locator('polygon').first().getAttribute('points')
    ) ?? ''
    const ys = polyPts
      .trim()
      .split(/\s+/)
      .map((pair) => Number(pair.split(',')[1]))
      .filter(Number.isFinite)
    expect(ys.filter((y) => y < 12).length).toBe(0)
    expect(ys.filter((y) => y > 170).length).toBe(0)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// Findings 3 & 6: quiet Auto-sync on loss-only growth, repeated warning deduplication,
// Run CLIP Check banner preservation, and pinned run selection when a live run gains samples.
test('Findings 3 & 6: quiet Auto-sync, warning dedupe, CLIP banner preservation, and stable selection', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b2f-quiet-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2f-36-'))

  try {
    const dirOld1 = path.join(tmpRoot, 'old1')
    const dirOld2 = path.join(tmpRoot, 'old2')
    const dirLive = path.join(tmpRoot, 'live')
    fs.mkdirSync(dirOld1, { recursive: true })
    fs.mkdirSync(dirOld2, { recursive: true })
    fs.mkdirSync(dirLive, { recursive: true })
    fs.writeFileSync(path.join(dirOld1, 'step_0500.png'), solidPng(90, 140, 200))
    fs.writeFileSync(path.join(dirOld2, 'step_0500.png'), solidPng(190, 110, 80))
    const csvPath = path.join(dirLive, 'loss.csv')
    fs.writeFileSync(csvPath, 'step,loss\n100,0.50\n200,0.40\n', 'utf-8')

    const old1 = (
      await (
        await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
          data: { trainer: 'generic', source_dir: dirOld1, step_regex: 'step_(\\d+)', name: `old1-${stamp}`, status: 'completed' },
        })
      ).json()
    ) as { id: string }
    const old2 = (
      await (
        await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
          data: { trainer: 'generic', source_dir: dirOld2, step_regex: 'step_(\\d+)', name: `old2-${stamp}`, status: 'completed' },
        })
      ).json()
    ) as { id: string }
    await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: dirLive, step_regex: 'step_(\\d+)', loss_csv_path: csvPath, name: `live-${stamp}`, status: 'running' },
    })

    await page.clock.install()
    await page.goto(`/datasets/${ds.id}/training`)
    const cmp = page.getByTestId('training-sample-comparison')
    await expect(cmp.getByLabel('Run A')).toHaveValue(old2.id)
    await expect(cmp.getByLabel('Run B')).toHaveValue(old1.id)
    await cmp.getByRole('tab', { name: 'Step progression' }).click()
    await expect(cmp.getByLabel('Step progression run')).toHaveValue(old1.id)

    // Tick 1: new loss rows only -> 0 toasts, 0 banner.
    fs.writeFileSync(csvPath, 'step,loss\n100,0.50\n200,0.40\n300,0.35\n', 'utf-8')
    const sync1 = page.waitForResponse((r) => r.url().includes('/sync') && r.request().method() === 'POST')
    await page.getByTestId('training-autosync-toggle').click()
    await sync1
    await expect(page.getByTestId('training-sync-banner')).toHaveCount(0)
    await expect(page.locator('[role="status"]').filter({ hasText: /Synced/ })).toHaveCount(0)

    // Tick 2: add a sample + stray unmatched image (warning) -> banner appears with Run CLIP Check;
    // active A/B/step-progression runs do NOT shift to `live`.
    fs.writeFileSync(path.join(dirLive, 'step_0300.png'), solidPng(60, 180, 120))
    fs.writeFileSync(path.join(dirLive, 'stray_preview.png'), solidPng(120, 120, 120))
    const sync2 = page.waitForResponse((r) => r.url().includes('/sync') && r.request().method() === 'POST')
    await page.clock.fastForward(60_000)
    await sync2
    await expect(page.getByTestId('training-sync-banner')).toContainText('Run CLIP Check')
    await expect(cmp.getByLabel('Step progression run')).toHaveValue(old1.id)

    // Tick 3: more loss rows + same repeated warning -> Run CLIP Check banner stays intact, no toast.
    fs.writeFileSync(csvPath, 'step,loss\n100,0.50\n200,0.40\n300,0.35\n400,0.30\n', 'utf-8')
    const sync3 = page.waitForResponse((r) => r.url().includes('/sync') && r.request().method() === 'POST')
    await page.clock.fastForward(60_000)
    await sync3
    await expect(page.getByTestId('training-sync-banner')).toContainText('Run CLIP Check')
    await expect(page.locator('[role="status"]').filter({ hasText: /Synced/ })).toHaveCount(0)

    // Dismiss banner, then tick 4 with only the SAME warning -> banner does NOT come back.
    await page.getByTestId('training-sync-banner').getByRole('button', { name: 'Dismiss' }).click()
    await expect(page.getByTestId('training-sync-banner')).toHaveCount(0)
    const sync4 = page.waitForResponse((r) => r.url().includes('/sync') && r.request().method() === 'POST')
    await page.clock.fastForward(60_000)
    await sync4
    await expect(page.getByTestId('training-sync-banner')).toHaveCount(0)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// Finding 7: Auto-sync & "Syncing…" survive Ask Analyst, Split View, and leaving/returning;
// leaving aborts remaining runs in a multi-run pass; deleting a run mid-pass skips it.
test('Finding 7: Auto-sync & Syncing survive remounts/split/leave and stop cleanly on unmount/delete', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b2f-leave-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2f-7-'))

  try {
    const dirs = ['r1', 'r2'].map((k) => {
      const d = path.join(tmpRoot, k)
      fs.mkdirSync(d, { recursive: true })
      fs.writeFileSync(path.join(d, 'step_0500.png'), solidPng(80, 150, 210))
      return d
    })
    const run1 = (
      await (
        await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
          data: { trainer: 'generic', source_dir: dirs[0], step_regex: 'step_(\\d+)', name: `l-r1-${stamp}`, status: 'running' },
        })
      ).json()
    ) as { id: string }
    const run2 = (
      await (
        await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
          data: { trainer: 'generic', source_dir: dirs[1], step_regex: 'step_(\\d+)', name: `l-r2-${stamp}`, status: 'running' },
        })
      ).json()
    ) as { id: string }

    let releaseSync: (() => void) | null = null
    let holdSync = false
    const syncedIds: string[] = []
    await page.route('**/api/v1/training-runs/*/sync', async (route) => {
      const id = route.request().url().match(/\/training-runs\/([^/]+)\/sync/)?.[1] ?? ''
      syncedIds.push(id)
      if (holdSync) {
        holdSync = false
        await new Promise<void>((resolve) => {
          releaseSync = resolve
        })
      }
      await route.continue()
    })

    await page.goto(`/datasets/${ds.id}/training`)
    const chip = page.getByTestId('training-autosync-toggle')

    // Enable Auto-sync (immediate tick completes), then open Ask Analyst -> chip stays ON.
    await chip.click()
    await expect(chip).toHaveAttribute('aria-pressed', 'true')
    await expect.poll(() => syncedIds.length).toBe(2)
    await page.getByRole('button', { name: 'Ask Analyst' }).click()
    await expect(page.getByTestId('training-autosync-toggle')).toHaveAttribute('aria-pressed', 'true')

    // Close split view, start a held manual Sync, navigate to Gallery and return -> Syncing… persists.
    await page.getByTitle('Exit split view').click()
    await expect(page.getByTestId('training-autosync-toggle')).toHaveAttribute('aria-pressed', 'true')
    holdSync = true
    const card1 = page.locator('article.training-run-card').filter({ hasText: `l-r1-${stamp}` })
    await card1.getByRole('button', { name: 'Sync' }).click()
    await expect(card1.getByRole('button', { name: 'Syncing…' })).toBeDisabled()

    await page.getByRole('link', { name: 'Gallery', exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery$`))
    await page.getByTestId('sidebar-training-link').click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/training$`))
    await expect(page.getByTestId('training-autosync-toggle')).toHaveAttribute('aria-pressed', 'true')
    await expect(card1.getByRole('button', { name: 'Syncing…' })).toBeDisabled()

    releaseSync!()
    await expect(card1.getByRole('button', { name: 'Sync' })).toBeEnabled()

    // Turn Auto-sync OFF then back ON while holding first run -> navigate away mid-pass -> 2nd run never syncs.
    await page.getByTestId('training-autosync-toggle').click()
    const countBefore = syncedIds.length
    holdSync = true
    await page.getByTestId('training-autosync-toggle').click()
    await expect.poll(() => syncedIds.length).toBe(countBefore + 1)
    await page.getByRole('link', { name: 'Gallery', exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery$`))
    await expect(page.getByTestId('training-page')).toHaveCount(0)
    releaseSync!()
    await page.waitForTimeout(300)
    expect(syncedIds.length).toBe(countBefore + 1)

    // Return to Training, delete the 2nd run mid-pass -> skipped cleanly with 0 404s.
    await page.getByTestId('sidebar-training-link').click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/training$`))
    await page.getByTestId('training-autosync-toggle').click()
    const countBeforeDel = syncedIds.length
    const syncStatuses: number[] = []
    page.on('response', (resp) => {
      if (resp.url().includes('/sync') && resp.request().method() === 'POST') {
        syncStatuses.push(resp.status())
      }
    })
    holdSync = true
    await page.getByTestId('training-autosync-toggle').click()
    await expect.poll(() => syncedIds.length).toBe(countBeforeDel + 1)
    const firstSynced = syncedIds[syncedIds.length - 1]
    const otherRun = firstSynced === run1.id ? run2 : run1
    const otherName = firstSynced === run1.id ? `l-r2-${stamp}` : `l-r1-${stamp}`
    const otherCard = page.locator('article.training-run-card').filter({ hasText: otherName })
    await otherCard.getByRole('button', { name: 'Delete' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Delete Run' }).click()
    await expect(otherCard).toHaveCount(0)
    releaseSync!()
    await page.waitForTimeout(300)
    expect(syncedIds.length).toBe(countBeforeDel + 1)
    expect(syncStatuses.every((s) => s === 200)).toBe(true)

    await page.unroute('**/api/v1/training-runs/*/sync')
    expect([run1.id, run2.id]).toContain(otherRun.id)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// Findings 11 & 12: Split View right-pane Best pill scrolls only the right pane,
// and Noted / rated keeps cleared rows stable so rapid double clicks never hit the next row.
test('Findings 11 & 12: Split View Best pill scrolls own pane and Noted/rated keeps cleared row in place', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b2f-split-filter-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2f-1112-'))

  try {
    writeAiToolkitFixture(tmpDir, {
      runName: `sf-${stamp}`,
      targetSteps: 2000,
      checkpoints: [500, 1000, 1500, 2000],
      lossRows: Array.from({ length: 20 }, (_, i) => ({
        step: (i + 1) * 100,
        loss: Number((0.45 - i * 0.01).toFixed(4)),
      })),
    })
    const created = (
      await (
        await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
          data: { trainer: 'aitoolkit', source_dir: tmpDir, name: `sf-${stamp}` },
        })
      ).json()
    ) as { id: string; checkpoints: Array<{ id: string; step: number }> }
    const byStep = Object.fromEntries(created.checkpoints.map((c) => [c.step, c.id]))
    await request.patch(`/api/v1/training-runs/${created.id}/checkpoints/${byStep[500]}`, { data: { verdict: 'overcooked' } })
    await request.patch(`/api/v1/training-runs/${created.id}/checkpoints/${byStep[1000]}`, { data: { verdict: 'overcooked' } })
    await request.patch(`/api/v1/training-runs/${created.id}/checkpoints/${byStep[1500]}`, { data: { verdict: 'sweet_spot' } })

    // Finding 12: with Noted / rated ON, two clicks 180ms apart at @500's Overcooked spot never clear @1000.
    await page.setViewportSize({ width: 1400, height: 700 })
    await page.goto(`/datasets/${ds.id}/training`)
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.getByRole('tab', { name: 'Step progression' }).click()
    await cmp.getByRole('button', { name: /Noted \/ rated/ }).click()
    const pill500 = cmp.getByTestId('checkpoint-verdict-500-overcooked')
    await expect(pill500).toBeVisible()
    const box = (await pill500.boundingBox())!
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
    await page.waitForTimeout(180)
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
    await page.waitForTimeout(400)
    const afterDetail = (await (await request.get(`/api/v1/training-runs/${created.id}`)).json()) as {
      checkpoints: Array<{ step: number; verdict: string | null }>
    }
    const afterMap = Object.fromEntries(afterDetail.checkpoints.map((c) => [c.step, c.verdict]))
    expect(afterMap[1000]).toBe('overcooked')

    // Finding 11: Split View right-pane Best pill scrolls ONLY the right pane.
    await page.getByTitle('Enter split view').click()
    await page.getByTitle('Split horizontal (side by side)').click()
    const pages = page.getByTestId('training-page')
    await expect(pages).toHaveCount(2)
    await pages.nth(0).evaluate((el) => {
      el.scrollTop = 0
    })
    await pages.nth(1).evaluate((el) => {
      el.scrollTop = 0
    })
    await pages.nth(1).getByTestId(`run-best-pill-${created.id}`).click()
    await expect
      .poll(async () => pages.nth(1).evaluate((el) => el.scrollTop))
      .toBeGreaterThan(0)
    const leftScroll = await pages.nth(0).evaluate((el) => el.scrollTop)
    expect(leftScroll).toBe(0)
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

import { test, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { createDatasetViaApi, findPython, solidPng, switchDatasetViaSidebar } from './helpers'

interface LossRow {
  step: number
  loss: number
  lr: number
  wallTime?: number
  gradNorm?: number
  valLoss?: number
}

function createTelemetryLossDb(dbPath: string, rows: LossRow[]): void {
  const script = `
import json, sqlite3, sys
db_path, raw = sys.argv[1], sys.argv[2]
rows = json.loads(raw)
con = sqlite3.connect(db_path)
con.execute("PRAGMA journal_mode=WAL")
con.execute("CREATE TABLE metric_keys (key TEXT PRIMARY KEY)")
con.execute("CREATE TABLE metrics (step INTEGER, key TEXT, value_real REAL)")
has_wt = any(r.get("wallTime") is not None for r in rows)
has_gn = any(r.get("gradNorm") is not None for r in rows)
has_vl = any(r.get("valLoss") is not None for r in rows)
if has_wt:
    con.execute("CREATE TABLE steps (step INTEGER PRIMARY KEY, wall_time REAL)")
keys = [("loss/loss",), ("learning_rate",)]
if has_gn:
    keys.append(("grad_norm",))
if has_vl:
    keys.append(("val_loss",))
con.executemany("INSERT INTO metric_keys (key) VALUES (?)", keys)
for r in rows:
    s = r["step"]
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (s, "loss/loss", r["loss"]))
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (s, "learning_rate", r["lr"]))
    if r.get("wallTime") is not None:
        con.execute("INSERT INTO steps (step, wall_time) VALUES (?, ?)", (s, r["wallTime"]))
    if r.get("gradNorm") is not None:
        con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (s, "grad_norm", r["gradNorm"]))
    if r.get("valLoss") is not None:
        con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (s, "val_loss", r["valLoss"]))
con.commit()
con.close()
`
  execFileSync(findPython(), ['-c', script, dbPath, JSON.stringify(rows)], { stdio: 'pipe' })
}

interface Batch2RunOpts {
  runName: string
  targetSteps?: number
  checkpoints: number[]
  lossRows: LossRow[]
  prompts?: [string, string]
}

function writeBatch2AiToolkitRun(runDir: string, opts: Batch2RunOpts): void {
  const samplesDir = path.join(runDir, 'samples')
  fs.mkdirSync(samplesDir, { recursive: true })
  const targetSteps = opts.targetSteps ?? 2000
  const prompts = opts.prompts ?? [
    'batch2 studio portrait in soft key light',
    'batch2 glazed ceramic vase on oak table',
  ]

  const yaml = [
    'job: extension',
    'config:',
    `  name: ${JSON.stringify(opts.runName)}`,
    '  process:',
    '    - type: sd_trainer',
    '      network:',
    '        type: lora',
    '        linear: 16',
    '        linear_alpha: 16',
    '      datasets:',
    '        - folder_path: "/nonexistent/placeholder"',
    '          resolution: [1024]',
    '      train:',
    '        batch_size: 1',
    `        steps: ${targetSteps}`,
    '        lr: 0.0001',
    '        optimizer: adamw8bit',
    '      model:',
    '        name_or_path: "black-forest-labs/FLUX.1-dev"',
    '        arch: flux',
    '      sample:',
    '        seed: 42',
    '        prompts:',
    `          - ${JSON.stringify(prompts[0])}`,
    `          - ${JSON.stringify(prompts[1])}`,
    '',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), yaml, 'utf-8')
  createTelemetryLossDb(path.join(runDir, 'loss_log.db'), opts.lossRows)

  for (let i = 0; i < opts.checkpoints.length; i++) {
    const step = opts.checkpoints[i]
    const padded = String(step).padStart(9, '0')
    fs.writeFileSync(path.join(runDir, `${opts.runName}_${padded}.safetensors`), Buffer.alloc(16))
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_0.png`),
      solidPng(50 + ((i * 40) % 180), 130, 200),
    )
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_1.png`),
      solidPng(200, 110 + ((i * 30) % 110), 65),
    )
  }
}

// T4-2: Checkpoint verdicts in CheckpointNotesPanel + SampleZoomModal, notes/verdict isolation,
// Hold-Space peek right after mouse-clicking a verdict pill, multiple sweet spots & Best pill
// jump on Cards + Table, Loss chart verdict marker shapes, and verdict preservation across Sync.
test('T4-2 checkpoint verdicts: panel + zoom, Hold-Space after click, Best pill, chart markers, and Sync', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b2-verdicts-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2-t42-'))

  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    const nameA = `b2-verdict-a-${stamp}`
    const nameB = `b2-verdict-b-${stamp}`
    const rowsA: LossRow[] = Array.from({ length: 20 }, (_, i) => ({
      step: (i + 1) * 100,
      loss: Number((0.52 - i * 0.012).toFixed(4)),
      lr: 0.0001,
    }))
    const rowsB: LossRow[] = Array.from({ length: 20 }, (_, i) => ({
      step: (i + 1) * 100,
      loss: Number((0.44 - i * 0.01).toFixed(4)),
      lr: 0.0001,
    }))

    writeBatch2AiToolkitRun(dirA, {
      runName: nameA,
      checkpoints: [500, 1000, 1500, 2000],
      lossRows: rowsA,
    })
    writeBatch2AiToolkitRun(dirB, {
      runName: nameB,
      checkpoints: [1000, 2000],
      lossRows: rowsB,
    })

    const resB = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirB, name: nameB },
    })
    expect(resB.status(), await resB.text()).toBe(201)
    const runB = (await resB.json()) as { id: string }

    const resA = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirA, name: nameA },
    })
    expect(resA.status(), await resA.text()).toBe(201)
    const runA = (await resA.json()) as { id: string }

    await page.goto(`/datasets/${ds.id}/training`)
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.getByLabel('Run A').selectOption(runA.id)
    await cmp.getByLabel('Run B').selectOption(runB.id)
    await expect(cmp.getByLabel('Step A')).toHaveValue('2000')

    // Switch to Step progression on Run A -> active-step accent bar marks step 2000.
    await cmp.getByRole('tab', { name: 'Step progression' }).click()
    await cmp.getByLabel('Step progression run').selectOption(runA.id)
    const notesPanel = cmp.getByTestId('checkpoint-notes-panel')
    await expect(notesPanel).toBeVisible()
    const activeRow = notesPanel.locator('tr[data-active-step="true"]')
    await expect(activeRow).toContainText('@2,000')
    await expect(activeRow).toHaveClass(/is-active-step/)
    const accentShadow = await activeRow
      .locator('td')
      .first()
      .evaluate((el) => getComputedStyle(el).boxShadow)
    expect(accentShadow).not.toBe('none')

    // Save note on @1000, then tag verdict -> note survives verdict change.
    const note1000 = notesPanel.getByTestId('checkpoint-note-1000')
    const waitCkPatch = () =>
      page.waitForResponse(
        (r) => r.request().method() === 'PATCH' && /\/checkpoints\//.test(r.url()) && r.status() === 200,
      )
    let p = waitCkPatch()
    await note1000.fill('Crisp lighting at 1000')
    await note1000.press('Enter')
    await p

    p = waitCkPatch()
    await notesPanel.getByTestId('checkpoint-verdict-1000-sweet_spot').click()
    await p
    await expect(notesPanel.getByTestId('checkpoint-verdict-1000-sweet_spot')).toHaveAttribute('aria-pressed', 'true')
    await expect(note1000).toHaveValue('Crisp lighting at 1000')

    // Edit note on @1000 -> sweet_spot verdict survives note change.
    p = waitCkPatch()
    await note1000.fill('Crisp lighting at 1000 (confirmed)')
    await note1000.press('Enter')
    await p
    await expect(notesPanel.getByTestId('checkpoint-verdict-1000-sweet_spot')).toHaveAttribute('aria-pressed', 'true')

    // Tag the other 3 checkpoints with underfit, overcooked, artifacted.
    for (const [step, verdict] of [
      [500, 'underfit'],
      [1500, 'overcooked'],
      [2000, 'artifacted'],
    ] as const) {
      p = waitCkPatch()
      await notesPanel.getByTestId(`checkpoint-verdict-${step}-${verdict}`).click()
      await p
      await expect(notesPanel.getByTestId(`checkpoint-verdict-${step}-${verdict}`)).toHaveAttribute('aria-pressed', 'true')
    }

    // Toggle @500 verdict OFF -> "Noted / rated" hides unrated @500 and keeps rated rows visible.
    p = waitCkPatch()
    await notesPanel.getByTestId('checkpoint-verdict-500-underfit').click()
    await p
    await expect(notesPanel.getByTestId('checkpoint-verdict-500-underfit')).toHaveAttribute('aria-pressed', 'false')
    await expect(notesPanel).toContainText('3 noted/rated / 4')

    const notedRatedBtn = notesPanel.getByRole('button', { name: /Noted \/ rated/ })
    await notedRatedBtn.click()
    await expect(notedRatedBtn).toHaveAttribute('aria-pressed', 'true')
    await expect(notesPanel.getByTestId('checkpoint-note-500')).toHaveCount(0)
    await expect(notesPanel.getByTestId('checkpoint-note-1000')).toBeVisible()
    await expect(notesPanel.getByTestId('checkpoint-note-1500')).toBeVisible()
    await expect(notesPanel.getByTestId('checkpoint-note-2000')).toBeVisible()

    // Reset filter and re-tag @500 as underfit so all 4 marker shapes render on Loss chart.
    await notedRatedBtn.click()
    p = waitCkPatch()
    await notesPanel.getByTestId('checkpoint-verdict-500-underfit').click()
    await p

    // Verify all 4 verdict marker shapes (`data-verdict`) on Loss chart dots.
    const svg = page.locator('svg.training-loss-svg')
    await expect(svg.getByTestId('training-loss-ck-A-500')).toHaveAttribute('data-verdict', 'underfit')
    await expect(svg.getByTestId('training-loss-ck-A-500').locator('circle.training-ck-dot-ring')).toHaveCount(1)
    await expect(svg.getByTestId('training-loss-ck-A-1000')).toHaveAttribute('data-verdict', 'sweet_spot')
    await expect(svg.getByTestId('training-loss-ck-A-1000').locator('polygon.training-ck-dot-core')).toHaveCount(1)
    await expect(svg.getByTestId('training-loss-ck-A-1500')).toHaveAttribute('data-verdict', 'overcooked')
    await expect(svg.getByTestId('training-loss-ck-A-1500').locator('polygon.training-ck-dot-core')).toHaveCount(1)
    await expect(svg.getByTestId('training-loss-ck-A-2000')).toHaveAttribute('data-verdict', 'artifacted')
    await expect(svg.getByTestId('training-loss-ck-A-2000').locator('path')).toHaveCount(1)

    // Switch back to Compare A vs B, open SampleZoomModal on A @2000, tag sweet_spot (2nd sweet spot),
    // and immediately hold Space to verify A/B peek works right after mouse-clicking a verdict pill.
    await cmp.getByRole('tab', { name: 'Compare A vs B' }).click()
    await cmp.locator('button[title="Click to zoom"]').first().click()
    const zoomDialog = page.getByRole('dialog')
    await expect(zoomDialog).toBeVisible()
    await expect(zoomDialog.getByTestId('sample-zoom-stage-badge')).toHaveText('A @2000')
    await expect(zoomDialog.getByTestId('sample-zoom-verdict-artifacted')).toHaveAttribute('aria-pressed', 'true')

    p = waitCkPatch()
    await zoomDialog.getByTestId('sample-zoom-verdict-sweet_spot').click()
    await p
    await expect(zoomDialog.getByTestId('sample-zoom-verdict-sweet_spot')).toHaveAttribute('aria-pressed', 'true')

    await page.keyboard.down('Space')
    await expect(zoomDialog.getByTestId('sample-zoom-stage-badge')).toHaveText('B @2000')
    await expect(zoomDialog.getByTestId('sample-zoom-peek-btn')).toHaveAttribute('aria-pressed', 'true')
    await page.keyboard.up('Space')
    await expect(zoomDialog.getByTestId('sample-zoom-stage-badge')).toHaveText('A @2000')
    await zoomDialog.getByRole('button', { name: 'Close zoom' }).click()
    await expect(zoomDialog).toHaveCount(0)

    // Multiple sweet spots (@1000 and @2000): Best pill shows earliest sweet spot (@1,000 +1)
    // and clicking it on both Cards and Compact table jumps Step A to 1000.
    const cardBestPill = page.getByTestId(`run-best-pill-${runA.id}`)
    await expect(cardBestPill).toContainText('★ Best: @1,000')
    await expect(cardBestPill).toContainText('+1')
    await cardBestPill.click()
    await expect(cmp.getByLabel('Step A')).toHaveValue('1000')

    await cmp.getByLabel('Step A').selectOption('2000')
    await page.getByRole('tab', { name: 'Compact table' }).click()
    const tblBestPill = page.locator('table.training-tbl').getByTestId(`run-best-pill-${runA.id}`)
    await expect(tblBestPill).toContainText('★ Best: @1,000')
    await expect(tblBestPill).toContainText('+1')
    await tblBestPill.click()
    await expect(cmp.getByLabel('Step A')).toHaveValue('1000')
    await page.getByRole('tab', { name: 'Cards' }).click()

    // Tag Run B @1000 as sweet_spot -> clicking Run B's Best pill updates Step B (not Step A).
    const runBDetail = (await (await request.get(`/api/v1/training-runs/${runB.id}`)).json()) as {
      checkpoints: Array<{ id: string; step: number }>
    }
    const ckB1000 = runBDetail.checkpoints.find((c) => c.step === 1000)!
    expect(
      (
        await request.patch(`/api/v1/training-runs/${runB.id}/checkpoints/${ckB1000.id}`, {
          data: { verdict: 'sweet_spot' },
        })
      ).status(),
    ).toBe(200)
    await page.reload()
    await cmp.getByLabel('Run A').selectOption(runA.id)
    await cmp.getByLabel('Run B').selectOption(runB.id)
    await cmp.getByLabel('Step B').selectOption('2000')
    await page.getByTestId(`run-best-pill-${runB.id}`).click()
    await expect(cmp.getByLabel('Step B')).toHaveValue('1000')

    // Verdicts survive Sync when a new checkpoint arrives on disk.
    fs.writeFileSync(path.join(dirA, 'samples', '1700000000000__000002500_0.png'), solidPng(140, 190, 90))
    const cardA = page.locator('article.training-run-card').filter({ hasText: nameA })
    await cardA.getByRole('button', { name: 'Sync' }).click()
    await expect(page.getByTestId('training-sync-banner')).toContainText('+1 checkpoints', { timeout: 15_000 })

    await page.reload()
    await expect(page.getByTestId(`run-best-pill-${runA.id}`)).toContainText('★ Best: @1,000')
    await expect(page.getByTestId(`run-best-pill-${runA.id}`)).toContainText('+1')
    await expect(svg.getByTestId('training-loss-ck-A-500')).toHaveAttribute('data-verdict', 'underfit')
    await expect(svg.getByTestId('training-loss-ck-A-1000')).toHaveAttribute('data-verdict', 'sweet_spot')
    await expect(svg.getByTestId('training-loss-ck-A-1500')).toHaveAttribute('data-verdict', 'overcooked')
    await expect(svg.getByTestId('training-loss-ck-A-2000')).toHaveAttribute('data-verdict', 'sweet_spot')
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// T2-1: Live pace (s/it), 4px progress bar using last_step / target_steps (never total_steps),
// elapsed & ETA on Cards & Table, and ETA hidden when status is stopped or completed.
test('T2-1 live pace, 4px progress bar (last_step/target_steps), elapsed, and ETA visibility by status', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b2-pace-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2-t21-'))

  try {
    const runName = `b2-pace-${stamp}`
    // 10 rows at steps 100..1000 (total_steps=10, last_step=1000, target_steps=2000 -> 50%).
    // wall_time increments 250s per 100 steps -> 2.50 s/it, 2250s elapsed (37m 30s), ETA ~41m 40s.
    const t0 = 1735689600
    const lossRows: LossRow[] = Array.from({ length: 10 }, (_, i) => ({
      step: (i + 1) * 100,
      loss: Number((0.46 - i * 0.015).toFixed(4)),
      lr: 0.0001,
      wallTime: t0 + i * 250,
    }))
    writeBatch2AiToolkitRun(tmpDir, {
      runName,
      targetSteps: 2000,
      checkpoints: [500, 1000],
      lossRows,
    })

    const res = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: tmpDir, name: runName, status: 'running' },
    })
    expect(res.status(), await res.text()).toBe(201)
    const run = (await res.json()) as { id: string }

    await page.goto(`/datasets/${ds.id}/training`)

    // Cards view: 4px progress bar uses last_step (1,000) / target_steps (2,000), NOT total_steps (10).
    const cardProgress = page.getByTestId(`run-progress-${run.id}`)
    await expect(cardProgress).toBeVisible()
    const progressBar = cardProgress.getByRole('progressbar')
    await expect(progressBar).toHaveAttribute('aria-valuenow', '1000')
    await expect(progressBar).toHaveAttribute('aria-valuemax', '2000')
    const trackHeight = await progressBar.evaluate((el) => getComputedStyle(el).height)
    expect(trackHeight).toBe('4px')
    await expect(cardProgress).toContainText('1,000 / 2,000 (50%)')
    await expect(cardProgress).not.toContainText('10 / 2,000')
    await expect(cardProgress).toContainText('2.50 s/it')
    await expect(cardProgress).toContainText('Elapsed 37m 30s')
    await expect(cardProgress.locator('.training-progress-eta')).toContainText('ETA ~41m 40s')

    // Compact table view: step count, pace, elapsed tooltip, and ETA visible.
    await page.getByRole('tab', { name: 'Compact table' }).click()
    const tblProgress = page.locator('table.training-tbl').getByTestId(`run-progress-${run.id}`)
    await expect(tblProgress).toBeVisible()
    await expect(tblProgress).toContainText('1,000/2,000')
    await expect(tblProgress).toContainText('2.50 s/it')
    await expect(tblProgress.locator('.training-progress-eta')).toContainText('ETA ~41m 40s')
    await expect(tblProgress.locator('xpath=..')).toHaveAttribute('title', 'Elapsed 37m 30s')

    // Change status to stopped -> progress & pace remain on Cards & Table, ETA is strictly hidden.
    const stopRes = await request.patch(`/api/v1/training-runs/${run.id}`, { data: { status: 'stopped' } })
    expect(stopRes.status()).toBe(200)
    await page.reload()
    await expect(cardProgress).toContainText('1,000 / 2,000 (50%)')
    await expect(cardProgress).toContainText('2.50 s/it')
    await expect(cardProgress.locator('.training-progress-eta')).toHaveCount(0)
    await expect(cardProgress).not.toContainText('ETA')
    await page.getByRole('tab', { name: 'Compact table' }).click()
    await expect(tblProgress).toContainText('1,000/2,000')
    await expect(tblProgress).toContainText('2.50 s/it')
    await expect(tblProgress.locator('.training-progress-eta')).toHaveCount(0)

    // Change status to completed -> progress & pace remain, ETA remains strictly hidden on Cards & Table.
    const compRes = await request.patch(`/api/v1/training-runs/${run.id}`, { data: { status: 'completed' } })
    expect(compRes.status()).toBe(200)
    await page.reload()
    await expect(cardProgress).toContainText('1,000 / 2,000 (50%)')
    await expect(cardProgress).toContainText('2.50 s/it')
    await expect(cardProgress.locator('.training-progress-eta')).toHaveCount(0)
    await expect(cardProgress).not.toContainText('ETA')
    await page.getByRole('tab', { name: 'Compact table' }).click()
    await expect(tblProgress).toContainText('1,000/2,000')
    await expect(tblProgress).toContainText('2.50 s/it')
    await expect(tblProgress.locator('.training-progress-eta')).toHaveCount(0)
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

// T2-2 & T2-3: ±σ volatility band polygon + hover ±… readout, widened secondary metric (grad_norm)
// routed to Right Y-axis, and simultaneous LR plotted as "LR (scaled)" with exact lr in readout.
test('T2-2 ±σ band polygon + readout and T2-3 grad_norm Right Y-axis with simultaneous LR (scaled)', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b2-chart-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2-t22-'))

  try {
    const runName = `b2-chart-${stamp}`
    // 320 steps (> LOSS_CURVE_MAX_POINTS=160) with alternating oscillation so downsampled buckets
    // have len >= 2 and positive loss_std, plus grad_norm (1.8..4.6) & val_loss (0.45..0.28).
    const lossRows: LossRow[] = Array.from({ length: 320 }, (_, i) => {
      const step = i + 1
      const baseLoss = 0.45 - (i / 320) * 0.18
      const jitter = i % 2 === 0 ? 0.032 : -0.032
      return {
        step,
        loss: Number((baseLoss + jitter).toFixed(4)),
        lr: Number((0.0001 * (1 - (i / 320) * 0.5)).toFixed(7)),
        gradNorm: Number((1.8 + (i / 320) * 2.8 + (i % 3) * 0.15).toFixed(3)),
        valLoss: Number((0.46 - (i / 320) * 0.16).toFixed(4)),
      }
    })
    writeBatch2AiToolkitRun(tmpDir, {
      runName,
      targetSteps: 320,
      checkpoints: [160, 320],
      lossRows,
    })

    const res = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: tmpDir, name: runName },
    })
    expect(res.status(), await res.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/training`)
    const chart = page.getByTestId('training-loss-chart')
    const svg = chart.locator('svg.training-loss-svg')
    await expect(svg).toBeVisible()

    // T2-2: ±σ band defaults OFF; toggling ON renders <polygon> inside training-loss-std-band-A.
    const stdToggle = chart.getByTestId('training-loss-std-toggle')
    await expect(stdToggle).toBeVisible()
    await expect(stdToggle).toHaveAttribute('aria-pressed', 'false')
    await expect(svg.getByTestId('training-loss-std-band-A')).toHaveCount(0)

    await stdToggle.click()
    await expect(stdToggle).toHaveAttribute('aria-pressed', 'true')
    const stdBand = svg.getByTestId('training-loss-std-band-A')
    await expect(stdBand).toBeVisible()
    expect(await stdBand.locator('polygon').count()).toBe(1)
    // Verify ±1σ polygon stays inside plot vertical bounds (12..170) and has realistic spread.
    const polyPts = (await stdBand.locator('polygon').first().getAttribute('points')) ?? ''
    const ys = polyPts
      .trim()
      .split(/\s+/)
      .map((pair) => Number(pair.split(',')[1]))
      .filter(Number.isFinite)
    expect(ys.length).toBeGreaterThan(20)
    expect(Math.min(...ys)).toBeGreaterThanOrEqual(11.9)
    expect(Math.max(...ys)).toBeLessThanOrEqual(170.1)
    const half = ys.length / 2
    const midSpread = Math.abs(ys[ys.length - 1 - Math.floor(half / 2)] - ys[Math.floor(half / 2)])
    expect(midSpread).toBeGreaterThan(5)
    expect(midSpread).toBeLessThan(85)

    // Hover middle of SVG -> readout shows ±0.xxxx.
    await svg.scrollIntoViewIfNeeded()
    const box = (await svg.boundingBox())!
    await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.5)
    const readout = chart.getByTestId('training-loss-readout')
    await expect(readout).toContainText(/±\d+\.\d{4}/)

    // T2-3: Select grad_norm -> routed to Right Y-axis (`training-loss-right-axis`) with grad_norm scale.
    const secSelect = chart.getByLabel('Secondary loss metric')
    await expect(secSelect).toBeVisible()
    await secSelect.selectOption('grad_norm')
    await expect(svg.getByTestId('training-loss-secondary-A')).toBeVisible()
    await expect(svg.getByTestId('training-loss-right-axis')).toBeVisible()
    await expect(svg.getByTestId('training-loss-right-axis')).toHaveAttribute('data-axis-metric', 'grad_norm')
    const rightTicks = (await svg.getByTestId('training-loss-right-axis').locator('text').allTextContents()).map(Number)
    expect(rightTicks.length).toBe(4)
    expect(Math.min(...rightTicks)).toBeGreaterThanOrEqual(1.0)
    expect(Math.max(...rightTicks)).toBeGreaterThan(3.5)

    // Toggle LR ON simultaneously -> LR switches to "LR (scaled)", grad_norm keeps Right Y-axis,
    // and hover readout shows both grad_norm and exact lr.
    const lrToggle = chart.getByTestId('training-loss-lr-toggle')
    await lrToggle.click()
    await expect(lrToggle).toHaveAttribute('aria-pressed', 'true')
    await expect(lrToggle).toHaveText('LR (scaled)')
    await expect(chart.getByTestId('training-loss-lr-scaled-legend')).toHaveText('LR (scaled)')
    await expect(svg.getByTestId('training-loss-lr-A')).toBeVisible()
    await expect(svg.getByTestId('training-loss-right-axis')).toHaveAttribute('data-axis-metric', 'grad_norm')
    await expect(svg.getByTestId('training-loss-lr-axis')).toHaveCount(0)

    await page.mouse.move(box.x + box.width * 0.55, box.y + box.height * 0.5)
    await expect(readout).toContainText('grad_norm')
    await expect(readout).toContainText(/lr \d+(\.\d+)?e-\d+/)
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

// T2-4: Opt-in Auto-sync (60s) visibility gating, default OFF, sequential polling, modal pause,
// and automatic reset to OFF on dataset switch (driven via Playwright virtual clock).
test('T2-4 opt-in Auto-sync (60s): gating, default OFF, sequential poll, modal pause, dataset reset', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-b2-autosync-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-b2-autosync-b-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2-t24-'))

  try {
    const dirComp = path.join(tmpRoot, 'completed')
    const dirRun1 = path.join(tmpRoot, 'run1')
    const dirRun2 = path.join(tmpRoot, 'run2')
    const dirRunB = path.join(tmpRoot, 'runB')
    for (const d of [dirComp, dirRun1, dirRun2, dirRunB]) {
      fs.mkdirSync(d, { recursive: true })
      fs.writeFileSync(path.join(d, 'sample_step0500.png'), solidPng(85, 145, 210))
    }

    // Seed only a completed run (with source_dir) + a running run WITHOUT source_dir -> chip hidden.
    const rComp = await request.post(`/api/v1/datasets/${dsA.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: dirComp, step_regex: 'step(\\d+)', status: 'completed', name: `as-comp-${stamp}` },
    })
    expect(rComp.status(), await rComp.text()).toBe(201)
    const rNoDir = await request.post(`/api/v1/datasets/${dsA.id}/training-runs`, {
      data: { trainer: 'generic', status: 'notes_only', name: `as-nodir-${stamp}` },
    })
    expect(rNoDir.status(), await rNoDir.text()).toBe(201)
    const noDirRun = (await rNoDir.json()) as { id: string }
    const patchNoDir = await request.patch(`/api/v1/training-runs/${noDirRun.id}`, { data: { status: 'running' } })
    expect(patchNoDir.status(), await patchNoDir.text()).toBe(200)

    await page.clock.install()
    await page.goto(`/datasets/${dsA.id}/training`)
    await expect(page.getByTestId('training-runs-panel')).toBeVisible()
    await expect(page.getByTestId('training-autosync-toggle')).toHaveCount(0)

    // Add 2 running runs with source_dir on dsA and 1 on dsB.
    const r1 = await request.post(`/api/v1/datasets/${dsA.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: dirRun1, step_regex: 'step(\\d+)', status: 'running', name: `as-run1-${stamp}` },
    })
    expect(r1.status(), await r1.text()).toBe(201)
    const run1 = (await r1.json()) as { id: string }

    const r2 = await request.post(`/api/v1/datasets/${dsA.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: dirRun2, step_regex: 'step(\\d+)', status: 'running', name: `as-run2-${stamp}` },
    })
    expect(r2.status(), await r2.text()).toBe(201)
    const run2 = (await r2.json()) as { id: string }

    const rB = await request.post(`/api/v1/datasets/${dsB.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: dirRunB, step_regex: 'step(\\d+)', status: 'running', name: `as-runb-${stamp}` },
    })
    expect(rB.status(), await rB.text()).toBe(201)

    // Intercept sync calls to verify strict sequential ordering & count.
    const events: string[] = []
    let releaseFirst: (() => void) | null = null
    let holdFirst = true
    await page.route('**/api/v1/training-runs/*/sync', async (route) => {
      const m = route.request().url().match(/\/training-runs\/([^/]+)\/sync/)
      const id = m?.[1] ?? 'unknown'
      events.push(`start:${id}`)
      if (holdFirst) {
        holdFirst = false
        await new Promise<void>((resolve) => {
          releaseFirst = resolve
        })
      }
      await route.continue()
      events.push(`end:${id}`)
    })

    await page.reload()
    const autoSyncBtn = page.getByTestId('training-autosync-toggle')
    await expect(autoSyncBtn).toBeVisible()
    await expect(autoSyncBtn).toHaveAttribute('aria-pressed', 'false')

    // Enable Auto-sync (60s) -> fires first tick IMMEDIATELY; second run waits until first completes.
    await autoSyncBtn.click()
    await expect(autoSyncBtn).toHaveAttribute('aria-pressed', 'true')
    await expect.poll(() => events.length).toBe(1)
    expect(events[0]).toMatch(/^start:/)
    expect([run1.id, run2.id]).toContain(events[0].replace('start:', ''))

    // Release first sync -> second sync starts only AFTER first ends.
    releaseFirst!()
    await expect.poll(() => events.length).toBe(4)
    expect(events[1]).toBe(`end:${events[0].replace('start:', '')}`)
    expect(events[2]).toMatch(/^start:/)
    expect(events[3]).toBe(`end:${events[2].replace('start:', '')}`)
    expect(new Set([events[0].replace('start:', ''), events[2].replace('start:', '')])).toEqual(
      new Set([run1.id, run2.id]),
    )

    // Fast-forward 60s -> next scheduled tick runs both runs sequentially.
    await page.clock.fastForward(60_000)
    await expect.poll(() => events.length).toBe(8)

    // Pauses while tab is hidden, then fires immediately on tab return after >= 60s.
    const countBeforeHide = events.length
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await page.clock.fastForward(120_000)
    expect(events.length).toBe(countBeforeHide)
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await expect.poll(() => events.length).toBe(countBeforeHide + 4)

    // Pauses while SampleZoomModal is open (0 new syncs on 60s tick).
    const countBeforeZoom = events.length
    await page.getByTestId('training-sample-comparison').locator('button[title="Click to zoom"]').first().click()
    const zoomDialog = page.getByRole('dialog')
    await expect(zoomDialog).toBeVisible()
    await page.clock.fastForward(60_000)
    await page.clock.fastForward(60_000)
    expect(events.length).toBe(countBeforeZoom)
    await zoomDialog.getByRole('button', { name: 'Close zoom' }).click()
    await expect(zoomDialog).toHaveCount(0)

    // Pauses while Edit Run modal is open too.
    const card1 = page.locator('article.training-run-card').filter({ hasText: `as-run1-${stamp}` })
    await card1.getByRole('button', { name: 'Edit' }).click()
    const editDialog = page.getByRole('dialog', { name: `Edit run — as-run1-${stamp}` })
    await expect(editDialog).toBeVisible()
    await page.clock.fastForward(60_000)
    expect(events.length).toBe(countBeforeZoom)
    await editDialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(editDialog).toHaveCount(0)

    // Switch to another dataset (dsB) -> Auto-sync is OFF per dataset and does not poll on dsB.
    await switchDatasetViaSidebar(page, dsB.name)
    await expect(page).toHaveURL(new RegExp(`/datasets/${dsB.id}/training$`))
    await expect(autoSyncBtn).toBeVisible()
    await expect(autoSyncBtn).toHaveAttribute('aria-pressed', 'false')
    await page.clock.fastForward(60_000)
    expect(events.length).toBe(countBeforeZoom)

    await page.unroute('**/api/v1/training-runs/*/sync')
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// Theme + narrow split-pane (<680px) sanity: Dark & Studio Grey Light themes render cleanly
// without horizontal overflow, and verdict pills collapse to icon-only below 680px.
test('Dark + Studio Grey Light themes and narrow split-pane (<680px) icon-only verdict pills', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b2-theme-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b2-theme-'))
  const consoleErrors: string[] = []
  const pageErrors: string[] = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (err) => pageErrors.push(err.message))

  try {
    const runName = `b2-theme-${stamp}`
    const t0 = 1735689600
    const lossRows: LossRow[] = Array.from({ length: 320 }, (_, i) => ({
      step: (i + 1) * 10,
      loss: Number((0.46 - (i / 320) * 0.16 + (i % 2 === 0 ? 0.025 : -0.025)).toFixed(4)),
      lr: 0.0001,
      wallTime: t0 + i * 20,
      gradNorm: Number((2.0 + (i / 320) * 1.5).toFixed(3)),
    }))
    writeBatch2AiToolkitRun(tmpDir, {
      runName,
      targetSteps: 3200,
      checkpoints: [1000, 2000],
      lossRows,
    })

    const res = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: tmpDir, name: runName, status: 'running' },
    })
    expect(res.status(), await res.text()).toBe(201)
    const run = (await res.json()) as { id: string; checkpoints: Array<{ id: string; step: number }> }
    const ck1000 = run.checkpoints.find((c) => c.step === 1000)!
    expect(
      (await request.patch(`/api/v1/training-runs/${run.id}/checkpoints/${ck1000.id}`, { data: { verdict: 'sweet_spot' } })).status(),
    ).toBe(200)

    const assertNoOverflow = async () => {
      const { scrollW, clientW } = await page.evaluate(() => ({
        scrollW: document.documentElement.scrollWidth,
        clientW: document.documentElement.clientWidth,
      }))
      expect(scrollW).toBeLessThanOrEqual(clientW + 1)
    }

    // Dark theme check at wide desktop viewport.
    await page.setViewportSize({ width: 1400, height: 900 })
    await page.goto(`/datasets/${ds.id}/training`)
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    const darkBg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)
    await expect(page.getByTestId(`run-best-pill-${run.id}`)).toBeVisible()
    await expect(page.getByTestId(`run-progress-${run.id}`)).toBeVisible()
    await page.getByTestId('training-loss-std-toggle').click()
    await expect(page.getByTestId('training-loss-std-band-A')).toBeVisible()
    await assertNoOverflow()

    // Studio Grey Light theme check.
    await page.evaluate(() => {
      localStorage.setItem('crucible-theme', 'light')
    })
    await page.reload()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
    const lightBg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)
    expect(lightBg).not.toBe(darkBg)
    await expect(page.getByTestId(`run-best-pill-${run.id}`)).toBeVisible()
    await expect(page.getByTestId(`run-progress-${run.id}`)).toBeVisible()
    await page.getByTestId('training-loss-std-toggle').click()
    await expect(page.getByTestId('training-loss-std-band-A')).toBeVisible()
    await assertNoOverflow()

    // Wide viewport: verdict pill labels are visible and stay on one line (compact row height).
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.getByRole('tab', { name: 'Step progression' }).click()
    const wideLabel = cmp.getByTestId('checkpoint-verdict-1000-sweet_spot').locator('.training-verdict-label')
    await expect(wideLabel).toBeVisible()
    const widePillLayout = await cmp.getByTestId('checkpoint-verdict-1000').evaluate((group) => {
      const tops = new Set(Array.from(group.querySelectorAll('button')).map((b) => Math.round(b.getBoundingClientRect().top)))
      const rowH = Math.round(group.closest('tr')!.getBoundingClientRect().height)
      return { lines: tops.size, rowH }
    })
    expect(widePillLayout.lines).toBe(1)
    expect(widePillLayout.rowH).toBeLessThanOrEqual(60)

    // Narrow split-pane (<680px container): labels hide to icon-only and stay on one line.
    await page.setViewportSize({ width: 1200, height: 900 })
    await page.getByTitle('Enter split view').click()
    await page.getByTitle('Split horizontal (side by side)').click()
    const leftPane = page.getByTestId('pane-leaf').nth(0)
    const leftCmp = leftPane.getByTestId('training-sample-comparison')
    await leftCmp.getByRole('tab', { name: 'Step progression' }).click()
    const narrowPanel = leftCmp.getByTestId('checkpoint-notes-panel')
    await expect(narrowPanel).toBeVisible()
    const panelBox = (await narrowPanel.boundingBox())!
    expect(panelBox.width).toBeLessThan(680)

    const narrowPill = narrowPanel.getByTestId('checkpoint-verdict-1000-sweet_spot')
    await expect(narrowPill).toBeVisible()
    await expect(narrowPill).toHaveAttribute('aria-label', 'Sweet spot')
    const labelDisplay = await narrowPill
      .locator('.training-verdict-label')
      .evaluate((el) => getComputedStyle(el).display)
    expect(labelDisplay).toBe('none')
    const narrowPillLayout = await narrowPanel.getByTestId('checkpoint-verdict-1000').evaluate((group) => {
      const tops = new Set(Array.from(group.querySelectorAll('button')).map((b) => Math.round(b.getBoundingClientRect().top)))
      const rowH = Math.round(group.closest('tr')!.getBoundingClientRect().height)
      return { lines: tops.size, rowH }
    })
    expect(narrowPillLayout.lines).toBe(1)
    expect(narrowPillLayout.rowH).toBeLessThanOrEqual(60)
    await assertNoOverflow()

    expect(consoleErrors, `console errors: ${consoleErrors.join('\n')}`).toEqual([])
    expect(pageErrors, `page errors: ${pageErrors.join('\n')}`).toEqual([])
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

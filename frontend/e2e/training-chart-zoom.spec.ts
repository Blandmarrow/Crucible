import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { createDatasetViaApi, findPython, solidPng } from './helpers'

interface LossRow {
  step: number
  loss: number
  lr: number
}

type StepMetricsMap = Record<number, Record<string, number>>

interface ClipOverlayConfig {
  metricsByStep: StepMetricsMap
  datasetAestheticModel?: string | null
  datasetAestheticMean?: number | null
  memorizationThreshold?: number
}

function createLossDb(dbPath: string, rows: LossRow[]): void {
  const script = `
import json, sqlite3, sys
db_path, raw = sys.argv[1], sys.argv[2]
rows = json.loads(raw)
con = sqlite3.connect(db_path)
con.execute("PRAGMA journal_mode=WAL")
con.execute("CREATE TABLE metric_keys (key TEXT PRIMARY KEY)")
con.execute("CREATE TABLE metrics (step INTEGER, key TEXT, value_real REAL)")
con.executemany("INSERT INTO metric_keys (key) VALUES (?)", [("loss/loss",), ("learning_rate",)])
for r in rows:
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (r["step"], "loss/loss", r["loss"]))
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (r["step"], "learning_rate", r["lr"]))
con.commit()
con.close()
`
  execFileSync(findPython(), ['-c', script, dbPath, JSON.stringify(rows)], { stdio: 'pipe' })
}

function buildSlopedLossRows(offset = 0): LossRow[] {
  // 40 steps (50..2000): steep early drop + early spike at step 150, then low calm tail
  // so zooming into the right half cleanly demonstrates Y-axis auto-refit.
  return Array.from({ length: 40 }, (_, i) => {
    const step = (i + 1) * 50
    let loss = step <= 700
      ? 0.92 - ((step - 50) / 650) * 0.56
      : 0.34 - ((step - 700) / 1300) * 0.18
    if (step === 150) loss = 1.42
    return {
      step,
      loss: Number((loss + offset).toFixed(4)),
      lr: 0.0001,
    }
  })
}

function writeZoomAiToolkitRun(
  runDir: string,
  runName: string,
  checkpoints: number[],
  lossRows: LossRow[],
): void {
  const samplesDir = path.join(runDir, 'samples')
  fs.mkdirSync(samplesDir, { recursive: true })
  const yaml = [
    'job: extension',
    'config:',
    `  name: ${JSON.stringify(runName)}`,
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
    `        steps: ${Math.max(...checkpoints)}`,
    '        lr: 0.0001',
    '        optimizer: adamw8bit',
    '      model:',
    '        name_or_path: "black-forest-labs/FLUX.1-dev"',
    '        arch: flux',
    '      sample:',
    '        seed: 42',
    '        prompts:',
    '          - "zoom test editorial portrait in studio key light"',
    '          - "zoom test glazed ceramic vessel on brushed stone"',
    '',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), yaml, 'utf-8')
  createLossDb(path.join(runDir, 'loss_log.db'), lossRows)

  for (let i = 0; i < checkpoints.length; i++) {
    const step = checkpoints[i]
    const padded = String(step).padStart(9, '0')
    fs.writeFileSync(path.join(runDir, `${runName}_${padded}.safetensors`), Buffer.alloc(16))
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_0.png`),
      solidPng(65 + ((i * 42) % 170), 130, 195),
    )
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_1.png`),
      solidPng(195, 105 + ((i * 35) % 110), 75),
    )
  }
}

const RUN_A_CLIP_METRICS: StepMetricsMap = {
  500: { clip_style_mean: 0.61, clip_nn_mean: 0.69, clip_nn_max: 0.76, clip_memorization_gap: 0.08, clip_inter_prompt_sim: 0.42, clip_step0_delta: 0.14, clip_step_delta: 0.14, laion_aesthetic_mean: 5.45, laion_aesthetic_min: 5.1, v2_5_aesthetic_mean: 6.1, v2_5_aesthetic_min: 5.75 },
  1000: { clip_style_mean: 0.74, clip_nn_mean: 0.76, clip_nn_max: 0.84, clip_memorization_gap: 0.02, clip_inter_prompt_sim: 0.49, clip_step0_delta: 0.25, clip_step_delta: 0.11, laion_aesthetic_mean: 6.05, laion_aesthetic_min: 5.72, v2_5_aesthetic_mean: 7.05, v2_5_aesthetic_min: 6.72 },
  1500: { clip_style_mean: 0.79, clip_nn_mean: 0.84, clip_nn_max: 0.91, clip_memorization_gap: 0.05, clip_inter_prompt_sim: 0.62, clip_step0_delta: 0.34, clip_step_delta: 0.09, laion_aesthetic_mean: 5.88, laion_aesthetic_min: 5.4, v2_5_aesthetic_mean: 6.78, v2_5_aesthetic_min: 6.3 },
  2000: { clip_style_mean: 0.77, clip_nn_mean: 0.88, clip_nn_max: 0.95, clip_memorization_gap: 0.11, clip_inter_prompt_sim: 0.73, clip_step0_delta: 0.41, clip_step_delta: 0.08, laion_aesthetic_mean: 5.32, laion_aesthetic_min: 4.85, v2_5_aesthetic_mean: 6.05, v2_5_aesthetic_min: 5.5 },
}

const RUN_B_CLIP_METRICS: StepMetricsMap = {
  500: { clip_style_mean: 0.57, clip_nn_mean: 0.64, clip_nn_max: 0.71, clip_memorization_gap: 0.07, clip_inter_prompt_sim: 0.39, clip_step0_delta: 0.11, clip_step_delta: 0.11, laion_aesthetic_mean: 5.2, laion_aesthetic_min: 4.9, v2_5_aesthetic_mean: 5.85, v2_5_aesthetic_min: 5.4 },
  1000: { clip_style_mean: 0.71, clip_nn_mean: 0.72, clip_nn_max: 0.8, clip_memorization_gap: 0.01, clip_inter_prompt_sim: 0.45, clip_step0_delta: 0.21, clip_step_delta: 0.1, laion_aesthetic_mean: 6.25, laion_aesthetic_min: 5.95, v2_5_aesthetic_mean: 7.35, v2_5_aesthetic_min: 7.05 },
  2000: { clip_style_mean: 0.76, clip_nn_mean: 0.79, clip_nn_max: 0.87, clip_memorization_gap: 0.03, clip_inter_prompt_sim: 0.55, clip_step0_delta: 0.3, clip_step_delta: 0.09, laion_aesthetic_mean: 5.98, laion_aesthetic_min: 5.65, v2_5_aesthetic_mean: 6.92, v2_5_aesthetic_min: 6.5 },
}

function patchDatasetSummary(
  summary: Record<string, unknown> | undefined,
  cfg: ClipOverlayConfig,
): Record<string, unknown> {
  const base = summary ?? {}
  const prevNums = (base.numbers as Record<string, unknown> | undefined) ?? {}
  const prevMeans = (prevNums.score_means as Record<string, number> | undefined) ?? {}
  const nextMeans = { ...prevMeans }
  if (cfg.datasetAestheticMean != null) {
    nextMeans.aesthetic = cfg.datasetAestheticMean
  } else if (cfg.datasetAestheticMean === null) {
    delete nextMeans.aesthetic
  }
  const nextNums: Record<string, unknown> = {
    ...prevNums,
    score_means: nextMeans,
  }
  if (cfg.datasetAestheticModel !== undefined) {
    nextNums.aesthetic_model = cfg.datasetAestheticModel
  }
  return { ...base, numbers: nextNums }
}

async function installClipRouteOverlays(
  page: Page,
  datasetId: string,
  overlays: Record<string, ClipOverlayConfig>,
): Promise<void> {
  await page.route(`**/api/v1/datasets/${datasetId}/training-runs`, async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue()
      return
    }
    let resp
    try {
      resp = await route.fetch()
    } catch {
      return
    }
    const list = (await resp.json()) as Array<Record<string, unknown>>
    const patched = list.map((run) => {
      const cfg = overlays[String(run.id)]
      if (!cfg) return run
      return {
        ...run,
        memorization_threshold: cfg.memorizationThreshold ?? 0.92,
        dataset_summary_json: patchDatasetSummary(
          run.dataset_summary_json as Record<string, unknown> | undefined,
          cfg,
        ),
      }
    })
    try {
      await route.fulfill({ response: resp, json: patched })
    } catch {
      return
    }
  })

  await page.route('**/api/v1/training-runs/*', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue()
      return
    }
    const m = route.request().url().match(/\/training-runs\/([^/?]+)/)
    const runId = m?.[1]
    const cfg = runId ? overlays[runId] : undefined
    if (!cfg) {
      await route.continue()
      return
    }
    let resp
    try {
      resp = await route.fetch()
    } catch {
      return
    }
    const detail = (await resp.json()) as Record<string, unknown>
    const checkpoints = (detail.checkpoints as Array<Record<string, unknown>> | undefined) ?? []
    const patchedCheckpoints = checkpoints.map((ck) => {
      const extra = cfg.metricsByStep[Number(ck.step)]
      if (!extra) return ck
      return {
        ...ck,
        metrics_json: {
          ...((ck.metrics_json as Record<string, unknown> | null) ?? {}),
          ...extra,
        },
      }
    })
    try {
      await route.fulfill({
        response: resp,
        json: {
          ...detail,
          memorization_threshold: cfg.memorizationThreshold ?? 0.92,
          dataset_summary_json: patchDatasetSummary(
            detail.dataset_summary_json as Record<string, unknown> | undefined,
            cfg,
          ),
          checkpoints: patchedCheckpoints,
        },
      })
    } catch {
      return
    }
  })
}

interface SeededZoomFixture {
  ds: { id: string; name: string; folder_path: string }
  runA: { id: string; checkpoints: Array<{ id: string; step: number }> }
  runB: { id: string; checkpoints: Array<{ id: string; step: number }> }
  tmpRoot: string
}

async function seedZoomFixture(
  request: APIRequestContext,
  tag: string,
): Promise<SeededZoomFixture> {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-zoom-${tag}-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), `crucible-e2e-zoom-${tag}-`))
  const dirA = path.join(tmpRoot, 'run-a')
  const dirB = path.join(tmpRoot, 'run-b')
  const nameA = `zoom-${tag}-a-${stamp}`
  const nameB = `zoom-${tag}-b-${stamp}`

  writeZoomAiToolkitRun(dirA, nameA, [500, 1000, 1500, 2000], buildSlopedLossRows(0))
  writeZoomAiToolkitRun(dirB, nameB, [500, 1000, 2000], buildSlopedLossRows(0.2))

  const resB = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: { trainer: 'aitoolkit', source_dir: dirB, name: nameB },
  })
  expect(resB.status(), await resB.text()).toBe(201)
  const runB = (await resB.json()) as { id: string; checkpoints: Array<{ id: string; step: number }> }

  const resA = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: { trainer: 'aitoolkit', source_dir: dirA, name: nameA },
  })
  expect(resA.status(), await resA.text()).toBe(201)
  const runA = (await resA.json()) as { id: string; checkpoints: Array<{ id: string; step: number }> }

  for (const [step, verdict] of [
    [500, 'underfit'],
    [1000, 'sweet_spot'],
    [1500, 'overcooked'],
    [2000, 'artifacted'],
  ] as const) {
    const ck = runA.checkpoints.find((c) => c.step === step)!
    const pr = await request.patch(`/api/v1/training-runs/${runA.id}/checkpoints/${ck.id}`, {
      data: { verdict },
    })
    expect(pr.status()).toBe(200)
  }
  const ckB1000 = runB.checkpoints.find((c) => c.step === 1000)!
  expect(
    (
      await request.patch(`/api/v1/training-runs/${runB.id}/checkpoints/${ckB1000.id}`, {
        data: { verdict: 'sweet_spot' },
      })
    ).status(),
  ).toBe(200)

  return { ds, runA, runB, tmpRoot }
}

function parseZoomWindow(text: string): [number, number] {
  const parts = text
    .trim()
    .split(/[–-]/)
    .map((p) => Number(p.replace(/[^0-9.-]/g, '')))
  expect(parts.length, `expected zoom window range in "${text}"`).toBe(2)
  expect(Number.isFinite(parts[0]) && Number.isFinite(parts[1]), `invalid zoom window "${text}"`).toBe(true)
  return [parts[0], parts[1]]
}

async function readLossAxisTicks(svg: Locator): Promise<{ xTicks: number[]; yTicks: number[] }> {
  const rawX = await svg.locator('text[text-anchor="middle"]:not([data-testid])').allTextContents()
  const rawY = await svg.locator('text[text-anchor="end"]').allTextContents()
  return {
    xTicks: rawX.map((t) => Number(t.replace(/,/g, ''))).filter(Number.isFinite),
    yTicks: rawY.map((t) => Number(t.replace(/,/g, ''))).filter(Number.isFinite),
  }
}

async function readClipAxisTicks(svg: Locator): Promise<{ xTicks: number[]; yTicks: number[] }> {
  const rawX = await svg.locator(':scope > text[text-anchor="middle"]').allTextContents()
  const rawY = await svg.getByTestId('clip-trajectory-left-axis').locator('text').allTextContents()
  return {
    xTicks: rawX.map((t) => Number(t.replace(/,/g, ''))).filter(Number.isFinite),
    yTicks: rawY.map((t) => Number(t.replace(/,/g, ''))).filter(Number.isFinite),
  }
}

async function plotCoords(
  svg: Locator,
  xFrac: number,
  yFrac: number,
  padR = 16,
): Promise<{ x: number; y: number }> {
  await svg.scrollIntoViewIfNeeded()
  const box = (await svg.boundingBox())!
  const padL = 48
  const plotW = Math.max(1, box.width - padL - padR)
  return {
    x: box.x + padL + plotW * xFrac,
    y: box.y + box.height * yFrac,
  }
}

async function openTrainingPageWithRuns(page: Page, fix: SeededZoomFixture): Promise<void> {
  await installClipRouteOverlays(page, fix.ds.id, {
    [fix.runA.id]: {
      metricsByStep: RUN_A_CLIP_METRICS,
      datasetAestheticModel: 'v2_5',
      datasetAestheticMean: 6.45,
      memorizationThreshold: 0.92,
    },
    [fix.runB.id]: {
      metricsByStep: RUN_B_CLIP_METRICS,
      datasetAestheticModel: 'v2_5',
      datasetAestheticMean: 6.45,
      memorizationThreshold: 0.92,
    },
  })
  await page.goto(`/datasets/${fix.ds.id}/training`)
  const cmp = page.getByTestId('training-sample-comparison')
  await cmp.getByLabel('Run A').selectOption(fix.runA.id)
  await cmp.getByLabel('Run B').selectOption(fix.runB.id)
  await expect(page.locator('svg.training-loss-svg')).toBeVisible()
}

// 1. Expand / Maximize dialog (Loss & CLIP tabs): single DOM instance, taller height >= 320px,
//    toggle & zoom state persistence across Escape and Close button, and clean focus restoration.
test('Expand dialog: Loss & CLIP tabs, zero duplicate testids, height >= 320px, state & focus persistence', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const fix = await seedZoomFixture(request, 'expand')
  try {
    await page.setViewportSize({ width: 1400, height: 900 })
    await openTrainingPageWithRuns(page, fix)

    const inlineLossSvg = page.locator('svg.training-loss-svg')
    const inlineLossBox = (await inlineLossSvg.boundingBox())!
    expect(inlineLossBox.height).toBeLessThan(240)

    // Configure inline state before expanding: raw smoothing, Clip spikes ON, zoomed in once.
    const smoothingSelect = page.getByTestId('training-loss-smoothing')
    await smoothingSelect.selectOption('raw')
    const clipToggle = page.getByTestId('training-loss-clip-toggle')
    await clipToggle.click()
    await expect(clipToggle).toHaveAttribute('aria-pressed', 'true')
    await page.getByTestId('training-loss-zoom-in').click()
    const zoomWindow = page.getByTestId('training-loss-zoom-window')
    await expect(zoomWindow).toBeVisible()
    const initialZoomText = (await zoomWindow.textContent())!.trim()

    // Click expand button -> modal opens, inline placeholder renders, zero duplicate testids.
    const expandBtn = page.getByTestId('training-chart-expand-btn')
    await expandBtn.click()

    const modal = page.getByTestId('training-chart-expand-modal')
    await expect(modal).toBeVisible()
    await expect(modal).toHaveAttribute('role', 'dialog')
    await expect(modal).toHaveAttribute('aria-modal', 'true')
    await expect(page.getByTestId('training-chart-inline-placeholder')).toBeVisible()

    // Zero duplicate testids across the document.
    await expect(page.getByTestId('training-loss-chart')).toHaveCount(1)
    await expect(page.getByTestId('training-chart-tab-loss')).toHaveCount(1)
    await expect(page.getByTestId('training-chart-tab-clip')).toHaveCount(1)

    // Expanded Loss SVG is significantly taller (>= 320px).
    const expandedLossSvg = modal.locator('svg.training-loss-svg')
    await expect(expandedLossSvg).toBeVisible()
    await expect
      .poll(async () => (await expandedLossSvg.boundingBox())?.height ?? 0)
      .toBeGreaterThanOrEqual(320)
    const expandedLossBox = (await expandedLossSvg.boundingBox())!
    expect(expandedLossBox.height).toBeGreaterThan(inlineLossBox.height + 100)

    // Toggles and zoom state persisted into the expanded modal.
    await expect(modal.getByTestId('training-loss-smoothing')).toHaveValue('raw')
    await expect(modal.getByTestId('training-loss-clip-toggle')).toHaveAttribute('aria-pressed', 'true')
    await expect(modal.getByTestId('training-loss-zoom-window')).toHaveText(initialZoomText)

    // Switch to CLIP Trajectory tab inside the modal -> height >= 320px, zero duplicate testids.
    await modal.getByTestId('training-chart-tab-clip').click()
    const expandedClipSvg = modal.getByTestId('clip-trajectory-svg')
    await expect(expandedClipSvg).toBeVisible()
    await expect
      .poll(async () => (await expandedClipSvg.boundingBox())?.height ?? 0)
      .toBeGreaterThanOrEqual(320)
    await expect(page.getByTestId('training-loss-chart')).toHaveCount(1)
    await expect(page.getByTestId('training-chart-tab-loss')).toHaveCount(1)
    await expect(page.getByTestId('training-chart-tab-clip')).toHaveCount(1)

    // Switch back to Loss tab, zoom in once more inside modal, and close with Escape.
    await modal.getByTestId('training-chart-tab-loss').click()
    await modal.getByTestId('training-loss-zoom-in').click()
    const tighterZoomText = (await modal.getByTestId('training-loss-zoom-window').textContent())!.trim()
    expect(tighterZoomText).not.toBe(initialZoomText)

    await page.keyboard.press('Escape')
    await expect(modal).toHaveCount(0)
    await expect(page.getByTestId('training-chart-inline-placeholder')).toHaveCount(0)

    // Focus returns cleanly to the expand button, and toggles + tighter zoom persisted inline.
    await expect(expandBtn).toBeFocused()
    await expect(page.getByTestId('training-loss-smoothing')).toHaveValue('raw')
    await expect(page.getByTestId('training-loss-clip-toggle')).toHaveAttribute('aria-pressed', 'true')
    await expect(page.getByTestId('training-loss-zoom-window')).toHaveText(tighterZoomText)

    // Re-open modal and close via Close button -> focus returns cleanly and state persists.
    await expandBtn.click()
    await expect(modal).toBeVisible()
    await modal.getByTestId('training-chart-modal-close').click()
    await expect(modal).toHaveCount(0)
    await expect(expandBtn).toBeFocused()
    await expect(page.getByTestId('training-loss-zoom-window')).toHaveText(tighterZoomText)
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

// 2. Loss chart zoom & pan: brush drag + Y auto-refit, +/- buttons, Shift+drag & middle-drag pan,
//    double-click / Reset / X-axis mode resets, Escape cancelling brush inside modal, and checkpoint dot click.
test('Loss chart zoom, pan, resets, Escape brush cancel in modal, and checkpoint dot clicks', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const fix = await seedZoomFixture(request, 'loss-zoom')
  try {
    await page.setViewportSize({ width: 1400, height: 900 })
    await openTrainingPageWithRuns(page, fix)

    const cmp = page.getByTestId('training-sample-comparison')
    const svg = page.locator('svg.training-loss-svg')
    const zoomInBtn = page.getByTestId('training-loss-zoom-in')
    const zoomOutBtn = page.getByTestId('training-loss-zoom-out')
    const zoomWindow = page.getByTestId('training-loss-zoom-window')
    const zoomReset = page.getByTestId('training-loss-zoom-reset')

    await expect(zoomOutBtn).toBeDisabled()
    await expect(zoomWindow).toHaveCount(0)
    await expect(zoomReset).toHaveCount(0)

    const fullTicks = await readLossAxisTicks(svg)
    const fullMinX = fullTicks.xTicks[0]
    const fullMaxX = fullTicks.xTicks[fullTicks.xTicks.length - 1]
    const fullMaxY = Math.max(...fullTicks.yTicks)

    // Drag-to-zoom across right half (steps ~850..1750, well clear of the step-150 spike).
    const dragStart = await plotCoords(svg, 0.42, 0.14)
    const dragEnd = await plotCoords(svg, 0.88, 0.14)
    await page.mouse.move(dragStart.x, dragStart.y)
    await page.mouse.down({ button: 'left' })
    await page.mouse.move(dragEnd.x, dragEnd.y, { steps: 6 })
    await expect(svg.getByTestId('training-chart-brush')).toBeVisible()
    await page.mouse.up({ button: 'left' })

    await expect(svg.getByTestId('training-chart-brush')).toHaveCount(0)
    await expect(zoomWindow).toBeVisible()
    await expect(zoomReset).toBeVisible()
    await expect(zoomOutBtn).toBeEnabled()

    const zoomedTicks = await readLossAxisTicks(svg)
    expect(zoomedTicks.xTicks[0]).toBeGreaterThan(fullMinX + 200)
    expect(zoomedTicks.xTicks[zoomedTicks.xTicks.length - 1]).toBeLessThan(fullMaxX - 100)
    // Y-axis auto-refits to the lower tail (excluding the early 1.42 spike & 0.92 start).
    expect(Math.max(...zoomedTicks.yTicks)).toBeLessThan(fullMaxY - 0.3)

    // + and - buttons zoom in and out.
    const [zLo0, zHi0] = parseZoomWindow((await zoomWindow.textContent())!)
    const zSpan0 = zHi0 - zLo0
    await zoomInBtn.click()
    const [zLo1, zHi1] = parseZoomWindow((await zoomWindow.textContent())!)
    expect(zHi1 - zLo1).toBeLessThan(zSpan0 - 50)
    await zoomOutBtn.click()
    const [zLo2, zHi2] = parseZoomWindow((await zoomWindow.textContent())!)
    expect(zHi2 - zLo2).toBeGreaterThan(zHi1 - zLo1 + 40)

    // Shift + drag pans left/right without shrinking span width.
    const panSpanBefore = zHi2 - zLo2
    const pLeft = await plotCoords(svg, 0.3, 0.14)
    const pRight = await plotCoords(svg, 0.65, 0.14)

    await page.keyboard.down('Shift')
    await page.mouse.move(pLeft.x, pLeft.y)
    await page.mouse.down({ button: 'left' })
    await page.mouse.move(pRight.x, pRight.y, { steps: 6 })
    await page.mouse.up({ button: 'left' })
    await page.keyboard.up('Shift')

    const [sLo1, sHi1] = parseZoomWindow((await zoomWindow.textContent())!)
    expect(sLo1).toBeLessThan(zLo2 - 50)
    expect(sHi1).toBeLessThan(zHi2 - 50)
    expect(Math.abs(sHi1 - sLo1 - panSpanBefore)).toBeLessThanOrEqual(5)

    // Shift + drag right-to-left pans window back right.
    await page.keyboard.down('Shift')
    await page.mouse.move(pRight.x, pRight.y)
    await page.mouse.down({ button: 'left' })
    await page.mouse.move(pLeft.x, pLeft.y, { steps: 6 })
    await page.mouse.up({ button: 'left' })
    await page.keyboard.up('Shift')

    const [sLo2, sHi2] = parseZoomWindow((await zoomWindow.textContent())!)
    expect(sLo2).toBeGreaterThan(sLo1 + 50)
    expect(Math.abs(sHi2 - sLo2 - panSpanBefore)).toBeLessThanOrEqual(5)

    // Middle-button drag pans left and right without shrinking span width.
    await page.mouse.move(pLeft.x, pLeft.y)
    await page.mouse.down({ button: 'middle' })
    await page.mouse.move(pRight.x, pRight.y, { steps: 6 })
    await page.mouse.up({ button: 'middle' })

    const [mLo1, mHi1] = parseZoomWindow((await zoomWindow.textContent())!)
    expect(mLo1).toBeLessThan(sLo2 - 50)
    expect(Math.abs(mHi1 - mLo1 - panSpanBefore)).toBeLessThanOrEqual(5)

    await page.mouse.move(pRight.x, pRight.y)
    await page.mouse.down({ button: 'middle' })
    await page.mouse.move(pLeft.x, pLeft.y, { steps: 6 })
    await page.mouse.up({ button: 'middle' })

    const [mLo2, mHi2] = parseZoomWindow((await zoomWindow.textContent())!)
    expect(mLo2).toBeGreaterThan(mLo1 + 50)
    expect(Math.abs(mHi2 - mLo2 - panSpanBefore)).toBeLessThanOrEqual(5)

    // Double-click on plot background resets zoom.
    const dblPt = await plotCoords(svg, 0.5, 0.14)
    await page.mouse.dblclick(dblPt.x, dblPt.y)
    await expect(zoomWindow).toHaveCount(0)
    await expect(zoomOutBtn).toBeDisabled()

    // Reset button resets zoom.
    await zoomInBtn.click()
    await expect(zoomWindow).toBeVisible()
    await zoomReset.click()
    await expect(zoomWindow).toHaveCount(0)
    await expect(zoomOutBtn).toBeDisabled()

    // Changing X-axis mode resets zoom.
    await zoomInBtn.click()
    await expect(zoomWindow).toBeVisible()
    await page.getByTestId('training-loss-xaxis').getByRole('button', { name: 'Samples' }).click()
    await expect(zoomWindow).toHaveCount(0)
    await expect(zoomOutBtn).toBeDisabled()
    await page.getByTestId('training-loss-xaxis').getByRole('button', { name: 'Steps' }).click()

    // Inline checkpoint dot click updates Step A & active halo without starting a zoom brush.
    await svg.getByTestId('training-loss-ck-A-1000').click()
    await expect(cmp.getByLabel('Step A')).toHaveValue('1000')
    await expect(svg.getByTestId('training-loss-active-halo-A')).toBeVisible()
    await expect(svg.getByTestId('training-chart-brush')).toHaveCount(0)
    await expect(zoomWindow).toHaveCount(0)

    // Inside expanded modal: Escape while actively brushing cancels brush WITHOUT closing modal.
    await page.getByTestId('training-chart-expand-btn').click()
    const modal = page.getByTestId('training-chart-expand-modal')
    await expect(modal).toBeVisible()
    await modal.getByTestId('training-loss-zoom-in').click()
    const modalZoomWindow = modal.getByTestId('training-loss-zoom-window')
    await expect(modalZoomWindow).toBeVisible()
    const windowBeforeEsc = (await modalZoomWindow.textContent())!.trim()

    const modalSvg = modal.locator('svg.training-loss-svg')
    const bStart = await plotCoords(modalSvg, 0.25, 0.14)
    const bEnd = await plotCoords(modalSvg, 0.72, 0.14)
    await page.mouse.move(bStart.x, bStart.y)
    await page.mouse.down({ button: 'left' })
    await page.mouse.move(bEnd.x, bEnd.y, { steps: 5 })
    await expect(modalSvg.getByTestId('training-chart-brush')).toBeVisible()

    await page.keyboard.press('Escape')
    await page.mouse.up({ button: 'left' })
    await expect(modalSvg.getByTestId('training-chart-brush')).toHaveCount(0)
    await expect(modal).toBeVisible()
    await expect(modalZoomWindow).toHaveText(windowBeforeEsc)

    // Clicking a checkpoint dot while zoomed & expanded updates active halo & Step A without brushing.
    const dotA1500 = modalSvg.getByTestId('training-loss-ck-A-1500')
    await expect(dotA1500).toBeVisible()
    await dotA1500.click()
    await expect(dotA1500).toHaveAttribute('aria-pressed', 'true')
    await expect(modalSvg.getByTestId('training-loss-active-halo-A')).toBeVisible()
    await expect(modalSvg.getByTestId('training-chart-brush')).toHaveCount(0)
    await expect(modalZoomWindow).toHaveText(windowBeforeEsc)

    await modal.getByTestId('training-chart-modal-close').click()
    await expect(modal).toHaveCount(0)
    await expect(cmp.getByLabel('Step A')).toHaveValue('1500')
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

// 3. Wheel zoom safety: inline bare wheel ignored, inline Ctrl+wheel zooms,
//    and expanded modal bare wheel zooms in/out around cursor X.
test('Wheel zoom safety: inline bare wheel ignored, Ctrl+wheel zooms, expanded bare wheel zooms around cursor', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const fix = await seedZoomFixture(request, 'wheel')
  try {
    await page.setViewportSize({ width: 1400, height: 900 })
    await openTrainingPageWithRuns(page, fix)

    const inlineSvg = page.locator('svg.training-loss-svg')
    const zoomWindow = page.getByTestId('training-loss-zoom-window')
    const zoomOutBtn = page.getByTestId('training-loss-zoom-out')

    // Inline bare wheel must NOT zoom.
    const inlinePt = await plotCoords(inlineSvg, 0.65, 0.35)
    await page.mouse.move(inlinePt.x, inlinePt.y)
    await page.mouse.wheel(0, -180)
    await page.mouse.wheel(0, -180)
    await expect(zoomWindow).toHaveCount(0)
    await expect(zoomOutBtn).toBeDisabled()

    // Inline Ctrl + wheel DOES zoom (re-anchor cursor after bare wheel may have scrolled page).
    const inlineCtrlPt = await plotCoords(inlineSvg, 0.65, 0.35)
    await page.mouse.move(inlineCtrlPt.x, inlineCtrlPt.y)
    await page.keyboard.down('Control')
    await page.mouse.wheel(0, -180)
    await page.keyboard.up('Control')
    await expect(zoomWindow).toBeVisible()
    await expect(zoomOutBtn).toBeEnabled()

    // Reset before opening modal.
    await page.getByTestId('training-loss-zoom-reset').click()
    await expect(zoomWindow).toHaveCount(0)

    // Expanded modal: bare wheel zooms in around cursor X (biased toward right side at xFrac=0.82).
    await page.getByTestId('training-chart-expand-btn').click()
    const modal = page.getByTestId('training-chart-expand-modal')
    const modalSvg = modal.locator('svg.training-loss-svg')
    await expect(modalSvg).toBeVisible()

    const rightPt = await plotCoords(modalSvg, 0.82, 0.3)
    await page.mouse.move(rightPt.x, rightPt.y)
    await page.mouse.wheel(0, -180)
    await page.mouse.wheel(0, -180)

    const modalZoomWindow = modal.getByTestId('training-loss-zoom-window')
    await expect(modalZoomWindow).toBeVisible()
    const [loIn, hiIn] = parseZoomWindow((await modalZoomWindow.textContent())!)
    const fullMid = (50 + 2000) / 2
    expect((loIn + hiIn) / 2).toBeGreaterThan(fullMid + 150)
    expect(loIn).toBeGreaterThan(400)
    expect(hiIn).toBeGreaterThan(1750)

    // Bare wheel down zooms back out (widens span and returns to full view).
    await page.mouse.wheel(0, 180)
    const [loOut, hiOut] = parseZoomWindow((await modalZoomWindow.textContent())!)
    expect(hiOut - loOut).toBeGreaterThan(hiIn - loIn + 100)

    await page.mouse.wheel(0, 180)
    await page.mouse.wheel(0, 180)
    await expect(modalZoomWindow).toHaveCount(0)
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

// 4. CLIP Trajectory zoom & expand: drag-to-zoom, +/-/Reset controls, expanded modal height >= 320px,
//    and clicking a verdict checkpoint marker while zoomed.
test('CLIP Trajectory zoom & expand: brush drag, +/-/Reset, height >= 320px, and verdict marker click while zoomed', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const fix = await seedZoomFixture(request, 'clip-zoom')
  try {
    await page.setViewportSize({ width: 1400, height: 900 })
    await openTrainingPageWithRuns(page, fix)

    const cmp = page.getByTestId('training-sample-comparison')
    await page.getByTestId('training-chart-tab-clip').click()

    const clipSvg = page.getByTestId('clip-trajectory-svg')
    await expect(clipSvg).toBeVisible()
    const inlineClipBox = (await clipSvg.boundingBox())!
    const fullClipTicks = await readClipAxisTicks(clipSvg)

    const zoomInBtn = page.getByTestId('clip-trajectory-zoom-in')
    const zoomOutBtn = page.getByTestId('clip-trajectory-zoom-out')
    const zoomWindow = page.getByTestId('clip-trajectory-zoom-window')
    const zoomReset = page.getByTestId('clip-trajectory-zoom-reset')

    await expect(zoomOutBtn).toBeDisabled()
    await expect(zoomWindow).toHaveCount(0)
    await expect(zoomReset).toHaveCount(0)

    // Drag-to-zoom across CLIP trajectory (padR=56 since aesthetic right axis is active; yFrac=0.84 avoids markers).
    const cStart = await plotCoords(clipSvg, 0.16, 0.84, 56)
    const cEnd = await plotCoords(clipSvg, 0.8, 0.84, 56)
    await page.mouse.move(cStart.x, cStart.y)
    await page.mouse.down({ button: 'left' })
    await page.mouse.move(cEnd.x, cEnd.y, { steps: 6 })
    await expect(clipSvg.getByTestId('training-chart-brush')).toBeVisible()
    await page.mouse.up({ button: 'left' })

    await expect(clipSvg.getByTestId('training-chart-brush')).toHaveCount(0)
    await expect(zoomWindow).toBeVisible()
    await expect(zoomReset).toBeVisible()
    await expect(zoomOutBtn).toBeEnabled()

    const zoomedClipTicks = await readClipAxisTicks(clipSvg)
    expect(zoomedClipTicks.xTicks[0]).toBeGreaterThan(fullClipTicks.xTicks[0] + 50)
    expect(zoomedClipTicks.xTicks[zoomedClipTicks.xTicks.length - 1]).toBeLessThan(
      fullClipTicks.xTicks[fullClipTicks.xTicks.length - 1] - 50,
    )

    // Click verdict checkpoint marker @1000 (sweet_spot) while zoomed -> jumps Step A without brushing.
    const zoomBeforeDot = (await zoomWindow.textContent())!.trim()
    const marker1000 = clipSvg.getByTestId('clip-ck-A-1000')
    await expect(marker1000).toBeVisible()
    await expect(marker1000).toHaveAttribute('data-verdict', 'sweet_spot')
    await marker1000.click()
    await expect(cmp.getByLabel('Step A')).toHaveValue('1000')
    await expect(clipSvg.getByTestId('clip-active-halo-A')).toBeVisible()
    await expect(zoomWindow).toHaveText(zoomBeforeDot)

    // + / - / Reset buttons.
    const [cLo0, cHi0] = parseZoomWindow(zoomBeforeDot)
    await zoomInBtn.click()
    const [cLo1, cHi1] = parseZoomWindow((await zoomWindow.textContent())!)
    expect(cHi1 - cLo1).toBeLessThan(cHi0 - cLo0 - 50)

    await zoomOutBtn.click()
    const [cLo2, cHi2] = parseZoomWindow((await zoomWindow.textContent())!)
    expect(cHi2 - cLo2).toBeGreaterThan(cHi1 - cLo1 + 40)

    await zoomReset.click()
    await expect(zoomWindow).toHaveCount(0)
    await expect(zoomOutBtn).toBeDisabled()

    // Expand modal on CLIP tab: height >= 320px, zoom in, click verdict marker @1500 while zoomed & expanded.
    await page.getByTestId('training-chart-expand-btn').click()
    const modal = page.getByTestId('training-chart-expand-modal')
    await expect(modal).toBeVisible()
    const modalClipSvg = modal.getByTestId('clip-trajectory-svg')
    await expect(modalClipSvg).toBeVisible()
    await expect
      .poll(async () => (await modalClipSvg.boundingBox())?.height ?? 0)
      .toBeGreaterThanOrEqual(320)
    const modalClipBox = (await modalClipSvg.boundingBox())!
    expect(modalClipBox.height).toBeGreaterThan(inlineClipBox.height + 100)

    await modal.getByTestId('clip-trajectory-zoom-in').click()
    const modalClipWindow = modal.getByTestId('clip-trajectory-zoom-window')
    await expect(modalClipWindow).toBeVisible()
    const modalZoomText = (await modalClipWindow.textContent())!.trim()

    const marker1500 = modalClipSvg.getByTestId('clip-ck-A-1500')
    await expect(marker1500).toHaveAttribute('data-verdict', 'overcooked')
    await marker1500.click()
    await expect(marker1500).toHaveAttribute('aria-pressed', 'true')
    await expect(modalClipSvg.getByTestId('clip-active-halo-A')).toBeVisible()
    await expect(modalClipWindow).toHaveText(modalZoomText)

    await modal.getByTestId('training-chart-modal-close').click()
    await expect(modal).toHaveCount(0)
    await expect(cmp.getByLabel('Step A')).toHaveValue('1500')
    await expect(page.getByTestId('clip-trajectory-zoom-window')).toHaveText(modalZoomText)
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

// 5. Visual & theme parity: Dark theme, Studio Grey Light theme, and narrow split-pane viewport
//    with zero horizontal overflow and readable controls.
test('Visual & theme parity: Dark, Studio Grey Light, and narrow split-pane have zero overflow', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const fix = await seedZoomFixture(request, 'theme')
  const consoleErrors: string[] = []
  const pageErrors: string[] = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (err) => pageErrors.push(err.message))

  try {
    const assertNoOverflow = async (checkModal = false) => {
      const m = await page.evaluate((withModal) => {
        const pageEl = document.querySelector<HTMLElement>('[data-testid="training-page"]')
        const modalEl = withModal
          ? document.querySelector<HTMLElement>('[data-testid="training-chart-expand-modal"]')
          : null
        return {
          docScrollW: document.documentElement.scrollWidth,
          docClientW: document.documentElement.clientWidth,
          pageScrollW: pageEl ? pageEl.scrollWidth : 0,
          pageClientW: pageEl ? pageEl.clientWidth : 0,
          modalScrollW: modalEl ? modalEl.scrollWidth : 0,
          modalClientW: modalEl ? modalEl.clientWidth : 0,
        }
      }, checkModal)
      expect(m.docScrollW).toBeLessThanOrEqual(m.docClientW + 1)
      expect(m.pageScrollW).toBeLessThanOrEqual(m.pageClientW + 1)
      if (checkModal) {
        expect(m.modalScrollW).toBeLessThanOrEqual(m.modalClientW + 1)
      }
    }

    const assertZoomControlsReadable = async (scope: Page | Locator, prefix: string) => {
      for (const suffix of ['zoom-in', 'zoom-out', 'zoom-window', 'zoom-reset']) {
        const el = scope.getByTestId(`${prefix}-${suffix}`)
        await expect(el).toBeVisible()
        const box = (await el.boundingBox())!
        expect(box.width).toBeGreaterThanOrEqual(22)
        expect(box.height).toBeGreaterThanOrEqual(20)
      }
    }

    // Dark theme at desktop viewport.
    await page.setViewportSize({ width: 1400, height: 900 })
    await openTrainingPageWithRuns(page, fix)
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    const darkBg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)

    await page.getByTestId('training-loss-zoom-in').click()
    await assertZoomControlsReadable(page, 'training-loss')
    await expect(page.getByTestId('training-chart-expand-btn')).toBeVisible()
    await assertNoOverflow()

    // Open expanded modal in Dark theme on both Loss and CLIP tabs.
    await page.getByTestId('training-chart-expand-btn').click()
    const modal = page.getByTestId('training-chart-expand-modal')
    await expect(modal).toBeVisible()
    await assertZoomControlsReadable(modal, 'training-loss')
    await assertNoOverflow(true)
    await modal.getByTestId('training-chart-tab-clip').click()
    await modal.getByTestId('clip-trajectory-zoom-in').click()
    await assertZoomControlsReadable(modal, 'clip-trajectory')
    await assertNoOverflow(true)
    await modal.getByTestId('training-chart-modal-close').click()
    await expect(modal).toHaveCount(0)

    // Studio Grey Light theme.
    await page.evaluate(() => localStorage.setItem('crucible-theme', 'light'))
    await page.reload()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
    const lightBg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)
    expect(lightBg).not.toBe(darkBg)

    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.getByLabel('Run A').selectOption(fix.runA.id)
    await cmp.getByLabel('Run B').selectOption(fix.runB.id)
    await page.getByTestId('training-loss-zoom-in').click()
    await assertZoomControlsReadable(page, 'training-loss')
    await assertNoOverflow()

    await page.getByTestId('training-chart-expand-btn').click()
    await expect(modal).toBeVisible()
    await assertZoomControlsReadable(modal, 'training-loss')
    await assertNoOverflow(true)
    await modal.getByTestId('training-chart-tab-clip').click()
    await modal.getByTestId('clip-trajectory-zoom-in').click()
    await assertZoomControlsReadable(modal, 'clip-trajectory')
    await assertNoOverflow(true)
    await modal.getByTestId('training-chart-modal-close').click()
    await expect(modal).toHaveCount(0)

    // Narrow split-pane viewport (< 680px pane width).
    await page.setViewportSize({ width: 1200, height: 900 })
    await page.getByTitle('Enter split view').click()
    await page.getByTitle('Split horizontal (side by side)').click()
    const leftPane = page.getByTestId('pane-leaf').nth(0)
    const paneBox = (await leftPane.boundingBox())!
    expect(paneBox.width).toBeLessThan(680)

    await leftPane.getByTestId('training-chart-tab-loss').click()
    await leftPane.getByTestId('training-loss-zoom-in').click()
    await assertZoomControlsReadable(leftPane, 'training-loss')
    await expect(leftPane.getByTestId('training-chart-expand-btn')).toBeVisible()
    await assertNoOverflow()

    await leftPane.getByTestId('training-chart-tab-clip').click()
    await leftPane.getByTestId('clip-trajectory-zoom-in').click()
    await assertZoomControlsReadable(leftPane, 'clip-trajectory')
    await assertNoOverflow()

    expect(consoleErrors, `console errors: ${consoleErrors.join('\n')}`).toEqual([])
    expect(pageErrors, `page errors: ${pageErrors.join('\n')}`).toEqual([])
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

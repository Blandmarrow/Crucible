import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import type { TrainingCheckpoint, TrainingLossPoint, TrainingRunSummary } from '../src/types/training'
import { formatXAxisValue } from '../src/utils/trainingChartAxis'
import { formatLr } from '../src/utils/trainingChartMath'
import {
  brushToZoomRange,
  buildNiceTicks,
  clampZoomRange,
  formatZoomWindow,
  panZoomRange,
  zoomRangeAround,
} from '../src/utils/trainingChartZoom'
import { buildPlottedLossChart, type LossChartSeriesInput } from '../src/utils/trainingLossPlotData'
import { computeClipZoomedYBounds } from '../src/utils/trainingTrajectoryPlotData'
import { DEFAULT_ENABLED_CLIP_CURVES, type TrajectorySeries } from '../src/utils/trainingTrajectoryMath'
import { createDatasetViaApi, findPython, solidPng } from './helpers'

interface LossRow {
  step: number
  loss: number
  lr: number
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
  return Array.from({ length: 40 }, (_, i) => {
    const step = (i + 1) * 50
    let loss =
      step <= 700
        ? 0.92 - ((step - 50) / 650) * 0.56
        : 0.34 - ((step - 700) / 1300) * 0.18
    if (step === 150) loss = 1.42
    return { step, loss: Number((loss + offset).toFixed(4)), lr: 0.0001 }
  })
}

function writeAiToolkitRun(runDir: string, runName: string, checkpoints: number[], rows: LossRow[]): void {
  const samplesDir = path.join(runDir, 'samples')
  fs.mkdirSync(samplesDir, { recursive: true })
  const yaml = [
    'job: extension',
    'config:',
    `  name: ${JSON.stringify(runName)}`,
    '  process:',
    '    - type: sd_trainer',
    '      network: { type: lora, linear: 16, linear_alpha: 16 }',
    '      datasets: [{ folder_path: "/nonexistent/placeholder", resolution: [1024] }]',
    `      train: { batch_size: 1, steps: ${Math.max(...checkpoints)}, lr: 0.0001, optimizer: adamw8bit }`,
    '      model: { name_or_path: "black-forest-labs/FLUX.1-dev", arch: flux }',
    '      sample: { seed: 42, prompts: ["editorial portrait", "ceramic vessel"] }',
    '',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), yaml, 'utf-8')
  createLossDb(path.join(runDir, 'loss_log.db'), rows)
  for (let i = 0; i < checkpoints.length; i += 1) {
    const padded = String(checkpoints[i]).padStart(9, '0')
    fs.writeFileSync(path.join(runDir, `${runName}_${padded}.safetensors`), Buffer.alloc(16))
    fs.writeFileSync(path.join(samplesDir, `1700000000000__${padded}_0.png`), solidPng(70 + i * 35, 130, 195))
    fs.writeFileSync(path.join(samplesDir, `1700000000000__${padded}_1.png`), solidPng(195, 110 + i * 30, 75))
  }
}

const CLIP_METRICS_A: Record<number, Record<string, number>> = {
  500: { clip_style_mean: 0.61, clip_nn_mean: 0.69, clip_nn_max: 0.76, clip_inter_prompt_sim: 0.42, clip_step0_delta: 0.14, clip_step_delta: 0.14, laion_aesthetic_mean: 5.45, v2_5_aesthetic_mean: 6.1 },
  1000: { clip_style_mean: 0.74, clip_nn_mean: 0.76, clip_nn_max: 0.84, clip_inter_prompt_sim: 0.49, clip_step0_delta: 0.25, clip_step_delta: 0.11, laion_aesthetic_mean: 6.05, v2_5_aesthetic_mean: 7.05 },
  1500: { clip_style_mean: 0.79, clip_nn_mean: 0.84, clip_nn_max: 0.91, clip_inter_prompt_sim: 0.62, clip_step0_delta: 0.34, clip_step_delta: 0.09, laion_aesthetic_mean: 5.88, v2_5_aesthetic_mean: 6.78 },
  2000: { clip_style_mean: 0.77, clip_nn_mean: 0.88, clip_nn_max: 0.95, clip_inter_prompt_sim: 0.73, clip_step0_delta: 0.41, clip_step_delta: 0.08, laion_aesthetic_mean: 5.32, v2_5_aesthetic_mean: 6.05 },
}

const CLIP_METRICS_B: Record<number, Record<string, number>> = {
  500: { clip_style_mean: 0.57, clip_nn_mean: 0.64, clip_nn_max: 0.71, clip_inter_prompt_sim: 0.39, clip_step0_delta: 0.12, clip_step_delta: 0.12, laion_aesthetic_mean: 5.2, v2_5_aesthetic_mean: 5.85 },
  1000: { clip_style_mean: 0.69, clip_nn_mean: 0.72, clip_nn_max: 0.79, clip_inter_prompt_sim: 0.45, clip_step0_delta: 0.21, clip_step_delta: 0.09, laion_aesthetic_mean: 5.8, v2_5_aesthetic_mean: 6.5 },
  2000: { clip_style_mean: 0.75, clip_nn_mean: 0.81, clip_nn_max: 0.86, clip_inter_prompt_sim: 0.58, clip_step0_delta: 0.33, clip_step_delta: 0.12, laion_aesthetic_mean: 5.6, v2_5_aesthetic_mean: 6.35 },
}

async function seedFixture(request: APIRequestContext, tag: string) {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-zfix-${tag}-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), `crucible-e2e-zfix-${tag}-`))
  const dirA = path.join(tmpRoot, 'run-a')
  const dirB = path.join(tmpRoot, 'run-b')
  writeAiToolkitRun(dirA, `zfix-${tag}-a`, [500, 1000, 1500, 2000], buildSlopedLossRows(0))
  writeAiToolkitRun(dirB, `zfix-${tag}-b`, [500, 1000, 2000], buildSlopedLossRows(0.2))

  const resB = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: { trainer: 'aitoolkit', source_dir: dirB, name: `zfix-${tag}-b` },
  })
  expect(resB.status(), await resB.text()).toBe(201)
  const runB = (await resB.json()) as { id: string }

  const resA = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: { trainer: 'aitoolkit', source_dir: dirA, name: `zfix-${tag}-a` },
  })
  expect(resA.status(), await resA.text()).toBe(201)
  const runA = (await resA.json()) as { id: string }

  return { ds, runA, runB, tmpRoot }
}

async function installClipOverlays(page: Page, runAId: string, runBId: string) {
  const map: Record<string, Record<number, Record<string, number>>> = {
    [runAId]: CLIP_METRICS_A,
    [runBId]: CLIP_METRICS_B,
  }
  await page.route('**/api/v1/training-runs/*', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue()
      return
    }
    const id = route.request().url().match(/\/training-runs\/([^/?]+)/)?.[1]
    const metrics = id ? map[id] : undefined
    if (!metrics) {
      await route.continue()
      return
    }
    const resp = await route.fetch()
    const detail = (await resp.json()) as { checkpoints?: Array<Record<string, unknown>> }
    const checkpoints = (detail.checkpoints ?? []).map((ck) => ({
      ...ck,
      metrics_json: {
        ...((ck.metrics_json as Record<string, unknown> | null) ?? {}),
        ...(metrics[Number(ck.step)] ?? {}),
      },
    }))
    await route.fulfill({ response: resp, json: { ...detail, checkpoints } })
  })
}

async function plotCoords(svg: Locator, xFrac: number, yFrac: number) {
  const box = (await svg.boundingBox())!
  const padL = 48
  const padR = 56
  return {
    x: box.x + padL + (box.width - padL - padR) * xFrac,
    y: box.y + 12 + (box.height - 38) * yFrac,
  }
}

function parseWindowSpan(text: string): number {
  const [lo, hi] = text.split('–').map((s) => Number(s.replace(/[^0-9.-]/g, '')))
  return hi - lo
}

// ── Pure-TS unit checks (Findings 1, 5, 7, 8, 9 & zoom math invariants) ──────

test.describe('Training chart zoom & Y-refit pure math regressions', () => {
  const xMeta = {
    samplesPerStep: null,
    datasetImageCount: null,
    imagesPerEpoch: null,
    multiDataset: false,
    hasLoggedEpochs: false,
    epochSource: 'none' as const,
    epochKnots: [],
  }
  const makeSeries = (pts: TrainingLossPoint[]): LossChartSeriesInput[] => [
    {
      slot: 'A',
      run: { name: 'r' } as TrainingRunSummary,
      points: pts,
      summary: null,
      checkpoints: [],
      hyperparams: {},
      datasetSummary: {},
      xMeta,
    },
  ]

  test('Finding 1: zoomed Y bounds hold smoothed EMA line across decays, narrow windows, and Clip spikes', () => {
    // D1a: steep decay, EMA 0.95, window 400-500.
    const decay: TrainingLossPoint[] = Array.from({ length: 300 }, (_, i) => ({
      step: (i + 1) * 10,
      loss: 0.08 + 0.5 * Math.exp(-((i + 1) * 10) / 800),
    }))
    for (const smoothing of ['ema60', 'ema85', 'ema95'] as const) {
      const res = buildPlottedLossChart({
        series: makeSeries(decay),
        smoothing,
        xAxisMode: 'steps',
        secondaryOn: false,
        secondaryKey: null,
        clipSpikes: false,
        stdBandActive: false,
        stepA: null,
        stepB: null,
        xRange: { min: 400, max: 500 },
      })
      const inView = res.plottedSeries[0].points.filter((p) => p.x >= 400 && p.x <= 500)
      for (const p of inView) {
        expect(p.smoothedLoss).toBeGreaterThanOrEqual(res.bounds.minLoss)
        expect(p.smoothedLoss).toBeLessThanOrEqual(res.bounds.maxLoss)
      }
    }

    // D1c: Clip spikes on, window holding only 3 spike points keeps smoothed line in bounds and clipped=true.
    const spikePts: TrainingLossPoint[] = Array.from({ length: 100 }, (_, i) => ({
      step: (i + 1) * 100,
      loss: 0.1 + ((i + 1) % 10) * 0.002,
    }))
    spikePts[96].loss = 0.5
    spikePts[97].loss = 0.51
    spikePts[98].loss = 0.52
    const spikeRes = buildPlottedLossChart({
      series: makeSeries(spikePts),
      smoothing: 'ema85',
      xAxisMode: 'steps',
      secondaryOn: false,
      secondaryKey: null,
      clipSpikes: true,
      stdBandActive: false,
      stepA: null,
      stepB: null,
      xRange: { min: 9700, max: 9900 },
    })
    expect(spikeRes.bounds.clipped).toBe(true)
    const spikeInView = spikeRes.plottedSeries[0].points.filter((p) => p.x >= 9700 && p.x <= 9900)
    for (const p of spikeInView) {
      expect(p.smoothedLoss).toBeGreaterThanOrEqual(spikeRes.bounds.minLoss)
      expect(p.smoothedLoss).toBeLessThanOrEqual(spikeRes.bounds.maxLoss)
    }
  })

  test('Finding 8: sparse val_loss on shared left axis interpolates at window edges instead of falling back to full run', () => {
    const valByStep: Record<number, number> = { 500: 1.0, 1000: 0.5, 1500: 0.3, 2000: 0.25 }
    const pts: TrainingLossPoint[] = Array.from({ length: 40 }, (_, i) => {
      const step = (i + 1) * 50
      const pt: TrainingLossPoint = { step, loss: 0.16 + 0.2 * Math.exp(-step / 500) }
      if (valByStep[step] != null) pt.val_loss = valByStep[step]
      return pt
    })
    const res = buildPlottedLossChart({
      series: makeSeries(pts),
      smoothing: 'raw',
      xAxisMode: 'steps',
      secondaryOn: true,
      secondaryKey: 'val_loss',
      clipSpikes: false,
      stdBandActive: false,
      stepA: null,
      stepB: null,
      xRange: { min: 1550, max: 1950 },
    })
    expect(res.secondaryOnRightAxis).toBe(false)
    expect(res.bounds.maxLoss).toBeLessThan(0.35)
    expect(res.bounds.maxLoss).toBeGreaterThan(0.29)
  })

  test('Finding 7: CLIP zoomed Y bounds include segment edge crossings and respect Sync-cleared gaps', () => {
    const mkPt = (step: number, style: number | null) => ({
      checkpoint: { id: `ck-${step}`, step } as TrainingCheckpoint,
      step,
      clip_nn_mean: null,
      clip_nn_max: null,
      clip_style_mean: style,
      clip_memorization_gap: null,
      clip_step0_delta: null,
      clip_step_delta: null,
      clip_inter_prompt_sim: null,
      laion_aesthetic_mean: null,
      laion_aesthetic_min: null,
      v2_5_aesthetic_mean: null,
      v2_5_aesthetic_min: null,
    })
    const series: TrajectorySeries[] = [
      {
        slot: 'A',
        run: { name: 'r' } as TrainingRunSummary,
        datasetSummary: {},
        threshold: 0.92,
        points: [mkPt(500, 0.61), mkPt(1000, 0.74), mkPt(1500, 0.79), mkPt(2000, 0.77)],
        sampledSteps: [500, 1000, 1500, 2000],
      },
    ]
    const onlyStyle = { ...DEFAULT_ENABLED_CLIP_CURVES, max_nn: false, mode_collapse: false, step0_delta: false, step_delta: false, aesthetic: false }
    const { leftBounds } = computeClipZoomedYBounds({
      visibleSeries: series,
      activeRange: { min: 605, max: 1100 },
      xBounds: { minStep: 605, maxStep: 1100 },
      enabledCurves: onlyStyle,
      aestheticActive: false,
      activeScorer: null,
      thresholds: [],
      baselines: [],
    })
    // Curve value at step 605 is 0.61 + (105/500)*(0.74-0.61) = 0.6373; at 1100 is 0.75.
    expect(leftBounds.min).toBeLessThanOrEqual(0.6373)
    expect(leftBounds.max).toBeGreaterThanOrEqual(0.75)
  })

  test('Findings 5 & 9: 1-2-5 round ticks and step-aware formatting prevent uneven labels and deep-zoom duplicates', () => {
    // Wide un-zoomed runs produce round ticks (never 333 / 667).
    expect(buildNiceTicks(0, 2000, 7, { integerOnly: true }).ticks).toEqual([0, 500, 1000, 1500, 2000])
    expect(buildNiceTicks(0, 1000, 7, { integerOnly: true }).ticks).toEqual([0, 200, 400, 600, 800, 1000])
    expect(buildNiceTicks(0, 5000, 7, { integerOnly: true }).ticks).toEqual([0, 1000, 2000, 3000, 4000, 5000])

    // Deep-zoom epochs, samples, and LR never repeat labels.
    const checkUnique = (labels: string[]) => expect(new Set(labels).size).toBe(labels.length)
    const ep1 = buildNiceTicks(150, 152, 5)
    checkUnique(ep1.ticks.map((v) => formatXAxisValue(v, 'epochs', ep1.step)))
    const ep2 = buildNiceTicks(15, 15.2, 5)
    checkUnique(ep2.ticks.map((v) => formatXAxisValue(v, 'epochs', ep2.step)))
    const s1 = buildNiceTicks(15_000, 15_200, 5)
    checkUnique(s1.ticks.map((v) => formatXAxisValue(v, 'samples', s1.step)))
    const s2 = buildNiceTicks(1_200_000, 1_400_000, 7)
    checkUnique(s2.ticks.map((v) => formatXAxisValue(v, 'samples', s2.step)))
    const lr = buildNiceTicks(9.91e-5, 9.93e-5, 4)
    checkUnique(lr.ticks.map((v) => formatLr(v, lr.step) ?? ''))

    // Deep-zoom window badges preserve distinguishing decimals.
    expect(formatZoomWindow({ min: 15_000, max: 15_040 }, 'samples')).not.toBe('15k–15k')
  })

  test('trainingChartZoom window helpers satisfy clamp, zoom, pan, and brush invariants', () => {
    expect(clampZoomRange({ min: 0, max: 1995 }, 0, 2000)).toBeNull()
    const minClamped = clampZoomRange({ min: 500, max: 502 }, 0, 2000)
    expect(minClamped).not.toBeNull()
    expect(minClamped!.max - minClamped!.min).toBeCloseTo(20, 6)

    const zoomed = zoomRangeAround(null, 0, 2000, 1000, 0.5)
    expect(zoomed).toEqual({ min: 500, max: 1500 })
    const panned = panZoomRange(zoomed, 0, 2000, 800)
    expect(panned).toEqual({ min: 1000, max: 2000 })
    expect(brushToZoomRange(1200, 400, 0, 2000)).toEqual({ min: 400, max: 1200 })
  })
})

// ── Browser E2E regression tests (Findings 1–6, 10–13, Decisions B & C) ─────

test('Findings 1, 2, 5: smoothed zoomed curves stay visible, wide X ticks are round, and small wheel deltas zoom gently', async ({
  page,
  request,
}) => {
  const fix = await seedFixture(request, 'curves-wheel-ticks')
  try {
    await page.setViewportSize({ width: 1400, height: 900 })
    await page.goto(`/datasets/${fix.ds.id}/training`)
    const svg = page.locator('svg.training-loss-svg')
    await expect(svg).toBeVisible()

    // Finding 5: un-zoomed wide chart (>= 900px) uses round 1-2-5 X labels.
    const xLabels = await svg.locator('text[text-anchor="middle"]').allTextContents()
    expect(xLabels).toEqual(['0', '500', '1000', '1500', '2000'])

    // Finding 1: default EMA 0.85 zoomed to 300-420 keeps both bold curves inside clipPath and draws 2 hover dots.
    await svg.scrollIntoViewIfNeeded()
    const a = await plotCoords(svg, 300 / 2000, 0.5)
    const b = await plotCoords(svg, 420 / 2000, 0.5)
    await page.mouse.move(a.x, a.y)
    await page.mouse.down()
    await page.mouse.move(b.x, b.y, { steps: 6 })
    await page.mouse.up()
    await expect(page.getByTestId('training-loss-zoom-window')).toBeVisible()

    const mid = await plotCoords(svg, 0.5, 0.5)
    await page.mouse.move(mid.x, mid.y, { steps: 3 })
    await expect(svg.locator('circle[r="4.5"]')).toHaveCount(2)
    await page.getByTestId('training-loss-zoom-reset').click()

    // Finding 2: small-delta Ctrl+wheel (pinch) and expanded bare wheel (trackpad) zoom gently (>50% span left).
    const center = await plotCoords(svg, 0.5, 0.5)
    await page.mouse.move(center.x, center.y)
    await page.keyboard.down('Control')
    for (let i = 0; i < 10; i += 1) await page.mouse.wheel(0, -2)
    await page.keyboard.up('Control')
    const pinchText = (await page.getByTestId('training-loss-zoom-window').textContent())!.trim()
    expect(parseWindowSpan(pinchText)).toBeGreaterThan(1000)
    await page.getByTestId('training-loss-zoom-reset').click()

    await page.getByTestId('training-chart-expand-btn').click()
    const modal = page.getByTestId('training-chart-expand-modal')
    const msvg = modal.locator('svg.training-loss-svg')
    await expect(msvg).toBeVisible()
    const mCenter = await plotCoords(msvg, 0.5, 0.5)
    await page.mouse.move(mCenter.x, mCenter.y)
    for (let i = 0; i < 15; i += 1) await page.mouse.wheel(0, -3)
    const swipeText = (await modal.getByTestId('training-loss-zoom-window').textContent())!.trim()
    expect(parseWindowSpan(swipeText)).toBeGreaterThan(1000)
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

test('Findings 3, 4, 10, 13: no phantom brush, backdrop drag keeps modal open, zoomed Shift-click hits dots, wheel ignored during pan', async ({
  page,
  request,
}) => {
  const fix = await seedFixture(request, 'gestures')
  try {
    await installClipOverlays(page, fix.runA.id, fix.runB.id)
    await page.setViewportSize({ width: 1400, height: 900 })
    await page.goto(`/datasets/${fix.ds.id}/training`)
    const svg = page.locator('svg.training-loss-svg')
    await expect(svg).toBeVisible()

    // Finding 3: press inside plot, drag vertically off SVG, release, return -> zero brush.
    const start = await plotCoords(svg, 0.5, 0.5)
    const box = (await svg.boundingBox())!
    await page.mouse.move(start.x, start.y)
    await page.mouse.down()
    await page.mouse.move(start.x + 2, box.y - 30, { steps: 4 })
    await page.mouse.up()
    await page.mouse.move(start.x + 120, start.y, { steps: 4 })
    await expect(svg.getByTestId('training-chart-brush')).toHaveCount(0)
    await page.mouse.click(start.x + 120, start.y)
    await expect(svg.getByTestId('training-chart-brush')).toHaveCount(0)

    // Finding 10: Shift-click on checkpoint marker while zoomed still activates it.
    await page.getByTestId('training-loss-zoom-in').click()
    await expect(page.getByTestId('training-loss-zoom-window')).toBeVisible()
    const dotA1000 = svg.getByTestId('training-loss-ck-A-1000')
    await expect(dotA1000).toBeVisible()
    await dotA1000.click({ modifiers: ['Shift'] })
    await expect(dotA1000).toHaveAttribute('aria-pressed', 'true')

    // Finding 13: wheel during an active Shift-pan is ignored (window stays monotonic across pan moves).
    const panStart = await plotCoords(svg, 0.5, 0.5)
    await page.mouse.move(panStart.x, panStart.y)
    await page.keyboard.down('Shift')
    await page.mouse.down()
    await page.mouse.move(panStart.x + 20, panStart.y, { steps: 3 })
    const beforeWheel = (await page.getByTestId('training-loss-zoom-window').textContent())!.trim()
    await page.keyboard.down('Control')
    await page.mouse.wheel(0, -180)
    await page.keyboard.up('Control')
    expect((await page.getByTestId('training-loss-zoom-window').textContent())!.trim()).toBe(beforeWheel)
    await page.mouse.up()
    await page.keyboard.up('Shift')
    await page.getByTestId('training-loss-zoom-reset').click()

    // Finding 4: all three drag-out-to-backdrop paths keep expanded modal open.
    await page.getByTestId('training-chart-expand-btn').click()
    const modal = page.getByTestId('training-chart-expand-modal')
    const msvg = modal.locator('svg.training-loss-svg')
    await expect(msvg).toBeVisible()

    // (a) Vertical drag to backdrop.
    const mPt = await plotCoords(msvg, 0.4, 0.5)
    await page.mouse.move(mPt.x, mPt.y)
    await page.mouse.down()
    await page.mouse.move(5, 5, { steps: 4 })
    await page.mouse.up()
    await expect(modal).toBeVisible()

    // (b) Shift-drag while unzoomed released on backdrop.
    await page.mouse.move(mPt.x, mPt.y)
    await page.keyboard.down('Shift')
    await page.mouse.down()
    await page.mouse.move(5, 5, { steps: 4 })
    await page.mouse.up()
    await page.keyboard.up('Shift')
    await expect(modal).toBeVisible()

    // (c) Active brush cancelled with Escape, then released on backdrop.
    const b1 = await plotCoords(msvg, 0.35, 0.5)
    const b2 = await plotCoords(msvg, 0.15, 0.5)
    await page.mouse.move(b1.x, b1.y)
    await page.mouse.down()
    await page.mouse.move(b2.x, b2.y, { steps: 5 })
    await expect(msvg.getByTestId('training-chart-brush')).toHaveCount(1)
    await page.keyboard.press('Escape')
    await expect(msvg.getByTestId('training-chart-brush')).toHaveCount(0)
    await expect(modal).toBeVisible()
    await page.mouse.move(3, b2.y, { steps: 4 })
    await page.mouse.up()
    await expect(modal).toBeVisible()
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

test('Findings 6, 11, 12: 0px hover shift inline & expanded, Escape clears hover, short window scrolls, dataset switch closes modal', async ({
  page,
  request,
}) => {
  const fix = await seedFixture(request, 'layout-reset')
  const ds2 = await createDatasetViaApi(request, `e2e-zfix-ds2-${Date.now()}`)
  try {
    await installClipOverlays(page, fix.runA.id, fix.runB.id)
    await page.setViewportSize({ width: 1150, height: 900 })
    await page.goto(`/datasets/${fix.ds.id}/training`)
    const svg = page.locator('svg.training-loss-svg')
    await expect(svg).toBeVisible()

    // Finding 6a: inline Loss chart at 1150px does not move on hover.
    await svg.scrollIntoViewIfNeeded()
    const before = (await svg.boundingBox())!
    await page.mouse.move(before.x + before.width * 0.5, before.y + before.height * 0.5, { steps: 3 })
    const during = (await svg.boundingBox())!
    expect(Math.abs(during.y - before.y)).toBeLessThanOrEqual(0.5)

    // Finding 6c: closing expanded Loss modal with Escape while hovering clears inline hover readout.
    await page.getByTestId('training-chart-expand-btn').click()
    const modal = page.getByTestId('training-chart-expand-modal')
    const msvg = modal.locator('svg.training-loss-svg')
    await expect(msvg).toBeVisible()
    const mbox = (await msvg.boundingBox())!
    await page.mouse.move(mbox.x + mbox.width * 0.5, mbox.y + mbox.height * 0.5, { steps: 3 })
    await page.keyboard.press('Escape')
    await expect(modal).toHaveCount(0)
    await page.mouse.move(5, 5)
    await expect(page.getByTestId('training-loss-readout')).toContainText('Hover to inspect')

    // Finding 6b: expanded CLIP A vs B chart height does not shrink on hover at 1400x900.
    await page.setViewportSize({ width: 1400, height: 900 })
    await page.getByTestId('training-chart-expand-btn').click()
    await modal.getByTestId('training-chart-tab-clip').click()
    const clipSvg = modal.getByTestId('clip-trajectory-svg')
    await expect(clipSvg).toBeVisible()
    const clipBefore = (await clipSvg.boundingBox())!
    await page.mouse.move(clipBefore.x + clipBefore.width * 0.5, clipBefore.y + clipBefore.height * 0.5, { steps: 3 })
    const clipDuring = (await clipSvg.boundingBox())!
    expect(Math.abs(clipDuring.height - clipBefore.height)).toBeLessThanOrEqual(0.5)

    // Finding 11: short viewport (900x430) makes modal body scrollable and keeps SVG height intact.
    await page.setViewportSize({ width: 900, height: 430 })
    await expect(clipSvg).toBeVisible()
    const scrollInfo = await modal.getByTestId('training-chart-modal-body').evaluate((el) => ({
      overflowY: getComputedStyle(el).overflowY,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
    }))
    expect(['auto', 'scroll']).toContain(scrollInfo.overflowY)
    expect(scrollInfo.scrollHeight).toBeGreaterThan(scrollInfo.clientHeight)

    // Finding 12 (Decision F): navigating back to another dataset closes the expanded modal.
    await page.goto(`/datasets/${ds2.id}/training`)
    await page.goto(`/datasets/${fix.ds.id}/training`)
    await page.getByTestId('training-chart-expand-btn').click()
    await expect(modal).toBeVisible()
    await page.goBack()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds2.id}/training`))
    await expect(modal).toHaveCount(0)
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

test('Decision B: Auto-sync keeps running while the expanded chart dialog is open', async ({
  page,
  request,
}) => {
  const fix = await seedFixture(request, 'autosync')
  try {
    const liveDir = path.join(fix.tmpRoot, 'live')
    fs.mkdirSync(liveDir, { recursive: true })
    fs.writeFileSync(path.join(liveDir, 'sample_step0500.png'), solidPng(85, 145, 210))
    const liveRes = await request.post(`/api/v1/datasets/${fix.ds.id}/training-runs`, {
      data: {
        trainer: 'generic',
        source_dir: liveDir,
        step_regex: 'step(\\d+)',
        status: 'running',
        name: `zfix-live-${Date.now()}`,
      },
    })
    expect(liveRes.status(), await liveRes.text()).toBe(201)

    let syncCalls = 0
    await page.route('**/api/v1/training-runs/*/sync', async (route) => {
      syncCalls += 1
      await route.continue()
    })

    await page.clock.install()
    await page.goto(`/datasets/${fix.ds.id}/training`)
    await expect(page.getByTestId('training-autosync-toggle')).toBeVisible()
    await page.getByTestId('training-autosync-toggle').click()
    await expect.poll(() => syncCalls).toBeGreaterThanOrEqual(1)

    await page.getByTestId('training-chart-expand-btn').click()
    await expect(page.getByTestId('training-chart-expand-modal')).toBeVisible()
    const callsAtOpen = syncCalls
    await page.clock.runFor(130_000)
    await expect.poll(() => syncCalls).toBeGreaterThanOrEqual(callsAtOpen + 2)
  } finally {
    fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
  }
})

test.describe('Decision C: touch slide moves readout without starting a zoom brush', () => {
  test.use({ hasTouch: true })

  test('touch drag across loss chart updates readout and leaves no zoom window', async ({
    page,
    request,
  }) => {
    const fix = await seedFixture(request, 'touch')
    try {
      await page.setViewportSize({ width: 1200, height: 900 })
      await page.goto(`/datasets/${fix.ds.id}/training`)
      const svg = page.locator('svg.training-loss-svg')
      await expect(svg).toBeVisible()
      const start = await plotCoords(svg, 0.2, 0.5)
      const end = await plotCoords(svg, 0.7, 0.5)

      await svg.evaluate(
        (el, coords) => {
          el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerId: 7, pointerType: 'touch', button: 0, buttons: 1, clientX: coords.x1, clientY: coords.y }))
          el.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerId: 7, pointerType: 'touch', button: 0, buttons: 1, clientX: coords.x2, clientY: coords.y }))
        },
        { x1: start.x, x2: end.x, y: start.y },
      )
      await expect(svg.getByTestId('training-chart-brush')).toHaveCount(0)
      await expect(page.getByTestId('training-loss-readout')).toContainText('step ')

      await svg.evaluate(
        (el, coords) => {
          el.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 7, pointerType: 'touch', button: 0, buttons: 0, clientX: coords.x2, clientY: coords.y }))
        },
        { x2: end.x, y: start.y },
      )
      await expect(page.getByTestId('training-loss-zoom-window')).toHaveCount(0)
    } finally {
      fs.rmSync(fix.tmpRoot, { recursive: true, force: true })
    }
  })
})

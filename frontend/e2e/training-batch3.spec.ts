import { test, expect, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { createDatasetViaApi, findPython, solidPng } from './helpers'

function createSimpleLossDb(dbPath: string, steps: number[]): void {
  const script = `
import json, sqlite3, sys
db_path, raw = sys.argv[1], sys.argv[2]
steps = json.loads(raw)
con = sqlite3.connect(db_path)
con.execute("PRAGMA journal_mode=WAL")
con.execute("CREATE TABLE metric_keys (key TEXT PRIMARY KEY)")
con.execute("CREATE TABLE metrics (step INTEGER, key TEXT, value_real REAL)")
con.executemany("INSERT INTO metric_keys (key) VALUES (?)", [("loss/loss",), ("learning_rate",)])
for i, s in enumerate(steps):
    loss = round(0.48 - i * 0.015, 4)
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (s, "loss/loss", loss))
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (s, "learning_rate", 0.0001))
con.commit()
con.close()
`
  execFileSync(findPython(), ['-c', script, dbPath, JSON.stringify(steps)], { stdio: 'pipe' })
}

function writeBatch3AiToolkitRun(runDir: string, runName: string, checkpoints: number[]): void {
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
    '          - "batch3 editorial portrait in warm studio key light"',
    '          - "batch3 matte ceramic vessel on brushed stone"',
    '',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), yaml, 'utf-8')
  const lossSteps = Array.from({ length: 20 }, (_, i) => (i + 1) * 100)
  createSimpleLossDb(path.join(runDir, 'loss_log.db'), lossSteps)

  for (let i = 0; i < checkpoints.length; i++) {
    const step = checkpoints[i]
    const padded = String(step).padStart(9, '0')
    fs.writeFileSync(path.join(runDir, `${runName}_${padded}.safetensors`), Buffer.alloc(16))
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_0.png`),
      solidPng(60 + ((i * 45) % 170), 135, 195),
    )
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_1.png`),
      solidPng(195, 105 + ((i * 35) % 110), 75),
    )
  }
}

type StepMetricsMap = Record<number, Record<string, number>>

interface RunOverlayConfig {
  metricsByStep: StepMetricsMap
  datasetAestheticModel?: string | null
  datasetAestheticMean?: number | null
  memorizationThreshold?: number
}

const RUN_A_METRICS: StepMetricsMap = {
  500: {
    clip_style_mean: 0.61,
    clip_nn_mean: 0.69,
    clip_nn_max: 0.76,
    clip_memorization_gap: 0.08,
    clip_inter_prompt_sim: 0.42,
    clip_step0_delta: 0.14,
    clip_step_delta: 0.14,
    laion_aesthetic_mean: 5.45,
    laion_aesthetic_min: 5.1,
    v2_5_aesthetic_mean: 6.1,
    v2_5_aesthetic_min: 5.75,
  },
  1000: {
    clip_style_mean: 0.74,
    clip_nn_mean: 0.76,
    clip_nn_max: 0.84,
    clip_memorization_gap: 0.02,
    clip_inter_prompt_sim: 0.49,
    clip_step0_delta: 0.25,
    clip_step_delta: 0.11,
    laion_aesthetic_mean: 6.05,
    laion_aesthetic_min: 5.72,
    v2_5_aesthetic_mean: 7.05,
    v2_5_aesthetic_min: 6.72,
  },
  1500: {
    clip_style_mean: 0.79,
    clip_nn_mean: 0.84,
    clip_nn_max: 0.91,
    clip_memorization_gap: 0.05,
    clip_inter_prompt_sim: 0.62,
    clip_step0_delta: 0.34,
    clip_step_delta: 0.09,
    laion_aesthetic_mean: 5.88,
    laion_aesthetic_min: 5.4,
    v2_5_aesthetic_mean: 6.78,
    v2_5_aesthetic_min: 6.3,
  },
  2000: {
    clip_style_mean: 0.77,
    clip_nn_mean: 0.88,
    clip_nn_max: 0.95,
    clip_memorization_gap: 0.11,
    clip_inter_prompt_sim: 0.73,
    clip_step0_delta: 0.41,
    clip_step_delta: 0.08,
    laion_aesthetic_mean: 5.32,
    laion_aesthetic_min: 4.85,
    v2_5_aesthetic_mean: 6.05,
    v2_5_aesthetic_min: 5.5,
  },
}

const RUN_B_METRICS: StepMetricsMap = {
  500: {
    clip_style_mean: 0.57,
    clip_nn_mean: 0.64,
    clip_nn_max: 0.71,
    clip_memorization_gap: 0.07,
    clip_inter_prompt_sim: 0.39,
    clip_step0_delta: 0.11,
    clip_step_delta: 0.11,
    laion_aesthetic_mean: 5.2,
    laion_aesthetic_min: 4.9,
    v2_5_aesthetic_mean: 5.85,
    v2_5_aesthetic_min: 5.4,
  },
  1000: {
    clip_style_mean: 0.71,
    clip_nn_mean: 0.72,
    clip_nn_max: 0.8,
    clip_memorization_gap: 0.01,
    clip_inter_prompt_sim: 0.45,
    clip_step0_delta: 0.21,
    clip_step_delta: 0.1,
    laion_aesthetic_mean: 6.25,
    laion_aesthetic_min: 5.95,
    v2_5_aesthetic_mean: 7.35,
    v2_5_aesthetic_min: 7.05,
  },
  2000: {
    clip_style_mean: 0.76,
    clip_nn_mean: 0.79,
    clip_nn_max: 0.87,
    clip_memorization_gap: 0.03,
    clip_inter_prompt_sim: 0.55,
    clip_step0_delta: 0.3,
    clip_step_delta: 0.09,
    laion_aesthetic_mean: 5.98,
    laion_aesthetic_min: 5.65,
    v2_5_aesthetic_mean: 6.92,
    v2_5_aesthetic_min: 6.5,
  },
}

function patchDatasetSummary(
  summary: Record<string, unknown> | undefined,
  cfg: RunOverlayConfig,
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

async function installTrajectoryRouteOverlays(
  page: Page,
  datasetId: string,
  overlays: Record<string, RunOverlayConfig>,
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

// 1. Tab switch default Loss -> CLIP Trajectory empty state -> back to Loss.
test('CLIP Trajectory tab: defaults to Loss and renders clean empty state without CLIP metrics', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b3-empty-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b3-empty-'))

  try {
    writeBatch3AiToolkitRun(tmpDir, `b3-empty-${stamp}`, [500, 1000])
    const res = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: tmpDir, name: `b3-empty-${stamp}` },
    })
    expect(res.status(), await res.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/training`)
    const lossTab = page.getByTestId('training-chart-tab-loss')
    const clipTab = page.getByTestId('training-chart-tab-clip')
    await expect(lossTab).toHaveAttribute('aria-selected', 'true')
    await expect(clipTab).toHaveAttribute('aria-selected', 'false')
    await expect(page.locator('svg.training-loss-svg')).toBeVisible()

    await clipTab.click()
    await expect(clipTab).toHaveAttribute('aria-selected', 'true')
    await expect(lossTab).toHaveAttribute('aria-selected', 'false')
    await expect(page.getByTestId('clip-trajectory-empty')).toBeVisible()
    await expect(page.getByTestId('clip-trajectory-empty')).toContainText('CLIP Check')

    await lossTab.click()
    await expect(lossTab).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator('svg.training-loss-svg')).toBeVisible()
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

// 2. All CLIP curves + 0.92 threshold, A/B/A vs B solid vs dashed styling, hover readout,
//    and clickable + keyboard-focusable verdict checkpoint markers jumping Sample Comparison.
test('CLIP Trajectory curves, threshold, A/B/A vs B scopes, and clickable verdict checkpoint markers', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b3-traj-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b3-traj-'))

  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    const nameA = `b3-run-a-${stamp}`
    const nameB = `b3-run-b-${stamp}`
    writeBatch3AiToolkitRun(dirA, nameA, [500, 1000, 1500, 2000])
    writeBatch3AiToolkitRun(dirB, nameB, [500, 1000, 2000])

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

    // Tag all 4 verdict shapes on Run A and sweet_spot on Run B @1000 via real PATCH API.
    const verdictTagsA: Array<[number, string]> = [
      [500, 'underfit'],
      [1000, 'sweet_spot'],
      [1500, 'overcooked'],
      [2000, 'artifacted'],
    ]
    for (const [step, verdict] of verdictTagsA) {
      const ck = runA.checkpoints.find((c) => c.step === step)!
      const pr = await request.patch(`/api/v1/training-runs/${runA.id}/checkpoints/${ck.id}`, {
        data: { verdict },
      })
      expect(pr.status()).toBe(200)
    }
    const ckB1000 = runB.checkpoints.find((c) => c.step === 1000)!
    expect(
      (await request.patch(`/api/v1/training-runs/${runB.id}/checkpoints/${ckB1000.id}`, { data: { verdict: 'sweet_spot' } })).status(),
    ).toBe(200)

    await installTrajectoryRouteOverlays(page, ds.id, {
      [runA.id]: {
        metricsByStep: RUN_A_METRICS,
        datasetAestheticModel: 'v2_5',
        datasetAestheticMean: 6.45,
        memorizationThreshold: 0.92,
      },
      [runB.id]: {
        metricsByStep: RUN_B_METRICS,
        datasetAestheticModel: 'v2_5',
        datasetAestheticMean: 6.45,
        memorizationThreshold: 0.92,
      },
    })

    await page.goto(`/datasets/${ds.id}/training`)
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.getByLabel('Run A').selectOption(runA.id)
    await cmp.getByLabel('Run B').selectOption(runB.id)

    await page.getByTestId('training-chart-tab-clip').click()
    const svg = page.getByTestId('clip-trajectory-svg')
    await expect(svg).toBeVisible()

    // All 6 curves render for both Run A (solid) and Run B (dashed).
    for (const id of ['style', 'max_nn', 'mode_collapse', 'step0_delta', 'step_delta', 'aesthetic']) {
      const lineA = svg.getByTestId(`clip-curve-A-${id}`)
      const lineB = svg.getByTestId(`clip-curve-B-${id}`)
      await expect(lineA).toBeVisible()
      await expect(lineA).toHaveAttribute('data-line-style', 'solid')
      await expect(lineA).not.toHaveAttribute('stroke-dasharray', /.+/)
      await expect(lineB).toBeVisible()
      await expect(lineB).toHaveAttribute('data-line-style', 'dashed')
      await expect(lineB).toHaveAttribute('stroke-dasharray', '6 4')
    }

    // 0.92 threshold line & right Y-axis (1-10) render.
    const thrLine = svg.getByTestId('clip-threshold-line')
    await expect(thrLine).toBeVisible()
    await expect(thrLine).toHaveAttribute('data-threshold', '0.92')
    const rightTicks = (await svg.getByTestId('clip-trajectory-right-axis').locator('text').allTextContents()).map(Number)
    expect(rightTicks[0]).toBe(1)
    expect(rightTicks[rightTicks.length - 1]).toBe(10)

    // Toggle Step Δ curve off -> disappears, toggle back on -> reappears.
    const stepDeltaToggle = page.getByTestId('clip-curve-toggle-step_delta')
    await stepDeltaToggle.click()
    await expect(stepDeltaToggle).toHaveAttribute('aria-pressed', 'false')
    await expect(svg.getByTestId('clip-curve-A-step_delta')).toHaveCount(0)
    await stepDeltaToggle.click()
    await expect(svg.getByTestId('clip-curve-A-step_delta')).toBeVisible()

    // Scope switcher: A only -> B only -> A vs B.
    await page.getByTestId('clip-scope-A').click()
    await expect(svg.getByTestId('clip-curve-A-style')).toBeVisible()
    await expect(svg.getByTestId('clip-curve-B-style')).toHaveCount(0)

    await page.getByTestId('clip-scope-B').click()
    await expect(svg.getByTestId('clip-curve-A-style')).toHaveCount(0)
    await expect(svg.getByTestId('clip-curve-B-style')).toBeVisible()

    await page.getByTestId('clip-scope-AB').click()
    await expect(svg.getByTestId('clip-curve-A-style')).toBeVisible()
    await expect(svg.getByTestId('clip-curve-B-style')).toBeVisible()

    // Hover readout shows both runs' step and metrics.
    await svg.scrollIntoViewIfNeeded()
    const box = (await svg.boundingBox())!
    await page.mouse.move(box.x + box.width * 0.38, box.y + box.height * 0.5)
    const readout = page.getByTestId('clip-trajectory-readout')
    await expect(readout).toContainText('Style')
    await expect(readout).toContainText('Max-NN')
    await expect(readout).toContainText('V2.5')

    // All 4 verdict shapes render on Run A (filled) + Run B (hollow), and clicking/Enter jumps samples.
    await expect(svg.getByTestId('clip-ck-A-500')).toHaveAttribute('data-verdict', 'underfit')
    await expect(svg.getByTestId('clip-ck-A-1000')).toHaveAttribute('data-verdict', 'sweet_spot')
    await expect(svg.getByTestId('clip-ck-A-1000')).toHaveAttribute('data-marker-style', 'filled')
    await expect(svg.getByTestId('clip-ck-A-1500')).toHaveAttribute('data-verdict', 'overcooked')
    await expect(svg.getByTestId('clip-ck-A-2000')).toHaveAttribute('data-verdict', 'artifacted')
    await expect(svg.getByTestId('clip-ck-B-1000')).toHaveAttribute('data-verdict', 'sweet_spot')
    await expect(svg.getByTestId('clip-ck-B-1000')).toHaveAttribute('data-marker-style', 'hollow')

    await svg.getByTestId('clip-ck-A-1000').click()
    await expect(cmp.getByLabel('Step A')).toHaveValue('1000')
    await expect(svg.getByTestId('clip-active-halo-A')).toBeVisible()
    await expect(svg.getByTestId('clip-active-guide-A')).toHaveCount(1)

    // Keyboard activation (Enter) on Run B marker jumps Step B to 1000.
    await svg.getByTestId('clip-ck-B-1000').focus()
    await page.keyboard.press('Enter')
    await expect(cmp.getByLabel('Step B')).toHaveValue('1000')
    await expect(svg.getByTestId('clip-active-halo-B')).toBeVisible()

    // When Run B equals Run A (no distinct Run B), B and A vs B buttons disable and clamp to A.
    await cmp.getByLabel('Run B').selectOption(runA.id)
    await expect(page.getByTestId('clip-scope-B')).toBeDisabled()
    await expect(page.getByTestId('clip-scope-AB')).toBeDisabled()
    await expect(page.getByTestId('clip-scope-A')).toHaveAttribute('aria-pressed', 'true')
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// 3. V2.5 / LAION switcher + strict dataset baseline vs non-comparability disclaimer.
test('CLIP Trajectory aesthetic switcher: strict dataset baseline match vs non-comparability disclaimer', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b3-aes-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b3-aes-'))

  try {
    const dirV25 = path.join(tmpRoot, 'run-v25')
    const dirV25B = path.join(tmpRoot, 'run-v25-b')
    const dirMixed = path.join(tmpRoot, 'run-mixed')
    writeBatch3AiToolkitRun(dirV25, `b3-v25-${stamp}`, [500, 1000, 2000])
    writeBatch3AiToolkitRun(dirV25B, `b3-v25b-${stamp}`, [500, 1000, 2000])
    writeBatch3AiToolkitRun(dirMixed, `b3-mixed-${stamp}`, [500, 1000, 2000])

    const resMixed = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirMixed, name: `b3-mixed-${stamp}` },
    })
    expect(resMixed.status(), await resMixed.text()).toBe(201)
    const runMixed = (await resMixed.json()) as { id: string }

    const resV25B = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirV25B, name: `b3-v25b-${stamp}` },
    })
    expect(resV25B.status(), await resV25B.text()).toBe(201)
    const runV25B = (await resV25B.json()) as { id: string }

    const resV25 = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirV25, name: `b3-v25-${stamp}` },
    })
    expect(resV25.status(), await resV25.text()).toBe(201)
    const runV25 = (await resV25.json()) as { id: string }

    await installTrajectoryRouteOverlays(page, ds.id, {
      [runV25.id]: {
        metricsByStep: RUN_A_METRICS,
        datasetAestheticModel: 'v2_5',
        datasetAestheticMean: 6.42,
      },
      [runV25B.id]: {
        metricsByStep: RUN_B_METRICS,
        datasetAestheticModel: 'v2_5',
        datasetAestheticMean: 7.15,
      },
      [runMixed.id]: {
        metricsByStep: RUN_B_METRICS,
        datasetAestheticModel: 'mixed',
        datasetAestheticMean: 5.95,
      },
    })

    await page.goto(`/datasets/${ds.id}/training`)
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.getByLabel('Run A').selectOption(runV25.id)
    await cmp.getByLabel('Run B').selectOption(runMixed.id)
    await page.getByTestId('training-chart-tab-clip').click()

    // Focus Run A (dataset aesthetic_model === "v2_5"): defaults to V2.5, draws dashed baseline, no disclaimer.
    await page.getByTestId('clip-scope-A').click()
    await expect(page.getByTestId('clip-aesthetic-scorer-v2_5')).toHaveAttribute('aria-pressed', 'true')
    await expect(page.getByTestId('clip-aesthetic-baseline')).toBeVisible()
    await expect(page.getByTestId('clip-aesthetic-baseline')).toHaveAttribute('data-scorer', 'v2_5')
    await expect(page.getByTestId('clip-aesthetic-baseline')).toHaveAttribute('data-value', '6.42')
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toHaveCount(0)

    // Switch scorer to LAION -> baseline omitted and explicit 1-line non-comparability disclaimer shown.
    await page.getByTestId('clip-aesthetic-scorer-laion').click()
    await expect(page.getByTestId('clip-aesthetic-scorer-laion')).toHaveAttribute('aria-pressed', 'true')
    await expect(page.getByTestId('clip-curve-A-aesthetic')).toHaveAttribute('data-scorer', 'laion')
    await expect(page.getByTestId('clip-aesthetic-baseline')).toHaveCount(0)
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toBeVisible()
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toContainText('Aesthetic V2.5')

    // Focus Run B (dataset aesthetic_model === "mixed") -> baseline omitted for both V2.5 and LAION with disclaimer.
    await page.getByTestId('clip-scope-B').click()
    await expect(page.getByTestId('clip-aesthetic-baseline')).toHaveCount(0)
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toContainText('mixes LAION and Aesthetic V2.5')

    await page.getByTestId('clip-aesthetic-scorer-v2_5').click()
    await expect(page.getByTestId('clip-aesthetic-baseline')).toHaveCount(0)
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toContainText('mixes LAION and Aesthetic V2.5')

    // Scope A vs B with A matching (v2_5) and B mismatched (mixed): labels baseline as A and prefixes disclaimer with Run B.
    await page.getByTestId('clip-scope-AB').click()
    const singleAbBase = page.getByTestId('clip-aesthetic-baseline')
    await expect(singleAbBase).toHaveCount(1)
    await expect(singleAbBase).toHaveAttribute('data-slot', 'A')
    await expect(singleAbBase).toContainText('ds A (V2.5) 6.42')
    await expect(page.getByTestId('clip-trajectory-aesthetic-baseline-legend')).toContainText('Dataset A (V2.5) 6.42')
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toContainText('Run B:')
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toContainText('mixes LAION and Aesthetic V2.5')

    // Scope A vs B with two distinct matching baselines: renders distinct ds A and ds B labels.
    await cmp.getByLabel('Run B').selectOption(runV25B.id)
    const dualBases = page.getByTestId('clip-aesthetic-baseline')
    await expect(dualBases).toHaveCount(2)
    await expect(dualBases.nth(0)).toHaveAttribute('data-slot', 'A')
    await expect(dualBases.nth(0)).toContainText('ds A (V2.5) 6.42')
    await expect(dualBases.nth(1)).toHaveAttribute('data-slot', 'B')
    await expect(dualBases.nth(1)).toContainText('ds B (V2.5) 7.15')
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toHaveCount(0)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// 4. ClipCheckModal Aesthetic V2.5 checkbox initialization + POST payload verification.
test('ClipCheckModal: Aesthetic V2.5 checkbox auto-checks for v2_5 datasets and sends score_aesthetic_v2_5', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b3-modal-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b3-modal-'))

  try {
    const dirV25 = path.join(tmpRoot, 'v25')
    const dirLaion = path.join(tmpRoot, 'laion')
    const nameV25 = `b3-modal-v25-${stamp}`
    const nameLaion = `b3-modal-laion-${stamp}`
    writeBatch3AiToolkitRun(dirV25, nameV25, [500])
    writeBatch3AiToolkitRun(dirLaion, nameLaion, [500])

    const rLaion = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirLaion, name: nameLaion },
    })
    expect(rLaion.status(), await rLaion.text()).toBe(201)
    const runLaion = (await rLaion.json()) as { id: string }

    const rV25 = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirV25, name: nameV25 },
    })
    expect(rV25.status(), await rV25.text()).toBe(201)
    const runV25 = (await rV25.json()) as { id: string }

    const rTrigger = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'generic', status: 'notes_only', name: `b3-trigger-${stamp}` },
    })
    expect(rTrigger.status(), await rTrigger.text()).toBe(201)
    const runTrigger = (await rTrigger.json()) as { id: string }

    const modalOverlays: Record<string, RunOverlayConfig> = {
      [runV25.id]: {
        metricsByStep: {},
        datasetAestheticModel: 'v2_5',
        datasetAestheticMean: 6.5,
        memorizationThreshold: 0.88,
      },
      [runLaion.id]: {
        metricsByStep: {},
        datasetAestheticModel: 'laion',
        datasetAestheticMean: 5.8,
        memorizationThreshold: 0.95,
      },
    }
    await installTrajectoryRouteOverlays(page, ds.id, modalOverlays)

    const capturedBodies: Array<{ runId: string; body: Record<string, unknown> }> = []
    await page.route('**/api/v1/training-runs/*/memorization-check', async (route) => {
      const m = route.request().url().match(/\/training-runs\/([^/]+)\/memorization-check/)
      capturedBodies.push({
        runId: m?.[1] ?? '',
        body: route.request().postDataJSON() as Record<string, unknown>,
      })
      await route.fulfill({ status: 202, json: { job_id: `fake-job-${capturedBodies.length}` } })
    })

    await page.goto(`/datasets/${ds.id}/training`)

    // V2.5 dataset run: checkbox auto-checked & threshold 0.88 by default, submits score_aesthetic_v2_5: true.
    const cardV25 = page.locator('article.training-run-card').filter({ hasText: nameV25 })
    await cardV25.getByRole('button', { name: 'CLIP Check' }).click()
    const v25Dialog = page.getByRole('dialog', { name: `CLIP memorization check — ${nameV25}` })
    await expect(v25Dialog).toBeVisible()
    await expect(v25Dialog).toContainText('CPU LAION')
    await expect(v25Dialog).toContainText('0 MB VRAM')
    const v25Cb = v25Dialog.getByTestId('clip-check-v25-checkbox')
    await expect(v25Cb).toBeChecked()
    await expect(v25Dialog.getByLabel(/Flag threshold/)).toHaveValue('0.88')
    await v25Dialog.getByRole('button', { name: 'Run CLIP check' }).click()
    await expect(v25Dialog).toHaveCount(0)

    // Re-open V2.5 run modal, uncheck -> submits score_aesthetic_v2_5: false.
    await cardV25.getByRole('button', { name: 'CLIP Check' }).click()
    await expect(v25Dialog).toBeVisible()
    await v25Cb.uncheck()
    await v25Dialog.getByRole('button', { name: 'Run CLIP check' }).click()
    await expect(v25Dialog).toHaveCount(0)

    // LAION dataset run: checkbox unchecked & threshold 0.95 -> submits false.
    const cardLaion = page.locator('article.training-run-card').filter({ hasText: nameLaion })
    await cardLaion.getByRole('button', { name: 'CLIP Check' }).click()
    const laionDialog = page.getByRole('dialog', { name: `CLIP memorization check — ${nameLaion}` })
    await expect(laionDialog).toBeVisible()
    const laionCb = laionDialog.getByTestId('clip-check-v25-checkbox')
    await expect(laionCb).not.toBeChecked()
    await expect(laionDialog.getByLabel(/Flag threshold/)).toHaveValue('0.95')
    await laionDialog.getByRole('button', { name: 'Run CLIP check' }).click()
    await expect(laionDialog).toHaveCount(0)

    // Background refresh while ClipCheckModal stays open must NOT clobber the user's open inputs (Finding 18).
    await cardLaion.getByRole('button', { name: 'CLIP Check' }).click()
    await expect(laionDialog).toBeVisible()
    await expect(laionCb).not.toBeChecked()
    await laionCb.check()
    const thrInput = laionDialog.getByLabel(/Flag threshold/)
    await thrInput.fill('0.87')
    await thrInput.blur()
    modalOverlays[runLaion.id] = {
      ...modalOverlays[runLaion.id],
      datasetAestheticModel: 'laion',
      memorizationThreshold: 0.95,
    }
    const trigRes = await request.post(`/api/v1/training-runs/${runTrigger.id}/memorization-check`, {
      data: { threshold: 0.92 },
    })
    expect(trigRes.status(), await trigRes.text()).toBe(200)
    await expect(laionCb).toBeChecked()
    await expect(thrInput).toHaveValue('0.87')
    await laionDialog.getByRole('button', { name: 'Run CLIP check' }).click()
    await expect(laionDialog).toHaveCount(0)

    expect(capturedBodies).toHaveLength(4)
    expect(capturedBodies[0]).toMatchObject({ runId: runV25.id, body: { score_aesthetic_v2_5: true, threshold: 0.88 } })
    expect(capturedBodies[1]).toMatchObject({ runId: runV25.id, body: { score_aesthetic_v2_5: false } })
    expect(capturedBodies[2]).toMatchObject({ runId: runLaion.id, body: { score_aesthetic_v2_5: false, threshold: 0.95 } })
    expect(capturedBodies[3]).toMatchObject({ runId: runLaion.id, body: { score_aesthetic_v2_5: true, threshold: 0.87 } })
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// 5. Dark + Studio Grey Light themes + narrow split pane + optional visual verification screenshots.
test('CLIP Trajectory Dark & Studio Grey Light themes and narrow split pane', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b3-theme-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b3-theme-'))
  const consoleErrors: string[] = []
  const pageErrors: string[] = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (err) => pageErrors.push(err.message))

  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    writeBatch3AiToolkitRun(dirA, `flux-style-v2`, [500, 1000, 1500, 2000])
    writeBatch3AiToolkitRun(dirB, `flux-style-v1`, [500, 1000, 2000])

    const rB = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirB, name: `flux-style-v1` },
    })
    expect(rB.status(), await rB.text()).toBe(201)
    const runB = (await rB.json()) as { id: string; checkpoints: Array<{ id: string; step: number }> }

    const rA = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirA, name: `flux-style-v2` },
    })
    expect(rA.status(), await rA.text()).toBe(201)
    const runA = (await rA.json()) as { id: string; checkpoints: Array<{ id: string; step: number }> }

    for (const [step, verdict] of [[500, 'underfit'], [1000, 'sweet_spot'], [1500, 'overcooked'], [2000, 'artifacted']] as const) {
      const ck = runA.checkpoints.find((c) => c.step === step)!
      await request.patch(`/api/v1/training-runs/${runA.id}/checkpoints/${ck.id}`, { data: { verdict } })
    }
    const ckB = runB.checkpoints.find((c) => c.step === 1000)!
    await request.patch(`/api/v1/training-runs/${runB.id}/checkpoints/${ckB.id}`, { data: { verdict: 'sweet_spot' } })

    await installTrajectoryRouteOverlays(page, ds.id, {
      [runA.id]: { metricsByStep: RUN_A_METRICS, datasetAestheticModel: 'v2_5', datasetAestheticMean: 6.45 },
      [runB.id]: { metricsByStep: RUN_B_METRICS, datasetAestheticModel: 'v2_5', datasetAestheticMean: 6.45 },
    })

    const assertNoOverflow = async () => {
      const { docScrollW, docClientW, pageScrollW, pageClientW } = await page.evaluate(() => {
        const pageEl = document.querySelector<HTMLElement>('[data-testid="training-page"]')
        return {
          docScrollW: document.documentElement.scrollWidth,
          docClientW: document.documentElement.clientWidth,
          pageScrollW: pageEl ? pageEl.scrollWidth : 0,
          pageClientW: pageEl ? pageEl.clientWidth : 0,
        }
      })
      expect(docScrollW).toBeLessThanOrEqual(docClientW + 1)
      expect(pageScrollW).toBeLessThanOrEqual(pageClientW + 1)
    }

    const screenshotDir = process.env.BATCH3_SCREENSHOT_DIR

    // Dark theme at desktop viewport.
    await page.setViewportSize({ width: 1400, height: 900 })
    await page.goto(`/datasets/${ds.id}/training`)
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    const darkBg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)
    await page.getByTestId('training-chart-tab-clip').click()
    await expect(page.getByTestId('clip-trajectory-svg')).toBeVisible()
    await page.getByTestId('clip-ck-A-1000').click()
    await page.getByTestId('training-loss-panel').scrollIntoViewIfNeeded()
    await assertNoOverflow()
    if (screenshotDir) {
      await page.screenshot({ path: path.join(screenshotDir, 'clip-trajectory-dark.png') })
    }

    // Studio Grey Light theme.
    await page.evaluate(() => localStorage.setItem('crucible-theme', 'light'))
    await page.reload()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
    const lightBg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)
    expect(lightBg).not.toBe(darkBg)
    await page.getByTestId('training-chart-tab-clip').click()
    await expect(page.getByTestId('clip-trajectory-svg')).toBeVisible()
    await page.getByTestId('clip-ck-A-1000').click()
    await page.getByTestId('training-loss-panel').scrollIntoViewIfNeeded()
    await assertNoOverflow()
    if (screenshotDir) {
      await page.screenshot({ path: path.join(screenshotDir, 'clip-trajectory-light.png') })
    }

    // Narrow split pane check.
    await page.setViewportSize({ width: 1200, height: 900 })
    await page.getByTitle('Enter split view').click()
    await page.getByTitle('Split horizontal (side by side)').click()
    const leftPane = page.getByTestId('pane-leaf').nth(0)
    await leftPane.getByTestId('training-chart-tab-clip').click()
    await expect(leftPane.getByTestId('clip-trajectory-svg')).toBeVisible()
    await assertNoOverflow()

    expect(consoleErrors, `console errors: ${consoleErrors.join('\n')}`).toEqual([])
    expect(pageErrors, `page errors: ${pageErrors.join('\n')}`).toEqual([])
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

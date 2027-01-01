import { test, expect, type Page } from '@playwright/test'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { createDatasetViaApi, solidPng } from './helpers'

function writeAiToolkitRun(runDir: string, runName: string, checkpoints: number[]): void {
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
    '          - "editorial portrait in warm studio light"',
    '          - "matte ceramic vessel on brushed stone"',
    '',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), yaml, 'utf-8')
  for (let i = 0; i < checkpoints.length; i++) {
    const step = checkpoints[i]
    const padded = String(step).padStart(9, '0')
    fs.writeFileSync(path.join(runDir, `${runName}_${padded}.safetensors`), Buffer.alloc(16))
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_0.png`),
      solidPng(50 + ((i * 40) % 180), 125, 185),
    )
    fs.writeFileSync(
      path.join(samplesDir, `1700000000000__${padded}_1.png`),
      solidPng(185, 95 + ((i * 35) % 110), 65),
    )
  }
}

interface OverlaySpec {
  metricsByStep: Record<number, Record<string, number> | null>
  /** Omit to leave `aesthetic_model` absent (simulating a pre-branch run). */
  datasetAestheticModel?: string | null
  omitAestheticModelKey?: boolean
  datasetAestheticMean?: number | null
  memorizationThreshold?: number
}

async function installOverlays(
  page: Page,
  datasetId: string,
  overlays: Record<string, OverlaySpec>,
): Promise<void> {
  const patchRun = (run: Record<string, unknown>) => {
    const cfg = overlays[String(run.id ?? '')]
    if (!cfg) return run
    const next: Record<string, unknown> = { ...run }
    if (cfg.memorizationThreshold !== undefined) {
      next.memorization_threshold = cfg.memorizationThreshold
    }
    const baseSummary = (run.dataset_summary_json ?? {}) as Record<string, unknown>
    const baseNums = { ...((baseSummary.numbers ?? {}) as Record<string, unknown>) }
    if (cfg.omitAestheticModelKey) {
      delete baseNums.aesthetic_model
    } else if (cfg.datasetAestheticModel !== undefined) {
      baseNums.aesthetic_model = cfg.datasetAestheticModel
    }
    if (cfg.datasetAestheticMean !== undefined) {
      const means = { ...((baseNums.score_means ?? {}) as Record<string, unknown>) }
      if (cfg.datasetAestheticMean === null) delete means.aesthetic
      else means.aesthetic = cfg.datasetAestheticMean
      baseNums.score_means = means
    }
    next.dataset_summary_json = { ...baseSummary, numbers: baseNums }
    if (Array.isArray(run.checkpoints)) {
      next.checkpoints = (run.checkpoints as Array<Record<string, unknown>>).map((ck) => {
        const step = Number(ck.step)
        if (Object.prototype.hasOwnProperty.call(cfg.metricsByStep, step)) {
          const val = cfg.metricsByStep[step]
          return { ...ck, metrics_json: val === null ? null : { ...(val ?? {}) } }
        }
        return ck
      })
    }
    return next
  }

  await page.route(`**/api/v1/datasets/${datasetId}/training-runs`, async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    try {
      const res = await route.fetch()
      const body = await res.json()
      await route.fulfill({ response: res, json: Array.isArray(body) ? body.map(patchRun) : body })
    } catch {
      return
    }
  })

  await page.route('**/api/v1/training-runs/*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const url = new URL(route.request().url())
    const runId = url.pathname.split('/').pop() ?? ''
    if (!overlays[runId]) return route.continue()
    try {
      const res = await route.fetch()
      const body = await res.json()
      await route.fulfill({ response: res, json: patchRun(body as Record<string, unknown>) })
    } catch {
      return
    }
  })
}

function parsePolyPoints(pointsAttr: string | null): Array<{ x: number; y: number }> {
  if (!pointsAttr) return []
  return pointsAttr
    .trim()
    .split(/\s+/)
    .map((pair) => {
      const [x, y] = pair.split(',').map(Number)
      return { x, y }
    })
}

test('CLIP Trajectory fixes: hover stability, joined close labels, diamond/violet aesthetic, state persistence, gap & value accuracy', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b3-fixes-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b3-fixes-'))
  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    writeAiToolkitRun(dirA, 'fixes-run-a', [250, 500, 750, 1000])
    writeAiToolkitRun(dirB, 'fixes-run-b', [250, 500, 750, 1000])

    const rB = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirB, name: 'fixes-run-b' },
    })
    expect(rB.status(), await rB.text()).toBe(201)
    const runB = (await rB.json()) as { id: string }

    const rA = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirA, name: 'fixes-run-a' },
    })
    expect(rA.status(), await rA.text()).toBe(201)
    const runA = (await rA.json()) as { id: string }

    await installOverlays(page, ds.id, {
      [runA.id]: {
        // Step 750 cleared by Sync (null) -> curve must break into 2 segments.
        metricsByStep: {
          250: {
            clip_style_mean: 0.40,
            clip_nn_mean: 0.50,
            clip_nn_max: 0.60,
            clip_inter_prompt_sim: 0.25,
            clip_step0_delta: 0.15,
            clip_step_delta: 0.15,
            laion_aesthetic_mean: 5.1,
            v2_5_aesthetic_mean: 7.4,
          },
          500: {
            clip_style_mean: 0.72,
            clip_nn_mean: 0.75,
            clip_nn_max: 0.85,
            clip_inter_prompt_sim: 0.55,
            clip_step0_delta: 0.30,
            clip_step_delta: 0.15,
            laion_aesthetic_mean: 5.8,
            v2_5_aesthetic_mean: 8.1,
          },
          750: null,
          1000: {
            clip_style_mean: 0.86,
            clip_nn_mean: 0.88,
            clip_nn_max: 0.94,
            clip_inter_prompt_sim: 0.62,
            clip_step0_delta: 0.42,
            clip_step_delta: 0.12,
            laion_aesthetic_mean: 6.2,
            v2_5_aesthetic_mean: 8.4,
          },
        },
        datasetAestheticModel: 'laion',
        datasetAestheticMean: 5.53,
        memorizationThreshold: 0.92,
      },
      [runB.id]: {
        metricsByStep: {
          250: {
            clip_style_mean: 0.38,
            clip_nn_mean: 0.48,
            clip_nn_max: 0.58,
            clip_inter_prompt_sim: 0.22,
            clip_step0_delta: 0.12,
            clip_step_delta: 0.12,
            laion_aesthetic_mean: 5.0,
            v2_5_aesthetic_mean: 7.0,
          },
          500: {
            clip_style_mean: 0.68,
            clip_nn_mean: 0.70,
            clip_nn_max: 0.80,
            clip_inter_prompt_sim: 0.48,
            clip_step0_delta: 0.26,
            clip_step_delta: 0.14,
            laion_aesthetic_mean: 5.9,
            v2_5_aesthetic_mean: 7.8,
          },
          750: {
            clip_style_mean: 0.74,
            clip_nn_mean: 0.78,
            clip_nn_max: 0.86,
            clip_inter_prompt_sim: 0.52,
            clip_step0_delta: 0.34,
            clip_step_delta: 0.08,
            laion_aesthetic_mean: 6.0,
            v2_5_aesthetic_mean: 7.9,
          },
          1000: {
            clip_style_mean: 0.80,
            clip_nn_mean: 0.82,
            clip_nn_max: 0.89,
            clip_inter_prompt_sim: 0.58,
            clip_step0_delta: 0.39,
            clip_step_delta: 0.05,
            laion_aesthetic_mean: 6.1,
            v2_5_aesthetic_mean: 8.0,
          },
        },
        datasetAestheticModel: 'laion',
        datasetAestheticMean: 5.50,
        memorizationThreshold: 0.90,
      },
    })

    // Narrow desktop width (1,150 px) where hover readout previously pushed the chart 66 px down.
    await page.setViewportSize({ width: 1150, height: 900 })
    await page.goto(`/datasets/${ds.id}/training`)
    await page.getByTestId('training-chart-tab-clip').click()

    const svg = page.getByTestId('clip-trajectory-svg')
    await expect(svg).toBeVisible()

    // Mutation-gap check: LAION dataset defaults to LAION (not V2.5).
    await expect(page.getByTestId('clip-aesthetic-scorer-laion')).toHaveAttribute('aria-pressed', 'true')
    await expect(svg.getByTestId('clip-trajectory-right-axis')).toHaveAttribute('data-scorer', 'laion')

    // Finding 3: SVG top stays completely unchanged across hover sweep, and first dot click hits.
    await svg.scrollIntoViewIfNeeded()
    const boxBefore = (await svg.boundingBox())!
    for (const frac of [0.2, 0.45, 0.7, 0.9]) {
      await page.mouse.move(boxBefore.x + boxBefore.width * frac, boxBefore.y + boxBefore.height * 0.5)
      const boxDuring = (await svg.boundingBox())!
      expect(Math.abs(boxDuring.y - boxBefore.y)).toBeLessThanOrEqual(0.5)
    }
    await expect(page.getByTestId('clip-trajectory-readout')).toContainText('A @')
    await page.mouse.move(10, 10)
    const dotA500 = svg.getByTestId('clip-ck-A-500')
    await dotA500.click()
    await expect(dotA500).toHaveAttribute('aria-pressed', 'true')

    // Finding 6: close thresholds (0.92 vs 0.90) & close baselines (5.53 vs 5.50) join into 1 label each.
    const thrLabels = svg.getByTestId('clip-threshold-label')
    await expect(thrLabels).toHaveCount(1)
    await expect(thrLabels.first()).toContainText('0.92')
    await expect(thrLabels.first()).toContainText('0.90')
    const baseLabels = svg.getByTestId('clip-aesthetic-baseline-label')
    await expect(baseLabels).toHaveCount(1)
    await expect(baseLabels.first()).toContainText('5.53')
    await expect(baseLabels.first()).toContainText('5.50')

    // Finding 16c: Run A's curves break across Sync-cleared step 750 into 2 disjoint segments.
    await expect(svg.getByTestId('clip-curve-A-style')).toHaveAttribute('data-segments', '2')

    // Mutation-gap value/coordinate checks on Run B's continuous polylines:
    const stylePts = parsePolyPoints(await svg.getByTestId('clip-curve-B-style').getAttribute('points'))
    const collapsePts = parsePolyPoints(await svg.getByTestId('clip-curve-B-mode_collapse').getAttribute('points'))
    expect(stylePts).toHaveLength(4)
    expect(collapsePts).toHaveLength(4)
    // Left axis is NOT inverted: step 1000 (0.80) sits higher on screen (smaller Y) than step 250 (0.38).
    expect(stylePts[3].y).toBeLessThan(stylePts[0].y - 30)
    // Mode Collapse (0.22..0.58) plots distinctly below Style Centroid (0.38..0.80) -> larger Y.
    expect(collapsePts[0].y).toBeGreaterThan(stylePts[0].y + 10)
    expect(collapsePts[3].y).toBeGreaterThan(stylePts[3].y + 10)

    // Switching LAION -> V2.5 moves Run B's Aesthetic curve upward (7.0..8.0 vs 5.0..6.1 -> smaller Y).
    const aesLaionPts = parsePolyPoints(await svg.getByTestId('clip-curve-B-aesthetic').getAttribute('points'))
    await page.getByTestId('clip-aesthetic-scorer-v2_5').click()
    const aesV25Pts = parsePolyPoints(await svg.getByTestId('clip-curve-B-aesthetic').getAttribute('points'))
    expect(aesV25Pts[0].y).toBeLessThan(aesLaionPts[0].y - 15)

    // Finding 10: Aesthetic uses diamond markers & distinct stroke color from Mode Collapse in both themes.
    await expect(svg.getByTestId('clip-curve-B-aesthetic')).toHaveAttribute('data-marker-shape', 'diamond')
    const darkColors = await svg.evaluate(() => {
      const aes = document.querySelector('[data-testid="clip-curve-B-aesthetic"]')!
      const col = document.querySelector('[data-testid="clip-curve-B-mode_collapse"]')!
      return { aes: getComputedStyle(aes).stroke, col: getComputedStyle(col).stroke }
    })
    expect(darkColors.aes).not.toBe(darkColors.col)

    // Finding 16b: Turning Aesthetic curve off disables the V2.5 / LAION switcher.
    await page.getByTestId('clip-curve-toggle-aesthetic').click()
    await expect(page.getByTestId('clip-aesthetic-scorer-v2_5')).toBeDisabled()
    await expect(page.getByTestId('clip-aesthetic-scorer-laion')).toBeDisabled()

    // Finding 11: Choices (scope=B, scorer=v2_5, aesthetic=off, mode_collapse=off) persist across Loss tab & fold.
    await page.getByTestId('clip-scope-B').click()
    await page.getByTestId('clip-curve-toggle-mode_collapse').click()
    await page.getByTestId('training-chart-tab-loss').click()
    await page.getByTestId('training-chart-tab-clip').click()
    await expect(page.getByTestId('clip-scope-B')).toHaveAttribute('aria-pressed', 'true')
    await expect(page.getByTestId('clip-curve-toggle-aesthetic')).toHaveAttribute('aria-pressed', 'false')
    await expect(page.getByTestId('clip-curve-toggle-mode_collapse')).toHaveAttribute('aria-pressed', 'false')
    await expect(page.getByTestId('clip-aesthetic-scorer-v2_5')).toHaveAttribute('aria-pressed', 'true')

    // Collapse & reopen panel -> choices still persist.
    const toggleBtn = page.getByTestId('training-loss-panel').locator('button.training-panel-toggle')
    await toggleBtn.click()
    await expect(page.getByTestId('training-loss-chart')).toHaveCount(0)
    await toggleBtn.click()
    await expect(page.getByTestId('clip-scope-B')).toHaveAttribute('aria-pressed', 'true')
    await expect(page.getByTestId('clip-curve-toggle-mode_collapse')).toHaveAttribute('aria-pressed', 'false')
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

test('CLIP Trajectory lone-run solid styling, missing-run note, and pre-branch aesthetic_model handling', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-b3-lone-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b3-lone-'))
  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    writeAiToolkitRun(dirA, 'unchecked-a', [500, 1000])
    writeAiToolkitRun(dirB, 'checked-prebranch-b', [500, 1000])

    const rB = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirB, name: 'checked-prebranch-b' },
    })
    expect(rB.status(), await rB.text()).toBe(201)
    const runB = (await rB.json()) as { id: string }

    const rA = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirA, name: 'unchecked-a' },
    })
    expect(rA.status(), await rA.text()).toBe(201)
    const runA = (await rA.json()) as { id: string }

    await installOverlays(page, ds.id, {
      [runA.id]: {
        metricsByStep: { 500: null, 1000: null },
        omitAestheticModelKey: true,
        datasetAestheticMean: 6.1,
      },
      [runB.id]: {
        metricsByStep: {
          500: { clip_style_mean: 0.61, clip_nn_max: 0.72, laion_aesthetic_mean: 5.7 },
          1000: { clip_style_mean: 0.78, clip_nn_max: 0.85, laion_aesthetic_mean: 6.3 },
        },
        omitAestheticModelKey: true,
        datasetAestheticMean: 6.1,
      },
    })

    await page.goto(`/datasets/${ds.id}/training`)
    await page.getByTestId('training-chart-tab-clip').click()

    // Finding 9: Run A has no CLIP metrics in A vs B -> note names Run A, and lone Run B draws solid & filled!
    await expect(page.getByTestId('clip-trajectory-missing-run-note')).toContainText('Run A has no CLIP numbers yet')
    const svg = page.getByTestId('clip-trajectory-svg')
    await expect(svg.getByTestId('clip-curve-B-style')).toHaveAttribute('data-line-style', 'solid')
    await expect(svg.getByTestId('clip-ck-B-1000')).toHaveAttribute('data-marker-style', 'filled')

    // Finding 8: pre-branch run without `aesthetic_model` key gets the re-import note and unticked V2.5 box.
    await expect(page.getByTestId('clip-trajectory-aesthetic-disclaimer')).toContainText(
      'imported before the dataset scorer was recorded',
    )
    const cardA = page.locator('article.training-run-card').filter({ hasText: 'unchecked-a' })
    await cardA.getByRole('button', { name: 'CLIP Check' }).click()
    const dlg = page.getByRole('dialog', { name: /CLIP memorization check/i })
    await expect(dlg.getByTestId('clip-check-v25-checkbox')).not.toBeChecked()
    await expect(dlg).toContainText('imported before the dataset scorer was recorded')
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

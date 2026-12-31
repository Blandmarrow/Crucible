import { test, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { createDatasetViaApi, findPython, solidPng, solidPngSized, uploadViaApi } from './helpers'

function createLossLogDb(dbPath: string, rows: Array<[number, number, number]>): void {
  const script = `
import json, sqlite3, sys
db_path, raw = sys.argv[1], sys.argv[2]
rows = json.loads(raw)
con = sqlite3.connect(db_path)
con.execute("PRAGMA journal_mode=WAL")
con.execute("CREATE TABLE metric_keys (key TEXT PRIMARY KEY)")
con.execute("CREATE TABLE metrics (step INTEGER, key TEXT, value_real REAL)")
con.executemany("INSERT INTO metric_keys (key) VALUES (?)", [("loss/loss",), ("learning_rate",)])
for step, loss, lr in rows:
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (step, "loss/loss", loss))
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (step, "learning_rate", lr))
con.commit()
con.close()
`
  execFileSync(findPython(), ['-c', script, dbPath, JSON.stringify(rows)], { stdio: 'pipe' })
}

interface AiToolkitFixtureOpts {
  runName: string
  linear?: number
  linearAlpha?: number
  batchSize?: number
  gradAccum?: number
  gradAccumSteps?: number
  steps?: number
  lr?: number
  optimizer?: string
  weightDecay?: number
  useEma?: boolean
  resolution?: number | number[]
  numRepeats?: number
  secondDataset?: boolean
  guidanceScale?: number
  lossBase?: number
  spikeStep?: number
  sampleSize?: [number, number]
  prompts?: [string, string]
}

function writeAiToolkitRun(runDir: string, opts: AiToolkitFixtureOpts): void {
  const samplesDir = path.join(runDir, 'samples')
  fs.mkdirSync(samplesDir, { recursive: true })
  const linear = opts.linear ?? 16
  const linearAlpha = opts.linearAlpha ?? 16
  const batchSize = opts.batchSize ?? 1
  const steps = opts.steps ?? 2000
  const lr = opts.lr ?? 0.0001
  const optimizer = opts.optimizer ?? 'adamw8bit'
  const resArr = Array.isArray(opts.resolution) ? opts.resolution : [opts.resolution ?? 1024]
  const lossBase = opts.lossBase ?? 0.46
  const prompts = opts.prompts ?? [
    'batch1 studio portrait in warm rim light',
    'batch1 ceramic vessel on slate table',
  ]

  const lines = [
    'job: extension',
    'config:',
    `  name: ${JSON.stringify(opts.runName)}`,
    '  process:',
    '    - type: sd_trainer',
    '      network:',
    '        type: lora',
    `        linear: ${linear}`,
    `        linear_alpha: ${linearAlpha}`,
    '      datasets:',
    '        - folder_path: "/nonexistent/placeholder"',
    `          resolution: [${resArr.join(', ')}]`,
    ...(opts.numRepeats != null ? [`          num_repeats: ${opts.numRepeats}`] : []),
    ...(opts.secondDataset
      ? ['        - folder_path: "/nonexistent/reg"', '          resolution: [512]', '          is_reg: true']
      : []),
    '      train:',
    `        batch_size: ${batchSize}`,
    ...(opts.gradAccum != null ? [`        gradient_accumulation: ${opts.gradAccum}`] : []),
    ...(opts.gradAccumSteps != null ? [`        gradient_accumulation_steps: ${opts.gradAccumSteps}`] : []),
    `        steps: ${steps}`,
    `        lr: ${lr}`,
    `        optimizer: ${optimizer}`,
    ...(opts.weightDecay != null ? ['        optimizer_params:', `          weight_decay: ${opts.weightDecay}`] : []),
    ...(opts.useEma != null
      ? ['        ema_config:', `          use_ema: ${opts.useEma ? 'true' : 'false'}`]
      : []),
    '      model:',
    '        name_or_path: "black-forest-labs/FLUX.1-dev"',
    '        arch: flux',
    '      sample:',
    '        seed: 42',
    ...(opts.guidanceScale != null ? [`        guidance_scale: ${opts.guidanceScale}`] : []),
    '        prompts:',
    `          - ${JSON.stringify(prompts[0])}`,
    `          - ${JSON.stringify(prompts[1])}`,
    '',
  ]
  fs.writeFileSync(path.join(runDir, 'config.yaml'), lines.join('\n'), 'utf-8')

  const lossRows: Array<[number, number, number]> = []
  for (let step = 100; step <= 2000; step += 100) {
    const base = lossBase - (step / 2000) * 0.16 + ((step / 100) % 2 === 0 ? -0.006 : 0.006)
    const loss = opts.spikeStep === step ? 3.4 : Number(base.toFixed(4))
    const stepLr = Number((lr * (1 - (step / 2000) * 0.4)).toFixed(7))
    lossRows.push([step, loss, stepLr])
  }
  createLossLogDb(path.join(runDir, 'loss_log.db'), lossRows)

  fs.writeFileSync(path.join(runDir, `${opts.runName}_000001000.safetensors`), Buffer.alloc(16))
  fs.writeFileSync(path.join(runDir, `${opts.runName}.safetensors`), Buffer.alloc(16))

  const [sw, sh] = opts.sampleSize ?? [16, 16]
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000001000_0.png'), solidPngSized(sw, sh, 60, 145, 210))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000001000_1.png'), solidPngSized(sw, sh, 180, 115, 70))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000002000_0.png'), solidPngSized(sw, sh, 40, 190, 150))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000002000_1.png'), solidPngSized(sw, sh, 210, 145, 55))
}

// T1-1 & T1-2: Collapsible "What Changed (A → B)" diff strip + clickable/keyboard
// checkpoint dots synced with Sample Comparison active step halo & guide.
test('T1-1 diff strip collapse/expand/auto-hide and T1-2 clickable + keyboard chart dots', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-b1-diff-dots-${stamp}`)
  await uploadViaApi(request, ds.id, 'img_01.png')
  await uploadViaApi(request, ds.id, 'img_02.png')

  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b1-t12-'))
  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    const nameA = `b1-run-a-${stamp}`
    const nameB = `b1-run-b-${stamp}`

    writeAiToolkitRun(dirA, {
      runName: nameA,
      linear: 16,
      linearAlpha: 16,
      lr: 0.0001,
      optimizer: 'adamw8bit',
      batchSize: 1,
      lossBase: 0.56,
    })
    const resA = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirA, name: nameA },
    })
    expect(resA.status(), await resA.text()).toBe(201)
    const runA = (await resA.json()) as { id: string }

    // Add a 3rd image before importing run B so Frozen Dataset Snapshot also differs.
    await uploadViaApi(request, ds.id, 'img_03.png')
    writeAiToolkitRun(dirB, {
      runName: nameB,
      linear: 32,
      linearAlpha: 32,
      lr: 0.0002,
      optimizer: 'prodigy',
      batchSize: 2,
      lossBase: 0.32,
    })
    const resB = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: dirB, name: nameB },
    })
    expect(resB.status(), await resB.text()).toBe(201)
    const runB = (await resB.json()) as { id: string }

    await page.goto(`/datasets/${ds.id}/training`)

    // --- T1-1: What Changed (A → B) diff strip ---
    const diffStrip = page.getByTestId('training-diff-strip')
    await expect(diffStrip).toBeVisible()
    const diffToggle = diffStrip.getByTestId('training-diff-toggle')
    await expect(diffToggle).toHaveAttribute('aria-expanded', 'false')
    await expect(diffStrip.getByTestId('training-diff-body')).toHaveCount(0)
    await expect(diffStrip.locator('.training-diff-chip').first()).toBeVisible()
    await expect(diffStrip).toContainText('Learning rate:')
    await expect(diffStrip).toContainText('1e-4')
    await expect(diffStrip).toContainText('2e-4')

    // Expand to reveal both diff tables and the Show unchanged toggle.
    await diffToggle.click()
    await expect(diffToggle).toHaveAttribute('aria-expanded', 'true')
    const diffBody = diffStrip.getByTestId('training-diff-body')
    await expect(diffBody).toBeVisible()
    await expect(diffBody.locator('table.training-diff-table')).toHaveCount(2)
    await expect(diffBody).toContainText('Hyperparameters')
    await expect(diffBody).toContainText('Frozen Dataset Snapshot')
    await expect(diffBody.locator('tr.training-diff-row.is-unchanged')).toHaveCount(0)

    await diffBody.getByLabel('Show unchanged').check()
    expect(await diffBody.locator('tr.training-diff-row.is-unchanged').count()).toBeGreaterThan(0)
    await expect(diffBody).toContainText('Resolution')

    // Collapse back to 1-line summary.
    await diffToggle.click()
    await expect(diffToggle).toHaveAttribute('aria-expanded', 'false')
    await expect(diffStrip.getByTestId('training-diff-body')).toHaveCount(0)

    // Selecting the same run for A and B auto-hides the diff strip; restoring brings it back.
    const cmp = page.getByTestId('training-sample-comparison')
    const runASelect = cmp.getByLabel('Run A')
    const runBSelect = cmp.getByLabel('Run B')
    await runASelect.selectOption(runA.id)
    await runBSelect.selectOption(runA.id)
    await expect(diffStrip).toHaveCount(0)

    await runBSelect.selectOption(runB.id)
    await expect(diffStrip).toBeVisible()

    // --- T1-2: Clickable & keyboard-activatable checkpoint dots ---
    const svg = page.locator('svg.training-loss-svg')
    await expect(cmp.getByLabel('Step A')).toHaveValue('2000')
    await expect(cmp.getByLabel('Step B')).toHaveValue('2000')

    const haloA = svg.getByTestId('training-loss-active-halo-A')
    const guideA = svg.getByTestId('training-loss-active-guide-A')
    await expect(haloA).toBeVisible()
    await expect(guideA).toBeAttached()
    const initialHaloACx = await haloA.getAttribute('cx')
    const initialGuideAX1 = await guideA.getAttribute('x1')

    // Click A @ 1000 dot -> Step A updates to 1000 and active halo/guide move to step 1000.
    const dotA1000 = svg.getByTestId('training-loss-ck-A-1000')
    const dotA1000Cx = await dotA1000.locator('circle.training-ck-dot-core').getAttribute('cx')
    await dotA1000.click()
    await expect(cmp.getByLabel('Step A')).toHaveValue('1000')
    await expect(dotA1000).toHaveAttribute('aria-pressed', 'true')
    await expect(haloA).toHaveAttribute('cx', dotA1000Cx!)
    await expect(guideA).toHaveAttribute('x1', dotA1000Cx!)
    expect(await haloA.getAttribute('cx')).not.toBe(initialHaloACx)
    expect(await guideA.getAttribute('x1')).not.toBe(initialGuideAX1)

    // Switch to Step progression, then activate B @ 1000 via Enter -> jumps back to Compare A vs B.
    await cmp.getByRole('tab', { name: 'Step progression' }).click()
    await expect(cmp.getByRole('tab', { name: 'Step progression' })).toHaveAttribute('aria-selected', 'true')

    const haloB = svg.getByTestId('training-loss-active-halo-B')
    const guideB = svg.getByTestId('training-loss-active-guide-B')
    await expect(guideB).toBeAttached()
    const initialHaloBCx = await haloB.getAttribute('cx')
    const initialGuideBX1 = await guideB.getAttribute('x1')

    const dotB1000 = svg.getByTestId('training-loss-ck-B-1000')
    const dotB1000Cx = await dotB1000.locator('circle.training-ck-dot-core').getAttribute('cx')
    await dotB1000.focus()
    await dotB1000.press('Enter')

    await expect(cmp.getByRole('tab', { name: 'Compare A vs B' })).toHaveAttribute('aria-selected', 'true')
    await expect(cmp.getByLabel('Step B')).toHaveValue('1000')
    await expect(dotB1000).toHaveAttribute('aria-pressed', 'true')
    await expect(haloB).toHaveAttribute('cx', dotB1000Cx!)
    await expect(guideB).toHaveAttribute('x1', dotB1000Cx!)
    expect(await haloB.getAttribute('cx')).not.toBe(initialHaloBCx)
    expect(await guideB.getAttribute('x1')).not.toBe(initialGuideBX1)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// T1-3: Default EMA smoothing threshold (>=20 vs <20 pts), p5-p95 spike clipping + SVG clipPath,
// right-axis LR overlay, and Steps/Epochs/Samples X-axis switching + disabled tooltips.
test('T1-3 loss chart smoothing defaults, spike clip, LR overlay, and X-axis modes', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const dsFull = await createDatasetViaApi(request, `e2e-train-b1-t13-full-${stamp}`)
  await uploadViaApi(request, dsFull.id, 'a.png')
  await uploadViaApi(request, dsFull.id, 'b.png')

  const dsSmall = await createDatasetViaApi(request, `e2e-train-b1-t13-small-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b1-t13-'))
  try {
    const fullDir = path.join(tmpRoot, 'full-run')
    writeAiToolkitRun(fullDir, {
      runName: `t13-full-${stamp}`,
      batchSize: 2,
      lr: 0.0001,
      spikeStep: 500,
    })
    const resFull = await request.post(`/api/v1/datasets/${dsFull.id}/training-runs`, {
      data: { trainer: 'aitoolkit', source_dir: fullDir, name: `t13-full-${stamp}` },
    })
    expect(resFull.status(), await resFull.text()).toBe(201)

    const smallDir = path.join(tmpRoot, 'small-run')
    fs.mkdirSync(smallDir, { recursive: true })
    fs.writeFileSync(path.join(smallDir, 'sample_step0500.png'), solidPng(90, 140, 210))
    const smallCsv = path.join(smallDir, 'loss.csv')
    fs.writeFileSync(
      smallCsv,
      'step,loss\n100,0.48\n200,0.42\n300,0.38\n400,0.35\n500,0.31\n',
      'utf-8',
    )
    const resSmall = await request.post(`/api/v1/datasets/${dsSmall.id}/training-runs`, {
      data: {
        trainer: 'generic',
        source_dir: smallDir,
        step_regex: 'step(\\d+)',
        loss_csv_path: smallCsv,
        name: `t13-small-${stamp}`,
      },
    })
    expect(resSmall.status(), await resSmall.text()).toBe(201)

    // 20-point run: default smoothing is ema85, Clip spikes, LR overlay, and all X-axis modes work.
    await page.goto(`/datasets/${dsFull.id}/training`)
    const chart = page.getByTestId('training-loss-chart')
    const svg = chart.locator('svg.training-loss-svg')
    await expect(chart.getByTestId('training-loss-smoothing')).toHaveValue('ema85')
    await expect(svg.getByTestId('training-loss-curve-A')).toBeVisible()
    await expect(svg.getByTestId('training-loss-raw-A')).toBeVisible()
    expect(await svg.getByTestId('training-loss-curve-A').getAttribute('points')).not.toBe(
      await svg.getByTestId('training-loss-raw-A').getAttribute('points'),
    )

    // Clip spikes (p5-p95) enables caption, lowers Y-axis ceiling, and keeps checkpoint dots visible.
    const yTickTexts = async () =>
      svg.locator('text[text-anchor="end"]').allTextContents().then((ts) => ts.map(Number).filter(Number.isFinite))
    const maxYBefore = Math.max(...(await yTickTexts()))
    await expect(chart.getByTestId('training-loss-clip-caption')).toHaveCount(0)
    const clipToggle = chart.getByTestId('training-loss-clip-toggle')
    await clipToggle.click()
    await expect(clipToggle).toHaveAttribute('aria-pressed', 'true')
    await expect(chart.getByTestId('training-loss-clip-caption')).toHaveText('Y clipped p5–p95')
    const maxYAfter = Math.max(...(await yTickTexts()))
    expect(maxYAfter).toBeLessThan(maxYBefore / 2)
    await expect(svg.getByTestId('training-loss-ck-A-1000')).toBeVisible()
    await expect(svg.getByTestId('training-loss-ck-A-2000')).toBeVisible()
    await expect(svg.getByTestId('training-loss-active-halo-A')).toBeVisible()

    // LR toggle renders right Y-axis and dotted LR polyline.
    await expect(svg.getByTestId('training-loss-lr-axis')).toHaveCount(0)
    const lrToggle = chart.getByTestId('training-loss-lr-toggle')
    await lrToggle.click()
    await expect(lrToggle).toHaveAttribute('aria-pressed', 'true')
    await expect(svg.getByTestId('training-loss-lr-axis')).toBeVisible()
    await expect(svg.getByTestId('training-loss-lr-A')).toBeVisible()

    // X-axis switches between Steps, Epochs, and Samples.
    const xAxis = chart.getByTestId('training-loss-xaxis')
    const stepsBtn = xAxis.getByRole('button', { name: 'Steps' })
    const epochsBtn = xAxis.getByRole('button', { name: 'Epochs' })
    const samplesBtn = xAxis.getByRole('button', { name: 'Samples' })
    await expect(stepsBtn).toHaveAttribute('aria-pressed', 'true')
    await expect(epochsBtn).toBeEnabled()
    await expect(samplesBtn).toBeEnabled()

    await epochsBtn.click()
    await expect(epochsBtn).toHaveAttribute('aria-pressed', 'true')
    await expect(svg.getByTestId('training-loss-epochs-approx')).toHaveText('Epochs (approx.)')
    await samplesBtn.click()
    await expect(samplesBtn).toHaveAttribute('aria-pressed', 'true')
    // batch_size=2 at max step 2000 -> 4,000 samples on the X-axis.
    await expect(svg).toContainText('4,000')
    await stepsBtn.click()
    await expect(stepsBtn).toHaveAttribute('aria-pressed', 'true')

    // <20-point run without batch_size/epoch: default smoothing is raw, Epochs & Samples disabled with tooltips.
    await page.goto(`/datasets/${dsSmall.id}/training`)
    await expect(chart.getByTestId('training-loss-smoothing')).toHaveValue('raw')
    await expect(svg.getByTestId('training-loss-curve-A')).toBeVisible()
    await expect(svg.getByTestId('training-loss-raw-A')).toHaveCount(0)
    await expect(epochsBtn).toBeDisabled()
    await expect(samplesBtn).toBeDisabled()
    await expect(epochsBtn).toHaveAttribute('title', /Requires/)
    await expect(samplesBtn).toHaveAttribute('title', /Requires batch size/)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// T1-4: Hot Culprits strip is collapsed by default, expands via toggle, and clicking
// a culprit card opens image-detail in Split View.
test('T1-4 Hot Culprits strip collapses by default, expands, and opens Split View image-detail', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-b1-t14-${stamp}`)
  const culpritFilename = 'culprit_seed.png'
  await uploadViaApi(request, ds.id, culpritFilename)
  const imgs = (await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()) as Array<{
    id: string
    filename: string
  }>
  const culpritImg = imgs.find((i) => i.filename === culpritFilename)!
  expect(culpritImg).toBeTruthy()

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b1-t14-'))
  try {
    fs.writeFileSync(path.join(tmpDir, 'sample_step0500.png'), solidPng(75, 165, 200))
    const createRes = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: tmpDir, step_regex: 'step(\\d+)', name: `t14-run-${stamp}` },
    })
    expect(createRes.status(), await createRes.text()).toBe(201)
    const run = (await createRes.json()) as { id: string }

    await page.route(`**/api/v1/training-runs/${run.id}`, async (route) => {
      if (route.request().method() === 'GET') {
        const resp = await route.fetch()
        const detail = (await resp.json()) as {
          checkpoints: Array<{ samples: Array<Record<string, unknown>> }>
        }
        for (const ck of detail.checkpoints) {
          for (const sample of ck.samples) {
            sample.nn_image_id = culpritImg.id
            sample.nn_cosine = 0.91
            sample.nn_flagged = true
          }
        }
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(detail) })
        return
      }
      await route.continue()
    })

    await page.goto(`/datasets/${ds.id}/training`)
    await page.getByTitle('Enter split view').click()
    await page.getByTitle('Split horizontal (side by side)').click()
    const leftPane = page.getByTestId('pane-leaf').nth(0)
    const rightPane = page.getByTestId('pane-leaf').nth(1)
    await rightPane.locator('select').first().selectOption('stats')

    const strip = leftPane.getByTestId('training-hot-culprits')
    await expect(strip).toBeVisible()
    const toggle = strip.getByTestId('training-hot-culprits-toggle')
    await expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await expect(strip.getByTestId('training-hot-culprits-list')).toHaveCount(0)

    await toggle.click()
    await expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const list = strip.getByTestId('training-hot-culprits-list')
    await expect(list).toBeVisible()
    const card = list.locator('button.training-culprits-card').first()
    await expect(card).toContainText('cos 0.91')
    await expect
      .poll(() => card.locator('img').evaluate((el: HTMLImageElement) => el.naturalWidth))
      .toBeGreaterThan(0)

    await card.click()
    await expect(rightPane.getByRole('button', { name: 'Back' })).toBeVisible({ timeout: 15_000 })
    await expect(rightPane.getByText(culpritFilename).first()).toBeVisible()
    await expect(leftPane.getByTestId('training-hot-culprits')).toBeVisible()

    await page.unroute(`**/api/v1/training-runs/${run.id}`)
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

// T1-5: SampleZoomModal Hold-Space & pointer-hold A/B flicker, note-editor Space guard,
// and inline 50/50 culprit split disabling Space peek.
test('T1-5 SampleZoomModal Space peek, pointer-hold peek, note Space guard, and culprit split', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-b1-t15-${stamp}`)
  const culpritFilename = 'zoom_culprit.png'
  await uploadViaApi(request, ds.id, culpritFilename)
  const imgs = (await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()) as Array<{
    id: string
    filename: string
  }>
  const culpritImg = imgs.find((i) => i.filename === culpritFilename)!
  expect(culpritImg).toBeTruthy()

  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b1-t15-'))
  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    writeAiToolkitRun(dirA, { runName: `t15-a-${stamp}`, lossBase: 0.52 })
    writeAiToolkitRun(dirB, { runName: `t15-b-${stamp}`, lossBase: 0.34 })

    const runIds: string[] = []
    for (const [dir, name] of [
      [dirA, `t15-a-${stamp}`],
      [dirB, `t15-b-${stamp}`],
    ]) {
      const r = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
        data: { trainer: 'aitoolkit', source_dir: dir, name },
      })
      expect(r.status(), await r.text()).toBe(201)
      runIds.push(((await r.json()) as { id: string }).id)
    }

    await page.route('**/api/v1/training-runs/*', async (route) => {
      const url = route.request().url()
      if (route.request().method() === 'GET' && runIds.some((id) => url.endsWith(`/training-runs/${id}`))) {
        const resp = await route.fetch()
        const detail = (await resp.json()) as {
          checkpoints: Array<{ samples: Array<Record<string, unknown>> }>
        }
        for (const ck of detail.checkpoints) {
          for (const sample of ck.samples) {
            sample.nn_image_id = culpritImg.id
            sample.nn_cosine = 0.93
            sample.nn_flagged = true
          }
        }
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(detail) })
        return
      }
      await route.continue()
    })

    await page.goto(`/datasets/${ds.id}/training`)
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.locator('button[title="Click to zoom"]').first().click()
    const zoomDialog = page.getByRole('dialog')
    await expect(zoomDialog).toBeVisible()

    const stageBadge = zoomDialog.getByTestId('sample-zoom-stage-badge')
    const peekBtn = zoomDialog.getByTestId('sample-zoom-peek-btn')
    await expect(stageBadge).toHaveText('A @2000')
    await expect(peekBtn).toBeEnabled()

    // Holding Space immediately after opening (keydown -> keyup) swaps badge and visible image A -> B -> A.
    const primaryImg = zoomDialog.getByTestId('sample-zoom-primary-img')
    const pairedImg = zoomDialog.getByTestId('sample-zoom-paired-img')
    await expect(primaryImg).toHaveAttribute('aria-hidden', 'false')
    await expect(pairedImg).toHaveAttribute('aria-hidden', 'true')
    await page.keyboard.down('Space')
    await expect(stageBadge).toHaveText('B @2000')
    await expect(peekBtn).toHaveAttribute('aria-pressed', 'true')
    await expect(primaryImg).toHaveAttribute('aria-hidden', 'true')
    await expect(pairedImg).toHaveAttribute('aria-hidden', 'false')
    await page.keyboard.up('Space')
    await expect(stageBadge).toHaveText('A @2000')
    await expect(peekBtn).toHaveAttribute('aria-pressed', 'false')
    await expect(primaryImg).toHaveAttribute('aria-hidden', 'false')
    await expect(pairedImg).toHaveAttribute('aria-hidden', 'true')

    // Pointer-holding sample-zoom-peek-btn swaps badge and image A -> B -> A.
    const peekBox = (await peekBtn.boundingBox())!
    await page.mouse.move(peekBox.x + peekBox.width / 2, peekBox.y + peekBox.height / 2)
    await page.mouse.down()
    await expect(stageBadge).toHaveText('B @2000')
    await expect(pairedImg).toHaveAttribute('aria-hidden', 'false')
    await page.mouse.up()
    await expect(stageBadge).toHaveText('A @2000')
    await expect(primaryImg).toHaveAttribute('aria-hidden', 'false')

    // Pressing Space while focused inside checkpoint note types a space instead of peeking.
    const note = zoomDialog.getByTestId('sample-zoom-checkpoint-note')
    await note.click()
    await note.pressSequentially('hi')
    await page.keyboard.down('Space')
    await expect(stageBadge).toHaveText('A @2000')
    await page.keyboard.up('Space')
    await note.pressSequentially('there')
    await expect(note).toHaveValue('hi there')
    await note.press('Escape')

    // Toggling Compare culprit shows 50/50 split stage and disables Space peek (with disabled styling).
    const culpritToggle = zoomDialog.getByTestId('sample-zoom-culprit-toggle')
    await culpritToggle.click()
    await expect(culpritToggle).toHaveAttribute('aria-pressed', 'true')
    await expect(zoomDialog.getByTestId('sample-zoom-culprit-split')).toBeVisible()
    await expect(zoomDialog.getByTestId('sample-zoom-culprit-badge')).toContainText('cos 0.93')
    await expect
      .poll(() => zoomDialog.getByTestId('sample-zoom-culprit-img').evaluate((el: HTMLImageElement) => el.naturalWidth))
      .toBeGreaterThan(0)
    await expect(peekBtn).toBeDisabled()
    const disabledStyle = await peekBtn.evaluate((el) => {
      const s = getComputedStyle(el)
      return { opacity: Number(s.opacity), cursor: s.cursor }
    })
    expect(disabledStyle.opacity).toBeLessThan(0.7)
    expect(disabledStyle.cursor).toBe('not-allowed')

    await zoomDialog.focus()
    await page.keyboard.down('Space')
    await expect(peekBtn).toHaveAttribute('aria-pressed', 'false')
    await expect(stageBadge).toHaveText('A @2000')
    await page.keyboard.up('Space')

    await culpritToggle.click()
    await expect(zoomDialog.getByTestId('sample-zoom-culprit-split')).toHaveCount(0)
    await expect(peekBtn).toBeEnabled()

    await page.unroute('**/api/v1/training-runs/*')
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// Review regressions (Findings 1–5, 8–10): close dots, integer epochs CSV, nested/fractional diff,
// Kohya train_batch_size, AI-Toolkit grad_accum_steps / num_repeats / multi-res, short+long EMA, Swap.
test('Batch 1 review regressions: close dots, epochs/samples math, nested diff, and Swap persistence', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-b1-rev1-${stamp}`)
  for (let i = 1; i <= 4; i++) await uploadViaApi(request, ds.id, `img_${i}.png`)

  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b1-rev1-'))
  try {
    const dirA = path.join(tmpRoot, 'close-a')
    const dirB = path.join(tmpRoot, 'close-b')
    writeAiToolkitRun(dirA, {
      runName: `rev-a-${stamp}`,
      linearAlpha: 16,
      batchSize: 1,
      gradAccumSteps: 4,
      numRepeats: 10,
      weightDecay: 0.0001,
      useEma: true,
      guidanceScale: 4,
      lossBase: 0.45,
    })
    writeAiToolkitRun(dirB, {
      runName: `rev-b-${stamp}`,
      linearAlpha: 0.5,
      batchSize: 1,
      gradAccumSteps: 4,
      numRepeats: 10,
      weightDecay: 0.01,
      useEma: false,
      guidanceScale: 7,
      secondDataset: true,
      lossBase: 0.462,
    })

    for (const [dir, name] of [
      [dirA, `rev-a-${stamp}`],
      [dirB, `rev-b-${stamp}`],
    ]) {
      const r = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
        data: { trainer: 'aitoolkit', source_dir: dir, name },
      })
      expect(r.status(), await r.text()).toBe(201)
    }

    await page.goto(`/datasets/${ds.id}/training`)

    // Findings 3 & 4: nested optimizer_params/ema_config, sample.guidance_scale, 2nd dataset, fractional alpha.
    const diffStrip = page.getByTestId('training-diff-strip')
    await expect(diffStrip).toBeVisible()
    await expect(diffStrip).not.toContainText('No differences')
    await diffStrip.getByTestId('training-diff-toggle').click()
    const diffBody = diffStrip.getByTestId('training-diff-body')
    await expect(diffBody).toContainText('LoRA alpha')
    await expect(diffBody).toContainText('0.5')
    await expect(diffBody).toContainText('Optimizer params weight decay')
    await expect(diffBody).toContainText('Ema config use ema')
    await expect(diffBody).toContainText('Sample guidance scale')
    await expect(diffBody).toContainText('Datasets')

    // Finding 1: clicking run A's dot when A and B are ~0.012 loss apart updates Step A, not Step B.
    const cmp = page.getByTestId('training-sample-comparison')
    const svg = page.locator('svg.training-loss-svg')
    const dotA1000 = svg.getByTestId('training-loss-ck-A-1000')
    await dotA1000.click()
    await expect(cmp.getByLabel('Step A')).toHaveValue('1000')
    await expect(cmp.getByLabel('Step B')).toHaveValue('2000')

    // Findings 5b, 5c, 10: AI-Toolkit ignores gradient_accumulation_steps (Samples=2,000, not 8,000);
    // multi-dataset run B disables computed Epochs; Swap keeps Raw and Samples.
    const chart = page.getByTestId('training-loss-chart')
    const xAxis = chart.getByTestId('training-loss-xaxis')
    await expect(xAxis.getByRole('button', { name: 'Epochs' })).toBeDisabled()
    await expect(xAxis.getByRole('button', { name: 'Epochs' })).toHaveAttribute('title', /multi-dataset/)
    await xAxis.getByRole('button', { name: 'Samples' }).click()
    await expect(svg).toContainText('2,000')
    await expect(svg).not.toContainText('8,000')

    await chart.getByTestId('training-loss-smoothing').selectOption('raw')
    await cmp.getByRole('button', { name: 'Swap A and B' }).click()
    await expect(chart.getByTestId('training-loss-smoothing')).toHaveValue('raw')
    await expect(xAxis.getByRole('button', { name: 'Samples' })).toHaveAttribute('aria-pressed', 'true')

    // Findings 2, 5a, 9: integer epoch CSV spreads across X; Kohya train_batch_size enables Samples;
    // short (<20pt) run beside 20pt run defaults to Raw.
    const dsGen = await createDatasetViaApi(request, `e2e-train-b1-rev-gen-${stamp}`)
    await uploadViaApi(request, dsGen.id, 'g1.png')
    const genDir = path.join(tmpRoot, 'gen-int-ep')
    fs.mkdirSync(genDir, { recursive: true })
    fs.writeFileSync(path.join(genDir, 'sample_step0050.png'), solidPng(100, 140, 200))
    const csvRows = ['step,loss,epoch']
    for (let i = 0; i < 30; i++) csvRows.push(`${(i + 1) * 10},${(0.5 - i * 0.01).toFixed(4)},${Math.floor(i / 10) + 1}`)
    const csvPath = path.join(genDir, 'loss.csv')
    fs.writeFileSync(csvPath, `${csvRows.join('\n')}\n`, 'utf-8')
    const cfgPath = path.join(genDir, 'kohya.json')
    fs.writeFileSync(cfgPath, JSON.stringify({ train_batch_size: 4, max_train_steps: 300 }), 'utf-8')

    const rGen = await request.post(`/api/v1/datasets/${dsGen.id}/training-runs`, {
      data: {
        trainer: 'generic',
        source_dir: genDir,
        step_regex: 'step(\\d+)',
        loss_csv_path: csvPath,
        config_path: cfgPath,
        name: `gen-int-ep-${stamp}`,
      },
    })
    expect(rGen.status(), await rGen.text()).toBe(201)

    await page.goto(`/datasets/${dsGen.id}/training`)
    const genXAxis = chart.getByTestId('training-loss-xaxis')
    await expect(genXAxis.getByRole('button', { name: 'Samples' })).toBeEnabled()
    await genXAxis.getByRole('button', { name: 'Epochs' }).click()
    await expect(svg.getByTestId('training-loss-epochs-approx')).toHaveCount(0)
    const ptsAttr = (await svg.getByTestId('training-loss-curve-A').getAttribute('points')) ?? ''
    const xs = new Set(ptsAttr.trim().split(/\s+/).map((pair) => pair.split(',')[0]))
    expect(xs.size).toBeGreaterThan(20)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// Review regressions (Findings 6, 7, 11, 12): Space after mouse click, keyboard Peek button,
// differing-height zoom peek stability, >8 Hot Culprits count, and reworded hint.
test('Batch 1 review regressions: zoom Space after click, differing-height peek, and >8 Hot Culprits', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-b1-rev2-${stamp}`)
  await uploadViaApi(request, ds.id, 'seed.png')

  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-b1-rev2-'))
  try {
    const dirA = path.join(tmpRoot, 'tall-a')
    const dirB = path.join(tmpRoot, 'tall-b')
    writeAiToolkitRun(dirA, { runName: `zoom-a-${stamp}`, sampleSize: [512, 512] })
    writeAiToolkitRun(dirB, { runName: `zoom-b-${stamp}`, sampleSize: [512, 768] })

    const runIds: string[] = []
    for (const [dir, name] of [
      [dirA, `zoom-a-${stamp}`],
      [dirB, `zoom-b-${stamp}`],
    ]) {
      const r = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
        data: { trainer: 'aitoolkit', source_dir: dir, name },
      })
      expect(r.status(), await r.text()).toBe(201)
      runIds.push(((await r.json()) as { id: string }).id)
    }

    // Inject 12 distinct culprit image ids across checkpoints to test Finding 11 ("8 of 12").
    await page.route('**/api/v1/training-runs/*', async (route) => {
      const url = route.request().url()
      if (route.request().method() === 'GET' && runIds.some((id) => url.endsWith(`/training-runs/${id}`))) {
        const resp = await route.fetch()
        const detail = (await resp.json()) as {
          id: string
          checkpoints: Array<{ step: number; samples: Array<Record<string, unknown>> }>
        }
        const runIdx = runIds.indexOf(detail.id)
        const baseSamples = detail.checkpoints[0]?.samples ?? []
        if (runIdx === 0 && baseSamples.length > 0) {
          detail.checkpoints[0].samples = Array.from({ length: 12 }, (_, k) => ({
            ...baseSamples[0],
            id: `${baseSamples[0].id as string}-${k}`,
            prompt_index: k,
            nn_image_id: `00000000-0000-4000-8000-${String(k + 1).padStart(12, '0')}`,
            nn_cosine: Number((0.86 + k * 0.008).toFixed(3)),
            nn_flagged: k >= 9,
          }))
        }
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(detail) })
        return
      }
      await route.continue()
    })

    await page.goto(`/datasets/${ds.id}/training`)

    // Findings 11 & 12: "8 of 12" badge and reworded hint.
    const culprits = page.getByTestId('training-hot-culprits')
    await expect(culprits).toBeVisible()
    await expect(culprits).toContainText('8 of 12')
    await expect(culprits).toContainText('Click an image to inspect it')
    await expect(culprits).not.toContainText('inspect in split view')

    await page.unroute('**/api/v1/training-runs/*')
    await page.reload()

    // Findings 6 & 7: differing-height samples (512x512 vs 512x768) in zoom modal.
    await page.setViewportSize({ width: 1280, height: 1000 })
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.locator('button[title="Click to zoom"]').first().click()
    const zoomDialog = page.getByRole('dialog')
    await expect(zoomDialog).toBeVisible()

    const stageBadge = zoomDialog.getByTestId('sample-zoom-stage-badge')
    const peekBtn = zoomDialog.getByTestId('sample-zoom-peek-btn')
    const counter = zoomDialog.getByTestId('sample-zoom-counter')

    // Click Next with mouse, then hold Space -> peeks B instead of advancing to 3 / 4.
    await zoomDialog.getByRole('button', { name: 'Next sample' }).click()
    await expect(counter).toHaveText('2 / 4')
    await page.keyboard.down('Space')
    await expect(stageBadge).toHaveText('A @2000')
    await page.keyboard.up('Space')
    await expect(counter).toHaveText('2 / 4')
    await expect(stageBadge).toHaveText('B @2000')

    // Tab/focus Peek button and hold Space -> aria-pressed becomes true.
    await peekBtn.focus()
    await page.keyboard.down('Space')
    await expect(peekBtn).toHaveAttribute('aria-pressed', 'true')
    await page.keyboard.up('Space')
    await expect(peekBtn).toHaveAttribute('aria-pressed', 'false')

    // Pointer hold on Peek button holds across differing heights without shifting dialog top.
    const topBefore = (await zoomDialog.boundingBox())!.y
    const peekBox = (await peekBtn.boundingBox())!
    await page.mouse.move(peekBox.x + peekBox.width / 2, peekBox.y + peekBox.height / 2)
    await page.mouse.down()
    await expect(stageBadge).toHaveText('A @2000')
    const topDuring = (await zoomDialog.boundingBox())!.y
    expect(Math.abs(topDuring - topBefore)).toBeLessThanOrEqual(2)
    await page.mouse.up()
    await expect(stageBadge).toHaveText('B @2000')
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

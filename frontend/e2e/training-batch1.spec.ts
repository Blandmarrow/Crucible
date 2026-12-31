import { test, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createDatasetViaApi, solidPng, uploadViaApi } from './helpers'

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')

function findPython(): string {
  const isWin = process.platform === 'win32'
  const venvPython = path.join(REPO_ROOT, 'venv', isWin ? 'Scripts' : 'bin', isWin ? 'python.exe' : 'python')
  if (fs.existsSync(venvPython)) return venvPython
  return isWin ? 'python' : 'python3'
}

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
  steps?: number
  lr?: number
  optimizer?: string
  resolution?: number
  lossBase?: number
  spikeStep?: number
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
  const resolution = opts.resolution ?? 1024
  const lossBase = opts.lossBase ?? 0.46
  const prompts = opts.prompts ?? [
    'batch1 studio portrait in warm rim light',
    'batch1 ceramic vessel on slate table',
  ]

  const yaml = [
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
    `          resolution: [${resolution}]`,
    '      train:',
    `        batch_size: ${batchSize}`,
    `        steps: ${steps}`,
    `        lr: ${lr}`,
    `        optimizer: ${optimizer}`,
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

  fs.writeFileSync(path.join(samplesDir, '1700000000000__000001000_0.png'), solidPng(60, 145, 210))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000001000_1.png'), solidPng(180, 115, 70))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000002000_0.png'), solidPng(40, 190, 150))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000002000_1.png'), solidPng(210, 145, 55))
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

    // Clip spikes (p5-p95) enables caption and SVG <clipPath>.
    await expect(chart.getByTestId('training-loss-clip-caption')).toHaveCount(0)
    const clipToggle = chart.getByTestId('training-loss-clip-toggle')
    await clipToggle.click()
    await expect(clipToggle).toHaveAttribute('aria-pressed', 'true')
    await expect(chart.getByTestId('training-loss-clip-caption')).toHaveText('Y clipped p5–p95')
    await expect(svg.locator('defs clipPath')).toHaveCount(1)
    const clipId = await svg.locator('defs clipPath').getAttribute('id')
    expect(clipId).toBeTruthy()
    await expect(svg.locator(`g[clip-path="url(#${clipId})"]`)).toHaveCount(1)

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
    await expect(samplesBtn).toHaveAttribute('title', /Requires batch_size/)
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

    // Holding Space immediately after opening (keydown -> keyup) swaps badge A -> B -> A.
    await page.keyboard.down('Space')
    await expect(stageBadge).toHaveText('B @2000')
    await expect(peekBtn).toHaveAttribute('aria-pressed', 'true')
    await page.keyboard.up('Space')
    await expect(stageBadge).toHaveText('A @2000')
    await expect(peekBtn).toHaveAttribute('aria-pressed', 'false')

    // Pointer-holding sample-zoom-peek-btn swaps badge A -> B -> A.
    const peekBox = (await peekBtn.boundingBox())!
    await page.mouse.move(peekBox.x + peekBox.width / 2, peekBox.y + peekBox.height / 2)
    await page.mouse.down()
    await expect(stageBadge).toHaveText('B @2000')
    await page.mouse.up()
    await expect(stageBadge).toHaveText('A @2000')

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

    // Toggling Compare culprit shows 50/50 split stage and disables Space peek.
    const culpritToggle = zoomDialog.getByTestId('sample-zoom-culprit-toggle')
    await culpritToggle.click()
    await expect(culpritToggle).toHaveAttribute('aria-pressed', 'true')
    await expect(zoomDialog.getByTestId('sample-zoom-culprit-split')).toBeVisible()
    await expect(zoomDialog.getByTestId('sample-zoom-culprit-badge')).toContainText('cos 0.93')
    await expect
      .poll(() => zoomDialog.getByTestId('sample-zoom-culprit-img').evaluate((el: HTMLImageElement) => el.naturalWidth))
      .toBeGreaterThan(0)
    await expect(peekBtn).toBeDisabled()

    await zoomDialog.focus()
    await page.keyboard.down('Space')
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

import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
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

function createLossLogDb(
  dbPath: string,
  rows: Array<[number, number, number]>,
  includeAux = false,
): void {
  const script = `
import json, sqlite3, sys
db_path, raw, include_aux = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
rows = json.loads(raw)
con = sqlite3.connect(db_path)
con.execute("PRAGMA journal_mode=WAL")
con.execute("CREATE TABLE metric_keys (key TEXT PRIMARY KEY)")
con.execute("CREATE TABLE metrics (step INTEGER, key TEXT, value_real REAL)")
keys = [("loss/loss",), ("learning_rate",)]
if include_aux:
    keys.extend([("loss/normal",), ("loss/preservation",)])
con.executemany("INSERT INTO metric_keys (key) VALUES (?)", keys)
for step, loss, lr in rows:
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (step, "loss/loss", loss))
    con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (step, "learning_rate", lr))
    if include_aux:
        pres = round(loss * 0.015, 6)
        norm = round(loss - pres, 6)
        con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (step, "loss/normal", norm))
        con.execute("INSERT INTO metrics (step, key, value_real) VALUES (?, ?, ?)", (step, "loss/preservation", pres))
con.commit()
con.close()
`
  execFileSync(findPython(), ['-c', script, dbPath, JSON.stringify(rows), includeAux ? '1' : '0'], { stdio: 'pipe' })
}

async function runPlainExportViaApi(
  request: APIRequestContext,
  datasetId: string,
  outDir: string,
): Promise<void> {
  const res = await request.post('/api/v1/export/plain', {
    data: { dataset_id: datasetId, output_dir: outDir },
  })
  expect(res.status(), await res.text()).toBe(200)
  const { job_id } = (await res.json()) as { job_id: string }
  await expect
    .poll(
      async () => {
        const jr = await request.get(`/api/v1/jobs/${job_id}`)
        expect(jr.status()).toBe(200)
        return ((await jr.json()) as { status: string }).status
      },
      { timeout: 20_000 },
    )
    .toBe('completed')
  expect(fs.existsSync(path.join(outDir, '.crucible-export.json'))).toBe(true)
}

function writeAiToolkitFixture(
  runDir: string,
  exportDir: string,
  runName: string,
  prompts: [string, string] = [
    'e2efox studio portrait in soft cyan light',
    'e2efox ceramic sculpture on slate bench',
  ],
  includeAuxLoss = false,
): void {
  const samplesDir = path.join(runDir, 'samples')
  fs.mkdirSync(samplesDir, { recursive: true })

  const yaml = [
    'job: extension',
    'config:',
    `  name: ${JSON.stringify(runName)}`,
    '  process:',
    '    - type: sd_trainer',
    '      trigger_word: "e2efox"',
    '      network:',
    '        type: lora',
    '        linear: 16',
    '        linear_alpha: 16',
    '      datasets:',
    `        - folder_path: ${JSON.stringify(exportDir)}`,
    '          resolution: [1024]',
    '      train:',
    '        batch_size: 1',
    '        steps: 2000',
    '        lr: 0.0001',
    '        optimizer: adamw8bit',
    '      model:',
    '        name_or_path: "black-forest-labs/FLUX.1-dev"',
    '        arch: flux',
    '      sample:',
    '        seed: 42',
    '        walk_seed: true',
    '        prompts:',
    `          - ${JSON.stringify(prompts[0])}`,
    `          - ${JSON.stringify(prompts[1])}`,
    '',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), yaml, 'utf-8')

  const lossRows: Array<[number, number, number]> = []
  for (let step = 100; step <= 2000; step += 100) {
    const loss = Number((0.46 - (step / 2000) * 0.24 + ((step / 100) % 2 === 0 ? -0.008 : 0.006)).toFixed(4))
    lossRows.push([step, loss, 0.0001])
  }
  createLossLogDb(path.join(runDir, 'loss_log.db'), lossRows, includeAuxLoss)

  fs.writeFileSync(path.join(runDir, `${runName}_000001000.safetensors`), Buffer.alloc(16))
  fs.writeFileSync(path.join(runDir, `${runName}.safetensors`), Buffer.alloc(16))

  fs.writeFileSync(path.join(samplesDir, '1700000000000__000001000_0.png'), solidPng(60, 145, 210))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000001000_1.png'), solidPng(180, 115, 70))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000002000_0.png'), solidPng(40, 190, 150))
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000002000_1.png'), solidPng(210, 145, 55))
}

async function switchDatasetViaSidebar(page: Page, datasetName: string): Promise<void> {
  await page.getByTestId('sidebar-dataset-switcher').click()
  const popover = page.getByTestId('sidebar-dataset-switcher-popover')
  await expect(popover).toBeVisible()
  await popover.getByRole('button', { name: new RegExp(datasetName) }).click()
}

test('Sidebar navigation under Ship & Iterate, Training breadcrumb, empty state, and ? Guide popover', async ({
  page,
  request,
}) => {
  const ds = await createDatasetViaApi(request, `e2e-train-empty-${Date.now()}`)

  await page.goto(`/datasets/${ds.id}/stats`)
  await expect(page.getByTestId('sidebar-group-ship')).toBeVisible()
  const trainingLink = page.getByTestId('sidebar-training-link')
  await expect(trainingLink).toBeVisible()

  await trainingLink.click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/training$`))
  await expect(page.locator('.crumbs .here')).toHaveText('Training')
  await expect(page.getByTestId('training-empty-state')).toBeVisible()

  await page.getByRole('button', { name: 'About Training' }).click()
  const guide = page.getByRole('dialog', { name: 'Tracking LoRA training runs' })
  await expect(guide).toBeVisible()
  await expect(guide).toContainText('.crucible-export.json')
  await guide.getByRole('button', { name: 'Close guide' }).click()
  await expect(guide).toHaveCount(0)
})

test('Notes-only run creation, inline run notes persistence, and Edit Run modal', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-notes-${stamp}`)
  const initialName = `flux-notes-v1-${stamp}`
  const renamed = `flux-notes-v2-${stamp}`
  const updatedNote = 'LR 1e-4 converged cleanly by step 1200'

  await page.goto(`/datasets/${ds.id}/training`)
  await expect(page.getByTestId('training-empty-state')).toBeVisible()

  await page.getByTestId('training-import-btn').click()
  const modal = page.getByTestId('import-run-modal')
  await expect(modal).toBeVisible()

  await modal.getByRole('tab', { name: 'Notes-Only Run' }).click()
  await modal.getByTestId('notes-run-name').fill(initialName)
  await modal.getByLabel('Base model (optional)').fill('black-forest-labs/FLUX.1-dev')
  await modal.getByLabel('Architecture (optional)').fill('flux')
  await modal.getByTestId('notes-run-notes').fill('Initial baseline hypothesis')
  await modal.getByRole('button', { name: 'Create notes-only run' }).click()
  await expect(modal).toHaveCount(0)

  const runsPanel = page.getByTestId('training-runs-panel')
  const card = runsPanel.locator('article.training-run-card').filter({ hasText: initialName })
  await expect(card).toBeVisible()
  await expect(card.locator('.badge', { hasText: 'Notes only' })).toBeVisible()

  const noteInput = card.getByLabel('Run notes')
  await expect(noteInput).toHaveValue('Initial baseline hypothesis')
  const saveNoteResp = page.waitForResponse(
    (r) => r.request().method() === 'PATCH' && /\/api\/v1\/training-runs\//.test(r.url()),
  )
  await noteInput.fill(updatedNote)
  await noteInput.press('Enter')
  expect((await saveNoteResp).status()).toBe(200)

  await page.reload()
  const reloadedCard = page.locator('article.training-run-card').filter({ hasText: initialName })
  await expect(reloadedCard.getByLabel('Run notes')).toHaveValue(updatedNote)

  await reloadedCard.getByRole('button', { name: 'Edit' }).click()
  const editDialog = page.getByRole('dialog', { name: `Edit run — ${initialName}` })
  await expect(editDialog).toBeVisible()
  await editDialog.getByLabel('Run name *').fill(renamed)
  await editDialog.getByLabel('Status').selectOption('completed')
  await editDialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(editDialog).toHaveCount(0)

  const editedCard = page.locator('article.training-run-card').filter({ hasText: renamed })
  await expect(editedCard).toBeVisible()
  await expect(editedCard.locator('.badge', { hasText: 'Completed' })).toBeVisible()

  await page.reload()
  const persistedCard = page.locator('article.training-run-card').filter({ hasText: renamed })
  await expect(persistedCard).toBeVisible()
  await expect(persistedCard.locator('.badge', { hasText: 'Completed' })).toBeVisible()
  await expect(persistedCard.getByLabel('Run notes')).toHaveValue(updatedNote)
})

test('Preview-first AI-Toolkit import with export sidecar, loss curve, raw config, and sample comparison', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-aitk-${stamp}`)
  await uploadViaApi(request, ds.id, 'train_01.png')
  await uploadViaApi(request, ds.id, 'train_02.png')

  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-aitk-'))
  try {
    const exportDir = path.join(tmpRoot, 'plain-export')
    const runDir = path.join(tmpRoot, 'aitk-run')
    const runName = `aitk-flux-r16-${stamp}`

    await runPlainExportViaApi(request, ds.id, exportDir)
    writeAiToolkitFixture(runDir, exportDir, runName)

    await page.goto(`/datasets/${ds.id}/training`)
    await page.getByTestId('training-import-btn').click()
    const modal = page.getByTestId('import-run-modal')
    await expect(modal).toBeVisible()

    await modal.getByLabel('Output folder').fill(runDir)
    await modal.getByTestId('import-preview-btn').click()

    await expect(modal.getByText('.crucible-export.json receipt')).toBeVisible({ timeout: 15_000 })
    await expect(modal.locator('.badge', { hasText: 'Matched export' })).toBeVisible()
    await expect(modal.getByText('r16 / α16')).toBeVisible()
    await expect(modal.getByText('lr 1e-4')).toBeVisible()
    await expect(modal.getByText('adamw8bit')).toBeVisible()
    await expect(modal.getByText('Loss (loss_log.db)')).toBeVisible()
    await expect(modal.getByText('Checkpoints (2 / 2 selected)')).toBeVisible()
    await expect(modal.getByText('step 1,000')).toBeVisible()
    await expect(modal.getByText('step 2,000')).toBeVisible()

    await modal.getByRole('button', { name: 'Import run' }).click()
    await expect(modal).toHaveCount(0)

    const card = page.locator('article.training-run-card').filter({ hasText: runName })
    await expect(card).toBeVisible()
    await expect(card.locator('svg polyline')).toHaveCount(1)
    await expect(card.locator('.badge', { hasText: 'Export' })).toBeVisible()

    const lossChart = page.getByTestId('training-loss-chart')
    await expect(lossChart.getByTestId('training-loss-curve-A')).toBeVisible()
    await expect(lossChart.getByTestId('training-loss-raw-A')).toBeVisible()

    await card.getByRole('button', { name: 'Raw Config' }).click()
    const rawDialog = page.getByRole('dialog', { name: `Raw config — ${runName}` })
    await expect(rawDialog).toBeVisible()
    await expect(rawDialog.getByTestId('raw-config-privacy-badge')).toContainText('Local UI only')
    await expect(rawDialog.locator('pre')).toContainText('black-forest-labs/FLUX.1-dev')
    await rawDialog.getByRole('button', { name: 'Close', exact: true }).last().click()
    await expect(rawDialog).toHaveCount(0)

    const comparePanel = page.getByTestId('training-sample-comparison')
    await expect(comparePanel.getByRole('tab', { name: 'Compare A vs B' })).toHaveAttribute('aria-selected', 'true')
    await expect(comparePanel.getByText('e2efox studio portrait in soft cyan light')).toBeVisible()
    await expect(comparePanel.locator('img').first()).toBeVisible()
    await expect
      .poll(() => comparePanel.locator('img').first().evaluate((el: HTMLImageElement) => el.naturalWidth))
      .toBeGreaterThan(0)

    await comparePanel.getByRole('tab', { name: 'Step progression' }).click()
    await expect(comparePanel.getByTestId('checkpoint-note-1000')).toBeVisible()
    await expect(comparePanel.getByTestId('checkpoint-note-2000')).toBeVisible()
    await expect(comparePanel.locator('img')).toHaveCount(4)

    const ckNote = 'Step 1000 shows best texture fidelity without overcooking'
    const ckPatch = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && /\/api\/v1\/training-runs\/[^/]+\/checkpoints\//.test(r.url()),
    )
    await comparePanel.getByTestId('checkpoint-note-1000').fill(ckNote)
    await comparePanel.getByTestId('checkpoint-note-1000').press('Enter')
    expect((await ckPatch).status()).toBe(200)

    await page.reload()
    const reloadedCompare = page.getByTestId('training-sample-comparison')
    await reloadedCompare.getByRole('tab', { name: 'Step progression' }).click()
    await expect(reloadedCompare.getByTestId('checkpoint-note-1000')).toHaveValue(ckNote)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

test('Generic folder import with custom step regex live preview and Sync preserving checkpoint notes', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-generic-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-generic-'))
  const runName = `generic-run-${stamp}`

  try {
    fs.writeFileSync(path.join(tmpDir, 'sample_step0500.png'), solidPng(90, 120, 210))
    fs.writeFileSync(path.join(tmpDir, 'sample_step1000.png'), solidPng(120, 200, 110))

    await page.goto(`/datasets/${ds.id}/training`)
    await page.getByTestId('training-import-btn').click()
    const modal = page.getByTestId('import-run-modal')
    await expect(modal).toBeVisible()

    await modal.getByRole('tab', { name: 'Generic Folder' }).click()
    await modal.getByLabel('Output folder').fill(tmpDir)
    await modal.getByLabel('Step regex (optional)').fill('step(\\d+)')

    await expect(modal.getByText('epoch_02_step2000.webp → @2000')).toBeVisible()

    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.getByText('sample_step0500.png → @500')).toBeVisible({ timeout: 15_000 })
    await expect(modal.getByText('sample_step1000.png → @1000')).toBeVisible()
    await expect(modal.getByText('Checkpoints (2 / 2 selected)')).toBeVisible()

    await modal.getByLabel('Run name').fill(runName)
    await modal.getByRole('button', { name: 'Import run' }).click()
    await expect(modal).toHaveCount(0)

    const comparePanel = page.getByTestId('training-sample-comparison')
    await comparePanel.getByRole('tab', { name: 'Step progression' }).click()
    const preservedNote = 'Keep step 500 note across sync'
    const ckPatch = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && /\/api\/v1\/training-runs\/[^/]+\/checkpoints\//.test(r.url()),
    )
    await comparePanel.getByTestId('checkpoint-note-500').fill(preservedNote)
    await comparePanel.getByTestId('checkpoint-note-500').press('Enter')
    expect((await ckPatch).status()).toBe(200)

    fs.writeFileSync(path.join(tmpDir, 'sample_step1500.png'), solidPng(210, 160, 75))

    const card = page.locator('article.training-run-card').filter({ hasText: runName })
    await card.getByRole('button', { name: 'Sync' }).click()

    const banner = page.getByTestId('training-sync-banner')
    await expect(banner).toBeVisible({ timeout: 15_000 })
    await expect(banner).toContainText('+1 checkpoints')
    await expect(banner).toContainText('+1 samples')

    await expect(comparePanel.getByTestId('checkpoint-note-1500')).toBeVisible()
    await expect(comparePanel.getByTestId('checkpoint-note-500')).toHaveValue(preservedNote)
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('Split View, dataset switch isolation, 0-axis silence, and PM-021-safe run delete', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-train-iso-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-train-iso-b-${stamp}`)
  await uploadViaApi(request, dsA.id, 'iso_a.png')

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-iso-'))
  const runName = `iso-run-${stamp}`
  const consoleErrors: string[] = []
  const pageErrors: string[] = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (err) => pageErrors.push(err.message))

  try {
    fs.writeFileSync(path.join(tmpDir, 'sample_step0500.png'), solidPng(130, 80, 190))

    await page.goto(`/datasets/${dsA.id}/training`)
    await page.getByTestId('training-import-btn').click()
    const modal = page.getByTestId('import-run-modal')
    await modal.getByRole('tab', { name: 'Generic Folder' }).click()
    await modal.getByLabel('Output folder').fill(tmpDir)
    await modal.getByLabel('Step regex (optional)').fill('step(\\d+)')
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.getByText('Checkpoints (1 / 1 selected)')).toBeVisible({ timeout: 15_000 })
    await modal.getByLabel('Run name').fill(runName)
    await modal.getByRole('button', { name: 'Import run' }).click()
    await expect(modal).toHaveCount(0)

    const card = page.locator('article.training-run-card').filter({ hasText: runName })
    await expect(card).toBeVisible()
    // 0-axis silence: dataset has no attribute axes, so Frozen Attribute Mix bar must not render.
    await expect(card.locator('.training-mix-bar')).toHaveCount(0)
    await expect(card.getByText('Frozen Attribute Mix')).toHaveCount(0)

    // Switch via Sidebar DatasetSwitcherRow: dsB must show empty state with no leaked runs.
    await switchDatasetViaSidebar(page, dsB.name)
    await expect(page).toHaveURL(new RegExp(`/datasets/${dsB.id}/training$`))
    await expect(page.getByTestId('training-empty-state')).toBeVisible()
    await expect(page.getByTestId('training-runs-panel')).toHaveCount(0)

    // Switch back to dsA and verify Split View PaneHeader dataset switching isolates panes.
    await switchDatasetViaSidebar(page, dsA.name)
    await expect(page).toHaveURL(new RegExp(`/datasets/${dsA.id}/training$`))
    await expect(page.getByTestId('training-runs-panel')).toBeVisible()

    await page.getByTitle('Enter split view').click()
    await page.getByTitle('Split horizontal (side by side)').click()
    const leftPane = page.getByTestId('pane-leaf').nth(0)
    const rightPane = page.getByTestId('pane-leaf').nth(1)
    await expect(leftPane.getByTestId('training-runs-panel')).toBeVisible()
    await expect(rightPane.getByTestId('training-runs-panel')).toBeVisible()

    const rightDatasetSelect = rightPane
      .locator('select')
      .filter({ has: page.locator(`option[value="${dsB.id}"]`) })
    await rightDatasetSelect.selectOption(dsB.id)
    await expect(rightPane.getByTestId('training-empty-state')).toBeVisible()
    await expect(rightPane.getByTestId('training-runs-panel')).toHaveCount(0)
    await expect(leftPane.getByTestId('training-runs-panel')).toContainText(runName)

    // Exit Split View and return to dsA, ensuring sample <img> is mounted before PM-021 delete.
    await page.getByTitle('Exit split view').click()
    await page.goto(`/datasets/${dsA.id}/training`)
    await expect(page.getByTestId('training-sample-comparison').locator('img').first()).toBeVisible()

    // Intercept DELETE and verify all sample <img> elements for this run are already unmounted (PM-021).
    let sampleImgsAtDelete = -1
    await page.route('**/api/v1/training-runs/*', async (route) => {
      if (route.request().method() === 'DELETE') {
        sampleImgsAtDelete = await page.evaluate(
          () => document.querySelectorAll('img[src*="/training-runs/samples/"]').length,
        )
      }
      await route.continue()
    })

    const deleteCard = page.locator('article.training-run-card').filter({ hasText: runName })
    await deleteCard.getByRole('button', { name: 'Delete' }).click()
    const confirm = page.getByRole('dialog')
    await expect(confirm).toBeVisible()
    await expect(confirm).toContainText(`Delete "${runName}"?`)
    await confirm.getByRole('button', { name: 'Delete run' }).click()
    await expect(confirm).toHaveCount(0)
    await expect(page.getByTestId('training-empty-state')).toBeVisible({ timeout: 15_000 })
    expect(sampleImgsAtDelete).toBe(0)
    await page.unroute('**/api/v1/training-runs/*')

    expect(consoleErrors, `console errors: ${consoleErrors.join('\n')}`).toEqual([])
    expect(pageErrors, `page errors: ${pageErrors.join('\n')}`).toEqual([])
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('Two-run A/B comparison, swap, wide-viewport chart hover, differing prompts, and zoom modal', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-ab-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-ab-'))

  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    writeAiToolkitFixture(
      dirA,
      path.join(tmpRoot, 'none'),
      `run-alpha-${stamp}`,
      ['crimson fox in autumn woods', 'obsidian teapot on oak table'],
      true,
    )
    writeAiToolkitFixture(
      dirB,
      path.join(tmpRoot, 'none'),
      `run-beta-${stamp}`,
      ['cobalt whale in deep ocean', 'obsidian teapot on oak table'],
      true,
    )

    for (const [dir, name] of [
      [dirA, `run-alpha-${stamp}`],
      [dirB, `run-beta-${stamp}`],
    ]) {
      const r = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
        data: { trainer: 'aitoolkit', source_dir: dir, name },
      })
      expect(r.status(), await r.text()).toBe(201)
    }

    await page.setViewportSize({ width: 1700, height: 1000 })
    await page.goto(`/datasets/${ds.id}/training`)

    // Two loss curves rendered in A vs B chart (default EMA 0.85 draws raw + smoothed per run),
    // and wide-viewport hover crosshair matches cursor.
    const svg = page.locator('svg.training-loss-svg')
    await expect(svg).toBeVisible()
    await expect(svg.locator('polyline[data-testid^="training-loss-curve-"]')).toHaveCount(2)
    await expect(svg.locator('polyline[data-testid^="training-loss-raw-"]')).toHaveCount(2)
    await svg.scrollIntoViewIfNeeded()
    const box = (await svg.boundingBox())!
    expect(box.width).toBeGreaterThan(1000)
    const targetX = box.x + box.width * 0.72
    await page.mouse.move(targetX, box.y + box.height / 2)
    const crosshair = (await svg.locator('g[pointer-events="none"] line').boundingBox())!
    expect(Math.abs(crosshair.x - targetX)).toBeLessThanOrEqual(4)
    await expect(page.locator('.training-loss-readout')).toContainText('step')

    // Secondary loss metric toggle + picker draws dashed overlay on top of solid lines.
    const lossPanel = page.getByTestId('training-loss-panel')
    const secSelect = lossPanel.getByLabel('Secondary loss metric')
    await expect(secSelect).toHaveValue('loss_normal')
    await lossPanel.locator('input[type="checkbox"]').check()
    await expect(svg.getByTestId('training-loss-secondary-A')).toBeVisible()
    await expect(svg.getByTestId('training-loss-secondary-B')).toBeVisible()
    await expect(svg.locator('polyline')).toHaveCount(6)
    await secSelect.selectOption('loss_preservation')
    await expect(svg.getByTestId('training-loss-secondary-A')).toBeVisible()

    // Checkpoint dots use distinct darker fill token rather than matching the bright curve line.
    const ckDot = svg.getByTestId('training-loss-ck-A-1000').locator('circle.training-ck-dot-core')
    await expect(ckDot).toHaveAttribute('fill', 'var(--training-dot-a)')

    // Compare A vs B sample images expand to use available column width past the old 340px cap.
    const cmp = page.getByTestId('training-sample-comparison')
    const firstSampleImg = cmp.locator('.training-sample-stage img').first()
    await expect(firstSampleImg).toBeVisible()
    const sampleBox = (await firstSampleImg.boundingBox())!
    expect(sampleBox.width).toBeGreaterThan(500)
    expect(sampleBox.height).toBeGreaterThan(400)

    // Differing prompts both render and prompt search matches Run B's prompt text too.
    await expect(cmp.getByText('Prompts differ between A and B')).toBeVisible()
    await expect(cmp.getByText('crimson fox in autumn woods')).toBeVisible()
    await expect(cmp.getByText('cobalt whale in deep ocean')).toBeVisible()

    const promptFilter = cmp.getByLabel('Filter prompts')
    await promptFilter.fill('cobalt whale')
    await expect(cmp.getByText('cobalt whale in deep ocean')).toBeVisible()
    await expect(cmp.getByText('obsidian teapot on oak table')).toHaveCount(0)
    await promptFilter.fill('')

    // Swap A and B updates the selected runs in the pickers.
    const runASelect = cmp.getByLabel('Run A')
    const runBSelect = cmp.getByLabel('Run B')
    const beforeA = await runASelect.inputValue()
    const beforeB = await runBSelect.inputValue()
    expect(beforeA).not.toBe(beforeB)
    await cmp.getByRole('button', { name: 'Swap A and B' }).click()
    await expect(runASelect).toHaveValue(beforeB)
    await expect(runBSelect).toHaveValue(beforeA)

    // Zoom modal opens on sample click and supports ArrowLeft/ArrowRight navigation in Compare A vs B.
    await cmp.locator('button[title="Click to zoom"]').first().click()
    const zoomDialog = page.getByRole('dialog')
    await expect(zoomDialog).toBeVisible()
    await expect(zoomDialog.getByTestId('sample-zoom-counter')).toHaveText('1 / 4')
    const firstHeading = await zoomDialog.locator('h3').textContent()
    expect(firstHeading).toMatch(/^A · /)
    await page.keyboard.press('ArrowRight')
    await expect(zoomDialog.getByTestId('sample-zoom-counter')).toHaveText('2 / 4')
    await expect(zoomDialog.locator('h3')).not.toHaveText(firstHeading ?? '')
    await page.keyboard.press('End')
    await expect(zoomDialog.getByTestId('sample-zoom-counter')).toHaveText('4 / 4')
    // Tab at the boundary must stay trapped inside the zoom dialog (never drop to body/page).
    await page.keyboard.press('Tab')
    const tabStayedInside = await zoomDialog.evaluate((el) => el.contains(document.activeElement))
    expect(tabStayedInside).toBe(true)
    await page.keyboard.press('ArrowLeft')
    await expect(zoomDialog.getByTestId('sample-zoom-counter')).toHaveText('3 / 4')
    await page.keyboard.press('Home')
    await expect(zoomDialog.getByTestId('sample-zoom-counter')).toHaveText('1 / 4')
    await zoomDialog.getByRole('button', { name: 'Close zoom' }).click()
    await expect(zoomDialog).toHaveCount(0)

    // Arrow navigation and inline checkpoint note editing work in Step progression mode.
    await cmp.getByRole('tab', { name: 'Step progression' }).click()
    await cmp.locator('button[title="Click to zoom"]').first().click()
    const stepZoomDialog = page.getByRole('dialog')
    await expect(stepZoomDialog).toBeVisible()
    await expect(stepZoomDialog.getByTestId('sample-zoom-counter')).toHaveText('1 / 4')

    // Escape inside zoom note editor discards draft without closing the zoom dialog.
    const zoomNote = stepZoomDialog.getByTestId('sample-zoom-checkpoint-note')
    await zoomNote.fill('discard me')
    await zoomNote.press('Escape')
    await expect(stepZoomDialog).toBeVisible()
    await expect(zoomNote).toHaveValue('')

    // Enter saves checkpoint note and returns focus to dialog so ArrowRight navigates immediately.
    const zoomNoteText = 'Crisp detail at step 1000 from zoom modal'
    const zoomNotePatch = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && /\/api\/v1\/training-runs\/[^/]+\/checkpoints\//.test(r.url()),
    )
    await zoomNote.fill(zoomNoteText)
    await zoomNote.press('Enter')
    expect((await zoomNotePatch).status()).toBe(200)
    await page.keyboard.press('ArrowRight')
    await expect(stepZoomDialog.getByTestId('sample-zoom-counter')).toHaveText('2 / 4')
    await expect(stepZoomDialog.getByTestId('sample-zoom-checkpoint-note')).toHaveValue('')
    // Clicking the backdrop while dirty flushes & saves the checkpoint note before closing.
    const backdropNoteText = 'Saved on backdrop click at step 2000'
    const backdropNotePatch = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && /\/api\/v1\/training-runs\/[^/]+\/checkpoints\//.test(r.url()),
    )
    await stepZoomDialog.getByTestId('sample-zoom-checkpoint-note').fill(backdropNoteText)
    await page.locator('.dialog-bg').click({ position: { x: 8, y: 8 } })
    expect((await backdropNotePatch).status()).toBe(200)
    await expect(stepZoomDialog).toHaveCount(0)

    // Collapsible Checkpoint notes & verdicts table reflects both saved notes, supports "Noted / rated" + collapse,
    // and resets active filters when switching to another run.
    const notesPanel = cmp.getByTestId('checkpoint-notes-panel')
    await expect(notesPanel).toContainText('2 noted/rated / 2')
    await expect(notesPanel.getByTestId('checkpoint-note-1000')).toHaveValue(zoomNoteText)
    await expect(notesPanel.getByTestId('checkpoint-note-2000')).toHaveValue(backdropNoteText)
    await notesPanel.getByRole('button', { name: /Noted \/ rated/ }).click()
    await expect(notesPanel.getByRole('button', { name: /Noted \/ rated/ })).toHaveAttribute('aria-pressed', 'true')
    // Switch step progression run -> Noted / rated resets so the new run's unnoted checkpoints stay visible.
    const stepRunSelect = cmp.getByLabel('Step progression run')
    const currentStepRun = await stepRunSelect.inputValue()
    const otherStepRun = currentStepRun === beforeA ? beforeB : beforeA
    await stepRunSelect.selectOption(otherStepRun)
    await expect(notesPanel.getByRole('button', { name: /Noted \/ rated/ })).toHaveAttribute('aria-pressed', 'false')
    await expect(notesPanel.getByTestId('checkpoint-note-1000')).toBeVisible()
    await notesPanel.getByRole('button', { name: /Checkpoint notes/ }).click()
    await expect(notesPanel.getByTestId('checkpoint-note-1000')).toHaveCount(0)
    await notesPanel.getByRole('button', { name: /Checkpoint notes/ }).click()
    await expect(notesPanel.getByTestId('checkpoint-note-1000')).toBeVisible()
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

test('Selective import race, Sync warnings, unchecked CLIP badge/filter, and CLIP Check modal', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-sync-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-sync-'))
  const csvPath = path.join(tmpDir, 'loss.csv')

  try {
    fs.writeFileSync(path.join(tmpDir, 'sample_step0500.png'), solidPng(60, 120, 210))
    fs.writeFileSync(csvPath, 'step,loss,lr\n500,0.45,1e-4\n', 'utf-8')

    await page.goto(`/datasets/${ds.id}/training`)
    await page.getByTestId('training-import-btn').click()
    const modal = page.getByTestId('import-run-modal')
    await modal.getByRole('tab', { name: 'Generic Folder' }).click()
    await modal.getByLabel('Output folder').fill(tmpDir)
    await modal.getByLabel('Step regex (optional)').fill('step(?P<step>\\d+)')
    // Python named group (?P<step>...) previews cleanly without error.
    await expect(modal.locator('.text-bad')).toHaveCount(0)
    await modal.getByLabel('Loss CSV path (optional)').fill(csvPath)
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.getByText('Checkpoints (1 / 1 selected)')).toBeVisible({ timeout: 15_000 })
    await expect(modal.getByText('sample_step0500.png → @500')).toBeVisible()

    // Editing regex keeps testing against the discovered real filename.
    await modal.getByLabel('Step regex (optional)').fill('step(\\d+)')
    await expect(modal.getByText('sample_step0500.png → @500')).toBeVisible()
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.getByText('Checkpoints (1 / 1 selected)')).toBeVisible({ timeout: 15_000 })

    // Trainer writes step 1000 while dialog is open with all steps selected -> must NOT be excluded.
    fs.writeFileSync(path.join(tmpDir, 'sample_step1000.png'), solidPng(120, 200, 90))
    await modal.getByLabel('Run name').fill(`sync-race-${stamp}`)
    await modal.getByRole('button', { name: 'Import run' }).click()
    await expect(modal).toHaveCount(0)

    // Delete loss CSV before Sync -> Sync banner surfaces the warning instead of saying up to date.
    fs.unlinkSync(csvPath)
    const card = page.locator('article.training-run-card').filter({ hasText: `sync-race-${stamp}` })
    await expect(card).toContainText('2 ckpts')
    await card.getByRole('button', { name: 'Sync' }).click()
    const banner = page.getByTestId('training-sync-banner')
    await expect(banner).toBeVisible({ timeout: 15_000 })
    await expect(page.getByTestId('training-sync-warnings')).toContainText('no longer available')

    // Open CLIP Check modal and verify request payload without needing a GPU.
    let clipBody: Record<string, unknown> | null = null
    await page.route('**/api/v1/training-runs/*/memorization-check', async (route) => {
      clipBody = route.request().postDataJSON() as Record<string, unknown>
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ job_id: 'e2e-fake-clip-job' }),
      })
    })
    await card.getByRole('button', { name: 'CLIP Check' }).click()
    const clipDialog = page.getByRole('dialog', { name: `CLIP memorization check — sync-race-${stamp}` })
    await expect(clipDialog).toBeVisible()
    await clipDialog.getByLabel(/Force re-embed/).check()
    await clipDialog.getByLabel('Job label (optional)').fill('E2E CLIP check')
    await clipDialog.getByRole('button', { name: 'Run CLIP check' }).click()
    await expect(clipDialog).toHaveCount(0)
    expect(clipBody).toEqual({ threshold: 0.92, force_reembed: true, label: 'E2E CLIP check' })
    await page.unroute('**/api/v1/training-runs/*/memorization-check')

    // Simulate a run checked earlier whose sample was replaced (unchecked_sample_count=1, flagged=0):
    // badge shows amber "1 unchecked" and "Needs CLIP check" filter lists it.
    await page.route(`**/api/v1/datasets/${ds.id}/training-runs`, async (route) => {
      const resp = await route.fetch()
      const list = (await resp.json()) as Array<Record<string, unknown>>
      const patched = list.map((r) => ({
        ...r,
        memorization_checked_at: '2026-12-31T00:00:00+00:00',
        memorization_corpus_source: 'live',
        memorization_corpus_count: 5,
        memorization_corpus_embedded: 5,
        memorization_threshold: 0.92,
        memorization_flagged_count: 0,
        unchecked_sample_count: 1,
      }))
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(patched) })
    })
    await page.reload()
    await expect(card.locator('.badge.warn', { hasText: '1 unchecked' })).toBeVisible()
    await page.getByTestId('training-status-filter').selectOption('unchecked')
    await expect(card).toBeVisible()
    await page.unroute(`**/api/v1/datasets/${ds.id}/training-runs`)
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('Import explicit None links, Edit dirty reset, multi-line notes + failed-save draft, and dataset-switch Sync isolation', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-train-links-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-train-links-b-${stamp}`)
  await uploadViaApi(request, dsA.id, 'img_a.png')

  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-links-'))
  try {
    const exportDir = path.join(tmpRoot, 'plain-export')
    const runDir = path.join(tmpRoot, 'aitk-run')
    await runPlainExportViaApi(request, dsA.id, exportDir)
    writeAiToolkitFixture(runDir, exportDir, `links-run-${stamp}`)

    // Import with Export link explicitly cleared to None -> stays unlinked (no Export badge).
    await page.goto(`/datasets/${dsA.id}/training`)
    await page.getByTestId('training-import-btn').click()
    const modal = page.getByTestId('import-run-modal')
    await modal.getByLabel('Output folder').fill(runDir)
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.locator('.badge', { hasText: 'Matched export' })).toBeVisible({ timeout: 15_000 })
    await modal.getByLabel('Export link').selectOption('')
    await modal.getByLabel('Snapshot link').selectOption('')
    await modal.getByLabel('Initial notes (optional)').fill('line one\nline two')
    await modal.getByRole('button', { name: 'Import run' }).click()
    await expect(modal).toHaveCount(0)

    const card = page.locator('article.training-run-card').filter({ hasText: `links-run-${stamp}` })
    await expect(card).toBeVisible()
    await expect(card.locator('.badge', { hasText: 'Export' })).toHaveCount(0)
    await expect(card.locator('.badge', { hasText: 'Unlinked' })).toBeVisible()

    // Multi-line run note preserves newlines on Shift+Enter and saves on Enter.
    const noteBox = card.getByLabel('Run notes')
    await expect(noteBox).toHaveValue('line one\nline two')
    await noteBox.click()
    await noteBox.press('End')
    await noteBox.press('Shift+Enter')
    await noteBox.pressSequentially('line three')
    const patchOk = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && /\/api\/v1\/training-runs\//.test(r.url()),
    )
    await noteBox.press('Enter')
    expect((await patchOk).status()).toBe(200)
    await expect(noteBox).toHaveValue('line one\nline two\nline three')

    // Failed note save keeps the typed draft intact.
    await page.route('**/api/v1/training-runs/*', async (route) => {
      if (route.request().method() === 'PATCH') {
        await route.fulfill({
          status: 500,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Simulated save error' }),
        })
        return
      }
      await route.continue()
    })
    await noteBox.fill('unsaved draft text')
    await noteBox.press('Enter')
    await page.waitForTimeout(300)
    await expect(noteBox).toHaveValue('unsaved draft text')
    await page.unroute('**/api/v1/training-runs/*')

    // Compact table view toggle works.
    await page.getByRole('tab', { name: 'Compact table' }).click()
    await expect(page.locator('table.training-tbl')).toContainText(`links-run-${stamp}`)
    await page.getByRole('tab', { name: 'Cards' }).click()

    // Switching dataset mid-Sync does not leak the Sync banner onto dsB.
    await page.route('**/api/v1/training-runs/*/sync', async (route) => {
      await new Promise((r) => setTimeout(r, 800))
      await route.continue()
    })
    await card.getByRole('button', { name: 'Sync' }).click()
    await switchDatasetViaSidebar(page, dsB.name)
    await expect(page).toHaveURL(new RegExp(`/datasets/${dsB.id}/training$`))
    await expect(page.getByTestId('training-empty-state')).toBeVisible()
    await page.waitForTimeout(1100)
    await expect(page.getByTestId('training-sync-banner')).toHaveCount(0)
    await page.unroute('**/api/v1/training-runs/*/sync')

    // Run-detail error shows error alert + Retry instead of "No checkpoints recorded".
    await page.route('**/api/v1/training-runs/*', async (route) => {
      if (route.request().method() === 'GET' && !route.request().url().includes('/samples/')) {
        await route.fulfill({
          status: 500,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Detail fetch boom' }),
        })
        return
      }
      await route.continue()
    })
    await page.goto(`/datasets/${dsA.id}/training`)
    await expect(page.getByTestId('training-detail-error')).toContainText('Detail fetch boom')
    await page.unroute('**/api/v1/training-runs/*')
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

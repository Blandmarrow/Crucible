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

function writeAiToolkitFixture(runDir: string, exportDir: string, runName: string): void {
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
    '          - "e2efox studio portrait in soft cyan light"',
    '          - "e2efox ceramic sculpture on slate bench"',
    '',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), yaml, 'utf-8')

  const lossRows: Array<[number, number, number]> = []
  for (let step = 100; step <= 2000; step += 100) {
    const loss = Number((0.46 - (step / 2000) * 0.24 + ((step / 100) % 2 === 0 ? -0.008 : 0.006)).toFixed(4))
    lossRows.push([step, loss, 0.0001])
  }
  createLossLogDb(path.join(runDir, 'loss_log.db'), lossRows)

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
    await expect(lossChart.locator('svg[aria-label="Training loss curve comparison"] polyline')).toHaveCount(1)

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

test('Split View, dataset switch isolation, 0-axis silence, and PM-025-safe run delete', async ({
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

    // Exit Split View and return to dsA, ensuring sample <img> is mounted before PM-025 delete.
    await page.getByTitle('Exit split view').click()
    await page.goto(`/datasets/${dsA.id}/training`)
    await expect(page.getByTestId('training-sample-comparison').locator('img').first()).toBeVisible()

    const deleteCard = page.locator('article.training-run-card').filter({ hasText: runName })
    await deleteCard.getByRole('button', { name: 'Delete' }).click()
    const confirm = page.getByRole('dialog')
    await expect(confirm).toBeVisible()
    await expect(confirm).toContainText(`Delete "${runName}"?`)
    await confirm.getByRole('button', { name: 'Delete run' }).click()
    await expect(confirm).toHaveCount(0)
    await expect(page.getByTestId('training-empty-state')).toBeVisible({ timeout: 15_000 })

    expect(consoleErrors, `console errors: ${consoleErrors.join('\n')}`).toEqual([])
    expect(pageErrors, `page errors: ${pageErrors.join('\n')}`).toEqual([])
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

import { test, expect, type APIRequestContext } from '@playwright/test'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { createDatasetViaApi, solidPng, uploadViaApi } from './helpers'

async function waitForJob(request: APIRequestContext, jobId: string): Promise<void> {
  await expect
    .poll(
      async () => {
        const res = await request.get(`/api/v1/jobs/${jobId}`)
        expect(res.status()).toBe(200)
        return ((await res.json()) as { status: string }).status
      },
      { timeout: 30_000 },
    )
    .toBe('completed')
}

async function createSnapshotViaApi(
  request: APIRequestContext,
  datasetId: string,
  name: string,
): Promise<{ id: string; name: string }> {
  const on = await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: 'manual' } })
  expect(on.status()).toBe(200)

  const snap = await request.post(`/api/v1/datasets/${datasetId}/versions`, { data: { name } })
  expect(snap.status(), await snap.text()).toBe(200)
  const body = (await snap.json()) as { id?: string; job_id?: string }
  if (body.job_id) {
    await waitForJob(request, body.job_id)
  }
  const versions = (await (await request.get(`/api/v1/datasets/${datasetId}/versions`)).json()) as Array<{
    id: string
    name: string | null
  }>
  const match = versions.find((v) => v.name === name)
  expect(match, `snapshot ${name} should exist`).toBeTruthy()
  return { id: match!.id, name }
}

async function runPlainExportViaApi(
  request: APIRequestContext,
  datasetId: string,
  outDir: string,
): Promise<{ id: string; version_id: string | null }> {
  const res = await request.post('/api/v1/export/plain', {
    data: { dataset_id: datasetId, output_dir: outDir },
  })
  expect(res.status(), await res.text()).toBe(200)
  const { job_id } = (await res.json()) as { job_id: string }
  await waitForJob(request, job_id)
  const exports = (await (await request.get(`/api/v1/datasets/${datasetId}/exports`)).json()) as Array<{
    id: string
    version_id: string | null
  }>
  expect(exports.length).toBeGreaterThan(0)
  return exports[0]
}

function writeMinimalAiToolkitRun(runDir: string, exportDir: string, runName: string): void {
  const samplesDir = path.join(runDir, 'samples')
  fs.mkdirSync(samplesDir, { recursive: true })
  const yaml = [
    'job: extension',
    'config:',
    `  name: ${JSON.stringify(runName)}`,
    '  process:',
    '    - type: sd_trainer',
    '      datasets:',
    `        - folder_path: ${JSON.stringify(exportDir)}`,
    '      train:',
    '        steps: 1000',
    '        lr: 0.0001',
    '      model:',
    '        name_or_path: "black-forest-labs/FLUX.1-dev"',
    '        arch: flux',
    '      sample:',
    '        prompts:',
    '          - "studio portrait"',
    '',
  ].join('\n')
  fs.writeFileSync(path.join(runDir, 'config.yaml'), yaml, 'utf-8')
  fs.writeFileSync(path.join(samplesDir, '1700000000000__000000500_0.png'), solidPng(60, 145, 210))
}

// Findings 14 & 29: picking an export auto-selects its snapshot in both Import and Edit
// modals (clearing export leaves snapshot intact), and tab switch / sourceDir change
// resets previewed lineage so it never leaks into a Notes-Only run or a different folder.
test('export selection auto-links snapshot in Import & Edit, and tab/folder changes reset preview lineage', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-f14-f29-${stamp}`)
  await uploadViaApi(request, ds.id, 'seed.png')

  const snap = await createSnapshotViaApi(request, ds.id, `snap-f14-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-f14-'))
  try {
    const exportDir = path.join(tmpRoot, 'export-dir')
    const runDir = path.join(tmpRoot, 'aitk-run')
    const exp = await runPlainExportViaApi(request, ds.id, exportDir)
    expect(exp.version_id).toBe(snap.id)
    writeMinimalAiToolkitRun(runDir, exportDir, `preview-src-${stamp}`)

    await page.goto(`/datasets/${ds.id}/training`)
    await page.getByTestId('training-import-btn').click()
    const modal = page.getByTestId('import-run-modal')
    await expect(modal).toBeVisible()

    // Preview AI-Toolkit folder -> sidecar populates export + snapshot.
    await modal.getByLabel('Output folder').fill(runDir)
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.locator('.badge', { hasText: 'Matched export' })).toBeVisible({ timeout: 15_000 })
    await expect(modal.getByLabel('Export link')).toHaveValue(exp.id)
    await expect(modal.getByLabel('Snapshot link')).toHaveValue(snap.id)

    // Finding 29: switching to Notes-Only resets previewed export/snapshot links.
    await modal.getByRole('tab', { name: 'Notes-Only Run' }).click()
    await expect(modal.getByLabel('Export link')).toHaveValue('')
    await expect(modal.getByLabel('Snapshot link')).toHaveValue('')

    // Finding 14 (Import): picking an export auto-selects its snapshot with no mismatch warning.
    await modal.getByLabel('Export link').selectOption(exp.id)
    await expect(modal.getByLabel('Snapshot link')).toHaveValue(snap.id)
    await expect(modal.getByText(/different snapshot/)).toHaveCount(0)

    // Clearing Export link to None leaves Snapshot link intact.
    await modal.getByLabel('Export link').selectOption('')
    await expect(modal.getByLabel('Snapshot link')).toHaveValue(snap.id)

    // Create an unlinked notes-only run to test Finding 14 in EditRunModal.
    await modal.getByLabel('Snapshot link').selectOption('')
    const notesRunName = `notes-edit-link-${stamp}`
    await modal.getByTestId('notes-run-name').fill(notesRunName)
    await modal.getByRole('button', { name: 'Create notes-only run' }).click()
    await expect(modal).toHaveCount(0)

    const card = page.locator('article.training-run-card').filter({ hasText: notesRunName })
    await expect(card.locator('.badge', { hasText: 'Unlinked' })).toBeVisible()

    // Finding 14 (Edit): picking export auto-selects its snapshot; saving shows both badges.
    await card.getByRole('button', { name: 'Edit' }).click()
    const editDialog = page.getByRole('dialog', { name: `Edit run — ${notesRunName}` })
    await expect(editDialog).toBeVisible()
    await editDialog.getByLabel('Export link').selectOption(exp.id)
    await expect(editDialog.getByLabel('Snapshot link')).toHaveValue(snap.id)
    await editDialog.getByRole('button', { name: 'Save changes' }).click()
    await expect(editDialog).toHaveCount(0)

    await expect(card.locator('.badge', { hasText: snap.name })).toBeVisible()
    await expect(card.locator('.badge', { hasText: 'Export' })).toBeVisible()

    // Finding 29 (sourceDir change): preview folder with sidecar, then change Output folder
    // on the same tab to an unlinked folder -> resets lineage & run name cleanly.
    const plainDir = path.join(tmpRoot, 'plain-run')
    fs.mkdirSync(path.join(plainDir, 'samples'), { recursive: true })
    fs.writeFileSync(path.join(plainDir, 'samples', '1700000000000__000000500_0.png'), solidPng(120, 120, 120))

    await page.getByTestId('training-import-btn').click()
    await expect(modal).toBeVisible()
    await modal.getByLabel('Output folder').fill(runDir)
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.getByLabel('Export link')).toHaveValue(exp.id, { timeout: 15_000 })
    await expect(modal.getByLabel('Run name')).toHaveValue(`preview-src-${stamp}`)

    await modal.getByLabel('Output folder').fill(plainDir)
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.getByText('Checkpoints (1 / 1 selected)')).toBeVisible({ timeout: 15_000 })
    await expect(modal.getByLabel('Export link')).toHaveValue('')
    await expect(modal.getByLabel('Snapshot link')).toHaveValue('')
    await expect(modal.getByLabel('Run name')).toHaveValue('plain-run')
    await modal.getByRole('button', { name: 'Cancel' }).click()
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// Findings 26 & 27-client: unmatched filenames populate the regex tester after a 0-match
// preview, and a second Preview preserves user-edited run name & unticked steps while
// selecting newly discovered steps.
test('unmatched filenames feed the regex tester and re-Preview preserves user edits & unticked steps', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-f26-f27-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-f26-'))
  try {
    // Names with 3-digit `iterNNN` do not match any default pattern -> 0 checkpoints,
    // returning unmatched_sample_filenames from the server (Finding 27).
    fs.writeFileSync(path.join(tmpDir, 'frame_iter500.png'), solidPng(50, 120, 200))
    fs.writeFileSync(path.join(tmpDir, 'frame_iter750.png'), solidPng(120, 200, 90))

    await page.goto(`/datasets/${ds.id}/training`)
    await page.getByTestId('training-import-btn').click()
    const modal = page.getByTestId('import-run-modal')
    await expect(modal).toBeVisible()

    await modal.getByRole('tab', { name: 'Generic Folder' }).click()
    await modal.getByLabel('Output folder').fill(tmpDir)
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.getByText('0 ckpts · 0 samples')).toBeVisible({ timeout: 15_000 })

    // Finding 27-client: typing a custom regex tests against the real unmatched filenames.
    await modal.getByLabel('Step regex (optional)').fill('iter(\\d+)')
    await expect(modal.getByText('Testing against discovered files:')).toBeVisible()
    await expect(modal.getByText('frame_iter500.png → @500')).toBeVisible()
    await expect(modal.getByText('frame_iter750.png → @750')).toBeVisible()

    // Re-Preview with regex -> 2 checkpoints discovered.
    await modal.getByTestId('import-preview-btn').click()
    await expect(modal.getByText('Checkpoints (2 / 2 selected)')).toBeVisible({ timeout: 15_000 })

    // Edit run name and untick step 500, then add a new step 900 on disk and re-Preview.
    const customName = `kept-custom-name-${stamp}`
    await modal.getByLabel('Run name').fill(customName)
    await modal.locator('label', { hasText: 'step 500' }).locator('input[type="checkbox"]').uncheck()
    await expect(modal.getByText('Checkpoints (1 / 2 selected)')).toBeVisible()

    fs.writeFileSync(path.join(tmpDir, 'frame_iter900.png'), solidPng(200, 140, 60))
    await modal.getByLabel('Or paste loss CSV text (optional)').fill('step,loss\n500,0.4\n750,0.3\n900,0.2\n')
    await modal.getByTestId('import-preview-btn').click()

    // Finding 26: custom run name kept, step 500 still unticked, new step 900 selected.
    await expect(modal.getByText('Checkpoints (2 / 3 selected)')).toBeVisible({ timeout: 15_000 })
    await expect(modal.getByLabel('Run name')).toHaveValue(customName)
    await expect(modal.locator('label', { hasText: 'step 500' }).locator('input[type="checkbox"]')).not.toBeChecked()
    await expect(modal.locator('label', { hasText: 'step 750' }).locator('input[type="checkbox"]')).toBeChecked()
    await expect(modal.locator('label', { hasText: 'step 900' }).locator('input[type="checkbox"]')).toBeChecked()
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

// Findings 15 & 24: InlineNoteEditor saves on unmount (Cards -> Table and failed-save retry),
// Compare A vs B zoom pins its step across Sync so checkpoint note drafts survive, and
// saving notes / renaming a parent patches the runs list cache immediately.
test('unmount note save, pinned zoom step across Sync, and immediate list cache patching', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-f15-f24-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-f15-'))
  const parentName = `parent-run-${stamp}`
  const childName = `child-run-${stamp}`

  try {
    fs.writeFileSync(path.join(tmpDir, 'sample_step0500.png'), solidPng(80, 150, 220))
    const createParent = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: tmpDir, step_regex: 'step(\\d+)', name: parentName },
    })
    expect(createParent.status(), await createParent.text()).toBe(201)
    const parent = (await createParent.json()) as { id: string }

    const createChild = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'generic', status: 'notes_only', name: childName, parent_run_id: parent.id },
    })
    expect(createChild.status(), await createChild.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/stats`)
    await page.getByTestId('sidebar-training-link').click()
    await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/training$`))
    const parentCard = page
      .locator('article.training-run-card')
      .filter({ has: page.locator('strong', { hasText: parentName }) })
    const childCard = page
      .locator('article.training-run-card')
      .filter({ has: page.locator('strong', { hasText: childName }) })
    await expect(parentCard).toBeVisible()
    await expect(childCard).toContainText(`← ${parentName}`)

    // Finding 15 (browser Back while typing): unmount flushes unsaved note with no blur.
    const backNote = 'Flushed on browser Back unmount'
    const backPatch = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && r.url().includes(`/api/v1/training-runs/${parent.id}`),
    )
    const noteBox = parentCard.getByLabel('Run notes')
    await noteBox.click()
    await noteBox.fill(backNote)
    await page.goBack()
    const backResp = await backPatch
    expect(backResp.status()).toBe(200)
    expect((backResp.request().postDataJSON() as { notes: string }).notes).toBe(backNote)

    await page.getByTestId('sidebar-training-link').click()
    await expect(parentCard.getByLabel('Run notes')).toHaveValue(backNote)

    // Finding 15 (failed-save retry on unmount): fail initial Enter save, then switch to Table.
    let failOnce = true
    await page.route(`**/api/v1/training-runs/${parent.id}`, async (route) => {
      if (route.request().method() === 'PATCH' && failOnce) {
        failOnce = false
        await route.fulfill({
          status: 500,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Transient error' }),
        })
        return
      }
      await route.continue()
    })
    const retryNote = 'Retried draft on unmount'
    await parentCard.getByLabel('Run notes').fill(retryNote)
    await parentCard.getByLabel('Run notes').press('Enter')
    await expect(parentCard.getByLabel('Run notes')).toHaveAttribute('aria-invalid', 'true')

    const retryPatch = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && r.url().includes(`/api/v1/training-runs/${parent.id}`) && r.status() === 200,
    )
    await page.getByRole('tab', { name: 'Compact table' }).click()
    expect((await retryPatch).status()).toBe(200)
    await page.unroute(`**/api/v1/training-runs/${parent.id}`)
    await page.getByRole('tab', { name: 'Cards' }).click()
    await expect(parentCard.getByLabel('Run notes')).toHaveValue(retryNote)

    // Finding 24: hold the list refetch after parent rename; both parent card and child
    // `parent_run_name` badge update immediately from synchronous list cache patching.
    let releaseList: () => void = () => {}
    const listHeld = new Promise<void>((resolve) => {
      releaseList = resolve
    })
    await page.route(`**/api/v1/datasets/${ds.id}/training-runs`, async (route) => {
      if (route.request().method() === 'GET') {
        await listHeld
      }
      await route.continue()
    })

    const listRefetch = page.waitForResponse(
      (r) => r.request().method() === 'GET' && r.url().includes(`/api/v1/datasets/${ds.id}/training-runs`),
    )
    const renamedParent = `parent-renamed-${stamp}`
    await parentCard.getByRole('button', { name: 'Edit' }).click()
    const editDialog = page.getByRole('dialog', { name: `Edit run — ${parentName}` })
    await editDialog.getByLabel('Run name *').fill(renamedParent)
    await editDialog.getByRole('button', { name: 'Save changes' }).click()
    await expect(editDialog).toHaveCount(0)

    const renamedCard = page
      .locator('article.training-run-card')
      .filter({ has: page.locator('strong', { hasText: renamedParent }) })
    await expect(renamedCard).toBeVisible()
    await expect(childCard).toContainText(`← ${renamedParent}`)
    releaseList()
    expect((await listRefetch).status()).toBe(200)
    await page.unroute(`**/api/v1/datasets/${ds.id}/training-runs`)

    // Finding 15 (pinned Compare A vs B zoom step across Sync): Sync brings in step 1000
    // while user is typing a checkpoint note on step 500 inside the zoom dialog.
    fs.writeFileSync(path.join(tmpDir, 'sample_step1000.png'), solidPng(220, 120, 60))
    let releaseSync: () => void = () => {}
    const syncGate = new Promise<void>((resolve) => {
      releaseSync = resolve
    })
    await page.route(`**/api/v1/training-runs/${parent.id}/sync`, async (route) => {
      await syncGate
      await route.continue()
    })

    const syncResp = page.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().includes(`/api/v1/training-runs/${parent.id}/sync`),
    )
    await renamedCard.getByRole('button', { name: 'Sync' }).click()
    const cmp = page.getByTestId('training-sample-comparison')
    await cmp.locator('button[title="Click to zoom"]').first().click()
    const zoomDialog = page.getByRole('dialog')
    await expect(zoomDialog).toBeVisible()
    await expect(zoomDialog.locator('h3')).toContainText('@500')

    const zoomNote = zoomDialog.getByTestId('sample-zoom-checkpoint-note')
    const draftDuringSync = 'Keep step 500 draft while sync lands'
    await zoomNote.fill(draftDuringSync)

    // Let Sync finish with the new step 1000 while zoom is open.
    releaseSync()
    expect((await syncResp).status()).toBe(200)
    await expect(page.getByTestId('training-sync-banner')).toBeVisible({ timeout: 15_000 })
    await page.unroute(`**/api/v1/training-runs/${parent.id}/sync`)

    // Zoom dialog stays open on step 500 and preserves the typed note draft!
    await expect(zoomDialog).toBeVisible()
    await expect(zoomDialog.locator('h3')).toContainText('@500')
    await expect(zoomNote).toHaveValue(draftDuringSync)

    const ckSave = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && /\/checkpoints\//.test(r.url()),
    )
    await zoomNote.press('Enter')
    expect((await ckSave).status()).toBe(200)
    await zoomDialog.getByRole('button', { name: 'Close zoom' }).click()
    await expect(zoomDialog).toHaveCount(0)

    // Once zoom closes, the untouched Step A picker advances to the newly synced @1,000.
    await expect(cmp.getByLabel('Step A')).toHaveValue('1000')
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

// Finding 25: EditRunModal sends only fields changed relative to its mount-time initial
// snapshot (never clobbering concurrent Sync updates) and skips API on no-op save.
test('EditRunModal sends minimal partial PATCH and skips API on no-op save', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-f25-${stamp}`)
  const initialName = `partial-patch-${stamp}`
  const created = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: { trainer: 'generic', status: 'notes_only', name: initialName },
  })
  expect(created.status(), await created.text()).toBe(201)
  const run = (await created.json()) as { id: string }

  await page.goto(`/datasets/${ds.id}/training`)
  const card = page.locator('article.training-run-card').filter({ hasText: initialName })
  await expect(card).toBeVisible()

  const patchBodies: Array<Record<string, unknown>> = []
  await page.route(`**/api/v1/training-runs/${run.id}`, async (route) => {
    if (route.request().method() === 'PATCH') {
      patchBodies.push(route.request().postDataJSON() as Record<string, unknown>)
    }
    await route.continue()
  })

  // No-op save closes without sending a PATCH.
  await card.getByRole('button', { name: 'Edit' }).click()
  const editDialog = page.getByRole('dialog', { name: `Edit run — ${initialName}` })
  await expect(editDialog).toBeVisible()
  await editDialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(editDialog).toHaveCount(0)
  expect(patchBodies).toHaveLength(0)

  // Open Edit again; simulate concurrent Sync updating status + base_model on the server.
  await card.getByRole('button', { name: 'Edit' }).click()
  await expect(editDialog).toBeVisible()
  const bgSync = await request.patch(`/api/v1/training-runs/${run.id}`, {
    data: { status: 'completed', base_model: 'black-forest-labs/FLUX.1-dev' },
  })
  expect(bgSync.status()).toBe(200)

  // Change ONLY the run name and save -> PATCH must contain only `{ name }`.
  const renamed = `partial-renamed-${stamp}`
  await editDialog.getByLabel('Run name *').fill(renamed)
  await editDialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(editDialog).toHaveCount(0)
  expect(patchBodies).toEqual([{ name: renamed }])

  await page.unroute(`**/api/v1/training-runs/${run.id}`)
  await page.reload()
  const persisted = page.locator('article.training-run-card').filter({ hasText: renamed })
  await expect(persisted.locator('.badge', { hasText: 'Completed' })).toBeVisible()
  await expect(persisted).toContainText('black-forest-labs/FLUX.1-dev')
})

// Finding 28: deleting a snapshot in Split View invalidates the Training pane so the
// stale snapshot badge disappears immediately and editing the run succeeds.
test('deleting a snapshot in split view refreshes the Training pane immediately', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-f28-${stamp}`)
  await uploadViaApi(request, ds.id, 'v.png')

  // Seed a baseline snapshot first because deleting the sole snapshot on a branch is refused (400).
  await createSnapshotViaApi(request, ds.id, `snap-base-${stamp}`)
  const snapName = `snap-del-${stamp}`
  const snap = await createSnapshotViaApi(request, ds.id, snapName)
  const runName = `snap-linked-${stamp}`
  const createRun = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: { trainer: 'generic', status: 'notes_only', name: runName, version_id: snap.id },
  })
  expect(createRun.status(), await createRun.text()).toBe(201)

  await page.goto(`/datasets/${ds.id}/training`)
  const card = page.locator('article.training-run-card').filter({ hasText: runName })
  await expect(card.locator('.badge', { hasText: snapName })).toBeVisible()

  await page.getByTitle('Enter split view').click()
  await page.getByTitle('Split horizontal (side by side)').click()
  const leftPane = page.getByTestId('pane-leaf').nth(0)
  const rightPane = page.getByTestId('pane-leaf').nth(1)

  await rightPane.locator('select').first().selectOption('versions')
  await expect(rightPane.getByText(snapName, { exact: true })).toBeVisible({ timeout: 15_000 })

  const snapRow = rightPane
    .locator('div')
    .filter({ has: page.getByText(snapName, { exact: true }) })
    .filter({ has: page.getByRole('button', { name: 'Delete', exact: true }) })
    .last()
  const deleteResp = page.waitForResponse(
    (r) => r.request().method() === 'DELETE' && r.url().includes(`/versions/${snap.id}`),
  )
  await snapRow.getByRole('button', { name: 'Delete', exact: true }).click()
  const confirm = page.getByRole('dialog', { name: 'Delete Snapshot' })
  await expect(confirm).toBeVisible()
  await confirm.getByRole('button', { name: 'Delete', exact: true }).click()
  await expect(confirm).toHaveCount(0)
  expect((await deleteResp).ok()).toBe(true)

  // Left Training pane drops the deleted snapshot badge without a reload.
  const leftCard = leftPane.locator('article.training-run-card').filter({ hasText: runName })
  await expect(leftCard.locator('.badge', { hasText: snapName })).toHaveCount(0, { timeout: 15_000 })
  await expect(leftCard.locator('.badge', { hasText: 'Unlinked' })).toBeVisible()

  // Editing the run afterwards succeeds cleanly (no stale version_id 400).
  await leftCard.getByRole('button', { name: 'Edit' }).click()
  const editDialog = page.getByRole('dialog', { name: `Edit run — ${runName}` })
  await editDialog.getByLabel('Run name *').fill(`${runName}-ok`)
  await editDialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(editDialog).toHaveCount(0)
  await expect(leftPane.locator('article.training-run-card').filter({ hasText: `${runName}-ok` })).toBeVisible()
})

// Batch 0 Finding 5: filtering by base model then editing away or deleting the sole run
// of that model clamps the dropdown back to "all" so remaining runs stay visible.
test('stale modelFilter clamps to All models after editing or deleting the filtered run', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-stale-model-${stamp}`)
  const runAName = `model-alpha-${stamp}`
  const runBName = `model-beta-${stamp}`

  const resA = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: {
      trainer: 'generic',
      status: 'notes_only',
      name: runAName,
      base_model: 'black-forest-labs/FLUX.1-dev',
      base_model_arch: 'flux',
    },
  })
  expect(resA.status(), await resA.text()).toBe(201)

  const resB = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: {
      trainer: 'generic',
      status: 'notes_only',
      name: runBName,
      base_model: 'stabilityai/sdxl-base-1.0',
      base_model_arch: 'sdxl',
    },
  })
  expect(resB.status(), await resB.text()).toBe(201)

  await page.goto(`/datasets/${ds.id}/training`)
  const modelFilter = page.getByTestId('training-model-filter')
  const cardA = page.locator('article.training-run-card').filter({ hasText: runAName })
  const cardB = page.locator('article.training-run-card').filter({ hasText: runBName })
  await expect(cardA).toBeVisible()
  await expect(cardB).toBeVisible()

  // Filter to model B ("sdxl"), then edit run B's architecture to "wan21".
  await modelFilter.selectOption('sdxl')
  await expect(cardB).toBeVisible()
  await expect(cardA).toHaveCount(0)

  await cardB.getByRole('button', { name: 'Edit' }).click()
  const editDialog = page.getByRole('dialog', { name: `Edit run — ${runBName}` })
  await expect(editDialog).toBeVisible()
  await editDialog.getByLabel('Architecture').fill('wan21')
  await editDialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(editDialog).toHaveCount(0)

  await expect(modelFilter).toHaveValue('all')
  await expect(cardA).toBeVisible()
  await expect(cardB).toBeVisible()
  await expect(page.getByText('No runs match the current filters')).toHaveCount(0)

  // Now filter to "wan21" and delete run B -> filter clamps to "all" and run A stays visible.
  await modelFilter.selectOption('wan21')
  await expect(cardB).toBeVisible()
  await expect(cardA).toHaveCount(0)

  await cardB.getByRole('button', { name: 'Delete' }).click()
  const confirm = page.getByRole('dialog')
  await expect(confirm).toBeVisible()
  await confirm.getByRole('button', { name: 'Delete run' }).click()
  await expect(confirm).toHaveCount(0)

  await expect(modelFilter).toHaveValue('all')
  await expect(cardA).toBeVisible()
  await expect(cardB).toHaveCount(0)
  await expect(page.getByText('No runs match the current filters')).toHaveCount(0)

  // Batch 1 review Finding 13: adding a new run with the previously deleted model ("wan21")
  // keeps the filter at "all" instead of silently re-narrowing to the stale stored value.
  const runCName = `model-gamma-${stamp}`
  const resC = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
    data: {
      trainer: 'generic',
      status: 'notes_only',
      name: runCName,
      base_model: 'wan-ai/wan21',
      base_model_arch: 'wan21',
    },
  })
  expect(resC.status(), await resC.text()).toBe(201)
  await page.reload()
  // Also test without reload via creating from the Notes-Only modal so React state stays live.
  await page.getByTestId('training-import-btn').click()
  const importDialog = page.getByRole('dialog')
  await importDialog.getByRole('tab', { name: 'Notes-Only Run' }).click()
  const runDName = `model-delta-${stamp}`
  await importDialog.getByLabel('Run name *').fill(runDName)
  await importDialog.getByLabel('Architecture').fill('sdxl')
  await importDialog.getByRole('button', { name: 'Create Notes-Only Run' }).click()
  await expect(importDialog).toHaveCount(0)

  // Filter to "sdxl", delete runD, then create another "sdxl" run in the same session.
  await modelFilter.selectOption('sdxl')
  const cardD = page.locator('article.training-run-card').filter({ hasText: runDName })
  await expect(cardD).toBeVisible()
  await expect(cardA).toHaveCount(0)
  await cardD.getByRole('button', { name: 'Delete' }).click()
  const confirmD = page.getByRole('dialog')
  await confirmD.getByRole('button', { name: 'Delete run' }).click()
  await expect(confirmD).toHaveCount(0)
  await expect(modelFilter).toHaveValue('all')
  await expect(cardA).toBeVisible()

  await page.getByTestId('training-import-btn').click()
  const importDialog2 = page.getByRole('dialog')
  await importDialog2.getByRole('tab', { name: 'Notes-Only Run' }).click()
  const runEName = `model-epsilon-${stamp}`
  await importDialog2.getByLabel('Run name *').fill(runEName)
  await importDialog2.getByLabel('Architecture').fill('sdxl')
  await importDialog2.getByRole('button', { name: 'Create Notes-Only Run' }).click()
  await expect(importDialog2).toHaveCount(0)

  await expect(modelFilter).toHaveValue('all')
  await expect(cardA).toBeVisible()
  await expect(page.locator('article.training-run-card').filter({ hasText: runEName })).toBeVisible()
})

// Batch 1 (T1-4 / T1-5): 404 on a deleted culprit training image falls back cleanly
// in both HotCulpritsStrip and SampleZoomModal Compare culprit split without page errors.
test('Hot Culprits strip and Zoom culprit split handle 404 deleted training image cleanly', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-404-culprit-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-culprit404-'))
  const deletedImageId = '00000000-0000-4000-8000-000000000404'
  const pageErrors: string[] = []
  page.on('pageerror', (err) => pageErrors.push(err.message))

  try {
    fs.writeFileSync(path.join(tmpDir, 'sample_step0500.png'), solidPng(120, 95, 190))
    const createRes = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: tmpDir, step_regex: 'step(\\d+)', name: `culprit404-${stamp}` },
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
            sample.nn_image_id = deletedImageId
            sample.nn_cosine = 0.94
            sample.nn_flagged = true
          }
        }
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(detail) })
        return
      }
      await route.continue()
    })
    await page.route(`**/api/v1/images/${deletedImageId}/*`, async (route) => {
      await route.fulfill({
        status: 404,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Image not found' }),
      })
    })

    await page.goto(`/datasets/${ds.id}/training`)

    // HotCulpritsStrip renders deleted-image fallback when thumbnail 404s.
    const strip = page.getByTestId('training-hot-culprits')
    await expect(strip).toBeVisible()
    await strip.getByTestId('training-hot-culprits-toggle').click()
    await expect(strip.getByTestId('training-hot-culprits-list')).toBeVisible()
    await expect(strip.getByTestId('hot-culprit-deleted')).toContainText('Deleted from dataset')

    // SampleZoomModal Compare culprit renders deleted-image fallback when full file 404s.
    await page.getByTestId('training-sample-comparison').locator('button[title="Click to zoom"]').first().click()
    const zoomDialog = page.getByRole('dialog')
    await expect(zoomDialog).toBeVisible()
    await zoomDialog.getByTestId('sample-zoom-culprit-toggle').click()
    await expect(zoomDialog.getByTestId('sample-zoom-culprit-split')).toBeVisible()
    await expect(zoomDialog.getByTestId('sample-zoom-culprit-deleted')).toContainText('Training image deleted from dataset')

    await page.unroute(`**/api/v1/training-runs/${run.id}`)
    await page.unroute(`**/api/v1/images/${deletedImageId}/*`)
    expect(pageErrors, `page errors: ${pageErrors.join('\n')}`).toEqual([])
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

// Batch 0 Finding 4: in-flight Sync survives dataset switch away and back, and an earlier
// Sync finishing on Dataset A does not clear a newer Sync's "Syncing…" flag on Dataset B.
test('in-flight Sync flag survives dataset switches and earlier completion never clears a newer Sync', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-train-f4-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-train-f4-b-${stamp}`)
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-f4-'))

  const switchDataset = async (datasetName: string) => {
    await page.getByTestId('sidebar-dataset-switcher').click()
    const popover = page.getByTestId('sidebar-dataset-switcher-popover')
    await expect(popover).toBeVisible()
    await popover.getByRole('button', { name: new RegExp(datasetName) }).click()
  }

  try {
    const dirA = path.join(tmpRoot, 'run-a')
    const dirB = path.join(tmpRoot, 'run-b')
    fs.mkdirSync(dirA, { recursive: true })
    fs.mkdirSync(dirB, { recursive: true })
    fs.writeFileSync(path.join(dirA, 'sample_step0500.png'), solidPng(60, 130, 210))
    fs.writeFileSync(path.join(dirB, 'sample_step0500.png'), solidPng(200, 120, 70))

    const nameA = `f4-run-a-${stamp}`
    const nameB = `f4-run-b-${stamp}`
    const resA = await request.post(`/api/v1/datasets/${dsA.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: dirA, step_regex: 'step(\\d+)', name: nameA },
    })
    expect(resA.status(), await resA.text()).toBe(201)
    const runA = (await resA.json()) as { id: string }

    const resB = await request.post(`/api/v1/datasets/${dsB.id}/training-runs`, {
      data: { trainer: 'generic', source_dir: dirB, step_regex: 'step(\\d+)', name: nameB },
    })
    expect(resB.status(), await resB.text()).toBe(201)
    const runB = (await resB.json()) as { id: string }

    let releaseA: () => void = () => {}
    let releaseB: () => void = () => {}
    const gateA = new Promise<void>((r) => {
      releaseA = r
    })
    const gateB = new Promise<void>((r) => {
      releaseB = r
    })

    await page.route(`**/api/v1/training-runs/${runA.id}/sync`, async (route) => {
      await gateA
      await route.continue()
    })
    await page.route(`**/api/v1/training-runs/${runB.id}/sync`, async (route) => {
      await gateB
      await route.continue()
    })

    await page.goto(`/datasets/${dsA.id}/training`)
    const cardA = page.locator('article.training-run-card').filter({ hasText: nameA })
    await expect(cardA).toBeVisible()

    // Start Sync on Dataset A and verify "Syncing…" is active.
    const syncRespA = page.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().includes(`/api/v1/training-runs/${runA.id}/sync`),
    )
    await cardA.getByRole('button', { name: 'Sync' }).click()
    await expect(cardA.getByRole('button', { name: 'Syncing…' })).toBeDisabled()

    // Switch to Dataset B while Dataset A's sync is still in-flight -> B is not blocked.
    await switchDataset(dsB.name)
    await expect(page).toHaveURL(new RegExp(`/datasets/${dsB.id}/training$`))
    const cardB = page.locator('article.training-run-card').filter({ hasText: nameB })
    await expect(cardB).toBeVisible()
    await expect(cardB.getByRole('button', { name: 'Sync' })).toBeEnabled()

    // Switch back to Dataset A while still in-flight -> "Syncing…" must stay active!
    await switchDataset(dsA.name)
    await expect(page).toHaveURL(new RegExp(`/datasets/${dsA.id}/training$`))
    await expect(cardA.getByRole('button', { name: 'Syncing…' })).toBeDisabled()

    // Switch to Dataset B, start a newer Sync on B, then let A's earlier Sync finish.
    await switchDataset(dsB.name)
    await expect(cardB).toBeVisible()
    const syncRespB = page.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().includes(`/api/v1/training-runs/${runB.id}/sync`),
    )
    await cardB.getByRole('button', { name: 'Sync' }).click()
    await expect(cardB.getByRole('button', { name: 'Syncing…' })).toBeDisabled()

    releaseA()
    expect((await syncRespA).status()).toBe(200)
    // Earlier Sync completing on Dataset A must NOT clear Dataset B's active "Syncing…" flag
    // or leak Dataset A's sync banner onto Dataset B.
    await expect(cardB.getByRole('button', { name: 'Syncing…' })).toBeDisabled()
    await expect(page.getByTestId('training-sync-banner')).toHaveCount(0)

    // Release Dataset B's sync -> returns cleanly to idle "Sync".
    releaseB()
    expect((await syncRespB).status()).toBe(200)
    await expect(cardB.getByRole('button', { name: 'Sync' })).toBeEnabled()
    await expect(page.getByTestId('training-sync-banner')).toBeVisible()

    await page.unroute(`**/api/v1/training-runs/${runA.id}/sync`)
    await page.unroute(`**/api/v1/training-runs/${runB.id}/sync`)
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true })
  }
})

// Batch 0 Finding 3: uppercase extra CSV headers (Val_Loss, Loss_Normal, Grad_Norm) appear
// in the Loss Chart secondary metric picker with exact casing and plot cleanly.
test('uppercase extra CSV metric headers surface in the secondary metric picker and plot cleanly', async ({
  page,
  request,
}) => {
  const stamp = Date.now()
  const ds = await createDatasetViaApi(request, `e2e-train-f3-${stamp}`)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'crucible-e2e-f3-'))

  try {
    fs.writeFileSync(path.join(tmpDir, 'sample_step0500.png'), solidPng(95, 165, 195))
    const csvLines = ['step,loss,Val_Loss,Loss_Normal,Grad_Norm']
    for (let i = 1; i <= 10; i++) {
      const step = i * 100
      const loss = (0.48 - i * 0.022).toFixed(4)
      const valLoss = (0.52 - i * 0.019).toFixed(4)
      const lossNormal = (0.44 - i * 0.02).toFixed(4)
      const gradNorm = (1.6 + i * 0.25).toFixed(3)
      csvLines.push(`${step},${loss},${valLoss},${lossNormal},${gradNorm}`)
    }
    const csvPath = path.join(tmpDir, 'loss_upper.csv')
    fs.writeFileSync(csvPath, `${csvLines.join('\n')}\n`, 'utf-8')

    const res = await request.post(`/api/v1/datasets/${ds.id}/training-runs`, {
      data: {
        trainer: 'generic',
        source_dir: tmpDir,
        step_regex: 'step(\\d+)',
        loss_csv_path: csvPath,
        name: `f3-upper-csv-${stamp}`,
      },
    })
    expect(res.status(), await res.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/training`)
    const lossPanel = page.getByTestId('training-loss-panel')
    const svg = lossPanel.locator('svg.training-loss-svg')
    await expect(svg).toBeVisible()

    const secSelect = lossPanel.getByLabel('Secondary loss metric')
    await expect(secSelect).toBeVisible()
    const options = await secSelect.locator('option').allTextContents()
    expect(options).toEqual(['Val_Loss', 'Loss_Normal', 'Grad_Norm'])
    await expect(secSelect).toHaveValue('Val_Loss')

    // Enable secondary overlay -> plots Val_Loss cleanly.
    await lossPanel.locator('input[type="checkbox"]').check()
    const secLine = svg.getByTestId('training-loss-secondary-A')
    await expect(secLine).toBeVisible()
    const valPts = (await secLine.getAttribute('points')) ?? ''
    expect(valPts.trim().split(/\s+/).length).toBeGreaterThanOrEqual(10)

    // Switch to Loss_Normal -> updates plotted points.
    await secSelect.selectOption('Loss_Normal')
    await expect(secLine).toBeVisible()
    const normPts = (await secLine.getAttribute('points')) ?? ''
    expect(normPts).not.toBe(valPts)
    expect(normPts.trim().split(/\s+/).length).toBeGreaterThanOrEqual(10)

    // Switch to Grad_Norm -> routes to Right Y-axis and plots cleanly.
    await secSelect.selectOption('Grad_Norm')
    await expect(secLine).toBeVisible()
    const gradPts = (await secLine.getAttribute('points')) ?? ''
    expect(gradPts.trim().split(/\s+/).length).toBeGreaterThanOrEqual(10)
    await expect(svg.getByTestId('training-loss-right-axis')).toHaveAttribute('data-axis-metric', 'Grad_Norm')
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

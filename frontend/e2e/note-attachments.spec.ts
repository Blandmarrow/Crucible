import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// Dataset note attachments & shared library:
// Health → NotesRail Docs tab (paste, persist across reload, file upload, shared library
// create + link + edit) and Analyst Chat "What gets sent" privacy gating under Notes.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function fakeProvider(request: APIRequestContext, name: string): Promise<string> {
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  return (await r.json()).id
}

test('note attachments: paste, upload, shared library link/edit, and chat context privacy', async ({ page, request }) => {
  const stamp = Date.now()
  const name = `e2e-attachments-${stamp}`
  const libraryTitle = `Shared Style Guide ${stamp}`
  const providerId = await fakeProvider(request, name)
  let createdLibraryId: string | null = null

  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'a1.png')

    // 1. Open Health page and switch to the Docs tab in NotesRail.
    await page.goto(`/datasets/${ds.id}/health`)
    const rail = page.getByRole('complementary', { name: 'Notes' })
    const docsTab = rail.getByRole('tab', { name: /^Docs/ })
    await docsTab.click()
    await expect(docsTab).toHaveAttribute('aria-selected', 'true')
    const docsPanel = rail.getByTestId('docs-panel')
    await expect(docsPanel).toBeVisible()
    // NotesMeter is hidden on the Docs tab.
    await expect(rail.getByRole('meter', { name: 'Notes used of the limit' })).toHaveCount(0)

    // 2. Paste a dataset-private Markdown doc with title, summary, and headings, and verify persistence.
    await docsPanel.getByRole('button', { name: 'Paste text' }).click()
    const pasteDialog = page.getByRole('dialog', { name: 'Paste reference doc' })
    await expect(pasteDialog).toBeVisible()
    await pasteDialog.getByLabel('Title').fill('Lighting Spec')
    await pasteDialog.getByLabel('Summary (optional)').fill('Preferred rim lighting and shadow rules')
    await pasteDialog.getByLabel('Content').fill(
      '# Lighting Rules\n\n## Rim Light\nUse soft rim lighting on dark backdrops.\n\n## Contrast\nAvoid clipped highlights.',
    )
    await pasteDialog.getByRole('button', { name: 'Attach doc' }).click()
    await expect(pasteDialog).toHaveCount(0)

    const pastedRow = docsPanel.getByTestId('attachment-row').filter({ hasText: 'Lighting Spec' })
    await expect(pastedRow).toBeVisible()
    await expect(pastedRow).toContainText('Dataset')
    await expect(pastedRow).toContainText('.md')
    await expect(pastedRow).toContainText('Preferred rim lighting and shadow rules')
    await expect(rail.getByRole('tab', { name: /^Docs/ })).toContainText('1')

    await page.reload()
    await rail.getByRole('tab', { name: /^Docs/ }).click()
    await expect(docsPanel.getByTestId('attachment-row').filter({ hasText: 'Lighting Spec' })).toBeVisible()

    // 3. Upload a .txt file and verify it appears.
    await docsPanel.getByTestId('docs-file-input').setInputFiles({
      name: 'caption-checklist.txt',
      mimeType: 'text/plain',
      buffer: Buffer.from('Check subject pose, lighting direction, and background detail.\n', 'utf-8'),
    })
    const uploadedRow = docsPanel.getByTestId('attachment-row').filter({ hasText: 'caption checklist' })
    await expect(uploadedRow).toBeVisible()
    await expect(uploadedRow).toContainText('.txt')
    await expect(rail.getByRole('tab', { name: /^Docs/ })).toContainText('2')

    // 4. Open Library…, create a shared library doc, link it to this dataset, close modal,
    //    verify the Library badge appears, and edit its summary in AttachmentModal.
    await docsPanel.getByRole('button', { name: 'Library…' }).click()
    const libDialog = page.getByRole('dialog', { name: 'Shared doc library' })
    await expect(libDialog).toBeVisible()

    await libDialog.getByRole('button', { name: 'Paste to library' }).click()
    const pasteLibDialog = page.getByRole('dialog', { name: 'Paste doc to shared library' })
    await expect(pasteLibDialog).toBeVisible()
    await pasteLibDialog.getByLabel('Title').fill(libraryTitle)
    await pasteLibDialog.getByLabel('Summary (optional)').fill('Initial shared summary')
    await pasteLibDialog.getByLabel('Content').fill('# Shared Style\n\nKeep color grading neutral across batches.')
    await pasteLibDialog.getByRole('button', { name: 'Add to library' }).click()
    await expect(pasteLibDialog).toHaveCount(0)

    // Record the created library doc id so we always delete it in finally.
    const libList = await (await request.get('/api/v1/note-attachments/library')).json()
    createdLibraryId = libList.items.find((i: { title: string }) => i.title === libraryTitle)?.id ?? null
    expect(createdLibraryId).toBeTruthy()

    const libRow = libDialog.getByTestId('library-attachment-row').filter({ hasText: libraryTitle })
    await expect(libRow).toBeVisible()
    const linkBox = libRow.getByRole('checkbox', { name: `Link ${libraryTitle} to this dataset` })
    await expect(linkBox).not.toBeChecked()
    await linkBox.check()
    await expect(linkBox).toBeChecked()
    await expect(libRow).toContainText('Linked to 1 dataset')

    await libDialog.getByRole('button', { name: 'Close' }).click()
    await expect(libDialog).toHaveCount(0)

    const linkedRow = docsPanel.getByTestId('attachment-row').filter({ hasText: libraryTitle })
    await expect(linkedRow).toBeVisible()
    await expect(linkedRow).toContainText('Library')
    await expect(linkedRow).toContainText('Initial shared summary')
    await expect(rail.getByRole('tab', { name: /^Docs/ })).toContainText('3')

    // Click to edit the linked library doc's summary in AttachmentModal.
    await linkedRow.getByRole('button', { name: new RegExp(`^${libraryTitle}`) }).click()
    const editDialog = page.getByRole('dialog', { name: 'Edit library doc' })
    await expect(editDialog).toBeVisible()
    await expect(editDialog.getByTestId('library-edit-notice')).toContainText(
      'Shared library doc — edits apply to 1 linked dataset.',
    )
    const summaryInput = editDialog.getByLabel('Summary (optional)')
    await expect(summaryInput).toHaveValue('Initial shared summary')
    await summaryInput.fill('Updated cross-dataset style guidance')
    await editDialog.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(editDialog).toHaveCount(0)

    await expect(linkedRow).toContainText('Updated cross-dataset style guidance')

    // 5. Open Analyst Chat, open "What gets sent", verify Reference attachments appears
    //    under Notes, and verify unchecking Notes removes it.
    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: name })
    await expect(page.getByLabel('Provider')).toHaveValue(providerId)

    await page.getByRole('button', { name: 'What gets sent' }).click()
    const ctxDialog = page.getByRole('dialog', { name: 'What gets sent' })
    await expect(ctxDialog).toBeVisible()

    const notesCheckbox = ctxDialog.getByRole('checkbox', { name: /^Notes/ })
    await expect(notesCheckbox).toBeChecked()
    await expect(ctxDialog).toContainText('attached reference docs')

    const preview = ctxDialog.getByTestId('context-preview')
    await expect(preview).toContainText('Reference attachments')
    await expect(preview).toContainText('Lighting Spec')
    await expect(preview).toContainText(libraryTitle)
    await expect(preview).toContainText('Updated cross-dataset style guidance')

    await notesCheckbox.uncheck()
    await expect(notesCheckbox).not.toBeChecked()
    await expect(preview).not.toContainText('Reference attachments')
    await expect(preview).not.toContainText('Lighting Spec')
    await expect(preview).not.toContainText(libraryTitle)

    await ctxDialog.getByRole('button', { name: 'Close' }).click()
  } finally {
    if (createdLibraryId) {
      await request.delete(`/api/v1/note-attachments/library/${createdLibraryId}`)
    }
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('note attachments: remove confirm, dialog drops, modal width, clashing slug, and cross-dataset delete', async ({ page, request }) => {
  const stamp = Date.now()
  const dsA = await createDatasetViaApi(request, `e2e-att-a-${stamp}`)
  const dsB = await createDatasetViaApi(request, `e2e-att-b-${stamp}`)
  const createdLibIds: string[] = []

  const dropFile = async (locator: ReturnType<typeof page.locator>, filename: string) => {
    const dt = await page.evaluateHandle((name) => {
      const d = new DataTransfer()
      d.items.add(new File(['# Dropped\n\nBody text'], name, { type: 'text/markdown' }))
      return d
    }, filename)
    for (const ev of ['dragenter', 'dragover', 'drop']) {
      await locator.dispatchEvent(ev, { dataTransfer: dt })
    }
  }

  try {
    // Seed colliding private + library docs ("Style") on dsA, and link the library doc to dsB too.
    await request.post(`/api/v1/datasets/${dsA.id}/attachments`, {
      data: { title: 'Style', content: 'Private style doc' },
    })
    const libDoc = await (await request.post('/api/v1/note-attachments/library', {
      data: { title: 'Style', content: 'Shared style doc' },
    })).json()
    createdLibIds.push(libDoc.id)
    await request.post(`/api/v1/datasets/${dsA.id}/attachments/library/${libDoc.id}`)
    await request.post(`/api/v1/datasets/${dsB.id}/attachments/library/${libDoc.id}`)

    // Open dsB first so its Docs query is cached, then navigate client-side to dsA.
    await page.goto(`/datasets/${dsB.id}/health`)
    const rail = page.getByRole('complementary', { name: 'Notes' })
    await rail.getByRole('tab', { name: /^Docs/ }).click()
    await expect(rail.getByTestId('attachment-row')).toHaveCount(1)

    await page.evaluate((id) => {
      history.pushState({}, '', `/datasets/${id}/health`)
      dispatchEvent(new PopStateEvent('popstate'))
    }, dsA.id)
    await rail.getByRole('tab', { name: /^Docs/ }).click()
    await expect(rail.getByTestId('attachment-row')).toHaveCount(2)

    // Finding 14 & 7: clashing library doc shows [lib-style] and dialog is wider than 500 px.
    const libRowOnA = rail.getByTestId('attachment-row').filter({ hasText: 'Library' })
    await libRowOnA.getByRole('button', { name: /^Style/ }).click()
    const editDialog = page.getByRole('dialog', { name: 'Edit library doc' })
    await expect(editDialog).toBeVisible()
    await expect(editDialog).toContainText('[lib-style]')
    const editBox = await editDialog.boundingBox()
    expect(editBox?.width ?? 0).toBeGreaterThan(500)
    await editDialog.getByRole('button', { name: 'Cancel' }).click()

    // Finding 6: dropping a file on Paste dialog does NOT attach to the dataset.
    await rail.getByRole('button', { name: 'Paste text' }).click()
    const pasteDialog = page.getByRole('dialog', { name: 'Paste reference doc' })
    await dropFile(pasteDialog.getByLabel('Content'), 'should-not-attach.md')
    await page.waitForTimeout(400)
    await pasteDialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(rail.getByTestId('attachment-row')).toHaveCount(2)

    // Finding 6 & 7: dropping a file on Library dialog uploads to the library (not dataset), and dialog > 500 px.
    await rail.getByRole('button', { name: 'Library…' }).click()
    const libDialog = page.getByRole('dialog', { name: 'Shared doc library' })
    await expect(libDialog).toBeVisible()
    const libBox = await libDialog.boundingBox()
    expect(libBox?.width ?? 0).toBeGreaterThan(500)
    await dropFile(libDialog, `dropped-lib-${stamp}.md`)
    const droppedRow = libDialog.getByTestId('library-attachment-row').filter({ hasText: `dropped lib ${stamp}` })
    await expect(droppedRow).toBeVisible()
    // Record dropped library doc for cleanup.
    const libList = await (await request.get('/api/v1/note-attachments/library')).json()
    const droppedItem = libList.items.find((i: { title: string }) => i.title === `dropped lib ${stamp}`)
    if (droppedItem) createdLibIds.push(droppedItem.id)
    // Dataset still has only its original 2 rows.
    await expect(rail.getByTestId('attachment-row')).toHaveCount(2)

    // Finding 13: deleting the shared "Style" library doc invalidates dsB's cached Docs list too.
    const sharedRow = libDialog.getByTestId('library-attachment-row').filter({ hasText: /^Style\b/ }).first()
    await sharedRow.getByRole('button', { name: 'Delete Style' }).click()
    await sharedRow.getByRole('button', { name: 'Confirm delete' }).click()
    await expect(sharedRow).toHaveCount(0)
    await libDialog.getByRole('button', { name: 'Close' }).click()
    await expect(rail.getByTestId('attachment-row')).toHaveCount(1)

    // Finding 4: Remove on dataset-private doc requires inline confirmation (Cancel keeps it, Confirm deletes it).
    const privRow = rail.getByTestId('attachment-row').filter({ hasText: 'Dataset' })
    await privRow.getByRole('button', { name: 'Remove Style' }).click()
    await expect(privRow).toContainText('Remove this doc permanently?')
    await privRow.getByRole('button', { name: 'Cancel' }).click()
    await expect(rail.getByTestId('attachment-row')).toHaveCount(1)

    await privRow.getByRole('button', { name: 'Remove Style' }).click()
    await privRow.getByRole('button', { name: 'Confirm remove' }).click()
    await expect(rail.getByTestId('attachment-row')).toHaveCount(0)

    // Navigate back client-side to dsB (within staleTime): dsB's list must now be empty too!
    await page.evaluate((id) => {
      history.pushState({}, '', `/datasets/${id}/health`)
      dispatchEvent(new PopStateEvent('popstate'))
    }, dsB.id)
    await rail.getByRole('tab', { name: /^Docs/ }).click()
    await expect(rail.getByTestId('attachment-row')).toHaveCount(0)
  } finally {
    for (const id of createdLibIds) {
      await request.delete(`/api/v1/note-attachments/library/${id}`)
    }
  }
})

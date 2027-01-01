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

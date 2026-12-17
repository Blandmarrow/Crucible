import { test, expect } from '@playwright/test'
import { createDatasetViaApi } from './helpers'

// The notes limits as settings (the M12 review pass): Settings → Analyst sets each
// scope's limit, a bar per provider shows what full notes would take of its context, and
// the Health page's notes take the new limit, past the old 2,000 for one note. See
// docs/dev/analyst/notes.md § The caps.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('notes limits: set in Settings → Analyst, shown against a context, honoured by the notes', async ({ page, request }) => {
  const name = `e2e-notes-limits-${Date.now()}`
  // A typed context, so the bar has a size without asking the fake server.
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat', context_tokens: 8000 },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    await page.goto('/settings')
    await page.getByRole('button', { name: 'Analyst', exact: true }).click()

    // The defaults: (4,000 + 2,000) / 4 = 1,500 tokens, 19% of 8,000, under the warning.
    const share = page.getByTestId(`notes-share-${providerId}`)
    await expect(share).toContainText("19% of fake-chat's 8,000-token context")
    await expect(share).not.toContainText('little room')

    // (6,500 + 2,000) / 4 = 2,125 tokens, 27%: past a quarter, so it warns.
    const perDataset = page.getByLabel('Per dataset (characters)')
    await perDataset.fill('6500')
    await perDataset.blur()
    await expect(share).toContainText('27%')
    await expect(share).toContainText('little room is left')
    await page.getByRole('button', { name: 'Save limits' }).click()
    await expect(page.getByText('Notes limits saved')).toBeVisible()
    const stored = await (await request.get('/api/v1/settings/thresholds')).json()
    expect(stored.analyst_dataset_notes_chars).toBe(6500)

    // The Health page's counter takes the new limit, and one note may pass 2,000.
    const ds = await createDatasetViaApi(request, name)
    await page.goto(`/datasets/${ds.id}/health`)
    await expect(page.getByText('/ 6,500 characters')).toBeVisible()
    const add = page.getByLabel('Add to Preferences')
    await add.fill('x'.repeat(2500))
    await expect(add).toHaveValue('x'.repeat(2500))
    await page.getByRole('region', { name: 'Preferences' }).getByRole('button', { name: 'Add', exact: true }).click()
    await expect(page.getByText('2,500 / 6,500 characters')).toBeVisible()
  } finally {
    await request.patch('/api/v1/settings/thresholds', {
      data: { analyst_dataset_notes_chars: 4000, analyst_app_notes_chars: 2000 },
    })
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

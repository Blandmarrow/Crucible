import { test, expect } from '@playwright/test'
import { createDatasetViaApi } from './helpers'

test.describe('In-app documentation browser', () => {
  test('TopBar button opens current page guide, supports sidebar navigation, search, and Escape', async ({ page }) => {
    await page.goto('/datasets')

    // TopBar Documentation button sits next to Keyboard shortcuts and opens Datasets guide.
    const docsBtn = page.getByTestId('topbar-docs-btn')
    await expect(docsBtn).toBeVisible()
    await docsBtn.click()

    const modal = page.getByTestId('doc-viewer-modal')
    await expect(modal).toBeVisible()
    await expect(modal.getByTestId('doc-viewer-title')).toHaveText('Datasets')
    await expect(modal.getByTestId('doc-viewer-sidebar')).toBeVisible()
    await expect(modal.getByTestId('doc-viewer-nav-datasets')).toHaveAttribute('aria-current', 'page')

    // Clicking Feature Reference in the sidebar navigates there and enables Back.
    await modal.getByTestId('doc-viewer-nav-features').click()
    await expect(modal.getByTestId('doc-viewer-title')).toHaveText('Feature Reference')
    await expect(modal.getByTestId('doc-viewer-nav-features')).toHaveAttribute('aria-current', 'page')
    await expect(modal.getByTestId('doc-viewer-back')).toBeVisible()

    // Back returns to Datasets.
    await modal.getByTestId('doc-viewer-back').click()
    await expect(modal.getByTestId('doc-viewer-title')).toHaveText('Datasets')

    // Full-text search hits a specific section and jumps directly to that heading.
    const searchInput = modal.getByTestId('doc-viewer-search')
    await searchInput.fill('delimiter mode')
    const results = modal.getByTestId('doc-viewer-search-results')
    await expect(results).toBeVisible()
    const hit = results.getByRole('button', { name: /AI Captioning.*Delimiter mode/i }).first()
    await expect(hit).toBeVisible()
    await hit.click()

    await expect(modal.getByTestId('doc-viewer-title')).toHaveText('AI Captioning')
    await expect(modal.locator('h2#delimiter-mode')).toHaveText('Delimiter mode')
    await expect(modal.getByTestId('doc-viewer-section-select')).toHaveValue('delimiter-mode')

    // First Escape while search has text clears the query without closing the modal.
    await searchInput.focus()
    await page.keyboard.press('Escape')
    await expect(searchInput).toHaveValue('')
    await expect(modal).toBeVisible()

    // Sidebar toggle hides and restores the guides list.
    await modal.getByTestId('doc-viewer-sidebar-toggle').click()
    await expect(modal.getByTestId('doc-viewer-sidebar')).toHaveCount(0)
    await modal.getByTestId('doc-viewer-sidebar-toggle').click()
    await expect(modal.getByTestId('doc-viewer-sidebar')).toBeVisible()

    // Second Escape closes the modal and restores focus to the TopBar Documentation button.
    await page.keyboard.press('Escape')
    await expect(modal).toHaveCount(0)
    await expect(docsBtn).toBeFocused()
  })

  test('opens matching guide from a dataset page and from the ? Guide popover', async ({ page, request }) => {
    const ds = await createDatasetViaApi(request, `e2e-docs-browser-${Date.now()}`)
    await page.goto(`/datasets/${ds.id}/captioning`)

    // TopBar button on Captioning opens AI Captioning directly.
    await page.getByTestId('topbar-docs-btn').click()
    const modal = page.getByTestId('doc-viewer-modal')
    await expect(modal).toBeVisible()
    await expect(modal.getByTestId('doc-viewer-title')).toHaveText('AI Captioning')
    await page.keyboard.press('Escape')
    await expect(modal).toHaveCount(0)

    // ? Guide popover includes "Read full documentation", opens AI Captioning, and restores focus to ? Guide.
    const guideBtn = page.getByRole('button', { name: 'About Captioning' })
    await guideBtn.click()
    await page.getByTestId('page-guide-full-docs').click()
    await expect(modal).toBeVisible()
    await expect(modal.getByTestId('doc-viewer-title')).toHaveText('AI Captioning')
    await page.keyboard.press('Escape')
    await expect(modal).toHaveCount(0)
    await expect(guideBtn).toBeFocused()
  })

  test('resolves active pane in Split View and auto-collapses sidebar on narrow viewports', async ({ page, request }) => {
    const ds = await createDatasetViaApi(request, `e2e-docs-split-${Date.now()}`)
    await page.goto(`/datasets/${ds.id}/gallery`)

    // Enter Split View, split horizontally, and switch the active second pane to Stats.
    await page.getByRole('button', { name: 'Enter split view' }).click()
    await page.getByRole('button', { name: 'Split horizontal (side by side)' }).first().click()
    const secondPane = page.getByTestId('pane-leaf').nth(1)
    await secondPane.click()
    await secondPane.getByRole('combobox').first().selectOption('stats')

    // TopBar Documentation button opens Statistics Dashboard (active pane), not Gallery (first pane).
    await page.getByTestId('topbar-docs-btn').click()
    const modal = page.getByTestId('doc-viewer-modal')
    await expect(modal).toBeVisible()
    await expect(modal.getByTestId('doc-viewer-title')).toHaveText('Statistics Dashboard')
    await page.keyboard.press('Escape')
    await expect(modal).toHaveCount(0)

    // Exit Split View so saved layout stays clean for subsequent checks.
    await page.getByRole('button', { name: 'Exit split view' }).click()

    // On a narrow viewport (< 720px), sidebar starts closed and auto-closes on selection while keeping focus inside the dialog.
    await page.setViewportSize({ width: 640, height: 800 })
    await page.getByTestId('topbar-docs-btn').click()
    await expect(modal).toBeVisible()
    await expect(modal.getByTestId('doc-viewer-sidebar')).toHaveCount(0)
    await modal.getByTestId('doc-viewer-sidebar-toggle').click()
    await expect(modal.getByTestId('doc-viewer-sidebar')).toBeVisible()
    await modal.getByTestId('doc-viewer-nav-features').click()
    await expect(modal.getByTestId('doc-viewer-sidebar')).toHaveCount(0)
    await expect(modal.getByTestId('doc-viewer-title')).toHaveText('Feature Reference')
    await expect.poll(() =>
      page.evaluate(() => Boolean(document.activeElement?.closest('[role="dialog"]'))),
    ).toBe(true)
    await page.keyboard.press('Escape')
    await expect(modal).toHaveCount(0)
  })
})

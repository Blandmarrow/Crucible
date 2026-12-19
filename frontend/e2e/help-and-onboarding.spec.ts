import { test, expect } from '@playwright/test'
import { ONBOARDING_DISMISSED_KEY } from '../src/constants/storage'
import { clickBarAction, createDatasetViaApi, uploadViaApi } from './helpers'

test.describe('Help popovers and first-run onboarding', () => {
  test('PageGuide opens, closes on Escape, and returns focus to trigger', async ({ page }) => {
    await page.goto('/datasets')
    const trigger = page.getByRole('button', { name: 'About Datasets' })
    await expect(trigger).toBeVisible()

    await trigger.click()
    const dialog = page.getByRole('dialog', { name: 'Managing datasets' })
    await expect(dialog).toBeVisible()

    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(trigger).toBeFocused()
  })

  test('HelpTip opens on click and closes on Escape without leaving page', async ({ page }) => {
    await page.goto('/settings')
    await page.getByRole('button', { name: 'Gallery' }).click()
    const tipTrigger = page.getByRole('button', { name: 'How the style match meter works' })
    await expect(tipTrigger).toBeVisible()

    await tipTrigger.click()
    const tipDialog = page.getByRole('dialog', { name: 'How the style match meter works' })
    await expect(tipDialog).toBeVisible()

    await page.keyboard.press('Escape')
    await expect(tipDialog).toBeHidden()
    await expect(tipTrigger).toBeFocused()
  })

  test('Getting started checklist can be dismissed, persists across reload, and reopens from Guide', async ({ page }) => {
    await page.goto('/datasets')
    await page.evaluate((k: string) => localStorage.removeItem(k), ONBOARDING_DISMISSED_KEY)
    await page.reload()

    // Open via Guide so this works regardless of whether existing datasets already have captions
    const guideBtn = page.getByRole('button', { name: 'About Datasets' })
    await expect(guideBtn).toBeVisible()
    await guideBtn.click()
    await page.getByRole('button', { name: 'Show getting started checklist' }).click()

    const card = page.getByTestId('getting-started-card')
    await expect(card).toBeVisible()
    await expect(card.getByText('1. Add images')).toBeVisible()
    await expect(card.getByText('4. Export for training')).toBeVisible()

    await card.getByRole('button', { name: 'Dismiss' }).click()
    await expect(card).toBeHidden()

    await page.reload()
    await expect(page.getByText('Loading…')).toBeHidden()
    await expect(page.getByTestId('getting-started-card')).toBeHidden()

    await page.getByRole('button', { name: 'About Datasets' }).click()
    await page.getByRole('button', { name: 'Show getting started checklist' }).click()
    await expect(page.getByTestId('getting-started-card')).toBeVisible()
  })

  test('Escape closes a HelpTip inside a modal without closing the modal', async ({ page, request }) => {
    const ds = await createDatasetViaApi(request, `e2e-helptip-modal-${Date.now()}`)
    await uploadViaApi(request, ds.id, 'a.png')

    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByTestId('select-all-btn').click()
    await clickBarAction(page, 'Remove WM')

    const modal = page.getByRole('dialog', { name: 'Remove Watermark — 1 image' })
    await expect(modal).toBeVisible()

    const tipTrigger = modal.getByRole('button', { name: 'How watermark removal works' })
    await tipTrigger.click()
    const tipDialog = page.getByRole('dialog', { name: 'How watermark removal works' })
    await expect(tipDialog).toBeVisible()

    // First Escape closes only the HelpTip and returns focus to its trigger.
    await page.keyboard.press('Escape')
    await expect(tipDialog).toBeHidden()
    await expect(modal).toBeVisible()
    await expect(tipTrigger).toBeFocused()

    // Second Escape closes the enclosing modal.
    await page.keyboard.press('Escape')
    await expect(modal).toBeHidden()
  })
})

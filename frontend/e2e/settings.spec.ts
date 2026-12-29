import { test, expect } from '@playwright/test'

// Change a quality threshold, save, reload, and confirm it persisted server-side.
// getByLabel works here because the Quality Thresholds fields carry real label/input
// associations — as do the API Keys rows below, since SecretField adopted the same
// `useId` + `htmlFor` pattern.
test('a quality threshold persists across reload', async ({ page }) => {
  await page.goto('/settings')
  await page.getByRole('button', { name: 'Quality Thresholds' }).click()

  const field = page.getByLabel('Blur threshold')
  await field.fill('137.5')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Thresholds saved')).toBeVisible()

  await page.reload()
  await page.getByRole('button', { name: 'Quality Thresholds' }).click()
  await expect(page.getByLabel('Blur threshold')).toHaveValue('137.5')
})

// Settings → Analyst saves into the same thresholds query from its own sections, and the
// page used to refill its whole form whenever that query changed.
test('saving on the Analyst tab keeps an unsaved edit on another tab', async ({ page }) => {
  await page.goto('/settings')
  await page.getByRole('button', { name: 'Quality Thresholds' }).click()
  await page.getByLabel('Blur threshold').fill('141.5')

  await page.getByRole('button', { name: 'Analyst', exact: true }).click()
  const snapshots = page.getByLabel('Take a snapshot before each action')
  const was = await snapshots.isChecked()
  await snapshots.click()
  await expect(snapshots).toBeChecked({ checked: !was })

  await page.getByRole('button', { name: 'Quality Thresholds' }).click()
  await expect(page.getByLabel('Blur threshold')).toHaveValue('141.5')
  // Put the setting back: the suite shares one database.
  await page.getByRole('button', { name: 'Analyst', exact: true }).click()
  await snapshots.click()
  await expect(snapshots).toBeChecked({ checked: was })
})

// Light mode (issue #19). The page background is asserted as well as the
// attribute, so a token block that stops matching `data-theme` fails here too.
const LIGHT_BG = 'rgb(213, 216, 215)' // --bg under [data-theme="light"]
const DARK_BG = 'rgb(7, 9, 11)'

async function openAppearance(page: import('@playwright/test').Page) {
  await page.goto('/settings')
  await page.getByRole('button', { name: 'UI Behavior' }).click()
}

test('light mode applies at once and survives a reload', async ({ page }) => {
  await openAppearance(page)
  const html = page.locator('html')
  await expect(html).toHaveAttribute('data-theme', 'dark')
  await expect(page.locator('body')).toHaveCSS('background-color', DARK_BG)

  await page.getByRole('radio', { name: /^Light/ }).check()
  await expect(html).toHaveAttribute('data-theme', 'light')
  await expect(page.locator('body')).toHaveCSS('background-color', LIGHT_BG)

  await page.reload()
  await expect(html).toHaveAttribute('data-theme', 'light')
  await expect(page.locator('body')).toHaveCSS('background-color', LIGHT_BG)
  await page.getByRole('button', { name: 'UI Behavior' }).click()
  await expect(page.getByRole('radio', { name: /^Light/ })).toBeChecked()
})

test('Match system follows the OS setting both ways', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await openAppearance(page)
  await page.getByRole('radio', { name: /^Match system/ }).check()
  const html = page.locator('html')
  await expect(html).toHaveAttribute('data-theme', 'dark')

  await page.emulateMedia({ colorScheme: 'light' })
  await expect(html).toHaveAttribute('data-theme', 'light')
  await page.emulateMedia({ colorScheme: 'dark' })
  await expect(html).toHaveAttribute('data-theme', 'dark')
})

// The inline script in index.html sets the theme before the app's module runs.
// main.tsx never sets data-theme itself, so without that script the attribute
// would be missing when the document finishes parsing — the dark flash.
test('a saved light theme is set before the page finishes parsing', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('crucible-theme', 'light')
    document.addEventListener('DOMContentLoaded', () => {
      ;(window as unknown as { __themeAtParse?: string }).__themeAtParse =
        document.documentElement.dataset.theme
    })
  })
  await page.goto('/')
  await expect
    .poll(() => page.evaluate(() => (window as unknown as { __themeAtParse?: string }).__themeAtParse))
    .toBe('light')
})

// Save a key on the API Keys tab, then clear it. Asserted on the presence and absence of
// "Saved here" rather than on "Not set": if the shell running the tests exports HF_TOKEN,
// the backend inherits it and the cleared state is "Inherited from .env", not "Not set".
test('an API key saves and clears', async ({ page }) => {
  await page.goto('/settings')
  await page.getByRole('button', { name: 'API Keys' }).click()

  // The row is a labelled group, so scoping to it needs no DOM walk — which matters
  // because all three rows carry a "Save" button with the same accessible name.
  const row = page.getByRole('group', { name: 'Gelbooru user ID' })
  await row.getByLabel('Gelbooru user ID').fill('e2e-user-9876')
  await row.getByRole('button', { name: 'Save', exact: true }).click()

  await expect(row.getByText(/Saved here/)).toBeVisible()
  await expect(row.getByText('*********9876')).toBeVisible()

  await row.getByRole('button', { name: 'Clear' }).click()
  await expect(row.getByText(/Saved here/)).toBeHidden()
})

// Settings → LLM Providers → Local GPU Handoff checkbox (M13 Phase 2): toggling on also
// defaults "CLIP text queries on CPU" to on, and both persist across reload.
test('Local GPU Handoff toggle on LLM Providers persists and defaults CLIP on CPU on', async ({ page, request }) => {
  const before = await (await request.get('/api/v1/settings/thresholds')).json()
  try {
    await request.patch('/api/v1/settings/thresholds', {
      data: { llm_gpu_handoff: false, clip_text_on_cpu: false },
    })

    await page.goto('/settings')
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    const toggle = page.getByTestId('llm-gpu-handoff-toggle')
    await expect(toggle).not.toBeChecked()

    await toggle.click()
    await expect(toggle).toBeChecked()
    await expect.poll(async () => {
      const t = await (await request.get('/api/v1/settings/thresholds')).json()
      return { handoff: t.llm_gpu_handoff, clipCpu: t.clip_text_on_cpu }
    }).toEqual({ handoff: true, clipCpu: true })

    await page.reload()
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    await expect(page.getByTestId('llm-gpu-handoff-toggle')).toBeChecked()

    await page.getByTestId('llm-gpu-handoff-toggle').click()
    await expect(page.getByTestId('llm-gpu-handoff-toggle')).not.toBeChecked()
    await expect.poll(async () => {
      const t = await (await request.get('/api/v1/settings/thresholds')).json()
      return t.llm_gpu_handoff
    }).toBe(false)
  } finally {
    await request.patch('/api/v1/settings/thresholds', {
      data: {
        llm_gpu_handoff: before.llm_gpu_handoff,
        clip_text_on_cpu: before.clip_text_on_cpu,
      },
    })
  }
})

// Resetting or saving on Quality Thresholds or Versioning only touches that tab's
// fields: auto_rescan_on_open and unsaved edits on the other tab stay intact (N16).
test('tab-scoped Reset and Save on Quality Thresholds and Versioning preserve other tabs', async ({ page, request }) => {
  const before = await (await request.get('/api/v1/settings/thresholds')).json()
  try {
    const seed = await request.patch('/api/v1/settings/thresholds', {
      data: {
        blur_threshold: 150,
        auto_unload_after_scoring: false,
        versioning_mode: 'manual',
        auto_rescan_on_open: true,
      },
    })
    expect(seed.status()).toBe(200)

    await page.goto('/settings')

    // Make an unsaved edit on Versioning, then reset & save on Quality Thresholds.
    await page.getByRole('button', { name: 'Versioning', exact: true }).click()
    await page.getByRole('radio', { name: /^Automatic/ }).check()

    await page.getByRole('button', { name: 'Quality Thresholds', exact: true }).click()
    await expect(page.getByLabel('Blur threshold')).toHaveValue('150')
    await page.getByRole('button', { name: 'Reset to defaults' }).click()
    await expect(page.getByLabel('Blur threshold')).toHaveValue('100')
    await expect(page.getByLabel('Unload scoring models when a run finishes')).toBeChecked()
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Thresholds saved')).toBeVisible()

    // Quality defaults saved, while Versioning on the server and auto_rescan_on_open stayed untouched.
    await expect.poll(async () => {
      const t = await (await request.get('/api/v1/settings/thresholds')).json()
      return {
        blur: t.blur_threshold,
        autoUnload: t.auto_unload_after_scoring,
        versioning: t.versioning_mode,
        autoRescan: t.auto_rescan_on_open,
      }
    }).toEqual({
      blur: 100,
      autoUnload: true,
      versioning: 'manual',
      autoRescan: true,
    })

    // Unsaved Versioning edit survived Quality reset+save; make an unsaved Quality edit,
    // then reset & save on Versioning and verify Quality + auto_rescan_on_open stay intact.
    await page.getByLabel('Blur threshold').fill('175')
    await page.getByRole('button', { name: 'Versioning', exact: true }).click()
    await expect(page.getByRole('radio', { name: /^Automatic/ })).toBeChecked()
    await page.getByRole('button', { name: 'Reset to defaults' }).click()
    await expect(page.getByRole('radio', { name: /^Off/ })).toBeChecked()
    await page.getByRole('button', { name: 'Save', exact: true }).click()

    await expect.poll(async () => {
      const t = await (await request.get('/api/v1/settings/thresholds')).json()
      return {
        blur: t.blur_threshold,
        versioning: t.versioning_mode,
        autoRescan: t.auto_rescan_on_open,
      }
    }).toEqual({
      blur: 100,
      versioning: 'off',
      autoRescan: true,
    })

    await page.getByRole('button', { name: 'Quality Thresholds', exact: true }).click()
    await expect(page.getByLabel('Blur threshold')).toHaveValue('175')
  } finally {
    await request.patch('/api/v1/settings/thresholds', {
      data: {
        blur_threshold: before.blur_threshold,
        noise_threshold: before.noise_threshold,
        uniformity_threshold: before.uniformity_threshold,
        duplicate_threshold: before.duplicate_threshold,
        watermark_threshold: before.watermark_threshold,
        nsfw_threshold: before.nsfw_threshold,
        gdino_threshold: before.gdino_threshold,
        sam3_threshold: before.sam3_threshold,
        auto_unload_after_scoring: before.auto_unload_after_scoring,
        versioning_mode: before.versioning_mode,
        auto_rescan_on_open: before.auto_rescan_on_open,
      },
    })
  }
})

// Settings → LLM Providers → Ollama exposes Max concurrent requests, Max image size,
// and Timeout with a shared Save button (N3).
test('Ollama settings on LLM Providers tab save and persist across reload', async ({ page, request }) => {
  const before = await (await request.get('/api/v1/settings/thresholds')).json()
  try {
    await page.goto('/settings')
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()

    const panel = page.getByTestId('ollama-settings-panel')
    await expect(panel).toBeVisible()

    const maxPx = panel.getByLabel('Max image size')
    const timeout = panel.getByLabel('Timeout')
    const concurrent = panel.getByLabel('Max concurrent requests')
    const saveBtn = panel.getByRole('button', { name: 'Save', exact: true })

    await expect(saveBtn).toBeDisabled()

    await concurrent.fill('2')
    await concurrent.blur()
    await maxPx.fill('1536')
    await maxPx.blur()
    await timeout.fill('180')
    await timeout.blur()

    await expect(saveBtn).toBeEnabled()
    await saveBtn.click()
    await expect(page.getByText('Thresholds saved')).toBeVisible()

    await expect.poll(async () => {
      const t = await (await request.get('/api/v1/settings/thresholds')).json()
      return {
        concurrent: t.ollama_max_concurrent,
        maxPx: t.ollama_image_max_px,
        timeout: t.ollama_timeout_s,
      }
    }).toEqual({ concurrent: 2, maxPx: 1536, timeout: 180 })

    await page.reload()
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    const reloaded = page.getByTestId('ollama-settings-panel')
    await expect(reloaded.getByLabel('Max concurrent requests')).toHaveValue('2')
    await expect(reloaded.getByLabel('Max image size')).toHaveValue('1536')
    await expect(reloaded.getByLabel('Timeout')).toHaveValue('180')
  } finally {
    await request.patch('/api/v1/settings/thresholds', {
      data: {
        ollama_max_concurrent: before.ollama_max_concurrent,
        ollama_image_max_px: before.ollama_image_max_px,
        ollama_timeout_s: before.ollama_timeout_s,
      },
    })
  }
})

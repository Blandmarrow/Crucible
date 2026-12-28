import { test, expect } from '@playwright/test'
import type { APIRequestContext, Locator, Page } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// M12 F4: gallery cards dragged onto an analyst chat open beside the gallery attach to
// the chat's next message. dnd-kit starts a drag after 8px of travel, so the drag is
// driven in steps (see `dragTo` in comfy-dnd.spec.ts and docs/dev/comfyui/library-dnd.md
// § Testing for the viewport trap). The chat is never started by the gesture itself:
// each journey opens it beside the gallery first.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function makeProvider(request: APIRequestContext, stamp: string): Promise<string> {
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-drop-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const id: string = (await r.json()).id
  const probe = await request.post(`/api/v1/providers/${id}/probe-vision`, { data: {} })
  expect(probe.status(), await probe.text()).toBeLessThan(300)
  return id
}

async function makeChat(request: APIRequestContext, datasetId: string, providerId: string, title: string) {
  const c = await request.post(`/api/v1/datasets/${datasetId}/chats`, { data: { provider_id: providerId, title } })
  expect(c.status(), await c.text()).toBe(201)
}

/** Press on `source`, travel past dnd-kit's 8px activation, then hover over `target`'s centre. */
async function dragOnto(page: Page, source: Locator, target: Locator) {
  await target.scrollIntoViewIfNeeded()
  await source.scrollIntoViewIfNeeded()
  const s = (await source.boundingBox())!
  await page.mouse.move(s.x + s.width / 2, s.y + s.height / 2)
  await page.mouse.down()
  await page.mouse.move(s.x + s.width / 2 + 12, s.y + s.height / 2 + 12, { steps: 4 })
  const t = (await target.boundingBox())!
  await page.mouse.move(t.x + t.width / 2, t.y + t.height / 2, { steps: 12 })
  await page.mouse.move(t.x + t.width / 2, t.y + t.height / 2 + 1, { steps: 2 })
}

/** The first pane's gallery tile for `name`, and the chat pane beside it, on `ds`. */
async function openGalleryWithChat(page: Page, datasetId: string, chatTitle: string) {
  await page.goto(`/datasets/${datasetId}/gallery`)
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  const chat = panes.nth(1)
  await expect(chat.getByLabel('Chat title')).toBeVisible()
  const toggle = chat.getByTestId('chat-threads-toggle')
  if (await toggle.isVisible()) {
    await toggle.click()
  }
  await chat.getByRole('button', { name: new RegExp(`^${chatTitle}`) }).click()
  await expect(chat.getByLabel('Chat title')).toHaveValue(chatTitle)
  return { gallery: panes.nth(0), chat }
}

const tile = (gallery: Locator, name: string) =>
  gallery.getByTestId('gallery-tile').filter({ has: gallery.page().getByTestId(`select-${name}`) })

test('one card dragged onto the chat beside is attached, with a chip and a ring on the way', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const providerId = await makeProvider(request, stamp)
  try {
    const ds = await createDatasetViaApi(request, `e2e-drop-one-${stamp}`)
    for (let i = 0; i < 3; i++) await uploadViaApi(request, ds.id, `d${i}.png`)
    await makeChat(request, ds.id, providerId, 'Drop chat')
    const { gallery, chat } = await openGalleryWithChat(page, ds.id, 'Drop chat')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(3)

    await dragOnto(page, tile(gallery, 'd0.png'), chat.getByLabel('Message'))
    await expect(page.getByTestId('drag-chat-chip')).toHaveText('Ask the analyst')
    await expect(chat.locator('[data-chat-drop]')).toHaveAttribute('data-drop-hover', 'true')
    await page.mouse.up()

    await expect(chat.getByTestId('chat-attachment')).toHaveCount(1)
    await expect(chat.getByTestId('chat-attachments')).toContainText('1 / 8')
    await expect(chat.locator('[data-chat-drop]')).not.toHaveAttribute('data-drop-hover', 'true')
    await expect(page.getByText('Attached 1 image to the chat.')).toBeVisible()
    // The gesture opened no detail page.
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(3)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('a selected card carries the whole selection onto the chat', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const providerId = await makeProvider(request, stamp)
  try {
    const ds = await createDatasetViaApi(request, `e2e-drop-sel-${stamp}`)
    for (let i = 0; i < 3; i++) await uploadViaApi(request, ds.id, `s${i}.png`)
    await makeChat(request, ds.id, providerId, 'Selection chat')
    const { gallery, chat } = await openGalleryWithChat(page, ds.id, 'Selection chat')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(3)

    await gallery.getByTestId('select-s0.png').click()
    await gallery.getByTestId('select-s1.png').click()
    await expect(gallery.locator('[data-testid="gallery-tile"][data-selected="true"]')).toHaveCount(2)

    await dragOnto(page, tile(gallery, 's1.png'), chat.getByLabel('Message'))
    await expect(page.getByTestId('drag-chat-chip')).toHaveText('Ask the analyst')
    await page.mouse.up()

    await expect(chat.getByTestId('chat-attachment')).toHaveCount(2)
    await expect(chat.getByTestId('chat-attachments')).toContainText('2 / 8')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test("a card dropped on another dataset's chat is refused", async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const providerId = await makeProvider(request, stamp)
  try {
    const here = await createDatasetViaApi(request, `e2e-drop-here-${stamp}`)
    const other = await createDatasetViaApi(request, `e2e-drop-other-${stamp}`)
    await uploadViaApi(request, here.id, 'h0.png')
    await uploadViaApi(request, other.id, 'o0.png')
    await makeChat(request, other.id, providerId, 'Other chat')

    await page.goto(`/datasets/${here.id}/gallery`)
    await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const gallery = panes.nth(0)
    const chat = panes.nth(1)
    // The chat pane keeps its own dataset: point it at the other one.
    await chat.getByRole('combobox').nth(1).selectOption(other.id)
    await expect(chat.getByLabel('Chat title')).toBeVisible()
    const toggle = chat.getByTestId('chat-threads-toggle')
    if (await toggle.isVisible()) {
      await toggle.click()
    }
    await chat.getByRole('button', { name: /^Other chat/ }).click()
    await expect(chat.getByLabel('Chat title')).toHaveValue('Other chat')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(1)

    await dragOnto(page, tile(gallery, 'h0.png'), chat.getByLabel('Message'))
    await expect(page.getByTestId('drag-chat-chip')).toHaveText("Another dataset's chat")
    await page.mouse.up()

    await expect(
      page.getByText("That chat is about another dataset. Drop images on this dataset's chat."),
    ).toBeVisible()
    await expect(chat.getByTestId('chat-attachment')).toHaveCount(0)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('in Custom order, a drop on the chat attaches and never reorders the grid', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const providerId = await makeProvider(request, stamp)
  try {
    const ds = await createDatasetViaApi(request, `e2e-drop-order-${stamp}`)
    for (let i = 0; i < 4; i++) await uploadViaApi(request, ds.id, `c${i}.png`)
    await makeChat(request, ds.id, providerId, 'Order chat')
    const { gallery, chat } = await openGalleryWithChat(page, ds.id, 'Order chat')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(4)

    await gallery.getByLabel('Sort').selectOption({ label: 'Custom order' })
    // Choosing it for the first time writes the current arrangement as the custom order.
    await expect(page.getByText('Custom order initialized')).toBeVisible()
    const order = () =>
      gallery.getByTestId('gallery-tile').evaluateAll((els) =>
        els.map((e) => e.querySelector('img')?.getAttribute('alt') ?? ''))
    const before = await order()
    expect(before).toHaveLength(4)
    const saved = async () =>
      (await (await request.get('/api/v1/images/', {
        params: { dataset_id: ds.id, sort: 'sort_order', order: 'asc', limit: '10' },
      })).json()).map((i: { filename: string }) => i.filename)
    const savedBefore = await saved()

    // Drag the first card over the chat, past where the grid's other cards sit.
    await dragOnto(page, tile(gallery, before[0]), chat.getByLabel('Message'))
    await expect(page.getByTestId('drag-chat-chip')).toHaveText('Ask the analyst')
    await page.mouse.up()

    await expect(chat.getByTestId('chat-attachment')).toHaveCount(1)
    expect(await order()).toEqual(before)
    expect(await saved()).toEqual(savedBefore)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

/** The gallery grid's scroll container, found from a tile: the nearest ancestor whose
 *  computed overflow-y is auto or scroll and that really overflows. Read its scrollTop. */
async function gridScrollTop(gallery: Locator): Promise<number> {
  return gallery.getByTestId('gallery-tile').first().evaluate((el) => {
    for (let n = el.parentElement; n; n = n.parentElement) {
      const oy = getComputedStyle(n).overflowY
      if ((oy === 'auto' || oy === 'scroll') && n.scrollHeight > n.clientHeight) return n.scrollTop
    }
    return -1
  })
}

/** The grid scroll container's bottom edge, in viewport pixels. */
async function gridBottom(gallery: Locator): Promise<number> {
  return gallery.getByTestId('gallery-tile').first().evaluate((el) => {
    for (let n = el.parentElement; n; n = n.parentElement) {
      const oy = getComputedStyle(n).overflowY
      if ((oy === 'auto' || oy === 'scroll') && n.scrollHeight > n.clientHeight) return n.getBoundingClientRect().bottom
    }
    return -1
  })
}

test('in a scrolling gallery, hovering the chat does not autoscroll the grid away from it', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const providerId = await makeProvider(request, stamp)
  try {
    await page.setViewportSize({ width: 1280, height: 560 })
    const ds = await createDatasetViaApi(request, `e2e-drop-scroll-${stamp}`)
    await Promise.all(Array.from({ length: 40 }, (_, i) => uploadViaApi(request, ds.id, `g${String(i).padStart(2, '0')}.png`)))
    await makeChat(request, ds.id, providerId, 'Scroll chat')
    const { gallery, chat } = await openGalleryWithChat(page, ds.id, 'Scroll chat')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(40)
    // The grid must really scroll, or the journey proves nothing.
    expect(await gridScrollTop(gallery)).toBeGreaterThanOrEqual(0)

    await dragOnto(page, gallery.getByTestId('gallery-tile').first(), chat.getByLabel('Message'))
    await expect(page.getByTestId('drag-chat-chip')).toHaveText('Ask the analyst')
    const before = await gridScrollTop(gallery)
    // Hover inside the chat pane, level with the bottom of the grid's scroll container:
    // dnd-kit autoscrolls the grid when the pointer's y is in the container's bottom band,
    // whatever its x. Without the `autoScroll` guard the grid scrolls here (checked by
    // disabling `canScroll`'s chat test, 2026-12-12); the Message box alone sat above the
    // band. The fixed wait only gives autoscroll time to run if it were going to; there is
    // no UI signal to wait on for "nothing happened".
    const c = (await chat.locator('[data-chat-drop]').boundingBox())!
    const y = Math.min(await gridBottom(gallery), c.y + c.height) - 6
    for (let i = 0; i < 6; i++) await page.mouse.move(c.x + c.width / 2 + (i % 2), y - (i % 2))
    await page.waitForTimeout(500)
    const after = await gridScrollTop(gallery)
    console.log(`grid scrollTop before hover=${before} after hover=${after}`)

    expect(after).toBe(before)
    await expect(page.getByTestId('drag-chat-chip')).toHaveText('Ask the analyst')
    await expect(chat.locator('[data-chat-drop]')).toHaveAttribute('data-drop-hover', 'true')
    await page.mouse.up()
    await expect(chat.getByTestId('chat-attachment')).toHaveCount(1)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('Escape cancels a drag over the chat: no ring, no attachment, no toast', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const providerId = await makeProvider(request, stamp)
  try {
    const ds = await createDatasetViaApi(request, `e2e-drop-esc-${stamp}`)
    for (let i = 0; i < 3; i++) await uploadViaApi(request, ds.id, `x${i}.png`)
    await makeChat(request, ds.id, providerId, 'Escape chat')
    const { gallery, chat } = await openGalleryWithChat(page, ds.id, 'Escape chat')
    await expect(gallery.getByTestId('gallery-tile')).toHaveCount(3)

    await dragOnto(page, tile(gallery, 'x0.png'), chat.getByLabel('Message'))
    await expect(page.getByTestId('drag-chat-chip')).toHaveText('Ask the analyst')
    await expect(chat.locator('[data-chat-drop]')).toHaveAttribute('data-drop-hover', 'true')
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('drag-chat-chip')).toHaveCount(0)
    await expect(chat.locator('[data-chat-drop]')).not.toHaveAttribute('data-drop-hover', 'true')
    await page.mouse.up()

    await expect(chat.getByTestId('chat-attachment')).toHaveCount(0)
    await expect(page.getByText(/^Attached \d+ image/)).toHaveCount(0)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

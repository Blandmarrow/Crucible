// Selector policy: prefer getByRole / getByLabel / getByText. Reach for a
// data-testid only when a control is genuinely ambiguous by role/text; any new
// testid goes into frontend/src in the SAME commit as the spec that needs it.
// There are 15 today, and the shape of the exceptions is the policy: tiles
// addressed by id (`select-*`, `dataset-card-*`, `gallery-tile`), the
// extraction modal's drag handles (`crop-handle-*`, `trim-*`), and the split
// panes (`pane-leaf`) — none of which have an accessible name to match on.
//
// These helpers cover SETUP that is not itself under test (creating a dataset,
// seeding an image) via the API, so a UI journey starts from a known state
// without re-driving unrelated screens.
import type { APIRequestContext, Locator, Page } from '@playwright/test'
import { expect } from '@playwright/test'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
import { deflateSync } from 'node:zlib'

const E2E_REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')

/** Locate the repo venv Python interpreter (falling back to PATH in CI). */
export function findPython(): string {
  const isWin = process.platform === 'win32'
  const venvPython = path.join(E2E_REPO_ROOT, 'venv', isWin ? 'Scripts' : 'bin', isWin ? 'python.exe' : 'python')
  if (fs.existsSync(venvPython)) return venvPython
  return isWin ? 'python' : 'python3'
}

// A real 32×32 PNG, inlined as base64 so no binary fixture lives in git.
const PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAK0lEQVR4nO3NQQEAAATAQKTRP4VYSvC7BdjldMdn9XoHAAAAAAAAAAAAhy3SYgFYbQ5O/gAAAABJRU5ErkJggg=='

export function pngBuffer(): Buffer {
  return Buffer.from(PNG_BASE64, 'base64')
}

// A real 2-second 128x96 mp4 (25 fps, mp4v), inlined the same way and for the
// same reason as PNG_BASE64 — no binary fixture in git. Generated once with
// cv2.VideoWriter, matching backend/tests/conftest.py::mp4_bytes; `mp4v` is the
// fourcc that the opencv wheel can actually write (`avc1` needs an h264 encoder
// it does not ship). A moving block gives the probe something to sample that is
// not a run of identical frames.
const MP4_BASE64 =
  'AAAAHGZ0eXBpc29tAAACAGlzb21pc28ybXA0MQAAAAhmcmVlAAAIx21kYXQAAAGzABAHAAABthBgcYKhtyRtt/G238bbfxtt/G23' +
  '8bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxgbVt/KClB4CDbB4T+1B4iAzB8z/XBSMHgINsHhP7UHiIDMHzP9d/G238bbfxtt' +
  '/G238bbfxtt/IClB4GDbB4b+1B4qAzB87/XYPAwbYPDf2oPFQGYPnf64KR/CCiDApAYFIDwMDGDgPg8F/tgwGwYDYMoB4SAZBuB8' +
  'DcBVg8N/2l45HIKcFQoLBFUnG38bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/' +
  'G238bbfvAAABtlDwM//+vg8B/Eg8B+zg8H/Jg8B/mg8RARg8XAWg+BAPg8B/Eg8B+zg8H/Jg8B/mg8RARg8XAWg+BAPuH/t4PAf4' +
  'oPAf2oPAf5YPA/3oPAf5YNQYEEGHgMCgBgUIMoBgUQIYNoHgbADBIAOBhHA8JSlSCgHoM17FKjua9w////0AAAG2UWAz//7h7h/7' +
  'eFb////vAAABtlHwM//+4e4f+3gtH////QAAAbZSYDP//uHuH/t51////38AAAG2UvAz//7h7h/77////gAAAbZTYDP//uHhjBvN' +
  'uT9w9wf///4AAAG2U/Az//7h9w/7h9w////vAAABtlRgM//+4TuH/DGCobclw////gAAAbZU8DP//3D3D/33///+AAABtlVgM///' +
  'cPcP/ff///4AAAG2VfAz//9w9w/99////gAAAbMAEAcAAAG2FmBxgqG3JG238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt' +
  '/G238bbfxtt/G238bA2rfzsFKDwEG2Dwn9qDxEBmD5n+u2DwEG2Dwn9qDxEBmD5n+v8YKRt/G238bbfxtt/G238bbfw2ClB4GDbB' +
  '4b+1B4qAzB87/XYKT5GDwMG2Dw39qDxUBmD53+uFEGBSAwKQHgYGMHAfB4L/bBgNgwGwZQDwkAyDcD4G4CrB4b/tLxyOQU4KhQWC' +
  'KpON/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt+8AAAG2VvAz//9w9w/9' +
  '9////gAAAbZXYDP//3Dwxg3m3J+4e4T///4AAAG2V/Az//9w+4f9w99////fAAABtlhgM///cPuH/cPff///3wAAAbZY8DP//7h7' +
  'h/77///+AAABtllgM///uHuH/vv///4AAAG2WfAz//+4e4f++////gAAAbZaYDP//7h7h/77///+AAABtlrwM///uHuH/vv///4A' +
  'AAG2W2Az//+4e4f++////gAAAbZb8DP//7h9w/7h77///98AAAGzABAHAAABthxgcYKhtyRtt/G238bbfxtt/G238bbfxtt/G238' +
  'bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxgbVt/KClB4CDbB4T+1B4iAzB8z/XBSMHgINsHhP7UHiIDMHzP9d/G238bbfxtt/' +
  'G238bbfxtt/IClB4GDbB4b+1B4qAzB87/XYPAwbYPDf2oPFQGYPnf64KR/CCiDApAYFIDwMDGDgPg8F/tgwGwYDYMoB4SAZBuB8D' +
  'cBVg8N/2l45HIKcFQoLBFUnG38bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfvAAAB' +
  'tmg4Gf//7h7h/77///9/AAABtlDgM///3D3D/33///4AAAG2UXAz///cPcP/ff///gAAAbZR4DP//9w9w/99///+AAABtlJwM///' +
  '3D3D/33///4AAAG2UuAz///cPDGDebcn7h7hP//+AAABtlNwM///3D7h/3D33///3wAAAbZT4DP//9w+4f9w99///98AAAG2VHAz' +
  '///uHuH/vv///gAAAbZU4DP//+4e4f++///+AAABtlVwM///7h7h/77///4AAAGzABBHAAABthXgcYKhtyRtt/G238bbfxtt/G23' +
  '8bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/GwNq387BSg8BBtg8J/ag8RAZg+Z/rtg8BBtg8J/ag8RAZg+Z' +
  '/r/GCkbfxtt/G238bbfxtt/G238NgpQeBg2weG/tQeKgMwfO/12Ck+Rg8DBtg8N/ag8VAZg+d/rhRBgUgMCkB4GBjBwHweC/2wYD' +
  'YMBsGUA8JAMg3A+BuAqweG/7S8cjkFOCoUFgiqTjfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/' +
  'G238bbfvAAABtlZwM///7h7h/77///4AAAG2VuAz///uHhjBvNuT9w9wn//+AAABtldwM///7h9w/7h77///3wAAAbZX4DP//+4f' +
  'cP+4e+///98AAAG2WHAz///3D3D/33///gAAAbZY4DP///cPcP/ff//+AAABtllwM///9w9w/99///4AAAG2WeAz///3D3D/33//' +
  '/gAAAbZacDP///cPcP/ff//+AAABtlrgM///9w9w/99///4AAAG2W3Az///3D7h/3D33///fAAABswAQRwAAAbYb4HGCobckbbfx' +
  'tt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238YG1bfygpQeAg2weE/tQeIgMwfM/' +
  '1wUjB4CDbB4T+1B4iAzB8z/Xfxtt/G238bbfxtt/G238bbfyApQeBg2weG/tQeKgMwfO/12DwMG2Dw39qDxUBmD53+uCkfwgogwK' +
  'QGBSA8DAxg4D4PBf7YMBsGA2DKAeEgGQbgfA3AVYPDf9peORyCnBUKCwRVJxt/G238bbfxtt/G238bbfxtt/G238bbfxtt/G238b' +
  'bfxtt/G238bbfxtt/G237wAAAbZccDP///uHuH/vv//+AAAEHW1vb3YAAABsbXZoZAAAAAAAAAAAAAAAAAAAA+gAAAfQAAEAAAEA' +
  'AAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAIA' +
  'AANHdHJhawAAAFx0a2hkAAAAAwAAAAAAAAAAAAAAAQAAAAAAAAfQAAAAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAQAA' +
  'AAAAAAAAAAAAAAAAQAAAAACAAAAAYAAAAAAAJGVkdHMAAAAcZWxzdAAAAAAAAAABAAAH0AAAAAAAAQAAAAACv21kaWEAAAAgbWRo' +
  'ZAAAAAAAAAAAAAAAAAAAMgAAAGQAVcQAAAAAAC1oZGxyAAAAAAAAAAB2aWRlAAAAAAAAAAAAAAAAVmlkZW9IYW5kbGVyAAAAAmpt' +
  'aW5mAAAAFHZtaGQAAAABAAAAAAAAAAAAAAAkZGluZgAAABxkcmVmAAAAAAAAAAEAAAAMdXJsIAAAAAEAAAIqc3RibAAAANpzdHNk' +
  'AAAAAAAAAAEAAADKbXA0dgAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAACAAGAASAAAAEgAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAAA' +
  'AAAAAAAAAAAAAAAAAAAAABj//wAAAGBlc2RzAAAAAAOAgIBPAAEABICAgEEgEQAAAAAJYAAAACL8BYCAgC8AAAGwAQAAAbWJEwAA' +
  'AQAAAAEgAMSNiADNBAQMFGMAAAGyTGF2YzYyLjI4LjEwMQaAgIABAgAAABRidHJ0AAAAAAAJYAAAACL8AAAAGHN0dHMAAAAAAAAA' +
  'AQAAADIAAAIAAAAAJHN0c3MAAAAAAAAABQAAAAEAAAANAAAAGQAAACUAAAAxAAAAHHN0c2MAAAAAAAAAAQAAAAEAAAAyAAAAAQAA' +
  'ANxzdHN6AAAAAAAAAAAAAAAyAAABBgAAAIMAAAATAAAAEwAAABMAAAARAAAAFgAAABMAAAAWAAAAEQAAABEAAAARAAABBgAAABEA' +
  'AAAWAAAAEwAAABMAAAARAAAAEQAAABEAAAARAAAAEQAAABEAAAATAAABBgAAABIAAAARAAAAEQAAABEAAAARAAAAFgAAABMAAAAT' +
  'AAAAEQAAABEAAAARAAABBgAAABEAAAAWAAAAEwAAABMAAAARAAAAEQAAABEAAAARAAAAEQAAABEAAAATAAABBgAAABEAAAAUc3Rj' +
  'bwAAAAAAAAABAAAALAAAAGJ1ZHRhAAAAWm1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALWlsc3QA' +
  'AAAlqXRvbwAAAB1kYXRhAAAAAQAAAABMYXZmNjIuMTIuMTAx'

export function mp4Buffer(): Buffer {
  return Buffer.from(MP4_BASE64, 'base64')
}

/** Create a dataset through the API and return its row. */
export async function createDatasetViaApi(
  request: APIRequestContext,
  name: string,
  // `folder_path` is what the endpoint has always returned; it is declared here
  // so a spec can reach the dataset folder on disk — the only way to stage the
  // "files appeared outside the app" state that Rescan exists to pick up.
): Promise<{ id: string; name: string; folder_path: string }> {
  const r = await request.post('/api/v1/datasets/', { data: { name } })
  expect(r.status(), await r.text()).toBe(201)
  return r.json()
}

/** Switch the active dataset via the sidebar dataset-switcher popover. */
export async function switchDatasetViaSidebar(page: Page, datasetName: string): Promise<void> {
  await page.getByTestId('sidebar-dataset-switcher').click()
  const popover = page.getByTestId('sidebar-dataset-switcher-popover')
  await expect(popover).toBeVisible()
  await popover.getByRole('button', { name: new RegExp(datasetName) }).click()
}

/** Delete every saved prompt preset. Browser contexts isolate localStorage but all
 *  share one server, so a spec that saves a preset cleans up after itself. */
export async function resetPresetsViaApi(request: APIRequestContext): Promise<void> {
  const presets: { id: string }[] = await (await request.get('/api/v1/app-data/presets')).json()
  for (const preset of presets) {
    const r = await request.delete(`/api/v1/app-data/presets/${preset.id}`)
    expect(r.status(), await r.text()).toBe(200)
  }
}

/** Delete every saved Generate prompts instruction preset, for the same reason as
 *  `resetPresetsViaApi`: a separate list on the same shared server. */
export async function resetPromptGenPresetsViaApi(request: APIRequestContext): Promise<void> {
  const presets: { id: string }[] = await (await request.get('/api/v1/app-data/prompt-gen-presets')).json()
  for (const preset of presets) {
    const r = await request.delete(`/api/v1/app-data/prompt-gen-presets/${preset.id}`)
    expect(r.status(), await r.text()).toBe(200)
  }
}

/** Back to "never saved", for the same reason as `resetPresetsViaApi`. */
export async function resetCaptioningWorkflowViaApi(request: APIRequestContext): Promise<void> {
  const r = await request.delete('/api/v1/app-data/captioning-workflow')
  expect(r.status(), await r.text()).toBe(200)
}

/** Back to the default selection bar, for the same reason as `resetPresetsViaApi`:
 *  a customized bar moves actions into More for every later spec. */
export async function resetSelectionBarViaApi(request: APIRequestContext): Promise<void> {
  const r = await request.delete('/api/v1/app-data/selection-bar')
  expect(r.status(), await r.text()).toBe(200)
}

/**
 * The gallery selection bar's action `name`, wherever the bar put it: its button when
 * the action is on the bar, else its entry in More, opened for you. Which one depends
 * on the pane's width and the saved choice, so a spec that only wants to *use* an
 * action asks for it here rather than assuming it is on the bar.
 */
export async function barAction(scope: Page | Locator, name: string): Promise<Locator> {
  const bar = selectionBar(scope)
  await expect(bar).toBeVisible()
  const button = bar.getByRole('button', { name, exact: true })
  if (await button.count() > 0) return button
  const more = barMoreButton(scope)
  if (await more.getAttribute('aria-expanded') !== 'true') await more.click()
  const item = bar.getByRole('menuitem', { name, exact: true })
  await expect(item).toBeVisible()
  return item
}

/**
 * Clicks the selection bar's action `name` (see `barAction`) and returns what focus
 * goes back to when the dialog it opens closes: its own button, or the More trigger
 * when it was reached through More.
 */
export async function clickBarAction(scope: Page | Locator, name: string): Promise<Locator> {
  const target = await barAction(scope, name)
  const inMenu = (await target.getAttribute('role')) === 'menuitem'
  await target.click()
  return inMenu ? barMoreButton(scope) : target
}

/** The docked selection bar, and its More trigger ("More" or "More · N"). */
export function selectionBar(scope: Page | Locator): Locator {
  return scope.getByRole('region', { name: 'Selection actions' })
}

export function barMoreButton(scope: Page | Locator): Locator {
  return selectionBar(scope).getByRole('button', { name: /^More( · \d+)?$/ })
}

/** The gallery's "Filters" / "Filters · N" button, which opens the filter panel. */
export function filtersButton(scope: Page | Locator): Locator {
  return scope.getByRole('button', { name: /^Filters( · \d+)?$/ })
}

/**
 * The gallery's Filters panel, opened for you if it is closed. Every filter but search,
 * sort and captions lives here unless the user pinned it to the row — so a spec that
 * only wants to *set* a filter reaches it through this, scoped to the returned dialog.
 */
export async function openFilters(scope: Page | Locator): Promise<Locator> {
  const panel = scope.getByRole('dialog', { name: 'Filters' })
  if (await panel.count() === 0) await filtersButton(scope).click()
  await expect(panel).toBeVisible()
  return panel
}

/** The gallery's "Add images" button (its name grows "· Uploading…" or "· Rescanning…"). */
export function addImagesButton(scope: Page | Locator): Locator {
  return scope.getByRole('button', { name: /^Add images/ })
}

/** The "Add images" panel — Upload files…, Import folder…, Rescan from disk and the
 *  upload's destination — opened for you if it is closed. */
export async function openAddImages(scope: Page | Locator): Promise<Locator> {
  const panel = scope.getByRole('dialog', { name: 'Add images' })
  if (await panel.count() === 0) await addImagesButton(scope).click()
  await expect(panel).toBeVisible()
  return panel
}

/** Delete every declared category. This one matters most of all: any left behind
 *  switches DatasetsPage from its flat grid to category sections for every later spec. */
export async function resetCategoriesViaApi(request: APIRequestContext): Promise<void> {
  const names: string[] = await (await request.get('/api/v1/app-data/categories')).json()
  for (const name of names) {
    const r = await request.delete('/api/v1/app-data/categories', { params: { name } })
    expect(r.status(), await r.text()).toBe(200)
  }
}

/** Point the backend at a ComfyUI URL — by default the fake one `serve-comfy.mjs`
 *  runs beside it. The setting is global, so `''` puts it back for later specs. */
export async function setComfyUrlViaApi(
  request: APIRequestContext,
  url = `http://127.0.0.1:${process.env.E2E_COMFY_PORT ?? '8198'}`,
): Promise<void> {
  const r = await request.patch('/api/v1/settings/thresholds', { data: { comfyui_url: url } })
  expect(r.status(), await r.text()).toBe(200)
}

/** Upload one PNG into a dataset through the API and return the added filename. */
export async function uploadViaApi(
  request: APIRequestContext,
  datasetId: string,
  name = 'seed.png',
  subfolder = '',
): Promise<string> {
  const r = await request.post('/api/v1/images/upload', {
    params: { dataset_id: datasetId, subfolder },
    multipart: {
      files: { name, mimeType: 'image/png', buffer: pngBuffer() },
    },
  })
  expect(r.status(), await r.text()).toBe(201)
  return (await r.json()).files[0]
}

/** Upload one mp4 into a dataset and return its `Video` row.
 *
 * Videos come back under `videos`, not `files` — the same endpoint ingests both,
 * and cv2 is the gate: a build without opencv rejects the upload rather than
 * skipping it, which is why the e2e workflow installs opencv-python-headless.
 */
export async function uploadVideoViaApi(
  request: APIRequestContext,
  datasetId: string,
  name = 'clip.mp4',
): Promise<{ id: string; filename: string }> {
  const r = await request.post('/api/v1/images/upload', {
    params: { dataset_id: datasetId },
    multipart: {
      files: { name, mimeType: 'video/mp4', buffer: mp4Buffer() },
    },
  })
  expect(r.status(), await r.text()).toBe(201)
  const body = await r.json()
  expect(body.videos, JSON.stringify(body)).toContain(name)
  const listing = await (
    await request.get('/api/v1/videos/', { params: { dataset_id: datasetId } })
  ).json()
  return listing.find((v: { filename: string }) => v.filename === name)
}

/**
 * Picks an entry from the ComfyUI Rows toolbar's *Add ▾* menu (M6 §8d), which holds
 * Add row, Paste prompts…, Import .txt…, Generate prompts… and Edit prompts….
 */
export async function addMenu(page: import('@playwright/test').Page, item: string): Promise<void> {
  await page.getByTestId('comfy-add-menu').click()
  await page.getByRole('menuitem', { name: item }).click()
}

/**
 * Opens a Health page finding card (`finding-<id>`), whose evidence and "Open in
 * gallery" show only when expanded. A card already open is left open.
 */
export async function expandFinding(row: import('@playwright/test').Locator): Promise<void> {
  const caret = row.locator('button[aria-expanded]').first()
  if ((await caret.getAttribute('aria-expanded')) !== 'true') await caret.click()
  await expect(caret).toHaveAttribute('aria-expanded', 'true')
}

// A solid-colour PNG drawn in place, for a spec that needs images the fake LLM tells apart by
// colour (look-for, batch G2b).
const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
  return c >>> 0
})
function crc32(buf: Buffer): number {
  let c = 0xffffffff
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}
function chunk(type: string, data: Buffer): Buffer {
  const len = Buffer.alloc(4)
  len.writeUInt32BE(data.length)
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data])
  const crc = Buffer.alloc(4)
  crc.writeUInt32BE(crc32(body))
  return Buffer.concat([len, body, crc])
}
/** A solid-colour PNG of arbitrary dimensions (e.g. for differing aspect-ratio zoom tests). */
export function solidPngSized(
  width: number,
  height: number,
  r: number,
  g: number,
  b: number,
  text: Record<string, string> = {},
): Buffer {
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(width, 0)
  ihdr.writeUInt32BE(height, 4)
  ihdr[8] = 8
  ihdr[9] = 2
  const row = Buffer.alloc(1 + width * 3)
  for (let x = 0; x < width; x++) {
    row[1 + x * 3] = r
    row[2 + x * 3] = g
    row[3 + x * 3] = b
  }
  const raw = Buffer.concat(Array.from({ length: height }, () => row))
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    ...Object.entries(text).map(([k, v]) => chunk('tEXt', Buffer.from(`${k}\0${v}`, 'latin1'))),
    chunk('IDAT', deflateSync(raw)),
    chunk('IEND', Buffer.alloc(0)),
  ])
}

/** A 16x16 PNG of one colour, with `text` written as tEXt chunks before the pixels
 * (keys and values are Latin-1, as tEXt requires — keep them ASCII). */
export function solidPng(r: number, g: number, b: number, text: Record<string, string> = {}): Buffer {
  return solidPngSized(16, 16, r, g, b, text)
}

/** A 32x32 PNG with alternating gray stripes so OpenCV technical scoring produces a
 *  deterministic, non-zero `blur_score` (unlike solid-colour PNGs whose variance is 0). */
export function texturedPng(): Buffer {
  const size = 32
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(size, 0)
  ihdr.writeUInt32BE(size, 4)
  ihdr[8] = 8
  ihdr[9] = 2
  const rows: Buffer[] = []
  for (let y = 0; y < size; y++) {
    const pixels: number[] = []
    for (let x = 0; x < size; x++) {
      const v = (x + y) % 2 === 0 ? 110 : 130
      pixels.push(v, v, v)
    }
    rows.push(Buffer.concat([Buffer.from([0]), Buffer.from(pixels)]))
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    chunk('IDAT', deflateSync(Buffer.concat(rows))),
    chunk('IEND', Buffer.alloc(0)),
  ])
}

// The throwaway DB `serve.mjs` created for this run, for the specs that stage what no
// route writes: a score exactly on a bucket edge (stats.spec), a CLIP vector
// (content-groups.spec), both written by models CI does not have.
// `serve.mjs` puts the DB at `${TMP}/e2e.db` and every dataset under
// `${TMP}/data/datasets/`, so a dataset's own `folder_path` locates it — and the
// tmpdir check refuses anything that is not that throwaway DB.
export function e2eDbPath(datasetFolder: string): string {
  const db = path.resolve(datasetFolder, '..', '..', '..', 'e2e.db')
  if (!fs.existsSync(db)) throw new Error(`no e2e DB where serve.mjs puts it: ${db}`)
  // `.native` on both sides: it expands a Windows 8.3 temp path (`RUNNER~1`),
  // which the backend's own `resolve()` has already expanded in folder_path.
  const tmp = fs.realpathSync.native(os.tmpdir())
  if (!fs.realpathSync.native(db).startsWith(tmp + path.sep)) {
    throw new Error(`refusing to write a DB outside the temp dir: ${db}`)
  }
  return db
}

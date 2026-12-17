import { test, expect } from '@playwright/test'
import { createDatasetViaApi, solidPng } from './helpers'

// A ComfyUI image whose positive prompt reaches the sampler through a combiner, part
// static and part written at run time by an LLM node, as real workflows do. The old
// reader skipped linked text and showed the negative prompt under "Prompt".
// Synthetic graph: the shapes are real, the strings are not.
const PROMPT_GRAPH = {
  '1': { class_type: 'CheckpointLoaderSimple', inputs: { ckpt_name: 'model.safetensors' } },
  '2': { class_type: 'CR Prompt Text', inputs: { prompt: 'a red barn at noon' } },
  '3': { class_type: 'LMStudioText', inputs: { model: 'some-llm', user_prompt: 'describe a barn', seed: 1 } },
  '4': { class_type: 'Bjornulf_CombineTexts', inputs: { number_of_inputs: 2, delimiter: 'newline', text_1: ['2', 0], text_2: ['3', 0] } },
  '5': { class_type: 'CLIPTextEncode', inputs: { text: ['4', 0], clip: ['1', 1] } },
  '6': { class_type: 'CLIPTextEncode', inputs: { text: 'blurry, low quality', clip: ['1', 1] } },
  '7': { class_type: 'EmptyLatentImage', inputs: { width: 512, height: 768, batch_size: 1 } },
  '8': {
    class_type: 'KSampler',
    inputs: {
      seed: 42, steps: 20, cfg: 6.5, sampler_name: 'euler', scheduler: 'normal', denoise: 1,
      model: ['1', 0], positive: ['5', 0], negative: ['6', 0], latent_image: ['7', 0],
    },
  },
  '9': { class_type: 'VAEDecode', inputs: { samples: ['8', 0], vae: ['1', 2] } },
  '10': { class_type: 'SaveImage', inputs: { images: ['9', 0], filename_prefix: 'x' } },
}

// The UI-format workflow the editor embeds: positions, sizes and links, the graph tab's source.
const node = (id: number, type: string, x: number, y: number, mode = 0) =>
  ({ id, type, pos: [x, y], size: [220, 90], flags: {}, mode, inputs: [], outputs: [], widgets_values: [] })
const WORKFLOW = {
  last_node_id: 10,
  last_link_id: 9,
  nodes: [
    node(1, 'CheckpointLoaderSimple', 0, 0), node(2, 'CR Prompt Text', 0, 200), node(3, 'LMStudioText', 0, 400),
    node(4, 'Bjornulf_CombineTexts', 300, 300), node(5, 'CLIPTextEncode', 600, 200), node(6, 'CLIPTextEncode', 600, 400),
    node(7, 'EmptyLatentImage', 600, 600), node(8, 'KSampler', 900, 300), node(9, 'VAEDecode', 1200, 300),
    node(10, 'SaveImage', 1500, 300, 4),
  ],
  links: [
    [1, 2, 0, 4, 0, 'STRING'], [2, 3, 0, 4, 1, 'STRING'], [3, 4, 0, 5, 0, 'STRING'],
    [4, 5, 0, 8, 1, 'CONDITIONING'], [5, 6, 0, 8, 2, 'CONDITIONING'], [6, 7, 0, 8, 3, 'LATENT'],
    [7, 1, 0, 8, 0, 'MODEL'], [8, 8, 0, 9, 0, 'LATENT'], [9, 9, 0, 10, 0, 'IMAGE'],
  ],
  groups: [{ title: 'Prompt', bounding: [-20, 160, 560, 360], color: '#3f789e' }],
  version: 0.4,
}

test('a ComfyUI image shows its own prompt and opens its workflow', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-workflow-${Date.now()}`)
  const buffer = solidPng(120, 60, 30, { prompt: JSON.stringify(PROMPT_GRAPH), workflow: JSON.stringify(WORKFLOW) })
  const up = await request.post('/api/v1/images/upload', {
    params: { dataset_id: ds.id },
    multipart: { files: { name: 'barn.png', mimeType: 'image/png', buffer } },
  })
  expect(up.status(), await up.text()).toBe(201)
  const [img] = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()

  await page.goto(`/datasets/${ds.id}/image/${img.id}`)

  // The positive is the static part only; the negative is no longer shown as the prompt.
  await expect(page.locator('p', { hasText: /^a red barn at noon$/ })).toBeVisible()
  await expect(page.locator('p', { hasText: /^blurry, low quality$/ })).toBeVisible()
  await expect(page.getByTestId('prompt-runtime-note')).toContainText('LMStudioText')
  await expect(page.getByTestId('prompt-runtime-note')).toContainText('describe a barn')

  await page.getByRole('button', { name: 'View workflow' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByTestId('workflow-node')).toHaveCount(WORKFLOW.nodes.length)

  await dialog.getByRole('tab', { name: 'JSON' }).click()
  await expect(dialog.getByTestId('workflow-json')).toContainText('"LMStudioText"')

  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  // The page underneath still works: the panel's own button opens the dialog again.
  await page.getByRole('button', { name: 'View workflow' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
})

"""`comfy_metadata.parse_comfy_prompt`, its hook, the detail re-read and the startup sweep.

Every graph here is synthetic (the repo is public): the shapes match what ComfyUI
writes, the strings are bland.
"""
import json
from pathlib import Path

from sqlalchemy import select, update

from backend.models import Image
from backend.models.threshold_settings import ThresholdSettings
from backend.services import generation_metadata_sweep as sweep_module
from backend.services import image_service
from backend.services.comfy_metadata import (
    COMFY_PARSER_VERSION,
    needs_reparse,
    parse_comfy_prompt,
)
from backend.services.generation_metadata_sweep import reparse_stale_comfy_metadata
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image


def enc(text, clip=("1", 1)):
    return {"class_type": "CLIPTextEncode", "inputs": {"text": text, "clip": list(clip)}}


def ckpt(name="base.safetensors"):
    return {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": name}}


def empty_latent(w=512, h=768):
    return {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}}


def ksampler(pos, neg, latent, **kw):
    inputs = {"seed": 11, "steps": 20, "cfg": 7.5, "sampler_name": "euler", "scheduler": "normal",
              "denoise": 1.0, "model": ["1", 0], "positive": pos, "negative": neg, "latent_image": latent}
    inputs.update(kw)
    return {"class_type": "KSampler", "inputs": inputs}


def basic_graph():
    return {
        "1": ckpt(),
        "2": enc("a red barn"),
        "3": enc("blurry"),
        "4": empty_latent(),
        "5": ksampler(["2", 0], ["3", 0], ["4", 0]),
    }


def test_ksampler_basic():
    out = parse_comfy_prompt(basic_graph())
    assert out["prompt"] == "a red barn"
    assert out["negative_prompt"] == "blurry"
    assert out["seed"] == 11 and out["steps"] == 20 and out["cfg_scale"] == 7.5
    assert out["sampler"] == "euler" and out["scheduler"] == "normal"
    assert out["model"] == "base.safetensors"
    assert out["size"] == "512x768"
    assert "prompt_runtime" not in out
    assert out["trace"] == {"sampler": "5", "positive": ["2"], "negative": ["3"]}


def test_samplercustom_with_select_and_scheduler():
    g = {
        "1": ckpt(),
        "2": enc("a red barn"),
        "3": enc("blurry"),
        "4": empty_latent(1024, 1024),
        "6": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "dpmpp_2m"}},
        "7": {"class_type": "BasicScheduler", "inputs": {"scheduler": "karras", "steps": 30, "denoise": 1, "model": ["1", 0]}},
        "5": {"class_type": "SamplerCustom", "inputs": {
            "add_noise": True, "noise_seed": 854656013461529, "cfg": 4.0, "model": ["1", 0],
            "positive": ["2", 0], "negative": ["3", 0], "sampler": ["6", 0], "sigmas": ["7", 0],
            "latent_image": ["4", 0]}},
    }
    out = parse_comfy_prompt(g)
    assert out["seed"] == 854656013461529
    assert out["steps"] == 30 and out["cfg_scale"] == 4.0
    assert out["sampler"] == "dpmpp_2m" and out["scheduler"] == "karras"
    assert out["size"] == "1024x1024"


def combine_graph(llm=False, only_first=False):
    g = basic_graph()
    g["2"] = enc(["10", 0])
    g["10"] = {"class_type": "Bjornulf_CombineTexts", "inputs": {
        "number_of_inputs": 1 if only_first else 2, "delimiter": "newline", "text_1": ["11", 0],
        "text_2": ["12", 0] if llm else "two tall trees"}}
    g["11"] = {"class_type": "CR Prompt Text", "inputs": {"prompt": "masterpiece, a red barn"}}
    if llm:
        g["12"] = {"class_type": "LMStudioText", "inputs": {
            "model": "m", "system_prompt": "You write short scenes.", "user_prompt": "Describe a field", "seed": 1}}
    return g


def test_combine_texts_static():
    out = parse_comfy_prompt(combine_graph())
    assert out["prompt"] == "masterpiece, a red barn\ntwo tall trees"
    assert out["negative_prompt"] == "blurry"
    assert out["trace"]["positive"] == ["2", "10", "11"]


def test_combine_respects_number_of_inputs():
    out = parse_comfy_prompt(combine_graph(only_first=True))
    assert out["prompt"] == "masterpiece, a red barn"


def test_llm_node_is_runtime_and_its_instruction_is_not_the_prompt():
    out = parse_comfy_prompt(combine_graph(llm=True))
    assert out["prompt"] == "masterpiece, a red barn"
    assert "Describe a field" not in json.dumps({k: v for k, v in out.items() if k != "prompt_runtime"})
    assert out["prompt_runtime"] == [
        {"node_id": "12", "class_type": "LMStudioText", "instruction": "Describe a field"}]
    assert "negative_prompt_runtime" not in out
    assert "12" in out["trace"]["positive"]


def test_ollama_node_instruction_comes_from_prompt_input():
    g = combine_graph(llm=True)
    g["12"] = {"class_type": "OllamaGenerateAdvance", "inputs": {"prompt": "Describe a harbour", "model": "m"}}
    out = parse_comfy_prompt(g)
    assert out["prompt_runtime"][0]["instruction"] == "Describe a harbour"


def test_only_runtime_leaves_prompt_out():
    g = basic_graph()
    g["2"] = enc(["12", 0])
    g["12"] = {"class_type": "SomeWildcardPicker", "inputs": {"seed": 3}}
    out = parse_comfy_prompt(g)
    assert "prompt" not in out
    assert out["prompt_runtime"] == [{"node_id": "12", "class_type": "SomeWildcardPicker"}]
    assert out["negative_prompt"] == "blurry"


def test_conditioning_combine_joins_both():
    g = basic_graph()
    g["6"] = enc("two tall trees")
    g["7"] = {"class_type": "ConditioningCombine", "inputs": {"conditioning_1": ["2", 0], "conditioning_2": ["6", 0]}}
    g["5"]["inputs"]["positive"] = ["7", 0]
    out = parse_comfy_prompt(g)
    assert out["prompt"] == "a red barn\ntwo tall trees"


def test_sdxl_identical_parts_are_deduped():
    g = basic_graph()
    g["2"] = {"class_type": "CLIPTextEncodeSDXL", "inputs": {"text_g": "a red barn", "text_l": "a red barn", "clip": ["1", 1]}}
    assert parse_comfy_prompt(g)["prompt"] == "a red barn"


def test_flux_encoder_and_guidance():
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "flux.safetensors", "weight_dtype": "default"}},
        "2": {"class_type": "CLIPTextEncodeFlux", "inputs": {"clip_l": "a red barn", "t5xxl": "a red barn at dawn", "guidance": 3.5, "clip": ["9", 0]}},
        "3": {"class_type": "FluxGuidance", "inputs": {"conditioning": ["2", 0], "guidance": 3.5}},
        "4": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 832, "height": 1216, "batch_size": 1}},
        "5": ksampler(["3", 0], ["8", 0], ["4", 0], model=["1", 0]),
        "8": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["2", 0]}},
    }
    out = parse_comfy_prompt(g)
    assert out["prompt"] == "a red barn\na red barn at dawn"
    assert "negative_prompt" not in out  # zeroed out: no text
    assert out["model"] == "flux.safetensors"
    assert out["size"] == "832x1216"


def test_cfgguider_with_samplercustomadvanced():
    g = {
        "1": ckpt(),
        "2": enc("a red barn"),
        "3": enc("blurry"),
        "4": empty_latent(640, 640),
        "6": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler_ancestral"}},
        "7": {"class_type": "BasicScheduler", "inputs": {"scheduler": "simple", "steps": 12, "denoise": 1, "model": ["1", 0]}},
        "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": 99}},
        "9": {"class_type": "CFGGuider", "inputs": {"model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "cfg": 3.0}},
        "10": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["8", 0], "guider": ["9", 0], "sampler": ["6", 0], "sigmas": ["7", 0], "latent_image": ["4", 0]}},
    }
    out = parse_comfy_prompt(g)
    assert out["prompt"] == "a red barn" and out["negative_prompt"] == "blurry"
    assert out["seed"] == 99 and out["steps"] == 12 and out["cfg_scale"] == 3.0
    assert out["sampler"] == "euler_ancestral" and out["scheduler"] == "simple"
    assert out["size"] == "640x640"
    assert out["trace"]["sampler"] == "9"


def test_stock_flux_basicguider():
    """ComfyUI's stock Flux template: a BasicGuider (one `conditioning`, no negative) and a
    second encoder elsewhere in the graph. The old join put both under "Prompt"."""
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "flux.safetensors", "weight_dtype": "default"}},
        "2": enc("a red barn"),
        "3": {"class_type": "FluxGuidance", "inputs": {"conditioning": ["2", 0], "guidance": 3.5}},
        "4": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
        "5": enc("blurry"),  # an unused encoder
        "6": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "7": {"class_type": "BasicScheduler", "inputs": {"scheduler": "simple", "steps": 20, "denoise": 1, "model": ["1", 0]}},
        "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": 7}},
        "9": {"class_type": "BasicGuider", "inputs": {"model": ["1", 0], "conditioning": ["3", 0]}},
        "10": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["8", 0], "guider": ["9", 0], "sampler": ["6", 0], "sigmas": ["7", 0], "latent_image": ["4", 0]}},
    }
    out = parse_comfy_prompt(g)
    assert out["prompt"] == "a red barn"
    assert "negative_prompt" not in out
    assert out["seed"] == 7 and out["steps"] == 20 and out["sampler"] == "euler"
    assert out["model"] == "flux.safetensors" and out["size"] == "1024x1024"
    assert out["trace"]["sampler"] == "9" and "2" in out["trace"]["positive"]


def _doubling_chain(levels: int, cls: str, a: str, b: str, leaf: dict) -> dict:
    """Each node links both inputs to the node before it: 2^levels paths."""
    g = {"0": leaf}
    for i in range(1, levels + 1):
        g[str(i)] = {"class_type": cls, "inputs": {a: [str(i - 1), 0], b: [str(i - 1), 0]}}
    return g


def test_a_doubling_conditioning_chain_is_walked_once_per_node():
    import time
    g = _doubling_chain(38, "ConditioningCombine", "conditioning_1", "conditioning_2", enc("a red barn"))
    g["90"] = enc("blurry")
    g["91"] = empty_latent()
    g["92"] = ksampler(["38", 0], ["90", 0], ["91", 0])
    t = time.perf_counter()
    out = parse_comfy_prompt(g)
    assert time.perf_counter() - t < 2
    assert out["prompt"] == "a red barn" and out["negative_prompt"] == "blurry"


def test_a_doubling_text_chain_stays_small():
    import time
    from backend.services.comfy_metadata import _TEXT_CAP
    g = _doubling_chain(38, "StringConcatenate", "string_a", "string_b",
                        {"class_type": "PrimitiveString", "inputs": {"value": "barn"}})
    g["80"] = enc(["38", 0])
    g["90"] = enc("blurry")
    g["91"] = empty_latent()
    g["92"] = ksampler(["80", 0], ["90", 0], ["91", 0])
    t = time.perf_counter()
    out = parse_comfy_prompt(g)
    assert time.perf_counter() - t < 2
    assert len(out["prompt"]) == _TEXT_CAP and out["prompt"].startswith("barn")


def test_controlnet_slots_map_to_positive_and_negative():
    g = basic_graph()
    g["6"] = {"class_type": "ControlNetApplyAdvanced", "inputs": {
        "positive": ["2", 0], "negative": ["3", 0], "control_net": ["7", 0], "image": ["8", 0], "strength": 1.0}}
    g["5"]["inputs"]["positive"] = ["6", 0]
    g["5"]["inputs"]["negative"] = ["6", 1]
    out = parse_comfy_prompt(g)
    assert out["prompt"] == "a red barn"
    assert out["negative_prompt"] == "blurry"
    assert out["trace"]["sampler"] == "5"  # the modifier is not a sampler


def test_base_pass_is_chosen_over_upscale_and_detailer():
    g = basic_graph()
    g["20"] = enc("tiny details")
    g["21"] = enc("smudge")
    g["22"] = {"class_type": "LatentUpscaleBy", "inputs": {"samples": ["5", 0], "upscale_method": "bilinear", "scale_by": 1.5}}
    g["23"] = ksampler(["20", 0], ["21", 0], ["22", 0], seed=5, steps=8)
    out = parse_comfy_prompt(g)
    assert out["trace"]["sampler"] == "5"
    assert out["prompt"] == "a red barn"
    # A lower id on the refine pass must not win either.
    g2 = {("0" if k == "23" else k): v for k, v in g.items()}
    assert parse_comfy_prompt(g2)["trace"]["sampler"] == "5"


def test_without_an_empty_latent_the_lowest_id_wins():
    g = basic_graph()
    g["4"] = {"class_type": "LoadImage", "inputs": {"image": "x.png"}}
    g["6"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["4", 0], "vae": ["1", 2]}}
    g["5"]["inputs"]["latent_image"] = ["6", 0]
    g["30"] = ksampler(["2", 0], ["3", 0], ["6", 0], seed=2)
    out = parse_comfy_prompt(g)
    assert out["trace"]["sampler"] == "5"
    assert "size" not in out


def test_detailer_and_upscale_nodes_are_not_samplers():
    g = basic_graph()
    g["40"] = {"class_type": "UltimateSDUpscale", "inputs": {"positive": ["2", 0], "negative": ["3", 0], "image": ["4", 0]}}
    g["41"] = {"class_type": "DetailerForEach", "inputs": {"positive": ["2", 0], "negative": ["3", 0], "image": ["4", 0]}}
    assert parse_comfy_prompt(g)["trace"]["sampler"] == "5"


def test_lora_chain_and_model():
    g = basic_graph()
    g["6"] = {"class_type": "LoraLoader", "inputs": {"model": ["1", 0], "clip": ["1", 1], "lora_name": "style_a.safetensors", "strength_model": 0.8, "strength_clip": 0.8}}
    g["7"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["6", 0], "lora_name": "detail_b.safetensors", "strength_model": 0.5}}
    g["5"]["inputs"]["model"] = ["7", 0]
    out = parse_comfy_prompt(g)
    assert out["model"] == "base.safetensors"
    assert out["loras"] == [{"name": "detail_b.safetensors", "strength": 0.5}, {"name": "style_a.safetensors", "strength": 0.8}]


def test_cycle_and_dangling_link_end_quietly():
    g = basic_graph()
    g["2"] = enc(["10", 0])
    g["10"] = {"class_type": "Bjornulf_CombineTexts", "inputs": {"delimiter": "space", "text_1": ["11", 0], "text_2": ["99", 0]}}
    g["11"] = {"class_type": "Bjornulf_CombineTexts", "inputs": {"delimiter": "space", "text_1": ["10", 0], "text_2": "a red barn"}}
    out = parse_comfy_prompt(g)
    assert out["prompt"] == "a red barn"
    assert out["negative_prompt"] == "blurry"


def test_no_sampler_falls_back_to_joined_literals():
    g = {"1": enc("a lighthouse at dusk"), "2": enc(["5", 0])}
    out = parse_comfy_prompt(g)
    assert out == {"prompt": "a lighthouse at dusk"}


def test_not_a_graph():
    assert parse_comfy_prompt(None) == {}
    assert parse_comfy_prompt({"1": "nope"}) == {}


def test_keys_only_when_non_empty():
    g = basic_graph()
    g["2"] = enc("   ")
    out = parse_comfy_prompt(g)
    assert "prompt" not in out and "prompt_runtime" not in out and "loras" not in out


def test_needs_reparse():
    assert needs_reparse({"source": "comfyui"})
    assert needs_reparse({"source": "comfyui", "parser_version": 1})
    assert not needs_reparse({"source": "comfyui", "parser_version": COMFY_PARSER_VERSION})
    assert not needs_reparse({"source": "a1111"})
    assert not needs_reparse(None)


# --- the hook ---------------------------------------------------------------------


def _png(prompt=None, workflow=None):
    text = {}
    if prompt is not None:
        text["prompt"] = json.dumps(prompt)
    if workflow is not None:
        text["workflow"] = json.dumps(workflow)
    return png_bytes(**text)


def test_hook_stamps_version_on_every_comfyui_result(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(_png(prompt=basic_graph()))
    meta = image_service.extract_generation_metadata(str(p))
    assert meta["source"] == "comfyui" and meta["parser_version"] == COMFY_PARSER_VERSION
    assert meta["prompt"] == "a red barn" and meta["negative_prompt"] == "blurry"

    p2 = tmp_path / "wf.png"  # workflow only
    p2.write_bytes(_png(workflow={"nodes": [], "links": []}))
    meta = image_service.extract_generation_metadata(str(p2))
    assert meta["parser_version"] == COMFY_PARSER_VERSION and "prompt" not in meta

    p3 = tmp_path / "fb.png"  # no sampler
    p3.write_bytes(_png(prompt={"1": enc("a lighthouse at dusk")}))
    meta = image_service.extract_generation_metadata(str(p3))
    assert meta["prompt"] == "a lighthouse at dusk" and meta["parser_version"] == COMFY_PARSER_VERSION

    p4 = tmp_path / "bad.png"  # unparseable prompt chunk and nothing else: still None
    p4.write_bytes(png_bytes(prompt="not json"))
    assert image_service.extract_generation_metadata(str(p4)) is None


# --- the detail re-read and the sweep ---------------------------------------------

V1 = {"source": "comfyui", "prompt": "blurry"}


async def _set(env, image_id, **cols):
    async with env.Session() as s:
        await s.execute(update(Image).where(Image.id == image_id).values(**cols))
        await s.commit()


async def _meta(env, image_id):
    async with env.Session() as s:
        return (await s.execute(select(Image.generation_metadata).where(Image.id == image_id))).scalar_one()


def test_detail_reads_a_stale_row_again(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            stale = (await upload_image(env, ds["id"], "stale.png", _png(prompt=basic_graph())))["id"]
            a1111 = (await upload_image(env, ds["id"], "a.png", _png(prompt=basic_graph())))["id"]
            await _set(env, stale, generation_metadata=dict(V1))
            await _set(env, a1111, generation_metadata={"source": "a1111", "prompt": "kept"})

            r = await env.client.get(f"{API}/images/{stale}")
            body = r.json()["generation_metadata"]
            assert body["prompt"] == "a red barn" and body["negative_prompt"] == "blurry"
            assert body["parser_version"] == COMFY_PARSER_VERSION
            assert (await _meta(env, stale))["parser_version"] == COMFY_PARSER_VERSION

            r = await env.client.get(f"{API}/images/{a1111}")
            assert r.json()["generation_metadata"] == {"source": "a1111", "prompt": "kept"}

    run(scenario())


def test_detail_keeps_the_stored_value_when_the_file_says_nothing(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            img = (await upload_image(env, ds["id"], "plain.png", png_bytes()))["id"]
            await _set(env, img, generation_metadata=dict(V1))
            r = await env.client.get(f"{API}/images/{img}")
            assert r.json()["generation_metadata"] == V1

    run(scenario())


def test_detail_refuses_an_out_of_tree_path(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            img = (await upload_image(env, ds["id"], "in.png", png_bytes()))["id"]
            outside = tmp_path / "outside.png"
            outside.write_bytes(_png(prompt=basic_graph()))
            await _set(env, img, generation_metadata=dict(V1), file_path=str(outside))
            r = await env.client.get(f"{API}/images/{img}")
            assert r.json()["generation_metadata"] == V1

    run(scenario())


def test_sweep_updates_v1_rows_and_skips_the_rest(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            ids = {}
            for name in ("v1", "v2", "a1111", "missing", "outside", "plain"):
                ids[name] = (await upload_image(env, ds["id"], f"{name}.png", _png(prompt=basic_graph())))["id"]
            await _set(env, ids["v1"], generation_metadata=dict(V1))
            v2 = {"source": "comfyui", "parser_version": COMFY_PARSER_VERSION, "prompt": "keep me"}
            await _set(env, ids["v2"], generation_metadata=v2)
            a1111 = {"source": "a1111", "prompt": "kept"}
            await _set(env, ids["a1111"], generation_metadata=a1111)
            await _set(env, ids["missing"], generation_metadata=dict(V1))
            async with env.Session() as s:
                row = await s.get(Image, ids["missing"])
                Path(row.file_path).unlink()
            outside = tmp_path / "outside.png"
            outside.write_bytes(_png(prompt=basic_graph()))
            await _set(env, ids["outside"], generation_metadata=dict(V1), file_path=str(outside))
            await _set(env, ids["plain"], generation_metadata=dict(V1))
            async with env.Session() as s:
                Path((await s.get(Image, ids["plain"])).file_path).write_bytes(png_bytes())

            assert await reparse_stale_comfy_metadata() == 1

            fixed = await _meta(env, ids["v1"])
            assert fixed["prompt"] == "a red barn" and fixed["negative_prompt"] == "blurry"
            assert fixed["parser_version"] == COMFY_PARSER_VERSION
            assert await _meta(env, ids["v2"]) == v2
            assert await _meta(env, ids["a1111"]) == a1111
            for name in ("missing", "outside", "plain"):
                assert await _meta(env, ids[name]) == V1

            assert await reparse_stale_comfy_metadata() == 0

    run(scenario())


async def _swept(env):
    async with env.Session() as s:
        row = await s.get(ThresholdSettings, 1)
        return None if row is None else row.comfy_metadata_swept


def test_sweep_runs_once_per_parser_version(tmp_path):
    """The scan reads every ComfyUI row's large JSON, so a clean finish records the
    version and later starts skip it; a stale row left behind is the detail route's."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = (await upload_image(env, ds["id"], "a.png", _png(prompt=basic_graph())))["id"]
            b = (await upload_image(env, ds["id"], "b.png", _png(prompt=basic_graph())))["id"]
            await _set(env, a, generation_metadata=dict(V1))

            assert await reparse_stale_comfy_metadata() == 1
            assert await _swept(env) == COMFY_PARSER_VERSION

            await _set(env, b, generation_metadata=dict(V1))  # e.g. a snapshot restore
            assert await reparse_stale_comfy_metadata() == 0
            assert await _meta(env, b) == V1

            async with env.Session() as s:
                (await s.get(ThresholdSettings, 1)).comfy_metadata_swept = COMFY_PARSER_VERSION - 1
                await s.commit()
            assert await reparse_stale_comfy_metadata() == 1
            assert (await _meta(env, b))["parser_version"] == COMFY_PARSER_VERSION

    run(scenario())


def test_a_sweep_that_reaches_no_file_retries_next_start(tmp_path):
    """An unmounted share: every stale row's file is missing. Recording the version
    would leave them stale for good."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = (await upload_image(env, ds["id"], "a.png", _png(prompt=basic_graph())))["id"]
            await _set(env, a, generation_metadata=dict(V1))
            async with env.Session() as s:
                path = Path((await s.get(Image, a)).file_path)
            data = path.read_bytes()
            path.unlink()

            assert await reparse_stale_comfy_metadata() == 0
            assert await _swept(env) in (None, 0)

            path.write_bytes(data)  # the share is back
            assert await reparse_stale_comfy_metadata() == 1
            assert await _swept(env) == COMFY_PARSER_VERSION

    run(scenario())


def test_a_failed_sweep_records_nothing(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = (await upload_image(env, ds["id"], "a.png", _png(prompt=basic_graph())))["id"]
            await _set(env, a, generation_metadata=dict(V1))

            def boom(*_a, **_k):
                raise RuntimeError("disk gone")
            monkeypatch.setattr(sweep_module, "contained_path", boom)
            assert await reparse_stale_comfy_metadata() == 0
            assert await _swept(env) in (None, 0)
            monkeypatch.undo()

            assert await reparse_stale_comfy_metadata() == 1
            assert await _swept(env) == COMFY_PARSER_VERSION

    run(scenario())

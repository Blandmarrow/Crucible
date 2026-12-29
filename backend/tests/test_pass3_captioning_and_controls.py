"""Regression tests for Pass 3 Slice A:
- N9: `_encode_image` `max(1, ...)` dimension floor on extreme aspect ratios.
- N15: Local ML captioner truncation detection (`CaptionResult` + warning log)
  and OpenAI-compat `temperature` / `disable_thinking` (with HTTP 400/422 retry).
- N22: Case-insensitive `append_tags` deduplication preserving original casing
  in both `/captioning/run` and `/captioning/pipeline`.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import logging
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image as PilImage

from backend.ml import (
    florence_captioner,
    joycaption_captioner,
    openai_compat_captioner,
    paligemma_captioner,
    yes_no_logprobs,
)
from backend.ml.openai_compat_captioner import CaptionResult, hit_token_limit
from backend.models import Image
from backend.schemas.run import CaptionSettings
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job


def _resp(content: str, finish: str = "stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish)]
    )


class _StatusError(Exception):
    def __init__(self, status_code: int, message: str = "error"):
        super().__init__(message)
        self.status_code = status_code


class _FakeTensor:
    """Minimal tensor stand-in so local captioner tests run torch-free in CI."""

    def __init__(self, arr):
        self._arr = np.asarray(arr)

    @property
    def shape(self):
        return self._arr.shape

    @property
    def ndim(self):
        return self._arr.ndim

    @property
    def dtype(self):
        return "float32"

    def is_floating_point(self):
        return False

    def to(self, *args, **kwargs):
        return self

    def __getitem__(self, key):
        out = self._arr[key]
        if isinstance(out, np.ndarray):
            return _FakeTensor(out)
        return out

    def item(self):
        return self._arr.item()


class _FakeInputs(dict):
    def to(self, *args, **kwargs):
        return self


def _fake_torch_module():
    return SimpleNamespace(
        bfloat16="bfloat16",
        no_grad=contextlib.nullcontext,
        cuda=SimpleNamespace(OutOfMemoryError=MemoryError),
    )


# ── N9: _encode_image extreme aspect ratio floors ────────────────────────────


@pytest.mark.parametrize(
    ("src_size", "max_px", "expected_size"),
    [
        ((4000, 1), 1024, (1024, 1)),
        ((1, 4000), 1024, (1, 1024)),
        ((2000, 2), 500, (500, 1)),
    ],
)
def test_encode_image_clamps_extreme_aspect_ratios_to_at_least_1px(tmp_path, src_size, max_px, expected_size):
    img_path = tmp_path / f"strip_{src_size[0]}x{src_size[1]}.png"
    PilImage.new("RGB", src_size, (40, 80, 120)).save(img_path)

    b64 = openai_compat_captioner._encode_image(str(img_path), max_px=max_px, target_w=None, target_h=None)
    raw = base64.b64decode(b64)
    with PilImage.open(io.BytesIO(raw)) as decoded:
        assert decoded.size == expected_size


# ── N15: Local ML captioner truncation flagging ──────────────────────────────


def test_hit_token_limit_cases():
    # Below limit
    assert hit_token_limit([[10, 20, 30]], max_new_tokens=5, eos_token_id=2) is False
    # At limit, ended on EOS -> not truncated
    assert hit_token_limit([[10, 20, 30, 40, 2]], max_new_tokens=5, eos_token_id=2) is False
    # At limit, did not end on EOS -> truncated
    assert hit_token_limit([[10, 20, 30, 40, 50]], max_new_tokens=5, eos_token_id=2) is True
    # Multi-EOS list support
    assert hit_token_limit([[10, 20, 30, 40, 128009]], max_new_tokens=5, eos_token_id=[2, 128009]) is False
    assert hit_token_limit([[10, 20, 30, 40, 99]], max_new_tokens=5, eos_token_id=[2, 128009]) is True
    # Unknown EOS -> hitting limit flags truncated
    assert hit_token_limit([[10, 20, 30, 40, 50]], max_new_tokens=5, eos_token_id=None) is True


def test_joycaption_infer_sync_flags_truncation_and_clean(tmp_path, monkeypatch, caplog):
    img_path = tmp_path / "jc.png"
    PilImage.new("RGB", (64, 64), (20, 40, 60)).save(img_path)

    monkeypatch.setitem(sys.modules, "torch", _fake_torch_module())
    monkeypatch.setattr(joycaption_captioner._device, "get_device", lambda: "cpu")
    monkeypatch.setattr(joycaption_captioner._device, "safe_dtype_for_device", lambda d: d)
    monkeypatch.setattr(joycaption_captioner, "_MAX_NEW_TOKENS", 4)

    def _make_entry(gen_new_tokens: list[int], eos_id: int = 2):
        prompt_tokens = [1, 11, 12]
        full = _FakeTensor([prompt_tokens + gen_new_tokens])
        model = SimpleNamespace(generate=lambda **kw: full)
        processor = SimpleNamespace(
            tokenizer=SimpleNamespace(eos_token_id=eos_id),
            apply_chat_template=lambda *a, **k: "prompt",
            batch_decode=lambda toks, skip_special_tokens=True: ["a generated caption"],
            __call__=lambda **kw: _FakeInputs(
                input_ids=_FakeTensor([prompt_tokens]),
                pixel_values=_FakeTensor([0]),
            ),
        )
        # Callable object for processor(...)
        class _Proc:
            tokenizer = processor.tokenizer
            apply_chat_template = staticmethod(processor.apply_chat_template)
            batch_decode = staticmethod(processor.batch_decode)

            def __call__(self, **kw):
                return _FakeInputs(input_ids=_FakeTensor([prompt_tokens]), pixel_values=_FakeTensor([0]))

        return SimpleNamespace(model=model, processor=_Proc())

    # Truncated (4 tokens, last != 2)
    with caplog.at_level(logging.WARNING, logger=joycaption_captioner.logger.name):
        res_trunc = joycaption_captioner.infer_sync(str(img_path), _make_entry([5, 6, 7, 8]), "describe")
    assert res_trunc == CaptionResult(text="a generated caption", truncated=True)
    assert "hit max_new_tokens=4" in caplog.text

    # Clean (ended on EOS)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=joycaption_captioner.logger.name):
        res_clean = joycaption_captioner.infer_sync(str(img_path), _make_entry([5, 6, 7, 2]), "describe")
    assert res_clean == CaptionResult(text="a generated caption", truncated=False)
    assert caplog.text == ""


def test_paligemma_infer_sync_flags_truncation_and_clean(tmp_path, monkeypatch, caplog):
    img_path = tmp_path / "pg.png"
    PilImage.new("RGB", (64, 64), (20, 40, 60)).save(img_path)

    monkeypatch.setitem(sys.modules, "torch", _fake_torch_module())
    monkeypatch.setattr(paligemma_captioner._device, "get_device", lambda: "cpu")
    monkeypatch.setattr(paligemma_captioner._device, "safe_dtype_for_device", lambda d: d)
    monkeypatch.setattr(paligemma_captioner, "_MAX_NEW_TOKENS", 4)

    def _make_entry(gen_new_tokens: list[int], eos_id: int = 1):
        prompt_tokens = [9, 10]
        full = _FakeTensor([prompt_tokens + gen_new_tokens])
        model = SimpleNamespace(generate=lambda **kw: full, config=SimpleNamespace(eos_token_id=eos_id))

        class _Proc:
            tokenizer = SimpleNamespace(eos_token_id=eos_id)

            def __call__(self, **kw):
                return _FakeInputs(input_ids=_FakeTensor([prompt_tokens]), pixel_values=_FakeTensor([0]))

            def batch_decode(self, toks, skip_special_tokens=True):
                return ["paligemma caption"]

        return SimpleNamespace(model=model, processor=_Proc())

    with caplog.at_level(logging.WARNING, logger=paligemma_captioner.logger.name):
        res_trunc = paligemma_captioner.infer_sync(str(img_path), _make_entry([20, 21, 22, 23]), "<image>desc")
    assert res_trunc == CaptionResult(text="paligemma caption", truncated=True)
    assert "hit max_new_tokens=4" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=paligemma_captioner.logger.name):
        res_clean = paligemma_captioner.infer_sync(str(img_path), _make_entry([20, 21]), "<image>desc")
    assert res_clean == CaptionResult(text="paligemma caption", truncated=False)
    assert caplog.text == ""


def test_florence_infer_sync_flags_truncation_and_clean(tmp_path, monkeypatch, caplog):
    img_path = tmp_path / "fl.png"
    PilImage.new("RGB", (64, 64), (20, 40, 60)).save(img_path)

    monkeypatch.setitem(sys.modules, "torch", _fake_torch_module())
    monkeypatch.setattr(florence_captioner._device, "get_device", lambda: "cpu")
    monkeypatch.setattr(
        florence_captioner,
        "_GENERATE_KWARGS",
        {"max_new_tokens": 4, "num_beams": 3, "use_cache": False},
    )

    def _make_entry(gen_tokens: list[int], eos_id: int = 2):
        full = _FakeTensor([gen_tokens])
        model = SimpleNamespace(
            parameters=lambda: iter([SimpleNamespace(dtype="float32")]),
            generate=lambda **kw: full,
            config=SimpleNamespace(eos_token_id=eos_id),
        )

        class _Proc:
            tokenizer = SimpleNamespace(eos_token_id=eos_id)

            def __call__(self, **kw):
                return {"input_ids": _FakeTensor([[1, 2]]), "pixel_values": _FakeTensor([0])}

            def batch_decode(self, toks, skip_special_tokens=False):
                return ["<MORE_DETAILED_CAPTION>florence caption"]

            def post_process_generation(self, text, task, image_size):
                return {task: "florence caption"}

        return SimpleNamespace(model=model, processor=_Proc())

    # Truncated (5 tokens incl. decoder start, last != eos_id=2)
    with caplog.at_level(logging.WARNING, logger=florence_captioner.logger.name):
        res_trunc = florence_captioner.infer_sync(
            str(img_path), _make_entry([2, 10, 11, 12, 13]), "<MORE_DETAILED_CAPTION>"
        )
    assert res_trunc == CaptionResult(text="florence caption", truncated=True)
    assert "hit max_new_tokens=4" in caplog.text

    # Clean (ended on EOS=2)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=florence_captioner.logger.name):
        res_clean = florence_captioner.infer_sync(
            str(img_path), _make_entry([2, 10, 11, 12, 2]), "<MORE_DETAILED_CAPTION>"
        )
    assert res_clean == CaptionResult(text="florence caption", truncated=False)
    assert caplog.text == ""


def test_local_captioner_truncation_flags_image_and_job_result(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("local-trunc")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())

            from backend.ml.model_manager import model_manager

            fake_entry = SimpleNamespace(model=object(), processor=object())

            async def _fake_load(*args, **kwargs):
                return fake_entry

            @contextlib.contextmanager
            def _fake_lease(_entry):
                yield

            async def _fake_florence(*args, **kwargs):
                return CaptionResult(text="cut off mid sentence", truncated=True)

            monkeypatch.setattr(model_manager, "load_florence2", _fake_load)
            monkeypatch.setattr(model_manager, "lease", _fake_lease)
            monkeypatch.setattr(florence_captioner, "caption_image", _fake_florence)

            r = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": "florence2_large", "overwrite": True},
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["truncated"] == 1

            async with env.Session() as db:
                row = await db.get(Image, img["id"])
                assert row.caption_text == "cut off mid sentence"
                assert row.quality_flags.get("has_ai_artifacts") is True

    run(scenario())


# ── N15: OpenAI-compat temperature & disable_thinking (+ 400/422 retry) ──────


def test_openai_compat_temperature_and_disable_thinking(tmp_path):
    img_path = tmp_path / "img.png"
    PilImage.new("RGB", (32, 32), (10, 20, 30)).save(img_path)

    calls: list[dict] = []

    class _Client:
        def __init__(self):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs):
            calls.append(kwargs)
            return _resp("ok caption")

        async def close(self):
            pass

    client = _Client()

    # 1) Default: neither temperature nor extra_body sent.
    res = asyncio.run(
        openai_compat_captioner.caption_image(
            str(img_path), base_url="http://x/v1", api_key="", model_name="vl", client=client
        )
    )
    assert res == CaptionResult("ok caption", truncated=False)
    assert "temperature" not in calls[-1]
    assert "extra_body" not in calls[-1]

    # 2) temperature=0.0 (falsy float) and disable_thinking=True both forwarded.
    res = asyncio.run(
        openai_compat_captioner.caption_image(
            str(img_path),
            base_url="http://x/v1",
            api_key="",
            model_name="vl",
            client=client,
            temperature=0.0,
            disable_thinking=True,
        )
    )
    assert res == CaptionResult("ok caption", truncated=False)
    assert calls[-1]["temperature"] == 0.0
    assert calls[-1]["extra_body"] == yes_no_logprobs.THINKING_OFF


@pytest.mark.parametrize("status_code", [400, 422])
def test_openai_compat_disable_thinking_retries_cleanly_on_400_or_422(tmp_path, status_code):
    img_path = tmp_path / "img.png"
    PilImage.new("RGB", (32, 32), (10, 20, 30)).save(img_path)

    calls: list[dict] = []

    class _RejectExtraBodyClient:
        def __init__(self):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs):
            calls.append(kwargs)
            if "extra_body" in kwargs:
                raise _StatusError(status_code, "extra_body not supported")
            return _resp("retried caption")

        async def close(self):
            pass

    res = asyncio.run(
        openai_compat_captioner.caption_image(
            str(img_path),
            base_url="http://x/v1",
            api_key="",
            model_name="vl",
            client=_RejectExtraBodyClient(),
            temperature=0.4,
            disable_thinking=True,
        )
    )
    assert res == CaptionResult("retried caption", truncated=False)
    assert len(calls) == 2
    assert calls[0]["extra_body"] == yes_no_logprobs.THINKING_OFF
    assert calls[0]["temperature"] == 0.4
    assert "extra_body" not in calls[1]
    assert calls[1]["temperature"] == 0.4


def test_router_and_run_schema_forward_temperature_and_disable_thinking(tmp_path, monkeypatch):
    # Backwards-compat: old CaptionSettings without new keys still parses.
    old_cfg = CaptionSettings(model="florence2_large")
    assert old_cfg.temperature is None
    assert old_cfg.disable_thinking is False

    new_cfg = CaptionSettings(model="openai_compat:p1:vl", temperature=0.8, disable_thinking=True)
    assert new_cfg.temperature == 0.8
    assert new_cfg.disable_thinking is True

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("oai-controls")
            await upload_image(env, ds["id"], "a.png", png_bytes())

            r_prov = await env.client.post(
                f"{API}/providers/",
                json={"name": "local-vl", "base_url": "http://127.0.0.1:1234/v1", "default_model": "vl"},
            )
            assert r_prov.status_code == 201, r_prov.text
            pid = r_prov.json()["id"]

            seen: list[dict] = []

            async def _fake(image_path, **kwargs):
                seen.append({"temperature": kwargs.get("temperature"), "disable_thinking": kwargs.get("disable_thinking")})
                return CaptionResult("nice photo")

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            # Out-of-bounds temperature rejected with 422.
            r_bad = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{pid}:vl",
                    "temperature": 2.5,
                },
            )
            assert r_bad.status_code == 422

            # /run forwards both values.
            r_run = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{pid}:vl",
                    "overwrite": True,
                    "temperature": 0.35,
                    "disable_thinking": True,
                },
            )
            assert r_run.status_code == 200, r_run.text
            job = await wait_for_job(env, r_run.json()["job_id"])
            assert job["status"] == "completed", job
            assert seen[-1] == {"temperature": 0.35, "disable_thinking": True}

            # /pipeline forwards per-step values.
            seen.clear()
            r_pipe = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {
                            "model": f"openai_compat:{pid}:vl",
                            "temperature": 0.1,
                            "disable_thinking": True,
                        },
                        {
                            "model": f"openai_compat:{pid}:vl",
                            "temperature": None,
                            "disable_thinking": False,
                        },
                    ],
                },
            )
            assert r_pipe.status_code == 200, r_pipe.text
            job_p = await wait_for_job(env, r_pipe.json()["job_id"])
            assert job_p["status"] == "completed", job_p
            assert seen == [
                {"temperature": 0.1, "disable_thinking": True},
                {"temperature": None, "disable_thinking": False},
            ]

    run(scenario())


# ── N22: Case-insensitive append_tags deduplication ──────────────────────────


@pytest.mark.parametrize(
    ("delimiter_mode", "existing", "incoming", "expected"),
    [
        ("append", "Blue Sky, 1Girl, Long_Hair", "blue sky, SOLO, 1girl, solo", "Blue Sky, 1Girl, Long_Hair, SOLO"),
        ("prepend", "blue sky, 1girl", "Blue Sky, Solo, SOLO", "Blue Sky, Solo, 1girl"),
    ],
)
def test_append_tags_dedupe_is_case_insensitive_in_run(tmp_path, monkeypatch, delimiter_mode, existing, incoming, expected):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset(f"ci-tags-run-{delimiter_mode}")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": existing})

            r_prov = await env.client.post(
                f"{API}/providers/",
                json={"name": "p", "base_url": "http://127.0.0.1:1234/v1", "default_model": "vl"},
            )
            pid = r_prov.json()["id"]

            async def _fake(image_path, **kwargs):
                return CaptionResult(incoming)

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            r = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{pid}:vl",
                    "style": "tags",
                    "overwrite": True,
                    "append_tags": True,
                    "delimiter_mode": delimiter_mode,
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).caption_text == expected

    run(scenario())


@pytest.mark.parametrize(
    ("delimiter_mode", "step1_out", "step2_out", "expected"),
    [
        ("append", "Blue Sky, 1Girl", "blue sky, Outdoor, outdoor", "Blue Sky, 1Girl, Outdoor"),
        ("prepend", "blue sky, 1girl", "Blue Sky, Outdoor", "Blue Sky, Outdoor, 1girl"),
    ],
)
def test_append_tags_dedupe_is_case_insensitive_in_pipeline(
    tmp_path, monkeypatch, delimiter_mode, step1_out, step2_out, expected
):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset(f"ci-tags-pipe-{delimiter_mode}")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())

            r_prov = await env.client.post(
                f"{API}/providers/",
                json={"name": "p", "base_url": "http://127.0.0.1:1234/v1", "default_model": "vl"},
            )
            pid = r_prov.json()["id"]

            outputs = iter([step1_out, step2_out])

            async def _fake(image_path, **kwargs):
                return CaptionResult(next(outputs))

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            r = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": f"openai_compat:{pid}:vl", "style": "tags", "delimiter_mode": "overwrite"},
                        {
                            "model": f"openai_compat:{pid}:vl",
                            "style": "tags",
                            "append_tags": True,
                            "delimiter_mode": delimiter_mode,
                        },
                    ],
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).caption_text == expected

    run(scenario())

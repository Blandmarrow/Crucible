"""Regression tests for Pass 2A Slice A (N3 Ollama settings/errors/handle leak & 1.5 LANCZOS).

Covers:
- N3: `ThresholdSettings.ollama_image_max_px` and `ollama_timeout_s` nullable DB columns,
  `.env` / `CAPTION_TIMEOUT_S` fallbacks when NULL, validation bounds (`ge=128`, `10..3600`),
  and persistence via GET/PATCH `/settings/thresholds`.
- N3: `ollama_captioner._resize_for_ollama()` closes both original and resized PIL handles
  (including on save error).
- N3: `ollama_captioner.make_client(timeout_s)` and `caption_image(..., max_px, timeout_s)`
  propagate `httpx.TimeoutException`, `httpx.HTTPStatusError`, and `httpx.RequestError`
  instead of returning `""`, and still close a self-created client.
- N3: `/captioning/run` and `/captioning/pipeline` forward DB `ollama_image_max_px` and
  `ollama_timeout_s` to `make_client` and `caption_image`, catch `httpx.TimeoutException`
  alongside `APITimeoutError`, and report Ollama + `timeout_s` in `failure_summary`.
- 1.5: `openai_compat_captioner.encode_data_url()` passes `Image.Resampling.LANCZOS` to
  `img.thumbnail()` and closes the PIL image handle.
"""
from __future__ import annotations

import base64
import io
import json

import httpx
import pytest
from PIL import Image

from backend.config import settings
from backend.ml import ollama_captioner, openai_compat_captioner
from backend.models.threshold_settings import ThresholdSettings
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job


def _make_png(path, width: int, height: int, color=(40, 120, 200)) -> str:
    img = Image.new("RGB", (width, height), color)
    try:
        img.save(path, format="PNG")
    finally:
        img.close()
    return str(path)


# ── N3: ThresholdSettings Ollama fields & .env fallback ──────────────────────


def test_ollama_thresholds_fall_back_to_env_and_default_when_null(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ollama_image_max_px", 1536)

    async def scenario():
        async with api_env(tmp_path) as env:
            # No DB row yet -> resolves from settings.ollama_image_max_px and CAPTION_TIMEOUT_S.
            r = await env.client.get(f"{API}/settings/thresholds")
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["ollama_image_max_px"] == 1536
            assert body["ollama_timeout_s"] == ollama_captioner.CAPTION_TIMEOUT_S

            # Patching an unrelated field creates the row while keeping Ollama columns NULL in DB.
            r2 = await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 125.0})
            assert r2.status_code == 200, r2.text
            assert r2.json()["ollama_image_max_px"] == 1536
            assert r2.json()["ollama_timeout_s"] == ollama_captioner.CAPTION_TIMEOUT_S

            async with env.Session() as db:
                row = await db.get(ThresholdSettings, 1)
                assert row is not None
                assert row.ollama_image_max_px is None
                assert row.ollama_timeout_s is None

            # Changing the .env setting still flows through when DB columns remain NULL.
            monkeypatch.setattr(settings, "ollama_image_max_px", 2048)
            r3 = await env.client.get(f"{API}/settings/thresholds")
            assert r3.status_code == 200, r3.text
            assert r3.json()["ollama_image_max_px"] == 2048

            # Explicitly saving DB overrides takes precedence over .env.
            r4 = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"ollama_image_max_px": 768, "ollama_timeout_s": 90},
            )
            assert r4.status_code == 200, r4.text
            assert r4.json()["ollama_image_max_px"] == 768
            assert r4.json()["ollama_timeout_s"] == 90

            r5 = await env.client.get(f"{API}/settings/thresholds")
            assert r5.json()["ollama_image_max_px"] == 768
            assert r5.json()["ollama_timeout_s"] == 90

    run(scenario())


@pytest.mark.parametrize(
    ("payload", "expected_status"),
    [
        ({"ollama_image_max_px": 127}, 422),
        ({"ollama_image_max_px": 128}, 200),
        ({"ollama_image_max_px": 4096}, 200),
        ({"ollama_timeout_s": 9}, 422),
        ({"ollama_timeout_s": 10}, 200),
        ({"ollama_timeout_s": 3600}, 200),
        ({"ollama_timeout_s": 3601}, 422),
    ],
)
def test_ollama_threshold_validation_bounds(tmp_path, payload, expected_status):
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.patch(f"{API}/settings/thresholds", json=payload)
            assert r.status_code == expected_status, r.text

    run(scenario())


# ── N3: _resize_for_ollama PIL handle leak fix ───────────────────────────────


def test_resize_for_ollama_closes_both_original_and_resized_handles(tmp_path, monkeypatch):
    p = _make_png(tmp_path / "big.png", 600, 300)
    closed: list[str] = []

    class _TrackedImage:
        def __init__(self, inner: Image.Image, tag: str):
            self._inner = inner
            self._tag = tag

        @property
        def width(self) -> int:
            return self._inner.width

        @property
        def height(self) -> int:
            return self._inner.height

        def resize(self, size, resample=None):
            return _TrackedImage(self._inner.resize(size, resample), "resized")

        def save(self, buf, **kwargs):
            self._inner.save(buf, **kwargs)

        def close(self):
            closed.append(self._tag)
            self._inner.close()

    real_preprocess = ollama_captioner.preprocess_for_caption
    monkeypatch.setattr(
        ollama_captioner,
        "preprocess_for_caption",
        lambda path, tw, th: _TrackedImage(real_preprocess(path, tw, th), "original"),
    )

    b64 = ollama_captioner._resize_for_ollama(p, max_px=256)
    assert closed == ["original", "resized"]

    decoded = Image.open(io.BytesIO(base64.b64decode(b64)))
    try:
        assert decoded.size == (256, 128)
    finally:
        decoded.close()


def test_resize_for_ollama_closes_handle_on_save_failure(tmp_path, monkeypatch):
    p = _make_png(tmp_path / "err.png", 64, 64)
    closed = 0

    class _BoomImage:
        width = 64
        height = 64

        def save(self, buf, **kwargs):
            raise OSError("encode failed")

        def close(self):
            nonlocal closed
            closed += 1

    monkeypatch.setattr(ollama_captioner, "preprocess_for_caption", lambda *a: _BoomImage())

    with pytest.raises(OSError, match="encode failed"):
        ollama_captioner._resize_for_ollama(p, max_px=256)
    assert closed == 1


# ── N3: ollama_captioner timeout, max_px, and error propagation ──────────────


def test_ollama_make_client_and_caption_image_propagate_errors(tmp_path, monkeypatch):
    p = _make_png(tmp_path / "img.png", 640, 320)

    # make_client honors timeout_s.
    async def check_make_client():
        c = ollama_captioner.make_client(timeout_s=45)
        try:
            assert c.timeout == httpx.Timeout(45)
        finally:
            await c.aclose()

    run(check_make_client())

    # TimeoutException propagates.
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    monkeypatch.setattr(ollama_captioner, "_HTTP_TRANSPORT", httpx.MockTransport(timeout_handler))
    with pytest.raises(httpx.TimeoutException):
        run(ollama_captioner.caption_image(p, "llava", max_px=200, timeout_s=15))

    # HTTPStatusError propagates.
    def status_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "model crashed"}, request=request)

    monkeypatch.setattr(ollama_captioner, "_HTTP_TRANSPORT", httpx.MockTransport(status_handler))
    with pytest.raises(httpx.HTTPStatusError):
        run(ollama_captioner.caption_image(p, "llava", max_px=200, timeout_s=15))

    # RequestError propagates.
    def connect_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setattr(ollama_captioner, "_HTTP_TRANSPORT", httpx.MockTransport(connect_handler))
    with pytest.raises(httpx.RequestError):
        run(ollama_captioner.caption_image(p, "llava", max_px=200, timeout_s=15))


# ── N3: /captioning/run and /captioning/pipeline Ollama wiring & headlines ───


def test_ollama_run_forwards_db_max_px_and_timeout_and_surfaces_timeout_headline(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("ollama-run")
            # Upload a 512x256 image so max_px=200 visibly downscales it.
            buf = io.BytesIO()
            img = Image.new("RGB", (512, 256), (10, 90, 180))
            img.save(buf, format="PNG")
            img.close()
            await upload_image(env, ds["id"], "wide.png", buf.getvalue())

            r = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"ollama_image_max_px": 200, "ollama_timeout_s": 42},
            )
            assert r.status_code == 200, r.text

            seen_timeouts: list[float] = []
            seen_dims: list[tuple[int, int]] = []
            real_make_client = ollama_captioner.make_client

            def spy_make_client(timeout_s: float = ollama_captioner.CAPTION_TIMEOUT_S):
                seen_timeouts.append(timeout_s)
                return real_make_client(timeout_s=timeout_s)

            def ok_handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode())
                raw = base64.b64decode(body["images"][0])
                decoded = Image.open(io.BytesIO(raw))
                try:
                    seen_dims.append(decoded.size)
                finally:
                    decoded.close()
                return httpx.Response(200, json={"response": "a blue rectangle"})

            monkeypatch.setattr(ollama_captioner, "make_client", spy_make_client)
            monkeypatch.setattr(ollama_captioner, "_HTTP_TRANSPORT", httpx.MockTransport(ok_handler))

            start = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": "ollama:llava"},
            )
            assert start.status_code == 200, start.text
            job = await wait_for_job(env, start.json()["job_id"])
            assert job["status"] == "completed", job
            assert seen_timeouts == [42]
            assert seen_dims == [(200, 100)]

            # Now test timeout surfacing in /run -> timed_out==1, empty==0, headline names Ollama & 42s.
            def timeout_handler(request: httpx.Request) -> httpx.Response:
                raise httpx.ReadTimeout("ollama read timeout", request=request)

            monkeypatch.setattr(ollama_captioner, "_HTTP_TRANSPORT", httpx.MockTransport(timeout_handler))
            start2 = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": "ollama:llava", "overwrite": True},
            )
            job2 = await wait_for_job(env, start2.json()["job_id"])
            assert job2["status"] == "completed", job2
            data2 = job2["result_data"]
            assert data2["timed_out"] == 1
            assert data2["empty"] == 0
            assert data2["failed_count"] == 1
            assert "provider 'Ollama' did not respond within 42s" in data2["failure_summary"]
            assert "Max tokens" not in data2["failure_summary"]

            # HTTP 500 surfaces as a real error, not empty caption.
            def err_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(500, text="server error", request=request)

            monkeypatch.setattr(ollama_captioner, "_HTTP_TRANSPORT", httpx.MockTransport(err_handler))
            start3 = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": "ollama:llava", "overwrite": True},
            )
            job3 = await wait_for_job(env, start3.json()["job_id"])
            data3 = job3["result_data"]
            assert data3["failed_count"] == 1
            assert data3["empty"] == 0
            assert data3["timed_out"] == 0
            assert "500" in data3["failed"][0]["error"]

    run(scenario())


def test_ollama_pipeline_surfaces_timeout_headline_and_errors(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("ollama-pipe")
            await upload_image(env, ds["id"], "a.png", png_bytes())

            r = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"ollama_image_max_px": 512, "ollama_timeout_s": 55},
            )
            assert r.status_code == 200, r.text

            call_idx = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal call_idx
                call_idx += 1
                if call_idx == 1:
                    return httpx.Response(200, json={"response": "step one ok"})
                raise httpx.ReadTimeout("step two timed out", request=request)

            monkeypatch.setattr(ollama_captioner, "_HTTP_TRANSPORT", httpx.MockTransport(handler))

            start = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": "ollama:llava"},
                        {"model": "ollama:llava"},
                    ],
                },
            )
            assert start.status_code == 200, start.text
            job = await wait_for_job(env, start.json()["job_id"])
            assert job["status"] == "completed", job
            data = job["result_data"]
            assert data["timed_out"] == 1
            assert data["empty"] == 0
            assert data["failed_count"] == 1
            assert "provider 'Ollama' did not respond within 55s" in data["failure_summary"]

    run(scenario())


# ── 1.5: encode_data_url uses Image.Resampling.LANCZOS ───────────────────────


def test_encode_data_url_uses_lanczos_and_closes_image(tmp_path, monkeypatch):
    p = _make_png(tmp_path / "sample.png", 400, 200)
    resamples: list[object] = []
    closed = 0

    real_open_rgb = __import__("backend.ml.image_utils", fromlist=["open_rgb"]).open_rgb

    class _SpyImage:
        def __init__(self, inner: Image.Image):
            self._inner = inner

        def thumbnail(self, size, resample=None):
            resamples.append(resample)
            self._inner.thumbnail(size, resample)

        def save(self, buf, **kwargs):
            self._inner.save(buf, **kwargs)

        def close(self):
            nonlocal closed
            closed += 1
            self._inner.close()

    import backend.ml.image_utils as image_utils

    monkeypatch.setattr(image_utils, "open_rgb", lambda path: _SpyImage(real_open_rgb(path)))

    url = openai_compat_captioner.encode_data_url(p, 160)
    assert url.startswith("data:image/jpeg;base64,")
    assert resamples == [Image.Resampling.LANCZOS]
    assert closed == 1

    raw = base64.b64decode(url.split(",", 1)[1])
    out = Image.open(io.BytesIO(raw))
    try:
        assert out.size == (160, 80)
    finally:
        out.close()

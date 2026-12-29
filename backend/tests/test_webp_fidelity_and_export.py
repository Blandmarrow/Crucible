"""Tests for Pass 1 Slice 1B: WebP fidelity across in-place edits (N4) and Export correctness (N6)."""

import io
import struct
from pathlib import Path

import pytest
from PIL import Image as PilImage
from pydantic import ValidationError

from backend.ml.lut_processor import apply_lut_sync
from backend.schemas.run import ExportSettings
from backend.services import export_service, image_service
from backend.tests.conftest import API, api_env, needs_torch, run, upload_image, wait_for_job
from backend.utils import image_save_kwargs, is_lossless_webp


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _patterned_image(size: tuple[int, int] = (32, 24), mode: str = "RGB") -> PilImage.Image:
    """High-frequency pattern so lossy vs lossless and JPEG subsampling are unmistakable."""
    img = PilImage.new(mode, size)
    w, h = size
    px = img.load()
    for y in range(h):
        for x in range(w):
            r = (x * 17 + y * 31) % 256
            g = (x * 43 + y * 13) % 256
            b = (x * 7 + y * 59) % 256
            if mode == "RGBA":
                a = 200 if (x + y) % 2 == 0 else 255
                px[x, y] = (r, g, b, a)
            elif mode == "LA":
                px[x, y] = (r, 180)
            else:
                px[x, y] = (r, g, b)
    return img


def _save_webp(
    path: Path,
    *,
    lossless: bool,
    size: tuple[int, int] = (32, 24),
    mode: str = "RGB",
    with_exif: bool = False,
) -> Path:
    img = _patterned_image(size=size, mode=mode)
    kwargs: dict = {"lossless": True} if lossless else {"quality": 85}
    if with_exif:
        exif = PilImage.Exif()
        exif[271] = "CrucibleTestCam"
        kwargs["exif"] = exif.tobytes()
    img.save(path, format="WEBP", **kwargs)
    img.close()
    return path


def _identity_cube(path: Path) -> Path:
    lines = ['TITLE "identity"', "LUT_3D_SIZE 2"]
    for b in (0.0, 1.0):
        for g in (0.0, 1.0):
            for r in (0.0, 1.0):
                lines.append(f"{r:.6f} {g:.6f} {b:.6f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _jpeg_sof_sampling_factors(data: bytes) -> list[tuple[int, int]]:
    """Parse JPEG SOF0/SOF2 marker and return [(h_factor, v_factor), ...] per component.

    4:4:4 (``subsampling=0``) has ``[(1, 1), (1, 1), (1, 1)]``; Pillow's default
    4:2:0 has ``[(2, 2), (1, 1), (1, 1)]``.
    """
    assert data[:2] == b"\xff\xd8", "not a JPEG"
    i = 2
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            raise AssertionError(f"desynced JPEG marker at {i}")
        while i < n and data[i] == 0xFF:
            i += 1
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        seg_len = struct.unpack(">H", data[i : i + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            num_comp = data[i + 7]
            factors = []
            for c in range(num_comp):
                hv = data[i + 8 + c * 3 + 1]
                factors.append((hv >> 4, hv & 0x0F))
            return factors
        i += seg_len
    raise AssertionError("SOF marker not found in JPEG")


# ---------------------------------------------------------------------------
# N4: is_lossless_webp & image_save_kwargs
# ---------------------------------------------------------------------------

def test_is_lossless_webp_variants(tmp_path):
    simple_lossless = _save_webp(tmp_path / "simple_ll.webp", lossless=True)
    simple_lossy = _save_webp(tmp_path / "simple_ly.webp", lossless=False)
    vp8x_lossless_exif = _save_webp(tmp_path / "vp8x_ll.webp", lossless=True, mode="RGBA", with_exif=True)
    vp8x_lossy_alpha_exif = _save_webp(tmp_path / "vp8x_ly.webp", lossless=False, mode="RGBA", with_exif=True)

    # Confirm the VP8X fixtures really carry VP8X headers.
    assert vp8x_lossless_exif.read_bytes()[12:16] == b"VP8X"
    assert vp8x_lossy_alpha_exif.read_bytes()[12:16] == b"VP8X"

    assert is_lossless_webp(simple_lossless) is True
    assert is_lossless_webp(str(simple_lossless)) is True
    assert is_lossless_webp(simple_lossy) is False
    assert is_lossless_webp(vp8x_lossless_exif) is True
    assert is_lossless_webp(vp8x_lossy_alpha_exif) is False

    # Synthetic VP8X with an odd-length metadata chunk before VP8L (tests RIFF 2-byte padding).
    odd_chunk_payload = b"12345"  # 5 bytes -> 1 pad byte
    vp8x_payload = b"\x00" * 10
    vp8l_payload = b"\x2f\x00\x00\x00"
    body = (
        b"WEBP"
        + b"VP8X" + struct.pack("<I", len(vp8x_payload)) + vp8x_payload
        + b"ICCP" + struct.pack("<I", len(odd_chunk_payload)) + odd_chunk_payload + b"\x00"
        + b"VP8L" + struct.pack("<I", len(vp8l_payload)) + vp8l_payload
    )
    odd_webp = tmp_path / "odd_chunk.webp"
    odd_webp.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    assert is_lossless_webp(odd_webp) is True


def test_is_lossless_webp_non_webp_and_errors(tmp_path):
    png_path = tmp_path / "a.png"
    _patterned_image().save(png_path, "PNG")
    jpg_path = tmp_path / "a.jpg"
    _patterned_image().save(jpg_path, "JPEG")
    avi_path = tmp_path / "a.avi"
    avi_path.write_bytes(b"RIFF\x10\x00\x00\x00AVI LIST\x04\x00\x00\x00test")
    empty_path = tmp_path / "empty.webp"
    empty_path.write_bytes(b"")
    truncated = tmp_path / "trunc.webp"
    truncated.write_bytes(b"RIFF\x10\x00\x00\x00WEBP")

    assert is_lossless_webp(png_path) is False
    assert is_lossless_webp(jpg_path) is False
    assert is_lossless_webp(avi_path) is False
    assert is_lossless_webp(empty_path) is False
    assert is_lossless_webp(truncated) is False
    assert is_lossless_webp(tmp_path / "does_not_exist.webp") is False
    assert is_lossless_webp(tmp_path) is False  # directory -> OSError


def test_image_save_kwargs():
    assert image_save_kwargs("JPEG") == {"quality": 95, "subsampling": 0}
    assert image_save_kwargs("WEBP") == {"quality": 95, "method": 6}
    assert image_save_kwargs("WEBP", lossless_webp=False) == {"quality": 95, "method": 6}
    assert image_save_kwargs("WEBP", lossless_webp=True) == {"lossless": True}
    assert image_save_kwargs("PNG") == {}
    assert image_save_kwargs("TIFF") == {}


# ---------------------------------------------------------------------------
# N4: resize_image / crop_image_to_dest WebP fidelity
# ---------------------------------------------------------------------------

def test_resize_and_crop_preserve_lossless_webp_and_high_quality_lossy(tmp_path, monkeypatch):
    # 1. Lossless resize (distinct dest + in-place overwrite)
    ll_src = _save_webp(tmp_path / "ll.webp", lossless=True, size=(40, 20))
    ll_dest = tmp_path / "ll_resized.webp"
    image_service.resize_image(str(ll_src), str(ll_dest), width=20, height=10, maintain_ar=False)
    assert is_lossless_webp(ll_dest) is True

    image_service.resize_image(str(ll_src), str(ll_src), width=20, height=10, maintain_ar=False)
    assert is_lossless_webp(ll_src) is True

    # 2. Lossless crop preserves exact pixel values and lossless container (distinct + in-place)
    ll_crop_src = _save_webp(tmp_path / "ll_crop.webp", lossless=True, size=(32, 32))
    with PilImage.open(ll_crop_src) as before:
        expected_patch = before.crop((4, 4, 20, 20)).tobytes()
    ll_crop_dest = tmp_path / "ll_cropped.webp"
    image_service.crop_image_to_dest(str(ll_crop_src), str(ll_crop_dest), 4, 4, 16, 16)
    assert is_lossless_webp(ll_crop_dest) is True
    with PilImage.open(ll_crop_dest) as after:
        assert after.tobytes() == expected_patch

    image_service.crop_image_to_dest(str(ll_crop_src), str(ll_crop_src), 4, 4, 16, 16)
    assert is_lossless_webp(ll_crop_src) is True
    with PilImage.open(ll_crop_src) as after_inplace:
        assert after_inplace.tobytes() == expected_patch

    # 3. Lossy WebP uses quality=95, method=6 (never Pillow default quality=80)
    ly_src = _save_webp(tmp_path / "ly.webp", lossless=False, size=(40, 20))
    recorded_kwargs: list[dict] = []
    real_save = PilImage.Image.save

    def spy_save(self, fp, format=None, **params):
        recorded_kwargs.append(dict(params))
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(PilImage.Image, "save", spy_save)
    image_service.resize_image(str(ly_src), str(tmp_path / "ly_r.webp"), width=20, height=10, maintain_ar=False)
    image_service.crop_image_to_dest(str(ly_src), str(tmp_path / "ly_c.webp"), 0, 0, 20, 20)
    assert recorded_kwargs == [
        {"quality": 95, "method": 6},
        {"quality": 95, "method": 6},
    ]
    assert is_lossless_webp(tmp_path / "ly_r.webp") is False
    assert is_lossless_webp(tmp_path / "ly_c.webp") is False


def test_thumbnail_stays_lossy_webp_q85(tmp_path, monkeypatch):
    ll_src = _save_webp(tmp_path / "ll_thumb_src.webp", lossless=True, size=(64, 64))
    thumb_dest = tmp_path / "thumb.webp"
    seen: list[dict] = []
    real_save = PilImage.Image.save

    def spy_save(self, fp, format=None, **params):
        seen.append({"format": format, **params})
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(PilImage.Image, "save", spy_save)
    image_service.generate_thumbnail(str(ll_src), str(thumb_dest))
    assert seen == [{"format": "WEBP", "quality": 85}]
    assert is_lossless_webp(thumb_dest) is False


# ---------------------------------------------------------------------------
# N4: LUT, Upscaler, LaMa inpainting WebP fidelity
# ---------------------------------------------------------------------------

def test_lut_preserves_lossless_webp_and_high_quality_lossy(tmp_path, monkeypatch):
    lut = _identity_cube(tmp_path / "identity.cube")

    # Lossless copy & in-place replace
    ll_src = _save_webp(tmp_path / "lut_ll.webp", lossless=True, size=(24, 24))
    ll_copy = tmp_path / "lut_ll_copy.webp"
    res_copy = apply_lut_sync(str(ll_src), str(ll_copy), str(lut), intensity=1.0, replace=False)
    assert res_copy["format"] == "WEBP"
    assert is_lossless_webp(ll_copy) is True

    res_replace = apply_lut_sync(str(ll_src), str(ll_src), str(lut), intensity=1.0, replace=True)
    assert res_replace["out_path"] == str(ll_src)
    assert is_lossless_webp(ll_src) is True

    # Lossy replace passes quality=95, method=6
    ly_src = _save_webp(tmp_path / "lut_ly.webp", lossless=False, size=(24, 24))
    recorded: list[dict] = []
    real_save = PilImage.Image.save

    def spy_save(self, fp, format=None, **params):
        recorded.append(dict(params))
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(PilImage.Image, "save", spy_save)
    apply_lut_sync(str(ly_src), str(ly_src), str(lut), intensity=1.0, replace=True)
    assert recorded == [{"quality": 95, "method": 6}]
    assert is_lossless_webp(ly_src) is False


@needs_torch
def test_upscaler_preserves_lossless_webp_and_high_quality_lossy(tmp_path, monkeypatch):
    from backend.ml import device as ml_device
    from backend.ml import upscaler
    from backend.ml.model_manager import ModelEntry, model_manager

    class _IdentityUpscaler:
        def __call__(self, tensor):
            return tensor

    entry = ModelEntry(_IdentityUpscaler(), 1, vram_mb=0)
    monkeypatch.setattr(ml_device, "get_device", lambda: "cpu")
    monkeypatch.setattr(upscaler, "_ensure_upscaler_loaded", lambda *a, **kw: entry)
    monkeypatch.setattr(model_manager, "_release_lease", lambda _e: None)

    ll_src = _save_webp(tmp_path / "up_ll.webp", lossless=True, size=(16, 16))
    ll_copy = tmp_path / "up_ll_copy.webp"
    upscaler.upscale_image_sync(str(ll_src), str(ll_copy), "fake.pth", replace=False, target_width=None, target_height=None)
    assert is_lossless_webp(ll_copy) is True

    upscaler.upscale_image_sync(str(ll_src), None, "fake.pth", replace=True, target_width=None, target_height=None)
    assert is_lossless_webp(ll_src) is True

    ly_src = _save_webp(tmp_path / "up_ly.webp", lossless=False, size=(16, 16))
    recorded: list[dict] = []
    real_save = PilImage.Image.save

    def spy_save(self, fp, format=None, **params):
        recorded.append(dict(params))
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(PilImage.Image, "save", spy_save)
    upscaler.upscale_image_sync(str(ly_src), None, "fake.pth", replace=True, target_width=None, target_height=None)
    assert recorded == [{"quality": 95, "method": 6}]
    assert is_lossless_webp(ly_src) is False


@needs_torch
def test_lama_inpainter_preserves_lossless_webp_and_high_quality_lossy(tmp_path, monkeypatch):
    from backend.ml import device as ml_device
    from backend.ml import lama_inpainter
    from backend.ml.model_manager import ModelEntry, model_manager

    class _IdentityLama:
        def __call__(self, rgb_t, _mask_t):
            return rgb_t

    mask_img = PilImage.new("L", (32, 32), 0)
    for y in range(8, 24):
        for x in range(8, 24):
            mask_img.putpixel((x, y), 255)
    mask_buf = io.BytesIO()
    mask_img.save(mask_buf, format="PNG")
    mask_bytes = mask_buf.getvalue()

    monkeypatch.setattr(ml_device, "get_device", lambda: "cpu")
    with model_manager._sync_lock:
        prev = model_manager._registry.get("lama")
        model_manager._registry["lama"] = ModelEntry(_IdentityLama(), None, vram_mb=0)
    try:
        ll_src = _save_webp(tmp_path / "inpaint_ll.webp", lossless=True, size=(32, 32))
        ll_copy = tmp_path / "inpaint_ll_copy.webp"
        lama_inpainter.inpaint_image_sync(str(ll_src), str(ll_copy), mask_bytes, replace=False)
        assert is_lossless_webp(ll_copy) is True

        lama_inpainter.inpaint_image_sync(str(ll_src), None, mask_bytes, replace=True)
        assert is_lossless_webp(ll_src) is True

        ly_src = _save_webp(tmp_path / "inpaint_ly.webp", lossless=False, size=(32, 32))
        recorded: list[dict] = []
        real_save = PilImage.Image.save

        def spy_save(self, fp, format=None, **params):
            recorded.append(dict(params))
            return real_save(self, fp, format=format, **params)

        monkeypatch.setattr(PilImage.Image, "save", spy_save)
        lama_inpainter.inpaint_image_sync(str(ly_src), None, mask_bytes, replace=True)
        assert recorded == [{"quality": 95, "method": 6}]
        assert is_lossless_webp(ly_src) is False
    finally:
        with model_manager._sync_lock:
            if prev is None:
                model_manager._registry.pop("lama", None)
            else:
                model_manager._registry["lama"] = prev


# ---------------------------------------------------------------------------
# N6: Export _write_image correctness
# ---------------------------------------------------------------------------

def test_export_write_image_tif_and_jfif_aliases(tmp_path):
    tif_src = tmp_path / "scan.tif"
    _patterned_image(size=(128, 96)).save(tif_src, format="TIFF")
    tif_dest = tmp_path / "out_scan.tif"

    # Previously raised KeyError: 'TIF' when re-encoding via strip_metadata or resize_to.
    size = export_service._write_image(
        tif_src, tif_dest, output_format="original", jpeg_quality=95, resize_to=64, strip_metadata=True
    )
    assert size == (64, 48)
    with PilImage.open(tif_dest) as out:
        assert out.format == "TIFF"
        assert out.size == (64, 48)

    jfif_src = tmp_path / "photo.jfif"
    _patterned_image(size=(64, 64)).save(jfif_src, format="JPEG", quality=95)
    jfif_dest = tmp_path / "out_photo.jfif"
    export_service._write_image(
        jfif_src, jfif_dest, output_format="original", jpeg_quality=88, resize_to=None, strip_metadata=True
    )
    assert _jpeg_sof_sampling_factors(jfif_dest.read_bytes()) == [(1, 1), (1, 1), (1, 1)]


def test_export_write_image_jpeg_subsampling_zero_and_mode_conversion(tmp_path, monkeypatch):
    rgba_src = tmp_path / "alpha.png"
    _patterned_image(size=(64, 48), mode="RGBA").save(rgba_src, "PNG")
    la_src = tmp_path / "gray_alpha.png"
    _patterned_image(size=(64, 48), mode="LA").save(la_src, "PNG")
    jpg_src = tmp_path / "orig.jpg"
    _patterned_image(size=(64, 48)).save(jpg_src, "JPEG", quality=90)

    recorded: list[tuple[str | None, dict]] = []
    real_save = PilImage.Image.save

    def spy_save(self, fp, format=None, **params):
        recorded.append((format, dict(params)))
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(PilImage.Image, "save", spy_save)

    dest1 = tmp_path / "out1.jpg"
    dest2 = tmp_path / "out2.jpg"
    dest3 = tmp_path / "out3.jpg"
    export_service._write_image(rgba_src, dest1, output_format="jpeg", jpeg_quality=82, resize_to=None)
    export_service._write_image(la_src, dest2, output_format="jpeg", jpeg_quality=91, resize_to=None)
    export_service._write_image(
        jpg_src, dest3, output_format="original", jpeg_quality=87, resize_to=None, strip_metadata=True
    )

    assert recorded == [
        ("JPEG", {"quality": 82, "subsampling": 0}),
        ("JPEG", {"quality": 91, "subsampling": 0}),
        ("JPEG", {"quality": 87, "subsampling": 0}),
    ]
    for dest in (dest1, dest2, dest3):
        assert _jpeg_sof_sampling_factors(dest.read_bytes()) == [(1, 1), (1, 1), (1, 1)]


def test_export_write_image_webp_lossless_lossy_and_png_bmp_omit_quality(tmp_path, monkeypatch):
    ll_src = _save_webp(tmp_path / "exp_ll.webp", lossless=True, size=(128, 64))
    ly_src = _save_webp(tmp_path / "exp_ly.webp", lossless=False, size=(128, 64))
    png_src = tmp_path / "exp.png"
    _patterned_image(size=(64, 64)).save(png_src, "PNG")
    bmp_src = tmp_path / "exp.bmp"
    _patterned_image(size=(64, 64)).save(bmp_src, "BMP")

    recorded: list[tuple[str | None, dict]] = []
    real_save = PilImage.Image.save

    def spy_save(self, fp, format=None, **params):
        recorded.append((format, dict(params)))
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(PilImage.Image, "save", spy_save)

    ll_dest = tmp_path / "out_ll.webp"
    ly_dest = tmp_path / "out_ly.webp"
    png_dest = tmp_path / "out.png"
    bmp_dest = tmp_path / "out.bmp"

    export_service._write_image(
        ll_src, ll_dest, output_format="original", jpeg_quality=80, resize_to=64, strip_metadata=True
    )
    export_service._write_image(
        ly_src, ly_dest, output_format="original", jpeg_quality=80, resize_to=None, strip_metadata=True
    )
    export_service._write_image(
        png_src, png_dest, output_format="original", jpeg_quality=80, resize_to=None, strip_metadata=True
    )
    export_service._write_image(
        bmp_src, bmp_dest, output_format="original", jpeg_quality=80, resize_to=None, strip_metadata=True
    )

    assert recorded == [
        ("WEBP", {"lossless": True}),
        ("WEBP", {"quality": 80, "method": 6}),
        ("PNG", {}),
        ("BMP", {}),
    ]
    assert is_lossless_webp(ll_dest) is True
    assert is_lossless_webp(ly_dest) is False


def test_export_write_image_guards_extreme_aspect_resize_floor(tmp_path):
    skinny = tmp_path / "skinny.png"
    PilImage.new("RGB", (512, 2), (10, 20, 30)).save(skinny, "PNG")
    dest = tmp_path / "skinny_out.png"
    size = export_service._write_image(
        skinny, dest, output_format="original", jpeg_quality=95, resize_to=64, strip_metadata=False
    )
    assert size == (64, 1)
    with PilImage.open(dest) as out:
        assert out.size == (64, 1)


# ---------------------------------------------------------------------------
# N6: Schema & HTTP validation + end-to-end export
# ---------------------------------------------------------------------------

def test_run_export_settings_bounds():
    ok = ExportSettings(output_dir="/tmp/out", resize_to=64, jpeg_quality=1)
    assert ok.resize_to == 64 and ok.jpeg_quality == 1
    ok_max = ExportSettings(output_dir="/tmp/out", resize_to=8192, jpeg_quality=100)
    assert ok_max.resize_to == 8192 and ok_max.jpeg_quality == 100

    for bad_resize in (0, 1, 63, 8193, 16384):
        with pytest.raises(ValidationError):
            ExportSettings(output_dir="/tmp/out", resize_to=bad_resize)

    for bad_q in (0, -5, 101):
        with pytest.raises(ValidationError):
            ExportSettings(output_dir="/tmp/out", jpeg_quality=bad_q)


def test_export_routes_validate_jpeg_quality_and_resize_to(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("bounds")
            out_dir = str(tmp_path / "out")

            for endpoint in ("kohya", "aitoolkit", "plain"):
                for bad_fields in (
                    {"jpeg_quality": 0},
                    {"jpeg_quality": 101},
                    {"resize_to": 63},
                    {"resize_to": 8193},
                ):
                    r = await env.client.post(
                        f"{API}/export/{endpoint}",
                        json={"dataset_id": ds["id"], "output_dir": out_dir, **bad_fields},
                    )
                    assert r.status_code == 422, f"{endpoint} {bad_fields}: {r.status_code} {r.text}"

    run(scenario())


def test_export_plain_http_tif_and_lossless_webp_and_jpeg_quality(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("fidelity")

            tif_buf = io.BytesIO()
            _patterned_image(size=(80, 60)).save(tif_buf, format="TIFF")
            await upload_image(env, ds["id"], "plate.tif", tif_buf.getvalue())

            webp_buf = io.BytesIO()
            _patterned_image(size=(80, 60)).save(webp_buf, format="WEBP", lossless=True)
            await upload_image(env, ds["id"], "sharp.webp", webp_buf.getvalue())

            # 1. Original format + strip_metadata: .tif succeeds and lossless .webp stays lossless
            out_orig = tmp_path / "out_orig"
            r = await env.client.post(
                f"{API}/export/plain",
                json={
                    "dataset_id": ds["id"],
                    "output_dir": str(out_orig),
                    "output_format": "original",
                    "strip_metadata": True,
                    "jpeg_quality": 85,
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["exported"] == 2

            exported_tif = out_orig / "images" / "plate.tif"
            exported_webp = out_orig / "images" / "sharp.webp"
            assert exported_tif.exists()
            assert exported_webp.exists()
            with PilImage.open(exported_tif) as im:
                assert im.format == "TIFF"
            assert is_lossless_webp(exported_webp) is True

            # 2. Force JPEG with explicit jpeg_quality=82 produces 4:4:4 JPEGs
            out_jpg = tmp_path / "out_jpg"
            r2 = await env.client.post(
                f"{API}/export/plain",
                json={
                    "dataset_id": ds["id"],
                    "output_dir": str(out_jpg),
                    "output_format": "jpeg",
                    "jpeg_quality": 82,
                    "resize_to": 64,
                },
            )
            assert r2.status_code == 200, r2.text
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            assert job2["result_data"]["exported"] == 2
            for name in ("plate.jpg", "sharp.jpg"):
                p = out_jpg / "images" / name
                assert p.exists()
                assert _jpeg_sof_sampling_factors(p.read_bytes()) == [(1, 1), (1, 1), (1, 1)]
                with PilImage.open(p) as im:
                    assert im.size == (64, 48)

    run(scenario())

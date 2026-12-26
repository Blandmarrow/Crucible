"""The image gates and payload of the analyst chat (M12 follow-up batch F1):
`analyst_images.image_gate`, which names the first gate that is shut, and
`encode_for_chat`, which proves a path inside the datasets folder before it reads a byte
and sends a JPEG at the provider's `max_image_px`, EXIF orientation applied and no
metadata carried.
"""
import base64
import io
from types import SimpleNamespace as NS

from PIL import Image

from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import analyst_images
from backend.tests.conftest import api_env, run

ON = {c: True for c in PRIVACY_CATEGORIES}
PASSED = {"m": {"ok": True, "checked_at": "x", "detail": "y"}}
FAILED = {"m": {"ok": False, "checked_at": "x", "detail": "y"}}


def _provider(**kw):
    base = {"base_url": "http://localhost:1234/v1", "send_images": None, "vision_probe": PASSED,
            "max_image_px": 512}
    return NS(**(base | kw))


def test_image_gate_names_the_first_shut_gate():
    gate = analyst_images.image_gate
    assert gate(_provider(), "m", ON) is None
    assert gate(None, "m", ON) == "no_provider"
    assert gate(_provider(), "m", ON | {"images": False}) == "privacy"
    assert gate(_provider(), "m", {}) == "privacy"
    # Send images follows the URL when unset: on for a local server, off for a remote one.
    assert gate(_provider(send_images=False), "m", ON) == "send_images"
    assert gate(_provider(base_url="https://api.example.com/v1"), "m", ON) == "send_images"
    assert gate(_provider(base_url="https://api.example.com/v1", send_images=True), "m", ON) is None
    assert gate(_provider(vision_probe=None), "m", ON) == "unchecked"
    assert gate(_provider(), "another-model", ON) == "unchecked"
    assert gate(_provider(), None, ON) == "unchecked"
    assert gate(_provider(vision_probe=FAILED), "m", ON) == "failed"
    # The order the user would fix them in: the box first, then the switch, then the check.
    assert gate(_provider(send_images=False, vision_probe=FAILED), "m", ON | {"images": False}) == "privacy"
    assert gate(_provider(send_images=False, vision_probe=FAILED), "m", ON) == "send_images"


def _jpeg_with_orientation(path, size, orientation):
    img = Image.new("RGB", size, (200, 30, 30))
    exif = Image.Exif()
    exif[0x0112] = orientation  # Orientation
    exif[0x8825] = {2: (1.0, 2.0, 3.0)}  # a GPS block that must not travel
    img.save(path, "JPEG", exif=exif.tobytes())


def _decode(url):
    assert url.startswith("data:image/jpeg;base64,")
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))


def test_encode_for_chat_sizes_transposes_and_strips(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            folder = env.datasets_dir / "ds" / "images"
            folder.mkdir(parents=True)
            path = folder / "wide.jpg"
            # 1200x600 stored, Orientation 6 (rotate 90): it shows as 600x1200.
            _jpeg_with_orientation(path, (1200, 600), 6)
            url = await analyst_images.encode_for_chat(NS(id="img1", file_path=str(path)), _provider())
            with _decode(url) as img:
                assert img.size == (256, 512)  # upright, long side at max_image_px
                exif = img.getexif()
                assert 0x0112 not in exif and 0x8825 not in exif
            # A small image is never enlarged.
            small = folder / "small.jpg"
            Image.new("RGB", (100, 80), "white").save(small, "JPEG")
            with _decode(await analyst_images.encode_for_chat(NS(id="img2", file_path=str(small)), _provider())) as img:
                assert img.size == (100, 80)

    run(scenario())


def test_encode_for_chat_refuses_a_path_outside_the_datasets_folder(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            outside = tmp_path / "outside.jpg"
            Image.new("RGB", (10, 10), "white").save(outside, "JPEG")
            assert not outside.resolve().is_relative_to(env.datasets_dir.resolve())
            row = NS(id="img3", file_path=str(outside))
            assert await analyst_images.encode_for_chat(row, _provider()) is None
            escaped = NS(id="img4", file_path=str(env.datasets_dir / ".." / "outside.jpg"))
            assert await analyst_images.encode_for_chat(escaped, _provider()) is None

    run(scenario())


def test_image_part():
    assert analyst_images.image_part("data:x") == {"type": "image_url", "image_url": {"url": "data:x"}}


def test_image_tokens_for_and_fallback():
    # Fallback is flat 1,000 up to 1024 px, linear above 1024 px, capped at 4,000.
    assert analyst_images.fallback_image_tokens(None) == 1000
    assert analyst_images.fallback_image_tokens(128) == 1000
    assert analyst_images.fallback_image_tokens(512) == 1000
    assert analyst_images.fallback_image_tokens(1024) == 1000
    assert analyst_images.fallback_image_tokens(1536) == 1500
    assert analyst_images.fallback_image_tokens(2048) == 2000
    assert analyst_images.fallback_image_tokens(4096) == 4000
    assert analyst_images.fallback_image_tokens(99999) == 4000

    assert analyst_images.image_tokens_for(None, "m") == 1000
    # Matching max_image_px uses the measured value (including uncapped > 4096 matching 4096).
    assert analyst_images.probe_image_px(None) == 1024
    assert analyst_images.probe_image_px(64) == 128
    assert analyst_images.probe_image_px(2048) == 2048
    assert analyst_images.probe_image_px(99999) == 4096
    measured = _provider(
        max_image_px=1024,
        vision_probe={"m": {"ok": True, "checked_at": "x", "detail": "y", "image_tokens": 298, "max_image_px": 1024}},
    )
    assert analyst_images.image_tokens_for(measured, "m") == 298
    assert analyst_images.image_tokens_for(measured, "other") == 1000
    measured_4k = _provider(
        max_image_px=99999,
        vision_probe={"m": {"ok": True, "checked_at": "x", "detail": "y", "image_tokens": 4119, "max_image_px": 4096}},
    )
    assert analyst_images.image_tokens_for(measured_4k, "m") == 4119

    # Stale max_image_px falls back.
    stale_small = _provider(max_image_px=512, vision_probe=measured.vision_probe)
    stale_large = _provider(max_image_px=2048, vision_probe=measured.vision_probe)
    assert analyst_images.image_tokens_for(stale_small, "m") == 1000
    assert analyst_images.image_tokens_for(stale_large, "m") == 2000

    # Failed, unmeasured, bool, or out-of-bounds entries fall back safely.
    for bad in (
        {"ok": False, "image_tokens": 298, "max_image_px": 1024},
        {"ok": True, "max_image_px": 1024},
        {"ok": True, "image_tokens": True, "max_image_px": 1024},
        {"ok": True, "image_tokens": 10, "max_image_px": 1024},
        {"ok": True, "image_tokens": 999_999, "max_image_px": 1024},
        {"ok": True, "image_tokens": 298, "max_image_px": True},
    ):
        assert analyst_images.image_tokens_for(_provider(max_image_px=1024, vision_probe={"m": bad}), "m") == 1000

    # `request_chars` honours a custom `image_tokens`.
    msgs = [{"role": "user", "content": [{"type": "text", "text": "hi"}, analyst_images.image_part("data:image/jpeg;base64," + "A" * 50_000)]}]
    chars_300 = analyst_images.request_chars(msgs, image_tokens=300)
    chars_1000 = analyst_images.request_chars(msgs)
    assert chars_1000 - chars_300 == (1000 - 300) * 4


def test_image_tokens_for_size():
    # No provider or missing/non-positive dims fall back to `image_tokens_for`.
    assert analyst_images.image_tokens_for_size(None, "m", 512, 512) == 1000
    heavy_2k = _provider(
        max_image_px=2048,
        vision_probe={"m": {"ok": True, "checked_at": "x", "detail": "y", "image_tokens": 2119, "max_image_px": 2048}},
    )
    assert analyst_images.image_tokens_for_size(heavy_2k, "m", None, None) == 2119
    assert analyst_images.image_tokens_for_size(heavy_2k, "m", 0, 512) == 2119

    # Compact measured models (<= 1,000) keep their measured value at any size.
    compact = _provider(
        max_image_px=1024,
        vision_probe={"m": {"ok": True, "checked_at": "x", "detail": "y", "image_tokens": 291, "max_image_px": 1024}},
    )
    assert analyst_images.image_tokens_for_size(compact, "m", 512, 512) == 291
    assert analyst_images.image_tokens_for_size(compact, "m", 1024, 1024) == 291

    # Flat-cost Gemini (~1,089 at any size): floored at IMAGE_TOKENS (1,000), never under-counted.
    gemini = _provider(
        max_image_px=1024,
        vision_probe={"m": {"ok": True, "checked_at": "x", "detail": "y", "image_tokens": 1089, "max_image_px": 1024}},
    )
    assert analyst_images.image_tokens_for_size(gemini, "m", 1024, 1024) == 1089
    assert analyst_images.image_tokens_for_size(gemini, "m", 512, 512) == 1000

    # Heavy measured models scale down by sent pixel area, floored at 1,000.
    assert analyst_images.image_tokens_for_size(heavy_2k, "m", 2048, 2048) == 2119
    assert analyst_images.image_tokens_for_size(heavy_2k, "m", 4096, 4096) == 2119  # downscaled to 2048
    assert analyst_images.image_tokens_for_size(heavy_2k, "m", 2048, 1024) == 1060  # area ratio 0.5
    assert analyst_images.image_tokens_for_size(heavy_2k, "m", 1024, 1024) == 1000
    assert analyst_images.image_tokens_for_size(heavy_2k, "m", 512, 512) == 1000

    # Extreme 4096 px measurement under uncapped max_image_px: small images drop to 1,000,
    # huge images stay capped at the measured count.
    extreme = _provider(
        max_image_px=99999,
        vision_probe={"m": {"ok": True, "checked_at": "x", "detail": "y", "image_tokens": 16384, "max_image_px": 4096}},
    )
    assert analyst_images.image_tokens_for_size(extreme, "m", 512, 512) == 1000
    assert analyst_images.image_tokens_for_size(extreme, "m", 1024, 1024) == 1024
    assert analyst_images.image_tokens_for_size(extreme, "m", 2048, 2048) == 4096
    assert analyst_images.image_tokens_for_size(extreme, "m", 4096, 4096) == 16384
    assert analyst_images.image_tokens_for_size(extreme, "m", 8192, 8192) == 16384

    # Unmeasured fallback evaluates `fallback_image_tokens` at the sent long side.
    unmeasured = _provider(max_image_px=99999, vision_probe=PASSED)
    assert analyst_images.image_tokens_for_size(unmeasured, "m", 512, 512) == 1000
    assert analyst_images.image_tokens_for_size(unmeasured, "m", 1024, 1024) == 1000
    assert analyst_images.image_tokens_for_size(unmeasured, "m", 2048, 2048) == 2000
    assert analyst_images.image_tokens_for_size(unmeasured, "m", 4096, 4096) == 4000
    assert analyst_images.image_tokens_for_size(unmeasured, "m", 8192, 8192) == 4000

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
from backend.schemas.openai_provider import VISION_CHECK_VERSION
from backend.services import analyst_images
from backend.tests.conftest import api_env, run

ON = {c: True for c in PRIVACY_CATEGORIES}
PASSED = {"m": {"ok": True, "check": VISION_CHECK_VERSION, "checked_at": "x", "detail": "y"}}
FAILED = {"m": {"ok": False, "check": VISION_CHECK_VERSION, "checked_at": "x", "detail": "y"}}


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

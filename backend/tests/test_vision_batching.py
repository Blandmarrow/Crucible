"""Unit tests for shared M13 vision batching contract (`backend/services/vision_batching.py`)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from PIL import Image

from backend.services import vision_batching as vb


@pytest.mark.parametrize(
    "tok_512,tok_hi,px_hi,regime,recommended",
    [
        (1089, 1089, 1024, "flat_cost", "contact_sheet"),
        (1089, 1089, 2048, "flat_cost", "contact_sheet"),
        (258, 1026, 1024, "area_scaled", "multi_part"),
        (258, 4098, 2048, "area_scaled", "multi_part"),
        (123, 258, 1024, "low_ceiling", "1x1"),
        (258, 291, 1024, "low_ceiling", "1x1"),
        (1000, 1000, 512, "single_point", "1x1"),
        (10, 1000, 1024, "unmeasured", "1x1"),
    ],
)
def test_classify_vision_regime(tok_512, tok_hi, px_hi, regime, recommended):
    res = vb.classify_vision_regime(tok_512, tok_hi, px_hi)
    assert res.regime == regime
    assert res.recommended == recommended


def test_resolve_batch_mode_never_auto_selects_3x3():
    flat_prov = NS(vision_probe={"m": {"recommended_batch_mode": "contact_sheet"}})
    area_prov = NS(vision_probe={"m": {"recommended_batch_mode": "multi_part"}})
    low_prov = NS(vision_probe={"m": {"recommended_batch_mode": "1x1"}})
    unprobed = NS(vision_probe=None)

    assert vb.resolve_batch_mode("auto", flat_prov, "m") == "sheet_2x2"
    assert vb.resolve_batch_mode("auto", area_prov, "m") == "multi_part"
    assert vb.resolve_batch_mode("auto", low_prov, "m") == "1x1"
    assert vb.resolve_batch_mode("auto", unprobed, "m") == "1x1"
    assert vb.resolve_batch_mode("sheet_3x3", flat_prov, "m") == "sheet_3x3"
    with pytest.raises(ValueError, match="Unknown batch_mode"):
        vb.resolve_batch_mode("sheet_4x4", flat_prov, "m")


def test_pack_batches_aspect_buckets_vs_flat():
    items = [
        {"id": "w1", "width": 1920, "height": 1080},
        {"id": "p1", "width": 768, "height": 1280},
        {"id": "w2", "width": 1600, "height": 900},
        {"id": "s1", "width": 512, "height": 512},
        {"id": "p2", "width": 600, "height": 1000},
    ]
    grouped = vb.pack_batches(items, 2, group_by_aspect=True)
    assert [[it["id"] for it in b] for b in grouped] == [["w1", "w2"], ["s1"], ["p1", "p2"]]
    flat = vb.pack_batches(items, 2, group_by_aspect=False)
    assert [[it["id"] for it in b] for b in flat] == [["w1", "p1"], ["w2", "s1"], ["p2"]]


def _make_img(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> str:
    im = Image.new("RGB", size, color)
    im.save(path, format="PNG")
    im.close()
    return str(path)


def test_contact_sheet_headers_and_aspect(tmp_path: Path):
    paths = [_make_img(tmp_path / f"i{i}.png", (640, 360), (30 * i + 20, 70, 130)) for i in range(4)]
    url, labels, meta = vb.build_contact_sheet(paths, 2, 2, sheet_px=1024)
    assert url.startswith("data:image/jpeg;base64,")
    assert labels == ["A1", "B1", "A2", "B2"]
    assert meta["cell_w"] > meta["cell_h"] * 1.5
    for lbl in labels:
        box = meta["cell_boxes"][lbl]
        assert box["header_y1"] <= box["img_y0"]
        assert box["img_y1"] > box["img_y0"]


def test_rubric_prompt_schema_and_strict_oov_rejection():
    axes = [
        {
            "id": "ax1",
            "key": "subject",
            "display_name": "Subject",
            "kind": "single",
            "allowed_values": [
                {"key": "character", "label": "Character", "desc": "One person"},
                {"key": "scenery", "label": "Scenery", "desc": "Landscape"},
            ],
            "rubric": "Prefer character if a face is clearly visible.",
        },
        {
            "id": "ax2",
            "key": "mood",
            "display_name": "Mood",
            "kind": "multi",
            "allowed_values": [
                {"key": "dark", "label": "Dark", "desc": "Night or shadows"},
                {"key": "bright", "label": "Bright", "desc": "Sunny or vivid"},
            ],
            "rubric": "",
        },
    ]
    rubric = vb.rubric_from_axes(axes)
    sys_p, usr_p = vb.build_prompt(rubric, ["A1", "B1"], arm="sheet_2x2", include_uncertain=True)
    assert "Prefer character if a face is clearly visible." in usr_p
    assert '"A1", "B1"' in usr_p
    assert "JSON" in sys_p

    schema = vb.build_json_schema(rubric, ["A1", "B1"], include_uncertain=True)
    assert schema["json_schema"]["strict"] is True
    assert schema["json_schema"]["schema"]["required"] == ["A1", "B1"]

    # Valid response with thinking + markdown fence + case-insensitive keys + deduped multi.
    raw_ok = (
        "<think>A1 has a face, B1 is dark landscape</think>\n"
        "```json\n"
        '{"a1": {"subject": "Character", "mood": ["bright", "bright"], "uncertain": false}, '
        '"B1": {"subject": "scenery", "mood": ["dark"]}}\n'
        "```"
    )
    parsed = vb.parse_structured_response(raw_ok, rubric, ["A1", "B1"], include_uncertain=True)
    assert parsed["valid"] is True
    assert parsed["cells"]["A1"] == {"subject": "character", "mood": ["bright"], "uncertain": False}
    assert parsed["cells"]["B1"] == {"subject": "scenery", "mood": ["dark"], "uncertain": False}

    # Strict OOV rejection: OOV single value and OOV multi tag are rejected per cell.
    raw_oov = (
        '{"A1": {"subject": "dragon", "mood": []}, '
        '"B1": {"subject": "scenery", "mood": ["dark", "neon_cyberpunk"]}}'
    )
    parsed_oov = vb.parse_structured_response(raw_oov, rubric, ["A1", "B1"])
    assert parsed_oov["valid"] is False
    assert parsed_oov["cells"] == {}
    assert "subject" in parsed_oov["oov_fields"]
    assert "mood" in parsed_oov["oov_fields"]

    # Positional JSON arrays are rejected.
    parsed_arr = vb.parse_structured_response('[{"subject": "scenery", "mood": []}]', rubric, ["A1"])
    assert parsed_arr["valid"] is False
    assert parsed_arr["error"] == "positional_array"


def test_detect_thought_and_contact_sheet_exif_transpose(tmp_path: Path):
    assert vb.detect_thought("<think>hmm</think>{\"a\":1}", None) is True
    assert vb.detect_thought("{\"a\":1}", "step 1") is True
    assert vb.detect_thought("{\"a\":1}", "") is False
    assert vb.detect_thought("<think>   </think>{\"a\":1}", None) is False

    # Build a 400x200 JPEG carrying EXIF Orientation=6 (90° CW -> 200x400 portrait).
    im = Image.new("RGB", (400, 200), (180, 90, 40))
    exif = im.getexif()
    exif[0x0112] = 6
    p = tmp_path / "rot.jpg"
    im.save(p, format="JPEG", exif=exif)
    im.close()

    _url, labels, meta = vb.build_contact_sheet([str(p)], 1, 1, sheet_px=512)
    assert labels == ["A1"]
    # Transposed to portrait -> cell_h > cell_w!
    assert meta["cell_h"] > meta["cell_w"]

"""M13 Phase 1 — offline, read-only measurement harness for multi-axis vision attribute tagging,
contact-sheet vs. multi-part vs. 1x1 batching, structured JSON reliability, visual audit,
and two-point vision-encoder regime classification.

Nothing touches production code or writes to any Crucible database: SQLite is opened via
`file:...?mode=ro`, dataset images are read-only, and all working files (sampled paths,
thumbnails, human labels, raw responses, caches) stay in a git-ignored work directory
(default `.claude/local/m13-phase1/`). API keys are read from an env var or read-only
`openai_providers` lookup and are never printed or written to disk.

Subcommands (each saves as it goes and resumes safely):

    python -m backend.scripts.attribute_trials sample          --db DB --dataset NAME --work DIR
    python -m backend.scripts.attribute_trials label           --work DIR
    python -m backend.scripts.attribute_trials probe           --work DIR --from-db PROVIDER [--model M]
    python -m backend.scripts.attribute_trials run             --work DIR --from-db PROVIDER --split smoke --arm all
    python -m backend.scripts.attribute_trials build-consensus --work DIR --runs RUN_A RUN_B
    python -m backend.scripts.attribute_trials build-stress    --work DIR
    python -m backend.scripts.attribute_trials report          --work DIR [--out REPORT.md]
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import html
import io
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import sys
import time
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from backend.ml.chat_stream import cached_tokens, usage_tokens
from backend.ml.image_utils import open_rgb
from backend.ml.openai_compat_captioner import encode_data_url, make_client
from backend.ml.yes_no_logprobs import THINKING_OFF, _marker_cut, answer_after_thinking
from backend.scripts.caption_agreement import connect_ro, load_json, save_json as _save_json_raw
from backend.services.analyst_images import MIN_MEASURED_IMAGE_TOKENS, image_part
from backend.services.vision_probe import (
    PROBE_PROMPT,
    draw_probe_image,
    read_answer as read_probe_answer,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB = REPO_ROOT / "dataset_manager.db"
DEFAULT_WORK = REPO_ROOT / ".claude" / "local" / "m13-phase1"

# ── Pre-registered pass/fail gates (M13 Phase 1) ───────────────────────────────

SMOKE_F1_PASS = 0.80
VALID_JSON_PASS = 0.95
BATCH_F1_DROP_MAX = 0.03
BATCH_RARE_RECALL_DROP_MAX = 0.05
PERM_AGREE_PASS = 0.92
CONTAGION_DELTA_MAX = 0.05
BATCH_SPEEDUP_PASS = 1.50
BATCH_TOKEN_SAVE_PASS = 0.35
AUDIT_RECALL_PASS = 0.80
AUDIT_FALSE_DROP_MAX = 0.05
RETRY_CAP_FACTOR = 4

# Two-point vision_probe classifier thresholds (validated against live runs).
LOW_CEILING_MAX_TOKENS = 450
FLAT_COST_RATIO_MAX = 1.20

ARMS = ("1x1", "multi_part", "sheet_2x2", "sheet_3x3")
THINKING_MODES = ("off", "low", "on")
RESPONSE_FORMATS = ("prompt", "json_object", "json_schema")
AUDIT_VERDICTS = ("keep", "drop", "flag_retag")

# Default 4-axis rubric matching M13 v1 kinds (`single` and `multi` enums).
DEFAULT_RUBRIC: dict[str, Any] = {
    "version": 1,
    "audit_goal": (
        "High-quality art-style LoRA training frames: crisp, clear subject or scenery, "
        "no heavy motion blur, compression artifacts, large subtitles/watermarks, or "
        "nearly blank/unusable transition frames."
    ),
    "axes": [
        {
            "key": "subject_type",
            "display_name": "Subject type",
            "kind": "single",
            "values": [
                {"key": "character", "desc": "One primary person/character in focus"},
                {"key": "group", "desc": "Two or more characters prominent together"},
                {"key": "scenery", "desc": "Environment, landscape, interior, or sky with no main foreground character"},
                {"key": "prop", "desc": "Close focus on an object, vehicle, weapon, food, or item"},
                {"key": "other", "desc": "Abstract, text card, silhouette, or none of the above"},
            ],
        },
        {
            "key": "camera_distance",
            "display_name": "Camera distance",
            "kind": "single",
            "values": [
                {"key": "closeup", "desc": "Face, head-and-shoulders, or tight detail on an object"},
                {"key": "medium", "desc": "Waist-up, knees-up, or mid-range framing"},
                {"key": "wide", "desc": "Full body with surroundings, distant view, or establishing shot"},
                {"key": "unclear", "desc": "Cannot tell framing (abstract, extreme crop, or pure sky/effect)"},
            ],
        },
        {
            "key": "camera_angle",
            "display_name": "Camera angle",
            "kind": "single",
            "values": [
                {"key": "eye_level", "desc": "Roughly level with the subject or horizon"},
                {"key": "high_angle", "desc": "Camera looking noticeably downward at the subject"},
                {"key": "low_angle", "desc": "Camera looking noticeably upward at the subject"},
                {"key": "overhead", "desc": "Top-down / bird's-eye view straight from above"},
            ],
        },
        {
            "key": "scene_tags",
            "display_name": "Scene tags",
            "kind": "multi",
            "values": [
                {"key": "outdoors", "desc": "Exterior setting, sky, street, or nature"},
                {"key": "indoors", "desc": "Interior room, corridor, vehicle cabin, or enclosed hall"},
                {"key": "night_or_dark", "desc": "Nighttime, dark lighting, or heavy shadow"},
                {"key": "action_or_motion", "desc": "Fast movement, fight, running, or strong motion blur"},
                {"key": "text_or_watermark", "desc": "Visible subtitles, credits, title text, logo, or watermark"},
            ],
        },
    ],
}


# ── Pure utility helpers ───────────────────────────────────────────────────────


def save_json(path: Path, data: Any) -> None:
    """Atomic JSON write with brief Windows PermissionError (WinError 5) retries."""
    delay = 0.05
    for attempt in range(4):
        try:
            _save_json_raw(path, data)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(delay)
            delay *= 2.0


_QUERY_REDACT_RE = re.compile(r"([?&](?:key|api_key)=)[^&\s\"']+", re.IGNORECASE)
_HEADER_REDACT_RE = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)


def scrub_error_text(text: str, redact_value: str | None) -> str:
    """Scrub a configured credential and common query/header tokens from error strings before saving/printing."""
    out = text
    if redact_value and len(redact_value) >= 4:
        out = out.replace(redact_value, "[redacted]")
    out = _QUERY_REDACT_RE.sub(r"\1[redacted]", out)
    out = _HEADER_REDACT_RE.sub(r"\1[redacted]", out)
    return out


def slugify(text: str, max_len: int = 140) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", text.strip()).strip("-")
    return s[:max_len] or "run"


def stable_hash(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def aspect_bucket(width: int | None, height: int | None) -> str:
    """Group images into three coarse aspect buckets for aspect-matched contact sheets."""
    if not width or not height or width <= 0 or height <= 0:
        return "square"
    ratio = width / height
    if ratio < 0.85:
        return "portrait"
    if ratio > 1.18:
        return "landscape"
    return "square"


def grid_cell_labels(cols: int, rows: int) -> list[str]:
    """Column-letter + 1-based row labels in reading order:
    4x1 (cols=1, rows=4) -> A1..A4; 2x2 -> A1, B1, A2, B2; 3x3 -> A1..C3."""
    return [f"{chr(65 + c)}{r + 1}" for r in range(rows) for c in range(cols)]


def arm_geometry(arm: str, multi_n: int = 4) -> tuple[int, int, int]:
    """Return `(batch_size, cols, rows)` for an experimental arm."""
    if arm == "1x1":
        return 1, 1, 1
    if arm == "multi_part":
        return max(2, multi_n), 1, max(2, multi_n)
    if arm == "sheet_2x2":
        return 4, 2, 2
    if arm == "sheet_3x3":
        return 9, 3, 3
    raise ValueError(f"Unknown arm: {arm!r}")


def pack_batches(
    items: list[dict],
    batch_size: int,
    *,
    group_by_aspect: bool = True,
) -> list[list[dict]]:
    """Pack items into batches of at most `batch_size`. When `group_by_aspect` is True
    (contact sheets), items are bucketed by aspect ratio first so cells inside each sheet
    share a tight aspect ratio and waste minimal pixels."""
    if batch_size <= 1:
        return [[it] for it in items]
    if not group_by_aspect:
        return [items[i:i + batch_size] for i in range(0, len(items), batch_size)]
    buckets: dict[str, list[dict]] = {"landscape": [], "square": [], "portrait": []}
    for it in items:
        b = it.get("aspect_bucket") or aspect_bucket(it.get("width"), it.get("height"))
        buckets.setdefault(b, []).append(it)
    out: list[list[dict]] = []
    for b in ("landscape", "square", "portrait"):
        grp = buckets.get(b, [])
        for i in range(0, len(grp), batch_size):
            out.append(grp[i:i + batch_size])
    return out


# ── Two-point vision_probe classifier ──────────────────────────────────────────


@dataclass(frozen=True)
class VisionRegime:
    regime: str          # "low_ceiling" | "flat_cost" | "area_scaled"
    recommended: str     # "1x1" | "multi_part" | "contact_sheet"
    tok_512: int
    tok_hi: int
    px_hi: int
    ratio: float
    reason: str


def classify_vision_regime(tok_512: int, tok_hi: int, px_hi: int) -> VisionRegime:
    """Classify a model's vision encoder from a two-point probe (`512 px` and `px_hi > 512`)
    into its default batching mode for M13 Phase 3/4/5."""
    ratio = round(tok_hi / max(tok_512, 1), 3)
    if tok_512 < MIN_MEASURED_IMAGE_TOKENS or tok_hi < MIN_MEASURED_IMAGE_TOKENS:
        return VisionRegime(
            regime="unmeasured",
            recommended="1x1",
            tok_512=tok_512,
            tok_hi=tok_hi,
            px_hi=px_hi,
            ratio=ratio,
            reason=(
                f"Measured pixel tokens below floor ({tok_512}, {tok_hi} < {MIN_MEASURED_IMAGE_TOKENS}); "
                "server likely omitted image tokens from usage — default safely to 1x1."
            ),
        )
    if tok_hi <= LOW_CEILING_MAX_TOKENS:
        return VisionRegime(
            regime="low_ceiling",
            recommended="1x1",
            tok_512=tok_512,
            tok_hi=tok_hi,
            px_hi=px_hi,
            ratio=ratio,
            reason=(
                f"Low vision-token ceiling ({tok_hi} tok at {px_hi} px <= {LOW_CEILING_MAX_TOKENS}); "
                "contact sheets crush cell detail — prefer 1x1 (or N×1 if accuracy holds)."
            ),
        )
    if px_hi <= 512:
        return VisionRegime(
            regime="single_point",
            recommended="1x1",
            tok_512=tok_512,
            tok_hi=tok_hi,
            px_hi=px_hi,
            ratio=ratio,
            reason=(
                f"Second probe point ({px_hi} px) is not above 512 px; "
                "cannot distinguish flat-cost from area-scaled — default safely to 1x1."
            ),
        )
    if ratio <= FLAT_COST_RATIO_MAX:
        return VisionRegime(
            regime="flat_cost",
            recommended="contact_sheet",
            tok_512=tok_512,
            tok_hi=tok_hi,
            px_hi=px_hi,
            ratio=ratio,
            reason=(
                f"Flat per-image token cost ({tok_512} -> {tok_hi} tok, ratio {ratio:.2f} <= "
                f"{FLAT_COST_RATIO_MAX:.2f}); contact sheets save ~4x–9x image tokens."
            ),
        )
    return VisionRegime(
        regime="area_scaled",
        recommended="multi_part",
        tok_512=tok_512,
        tok_hi=tok_hi,
        px_hi=px_hi,
        ratio=ratio,
        reason=(
            f"Area-scaled vision encoder ({tok_512} -> {tok_hi} tok, ratio {ratio:.2f} > "
            f"{FLAT_COST_RATIO_MAX:.2f}); N×1 multi-part at 384–512 px matches 2×2 token "
            "cost with zero grid-indexing error."
        ),
    )


# ── Aspect-matched contact sheet builder (pure Pillow) ─────────────────────────


def _load_header_font(px_size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in (
        "DejaVuSans-Bold.ttf",
        "arialbd.ttf",
        "Arial Bold.ttf",
        "LiberationSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, px_size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=px_size)
    except TypeError:
        return ImageFont.load_default()


def build_contact_sheet(
    paths: list[str],
    cols: int,
    rows: int,
    *,
    sheet_px: int = 1024,
    header_h: int | None = None,
    gap: int = 4,
    jpeg_quality: int = 90,
    save_path: Path | None = None,
) -> tuple[str, list[str], dict[str, Any]]:
    """Render an aspect-matched `cols x rows` contact sheet with dedicated dark header strips
    strictly *above* each cell's image pixels (never occluding the image).

    Returns `(jpeg_data_url, active_labels, layout_meta)`. `active_labels` matches the order
    of `paths` (`len(active_labels) == len(paths) <= cols * rows`).
    """
    if not paths:
        raise ValueError("build_contact_sheet requires at least one image path")
    if len(paths) > cols * rows:
        raise ValueError(f"Too many images ({len(paths)}) for {cols}x{rows} sheet")

    all_labels = grid_cell_labels(cols, rows)
    active_labels = all_labels[:len(paths)]

    loaded: list[Image.Image] = []
    try:
        for p in paths:
            loaded.append(open_rgb(p))

        ratios = [im.width / max(im.height, 1) for im in loaded]
        target_ar = float(statistics.median(ratios))
        target_ar = min(max(target_ar, 0.4), 2.5)

        hdr = header_h if header_h is not None else max(24, min(36, round(sheet_px * 0.03)))
        # Solve cell_w and cell_h so total width and total height both fit within `sheet_px`
        # while cell_w / cell_h ~= target_ar.
        max_w_per_cell = (sheet_px - gap * (cols + 1)) / cols
        max_h_per_cell = (sheet_px - gap * (rows + 1)) / rows - hdr
        max_h_per_cell = max(32.0, max_h_per_cell)

        cell_w = max_w_per_cell
        cell_h = cell_w / target_ar
        if cell_h > max_h_per_cell:
            cell_h = max_h_per_cell
            cell_w = cell_h * target_ar

        cell_w_i = max(32, int(round(cell_w)))
        cell_h_i = max(32, int(round(cell_h)))

        sheet_w = cols * cell_w_i + gap * (cols + 1)
        sheet_h = rows * (cell_h_i + hdr) + gap * (rows + 1)

        canvas = Image.new("RGB", (sheet_w, sheet_h), (16, 16, 20))
        try:
            draw = ImageDraw.Draw(canvas)
            font = _load_header_font(max(14, int(hdr * 0.68)))

            cell_boxes: dict[str, dict[str, int]] = {}
            for idx, (im, label) in enumerate(zip(loaded, active_labels)):
                r = idx // cols
                c = idx % cols
                x0 = gap + c * (cell_w_i + gap)
                y0 = gap + r * (cell_h_i + hdr + gap)

                # Dedicated header bar strictly outside the image area: [y0, y0 + hdr).
                draw.rectangle((x0, y0, x0 + cell_w_i - 1, y0 + hdr - 1), fill=(24, 24, 30))
                draw.text((x0 + 8, y0 + max(2, (hdr - int(hdr * 0.72)) // 2)), label, fill=(255, 255, 255), font=font)

                # Image area strictly below header bar: [y0 + hdr, y0 + hdr + cell_h_i).
                img_y0 = y0 + hdr
                fitted = ImageOps.contain(im, (cell_w_i, cell_h_i), method=Image.Resampling.LANCZOS)
                try:
                    off_x = x0 + (cell_w_i - fitted.width) // 2
                    off_y = img_y0 + (cell_h_i - fitted.height) // 2
                    canvas.paste(fitted, (off_x, off_y))
                    cell_boxes[label] = {
                        "header_y0": y0,
                        "header_y1": img_y0,
                        "img_x0": off_x,
                        "img_y0": off_y,
                        "img_x1": off_x + fitted.width,
                        "img_y1": off_y + fitted.height,
                    }
                finally:
                    fitted.close()

            buf = io.BytesIO()
            canvas.save(buf, format="JPEG", quality=jpeg_quality)
            if save_path is not None:
                save_path.parent.mkdir(parents=True, exist_ok=True)
                save_path.write_bytes(buf.getvalue())
        finally:
            canvas.close()
        data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        meta = {
            "sheet_w": sheet_w,
            "sheet_h": sheet_h,
            "cell_w": cell_w_i,
            "cell_h": cell_h_i,
            "header_h": hdr,
            "target_ar": round(target_ar, 3),
            "labels": active_labels,
            "cell_boxes": cell_boxes,
        }
        return data_url, active_labels, meta
    finally:
        for im in loaded:
            im.close()


# ── Prompt & strict JSON Schema builders ───────────────────────────────────────


def _axis_allowed(rubric: dict) -> dict[str, tuple[str, list[str]]]:
    return {
        ax["key"]: (ax["kind"], [v["key"] for v in ax["values"]])
        for ax in rubric["axes"]
    }


def _rubric_text(rubric: dict, *, include_uncertain: bool = False) -> str:
    lines = ["Classify using ONLY these exact keys and allowed values:"]
    for ax in rubric["axes"]:
        kind_note = "choose exactly ONE value" if ax["kind"] == "single" else "JSON list of 0 or more values"
        vals = "; ".join(f'"{v["key"]}" ({v["desc"]})' for v in ax["values"])
        lines.append(f'- "{ax["key"]}" ({kind_note}): {vals}')
    if include_uncertain:
        lines.append(
            '- "uncertain" (boolean): true if any axis is genuinely hard to tell due to small detail, '
            "occlusion, or ambiguity; otherwise false."
        )
    return "\n".join(lines)


def build_prompt(
    rubric: dict,
    cell_keys: list[str] | None,
    *,
    task: str = "attributes",
    include_uncertain: bool = False,
    arm: str = "1x1",
) -> tuple[str, str]:
    """Return `(system_prompt, user_prompt)` for either `attributes` or `visual_audit`."""
    system = (
        "You are a precise visual dataset classifier. Return ONLY a single valid JSON object "
        "with no commentary before or after it. Use exact allowed value strings."
    )
    if task == "visual_audit":
        goal = rubric.get("audit_goal") or DEFAULT_RUBRIC["audit_goal"]
        item_spec = (
            f"Dataset goal: {goal}\n"
            'For each image, return {"verdict": "keep" | "drop" | "flag_retag", "reason": "<under 12 words>"}.\n'
            '- "keep": clean, sharp, on-goal image suitable for training.\n'
            '- "drop": unusable outlier (heavy blur, severe artifact, large watermark/text card, blank/corrupted, or clearly off-goal).\n'
            '- "flag_retag": usable image but visually tricky or borderline.'
        )
    else:
        item_spec = _rubric_text(rubric, include_uncertain=include_uncertain)

    if cell_keys is None:
        user = f"Classify this image.\n\n{item_spec}\n\nReturn one flat JSON object."
    else:
        keys_str = ", ".join(f'"{k}"' for k in cell_keys)
        if arm.startswith("sheet_"):
            layout_note = (
                "This contact sheet shows multiple images arranged in a grid. "
                "Each image has its cell ID printed in the dark header strip directly ABOVE it "
                f"({keys_str}). Judge each cell independently based ONLY on its own image pixels."
            )
        else:
            layout_note = (
                f"You are given {len(cell_keys)} separate images labeled {keys_str} above. "
                "Judge each image independently."
            )
        example_inner = '{"verdict": "keep", "reason": "..."}' if task == "visual_audit" else "{...}"
        user = (
            f"{layout_note}\n\n{item_spec}\n\n"
            f"Return ONE JSON object keyed by the exact IDs ({keys_str}), e.g. "
            f'{{"{cell_keys[0]}": {example_inner}, ...}}. '
            "Never return a JSON array. Include every listed ID exactly once."
        )
    return system, user


def build_json_schema(
    rubric: dict,
    cell_keys: list[str] | None,
    *,
    task: str = "attributes",
    include_uncertain: bool = False,
) -> dict[str, Any]:
    """Plain OpenAI-compatible `response_format` JSON Schema (no `anyOf`, no `null`)."""
    if task == "visual_audit":
        item_schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": list(AUDIT_VERDICTS)},
                "reason": {"type": "string"},
            },
            "required": ["verdict", "reason"],
            "additionalProperties": False,
        }
    else:
        props: dict[str, Any] = {}
        req: list[str] = []
        for ax in rubric["axes"]:
            allowed = [v["key"] for v in ax["values"]]
            if ax["kind"] == "single":
                props[ax["key"]] = {"type": "string", "enum": allowed}
            else:
                props[ax["key"]] = {
                    "type": "array",
                    "items": {"type": "string", "enum": allowed},
                }
            req.append(ax["key"])
        if include_uncertain:
            props["uncertain"] = {"type": "boolean"}
            req.append("uncertain")
        item_schema = {
            "type": "object",
            "properties": props,
            "required": req,
            "additionalProperties": False,
        }

    if cell_keys is None:
        root_schema = item_schema
        name = f"crucible_{task}_single"
    else:
        root_schema = {
            "type": "object",
            "properties": {k: item_schema for k in cell_keys},
            "required": list(cell_keys),
            "additionalProperties": False,
        }
        name = f"crucible_{task}_batch"

    return {
        "type": "json_schema",
        "json_schema": {
            "name": name,
            "strict": True,
            "schema": root_schema,
        },
    }


def build_messages(
    urls: list[str],
    cell_keys: list[str] | None,
    system_prompt: str,
    user_prompt: str,
    *,
    arm: str,
) -> list[dict]:
    """Assemble OpenAI chat messages matching Crucible's image-before-text convention."""
    if arm == "multi_part":
        assert cell_keys is not None and len(urls) == len(cell_keys)
        parts: list[dict] = []
        for key, url in zip(cell_keys, urls):
            parts.append({"type": "text", "text": f"Image {key}:"})
            parts.append(image_part(url))
        parts.append({"type": "text", "text": user_prompt})
    else:
        assert len(urls) == 1
        parts = [image_part(urls[0]), {"type": "text", "text": user_prompt}]
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": parts},
    ]


# ── Strict keyed-JSON parser & thinking detector ───────────────────────────────


def detect_thought(raw_content: str | None, reasoning_content: str | None) -> bool:
    """Whether the model emitted non-empty reasoning before its answer."""
    if reasoning_content and reasoning_content.strip():
        return True
    text = raw_content or ""
    close_idx = text.rfind("</think>")
    if close_idx != -1:
        open_idx = text.find("<think>")
        inner = text[open_idx + len("<think>"):close_idx] if (open_idx != -1 and open_idx < close_idx) else text[:close_idx]
        if inner.strip():
            return True
    elif "<think>" in text:
        return True
    cut = _marker_cut(text)
    if cut is not None and cut[1]:
        return True
    return False


_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def extract_json_object(raw_content: str) -> tuple[dict | None, str | None]:
    """Extract a top-level JSON object past any thinking text or markdown fences.
    Returns `(obj, error_code)` where `error_code` is None on success."""
    after = answer_after_thinking(raw_content or "")
    if after is None:
        return None, "unclosed_thinking"
    text = after.strip()
    if not text:
        return None, "empty"

    candidates = [text]
    for m in _FENCE_RE.finditer(text):
        inner = m.group(1).strip()
        if inner:
            candidates.insert(0, inner)

    for cand in candidates:
        try:
            parsed = json.loads(cand)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, list):
            return None, "positional_array"
        if isinstance(parsed, dict):
            return parsed, None

    # Reject top-level positional arrays even when followed by trailing prose.
    decoder = json.JSONDecoder()
    stripped = text.lstrip()
    if stripped.startswith("["):
        try:
            parsed_arr, _ = decoder.raw_decode(stripped)
            if isinstance(parsed_arr, list):
                return None, "positional_array"
        except (ValueError, RecursionError):
            return None, "positional_array"

    # Last chance: scan `{` offsets using JSONDecoder.raw_decode so preamble `{...}` prose
    # or trailing text cannot break extraction.
    pos = 0
    while True:
        idx = text.find("{", pos)
        if idx == -1:
            break
        try:
            parsed, _ = decoder.raw_decode(text, idx)
            if isinstance(parsed, dict):
                return parsed, None
        except (ValueError, RecursionError):
            pass
        pos = idx + 1
    return None, "invalid_json"


def _validate_item(
    raw_item: Any,
    rubric: dict,
    *,
    task: str,
    include_uncertain: bool,
) -> tuple[dict | None, list[str], list[str]]:
    """Validate one cell's dict against `rubric` or `visual_audit`.
    Returns `(clean_item_or_None, errors, oov_fields)`."""
    if not isinstance(raw_item, dict):
        return None, ["not_an_object"], []
    errors: list[str] = []
    oov: list[str] = []
    clean: dict[str, Any] = {}

    if task == "visual_audit":
        v = raw_item.get("verdict")
        if isinstance(v, str) and v.strip().lower() in AUDIT_VERDICTS:
            clean["verdict"] = v.strip().lower()
        else:
            errors.append("oov:verdict")
            oov.append("verdict")
        reason = raw_item.get("reason")
        clean["reason"] = str(reason).strip()[:160] if reason is not None else ""
        return (clean if not errors else None), errors, oov

    allowed_map = _axis_allowed(rubric)
    for ax_key, (kind, allowed) in allowed_map.items():
        canon = {a.lower(): a for a in allowed}
        if ax_key not in raw_item:
            errors.append(f"missing:{ax_key}")
            continue
        val = raw_item[ax_key]
        if kind == "single":
            norm_k = val.strip().lower() if isinstance(val, str) else None
            if norm_k is not None and norm_k in canon:
                clean[ax_key] = canon[norm_k]
            else:
                errors.append(f"oov:{ax_key}")
                oov.append(ax_key)
        else:
            if not isinstance(val, list):
                errors.append(f"type:{ax_key}")
                oov.append(ax_key)
                continue
            picked: list[str] = []
            bad = False
            for elem in val:
                norm_k = elem.strip().lower() if isinstance(elem, str) else None
                if norm_k is not None and norm_k in canon:
                    cval = canon[norm_k]
                    if cval not in picked:
                        picked.append(cval)
                else:
                    bad = True
            if bad:
                errors.append(f"oov:{ax_key}")
                oov.append(ax_key)
            else:
                clean[ax_key] = sorted(picked)

    if include_uncertain:
        u = raw_item.get("uncertain")
        if u is None:
            clean["uncertain"] = False
        elif isinstance(u, bool):
            clean["uncertain"] = u
        else:
            errors.append("type:uncertain")
            oov.append("uncertain")

    return (clean if not errors else None), errors, oov


def parse_structured_response(
    raw_content: str,
    rubric: dict,
    cell_keys: list[str] | None,
    *,
    task: str = "attributes",
    include_uncertain: bool = False,
) -> dict[str, Any]:
    """Parse and strictly validate a 1x1 or keyed batch response."""
    obj, err = extract_json_object(raw_content)
    if obj is None:
        return {
            "valid": False,
            "error": err,
            "missing_keys": list(cell_keys or []),
            "extra_keys": [],
            "oov_fields": [],
            "cells": {},
            "cell_errors": {k: [err or "parse_error"] for k in (cell_keys or ["_single"])},
        }

    if cell_keys is None:
        clean, errs, oov = _validate_item(obj, rubric, task=task, include_uncertain=include_uncertain)
        return {
            "valid": clean is not None,
            "error": errs[0] if errs else None,
            "missing_keys": [],
            "extra_keys": [],
            "oov_fields": oov,
            "cells": {"_single": clean} if clean is not None else {},
            "cell_errors": {"_single": errs} if errs else {},
        }

    # Case-insensitive key lookup (A1 == a1), preserving caller's `cell_keys` spelling.
    upper_map = {str(k).strip().upper(): v for k, v in obj.items()}
    expected_by_upper = {k.upper(): k for k in cell_keys}
    missing = [orig for up, orig in expected_by_upper.items() if up not in upper_map]
    extra = [k for k in upper_map if k not in expected_by_upper]

    cells: dict[str, dict] = {}
    cell_errors: dict[str, list[str]] = {}
    all_oov: list[str] = []
    for up, orig in expected_by_upper.items():
        if up not in upper_map:
            cell_errors[orig] = ["missing_cell"]
            continue
        clean, errs, oov = _validate_item(upper_map[up], rubric, task=task, include_uncertain=include_uncertain)
        all_oov.extend(oov)
        if clean is not None:
            cells[orig] = clean
        else:
            cell_errors[orig] = errs

    valid = (not missing) and (not cell_errors)
    return {
        "valid": valid,
        "error": None if valid else ("missing_cells" if missing else "cell_validation_failed"),
        "missing_keys": missing,
        "extra_keys": extra,
        "oov_fields": all_oov,
        "cells": cells,
        "cell_errors": cell_errors,
    }


# ── Stratified sampling & stress builders ──────────────────────────────────────


def _decode_clip_vec(blob: bytes | None) -> np.ndarray | None:
    if not blob:
        return None
    if len(blob) % 2 == 0 and len(blob) == 1536:
        v = np.frombuffer(blob, dtype=np.float16).astype(np.float32)
    elif len(blob) % 4 == 0 and len(blob) >= 512:
        v = np.frombuffer(blob, dtype=np.float32).copy()
    else:
        return None
    norm = float(np.linalg.norm(v))
    return v / norm if norm > 1e-8 else None


def _farthest_point_order(vecs: np.ndarray, count: int, seed: int) -> list[int]:
    """Deterministic greedy farthest-point sampling on L2-normalized rows of `vecs`."""
    n = len(vecs)
    if n == 0 or count <= 0:
        return []
    count = min(count, n)
    rng = random.Random(seed)
    first = rng.randrange(n)
    picked = [first]
    max_sim = vecs @ vecs[first]
    max_sim[first] = 2.0
    for _ in range(1, count):
        nxt = int(np.argmin(max_sim))
        picked.append(nxt)
        sim = vecs @ vecs[nxt]
        max_sim = np.maximum(max_sim, sim)
        max_sim[nxt] = 2.0
    return picked


def _is_outlier_candidate(row: dict) -> bool:
    flags = row.get("quality_flags") or {}
    if any(bool(v) for v in flags.values()):
        return True
    blur = row.get("blur_score")
    aes = row.get("aesthetic_score")
    return (blur is not None and blur < 25.0) or (aes is not None and aes < 4.5)


def sample_stratified(
    rows: list[dict],
    *,
    n_smoke: int = 30,
    n_full: int = 250,
    smoke_outliers: int = 8,
    seed: int = 7,
) -> tuple[list[str], list[str], list[str]]:
    """Select nested deterministic subsets: `smoke_ids` (len <= n_smoke) strictly inside
    `full_ids` (len <= n_full), plus `planted_outlier_ids` outside `smoke_ids` for the
    50-image visual-audit arm.

    Uses CLIP farthest-point diversity when vectors are present, falling back to seeded
    shuffle across aspect buckets and source videos.
    """
    ordered = sorted(rows, key=lambda r: r["id"])
    if not ordered:
        return [], [], []

    n_full = min(n_full, len(ordered))
    n_smoke = min(n_smoke, n_full)

    # Separate outlier candidates (quality flags / lowest blur / lowest aesthetic) so smoke30
    # carries real visual_audit drop signal without requiring separate human-labeled images.
    outlier_pool = [r for r in ordered if _is_outlier_candidate(r)]
    outlier_pool.sort(key=lambda r: (
        0 if any((r.get("quality_flags") or {}).values()) else 1,
        r.get("blur_score") if r.get("blur_score") is not None else 9999.0,
        r.get("aesthetic_score") if r.get("aesthetic_score") is not None else 99.0,
        r["id"],
    ))
    rng = random.Random(seed)

    # Pick diverse `smoke_outliers` from the worst-half outlier candidates.
    n_smoke_out = min(smoke_outliers, len(outlier_pool), n_smoke // 3)
    smoke_out_ids = [r["id"] for r in outlier_pool[:n_smoke_out]]
    smoke_out_set = set(smoke_out_ids)

    # Pick remaining smoke images + remaining full images via CLIP farthest-point sampling.
    rest = [r for r in ordered if r["id"] not in smoke_out_set]
    vecs_list = [_decode_clip_vec(r.get("clip_embedding")) for r in rest]
    shapes = {v.shape for v in vecs_list if v is not None}
    if rest and all(v is not None for v in vecs_list) and len(shapes) == 1:
        mat = np.stack([v for v in vecs_list if v is not None], axis=0)
        order_idx = _farthest_point_order(mat, n_full - len(smoke_out_ids), seed=seed)
        diverse_rest = [rest[i]["id"] for i in order_idx]
    else:
        # Fallback: round-robin across (aspect_bucket, source_video_id) groups.
        groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for r in rest:
            b = aspect_bucket(r.get("width"), r.get("height"))
            groups[(b, str(r.get("source_video_id") or ""))].append(r["id"])
        keys = sorted(groups)
        for k in keys:
            rng.shuffle(groups[k])
        diverse_rest = []
        while len(diverse_rest) < n_full - len(smoke_out_ids):
            progressed = False
            for k in keys:
                if groups[k]:
                    diverse_rest.append(groups[k].pop())
                    progressed = True
                    if len(diverse_rest) >= n_full - len(smoke_out_ids):
                        break
            if not progressed:
                break

    smoke_clean_needed = n_smoke - len(smoke_out_ids)
    smoke_ids = smoke_out_ids + diverse_rest[:smoke_clean_needed]
    rng_smoke = random.Random(seed + 101)
    rng_smoke.shuffle(smoke_ids)

    full_ids = list(dict.fromkeys(smoke_ids + diverse_rest))[:n_full]

    # Additional objective outlier candidates outside smoke30 for the ~50-image visual_audit arm.
    smoke_set = set(smoke_ids)
    planted_outliers = [r["id"] for r in outlier_pool if r["id"] not in smoke_set][:20]
    return smoke_ids, full_ids, planted_outliers


def build_permutation_batches(
    image_ids: list[str],
    batch_size: int,
    count: int,
    *,
    seed: int = 11,
) -> list[dict[str, Any]]:
    """Build `count` deterministic batches, each paired with a deranged second ordering
    (`order_b[i] != order_a[i]` for every slot) to measure cell-position sensitivity."""
    if len(image_ids) < batch_size or batch_size < 2:
        return []
    rng = random.Random(seed)
    pool = list(image_ids)
    rng.shuffle(pool)
    pairs: list[dict[str, Any]] = []
    idx = 0
    for b_no in range(count):
        if idx + batch_size > len(pool):
            rng.shuffle(pool)
            idx = 0
        order_a = pool[idx:idx + batch_size]
        idx += batch_size
        # Guaranteed derangement: cyclic shift by 1..batch_size-1.
        shift = 1 + (b_no % (batch_size - 1))
        order_b = order_a[shift:] + order_a[:shift]
        pairs.append({"pair_id": f"perm_{batch_size}_{b_no:02d}", "order_a": order_a, "order_b": order_b})
    return pairs


def build_contagion_batches(
    truth_by_id: dict[str, dict],
    axis_key: str,
    batch_size: int,
    count: int = 20,
    *,
    seed: int = 13,
) -> list[dict[str, Any]]:
    """Build majority-contagion sheets: `(batch_size - 1)` images of majority class M plus
    1 minority image of class m != M, cycling the minority slot across all positions."""
    if batch_size < 2:
        return []
    by_class: dict[str, list[str]] = defaultdict(list)
    for img_id, labels in sorted(truth_by_id.items()):
        v = labels.get(axis_key)
        if isinstance(v, str) and v:
            by_class[v].append(img_id)
    major_classes = [c for c, ids in by_class.items() if len(ids) >= batch_size - 1]
    if not major_classes or len(by_class) < 2:
        return []

    rng = random.Random(seed)
    for ids in by_class.values():
        rng.shuffle(ids)

    sheets: list[dict[str, Any]] = []
    minor_pool: list[tuple[str, str]] = [
        (c, img_id) for c, ids in sorted(by_class.items()) for img_id in ids
    ]
    rng.shuffle(minor_pool)

    for i in range(count):
        if not minor_pool:
            break
        m_class, m_id = minor_pool[i % len(minor_pool)]
        candidates_M = [c for c in major_classes if c != m_class]
        if not candidates_M:
            continue
        M_class = candidates_M[i % len(candidates_M)]
        M_ids = [x for x in by_class[M_class] if x != m_id]
        if len(M_ids) < batch_size - 1:
            continue
        chosen_M = rng.sample(M_ids, batch_size - 1)
        slot = i % batch_size
        order = list(chosen_M)
        order.insert(slot, m_id)
        sheets.append({
            "sheet_id": f"contagion_{batch_size}_{i:02d}",
            "axis": axis_key,
            "majority_class": M_class,
            "minority_class": m_class,
            "minority_id": m_id,
            "minority_slot": slot,
            "image_ids": order,
        })
    return sheets


# ── Consensus silver truth & metrics ───────────────────────────────────────────


def wilson_ci(k: int, n: int, z: float = 1.959964) -> tuple[float, float] | None:
    """95% Wilson score confidence interval `(lo, hi)` for `k` successes in `n` trials."""
    if n <= 0:
        return None
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4 * n)) / n)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def single_axis_metrics(pairs: list[tuple[str, str]], allowed: list[str]) -> dict[str, Any]:
    """Accuracy, macro-F1, and per-class precision/recall/F1 over `(truth, pred)` pairs."""
    n = len(pairs)
    if n == 0:
        return {"n": 0, "accuracy": None, "macro_f1": None, "per_class": {}, "rare_recall": None}
    correct = sum(1 for t, p in pairs if t == p)
    truth_counts = Counter(t for t, _ in pairs)
    pred_counts = Counter(p for _, p in pairs)
    tp_counts = Counter(t for t, p in pairs if t == p)

    per_class: dict[str, dict[str, Any]] = {}
    f1s: list[float] = []
    rare_recalls: list[float] = []
    for cls in allowed:
        sup = truth_counts[cls]
        pr_n = pred_counts[cls]
        tp = tp_counts[cls]
        if sup == 0 and pr_n == 0:
            continue
        prec = tp / pr_n if pr_n else 0.0
        rec = tp / sup if sup else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        per_class[cls] = {"support": sup, "pred": pr_n, "tp": tp, "precision": prec, "recall": rec, "f1": f1}
        if sup > 0:
            f1s.append(f1)
            if sup >= 3 and (sup / n) <= 0.18:
                rare_recalls.append(rec)

    return {
        "n": n,
        "correct": correct,
        "accuracy": correct / n,
        "accuracy_ci": wilson_ci(correct, n),
        "macro_f1": statistics.mean(f1s) if f1s else None,
        "rare_recall": statistics.mean(rare_recalls) if rare_recalls else None,
        "per_class": per_class,
    }


def multi_axis_metrics(pairs: list[tuple[list[str], list[str]]]) -> dict[str, Any]:
    """Exact-set match, micro-F1, and mean Jaccard for a `multi` enum axis."""
    n = len(pairs)
    if n == 0:
        return {"n": 0, "exact": None, "micro_f1": None, "jaccard": None}
    exact = 0
    tp = fp = fn = 0
    jaccards: list[float] = []
    for t_list, p_list in pairs:
        ts, ps = set(t_list), set(p_list)
        if ts == ps:
            exact += 1
        inter = len(ts & ps)
        union = len(ts | ps)
        tp += inter
        fp += len(ps - ts)
        fn += len(ts - ps)
        jaccards.append(1.0 if union == 0 else inter / union)
    denom = 2 * tp + fp + fn
    micro_f1 = (2 * tp / denom) if denom > 0 else 1.0
    return {
        "n": n,
        "exact": exact / n,
        "micro_f1": micro_f1,
        "jaccard": statistics.mean(jaccards),
    }


def flatten_run_predictions(run_data: dict) -> dict[str, dict]:
    """Return `{image_id: parsed_item}` for all valid cells in a run file."""
    out: dict[str, dict] = {}
    for entry in run_data.get("batches", {}).values():
        if entry.get("kind", "main") != "main":
            continue
        parsed = entry.get("parsed") or {}
        cells = parsed.get("cells") or {}
        id_map = entry.get("cell_to_id") or {}
        for cell_key, img_id in id_map.items():
            if cell_key in cells and cells[cell_key] is not None:
                out[img_id] = cells[cell_key]
    return out


def score_predictions(
    preds: dict[str, dict],
    truth: dict[str, dict],
    rubric: dict,
    *,
    only_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Score attribute predictions against a truth map (human gold, silver consensus, or 1x1 baseline)."""
    per_axis: dict[str, dict] = {}
    f1_scores: list[float] = []
    rare_recalls: list[float] = []

    ids = sorted(set(preds) & set(truth))
    if only_ids is not None:
        ids = [i for i in ids if i in only_ids]

    for ax in rubric["axes"]:
        key = ax["key"]
        allowed = [v["key"] for v in ax["values"]]
        if ax["kind"] == "single":
            pairs = [
                (truth[i][key], preds[i][key])
                for i in ids
                if isinstance(truth[i].get(key), str) and isinstance(preds[i].get(key), str)
            ]
            m = single_axis_metrics(pairs, allowed)
            per_axis[key] = m
            if m["macro_f1"] is not None:
                f1_scores.append(m["macro_f1"])
            if m["rare_recall"] is not None:
                rare_recalls.append(m["rare_recall"])
        else:
            pairs_m = [
                (truth[i][key], preds[i][key])
                for i in ids
                if isinstance(truth[i].get(key), list) and isinstance(preds[i].get(key), list)
            ]
            m = multi_axis_metrics(pairs_m)
            per_axis[key] = m
            if m["micro_f1"] is not None:
                f1_scores.append(m["micro_f1"])

    return {
        "n_scored": len(ids),
        "overall_f1": statistics.mean(f1_scores) if f1_scores else None,
        "rare_recall": statistics.mean(rare_recalls) if rare_recalls else None,
        "per_axis": per_axis,
    }


def build_consensus(
    run_a: dict,
    run_b: dict,
    rubric: dict,
    gold_truth: dict[str, dict] | None = None,
) -> dict[str, Any]:
    """Build per-image, per-axis silver truth wherever two 1x1 reference runs agree,
    and calibrate its accuracy against `gold_truth` (the 30 human-labeled images)."""
    pa = flatten_run_predictions(run_a)
    pb = flatten_run_predictions(run_b)
    common = sorted(set(pa) & set(pb))

    silver: dict[str, dict] = {}
    agree_counts: dict[str, int] = Counter()
    total_counts: dict[str, int] = Counter()

    for img_id in common:
        row: dict[str, Any] = {}
        for ax in rubric["axes"]:
            k = ax["key"]
            va, vb = pa[img_id].get(k), pb[img_id].get(k)
            if va is None or vb is None:
                continue
            total_counts[k] += 1
            if va == vb:
                agree_counts[k] += 1
                row[k] = va
        if row:
            silver[img_id] = row

    calibration = score_predictions(silver, gold_truth, rubric) if gold_truth else None
    return {
        "source_a": run_a.get("meta", {}).get("slug"),
        "source_b": run_b.get("meta", {}).get("slug"),
        "n_common": len(common),
        "n_silver": len(silver),
        "agreement_rate": {
            k: (agree_counts[k] / total_counts[k] if total_counts[k] else None)
            for k in total_counts
        },
        "calibration_on_gold": calibration,
        "labels": silver,
    }


def compute_permutation_agreement(run_data: dict, rubric: dict) -> dict[str, Any]:
    """Measure exact per-axis agreement across deranged permutation pairs (`kind='perm_a'/'perm_b'`)."""
    by_pair: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: {"a": {}, "b": {}})
    for entry in run_data.get("batches", {}).values():
        kind = entry.get("kind")
        if kind not in ("perm_a", "perm_b"):
            continue
        pair_id = entry.get("pair_id", "")
        side = "a" if kind == "perm_a" else "b"
        cells = (entry.get("parsed") or {}).get("cells") or {}
        for cell_key, img_id in (entry.get("cell_to_id") or {}).items():
            if cell_key in cells and cells[cell_key] is not None:
                by_pair[pair_id][side][img_id] = cells[cell_key]

    total = matches = 0
    per_axis_tot: Counter[str] = Counter()
    per_axis_hit: Counter[str] = Counter()
    for sides in by_pair.values():
        common = set(sides["a"]) & set(sides["b"])
        for img_id in common:
            for ax in rubric["axes"]:
                k = ax["key"]
                va, vb = sides["a"][img_id].get(k), sides["b"][img_id].get(k)
                if va is None or vb is None:
                    continue
                total += 1
                per_axis_tot[k] += 1
                if va == vb:
                    matches += 1
                    per_axis_hit[k] += 1
    return {
        "n_comparisons": total,
        "agreement": (matches / total) if total else None,
        "per_axis": {k: per_axis_hit[k] / per_axis_tot[k] for k in per_axis_tot if per_axis_tot[k]},
    }


def compute_contagion_rate(run_data: dict, baseline_1x1: dict[str, dict] | None = None) -> dict[str, Any]:
    """Measure how often a minority cell in a majority-contagion sheet flips to the majority class."""
    n = flipped_to_majority = wrong_any = 0
    n_base = wrong_with_base = base_wrong = 0
    for entry in run_data.get("batches", {}).values():
        if entry.get("kind") != "contagion":
            continue
        axis = entry.get("axis", "subject_type")
        m_id = entry.get("minority_id")
        m_cls = entry.get("minority_class")
        M_cls = entry.get("majority_class")
        cells = (entry.get("parsed") or {}).get("cells") or {}
        inv = {img_id: ck for ck, img_id in (entry.get("cell_to_id") or {}).items()}
        ck = inv.get(m_id)
        if not ck or ck not in cells or cells[ck] is None:
            continue
        pred = cells[ck].get(axis)
        if pred is None:
            continue
        n += 1
        if pred == M_cls:
            flipped_to_majority += 1
        is_wrong = pred != m_cls
        if is_wrong:
            wrong_any += 1
        if baseline_1x1 and m_id in baseline_1x1:
            bpred = baseline_1x1[m_id].get(axis)
            if bpred is not None:
                n_base += 1
                if is_wrong:
                    wrong_with_base += 1
                if bpred != m_cls:
                    base_wrong += 1
    return {
        "n": n,
        "n_base": n_base,
        "flipped_to_majority_rate": (flipped_to_majority / n) if n else None,
        "error_rate": (wrong_any / n) if n else None,
        "baseline_error_rate": (base_wrong / n_base) if n_base else None,
        "contagion_delta": ((wrong_with_base - base_wrong) / n_base) if n_base else None,
    }


def simulate_cascade(
    batch_preds: dict[str, dict],
    fallback_1x1: dict[str, dict],
    truth: dict[str, dict],
    rubric: dict,
    all_target_ids: list[str],
) -> dict[str, Any]:
    """Simulate a two-tier cascade: any cell missing from `batch_preds` or flagged
    `uncertain=True` falls back to `fallback_1x1` (retaining `bp` when absent from fallback)."""
    target_set = set(all_target_ids)
    merged: dict[str, dict] = {}
    escalated = 0
    for img_id in all_target_ids:
        bp = batch_preds.get(img_id)
        if bp is None or bp.get("uncertain") is True:
            if img_id in fallback_1x1:
                merged[img_id] = fallback_1x1[img_id]
                escalated += 1
            elif bp is not None:
                merged[img_id] = bp
        else:
            merged[img_id] = bp
    base_score = score_predictions(batch_preds, truth, rubric, only_ids=target_set)
    cascade_score = score_predictions(merged, truth, rubric, only_ids=target_set)
    return {
        "n_total": len(all_target_ids),
        "n_escalated": escalated,
        "escalated_frac": escalated / len(all_target_ids) if all_target_ids else 0.0,
        "base_f1": base_score["overall_f1"],
        "cascade_f1": cascade_score["overall_f1"],
    }


def detect_thinking_suppression(prompt_run: dict, structured_run: dict) -> dict[str, Any]:
    """Flag silent thinking suppression when `json_object`/`json_schema` returns HTTP 200
    but drops thinking tokens compared to `prompt` mode on the same model/thinking config."""
    def _stats(rd: dict) -> tuple[float, float | None]:
        entries = list((rd.get("batches") or {}).values())
        if not entries:
            return 0.0, None
        thought_rate = sum(1 for e in entries if e.get("thought_detected")) / len(entries)
        outs = [e["tokens_out"] for e in entries if isinstance(e.get("tokens_out"), int)]
        med_out = float(statistics.median(outs)) if outs else None
        return thought_rate, med_out

    p_tr, p_out = _stats(prompt_run)
    s_tr, s_out = _stats(structured_run)
    suppressed = False
    reason = "ok"
    if p_tr >= 0.50 and s_tr < 0.10:
        suppressed = True
        reason = f"thought_rate dropped {p_tr:.0%} -> {s_tr:.0%}"
    elif p_out and s_out is not None and p_out >= 150 and s_out < p_out * 0.30:
        suppressed = True
        reason = f"median tokens_out collapsed {p_out:.0f} -> {s_out:.0f}"
    return {
        "suppressed": suppressed,
        "reason": reason,
        "prompt_thought_rate": p_tr,
        "structured_thought_rate": s_tr,
        "prompt_med_tokens_out": p_out,
        "structured_med_tokens_out": s_out,
    }


def score_visual_audit(
    preds: dict[str, dict],
    truth_verdicts: dict[str, str],
) -> dict[str, Any]:
    """Score `visual_audit` (`keep` / `drop` / `flag_retag`):
    - outlier recall = fraction of true `drop` images predicted as `drop`
    - false-drop rate = fraction of true `keep` images predicted as `drop`."""
    pos = neg = tp = fp = flag_on_drop = flag_on_keep = 0
    for img_id, truth_v in truth_verdicts.items():
        if truth_v not in ("keep", "drop") or img_id not in preds:
            continue
        pv = preds[img_id].get("verdict")
        if truth_v == "drop":
            pos += 1
            if pv == "drop":
                tp += 1
            elif pv == "flag_retag":
                flag_on_drop += 1
        else:
            neg += 1
            if pv == "drop":
                fp += 1
            elif pv == "flag_retag":
                flag_on_keep += 1
    recall = tp / pos if pos else None
    false_drop = fp / neg if neg else None
    return {
        "true_drop": pos,
        "true_keep": neg,
        "tp_drop": tp,
        "fp_drop": fp,
        "flag_on_drop": flag_on_drop,
        "flag_on_keep": flag_on_keep,
        "outlier_recall": recall,
        "outlier_recall_ci": wilson_ci(tp, pos),
        "false_drop_rate": false_drop,
        "false_drop_ci": wilson_ci(fp, neg),
        "pass": (
            recall is not None and false_drop is not None
            and recall >= AUDIT_RECALL_PASS and false_drop <= AUDIT_FALSE_DROP_MAX
        ),
    }


# ── Provider resolution (read-only) ────────────────────────────────────────────


def resolve_provider(args: argparse.Namespace) -> dict[str, Any]:
    """Resolve `(base_url, api_key, model, max_image_px, name)` from `--from-db` or CLI flags."""
    if getattr(args, "from_db", None):
        db = Path(args.db)
        if not db.exists():
            sys.exit(f"Database not found: {db}")
        con = connect_ro(db)
        try:
            row = con.execute(
                "SELECT name, base_url, api_key, default_model, max_image_px "
                "FROM openai_providers WHERE lower(name) = lower(?)",
                (args.from_db,),
            ).fetchone()
        finally:
            con.close()
        if row is None:
            sys.exit(f"No provider named {args.from_db!r} in {db}.")
        return {
            "name": row[0],
            "base_url": row[1],
            "api_key": row[2] or "",
            "model": args.model or row[3] or "",
            "max_image_px": int(row[4] or 1024),
        }
    if not getattr(args, "base_url", None):
        sys.exit("Pass either --from-db PROVIDER or --base-url URL --model MODEL.")
    api_key = os.environ.get(args.api_key_env, "") if getattr(args, "api_key_env", None) else ""
    return {
        "name": getattr(args, "provider_name", None) or slugify(args.base_url),
        "base_url": args.base_url,
        "api_key": api_key,
        "model": args.model or "",
        "max_image_px": int(getattr(args, "max_image_px", 1024) or 1024),
    }


# ── Live LLM call helper ───────────────────────────────────────────────────────


async def _call_completion(
    client,
    *,
    model: str,
    messages: list[dict],
    max_tokens: int,
    thinking: str,
    response_format: str,
    schema_payload: dict | None,
    drop_thinking_extra: bool = False,
) -> dict[str, Any]:
    """Send one non-streaming OpenAI-compatible chat completion and return rich telemetry."""
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if response_format == "json_object":
        kwargs["response_format"] = {"type": "json_object"}
    elif response_format == "json_schema" and schema_payload is not None:
        kwargs["response_format"] = schema_payload

    extra_body: dict[str, Any] = {}
    if not drop_thinking_extra:
        if thinking == "off":
            extra_body.update(THINKING_OFF)
        elif thinking == "low":
            extra_body["reasoning_effort"] = "low"
    if extra_body:
        kwargs["extra_body"] = extra_body

    t0 = time.perf_counter()
    resp = await client.chat.completions.create(**kwargs)
    wall_s = time.perf_counter() - t0

    choice = resp.choices[0] if resp.choices else None
    msg = choice.message if choice is not None else None
    raw_content = (getattr(msg, "content", None) or "") if msg is not None else ""
    reasoning_content = getattr(msg, "reasoning_content", None) if msg is not None else None
    finish = getattr(choice, "finish_reason", None) if choice is not None else None
    tin, tout = usage_tokens(resp.usage) if getattr(resp, "usage", None) is not None else (None, None)
    tcached = cached_tokens(resp.usage) if getattr(resp, "usage", None) is not None else None
    return {
        "raw_content": raw_content,
        "thought_detected": detect_thought(raw_content, reasoning_content),
        "has_reasoning_field": bool(reasoning_content),
        "finish_reason": finish,
        "tokens_in": tin,
        "tokens_out": tout,
        "tokens_cached": tcached,
        "wall_s": round(wall_s, 3),
    }


def _http_status(exc: BaseException) -> int | None:
    s = getattr(exc, "status_code", None)
    return int(s) if isinstance(s, int) else None


def _is_transient_http(exc: BaseException) -> bool:
    code = _http_status(exc)
    if code in (429, 500, 502, 503, 504):
        return True
    name = type(exc).__name__
    return name in ("RateLimitError", "APIConnectionError", "APITimeoutError", "InternalServerError")


def _is_retryable_record(rec: dict) -> bool:
    if not rec.get("error"):
        return False
    if rec.get("http_status") in (429, 500, 502, 503, 504):
        return True
    err = str(rec.get("error", ""))
    return err.startswith(("RateLimitError", "APIConnectionError", "APITimeoutError", "InternalServerError"))


# ── Subcommand: sample ─────────────────────────────────────────────────────────


def cmd_sample(args: argparse.Namespace) -> None:
    db = Path(args.db)
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    if not db.exists():
        sys.exit(f"Database not found: {db}")

    con = connect_ro(db)
    try:
        ds = con.execute("SELECT id, name FROM datasets WHERE name = ?", (args.dataset,)).fetchone()
        if ds is None:
            sys.exit(f"Dataset {args.dataset!r} not found in {db}.")
        ds_id, ds_name = ds
        raw_rows = con.execute(
            "SELECT id, filename, file_path, width, height, clip_embedding, source_video_id, "
            "quality_flags, blur_score, aesthetic_score "
            "FROM images WHERE dataset_id = ? ORDER BY id",
            (ds_id,),
        ).fetchall()
    finally:
        con.close()

    rows: list[dict] = []
    for r in raw_rows:
        if not r[2]:
            continue
        p = Path(r[2])
        if not p.is_file():
            continue
        qflags = {}
        if r[7]:
            try:
                qflags = json.loads(r[7]) if isinstance(r[7], str) else dict(r[7])
            except Exception:
                qflags = {}
        rows.append({
            "id": r[0],
            "filename": r[1],
            "file_path": str(p),
            "width": r[3],
            "height": r[4],
            "aspect_bucket": aspect_bucket(r[3], r[4]),
            "clip_embedding": r[5],
            "source_video_id": r[6],
            "quality_flags": qflags,
            "blur_score": r[8],
            "aesthetic_score": r[9],
        })

    if not rows:
        sys.exit(f"No readable image files found for dataset {ds_name!r}.")

    smoke_ids, full_ids, planted_outliers = sample_stratified(
        rows,
        n_smoke=args.smoke,
        n_full=args.full,
        smoke_outliers=args.smoke_outliers,
        seed=args.seed,
    )

    by_id = {r["id"]: r for r in rows}
    keep_ids = list(dict.fromkeys(full_ids + planted_outliers))
    images_meta = {}
    for img_id in keep_ids:
        r = by_id[img_id]
        images_meta[img_id] = {
            "id": r["id"],
            "filename": r["filename"],
            "file_path": r["file_path"],
            "width": r["width"],
            "height": r["height"],
            "aspect_bucket": r["aspect_bucket"],
            "source_video_id": r["source_video_id"],
            "quality_flags": r["quality_flags"],
            "blur_score": r["blur_score"],
            "aesthetic_score": r["aesthetic_score"],
        }

    perm_4 = build_permutation_batches(full_ids, batch_size=4, count=12, seed=args.seed + 10)
    perm_9 = build_permutation_batches(full_ids, batch_size=9, count=6, seed=args.seed + 20)

    manifest = {
        "dataset": ds_name,
        "db": str(db),
        "seed": args.seed,
        "n_dataset_total": len(rows),
        "smoke_ids": smoke_ids,
        "full_ids": full_ids,
        "planted_outlier_ids": planted_outliers,
        "perm_batches": {"4": perm_4, "9": perm_9},
        "images": images_meta,
    }
    save_json(work / "manifest.json", manifest)

    rubric_path = work / "rubric.json"
    if not rubric_path.exists():
        save_json(rubric_path, DEFAULT_RUBRIC)

    # Render sample 2x2 and 3x3 contact sheets for visual inspection.
    sheets_dir = work / "sheets"
    smoke_items = [images_meta[i] for i in smoke_ids]
    for arm, cols, rows_n in (("sheet_2x2", 2, 2), ("sheet_3x3", 3, 3)):
        batches = pack_batches(smoke_items, cols * rows_n, group_by_aspect=True)
        if batches:
            paths = [it["file_path"] for it in batches[0]]
            _, labels, meta = build_contact_sheet(
                paths, cols, rows_n, sheet_px=1024,
                save_path=sheets_dir / f"preview_{arm}.jpg",
            )
            print(
                f"Preview {arm}: {meta['sheet_w']}x{meta['sheet_h']} "
                f"(cell {meta['cell_w']}x{meta['cell_h']}, header {meta['header_h']}px, "
                f"labels {','.join(labels)}) -> {sheets_dir / f'preview_{arm}.jpg'}"
            )

    ar_counts = Counter(images_meta[i]["aspect_bucket"] for i in full_ids)
    print(
        f"Sampled {ds_name}: smoke={len(smoke_ids)}, full={len(full_ids)}, "
        f"planted_outliers={len(planted_outliers)}, aspect_buckets={dict(ar_counts)}"
    )
    print(f"Manifest saved to {work / 'manifest.json'}")


# ── Subcommand: label (30-image local HTML judging page) ───────────────────────


def render_label_html(
    manifest: dict,
    rubric: dict,
    thumb_rel_map: dict[str, str],
    existing_gt: dict[str, dict],
) -> str:
    """Build a standalone, keyboard-first dark-mode HTML labeling page for the smoke set."""
    items_payload = []
    for idx, img_id in enumerate(manifest["smoke_ids"]):
        im = manifest["images"][img_id]
        items_payload.append({
            "idx": idx,
            "id": img_id,
            "filename": im["filename"],
            "thumb": thumb_rel_map[img_id],
            "dims": f"{im.get('width') or '?'}x{im.get('height') or '?'}",
            "blur": im.get("blur_score"),
            "aes": im.get("aesthetic_score"),
            "flags": [k for k, v in (im.get("quality_flags") or {}).items() if v],
        })

    data_json = json.dumps({
        "dataset": manifest["dataset"],
        "rubric": rubric,
        "items": items_payload,
        "initial": existing_gt,
    }, ensure_ascii=False)
    # Neutralize `</script>` and `<!--` inside inline JSON script block.
    data_json = data_json.replace("<", "\\u003c")

    title = html.escape(f"M13 Phase 1 Smoke Labeling — {manifest['dataset']} ({len(items_payload)} images)")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  :root {{
    --bg: #111318; --panel: #1a1d24; --border: #2c313d; --text: #e8ecf2;
    --muted: #98a2b3; --accent: #3b82f6; --ok: #22c55e; --warn: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--text); }}
  header {{ display: flex; align-items: center; justify-content: space-between; padding: 10px 18px; background: var(--panel); border-bottom: 1px solid var(--border); gap: 12px; }}
  .title {{ font-weight: 600; font-size: 15px; }}
  .progress {{ font-size: 13px; color: var(--muted); }}
  .toolbar {{ display: flex; gap: 8px; align-items: center; }}
  button {{ background: #262b36; color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 6px 12px; cursor: pointer; font-size: 13px; }}
  button:hover {{ border-color: var(--accent); }}
  button.primary {{ background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }}
  button.active {{ background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }}
  button.drop-active {{ background: var(--warn); border-color: var(--warn); color: #fff; font-weight: 600; }}
  button.keep-active {{ background: var(--ok); border-color: var(--ok); color: #0b1610; font-weight: 600; }}
  main {{ display: grid; grid-template-columns: 1fr 420px; height: calc(100vh - 52px); }}
  .stage {{ display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 16px; overflow: hidden; gap: 10px; }}
  .stage img {{ max-width: 100%; max-height: calc(100vh - 130px); border-radius: 8px; border: 1px solid var(--border); background: #000; object-fit: contain; }}
  .meta {{ font-size: 12px; color: var(--muted); display: flex; gap: 14px; align-items: center; }}
  .controls {{ background: var(--panel); border-left: 1px solid var(--border); padding: 16px; overflow-y: auto; display: flex; flex-direction: column; gap: 16px; }}
  .axis {{ border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }}
  .axis h3 {{ margin: 0 0 8px 0; font-size: 13px; display: flex; justify-content: space-between; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
  .btn-grid {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .btn-grid button {{ text-align: left; font-size: 13px; padding: 6px 10px; }}
  .desc {{ font-size: 11px; color: var(--muted); margin-top: 6px; line-height: 1.35; }}
  .nav-row {{ display: flex; justify-content: space-between; gap: 8px; margin-top: auto; padding-top: 8px; border-top: 1px solid var(--border); }}
  .status-pill {{ padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
  .status-pill.done {{ background: rgba(34,197,94,0.18); color: #86efac; }}
  .status-pill.todo {{ background: rgba(234,179,8,0.18); color: #fde047; }}
</style>
</head>
<body>
<header>
  <div>
    <div class="title">{title}</div>
    <div class="progress" id="progressText"></div>
  </div>
  <div class="toolbar">
    <label style="font-size:12px;color:var(--muted);cursor:pointer;">
      <input type="checkbox" id="showMeta"> Show quality hints
    </label>
    <button id="loadBtn">Load JSON</button>
    <input type="file" id="loadInput" accept=".json" style="display:none">
    <button class="primary" id="saveBtn">Save ground_truth.json</button>
  </div>
</header>
<main>
  <section class="stage">
    <img id="photo" alt="Sample image">
    <div class="meta">
      <span id="counter"></span>
      <span id="statusPill" class="status-pill todo"></span>
      <span id="metaHints"></span>
    </div>
  </section>
  <aside class="controls">
    <div id="axesHost"></div>
    <div class="axis">
      <h3><span>Visual audit (keep / drop)</span><span>Keys: K / D</span></h3>
      <div class="btn-grid">
        <button id="auditKeep" type="button">Keep (K)</button>
        <button id="auditDrop" type="button">Drop (D)</button>
      </div>
      <div class="desc" id="auditGoal"></div>
    </div>
    <div class="nav-row">
      <button id="prevBtn">&larr; Prev (Left)</button>
      <button id="nextTodoBtn">Next unlabelled</button>
      <button id="nextBtn">Next (Right) &rarr;</button>
    </div>
  </aside>
</main>
<script>
const DATA = {data_json};
const STORE_KEY = "m13_phase1_gt_" + DATA.dataset;
let state = Object.assign({{}}, DATA.initial || {{}});
try {{
  const saved = localStorage.getItem(STORE_KEY);
  if (saved) state = Object.assign(state, JSON.parse(saved));
}} catch (e) {{}}

let idx = 0;
function persist() {{
  try {{ localStorage.setItem(STORE_KEY, JSON.stringify(state)); }} catch (e) {{}}
}}
function entryFor(id) {{
  if (!state[id]) state[id] = {{ verified: false }};
  for (const ax of DATA.rubric.axes) {{
    if (ax.kind === "multi" && !Array.isArray(state[id][ax.key])) state[id][ax.key] = [];
  }}
  return state[id];
}}
function isComplete(id) {{
  const e = state[id];
  if (!e || !e.audit_verdict) return false;
  for (const ax of DATA.rubric.axes) {{
    if (ax.kind === "single" && !e[ax.key]) return false;
  }}
  return true;
}}
function render() {{
  if (!DATA.items.length) {{
    document.getElementById("progressText").textContent = "No images in manifest.";
    return;
  }}
  const item = DATA.items[idx];
  const e = entryFor(item.id);
  const doneCount = DATA.items.filter(it => isComplete(it.id)).length;
  document.getElementById("progressText").textContent =
    `${{doneCount}} / ${{DATA.items.length}} complete — auto-saved in browser; click "Save ground_truth.json" when done`;
  document.getElementById("photo").src = item.thumb;
  document.getElementById("counter").textContent = `#${{idx + 1}} / ${{DATA.items.length}} (${{item.dims}})`;
  const pill = document.getElementById("statusPill");
  const complete = isComplete(item.id);
  e.verified = complete;
  pill.textContent = complete ? "Complete" : "Incomplete";
  pill.className = "status-pill " + (complete ? "done" : "todo");

  const showHints = document.getElementById("showMeta").checked;
  const hints = [];
  if (showHints) {{
    hints.push(item.filename);
    if (item.blur != null) hints.push("blur=" + item.blur.toFixed(1));
    if (item.aes != null) hints.push("aes=" + item.aes.toFixed(2));
    if (item.flags.length) hints.push("flags=" + item.flags.join(","));
  }}
  document.getElementById("metaHints").textContent = hints.join(" | ");

  const host = document.getElementById("axesHost");
  host.innerHTML = "";
  DATA.rubric.axes.forEach(ax => {{
    const box = document.createElement("div");
    box.className = "axis";
    const h = document.createElement("h3");
    const lblSpan = document.createElement("span");
    lblSpan.textContent = ax.display_name;
    const kindSpan = document.createElement("span");
    kindSpan.textContent = ax.kind === "single" ? "pick 1" : "pick 0+";
    h.appendChild(lblSpan);
    h.appendChild(kindSpan);
    box.appendChild(h);
    const grid = document.createElement("div");
    grid.className = "btn-grid";
    ax.values.forEach(v => {{
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = v.key;
      b.title = v.desc;
      const active = ax.kind === "single" ? e[ax.key] === v.key : (e[ax.key] || []).includes(v.key);
      if (active) b.className = "active";
      b.onclick = () => {{
        if (ax.kind === "single") {{
          e[ax.key] = v.key;
        }} else {{
          const arr = new Set(e[ax.key] || []);
          if (arr.has(v.key)) arr.delete(v.key); else arr.add(v.key);
          e[ax.key] = Array.from(arr).sort();
        }}
        e.verified = isComplete(item.id);
        persist();
        render();
      }};
      grid.appendChild(b);
    }});
    box.appendChild(grid);
    const desc = document.createElement("div");
    desc.className = "desc";
    desc.textContent = ax.values.map(v => `${{v.key}}: ${{v.desc}}`).join(" • ");
    box.appendChild(desc);
    host.appendChild(box);
  }});

  document.getElementById("auditGoal").textContent = DATA.rubric.audit_goal || "";
  const kb = document.getElementById("auditKeep");
  const db = document.getElementById("auditDrop");
  kb.className = e.audit_verdict === "keep" ? "keep-active" : "";
  db.className = e.audit_verdict === "drop" ? "drop-active" : "";
}}

function setAudit(v) {{
  if (!DATA.items.length) return;
  const item = DATA.items[idx];
  const e = entryFor(item.id);
  e.audit_verdict = v;
  e.verified = isComplete(item.id);
  persist();
  render();
}}
document.getElementById("auditKeep").onclick = () => setAudit("keep");
document.getElementById("auditDrop").onclick = () => setAudit("drop");
document.getElementById("prevBtn").onclick = () => {{ if (!DATA.items.length) return; idx = (idx - 1 + DATA.items.length) % DATA.items.length; render(); }};
document.getElementById("nextBtn").onclick = () => {{ if (!DATA.items.length) return; idx = (idx + 1) % DATA.items.length; render(); }};
document.getElementById("nextTodoBtn").onclick = () => {{
  if (!DATA.items.length) return;
  for (let step = 1; step <= DATA.items.length; step++) {{
    const j = (idx + step) % DATA.items.length;
    if (!isComplete(DATA.items[j].id)) {{ idx = j; render(); return; }}
  }}
  alert("All images are complete!");
}};
document.getElementById("showMeta").onchange = render;

document.getElementById("saveBtn").onclick = () => {{
  const clean = {{}};
  for (const item of DATA.items) {{
    if (state[item.id]) {{
      const copy = Object.assign({{}}, state[item.id]);
      copy.verified = isComplete(item.id);
      clean[item.id] = copy;
    }}
  }}
  const blob = new Blob([JSON.stringify(clean, null, 2)], {{ type: "application/json" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "ground_truth.json";
  a.click();
}};
document.getElementById("loadBtn").onclick = () => document.getElementById("loadInput").click();
document.getElementById("loadInput").onchange = (ev) => {{
  const f = ev.target.files[0];
  if (!f) return;
  const reader = new FileReader();
  reader.onload = () => {{
    try {{
      state = Object.assign(state, JSON.parse(reader.result));
      persist();
      render();
    }} catch (err) {{
      alert("Invalid JSON: " + err);
    }}
  }};
  reader.readAsText(f);
}};
document.addEventListener("keydown", (ev) => {{
  if (ev.target.tagName === "INPUT" || ev.target.tagName === "TEXTAREA") return;
  if (ev.key === "ArrowLeft") {{ idx = (idx - 1 + DATA.items.length) % DATA.items.length; render(); }}
  else if (ev.key === "ArrowRight") {{ idx = (idx + 1) % DATA.items.length; render(); }}
  else if (ev.key.toLowerCase() === "k") setAudit("keep");
  else if (ev.key.toLowerCase() === "d") setAudit("drop");
}});
render();
</script>
</body>
</html>
"""


def cmd_label(args: argparse.Namespace) -> None:
    work = Path(args.work)
    manifest = load_json(work / "manifest.json", None)
    if manifest is None:
        sys.exit(f"Run `sample` first — missing {work / 'manifest.json'}")
    rubric = load_json(work / "rubric.json", DEFAULT_RUBRIC)
    existing_gt = load_json(work / "ground_truth.json", {})

    thumbs_dir = work / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    thumb_rel_map: dict[str, str] = {}
    for img_id in manifest["smoke_ids"]:
        im_meta = manifest["images"][img_id]
        safe_id = slugify(img_id, max_len=100)
        t_path = thumbs_dir / f"{safe_id}.jpg"
        if not t_path.exists():
            im = open_rgb(im_meta["file_path"])
            try:
                im.thumbnail((1280, 960), Image.Resampling.LANCZOS)
                im.save(t_path, format="JPEG", quality=88)
            finally:
                im.close()
        thumb_rel_map[img_id] = f"thumbs/{safe_id}.jpg"

    out_html = work / "label.html"
    out_html.write_text(render_label_html(manifest, rubric, thumb_rel_map, existing_gt), encoding="utf-8")
    print(f"Labeling page ready ({len(manifest['smoke_ids'])} smoke images): {out_html}")
    print(f"Save the downloaded ground_truth.json to: {work / 'ground_truth.json'}")


# ── Subcommand: probe (two-point vision_probe classifier) ──────────────────────


async def _run_probe(prov: dict, sizes: list[int], max_tokens: int, pause: float) -> dict[str, Any]:
    client = make_client(prov["base_url"], prov["api_key"], timeout_s=180.0)
    if client is None:
        sys.exit("openai package is required.")
    drop_thinking = False

    async def _probe_call(msgs: list[dict]):
        nonlocal drop_thinking
        kwargs: dict[str, Any] = {"model": prov["model"], "messages": msgs, "max_tokens": max_tokens}
        if not drop_thinking:
            kwargs["extra_body"] = dict(THINKING_OFF)
        try:
            return await client.chat.completions.create(**kwargs)
        except Exception as exc:
            if _http_status(exc) in (400, 422) and not drop_thinking:
                drop_thinking = True
                kwargs.pop("extra_body", None)
                return await client.chat.completions.create(**kwargs)
            raise

    try:
        try:
            # Text-only baseline to isolate pixel tokens.
            base_resp = await _probe_call([{"role": "user", "content": PROBE_PROMPT}])
        except Exception as exc:
            sys.exit(f"Probe failed: {type(exc).__name__}: {scrub_error_text(str(exc), prov['api_key'])[:300]}")
        base_in, _ = usage_tokens(base_resp.usage) if getattr(base_resp, "usage", None) else (None, None)
        if pause > 0:
            await asyncio.sleep(pause)

        points: list[dict[str, Any]] = []
        for sz in sizes:
            colour, shape = "red", "circle"
            url = draw_probe_image(colour, shape, size=sz)
            t0 = time.perf_counter()
            try:
                resp = await _probe_call([{"role": "user", "content": [image_part(url), {"type": "text", "text": PROBE_PROMPT}]}])
            except Exception as exc:
                sys.exit(f"Probe failed at {sz}px: {type(exc).__name__}: {scrub_error_text(str(exc), prov['api_key'])[:300]}")
            wall_s = time.perf_counter() - t0
            choice = resp.choices[0] if resp.choices else None
            raw = (getattr(choice.message, "content", None) or "") if choice else ""
            after = answer_after_thinking(raw) or ""
            ok = read_probe_answer(after, colour, shape)
            tin, tout = usage_tokens(resp.usage) if getattr(resp, "usage", None) else (None, None)
            px_tok = (tin - base_in) if (tin is not None and base_in is not None) else None
            points.append({
                "px": sz,
                "ok": ok,
                "tokens_in": tin,
                "tokens_out": tout,
                "pixel_tokens": px_tok,
                "wall_s": round(wall_s, 3),
                "answer": after[:60],
            })
            if pause > 0:
                await asyncio.sleep(pause)

        by_px = {p["px"]: p for p in points if p["pixel_tokens"] is not None}
        # Prefer the highest resolution above 512 px where the model actually passed the probe.
        ok_hi = [px for px, pt in by_px.items() if px > 512 and pt["ok"]]
        hi_px = max(ok_hi) if ok_hi else max((px for px in by_px if px > 512), default=max(by_px, default=512))
        regime = None
        if 512 in by_px and hi_px in by_px:
            r = classify_vision_regime(by_px[512]["pixel_tokens"], by_px[hi_px]["pixel_tokens"], hi_px)
            regime = {
                "regime": r.regime,
                "recommended": r.recommended,
                "tok_512": r.tok_512,
                "tok_hi": r.tok_hi,
                "px_hi": r.px_hi,
                "ratio": r.ratio,
                "reason": r.reason,
            }
        return {
            "provider": prov["name"],
            "model": prov["model"],
            "max_image_px": prov["max_image_px"],
            "text_baseline_in": base_in,
            "points": points,
            "classification": regime,
        }
    finally:
        await client.close()


def cmd_probe(args: argparse.Namespace) -> None:
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    prov = resolve_provider(args)
    if not prov["model"]:
        sys.exit("No model specified (pass --model or set default_model on the provider).")
    hi_px = max(1024, min(2048, prov["max_image_px"]))
    sizes = sorted({256, 512, 1024, hi_px})
    result = asyncio.run(_run_probe(prov, sizes, max_tokens=args.max_tokens, pause=args.pause))
    slug = slugify(f"{prov['name']}_{prov['model']}")
    out_path = work / f"probe-{slug}.json"
    save_json(out_path, result)
    print(f"Probe saved: {out_path}")
    for pt in result["points"]:
        print(f"  {pt['px']:4d}px: ok={pt['ok']} px_tok={pt['pixel_tokens']} ({pt['wall_s']}s)")
    if result["classification"]:
        c = result["classification"]
        print(f"  => {c['regime']} -> recommended={c['recommended']} ({c['reason']})")


# ── Subcommand: run (resumable 4-arm sweep) ────────────────────────────────────


def _build_tasks_for_run(
    manifest: dict,
    stress: dict | None,
    *,
    split: str,
    arm: str,
    task: str,
    multi_n: int,
) -> list[dict[str, Any]]:
    """Build deterministic list of batch requests for `(split, arm, task)`."""
    batch_size, cols, rows = arm_geometry(arm, multi_n=multi_n)
    images = manifest["images"]
    group_by_ar = arm.startswith("sheet_")
    jobs: list[dict[str, Any]] = []

    if split == "smoke":
        ids = manifest["smoke_ids"]
        items = [images[i] for i in ids]
        for b_idx, grp in enumerate(pack_batches(items, batch_size, group_by_aspect=group_by_ar)):
            jobs.append({"batch_id": f"main_{b_idx:04d}", "kind": "main", "ids": [it["id"] for it in grp]})
    elif split == "full":
        ids = manifest["full_ids"]
        items = [images[i] for i in ids]
        for b_idx, grp in enumerate(pack_batches(items, batch_size, group_by_aspect=group_by_ar)):
            jobs.append({"batch_id": f"main_{b_idx:04d}", "kind": "main", "ids": [it["id"] for it in grp]})
    elif split == "audit":
        ids = list(dict.fromkeys(manifest["smoke_ids"] + manifest.get("planted_outlier_ids", [])))
        items = [images[i] for i in ids]
        for b_idx, grp in enumerate(pack_batches(items, batch_size, group_by_aspect=group_by_ar)):
            jobs.append({"batch_id": f"main_{b_idx:04d}", "kind": "main", "ids": [it["id"] for it in grp]})
    elif split == "stress":
        if batch_size not in (4, 9):
            return []
        for pair in manifest.get("perm_batches", {}).get(str(batch_size), []):
            jobs.append({
                "batch_id": f"{pair['pair_id']}_a",
                "kind": "perm_a",
                "pair_id": pair["pair_id"],
                "ids": pair["order_a"],
            })
            jobs.append({
                "batch_id": f"{pair['pair_id']}_b",
                "kind": "perm_b",
                "pair_id": pair["pair_id"],
                "ids": pair["order_b"],
            })
        if stress:
            for sh in stress.get("contagion", {}).get(str(batch_size), []):
                jobs.append({
                    "batch_id": sh["sheet_id"],
                    "kind": "contagion",
                    "axis": sh["axis"],
                    "majority_class": sh["majority_class"],
                    "minority_class": sh["minority_class"],
                    "minority_id": sh["minority_id"],
                    "ids": sh["image_ids"],
                })
    else:
        raise ValueError(f"Unknown split: {split!r}")

    return jobs


async def _execute_arm(
    *,
    work: Path,
    manifest: dict,
    rubric: dict,
    stress: dict | None,
    prov: dict,
    split: str,
    arm: str,
    task: str,
    thinking: str,
    response_format: str,
    concurrency: int,
    cell_px: int,
    sheet_px: int,
    multi_n: int,
    max_tokens: int,
    pause: float,
    include_uncertain: bool,
) -> Path:
    batch_size, cols, rows = arm_geometry(arm, multi_n=multi_n)
    cfg = {
        "dataset": manifest["dataset"],
        "provider": prov["name"],
        "model": prov["model"],
        "split": split,
        "task": task,
        "arm": arm,
        "thinking": thinking,
        "response_format": response_format,
        "concurrency": concurrency,
        "cell_px": cell_px,
        "sheet_px": sheet_px,
        "multi_n": multi_n,
        "max_tokens": max_tokens,
        "include_uncertain": include_uncertain,
        "rubric_hash": stable_hash(rubric),
    }
    fp = stable_hash(cfg)
    px_tag = f"px{sheet_px}" if arm.startswith("sheet_") else f"px{cell_px}"
    model_short = slugify(prov["model"], max_len=40)
    prov_short = slugify(prov["name"], max_len=24)
    slug = slugify(
        f"{prov_short}_{model_short}_{split}_{task}_{arm}_{px_tag}_t-{thinking}_f-{response_format}_c{concurrency}"
        + ("_unc" if include_uncertain else "")
    )
    run_path = work / f"run-{slug}.json"
    existing = load_json(run_path, None)
    if existing is not None:
        if existing.get("fingerprint") != fp:
            sys.exit(
                f"Refusing to resume {run_path}: config fingerprint mismatch. "
                "Delete the file or use matching settings."
            )
        run_data = existing
    else:
        run_data = {
            "fingerprint": fp,
            "meta": {**cfg, "slug": slug, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S")},
            "batches": {},
        }

    jobs = _build_tasks_for_run(manifest, stress, split=split, arm=arm, task=task, multi_n=multi_n)
    pending = [
        j for j in jobs
        if j["batch_id"] not in run_data["batches"]
        or _is_retryable_record(run_data["batches"][j["batch_id"]])
    ]
    if not pending:
        print(f"[{slug}] already complete ({len(jobs)} batches).")
        return run_path

    print(
        f"[{slug}] running {len(pending)}/{len(jobs)} batches "
        f"(concurrency={concurrency}, thinking={thinking}, format={response_format})..."
    )

    client = make_client(prov["base_url"], prov["api_key"], timeout_s=300.0)
    if client is None:
        sys.exit("openai package is required.")

    images = manifest["images"]
    drop_thinking_extra = False
    sem = asyncio.Semaphore(max(1, concurrency))
    lock = asyncio.Lock()
    done_count = len(jobs) - len(pending)
    t_start = time.perf_counter()

    async def _do_one(job: dict) -> None:
        nonlocal drop_thinking_extra, done_count
        ids = job["ids"]
        paths = [images[i]["file_path"] for i in ids]
        loop = asyncio.get_running_loop()

        if arm == "1x1":
            url = await loop.run_in_executor(None, encode_data_url, paths[0], cell_px)
            urls = [url]
            cell_keys = None
            cell_to_id = {"_single": ids[0]}
        elif arm == "multi_part":
            urls = [await loop.run_in_executor(None, encode_data_url, p, cell_px) for p in paths]
            cell_keys = grid_cell_labels(1, len(paths))
            cell_to_id = dict(zip(cell_keys, ids))
        else:
            sheet_url, active_labels, _ = await loop.run_in_executor(
                None,
                lambda: build_contact_sheet(paths, cols, rows, sheet_px=sheet_px),
            )
            urls = [sheet_url]
            cell_keys = active_labels
            cell_to_id = dict(zip(active_labels, ids))

        sys_p, user_p = build_prompt(
            rubric, cell_keys, task=task, include_uncertain=include_uncertain, arm=arm,
        )
        schema_payload = (
            build_json_schema(rubric, cell_keys, task=task, include_uncertain=include_uncertain)
            if response_format == "json_schema" else None
        )
        messages = build_messages(urls, cell_keys, sys_p, user_p, arm=arm)

        async with sem:
            res: dict[str, Any] | None = None
            err_msg: str | None = None
            http_code: int | None = None
            retried_cap = False
            try:
                async def _attempt_once(cur_max_tokens: int) -> dict[str, Any]:
                    nonlocal drop_thinking_extra
                    backoff_s = 6.0
                    for attempt in range(5):
                        try:
                            try:
                                return await _call_completion(
                                    client,
                                    model=prov["model"],
                                    messages=messages,
                                    max_tokens=cur_max_tokens,
                                    thinking=thinking,
                                    response_format=response_format,
                                    schema_payload=schema_payload,
                                    drop_thinking_extra=drop_thinking_extra,
                                )
                            except Exception as exc:
                                code = _http_status(exc)
                                if code in (400, 422) and thinking in ("off", "low") and not drop_thinking_extra:
                                    out = await _call_completion(
                                        client,
                                        model=prov["model"],
                                        messages=messages,
                                        max_tokens=cur_max_tokens,
                                        thinking=thinking,
                                        response_format=response_format,
                                        schema_payload=schema_payload,
                                        drop_thinking_extra=True,
                                    )
                                    drop_thinking_extra = True
                                    return out
                                raise
                        except Exception as exc:
                            if _is_transient_http(exc) and attempt < 4:
                                await asyncio.sleep(backoff_s)
                                backoff_s = min(60.0, backoff_s * 2.0)
                                continue
                            raise
                    raise RuntimeError("unreachable")

                res = await _attempt_once(max_tokens)

                # Cut-off retry matching look_for.py (RETRY_CAP_FACTOR = 4).
                if res["finish_reason"] == "length":
                    retried_cap = True
                    res = await _attempt_once(max_tokens * RETRY_CAP_FACTOR)
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {scrub_error_text(str(exc), prov['api_key'])[:300]}"
                http_code = _http_status(exc)

            if pause > 0:
                await asyncio.sleep(pause)

        if res is not None:
            parsed = parse_structured_response(
                res["raw_content"],
                rubric,
                cell_keys,
                task=task,
                include_uncertain=include_uncertain,
            )
            record = {
                "kind": job["kind"],
                "cell_to_id": cell_to_id,
                "n_images": len(ids),
                "finish_reason": res["finish_reason"],
                "cutoff": res["finish_reason"] == "length",
                "retried_cap": retried_cap,
                "thought_detected": res["thought_detected"],
                "has_reasoning_field": res["has_reasoning_field"],
                "tokens_in": res["tokens_in"],
                "tokens_out": res["tokens_out"],
                "tokens_cached": res["tokens_cached"],
                "wall_s": res["wall_s"],
                "parsed": parsed,
                "error": None,
            }
        else:
            record = {
                "kind": job["kind"],
                "cell_to_id": cell_to_id,
                "n_images": len(ids),
                "finish_reason": "error",
                "cutoff": False,
                "retried_cap": retried_cap,
                "thought_detected": False,
                "tokens_in": None,
                "tokens_out": None,
                "tokens_cached": None,
                "wall_s": None,
                "parsed": {"valid": False, "error": "http_error", "cells": {}, "cell_errors": {}},
                "error": err_msg,
                "http_status": http_code,
            }
        for extra_k in ("pair_id", "axis", "majority_class", "minority_class", "minority_id"):
            if extra_k in job:
                record[extra_k] = job[extra_k]

        async with lock:
            run_data["batches"][job["batch_id"]] = record
            done_count += 1
            save_json(run_path, run_data)
            status = "ok" if record["parsed"]["valid"] else (record["error"] or record["parsed"]["error"])
            print(
                f"  [{done_count}/{len(jobs)}] {job['batch_id']} "
                f"({record['n_images']} imgs, {record['wall_s']}s, in={record['tokens_in']}, "
                f"out={record['tokens_out']}, think={record['thought_detected']}): {status}"
            )

    try:
        await asyncio.gather(*[_do_one(j) for j in pending])
    finally:
        run_data["meta"]["wall_total_s"] = round(
            float(run_data["meta"].get("wall_total_s") or 0.0) + (time.perf_counter() - t_start), 2
        )
        save_json(run_path, run_data)
        await client.close()

    return run_path


def cmd_run(args: argparse.Namespace) -> None:
    work = Path(args.work)
    manifest = load_json(work / "manifest.json", None)
    if manifest is None:
        sys.exit(f"Run `sample` first — missing {work / 'manifest.json'}")
    rubric = load_json(work / "rubric.json", DEFAULT_RUBRIC)
    stress = load_json(work / "stress.json", None)
    prov = resolve_provider(args)
    if not prov["model"]:
        sys.exit("No model specified (pass --model or set default_model on the provider).")

    arms = list(ARMS) if args.arm == "all" else [a.strip() for a in args.arm.split(",") if a.strip()]
    for a in arms:
        if a not in ARMS:
            sys.exit(f"Unknown arm {a!r}; expected one of {ARMS} or 'all'.")

    async def _all():
        for a in arms:
            await _execute_arm(
                work=work,
                manifest=manifest,
                rubric=rubric,
                stress=stress,
                prov=prov,
                split=args.split,
                arm=a,
                task=args.task,
                thinking=args.thinking,
                response_format=args.response_format,
                concurrency=args.concurrency,
                cell_px=args.cell_px,
                sheet_px=args.sheet_px,
                multi_n=args.multi_n,
                max_tokens=args.max_tokens,
                pause=args.pause,
                include_uncertain=args.include_uncertain,
            )

    asyncio.run(_all())


# ── Subcommands: build-consensus & build-stress ────────────────────────────────


def cmd_build_consensus(args: argparse.Namespace) -> None:
    work = Path(args.work)
    rubric = load_json(work / "rubric.json", DEFAULT_RUBRIC)
    gold = load_json(work / "ground_truth.json", {})
    verified_gold = {k: v for k, v in gold.items() if v.get("verified")}
    run_a = load_json(Path(args.run_a), None)
    run_b = load_json(Path(args.run_b), None)
    if run_a is None or run_b is None:
        sys.exit("Both --run-a and --run-b must point to existing run JSON files.")
    cons = build_consensus(run_a, run_b, rubric, gold_truth=verified_gold or None)
    out_path = work / "silver_truth.json"
    save_json(out_path, cons)
    print(f"Silver truth saved to {out_path}: {cons['n_silver']} images from {cons['n_common']} common.")
    print("Inter-model agreement:", {k: (f"{v:.1%}" if v is not None else "-") for k, v in cons["agreement_rate"].items()})
    if cons["calibration_on_gold"]:
        cal = cons["calibration_on_gold"]
        f1_str = f"{cal['overall_f1']:.3f}" if cal["overall_f1"] is not None else "n/a"
        print(f"Calibration vs. {cal['n_scored']} human gold images: overall_f1={f1_str}")


def cmd_build_stress(args: argparse.Namespace) -> None:
    work = Path(args.work)
    manifest = load_json(work / "manifest.json", None)
    if manifest is None:
        sys.exit(f"Missing {work / 'manifest.json'}")
    gold = load_json(work / "ground_truth.json", {})
    silver = (load_json(work / "silver_truth.json", {}) or {}).get("labels", {})

    # Gold takes precedence over silver consensus.
    merged: dict[str, dict] = dict(silver)
    for img_id, row in gold.items():
        if row.get("verified"):
            merged[img_id] = row

    c4 = build_contagion_batches(merged, args.axis, batch_size=4, count=args.count, seed=manifest["seed"] + 30)
    c9 = build_contagion_batches(merged, args.axis, batch_size=9, count=max(6, args.count // 2), seed=manifest["seed"] + 40)
    out = {"axis": args.axis, "n_truth_pool": len(merged), "contagion": {"4": c4, "9": c9}}
    save_json(work / "stress.json", out)
    print(f"Stress sheets saved to {work / 'stress.json'}: 4-cell={len(c4)}, 9-cell={len(c9)}")


# ── Subcommand: report ─────────────────────────────────────────────────────────


def _fmt_pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.1f}%"


def _fmt_f(v: float | None, digits: int = 3) -> str:
    return "-" if v is None else f"{v:.{digits}f}"


def _md_cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("`", "'").replace("\n", " ").strip()


def _run_telemetry(rd: dict) -> dict[str, Any]:
    entries = list((rd.get("batches") or {}).values())
    n_batches = len(entries)
    n_imgs = sum(e.get("n_images", 0) for e in entries)
    valid_batches = sum(1 for e in entries if (e.get("parsed") or {}).get("valid"))
    oov_batches = sum(1 for e in entries if (e.get("parsed") or {}).get("oov_fields"))
    cutoffs = sum(1 for e in entries if e.get("cutoff"))
    thought = sum(1 for e in entries if e.get("thought_detected"))
    cell_total = sum(len(e.get("cell_to_id") or {}) for e in entries)
    cell_failed = sum(len((e.get("parsed") or {}).get("cell_errors") or {}) for e in entries)
    tin_pairs = [(e["tokens_in"], e.get("n_images", 0)) for e in entries if isinstance(e.get("tokens_in"), int)]
    tout_pairs = [(e["tokens_out"], e.get("n_images", 0)) for e in entries if isinstance(e.get("tokens_out"), int)]
    tc = [e["tokens_cached"] for e in entries if isinstance(e.get("tokens_cached"), int)]
    tin_sum = sum(t for t, _ in tin_pairs)
    tin_imgs = sum(c for _, c in tin_pairs)
    tout_sum = sum(t for t, _ in tout_pairs)
    tout_imgs = sum(c for _, c in tout_pairs)
    wall_sum = sum(e["wall_s"] for e in entries if isinstance(e.get("wall_s"), (int, float)))
    wall_total = rd.get("meta", {}).get("wall_total_s") or wall_sum
    return {
        "n_batches": n_batches,
        "n_images": n_imgs,
        "valid_rate": valid_batches / n_batches if n_batches else None,
        "oov_rate": oov_batches / n_batches if n_batches else None,
        "cutoff_rate": cutoffs / n_batches if n_batches else None,
        "thought_rate": thought / n_batches if n_batches else None,
        "fallback_cell_rate": cell_failed / cell_total if cell_total else None,
        "tok_in_per_img": (tin_sum / tin_imgs) if tin_imgs else None,
        "tok_out_per_img": (tout_sum / tout_imgs) if tout_imgs else None,
        "cached_share": (sum(tc) / tin_sum) if (tc and tin_sum > 0) else None,
        "imgs_per_min": (n_imgs / (wall_total / 60.0)) if (wall_total and wall_total > 0 and n_imgs) else None,
    }


def _baseline_rank(meta: dict) -> tuple[int, int, int]:
    """Higher tuple wins when picking a model's canonical 1x1 baseline:
    prefer prompt-only JSON, concurrency=1, and include_uncertain=True/False deterministically."""
    return (
        1 if meta.get("response_format") == "prompt" else 0,
        1 if meta.get("concurrency", 1) == 1 else 0,
        1 if meta.get("include_uncertain") else 0,
    )


def render_report(
    manifest: dict,
    rubric: dict,
    runs: list[dict],
    probes: list[dict],
    gold: dict[str, dict],
    silver: dict[str, Any] | None,
) -> str:
    """Render a numeric-only markdown report (zero private paths or captions)."""
    verified_gold = {k: v for k, v in gold.items() if v.get("verified")}
    silver_labels = (silver or {}).get("labels", {})
    lines: list[str] = [
        f"# M13 Phase 1 Measurement Report — `{_md_cell(manifest['dataset'])}`",
        "",
        f"- Dataset size: **{manifest['n_dataset_total']}** images "
        f"(smoke: **{len(manifest['smoke_ids'])}**, full: **{len(manifest['full_ids'])}**, "
        f"human-verified gold: **{len(verified_gold)}**).",
    ]
    if silver and silver.get("calibration_on_gold"):
        cal = silver["calibration_on_gold"]
        lines.append(
            f"- 2-model `1×1` consensus silver truth: **{silver['n_silver']}** images "
            f"(calibrated on **{cal['n_scored']}** human gold images: "
            f"Macro-F1 = **{_fmt_f(cal['overall_f1'])}**)."
        )
    lines.append("")

    # 1. Two-point vision_probe table
    if probes:
        lines += [
            "## Two-point `vision_probe` Classification",
            "",
            "| Provider | Model | 512 px tok | Hi px (tok) | Ratio | Regime | Recommended |",
            "|---|---|---:|---:|---:|---|---|",
        ]
        for p in probes:
            c = p.get("classification") or {}
            lines.append(
                f"| {_md_cell(p['provider'])} | `{_md_cell(p['model'])}` | {c.get('tok_512', '-')} | "
                f"{c.get('px_hi', '-')} ({c.get('tok_hi', '-')}) | {_fmt_f(c.get('ratio'), 2)} | "
                f"`{_md_cell(c.get('regime', '-'))}` | `{_md_cell(c.get('recommended', '-'))}` |"
            )
        lines.append("")

    # Index 1x1 baselines by (provider, model, split, task, thinking) with explicit priority
    # so t=on or c=2 runs never silently overwrite the canonical t=off, c=1, prompt baseline.
    baselines: dict[tuple[str, str, str, str, str], dict] = {}
    prompt_runs: dict[tuple[str, str, str, str, str, str, int], dict] = {}
    for rd in runs:
        m = rd["meta"]
        if m["arm"] == "1x1":
            key = (m["provider"], m["model"], m["split"], m["task"], m["thinking"])
            if key not in baselines or _baseline_rank(m) > _baseline_rank(baselines[key]["meta"]):
                baselines[key] = rd
        if m["response_format"] == "prompt":
            pk = (m["provider"], m["model"], m["split"], m["task"], m["arm"], m["thinking"], m.get("concurrency", 1))
            if pk not in prompt_runs or _baseline_rank(m) > _baseline_rank(prompt_runs[pk]["meta"]):
                prompt_runs[pk] = rd

    def _get_baseline(provider: str, model: str, split: str, task: str, thinking: str) -> dict | None:
        return (
            baselines.get((provider, model, split, task, thinking))
            or baselines.get((provider, model, split, task, "off"))
        )

    # 2. Attribute runs table
    attr_runs = [r for r in runs if r["meta"]["task"] == "attributes" and r["meta"]["split"] in ("smoke", "full")]
    if attr_runs:
        lines += [
            "## Attribute Tagging Matrix (`1x1`, `N×1`, `2×2`, `3×3`)",
            "",
            "| Provider / Model | Split | Arm | Think / Fmt / C | Valid JSON | Fallback | Gold F1 (Δ1×1) | Self vs 1×1 | Silver F1 | Tok in/img | Imgs/min | Think check |",
            "|---|---|---|---|---:|---:|---|---:|---:|---:|---:|---|",
        ]
        for rd in sorted(attr_runs, key=lambda r: (r["meta"]["provider"], r["meta"]["model"], r["meta"]["split"], r["meta"]["arm"])):
            m = rd["meta"]
            tel = _run_telemetry(rd)
            preds = flatten_run_predictions(rd)
            gold_s = score_predictions(preds, verified_gold, rubric) if verified_gold else None
            silver_s = score_predictions(preds, silver_labels, rubric) if silver_labels else None

            base_rd = _get_baseline(m["provider"], m["model"], m["split"], "attributes", m["thinking"])
            base_preds = flatten_run_predictions(base_rd) if base_rd else None
            self_s = score_predictions(preds, base_preds, rubric) if (base_preds and m["arm"] != "1x1") else None

            delta_str = ""
            if gold_s and gold_s["overall_f1"] is not None and base_preds and m["arm"] != "1x1":
                bg = score_predictions(base_preds, verified_gold, rubric)
                if bg["overall_f1"] is not None:
                    delta_str = f" ({gold_s['overall_f1'] - bg['overall_f1']:+.3f})"
            partial_note = (
                f" [{gold_s['n_scored']}/{len(verified_gold)}]"
                if (gold_s and verified_gold and gold_s["n_scored"] < len(verified_gold))
                else ""
            )

            think_flag = "ok"
            if m["response_format"] != "prompt":
                pr = prompt_runs.get((
                    m["provider"], m["model"], m["split"], m["task"], m["arm"], m["thinking"], m.get("concurrency", 1),
                ))
                if pr is not None:
                    chk = detect_thinking_suppression(pr, rd)
                    think_flag = f"SUPPRESSED ({chk['reason']})" if chk["suppressed"] else "ok"
                else:
                    think_flag = f"think={_fmt_pct(tel['thought_rate'])}"
            else:
                think_flag = f"think={_fmt_pct(tel['thought_rate'])}"

            lines.append(
                f"| {_md_cell(m['provider'])} / `{_md_cell(m['model'])}` | {m['split']} | `{m['arm']}` | "
                f"{m['thinking']} / {m['response_format']} / c{m['concurrency']} | "
                f"{_fmt_pct(tel['valid_rate'])} | {_fmt_pct(tel['fallback_cell_rate'])} | "
                f"{_fmt_f(gold_s['overall_f1'] if gold_s else None)}{delta_str}{partial_note} | "
                f"{_fmt_f(self_s['overall_f1'] if self_s else None)} | "
                f"{_fmt_f(silver_s['overall_f1'] if silver_s else None)} | "
                f"{_fmt_f(tel['tok_in_per_img'], 0)} | {_fmt_f(tel['imgs_per_min'], 1)} | {think_flag} |"
            )
        lines.append("")

    # 3. Stress table (permutation & majority contagion)
    stress_runs = [r for r in runs if r["meta"]["split"] == "stress"]
    if stress_runs:
        lines += [
            "## Stress Tests (Permutation Consistency & Majority Contagion)",
            "",
            "| Provider / Model | Arm | Perm comparisons | Perm agree | Perm gate | Contagion n | Flip-to-maj | Delta vs 1×1 | Contagion gate |",
            "|---|---|---:|---:|---|---:|---:|---:|---|",
        ]
        for rd in stress_runs:
            m = rd["meta"]
            perm = compute_permutation_agreement(rd, rubric)
            base_rd = _get_baseline(m["provider"], m["model"], "full", "attributes", m["thinking"])
            base_preds = flatten_run_predictions(base_rd) if base_rd else None
            cont = compute_contagion_rate(rd, baseline_1x1=base_preds)
            p_gate = "n/a" if perm["agreement"] is None else ("PASS" if perm["agreement"] >= PERM_AGREE_PASS else "FAIL")
            c_metric = cont["contagion_delta"] if cont["contagion_delta"] is not None else cont["flipped_to_majority_rate"]
            c_gate = "n/a" if c_metric is None else ("PASS" if c_metric <= CONTAGION_DELTA_MAX else "FAIL")
            lines.append(
                f"| {_md_cell(m['provider'])} / `{_md_cell(m['model'])}` | `{m['arm']}` | {perm['n_comparisons']} | "
                f"{_fmt_pct(perm['agreement'])} | **{p_gate}** | {cont['n']} | "
                f"{_fmt_pct(cont['flipped_to_majority_rate'])} | {_fmt_pct(cont['contagion_delta'])} | **{c_gate}** |"
            )
        lines.append("")

    # 4. Visual audit table
    audit_runs = [r for r in runs if r["meta"]["task"] == "visual_audit"]
    if audit_runs:
        audit_truth: dict[str, str] = {}
        for img_id, row in verified_gold.items():
            if row.get("audit_verdict") in ("keep", "drop"):
                audit_truth[img_id] = row["audit_verdict"]
        for img_id in manifest.get("planted_outlier_ids", []):
            audit_truth.setdefault(img_id, "drop")

        lines += [
            "## Visual Audit Arm (`keep | drop | flag_retag`)",
            "",
            "| Provider / Model | Arm | Valid JSON | Outlier recall (≥80%) | False-drop (≤5%) | Gate |",
            "|---|---|---:|---:|---:|---|",
        ]
        for rd in audit_runs:
            m = rd["meta"]
            tel = _run_telemetry(rd)
            sc = score_visual_audit(flatten_run_predictions(rd), audit_truth)
            lines.append(
                f"| {_md_cell(m['provider'])} / `{_md_cell(m['model'])}` | `{m['arm']}` | {_fmt_pct(tel['valid_rate'])} | "
                f"{_fmt_pct(sc['outlier_recall'])} ({sc['tp_drop']}/{sc['true_drop']}) | "
                f"{_fmt_pct(sc['false_drop_rate'])} ({sc['fp_drop']}/{sc['true_keep']}) | "
                f"**{'PASS' if sc['pass'] else 'FAIL'}** |"
            )
        lines.append("")

    # 5. Two-tier uncertain cascade simulation (when any run used --include-uncertain)
    unc_runs = [r for r in attr_runs if r["meta"].get("include_uncertain") and r["meta"]["arm"] != "1x1"]
    if unc_runs and (verified_gold or silver_labels):
        truth_pool = verified_gold if verified_gold else silver_labels
        lines += [
            "## Two-Tier `uncertain` Cascade Simulation",
            "",
            "| Provider / Model | Split | Arm | Escalated | Base F1 | Cascade F1 | Gain |",
            "|---|---|---|---:|---:|---:|---:|",
        ]
        for rd in unc_runs:
            m = rd["meta"]
            base_rd = _get_baseline(m["provider"], m["model"], m["split"], "attributes", m["thinking"])
            if base_rd is None:
                continue
            target_ids = manifest["smoke_ids"] if m["split"] == "smoke" else manifest["full_ids"]
            sim = simulate_cascade(
                flatten_run_predictions(rd),
                flatten_run_predictions(base_rd),
                truth_pool,
                rubric,
                target_ids,
            )
            gain = (
                sim["cascade_f1"] - sim["base_f1"]
                if (sim["cascade_f1"] is not None and sim["base_f1"] is not None)
                else None
            )
            lines.append(
                f"| {_md_cell(m['provider'])} / `{_md_cell(m['model'])}` | {m['split']} | `{m['arm']}` | "
                f"{_fmt_pct(sim['escalated_frac'])} ({sim['n_escalated']}/{sim['n_total']}) | "
                f"{_fmt_f(sim['base_f1'])} | {_fmt_f(sim['cascade_f1'])} | "
                f"{(f'{gain:+.3f}' if gain is not None else '-')} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def cmd_report(args: argparse.Namespace) -> None:
    work = Path(args.work)
    manifest = load_json(work / "manifest.json", None)
    if manifest is None:
        sys.exit(f"Missing {work / 'manifest.json'}")
    rubric = load_json(work / "rubric.json", DEFAULT_RUBRIC)
    gold = load_json(work / "ground_truth.json", {})
    silver = load_json(work / "silver_truth.json", None)
    runs = [load_json(p, {}) for p in sorted(work.glob("run-*.json"))]
    probes = [load_json(p, {}) for p in sorted(work.glob("probe-*.json"))]

    md = render_report(manifest, rubric, runs, probes, gold, silver)
    out = Path(args.out) if args.out else (work / "report.md")
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"Report written to {out}")


# ── CLI ────────────────────────────────────────────────────────────────────────


def _add_provider_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--db", default=str(DEFAULT_DB), help="Crucible SQLite DB (opened read-only)")
    p.add_argument("--from-db", default=None, help="Provider name in openai_providers (read-only)")
    p.add_argument("--base-url", default=None, help="OpenAI-compatible base URL")
    p.add_argument("--api-key-env", default="OPENAI_API_KEY", help="Env var holding API key")
    p.add_argument("--provider-name", default=None, help="Short label for custom --base-url")
    p.add_argument("--model", default=None, help="Model ID (overrides provider default_model)")
    p.add_argument("--max-image-px", type=int, default=1024)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="M13 Phase 1 offline measurement harness")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("sample", help="Sample nested smoke + full subsets from a read-only DB")
    ps.add_argument("--db", default=str(DEFAULT_DB))
    ps.add_argument("--dataset", required=True)
    ps.add_argument("--work", default=str(DEFAULT_WORK))
    ps.add_argument("--smoke", type=int, default=30)
    ps.add_argument("--full", type=int, default=250)
    ps.add_argument("--smoke-outliers", type=int, default=8)
    ps.add_argument("--seed", type=int, default=7)
    ps.set_defaults(func=cmd_sample)

    pl = sub.add_parser("label", help="Generate standalone HTML labeling page for smoke30")
    pl.add_argument("--work", default=str(DEFAULT_WORK))
    pl.set_defaults(func=cmd_label)

    pp = sub.add_parser("probe", help="Run two-point vision_probe classifier on a provider")
    pp.add_argument("--work", default=str(DEFAULT_WORK))
    _add_provider_args(pp)
    pp.add_argument("--max-tokens", type=int, default=256)
    pp.add_argument("--pause", type=float, default=0.0)
    pp.set_defaults(func=cmd_probe)

    pr = sub.add_parser("run", help="Run resumable 1x1 / multi_part / 2x2 / 3x3 sweep")
    pr.add_argument("--work", default=str(DEFAULT_WORK))
    _add_provider_args(pr)
    pr.add_argument("--split", choices=("smoke", "full", "stress", "audit"), default="smoke")
    pr.add_argument("--task", choices=("attributes", "visual_audit"), default="attributes")
    pr.add_argument("--arm", default="all", help="1x1, multi_part, sheet_2x2, sheet_3x3, comma-list, or 'all'")
    pr.add_argument("--thinking", choices=THINKING_MODES, default="off")
    pr.add_argument("--response-format", choices=RESPONSE_FORMATS, default="prompt")
    pr.add_argument("--concurrency", type=int, default=1)
    pr.add_argument("--cell-px", type=int, default=512)
    pr.add_argument("--sheet-px", type=int, default=1024)
    pr.add_argument("--multi-n", type=int, default=4)
    pr.add_argument("--max-tokens", type=int, default=2048)
    pr.add_argument("--pause", type=float, default=0.0)
    pr.add_argument("--include-uncertain", action="store_true")
    pr.set_defaults(func=cmd_run)

    pc = sub.add_parser("build-consensus", help="Build calibrated 2-model 1x1 consensus silver truth")
    pc.add_argument("--work", default=str(DEFAULT_WORK))
    pc.add_argument("--run-a", required=True)
    pc.add_argument("--run-b", required=True)
    pc.set_defaults(func=cmd_build_consensus)

    pt = sub.add_parser("build-stress", help="Build majority-contagion sheets from gold + silver truth")
    pt.add_argument("--work", default=str(DEFAULT_WORK))
    pt.add_argument("--axis", default="subject_type")
    pt.add_argument("--count", type=int, default=20)
    pt.set_defaults(func=cmd_build_stress)

    prep = sub.add_parser("report", help="Score runs and emit markdown report")
    prep.add_argument("--work", default=str(DEFAULT_WORK))
    prep.add_argument("--out", default=None)
    prep.set_defaults(func=cmd_report)

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()

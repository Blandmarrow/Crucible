"""Shared vision-LLM batching contract for M13 Phases 3–5.

Extracted from the Phase 1 measurement harness (`backend/scripts/attribute_trials.py`,
report in `backend/scripts/attribute_trials_report.md`) so the Phase 3 attribute batch
tagger, Phase 4 `visual_audit`, and Phase 5 `view_training_samples` all share one
tested implementation:

- Two-point `vision_probe` regime classification (`512 px` + `max_image_px`):
  - `tok_hi <= 450` -> `low_ceiling` (`1x1`)
  - `tok_hi / tok_512 <= 1.20` -> `flat_cost` (`contact_sheet` -> `sheet_2x2`)
  - else -> `area_scaled` (`multi_part` `4x1` @ `512 px`)
- Aspect-bucketed batch packing (`pack_batches`) and pure-Pillow aspect-matched
  contact sheets (`build_contact_sheet`) with dedicated header strips (`A1..C3`)
  strictly above image pixels.
- Multi-part (`N x 1`) message assembly (`build_messages`), keyed JSON prompt +
  strict `json_schema` retry payload, thinking-prefix stripping, and strict
  out-of-vocabulary (OOV) rejection at parse time.

Pure Python + Pillow (no torch, no router imports). Every PIL image is opened through
`backend.ml.image_utils.open_rgb` (EXIF-transposed) and closed in `finally`.
"""
from __future__ import annotations

import base64
from collections.abc import Sequence
from dataclasses import dataclass
import io
import json
from pathlib import Path
import re
import statistics
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from backend.ml.image_utils import open_rgb
from backend.ml.openai_compat_captioner import encode_data_url
from backend.ml.yes_no_logprobs import _marker_cut, answer_after_thinking
from backend.services.analyst_images import MIN_MEASURED_IMAGE_TOKENS, image_part

# Two-point vision_probe classifier thresholds (validated 5/5 in Phase 1).
LOW_CEILING_MAX_TOKENS = 450
FLAT_COST_RATIO_MAX = 1.20
TWO_POINT_BASE_PX = 512

# Retry multiplier on `finish_reason == "length"` cutoffs.
RETRY_CAP_FACTOR = 4

# Default vision sizing for batched tagging.
DEFAULT_CELL_PX = 512
DEFAULT_SHEET_PX = 1024
DEFAULT_MULTI_N = 4

ARMS = ("1x1", "multi_part", "sheet_2x2", "sheet_3x3")
BATCH_MODES = ("auto", "1x1", "multi_part", "sheet_2x2", "sheet_3x3")
VISION_REGIMES = ("low_ceiling", "flat_cost", "area_scaled", "single_point", "unmeasured")
RECOMMENDED_MODES = ("1x1", "multi_part", "contact_sheet")
AUDIT_VERDICTS = ("keep", "drop", "flag_retag")

_DEFAULT_AUDIT_GOAL = (
    "High-quality LoRA training frames: crisp, clear subject or scenery, "
    "no heavy motion blur, compression artifacts, large subtitles/watermarks, or "
    "nearly blank/unusable transition frames."
)

# Hardcoded pattern: stdlib `re` is safe (cannot backtrack catastrophically).
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


# ── Geometry, aspect bucketing & batch packing ─────────────────────────────────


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


def arm_geometry(arm: str, multi_n: int = DEFAULT_MULTI_N) -> tuple[int, int, int]:
    """Return `(batch_size, cols, rows)` for a concrete batch arm."""
    if arm == "1x1":
        return 1, 1, 1
    if arm == "multi_part":
        n = max(2, multi_n)
        return n, 1, n
    if arm == "sheet_2x2":
        return 4, 2, 2
    if arm == "sheet_3x3":
        return 9, 3, 3
    raise ValueError(f"Unknown batch arm: {arm!r}")


def pack_batches(
    items: list[dict[str, Any]],
    batch_size: int,
    *,
    group_by_aspect: bool = True,
) -> list[list[dict[str, Any]]]:
    """Pack items into batches of at most `batch_size`. When `group_by_aspect` is True
    (contact sheets), items are bucketed by aspect ratio first so cells inside each sheet
    share a tight aspect ratio and waste minimal pixels."""
    if batch_size <= 1:
        return [[it] for it in items]
    if not group_by_aspect:
        return [items[i:i + batch_size] for i in range(0, len(items), batch_size)]
    buckets: dict[str, list[dict[str, Any]]] = {"landscape": [], "square": [], "portrait": []}
    for it in items:
        b = it.get("aspect_bucket") or aspect_bucket(it.get("width"), it.get("height"))
        buckets.setdefault(b, []).append(it)
    out: list[list[dict[str, Any]]] = []
    for b in ("landscape", "square", "portrait"):
        grp = buckets.get(b, [])
        for i in range(0, len(grp), batch_size):
            out.append(grp[i:i + batch_size])
    return out


# ── Two-point vision_probe regime classifier ───────────────────────────────────


@dataclass(frozen=True)
class VisionRegime:
    regime: str          # "low_ceiling" | "flat_cost" | "area_scaled" | "single_point" | "unmeasured"
    recommended: str     # "1x1" | "multi_part" | "contact_sheet"
    tok_512: int
    tok_hi: int
    px_hi: int
    ratio: float
    reason: str


def classify_vision_regime(tok_512: int, tok_hi: int, px_hi: int) -> VisionRegime:
    """Classify a model's vision encoder from a two-point probe (`512 px` and `px_hi > 512`)
    into its default batching mode for M13 Phases 3–5."""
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
    if px_hi <= TWO_POINT_BASE_PX:
        return VisionRegime(
            regime="single_point",
            recommended="1x1",
            tok_512=tok_512,
            tok_hi=tok_hi,
            px_hi=px_hi,
            ratio=ratio,
            reason=(
                f"Second probe point ({px_hi} px) is not above {TWO_POINT_BASE_PX} px; "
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


def resolve_batch_mode(requested_mode: str, provider: object | None, model: str | None) -> str:
    """Resolve `"auto"` (or a concrete batch arm) into one of `ARMS` (`1x1`, `multi_part`,
    `sheet_2x2`, `sheet_3x3`). `sheet_3x3` is never auto-selected."""
    mode = (requested_mode or "auto").strip()
    if mode in ARMS:
        return mode
    if mode != "auto":
        raise ValueError(f"Unknown batch_mode: {requested_mode!r}")
    stored = getattr(provider, "vision_probe", None) if provider is not None else None
    entry = stored.get(model) if (isinstance(stored, dict) and model) else None
    rec = entry.get("recommended_batch_mode") if isinstance(entry, dict) else None
    if rec == "contact_sheet":
        return "sheet_2x2"
    if rec == "multi_part":
        return "multi_part"
    return "1x1"


# ── Aspect-matched contact sheet & multi-part builders (pure Pillow) ───────────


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
    paths: Sequence[str],
    cols: int,
    rows: int,
    *,
    sheet_px: int = DEFAULT_SHEET_PX,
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
                draw.text(
                    (x0 + 8, y0 + max(2, (hdr - int(hdr * 0.72)) // 2)),
                    label,
                    fill=(255, 255, 255),
                    font=font,
                )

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


def encode_multi_part_urls(
    paths: Sequence[str],
    *,
    max_px: int = DEFAULT_CELL_PX,
    lossless: bool = False,
) -> list[str]:
    """Encode each path in `paths` as a data URL downscaled to `max_px`.

    When `lossless=True`, opens via `open_rgb`, thumbnails with `LANCZOS`, and encodes
    as lossless PNG (`compress_level=1`) so artifact-sensitive checks inspect real pixels.
    When `lossless=False`, delegates to `encode_data_url` (JPEG q=90).
    """
    if not lossless:
        return [encode_data_url(p, max_px) for p in paths]
    max_side = max(1, int(max_px))
    urls: list[str] = []
    for p in paths:
        im = open_rgb(p)
        try:
            if max(im.width, im.height) > max_side:
                ratio = max_side / max(im.width, im.height)
                im.thumbnail(
                    (max(1, int(im.width * ratio)), max(1, int(im.height * ratio))),
                    Image.Resampling.LANCZOS,
                )
            buf = io.BytesIO()
            im.save(buf, format="PNG", compress_level=1)
        finally:
            im.close()
        urls.append("data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"))
    return urls


# ── Rubric normalization, prompts & strict JSON Schema builders ────────────────


def rubric_from_axes(axes: Sequence[dict[str, Any] | object]) -> dict[str, Any]:
    """Convert `AttributeAxis` ORM rows or frozen `axes_snapshot` dicts into the canonical
    rubric shape expected by `build_prompt`, `build_json_schema`, and
    `parse_structured_response`."""
    normalized: list[dict[str, Any]] = []
    for ax in axes:
        if isinstance(ax, dict):
            key = ax["key"]
            display_name = ax.get("display_name") or key
            kind = ax["kind"]
            raw_vals = ax.get("allowed_values") if "allowed_values" in ax else ax.get("values", [])
            rubric_note = (ax.get("rubric") or "").strip()
        else:
            key = getattr(ax, "key")
            display_name = getattr(ax, "display_name", "") or key
            kind = getattr(ax, "kind")
            raw_vals = getattr(ax, "allowed_values", None) or []
            rubric_note = (getattr(ax, "rubric", "") or "").strip()
        vals = [
            {
                "key": v["key"],
                "label": v.get("label", ""),
                "desc": v.get("desc", ""),
            }
            for v in raw_vals
            if isinstance(v, dict) and v.get("key")
        ]
        normalized.append({
            "key": key,
            "display_name": display_name,
            "kind": kind,
            "values": vals,
            "rubric": rubric_note,
        })
    return {"axes": normalized}


def _axis_allowed(rubric: dict[str, Any]) -> dict[str, tuple[str, list[str]]]:
    out: dict[str, tuple[str, list[str]]] = {}
    for ax in rubric["axes"]:
        raw_vals = ax.get("values") if "values" in ax else ax.get("allowed_values", [])
        out[ax["key"]] = (ax["kind"], [v["key"] for v in raw_vals])
    return out


def _rubric_text(rubric: dict[str, Any], *, include_uncertain: bool = False) -> str:
    lines = ["Classify using ONLY these exact keys and allowed values:"]
    for ax in rubric["axes"]:
        kind_note = (
            "choose exactly ONE value"
            if ax["kind"] == "single"
            else "JSON list of 0 or more values"
        )
        raw_vals = ax.get("values") if "values" in ax else ax.get("allowed_values", [])
        parts = []
        for v in raw_vals:
            desc = (v.get("desc") or "").strip()
            parts.append(f'"{v["key"]}" ({desc})' if desc else f'"{v["key"]}"')
        vals = "; ".join(parts)
        line = f'- "{ax["key"]}" ({kind_note}): {vals}'
        extra_note = (ax.get("rubric") or "").strip()
        if extra_note:
            line += f" | Guidance: {extra_note}"
        lines.append(line)
    if include_uncertain:
        lines.append(
            '- "uncertain" (boolean): true if any axis is genuinely hard to tell due to small detail, '
            "occlusion, or ambiguity; otherwise false."
        )
    return "\n".join(lines)


def build_prompt(
    rubric: dict[str, Any],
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
        goal = rubric.get("audit_goal") or _DEFAULT_AUDIT_GOAL
        item_spec = (
            f"Dataset goal: {goal}\n"
            'For each image, return {"verdict": "keep" | "drop" | "flag_retag", "reason": "<under 12 words>"}.\n'
            '- "keep": clean, sharp, on-goal image suitable for training.\n'
            '- "drop": unusable outlier (heavy blur, severe artifact, large watermark/text card, blank/corrupted, or clearly off-goal).\n'
            '- "flag_retag": usable image but visually tricky or borderline.\n'
            "Do not drop images for artistic style or content sensitivity unless the dataset goal explicitly forbids it."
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
    rubric: dict[str, Any],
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
            raw_vals = ax.get("values") if "values" in ax else ax.get("allowed_values", [])
            allowed = [v["key"] for v in raw_vals]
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
    urls: Sequence[str],
    cell_keys: list[str] | None,
    system_prompt: str,
    user_prompt: str,
    *,
    arm: str,
) -> list[dict[str, Any]]:
    """Assemble OpenAI chat messages matching Crucible's image-before-text convention."""
    if arm == "multi_part":
        if cell_keys is None or len(urls) != len(cell_keys):
            raise ValueError("multi_part requires matching urls and cell_keys")
        parts: list[dict[str, Any]] = []
        for key, url in zip(cell_keys, urls):
            parts.append({"type": "text", "text": f"Image {key}:"})
            parts.append(image_part(url))
        parts.append({"type": "text", "text": user_prompt})
    else:
        if len(urls) != 1:
            raise ValueError(f"arm {arm!r} expects exactly 1 image URL, got {len(urls)}")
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
        inner = (
            text[open_idx + len("<think>"):close_idx]
            if (open_idx != -1 and open_idx < close_idx)
            else text[:close_idx]
        )
        if inner.strip():
            return True
    elif "<think>" in text:
        return True
    cut = _marker_cut(text)
    if cut is not None and cut[1]:
        return True
    return False


def extract_json_object(raw_content: str) -> tuple[dict[str, Any] | None, str | None]:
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
    rubric: dict[str, Any],
    *,
    task: str,
    include_uncertain: bool,
) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """Validate one cell's dict against `rubric` or `visual_audit`.
    Strictly rejects any out-of-vocabulary (OOV) value so freeform model text never
    enters stored attributes. Returns `(clean_item_or_None, errors, oov_fields)`."""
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
    rubric: dict[str, Any],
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
        clean, errs, oov = _validate_item(
            obj, rubric, task=task, include_uncertain=include_uncertain
        )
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

    cells: dict[str, dict[str, Any]] = {}
    cell_errors: dict[str, list[str]] = {}
    all_oov: list[str] = []
    for up, orig in expected_by_upper.items():
        if up not in upper_map:
            cell_errors[orig] = ["missing_cell"]
            continue
        clean, errs, oov = _validate_item(
            upper_map[up], rubric, task=task, include_uncertain=include_uncertain
        )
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

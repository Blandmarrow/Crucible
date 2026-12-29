import json
import re
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from PIL import Image, ImageOps

from backend.services.comfy_metadata import COMFY_PARSER_VERSION, parse_comfy_prompt
from backend.utils import image_save_kwargs, is_lossless_webp


def _save_kwargs(dest_path: str, src_path: str | None = None) -> dict:
    """PIL save() kwargs for an in-place save, keyed off the file extension.

    JPEG destinations get quality=95 + no chroma subsampling, and WebP destinations
    preserve lossless encoding when ``src_path`` is a lossless WebP (otherwise
    quality=95, method=6), via ``utils.image_save_kwargs`` so re-encoding on
    resize/crop doesn't silently drop to Pillow's lossy defaults (JPEG 75 / WebP 80).
    Other formats keep their defaults. Deliberately keyed on the existing suffix —
    these are in-place saves whose filename is recorded in the DB, so the extension
    must not change.
    """
    ext = Path(dest_path).suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return image_save_kwargs("JPEG")
    if ext == ".webp":
        lossless = is_lossless_webp(src_path) if src_path else False
        return image_save_kwargs("WEBP", lossless_webp=lossless)
    return {}


RESAMPLE_MAP = {
    "LANCZOS": Image.Resampling.LANCZOS,
    "BICUBIC": Image.Resampling.BICUBIC,
    "NEAREST": Image.Resampling.NEAREST,
    "BILINEAR": Image.Resampling.BILINEAR,
}


def _open_safe(path: str) -> Image.Image:
    return _safe_from(Image.open(path))


def _safe_from(img: Image.Image) -> Image.Image:
    """`_open_safe`'s gate for an image already opened: a new, transposed image."""
    img = ImageOps.exif_transpose(img)  # respect EXIF rotation
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    return img


def _parse_a1111_params(text: str) -> dict:
    """Parse Automatic1111 / AUTOMATIC1111 generation parameters string."""
    result: dict = {"source": "a1111", "raw": text}

    # Split on "Negative prompt:" — case-insensitive, handles \r\n, matches at
    # start-of-string or after a newline so the separator itself is consumed.
    neg_split = re.split(
        r"(?:^|\r?\n)Negative prompt:\s*",
        text,
        maxsplit=1,
        flags=re.IGNORECASE | re.MULTILINE,
    )

    prompt = neg_split[0].strip()
    if prompt:
        result["prompt"] = prompt

    if len(neg_split) > 1:
        remainder = neg_split[1]
        # The negative prompt ends at the param line that starts with "Steps:"
        param_line_match = re.search(r"\r?\nSteps:", remainder, re.IGNORECASE)
        if param_line_match:
            result["negative_prompt"] = remainder[: param_line_match.start()].strip()
            param_text = remainder[param_line_match.start():]
        else:
            result["negative_prompt"] = remainder.strip()
            param_text = ""
    else:
        # No negative prompt — the prompt part may contain a trailing param line
        param_line_match = re.search(r"\r?\nSteps:", neg_split[0], re.IGNORECASE)
        if param_line_match:
            result["prompt"] = neg_split[0][: param_line_match.start()].strip()
            param_text = neg_split[0][param_line_match.start():]
        else:
            param_text = ""

    for match in re.finditer(r"([\w][\w\s]+?):\s*([^,\n]+)", param_text):
        key = match.group(1).strip().lower().replace(" ", "_")
        val = match.group(2).strip()
        if key == "steps":
            try:
                result["steps"] = int(val)
            except ValueError:
                pass
        elif key == "cfg_scale":
            try:
                result["cfg_scale"] = float(val)
            except ValueError:
                pass
        elif key == "seed":
            try:
                result["seed"] = int(val)
            except ValueError:
                pass
        elif key in ("sampler", "sampler_name"):
            result["sampler"] = val
        elif key == "model":
            result["model"] = val
        elif key == "model_hash":
            result["model_hash"] = val
        elif key == "size":
            result["size"] = val
        elif key == "vae":
            result["vae"] = val

    return result


def extract_generation_metadata(path: str) -> dict | None:
    """Extract AI generation parameters from PNG text chunks or EXIF."""
    try:
        img = Image.open(path)
    except Exception:
        return None
    return _generation_metadata(img, getattr(img, "info", {}) or {})


def _generation_metadata(img: Image.Image, info: dict) -> dict | None:
    """`extract_generation_metadata`'s body, for an image already open.

    `info` is the text chunks as the *unloaded* file shows them, which is what
    the checks below have always seen. On a PNG, `_getexif()` at the end loads
    the whole image, and that load can add chunks that follow the pixel data, so
    a caller that has already loaded `img` must pass a copy taken before.
    """
    # A1111 / sd-webui style
    if "parameters" in info:
        raw = info["parameters"]
        if isinstance(raw, str) and raw.strip():
            return _parse_a1111_params(raw)

    # ComfyUI stores workflow JSON + prompt JSON
    if "workflow" in info or "prompt" in info:
        result: dict = {"source": "comfyui"}
        if "workflow" in info:
            try:
                result["comfyui_workflow"] = json.loads(info["workflow"])
            except Exception:
                result["raw"] = info["workflow"]
        if "prompt" in info:
            try:
                result.update(parse_comfy_prompt(json.loads(info["prompt"])))
            except Exception:
                pass
        if len(result) <= 1:
            return None
        # Every ComfyUI result carries the parser's version, workflow-only ones
        # included, so a re-read knows what wrote it (comfy_metadata.needs_reparse).
        result["parser_version"] = COMFY_PARSER_VERSION
        return result

    # Generic "Comment" text chunk (used by some tools)
    if "Comment" in info:
        comment = info["Comment"]
        if isinstance(comment, str) and comment.strip():
            try:
                parsed = json.loads(comment)
                if isinstance(parsed, dict):
                    return {"source": "unknown", "raw": comment, **parsed}
            except Exception:
                pass
            return {"source": "unknown", "raw": comment}

    # EXIF UserComment (tag 37510) — some tools write here
    try:
        exif = img._getexif() or {}
        user_comment = exif.get(37510)
        if user_comment:
            if isinstance(user_comment, bytes):
                # Strip EXIF ASCII/Unicode header prefix if present
                user_comment = user_comment.decode("utf-8", errors="replace").lstrip("\x00")
            if user_comment.strip():
                if "Steps:" in user_comment:
                    return _parse_a1111_params(user_comment)
                return {"source": "unknown", "raw": user_comment.strip()}
    except Exception:
        pass

    return None


# --- Source & license provenance capture -----------------------------------
#
# Both helpers return a dict of Image provenance columns (or None), and are
# called from the ingest executor hop — never on the event loop. Values are
# only ever used to fill fields the caller has not already set: request-supplied
# provenance wins, then the sidecar, then EXIF (see _ingest_file_sync).

_EXIF_ARTIST = 315
_EXIF_COPYRIGHT = 33432
# PNG has no EXIF Artist/Copyright; the equivalents are tEXt chunks, read from
# `img.info` exactly as extract_generation_metadata does a few functions above.
_PNG_ATTRIBUTION_KEYS = ("Author", "Artist", "Copyright", "Attribution")


def extract_embedded_provenance(path: str) -> dict | None:
    """Read embedded attribution into an `attribution` string.

    EXIF Artist (315) / Copyright (33432) for JPEG/TIFF, and the `Author` /
    `Copyright` PNG tEXt chunks for PNG — a PNG carries no EXIF Artist tag at all,
    so reading only EXIF silently captured nothing for the most common format here.

    Deliberately never sets `license`: a copyright notice is a rights *assertion*,
    not a license id, and guessing one would put unverified images into the
    commercial-use bucket. Returns None when nothing is present.
    """
    try:
        with Image.open(path) as img:
            return _embedded_provenance(img)
    except Exception:
        return None


def _embedded_provenance(img: Image.Image) -> dict | None:
    """`extract_embedded_provenance`'s body, for an image already open.

    The tEXt keys are read *after* `getexif()`, which on a PNG loads the whole
    image and with it any chunks that follow the pixel data. That is the order
    this has always read them in.
    """
    def _clean(v) -> str:
        if isinstance(v, bytes):
            v = v.decode("utf-8", errors="replace")
        return str(v).replace("\x00", "").strip() if v else ""

    parts: list[str] = []
    try:
        exif = img.getexif() or {}
        parts = [_clean(exif.get(_EXIF_ARTIST)), _clean(exif.get(_EXIF_COPYRIGHT))]
        info = img.info or {}
        parts += [_clean(info.get(k)) for k in _PNG_ATTRIBUTION_KEYS]
    except Exception:
        return None

    parts = [p for p in parts if p]
    if not parts:
        return None
    return {"attribution": " — ".join(dict.fromkeys(parts))}


# gallery-dl / Grabber sidecar keys, in precedence order per target field.
# source_url prefers the citable *page* over the direct file: a `file_url` is
# routinely a signed, rotating CDN blob that is dead by the time anyone reads
# CREDITS.md, while post_url/page_url identify the post permanently.
_SIDECAR_KEYS: dict[str, tuple[str, ...]] = {
    "source_url": ("post_url", "page_url", "source", "url", "file_url"),
    "attribution": ("author", "uploader", "artist", "creator", "owner", "user"),
    "license": ("license", "license_name", "rights"),
}
# Keys that identify the site rather than the post.
_SOURCE_NAME_KEYS = ("category", "site", "service", "subcategory")

# Every key that makes a JSON file recognisable as a provenance sidecar.
_RECOGNISED_SIDECAR_KEYS = frozenset(
    k for keys in _SIDECAR_KEYS.values() for k in keys
) | frozenset(_SOURCE_NAME_KEYS)

# A provenance sidecar is a few KB of scraper metadata. Anything larger is some
# other JSON file that happens to share the stem, and read_text()-ing it would
# pull an arbitrary amount of the user's disk into an executor hop and then into
# a DB column.
_SIDECAR_MAX_BYTES = 256 * 1024


def _sidecar_str(payload: dict, keys: tuple[str, ...]) -> str:
    """First non-empty value among `keys`; dicts are probed for a name-ish field."""
    for k in keys:
        v = payload.get(k)
        if isinstance(v, dict):  # gallery-dl nests {"user": {"name": ...}}
            v = v.get("name") or v.get("username") or v.get("title") or ""
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def read_provenance_sidecar(image_path: Path | str) -> dict | None:
    """Read a scraper sidecar (gallery-dl style) into provenance fields.

    Both layouts are accepted, in this order: `pic.png.json` (filename + `.json`,
    what gallery-dl's metadata postprocessor writes by default) and `pic.json`
    (extension replaced). Checking only one silently skips half the real-world
    scrape folders.

    Known keys map onto source_name/source_url/attribution/license; the whole raw
    payload is kept under `source_meta` so nothing in the long tail (post id,
    scrape date, tags) is lost. Unparseable, non-object, oversized or
    unrecognisable JSON returns None rather than raising — a bad sidecar must
    never fail an import, and an unrelated one must never be adopted as
    provenance.

    The `pic.json` layout is only accepted when the payload carries at least one
    recognised provenance key, because that name is ambiguous: a ComfyUI
    `workflow.json` sits next to `workflow.png`, a project `metadata.json` next to
    `metadata.jpg`, and one `12345.json` is claimed by both `12345.png` and
    `12345.jpg`. The `pic.png.json` layout keeps the filename's extension, so it
    is unambiguous and is accepted as-is.
    """
    from backend.licenses import normalize_license

    src = Path(image_path)
    exact = src.with_name(src.name + ".json")
    ambiguous = src.with_suffix(".json")
    side = next((p for p in (exact, ambiguous) if p.exists()), None)
    if side is None:
        return None
    try:
        if side.stat().st_size > _SIDECAR_MAX_BYTES:
            return None
        payload = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if side == ambiguous and not (_RECOGNISED_SIDECAR_KEYS & payload.keys()):
        return None

    out: dict = {}
    source_name = _sidecar_str(payload, _SOURCE_NAME_KEYS)
    if source_name:
        out["source_name"] = source_name
    for field, keys in _SIDECAR_KEYS.items():
        value = _sidecar_str(payload, keys)
        if value:
            out[field] = value
    if "license" in out:
        # Unrecognised strings survive as other:<raw> instead of being dropped.
        out["license"] = normalize_license(out["license"])
        if not out["license"]:
            del out["license"]
    out["source_meta"] = payload
    return out


def temp_sibling(path: Path, tag: str) -> Path:
    """A temp file beside `path` for a write that is swapped or renamed in later.

    Keeps the suffix, because the encoders key on it (`_save_kwargs`,
    `normalize_image_format`). Carries a random token because the images folder
    is the user's: a fixed `{stem}_croptmp{suffix}` can be another registered
    image's name — a stray from an earlier crash that a rescan adopted — which
    the write would overwrite and then swap away, or a failure would unlink.
    """
    return path.with_name(f"{path.stem}_{tag}_{uuid4().hex[:8]}{path.suffix}")


def _measure(img: Image.Image, path: str) -> dict:
    """The row fields an ingested file gets from its decoded pixels, or {} on failure.

    `{}` rather than a raise, so a file whose pHash or stat fails still ingests
    with those columns NULL: the behaviour `get_image_info` always had.
    """
    import imagehash  # lazy: pulls scipy/PyWavelets; keep out of the module import graph

    try:
        return {
            "width": img.width,
            "height": img.height,
            "format": img.format or Path(path).suffix.lstrip(".").upper(),
            "file_size_bytes": Path(path).stat().st_size,
            "phash": str(imagehash.phash(img)),
        }
    except Exception:
        return {}


def get_image_info(path: str) -> dict:
    try:
        img = _open_safe(path)
    except Exception:
        return {}
    return _measure(img, path)


def _save_thumbnail(img: Image.Image, dest_path: str, size: int) -> None:
    """Shrink `img` in place and write it as the WEBP thumbnail."""
    img.thumbnail((size, size), Image.Resampling.LANCZOS)
    Path(dest_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(dest_path, "WEBP", quality=85)


def generate_thumbnail(src_path: str, dest_path: str, size: int = 256) -> None:
    _save_thumbnail(_open_safe(src_path), dest_path, size)


class IngestRead(NamedTuple):
    """What `decode_for_ingest` reads from a file."""

    info: dict
    gen_meta: dict | None
    embedded_provenance: dict | None


def decode_for_ingest(src_path: str, thumb_path: str, size: int = 256) -> IngestRead:
    """Everything an ingest reads from a file's pixels and headers, from one open (M10 T3).

    The same as calling `get_image_info`, `generate_thumbnail`,
    `extract_generation_metadata` and `extract_embedded_provenance` in turn.
    Those open the file once each, and on a PNG every one of them decoded all of
    its pixels: `exif_transpose` (inside `_open_safe`) and both metadata readers
    call `getexif()`, which loads a PNG to look for an eXIf chunk after the
    pixel data. A 4096px PNG was decoded four times. Here it is decoded once and
    every reader shares the loaded image. A JPEG keeps its EXIF in the header,
    so its readers never decoded, and it goes from two decodes to one.

    The results are the same as the four calls':
    - The metadata reader gets the text chunks of the unloaded file, which is
      what it always saw (`_generation_metadata`), and the attribution reader
      reads them after `getexif()`, as it always did.
    - `_safe_from` hands back a loaded image (`exif_transpose` returns a
      transpose or a `copy()`), so `thumbnail()` never took JPEG draft mode on a
      fresh open either, and the pixels are the ones each call decoded.
    - It fails the same way. An undecodable file raises from the open, as
      `generate_thumbnail` did, while a failed pHash or stat still gives `{}`
      and a thumbnail. The pHash is taken first because `thumbnail()` shrinks
      the image in place.

    `raw` is closed as soon as the transposed copy exists, so peak memory stays
    one decoded image, as it was.
    """
    raw = Image.open(src_path)
    try:
        gen_meta = _generation_metadata(raw, dict(getattr(raw, "info", {}) or {}))
        embedded = _embedded_provenance(raw)
        img = _safe_from(raw)
    finally:
        raw.close()
    try:
        info = _measure(img, src_path)
        _save_thumbnail(img, thumb_path, size)
    finally:
        img.close()
    return IngestRead(info, gen_meta, embedded)


def _save_measured(img: Image.Image, dest_path: str, *, src_path: str | None = None) -> dict:
    """Save ``img`` to ``dest_path`` and describe what was written.

    The row fields an in-place edit must refresh — geometry, format, size and
    pHash — measured from the output itself, so a resized or cropped image never
    keeps the pre-edit ``file_size_bytes``/``phash`` (GPT-016). The pHash comes
    from the in-memory pixels, before the save, matching every other derivative.
    ``_save_kwargs`` inspects ``src_path`` before saving ``dest_path`` so an
    in-place lossless WebP overwrite still sees the source header.
    """
    import imagehash  # lazy: pulls scipy/PyWavelets; keep out of the module import graph

    phash_str = str(imagehash.phash(img))
    save_kwargs = _save_kwargs(dest_path, src_path)
    img.save(dest_path, **save_kwargs)
    return {
        "width": img.width,
        "height": img.height,
        "format": Path(dest_path).suffix.lstrip(".").upper(),
        "file_size_bytes": Path(dest_path).stat().st_size,
        "phash": phash_str,
    }


def resize_image(
    src_path: str,
    dest_path: str,
    width: int | None = None,
    height: int | None = None,
    scale: float | None = None,
    maintain_ar: bool = True,
    resample: str = "LANCZOS",
) -> dict:
    """Resize ``src_path`` into ``dest_path``; returns ``_save_measured``'s dict.

    Callers write to a temp file and swap it over the original only after the
    row is staged (`routers/images.py`, PM-013), so a failure anywhere here
    leaves the original untouched.
    """
    img = _open_safe(src_path)
    orig_w, orig_h = img.width, img.height
    resampler = RESAMPLE_MAP.get(resample, Image.Resampling.LANCZOS)

    if scale is not None:
        new_w = int(orig_w * scale)
        new_h = int(orig_h * scale)
    elif width and height:
        if maintain_ar:
            ratio = min(width / orig_w, height / orig_h)
            new_w = int(orig_w * ratio)
            new_h = int(orig_h * ratio)
        else:
            new_w, new_h = width, height
    elif width:
        new_w = width
        new_h = int(orig_h * (width / orig_w)) if maintain_ar else orig_h
    elif height:
        new_h = height
        new_w = int(orig_w * (height / orig_h)) if maintain_ar else orig_w
    else:
        raise ValueError("Provide width, height, or scale")
    # Every branch above floors, so a positive request can still round a side
    # to 0 (a 100x1 image at scale 0.5) and Pillow would raise. Keep a 1 px
    # floor instead: the caller asked for a smaller image, and this is the
    # smallest one there is (GPT-020).
    new_w, new_h = max(1, new_w), max(1, new_h)

    resized = img.resize((new_w, new_h), resampler)
    img.close()
    return _save_measured(resized, dest_path, src_path=src_path)


def crop_image_to_dest(
    src_path: str,
    dest_path: str,
    x: int,
    y: int,
    width: int,
    height: int,
    output_width: int | None = None,
    output_height: int | None = None,
) -> dict:
    img = _open_safe(src_path)
    cropped = img.crop((x, y, x + width, y + height))
    img.close()
    if output_width is not None and output_height is not None:
        cropped = cropped.resize((output_width, output_height), Image.Resampling.LANCZOS)
    elif output_width is not None:
        # A 1 px floor on the derived side, like resize_image's: a 100x1 crop
        # scaled to width 10 rounds its height to 0, and Pillow raises.
        oh = max(1, round(cropped.height * (output_width / cropped.width)))
        cropped = cropped.resize((output_width, oh), Image.Resampling.LANCZOS)
    elif output_height is not None:
        ow = max(1, round(cropped.width * (output_height / cropped.height)))
        cropped = cropped.resize((ow, output_height), Image.Resampling.LANCZOS)
    return _save_measured(cropped, dest_path, src_path=src_path)


def aspect_crop_rect(
    path: str, target_ar: float, strategy: str = "center"
) -> tuple[tuple[int, int, int, int], tuple[int, int]]:
    """The rectangle that crops ``path`` to ``target_ar``, without writing anything.

    Returns ``(rect, orig_size)``: the crop rectangle ``(x, y, w, h)`` and the
    pre-crop ``(w, h)``, both in the EXIF-transposed frame (``_open_safe``) that
    detection coordinates and ``crop_image_to_dest`` share. Pure, so
    ``routers/images.py::batch_crop`` can remap detections *before* the pixels
    change (GPT-010) and then crop through ``crop_image_to_dest``.
    """
    img = _open_safe(path)
    orig_w, orig_h = img.width, img.height
    img.close()
    current_ar = orig_w / orig_h

    # A 1 px floor, like resize_image's: a ratio far from the image's own (a
    # 100x2 image cropped to 1:1000) floors the short side to 0.
    if current_ar > target_ar:
        new_w = max(1, int(orig_h * target_ar))
        new_h = orig_h
    else:
        new_w = orig_w
        new_h = max(1, int(orig_w / target_ar))

    if strategy == "center":
        x = (orig_w - new_w) // 2
        y = (orig_h - new_h) // 2
    else:
        x, y = 0, 0
    return (x, y, new_w, new_h), (orig_w, orig_h)


def convert_and_save(src_path: str, dest_path: str, fmt: str = "PNG", quality: int = 95) -> None:
    img = _open_safe(src_path)
    if fmt.upper() == "JPEG" and img.mode == "RGBA":
        img = img.convert("RGB")
    img.save(dest_path, fmt.upper(), quality=quality)

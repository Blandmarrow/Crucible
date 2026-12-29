import asyncio
from datetime import datetime, timezone
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image as PilImage, ImageOps
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.licenses import (
    OTHER_PREFIX,
    allows_commercial,
    license_info,
    license_label,
    resolve_provenance,
)
from backend.models import (
    BackgroundJob,
    ChatImageSet,
    Dataset,
    DatasetBranch,
    DatasetExport,
    DatasetVersion,
    Image,
    VersionImageState,
)
from backend.models.detection import Detection
from backend.services import attribute_service, detection_service, image_set_service, version_service
from backend.services.label_service import label_filter_clause
from backend.utils import (
    FileInUseError,
    chunked,
    is_locked_error,
    is_lossless_webp,
    replace_retrying,
    require_free_space,
    safe_external_url,
)
from backend.workers.job_queue import job_queue

logger = logging.getLogger(__name__)

# Only the columns the export loop actually reads — avoids loading multi-MB blob fields
_EXPORT_COLS = (
    Image.id,
    Image.file_path,
    Image.filename,
    Image.subfolder,
    Image.caption_text,
    Image.aesthetic_score,
    Image.quality_flags,
    Image.style_similarity_score,
    # Provenance: resolved against the parent Dataset (fetched once, by the
    # dataset_id the loop is called with) for the manifests and license filters.
    Image.source_name,
    Image.source_url,
    Image.license,
    Image.attribution,
    # Only read by the disk-space preflight below.
    Image.file_size_bytes,
)


def _caption_text(img: Any) -> str:
    return img.caption_text or ""


def _is_excluded(
    img: Any,
    aesthetic_min: float | None,
    captioned_only: bool,
    exclude_flags: list[str],
    style_sim_min: float | None,
    license_filter: list[str] | None = None,
    commercial_only: bool = False,
    exclude_unlicensed: bool = False,
    exclude_no_derivatives: bool = False,
    effective_license: str = "",
) -> bool:
    if aesthetic_min is not None and (img.aesthetic_score is None or img.aesthetic_score < aesthetic_min):
        return True
    if captioned_only and not img.caption_text:
        return True
    if exclude_flags:
        flags = img.quality_flags or {}
        if any(flags.get(f) for f in exclude_flags):
            return True
    if style_sim_min is not None and (img.style_similarity_score is None or img.style_similarity_score < style_sim_min):
        return True
    # License filters run on the *effective* license (image over dataset default).
    # commercial_only is conservative: unknown rights are treated as "no".
    # exclude_unlicensed is separate from license_filter on purpose: the filter is
    # an allowlist of known ids, so using it to express "has any license" would
    # also drop every `other:<free text>` license, which *is* a recorded license.
    if exclude_unlicensed and not effective_license:
        return True
    if license_filter and effective_license not in license_filter:
        return True
    if commercial_only and not allows_commercial(effective_license):
        return True
    # An export ships resized/cropped/re-encoded copies, which is precisely what a
    # no-derivatives license forbids redistributing. Unlike commercial_only this is
    # *not* conservative about unknowns: only a license known to be ND is dropped,
    # so an `other:` free-text license is not silently excluded.
    if exclude_no_derivatives and license_info(effective_license).no_derivatives:
        return True
    return False


def _unique_stem(stem: str, used: set[str]) -> str:
    """Return a stem not already in ``used``, adding ``_001``, ``_002``, … on collision.

    Mutates ``used`` (adds the chosen stem). Deliberately **not**
    ``utils.unique_filename``: that also probes the filesystem, which would rename
    every file on a re-export into the same directory. This guards only against
    collisions *within one export run* so an image, its caption sidecar, and its
    mask stay a consistent triple even when two source images share a stem (e.g.
    ``same.png`` and ``same.jpg``).
    """
    if stem not in used:
        used.add(stem)
        return stem
    i = 1
    while True:
        cand = f"{stem}_{i:03d}"
        if cand not in used:
            used.add(cand)
            return cand
        i += 1


_EXPORT_FORMAT_ALIASES = {"JPG": "JPEG", "JFIF": "JPEG", "TIF": "TIFF"}


def _prepare_for_jpeg(img: PilImage.Image) -> PilImage.Image:
    """Convert an image into a JPEG-safe mode (`RGB` or `L`), scaling 16-bit / 32-bit
    greyscale down to 8-bit instead of letting Pillow clip values above 255 to white."""
    if img.mode in ("RGB", "L"):
        return img
    if img.mode in ("I;16", "I;16L", "I;16B", "I;16N"):
        import numpy as np

        arr = np.asarray(img, dtype=np.uint16)
        return PilImage.fromarray((arr >> 8).astype(np.uint8), mode="L")
    if img.mode in ("I", "F"):
        import numpy as np

        arr = np.asarray(img, dtype=np.float64)
        lo = float(np.nanmin(arr)) if arr.size else 0.0
        hi = float(np.nanmax(arr)) if arr.size else 0.0
        if hi <= 255.0 and lo >= 0.0:
            scaled = np.clip(np.nan_to_num(arr, nan=0.0), 0.0, 255.0)
        elif hi <= 65535.0 and lo >= 0.0:
            scaled = np.clip(np.nan_to_num(arr, nan=0.0) / 257.0, 0.0, 255.0)
        elif hi > lo:
            scaled = np.clip((np.nan_to_num(arr, nan=lo) - lo) / (hi - lo) * 255.0, 0.0, 255.0)
        else:
            scaled = np.zeros_like(arr)
        return PilImage.fromarray(np.rint(scaled).astype(np.uint8), mode="L")
    return img.convert("RGB")


def _write_image(
    src: Path,
    dest_img: Path,
    output_format: str,
    jpeg_quality: int,
    resize_to: int | None,
    strip_metadata: bool = False,
    need_size: bool = True,
) -> tuple[int, int] | None:
    """Write the exported image and return its final (width, height).

    Returns ``None`` when ``need_size`` is False and the fast-copy branch is taken
    — the caller only needs the size to rasterize a loss mask, so when masks are
    off we skip the PIL probe entirely (a corrupt-but-copyable file still exports).
    """
    if resize_to is None and output_format == "original" and not strip_metadata:
        if not need_size:
            # No mask to size — copy the bytes without opening the file in PIL.
            shutil.copy2(src, dest_img)
            return None
        # Metadata-only size read: exif_transpose would decode the pixels, so
        # swap dimensions from the EXIF orientation tag instead.
        with PilImage.open(src) as probe:
            w, h = probe.size
            try:
                orientation = probe.getexif().get(0x0112)
            except Exception:
                orientation = None
        if orientation in (5, 6, 7, 8):
            w, h = h, w
        shutil.copy2(src, dest_img)
        return (w, h)

    img = PilImage.open(src)
    try:
        img = ImageOps.exif_transpose(img)

        if resize_to and max(img.size) > resize_to:
            ratio = resize_to / max(img.size)
            new_w = max(1, int(img.width * ratio))
            new_h = max(1, int(img.height * ratio))
            img = img.resize((new_w, new_h), PilImage.Resampling.LANCZOS)
        final_size = img.size

        if output_format == "jpeg":
            converted = _prepare_for_jpeg(img)
            try:
                converted.save(dest_img, "JPEG", quality=jpeg_quality, subsampling=0)
            finally:
                if converted is not img:
                    converted.close()
        elif output_format == "png":
            img.save(dest_img, "PNG")
        else:
            fmt = src.suffix.lstrip(".").upper()
            fmt = _EXPORT_FORMAT_ALIASES.get(fmt, fmt)
            if fmt == "JPEG":
                converted = _prepare_for_jpeg(img)
                try:
                    converted.save(dest_img, "JPEG", quality=jpeg_quality, subsampling=0)
                finally:
                    if converted is not img:
                        converted.close()
            elif fmt == "WEBP":
                if is_lossless_webp(src):
                    img.save(dest_img, "WEBP", lossless=True)
                else:
                    img.save(dest_img, "WEBP", quality=jpeg_quality, method=6)
            else:
                img.save(dest_img, fmt)
        return final_size
    finally:
        img.close()


def _dest_img_path(dest_dir: Path, img: Any, output_format: str) -> Path:
    src = Path(img.file_path)
    if output_format == "png":
        return dest_dir / (src.stem + ".png")
    if output_format == "jpeg":
        return dest_dir / (src.stem + ".jpg")
    return dest_dir / img.filename


def _write_sidecar(dest_dir: Path, stem: str, caption: str, caption_format: str) -> Path:
    """Write a caption sidecar and return the path written (named by the manifests)."""
    ext = ".caption" if caption_format == "caption" else ".txt"
    path = dest_dir / f"{stem}{ext}"
    path.write_text(caption, encoding="utf-8")
    return path


def _write_mask(
    mask_path: Path,
    include: list[tuple[str | None, list[float] | None]],
    exclude: list[tuple[str | None, list[float] | None]],
    size: tuple[int, int],
    invert: bool,
) -> None:
    """Write the grayscale loss mask for one exported image.

    Thin wrapper over :func:`compose_loss_mask`: the include detections define
    the trainable region (full-white when empty, so the image trains unmasked),
    and the excluded regions are punched black after any invert.
    """
    from backend.ml.mask_utils import compose_loss_mask

    compose_loss_mask(include, exclude, size[0], size[1], invert).save(mask_path, "PNG")


async def _fetch_detections_by_image(
    db: AsyncSession,
    image_ids: list[str],
    mask_labels: list[str] | None,
    mask_exclude_labels: list[str] | None = None,
) -> tuple[
    dict[str, list[tuple[str | None, list[float] | None]]],
    dict[str, list[tuple[str | None, list[float] | None]]],
]:
    """Batch-fetch (mask_json, bbox) pairs keyed by image id, split into
    (include_by_image, exclude_by_image).

    One query per 10k chunk. When ``mask_labels`` is set the WHERE filter is
    ``label IN (include ∪ exclude)``; when it is None no label filter is applied
    (every detection is a potential include) and only ``mask_exclude_labels``
    are peeled off into the exclude map. Exclusion wins: a row whose label is in
    the exclude set goes to ``exclude_by_image`` and never to the include map.
    """
    exclude_set = set(mask_exclude_labels or [])
    include_by_image: dict[str, list[tuple[str | None, list[float] | None]]] = {}
    exclude_by_image: dict[str, list[tuple[str | None, list[float] | None]]] = {}
    for chunk in chunked(image_ids):
        query = select(
            Detection.image_id, Detection.label, Detection.mask, Detection.bbox
        ).where(Detection.image_id.in_(chunk))
        if mask_labels:
            query = query.where(Detection.label.in_(set(mask_labels) | exclude_set))
        result = await db.execute(query)
        for row in result.all():
            geom = (row.mask, row.bbox)
            if row.label in exclude_set:
                exclude_by_image.setdefault(row.image_id, []).append(geom)
            else:
                include_by_image.setdefault(row.image_id, []).append(geom)
    return include_by_image, exclude_by_image


# Bounded length for one value interpolated into CREDITS.md. The manifest is a
# human-readable summary; licenses.csv carries the untruncated strings.
_MD_MAX_LEN = 300

# Markdown specials that change document structure in an inline context, plus the
# angle brackets (autolinks / raw HTML) and the pipe (would forge a table cell).
_MD_ESCAPE = re.compile(r"([\\`*_\[\]<>#|])")

# Leading characters Excel/LibreOffice/Sheets interpret as the start of a formula.
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

# `CREDITS.2.md`, `CREDITS.3.md`, … before giving up on a differing manifest.
_MANIFEST_MAX_ALTERNATES = 99


def _md_inline(value: str | None) -> str:
    """Escape an untrusted string for interpolation into a single line of CREDITS.md.

    CREDITS.md is a legal attribution document assembled by interpolation, and
    every value in it comes from a scraper, a sidecar or an EXIF tag. A newline in
    `attribution` would otherwise forge a `## <license>` section claiming rights
    the export does not carry. So: all whitespace and control characters collapse
    to single spaces, markdown specials are backslash-escaped, and the result is
    length-bounded (truncated before escaping, so an escape can never be split
    from the character it escapes).
    """
    s = "".join(
        " " if (c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F) else c
        for c in (value or "")
    )
    s = " ".join(s.split())
    if len(s) > _MD_MAX_LEN:
        s = s[: _MD_MAX_LEN - 1].rstrip() + "…"
    return _MD_ESCAPE.sub(r"\\\1", s)


def _md_link(url: str | None, text: str | None = None) -> str:
    """A markdown link for a provenance URL, or escaped plain text if it isn't safe.

    Only `http`/`https` become links (see `utils.safe_external_url`); anything else
    renders as inert text so a `javascript:` source URL scraped off a page cannot
    become a clickable target in a document we tell people to trust.
    """
    safe = safe_external_url(url)
    if not safe:
        return _md_inline(url)
    # The URL has no whitespace by construction, but three characters still end or
    # escape the target: `(`, `)`, and a trailing `\`, which would escape the
    # closing paren and swallow the rest of the document into the link.
    target = (
        safe.replace("\\", "%5C").replace("(", "%28").replace(")", "%29")
    )
    return f"[{_md_inline(text or safe)}]({target})"


def _csv_cell(value: str | None) -> str:
    """A CSV cell that a spreadsheet will not execute as a formula.

    The `csv` module already quotes correctly — this guards only the leading
    character, which decides whether a cell is data or code on open.
    """
    s = value or ""
    return "'" + s if s[:1] in _CSV_FORMULA_PREFIXES else s


def _unlink_temp_best_effort(tmp: Path) -> None:
    """Remove a temp file without masking an earlier result or exception (e.g. AV lock)."""
    try:
        tmp.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not remove temp file %s: %s", tmp, exc)


def _write_atomic(path: Path, payload: bytes) -> None:
    """Write bytes via a unique temp file + `os.replace` so a reader never sees a partial file.

    On Windows/CIFS, if another process holds a shared read handle on an existing target,
    `os.replace` raises a locked-file error while an in-place write still succeeds; fall
    back to `path.write_bytes(payload)` in that case. Genuine disk/ACL errors propagate.
    """
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        tmp.write_bytes(payload)
        try:
            os.replace(tmp, path)
        except OSError as exc:
            if is_locked_error(exc) and path.exists():
                path.write_bytes(payload)
            else:
                raise
    finally:
        _unlink_temp_best_effort(tmp)


async def _write_file_resilient(
    path: Path, payload: bytes, *, fallback_inplace: bool = True
) -> None:
    """Write bytes via a unique temp file + `replace_retrying` (PM-021).

    Retries transient locks via `replace_retrying`. If the target stays open for reading
    on Windows (`FileInUseError`) and `fallback_inplace` is True on an existing target,
    falls back to writing in place.
    """
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(None, tmp.write_bytes, payload)
        try:
            await replace_retrying(tmp, path)
        except FileInUseError:
            if fallback_inplace and path.exists():
                await loop.run_in_executor(None, path.write_bytes, payload)
            else:
                raise
    finally:
        _unlink_temp_best_effort(tmp)


def _supersedes_existing_manifest(manifest_dir: Path, dest_dir: Path) -> bool:
    """True when this run replaces, rather than adds to, the manifest already there.

    Read from `licenses.csv` (the machine-readable half) so one decision covers
    both files and the pair can never diverge. If every file the existing manifest
    lists sits under this run's `dest_dir`, this run is describing the same subtree
    again and overwriting is the correct outcome — otherwise the second export into
    a directory would strand its complete manifest on `CREDITS.2.md` while
    `CREDITS.md` kept describing a subset.

    Conservative on anything unexpected: an unreadable, malformed or empty
    `licenses.csv` returns False and the caller falls back to the numbered chain.
    Never destroying an attribution document is worth an occasional stray file.
    """
    import csv

    existing = manifest_dir / "licenses.csv"
    if not existing.exists():
        return False
    try:
        prefix = _manifest_rel(dest_dir, manifest_dir)
        with existing.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
    except (OSError, UnicodeDecodeError, csv.Error):
        return False
    if len(rows) < 2 or not rows[0] or rows[0][0] != "file":
        return False
    listed = [r[0] for r in rows[1:] if r]
    if not listed:
        return False
    # `prefix` is "." when the images sit in the manifest directory itself — then
    # every relative path is trivially "under" it and the check says nothing, so
    # the run supersedes only when it is writing to that same flat directory.
    if prefix in ("", "."):
        return dest_dir.resolve() == manifest_dir.resolve()
    return all(f == prefix or f.startswith(f"{prefix}/") for f in listed)


def _manifest_dest(
    dest_dir: Path, name: str, payload: bytes, supersede: bool = False
) -> Path | None:
    """Where to write a manifest — or None when an identical one is already there.

    Exports routinely share an output directory (kohya writes `10_concept/` beside
    an earlier `20_concept/`, and manifests live in their common parent), so
    overwriting `CREDITS.md` would silently replace an attribution document
    describing one set of files with one that never mentions them. Identical
    content is a no-op; differing content lands on `CREDITS.2.md`, `CREDITS.3.md`, …

    `supersede` is the exception: this run covers everything the existing manifest
    covers (see `_supersedes_existing_manifest`), so it takes the canonical name.
    """
    base = dest_dir / name
    if supersede:
        return base
    for cand in [base] + [dest_dir / f"{base.stem}.{n}{base.suffix}" for n in range(2, _MANIFEST_MAX_ALTERNATES + 1)]:
        if not cand.exists():
            return cand
        try:
            if cand.read_bytes() == payload:
                return None
        except OSError:
            return cand
    return dest_dir / f"{base.stem}.{_MANIFEST_MAX_ALTERNATES}{base.suffix}"


def _manifest_rel(path: Path, manifest_dir: Path) -> str:
    """A manifest `file` value: `path` relative to the manifest directory, POSIX-style.

    Not a bare basename — images sit one level below the manifests (kohya's
    `10_concept/`, plain's `images/`) and a loss mask shares its image's basename,
    so a basename alone does not identify a file in the export.
    """
    try:
        rel = path.resolve().relative_to(manifest_dir.resolve())
    except (ValueError, OSError):
        return path.name
    return rel.as_posix()


def _render_credits_md(credits: list[dict], partial: bool) -> str:
    by_license: dict[str, list[dict]] = {}
    for row in credits:
        by_license.setdefault(row["license"], []).append(row)

    def _sort_key(item):
        lic, _rows = item
        info = license_info(lic)
        # attribution-required first, then unlicensed, then the rest
        return (0 if info.requires_attribution else (1 if not lic else 2), lic)

    lines = ["# Credits", ""]
    total = len(credits)
    unlicensed = sum(1 for r in credits if not r["license"])
    lines.append(f"{total} image(s) exported; {unlicensed} with no license recorded.")
    if partial:
        lines.append("")
        lines.append(
            "**This export did not finish** (it was cancelled or failed part-way). The "
            "entries below cover only the files written before it stopped; anything else "
            "in this directory is not described here."
        )
    lines.append("")
    for lic, rows in sorted(by_license.items(), key=_sort_key):
        info = license_info(lic)
        heading = _md_inline(license_label(lic)) if lic else "No license recorded"
        if lic and lic.lower().startswith(OTHER_PREFIX):
            # An `other:` license is free text from a scraper and could otherwise
            # render a heading byte-identical to a curated one ("other:CC BY 4.0"),
            # making an unverified claim look like a vocabulary entry.
            heading = f"{heading} (unrecognised license, recorded as free text)"
        # Every obligation this license carries, so a redistributor sees them
        # without having to look the license up.
        duties = [
            label for flag, label in (
                (info.requires_attribution, "attribution required"),
                (info.share_alike, "share-alike"),
                (info.no_derivatives, "no derivatives"),
            ) if flag
        ]
        note = f" — {', '.join(duties)}" if duties else ""
        lines.append(f"## {heading}{note} ({len(rows)} image(s))")
        if info.url:
            lines.append(_md_link(info.url))
        lines.append("")
        by_source: dict[str, list[dict]] = {}
        for row in rows:
            by_source.setdefault(row["source_name"] or "Unknown source", []).append(row)
        for source, srows in sorted(by_source.items()):
            lines.append(f"- **{_md_inline(source)}** ({len(srows)} image(s))")
            # Per-image URLs, not one per source group: the primary ingest path
            # records a site-level source_name with a per-post source_url, so a
            # single representative URL would drop every citable page but one.
            for url in sorted({r["source_url"] for r in srows if r["source_url"]}):
                lines.append(f"  - {_md_link(url)}")
            for attribution in sorted({r["attribution"] for r in srows if r["attribution"]}):
                lines.append(f"  - {_md_inline(attribution)}")
        lines.append("")
    return "\n".join(lines)


def _render_licenses_csv(credits: list[dict]) -> str:
    import csv
    import io

    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(["file", "source_name", "source_url", "license", "attribution"])
    for row in credits:
        # `file` is deliberately not formula-guarded: it is a path this code
        # generated, not scraped input, and the `'` prefix would corrupt a
        # legitimate filename starting with `-`, `=` or `@`. The four provenance
        # columns are the untrusted ones.
        writer.writerow([
            row["file"], _csv_cell(row["source_name"]),
            _csv_cell(row["source_url"]), _csv_cell(row["license"]),
            _csv_cell(row["attribution"]),
        ])
    return buf.getvalue()


def _write_credits(
    dest_dir: Path, credits: list[dict], partial: bool = False, image_dir: Path | None = None
) -> list[str]:
    """Write CREDITS.md + licenses.csv for an export; returns the filenames written.

    Always written (even when nothing carries a license, and even when the export
    stopped partway) so a published dataset always ships an attribution file — a
    missing one reads as "no attribution needed", which is exactly the claim we
    can't make. Attribution-required licenses are listed first because those are
    the entries a redistributor must act on.

    Every interpolated value is untrusted: see `_md_inline` / `_md_link` /
    `_csv_cell`. The `file` column names a file this export actually wrote,
    relative to the manifest directory.

    A run that did not finish — cancelled *or* failed — writes
    `CREDITS.partial.md` / `licenses.partial.csv` instead of the canonical names.
    Otherwise it would claim `CREDITS.md` with its "did not finish" banner and
    push the later successful run's complete manifest onto `CREDITS.2.md` —
    permanently leaving the wrong file as the one a redistributor opens.

    `image_dir` is where this run wrote its images; given it, a complete run that
    covers everything the existing manifest covers overwrites in place instead of
    starting a numbered chain. Omitted (or on a partial run) the chain applies.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".partial" if partial else ""
    # One decision from licenses.csv, applied to both files, so the pair can never
    # end up with one superseded and the other chained.
    supersede = (
        not partial
        and image_dir is not None
        and _supersedes_existing_manifest(dest_dir, image_dir)
    )
    written: list[str] = []
    for name, text in (
        (f"CREDITS{suffix}.md", _render_credits_md(credits, partial)),
        (f"licenses{suffix}.csv", _render_licenses_csv(credits)),
    ):
        payload = text.encode("utf-8")
        target = _manifest_dest(dest_dir, name, payload, supersede=supersede)
        if target is None:
            continue
        _write_atomic(target, payload)
        written.append(target.name)
    return written


async def _dataset_defaults(db: AsyncSession, dataset_id: str):
    """Fetch the parent dataset's provenance defaults once, for inheritance."""
    return (await db.execute(
        select(
            Dataset.source_name, Dataset.source_url, Dataset.license, Dataset.attribution
        ).where(Dataset.id == dataset_id)
    )).one_or_none()


EXPORT_SIDECAR_FILENAME = ".crucible-export.json"
EXPORT_SIDECAR_SCHEMA_VERSION = 1


async def _current_head_version_id(db: AsyncSession, dataset_id: str) -> str | None:
    """Return the active branch's head `DatasetVersion.id` (verified to exist), or None.

    Resolves through `Dataset.current_branch_id` (never hardcoded `"main"`, PM-002)
    and joins `dataset_versions` so a stale decorative `head_version_id` can never
    violate `dataset_exports.version_id`'s FK under `PRAGMA foreign_keys=ON` (PM-016).
    """
    stmt = (
        select(DatasetVersion.id)
        .join(DatasetBranch, DatasetBranch.head_version_id == DatasetVersion.id)
        .join(Dataset, Dataset.current_branch_id == DatasetBranch.id)
        .where(
            Dataset.id == dataset_id,
            DatasetBranch.dataset_id == dataset_id,
            DatasetVersion.dataset_id == dataset_id,
        )
    )
    return (await db.execute(stmt)).scalar_one_or_none()


_DIRTY_STREAM_PAGE = 2000


async def _is_version_dirty(db: AsyncSession, dataset_id: str, version_id: str) -> bool:
    """True when the live dataset differs from head snapshot `version_id`.

    Short-circuiting 4-stage check matching `version_service.diff_version_to_live`
    semantics without unbounded RAM:
    1. Image membership (`is_present=True`), core metadata, geometry/size/format,
       `processing_history`, `quality_flags`, `scores_stale`, `aesthetic_score`,
       `style_similarity_score`, and image-level provenance columns (`source_name`,
       `source_url`, `license`, `attribution`) via two indexed queries.
    2. `label_ids` against `version_service._dataset_labels_by_image`.
    3. `attributes` against `attribute_service.dataset_attributes_by_image`
       (preserving `NULL` = "not recorded" on pre-migration snapshots).
    4. `detections` streamed in 2,000-row chunks (O(chunk) RAM, preserving `NULL`
       = "not recorded" on pre-migration snapshots).

    Note: `Dataset`-level provenance defaults are not snapshotted on
    `DatasetVersion`, so edits to dataset defaults alone are not tracked here.
    """
    # Stage 1: membership + scalar / small-JSON columns (2 indexed queries).
    snap_rows = (await db.execute(
        select(
            VersionImageState.image_id,
            VersionImageState.filename,
            VersionImageState.subfolder,
            VersionImageState.caption_text,
            VersionImageState.pixel_tag,
            VersionImageState.width,
            VersionImageState.height,
            VersionImageState.file_size_bytes,
            VersionImageState.format,
            VersionImageState.processing_history,
            VersionImageState.quality_flags,
            VersionImageState.scores_stale,
            VersionImageState.aesthetic_score,
            VersionImageState.style_similarity_score,
            VersionImageState.source_name,
            VersionImageState.source_url,
            VersionImageState.license,
            VersionImageState.attribution,
        ).where(
            VersionImageState.version_id == version_id,
            VersionImageState.is_present.is_(True),
        )
    )).all()
    live_rows = (await db.execute(
        select(
            Image.id,
            Image.filename,
            Image.subfolder,
            Image.caption_text,
            Image.pixel_tag,
            Image.width,
            Image.height,
            Image.file_size_bytes,
            Image.format,
            Image.processing_history,
            Image.quality_flags,
            Image.scores_stale,
            Image.aesthetic_score,
            Image.style_similarity_score,
            Image.source_name,
            Image.source_url,
            Image.license,
            Image.attribution,
        ).where(Image.dataset_id == dataset_id)
    )).all()

    if len(snap_rows) != len(live_rows):
        return True

    snap_by_id: dict[str, Any] = {}
    for row in snap_rows:
        if row.image_id is None:
            return True
        snap_by_id[row.image_id] = row

    if len(snap_by_id) != len(live_rows):
        return True

    for live in live_rows:
        snap = snap_by_id.get(live.id)
        if snap is None:
            return True
        if (
            (live.filename or "") != (snap.filename or "")
            or (live.subfolder or "") != (snap.subfolder or "")
            or (live.caption_text or "") != (snap.caption_text or "")
            or (live.pixel_tag or "") != (snap.pixel_tag or "")
            or live.width != snap.width
            or live.height != snap.height
            or live.file_size_bytes != snap.file_size_bytes
            or (live.format or "") != (snap.format or "")
            or (live.processing_history or []) != (snap.processing_history or [])
            or (live.quality_flags or {}) != (snap.quality_flags or {})
            or bool(live.scores_stale) != bool(snap.scores_stale)
            or live.aesthetic_score != snap.aesthetic_score
            or live.style_similarity_score != snap.style_similarity_score
            or (live.source_name or "") != (snap.source_name or "")
            or (live.source_url or "") != (snap.source_url or "")
            or (live.license or "") != (snap.license or "")
            or (live.attribution or "") != (snap.attribution or "")
        ):
            return True

    if not snap_by_id:
        return False

    # Stage 2: label_ids.
    snap_label_rows = (await db.execute(
        select(
            VersionImageState.image_id,
            cast(VersionImageState.label_ids, Text),
        ).where(
            VersionImageState.version_id == version_id,
            VersionImageState.is_present.is_(True),
        )
    )).all()
    live_labels = await version_service._dataset_labels_by_image(db, dataset_id)
    for img_id, raw_lbls in snap_label_rows:
        if raw_lbls in (None, "", "[]", "null"):
            snap_ids: list[str] = []
        else:
            parsed = json.loads(raw_lbls)
            snap_ids = sorted(parsed) if parsed else []
        if snap_ids != live_labels.get(img_id, []):
            return True

    # Stage 3: attributes (preserve NULL / JSON "null" = "not recorded" sentinel).
    snap_attr_rows = (await db.execute(
        select(
            VersionImageState.image_id,
            cast(VersionImageState.attributes, Text),
        ).where(
            VersionImageState.version_id == version_id,
            VersionImageState.is_present.is_(True),
            VersionImageState.attributes.is_not(None),
        )
    )).all()
    recorded_attrs = [
        (img_id, raw_attrs)
        for img_id, raw_attrs in snap_attr_rows
        if raw_attrs is not None and raw_attrs != "null"
    ]
    if recorded_attrs:
        live_attrs_by_id = await attribute_service.dataset_attributes_by_image(db, dataset_id)
        for img_id, raw_attrs in recorded_attrs:
            snap_attrs = {} if raw_attrs in ("", "{}") else json.loads(raw_attrs)
            live_attrs = live_attrs_by_id.get(img_id, {})
            if not snap_attrs and not live_attrs:
                continue
            if (
                attribute_service.attributes_diff_signature(snap_attrs)
                != attribute_service.attributes_diff_signature(live_attrs)
            ):
                return True

    # Stage 4: detections (chunked O(chunk) RAM; preserve NULL / JSON "null" sentinel).
    det_stream = await db.stream(
        select(
            VersionImageState.image_id,
            cast(VersionImageState.detections, Text),
        ).where(
            VersionImageState.version_id == version_id,
            VersionImageState.is_present.is_(True),
            VersionImageState.detections.is_not(None),
        )
    )
    try:
        async for part in det_stream.partitions(_DIRTY_STREAM_PAGE):
            recorded_dets = [
                (img_id, raw_dets)
                for img_id, raw_dets in part
                if raw_dets is not None and raw_dets != "null"
            ]
            if not recorded_dets:
                continue
            chunk_ids = [img_id for img_id, _ in recorded_dets]
            det_rows = (await db.execute(
                select(
                    Detection.image_id,
                    Detection.label,
                    Detection.bbox,
                    Detection.score,
                    Detection.model,
                    Detection.task,
                    Detection.mask,
                    Detection.detected_at,
                ).where(Detection.image_id.in_(chunk_ids))
            )).all()
            live_dets_by_id: dict[str, list[dict]] = {}
            for row in det_rows:
                live_dets_by_id.setdefault(row.image_id, []).append(
                    detection_service.serialize_detection(row)
                )
            for img_id, raw_dets in recorded_dets:
                live_raw = live_dets_by_id.get(img_id)
                if raw_dets in ("", "[]") and not live_raw:
                    continue
                snap_dets = [] if raw_dets in ("", "[]") else json.loads(raw_dets)
                live_dets = version_service.canonical_detections(live_raw) if live_raw else []
                if snap_dets != live_dets:
                    return True
    finally:
        await det_stream.close()

    return False


async def _resolve_optional_fk_ids(
    db: AsyncSession,
    dataset_id: str,
    image_set: str | None,
    job_id: str | None,
) -> tuple[str | None, str | None]:
    """Verify optional FK targets exist before inserting `DatasetExport`."""
    resolved_set_id: str | None = None
    if image_set:
        resolved_set_id = (await db.execute(
            select(ChatImageSet.id).where(
                ChatImageSet.id == image_set,
                ChatImageSet.dataset_id == dataset_id,
            )
        )).scalar_one_or_none()

    resolved_job_id: str | None = None
    if job_id:
        resolved_job_id = (await db.execute(
            select(BackgroundJob.id).where(BackgroundJob.id == job_id)
        )).scalar_one_or_none()

    return resolved_set_id, resolved_job_id


def _build_sidecar_payload(
    export_row: DatasetExport,
    *,
    captions_only: bool,
    export_masks: bool,
) -> bytes:
    """Serialize `.crucible-export.json` — IDs, counts, enums, and UTC timestamp only.

    Strictly omits host paths (`output_dir`, `folder_path`), dataset/label names, and
    free-text notes so exported folders stay safe to move or upload to cloud trainers.
    """
    created = export_row.created_at
    created_utc = (
        created.replace(tzinfo=timezone.utc)
        if created.tzinfo is None
        else created.astimezone(timezone.utc)
    )
    doc = {
        "schema_version": EXPORT_SIDECAR_SCHEMA_VERSION,
        "export_id": export_row.id,
        "dataset_id": export_row.dataset_id,
        "version_id": export_row.version_id,
        "version_dirty": export_row.version_dirty,
        "image_set_id": export_row.image_set_id,
        "image_set_part": export_row.image_set_part,
        "export_kind": export_row.export_kind,
        "image_count": export_row.image_count,
        "captions_only": bool(captions_only),
        "export_masks": bool(export_masks),
        "created_at": created_utc.isoformat(),
    }
    return (json.dumps(doc, indent=2) + "\n").encode("utf-8")


async def _write_sidecar_atomic(sidecar_path: Path, payload: bytes) -> None:
    """Write `.crucible-export.json` via `_write_file_resilient` (PM-021)."""
    await _write_file_resilient(sidecar_path, payload, fallback_inplace=True)


def _mark_sidecar_stale_sync(sidecar_path: Path) -> None:
    """Best-effort: mark an existing `.crucible-export.json` stale after a partial overwrite."""
    if not sidecar_path.exists():
        return
    raw = sidecar_path.read_text(encoding="utf-8")
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        return
    doc["stale"] = True
    doc["stale_at"] = datetime.now(timezone.utc).isoformat()
    payload = (json.dumps(doc, indent=2) + "\n").encode("utf-8")
    _write_atomic(sidecar_path, payload)


async def _record_export_provenance(
    db: AsyncSession,
    *,
    dataset_id: str,
    export_kind: str,
    sidecar_target: Path,
    exported_image_ids: list[str],
    image_set: str | None,
    image_set_part: str | None,
    job_id: str | None,
    config_json: dict[str, Any],
    captions_only: bool,
    export_masks: bool,
) -> str:
    """Persist `DatasetExport` and write `.crucible-export.json` atomically.

    Follows stage -> flush -> atomic file write -> commit (PM-013) so FK/DB validation
    runs before touching disk and any flush, sidecar write, or commit error rolls back
    the DB row cleanly.
    """
    version_id = await _current_head_version_id(db, dataset_id)
    version_dirty = (
        await _is_version_dirty(db, dataset_id, version_id)
        if version_id is not None
        else None
    )
    resolved_set_id, resolved_job_id = await _resolve_optional_fk_ids(
        db, dataset_id, image_set, job_id
    )
    export_row = DatasetExport(
        dataset_id=dataset_id,
        version_id=version_id,
        version_dirty=version_dirty,
        image_set_id=resolved_set_id,
        image_set_part=image_set_part if resolved_set_id else None,
        job_id=resolved_job_id,
        export_kind=export_kind,
        output_dir=str(sidecar_target),
        image_count=len(exported_image_ids),
        image_ids=exported_image_ids,
        config_json=config_json,
        created_at=utcnow(),
    )
    try:
        db.add(export_row)
        await db.flush()
        # Capture before commit so callers with expire_on_commit=True never hit MissingGreenlet.
        export_id = export_row.id

        payload = _build_sidecar_payload(
            export_row, captions_only=captions_only, export_masks=export_masks
        )
        sidecar_target.mkdir(parents=True, exist_ok=True)
        sidecar_path = sidecar_target / EXPORT_SIDECAR_FILENAME
        await _write_sidecar_atomic(sidecar_path, payload)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    return export_id


async def _run_export_loop(
    db: AsyncSession,
    dataset_id: str,
    image_ids: list[str] | None,
    dest_dir: Path,
    output_format: str,
    jpeg_quality: int,
    resize_to: int | None,
    aesthetic_min: float | None,
    captioned_only: bool,
    exclude_flags: list[str],
    style_sim_min: float | None,
    job_id: str | None,
    job_type: str,
    caption_format: str | None,
    accumulate_plain: bool = False,
    subfolders: list[str] | None = None,
    strip_metadata: bool = False,
    captions_only: bool = False,
    mask_dir: Path | None = None,
    mask_labels: list[str] | None = None,
    mask_exclude_labels: list[str] | None = None,
    mask_invert: bool = False,
    mask_missing: str = "white",
    license_filter: list[str] | None = None,
    commercial_only: bool = False,
    exclude_unlicensed: bool = False,
    exclude_no_derivatives: bool = False,
    label_filter: list[str] | None = None,
    label_match: str = "any",
    label_missing: bool | None = None,
    attr_filter: list[dict] | None = None,
    attr_stale: bool | None = None,
    image_set: str | None = None,
    image_set_part: str | None = None,
    manifest_dir: Path | None = None,
    sidecar_dir: Path | None = None,
    export_kind: str = "plain",
    extra_config: dict[str, Any] | None = None,
) -> dict:
    """
    Shared export loop. Always returns 'exported', 'unlicensed_count' and
    'manifest_files' — the last being the names actually written, since a
    supersede or a numbered alternate produces something other than
    CREDITS.md/licenses.csv. When mask_dir is set (and captions_only is not),
    a grayscale loss-mask PNG is written per exported image and 'masks_written'
    and 'masks_full_white' join the result, plus 'excluded_no_mask' under
    mask_missing="skip". CREDITS.md and licenses.csv are written into
    manifest_dir (defaulting to dest_dir).

    When `exported > 0`, persists a `DatasetExport` row (`export_kind`, merged
    with `extra_config`) and writes `.crucible-export.json` into `sidecar_dir`
    (defaulting to `manifest_target`), adding 'export_id' to the result. If
    post-finalization provenance saving fails, the export still completes and
    'provenance_warning' is returned instead (PM-013).

    `accumulate_plain` fills the plain-format `captions.jsonl` buffer written
    into `manifest_target`; it does not add a key here. There is no 'csv_rows'
    and never was.
    """
    from backend.workers.progress import broadcaster

    # With explicit ids the statement runs once per chunk (SQLite caps bind
    # parameters), so the ORDER BY below cannot span them: the ordering columns
    # are selected too and the rows are sorted in Python.
    cols = (*_EXPORT_COLS, Image.sort_order, Image.created_at) if image_ids else _EXPORT_COLS
    query = select(*cols).where(Image.dataset_id == dataset_id)
    if subfolders is not None:
        query = query.where(Image.subfolder.in_(subfolders))
    # Like `subfolders`, the label filter **narrows the query** rather than
    # appearing in the exclusion tally: it defines which images the export is
    # about, not an exclusion over a fixed population. So `image_count` shrinks
    # and no new counter is needed. Built by the same
    # `label_service.label_filter_clause` the gallery uses, so the two cannot
    # drift into meaning different things.
    for clause in label_filter_clause(label_filter, label_match, label_missing):
        query = query.where(clause)
    if attr_filter:
        for clause in attribute_service.attr_filter_clauses(dataset_id, attr_filter):
            query = query.where(clause)
    if attr_stale is not None:
        query = query.where(attribute_service.attr_stale_clause(dataset_id, attr_stale))
    if image_set:
        query = query.where(
            image_set_service.set_filter(image_set, image_set_part, dataset_id=dataset_id)
        )
    if image_ids:
        images = []
        for chunk in chunked(list(dict.fromkeys(image_ids))):
            images.extend((await db.execute(query.where(Image.id.in_(chunk)))).all())
        # Same order as the SQL below: sort_order ascending with NULLs last, then created_at.
        images.sort(key=lambda r: (r.sort_order is None, r.sort_order or 0, r.created_at))
    else:
        query = query.order_by(Image.sort_order.asc().nulls_last(), Image.created_at.asc())
        images = (await db.execute(query)).all()

    export_masks = mask_dir is not None and not captions_only

    # Disk-space preflight, before a single file is written. Filters are not applied
    # yet, so this over-estimates (never under-estimates) the payload — the point is
    # to fail the job with a readable message instead of dying mid-export on ENOSPC
    # with a half-written dataset on disk. A captions-only run writes text sidecars
    # only, so its estimate is 0 and just the floor applies.
    needed = 0 if captions_only else sum(img.file_size_bytes or 0 for img in images)
    require_free_space(dest_dir, needed)

    detections_by_image: dict[str, list[tuple[str | None, list[float] | None]]] = {}
    exclude_by_image: dict[str, list[tuple[str | None, list[float] | None]]] = {}
    if export_masks:
        detections_by_image, exclude_by_image = await _fetch_detections_by_image(
            db, [img.id for img in images], mask_labels, mask_exclude_labels
        )

    ds_defaults = await _dataset_defaults(db, dataset_id)

    jsonl_entries: list[dict] = []
    credits: list[dict] = []
    exported_image_ids: list[str] = []
    used_stems: set[str] = set()
    exported = 0
    masks_written = 0
    masks_full_white = 0
    excluded_no_mask = 0

    manifest_target = manifest_dir or dest_dir
    sidecar_target = sidecar_dir or manifest_target
    manifest_target.mkdir(parents=True, exist_ok=True)

    try:
        for i, img in enumerate(images):
            if job_id:
                job_queue.raise_if_cancelled(job_id)
            src = Path(img.file_path)
            if not captions_only and not src.exists():
                continue
            prov = resolve_provenance(img, ds_defaults)
            if _is_excluded(
                img,
                aesthetic_min=aesthetic_min,
                captioned_only=captioned_only,
                exclude_flags=exclude_flags,
                style_sim_min=style_sim_min,
                license_filter=license_filter,
                commercial_only=commercial_only,
                exclude_unlicensed=exclude_unlicensed,
                exclude_no_derivatives=exclude_no_derivatives,
                effective_license=prov["license"],
            ):
                continue
            if export_masks and mask_missing == "skip" and not detections_by_image.get(img.id):
                excluded_no_mask += 1
                continue

            if captions_only:
                # Don't read or write image files; use original filename for any manifest entries.
                dest_img = dest_dir / img.filename
                dest_img = dest_img.with_stem(_unique_stem(dest_img.stem, used_stems))
            else:
                dest_img = _dest_img_path(dest_dir, img, output_format)
                # Uniquify within this run so two source images sharing a stem don't
                # clobber each other's image/caption/mask (all derive from dest_img).
                dest_img = dest_img.with_stem(_unique_stem(dest_img.stem, used_stems))
                final_size = await asyncio.get_running_loop().run_in_executor(
                    None, _write_image, src, dest_img, output_format, jpeg_quality, resize_to, strip_metadata, export_masks
                )
                if export_masks:
                    dets = detections_by_image.get(img.id) or []
                    excl = exclude_by_image.get(img.id) or []
                    await asyncio.get_running_loop().run_in_executor(
                        None, _write_mask, mask_dir / (dest_img.stem + ".png"), dets, excl, final_size, mask_invert
                    )
                    masks_written += 1
                    if not dets:
                        masks_full_white += 1

            caption = _caption_text(img)

            sidecar: Path | None = None
            if accumulate_plain or caption_format == "jsonl":
                jsonl_entries.append({"file": dest_img.name, "caption": caption})
            else:
                sidecar = await asyncio.get_running_loop().run_in_executor(
                    None, _write_sidecar, dest_dir, dest_img.stem, caption, caption_format or "txt"
                )

            # Name a file this export actually wrote. A captions-only run never
            # writes `dest_img`, so it lists the caption sidecar instead (or, when
            # captions go to captions.jsonl, that file's own entry key).
            listed = (sidecar or dest_img) if captions_only else dest_img
            credits.append({
                "file": _manifest_rel(listed, manifest_target),
                "source_name": prov["source_name"],
                "source_url": prov["source_url"],
                "license": prov["license"],
                "attribution": prov["attribution"],
            })
            exported_image_ids.append(img.id)
            exported += 1

            if job_id and i % 5 == 0:
                await broadcaster.emit(job_id, {
                    "type": "progress", "job_id": job_id, "job_type": job_type,
                    "status": "running", "done": exported, "total": len(images),
                    "percent": round((i + 1) / len(images) * 100, 1),
                    "current_item": img.filename, "message": f"Exporting {img.filename}",
                })

        # Write captions.jsonl inside the try block — before canonical CREDITS.md
        # and before _record_export_provenance — so a write failure here ships
        # partial manifests and never commits DatasetExport or clobbers the sidecar.
        if accumulate_plain or (caption_format == "jsonl" and jsonl_entries):
            jsonl_payload = "".join(
                json.dumps(entry, ensure_ascii=False) + "\n" for entry in jsonl_entries
            ).encode("utf-8")
            await _write_file_resilient(manifest_target / "captions.jsonl", jsonl_payload)
    except BaseException:
        # Any non-completion — cancellation, a truncated image, ENOSPC, EACCES —
        # leaves the files written so far on disk. Ship the manifests for that
        # partial set rather than an unattributed pile: the exact state this
        # feature exists to prevent. `BaseException`, not `Exception`, because
        # `CancelledError` is the most common way to land here.
        #
        # Written synchronously (a real task cancellation is not obliged to
        # schedule another await) and best-effort: if the manifest write itself
        # fails — a full disk is exactly what raised the original error — that
        # must not mask the exception the caller needs to see.
        try:
            _write_credits(manifest_target, credits, partial=True)
        except Exception:
            pass
        if exported > 0:
            try:
                _mark_sidecar_stale_sync(sidecar_target / EXPORT_SIDECAR_FILENAME)
            except Exception:
                pass
        raise

    manifest_files = await asyncio.get_running_loop().run_in_executor(
        None, _write_credits, manifest_target, credits, False, dest_dir
    )

    export_id: str | None = None
    provenance_warning: str | None = None
    if exported > 0:
        export_config: dict[str, Any] = {
            "output_format": output_format,
            "jpeg_quality": jpeg_quality,
            "resize_to": resize_to,
            "caption_format": caption_format,
            "strip_metadata": strip_metadata,
            "captions_only": captions_only,
            "export_masks": export_masks,
            "mask_labels": mask_labels,
            "mask_exclude_labels": mask_exclude_labels,
            "mask_invert": mask_invert,
            "mask_missing": mask_missing,
            "aesthetic_min": aesthetic_min,
            "captioned_only": captioned_only,
            "exclude_flags": exclude_flags,
            "style_sim_min": style_sim_min,
            "subfolders": subfolders,
            "license_filter": license_filter,
            "commercial_only": commercial_only,
            "exclude_unlicensed": exclude_unlicensed,
            "exclude_no_derivatives": exclude_no_derivatives,
            "label_filter": label_filter,
            "label_match": label_match,
            "label_missing": label_missing,
            "attr_filter": attr_filter,
            "attr_stale": attr_stale,
            "image_set": image_set,
            "image_set_part": image_set_part,
        }
        if image_ids:
            export_config["explicit_image_ids_count"] = len(image_ids)
        if extra_config:
            export_config.update(extra_config)
        try:
            export_id = await _record_export_provenance(
                db,
                dataset_id=dataset_id,
                export_kind=export_kind,
                sidecar_target=sidecar_target,
                exported_image_ids=exported_image_ids,
                image_set=image_set,
                image_set_part=image_set_part,
                job_id=job_id,
                config_json=export_config,
                captions_only=captions_only,
                export_masks=export_masks,
            )
        except Exception as exc:
            # PM-013: all exported files and final manifests are already on disk;
            # never fail a finished export if provenance recording fails. Mark any
            # pre-existing sidecar stale best-effort so it never falsely describes
            # the newly overwritten folder as fresh.
            logger.warning(
                "Export finished (%d images) but failed to record provenance for dataset %s: %s",
                exported, dataset_id, exc, exc_info=True,
            )
            try:
                _mark_sidecar_stale_sync(sidecar_target / EXPORT_SIDECAR_FILENAME)
            except Exception:
                pass
            provenance_warning = (
                f"Export finished, but provenance could not be saved: {exc}"
            )

    loop_result: dict = {
        "exported": exported,
        "unlicensed_count": sum(1 for c in credits if not c["license"]),
        # The names actually written — a supersede, a numbered alternate and an
        # unchanged no-op all produce something other than CREDITS.md/licenses.csv,
        # so the completion message must not hardcode those two.
        "manifest_files": manifest_files,
    }
    if export_id is not None:
        loop_result["export_id"] = export_id
    if provenance_warning is not None:
        loop_result["provenance_warning"] = provenance_warning
    if export_masks:
        loop_result["masks_written"] = masks_written
        loop_result["masks_full_white"] = masks_full_white
        if mask_missing == "skip":
            loop_result["excluded_no_mask"] = excluded_no_mask
    return loop_result


_MASK_RESULT_KEYS = ("masks_written", "masks_full_white", "excluded_no_mask")


def _mask_dir_for(
    base: Path, export_masks: bool, captions_only: bool
) -> Path | None:
    if not export_masks or captions_only:
        return None
    base.mkdir(parents=True, exist_ok=True)
    return base


async def export_kohya(
    db: AsyncSession,
    dataset_id: str,
    output_dir: str,
    n_repeats: int = 10,
    concept_token: str = "concept",
    image_ids: list[str] | None = None,
    output_format: str = "original",
    jpeg_quality: int = 95,
    caption_format: str = "txt",
    resize_to: int | None = None,
    aesthetic_min: float | None = None,
    captioned_only: bool = False,
    exclude_flags: list[str] | None = None,
    style_sim_min: float | None = None,
    subfolders: list[str] | None = None,
    strip_metadata: bool = False,
    captions_only: bool = False,
    export_masks: bool = False,
    mask_labels: list[str] | None = None,
    mask_exclude_labels: list[str] | None = None,
    mask_invert: bool = False,
    mask_missing: str = "white",
    license_filter: list[str] | None = None,
    commercial_only: bool = False,
    exclude_unlicensed: bool = False,
    exclude_no_derivatives: bool = False,
    label_filter: list[str] | None = None,
    label_match: str = "any",
    label_missing: bool | None = None,
    attr_filter: list[dict] | None = None,
    attr_stale: bool | None = None,
    image_set: str | None = None,
    image_set_part: str | None = None,
    job_id: str | None = None,
) -> dict:
    exclude_flags = exclude_flags or []
    dest = Path(output_dir) / f"{n_repeats}_{concept_token}"
    dest.mkdir(parents=True, exist_ok=True)
    # Sibling conditioning_data_dir, mirroring the kohya masked-loss docs layout
    mask_dir = _mask_dir_for(
        Path(output_dir) / f"{n_repeats}_{concept_token}_mask", export_masks, captions_only
    )

    loop_result = await _run_export_loop(
        db, dataset_id, image_ids, dest, output_format, jpeg_quality,
        resize_to, aesthetic_min, captioned_only, exclude_flags, style_sim_min,
        job_id, "export", caption_format, subfolders=subfolders, strip_metadata=strip_metadata,
        captions_only=captions_only, mask_dir=mask_dir, mask_labels=mask_labels,
        mask_exclude_labels=mask_exclude_labels,
        mask_invert=mask_invert, mask_missing=mask_missing,
        license_filter=license_filter, commercial_only=commercial_only,
        exclude_no_derivatives=exclude_no_derivatives,
        exclude_unlicensed=exclude_unlicensed,
        label_filter=label_filter, label_match=label_match, label_missing=label_missing,
        attr_filter=attr_filter, attr_stale=attr_stale,
        image_set=image_set, image_set_part=image_set_part,
        manifest_dir=Path(output_dir),
        sidecar_dir=dest,
        export_kind="kohya",
        extra_config={"n_repeats": n_repeats, "concept_token": concept_token},
    )

    result = {"exported": loop_result["exported"], "output_dir": str(dest)}
    if mask_dir is not None:
        result["mask_dir"] = str(mask_dir)
    result["unlicensed_count"] = loop_result["unlicensed_count"]
    result["manifest_files"] = loop_result["manifest_files"]
    if "export_id" in loop_result:
        result["export_id"] = loop_result["export_id"]
    if "provenance_warning" in loop_result:
        result["provenance_warning"] = loop_result["provenance_warning"]
    result.update({k: loop_result[k] for k in _MASK_RESULT_KEYS if k in loop_result})
    return result


async def export_aitoolkit(
    db: AsyncSession,
    dataset_id: str,
    output_dir: str,
    concept_name: str = "concept",
    image_ids: list[str] | None = None,
    output_format: str = "original",
    jpeg_quality: int = 95,
    caption_format: str = "txt",
    resize_to: int | None = None,
    aesthetic_min: float | None = None,
    captioned_only: bool = False,
    exclude_flags: list[str] | None = None,
    style_sim_min: float | None = None,
    subfolders: list[str] | None = None,
    strip_metadata: bool = False,
    captions_only: bool = False,
    export_masks: bool = False,
    mask_labels: list[str] | None = None,
    mask_exclude_labels: list[str] | None = None,
    mask_invert: bool = False,
    mask_missing: str = "white",
    license_filter: list[str] | None = None,
    commercial_only: bool = False,
    exclude_unlicensed: bool = False,
    exclude_no_derivatives: bool = False,
    label_filter: list[str] | None = None,
    label_match: str = "any",
    label_missing: bool | None = None,
    attr_filter: list[dict] | None = None,
    attr_stale: bool | None = None,
    image_set: str | None = None,
    image_set_part: str | None = None,
    job_id: str | None = None,
) -> dict:
    exclude_flags = exclude_flags or []
    dest = Path(output_dir) / concept_name
    dest.mkdir(parents=True, exist_ok=True)
    # Sibling folder for the ai-toolkit dataset config's mask_path
    mask_dir = _mask_dir_for(
        Path(output_dir) / f"{concept_name}_mask", export_masks, captions_only
    )

    loop_result = await _run_export_loop(
        db, dataset_id, image_ids, dest, output_format, jpeg_quality,
        resize_to, aesthetic_min, captioned_only, exclude_flags, style_sim_min,
        job_id, "export", caption_format, subfolders=subfolders, strip_metadata=strip_metadata,
        captions_only=captions_only, mask_dir=mask_dir, mask_labels=mask_labels,
        mask_exclude_labels=mask_exclude_labels,
        mask_invert=mask_invert, mask_missing=mask_missing,
        license_filter=license_filter, commercial_only=commercial_only,
        exclude_no_derivatives=exclude_no_derivatives,
        exclude_unlicensed=exclude_unlicensed,
        label_filter=label_filter, label_match=label_match, label_missing=label_missing,
        attr_filter=attr_filter, attr_stale=attr_stale,
        image_set=image_set, image_set_part=image_set_part,
        manifest_dir=Path(output_dir),
        sidecar_dir=dest,
        export_kind="aitoolkit",
        extra_config={"concept_name": concept_name},
    )

    result = {"exported": loop_result["exported"], "output_dir": str(dest)}
    if mask_dir is not None:
        result["mask_dir"] = str(mask_dir)
    result["unlicensed_count"] = loop_result["unlicensed_count"]
    result["manifest_files"] = loop_result["manifest_files"]
    if "export_id" in loop_result:
        result["export_id"] = loop_result["export_id"]
    if "provenance_warning" in loop_result:
        result["provenance_warning"] = loop_result["provenance_warning"]
    result.update({k: loop_result[k] for k in _MASK_RESULT_KEYS if k in loop_result})
    return result


async def export_plain(
    db: AsyncSession,
    dataset_id: str,
    output_dir: str,
    image_ids: list[str] | None = None,
    output_format: str = "original",
    jpeg_quality: int = 95,
    resize_to: int | None = None,
    aesthetic_min: float | None = None,
    captioned_only: bool = False,
    exclude_flags: list[str] | None = None,
    style_sim_min: float | None = None,
    subfolders: list[str] | None = None,
    strip_metadata: bool = False,
    captions_only: bool = False,
    export_masks: bool = False,
    mask_labels: list[str] | None = None,
    mask_exclude_labels: list[str] | None = None,
    mask_invert: bool = False,
    mask_missing: str = "white",
    license_filter: list[str] | None = None,
    commercial_only: bool = False,
    exclude_unlicensed: bool = False,
    exclude_no_derivatives: bool = False,
    label_filter: list[str] | None = None,
    label_match: str = "any",
    label_missing: bool | None = None,
    attr_filter: list[dict] | None = None,
    attr_stale: bool | None = None,
    image_set: str | None = None,
    image_set_part: str | None = None,
    job_id: str | None = None,
) -> dict:
    exclude_flags = exclude_flags or []
    out = Path(output_dir)
    if captions_only:
        dest_dir = out
    else:
        dest_dir = out / "images"
    dest_dir.mkdir(parents=True, exist_ok=True)
    mask_dir = _mask_dir_for(out / "masks", export_masks, captions_only)

    loop_result = await _run_export_loop(
        db, dataset_id, image_ids, dest_dir, output_format, jpeg_quality,
        resize_to, aesthetic_min, captioned_only, exclude_flags, style_sim_min,
        job_id, "export", None, accumulate_plain=True, subfolders=subfolders,
        strip_metadata=strip_metadata, captions_only=captions_only,
        mask_dir=mask_dir, mask_labels=mask_labels,
        mask_exclude_labels=mask_exclude_labels,
        mask_invert=mask_invert, mask_missing=mask_missing,
        license_filter=license_filter, commercial_only=commercial_only,
        exclude_no_derivatives=exclude_no_derivatives,
        exclude_unlicensed=exclude_unlicensed,
        label_filter=label_filter, label_match=label_match, label_missing=label_missing,
        attr_filter=attr_filter, attr_stale=attr_stale,
        image_set=image_set, image_set_part=image_set_part,
        manifest_dir=Path(output_dir),
        sidecar_dir=Path(output_dir),
        export_kind="plain",
    )

    result = {"exported": loop_result["exported"], "output_dir": output_dir}
    if mask_dir is not None:
        result["mask_dir"] = str(mask_dir)
    result["unlicensed_count"] = loop_result["unlicensed_count"]
    result["manifest_files"] = loop_result["manifest_files"]
    if "export_id" in loop_result:
        result["export_id"] = loop_result["export_id"]
    if "provenance_warning" in loop_result:
        result["provenance_warning"] = loop_result["provenance_warning"]
    result.update({k: loop_result[k] for k in _MASK_RESULT_KEYS if k in loop_result})
    return result


async def preview_export(
    db: AsyncSession,
    dataset_id: str,
    aesthetic_min: float | None = None,
    captioned_only: bool = False,
    exclude_flags: list[str] | None = None,
    style_sim_min: float | None = None,
    subfolders: list[str] | None = None,
    export_masks: bool = False,
    mask_labels: list[str] | None = None,
    mask_exclude_labels: list[str] | None = None,
    mask_missing: str = "white",
    license_filter: list[str] | None = None,
    commercial_only: bool = False,
    exclude_unlicensed: bool = False,
    exclude_no_derivatives: bool = False,
    label_filter: list[str] | None = None,
    label_match: str = "any",
    label_missing: bool | None = None,
    attr_filter: list[dict] | None = None,
    attr_stale: bool | None = None,
    image_set: str | None = None,
    image_set_part: str | None = None,
) -> dict:
    exclude_flags = exclude_flags or []

    query = select(
        Image.id, Image.filename, Image.caption_text,
        Image.aesthetic_score, Image.aesthetic_model, Image.quality_flags,
        Image.style_similarity_score,
        Image.scores_stale,
        Image.source_name, Image.source_url, Image.license, Image.attribution,
    ).where(Image.dataset_id == dataset_id)
    if subfolders is not None:
        query = query.where(Image.subfolder.in_(subfolders))
    # Narrows, exactly as in `_run_export_loop` — the preview's count must equal
    # the count the export actually writes.
    for clause in label_filter_clause(label_filter, label_match, label_missing):
        query = query.where(clause)
    if attr_filter:
        for clause in attribute_service.attr_filter_clauses(dataset_id, attr_filter):
            query = query.where(clause)
    if attr_stale is not None:
        query = query.where(attribute_service.attr_stale_clause(dataset_id, attr_stale))
    if image_set:
        query = query.where(
            image_set_service.set_filter(image_set, image_set_part, dataset_id=dataset_id)
        )
    result = await db.execute(query)
    rows = result.all()

    exclude_set = set(mask_exclude_labels or [])
    ids_with_detections: set[str] = set()
    if export_masks:
        # Effective include: an image counts as "with detections" only if it has
        # an include-label detection. Exclusion wins, so exclude-only images are
        # "without detections" (mirrors _fetch_detections_by_image in the export).
        run_det_query = True
        det_query = (
            select(Detection.image_id)
            .join(Image, Detection.image_id == Image.id)
            .where(Image.dataset_id == dataset_id)
            .distinct()
        )
        if mask_labels:
            effective = [l for l in mask_labels if l not in exclude_set]
            if effective:
                det_query = det_query.where(Detection.label.in_(effective))
            else:
                run_det_query = False  # every include label is also excluded
        elif exclude_set:
            det_query = det_query.where(Detection.label.notin_(list(exclude_set)))
        if run_det_query:
            det_result = await db.execute(det_query)
            ids_with_detections = {r.image_id for r in det_result.all()}

    ds_defaults = await _dataset_defaults(db, dataset_id)

    total = len(rows)
    will_export = 0
    excl_license = 0
    unlicensed = 0
    excl_aesthetic = 0
    excl_uncaptioned = 0
    excl_flagged = 0
    excl_style_sim = 0
    unlicensed_will_export = 0
    freetext_will_export = 0
    stale_scores = 0
    stale_scores_will_export = 0
    aesthetic_models: dict[str, int] = {}
    aesthetic_models_will_export: dict[str, int] = {}
    without_detections = 0
    sample_files: list[dict] = []

    for r in rows:
        low_aes = aesthetic_min is not None and (r.aesthetic_score is None or r.aesthetic_score < aesthetic_min)
        no_cap = captioned_only and not r.caption_text
        flagged = bool(exclude_flags) and any((r.quality_flags or {}).get(f) for f in exclude_flags)
        low_sim = style_sim_min is not None and (r.style_similarity_score is None or r.style_similarity_score < style_sim_min)

        # The license filters operate on the *effective* value, so inheritance is
        # resolved here rather than reading `r.license`. A per-license breakdown is
        # deliberately not returned — Stats owns that view, via its Licenses panel.
        if r.scores_stale:
            stale_scores += 1
        if r.aesthetic_model:
            aesthetic_models[r.aesthetic_model] = aesthetic_models.get(r.aesthetic_model, 0) + 1

        lic = resolve_provenance(r, ds_defaults)["license"]
        if not lic:
            unlicensed += 1
        bad_license = (
            (exclude_unlicensed and not lic)
            or (bool(license_filter) and lic not in (license_filter or []))
            or (commercial_only and not allows_commercial(lic))
            or (exclude_no_derivatives and license_info(lic).no_derivatives)
        )
        if bad_license:
            excl_license += 1

        if low_aes:
            excl_aesthetic += 1
        if no_cap:
            excl_uncaptioned += 1
        if flagged:
            excl_flagged += 1
        if low_sim:
            excl_style_sim += 1

        if not (low_aes or no_cap or flagged or low_sim or bad_license):
            no_det = export_masks and r.id not in ids_with_detections
            if no_det:
                without_detections += 1
                # skip policy: these images are excluded from the export entirely
                if mask_missing == "skip":
                    continue
            will_export += 1
            if r.scores_stale:
                stale_scores_will_export += 1
            if r.aesthetic_model:
                aesthetic_models_will_export[r.aesthetic_model] = (
                    aesthetic_models_will_export.get(r.aesthetic_model, 0) + 1
                )
            if not lic:
                unlicensed_will_export += 1
            elif lic.lower().startswith(OTHER_PREFIX):
                freetext_will_export += 1
            if len(sample_files) < 5:
                caption = r.caption_text or ""
                sample_files.append({"image": r.filename, "caption_preview": caption[:80]})

    preview: dict = {
        "image_count": total,
        "will_export": will_export,
        "captioned_count": sum(1 for r in rows if r.caption_text),
        "excluded_low_aesthetic": excl_aesthetic,
        "excluded_uncaptioned": excl_uncaptioned,
        "excluded_flagged": excl_flagged,
        "excluded_style_sim": excl_style_sim,
        "excluded_license": excl_license,
        # Counted over the whole dataset scope, not just what will export — the
        # point of the warning is "you have unlicensed images", which stays true
        # whether or not the current filters happen to drop them.
        "unlicensed_count": unlicensed,
        # …but whether they *ship* depends on every filter, not just the license
        # ones. Derived here rather than in the client, which could only guess
        # from the license flags and so claimed "they still export" whenever a
        # caption or aesthetic filter had already dropped them.
        "unlicensed_will_export": unlicensed_will_export,
        # The two redistribution-safety filters disagree about free text, on
        # purpose: `commercial_only` treats an unknown license as "no" and drops
        # it, while `exclude_no_derivatives` drops only licenses *known* to be ND
        # and keeps it. So an `other:` license reading "CC BY-ND (custom)" ships
        # from a run that ticked "exclude no-derivatives". Counting it here is
        # what makes that visible before the export runs, rather than a surprise
        # afterwards. Only the will-export figure: "this dataset has free-text
        # licenses" is already on the Stats Licenses panel — what is invisible is
        # that they survive the ND filter.
        "freetext_will_export": freetext_will_export,
        # Images whose pixels were rewritten in place after they were scored.
        # Same whole-dataset-scope / survives-every-filter split as the unlicensed
        # pair above, and for the same reason. This is where the damage from a
        # stale score actually lands: `exclude_flags` drops images on flags
        # computed against pixels that no longer exist, so an export can be
        # silently dropping keepers and shipping rejects.
        "stale_scores_count": stale_scores,
        "stale_scores_will_export": stale_scores_will_export,
        # Which models produced the aesthetic scores in scope, as {marker: count}
        # — the same whole-scope / will-export pair as the two advisories above.
        # Dicts rather than a "mixed" boolean because the useful sentence is
        # "1,204 by LAION, 766 by V2.5": the skew is what tells a user whether an
        # `aesthetic_min` threshold is over- or under-including, since the two
        # scales are not comparable. Advisory only — nothing here changes
        # `will_export` or contributes an exclusion row.
        "aesthetic_models": aesthetic_models,
        "aesthetic_models_will_export": aesthetic_models_will_export,
        "sample_files": sample_files,
    }
    if export_masks:
        preview["images_without_detections"] = without_detections
    return preview


_MAX_SIDECAR_BYTES = 1_048_576


def _inspect_sidecars_sync(items: list[tuple[str, str]]) -> dict[str, str]:
    """Check `.crucible-export.json` sidecar presence/freshness for `(export_id, output_dir)`.

    Returns `"ok"`, `"stale"`, or `"missing"` per export ID. Runs off the event loop in an
    executor; any filesystem, size-limit, or JSON error yields `"missing"` and never raises.
    """
    out: dict[str, str] = {}
    for export_id, output_dir in items:
        if not output_dir:
            out[export_id] = "missing"
            continue
        try:
            sidecar_path = Path(output_dir) / EXPORT_SIDECAR_FILENAME
            if not sidecar_path.is_file() or sidecar_path.stat().st_size > _MAX_SIDECAR_BYTES:
                out[export_id] = "missing"
                continue
            doc = json.loads(sidecar_path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                out[export_id] = "missing"
                continue
            if doc.get("export_id") != export_id:
                # Folder was overwritten by a later export — this older record's sidecar is gone.
                out[export_id] = "missing"
            elif doc.get("stale") is True:
                out[export_id] = "stale"
            else:
                out[export_id] = "ok"
        except Exception:
            out[export_id] = "missing"
    return out


async def list_dataset_exports(
    db: AsyncSession,
    dataset_id: str,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return recent durable `DatasetExport` rows for `dataset_id`, newest first.

    Batch-loads linked snapshot names and image set labels, and inspects
    `.crucible-export.json` sidecars in a thread executor without returning the
    potentially huge `image_ids` array.
    """
    # Select only scalar columns so listing never hydrates potentially huge `image_ids`
    # or `config_json` blobs from SQLite.
    rows = list(
        (
            await db.execute(
                select(
                    DatasetExport.id,
                    DatasetExport.dataset_id,
                    DatasetExport.version_id,
                    DatasetExport.version_dirty,
                    DatasetExport.image_set_id,
                    DatasetExport.image_set_part,
                    DatasetExport.job_id,
                    DatasetExport.export_kind,
                    DatasetExport.output_dir,
                    DatasetExport.image_count,
                    DatasetExport.created_at,
                )
                .where(DatasetExport.dataset_id == dataset_id)
                .order_by(DatasetExport.created_at.desc())
                .limit(limit)
            )
        ).all()
    )
    if not rows:
        return []

    version_ids = {r.version_id for r in rows if r.version_id}
    versions_by_id: dict[str, DatasetVersion] = {}
    if version_ids:
        vrows = (
            await db.execute(select(DatasetVersion).where(DatasetVersion.id.in_(version_ids)))
        ).scalars().all()
        versions_by_id = {v.id: v for v in vrows}

    set_ids = {r.image_set_id for r in rows if r.image_set_id}
    sets_by_id: dict[str, ChatImageSet] = {}
    if set_ids:
        srows = (
            await db.execute(select(ChatImageSet).where(ChatImageSet.id.in_(set_ids)))
        ).scalars().all()
        sets_by_id = {s.id: s for s in srows}

    loop = asyncio.get_running_loop()
    sidecar_map = await loop.run_in_executor(
        None, _inspect_sidecars_sync, [(r.id, r.output_dir) for r in rows]
    )

    out: list[dict[str, Any]] = []
    for r in rows:
        ver = versions_by_id.get(r.version_id) if r.version_id else None
        set_row = sets_by_id.get(r.image_set_id) if r.image_set_id else None
        set_label: str | None = None
        if r.image_set_id:
            if set_row is not None:
                set_label = image_set_service.describe_set(set_row, r.image_set_part)
            else:
                set_label = image_set_service.describe_set_brief(None, r.image_set_part)
        out.append(
            {
                "id": r.id,
                "dataset_id": r.dataset_id,
                "version_id": r.version_id,
                "version_name": ver.name if ver is not None else None,
                "version_dirty": r.version_dirty,
                "image_set_id": r.image_set_id,
                "image_set_label": set_label,
                "image_set_part": r.image_set_part,
                "job_id": r.job_id,
                "export_kind": r.export_kind,
                "output_dir": r.output_dir,
                "image_count": r.image_count,
                "created_at": r.created_at,
                "sidecar_status": sidecar_map.get(r.id, "missing"),
            }
        )
    return out

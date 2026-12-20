import asyncio
import json
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from sqlalchemy import (
    String, and_, case, delete, func, literal_column, or_, select, type_coerce, update as sa_update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, undefer

from backend.config import settings
from backend.services.comfy_metadata import needs_reparse
from backend.job_outcome import failure_summary, note_failure
from backend.utils import ALLOWED_FLAG_KEYS, OUT_OF_TREE_MSG, InsufficientDiskSpaceError, replace_retrying, caption_match_clause, chunked, contained_path, copy_with_sidecar, normalize_image_format, normalize_subfolder, parse_id_list_param, parse_license_filter_param, poster_path_for, record_in_place, rename_with_sidecar, require_free_space, safe_dataset_path, slugify_filename, sql_subtree, thumbnail_path_for, unique_filename_with_thumb, validate_label_filter_params
from backend.database import get_db
from backend.ml import device as _device
from backend.media_types import media_kind_for
from backend.licenses import (
    PROVENANCE_FIELDS,
    copy_provenance,
    materialize_by_source,
    merge_provenance,
    resolve_provenance,
)
from backend.services.contact_sheet import (
    MAX_SHEET_PIXELS, MAX_SHEET_SIDE, SheetCell, SheetOptions, region_aspect, render_contact_sheet, sheet_size,
)
from backend.models import BackgroundJob, Dataset, Image, Video
from backend.models.detection import Detection
from backend.schemas.detection import DetectionOut
from backend.schemas.image import (
    BatchCopyDatasetResult,
    BatchCropRequest,
    BatchMoveDatasetRequest,
    BatchMoveSubfolderRequest,
    BatchResizeRequest,
    BatchReorderRequest,
    BulkCountRequest,
    BulkDeleteRequest,
    BulkProvenanceRequest,
    BulkProvenanceResult,
    BulkRenameRequest,
    BulkThumbnailRequest,
    ImageCropRequest,
    ImageFilterParams,
    ImageIdsParams,
    CompareImage,
    ContactSheetRequest,
    ImageListItem,
    ImagesByIdsRequest,
    ImageListParams,
    ImageOut,
    ImageProvenanceUpdate,
    ImageResizeRequest,
    RenameImageRequest,
    SimilarCaptionsOut,
)
from backend.services.dataset_service import refresh_stats, refresh_stats_after_abort
from backend.services import content_groups_service, look_for_service, similar_captions_service, version_service
from backend.services.dataset_busy import ensure_not_busy
from backend.services.detection_service import remap_detections_for_crop
from backend.services.duplicate_service import carry_duplicate_flags, prune_orphaned_duplicate_flags
from backend.services.gate_flags import clear_gate_flags_outside_rejects, under_rejects
from backend.services.image_move import move_to_subfolder
from backend.services.image_delete import unlink_files_for_rows, unlink_image_files
from backend.services.label_service import copy_labels, label_filter_clause, labels_by_image
from backend.services.image_service import (
    aspect_crop_rect,
    crop_image_to_dest,
    decode_for_ingest,
    extract_generation_metadata,
    generate_thumbnail,
    resize_image,
    temp_sibling,
)
from backend.services.video_service import UnreadableVideoError, claimed_poster_stems, probe_and_poster
from backend.workers.job_queue import job_queue

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/images", tags=["images"])


def _write_upload_sync(src_fileobj, dest: Path, thumb_path: str) -> tuple[dict, dict | None, dict]:
    """Persist one upload and derive its metadata + thumbnail + provenance off the event loop.

    `src_fileobj` is an UploadFile's SpooledTemporaryFile; sync reads of it are safe in a thread.
    A browser upload carries no scraper sidecar, so only EXIF is available here.
    """
    with open(dest, "wb") as f:
        shutil.copyfileobj(src_fileobj, f)
    read = decode_for_ingest(str(dest), thumb_path)
    return read.info, read.gen_meta, read.embedded_provenance or {}


def _write_video_upload_sync(src_fileobj, dest: Path, poster_path: Path) -> tuple[dict, str | None]:
    """Persist one uploaded video, read its header and cut its poster off the event loop.

    The probe doubles as the ingest gate — cv2 cannot open a truncated or
    zero-byte file — so a rejected upload is removed again rather than left as
    an orphan in videos/ that no row points at. The poster is not a gate: a
    video whose frames will not decode still ingests with `poster_path` NULL.
    """
    with open(dest, "wb") as f:
        shutil.copyfileobj(src_fileobj, f)
    try:
        return probe_and_poster(dest, poster_path)
    except BaseException:
        # Every failure removes the bytes, not just the gate's. `probe_and_poster`
        # shields `generate_poster` alone, so `probe_video` still raises cv2's
        # lazy `ImportError` (a headless host with no libGL), a raw `cv2.error`
        # or a `MemoryError` straight through — and those left the file behind in
        # videos/ with no row for the next folder sync to adopt.
        dest.unlink(missing_ok=True)
        raise

_ALLOWED_SCORE_FIELDS = frozenset({
    "aesthetic_score", "blur_score", "noise_score", "uniformity_score",
    "watermark_score", "color_score", "saturation_score", "luminance_score",
    "style_similarity_score",
})

# Every value `GET /images/`'s `sort` param may take. An unknown one is coerced
# to `created_at`, never rejected — a stale `sortIdx` persisted in
# `gallery-state-${datasetId}` must degrade to a working gallery, not a 400.
#
# The allowlist exists because the ordering block reaches `Image` by `getattr`,
# and `Image` has attributes that are not columns: `?sort=metadata`,
# `?sort=dataset` (the relationship) and `?sort=has_dino_layer_embeddings` (the
# property) each returned something SQLAlchemy cannot order by and raised a
# **500**. The fallback in the `getattr` call only ever caught names that do not
# exist at all.
_ALLOWED_SORT_FIELDS = _ALLOWED_SCORE_FIELDS | {
    "created_at", "updated_at", "filename", "file_size_bytes",
    "width", "height", "caption_token_count", "sort_order",
    # `_ALLOWED_SCORE_FIELDS` omits NSFW for *filter* reasons — that set also
    # drives the score filters, the Stats histograms and `score_filters`, all of
    # which exclude it deliberately. Sorting is a separate question, and
    # inheriting the filter set silently removed an ordering that worked before
    # this allowlist existed. Do not add it to `_ALLOWED_SCORE_FIELDS`.
    "nsfw_score",
    # Frame lineage. Both get an explicit nulls-last ordering below.
    "source_timestamp_ms", "source_shot_index",
    # The caption check's log-odds, ascending = the likeliest mismatches first.
    # Nulls last too: an unchecked image has no place in that order.
    "caption_match_logodds",
}

# Lineage sorts need nulls-last, or an ASC sort would float every non-frame
# image to the top (and every unchecked one, for the caption check). Every
# gallery sort (this branch included) ends with `_ROWID` in the sort's own
# direction, so OFFSET paging is deterministic: ties are never left to SQLite's
# scan order.
_NULLS_LAST_SORT_FIELDS = frozenset(
    {"source_timestamp_ms", "source_shot_index", "caption_match_logodds"}
)

# The tie-breaker every gallery sort ends with. `Image.id` is a string key, so
# `images` keeps SQLite's hidden integer `rowid`, and every index entry already
# ends with it: `ORDER BY aesthetic_score DESC, rowid DESC` is exactly
# `ix_images_dataset_aesthetic` read backwards, with no sort step. Any other
# tie-breaker (`created_at`, `id`) is in no index after a score, and with one
# the planner drops the score's index and sorts the whole dataset for each page
# (PM-036). SQLAlchemy has no attribute for `rowid`, hence the literal — which
# names the table, so it works on a plain `Image` select and not on an alias.
_ROWID = literal_column("images.rowid")

def _apply_bulk_filters(query, image_ids, subfolder, quality_flags, include_flagged: bool = False):
    if image_ids is not None:
        # One literal `IN`, so the list is capped rather than chunked (the
        # callers build a single statement). Read at call time: tests patch it.
        image_ids = list(dict.fromkeys(image_ids))
        if len(image_ids) > SELECT_ALL_ID_CAP:
            raise HTTPException(
                422,
                f"Too many images selected ({len(image_ids):,}); at most "
                f"{SELECT_ALL_ID_CAP:,} can be sent at once. Narrow the selection or use a subfolder.",
            )
        query = query.where(Image.id.in_(image_ids))
    elif subfolder is not None:
        query = query.where(Image.subfolder == normalize_subfolder(subfolder))
    if quality_flags:
        valid_flags = [f for f in quality_flags if f in ALLOWED_FLAG_KEYS]
        if valid_flags:
            if include_flagged:
                query = query.where(or_(*[Image.quality_flags[f].as_boolean().is_(True) for f in valid_flags]))
            else:
                query = query.where(and_(*[Image.quality_flags[f].as_boolean().is_not(True) for f in valid_flags]))
    return query



# Cap on `GET /images/ids`. It bounds the response *and* every batch request
# body that follows from the selection it hands back — a 200k-id POST is a
# different problem from a 200k-id GET, and this is the one place both are
# bounded. `_apply_bulk_filters` (bulk-count, bulk-provenance, bulk-rename,
# bulk-delete, bulk-thumbnails) binds the whole id list in one `IN`, so it
# refuses a longer list with a 422 at this value; that is why the cap must stay
# under SQLite's 32,766 bind-parameter ceiling. `batch/move-dataset` and
# `batch/copy-dataset` still bind every id in one unchunked statement and are
# NOT capped: a body over 32,766 ids 500s there until they are chunked (they
# wait for M4, which rewrites both routes). 20,000 is twice `utils.chunked`'s
# default with a 1.6x margin to that ceiling; raising it means re-checking
# `_apply_bulk_filters` first.
SELECT_ALL_ID_CAP = 20_000


def _apply_image_filters(q, f: ImageFilterParams):
    """Narrow `q` by `dataset_id` plus every filter in `f`.

    Shared verbatim by the three endpoints that must describe the same view —
    `GET /images/`, `GET /images/count` and `GET /images/ids` — so a filter
    reaches all three or none. Takes any select shape: the license block's
    `join(Dataset, …)` carries `_count_query`'s `select(func.count())` as
    happily as a `select(Image)`, and no clause here depends on the columns
    selected.

    The two 400s live here rather than in the routes so bad input is rejected
    identically by all three; a count that silently ignored an invalid
    `score_field` the grid rejected would offer a number for a view that does
    not exist.
    """
    if f.score_field and f.score_field not in _ALLOWED_SCORE_FIELDS:
        raise HTTPException(400, f"Invalid score_field: {f.score_field}")
    if f.quality_flag and f.quality_flag not in ALLOWED_FLAG_KEYS:
        raise HTTPException(400, f"Invalid quality_flag: {f.quality_flag}")
    # Unconditionally, not inside the label block below: `?label_match=either`
    # with no filter is still bad input, and all three endpoints must reject it
    # identically. The same validator runs in the export request path.
    label_ids = validate_label_filter_params(
        parse_id_list_param(f.label_filter, "label_filter"), f.label_match, f.label_missing
    )
    # Built (and so validated) up front for the same reason.
    caption_match = (
        caption_match_clause(f.caption_match) if f.caption_match is not None else None
    )

    if f.look_for_answer is not None and f.look_for_answer not in ("yes", "no"):
        raise HTTPException(400, f"Invalid look_for_answer: {f.look_for_answer}")
    if f.look_for_answer is not None and f.look_for_run is None:
        raise HTTPException(400, "look_for_answer needs look_for_run")
    if f.content_typical is not None and f.content_typical not in content_groups_service.TYPICAL:
        raise HTTPException(400, f"Invalid content_typical: {f.content_typical}")
    if f.content_typical is not None and f.content_group is None:
        raise HTTPException(400, "content_typical needs content_group")

    q = q.where(Image.dataset_id == f.dataset_id)

    if f.look_for_run is not None:
        # Uncorrelated IN when dataset_id is known (drives from `ix_look_for_results_run_answer_rank`),
        # never a join on the outer query, so `/images/count` counts each image once.
        q = q.where(look_for_service.answer_filter(
            f.look_for_run, f.look_for_answer or "yes", dataset_id=f.dataset_id,
        ))
    if f.content_group is not None:
        q = q.where(content_groups_service.group_filter(
            f.content_group, f.content_typical, dataset_id=f.dataset_id,
        ))

    if f.captioned is True:
        q = q.where(Image.caption_text != "")
    elif f.captioned is False:
        q = q.where(Image.caption_text == "")
    if caption_match is not None:
        q = q.where(caption_match)

    if f.search:
        term = f"%{f.search}%"
        q = q.where(or_(Image.original_filename.ilike(term), Image.caption_text.ilike(term)))

    # Score filtering — score_field selects the column; defaults to aesthetic_score
    score_col = getattr(Image, f.score_field) if f.score_field else Image.aesthetic_score
    if f.score_is_null is True:
        q = q.where(score_col.is_(None))
    else:
        if f.min_score is not None:
            q = q.where(score_col >= f.min_score)
        if f.max_score is not None:
            q = q.where(score_col <= f.max_score)
        if f.max_score_lt is not None:
            q = q.where(score_col < f.max_score_lt)

    if f.quality_flag:
        q = q.where(Image.quality_flags[f.quality_flag].as_boolean() == True)  # noqa: E712

    if f.file_size_min is not None:
        q = q.where(Image.file_size_bytes >= f.file_size_min)
    if f.file_size_max is not None:
        q = q.where(Image.file_size_bytes <= f.file_size_max)

    if f.mp_min is not None:
        q = q.where(Image.width * Image.height >= int(f.mp_min * 1_000_000))
    if f.mp_max is not None:
        q = q.where(Image.width * Image.height < int(f.mp_max * 1_000_000))

    if f.ar_min is not None:
        q = q.where(Image.width >= f.ar_min * Image.height)
    if f.ar_max is not None:
        q = q.where(Image.width < f.ar_max * Image.height)

    if f.short_side_max is not None:
        q = q.where(func.min(Image.width, Image.height) < f.short_side_max)

    if f.scores_stale is not None:
        q = q.where(Image.scores_stale == f.scores_stale)

    if f.in_rejects is not None:
        q = q.where(under_rejects() if f.in_rejects else ~under_rejects())

    if f.format_filter:
        q = q.where(Image.format == f.format_filter)

    if f.subfolder is not None:
        # Exact, never LIKE: LIKE ignores case, so `knight` also listed `Knight/a`,
        # and `/images/ids` handed those rows to select-all's bulk ops (PM-034).
        q = q.where(sql_subtree(Image.subfolder, f.subfolder))

    # Frame lineage — every frame this video produced, wherever curation has since
    # filed it. The column is indexed, so this is a plain equality: no join, no
    # EXISTS. Truthiness rather than `is not None` (unlike `subfolder`, "" carries
    # no meaning here), and no allowlist — the value is an opaque uuid and an
    # unknown one correctly returns zero rows.
    if f.source_video_id:
        q = q.where(Image.source_video_id == f.source_video_id)

    if f.detection_label:
        q = q.where(
            select(Detection.id)
            .where(Detection.image_id == Image.id, Detection.label.ilike(f"%{f.detection_label}%"))
            .exists()
        )

    # Detection-driven filters for Stats "Detections & Masks" click-through.
    # Exact label + score conditions combine into ONE EXISTS subquery so they all
    # apply to the *same* detection row (a row scoring low on one label must not be
    # matched via a different high-scoring label).
    if (
        f.detection_label_exact is not None
        or f.detection_score_min is not None
        or f.detection_score_max is not None
        or f.detection_score_null is True
    ):
        det_conds = [Detection.image_id == Image.id]
        if f.detection_label_exact is not None:
            det_conds.append(Detection.label == f.detection_label_exact)
        if f.detection_score_null is True:
            det_conds.append(Detection.score.is_(None))
        else:
            if f.detection_score_min is not None:
                det_conds.append(Detection.score >= f.detection_score_min)
            if f.detection_score_max is not None:
                det_conds.append(Detection.score < f.detection_score_max)
        q = q.where(select(Detection.id).where(*det_conds).exists())

    # Mask coverage — per-image SUM(mask_area) clamped to 1.0; min inclusive, max
    # exclusive (matching caption filters). Requires ≥1 detection (EXISTS) so the
    # click-through population matches the coverage histogram.
    if f.mask_coverage_min is not None or f.mask_coverage_max is not None:
        cov_subq = (
            select(func.coalesce(func.sum(Detection.mask_area), 0.0))
            .where(Detection.image_id == Image.id)
            .scalar_subquery()
        )
        cov_expr = case((cov_subq > 1.0, 1.0), else_=cov_subq)
        q = q.where(
            select(Detection.id).where(Detection.image_id == Image.id).exists()
        )
        if f.mask_coverage_min is not None:
            q = q.where(cov_expr >= f.mask_coverage_min)
        if f.mask_coverage_max is not None:
            q = q.where(cov_expr < f.mask_coverage_max)

    # Detections-per-image count — correlated COUNT coalesced to 0 so the "0"
    # bucket (images with no detections) works naturally.
    if f.detection_count_min is not None or f.detection_count_max is not None:
        count_subq = (
            select(func.count(Detection.id))
            .where(Detection.image_id == Image.id)
            .scalar_subquery()
        )
        count_expr = func.coalesce(count_subq, 0)
        if f.detection_count_min is not None:
            q = q.where(count_expr >= f.detection_count_min)
        if f.detection_count_max is not None:
            q = q.where(count_expr <= f.detection_count_max)

    # Labels — the second facet alongside the subfolder tree. Correlated EXISTS
    # only (built by `label_service.label_filter_clause`), never a join: `/count`
    # runs this same builder over `select(func.count())`, so a join to
    # `image_labels` would count a two-label image twice and duplicate its row in
    # `/images/`. The license block below stays the only one that mutates the
    # FROM clause, and stays last.
    if label_ids or f.label_missing is not None:
        for clause in label_filter_clause(label_ids, f.label_match or "any", f.label_missing):
            q = q.where(clause)

    if f.score_filters:
        try:
            # `sf`, not `f` — `f` is the filter model in this scope now.
            for sf in json.loads(f.score_filters):
                field = sf.get("field", "")
                if field not in _ALLOWED_SCORE_FIELDS:
                    continue
                col = getattr(Image, field)
                mn = sf.get("min")
                mx = sf.get("max")
                if mn is not None:
                    q = q.where(col >= float(mn))
                if mx is not None:
                    q = q.where(col <= float(mx))
        except (json.JSONDecodeError, ValueError, AttributeError):
            pass

    if f.caption_words_min is not None or f.caption_words_max is not None:
        wc_expr = case(
            (
                (Image.caption_text.is_(None)) | (func.trim(Image.caption_text) == ""),
                0,
            ),
            else_=(
                func.length(func.trim(Image.caption_text))
                - func.length(func.replace(func.trim(Image.caption_text), " ", ""))
                + 1
            ),
        )
        if f.caption_words_min is not None:
            q = q.where(wc_expr >= f.caption_words_min)
        if f.caption_words_max is not None:
            q = q.where(wc_expr < f.caption_words_max)

    if f.caption_tokens_min is not None or f.caption_tokens_max is not None:
        # Token counts are persisted in Image.caption_token_count (kept in sync by the
        # caption_text listener), so filtering is plain SQL — min inclusive, max exclusive,
        # empty caption = 0. Avoid wrapping the column in `coalesce()` when `min > 0` so
        # SQLite can use `ix_images_dataset_caption_tokens` directly.
        if f.caption_tokens_min is not None:
            if f.caption_tokens_min > 0:
                q = q.where(Image.caption_token_count >= f.caption_tokens_min)
            else:
                q = q.where(func.coalesce(Image.caption_token_count, 0) >= f.caption_tokens_min)
        if f.caption_tokens_max is not None:
            if f.caption_tokens_max > 0:
                q = q.where(or_(
                    Image.caption_token_count.is_(None),
                    Image.caption_token_count < f.caption_tokens_max,
                ))
            else:
                q = q.where(func.coalesce(Image.caption_token_count, 0) < f.caption_tokens_max)

    # License filter operates on the *effective* value — an image with NULL
    # license carries its dataset's default, so the filter must join and
    # coalesce rather than test Image.license alone.
    effective_license = func.coalesce(func.nullif(Image.license, ""), Dataset.license, "")
    if f.license_filter or f.license_missing is not None:
        q = q.join(Dataset, Dataset.id == Image.dataset_id)
        if f.license_missing is True:
            q = q.where(effective_license == "")
        elif f.license_missing is False:
            q = q.where(effective_license != "")
        if f.license_filter:
            # JSON array, not comma-separated: an `other:<free text>` id may
            # contain commas. Same encoding as the export preview.
            parsed = parse_license_filter_param(f.license_filter) or []
            if parsed and any(not v for v in parsed):
                # `""` is a meaningful entry for the *export* filters ("no license
                # recorded"), so a client can reasonably send it here too — but
                # this endpoint expresses that through `license_missing`. Dropping
                # the blank silently narrows a mixed list to the non-blank ids
                # (returning fewer images than asked for), and an all-blank list
                # to no filter at all (returning every image). Both are silent
                # lies, so any blank entry is a 400.
                raise HTTPException(
                    400,
                    "license_filter contains an empty entry; use license_missing=true "
                    "to select images with no license recorded",
                )
            if parsed:
                q = q.where(effective_license.in_(parsed))

    return q


def _apply_image_ordering(q, sort: str, order: str, content_group: str | None = None):
    """Order `q` the way the gallery grid is ordered.

    Split out of the filter chain so `GET /images/ids` hands back the *first N
    in the order the user is looking at* rather than an arbitrary slice. Safe to
    apply after every filter even though this block used to sit between two of
    them: `where` clauses accumulate order-independently.

    Every ordering ends with `_ROWID` **in the sort's own direction**, so ties
    such as NULL scores or equal timestamps cannot make OFFSET paging repeat or
    skip an image, and a sort on an indexed column still reads straight off its
    index (PM-036; `backend/tests/test_image_sort_plan.py` reads the plan of
    every sort and fails on a lost index).

    What `rowid` promises: it is unique at any moment, which is all paging needs
    between two requests. It is not permanent — a `VACUUM` or a table rebuild
    in a migration may renumber it — but both copy the table in `rowid` order,
    so the *order* of ties survives. Ties therefore fall in insertion order,
    reversed under a descending sort.

    `q` must select from the plain `Image` table: `_ROWID` names `images`.
    """
    if sort == "content_group_rank" and content_group:
        # 0 = most typical (or clearest Other for Other / Unmatched); asc = most
        # typical first, desc = least typical first. Kept outside
        # `_ALLOWED_SORT_FIELDS` because it is not an `Image` column and applies
        # only when `content_group` is set (without a group it coerces cleanly
        # to `created_at` below).
        rank_col = content_groups_service.rank_subquery(content_group)
        descending = order == "desc"
        direction = rank_col.desc() if descending else rank_col.asc()
        tie_breaker = _ROWID.desc() if descending else _ROWID.asc()
        return q.order_by(direction.nulls_last(), tie_breaker)
    # Coerce rather than 400: an unknown name already fell back today, and a
    # stale persisted `sortIdx` must degrade to a working gallery.
    if sort not in _ALLOWED_SORT_FIELDS:
        sort = "created_at"
    sort_col = getattr(Image, sort)
    if sort == "sort_order":
        # Manual ordering is ascending by definition; unpositioned images last.
        # `order` is ignored on purpose — "custom order, descending" is not
        # something the drag-and-drop grid can mean. This branch matches first,
        # which is why `sort_order` is absent from `_NULLS_LAST_SORT_FIELDS`
        # below: an entry there could never be reached.
        return q.order_by(Image.sort_order.asc().nulls_last(), _ROWID.asc())
    descending = order == "desc"
    direction = sort_col.desc() if descending else sort_col.asc()
    tie_breaker = _ROWID.desc() if descending else _ROWID.asc()
    if sort in _NULLS_LAST_SORT_FIELDS:
        # NULL here means "not a video frame", which belongs at the end whichever
        # direction the frames run in. The tie-breaker settles the order of two
        # frames at the same timestamp or in the same shot, which would otherwise
        # be SQLite's scan order.
        return q.order_by(direction.nulls_last(), tie_breaker)
    # `filename` is unique within a dataset and needs no tie-breaker. It takes
    # one anyway: the plan is the same, and one rule has no special case to
    # forget when a route stops filtering by dataset.
    return q.order_by(direction, tie_breaker)


def _ordered_ids_query(f: ImageIdsParams):
    """Every id `f` matches, in the gallery's order. `GET /images/ids` caps it
    and `_page_ids_query` pages it, so the two cannot order differently."""
    return _apply_image_ordering(
        _apply_image_filters(select(Image.id), f), f.sort, f.order, content_group=f.content_group
    )


def _page_ids_query(f: ImageListParams):
    """The ids of one gallery page, in order — the only statement that sorts.

    `list_images` picks the page's ids here and loads those rows afterwards. On
    an indexed sort this walks the index and costs what the one-statement form
    did. On a sort with no index SQLite must sort the dataset, and what it sorts
    is then an id per row and not the row: a deep page of a width sort took
    2.9 s with whole rows in the sorter and 155 ms with ids (100,000 rows).
    Two statements rather than one with an `IN (subquery)`: that form has to
    re-sort the page's whole rows to return them in order, which cost 6 to 10 ms
    more a page on ComfyUI-sized rows. A separate function so the plan guard
    explains this exact statement.
    """
    return _ordered_ids_query(f).offset((f.page - 1) * f.limit).limit(f.limit)


# Whether a row has generation metadata worth a modal, computed in SQL so the
# list never ships the JSON itself (about 55 KB a row on ComfyUI output; M9
# stage 11). `IS NOT NULL` alone is wrong: a constructor that passes
# `generation_metadata=None` stores the JSON text 'null', not SQL NULL. An empty
# object counts as none, since its modal would be empty.
_HAS_GENERATION_METADATA = and_(
    Image.generation_metadata.isnot(None),
    type_coerce(Image.generation_metadata, String).notin_(["null", "{}"]),
)


async def _stamped_items(
    db: AsyncSession, ids: list[str], item_cls: type[ImageListItem] = ImageListItem,
) -> list:
    """Load `ids` as `item_cls` rows, in `ids` order, with the list-only fields stamped.

    Shared by `GET /images/` (one dataset, at most 500 ids) and `POST
    /images/by-ids` (several datasets, at most 100), so the two cannot disagree on
    the effective license, the label ids or the generation-metadata flag. Neither
    cap needs chunking on an `IN`. An id with no row (deleted between the id
    statement and this one, or never real) drops out.

    `generation_metadata` is deferred for this query only, never on the
    model: a model-level defer is the `source_meta` trap, where every
    entity reader must remember to undefer. `raiseload` makes a read here
    fail loudly rather than lazy-load on the async session. The card asks
    only whether it exists; the modal fetches `GET /images/{id}`.
    """
    if not ids:
        return []
    by_id: dict[str, Image] = {}
    has_meta: dict[str, bool] = {}
    for img, flag in (await db.execute(
        select(Image, _HAS_GENERATION_METADATA)
        .options(defer(Image.generation_metadata, raiseload=True))
        .where(Image.id.in_(ids))
    )):
        by_id[img.id] = img
        has_meta[img.id] = bool(flag)
    images = [by_id[i] for i in ids if i in by_id]
    if not images:
        return []

    # The effective license is the image's own over its dataset's default. One
    # lookup for every dataset the rows touch, not one per image; the name rides
    # along because the Compare page shows rows from several datasets.
    ds_info = {
        ds_id: (name, lic or "")
        for ds_id, name, lic in (await db.execute(
            select(Dataset.id, Dataset.name, Dataset.license)
            .where(Dataset.id.in_({img.dataset_id for img in images}))
        ))
    }
    # Label ids for every row in one query, bucketed into a dict.
    labels_by_id = await labels_by_image(db, [img.id for img in images])
    out = []
    for img in images:
        item = item_cls.model_validate(img)
        name, ds_license = ds_info.get(img.dataset_id, ("", ""))
        item.license = img.license or ds_license
        item.label_ids = labels_by_id.get(img.id, [])
        item.has_generation_metadata = has_meta.get(img.id, False)
        if isinstance(item, CompareImage):
            item.dataset_name = name
        out.append(item)
    return out


@router.get("/", response_model=list[ImageListItem])
async def list_images(
    f: Annotated[ImageListParams, Query()],
    db: AsyncSession = Depends(get_db),
):
    page_ids = (await db.execute(_page_ids_query(f))).scalars().all()
    # Put back in page order by the helper; a row deleted between the two
    # statements simply drops out.
    return await _stamped_items(db, list(page_ids))


def _count_query(f: ImageFilterParams):
    """How many images `f` matches.

    `count(*)`, never `count(Image.id)`: `id` is in no index the planner picks,
    so counting it visits the table once per row, while `count(*)` is answered
    from an index alone (292 ms against 3.4 ms for a dataset of 100,000 rows).
    The two agree because `id` is never NULL and no filter multiplies rows:
    labels and detections are EXISTS clauses, and the license block's join to
    `Dataset` is many-to-one.
    """
    return _apply_image_filters(select(func.count()).select_from(Image), f)


# Both of these must stay **above** `GET /{image_id}`, or FastAPI matches
# `count`/`ids` as an image id and answers 404. `POST /by-ids` and
# `POST /contact-sheet` below sit here too, though they would not collide (no
# `POST /{image_id}`): the fixed-path routes stay together, so a later
# `POST /{image_id}` cannot swallow them.
@router.get("/count")
async def count_images(
    f: Annotated[ImageFilterParams, Query()],
    db: AsyncSession = Depends(get_db),
):
    """How many images the current filters match — the number behind the
    pagination row and the select-all offer. No ordering, no paging."""
    return {"count": (await db.execute(_count_query(f))).scalar_one()}


@router.get("/ids")
async def list_image_ids(
    f: Annotated[ImageIdsParams, Query()],
    db: AsyncSession = Depends(get_db),
):
    """Every id the current filters match, for "select all matching filters".

    Takes `sort`/`order` as well as the filters, so a truncated result is the
    first `SELECT_ALL_ID_CAP` *in the order the user is looking at*. Over the
    cap, `count` is the true total (a second query) rather than the trimmed
    length, so the UI can say "the first 20,000 of 84,113".
    """
    rows = (await db.execute(
        _ordered_ids_query(f).limit(SELECT_ALL_ID_CAP + 1)
    )).scalars().all()
    if len(rows) > SELECT_ALL_ID_CAP:
        total = (await db.execute(_count_query(f))).scalar_one()
        return {"ids": list(rows[:SELECT_ALL_ID_CAP]), "count": total, "truncated": True}
    return {"ids": list(rows), "count": len(rows), "truncated": False}


@router.post("/by-ids", response_model=list[CompareImage])
async def images_by_ids(body: ImagesByIdsRequest, db: AsyncSession = Depends(get_db)):
    """The metadata of the named images, in the order asked, for the Compare page.

    A POST because up to 100 uuids overflow a sensible query string. Duplicate
    ids collapse to their first place; an id with no row drops out rather than
    failing the whole request, since a tab can outlive an image it was showing.
    """
    ids = list(dict.fromkeys(body.image_ids))
    return await _stamped_items(db, ids, CompareImage)


@router.post("/contact-sheet")
async def contact_sheet(body: ContactSheetRequest, db: AsyncSession = Depends(get_db)):
    """Draw the named images as one PNG/JPEG grid and return it as a download.

    Writes nothing to disk: a sheet saved under a dataset would become training
    data (decision 20). Every stored `file_path` is gated before it is opened,
    because this route returns pixels it read, so an out-of-tree path would be
    an arbitrary-file *read*. A refused row fails the whole request with 403; a
    gated path with no file on disk is a "missing" cell.
    """
    ids = list(dict.fromkeys(body.image_ids))
    rows = {
        r.id: r for r in (await db.execute(
            select(
                Image.id, Image.dataset_id, Image.filename, Image.file_path, Image.width,
                Image.height, Image.file_size_bytes, Image.format, Image.aesthetic_score,
                Image.aesthetic_model, Image.caption_text,
            ).where(Image.id.in_(ids))
        )).all()
    }
    ordered = [rows[i] for i in ids if i in rows]
    if not ordered:
        raise HTTPException(404, "None of those images exist")
    ds_names = dict((await db.execute(
        select(Dataset.id, Dataset.name).where(Dataset.id.in_({r.dataset_id for r in ordered}))
    )).all())

    cells = []
    for r in ordered:
        path = safe_dataset_path(r.file_path, settings.datasets_dir) if r.file_path else None
        cells.append(SheetCell(
            path=path, filename=r.filename, width=r.width, height=r.height,
            file_size_bytes=r.file_size_bytes, format=r.format,
            aesthetic_score=r.aesthetic_score, aesthetic_model=r.aesthetic_model,
            caption=r.caption_text or "", dataset_name=ds_names.get(r.dataset_id, ""),
        ))

    # Cell shape comes from the first row's stored size, so the size check below
    # needs no file opened.
    aspect = region_aspect(ordered[0].width, ordered[0].height, body.region)
    w, h = sheet_size(len(cells), body.columns, body.cell_px, aspect, body.fields)
    if max(w, h) > MAX_SHEET_SIDE or w * h > MAX_SHEET_PIXELS:
        # Both before any image is opened: the side cap alone let a 100-image,
        # 1024 px sheet allocate ~576 MB, on a thread no cancel can stop.
        raise HTTPException(
            422,
            f"That sheet would be {w}x{h} px; the limit is {MAX_SHEET_SIDE} px on the "
            f"longest side and {MAX_SHEET_PIXELS // 1_000_000} million pixels in all. "
            "Use fewer images or a smaller cell width.",
        )

    opts = SheetOptions(
        columns=body.columns, cell_px=body.cell_px, fields=tuple(body.fields),
        background=body.background, format=body.format, region=body.region, aspect=aspect,
        pixelated=body.pixelated,
    )
    data = await asyncio.get_running_loop().run_in_executor(None, render_contact_sheet, cells, opts)

    names = {c.dataset_name for c in cells if c.dataset_name}
    base = next(iter(names)) if len(names) == 1 else "compare"
    stem = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or "compare"
    ext, media = ("jpg", "image/jpeg") if body.format == "jpeg" else ("png", "image/png")
    return Response(
        content=data, media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{stem}-sheet.{ext}"'},
    )


@router.post("/upload", status_code=201)
async def upload_images(
    dataset_id: str,
    subfolder: str = Query(""),
    files: list[UploadFile] = File(...),
    db: AsyncSession = Depends(get_db),
):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    ensure_not_busy(dataset_id)

    dest_images = Path(ds.folder_path) / "images"
    dest_thumbs = Path(ds.folder_path) / "thumbnails"
    dest_videos = Path(ds.folder_path) / "videos"
    dest_posters = dest_videos / "thumbnails"
    added = []
    videos_added: list[str] = []
    # Files we would not or could not ingest. Reported rather than silently
    # dropped: before this the loop just `continue`d and the response counted
    # only successes, so a rejected upload looked exactly like a successful one.
    skipped: list[dict] = []
    norm_subfolder = normalize_subfolder(subfolder)

    existing_result = await db.execute(select(Image.filename).where(Image.dataset_id == dataset_id))
    db_names: set[str] = {r[0] for r in existing_result.all()}
    occupied_thumb_stems: set[str] = {p.stem for p in dest_thumbs.glob("*.webp")} if dest_thumbs.exists() else set()
    planned_thumb_stems: set[str] = set()

    existing_videos = await db.execute(
        select(Video.id, Video.filename, Video.poster_path).where(Video.dataset_id == dataset_id)
    )
    existing_video_rows = [(r.id, r.filename, r.poster_path) for r in existing_videos.all()]
    video_db_names: set[str] = {fn for _, fn, _ in existing_video_rows}
    # Seeded from the *rows*, not only from posters on disk: a row whose poster
    # could not be cut, or one whose stem was disambiguated by rescan, is not
    # findable by globbing alone. See video_service.claimed_poster_stems.
    occupied_poster_stems = claimed_poster_stems(existing_video_rows, dest_posters)
    planned_poster_stems: set[str] = set()

    # Append new uploads at the end of the custom order only when EVERY existing image in this
    # subfolder already has a sort_order assigned. A partial assignment (some NULLs) means the
    # custom order was never fully initialized, so we leave new uploads unordered too.
    order_stats_result = await db.execute(
        select(func.count(Image.id), func.count(Image.sort_order), func.max(Image.sort_order)).where(
            Image.dataset_id == dataset_id,
            Image.subfolder == norm_subfolder,
        )
    )
    total_count, ordered_count, max_order = order_stats_result.one()
    next_sort_order: int | None = (max_order + 1) if (total_count > 0 and total_count == ordered_count) else None

    for upload in files:
        suffix = Path(upload.filename or "").suffix.lower()
        kind = media_kind_for(suffix)
        if kind is None:
            skipped.append({"file": upload.filename or "", "reason": f"Unsupported file type: {suffix or 'no extension'}"})
            continue
        if kind == "video":
            # Videos are sources, not gallery images — they get a Video row and
            # live flat in videos/. videos/ is created lazily so an image-only
            # dataset never grows an empty directory.
            dest_videos.mkdir(parents=True, exist_ok=True)
            slug = slugify_filename(Path(upload.filename or "").stem) or "video"
            # Poster thumbnails are .webp keyed by stem, exactly like image
            # thumbnails, so `a.mp4` and `a.mkv` would collide on one poster
            # path. Same helper, different directory pair.
            filename = unique_filename_with_thumb(
                dest_videos, slug, suffix, video_db_names, occupied_poster_stems, planned_poster_stems
            )
            dest = dest_videos / filename
            try:
                info, poster_path = await asyncio.get_running_loop().run_in_executor(
                    None, _write_video_upload_sync, upload.file, dest, Path(poster_path_for(dest))
                )
            except UnreadableVideoError as exc:
                skipped.append({"file": upload.filename or "", "reason": str(exc)})
                video_db_names.discard(filename)
                planned_poster_stems.discard(dest.stem)
                continue
            except Exception as exc:
                # One bad file must not take the request down. The only commit is
                # after this loop, so an escaping exception discards the rows for
                # every file already copied in this request while leaving those
                # files (and their thumbnails) on disk — the user sees "nothing
                # uploaded", re-uploads into `_001` duplicates, and a later folder
                # sync adopts the orphans at `subfolder=""` as a second copy of
                # everything. The other two ingest paths (`import_images_from_folder`
                # and `_rescan_videos`) both guard per file for exactly this.
                logger.exception("upload: probing %s failed", upload.filename)
                skipped.append({
                    "file": upload.filename or "",
                    "reason": f"Could not read video: {exc.__class__.__name__}",
                })
                video_db_names.discard(filename)
                planned_poster_stems.discard(dest.stem)
                continue
            db.add(Video(
                dataset_id=dataset_id,
                filename=filename,
                original_filename=upload.filename or filename,
                file_path=str(dest),
                poster_path=poster_path,
                # A browser upload carries no provenance for a video (no EXIF
                # equivalent we read), so everything inherits the dataset default.
                **info,
            ))
            videos_added.append(filename)
            continue

        raw_stem = Path(upload.filename or "").stem
        slug = slugify_filename(raw_stem) or "image"
        filename = unique_filename_with_thumb(dest_images, slug, suffix, db_names, occupied_thumb_stems, planned_thumb_stems)
        dest = dest_images / filename
        thumb_path = str(dest_thumbs / (dest.stem + ".webp"))
        try:
            info, gen_meta, captured = await asyncio.get_running_loop().run_in_executor(
                None, _write_upload_sync, upload.file, dest, thumb_path
            )
        except Exception as exc:
            # Same per-file containment as the video branch above, and for the
            # same reason: `_write_upload_sync` copies the file *first*, then runs
            # `decode_for_ingest`, which raises on a corrupt or truncated image
            # — and the single commit sits after this loop.
            logger.exception("upload: processing %s failed", upload.filename)
            dest.unlink(missing_ok=True)
            Path(thumb_path).unlink(missing_ok=True)
            skipped.append({
                "file": upload.filename or "",
                "reason": f"Could not read image: {exc.__class__.__name__}",
            })
            db_names.discard(filename)
            planned_thumb_stems.discard(dest.stem)
            continue

        img = Image(
            dataset_id=dataset_id,
            filename=filename,
            original_filename=upload.filename or filename,
            subfolder=norm_subfolder,
            file_path=str(dest),
            thumbnail_path=thumb_path,
            generation_metadata=gen_meta,
            sort_order=next_sort_order,
            # Only EXIF is available here (no scraper sidecar on a browser
            # upload); anything unset inherits the dataset default.
            **merge_provenance(captured),
            **info,
        )
        if next_sort_order is not None:
            next_sort_order += 1
        db.add(img)
        added.append(filename)

    await db.commit()
    await refresh_stats(db, dataset_id)
    return {
        "added": len(added),
        "files": added,
        "videos_added": len(videos_added),
        "videos": videos_added,
        "skipped": skipped,
    }


@router.get("/{image_id}", response_model=ImageOut)
async def get_image(image_id: str, db: AsyncSession = Depends(get_db)):
    img = await db.get(
        Image, image_id,
        options=[undefer(Image.dino_layer_embeddings), undefer(Image.source_meta)],
    )
    if not img:
        raise HTTPException(404, "Image not found")
    # Re-read when nothing is stored, or when an older ComfyUI parser wrote it
    # (docs: comfy_metadata.needs_reparse). The path is gated first: these bytes are
    # opened and the result is served. A re-read that finds nothing keeps the stored value.
    if img.generation_metadata is None or needs_reparse(img.generation_metadata):
        src = contained_path(img.file_path, settings.datasets_dir, context="get_image", ident=img.id)
        if src is not None and src.exists():
            gen_meta = await asyncio.get_running_loop().run_in_executor(
                None, extract_generation_metadata, str(src)
            )
            if gen_meta:
                img.generation_metadata = gen_meta
                await db.commit()
    det_result = await db.execute(
        select(Detection).where(Detection.image_id == image_id).order_by(Detection.id)
    )
    detections = det_result.scalars().all()
    img_out = ImageOut.model_validate(img)
    img_out.detections = [DetectionOut.model_validate(d) for d in detections]
    img_out.label_ids = (await labels_by_image(db, [image_id])).get(image_id, [])
    ds = await db.get(Dataset, img.dataset_id)
    img_out.provenance = resolve_provenance(img, ds)
    return img_out


@router.delete("/{image_id}", status_code=204)
async def delete_image(image_id: str, db: AsyncSession = Depends(get_db)):
    img = await db.get(Image, image_id)
    if not img:
        raise HTTPException(404, "Image not found")
    dataset_id = img.dataset_id
    ensure_not_busy(dataset_id)
    # Files first, row second (PM-021, GPT-008): a lock on the image file raises
    # `FileInUseError` here — a 409 — with the row and the file both intact.
    await unlink_image_files(db, img.id, img.file_path, img.thumbnail_path, context="delete_image")
    await db.delete(img)
    # `is_duplicate` is a relationship to another row, so deleting this one can
    # orphan a survivor's flag. Between the DELETE and the commit at every such
    # site: one commit, atomic with the delete (PM-022).
    await prune_orphaned_duplicate_flags(db, [dataset_id])
    await db.commit()
    await refresh_stats(db, dataset_id)


@router.delete("/batch/delete")
async def batch_delete(image_ids: list[str], db: AsyncSession = Depends(get_db)):
    rows = []
    for chunk in chunked(image_ids):
        result = await db.execute(
            select(Image.id, Image.dataset_id, Image.file_path, Image.thumbnail_path)
            .where(Image.id.in_(chunk))
        )
        rows.extend(result.all())
    if not rows:
        return {"deleted": 0, "in_use": 0, "failed": 0}

    dataset_ids = {r.dataset_id for r in rows}
    for did in dataset_ids:
        ensure_not_busy(did)
    # Files first, per row (PM-021, GPT-008): a row whose file is locked is kept
    # and counted, and every other row goes. One escaped path must not stop its
    # neighbours from being deleted properly either.
    deletable, in_use, failed = await unlink_files_for_rows(db, rows, context="batch_delete")
    for chunk in chunked(deletable):
        await db.execute(delete(Image).where(Image.id.in_(chunk)))
    await prune_orphaned_duplicate_flags(db, dataset_ids)
    await db.commit()

    for did in dataset_ids:
        await refresh_stats(db, did)
    return {"deleted": len(deletable), "in_use": in_use, "failed": failed}


@router.post("/bulk-count")
async def bulk_count(body: BulkCountRequest, db: AsyncSession = Depends(get_db)):
    query = _apply_bulk_filters(
        select(func.count(Image.id)).where(Image.dataset_id == body.dataset_id),
        body.image_ids, body.subfolder, body.quality_flags,
        include_flagged=body.include_flagged,
    )
    count = (await db.execute(query)).scalar_one()
    return {"count": count}


def _provenance_values(body) -> dict:
    """Turn a provenance edit request into SQL values.

    None → the field is absent from the result (left unchanged).
    "" (or whitespace) → NULL (clear the override so the dataset default applies).
    Anything else → that value; `license` has already been normalized to a known
    id or `other:<free text>` by the schema validator.
    """
    values: dict = {}
    for field in PROVENANCE_FIELDS:
        raw = getattr(body, field)
        if raw is None:
            continue
        values[field] = raw.strip() or None
    return values


@router.post("/bulk-provenance", response_model=BulkProvenanceResult)
async def bulk_provenance(body: BulkProvenanceRequest, db: AsyncSession = Depends(get_db)):
    """Set source/license on a selection — how an existing library gets labeled."""
    values = _provenance_values(body)
    if not values:
        ensure_not_busy(body.dataset_id)
        return BulkProvenanceResult(updated=0)

    subq = _apply_bulk_filters(
        select(Image.id, Image.dataset_id),
        body.image_ids, body.subfolder, body.quality_flags,
        include_flagged=body.include_flagged,
    )
    # An explicit image_ids selection can span datasets — the gallery toolbar shows
    # a per-dataset breakdown precisely because of that — so scope by dataset_id
    # only when the selection is a whole-dataset/subfolder one, and guard every
    # dataset actually touched rather than just body.dataset_id.
    if not body.image_ids:
        subq = subq.where(Image.dataset_id == body.dataset_id)
    rows = (await db.execute(subq)).all()
    touched = {r.dataset_id for r in rows} or {body.dataset_id}
    for ds_id in touched:
        ensure_not_busy(ds_id)

    ids = [r.id for r in rows]
    updated = 0
    # Chunked so the bind-parameter count stays under SQLite's ceiling (utils.chunked).
    for batch in chunked(ids):
        result = await db.execute(
            sa_update(Image).where(Image.id.in_(list(batch))).values(**values)
        )
        updated += result.rowcount or 0
    await db.commit()
    # No refresh_stats: it recomputes counts/sizes, none of which provenance
    # touches. The license breakdown is computed live by GET /datasets/{id}/stats.
    return BulkProvenanceResult(updated=updated)


@router.patch("/{image_id}/provenance", response_model=ImageOut)
async def update_image_provenance(
    image_id: str, body: ImageProvenanceUpdate, db: AsyncSession = Depends(get_db)
):
    # undefer as in get_image: ImageOut reads has_dino_layer_embeddings, and a
    # deferred column would lazy-load mid-serialization (MissingGreenlet).
    # source_meta is deferred too and is part of the provenance response.
    img = await db.get(
        Image, image_id,
        options=[undefer(Image.dino_layer_embeddings), undefer(Image.source_meta)],
    )
    if not img:
        raise HTTPException(404, "Image not found")
    # Guards like every sibling write: restore_snapshot writes provenance, so an
    # unguarded save would race a running restore.
    ensure_not_busy(img.dataset_id)
    for field, value in _provenance_values(body).items():
        setattr(img, field, value)
    # No refresh: the session is expire_on_commit=False, so the instance keeps
    # its loaded state (and a refresh would re-defer the undeferred column).
    await db.commit()
    ds = await db.get(Dataset, img.dataset_id)
    img_out = ImageOut.model_validate(img)
    img_out.provenance = resolve_provenance(img, ds)
    # Populated as in get_image, so the client can seed its per-image cache from
    # this response instead of showing an image that has lost its detections.
    dets = (await db.execute(
        select(Detection).where(Detection.image_id == image_id).order_by(Detection.id)
    )).scalars().all()
    img_out.detections = [DetectionOut.model_validate(d) for d in dets]
    # And for the same reason: `ImageOut.label_ids` is required on the TS type, so
    # a client seeding its cache from this response would blank the label chips.
    img_out.label_ids = (await labels_by_image(db, [image_id])).get(image_id, [])
    return img_out


@router.post("/bulk-rename")
async def bulk_rename(body: BulkRenameRequest, db: AsyncSession = Depends(get_db)):
    ensure_not_busy(body.dataset_id)
    raw = body.new_stem.strip()
    if not raw:
        raise HTTPException(400, "new_stem cannot be empty")
    stem = slugify_filename(raw)
    if not stem:
        raise HTTPException(400, "new_stem produces empty slug")

    # The tie-breaker is the gallery's (`_apply_image_ordering`), not a private
    # one. Renumber is offered from the custom-order grid and must number the
    # files in the order that grid shows them, and only the page a user dragged
    # has a `sort_order`: every later image ties on NULL. `created_at` cannot
    # break those ties the way the grid does — one import stamps many rows with
    # the same value where the clock is coarse (Windows).
    order_clause = (
        (Image.sort_order.asc().nulls_last(), _ROWID.asc())
        if body.sort_by_sort_order
        else (Image.created_at.asc(), _ROWID.asc())
    )
    query = _apply_bulk_filters(
        select(Image.id, Image.file_path, Image.filename).where(Image.dataset_id == body.dataset_id),
        body.image_ids, body.subfolder, body.quality_flags,
    ).order_by(*order_clause)

    rows = (await db.execute(query)).all()
    if not rows:
        return {"affected": 0}

    images_dir = Path(rows[0].file_path).parent
    thumb_dir = images_dir.parent / "thumbnails"

    # The rest of the dataset's filenames. Filtered in Python, not with
    # `~Image.id.in_(batch_ids)`: the batch can be a whole dataset, past SQLite's
    # bind-parameter limit.
    batch_ids = {r.id for r in rows}
    existing = await db.execute(
        select(Image.id, Image.filename).where(Image.dataset_id == body.dataset_id)
    )
    db_names: set[str] = {r[1] for r in existing.all() if r[0] not in batch_ids}
    # The **sanctioned exception** to `unique_filename_with_thumb`'s "never exclude
    # the stems of images being renamed" contract: the batch's own thumbnails and
    # image files are excluded from the occupancy checks, because without that a
    # second Renumber of image.jpg … image_007.jpg sees all eight .webp stems and
    # all eight files as occupied and starts the counter at image_008 instead of
    # restarting at 001. What pays for it is the two-phase rename below, which
    # defers any rename whose target collides with a batch member's *current*
    # image, thumbnail or sidecar path (PM-017).
    batch_thumb_stems: set[str] = {Path(thumbnail_path_for(r.file_path)).stem for r in rows}
    occupied_thumb_stems: set[str] = (
        {p.stem for p in thumb_dir.glob("*.webp") if p.stem not in batch_thumb_stems}
        if thumb_dir.exists() else set()
    )
    # A non-batch row whose .webp is missing (never generated, or hand-deleted)
    # still owns its stem — the thumbnail this rename creates for it would be
    # regenerated onto that row's path by `serve_thumbnail`. Occupancy is the union
    # of the two, exactly as `docs/dev/file-browser/rename-delete.md` § `POST /rename` defines it.
    occupied_thumb_stems |= {Path(n).stem for n in db_names}
    # Image files currently on disk that belong to this batch — they will be renamed away,
    # so the counter should not treat them as occupied during planning.
    batch_current_filenames: set[str] = {Path(r.file_path).name for r in rows}
    planned_thumb_stems: set[str] = set()

    plan: list[tuple[Path, Path, Path, Path, str, str]] = []  # (old, new, old_thumb, new_thumb, id, new_fn)
    for row in rows:
        old_path = Path(row.file_path)
        new_filename = unique_filename_with_thumb(
            images_dir, stem, old_path.suffix.lower(), db_names, occupied_thumb_stems, planned_thumb_stems,
            disk_exclude=batch_current_filenames,
        )
        new_path = images_dir / new_filename
        old_thumb = Path(thumbnail_path_for(str(old_path)))
        new_thumb = Path(thumbnail_path_for(str(new_path)))
        plan.append((old_path, new_path, old_thumb, new_thumb, row.id, new_filename))

    # Two-phase DB update: first move all batch filenames to guaranteed-unique temp names,
    # then set the final names. A single executemany updating filename to a permutation of
    # the current values would hit transient UNIQUE(dataset_id, filename) violations because
    # SQLite checks the constraint immediately per row (not deferred).
    await db.execute(
        sa_update(Image),
        [{"id": img_id, "filename": f"__renaming__{img_id}{Path(old_path).suffix.lower()}"}
         for old_path, _, _, _, img_id, _ in plan],
    )
    await db.execute(
        sa_update(Image),
        [{"id": img_id, "filename": new_fn, "file_path": str(new_path),
          "thumbnail_path": str(new_thumb), "is_auto_named": True}
         for _, new_path, _, new_thumb, img_id, new_fn in plan],
    )

    # Commit DB before touching the filesystem so the DB is always the authoritative
    # record of where files should live. If a filesystem rename fails partway through,
    # the DB already reflects the intended final state; only the not-yet-renamed files
    # are temporarily inaccessible (vs. the previous order where a mid-batch FS failure
    # left the DB rolled back to old paths while some files had already moved).
    await db.commit()

    # Two-phase rename to avoid clobbering batch files whose current name is another
    # batch file's target name (e.g. after drag-reordering: image_003 → image_001
    # while image_001 → image_003 in the same batch).
    # Phase 1: rename everything whose target is still occupied to a unique temp name;
    #          rename the rest directly.
    # Phase 2: move temp files to their final names.
    # A rename moves three things, and the deferral has to cover all three. The
    # image path alone is not enough: the thumbnail ({stem}.webp) and the caption
    # sidecar ({stem}.txt) are keyed on the **stem**, so a cross-extension
    # collision — shot.png taking shot.jpg's stem — is invisible to a path test,
    # takes the direct branch, and `replace`s a live sibling's thumbnail while
    # `rename_with_sidecar` overwrites its caption. Nothing repairs either: the
    # filenames are all correct, so `serve_thumbnail` regenerates only when the
    # file is *missing*, never when it is another image (PM-017).
    batch_old_paths: set[str] = {str(e[0]) for e in plan}
    batch_old_thumbs: set[str] = {str(e[2]) for e in plan}
    batch_old_sidecars: set[str] = {str(e[0].with_suffix(".txt")) for e in plan}
    deferred: list[tuple[Path, Path, Path, Path]] = []

    for old_path, new_path, old_thumb, new_thumb, img_id, _ in plan:
        if new_path == old_path:
            continue
        if (
            str(new_path) in batch_old_paths
            or str(new_thumb) in batch_old_thumbs
            or str(new_path.with_suffix(".txt")) in batch_old_sidecars
        ):
            # Keyed on the row id, like the DB half's temp names two blocks above:
            # a user renaming to the stem "__renaming__image" would otherwise pick
            # a name that collides with a live temp file.
            tmp_path = old_path.with_name(f"__renaming__{img_id}{old_path.suffix}")
            tmp_thumb = old_thumb.parent / f"__renaming__{img_id}{old_thumb.suffix}"
            rename_with_sidecar(old_path, tmp_path)
            if old_thumb.exists():
                old_thumb.replace(tmp_thumb)
            deferred.append((tmp_path, new_path, tmp_thumb, new_thumb))
        else:
            rename_with_sidecar(old_path, new_path)
            if old_thumb.exists():
                old_thumb.replace(new_thumb)

    for tmp_path, new_path, tmp_thumb, new_thumb in deferred:
        rename_with_sidecar(tmp_path, new_path)
        if tmp_thumb.exists():
            tmp_thumb.replace(new_thumb)

    return {"affected": len(plan)}


@router.patch("/batch/reorder")
async def batch_reorder(body: BatchReorderRequest, db: AsyncSession = Depends(get_db)):
    if not body.updates:
        return {"updated": 0}
    ids = list(dict.fromkeys(u.id for u in body.updates))
    found = 0
    for chunk in chunked(ids):
        count_result = await db.execute(
            select(func.count()).where(Image.id.in_(chunk), Image.dataset_id == body.dataset_id)
        )
        found += count_result.scalar() or 0
    # Against the request's own length, not the deduped one: a repeated id was a
    # 400 when one `IN` collapsed it, and the chunking keeps that contract.
    if found != len(body.updates):
        raise HTTPException(400, "Some image IDs do not belong to the specified dataset")
    await db.execute(
        sa_update(Image),
        [{"id": u.id, "sort_order": u.sort_order} for u in body.updates],
    )
    await db.commit()
    return {"updated": len(body.updates)}


@router.post("/bulk-delete")
async def bulk_delete_filtered(body: BulkDeleteRequest, db: AsyncSession = Depends(get_db)):
    ensure_not_busy(body.dataset_id)
    query = _apply_bulk_filters(
        select(Image.id, Image.dataset_id, Image.file_path, Image.thumbnail_path).where(
            Image.dataset_id == body.dataset_id
        ),
        body.image_ids, body.subfolder, body.quality_flags,
        include_flagged=body.include_flagged,
    )

    result = await db.execute(query)
    rows = result.all()
    if not rows:
        return {"deleted": 0, "in_use": 0, "failed": 0}

    # Files first, per row, as `batch_delete` (PM-021, GPT-008).
    deletable, in_use, failed = await unlink_files_for_rows(db, rows, context="bulk_delete_filtered")
    for chunk in chunked(deletable):
        await db.execute(delete(Image).where(Image.id.in_(chunk)))
    await prune_orphaned_duplicate_flags(db, [body.dataset_id])
    await db.commit()

    await refresh_stats(db, body.dataset_id)
    return {"deleted": len(deletable), "in_use": in_use, "failed": failed}


@router.post("/bulk-thumbnails")
async def bulk_thumbnails(body: BulkThumbnailRequest, db: AsyncSession = Depends(get_db)):
    """Re-cut the thumbnails for a scope — the repair for a stale-preview run.

    Four jobs regenerate an image thumbnail as a best-effort post-commit epilogue
    (`batch_lut`, `batch_upscale`, `crop_upscale`, `video_reextract`): the image
    is correct and committed, but the tile the gallery renders is the old one and
    nothing self-heals it — `GET /images/{id}/thumbnail` only regenerates when the
    file is *missing*, and a stale file exists.
    """
    query = _apply_bulk_filters(
        select(Image.id, Image.dataset_id),
        body.image_ids, body.subfolder, body.quality_flags,
        include_flagged=body.include_flagged,
    )
    # An explicit image_ids selection can span datasets — SelectionToolbar shows a
    # per-dataset breakdown precisely because of that — so scope by dataset_id
    # only when the selection is a whole-dataset/subfolder one, as bulk_provenance
    # does, and guard every dataset actually touched.
    if not body.image_ids:
        query = query.where(Image.dataset_id == body.dataset_id)
    rows = (await db.execute(query)).all()
    for ds_id in {r.dataset_id for r in rows} or {body.dataset_id}:
        ensure_not_busy(ds_id)

    image_ids = [r.id for r in rows]
    total = len(image_ids)

    # This is the repair you run *because* the volume filled up, so a 507 is the
    # right answer rather than 400 more "no space left on device" log lines.
    # Request-path, before the job row exists: an HTTPException raised inside the
    # job coroutine would fail the job instead of reaching the client.
    try:
        require_free_space(settings.datasets_dir)
    except InsufficientDiskSpaceError as e:
        raise HTTPException(507, str(e)) from None

    auto_label = f"Regenerate thumbnails — {total} image{'s' if total != 1 else ''}"
    job = BackgroundJob(
        job_type="regenerate_thumbnails",
        label=body.label or auto_label,
        dataset_id=body.dataset_id,
        total_items=total,
        config=body.model_dump(),
    )
    db.add(job)
    await db.commit()

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        from backend.workers.progress import broadcaster

        counts = {"regenerated": 0, "failed": 0, "skipped": 0}
        async with AsyncSessionLocal() as session:
            # Chunked so the bind-parameter count stays under SQLite's ceiling
            # (utils.chunked) — `_apply_bulk_filters` above builds one query that
            # binds the ids in one `IN`, which is why it caps them (SELECT_ALL_ID_CAP);
            # this loader is chunked separately, since the ids it gets are the
            # scope's own rows.
            image_rows: list[Image] = []
            for chunk in chunked(image_ids):
                image_rows.extend(
                    (await session.execute(select(Image).where(Image.id.in_(chunk)))).scalars().all()
                )
            loop = asyncio.get_running_loop()
            cancelled = False
            uncommitted = 0

            for i, img in enumerate(image_rows):
                if job_queue.cancel_requested(job_id):
                    cancelled = True
                    break
                await broadcaster.emit(job_id, {
                    "type": "progress", "job_id": job_id, "job_type": "regenerate_thumbnails",
                    "status": "running", "done": i, "total": len(image_rows),
                    "percent": round(i / max(len(image_rows), 1) * 100, 1),
                    "current_item": img.filename,
                    "message": f"Re-cutting thumbnail for {img.filename}…",
                })

                # Both stored paths are gated, and the *resolved* paths are what
                # get read and written. `generate_thumbnail` mkdir(parents=True)s
                # its destination's parent, so an ungated `thumbnail_path` is an
                # arbitrary-file-write primitive, not merely a stale tile.
                src = contained_path(
                    img.file_path, settings.datasets_dir, context="bulk_thumbnails", ident=img.id
                )
                if src is None or not src.exists():
                    counts["skipped"] += 1
                    continue
                if img.thumbnail_path:
                    dest = contained_path(
                        img.thumbnail_path, settings.datasets_dir,
                        context="bulk_thumbnails", ident=img.id,
                    )
                    stored = img.thumbnail_path
                else:
                    # Derived from the already-guarded source, so it is inside the
                    # tree by construction. A row with no thumbnail at all is
                    # exactly what this repair should give one.
                    dest = Path(thumbnail_path_for(str(src)))
                    # The *stored* form is derived from the stored file_path, not
                    # from the resolved one the write uses: `contained_path`
                    # hands back a `.resolve()`d path, and writing one of those
                    # into the column changes the stored-path form mid-table
                    # (visible on a symlinked temp dir such as macOS /private/var).
                    stored = thumbnail_path_for(img.file_path)
                if dest is None:
                    counts["skipped"] += 1
                    continue

                try:
                    await loop.run_in_executor(None, generate_thumbnail, str(src), str(dest))
                except Exception as exc:
                    # Per row, so the repair does not inherit the failure mode it
                    # exists to fix: one unreadable source must not cost the other
                    # 4,999 images their working previews.
                    counts["failed"] += 1
                    logger.warning(
                        "regenerate_thumbnails: %s could not be re-cut: %s", img.filename, exc
                    )
                    continue

                img.thumbnail_path = stored
                # Mandatory, not bookkeeping: `imagesApi.thumbnailUrlVersioned`
                # builds `?v=${Date.parse(updated_at)}`, so a repair that rewrites
                # the .webp without moving the row leaves the <img src> unchanged
                # and the browser serves the stale tile straight from cache — the
                # repair would visibly do nothing.
                img.updated_at = datetime.now(timezone.utc)
                counts["regenerated"] += 1
                uncommitted += 1
                if uncommitted >= 50:
                    uncommitted = 0
                    await session.commit()

            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = counts
            # Above `raise_if_cancelled`, so a cancelled run keeps the counts for
            # the thumbnails it did repair.
            await session.commit()
            if cancelled:
                job_queue.raise_if_cancelled(job_id)
            # No refresh_stats: a thumbnail is not counted in `total_size_bytes`
            # (dataset_service builds it from Image.file_size_bytes), and nothing
            # else this job writes appears in a dataset rollup.

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id, "total": total}


# The two serving routes read only the path they serve, never the whole row:
# `db.get(Image, …)` loads every non-deferred column, `generation_metadata`
# included, once per tile per page. Both paths sit before the embedding blobs in
# a migrated row, so SQLite never walks the overflow chain (M9 stage 11).


@router.get("/{image_id}/file")
async def serve_file(image_id: str, db: AsyncSession = Depends(get_db)):
    file_path = (await db.execute(
        select(Image.file_path).where(Image.id == image_id)
    )).scalar_one_or_none()
    if file_path is None:
        raise HTTPException(404, "Image not found")
    p = safe_dataset_path(file_path, settings.datasets_dir)
    if not p.exists():
        raise HTTPException(404, "File not found on disk")
    return FileResponse(str(p))


@router.get("/{image_id}/similar-captions", response_model=SimilarCaptionsOut)
async def similar_captions_route(
    image_id: str,
    by: Literal["tags", "objects", "clip", "recent"] = "tags",
    limit: int = Query(8, ge=1, le=24),
    db: AsyncSession = Depends(get_db),
):
    row = (await db.execute(
        select(Image.dataset_id, Image.caption_text).where(Image.id == image_id)
    )).one_or_none()
    if row is None:
        raise HTTPException(404, "Image not found")
    return await similar_captions_service.similar_captions(
        db, image_id, row.dataset_id, row.caption_text or "", by, limit
    )


@router.get("/{image_id}/thumbnail")
async def serve_thumbnail(image_id: str, db: AsyncSession = Depends(get_db)):
    row = (await db.execute(
        select(Image.thumbnail_path).where(Image.id == image_id)
    )).one_or_none()
    if row is None:
        raise HTTPException(404, "Image not found")
    if row.thumbnail_path:
        # Guarded like the file route above, and like the video poster twin: a
        # thumbnail_path is as much a stored path as file_path is.
        t = safe_dataset_path(row.thumbnail_path, settings.datasets_dir)
        if t.exists():
            return FileResponse(str(t))
    # Fallback: generate on demand. This branch writes the row, so it loads the
    # entity; it runs once per image, not once per page.
    img = await db.get(Image, image_id)
    if not img:
        raise HTTPException(404, "Image not found")
    p = safe_dataset_path(img.file_path, settings.datasets_dir)
    thumb = thumbnail_path_for(p)
    await asyncio.get_running_loop().run_in_executor(None, generate_thumbnail, str(p), thumb)
    img.thumbnail_path = thumb
    await db.commit()
    return FileResponse(thumb)


# The in-place-overwrite recorder lives in `backend/utils.py` so that the four
# other routers that overwrite pixels (lut, upscaling, detection, videos) share
# one writer of `processing_history` *and* `scores_stale`. This alias keeps the
# six call sites below — and PM-010's prose, which names it — valid.
_record_in_place = record_in_place


async def _refresh_stats_after_edit(db: AsyncSession, dataset_id: str) -> None:
    """`refresh_stats` in an in-place edit's epilogue: the edit changed
    `file_size_bytes`, so the dataset's `total_size_bytes` moved too (GPT-016).
    Best-effort — the edit is committed, and the next refresh corrects it."""
    try:
        await refresh_stats(db, dataset_id)
    except Exception:
        logger.warning("Could not refresh stats for dataset %s", dataset_id, exc_info=True)
        # A failed commit leaves the session needing a rollback; without it the
        # caller's next statement (a job's `result_data` write) raises
        # `PendingRollbackError` and fails a run whose edits all committed.
        # Expires every instance — callers read what they return *before* this.
        await db.rollback()


def _require_in_tree(img: Image) -> None:
    """403 before a single-image edit reads or writes through the stored path.

    A link in images/ would otherwise have the edit overwrite a file outside the
    datasets folder, and `protect_file_before_overwrite` refuses that path
    without stopping the write. A gate only: the route keeps the row's own
    spelling (`utils.contained_path`'s docstring says why)."""
    if contained_path(img.file_path, settings.datasets_dir, context="Edit", ident=img.id) is None:
        raise HTTPException(403, OUT_OF_TREE_MSG)


def _in_tree_thumbnail(img: Image, context: str) -> str | None:
    """Where an in-place edit may recut `img`'s thumbnail, or None to skip it.

    `generate_thumbnail` mkdirs its parent, so an out-of-tree `thumbnail_path` is
    a write primitive though nothing is unlinked (`bulk_thumbnails`' reasoning).
    None also for a row with no thumbnail: callers that count a refusal as a
    stale tile tell the two apart by `img.thumbnail_path`."""
    t = contained_path(img.thumbnail_path, settings.datasets_dir, context=context, ident=img.id)
    return str(t) if t is not None else None


async def _refuse_out_of_tree(
    img: Image, counts: dict, failures: list[dict], job_id: str, job_type: str, i: int, total: int
) -> bool:
    """`_require_in_tree` for the batch resize and crop jobs: count the image as
    failed and say why, rather than fail the run. True when it was refused."""
    if contained_path(img.file_path, settings.datasets_dir, context=job_type, ident=img.id) is not None:
        return False
    from backend.workers.progress import broadcaster

    counts["failed"] += 1
    note_failure(failures, img.filename, OUT_OF_TREE_MSG)
    await broadcaster.emit(job_id, {
        "type": "progress", "job_id": job_id, "job_type": job_type,
        "status": "running", "done": i + 1, "total": total,
        "percent": round((i + 1) / total * 100, 1),
        "current_item": img.filename,
        "message": f"Failed: {OUT_OF_TREE_MSG}",
    })
    return True


def _discard_temp(tmp: Path) -> None:
    """Remove an in-place edit's temp output after the edit failed.

    Best-effort: the edit is already reported as failed, and a leftover temp
    file is a stray a rescan would adopt, not a corruption.
    """
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove temp file %s", tmp, exc_info=True)


async def guard_batch_datasets(db: AsyncSession, image_ids: list[str]) -> set[str]:
    """`ensure_not_busy` every dataset a bare id list touches; return the set.

    The two `/batch/*` overwrite endpoints below take `image_ids` with no dataset
    constraint, so one selection can span datasets — each needs its own guard,
    the way `batch_move_dataset` and `bulk_provenance` do it. Chunked so the bind
    parameter count stays under SQLite's ceiling (`utils.chunked`).

    The returned set also names the job: `BackgroundJob.dataset_id` is a single
    column, so it is only meaningful when the selection resolved to one dataset.

    Public rather than `_`-private because `routers/labels.py` calls it too — an
    assign against a dataset mid-restore would be silently discarded by restore's
    Pass 2c, so it earns the same 409 the batch overwrites give.
    """
    dataset_ids: set[str] = set()
    for batch in chunked(image_ids):
        rows = await db.execute(
            select(Image.dataset_id).where(Image.id.in_(list(batch))).distinct()
        )
        dataset_ids.update(r[0] for r in rows.all())
    for ds_id in dataset_ids:
        ensure_not_busy(ds_id)
    return dataset_ids


# ── Batch geometry ────────────────────────────────────────────────────────────
# Declaration order *is* the routing table. FastAPI matches routes in the order
# they are declared and `image_id: str` accepts the literal segment "batch", so
# these two have to stay **above** `/{image_id}/resize` and `/{image_id}/crop`.
# Declared after them they were simply unreachable — a POST to /batch/resize was
# answered by the single-image handler, which 404'd out of `db.get(Image,
# "batch")`, and /batch/crop 422'd on the single-crop body model (PM-018). Any
# future `/batch/*` route on this router belongs in this block too.


@router.post("/batch/resize")
async def batch_resize(body: BatchResizeRequest, db: AsyncSession = Depends(get_db)):
    dataset_ids = await guard_batch_datasets(db, body.image_ids)
    auto_label = f"Batch resize — {len(body.image_ids)} images"
    job = BackgroundJob(
        job_type="batch_resize",
        label=body.label or auto_label,
        dataset_id=next(iter(dataset_ids)) if len(dataset_ids) == 1 else None,
        total_items=len(body.image_ids),
        config=body.model_dump(),
    )
    db.add(job)
    await db.commit()

    # Every dataset whose stored stats the run moved. Out here so
    # `_run_with_stats` can still refresh them when `_run` raises.
    touched: set[str] = set()

    async def _run_with_stats(job_id: str) -> None:
        # The loop's tail refreshes on completion and on a soft cancel; a raise
        # outside the per-image `try`, or a hard cancel, skips it with earlier
        # images already committed.
        try:
            await _run(job_id)
        except BaseException:
            await refresh_stats_after_abort(touched, context="Batch resize")
            raise

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        from backend.workers.progress import broadcaster
        async with AsyncSessionLocal() as session:
            # Chunked: a select-all-matching list can pass SQLite's bind limit.
            # Deduplicated first: one IN collapsed a repeated id, separate chunks
            # would each return the row, and the job would edit it twice.
            image_ids = []
            for chunk in chunked(list(dict.fromkeys(body.image_ids))):
                result = await session.execute(select(Image.id).where(Image.id.in_(chunk)))
                image_ids.extend(result.scalars().all())
            loop = asyncio.get_running_loop()

            # The whole outcome of the run, seeded like the LUT/upscale twins.
            # `skipped` starts at the rows that no longer exist (deleted between
            # enqueue and run); `thumbnails_stale` counts resized images whose
            # *preview* could not be recut — the image itself is correct and
            # committed, the gallery just keeps rendering the old tile.
            counts = {
                "processed": 0,
                "skipped": len(body.image_ids) - len(image_ids),
                "failed": 0,
                "thumbnails_stale": 0,
            }
            # The reason for each failure, kept past the live `Failed:` message.
            failures: list[dict] = []

            cancelled = False
            total = len(image_ids)
            for i, image_id in enumerate(image_ids):
                if job_queue.cancel_requested(job_id):
                    cancelled = True
                    break
                # Loaded per item, not once up front: a failed item rolls the
                # session back, which expires every instance it holds.
                img = await session.get(Image, image_id)
                if img is None:
                    counts["skipped"] += 1
                    continue
                if await _refuse_out_of_tree(img, counts, failures, job_id, "batch_resize", i, total):
                    continue
                await version_service.protect_file_before_overwrite(img.id, img.file_path, session)
                await session.commit()  # persist the COW hash backfill before the overwrite
                filename = img.filename
                src_path = Path(img.file_path)
                tmp_path = temp_sibling(src_path, "resizetmp")
                # Stage, flush, swap, commit — the single resize's order (GPT-010).
                try:
                    info = await loop.run_in_executor(
                        None, resize_image, str(src_path), str(tmp_path), body.width, body.height,
                        body.scale, body.maintain_ar,
                    )
                    img.width, img.height = info["width"], info["height"]
                    img.file_size_bytes = info["file_size_bytes"]
                    img.phash = info["phash"]
                    _record_in_place(img, "resize", width=info["width"], height=info["height"])
                    await session.flush()
                    await replace_retrying(tmp_path, src_path)
                except Exception as exc:
                    await session.rollback()
                    _discard_temp(tmp_path)
                    logger.error("Batch resize failed for %s: %s", filename, exc)
                    counts["failed"] += 1
                    note_failure(failures, filename, str(exc))
                    await broadcaster.emit(job_id, {
                        "type": "progress", "job_id": job_id, "job_type": "batch_resize",
                        "status": "running", "done": i + 1, "total": total,
                        "percent": round((i + 1) / total * 100, 1),
                        "current_item": filename,
                        "message": f"Failed: {exc}",
                    })
                    continue
                # Per image, with only the commit after the swap. The commit used
                # to sit outside the loop, so a raise on image N rolled back the
                # geometry and processing_history of images 1..N — every one of
                # them already rewritten on disk (PM-013). `touched` before the
                # commit, so a hard cancel landing in it still refreshes.
                touched.add(img.dataset_id)
                await session.commit()

                # --- epilogue: best-effort, cannot undo the resize ---
                # `expire_on_commit=False` (backend/database.py) keeps `img`
                # readable after the commit without a refresh.
                thumb_target = _in_tree_thumbnail(img, "Batch resize thumbnail")
                if img.thumbnail_path and thumb_target is None:
                    counts["thumbnails_stale"] += 1
                elif thumb_target is not None:
                    try:
                        await loop.run_in_executor(
                            None, generate_thumbnail, img.file_path, thumb_target
                        )
                    except Exception as exc:
                        counts["thumbnails_stale"] += 1
                        logger.warning(
                            "Batch resize: thumbnail for %s could not be regenerated: %s",
                            img.filename, exc,
                        )
                await broadcaster.emit(job_id, {
                    "type": "progress", "job_id": job_id, "job_type": "batch_resize",
                    "status": "running", "done": i + 1, "total": total,
                    "percent": round((i + 1) / total * 100, 1),
                    "current_item": img.filename,
                })
                counts["processed"] += 1

            for ds_id in touched:
                await _refresh_stats_after_edit(session, ds_id)
            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = {
                    **counts, "failed_count": counts["failed"],
                    "failure_summary": failure_summary(
                        counts["failed"], failures, action="could not be resized"
                    ),
                }
            # Above `raise_if_cancelled`, so a cancelled run keeps the counts for
            # everything it did manage — including any stale thumbnail.
            await session.commit()
            if cancelled:
                job_queue.raise_if_cancelled(job_id)

    await job_queue.enqueue(job, _run_with_stats)
    return {"job_id": job.id}


@router.post("/batch/crop")
async def batch_crop(body: BatchCropRequest, db: AsyncSession = Depends(get_db)):
    dataset_ids = await guard_batch_datasets(db, body.image_ids)
    auto_label = f"Batch crop — {body.target_ar:g} AR, {len(body.image_ids)} images"
    job = BackgroundJob(
        job_type="batch_crop",
        label=body.label or auto_label,
        dataset_id=next(iter(dataset_ids)) if len(dataset_ids) == 1 else None,
        total_items=len(body.image_ids),
        config=body.model_dump(),
    )
    db.add(job)
    await db.commit()

    # Out here for `_run_with_stats`, as in the resize twin above.
    touched: set[str] = set()

    async def _run_with_stats(job_id: str) -> None:
        try:
            await _run(job_id)
        except BaseException:
            await refresh_stats_after_abort(touched, context="Batch crop")
            raise

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        from backend.workers.progress import broadcaster
        async with AsyncSessionLocal() as session:
            # Chunked: a select-all-matching list can pass SQLite's bind limit.
            # Deduplicated first: one IN collapsed a repeated id, separate chunks
            # would each return the row, and the job would edit it twice.
            image_ids = []
            for chunk in chunked(list(dict.fromkeys(body.image_ids))):
                result = await session.execute(select(Image.id).where(Image.id.in_(chunk)))
                image_ids.extend(result.scalars().all())
            loop = asyncio.get_running_loop()

            # Seeded and incremented exactly like the resize twin above.
            counts = {
                "processed": 0,
                "skipped": len(body.image_ids) - len(image_ids),
                "failed": 0,
                "thumbnails_stale": 0,
            }
            # The reason for each failure, kept past the live `Failed:` message.
            failures: list[dict] = []

            cancelled = False
            total = len(image_ids)
            for i, image_id in enumerate(image_ids):
                if job_queue.cancel_requested(job_id):
                    cancelled = True
                    break
                # Per item, as the resize twin: a rollback expires the session.
                img = await session.get(Image, image_id)
                if img is None:
                    counts["skipped"] += 1
                    continue
                if await _refuse_out_of_tree(img, counts, failures, job_id, "batch_crop", i, total):
                    continue
                await version_service.protect_file_before_overwrite(img.id, img.file_path, session)
                await session.commit()  # persist the COW hash backfill before the overwrite
                filename = img.filename
                src_path = Path(img.file_path)
                tmp_path = temp_sibling(src_path, "croptmp")
                # Stage, flush, swap, commit (GPT-010). The rect is computed
                # without writing, so the detection remap — DB work that can fail
                # — runs and is flushed while the original is still intact; the
                # crop is written to a temp file and swapped over it last.
                try:
                    rect, old_size = await loop.run_in_executor(
                        None, aspect_crop_rect, str(src_path), body.target_ar, body.strategy
                    )
                    info = await loop.run_in_executor(
                        None, crop_image_to_dest, str(src_path), str(tmp_path), *rect,
                    )
                    img.width, img.height = info["width"], info["height"]
                    img.file_size_bytes = info["file_size_bytes"]
                    img.phash = info["phash"]
                    _record_in_place(img, "crop_aspect", target_ar=body.target_ar, rect=list(rect))
                    await remap_detections_for_crop(session, img.id, rect, old_size)
                    await session.flush()
                    await replace_retrying(tmp_path, src_path)
                except Exception as exc:
                    await session.rollback()
                    _discard_temp(tmp_path)
                    logger.error("Batch crop failed for %s: %s", filename, exc)
                    counts["failed"] += 1
                    note_failure(failures, filename, str(exc))
                    await broadcaster.emit(job_id, {
                        "type": "progress", "job_id": job_id, "job_type": "batch_crop",
                        "status": "running", "done": i + 1, "total": total,
                        "percent": round((i + 1) / total * 100, 1),
                        "current_item": filename,
                        "message": f"Failed: {exc}",
                    })
                    continue
                touched.add(img.dataset_id)  # before the commit, as in resize
                await session.commit()

                # --- epilogue: best-effort, cannot undo the crop ---
                thumb_target = _in_tree_thumbnail(img, "Batch crop thumbnail")
                if img.thumbnail_path and thumb_target is None:
                    counts["thumbnails_stale"] += 1
                elif thumb_target is not None:
                    try:
                        await loop.run_in_executor(
                            None, generate_thumbnail, img.file_path, thumb_target
                        )
                    except Exception as exc:
                        counts["thumbnails_stale"] += 1
                        logger.warning(
                            "Batch crop: thumbnail for %s could not be regenerated: %s",
                            img.filename, exc,
                        )
                await broadcaster.emit(job_id, {
                    "type": "progress", "job_id": job_id, "job_type": "batch_crop",
                    "status": "running", "done": i + 1, "total": total,
                    "percent": round((i + 1) / total * 100, 1),
                    "current_item": img.filename,
                })
                counts["processed"] += 1

            for ds_id in touched:
                await _refresh_stats_after_edit(session, ds_id)
            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = {
                    **counts, "failed_count": counts["failed"],
                    "failure_summary": failure_summary(
                        counts["failed"], failures, action="could not be cropped"
                    ),
                }
            await session.commit()
            if cancelled:
                job_queue.raise_if_cancelled(job_id)

    await job_queue.enqueue(job, _run_with_stats)
    return {"job_id": job.id}


@router.post("/{image_id}/resize")
async def resize(image_id: str, body: ImageResizeRequest, db: AsyncSession = Depends(get_db)):
    img = await db.get(Image, image_id)
    if not img:
        raise HTTPException(404, "Image not found")
    ensure_not_busy(img.dataset_id)
    _require_in_tree(img)
    await version_service.protect_file_before_overwrite(image_id, img.file_path, db)
    await db.commit()  # persist the COW hash backfill before the overwrite
    # Stage, flush, swap, commit (GPT-010): resize into a temp file, stage every
    # row field and flush while the original is still intact, and only then swap
    # the output over it — so the commit is the one thing left between the
    # irreversible swap and the row that describes it (PM-013). A failure before
    # the swap rolls back with the original untouched; a lock on the swap is a
    # 409 (PM-021).
    src_path = Path(img.file_path)
    tmp_path = temp_sibling(src_path, "resizetmp")
    try:
        info = await asyncio.get_running_loop().run_in_executor(
            None, resize_image, str(src_path), str(tmp_path),
            body.width, body.height, body.scale, body.maintain_ar, body.resample,
        )
        new_w, new_h = info["width"], info["height"]
        img.width, img.height = new_w, new_h
        img.file_size_bytes = info["file_size_bytes"]
        img.phash = info["phash"]
        _record_in_place(img, "resize", width=new_w, height=new_h)
        await db.flush()
        await replace_retrying(tmp_path, src_path)
    except BaseException:
        _discard_temp(tmp_path)
        raise
    await db.commit()

    # --- epilogue: best-effort, cannot undo the resize ---
    # `expire_on_commit=False` (backend/database.py) keeps `img` readable here.
    thumb_target = _in_tree_thumbnail(img, "Resize thumbnail")
    if thumb_target is not None:
        try:
            await asyncio.get_running_loop().run_in_executor(
                None, generate_thumbnail, img.file_path, thumb_target
            )
        except Exception as exc:
            # A stale thumbnail is cosmetic; the resized image is committed and
            # serves. This endpoint returns a dict rather than a job, so there is
            # no `thumbnails_stale` counter to raise — TopBar reads that off
            # `job.result_data`, and a new response field would be a second
            # reporting channel for the same fact.
            logger.warning(
                "Resize: thumbnail for %s could not be regenerated: %s", img.filename, exc
            )
    await _refresh_stats_after_edit(db, img.dataset_id)
    return {"width": new_w, "height": new_h}


@router.post("/{image_id}/crop")
async def crop(image_id: str, body: ImageCropRequest, db: AsyncSession = Depends(get_db)):
    # undefer: the new-file path copies this image's provenance onto the crop, and
    # source_meta is a deferred column (a lazy load here would be a MissingGreenlet).
    img = await db.get(Image, image_id, options=[undefer(Image.source_meta)])
    if not img:
        raise HTTPException(404, "Image not found")
    ensure_not_busy(img.dataset_id)
    # Both modes: replace writes through this path, and copy derives its
    # destination from its folder.
    _require_in_tree(img)

    src_path = Path(img.file_path)
    dest_images = src_path.parent
    dest_thumbs = src_path.parent.parent / "thumbnails"
    loop = asyncio.get_running_loop()

    # --- Replace mode: overwrite the original image ---
    if body.replace:
        if body.upscale_model:
            # The upscaler writes through `normalize_image_format`, which falls
            # back to PNG for .bmp/.gif/.tiff/.avif — so a replace of one of
            # those lands at a *different* path, and an unregistered file already
            # sitting there has no DB row guarding it. Unlike the LUT and upscale
            # batch jobs, which skip the image and keep going, this endpoint
            # handles exactly one image and can refuse before touching anything.
            _fmt, planned_out = normalize_image_format(src_path.suffix, str(src_path))
            if planned_out != str(src_path) and Path(planned_out).exists():
                raise HTTPException(
                    409,
                    f"Upscaling {src_path.name} writes {Path(planned_out).name}, "
                    "which already exists on disk. Rename or remove it first.",
                )
        await version_service.protect_file_before_overwrite(img.id, img.file_path, db)
        await db.commit()  # persist the COW hash backfill before the overwrite
        tmp_path = temp_sibling(src_path, "croptmp")

        if not body.upscale_model:
            # Synchronous replace crop. Stage, flush, swap, commit (GPT-010): the
            # detection remap is DB work that can fail — a locked database, a
            # malformed stored mask — so it runs, with every row field, and is
            # flushed *before* the swap, while the original is still intact. Then
            # the swap is the one irreversible step, and only the commit follows
            # it (PM-013). The thumbnail regenerates in the epilogue below.
            old_size = (img.width, img.height)
            try:
                info = await loop.run_in_executor(
                    None, crop_image_to_dest,
                    str(src_path), str(tmp_path),
                    body.x, body.y, body.width, body.height,
                    body.output_width, body.output_height,
                )
                img.width = info["width"]
                img.height = info["height"]
                img.file_size_bytes = info["file_size_bytes"]
                img.format = info["format"]
                img.phash = info["phash"]
                _record_in_place(img, "crop", rect=[body.x, body.y, body.width, body.height])
                await remap_detections_for_crop(
                    db, img.id, (body.x, body.y, body.width, body.height), old_size
                )
                await db.flush()
                await replace_retrying(tmp_path, src_path)
            except BaseException:
                _discard_temp(tmp_path)
                raise
            await db.commit()

            # --- epilogue: best-effort, cannot undo the crop ---
            thumb_target = _in_tree_thumbnail(img, "Crop thumbnail")
            if thumb_target is not None:
                try:
                    await loop.run_in_executor(
                        None, generate_thumbnail, str(src_path), thumb_target
                    )
                except Exception as exc:
                    # Cosmetic; the crop is committed and serves. No
                    # `thumbnails_stale` counter here — this endpoint returns a
                    # dict, not a job (see the resize endpoint above).
                    logger.warning(
                        "Crop: thumbnail for %s could not be regenerated: %s", img.filename, exc
                    )
            result = {"id": img.id, "filename": img.filename, "width": img.width, "height": img.height}
            await _refresh_stats_after_edit(db, img.dataset_id)
            return result

        # Replace + upscale: crop to temp, enqueue job that upscales to original path
        old_size = (img.width, img.height)
        await loop.run_in_executor(
            None, crop_image_to_dest,
            str(src_path), str(tmp_path),
            body.x, body.y, body.width, body.height,
            body.output_width, body.output_height,
        )
        replace_cfg = {
            "tmp_path": str(tmp_path),
            "dest_path": str(src_path),
            # None when a stored thumbnail is refused: the job then counts the
            # tile stale rather than write outside the datasets folder.
            "thumb_path": (
                _in_tree_thumbnail(img, "Crop+upscale thumbnail")
                if img.thumbnail_path else thumbnail_path_for(src_path)
            ),
            "image_id": img.id,
            "upscale_model": body.upscale_model,
            "upscale_target_width": body.upscale_target_width,
            "upscale_target_height": body.upscale_target_height,
            # For detection remap after a successful upscale (crop frame = old dims).
            "crop_rect": [body.x, body.y, body.width, body.height],
            "old_size": [old_size[0], old_size[1]],
            # The upscaler writes here, never over the original: the output is
            # swapped into place only after the row is staged and flushed (GPT-010).
            "out_tmp_path": str(temp_sibling(src_path, "cuptmp")),
        }
        job = BackgroundJob(job_type="crop_upscale", label="Crop + upscale", dataset_id=img.dataset_id, total_items=1, config=replace_cfg)
        db.add(job)
        await db.commit()

        async def _run_crop_upscale_replace(job_id: str) -> None:
            import os
            from backend.database import AsyncSessionLocal
            from backend.ml.upscaler import upscale_image_sync
            from backend.workers.progress import broadcaster

            loop2 = asyncio.get_running_loop()
            try:
                info = await _device.run_on_gpu(
                    upscale_image_sync, replace_cfg["tmp_path"], replace_cfg["out_tmp_path"], replace_cfg["upscale_model"], False,
                    replace_cfg["upscale_target_width"], replace_cfg["upscale_target_height"],
                )
            except BaseException:
                # A save that died partway may have left output at either name.
                _discard_temp(Path(replace_cfg["out_tmp_path"]))
                _discard_temp(Path(replace_cfg["out_tmp_path"]).with_suffix(".png"))
                raise
            finally:
                try:
                    os.remove(replace_cfg["tmp_path"])
                except OSError:
                    pass

            # The PNG fallback may have written a different path than the one
            # asked for (`.png` for a `.bmp` temp); the final name follows
            # it, so the row, the thumbnail and the file all name the same picture
            # (PM-009). Nothing has touched the original yet.
            out_tmp = Path(info.get("out_path", replace_cfg["out_tmp_path"]))
            dest_path = Path(replace_cfg["dest_path"])
            final_path = dest_path.with_suffix(out_tmp.suffix)
            superseded: Path | None = None
            stale = 0

            async with AsyncSessionLocal() as session:
                updated = await session.get(Image, replace_cfg["image_id"])
                if updated is None:
                    # The row went while the upscale ran: there is nothing to
                    # describe the output, so it must not land in the dataset.
                    _discard_temp(out_tmp)
                else:
                    # Stage, flush, swap, commit (GPT-010): every row field and
                    # the detection remap — DB work that can fail — are staged
                    # and flushed while the original is intact; the swap is the
                    # one irreversible step, and only the commit follows it. A
                    # failure before the swap fails the job with the original,
                    # its row and its detections untouched (PM-013).
                    try:
                        updated.width = info["width"]
                        updated.height = info["height"]
                        updated.file_size_bytes = info["file_size_bytes"]
                        # The crop changed the picture, so the row's pHash would
                        # describe the pre-crop image (GPT-016). The worker hashes
                        # the output it wrote.
                        updated.phash = info["phash"]
                        if final_path != dest_path:
                            # A .bmp read back as .png: the row has to follow the
                            # written file and the original has to go, or the
                            # dataset ends up with two files and one row (PM-009).
                            # The COW copy already exists —
                            # `protect_file_before_overwrite` ran before the crop —
                            # so the unlink is safe. The stem is unchanged, so the
                            # thumbnail and sidecar stay put. It happens after the
                            # commit, since `unlink` is fallible.
                            superseded = dest_path
                            updated.filename = final_path.name
                            updated.file_path = str(final_path)
                            updated.format = info["format"]
                        _record_in_place(
                            updated, "crop_upscale",
                            rect=replace_cfg["crop_rect"],
                            model=Path(replace_cfg["upscale_model"]).name,
                        )
                        # The crop rect is in the OLD (pre-crop) transposed frame.
                        rect = replace_cfg["crop_rect"]
                        old_dims = replace_cfg["old_size"]
                        await remap_detections_for_crop(
                            session, replace_cfg["image_id"],
                            (rect[0], rect[1], rect[2], rect[3]),
                            (old_dims[0], old_dims[1]),
                        )
                        await session.flush()
                        await replace_retrying(out_tmp, final_path)
                    except BaseException:
                        _discard_temp(out_tmp)
                        raise
                    await session.commit()

                    # --- epilogue: best-effort, cannot undo the crop+upscale ---
                    # `expire_on_commit=False` (backend/database.py) keeps
                    # `updated` readable after the commit without a refresh.
                    if superseded is not None:
                        try:
                            superseded.unlink(missing_ok=True)
                        except OSError as exc:
                            logger.warning(
                                "Crop+upscale: could not remove superseded %s: %s",
                                superseded.name, exc,
                            )
                    if replace_cfg["thumb_path"] is None:
                        stale = 1  # refused as out-of-tree when the cfg was built
                    else:
                        try:
                            await loop2.run_in_executor(
                                None, generate_thumbnail, str(final_path), replace_cfg["thumb_path"]
                            )
                        except Exception as exc:
                            # A stale thumbnail is cosmetic; the image is committed
                            # and serves. Counted rather than merely logged so the
                            # run can say so: TopBar reads this count and points at
                            # Bulk Edit → Thumbnails.
                            stale = 1
                            logger.warning(
                                "Crop+upscale: thumbnail for %s could not be regenerated: %s",
                                final_path.name, exc,
                            )
                    await _refresh_stats_after_edit(session, updated.dataset_id)

                # Written and committed **inside** this `async with`, and
                # deliberately dedented out of the `if`/`else` so a vanished row
                # still reports. The emit below is this job's own terminal
                # `completed` event — TopBar's completion branch fires on it and
                # immediately fetches the job row, so anything a completion
                # handler will read has to be durable before the emit runs.
                # `job_queue` marks the row later, from its own session.
                job_row = await session.get(BackgroundJob, job_id)
                if job_row:
                    job_row.result_data = {
                        "processed": 1 if updated else 0,
                        "thumbnails_stale": stale,
                    }
                await session.commit()

            await broadcaster.emit(job_id, {
                "type": "progress", "job_id": job_id, "job_type": "crop_upscale",
                "status": "completed", "done": 1, "total": 1, "percent": 100.0,
                "replace": True,
            })

        await job_queue.enqueue(job, _run_crop_upscale_replace)
        return {"job_id": job.id}

    # --- New-file mode (original behaviour) ---
    crop_stem = slugify_filename(src_path.stem + "_crop")
    existing = await db.execute(
        select(Image.filename).where(
            Image.dataset_id == img.dataset_id,
            Image.filename.like(f"{crop_stem}%"),
        )
    )
    db_names: set[str] = {r[0] for r in existing.all()}
    occupied_thumb_stems: set[str] = {p.stem for p in dest_thumbs.glob("*.webp")} if dest_thumbs.exists() else set()
    # A plain crop keeps the source extension — `crop_image_to_dest` saves by the
    # destination suffix and never falls back — but a crop+upscale is written by
    # `upscale_image_sync`, whose PNG fallback changes it. Reserve the name under
    # the extension that will actually be written, so both the db_names and the
    # on-disk check apply to the real path.
    dest_suffix = src_path.suffix
    if body.upscale_model:
        _fmt, planned_out = normalize_image_format(src_path.suffix, str(src_path))
        dest_suffix = Path(planned_out).suffix
    new_filename = unique_filename_with_thumb(
        dest_images, crop_stem, dest_suffix, db_names, occupied_thumb_stems, set()
    )
    dest_path = dest_images / new_filename

    # Crop + upscale path (async background job)
    if body.upscale_model:
        tmp_path = temp_sibling(dest_path, "tmp")
        await loop.run_in_executor(
            None, crop_image_to_dest,
            str(src_path), str(tmp_path),
            body.x, body.y, body.width, body.height,
            body.output_width, body.output_height,
        )

        job_cfg = {
            "tmp_path": str(tmp_path),
            "dest_path": str(dest_path),
            "dest_thumbs": str(dest_thumbs),
            "new_filename": new_filename,
            "dataset_id": img.dataset_id,
            "original_filename": img.original_filename,
            "subfolder": img.subfolder,
            "upscale_model": body.upscale_model,
            "upscale_target_width": body.upscale_target_width,
            "upscale_target_height": body.upscale_target_height,
            # A derivative of a CC-BY-SA image is still CC-BY-SA — carry the
            # parent's raw provenance (same dataset, so inheritance still holds).
            "provenance": copy_provenance(img),
            # The parent's id, not its labels: the job runs in its own session
            # where the ORM object is gone, and `copy_labels` re-reads the
            # assignments itself — so a label attached between enqueue and run
            # still travels.
            "parent_id": img.id,
        }
        job = BackgroundJob(job_type="crop_upscale", label="Crop + upscale", dataset_id=img.dataset_id, total_items=1, config=job_cfg)
        db.add(job)
        await db.commit()

        async def _run_crop_upscale(job_id: str) -> None:
            import os
            from backend.database import AsyncSessionLocal
            from backend.ml.upscaler import upscale_image_sync
            from backend.workers.progress import broadcaster

            cfg = job_cfg
            tmp = cfg["tmp_path"]
            dst = cfg["dest_path"]
            loop2 = asyncio.get_running_loop()
            try:
                info = await _device.run_on_gpu(
                    upscale_image_sync, tmp, dst, cfg["upscale_model"], False,
                    cfg["upscale_target_width"], cfg["upscale_target_height"],
                )
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

            # Everything downstream names the file that was written, not the one
            # requested: `generate_thumbnail` on a path the PNG fallback moved
            # would raise and fail the job, leaving an orphan and no row.
            actual_out_path = info.get("out_path", dst)
            thumb_path = str(Path(cfg["dest_thumbs"]) / (Path(actual_out_path).stem + ".webp"))
            await loop2.run_in_executor(None, generate_thumbnail, actual_out_path, thumb_path)

            async with AsyncSessionLocal() as session:
                new_img = Image(
                    dataset_id=cfg["dataset_id"],
                    filename=Path(actual_out_path).name,
                    original_filename=cfg["original_filename"],
                    subfolder=cfg["subfolder"],
                    file_path=actual_out_path,
                    thumbnail_path=thumb_path,
                    width=info["width"],
                    height=info["height"],
                    file_size_bytes=info["file_size_bytes"],
                    format=info["format"],
                    # Without it the crop never enters a duplicate scan.
                    phash=info["phash"],
                    **cfg["provenance"],
                )
                session.add(new_img)
                # Flush first: `Image.id` is a Python-side column default, so the
                # label rows have nothing to point at until the insert runs.
                await session.flush()
                await copy_labels(session, {cfg["parent_id"]: new_img.id})
                await session.commit()
                await session.refresh(new_img)

            await broadcaster.emit(job_id, {
                "type": "progress", "job_id": job_id, "job_type": "crop_upscale",
                "status": "completed", "done": 1, "total": 1, "percent": 100.0,
                "image_id": new_img.id, "filename": new_img.filename,
            })

        await job_queue.enqueue(job, _run_crop_upscale)
        return {"job_id": job.id}

    # Synchronous crop-only path
    info = await loop.run_in_executor(
        None, crop_image_to_dest,
        str(src_path), str(dest_path),
        body.x, body.y, body.width, body.height,
        body.output_width, body.output_height,
    )
    thumb_path = str(dest_thumbs / (Path(new_filename).stem + ".webp"))
    await loop.run_in_executor(None, generate_thumbnail, str(dest_path), thumb_path)

    new_img = Image(
        # Assigned here rather than left to the column default (the
        # `batch_copy_dataset` precedent below), so the label rows can name the
        # crop before it is flushed.
        id=str(uuid4()),
        dataset_id=img.dataset_id,
        filename=new_filename,
        original_filename=img.original_filename,
        subfolder=img.subfolder,
        file_path=str(dest_path),
        thumbnail_path=thumb_path,
        **copy_provenance(img),
        **info,
    )
    db.add(new_img)
    # A same-dataset derivative carries its parent's labels, exactly as it carries
    # `copy_provenance` above — and in the same transaction as the row they belong
    # to, so a crop never exists momentarily unlabelled.
    await copy_labels(db, {img.id: new_img.id})
    await db.commit()
    await db.refresh(new_img)
    return {"id": new_img.id, "filename": new_img.filename, "width": new_img.width, "height": new_img.height}


@router.patch("/{image_id}/rename")
async def rename_image(image_id: str, body: RenameImageRequest, db: AsyncSession = Depends(get_db)):
    img = await db.get(Image, image_id)
    if not img:
        raise HTTPException(404, "Image not found")
    ensure_not_busy(img.dataset_id)

    raw = body.new_stem.strip()
    if not raw or "/" in raw or "\\" in raw or len(raw) > 200:
        raise HTTPException(400, "Invalid new_stem")
    slug = slugify_filename(raw)
    if not slug:
        raise HTTPException(400, "Stem produces empty slug")

    old_path = Path(img.file_path)
    # A row whose file was deleted underneath it used to run all the way to
    # `rename_with_sidecar`, which surfaced FileNotFoundError as a 500 with the
    # row already carrying the new name. Same answer `rename_video` gives.
    if not old_path.exists():
        raise HTTPException(404, "File not found on disk")
    existing = await db.execute(
        select(Image.filename).where(Image.dataset_id == img.dataset_id, Image.id != image_id)
    )
    db_names: set[str] = {r[0] for r in existing.all()}

    # Build occupied thumbnail stems, excluding the image's own current stem so a
    # rename that keeps the same stem (different extension is impossible here, but
    # guards against stale thumbnails from a prior rename) doesn't block itself.
    thumb_dir = old_path.parent.parent / "thumbnails"
    occupied_thumb_stems: set[str] = {p.stem for p in thumb_dir.glob("*.webp")} if thumb_dir.exists() else set()
    occupied_thumb_stems.discard(old_path.stem)
    planned_thumb_stems: set[str] = set()

    new_filename = unique_filename_with_thumb(
        old_path.parent, slug, old_path.suffix.lower(), db_names, occupied_thumb_stems, planned_thumb_stems
    )
    new_path = old_path.parent / new_filename
    old_thumb = Path(thumbnail_path_for(str(old_path)))
    new_thumb = Path(thumbnail_path_for(str(new_path)))

    img.filename = new_filename
    img.file_path = str(new_path)
    img.thumbnail_path = str(new_thumb)
    img.is_auto_named = False
    try:
        rename_with_sidecar(old_path, new_path)  # FS last — if this raises, commit never runs
    except FileNotFoundError:
        # Lost the TOCTOU race against the check above. Same answer either way.
        raise HTTPException(404, "File not found on disk") from None
    await db.commit()

    # Post-commit epilogue, per CLAUDE.md § *Nothing fallible between an
    # irreversible filesystem mutation and the `commit()`*. The thumbnail move
    # used to sit between the rename and the commit, so an OSError there threw
    # away a rename that had already happened on disk. `img.thumbnail_path` still
    # names `new_thumb` even when this fails — `serve_thumbnail` regenerates a
    # missing one, so the row states intent and the next view heals it.
    if old_thumb != new_thumb:
        try:
            if old_thumb.exists():  # inside the try — an lstat can raise too
                old_thumb.replace(new_thumb)
        except OSError:
            logger.warning(
                "rename_image %s: thumbnail move failed; it will be regenerated", image_id,
                exc_info=True,
            )
    return {"filename": new_filename}


@router.post("/batch/move-subfolder")
async def batch_move_subfolder(body: BatchMoveSubfolderRequest, db: AsyncSession = Depends(get_db)):
    # The logic lives in services/image_move.py so a run stage can share it.
    if not body.image_ids:
        raise HTTPException(404, "No matching images found")
    return await move_to_subfolder(db, body.image_ids, body.subfolder, rename_on_move=body.rename_on_move)


@router.post("/batch/move-dataset")
async def batch_move_dataset(body: BatchMoveDatasetRequest, db: AsyncSession = Depends(get_db)):
    target = normalize_subfolder(body.subfolder)

    _move_cols = (Image.id, Image.filename, Image.file_path, Image.dataset_id, Image.thumbnail_path,
                  Image.sort_order, Image.created_at,
                  Image.source_name, Image.source_url, Image.license, Image.attribution,
                  # Small, and the duplicate keys inside it have to be re-decided
                  # at the boundary — see the carry below.
                  Image.quality_flags)
    # Deliberately no `Image.source_meta`: a move does not change it, and the
    # materialize step below strips it back out — selecting it would load a
    # scraper's full raw payload per row only to discard it.
    if body.image_ids:
        result = await db.execute(
            select(*_move_cols).where(Image.id.in_(body.image_ids))
        )
        rows = result.all()
    elif body.source_dataset_id is not None and body.source_subfolder is not None:
        source_subfolder = normalize_subfolder(body.source_subfolder)
        result = await db.execute(
            select(*_move_cols)
            .where(Image.dataset_id == body.source_dataset_id)
            .where(Image.subfolder == source_subfolder)
        )
        rows = result.all()
    else:
        raise HTTPException(400, "Provide image_ids or source_dataset_id+source_subfolder")

    if not rows:
        raise HTTPException(404, "No matching images found")
    # A selection can span datasets, so every source is handled individually —
    # for the busy guard, the provenance below, and the stats refresh at the end.
    source_dataset_ids = {row.dataset_id for row in rows}
    if body.target_dataset_id in source_dataset_ids:
        raise HTTPException(400, "Source and target dataset must differ")
    for src_id in source_dataset_ids:
        ensure_not_busy(src_id)
    ensure_not_busy(body.target_dataset_id)

    target_ds_result = await db.execute(select(Dataset).where(Dataset.id == body.target_dataset_id))
    target_dataset = target_ds_result.scalar_one_or_none()
    if not target_dataset:
        raise HTTPException(404, "Target dataset not found")

    # An image whose provenance was inherited from the source dataset must have
    # it written out as concrete values here, or it silently re-inherits the
    # target dataset's unrelated default.
    source_datasets = {
        ds.id: ds for ds in (await db.execute(
            select(Dataset).where(Dataset.id.in_(source_dataset_ids))
        )).scalars()
    }

    target_images_dir = Path(target_dataset.folder_path) / "images"
    target_thumb_dir = Path(target_dataset.folder_path) / "thumbnails"
    target_images_dir.mkdir(parents=True, exist_ok=True)
    target_thumb_dir.mkdir(parents=True, exist_ok=True)

    existing = await db.execute(select(Image.filename).where(Image.dataset_id == body.target_dataset_id))
    db_names: set[str] = {r[0] for r in existing.all()}

    # Determine target sort_order assignment: preserve moved images' relative sequence.
    # Query target order state before the move rows arrive.
    target_order_result = await db.execute(
        select(func.count(Image.id), func.count(Image.sort_order), func.max(Image.sort_order))
        .where(Image.dataset_id == body.target_dataset_id)
    )
    target_total, target_ordered, target_max = target_order_result.one()
    if target_total == 0:
        # Empty target: start a fresh custom order for the arriving images.
        next_sort_order: int | None = 0
    elif target_total == target_ordered:
        # Target is fully ordered: append moved images after the last position.
        next_sort_order = (target_max or 0) + 1
    else:
        # Target has mixed ordering; don't introduce more partial order.
        next_sort_order = None

    # Sort moved images by their source relative order so they arrive in the same sequence.
    rows = sorted(rows, key=lambda r: (r.sort_order is None, r.sort_order or 0, r.created_at))

    target_stem = slugify_filename(target.replace("/", "_")) if target else "image"

    occupied_thumb_stems: set[str] = {p.stem for p in target_thumb_dir.glob("*.webp")}
    planned_thumb_stems: set[str] = set()

    # Resolved against each row's *own* source dataset, so a move preserves the
    # license the image actually had. source_meta is untouched — a move doesn't
    # change it.
    materialized: dict[str, dict] = {
        img_id: {f: v for f, v in values.items() if f != "source_meta"}
        for img_id, values in materialize_by_source(rows, source_datasets).items()
    }

    # A duplicate mark is a relationship inside one dataset, so it crosses only
    # when the row it names crosses too — the same rule `source_video_id` follows
    # below. A move is an UPDATE in place, so the ids do not change and the map
    # is the identity over the moved set: a whole group travelling keeps its
    # marks intact, and a member leaving its root behind arrives unflagged.
    moved_ids = {row.id: row.id for row in rows}
    flags_by_id = {row.id: row.quality_flags for row in rows}

    # (old_path, new_path, old_thumb, new_thumb, img_id, new_fn, assigned_sort_order)
    plan: list[tuple[Path, Path, Path, Path, str, str, int | None]] = []
    for idx, row in enumerate(rows):
        old_path = Path(row.file_path)
        suf = old_path.suffix.lower()
        new_fn = unique_filename_with_thumb(
            target_images_dir, target_stem, suf, db_names, occupied_thumb_stems, planned_thumb_stems
        )
        new_path = target_images_dir / new_fn
        old_thumb = Path(thumbnail_path_for(str(old_path)))
        new_thumb = Path(thumbnail_path_for(str(new_path)))
        assigned_order = (next_sort_order + idx) if next_sort_order is not None else None
        plan.append((old_path, new_path, old_thumb, new_thumb, row.id, new_fn, assigned_order))

    # Moving an image out of its dataset removes it from that dataset's history —
    # back its content into the source object store first so pre-move snapshots
    # can still restore it. Must run while dataset_id still points at the source.
    for old_path, _new_path, _old_thumb, _new_thumb, img_id, _new_fn, _order in plan:
        await version_service.mark_image_deleted_in_versions(img_id, str(old_path), db)

    for old_path, new_path, old_thumb, new_thumb, img_id, new_fn, assigned_order in plan:
        await db.execute(
            sa_update(Image).where(Image.id == img_id).values(
                dataset_id=body.target_dataset_id,
                subfolder=target,
                filename=new_fn,
                file_path=str(new_path),
                thumbnail_path=str(new_thumb),
                is_auto_named=True,
                sort_order=assigned_order,
                # A move is an UPDATE in place, so lineage survives unless it is
                # explicitly cleared: the row would land in the target dataset
                # still pointing at a video the target does not contain. The
                # timestamp and shot index stay — they are facts about the frame,
                # not about which dataset holds it.
                source_video_id=None,
                quality_flags=carry_duplicate_flags(flags_by_id[img_id], moved_ids),
                **materialized[img_id],
            )
        )

    # A reject moved out of `rejects/` loses its gate flag (the user's ruling,
    # 2026-11-04); staged with the rest, ahead of the commit.
    await clear_gate_flags_outside_rejects(db, body.target_dataset_id)

    # Commit DB before filesystem operations so the DB always reflects the intended
    # final state. If a rename fails mid-batch the images that were already moved
    # remain accessible; only not-yet-moved files are temporarily at the wrong path.
    await db.commit()

    # The rows are committed, so the recount runs however this pass ends — a
    # raise mid-loop used to skip it and leave both datasets counting the
    # pre-move state. Best-effort, so it cannot mask the error that sent us here.
    try:
        for old_path, new_path, old_thumb, new_thumb, *_ in plan:
            rename_with_sidecar(old_path, new_path)
            # The thumbnail is derived: a failed move costs a re-render
            # (`serve_thumbnail` regenerates a missing one), and must not abort
            # the renames after it, whose committed rows already name new paths.
            try:
                if old_thumb.exists():
                    shutil.copy2(old_thumb, new_thumb)
                    old_thumb.unlink()
            except OSError:
                logger.warning(
                    "batch_move_dataset: thumbnail move for %s failed; it will be regenerated",
                    new_path.name, exc_info=True,
                )
    finally:
        for ds_id in {*source_dataset_ids, body.target_dataset_id}:
            await _refresh_stats_after_edit(db, ds_id)
    return {"moved": len(rows), "target_dataset_id": body.target_dataset_id}


@router.post("/batch/copy-dataset", response_model=BatchCopyDatasetResult)
async def batch_copy_dataset(body: BatchMoveDatasetRequest, db: AsyncSession = Depends(get_db)):
    target = normalize_subfolder(body.subfolder)

    cols = (
        Image.id, Image.filename, Image.file_path, Image.dataset_id, Image.thumbnail_path,
        Image.original_filename, Image.width, Image.height, Image.file_size_bytes, Image.format,
        Image.phash, Image.caption_text, Image.caption_style, Image.captioned_by, Image.captioned_at,
        Image.quality_flags, Image.nsfw_score, Image.aesthetic_score, Image.aesthetic_model,
        Image.blur_score,
        Image.noise_score, Image.uniformity_score, Image.watermark_score, Image.color_score,
        Image.saturation_score, Image.luminance_score, Image.style_similarity_score,
        Image.scores_stale, Image.dino_layer_scores,
        Image.generation_metadata, Image.processing_history, Image.sort_order, Image.created_at,
        Image.source_name, Image.source_url, Image.license, Image.attribution,
        Image.source_meta,
        # The caption check travels with the caption and pixels it judged.
        Image.caption_match_logodds, Image.caption_match_verdict, Image.caption_match_model,
        Image.caption_match_hash, Image.caption_match_at,
        # Frame lineage. Deliberately no `Image.source_video_id`: the copy lands
        # in another dataset, where that id would point at a video the target
        # does not contain — the copies get NULL. The timestamp and shot index
        # are facts about the frame and travel with it.
        Image.source_timestamp_ms, Image.source_shot_index,
    )

    if body.image_ids:
        result = await db.execute(select(*cols).where(Image.id.in_(body.image_ids)))
        rows = result.all()
    elif body.source_dataset_id is not None and body.source_subfolder is not None:
        source_subfolder = normalize_subfolder(body.source_subfolder)
        result = await db.execute(
            select(*cols)
            .where(Image.dataset_id == body.source_dataset_id)
            .where(Image.subfolder == source_subfolder)
        )
        rows = result.all()
    else:
        raise HTTPException(400, "Provide image_ids or source_dataset_id+source_subfolder")

    if not rows:
        raise HTTPException(404, "No matching images found")
    # Same as batch_move_dataset: the selection may span datasets.
    source_dataset_ids = {row.dataset_id for row in rows}
    if body.target_dataset_id in source_dataset_ids:
        raise HTTPException(400, "Source and target dataset must differ")
    for src_id in source_dataset_ids:
        ensure_not_busy(src_id)
    ensure_not_busy(body.target_dataset_id)

    target_ds_result = await db.execute(select(Dataset).where(Dataset.id == body.target_dataset_id))
    target_dataset = target_ds_result.scalar_one_or_none()
    if not target_dataset:
        raise HTTPException(404, "Target dataset not found")

    # Same rule as batch_move_dataset: inherited provenance is materialized
    # against each row's own source dataset so the copy keeps its real license.
    source_datasets = {
        ds.id: ds for ds in (await db.execute(
            select(Dataset).where(Dataset.id.in_(source_dataset_ids))
        )).scalars()
    }
    materialized = materialize_by_source(rows, source_datasets)

    target_images_dir = Path(target_dataset.folder_path) / "images"
    target_thumb_dir = Path(target_dataset.folder_path) / "thumbnails"
    target_images_dir.mkdir(parents=True, exist_ok=True)
    target_thumb_dir.mkdir(parents=True, exist_ok=True)

    existing = await db.execute(select(Image.filename).where(Image.dataset_id == body.target_dataset_id))
    db_names: set[str] = {r[0] for r in existing.all()}

    # Sort copied images by their source relative order so filenames are assigned in sequence.
    rows = sorted(rows, key=lambda r: (r.sort_order is None, r.sort_order or 0, r.created_at))

    # Determine target sort_order assignment: append after target's existing order rather than
    # copying raw source values, which would interleave copies with target's existing images.
    target_order_result = await db.execute(
        select(func.count(Image.id), func.count(Image.sort_order), func.max(Image.sort_order))
        .where(Image.dataset_id == body.target_dataset_id)
    )
    target_total, target_ordered, target_max = target_order_result.one()
    if target_total == 0:
        next_sort_order: int | None = 0
    elif target_total == target_ordered:
        next_sort_order = (target_max or 0) + 1
    else:
        next_sort_order = None

    target_stem = slugify_filename(target.replace("/", "_")) if target else "image"

    occupied_thumb_stems: set[str] = {p.stem for p in target_thumb_dir.glob("*.webp")}
    planned_thumb_stems: set[str] = set()

    plan: list[tuple[Path, Path, Path, Path, Any, int | None]] = []
    for idx, row in enumerate(rows):
        old_path = Path(row.file_path)
        suf = old_path.suffix.lower()
        new_fn = unique_filename_with_thumb(
            target_images_dir, target_stem, suf, db_names, occupied_thumb_stems, planned_thumb_stems
        )
        new_path = target_images_dir / new_fn
        old_thumb = Path(thumbnail_path_for(str(old_path)))
        new_thumb = Path(thumbnail_path_for(str(new_path)))
        assigned_order = (next_sort_order + idx) if next_sort_order is not None else None
        plan.append((old_path, new_path, old_thumb, new_thumb, row, assigned_order))

    id_map: dict[str, str] = {}
    new_by_source: dict[str, Image] = {}
    for old_path, new_path, old_thumb, new_thumb, row, assigned_order in plan:
        new_img = Image(
            id=str(uuid4()),
            dataset_id=body.target_dataset_id,
            subfolder=target,
            filename=new_path.name,
            original_filename=row.original_filename,
            file_path=str(new_path),
            thumbnail_path=str(new_thumb),
            is_auto_named=True,
            width=row.width,
            height=row.height,
            file_size_bytes=row.file_size_bytes,
            format=row.format,
            phash=row.phash,
            caption_text=row.caption_text,
            caption_style=row.caption_style,
            captioned_by=row.captioned_by,
            captioned_at=row.captioned_at,
            # Copied, never shared: two rows holding one dict object is the trap
            # the CLAUDE.md JSON invariant is about. The duplicate keys inside it
            # are rewritten by the pass below.
            quality_flags=dict(row.quality_flags or {}),
            nsfw_score=row.nsfw_score,
            aesthetic_score=row.aesthetic_score,
            aesthetic_model=row.aesthetic_model,
            blur_score=row.blur_score,
            noise_score=row.noise_score,
            uniformity_score=row.uniformity_score,
            watermark_score=row.watermark_score,
            color_score=row.color_score,
            saturation_score=row.saturation_score,
            luminance_score=row.luminance_score,
            style_similarity_score=row.style_similarity_score,
            scores_stale=row.scores_stale,
            dino_layer_scores=row.dino_layer_scores,
            generation_metadata=row.generation_metadata,
            processing_history=row.processing_history,
            sort_order=assigned_order,
            source_video_id=None,
            source_timestamp_ms=row.source_timestamp_ms,
            source_shot_index=row.source_shot_index,
            # `caption_hash` comes from caption_text's listener.
            caption_match_logodds=row.caption_match_logodds,
            caption_match_verdict=row.caption_match_verdict,
            caption_match_model=row.caption_match_model,
            caption_match_hash=row.caption_match_hash,
            caption_match_at=row.caption_match_at,
            **materialized[row.id],
        )
        db.add(new_img)
        id_map[row.id] = new_img.id
        new_by_source[row.id] = new_img

    # `duplicate_of` names another row, so it is derived-from-elsewhere in the
    # same sense as `source_video_id` above and gets the same remap-or-drop: the
    # copy of a member whose root came too points at the *copy* of that root, and
    # one whose root stayed behind arrives unflagged. A verbatim copy would be a
    # duplicate mark the destination cannot resolve and no delete there can ever
    # prune (PM-022). A second pass, not part of the constructor: at row *i* the
    # id map holds only rows 0..i-1, so an in-loop remap would miss every forward
    # reference. Staged with the other DB work, before the file copies.
    for src_id, new_img in new_by_source.items():
        new_img.quality_flags = carry_duplicate_flags(new_img.quality_flags, id_map)

    # Labels travel on a cross-dataset copy — the vocabulary is global, so the
    # destination needs no name remapping. (Detections deliberately do not; see
    # `label_service.copy_labels`.) Staged with the other DB work, before the
    # file copies, preserving this function's stage-DB → copy-files → commit
    # ordering: an incomplete copy must leave nothing behind.
    await copy_labels(db, id_map)
    # The copy keeps its flags (`quality_flags` is copied whole), so one landing outside
    # `rejects/` loses the gate's (the user's ruling, 2026-11-04). Staged DB work, so
    # it sits ahead of the file copies.
    await clear_gate_flags_outside_rejects(db, body.target_dataset_id)

    for old_path, new_path, old_thumb, new_thumb, *_ in plan:
        copy_with_sidecar(old_path, new_path)
        if old_thumb.exists():
            shutil.copy2(old_thumb, new_thumb)

    await db.commit()
    await refresh_stats(db, body.target_dataset_id)
    return {"copied": len(rows), "target_dataset_id": body.target_dataset_id}


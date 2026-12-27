"""Shared gallery image filter, ordering, and ID-query builders.

Moved out of `backend/routers/images.py` in Decision 25 Step 4b so the gallery
endpoints (`GET /images/`, `GET /images/count`, `GET /images/ids`), label assign
cap, analyst tools/actions/context, and content-group vector search all share
one service module without importing any router.

`look_for_service` and `content_groups_service` are imported inside the query
builders rather than at module load: `look_for_service` imports `chat_runner`
(which imports the analyst services that call here), and `content_groups_service`
imports `look_for_service` and calls back into `_apply_image_filters`. Keeping
those two imports function-local prevents any circular import regardless of load
order.

See `docs/dev/image-filters.md` and `docs/dev/gallery/filters.md` § Sorting.
"""
import json

from fastapi import HTTPException
from sqlalchemy import case, func, literal_column, or_, select

from backend.models import Dataset, Image
from backend.models.detection import Detection
from backend.schemas.image import ImageFilterParams, ImageIdsParams, ImageListParams
from backend.services import attribute_service
from backend.services.gate_flags import under_rejects
from backend.services.label_service import label_filter_clause
from backend.utils import (
    ALLOWED_FLAG_KEYS,
    caption_match_clause,
    parse_and_validate_attr_filter,
    parse_id_list_param,
    parse_license_filter_param,
    sql_subtree,
    validate_label_filter_params,
)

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
#
# Always read through this module (`image_filters.SELECT_ALL_ID_CAP`), never
# `from ... import SELECT_ALL_ID_CAP`, so tests patching the cap stay effective.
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
    from backend.services import content_groups_service, image_set_service, look_for_service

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
    if f.image_set_part is not None and f.image_set_part not in image_set_service.IMAGE_SET_PARTS:
        raise HTTPException(400, f"Invalid image_set_part: {f.image_set_part}")
    if f.image_set_part is not None and f.image_set is None:
        raise HTTPException(400, "image_set_part needs image_set")
    # Unconditionally validated up front so `/`, `/count`, and `/ids` reject bad
    # `attr_filter` payloads identically with HTTP 400.
    attr_clauses = parse_and_validate_attr_filter(f.attr_filter)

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
    if f.image_set is not None:
        q = q.where(image_set_service.set_filter(
            f.image_set, f.image_set_part, dataset_id=f.dataset_id,
        ))

    if f.captioned is True:
        q = q.where(Image.caption_text != "")
    elif f.captioned is False:
        q = q.where(Image.caption_text == "")
    if caption_match is not None:
        q = q.where(caption_match)

    if f.search:
        term = f"%{f.search}%"
        q = q.where(or_(
            Image.filename.ilike(term),
            Image.original_filename.ilike(term),
            Image.caption_text.ilike(term),
        ))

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

    # Labels — the second facet alongside the subfolder tree. Subqueries only
    # (IN / EXISTS, built by `label_service.label_filter_clause`), never a join:
    # `/count` runs this same builder over `select(func.count())`, so a join to
    # `image_labels` would count a two-label image twice and duplicate its row in
    # `/images/`. The license block below stays the only one that mutates the
    # FROM clause, and stays last.
    if label_ids or f.label_missing is not None:
        for clause in label_filter_clause(label_ids, f.label_match or "any", f.label_missing):
            q = q.where(clause)

    if attr_clauses:
        for clause in attribute_service.attr_filter_clauses(f.dataset_id, attr_clauses):
            q = q.where(clause)
    if f.attr_stale is not None:
        q = q.where(attribute_service.attr_stale_clause(f.dataset_id, f.attr_stale))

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
        # empty caption = 0. Keep `coalesce()` so SQLite does not abandon the gallery's
        # `ORDER BY` index (e.g. `ix_images_dataset_created_at`) for a range scan on
        # `ix_images_dataset_caption_tokens` + full `TEMP B-TREE` sort (measured 43 ms vs
        # 3.6 ms at 100k in Scale pass 2).
        tc_expr = func.coalesce(Image.caption_token_count, 0)
        if f.caption_tokens_min is not None:
            q = q.where(tc_expr >= f.caption_tokens_min)
        if f.caption_tokens_max is not None:
            q = q.where(tc_expr < f.caption_tokens_max)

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


def _apply_image_ordering(
    q,
    sort: str,
    order: str,
    content_group: str | None = None,
    *,
    nulls_last: bool = False,
):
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

    `nulls_last=False` (the default, used by the gallery) keeps SQLite's native
    NULL placement on generic columns (NULLs first ascending, last descending)
    while `_NULLS_LAST_SORT_FIELDS`, `sort_order`, `video_order`, and
    `content_group_rank` always place NULLs last. Passing `nulls_last=True`
    (used by the analyst's `view_images` and `list_images`) puts NULLs last on
    generic columns too so unscored images never float ahead of scored ones on
    ascending score sorts; SQLite keeps every score index under `NULLS LAST`.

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
        from backend.services import content_groups_service

        rank_col = content_groups_service.rank_subquery(content_group)
        descending = order == "desc"
        direction = rank_col.desc() if descending else rank_col.asc()
        tie_breaker = _ROWID.desc() if descending else _ROWID.asc()
        return q.order_by(direction.nulls_last(), tie_breaker)
    if sort == "video_order":
        # Chronological video frame order (Decision 25 Step 14): group by source
        # video, then timestamp, then shot index, then rowid. Detached frames
        # (deleted video) follow live-video frames chronologically, and non-frame
        # images stay last in both directions. Kept outside `_ALLOWED_SORT_FIELDS`
        # because it is multi-column rather than a single `Image` column.
        descending = order == "desc"
        if descending:
            return q.order_by(
                Image.source_video_id.desc().nulls_last(),
                Image.source_timestamp_ms.desc().nulls_last(),
                Image.source_shot_index.desc().nulls_last(),
                _ROWID.desc(),
            )
        return q.order_by(
            Image.source_video_id.asc().nulls_last(),
            Image.source_timestamp_ms.asc().nulls_last(),
            Image.source_shot_index.asc().nulls_last(),
            _ROWID.asc(),
        )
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
    if nulls_last or sort in _NULLS_LAST_SORT_FIELDS:
        # NULL here means "not a video frame", "unchecked", or (with `nulls_last`)
        # an unscored/missing value, which belongs at the end whichever direction
        # the sort runs in. The tie-breaker settles ties deterministically.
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

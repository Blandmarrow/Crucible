"""The dataset health report (M12 phase 1): deterministic findings, with no LLM.

Crucible finds the problems; the analyst (phase 2) only explains them. Each finding
carries its numbers, a `FilterSpec` that selects the affected images, and the existing
page that fixes it. The report is a list plus counts by severity, never one score.

**Cost.** Built from what the Stats page already computes (`get_dataset_stats`, cached)
plus two statements of its own, both made through `dataset_service._stats_scan` so a
dataset-wide scan carries the Stats index pin (`backend/tests/test_stats_plan.py` reads
their plans). The whole report is cached in the Stats cache under a `"health"` slot;
the caption pass under `"health_captions"`. The Stats payload it reads is the cached
object and is never mutated.

**Images only**, like the Stats page: videos are sources and get no findings.

Thresholds come from `threshold_service` where a setting exists, so a finding never
disagrees with the quality flags the user already sees; the rest are the named
constants below, listed in the user doc (`docs/analyst.md`). See
docs/dev/analyst/health.md.
"""
import asyncio
import logging
from collections import Counter
from types import SimpleNamespace

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models import Dataset, DatasetBranch, DatasetVersion, Image, StyleSimilarityRun
from backend.schemas.health import (
    Baseline,
    DismissalOut,
    FilterSpec,
    Finding,
    FindingFix,
    HealthReport,
    HealthSummary,
    OutdatedFlagOut,
    ResolvedFinding,
)
from backend.services import attribute_service, notes_service
from backend.services.gate_flags import under_rejects
from backend.services.reflag_service import (
    FLAG_RULES,
    RULE_BY_FINDING,
    format_recorded_threshold,
    rule_aggregate_columns,
)
from backend.services.dataset_service import (
    DEFAULT_CAPTION_TOKEN_LIMIT,
    _image_validator,
    _stats_cache_get,
    _stats_cache_put,
    _stats_scan,
    caption_token_limit,
    get_dataset_stats,
    get_style_distribution,
)
from backend.services.similar_captions_service import is_tag_like
from backend.services.threshold_service import DEFAULTS as THRESHOLD_DEFAULTS, get_thresholds
from backend.utils import caption_match_clause

logger = logging.getLogger(__name__)

# --- Thresholds with no setting of their own -----------------------------------
# The long-captions limit is the dataset's `caption_token_limit`, or CLIP's 77 when it
# sets none: `dataset_service.caption_token_limit` and `DEFAULT_CAPTION_TOKEN_LIMIT`.
# Shown on the long-captions finding while the dataset sets no limit: the analyst reads
# it too (`hint` is safe under Numbers), so it can suggest the limit, not shorter captions.
LONG_CAPTIONS_HINT = (
    "If your model reads more than 77 tokens (T5-based ones such as Flux read 512), "
    "set the dataset's caption token limit instead."
)
# A caption under this many tokens says too little to train on.
SHORT_CAPTION_TOKENS = 5
# The short side checked when the dataset sets no `target_resolution`.
DEFAULT_TARGET_SHORT_SIDE = 1024
# Fewer images than this is flagged as a small dataset.
SMALL_DATASET = 20
# A tag in at least this share of tag-style captions is "in nearly every caption".
TAG_EVERYWHERE_FRACTION = 0.9
# Tags-used-once only counts once there are this many distinct tags to compare.
TAGS_ONCE_MIN_DISTINCT = 20
# Tag-style and prose captions are "mixed" when the smaller kind is at least this share.
MIXED_CAPTIONS_FRACTION = 0.1
# An aspect-ratio bucket under this share of the images is a straggler bucket ...
AR_SPARSE_BUCKET_FRACTION = 0.05
# ... and the finding fires when at least this many images sit in straggler buckets.
AR_SPARSE_MIN_IMAGES = 3
# Style outliers: below Q1 - k * IQR of the dataset's style scores (Tukey's fence).
STYLE_OUTLIER_IQR_K = 1.5
# The most-used tags the caption pass keeps, for the analyst's Tags category.
TOP_TAGS = 30
# The ranked tags the cached caption pass keeps for the analyst's `tag_stats` tool
# (M12 phase 3), counted as `top` is, so the tool and the context never disagree.
TAG_STATS_MAX = 500

# Quality flags: stats key -> (finding id, severity, title, flag key, setting name).
_FLAG_FINDINGS: tuple[tuple[str, str, str, str, str, str | None], ...] = (
    ("blurry", "blurry", "warn", "Blurry images", "is_blurry", "blur_threshold"),
    ("noisy", "noisy", "info", "Noisy images", "is_noisy", "noise_threshold"),
    ("uniform", "uniform", "info", "Flat, near-uniform images", "is_uniform", "uniformity_threshold"),
    ("watermarked", "watermarked", "warn", "Images with a watermark", "has_watermark", "watermark_threshold"),
    ("nsfw", "nsfw", "info", "Images flagged NSFW", "is_nsfw", "nsfw_threshold"),
    ("ai_artifacts", "ai_artifacts", "warn", "Images with AI artifacts", "has_ai_artifacts", None),
)

# The flag each flag finding reads, by finding id: the analyst's `move_to_rejects` takes
# these findings (`analyst_actions/file_actions.py`).
FLAG_FINDING_KEYS: dict[str, str] = {fid: flag_key for _k, fid, _s, _t, flag_key, _set in _FLAG_FINDINGS}

_SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}

_CACHE_SLOT = "health"
_CAPTIONS_SLOT = "health_captions"


# The pages a finding's fix button opens, each with the name the sidebar shows. The
# analyst's system prompt lists these names, so the model points at real pages rather
# than inventing one ("Image Review", in the phase 2 trials). `_fix` refuses any other
# page, so a new finding cannot name a page the prompt leaves out.
FIX_PAGES: dict[str, str] = {
    "datasets": "Datasets",
    "captioning": "Captioning",
    "gallery": "Gallery",
    "stats": "Stats",
    "quality": "Score images",
    "consolidate": "Consolidate Tags",
}


def _fix(page: str, label: str) -> FindingFix:
    if page not in FIX_PAGES:
        raise ValueError(f"fix page {page!r} is not in FIX_PAGES")
    return FindingFix(page=page, label=label)


def _fingerprint(count: int) -> dict:
    """Coarse state stored with a dismissal: the count, and its power-of-two bucket."""
    return {"count": count, "bucket": count.bit_length()}


# --- Statements --------------------------------------------------------------


def _health_counts_stmt(
    dataset_id: str,
    subfolder: str | None,
    target_short_side: int,
    style_fence: float | None,
    dataset_license: str | None = None,
    token_limit: int = DEFAULT_CAPTION_TOKEN_LIMIT,
    thresholds=None,
):
    """The counts the Stats payload lacks, in one pinned pass.

    `uncaptioned` and `unlicensed` are counted here although the Stats payload has
    near relatives, because each finding's count must equal what its filter selects:
    the Stats captioned count strips whitespace where the `captioned=false` filter
    does not, and the Stats licence breakdown folds everything past its 20th licence
    into one bucket, which can hide the unlicensed one."""
    short_side = func.min(Image.width, Image.height)
    dup_root = case(
        (func.json_extract(Image.quality_flags, "$.is_duplicate") == 1,
         func.json_extract(Image.quality_flags, "$.duplicate_of")),
        else_=None,
    )
    tokens = func.coalesce(Image.caption_token_count, 0)
    # The same expression `license_missing` filters on (services/image_filters.py).
    effective_license = func.coalesce(func.nullif(Image.license, ""), dataset_license or "", "")
    cols = [
        func.coalesce(func.sum(case((Image.caption_text == "", 1), else_=0)), 0).label("uncaptioned"),
        func.coalesce(func.sum(case((effective_license == "", 1), else_=0)), 0).label("unlicensed"),
        func.coalesce(func.sum(case((short_side < target_short_side, 1), else_=0)), 0).label("below_target"),
        func.min(short_side).label("min_short_side"),
        func.coalesce(func.sum(case((Image.scores_stale == True, 1), else_=0)), 0).label("stale"),  # noqa: E712
        func.count(func.distinct(dup_root)).label("dup_groups"),
        func.coalesce(
            func.sum(case(((tokens >= 1) & (tokens < SHORT_CAPTION_TOKENS), 1), else_=0)), 0
        ).label("short_captions"),
        func.coalesce(func.sum(case((tokens >= token_limit, 1), else_=0)), 0).label("long_captions"),
        func.coalesce(func.sum(case((Image.aesthetic_score.is_(None), 1), else_=0)), 0).label("no_aesthetic"),
        func.coalesce(func.sum(case((Image.blur_score.is_(None), 1), else_=0)), 0).label("no_technical"),
    ]
    # The flag findings leave out images filed under `rejects/` (the user's ruling 9 of
    # 2026-12-06): a finding drops once its images are filed away, so the analyst stops
    # offering the same move. The same test `quality_flag` + `in_rejects=false` filter on.
    outside = ~under_rejects()
    for _k, fid, _s, _t, flag_key, _set in _FLAG_FINDINGS:
        # The five score-derived flag findings reuse `rf_<check>_before_outside` below
        # instead of parsing the same `quality_flags` key twice per row.
        if fid in RULE_BY_FINDING:
            continue
        flagged = Image.quality_flags[flag_key].as_boolean() == True  # noqa: E712
        cols.append(func.coalesce(func.sum(case((flagged & outside, 1), else_=0)), 0).label(f"flag_{fid}"))
    neg_flagged = Image.quality_flags["has_negations"].as_boolean() == True  # noqa: E712
    cols.append(func.coalesce(func.sum(case((neg_flagged & outside, 1), else_=0)), 0).label("caption_negations"))
    # Out-of-date quality flag checks (Decision 25 Step 15), folded into this same
    # single pinned scan so Health stays at HEALTH_ENDPOINT_SCANS with zero extra I/O.
    t_obj = thresholds if thresholds is not None else SimpleNamespace(**THRESHOLD_DEFAULTS)
    for rule in FLAG_RULES:
        cols.extend(rule_aggregate_columns(
            rule, float(getattr(t_obj, rule.setting_key)), outside, prefix="rf_", include_eligible=False,
        ))
    # The caption check's counts (M12 5b): any verdict at all, a current "no", and the
    # captioned images that still need a check (no verdict, or a stale one).
    cols.append(func.coalesce(
        func.sum(case((Image.caption_match_verdict.is_not(None), 1), else_=0)), 0
    ).label("caption_checked"))
    cols.append(func.coalesce(
        func.sum(case((caption_match_clause("no"), 1), else_=0)), 0
    ).label("caption_mismatch"))
    cols.append(func.coalesce(
        func.sum(case((caption_match_clause("needs_check"), 1), else_=0)), 0
    ).label("captions_unchecked"))
    if style_fence is not None:
        cols.append(func.coalesce(
            func.sum(case((Image.style_similarity_score < style_fence, 1), else_=0)), 0
        ).label("style_outliers"))
    return _stats_scan(select(*cols), dataset_id, subfolder)


def _health_captions_stmt(dataset_id: str, subfolder: str | None):
    """Every non-empty caption, for the tag and caption-style counts."""
    return _stats_scan(select(Image.caption_text), dataset_id, subfolder).where(Image.caption_text != "")


# --- The caption pass ----------------------------------------------------------


def _aggregate_captions(captions: list[str]) -> dict:
    """Tag frequencies over tag-style captions, plus the tag/prose split. Pure Python,
    run in an executor."""
    tag_like = 0
    prose = 0
    freq: Counter[str] = Counter()
    for text in captions:
        if not text.strip():
            continue
        if is_tag_like(text):
            tag_like += 1
            # Once per image, as `caption_service.get_tag_stats` counts.
            freq.update({t for t in (p.strip() for p in text.split(",")) if t})
        else:
            prose += 1
    singletons = sorted(t for t, n in freq.items() if n == 1)
    # Ties broken by the tag itself: a set's iteration order varies with the hash
    # seed, so `most_common` alone would name a different tag after a restart.
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))
    everywhere = [
        {"tag": t, "count": n}
        for t, n in ranked[:20]
        if tag_like and n >= TAG_EVERYWHERE_FRACTION * tag_like
    ]
    return {
        "tag_like": tag_like,
        "prose": prose,
        "distinct_tags": len(freq),
        "singleton_tags": len(singletons),
        "singleton_examples": singletons[:10],
        "everywhere": everywhere,
        # The analyst's Tags category (backend/services/analyst_context/dataset_sections.py).
        "top": [{"tag": t, "count": n} for t, n in ranked[:TOP_TAGS]],
        # The analyst's `tag_stats` tool (backend/services/analyst_tools/stats.py).
        "ranked": [{"tag": t, "count": n} for t, n in ranked[:TAG_STATS_MAX]],
    }


async def caption_summary(db: AsyncSession, dataset_id: str) -> dict:
    """The cached caption pass for the whole dataset: tag counts over tag-style captions
    and the tag/prose split. The analyst's Tags category reads it."""
    return await _caption_stats(db, dataset_id, await _image_validator(db, dataset_id, None))


async def _caption_stats(db: AsyncSession, dataset_id: str, image_validator: tuple) -> dict:
    key = (dataset_id, None, _CAPTIONS_SLOT)
    cached = _stats_cache_get(key, image_validator)
    if cached is not None:
        return cached
    captions = [r[0] for r in (await db.execute(_health_captions_stmt(dataset_id, None))).all()]
    payload = await asyncio.get_running_loop().run_in_executor(None, _aggregate_captions, captions)
    _stats_cache_put(key, image_validator, payload)
    return payload


# --- Building the findings -----------------------------------------------------


def _style_fence(dist: dict) -> float | None:
    q = dist.get("quantiles") or []
    step = dist.get("quantile_step") or 5
    if len(q) < 3 or not dist.get("scored"):
        return None
    q1 = q[25 // step]
    q3 = q[75 // step]
    return q1 - STYLE_OUTLIER_IQR_K * (q3 - q1)


def _outdated_flags_from_counts(counts, thresholds) -> list[OutdatedFlagOut]:
    """Build per-check out-of-date flag entries from `_health_counts_stmt`'s `rf_*` columns."""
    out: list[OutdatedFlagOut] = []
    for rule in FLAG_RULES:
        p = f"rf_{rule.check}_"
        outdated = int(getattr(counts, f"{p}outdated", 0) or 0)
        if not outdated:
            continue
        rec_min = getattr(counts, f"{p}rec_min", None)
        rec_max = getattr(counts, f"{p}rec_max", None)
        out.append(OutdatedFlagOut(
            check=rule.check,
            finding_id=rule.finding_id,
            label=rule.label,
            setting_key=rule.setting_key,
            current_threshold=float(getattr(thresholds, rule.setting_key)),
            recorded_min=float(rec_min) if rec_min is not None else None,
            recorded_max=float(rec_max) if rec_max is not None else None,
            has_legacy=bool(getattr(counts, f"{p}legacy", 0)),
            outdated_count=outdated,
            before_count=int(getattr(counts, f"{p}before", 0) or 0),
            after_count=int(getattr(counts, f"{p}after", 0) or 0),
            changed_count=int(getattr(counts, f"{p}changed", 0) or 0),
            before_outside_rejects=int(getattr(counts, f"{p}before_outside", 0) or 0),
            after_outside_rejects=int(getattr(counts, f"{p}after_outside", 0) or 0),
            skipped_stale_count=int(getattr(counts, f"{p}stale", 0) or 0),
        ))
    return out


def _build_findings(
    ds: Dataset,
    stats: dict,
    counts,
    captions: dict,
    thresholds,
    target_short_side: int,
    style_fence: float | None,
    outdated_by_finding: dict[str, OutdatedFlagOut] | None = None,
    stale_attrs: tuple[int, int, int] = (0, 0, 0),
) -> list[Finding]:
    total = int(stats.get("image_count") or 0)
    out: list[Finding] = []

    def add(**kw) -> None:
        kw.setdefault("total", total)
        kw["fingerprint"] = _fingerprint(kw["count"])
        out.append(Finding(**kw))

    if not ds.goal.strip():
        add(
            id="no_goal", severity="info", title="No goal set",
            unit="images", count=0, total=0,
            numbers={"hint": "The analyst gives better advice when it knows what the dataset is for."},
            fix=_fix("datasets", "Set a goal"),
        )

    if total == 0:
        return out

    if total < SMALL_DATASET:
        add(id="small_dataset", severity="info", title="Small dataset",
            count=total, numbers={"min_images": SMALL_DATASET})

    # Captions
    if counts.uncaptioned:
        add(id="uncaptioned", severity="warn", title="Images with no caption",
            count=int(counts.uncaptioned),
            filter_spec=FilterSpec(captioned=False),
            fix=_fix("captioning", "Caption them"))
    if counts.short_captions:
        add(id="short_captions", severity="info", title="Very short captions",
            count=int(counts.short_captions),
            numbers={"under_tokens": SHORT_CAPTION_TOKENS},
            filter_spec=FilterSpec(caption_tokens_min=1, caption_tokens_max=SHORT_CAPTION_TOKENS),
            fix=_fix("captioning", "Re-caption them"))
    # Counted in `_health_counts_stmt` against the dataset's own limit, so the count is
    # what `caption_tokens_min` selects.
    if counts.long_captions:
        limit = caption_token_limit(ds)
        own = bool(ds.caption_token_limit)
        add(id="long_captions", severity="warn",
            title=(f"Captions over {limit} tokens (this dataset's limit)" if own
                   else f"Captions over {limit} tokens (CLIP truncates)"),
            count=int(counts.long_captions),
            numbers={"token_limit": limit, "limit_from": "dataset" if own else "default"} | (
                {} if own else {"hint": LONG_CAPTIONS_HINT}),
            filter_spec=FilterSpec(caption_tokens_min=limit),
            fix=_fix("captioning", "Re-caption them shorter"))

    # The caption check: absent until the dataset has had a check, since there is no run
    # table to ask (it is derived from the rows' verdicts).
    if getattr(counts, "caption_checked", 0):
        if counts.caption_mismatch:
            add(id="caption_mismatch", severity="warn",
                title="Captions that may not match their images",
                count=int(counts.caption_mismatch),
                filter_spec=FilterSpec(caption_match="no"),
                fix=_fix("captioning", "Re-caption or edit them"))
        if counts.captions_unchecked:
            add(id="captions_unchecked", severity="info",
                title="Captions not checked against their images",
                count=int(counts.captions_unchecked),
                filter_spec=FilterSpec(caption_match="needs_check"),
                fix=_fix("captioning", "Check captions"))
    neg_count = int(getattr(counts, "caption_negations", 0) or 0)
    if neg_count:
        add(
            id="caption_negations",
            severity="warn",
            title="Captions with negative phrasing",
            count=neg_count,
            filter_spec=FilterSpec(quality_flag="has_negations", in_rejects=False),
            fix=_fix("captioning", "Re-caption or edit them"),
        )

    # Resolution and aspect ratio
    if counts.below_target:
        add(id="low_resolution", severity="warn",
            title=f"Images below the target resolution ({target_short_side}px short side)",
            count=int(counts.below_target),
            numbers={
                "target_short_side": target_short_side,
                "target_from": "dataset" if ds.target_resolution else "default",
                "smallest_short_side": counts.min_short_side,
            },
            filter_spec=FilterSpec(short_side_max=target_short_side),
            fix=_fix("gallery", "Review or upscale them"))
    ar = stats.get("aspect_ratio_fine") or {}
    sparse = {b: n for b, n in ar.items() if 0 < n < AR_SPARSE_BUCKET_FRACTION * total}
    sparse_images = sum(sparse.values())
    if len(ar) > 1 and sparse_images >= AR_SPARSE_MIN_IMAGES:
        add(id="aspect_ratio_spread", severity="info",
            title="Images in rarely used aspect-ratio buckets",
            count=sparse_images,
            numbers={"sparse_buckets": sparse, "bucket_share_under": AR_SPARSE_BUCKET_FRACTION,
                     "buckets_used": len(ar)},
            fix=_fix("stats", "See the aspect ratios"))

    # Quality flags, from the stored flags, which the thresholds below produced. Counted
    # here rather than read from the Stats payload, which counts `rejects/` too.
    flags = stats.get("quality_flag_counts") or {}
    outdated_map = outdated_by_finding or {}
    for _stats_key, fid, severity, title, flag_key, setting in _FLAG_FINDINGS:
        rule = RULE_BY_FINDING.get(fid)
        raw = getattr(counts, f"flag_{fid}", None)
        if raw is None and rule is not None:
            raw = getattr(counts, f"rf_{rule.check}_before_outside", 0)
        n = int(raw or 0)
        if n:
            numbers: dict = {setting: getattr(thresholds, setting)} if setting else {}
            od = outdated_map.get(fid)
            if od is not None:
                numbers["flagged_at_threshold"] = format_recorded_threshold(
                    od.recorded_min, od.recorded_max, od.has_legacy,
                )
                numbers["outdated_images"] = od.outdated_count
                numbers["would_be_count"] = od.after_outside_rejects
            add(id=fid, severity=severity, title=title, count=n, numbers=numbers,
                filter_spec=FilterSpec(quality_flag=flag_key, in_rejects=False),
                fix=_fix("quality", "Review on Score images"))
    if counts.dup_groups:
        add(id="duplicates", severity="warn", title="Duplicate groups",
            unit="groups", count=int(counts.dup_groups), total=total,
            numbers={"duplicate_copies": int(flags.get("duplicate") or 0),
                     "duplicate_threshold": thresholds.duplicate_threshold},
            filter_spec=FilterSpec(quality_flag="is_duplicate"),
            fix=_fix("quality", "Open the duplicate resolver"))

    # Scores
    if counts.no_aesthetic:
        add(id="unscored_aesthetic", severity="info", title="Images with no aesthetic score",
            count=int(counts.no_aesthetic),
            filter_spec=FilterSpec(score_field="aesthetic_score", score_is_null=True),
            fix=_fix("quality", "Score them"))
    if counts.no_technical:
        add(id="unscored_technical", severity="info", title="Images with no technical scores",
            count=int(counts.no_technical),
            filter_spec=FilterSpec(score_field="blur_score", score_is_null=True),
            fix=_fix("quality", "Score them"))
    if counts.stale:
        add(id="stale_scores", severity="warn", title="Stale scores",
            count=int(counts.stale),
            filter_spec=FilterSpec(scores_stale=True),
            fix=_fix("quality", "Re-score them"))
    if style_fence is not None and getattr(counts, "style_outliers", 0):
        add(id="style_outliers", severity="info", title="Style outliers",
            count=int(counts.style_outliers),
            numbers={"below_score": round(style_fence, 4), "iqr_k": STYLE_OUTLIER_IQR_K},
            filter_spec=FilterSpec(score_field="style_similarity_score", max_score_lt=style_fence),
            fix=_fix("quality", "Review on Score images"))

    # License
    no_license = int(counts.unlicensed)
    if no_license:
        add(id="no_license", severity="info", title="Images with no license recorded",
            count=no_license,
            filter_spec=FilterSpec(license_missing=True),
            # The dataset's default is the one-step fix: the count reads the
            # inherited default. Per-image licenses are set from the gallery.
            fix=_fix("datasets", "Set a default license"))

    # Tags and caption style
    tag_like = captions["tag_like"]
    for entry in captions["everywhere"][:1]:
        add(id="tag_everywhere", severity="info", title="A tag in nearly every caption",
            count=entry["count"], total=tag_like,
            numbers={"tags": captions["everywhere"], "fraction": TAG_EVERYWHERE_FRACTION,
                     "hint": "Expected for a trigger word; dismiss it with that reason."},
            # No filter: `search` is a substring ILIKE over captions and filenames
            # (with `_` a wildcard), so it would select more than the tag counts.
            fix=_fix("consolidate", "Review tags"))
    if captions["distinct_tags"] >= TAGS_ONCE_MIN_DISTINCT and captions["singleton_tags"]:
        add(id="tags_once", severity="info", title="Tags used only once",
            unit="tags", count=captions["singleton_tags"], total=captions["distinct_tags"],
            numbers={"examples": captions["singleton_examples"]},
            fix=_fix("consolidate", "Consolidate tags"))
    styled = tag_like + captions["prose"]
    minority = min(tag_like, captions["prose"])
    if styled and minority >= MIXED_CAPTIONS_FRACTION * styled:
        add(id="mixed_caption_styles", severity="info", title="Tag-style and prose captions mixed",
            count=minority, total=styled,
            numbers={"tag_style": tag_like, "prose": captions["prose"]},
            fix=_fix("captioning", "Re-caption in one style"))

    stale_attr_total, stale_attr_pixel, stale_attr_rubric = stale_attrs
    if stale_attr_total:
        add(
            id="stale_attributes",
            severity="warn",
            title="Stale attributes",
            count=stale_attr_total,
            numbers={
                "pixel_edited": stale_attr_pixel,
                "rubric_changed": stale_attr_rubric,
            },
            filter_spec=FilterSpec(attr_stale=True),
        )

    out.sort(key=lambda f: (_SEVERITY_ORDER[f.severity], f.id))
    return out


# --- The report ----------------------------------------------------------------


async def _baseline(db: AsyncSession, ds: Dataset) -> tuple[DatasetVersion | None, str | None]:
    if not ds.current_branch_id:
        return None, None
    head_id = await db.scalar(select(DatasetBranch.head_version_id).where(DatasetBranch.id == ds.current_branch_id))
    if not head_id:
        return None, None
    return await db.get(DatasetVersion, head_id), head_id


def _summary(findings: list[Finding]) -> HealthSummary:
    s = HealthSummary()
    for f in findings:
        setattr(s, f.severity, getattr(s, f.severity) + 1)
    return s


async def compute_findings_and_outdated(
    db: AsyncSession, ds: Dataset,
) -> tuple[list[Finding], list[OutdatedFlagOut]]:
    """Every finding (dismissed or not) plus out-of-date quality flag summaries, uncached."""
    stats = await get_dataset_stats(db, ds.id)
    thresholds = await get_thresholds(db)
    target = ds.target_resolution or DEFAULT_TARGET_SHORT_SIDE
    style_fence = None
    if await db.scalar(select(StyleSimilarityRun.id).where(StyleSimilarityRun.dataset_id == ds.id)):
        style_fence = _style_fence(await get_style_distribution(db, ds.id))
    counts = (await db.execute(
        _health_counts_stmt(
            ds.id, None, target, style_fence, ds.license, caption_token_limit(ds), thresholds=thresholds,
        )
    )).one()
    image_validator = await _image_validator(db, ds.id, None)
    captions = await _caption_stats(db, ds.id, image_validator)
    outdated_flags = _outdated_flags_from_counts(counts, thresholds) if stats.get("image_count") else []
    outdated_by_finding = {o.finding_id: o for o in outdated_flags}
    stale_attrs = await attribute_service.stale_attribute_breakdown(db, ds.id) if stats.get("image_count") else (0, 0, 0)
    findings = _build_findings(
        ds, stats, counts, captions, thresholds, target, style_fence,
        outdated_by_finding=outdated_by_finding,
        stale_attrs=stale_attrs,
    )
    return findings, outdated_flags


async def compute_findings(db: AsyncSession, ds: Dataset) -> list[Finding]:
    """Every finding, dismissed or not, uncached. The building block of the report and
    of a snapshot's summary."""
    findings, _outdated = await compute_findings_and_outdated(db, ds)
    return findings


async def _validator(db: AsyncSession, ds: Dataset, head_id: str | None) -> tuple:
    thresholds = await get_thresholds(db)
    style_updated = await db.scalar(
        select(StyleSimilarityRun.updated_at).where(StyleSimilarityRun.dataset_id == ds.id)
    )
    return (
        *await _image_validator(db, ds.id, None),
        ds.updated_at,
        tuple(getattr(thresholds, k) for k in (
            "blur_threshold", "noise_threshold", "uniformity_threshold",
            "duplicate_threshold", "watermark_threshold", "nsfw_threshold",
        )),
        *await notes_service.dismissal_validator(db, ds.id),
        *await attribute_service.attribute_validator(db, ds.id),
        style_updated,
        head_id,
    )


async def get_health(db: AsyncSession, dataset_id: str, *, write_back: bool = True) -> HealthReport | None:
    """The report for one dataset, or None when it does not exist.

    `write_back` stores the severity counts on `Dataset.health_summary` for the card
    badge. It commits, so a caller inside a larger transaction passes False.
    """
    ds = await db.get(Dataset, dataset_id)
    if ds is None:
        return None
    version, head_id = await _baseline(db, ds)
    key = (dataset_id, None, _CACHE_SLOT)
    validator = await _validator(db, ds, head_id)
    cached = _stats_cache_get(key, validator)
    if cached is not None:
        report = cached["report"]
    else:
        report = await _build_report(db, ds, version)
        _stats_cache_put(key, validator, {"report": report})
    if write_back:
        try:
            await _write_summary(db, ds, report)
        except Exception:  # noqa: BLE001 — the badge is a nicety; the report is built
            # A write lock held elsewhere (a manual snapshot job holds one for the
            # whole file copy) would otherwise turn a finished report into a 500.
            await db.rollback()
            logger.warning("Could not store the health summary for dataset %s", dataset_id, exc_info=True)
    return report


async def _build_report(db: AsyncSession, ds: Dataset, version: DatasetVersion | None) -> HealthReport:
    findings, outdated_flags = await compute_findings_and_outdated(db, ds)
    dismissals = await notes_service.live_dismissals(db, ds.id)

    baseline = None
    was: dict[str, int] = {}
    base_items: list[dict] = []
    if version is not None:
        baseline = Baseline(
            version_id=version.id, version_name=version.name, created_at=version.created_at,
            missing=version.findings_summary is None,
        )
        base_items = list(version.findings_summary or [])
        was = {i["id"]: int(i["count"]) for i in base_items}

    active: list[Finding] = []
    dismissed: list[Finding] = []
    for f in findings:
        if baseline is not None and not baseline.missing:
            f.was = was.get(f.id, 0)
        d = dismissals.get(f.id)
        if d is None:
            active.append(f)
            continue
        then = (d.fingerprint or {}).get("count")
        f.dismissal = DismissalOut(
            note_id=d.id, reason=d.text, permanent=d.permanent,
            dismissed_at=d.created_at, count_then=then,
        )
        if not d.permanent and then is not None and f.count > 2 * then:
            f.resurfaced = True
            active.append(f)
        else:
            dismissed.append(f)

    current_ids = {f.id for f in findings}
    resolved = [
        ResolvedFinding(id=i["id"], severity=i["severity"], was=int(i["count"]))
        for i in base_items if i["id"] not in current_ids and int(i["count"])
    ]
    return HealthReport(
        dataset_id=ds.id,
        findings=active,
        dismissed=dismissed,
        resolved=resolved,
        outdated_flags=outdated_flags,
        summary=_summary(active),
        baseline=baseline,
        computed_at=utcnow(),
    )


async def _write_summary(db: AsyncSession, ds: Dataset, report: HealthReport) -> None:
    """Store the severity counts for the card badge, without bumping `updated_at`.

    `updated_at` is part of the Stats and health cache validators, so bumping it here
    would evict both on every read. A Core UPDATE still applies the column's
    `onupdate`, hence the explicit `updated_at=Dataset.updated_at`.
    """
    counts = report.summary.model_dump()
    current = ds.health_summary or {}
    if {k: current.get(k) for k in counts} == counts:
        return
    summary = {**counts, "computed_at": report.computed_at.isoformat() + "Z"}
    await db.execute(
        update(Dataset)
        .where(Dataset.id == ds.id)
        .values(health_summary=summary, updated_at=Dataset.updated_at)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    # Read the row back rather than set the attribute: a set marks `ds` dirty, and a
    # later flush would write it again through the ORM, which bumps `updated_at`.
    await db.refresh(ds, ["health_summary", "updated_at"])


async def summary_for_snapshot(db: AsyncSession, dataset_id: str) -> list[dict] | None:
    """`[{id, count, severity}]` for a snapshot row, every finding included (dismissed
    ones too: the delta is about the dataset's state). Served from the report cache
    when it is warm. Never commits."""
    report = await get_health(db, dataset_id, write_back=False)
    if report is None:
        return None
    findings = sorted((*report.findings, *report.dismissed), key=lambda f: f.id)
    return [{"id": f.id, "count": f.count, "severity": f.severity} for f in findings]


async def find(db: AsyncSession, dataset_id: str, finding_id: str) -> Finding | None:
    """One current finding by id, dismissed or not."""
    report = await get_health(db, dataset_id, write_back=False)
    if report is None:
        return None
    for f in (*report.findings, *report.dismissed):
        if f.id == finding_id:
            return f
    return None

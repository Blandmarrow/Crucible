"""Dataset-level context sections (findings, counts, identity, notes, tags,
and stratified caption/filename samples) for `backend/services/analyst_context/`."""
import random

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.licenses import LICENSE_IDS, license_label
from backend.models import ChatMessage, Dataset, Image, StyleSimilarityRun
from backend.models.notes import AppNoteItem, DatasetNoteItem
from backend.models.versioning import DatasetBranch, DatasetVersion
from backend.schemas.health import Finding, HealthReport
from backend.services import health_service, notes_service
from backend.services.analyst_context.contracts import (
    CAPTION_MAX_CHARS,
    CAPTION_SAMPLE_SIZE,
    TOP_TAGS_SENT,
    _SAFE_DICT_NUMBERS,
    _SAFE_TEXT_NUMBERS,
    _SAMPLE_SLOT,
    _Section,
    _clean,
    _fmt,
    _n_word,
    base_name,
)
from backend.services.dataset_service import (
    _image_validator,
    _stats_cache_get,
    _stats_cache_put,
    _stats_scan,
    caption_token_limit,
)
from backend.services.threshold_service import format_threshold_value


def _numbers_text(numbers: dict) -> str:
    parts: list[str] = []
    for key, value in numbers.items():
        if isinstance(value, bool) or isinstance(value, (int, float)):
            parts.append(f"{key}={_fmt(value)}")
        elif key in _SAFE_TEXT_NUMBERS and isinstance(value, str):
            parts.append(f"{key}: {value}")
        elif key in _SAFE_DICT_NUMBERS and isinstance(value, dict):
            inner = ", ".join(f"{k} {_fmt(v)}" for k, v in value.items() if isinstance(v, (int, float)))
            parts.append(f"{key}: {inner}")
    return "; ".join(parts)


def finding_line(f: Finding) -> str:
    """A finding as one line of `numbers` text: Crucible's own words only. Tag names in
    its `numbers` are dropped (`_numbers_text`); they belong to the Tags category."""
    line = f"- [[finding:{f.id}]] ({f.severity}) {f.title}"
    if f.count or f.total:
        line += f": {f.count} of {f.total} {f.unit}"
    if f.resurfaced:
        line += " (dismissed before, and now more than twice as many)"
    extra = _numbers_text(f.numbers)
    line = f"{line}. {extra}" if extra else f"{line}."
    # The page name and button text are Crucible's own words, never dataset text.
    if f.fix:
        page = health_service.FIX_PAGES.get(f.fix.page, f.fix.page)
        line += f' Fix: {page} ("{f.fix.label}").'
    return line


def _dist(label: str, dist: dict | None) -> str | None:
    if not dist:
        return None
    body = ", ".join(f"{k}: {_fmt(v)}" for k, v in dist.items() if v)
    return f"{label}: {body}" if body else None


# --- Sections ----------------------------------------------------------------------


def summary_of(report: HealthReport) -> list[dict]:
    """The findings as `[{id, count, severity}]`, dismissed ones included: what a reply
    and a snapshot store, and what a later delta compares."""
    findings = sorted((*report.findings, *report.dismissed), key=lambda f: f.id)
    return [{"id": f.id, "count": f.count, "severity": f.severity} for f in findings]


def summary_changes(before: list[dict], now: list[dict]) -> list[str]:
    """Each finding whose count differs between two summaries, as "id a → b". Finding ids
    are Crucible's own, so the result is `numbers` text."""
    a_counts = {i["id"]: int(i["count"]) for i in before}
    b_counts = {i["id"]: int(i["count"]) for i in now}
    changes: list[str] = []
    for fid in sorted(a_counts.keys() | b_counts.keys()):
        a, b = a_counts.get(fid), b_counts.get(fid)
        if a == b:
            continue
        if b is None:
            changes.append(f"{fid} {a} → 0 (resolved)")
        elif a is None:
            changes.append(f"{fid} new: {b}")
        else:
            changes.append(f"{fid} {a} → {b}")
    return changes


def _delta_text(prev: ChatMessage | None, summary: list[dict], image_count: int) -> str | None:
    """What changed since the previous reply's context, or None when nothing did."""
    if prev is None or prev.findings_summary is None:
        return None
    changes: list[str] = []
    if prev.image_count is not None and prev.image_count != image_count:
        changes.append(f"images {prev.image_count} → {image_count}")
    changes += summary_changes(prev.findings_summary, summary)
    if not changes:
        return None
    return "## Since your last reply\n" + "; ".join(changes) + "."


def _field_values(ds: Dataset, privacy: dict[str, bool]) -> dict[str, str]:
    """The fields a `set` proposal may change, as this context shows them: the goal with
    `identity`, the target resolution, caption token limit and default licence with `numbers`. Recorded in the
    manifest, never sent: a custom licence's text is kept here for the comparison only."""
    out: dict[str, str] = {}
    if privacy["identity"]:
        out["goal"] = ds.goal or ""
    if privacy["numbers"]:
        out["target_resolution"] = str(ds.target_resolution) if ds.target_resolution else ""
        out["caption_token_limit"] = str(ds.caption_token_limit) if ds.caption_token_limit else ""
        out["license"] = ds.license or ""
    return out


def _default_license(value: str | None) -> str:
    """The dataset's default licence as the numbers section states it. A vocabulary id
    and its label are Crucible's own words; a custom licence is text the user typed, so
    only its presence is stated."""
    if not value:
        return "not set (images without their own licence have none)"
    if value in LICENSE_IDS:
        return f"{value} ({license_label(value)})"
    return "a custom licence (its text is not shared)"


def _thresholds_line(thresholds) -> str:
    """Active quality flag thresholds, rendered as one compact `numbers` line."""
    return (
        f"Quality thresholds: blur < {format_threshold_value(thresholds.blur_threshold)}, "
        f"noise > {format_threshold_value(thresholds.noise_threshold)}, "
        f"uniformity < {format_threshold_value(thresholds.uniformity_threshold)}, "
        f"duplicate < {format_threshold_value(thresholds.duplicate_threshold)} bits, "
        f"watermark >= {format_threshold_value(thresholds.watermark_threshold)}, "
        f"nsfw >= {format_threshold_value(thresholds.nsfw_threshold)}."
    )


def _style_run_label(run: StyleSimilarityRun | None) -> str | None:
    if run is None:
        return None
    label = run.embedding_type or "clip"
    if run.dino_layer is not None:
        label += f" L{run.dino_layer}"
    return label


async def _versioning_summary(db: AsyncSession, ds: Dataset, mode: str) -> tuple[str, str | None]:
    """`(numbers_line, active_branch_name)` for the base context.
    The branch count, snapshot count and latest date go under `numbers` in `## Counts`;
    the active branch name is user-typed and goes under `identity` in `## The dataset`."""
    branch_count = int(await db.scalar(
        select(func.count(DatasetBranch.id)).where(DatasetBranch.dataset_id == ds.id)) or 0)
    snap_count, latest = (await db.execute(
        select(func.count(DatasetVersion.id), func.max(DatasetVersion.created_at))
        .where(DatasetVersion.dataset_id == ds.id)
    )).one()
    snap_count = int(snap_count or 0)

    active_branch_name: str | None = None
    if mode != "off" and ds.current_branch_id:
        branch = await db.get(DatasetBranch, ds.current_branch_id)
        if branch is not None and branch.dataset_id == ds.id:
            active_branch_name = branch.name

    if mode == "off":
        if snap_count > 0:
            line = (
                f"Versioning: off ({_n_word(branch_count, 'branch', 'branches')}, "
                f"{_n_word(snap_count, 'snapshot')}, latest {latest:%Y-%m-%d})."
            )
        else:
            line = "Versioning: off."
    elif snap_count > 0:
        line = (
            f"Versioning: on ({mode} mode; {_n_word(branch_count, 'branch', 'branches')}, "
            f"{_n_word(snap_count, 'snapshot')}, latest {latest:%Y-%m-%d})."
        )
    elif branch_count > 0:
        line = f"Versioning: on ({mode} mode; {_n_word(branch_count, 'branch', 'branches')}, no snapshots yet)."
    else:
        line = f"Versioning: on ({mode} mode; no snapshots yet)."
    return line, active_branch_name


def _numbers_section(
    ds: Dataset, report: HealthReport, stats: dict, extras: str | None = None,
    versioning_line: str | None = None,
    thresholds_line: str | None = None, style_run_label: str | None = None,
) -> _Section:
    lines: list[str] = []
    total = int(stats.get("image_count") or 0)
    lines.append("## Counts")
    # Steady settings before job-volatile counts (prompt-cache stability).
    target = ds.target_resolution or health_service.DEFAULT_TARGET_SHORT_SIDE
    lines.append(
        f"Target resolution: {target}px short side"
        + ("" if ds.target_resolution else " (the default; the dataset sets none)") + "."
    )
    token_limit = caption_token_limit(ds)
    lines.append(
        f"Caption token limit: {token_limit}"
        + ("" if ds.caption_token_limit else " (the default, CLIP's; the dataset sets none)") + "."
    )
    lines.append(f"Default licence: {_default_license(ds.license)}.")
    if thresholds_line:
        lines.append(thresholds_line)
    if versioning_line:
        lines.append(versioning_line)
    lines.append(f"Images: {total}, captioned {int(stats.get('captioned_count') or 0)}.")
    # Batch B3: what else there is to break down, as counts only (`analyst_breakdown`).
    if extras:
        lines.append(extras)
    if stats.get("avg_width") and stats.get("avg_height"):
        lines.append(f"Average size: {round(stats['avg_width'])}×{round(stats['avg_height'])}px.")
    for label, key in (
        ("Aspect ratios", "aspect_ratio_fine"),
        ("Megapixels", "megapixel_distribution"),
        ("Caption length in tokens", "caption_token_distribution"),
        ("Formats", "format_distribution"),
    ):
        line = _dist(label, stats.get(key))
        if line:
            lines.append(line)
    means = {k: round(v, 3) for k, v in (stats.get("score_means") or {}).items()}
    line = _dist("Mean scores", means)
    if line:
        lines.append(line)
    cov = stats.get("score_coverage") or {}
    cc = stats.get("caption_check_counts") or {}
    if total:
        style_note = f" ({style_run_label})" if style_run_label else ""
        lines.append(
            f"Coverage: aesthetic {int(cov.get('aesthetic') or 0)}/{total}, "
            f"technical {int(cov.get('technical') or 0)}/{total}, "
            f"watermark {int(cov.get('watermark') or 0)}/{total}, "
            f"nsfw {int(cov.get('nsfw') or 0)}/{total}, "
            f"style {int(cov.get('style') or 0)}/{total}{style_note}; "
            f"embeddings: CLIP {int(cov.get('embeddings') or 0)}/{total}, "
            f"DINO {int(cov.get('dino') or 0)}/{total}, "
            f"DINO layers {int(cov.get('dino_layers') or 0)}/{total}; "
            f"caption check: {int(cc.get('yes') or 0)} yes, {int(cc.get('no') or 0)} no, "
            f"{int(cc.get('stale') or 0)} stale, {int(cc.get('unchecked') or 0)} unchecked."
        )

    lines += ["", "## Findings"]
    if report.findings:
        lines += [finding_line(f) for f in report.findings]
    else:
        lines.append("No open findings.")
    if report.outdated_flags:
        from backend.services.reflag_service import format_recorded_threshold

        parts = []
        for od in report.outdated_flags:
            prev = format_recorded_threshold(od.recorded_min, od.recorded_max, od.has_legacy)
            parts.append(
                f"{od.label} (made at {_fmt(prev)}, now {_fmt(od.current_threshold)}: "
                f"{od.before_outside_rejects} -> {od.after_outside_rejects} flagged)"
            )
        lines.append("Out-of-date quality flags (made with an earlier threshold; can be re-flagged on Health without re-running models): " + "; ".join(parts) + ".")
    if report.dismissed:
        lines.append("Dismissed by the user (their reasons, when notes are shared, are under Notes):")
        lines += [f"- [[finding:{f.id}]] {f.title}: {f.count} {f.unit}" for f in report.dismissed]
    return _Section("numbers", "\n".join(lines), items=len(report.findings) + len(report.dismissed))


def _identity_section(ds: Dataset, active_branch: str | None = None) -> _Section:
    goal = _clean(ds.goal, 2000) or "not set"
    text = f"## The dataset\nName: {_clean(ds.name, 255)}\nGoal: {goal}"
    items = 2
    cleaned_branch = _clean(active_branch, 255) if active_branch else ""
    if cleaned_branch:
        text += f"\nActive branch: {cleaned_branch}"
        items = 3
    return _Section("identity", text, items=items)


async def _notes_section(db: AsyncSession, ds: Dataset) -> tuple[_Section, dict[str, list[str]]]:
    dataset_items = await notes_service.list_items(db, DatasetNoteItem, ds.id)
    app_items = await notes_service.list_items(db, AppNoteItem)
    numbers: dict[str, list[str]] = {}
    lines = ["## Notes", "Item numbers are per section; use them to refer to an item."]
    headings = (
        ("preference", "Preferences", dataset_items),
        ("decision", "Decisions", dataset_items),
        ("open_item", "Open items", dataset_items),
        ("about_me", "About the user (all datasets)", app_items),
    )
    count = 0
    for section, heading, items in headings:
        rows = [i for i in items if i.section == section]
        numbers[section] = [i.id for i in rows]
        lines.append(f"{heading}:")
        if not rows:
            lines.append("(none)")
        for n, item in enumerate(rows, 1):
            # Whole: a note's only limit is its scope's cap, a setting (notes.md § The
            # caps). A note cut here would let an `edit` proposal drop its hidden tail.
            text = _clean(item.text, notes_service.NOTES_CAP_MAX)
            if getattr(item, "decided_at", None):
                text = f"({item.decided_at:%Y-%m-%d}) {text}"
            if getattr(item, "finding_id", None):
                text += f" (dismisses [[finding:{item.finding_id}]])"
            lines.append(f"{n}. {text}")
            count += 1
    from backend.services import note_attachments_service

    attachments = await note_attachments_service.list_dataset_attachments(db, ds.id)
    if attachments:
        lines.append("Reference attachments:")
        for att in attachments:
            slug = _clean(att.effective_slug, 80)
            title = _clean(att.title, 200)
            meta: list[str] = []
            if att.filename:
                clean_fn = _clean(att.filename, 120)
                if clean_fn:
                    meta.append(clean_fn)
            meta.append(f"{att.char_count:,} chars")
            meta.append(att.scope)
            line = f"- [{slug}] {title} ({', '.join(meta)})"
            if att.summary:
                clean_summary = _clean(att.summary, 300)
                if clean_summary:
                    line += f" — {clean_summary}"
            lines.append(line)
        count += len(attachments)
    return _Section("notes", "\n".join(lines), items=count), numbers


async def _tags_section(db: AsyncSession, ds: Dataset) -> _Section | None:
    captions = await health_service.caption_summary(db, ds.id)
    top = captions.get("top") or []
    if not top:
        return None
    lines = [
        f"Most used tags, over {captions['tag_like']} tag-style captions "
        f"({captions['distinct_tags']} distinct tags):",
        ", ".join(f"{_clean(t['tag'], 80)} ({t['count']})" for t in top[:TOP_TAGS_SENT]),
    ]
    if captions.get("everywhere"):
        lines.append("In nearly every caption: " + ", ".join(_clean(t["tag"], 80) for t in captions["everywhere"]))
    if captions.get("singleton_examples"):
        lines.append(
            f"Used only once ({captions['singleton_tags']} tags), for example: "
            + ", ".join(_clean(t, 80) for t in captions["singleton_examples"])
        )
    return _Section("tags", "\n".join(lines), items=len(top[:TOP_TAGS_SENT]))


def _stratified_positions(n: int, k: int, seed: str) -> list[int]:
    """`k` row numbers (1-based) out of `n`, one from each of `k` equal strata, chosen
    by a generator seeded on `seed`, so the same inputs give the same picks."""
    rng = random.Random(seed)
    out = []
    for i in range(k):
        lo, hi = (i * n) // k, ((i + 1) * n) // k
        out.append(lo + rng.randrange(max(hi - lo, 1)) + 1)
    return out


async def _sample(db: AsyncSession, ds: Dataset, captioned_only: bool, stats: dict) -> list[tuple[str, str]]:
    """(base file name, caption) for up to `CAPTION_SAMPLE_SIZE` images, stratified by
    caption length. Cached on the image validator, like the Stats payloads.

    The window ranks ids alone, by the integer `caption_token_count`, so a big dataset
    sorts small tuples rather than every caption's text; the ~20 picked rows are read by
    id after. The row count comes from the cached Stats payload. Its captioned count
    ignores whitespace-only captions that the `!= ""` scope keeps, so it can only be
    smaller, and every position picked stays in range."""
    validator = await _image_validator(db, ds.id, None)
    key = (ds.id, None, f"{_SAMPLE_SLOT}:{int(captioned_only)}")
    cached = _stats_cache_get(key, validator)
    if cached is not None:
        return cached["rows"]

    n = int(stats.get("captioned_count" if captioned_only else "image_count") or 0)
    rows: list[tuple[str, str]] = []
    if n:
        picks = _stratified_positions(n, min(CAPTION_SAMPLE_SIZE, n), ds.id)
        tokens = func.coalesce(Image.caption_token_count, 0)
        stmt = _stats_scan(
            select(Image.id, func.row_number().over(order_by=(tokens, Image.id)).label("rn")), ds.id, None
        )
        if captioned_only:
            stmt = stmt.where(Image.caption_text != "")
        ranked = stmt.subquery()
        order = {
            row_id: rn for row_id, rn in (await db.execute(
                select(ranked.c.id, ranked.c.rn).where(ranked.c.rn.in_(picks))
            )).all()
        }
        found = (await db.execute(
            select(Image.id, Image.filename, Image.caption_text).where(Image.id.in_(list(order)))
        )).all()
        rows = [(base_name(f or ""), c or "") for _id, f, c in sorted(found, key=lambda r: order[r[0]])]
    _stats_cache_put(key, validator, {"rows": rows})
    return rows


def _sample_section(rows: list[tuple[str, str]], captions: bool, names: bool) -> list[_Section]:
    if not rows:
        return []
    if captions:
        what = "Sample captions"
        lines = []
        for n, (name, caption) in enumerate(rows, 1):
            text = _clean(caption, CAPTION_MAX_CHARS) or "(no caption)"
            lines.append(f"{n}. {_clean(name, 200)}: {text}" if names else f"{n}. {text}")
    else:
        what = "Sample file names"
        lines = [f"{n}. {_clean(name, 200)}" for n, (name, _c) in enumerate(rows, 1)]
    header = f"{what} ({len(rows)}, spread across caption lengths):"
    text = header + "\n" + "\n".join(lines)
    # Charged to captions when they are on; the names in it are then a small extra.
    sections = [_Section("captions" if captions else "file_names", text, items=len(rows))]
    if captions and names:
        sections.append(_Section("file_names", "", items=len(rows)))
    return sections

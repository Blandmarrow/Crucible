"""Filter privacy enforcement, resolution into FilterSpec/ImageFilterParams,
stratified paging, and finding-filter lookup for analyst tools."""
import difflib
import json
import random
import re

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import licenses
from backend.models import Dataset
from backend.schemas.health import FilterSpec
from backend.services import analyst_refs, health_service
from backend.services.analyst_context import ContextItem
from backend.services.analyst_tools.contracts import Outcome, _fail, finding_key
from backend.services.analyst_tools.filter_models import (
    ToolFilter,
    _has_custom_license,
    _normalize_license_entry,
    _validation_message,
)
from backend.utils import _subfolder_parts

_GROUP_NUM_RE = re.compile(r"^group\s+(\d+)$", re.IGNORECASE)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def _is_constant_content_group(name: str) -> bool:
    folded = name.strip().casefold()
    return folded == "other / unmatched" or bool(_GROUP_NUM_RE.fullmatch(folded))


def _group_privacy_category(kind: str, category: str | None, name: str | None) -> str:
    if kind == "other" or not name:
        return "numbers"
    if kind == "custom":
        return "identity"
    return "tags" if category == "Tags" else "captions"


def _filter_refusal(spec: ToolFilter | None, privacy: dict) -> str | None:
    """Why a filter the model sent may not run under this privacy, or None. A filter can
    find text one guess at a time from its match count, so it may only match on what the
    chat shares."""
    if spec is None:
        return None
    # `search` matches captions and file names both, so it needs both shared: a count of
    # matches would otherwise spell out either one. `count_images` needs only numbers.
    if spec.search is not None and not (privacy.get("file_names") and privacy.get("captions")):
        return ("search matches captions and file names, and this chat does not share both. "
                "Use the other filters.")
    # A subfolder is part of a file's path; label and class names are tags.
    if spec.subfolder is not None and not privacy.get("file_names"):
        return "subfolder needs file names, which this chat does not share. Use the other filters."
    if (spec.labels is not None or spec.detection_class is not None or spec.detection_label is not None) \
            and not privacy.get("tags"):
        return ("labels, detection_class and detection_label need tags, which this chat does not share. "
                "Use the other filters.")
    if spec.licenses is not None and not privacy.get("sources"):
        if any(_normalize_license_entry(x) not in licenses.LICENSE_IDS for x in spec.licenses):
            return "custom licenses need sources, which this chat does not share. Use vocabulary license ids or other filters."
    if spec.content_group is not None and not _is_constant_content_group(spec.content_group):
        if not (privacy.get("identity") or privacy.get("tags") or privacy.get("captions")):
            return ("Filtering by a content group name needs Identity (for custom groups) or Tags/Captions "
                    "(for auto groups). Use content_group_filter with a [[filter:N]] number from "
                    "breakdown(by='content'), 'Group N', or 'Other / Unmatched' instead.")
    if spec.attributes is not None and not privacy.get("identity"):
        return "attributes need identity, which this chat does not share. Use the other filters."
    return None


async def _stored_refusal(
    db: AsyncSession, dataset_id: str, stored: dict, privacy: dict,
) -> str | None:
    """Why a filter the chat numbered earlier may not run under this privacy, or None:
    `_filter_refusal`'s rules on the stored spec, whose labels are ids by now, plus the
    stored privacy categories of any fixed `image_set` (Decision 25 Step 6). The chat's
    privacy may have narrowed since `count_images` or `search_visual` numbered it, and
    re-running it would send a match count and images chosen by text the chat no longer
    shares (the F3 review)."""
    if stored.get("search") is not None and not (privacy.get("file_names") and privacy.get("captions")):
        return ("That filter searches captions and file names, and this chat no longer shares both. "
                "Count a filter without search, and use its number.")
    if (stored.get("subfolder") is not None or stored.get("source_video_id")) and not privacy.get("file_names"):
        return ("That filter picks a subfolder or source video, which needs file names, and this chat "
                "does not share them. Count a filter without them, and use its number.")
    if (stored.get("label_filter") is not None or stored.get("detection_label_exact") is not None
            or stored.get("detection_label") is not None) and not privacy.get("tags"):
        return ("That filter picks labels or a detection class, which need tags, and this chat does not "
                "share them. Count a filter without them, and use its number.")
    if _has_custom_license(stored.get("license_filter")) and not privacy.get("sources"):
        return ("That filter picks a custom license, which needs sources, and this chat does not share them. "
                "Count a filter without it, and use its number.")
    if stored.get("attr_filter") is not None and not privacy.get("identity"):
        return ("That filter picks dataset attributes, which need identity, and this chat does not share them. "
                "Count a filter without them, and use its number.")
    if stored.get("image_set"):
        from backend.services import image_set_service

        set_row = await image_set_service.get_set(db, dataset_id, str(stored["image_set"]))
        if set_row is not None:
            blocked = [c for c in (set_row.privacy_categories or []) if c and not privacy.get(c)]
            if blocked:
                cats_text = ", ".join(blocked)
                return (
                    f"That image set was built using {cats_text}, which this chat no longer shares. "
                    "Build a new filter without them."
                )
    return None


async def _load_stored_filter(
    db: AsyncSession,
    dataset_id: str,
    chat_id: str,
    filter_number: int,
    privacy: dict,
) -> tuple[dict | None, Outcome | None]:
    """Resolve `[[filter:N]]` for a tool call, enforcing current chat privacy first and
    then verifying that any referenced content group, look-for run, source video, or
    image set still exists in `dataset_id`."""
    stored = await analyst_refs.resolve_filter(db, chat_id, filter_number)
    if stored is None:
        return None, _fail(
            f"This chat has no filter {filter_number}. "
            "Use a [[filter:N]] number from this chat."
        )
    refusal = await _stored_refusal(db, dataset_id, stored, privacy)
    if refusal:
        return None, _fail(refusal)
    missing = await analyst_refs.missing_filter_target(db, dataset_id, stored)
    if missing == "content_group":
        return None, _fail(
            f"[[filter:{filter_number}]] refers to a content group that was replaced by a regroup; "
            "call breakdown(by='content') to get current filter numbers."
        )
    if missing == "look_for_run":
        return None, _fail(
            f"[[filter:{filter_number}]] refers to a look-for run that is no longer in this dataset; "
            "call breakdown(by='look_for') to see current look-for runs."
        )
    if missing == "source_video_id":
        return None, _fail(
            f"[[filter:{filter_number}]] refers to a video that is no longer in this dataset; "
            "call breakdown(by='video_frames') to see current videos."
        )
    if missing == "image_set":
        return None, _fail(
            f"[[filter:{filter_number}]] refers to an image set that is no longer available."
        )
    return stored, None


async def resolve_filter(
    db: AsyncSession,
    spec: ToolFilter | None,
    *,
    dataset_id: str | None = None,
    chat_id: str | None = None,
    privacy: dict | None = None,
) -> tuple[FilterSpec | None, Outcome | None]:
    """The model's filter as a `FilterSpec` the filter builder takes: label names to ids,
    the detection class to `detection_label_exact`, licenses to canonical `license_filter`,
    content-group name or `content_group_filter` to active `content_group` id, format
    normalized, and the subfolder normalized as stored folders are
    (`utils._subfolder_parts`). Returns (spec, None), or (None, the outcome to answer
    with instead). Call after `_filter_refusal`, so the categories an answer carries are
    ones the chat shares."""
    from backend.models import ContentGroup, ContentGrouping, Label

    if spec is None:
        return None, None
    values = spec.model_dump(
        exclude_none=True,
        exclude={"labels", "detection_class", "licenses", "content_group_filter", "scores", "attributes"},
    )
    if spec.subfolder is not None:
        parts = _subfolder_parts(spec.subfolder)
        if ".." in parts:
            return None, _fail("The filter was refused: subfolder must not contain '..'.")
        values["subfolder"] = "/".join(parts)
    if spec.format_filter is not None:
        fmt = spec.format_filter.strip().upper()
        if fmt == "JPG":
            fmt = "JPEG"
        values["format_filter"] = fmt
    if spec.labels is not None:
        # Matched in Python: SQLite's lower() folds ASCII only, so "Ödland" would never
        # match itself, and its unique index lets "Éclair" and "éclair" both exist; a
        # name that matches several labels keeps them all.
        vocabulary = (await db.execute(select(Label.id, Label.name).order_by(Label.name))).all()
        by_fold: dict[str, list[str]] = {}
        for label_id, name in vocabulary:
            by_fold.setdefault(name.casefold(), []).append(label_id)
        ids: set[str] = set()
        missing = []
        for wanted in spec.labels:
            hit = by_fold.get(wanted.strip().casefold())
            if hit:
                ids.update(hit)
            else:
                missing.append(wanted)
        if missing:
            names = [name for _id, name in vocabulary]
            near = sorted({m for miss in missing for m in difflib.get_close_matches(miss, names, n=3, cutoff=0.6)})
            items = [ContextItem("numbers", "No label is named " + ", ".join(repr(m) for m in missing) + (
                f". {len(names)} labels exist; breakdown(by=\"label\") lists those this dataset uses."
                if names else ". There are no labels yet."))]
            if near:
                items.append(ContextItem("numbers", "Close names, which a filter may use:", own=True))
                items += [ContextItem("tags", name) for name in near]
            return None, Outcome(items)
        values["label_filter"] = json.dumps(sorted(ids), separators=(",", ":"))
    if values.get("label_match") == "any":
        values.pop("label_match", None)
    if spec.detection_class is not None:
        values["detection_label_exact"] = spec.detection_class
    if spec.licenses is not None:
        cleaned = sorted({_normalize_license_entry(x) for x in spec.licenses if x.strip()})
        if not cleaned:
            return None, _fail("The filter was refused: licenses cannot be blank.")
        values["license_filter"] = json.dumps(cleaned, separators=(",", ":"))
    if spec.scores is not None:
        raw_scores = [entry.model_dump(exclude_none=True) for entry in spec.scores]
        canon_sf = analyst_refs.canonicalize_filter({"score_filters": json.dumps(raw_scores)})
        if "score_filters" in canon_sf:
            values["score_filters"] = canon_sf["score_filters"]
    if spec.content_group_filter is not None:
        if not chat_id:
            return None, _fail("Cannot resolve content_group_filter without a chat context.")
        stored = await analyst_refs.resolve_filter(db, chat_id, spec.content_group_filter)
        if stored is None:
            return None, _fail(
                f"This chat has no filter {spec.content_group_filter}. "
                "Use a [[filter:N]] number from breakdown(by='content')."
            )
        refusal = await _stored_refusal(db, dataset_id or "", stored, privacy or {})
        if refusal:
            return None, _fail(refusal)
        cg_id = stored.get("content_group")
        if not cg_id:
            return None, _fail(
                f"[[filter:{spec.content_group_filter}]] is not a content-group filter. "
                "Use a [[filter:N]] number from breakdown(by='content')."
            )
        extra_keys = set(stored) - {"content_group"}
        if extra_keys:
            return None, _fail(
                f"[[filter:{spec.content_group_filter}]] already combines other filters; pass a "
                "content-group [[filter:N]] from breakdown(by='content') and put the other filter "
                "fields directly in filter."
            )
        if dataset_id:
            if await analyst_refs.missing_filter_target(db, dataset_id, {"content_group": str(cg_id)}) is not None:
                return None, _fail(
                    f"[[filter:{spec.content_group_filter}]] refers to a content group that was "
                    "replaced by a regroup; call breakdown(by='content') to get current filter numbers."
                )
        values["content_group"] = str(cg_id)
    elif spec.content_group is not None:
        raw = spec.content_group.strip()
        if _UUID_RE.fullmatch(raw):
            return None, _fail(
                "Do not pass a raw content group ID; use the group's name, 'Other / Unmatched', "
                "'Group N', or content_group_filter with a [[filter:N]] number from breakdown(by='content')."
            )
        if not dataset_id:
            return None, _fail("Cannot resolve content_group without a dataset.")
        grouping = (await db.execute(
            select(ContentGrouping).where(ContentGrouping.dataset_id == dataset_id)
        )).scalar_one_or_none()
        if grouping is None:
            return None, _fail("This dataset has no active content grouping yet.")
        active_groups = list((await db.execute(
            select(ContentGroup)
            .where(ContentGroup.grouping_id == grouping.id)
            .order_by(ContentGroup.index)
        )).scalars().all())
        if not active_groups:
            return None, _fail("This dataset has no active content grouping yet.")
        priv = privacy or {}
        folded = raw.casefold()
        matched_group = None
        if folded == "other / unmatched":
            matched_group = next((g for g in active_groups if (g.kind or "auto") == "other"), None)
            if matched_group is None:
                return None, _fail("The active content grouping has no 'Other / Unmatched' group.")
        else:
            visible_matches = [
                g for g in active_groups
                if g.name
                and priv.get(_group_privacy_category(g.kind or "auto", g.category, g.name))
                and g.name.strip().casefold() == folded
            ]
            if len(visible_matches) > 1:
                return None, _fail(
                    f"More than one active content group is named {raw!r}; use 'Group N' or "
                    "content_group_filter with a [[filter:N]] number from breakdown(by='content')."
                )
            if len(visible_matches) == 1:
                matched_group = visible_matches[0]
            if matched_group is None:
                m = _GROUP_NUM_RE.fullmatch(folded)
                if m:
                    want_idx = int(m.group(1)) - 1
                    matched_group = next(
                        (g for g in active_groups if g.index == want_idx and (g.kind or "auto") != "other"),
                        None,
                    )
                    if matched_group is None:
                        return None, _fail(
                            f"No active content group matches {raw!r}. "
                            "Call breakdown(by='content') to see active groups."
                        )
        if matched_group is None:
            hidden_cats = sorted({
                _group_privacy_category(g.kind or "auto", g.category, g.name)
                for g in active_groups
                if g.name and not priv.get(_group_privacy_category(g.kind or "auto", g.category, g.name))
            })
            if hidden_cats:
                return None, _fail(
                    "Content group names are not shared in this chat ("
                    + ", ".join(hidden_cats)
                    + " is off). Use content_group_filter with a [[filter:N]] number from "
                    "breakdown(by='content'), 'Group N', or 'Other / Unmatched' instead."
                )
            named_groups = [
                (g.name, _group_privacy_category(g.kind or "auto", g.category, g.name))
                for g in active_groups if g.name
            ]
            names = list(dict.fromkeys(n for n, _ in named_groups))
            cat_by_name = {n: c for n, c in named_groups}
            near = difflib.get_close_matches(raw, names, n=3, cutoff=0.4)
            if not near:
                near = names[:8]
            items = [ContextItem(
                "numbers",
                f"No active content group is named {raw!r}. "
                'Call breakdown(by="content") to see active groups.',
            )]
            if near:
                items.append(ContextItem("numbers", "Active group names you may use:", own=True))
                items += [ContextItem(cat_by_name[n], n) for n in near]
            return None, Outcome(items)
        values["content_group"] = matched_group.id
    if spec.attributes is not None:
        from backend.models import AttributeAxis

        if not dataset_id:
            return None, _fail("Cannot resolve attributes without a dataset.")
        ds_axes = list((await db.execute(
            select(AttributeAxis).where(AttributeAxis.dataset_id == dataset_id)
        )).scalars().all())
        axes_by_key = {a.key: a for a in ds_axes}
        raw_clauses: list[dict] = []
        for cl in spec.attributes:
            ax = axes_by_key.get(cl.axis)
            if ax is None:
                return None, _fail(
                    f"No attribute axis is keyed {cl.axis!r} on this dataset. "
                    'Call breakdown(by="attributes") to see defined axes.'
                )
            allowed = {str(v.get("key") or "") for v in (ax.allowed_values or []) if isinstance(v, dict)}
            unknown = [v for v in cl.values if v not in allowed]
            if unknown:
                return None, _fail(
                    f"Unknown value(s) {', '.join(repr(v) for v in unknown)} for axis {cl.axis!r}. "
                    'Call breakdown(by="attributes") to see allowed values.'
                )
            entry: dict = {"axis": cl.axis, "op": cl.op}
            if cl.values:
                entry["values"] = cl.values
            raw_clauses.append(entry)
        canon_af = analyst_refs.canonicalize_filter({"attr_filter": json.dumps(raw_clauses)})
        if "attr_filter" in canon_af:
            values["attr_filter"] = canon_af["attr_filter"]
    return FilterSpec(**values), None


async def _filter_params(ds: Dataset, spec: FilterSpec | None):
    """(`ImageFilterParams`, the spec's set keys) or (None, an error). The filter builder
    lives in `services/image_filters.py`."""
    from backend.schemas.image import ImageFilterParams

    values = spec.model_dump(exclude_none=True) if spec is not None else {}
    try:
        return ImageFilterParams(dataset_id=ds.id, **values), values
    except ValidationError as exc:
        return None, "The filter was refused: " + _validation_message(exc)


def stratified_page(n: int, k: int, page: int, seed: str) -> tuple[list[int], int]:
    """(row numbers, 1-based, for `page`; how many pages there are) out of `n` rows in
    `k` equal strata by caption length. Each stratum is shuffled once by a generator
    seeded on `seed` and its stratum, and page p takes the p-th of each: pages never
    repeat a row, every page still spans short and long captions, and the same call
    gives the same rows. The last pages can be short, since strata differ by one."""
    out: list[int] = []
    pages = 0
    for i in range(k):
        lo, hi = (i * n) // k, ((i + 1) * n) // k
        pages = max(pages, hi - lo)
        if page <= hi - lo:
            order = list(range(lo + 1, hi + 1))
            random.Random(f"{seed}:{i}").shuffle(order)
            out.append(order[page - 1])
    return out, pages


async def _finding_spec(db: AsyncSession, ds: Dataset, finding_id: str) -> tuple[FilterSpec | None, str, Outcome | None]:
    """(a finding's image filter, its scope in words, None), or (None, "", the error to
    answer with)."""
    f = await health_service.find(db, ds.id, finding_key(finding_id))
    if f is None:
        return None, "", _fail(f"No finding has the id {finding_id!r}.")
    if f.filter_spec is None:
        return None, "", _fail(f"[[finding:{f.id}]] has no image filter: it is about the dataset as a whole, "
                               "not a set of images. Call get_finding for its detail.")
    return f.filter_spec, f"[[finding:{f.id}]]", None

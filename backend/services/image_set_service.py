"""Persistent fixed image sets created by analyst tools (Decision 25 Step 6).

A `ChatImageSet` stores a fixed collection of image members (potentially tens of
thousands) behind an ordinary `[[filter:N]]` ref (`{"image_set": id}` or
`{"image_set": id, "image_set_part": "keep" | "extra" | "runner_up"}`).

- **Flushed, never committed:** `create_set` flushes rows so the tool loop
  (`chat_runner._run_tools`) commits them with the tool's `ChatRef` numbers and rolls
  them back cleanly if the chat is deleted mid-turn.
- **Privacy travels with the set:** `spec_query_privacy_categories` collects every
  query-gating category from the filters used to build the set (transitively across
  parent sets), stored on `ChatImageSet.privacy_categories` and checked on every tool
  use by `_stored_refusal`.
- **Dataset-scoped & fail-closed:** every read ties `ChatImageSet.dataset_id` to the
  active dataset, so a deleted set or one from another dataset matches zero images.

See `docs/dev/analyst/refs.md` and `docs/dev/image-filters.md`.
"""
from collections.abc import Callable, Collection, Sequence
import json

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import licenses
from backend.models import ChatImageSet, ChatImageSetMember, Image
from backend.models.chat import IMAGE_SET_KINDS, IMAGE_SET_PARTS

__all__ = [
    "IMAGE_SET_KINDS",
    "IMAGE_SET_PARTS",
    "collect_recipe_specs",
    "create_set",
    "describe_set",
    "describe_set_brief",
    "get_set",
    "get_sets",
    "get_sets_recursive",
    "rank_subquery",
    "set_filter",
    "spec_query_privacy_categories",
]

# 500 rows * 6 columns = 3,000 bind params per INSERT, well below SQLite's 32,766 cap.
_INSERT_CHUNK = 500


async def create_set(
    db: AsyncSession,
    *,
    chat_id: str | None = None,
    dataset_id: str,
    kind: str,
    recipe: dict,
    privacy_categories: Collection[str],
    members: Sequence[tuple[str, int | None, str | None, float | None, int]],
) -> ChatImageSet:
    """Create a `ChatImageSet` and chunk-insert its `ChatImageSetMember` rows.

    Each item in `members` is `(image_id, group_id, part, score, rank)`. Duplicate
    `image_id`s keep their first entry. Flushes without committing so the caller (the
    tool loop) controls transaction boundaries.
    """
    if kind not in IMAGE_SET_KINDS:
        raise ValueError(f"Unknown image set kind: {kind!r}")

    deduped: list[dict] = []
    seen_ids: set[str] = set()
    for image_id, group_id, part, score, rank in members:
        if not image_id or image_id in seen_ids:
            continue
        if part is not None and part not in IMAGE_SET_PARTS:
            raise ValueError(f"Invalid image set part: {part!r}")
        seen_ids.add(image_id)
        deduped.append({
            "image_id": image_id,
            "group_id": group_id,
            "part": part,
            "score": score,
            "rank": int(rank),
        })

    cats = sorted({str(c) for c in privacy_categories if c} | {"numbers"})
    img_set = ChatImageSet(
        chat_id=chat_id,
        dataset_id=dataset_id,
        kind=kind,
        recipe=dict(recipe),
        privacy_categories=cats,
        member_count=len(deduped),
    )
    db.add(img_set)
    await db.flush()

    if deduped:
        for row in deduped:
            row["set_id"] = img_set.id
        for start in range(0, len(deduped), _INSERT_CHUNK):
            await db.execute(insert(ChatImageSetMember), deduped[start:start + _INSERT_CHUNK])
        await db.flush()

    return img_set


async def get_set(db: AsyncSession, dataset_id: str, set_id: str) -> ChatImageSet | None:
    """Fetch a single `ChatImageSet` scoped to `dataset_id`, or `None` if gone/foreign."""
    return (await db.execute(
        select(ChatImageSet).where(
            ChatImageSet.id == set_id,
            ChatImageSet.dataset_id == dataset_id,
        )
    )).scalar_one_or_none()


async def get_sets(
    db: AsyncSession, dataset_id: str, set_ids: Collection[str],
) -> dict[str, ChatImageSet]:
    """Batch-load `ChatImageSet` rows scoped to `dataset_id`."""
    wanted = sorted({str(s) for s in set_ids if s})
    if not wanted:
        return {}
    rows = (await db.execute(
        select(ChatImageSet).where(
            ChatImageSet.id.in_(wanted),
            ChatImageSet.dataset_id == dataset_id,
        )
    )).scalars().all()
    return {row.id: row for row in rows}


async def get_sets_recursive(
    db: AsyncSession, dataset_id: str, set_ids: Collection[str],
) -> dict[str, ChatImageSet]:
    """Batch-load `ChatImageSet` rows scoped to `dataset_id`, following nested `image_set`
    references inside recipes until no new IDs appear (cycle-safe via `loaded`)."""
    loaded: dict[str, ChatImageSet] = {}
    frontier = {str(s) for s in set_ids if s}
    while True:
        pending = frontier - set(loaded)
        if not pending:
            break
        batch = await get_sets(db, dataset_id, pending)
        if not batch:
            break
        loaded.update(batch)
        next_frontier: set[str] = set()
        for row in batch.values():
            for sub in collect_recipe_specs(row):
                if sub.get("image_set"):
                    next_frontier.add(str(sub["image_set"]))
        frontier = next_frontier
    return loaded


def set_filter(set_id: str, part: str | None = None, *, dataset_id: str | None = None):
    """Gallery filter clause for `image_set` (+ optional `image_set_part`).

    Modelled on `look_for_service.answer_filter`: never joins the outer query (so
    `/images/count` never double-counts), always ties `ChatImageSet.dataset_id` to the
    active dataset, and matches nothing when the set is deleted or foreign.

    When `dataset_id` is known, emits an uncorrelated `Image.id IN (SELECT ...)` so
    SQLite drives from `chat_image_set_members`'s indexes rather than scanning `images`.
    """
    if dataset_id is not None:
        stmt = (
            select(ChatImageSetMember.image_id)
            .join(ChatImageSet, ChatImageSet.id == ChatImageSetMember.set_id)
            .where(
                ChatImageSetMember.set_id == set_id,
                ChatImageSet.dataset_id == dataset_id,
            )
        )
        if part is not None:
            stmt = stmt.where(ChatImageSetMember.part == part)
        return Image.id.in_(stmt)

    conds = [
        ChatImageSetMember.set_id == set_id,
        ChatImageSetMember.image_id == Image.id,
        ChatImageSet.dataset_id == Image.dataset_id,
    ]
    if part is not None:
        conds.append(ChatImageSetMember.part == part)
    return (
        select(ChatImageSetMember.image_id)
        .join(ChatImageSet, ChatImageSet.id == ChatImageSetMember.set_id)
        .where(*conds)
        .exists()
    )


def rank_subquery(set_id: str, *, dataset_id: str | None = None):
    """Scalar subquery returning `ChatImageSetMember.rank` for `Image.id` in `set_id`."""
    conds = [
        ChatImageSetMember.set_id == set_id,
        ChatImageSetMember.image_id == Image.id,
        ChatImageSet.dataset_id == (dataset_id if dataset_id is not None else Image.dataset_id),
    ]
    return (
        select(ChatImageSetMember.rank)
        .join(ChatImageSet, ChatImageSet.id == ChatImageSetMember.set_id)
        .where(*conds)
        .correlate(Image)
        .scalar_subquery()
    )


def _has_custom_license(raw_filter: str | None) -> bool:
    if not raw_filter:
        return False
    try:
        items = json.loads(raw_filter)
    except (TypeError, ValueError):
        return True
    return any(
        isinstance(x, str) and (licenses.normalize_license(x) or x) not in licenses.LICENSE_IDS
        for x in items
    )


async def spec_query_privacy_categories(
    db: AsyncSession,
    dataset_id: str,
    spec: dict | None,
    *,
    _seen: set[str] | None = None,
) -> set[str]:
    """Return every query-gating privacy category required to evaluate `spec`
    (mirroring `analyst_tools._stored_refusal`, plus transitive `image_set` categories)."""
    cats: set[str] = {"numbers"}
    if not spec:
        return cats
    if spec.get("search") is not None:
        cats.update(("file_names", "captions"))
    if spec.get("subfolder") is not None or spec.get("source_video_id"):
        cats.add("file_names")
    if (
        spec.get("label_filter") is not None
        or spec.get("detection_label_exact") is not None
        or spec.get("detection_label") is not None
    ):
        cats.add("tags")
    if _has_custom_license(spec.get("license_filter")):
        cats.add("sources")
    if spec.get("attr_filter"):
        cats.add("identity")
    sid = spec.get("image_set")
    if sid:
        seen = _seen if _seen is not None else set()
        key = str(sid)
        if key not in seen:
            seen.add(key)
            parent = await get_set(db, dataset_id, key)
            if parent is not None:
                cats.update(str(c) for c in (parent.privacy_categories or []) if c)
    return cats


def collect_recipe_specs(set_row: ChatImageSet) -> list[dict]:
    """Return any nested `FilterSpec` dicts embedded in `set_row.recipe` so callers can
    batch-load referenced label/video/run/content-group/set names in one pass."""
    recipe = set_row.recipe if isinstance(set_row.recipe, dict) else {}
    out: list[dict] = []
    scope_spec = recipe.get("scope_spec")
    if isinstance(scope_spec, dict) and scope_spec:
        out.append(scope_spec)
    parent_set_id = recipe.get("parent_set_id")
    if isinstance(parent_set_id, str) and parent_set_id:
        out.append({"image_set": parent_set_id})
    for key in ("all_of_specs", "any_of_specs", "none_of_specs"):
        entries = recipe.get(key)
        if isinstance(entries, list):
            for item in entries:
                if isinstance(item, dict) and item:
                    out.append(item)
    return out


def _fmt_quoted_list(items: list[str], *, max_items: int = 3) -> str:
    shown = [f'"{s}"' for s in items[:max_items]]
    extra = len(items) - len(shown)
    text = ", ".join(shown)
    return f"{text} (+{extra} more)" if extra > 0 else text


def _fmt_example_list(nums: list[int], *, max_items: int = 3) -> str:
    shown = [f"image {n}" for n in nums[:max_items]]
    extra = len(nums) - len(shown)
    text = ", ".join(shown)
    return f"{text} (+{extra} more)" if extra > 0 else text


def describe_set_brief(set_row: ChatImageSet | None, part: str | None = None) -> str:
    """Short, non-recursive summary for deeply nested or cyclic `image_set` references."""
    part_prefix = (
        "extras from " if part == "extra"
        else "kept images from " if part == "keep"
        else "runner-ups from " if part == "runner_up"
        else ""
    )
    if set_row is None:
        return f"{part_prefix}a deleted image set"
    n = int(set_row.member_count or 0)
    return f"{part_prefix}a fixed set of {n} image{'s' if n != 1 else ''}"


def describe_set(
    set_row: ChatImageSet | None,
    part: str | None = None,
    *,
    redact_phrases: bool = False,
    describe_subspec: Callable[[dict], str] | None = None,
    chat_id: str | None = None,
) -> str:
    """Render Crucible's own words for a fixed `ChatImageSet` (and optional `part`).

    Always starts with `"fixed set: "` so user chips, gallery chips, and tool results
    clearly distinguish fixed sets from live filters. When `set_row` is `None`, says
    the set was deleted. Nested `scope_spec` descriptions delegate to `describe_subspec`
    so user chips get full DB names while model output and history obey privacy rules.
    """
    part_prefix = (
        "extras from " if part == "extra"
        else "kept images from " if part == "keep"
        else "runner-ups from " if part == "runner_up"
        else ""
    )
    if set_row is None:
        return f"fixed set: {part_prefix}deleted image set"

    recipe = set_row.recipe if isinstance(set_row.recipe, dict) else {}
    kind = set_row.kind or ""

    if kind == "visual_search":
        strictness = recipe.get("strictness")
        if redact_phrases:
            core = f"a visual search ({strictness})" if strictness else "a visual search"
        else:
            phrases = [str(p) for p in (recipe.get("phrases") or []) if str(p).strip()]
            excludes = [str(p) for p in (recipe.get("exclude_phrases") or []) if str(p).strip()]
            examples = [int(n) for n in (recipe.get("example_numbers") or []) if isinstance(n, int)]
            bits: list[str] = []
            if phrases:
                bits.append(f"for {_fmt_quoted_list(phrases)}")
            if excludes:
                bits.append(f"excluding {_fmt_quoted_list(excludes, max_items=2)}")
            if examples:
                if phrases:
                    noun = "example" if len(examples) == 1 else "examples"
                    bits.append(f"+ {len(examples)} {noun}")
                elif chat_id is not None and set_row.chat_id == chat_id:
                    bits.append(f"like {_fmt_example_list(examples)}")
                else:
                    noun = "example image" if len(examples) == 1 else "example images"
                    bits.append(f"like {len(examples)} {noun}")
            core = "visual search " + ", ".join(bits) if bits else "visual search"
            if strictness:
                core += f" ({strictness})"
        scope_spec = recipe.get("scope_spec")
        if isinstance(scope_spec, dict) and scope_spec and describe_subspec is not None:
            scope_words = describe_subspec(scope_spec)
            if scope_words and scope_words != "all images":
                core = f"{core} · {scope_words}"
    elif kind == "near_duplicates":
        sim = recipe.get("similarity_min")
        across = bool(recipe.get("across_videos"))
        keep_by = recipe.get("keep_by")
        incl_flagged = bool(recipe.get("include_flagged"))
        head = "near-duplicates across videos" if across else "near-duplicates"
        details: list[str] = []
        if isinstance(sim, (int, float)):
            details.append(f"CLIP ≥ {sim:g}")
        keep_labels = {
            "aesthetic_score": "keep highest aesthetic",
            "resolution": "keep highest resolution",
            "earliest": "keep earliest",
        }
        if keep_by in keep_labels:
            details.append(keep_labels[keep_by])
        if incl_flagged:
            details.append("incl. flagged")
        core = f"{head} ({', '.join(details)})" if details else head
        scope_spec = recipe.get("scope_spec")
        if isinstance(scope_spec, dict) and scope_spec and describe_subspec is not None:
            scope_words = describe_subspec(scope_spec)
            if scope_words and scope_words != "all images":
                core = f"{core} · {scope_words}"
    elif kind == "make_set":
        parts: list[str] = []

        def _sub(s: dict) -> str:
            if describe_subspec is not None:
                return describe_subspec(s) or "a filter"
            return "a filter"

        all_specs = [s for s in (recipe.get("all_of_specs") or []) if isinstance(s, dict)]
        any_specs = [s for s in (recipe.get("any_of_specs") or []) if isinstance(s, dict)]
        none_specs = [s for s in (recipe.get("none_of_specs") or []) if isinstance(s, dict)]

        for s in all_specs:
            w = _sub(s)
            if w and w != "all images":
                parts.append(w)
        if any_specs:
            any_words = [_sub(s) for s in any_specs]
            if len(any_words) == 1:
                if any_words[0] != "all images":
                    parts.append(any_words[0])
            else:
                parts.append("(" + " OR ".join(any_words) + ")")
        if none_specs:
            none_words = [_sub(s) for s in none_specs]
            parts.append("excluding " + ", ".join(none_words))

        rank_terms = [r for r in (recipe.get("rank_by") or []) if isinstance(r, dict) and r.get("field")]
        is_random = bool(recipe.get("random"))
        take_n = recipe.get("take")
        take_pct = recipe.get("take_percent")
        per = recipe.get("per")

        take_str: str | None = None
        if isinstance(take_n, int):
            take_str = f"{take_n}"
        elif isinstance(take_pct, (int, float)):
            take_str = f"{take_pct:g}%"
        per_str = f" per {str(per).replace('_', ' ')}" if per else ""

        rank_words: list[str] = []
        for term in rank_terms:
            label = str(term["field"]).removesuffix("_score").replace("_", " ")
            if term.get("direction") == "asc":
                label += " (lowest first)"
            rank_words.append(label)
        rank_text = " & ".join(rank_words)

        if is_random:
            parts.append(f"random {take_str}{per_str}" if take_str else "random order")
        elif rank_text:
            parts.append(f"top {take_str}{per_str} by {rank_text}" if take_str else f"ranked by {rank_text}")
        elif take_str:
            parts.append(f"first {take_str}{per_str}")

        core = " · ".join(parts) or str(recipe.get("summary") or "").strip() or "combined image set"
    elif kind == "quota_set":
        target = recipe.get("target_total")
        constraints = recipe.get("constraints") if isinstance(recipe.get("constraints"), list) else []
        bal = recipe.get("balance_axes") if isinstance(recipe.get("balance_axes"), list) else []
        dedupe = recipe.get("dedupe_similarity")
        parent_id = recipe.get("parent_set_id")
        bits: list[str] = []
        if isinstance(target, int) and target > 0:
            bits.append(f"target {target}")
        if redact_phrases:
            if constraints:
                bits.append(f"{len(constraints)} quota{'s' if len(constraints) != 1 else ''}")
            if bal:
                bits.append(f"{len(bal)} balanced ax{'es' if len(bal) != 1 else 'is'}")
        else:
            if constraints:
                shown = []
                for c in constraints[:3]:
                    if not isinstance(c, dict):
                        continue
                    ax = str(c.get("axis") or "")
                    val = str(c.get("value") or "")
                    if ax and val:
                        shown.append(f"{ax}={val}")
                if shown:
                    extra = len(constraints) - len(shown)
                    text = ", ".join(shown) + (f" (+{extra})" if extra > 0 else "")
                    bits.append(text)
            if bal:
                bal_names = [str(a) for a in bal[:2] if str(a).strip()]
                if bal_names:
                    extra = len(bal) - len(bal_names)
                    text = ", ".join(bal_names) + (f" (+{extra})" if extra > 0 else "")
                    bits.append(f"balanced by {text}")
        if isinstance(dedupe, (int, float)):
            bits.append(f"dedupe ≥ {dedupe:g}")
        head = "quota backfill" if parent_id else "quota set"
        core = f"{head} ({' · '.join(bits)})" if bits else head
        scope_spec = recipe.get("scope_spec")
        if isinstance(scope_spec, dict) and scope_spec and describe_subspec is not None:
            scope_words = describe_subspec(scope_spec)
            if scope_words and scope_words != "all images":
                core = f"{core} · {scope_words}"
    else:
        core = kind.replace("_", " ") or "image set"

    return f"fixed set: {part_prefix}{core}"

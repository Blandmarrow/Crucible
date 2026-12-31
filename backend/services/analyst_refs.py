"""The numbers a chat gives images and filters (M12 follow-up batch B).

A model names an image or a filter by a number the server gave it, `[[image:12]]` or
`[[filter:3]]`, never by a path, an id or a filter of its own: the same rule note numbers
and finding ids follow. A tool numbers what it shows (`number_images`, `number_filter`);
the reply cites the number; the page turns it into a chip (`chat_refs`); and a later
action or tool resolves it back (`resolve_image`).

**Per chat, not per reply.** History carries a reply's text but never its tool results,
so a number must keep its meaning for the rest of the chat. Each kind counts from 1, and
the same image or filter keeps its number. A number the chat never gave out resolves to
nothing; one it gave out still reads each detail through the chat's privacy.

See docs/dev/analyst/refs.md.
"""
from collections.abc import Callable
import json

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import licenses
from backend.models import ChatRef, Image
from backend.services.analyst_context import base_name


def canonicalize_filter(spec: dict) -> dict:
    """Normalize a `FilterSpec` dump so semantically identical filters share one key and
    one `[[filter:N]]` number."""
    out: dict = {}
    for k, v in spec.items():
        if v is None:
            continue
        if k in ("source_video_id", "search", "detection_label", "quality_flag", "score_field", "image_set") and not str(v).strip():
            continue
        if k == "format_filter":
            fmt = str(v).strip().upper()
            if fmt == "JPG":
                fmt = "JPEG"
            if fmt:
                out[k] = fmt
            continue
        if k in ("score_is_null", "detection_score_null") and v is False:
            continue
        if k == "label_filter":
            try:
                items = sorted({str(x) for x in json.loads(v) if isinstance(x, str) and x.strip()})
            except (TypeError, ValueError):
                items = []
            if items:
                out[k] = json.dumps(items, separators=(",", ":"))
            continue
        if k == "license_filter":
            try:
                items = sorted({
                    norm for x in json.loads(v)
                    if isinstance(x, str) and (norm := licenses.normalize_license(x))
                })
            except (TypeError, ValueError):
                items = []
            if items:
                out[k] = json.dumps(items, separators=(",", ":"))
            continue
        if k == "score_filters":
            try:
                raw = json.loads(v)
                norm = []
                for entry in raw:
                    if not isinstance(entry, dict) or not entry.get("field"):
                        continue
                    lo, hi = entry.get("min"), entry.get("max")
                    if lo is None and hi is None:
                        continue
                    item: dict = {"field": str(entry["field"])}
                    if lo is not None:
                        item["min"] = float(lo)
                    if hi is not None:
                        item["max"] = float(hi)
                    norm.append(item)
                norm.sort(key=lambda e: (e["field"], e.get("min") is None, e.get("min") or 0.0,
                                         e.get("max") is None, e.get("max") or 0.0))
                deduped: list[dict] = []
                for item in norm:
                    if not deduped or deduped[-1] != item:
                        deduped.append(item)
                norm = deduped
            except (TypeError, ValueError):
                norm = []
            if norm:
                out[k] = json.dumps(norm, sort_keys=True, separators=(",", ":"))
            continue
        if k == "attr_filter":
            try:
                raw = json.loads(v) if isinstance(v, str) else v
                norm_clauses = []
                for entry in (raw or []):
                    if not isinstance(entry, dict) or not entry.get("axis"):
                        continue
                    axis = str(entry["axis"]).strip().lower()
                    op = str(entry.get("op") or "in")
                    vals = sorted({str(x).strip().lower() for x in (entry.get("values") or []) if str(x).strip()})
                    norm_clauses.append({"axis": axis, "op": op, "values": vals})
                norm_clauses.sort(key=lambda c: (c["axis"], c["op"], tuple(c["values"])))
                deduped_a: list[dict] = []
                for item in norm_clauses:
                    if not deduped_a or deduped_a[-1] != item:
                        deduped_a.append(item)
                norm_clauses = deduped_a
            except (TypeError, ValueError):
                norm_clauses = []
            if norm_clauses:
                out[k] = json.dumps(norm_clauses, sort_keys=True, separators=(",", ":"))
            continue
        out[k] = v
    # `label_match="any"` is the default and only applies when `label_filter` is set.
    if out.get("label_match") == "any" or "label_filter" not in out:
        out.pop("label_match", None)
    # `look_for_answer="yes"` is the default when `look_for_run` is set.
    if out.get("look_for_answer") == "yes" or "look_for_run" not in out:
        out.pop("look_for_answer", None)
    # `image_set_part` applies only when `image_set` is set (omitted = all members).
    if "image_set" not in out:
        out.pop("image_set_part", None)
    return out


def filter_key(spec: dict) -> str:
    """A filter's identity: its canonicalized set keys as JSON, so the same filter written
    in another order gets the same number."""
    return json.dumps(canonicalize_filter(spec), sort_keys=True, separators=(",", ":"))


async def _next(db: AsyncSession, chat_id: str, kind: str) -> int:
    top = await db.scalar(select(func.max(ChatRef.n)).where(ChatRef.chat_id == chat_id, ChatRef.kind == kind))
    return int(top or 0) + 1


async def number_images(db: AsyncSession, chat_id: str, image_ids: list[str]) -> dict[str, int]:
    """Image id -> its number in this chat, numbering the new ones in the order given.
    Flushed, not committed: the tool loop commits after each call
    (`chat_runner._run_tools`)."""
    wanted = list(dict.fromkeys(image_ids))
    if not wanted:
        return {}
    numbers = {
        key: n for key, n in (await db.execute(
            select(ChatRef.key, ChatRef.n).where(
                ChatRef.chat_id == chat_id, ChatRef.kind == "image", ChatRef.key.in_(wanted))
        )).all()
    }
    fresh = [i for i in wanted if i not in numbers]
    if fresh:
        n = await _next(db, chat_id, "image")
        for image_id in fresh:
            db.add(ChatRef(chat_id=chat_id, kind="image", n=n, key=image_id))
            numbers[image_id] = n
            n += 1
        await db.flush()
    return numbers


async def peek_numbers(db: AsyncSession, chat_id: str, image_ids: list[str]) -> dict[str, int]:
    """Image id -> the number `number_images` would give it, with no write: its number if
    the chat gave it one, else the next ones in the order given. The preview of a draft
    with attached images shows these (batch F2), and the send then makes them so."""
    wanted = list(dict.fromkeys(image_ids))
    if not wanted:
        return {}
    numbers = {
        key: n for key, n in (await db.execute(
            select(ChatRef.key, ChatRef.n).where(
                ChatRef.chat_id == chat_id, ChatRef.kind == "image", ChatRef.key.in_(wanted))
        )).all()
    }
    fresh = [i for i in wanted if i not in numbers]
    if fresh:
        n = await _next(db, chat_id, "image")
        for image_id in fresh:
            numbers[image_id] = n
            n += 1
    return numbers


async def number_filter(db: AsyncSession, chat_id: str, spec: dict) -> int:
    """The filter's number in this chat, giving it one if it has none. `spec` is a
    `FilterSpec` dump without unset keys."""
    canon = canonicalize_filter(spec)
    key = filter_key(canon)
    n = await db.scalar(select(ChatRef.n).where(
        ChatRef.chat_id == chat_id, ChatRef.kind == "filter", ChatRef.key == key))
    if n is not None:
        return int(n)
    n = await _next(db, chat_id, "filter")
    db.add(ChatRef(chat_id=chat_id, kind="filter", n=n, key=key, filter_spec=canon))
    await db.flush()
    return n


async def peek_filter(db: AsyncSession, chat_id: str, spec: dict, ahead: int = 0) -> tuple[int, bool]:
    """The number `number_filter` would give the filter, without giving it: its own, or the
    next free one plus `ahead` (the new ones a caller has peeked before it), and whether
    it is new. For the context preview, which never commits (the G2c review): an insert
    there held the write lock and could lose a race with a reply's tool loop."""
    n = await db.scalar(select(ChatRef.n).where(
        ChatRef.chat_id == chat_id, ChatRef.kind == "filter", ChatRef.key == filter_key(spec)))
    if n is not None:
        return int(n), False
    return await _next(db, chat_id, "filter") + ahead, True


async def resolve_image(db: AsyncSession, chat_id: str, dataset_id: str, n: int) -> tuple[Image | None, str | None]:
    """(the image, None), or (None, why not) in words for the model."""
    key = await db.scalar(select(ChatRef.key).where(
        ChatRef.chat_id == chat_id, ChatRef.kind == "image", ChatRef.n == n))
    if key is None:
        return None, (f"This chat has no image {n}. Image numbers come from tool results; "
                      "use one a tool gave, or call sample_captions to find images.")
    img = await db.get(Image, key)
    # Moved to another dataset counts as gone: a chat is about its own dataset.
    if img is None or img.dataset_id != dataset_id:
        return None, f"Image {n} is no longer in this dataset."
    return img, None


async def resolve_filter(db: AsyncSession, chat_id: str, n: int) -> dict | None:
    """The spec of filter `n` as the chat numbered it, or None when the chat gave out no
    such number. An action's filter scope resolves through this (decision 21's batch D
    amendment, ruling 2), so the model names a filter and never writes one."""
    row = (await db.execute(select(ChatRef.filter_spec).where(
        ChatRef.chat_id == chat_id, ChatRef.kind == "filter", ChatRef.n == n))).first()
    return dict(row[0] or {}) if row is not None else None


async def resolve_images(db: AsyncSession, chat_id: str, dataset_id: str, ns: list[int]) -> list[tuple[int, str]]:
    """`(number, image id)` for each of `ns` the chat gave out and whose image is still in
    the dataset, in the order given, once each. An action's image scope resolves through
    this: a number never given out, or an image deleted or moved away, drops out."""
    want = list(dict.fromkeys(ns))
    if not want:
        return []
    rows = dict((await db.execute(select(ChatRef.n, ChatRef.key).where(
        ChatRef.chat_id == chat_id, ChatRef.kind == "image", ChatRef.n.in_(want)))).all())
    keys = [rows[n] for n in want if n in rows]
    live = set((await db.execute(select(Image.id).where(
        Image.id.in_(keys), Image.dataset_id == dataset_id))).scalars().all()) if keys else set()
    return [(n, rows[n]) for n in want if n in rows and rows[n] in live]


async def issued_image_numbers(db: AsyncSession, chat_id: str, ns: list[int]) -> set[int]:
    """Subset of `ns` that this chat has ever issued as image numbers (whether or not
    the image is still in the dataset)."""
    want = list(dict.fromkeys(ns))
    if not want:
        return set()
    return set((await db.execute(select(ChatRef.n).where(
        ChatRef.chat_id == chat_id, ChatRef.kind == "image", ChatRef.n.in_(want)
    ))).scalars().all())


async def number_of(db: AsyncSession, chat_id: str, image_id: str) -> int | None:
    """The image's number in this chat, if it has one; never gives a new one."""
    n = await db.scalar(select(ChatRef.n).where(
        ChatRef.chat_id == chat_id, ChatRef.kind == "image", ChatRef.key == image_id))
    return int(n) if n is not None else None


# --- Words for a filter ----------------------------------------------------------------

_CAPTION_MATCH_WORDS = {
    "no": "caption check said no",
    "unchecked": "caption not checked",
    "stale": "caption check out of date",
    "needs_check": "caption needs a check",
}

MAX_SET_DESCRIBE_DEPTH = 2
MAX_FILTER_LABEL_CHARS = 500


def _cap_filter_label(text: str) -> str:
    if len(text) <= MAX_FILTER_LABEL_CHARS:
        return text
    return text[: MAX_FILTER_LABEL_CHARS - 1].rstrip() + "…"


def _score_name(field: str | None) -> str:
    return (field or "aesthetic_score").removesuffix("_score").replace("_", " ")


def _bytes_label(n: int) -> str:
    if n >= 1_048_576:
        mb = n / 1_048_576
        return f"{mb:.1f} MB" if mb % 1 else f"{int(mb)} MB"
    if n >= 1024:
        kb = n / 1024
        return f"{kb:.1f} KB" if kb % 1 else f"{int(kb)} KB"
    return f"{n} B"


def _range_words(label: str, lo, hi, *, hi_exclusive: bool = False, unit: str = "", fmt=None) -> str | None:
    if lo is None and hi is None:
        return None
    f = fmt or (lambda v: f"{v:g}")
    u = f" {unit}" if unit else ""
    hi_op = "<" if hi_exclusive else "≤"
    if lo is not None and hi is not None:
        return f"{label} {f(lo)}–{f(hi)}{u}" if not hi_exclusive else f"{label} ≥ {f(lo)} and < {f(hi)}{u}"
    if lo is not None:
        return f"{label} ≥ {f(lo)}{u}"
    return f"{label} {hi_op} {f(hi)}{u}"


def _license_words(raw: str, named: bool) -> str:
    try:
        items = [str(x) for x in json.loads(raw) if isinstance(x, str) and x.strip()]
    except (TypeError, ValueError):
        return "specific licenses"
    if not items:
        return "specific licenses"
    words = []
    for raw_lic in items:
        lic = licenses.normalize_license(raw_lic) or raw_lic
        if lic in licenses.LICENSES:
            words.append(licenses.LICENSES[lic].label)
        elif named:
            words.append(lic.removeprefix("other:") if lic.startswith("other:") else lic)
        else:
            words.append("a custom license")
    return "license " + " or ".join(words)


def describe_filter(
    spec: dict,
    label_names: dict[str, str] | None = None,
    run_phrases: dict[str, str] | None = None,
    video_names: dict[str, str] | None = None,
    content_groups: dict[str, tuple[int, str, str | None]] | None = None,
    image_sets: dict | None = None,
    *,
    chat_id: str | None = None,
    _seen_sets: frozenset[str] = frozenset(),
    _depth: int = 0,
    _redact_set_phrases: Callable[[object], bool] | None = None,
) -> str:
    """Crucible's own words for a filter, for the tool result and the chip: "captioned ·
    short side under 768 px". Written from the spec, never by the model, so a chip says
    what it opens. A key this does not know is shown as itself rather than dropped.

    With `label_names` (label id -> name) the words name the subfolder, labels, detection
    class, custom licenses, source video and content group, for the chip the user reads.
    Without, they do not: the tool result's words go out as numbers, and those names belong
    to privacy-gated categories."""
    parts: list[str] = []
    rest = dict(spec)
    named = label_names is not None

    def take(key):
        return rest.pop(key, None)

    captioned = take("captioned")
    if captioned is not None:
        parts.append("captioned" if captioned else "uncaptioned")
    search = take("search")
    if search is not None:
        parts.append(f'caption or file name contains "{search}"')
    lo, hi = take("caption_tokens_min"), take("caption_tokens_max")
    if lo is not None:
        parts.append(f"captions of {lo}+ tokens")
    if hi is not None:
        parts.append(f"captions under {hi} tokens")
    wlo, whi = take("caption_words_min"), take("caption_words_max")
    if wlo is not None:
        parts.append(f"captions of {wlo}+ words")
    if whi is not None:
        parts.append(f"captions under {whi} words")
    side = take("short_side_max")
    if side is not None:
        parts.append(f"short side under {side} px")
    if sz := _range_words("file size", take("file_size_min"), take("file_size_max"), fmt=_bytes_label):
        parts.append(sz)
    if mp := _range_words("megapixels", take("mp_min"), take("mp_max"), hi_exclusive=True, unit="MP"):
        parts.append(mp)
    if ar := _range_words("aspect ratio", take("ar_min"), take("ar_max"), hi_exclusive=True):
        parts.append(ar)
    fmt_filter = take("format_filter")
    if fmt_filter is not None:
        parts.append(f"format {str(fmt_filter).upper()}")
    flag = take("quality_flag")
    if flag is not None:
        parts.append(f"flagged {flag}")
    # As the filter builder reads them: `score_is_null` counts only when true, and then
    # `min_score`, `max_score` and `max_score_lt` are ignored.
    field = take("score_field")
    is_null = take("score_is_null")
    s_min, s_max, below = take("min_score"), take("max_score"), take("max_score_lt")
    if is_null is True:
        parts.append(f"no {_score_name(field)} score")
    else:
        if s_min is not None and s_max is not None:
            parts.append(f"{_score_name(field)} score {s_min:g}–{s_max:g}")
            if below is not None:
                parts.append(f"{_score_name(field)} score under {below:g}")
        elif s_min is not None and below is not None:
            parts.append(f"{_score_name(field)} score ≥ {s_min:g} and < {below:g}")
        else:
            if s_min is not None:
                parts.append(f"{_score_name(field)} score ≥ {s_min:g}")
            if s_max is not None:
                parts.append(f"{_score_name(field)} score ≤ {s_max:g}")
            if below is not None:
                parts.append(f"{_score_name(field)} score under {below:g}")
    sf_raw = take("score_filters")
    if sf_raw is not None:
        try:
            for entry in json.loads(sf_raw):
                if not isinstance(entry, dict) or not entry.get("field"):
                    continue
                if text := _range_words(f"{_score_name(entry['field'])} score",
                                        entry.get("min"), entry.get("max")):
                    parts.append(text)
        except (TypeError, ValueError):
            parts.append("score filters")
    stale = take("scores_stale")
    if stale is not None:
        parts.append("scores out of date" if stale else "scores up to date")
    lic_filter = take("license_filter")
    if lic_filter is not None:
        parts.append(_license_words(lic_filter, named))
    missing = take("license_missing")
    if missing is not None:
        parts.append("no license" if missing else "has a license")
    rejects = take("in_rejects")
    if rejects is not None:
        parts.append("in rejects/" if rejects else "outside rejects/")
    match = take("caption_match")
    if match is not None:
        parts.append(_CAPTION_MATCH_WORDS.get(match, f"caption check: {match}"))
    folder = take("subfolder")
    if folder is not None:
        if not named:
            parts.append("in the subfolder given")
        else:
            parts.append(f'in "{folder}" and below' if folder else "in the top-level folder")
    vid = take("source_video_id")
    if vid:
        if not named:
            parts.append("frames from the video given")
        else:
            vname = (video_names or {}).get(str(vid))
            parts.append(f'frames from "{vname}"' if vname else "frames from a deleted video")
    ids = take("label_filter")
    lmatch = take("label_match")
    lmiss = take("label_missing")
    if ids is not None:
        try:
            listed = [str(i) for i in json.loads(ids)]
        except (TypeError, ValueError):
            listed = []
        if not named:
            parts.append("with all the labels given" if lmatch == "all" else "with the labels given")
        else:
            words = [f'"{label_names.get(i, "a deleted label")}"' for i in listed]
            joiner = " and " if lmatch == "all" else " or "
            parts.append("labeled " + joiner.join(words) if words else "labeled")
    if lmiss is not None:
        parts.append("no labels" if lmiss else "has labels")
    det_sub = take("detection_label")
    if det_sub is not None:
        parts.append(f'detection containing "{det_sub}"' if named else "with matching detection")
    detected = take("detection_label_exact")
    if detected is not None:
        parts.append(f'detected "{detected}"' if named else "with the detection class given")
    d_null = take("detection_score_null")
    d_min, d_max = take("detection_score_min"), take("detection_score_max")
    if d_null is True:
        parts.append("detection without confidence score")
    elif ds_text := _range_words("detection confidence", d_min, d_max, hi_exclusive=True):
        parts.append(ds_text)
    if dc_text := _range_words("detection count", take("detection_count_min"), take("detection_count_max")):
        parts.append(dc_text)
    if mc_text := _range_words("mask coverage", take("mask_coverage_min"), take("mask_coverage_max"),
                               hi_exclusive=True, fmt=lambda v: f"{v * 100:g}%"):
        parts.append(mc_text)
    # A look-for run (batch G): the phrase is on the run, not the spec, so the words name
    # the run's answer only; the page's chip and G2c's context say which run.
    run = take("look_for_run")
    answer = take("look_for_answer")
    if run is not None:
        phrase = (run_phrases or {}).get(run) if named else None
        what = f'looking for "{phrase}"' if phrase else "a look-for run"
        parts.append(f"answered no by {what}" if answer == "no" else f"found by {what}")
    cg_id = take("content_group")
    cg_typ = take("content_typical")
    if cg_id is not None:
        prefix = "most typical 25% of " if cg_typ == "most" else ("least typical 25% of " if cg_typ == "least" else "")
        if not named:
            parts.append(f"{prefix}a content group" if prefix else "in a content group")
        else:
            info = (content_groups or {}).get(str(cg_id))
            if info is None:
                parts.append(f"{prefix}a replaced content group")
            else:
                idx, _kind, gname = info
                label = f'"{gname}"' if gname else f"Group {idx + 1}"
                parts.append(f"{prefix}content group {label}")
    img_set_id = take("image_set")
    img_set_part = take("image_set_part")
    if img_set_id is not None:
        from backend.services import image_set_service

        sid = str(img_set_id)
        if image_sets is None:
            part_prefix = (
                "extras from " if img_set_part == "extra"
                else "kept images from " if img_set_part == "keep"
                else "runner-ups from " if img_set_part == "runner_up"
                else ""
            )
            parts.insert(0, f"fixed set: {part_prefix}image set")
        else:
            set_row = image_sets.get(sid)
            if sid in _seen_sets or _depth >= MAX_SET_DESCRIBE_DEPTH:
                parts.insert(0, image_set_service.describe_set_brief(set_row, img_set_part))
            else:
                next_seen = _seen_sets | {sid}
                sub_fn = lambda s: describe_filter(  # noqa: E731
                    s, label_names, run_phrases, video_names, content_groups, image_sets,
                    chat_id=chat_id,
                    _seen_sets=next_seen, _depth=_depth + 1,
                    _redact_set_phrases=_redact_set_phrases,
                )
                redact = bool(_redact_set_phrases(set_row)) if (_redact_set_phrases and set_row is not None) else False
                parts.insert(0, image_set_service.describe_set(
                    set_row, img_set_part, redact_phrases=redact, describe_subspec=sub_fn,
                    chat_id=chat_id,
                ))
    attr_raw = take("attr_filter")
    if attr_raw is not None:
        if not named:
            parts.append("attribute filter")
        else:
            try:
                clauses = json.loads(attr_raw) if isinstance(attr_raw, str) else attr_raw
                for c in (clauses or []):
                    if not isinstance(c, dict) or not c.get("axis"):
                        continue
                    ax = str(c["axis"])
                    op = str(c.get("op") or "in")
                    vals = [str(v) for v in (c.get("values") or [])]
                    if op == "missing":
                        parts.append(f"{ax} untagged")
                    elif op == "present":
                        parts.append(f"{ax} tagged")
                    elif op == "not_in":
                        parts.append(f"{ax} not {'/'.join(vals)}")
                    elif op == "all":
                        parts.append(f"{ax} has all of {', '.join(vals)}")
                    else:
                        parts.append(f"{ax} = {' or '.join(vals)}")
            except (TypeError, ValueError):
                parts.append("attribute filter")
    attr_stale = take("attr_stale")
    if attr_stale is not None:
        parts.append("stale attributes" if attr_stale else "fresh attributes")
    parts += [f"{k}: {v}" for k, v in sorted(rest.items())]
    out = " · ".join(parts) or "all images"
    return _cap_filter_label(out) if _depth == 0 else out


async def _lookup_filter_names(
    db: AsyncSession, dataset_id: str, specs: list[dict],
) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, tuple[int, str, str | None]], dict]:
    """Batch-load human-readable names referenced by `specs` (labels, look-for runs,
    videos, content groups, and fixed image sets — plus nested recipe specs) within
    `dataset_id`."""
    from backend.services import image_set_service

    set_ids: set[str] = {str(spec["image_set"]) for spec in specs if spec.get("image_set")}
    image_sets = await image_set_service.get_sets_recursive(db, dataset_id, set_ids) if set_ids else {}

    all_specs: list[dict] = list(specs)
    for set_row in image_sets.values():
        all_specs.extend(image_set_service.collect_recipe_specs(set_row))

    label_ids: set[str] = set()
    run_ids: set[str] = set()
    video_ids: set[str] = set()
    group_ids: set[str] = set()
    for spec in all_specs:
        if spec.get("label_filter"):
            try:
                label_ids.update(str(i) for i in json.loads(spec["label_filter"]))
            except (TypeError, ValueError):
                pass
        if spec.get("look_for_run"):
            run_ids.add(str(spec["look_for_run"]))
        if spec.get("source_video_id"):
            video_ids.add(str(spec["source_video_id"]))
        if spec.get("content_group"):
            group_ids.add(str(spec["content_group"]))
    label_names: dict[str, str] = {}
    if label_ids:
        from backend.models import Label

        label_names = dict((await db.execute(select(Label.id, Label.name).where(Label.id.in_(label_ids)))).all())
    run_phrases: dict[str, str] = {}
    if run_ids:
        from backend.models import LookForRun

        run_phrases = dict((await db.execute(
            select(LookForRun.id, LookForRun.phrase).where(
                LookForRun.id.in_(run_ids), LookForRun.dataset_id == dataset_id))).all())
    video_names: dict[str, str] = {}
    if video_ids:
        from backend.models import Video

        video_names = {
            vid: base_name(fn or "") for vid, fn in (await db.execute(
                select(Video.id, Video.filename).where(
                    Video.id.in_(video_ids), Video.dataset_id == dataset_id))).all()
        }
    content_groups: dict[str, tuple[int, str, str | None]] = {}
    if group_ids:
        from backend.models.content_groups import ContentGroup, ContentGrouping

        rows = (await db.execute(
            select(ContentGroup.id, ContentGroup.index, ContentGroup.kind, ContentGroup.name)
            .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
            .where(ContentGroup.id.in_(group_ids), ContentGrouping.dataset_id == dataset_id)
        )).all()
        content_groups = {gid: (idx, kind, name) for gid, idx, kind, name in rows}
    return label_names, run_phrases, video_names, content_groups, image_sets


async def describe_filter_for_db(
    db: AsyncSession, dataset_id: str, spec: dict, *, chat_id: str | None = None,
) -> str:
    """Resolve names in `spec` from the DB and return Crucible's full human description.

    Pass `chat_id` when describing for a specific chat so per-chat example image numbers
    in a set's recipe are shown only inside the chat that created that set."""
    label_names, run_phrases, video_names, content_groups, image_sets = await _lookup_filter_names(
        db, dataset_id, [spec]
    )
    return describe_filter(
        spec, label_names, run_phrases, video_names, content_groups, image_sets,
        chat_id=chat_id,
    )


async def describe_filter_for_model(
    db: AsyncSession, chat_id: str, dataset_id: str, spec: dict, privacy: dict[str, bool],
) -> str:
    """Crucible's privacy-safe words for a filter shown to the model in a tool result.

    Leaves out folder, label, video, content-group, and custom-license names (matching
    `describe_filter` without `label_names`), while still expanding an `image_set`'s
    recipe and redacting another chat's phrases when `identity` is off."""
    if not spec.get("image_set"):
        return describe_filter(spec)
    from backend.services import image_set_service

    image_sets = await image_set_service.get_sets_recursive(db, dataset_id, [str(spec["image_set"])])
    return describe_filter(
        spec,
        image_sets=image_sets,
        chat_id=chat_id,
        _redact_set_phrases=lambda row: bool(
            not privacy.get("identity")
            and (getattr(row, "kind", None) == "quota_set" or getattr(row, "chat_id", None) != chat_id)
        ),
    )


async def _run_belongs_to_chat(db: AsyncSession, chat_id: str, dataset_id: str, run_id: str) -> bool:
    """True only when `run_id` was started by an action of `chat_id` (same ownership check
    as `analyst_context/activity_sections.py::_look_for_lines`, guarding against reused integer action ids)."""
    from backend.models import ChatAction, ChatMessage, LookForRun

    hit = await db.scalar(
        select(LookForRun.id)
        .join(ChatAction, ChatAction.id == LookForRun.chat_action_id)
        .join(ChatMessage, ChatMessage.id == ChatAction.message_id)
        .where(
            LookForRun.id == run_id,
            LookForRun.dataset_id == dataset_id,
            ChatMessage.chat_id == chat_id,
            ChatAction.action == "look_for",
            func.json_extract(ChatAction.result, "$.look_for_run_id") == LookForRun.id,
        )
    )
    return hit is not None


async def _describe_filter_for_privacy_inner(
    db: AsyncSession,
    chat_id: str,
    dataset_id: str,
    spec: dict,
    privacy: dict[str, bool],
    *,
    preloaded: tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, tuple[int, str, str | None]], dict],
    seen_sets: frozenset[str],
    depth: int,
    run_own_cache: dict[str, bool],
    cg_cat_cache: dict[str, str | None],
    memo: dict[tuple[str, int], str],
) -> str:
    spec_key = json.dumps(spec, sort_keys=True, separators=(",", ":"))
    sid_for_memo = str(spec["image_set"]) if spec.get("image_set") else None
    memo_key = (spec_key, depth)
    if sid_for_memo not in seen_sets and memo_key in memo:
        return memo[memo_key]

    label_names, run_phrases, video_names, content_groups, image_sets = preloaded
    local_run_phrases = run_phrases
    local_content_groups = content_groups
    # Redact individual fields whose category is off before passing to describe_filter.
    safe_spec = dict(spec)
    set_desc: str | None = None
    if safe_spec.get("image_set"):
        from backend.services import image_set_service

        sid = str(safe_spec.pop("image_set"))
        part = safe_spec.pop("image_set_part", None)
        set_row = image_sets.get(sid)
        if sid in seen_sets or depth >= MAX_SET_DESCRIBE_DEPTH:
            set_desc = image_set_service.describe_set_brief(set_row, part)
        else:
            redact_phrases = bool(
                set_row is not None
                and not privacy.get("identity")
                and (set_row.kind == "quota_set" or set_row.chat_id != chat_id)
            )
            sub_rendered: dict[str, str] = {}
            if set_row is not None:
                next_seen = seen_sets | {sid}
                for sub in image_set_service.collect_recipe_specs(set_row):
                    key = json.dumps(sub, sort_keys=True, separators=(",", ":"))
                    if key not in sub_rendered:
                        sub_rendered[key] = await _describe_filter_for_privacy_inner(
                            db, chat_id, dataset_id, sub, privacy,
                            preloaded=preloaded,
                            seen_sets=next_seen,
                            depth=depth + 1,
                            run_own_cache=run_own_cache,
                            cg_cat_cache=cg_cat_cache,
                            memo=memo,
                        )
            set_desc = image_set_service.describe_set(
                set_row,
                part,
                redact_phrases=redact_phrases,
                describe_subspec=lambda s: sub_rendered.get(json.dumps(s, sort_keys=True, separators=(",", ":")), ""),
                chat_id=chat_id,
            )
    search_redacted = False
    if safe_spec.get("search") is not None and not (privacy.get("file_names") and privacy.get("captions")):
        safe_spec.pop("search", None)
        search_redacted = True
    subfolder_redacted = False
    if safe_spec.get("subfolder") is not None and not privacy.get("file_names"):
        safe_spec.pop("subfolder", None)
        subfolder_redacted = True
    video_redacted = False
    if safe_spec.get("source_video_id") and not privacy.get("file_names"):
        safe_spec.pop("source_video_id", None)
        video_redacted = True
    attr_redacted = False
    if safe_spec.get("attr_filter") is not None and not privacy.get("identity"):
        safe_spec.pop("attr_filter", None)
        attr_redacted = True
    tags_redacted: list[str] = []
    if not privacy.get("tags"):
        if safe_spec.pop("label_filter", None) is not None:
            lmatch = safe_spec.pop("label_match", None)
            tags_redacted.append("with all the labels given" if lmatch == "all" else "with the labels given")
        if safe_spec.pop("detection_label", None) is not None:
            tags_redacted.append("with matching detection")
        if safe_spec.pop("detection_label_exact", None) is not None:
            tags_redacted.append("with the detection class given")
    if safe_spec.get("license_filter") and not privacy.get("sources"):
        # Replace custom licenses with a redacted marker while keeping built-in vocabulary ids.
        try:
            items = json.loads(safe_spec["license_filter"])
            kept = []
            had_custom = False
            for x in items:
                norm = licenses.normalize_license(x) or x
                if norm in licenses.LICENSE_IDS:
                    kept.append(norm)
                else:
                    had_custom = True
            if had_custom:
                safe_spec.pop("license_filter", None)
                words = [licenses.LICENSES[k].label for k in kept] + ["a custom license"]
                tags_redacted.append("license " + " or ".join(words))
        except (TypeError, ValueError):
            safe_spec.pop("license_filter", None)
    if safe_spec.get("look_for_run"):
        rid = str(safe_spec["look_for_run"])
        if not privacy.get("identity"):
            if rid not in run_own_cache:
                run_own_cache[rid] = await _run_belongs_to_chat(db, chat_id, dataset_id, rid)
            if not run_own_cache[rid]:
                local_run_phrases = {}
    if safe_spec.get("content_group"):
        gid = str(safe_spec["content_group"])
        info = local_content_groups.get(gid)
        if info is not None:
            idx, kind, gname = info
            if kind == "custom" and not privacy.get("identity"):
                local_content_groups = {gid: (idx, kind, None)}
            elif kind == "auto" and gname:
                if gid not in cg_cat_cache:
                    from backend.models.content_groups import ContentGroup

                    cg_cat_cache[gid] = await db.scalar(select(ContentGroup.category).where(ContentGroup.id == gid))
                needed = "tags" if cg_cat_cache[gid] == "Tags" else "captions"
                if not privacy.get(needed):
                    local_content_groups = {gid: (idx, kind, None)}
    desc = describe_filter(
        safe_spec, label_names, local_run_phrases, video_names, local_content_groups,
        _depth=depth + 1,
    )
    extra: list[str] = []
    if search_redacted:
        extra.append("matching a search query")
    if subfolder_redacted:
        extra.append("in the subfolder given")
    if video_redacted:
        extra.append("frames from the video given")
    if attr_redacted:
        extra.append("attribute filter")
    extra.extend(tags_redacted)
    parts_out: list[str] = []
    if set_desc:
        parts_out.append(set_desc)
    if desc != "all images":
        parts_out.append(desc)
    parts_out.extend(extra)
    out = " · ".join(parts_out) or "all images"
    if sid_for_memo not in seen_sets:
        memo[memo_key] = out
    return out


async def describe_filter_for_privacy(
    db: AsyncSession,
    chat_id: str,
    dataset_id: str,
    spec: dict,
    privacy: dict[str, bool],
    *,
    _seen_sets: frozenset[str] = frozenset(),
    _depth: int = 0,
) -> str:
    """Describe `spec` for earlier history turns, redacting any category currently OFF in
    `privacy` so tightening privacy or switching to a billed provider never leaks
    DB-resolved names or dataset text from an earlier attached filter."""
    preloaded = await _lookup_filter_names(db, dataset_id, [spec])
    out = await _describe_filter_for_privacy_inner(
        db, chat_id, dataset_id, spec, privacy,
        preloaded=preloaded,
        seen_sets=_seen_sets,
        depth=_depth,
        run_own_cache={},
        cg_cat_cache={},
        memo={},
    )
    return _cap_filter_label(out) if _depth == 0 else out


async def attached_filter_categories(
    db: AsyncSession,
    chat_id: str,
    dataset_id: str,
    spec: dict,
    *,
    _seen_sets: frozenset[str] = frozenset(),
    _visited: set[str] | None = None,
) -> set[str]:
    """Every privacy category whose data appears in an explicitly attached gallery filter
    (including `numbers` for the live match count). Used by `analyst_context` to compute
    `filter_privacy_warnings` and mark `ContextManifest` so history withholding tracks
    everything a pending filter sent."""
    cats: set[str] = {"numbers"}
    visited = _visited if _visited is not None else set(_seen_sets)
    if spec.get("image_set"):
        from backend.services import image_set_service

        sid = str(spec["image_set"])
        if sid not in visited:
            image_sets = await image_set_service.get_sets_recursive(db, dataset_id, [sid])
            stack = [sid]
            while stack:
                cur = stack.pop()
                if cur in visited:
                    continue
                visited.add(cur)
                set_row = image_sets.get(cur)
                if set_row is None:
                    continue
                cats.update(str(c) for c in (set_row.privacy_categories or []) if c)
                if set_row.chat_id != chat_id:
                    cats.add("identity")
                for sub in image_set_service.collect_recipe_specs(set_row):
                    sub_sid = sub.get("image_set")
                    if sub_sid and str(sub_sid) not in visited:
                        stack.append(str(sub_sid))
                    sub_without_set = {
                        k: v for k, v in sub.items()
                        if k not in ("image_set", "image_set_part")
                    }
                    if sub_without_set:
                        cats |= await attached_filter_categories(
                            db, chat_id, dataset_id, sub_without_set, _visited=visited,
                        )
    if spec.get("search") is not None:
        cats.update(("file_names", "captions"))
    if spec.get("subfolder") is not None:
        cats.add("file_names")
    if spec.get("source_video_id"):
        cats.add("file_names")
    if spec.get("label_filter") is not None or spec.get("detection_label") is not None \
            or spec.get("detection_label_exact") is not None:
        cats.add("tags")
    if spec.get("license_filter"):
        try:
            items = json.loads(spec["license_filter"])
            if any(isinstance(x, str) and (licenses.normalize_license(x) or x) not in licenses.LICENSE_IDS
                   for x in items):
                cats.add("sources")
        except (TypeError, ValueError):
            pass
    if spec.get("content_group"):
        from backend.models.content_groups import ContentGroup, ContentGrouping

        row = (await db.execute(
            select(ContentGroup.kind, ContentGroup.category, ContentGroup.name)
            .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
            .where(ContentGroup.id == str(spec["content_group"]), ContentGrouping.dataset_id == dataset_id)
        )).first()
        if row is not None:
            kind, category, name = row
            if kind == "custom":
                cats.add("identity")
            elif kind == "auto" and name:
                cats.add("tags" if category == "Tags" else "captions")
    if spec.get("look_for_run"):
        rid = str(spec["look_for_run"])
        if not await _run_belongs_to_chat(db, chat_id, dataset_id, rid):
            cats.add("identity")
    if spec.get("attr_filter") is not None:
        cats.add("identity")
    return cats


async def missing_filter_target(
    db: AsyncSession, dataset_id: str, spec: dict,
) -> str | None:
    """Return the first dataset-scoped key in `spec` (`content_group`, `look_for_run`,
    or `source_video_id`) whose referenced record no longer exists in `dataset_id`, or
    `None` when every referenced record is live."""
    if spec.get("content_group"):
        from backend.models.content_groups import ContentGroup, ContentGrouping

        gid = await db.scalar(
            select(ContentGroup.id)
            .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
            .where(
                ContentGroup.id == str(spec["content_group"]),
                ContentGrouping.dataset_id == dataset_id,
            )
            .limit(1)
        )
        if gid is None:
            return "content_group"
    if spec.get("look_for_run"):
        from backend.models import LookForRun

        rid = await db.scalar(
            select(LookForRun.id)
            .where(
                LookForRun.id == str(spec["look_for_run"]),
                LookForRun.dataset_id == dataset_id,
            )
            .limit(1)
        )
        if rid is None:
            return "look_for_run"
    if spec.get("source_video_id"):
        from backend.models import Video

        vid = await db.scalar(
            select(Video.id)
            .where(
                Video.id == str(spec["source_video_id"]),
                Video.dataset_id == dataset_id,
            )
            .limit(1)
        )
        if vid is None:
            return "source_video_id"
    if spec.get("image_set"):
        from backend.models import ChatImageSet

        sid = await db.scalar(
            select(ChatImageSet.id)
            .where(
                ChatImageSet.id == str(spec["image_set"]),
                ChatImageSet.dataset_id == dataset_id,
            )
            .limit(1)
        )
        if sid is None:
            return "image_set"
    return None


async def check_attachable_filter(
    db: AsyncSession, dataset_id: str, spec, *, strict: bool = True,
) -> tuple[dict | None, bool]:
    """Validate and canonicalize a `FilterSpec` attached to a chat message. Returns
    `(canonical_dict | None, dropped)`. `None` returns `(None, False)`. A non-null spec
    that canonicalizes to empty (e.g. a blank score-filter row or default-only keys) is
    dropped on preview (`strict=False` -> `(None, True)`) and ignored on send. When a
    referenced dataset-scoped record (video, look-for run, content group) no longer exists
    in `dataset_id`, raises 422 if `strict` else returns `(None, True)`."""
    from fastapi import HTTPException

    from backend.schemas.health import SCORE_FIELDS
    from backend.utils import ALLOWED_FLAG_KEYS

    if spec is None:
        return None, False
    raw = spec.model_dump(exclude_none=True) if hasattr(spec, "model_dump") else dict(spec)
    canon = canonicalize_filter(raw)
    if not canon:
        return None, (not strict and bool(raw))
    if canon.get("quality_flag") is not None and canon["quality_flag"] not in ALLOWED_FLAG_KEYS:
        if strict:
            raise HTTPException(422, f"Unknown quality flag: {canon['quality_flag']}")
        return None, True
    if canon.get("score_field") is not None and canon["score_field"] not in SCORE_FIELDS:
        if strict:
            raise HTTPException(422, f"Unknown score field: {canon['score_field']}")
        return None, True
    missing = await missing_filter_target(db, dataset_id, canon)
    if missing is not None:
        if strict:
            msgs = {
                "source_video_id": "The attached filter refers to a video that is no longer in this dataset.",
                "look_for_run": "The attached filter refers to a look-for run that is no longer in this dataset.",
                "content_group": "The attached filter's content group was replaced by a regroup.",
                "image_set": "The attached filter refers to an image set that is no longer available.",
            }
            raise HTTPException(422, msgs[missing])
        return None, True
    return canon, False


# --- For the page ------------------------------------------------------------------------


async def chat_refs(db: AsyncSession, chat_id: str, dataset_id: str) -> dict:
    """Every number the chat gave out, resolved for the page's chips: an image's id and
    file name (None for one no longer in the dataset), a filter's spec and words."""
    rows = (await db.execute(
        select(ChatRef).where(ChatRef.chat_id == chat_id).order_by(ChatRef.kind, ChatRef.n)
    )).scalars().all()
    image_keys = [r.key for r in rows if r.kind == "image"]
    names: dict[str, str] = {}
    if image_keys:
        names = {
            i: base_name(f or "") for i, f in (await db.execute(
                select(Image.id, Image.filename).where(Image.id.in_(image_keys), Image.dataset_id == dataset_id)
            )).all()
        }
    filter_specs = [r.filter_spec or {} for r in rows if r.kind == "filter"]
    label_names, run_phrases, video_names, content_groups, image_sets = (
        await _lookup_filter_names(db, dataset_id, filter_specs)
        if filter_specs else ({}, {}, {}, {}, {})
    )
    images, filters = [], []
    for r in rows:
        if r.kind == "image":
            known = r.key in names
            images.append({"n": r.n, "image_id": r.key if known else None, "file_name": names.get(r.key)})
        elif r.kind == "filter":
            spec = r.filter_spec or {}
            cg_id = spec.get("content_group")
            replaced = bool(cg_id and str(cg_id) not in content_groups)
            set_id = spec.get("image_set")
            is_set = bool(set_id)
            gone = bool(set_id and str(set_id) not in image_sets)
            filters.append({
                "n": r.n,
                "spec": spec,
                "label": describe_filter(
                    spec, label_names, run_phrases, video_names, content_groups, image_sets,
                    chat_id=chat_id,
                ),
                "replaced": replaced,
                "is_set": is_set,
                "gone": gone,
            })
    return {"images": images, "filters": filters}

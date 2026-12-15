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
import json

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import ChatRef, Image
from backend.services.analyst_context import base_name


def filter_key(spec: dict) -> str:
    """A filter's identity: its set keys as canonical JSON, so the same filter written in
    another order gets the same number."""
    return json.dumps(spec, sort_keys=True, separators=(",", ":"))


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
    key = filter_key(spec)
    n = await db.scalar(select(ChatRef.n).where(
        ChatRef.chat_id == chat_id, ChatRef.kind == "filter", ChatRef.key == key))
    if n is not None:
        return int(n)
    n = await _next(db, chat_id, "filter")
    db.add(ChatRef(chat_id=chat_id, kind="filter", n=n, key=key, filter_spec=spec))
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
        ChatRef.chat_id == chat_id, ChatRef.kind == "image", ChatRef.n.in_(want)))).tuples().all())
    keys = [rows[n] for n in want if n in rows]
    live = set((await db.execute(select(Image.id).where(
        Image.id.in_(keys), Image.dataset_id == dataset_id))).scalars().all()) if keys else set()
    return [(n, rows[n]) for n in want if n in rows and rows[n] in live]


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


def _score_name(field: str | None) -> str:
    return (field or "aesthetic_score").removesuffix("_score").replace("_", " ")


def describe_filter(spec: dict, label_names: dict[str, str] | None = None,
                    run_phrases: dict[str, str] | None = None) -> str:
    """Crucible's own words for a filter, for the tool result and the chip: "captioned ·
    short side under 768 px". Written from the spec, never by the model, so a chip says
    what it opens. A key this does not know is shown as itself rather than dropped.

    With `label_names` (label id -> name) the words name the subfolder, labels and
    detection class, for the chip the user reads. Without, they do not: the tool result's
    words go out as numbers, and those names are file names and tags."""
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
    side = take("short_side_max")
    if side is not None:
        parts.append(f"short side under {side} px")
    flag = take("quality_flag")
    if flag is not None:
        parts.append(f"flagged {flag}")
    # As the filter builder reads them: `score_is_null` counts only when true, and then
    # `max_score_lt` is ignored.
    field = take("score_field")
    is_null, below = take("score_is_null"), take("max_score_lt")
    if is_null is True:
        parts.append(f"no {_score_name(field)} score")
    elif below is not None:
        parts.append(f"{_score_name(field)} score under {below:g}")
    stale = take("scores_stale")
    if stale is not None:
        parts.append("scores out of date" if stale else "scores up to date")
    missing = take("license_missing")
    if missing is not None:
        parts.append("no licence" if missing else "has a licence")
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
    ids = take("label_filter")
    if ids is not None:
        try:
            listed = [str(i) for i in json.loads(ids)]
        except (TypeError, ValueError):
            listed = []
        if not named:
            parts.append("with the labels given")
        else:
            words = [f'"{label_names.get(i, "a deleted label")}"' for i in listed]
            parts.append("labelled " + " or ".join(words) if words else "labelled")
    detected = take("detection_label_exact")
    if detected is not None:
        parts.append(f'detected "{detected}"' if named else "with the detection class given")
    # A look-for run (batch G): the phrase is on the run, not the spec, so the words name
    # the run's answer only; the page's chip and G2c's context say which run.
    run = take("look_for_run")
    answer = take("look_for_answer")
    if run is not None:
        # The chip names the phrase, from the run (`run_phrases`, the page's words); the
        # tool result does not need it, since the context lists each run with its number.
        phrase = (run_phrases or {}).get(run) if named else None
        what = f'looking for "{phrase}"' if phrase else "a look-for run"
        parts.append(f"answered no by {what}" if answer == "no" else f"found by {what}")
    parts += [f"{k}: {v}" for k, v in sorted(rest.items())]
    return " · ".join(parts) or "all images"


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
    label_ids: set[str] = set()
    for r in rows:
        if r.kind == "filter" and (r.filter_spec or {}).get("label_filter"):
            try:
                label_ids.update(str(i) for i in json.loads(r.filter_spec["label_filter"]))
            except (TypeError, ValueError):
                pass
    label_names: dict[str, str] = {}
    if label_ids:
        from backend.models import Label

        label_names = dict((await db.execute(select(Label.id, Label.name).where(Label.id.in_(label_ids)))).all())
    run_ids = {str(r.filter_spec["look_for_run"]) for r in rows
               if r.kind == "filter" and (r.filter_spec or {}).get("look_for_run")}
    run_phrases: dict[str, str] = {}
    if run_ids:
        from backend.models import LookForRun

        run_phrases = dict((await db.execute(
            select(LookForRun.id, LookForRun.phrase).where(LookForRun.id.in_(run_ids)))).all())
    images, filters = [], []
    for r in rows:
        if r.kind == "image":
            known = r.key in names
            images.append({"n": r.n, "image_id": r.key if known else None, "file_name": names.get(r.key)})
        elif r.kind == "filter":
            spec = r.filter_spec or {}
            filters.append({"n": r.n, "spec": spec, "label": describe_filter(spec, label_names, run_phrases)})
    return {"images": images, "filters": filters}

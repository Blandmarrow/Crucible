"""The numbers a chat gives images and filters (M12 follow-up batch B).

A model names an image or a filter by a number the server gave it, `[[image:12]]` or
`[[filter:3]]`, never by a path, an id or a filter of its own: the same rule note numbers
and finding ids follow. A tool numbers what it shows (`number_images`, `number_filter`);
the reply cites the number; the page turns it into a chip (`chat_refs`); and a later
action or tool resolves it back (`resolve_image`).

**Per chat, not per reply.** History carries a reply's text but never its tool results,
so a number must keep its meaning for the rest of the chat. Each kind counts from 1, and
the same image or filter keeps its number. A number the chat never gave out resolves to
nothing, so a model cannot reach an image by guessing.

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
    Flushed, not committed: the tool loop commits the numbers with the call's row, so a
    reply deleted mid-turn leaves none behind."""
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


def describe_filter(spec: dict) -> str:
    """Crucible's own words for a filter, for the tool result and the chip: "captioned ·
    short side under 768 px". Written from the spec, never by the model, so a chip says
    what it opens. A key this does not know is shown as itself rather than dropped."""
    parts: list[str] = []
    rest = dict(spec)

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
    field = take("score_field")
    is_null, below = take("score_is_null"), take("max_score_lt")
    if is_null is not None:
        parts.append(f"no {_score_name(field)} score" if is_null else f"has a {_score_name(field)} score")
    if below is not None:
        parts.append(f"{_score_name(field)} score under {below:g}")
    if field is not None and is_null is None and below is None:
        parts.append(f"by {_score_name(field)} score")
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
    images, filters = [], []
    for r in rows:
        if r.kind == "image":
            known = r.key in names
            images.append({"n": r.n, "image_id": r.key if known else None, "file_name": names.get(r.key)})
        elif r.kind == "filter":
            spec = r.filter_spec or {}
            filters.append({"n": r.n, "spec": spec, "label": describe_filter(spec)})
    return {"images": images, "filters": filters}

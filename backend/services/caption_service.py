import asyncio
import logging
import re
import time
from collections.abc import Callable, Iterable

from backend.utils import compile_user_regex, regex_sub_deadline

logger = logging.getLogger(__name__)

_REGEX_TIMEOUT = 30.0  # seconds; total budget per batch, enforced by the regex engine

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models import Image
from backend.services.caption_hygiene import sync_negation_flag
from backend.services.image_scope import flag_exclusions
from backend.utils import chunked, normalize_subfolder


def _maybe_clear_ai_artifact(img: Image, caption_text: str | None) -> None:
    """Clear the ``has_ai_artifacts`` flag when a caption becomes empty.

    ``has_ai_artifacts`` describes cruft in the caption text (thinking blocks,
    hedging phrases), so an empty caption can't have artifacts. No-op unless the
    flag is actually set. Copies the JSON dict before mutating per the
    never-mutate-in-place invariant.
    """
    if caption_text and caption_text.strip():
        return
    if img.quality_flags and img.quality_flags.get("has_ai_artifacts"):
        flags = dict(img.quality_flags)
        flags["has_ai_artifacts"] = False
        img.quality_flags = flags


# --- Literal caption edits ---------------------------------------------------------------
# Shared by the Bulk Edit page's "Whole words only" and the analyst's caption-edit actions
# (decision 21's batch E amendment). Every pattern here is hardcoded or an `re.escape`d
# literal, so stdlib `re` is safe: none can backtrack (CLAUDE.md § Key invariants).

# A run of commas with nothing but spaces between them, as a deletion leaves ("a, , b").
_EMPTY_SEGMENTS = re.compile(r",(?:\s*,)+")
_SPACE_BEFORE_COMMA = re.compile(r"\s+,")
# A comma left just before closing punctuation ("a cat, ." once "dog" goes).
_COMMA_BEFORE_STOP = re.compile(r",\s*(?=[.!?;:])")
_EDGE_COMMAS = re.compile(r"^[\s,]+|[\s,]+$")


def tidy_caption(text: str) -> str:
    """Collapse runs of whitespace, empty comma segments and commas at either end, as a
    deletion leaves them, in one line of text. A comma inside a number ("1,000") is
    untouched: only commas with nothing between them go. Each run of spaces is cut to
    one first, so the edge pattern only ever meets short runs and stays linear."""
    text = " ".join(text.split())
    text = _SPACE_BEFORE_COMMA.sub(",", text)
    text = _EMPTY_SEGMENTS.sub(",", text)
    text = _COMMA_BEFORE_STOP.sub("", text)
    return _EDGE_COMMAS.sub("", text)


def _word_pattern(old: str) -> re.Pattern:
    """`old` as a whole word, literally: an edge that is a word character must not touch
    another one, so "cat" never matches inside "category". An edge that is not ("(red)")
    needs no boundary."""
    left = r"(?<!\w)" if re.match(r"\w", old[0]) else ""
    right = r"(?!\w)" if re.match(r"\w", old[-1]) else ""
    return re.compile(left + re.escape(old) + right)


def replace_words(text: str, old: str, new: str) -> str:
    """`text` with every whole-word, case-sensitive `old` replaced by `new` taken
    literally (a callable, so nothing in `new` is read as a template). Only a line that
    held a match is tidied, so a multi-line caption keeps its other lines and its line
    breaks as they were; a caption with no match comes back unchanged, byte for byte."""
    if not old or not text or old not in text:
        return text
    pattern = _word_pattern(old)
    lines = text.split("\n")
    changed = False
    for i, line in enumerate(lines):
        out, n = pattern.subn(lambda _m: new, line)
        if n:
            lines[i], changed = tidy_caption(out), True
    return "\n".join(lines) if changed else text


def _is_tag_like(text: str) -> bool:
    # Imported here: `similar_captions_service` imports `dataset_service`, which imports
    # this module. The health report's own test of a tag-style caption (ruling 4).
    from backend.services.similar_captions_service import is_tag_like

    return is_tag_like(text)


def _tag_style(text: str) -> bool:
    """Tag-style and on one line. A multi-line caption takes the prose path, which keeps
    its lines: splitting on commas alone glued tags across a line break (the Opus review
    of E2)."""
    return "\n" not in text.strip() and _is_tag_like(text)


def _tags(text: str) -> list[str]:
    return [t.strip() for t in text.split(",") if t.strip()]


def remap_tags(text: str, mapping: dict[str, str]) -> str:
    """Each comma-separated tag swapped through `mapping` (whole tags, case-sensitive),
    a tag that maps onto one already kept dropped, joined with ", ". The Consolidate Tags
    apply and `merge_tag` share it."""
    seen: set[str] = set()
    out: list[str] = []
    for t in _tags(text):
        m = mapping.get(t, t)
        if m not in seen:
            seen.add(m)
            out.append(m)
    return ", ".join(out)


def merge_tag(text: str, old: str, new: str) -> str:
    """A tag-style caption with the whole tag `old` swapped for `new`, never twice; a prose
    caption, or one without the tag, comes back unchanged (ruling 4)."""
    if not text or old not in text or not _tag_style(text) or old not in _tags(text):
        return text
    return remap_tags(text, {old: new})


def add_trigger(text: str, word: str) -> str:
    """`word` first (ruling 5). An uncaptioned image is skipped: a caption of the word
    alone would take it out of the uncaptioned count. A caption that has the word as a
    comma-separated part further back, tag-style or prose ("a woman in a park, zxc"), has
    it moved to the front, not doubled; one where it is first already comes back
    unchanged. Case matters."""
    if not text.strip():
        return text
    if _tag_style(text):
        tags = _tags(text)
        if tags[0] == word:
            return text
        return ", ".join([word] + [t for t in tags if t != word])
    if text.split(",", 1)[0].strip() == word or _word_pattern(word).match(text.lstrip()):
        return text
    # Moved from further back, line by line: the part goes with its comma, and only a line
    # that held it is tidied, so the other lines stay as they were.
    lines, moved = text.split("\n"), False
    for i, line in enumerate(lines):
        parts = line.split(",")
        kept = [p for p in parts if p.strip() != word]
        if len(kept) != len(parts):
            lines[i], moved = tidy_caption(",".join(kept)), True
    return f"{word}, " + ("\n".join(lines).lstrip() if moved else text)


def remove_trigger(text: str, word: str) -> str:
    """`word` gone wherever it stands (ruling 5): as a whole tag from a tag-style caption,
    as a whole word from prose, and the commas tidied."""
    if not text or word not in text:
        return text
    if _tag_style(text):
        tags = _tags(text)
        kept = [t for t in tags if t != word]
        return ", ".join(kept) if len(kept) != len(tags) else text
    return replace_words(text, word, "")


def apply_imported_caption(img: Image, text: str, *, captioned_by: str = "import") -> None:
    """Assign an imported or generated caption onto an ORM ``Image`` row and sync its flags.

    Preserves the ORM assignment on ``img.caption_text`` (so SQLAlchemy's
    ``caption_token_count`` and ``caption_hash`` listeners fire), stamps
    ``captioned_by`` / ``captioned_at``, and syncs ``quality_flags["has_negations"]``.
    """
    img.caption_text = text
    img.captioned_by = captioned_by
    img.captioned_at = utcnow()
    sync_negation_flag(img, text)


def apply_caption_edits(
    images: Iterable[Image], transform: Callable[[Image], str | None],
) -> list[tuple[Image, str, str]]:
    """Run `transform` over each image and write the captions it changes, as every
    bulk caption writer must: the text, `captioned_at`, and the AI-artifact flag cleared
    on an emptied caption. Returns `(image, before, after)` for each change. Writes no
    sidecar and never commits: the caller writes the sidecars (`_write_sidecars_async`)
    before its own commit. A `None` or unchanged result leaves the image alone."""
    changes: list[tuple[Image, str, str]] = []
    now = utcnow()
    for img in images:
        before = img.caption_text or ""
        after = transform(img)
        if after is None or after == before:
            continue
        img.caption_text = after
        img.captioned_at = now
        _maybe_clear_ai_artifact(img, after)
        sync_negation_flag(img, after)
        changes.append((img, before, after))
    return changes


async def get_caption(db: AsyncSession, image_id: str) -> dict:
    img = await db.get(Image, image_id)
    if not img:
        return {}
    return {
        "image_id": image_id,
        "caption_text": img.caption_text,
        "caption_style": img.caption_style,
        "captioned_by": img.captioned_by,
    }


async def set_caption(
    db: AsyncSession,
    image_id: str,
    caption_text: str,
    caption_style: str = "",
    captioned_by: str = "manual",
    has_ai_artifacts: bool | None = None,
) -> str | None:
    img = await db.get(Image, image_id)
    if not img:
        return None

    img.caption_text = caption_text
    img.caption_style = caption_style
    img.captioned_by = captioned_by
    img.captioned_at = utcnow()

    if not (caption_text and caption_text.strip()):
        # Removing the caption unmarks a previously flagged image.
        _maybe_clear_ai_artifact(img, caption_text)
    elif has_ai_artifacts is not None:
        flags = dict(img.quality_flags or {})
        flags["has_ai_artifacts"] = has_ai_artifacts
        img.quality_flags = flags
    sync_negation_flag(img, caption_text)

    await asyncio.get_running_loop().run_in_executor(
        None, _write_txt_sidecar, img.file_path, caption_text
    )
    await db.commit()
    return img.dataset_id


async def bulk_edit_captions(
    db: AsyncSession,
    dataset_id: str,
    operation: str,
    text: str,
    replacement: str = "",
    use_regex: bool = False,
    image_ids: list[str] | None = None,
    quality_flags: list[str] | None = None,
    subfolder: str | None = None,
    whole_word: bool = False,
) -> dict:
    query = select(Image).where(Image.dataset_id == dataset_id)
    if image_ids is None and subfolder is not None:
        query = query.where(Image.subfolder == normalize_subfolder(subfolder))
    exclusions = flag_exclusions(quality_flags)
    if exclusions:
        query = query.where(and_(*exclusions))

    if image_ids is not None:
        # An empty list selects nothing (no chunks); a long one is chunked under
        # SQLite's bind limit.
        images = []
        for chunk in chunked(list(dict.fromkeys(image_ids))):
            images.extend((await db.execute(query.where(Image.id.in_(chunk)))).scalars().all())
    else:
        images = (await db.execute(query)).scalars().all()

    affected = 0
    skipped = 0

    # Regex remove/find_replace: `regex` bounds a catastrophic pattern from inside the
    # engine and releases the GIL, so the thread offload is real concurrency.
    if use_regex and operation in ("remove", "find_replace"):
        # An invalid pattern raises `regex_error` to the router, which answers 400.
        # Swallowing it here reported "nothing matched" for a pattern that never
        # ran (GPT-031), indistinguishable from a valid one that matched nothing.
        compiled = compile_user_regex(text)

        repl = "" if operation == "remove" else replacement
        items = [(img.id, img.caption_text or "") for img in images]

        def _apply_regex(batch: list[tuple[str, str]]) -> dict[str, str]:
            deadline = time.monotonic() + _REGEX_TIMEOUT
            updates: dict[str, str] = {}
            for img_id, old_text in batch:
                if not old_text:
                    continue
                # A bad replacement template (`\9`, an unknown group name) raises
                # `regex_error` here, on the first caption the pattern matches. It
                # propagates rather than skipping the caption: every substitution
                # runs before anything is written, so the router's 400 leaves the
                # batch untouched. Swallowing it reported "nothing matched".
                subbed = regex_sub_deadline(compiled, repl, old_text, deadline)
                new_text = " ".join(subbed.split())
                if new_text != old_text:
                    updates[img_id] = new_text
            return updates

        loop = asyncio.get_running_loop()
        new_texts = await loop.run_in_executor(None, _apply_regex, items)

        changes = apply_caption_edits(images, lambda img: new_texts.get(img.id))
        await _write_sidecars_async([(img.file_path, after) for img, _b, after in changes])
        await db.commit()
        return {"affected": len(changes), "skipped": len(images) - len(changes)}

    if operation == "clear":
        sidecars = []
        for img in images:
            if not img.caption_text:
                skipped += 1
                continue
            # Back to the never-captioned defaults (models/image.py). "" and never
            # NULL: the captioned count is `caption_text != ""`.
            img.caption_text = ""
            img.caption_style = ""
            img.captioned_by = ""
            img.captioned_at = None
            _maybe_clear_ai_artifact(img, "")
            sync_negation_flag(img, "")
            sidecars.append((img.file_path, ""))  # deletes the .txt
            affected += 1
        await _write_sidecars_async(sidecars)
        await db.commit()
        return {"affected": affected, "skipped": skipped}

    def transform(img: Image) -> str | None:
        old_text = img.caption_text or ""
        if operation == "prepend":
            return (text + " " + old_text).strip() if old_text else text
        if operation == "append":
            return (old_text + " " + text).strip() if old_text else text
        if operation not in ("remove", "find_replace") or not old_text:
            return None
        repl = "" if operation == "remove" else replacement
        if whole_word:
            # Literal whole words, then tidied (`replace_words`): the analyst's own edit.
            return replace_words(old_text, text, repl)
        return " ".join(old_text.replace(text, repl).split())

    changes = apply_caption_edits(images, transform)
    await _write_sidecars_async([(img.file_path, after) for img, _b, after in changes])
    await db.commit()
    return {"affected": len(changes), "skipped": len(images) - len(changes)}


async def find_replace_captions(
    db: AsyncSession,
    dataset_id: str,
    find: str,
    replace: str,
    use_regex: bool = False,
    image_ids: list[str] | None = None,
) -> int:
    query = select(Image).where(Image.dataset_id == dataset_id)
    if image_ids:
        images = []
        for chunk in chunked(list(dict.fromkeys(image_ids))):
            images.extend((await db.execute(query.where(Image.id.in_(chunk)))).scalars().all())
    else:
        images = (await db.execute(query)).scalars().all()
    updated = 0

    if use_regex:
        # Raises `regex_error` on an invalid pattern; the router answers 400.
        compiled = compile_user_regex(find)

        items = [(img.id, img.caption_text or "") for img in images]

        def _apply_regex(batch: list[tuple[str, str]]) -> dict[str, str]:
            deadline = time.monotonic() + _REGEX_TIMEOUT
            updates: dict[str, str] = {}
            for img_id, old_text in batch:
                # A bad replacement template raises here; see bulk_edit_captions.
                new_text = regex_sub_deadline(compiled, replace, old_text, deadline)
                if new_text != old_text:
                    updates[img_id] = new_text
            return updates

        loop = asyncio.get_running_loop()
        new_texts = await loop.run_in_executor(None, _apply_regex, items)

        img_map = {img.id: img for img in images}
        sidecars: list[tuple[str, str]] = []
        for img_id, new_text in new_texts.items():
            img = img_map[img_id]
            img.caption_text = new_text
            _maybe_clear_ai_artifact(img, new_text)
            sync_negation_flag(img, new_text)
            sidecars.append((img.file_path, new_text))
            updated += 1
        await _write_sidecars_async(sidecars)
        await db.commit()
        return updated

    sidecars = []
    for img in images:
        old = img.caption_text
        new = old.replace(find, replace)
        if new != old:
            img.caption_text = new
            _maybe_clear_ai_artifact(img, new)
            sync_negation_flag(img, new)
            sidecars.append((img.file_path, new))
            updated += 1
    await _write_sidecars_async(sidecars)
    await db.commit()
    return updated


async def get_tag_stats(db: AsyncSession, dataset_id: str, subfolder: str | None = None) -> list[dict]:
    q = select(Image.caption_text).where(
        Image.dataset_id == dataset_id,
        Image.caption_text != "",
    )
    if subfolder is not None:
        q = q.where(Image.subfolder == subfolder)
    result = await db.stream(q)
    freq: dict[str, int] = {}
    async for (caption_text,) in result:
        # The count is the number of images carrying the tag, so a tag repeated
        # within one caption counts once (GPT-035). dict.fromkeys, not a set: a
        # set's order varies per process, and first-seen order is what breaks
        # ties in the sort below. Case-sensitive, like get_tag_cooccurrence.
        for tag in dict.fromkeys(t.strip() for t in caption_text.split(",")):
            if tag:
                freq[tag] = freq.get(tag, 0) + 1
    return [
        {"tag": tag, "count": count}
        for tag, count in sorted(freq.items(), key=lambda x: -x[1])[:500]
    ]


def _write_txt_sidecar(image_path: str, text: str) -> None:
    """Make ``{stem}.txt`` beside the image hold ``text``. An empty caption has no sidecar.

    A blank or whitespace-only ``text`` deletes the sidecar rather than writing an
    empty file, the same rule as restore's ``version_service._sync_caption_sidecar``.
    ``utils.read_caption_sidecar`` reads a missing file and an empty one alike, so
    nothing that reads captions back from disk can tell the difference. A plain
    unlink, not ``utils.unlink_retrying``: no route streams a sidecar, so nothing in
    the app holds one open. Raises ``OSError`` either way, so a batch caller still
    fails before its commit.
    """
    from pathlib import Path
    txt_path = Path(image_path).with_suffix(".txt")
    try:
        if text.strip():
            txt_path.write_text(text, encoding="utf-8")
        else:
            txt_path.unlink(missing_ok=True)
    except OSError as exc:
        logger.error("Failed to write caption sidecar %s: %s", txt_path, exc)
        raise


def _write_txt_sidecars(pairs: list[tuple[str, str]]) -> None:
    """Write a whole batch of caption sidecars. Runs in one executor hop."""
    for image_path, text in pairs:
        _write_txt_sidecar(image_path, text)


async def _write_sidecars_async(pairs: list[tuple[str, str]]) -> None:
    """Offload a batch of sidecar writes to a thread, keeping them before the commit.

    One executor hop per *batch*: a bulk edit touches thousands of tiny files, and a
    hop per file would cost more in scheduling than the write itself. Raising here
    (before ``db.commit()``) preserves the fail-before-commit ordering the callers
    had when the writes were inline.
    """
    if not pairs:
        return
    await asyncio.get_running_loop().run_in_executor(None, _write_txt_sidecars, pairs)

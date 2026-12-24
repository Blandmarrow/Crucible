"""Confirmed multi-line recaption action (`recaption`, Decision 25 Step 12).

A reply can end with one or more `crucible-recaption` fenced blocks carrying a scope,
an optional style, and a multi-line prompt (supporting `{previous_caption}` to rewrite
existing captions). Each valid block becomes a `ChatAction` row (`action="recaption"`,
`scope_kind="finding"|"filter"|"images"|"all"`, with `"prompt"` and optional `"style"`
stored in `scope_refs`, requiring no schema migration).

- Offered whenever `numbers` is on (images go to the prompt-taking captioning model the
  user picks on the card, never to the chat's model).
- Model choices are filtered to prompt-taking captioners (`caption_setup.takes_prompt`:
  JoyCaption, Ollama, OpenAI-compatible providers) with remote and billed warnings.
- Always overwrites (`overwrite=True`, `delimiter_mode="overwrite"`,
  `rename_on_caption=False`), asks about taking a snapshot when the setting is off
  (`Action.asks = True`), and defaults to a 5-image trial first when more than 5 images
  match, letting the user inspect the 5 captions on the card before running the rest.

`analyst_actions` imports this module and owns the `start_caption_job` call so this
module never imports from `backend.routers` (`test_router_import_guard.py`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Image
from backend.schemas.chat import ChoiceOptionOut, ChoiceOut
from backend.services import caption_setup
from backend.utils import chunked

if TYPE_CHECKING:
    from backend.services.analyst_actions import Scope

RECAPTION_TRIAL_SIZE = 5
MAX_BLOCK_CHARS = 8192
MAX_PROMPT_CHARS = 4000
MAX_SCOPE_IMAGES = 100
PREVIOUS_CAPTION = "{previous_caption}"

# Fenced block regex, shaped as `analyst_actions.BLOCK_RE` and
# `analyst_content_groups.BLOCK_RE`.
BLOCK_RE = re.compile(
    r"```[ \t]*crucible-recaption[ \t]*\r?\n(.*?)(?:^[ \t]*```|\Z)",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)

# Linear-time matchers: NEVER place two whitespace quantifiers side by side.
_LIST_MARKER = re.compile(r"^[ \t]*(?:[-*\u2022]|\d+[.)])[ \t]+")
_HEADER_RE = re.compile(r"^(?P<key>scope|style|prompt)[ \t]*:[ \t]*(?P<val>.*)$", re.IGNORECASE | re.ASCII)

_FILTER_RE = re.compile(
    r"^(?:\[\[[ \t]*filter[ \t]*:[ \t]*(?P<f1>\d{1,6})[ \t]*\]\]|filter[ \t]*:[ \t]*(?P<f2>\d{1,6}))\.?$",
    re.IGNORECASE | re.ASCII,
)
_ALL_RE = re.compile(r"^all\.?$", re.IGNORECASE | re.ASCII)
_FINDING_RE = re.compile(
    r"^(?:\[\[[ \t]*finding[ \t]*:[ \t]*(?P<a>[a-z0-9_]+)[ \t]*\]\]|"
    r"finding[ \t]*:[ \t]*(?P<b>[a-z0-9_]+)|(?P<c>[a-z0-9_]+))\.?$",
    re.IGNORECASE | re.ASCII,
)
_IMG_CHIP = r"\[\[[ \t]*image[ \t]*:[ \t]*\d{1,6}[ \t]*\]\]"
_IMAGES_RE = re.compile(
    rf"^(?:images?[ \t]*:[ \t]*\d{{1,6}}(?:(?:[ \t]*,[ \t]*|[ \t]+)\d{{1,6}}){{0,{MAX_SCOPE_IMAGES - 1}}}"
    rf"|{_IMG_CHIP}(?:[ \t]*(?:,[ \t]*)?{_IMG_CHIP}){{0,{MAX_SCOPE_IMAGES - 1}}})\.?$",
    re.IGNORECASE | re.ASCII,
)
_IMG_LIST_HINT_RE = re.compile(r"^(?:images?[ \t]*:|\[\[[ \t]*image[ \t]*:)", re.IGNORECASE | re.ASCII)

ALLOWED_STYLES: frozenset[str] = frozenset({
    "detailed",
    "short",
    "descriptive",
    "casual",
    "straightforward",
    "tags",
    "booru",
    "danbooru",
    "e621",
    "rule34",
    "booru_like",
})
_STYLE_ALIASES: dict[str, str] = {"prose": "detailed"}
_TAG_STYLES: frozenset[str] = frozenset({"tags", "booru", "danbooru", "e621", "rule34", "booru_like"})
_CLEANUPS: tuple[tuple[str, str], ...] = (
    ("strip_refusals", "strip refusals"),
    ("strip_thinking", "strip thinking"),
    ("strip_underscores", "replace underscores"),
    ("strip_hedges", "strip hedges"),
    ("dedupe_tags", "remove duplicate tags"),
)


@dataclass(frozen=True)
class ParsedRecaption:
    scope_kind: str  # finding | filter | images | all
    finding_id: str | None
    numbers: tuple[int, ...]
    prompt: str
    style: str | None = None


def _plural(n: int, word: str = "image") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _parse_scope(raw: str) -> tuple[str, str | None, tuple[int, ...], str | None]:
    """Parse a `scope:` header value in linear time.
    Returns `(scope_kind, finding_id, numbers, error_reason)`."""
    val = raw.strip()
    if not val:
        return "", None, (), "recaption block is missing a scope"
    if m := _FILTER_RE.match(val):
        return "filter", None, (int(m.group("f1") or m.group("f2")),), None
    if _IMAGES_RE.match(val):
        nums = tuple(dict.fromkeys(int(n) for n in re.findall(r"\d+", val)))
        return "images", None, nums, None
    if _IMG_LIST_HINT_RE.match(val):
        nums = re.findall(r"\b\d{1,6}\b", val)
        if len(nums) > MAX_SCOPE_IMAGES:
            return "", None, (), f"too many images (limit {MAX_SCOPE_IMAGES}; use a filter)"
        return "", None, (), "invalid image list in recaption scope"
    if _ALL_RE.match(val):
        return "all", None, (), None
    if m := _FINDING_RE.match(val):
        fid = (m.group("a") or m.group("b") or m.group("c")).lower()
        return "finding", fid, (), None
    return "", None, (), "invalid scope for recaption"


def _has_bad_control_chars(text: str) -> bool:
    return any((ord(ch) < 32 and ch not in ("\n", "\r", "\t")) or ord(ch) == 127 for ch in text)


def parse_with_dropped(text: str) -> tuple[list[ParsedRecaption], list[str]]:
    """Parse every `crucible-recaption` block in linear time, returning valid items
    (deduplicated in order) alongside privacy-safe drop reasons."""
    out: list[ParsedRecaption] = []
    dropped: list[str] = []

    for block in BLOCK_RE.findall(text):
        if len(block) > MAX_BLOCK_CHARS:
            dropped.append(f"recaption block is too long (limit {MAX_BLOCK_CHARS} characters)")
            continue
        lines = block.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        scope_parsed: tuple[str, str | None, tuple[int, ...]] | None = None
        style: str | None = None
        prompt: str | None = None
        error: str | None = None

        for idx, raw_line in enumerate(lines):
            stripped = _LIST_MARKER.sub("", raw_line).strip()
            if not stripped:
                continue
            m = _HEADER_RE.match(stripped)
            if m is None:
                error = "could not read recaption block (expected scope: and prompt:)"
                break
            key = m.group("key").lower()
            val = m.group("val")
            if key == "scope":
                if scope_parsed is not None:
                    error = "duplicate scope in recaption block"
                    break
                sk, fid, nums, scope_err = _parse_scope(val)
                if scope_err is not None:
                    error = scope_err
                    break
                scope_parsed = (sk, fid, nums)
            elif key == "style":
                if style is not None:
                    error = "duplicate style in recaption block"
                    break
                raw_style = val.strip().lower()
                raw_style = _STYLE_ALIASES.get(raw_style, raw_style)
                if raw_style not in ALLOWED_STYLES:
                    error = "invalid style for recaption"
                    break
                style = raw_style
            else:
                # `prompt:` consumes the remainder of this line (if any) plus every
                # following line verbatim so multi-line prompts need no escaping.
                tail_lines = lines[idx + 1 :]
                if val.strip():
                    body_lines = [val.strip(), *tail_lines]
                else:
                    body_lines = tail_lines
                prompt = "\n".join(body_lines).strip()
                break

        if error is not None:
            dropped.append(error)
            continue
        if scope_parsed is None:
            dropped.append("recaption block is missing a scope")
            continue
        if not prompt:
            dropped.append("recaption block is missing a prompt")
            continue
        if len(prompt) > MAX_PROMPT_CHARS:
            dropped.append(f"recaption prompt is too long (limit {MAX_PROMPT_CHARS} characters)")
            continue
        if _has_bad_control_chars(prompt):
            dropped.append("invalid characters in recaption prompt")
            continue

        sk, fid, nums = scope_parsed
        item = ParsedRecaption(scope_kind=sk, finding_id=fid, numbers=nums, prompt=prompt, style=style)
        if item not in out:
            out.append(item)
    return out, dropped


def prompt_section(tools: bool = True) -> str:
    """System-prompt instructions for `crucible-recaption` blocks."""
    scope_example = "filter:3" if tools else "uncaptioned"
    scope_words = (
        "any finding id, a filter number (filter:3), image numbers (images:4,7,12; at most "
        f"{MAX_SCOPE_IMAGES}), or all"
        if tools
        else "any finding id or all"
    )
    return "\n".join([
        "You can also suggest recaptioning images with a custom multi-line prompt (or rewriting existing "
        "captions with {previous_caption}). End your reply with a crucible-recaption block, with scope: "
        "first, optional style: (defaults to prose; write style: tags when asking for comma-separated tags), "
        "and prompt: last (everything after prompt: is the verbatim prompt):",
        "",
        "```crucible-recaption",
        f"scope: {scope_example}",
        "prompt:",
        "Describe the subject, outfit, pose, and lighting in 2-3 concise sentences.",
        "Keep details from the existing caption when accurate: {previous_caption}",
        "```",
        "",
        f"recaption takes {scope_words}. It overwrites existing captions, tries {RECAPTION_TRIAL_SIZE} images "
        "first when more than that match, and asks the user which prompt-taking captioning model to use on "
        "the card (so never ask which model yourself). recaption is an action, not a tool: never call it, "
        "and suggest it only when the user wants captions written or rewritten.",
    ])


def action_title(s: Scope, n: int) -> str:
    return f"Recaption {_plural(n)}"


def prompt_of(s: Scope) -> str:
    return str((s.refs or {}).get("prompt") or "")


def explicit_style_of(s: Scope) -> str | None:
    raw = (s.refs or {}).get("style")
    return str(raw) if isinstance(raw, str) and raw else None


def effective_style(model: str, setup: caption_setup.Setup, explicit_style: str | None) -> str:
    """Resolve the post-processing style for `model`: explicit block style when given,
    else prose (`"detailed"`, or JoyCaption's `"descriptive"`), so a prose prompt is never
    split/deduped as comma-separated tags just because the Captioning page saved a tag style."""
    base = explicit_style or "detailed"
    if model.startswith("joycaption_"):
        allowed = caption_setup.STYLE_LABELS["joycaption"]
        if base in allowed:
            return base
        if base in _TAG_STYLES:
            return "booru_like"
        return allowed[0]
    return base


async def prompt_model_options(
    db: AsyncSession,
    setup: caption_setup.Setup | None = None,
    *,
    pinned_model: str | None = None,
) -> list[caption_setup.ModelOption]:
    """Only models whose backend actually reads `custom_prompt` (`takes_prompt`)."""
    all_opts = await caption_setup.model_options(db, setup, extra_provider_model=pinned_model)
    return [o for o in all_opts if caption_setup.takes_prompt(o.value)]


async def _env(db: AsyncSession, s: Scope) -> tuple[caption_setup.Setup, list[caption_setup.ModelOption]]:
    """Load saved setup and prompt-taking model options once per request on `s.cache` so
    `choices`, `detail`, and `refusals` never probe Ollama three times for one preview."""
    cached = s.cache.get("recaption_env")
    if cached is not None:
        return cached
    setup = await caption_setup.read_setup(db)
    options = await prompt_model_options(db, setup)
    res = (setup, options)
    s.cache["recaption_env"] = res
    return res


def _option_note(model: str, setup: caption_setup.Setup, explicit_style: str | None) -> str:
    style = effective_style(model, setup, explicit_style)
    mode = "tag-style post-processing" if style in _TAG_STYLES else "prose post-processing"
    return f"Uses your custom prompt ({mode}, style: {style})."


async def _captioned_count(db: AsyncSession, dataset_id: str, s: Scope) -> tuple[int, int]:
    """Return `(total, already_captioned)` for `s`, cached on `s.cache`."""
    cached = s.cache.get("recaption_counts")
    if cached is not None:
        return cached
    from backend.services.analyst_actions import _filter_ids

    ids = await _filter_ids(db, dataset_id, s)
    captioned = 0
    for chunk in chunked(ids, 900):
        captioned += int(await db.scalar(
            select(func.count(Image.id)).where(Image.id.in_(chunk), Image.caption_text != "")
        ) or 0)
    res = (len(ids), captioned)
    s.cache["recaption_counts"] = res
    return res


async def choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
    setup, options = await _env(db, s)
    if not options:
        return []
    exp_style = explicit_style_of(s)
    default = caption_setup.saved_value(setup, options)
    note = None
    if setup.model and default is None:
        if not caption_setup.takes_prompt(setup.model):
            note = f"Your saved model ({setup.model}) does not take a custom prompt, so pick one."
        else:
            note = f"Your saved model ({setup.model}) is not available now, so pick one."
    out: list[ChoiceOut] = [ChoiceOut(
        key="model",
        label="Captioning model",
        options=[
            ChoiceOptionOut(
                value=o.value,
                label=o.label,
                note=_option_note(o.value, setup, exp_style),
                warning=caption_setup.provider_warning(o.is_remote, o.is_billed, o.host),
            )
            for o in options
        ],
        default=default,
        note=note,
    )]
    total, _captioned = await _captioned_count(db, dataset_id, s)
    if total > RECAPTION_TRIAL_SIZE:
        rem = total - RECAPTION_TRIAL_SIZE
        out.append(ChoiceOut(
            key="run_mode",
            label="First",
            default="trial",
            options=[
                ChoiceOptionOut(
                    value="trial",
                    label=f"Try on {RECAPTION_TRIAL_SIZE} images first",
                    note=f"Captions the first {RECAPTION_TRIAL_SIZE} images so you can check the prompt's "
                         f"results, then lets you run the remaining {rem} from this card.",
                ),
                ChoiceOptionOut(
                    value="all",
                    label=f"All {total} images at once",
                    note=f"Captions all {total} images now.",
                ),
            ],
        ))
    return out


async def detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    from backend.services.analyst_actions import _scope_note

    setup, options = await _env(db, s)
    pkey = caption_setup.providers_key(options)
    prompt = prompt_of(s)
    exp_style = explicit_style_of(s)
    uses_prev = PREVIOUS_CAPTION in prompt
    total, captioned = await _captioned_count(db, dataset_id, s)
    uncaptioned = max(total - captioned, 0)

    notes = await _scope_note(db, dataset_id, s)
    if captioned and uncaptioned:
        notes.append(
            f"Overwrites existing captions on {_plural(captioned)} ({_plural(uncaptioned)} "
            f"{'has' if uncaptioned == 1 else 'have'} no caption yet)."
        )
    elif captioned:
        notes.append(f"Overwrites existing captions on all {_plural(captioned)}.")
    elif total:
        notes.append(f"Writes new captions for {_plural(total)} with no caption yet.")
    if uses_prev:
        notes.append(
            "Rewrites captions using {previous_caption} (each image's current caption is filled in when the "
            "job starts; uncaptioned images receive empty text)."
        )
    if setup.saved:
        parts: list[str] = []
        cleanups = [label for key, label in _CLEANUPS if getattr(setup, key)]
        if cleanups:
            parts.append("clean-up: " + ", ".join(cleanups))
        if setup.target_width and setup.target_height:
            parts.append(f"images sized to {setup.target_width}×{setup.target_height} first")
        if setup.save_backup:
            parts.append("saves .txt.bak sidecar backups")
        if parts:
            notes.append("From your Captioning page setup: " + "; ".join(parts) + ".")
    return {
        "prompt": prompt,
        "style": exp_style or "detailed",
        "verb": "recaption",
        "setup": setup.pinned(),
        "providers_key": pkey,
        "uses_previous_caption": uses_prev,
        "notes": notes,
    }


async def refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    _setup, options = await _env(db, s)
    if not options:
        return ["No prompt-taking captioning model is available (JoyCaption, Ollama, or an OpenAI-compatible provider)."]
    return []


def build_request_fields(
    setup: caption_setup.Setup,
    model: str,
    prompt: str,
    explicit_style: str | None,
) -> dict:
    """Build `CaptionJobRequest` kwargs for `recaption`: always overwrites with `prompt`,
    never renames files, and keeps the user's saved clean-up/sizing/backup flags."""
    fields = caption_setup.request_fields(setup, model)
    fields["style"] = effective_style(model, setup, explicit_style)
    fields["custom_prompt"] = prompt
    fields["overwrite"] = True
    fields["delimiter_mode"] = "overwrite"
    fields["rename_on_caption"] = False
    fields.pop("wd14_threshold", None)
    return fields


def trial_settings_from_fields(fields: dict) -> dict:
    """Extract the captioning settings a trial used so Run the rest reuses them even if
    the user later changes the Captioning page setup."""
    return {
        "style": str(fields.get("style") or "detailed"),
        "delimiter": str(fields.get("delimiter") if fields.get("delimiter") is not None else ", "),
        "strip_refusals": bool(fields.get("strip_refusals", True)),
        "strip_thinking": bool(fields.get("strip_thinking", False)),
        "strip_underscores": bool(fields.get("strip_underscores", False)),
        "strip_hedges": bool(fields.get("strip_hedges", False)),
        "dedupe_tags": bool(fields.get("dedupe_tags", False)),
        "save_backup": bool(fields.get("save_backup", False)),
        "target_width": fields.get("target_width"),
        "target_height": fields.get("target_height"),
    }


def request_fields_from_trial(trial_settings: dict, model: str, prompt: str) -> dict:
    """Build `CaptionJobRequest` kwargs for Run the rest from stored trial settings."""
    ts = trial_settings_from_fields(trial_settings)
    fields: dict = {
        "model": model,
        "style": ts["style"],
        "custom_prompt": prompt,
        "overwrite": True,
        "rename_on_caption": False,
        "delimiter_mode": "overwrite",
        "delimiter": ts["delimiter"],
        "strip_refusals": ts["strip_refusals"],
        "strip_thinking": ts["strip_thinking"],
        "strip_underscores": ts["strip_underscores"],
        "strip_hedges": ts["strip_hedges"],
        "dedupe_tags": ts["dedupe_tags"],
        "save_backup": ts["save_backup"],
    }
    if ts["target_width"] and ts["target_height"]:
        fields["target_width"] = ts["target_width"]
        fields["target_height"] = ts["target_height"]
    return fields


def parse_trial_started_at(raw: object) -> datetime | None:
    """Parse the UTC timestamp stored in `result["trial_started_at"]`."""
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=None) if raw.tzinfo is not None else raw
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt
    except ValueError:
        return None


def _trial_image_captioned(captioned_at: datetime | None, since: datetime | None) -> bool:
    if since is None:
        return True
    if captioned_at is None:
        return False
    cap_dt = captioned_at.replace(tzinfo=None) if captioned_at.tzinfo is not None else captioned_at
    return cap_dt >= since


async def trial_succeeded_ids(
    db: AsyncSession, dataset_id: str, trial_ids: list[str], since: datetime | None = None,
) -> list[str]:
    """Return the subset of `trial_ids` that received a caption at or after `since`."""
    if not trial_ids:
        return []
    ok: set[str] = set()
    for chunk in chunked(trial_ids, 900):
        rows = (await db.execute(
            select(Image.id, Image.dataset_id, Image.captioned_at)
            .where(Image.id.in_(chunk))
        )).all()
        for img_id, ds_id, captioned_at in rows:
            if ds_id == dataset_id and _trial_image_captioned(captioned_at, since):
                ok.add(img_id)
    return [img_id for img_id in trial_ids if img_id in ok]


async def load_trial_samples(
    db: AsyncSession, dataset_id: str, trial_ids: list[str], *, since: datetime | None = None,
) -> list[dict]:
    """Load the 5 trial images' current filenames, newly written captions, and whether
    each received a caption at or after `since`, in `trial_ids` order."""
    if not trial_ids:
        return []
    by_id: dict[str, tuple[str, str, bool]] = {}
    for chunk in chunked(trial_ids, 900):
        rows = (await db.execute(
            select(Image.id, Image.dataset_id, Image.filename, Image.caption_text, Image.captioned_at)
            .where(Image.id.in_(chunk))
        )).all()
        for img_id, ds_id, filename, caption_text, captioned_at in rows:
            if ds_id == dataset_id:
                captioned = _trial_image_captioned(captioned_at, since)
                by_id[img_id] = (filename or "", (caption_text or "") if captioned else "", captioned)
    return [
        {
            "id": img_id,
            "filename": by_id[img_id][0],
            "caption_text": by_id[img_id][1],
            "captioned": by_id[img_id][2],
        }
        for img_id in trial_ids
        if img_id in by_id
    ]

"""Confirmed custom content-group action (`update_content_groups`, Decision 24 Stage 4).

A reply can end with a `crucible-content-groups` fenced block containing forgiving,
linear-time patch lines (`add`, `edit`, `pause`, `enable`, `remove`, `mode`, `strictness`,
`regroup`). All valid lines in a reply collapse into one `ChatAction` row
(`action="update_content_groups"`, `scope_kind="content_groups"`, `scope_refs={"ops": [...]}`).

- Offered in the prompt and accepted at `store` only when both `numbers` and `identity`
  privacy categories are on.
- Example images use chat image ref numbers (`images:1,4`), resolved through
  `analyst_refs.resolve_images` (never raw DB IDs).
- Runs inline at Confirm through `content_groups_service`, preserving its
  save-before-regroup guarantee, with no dataset snapshot (`changes_images=False`,
  `snapshot="never"`), config fingerprinting against concurrent manual edits, and
  one-click Undo restoring the prior saved config and active grouping (with a safe
  fallback when CLIP or vectors are unavailable).

`analyst_actions` imports this module, so this module imports from `analyst_actions` only
inside functions.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import indexed_by
from backend.models import (
    Chat,
    ChatAction,
    ChatActionChange,
    ChatMessage,
    ContentCustomConfig,
    ContentGroup,
    ContentGrouping,
    Image,
)
from backend.schemas.chat import ChoiceOptionOut, ChoiceOut
from backend.schemas.content_groups import (
    ContentCustomConfigIn,
    ContentCustomRunRequest,
    CustomGroupSpec,
    Strictness,
)
from backend.services import content_grouping
from backend.services.dataset_service import STATS_SCAN_INDEX

if TYPE_CHECKING:
    from backend.services.analyst_actions import Outcome, Scope

logger = logging.getLogger(__name__)

# Fenced block regex, shaped as `analyst_actions.BLOCK_RE` and `note_proposals.BLOCK_RE`.
BLOCK_RE = re.compile(
    r"```[ \t]*crucible-content-groups[ \t]*\r?\n(.*?)(?:^[ \t]*```|\Z)",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)

# List marker at the start of a line: `- `, `* `, `• `, `1. `, `2) `.
_LIST_MARKER = re.compile(r"^[ \t]*(?:[-*\u2022]|\d+[.)])[ \t]+")

# Hard caps matching `content_grouping` / `schemas/content_groups.py`.
MAX_OPS = 120
MAX_NAME_LEN = 120
MAX_PHRASE_LEN = 200
MAX_LINE_LEN = 8192

# Linear-time leading matchers: NEVER place two whitespace quantifiers side by side.
_VERB_RE = re.compile(
    r"^(?P<verb>add|edit|pause|disable|enable|unpause|resume|remove|delete)\b"
    r"(?:[ \t]*:[ \t]*|[ \t]+)"
    r"[\"\u201c](?P<name>[^\"\u201c\u201d\r\n]{1,120})[\"\u201d]"
    r"(?P<rest>.*)$",
    re.IGNORECASE | re.ASCII,
)
_MODE_RE = re.compile(
    r"^mode\b(?:[ \t]*:[ \t]*|[ \t]+)(?P<val>linked|independent)[ \t]*\.?$",
    re.IGNORECASE | re.ASCII,
)
_STRICTNESS_RE = re.compile(
    r"^strictness\b(?:[ \t]*:[ \t]*|[ \t]+)(?P<val>off|loose|balanced|strict)[ \t]*\.?$",
    re.IGNORECASE | re.ASCII,
)
_REGROUP_RE = re.compile(r"^regroup[ \t]*\.?$", re.IGNORECASE | re.ASCII)
_QUOTED_SINGLE_RE = re.compile(
    r"^[\"\u201c](?P<text>[^\"\u201c\u201d\r\n]{1,120})[\"\u201d]$"
)
_IMG_CHIP_TOKEN_RE = re.compile(r"^\[\[[ \t]*image[ \t]*:[ \t]*(?P<n>\d{1,6})[ \t]*\]\]$", re.IGNORECASE | re.ASCII)
_IMG_PREFIX_RE = re.compile(r"^images?[ \t]*:[ \t]*", re.IGNORECASE | re.ASCII)
_PLAIN_NUM_RE = re.compile(r"^\d{1,6}$", re.ASCII)

_HAS_VECTOR = and_(
    Image.clip_embedding.is_not(None),
    func.length(Image.clip_embedding) == content_grouping.VECTOR_BYTES,
)

_VERB_MAP = {
    "add": "add",
    "edit": "edit",
    "pause": "pause",
    "disable": "pause",
    "enable": "enable",
    "unpause": "enable",
    "resume": "enable",
    "remove": "remove",
    "delete": "remove",
}

_FIELD_MAP = {
    "phrases": "phrases",
    "phrase": "phrases",
    "match": "phrases",
    "exclude": "exclude_phrases",
    "excludes": "exclude_phrases",
    "exclude_phrases": "exclude_phrases",
    "examples": "example_refs",
    "example": "example_refs",
    "rename": "rename",
    "name": "rename",
}

_STRICTNESS_LABELS = {
    "off": "Off",
    "loose": "Loose",
    "balanced": "Balanced",
    "strict": "Strict",
}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _strip_outer_quotes(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and (
        (s[0] == '"' and s[-1] == '"')
        or (s[0] == "\u201c" and s[-1] in ('"', "\u201d"))
    ):
        return s[1:-1].strip()
    return s


def _is_clear_value(val: str) -> bool:
    s = val.strip()
    return s.lower() == "none" or s in ('""', "\u201c\u201d")


def _parse_phrase_list(raw: str, *, allow_clear: bool) -> list[str] | None:
    """Parse `;`-separated phrases. Returns None if invalid (exceeds cap/length or empty)."""
    s = raw.strip()
    if not s:
        return None
    if allow_clear and _is_clear_value(s):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in s.split(";"):
        item = _strip_outer_quotes(part)
        if not item:
            continue
        if len(item) > MAX_PHRASE_LEN:
            return None
        if item not in seen:
            seen.add(item)
            out.append(item)
    if not out or len(out) > content_grouping.MAX_PHRASES_PER_GROUP:
        return None
    return out


def _parse_example_refs(raw: str, *, allow_clear: bool) -> list[int] | None:
    """Parse chat image ref numbers in linear time.

    Accepts:
      - `images:1,4` / `image:1` / `1, 4, 7`
      - `[[image:1]], [[image:4]]` / `[[image:1]] [[image:4]]`
      - `none` (when `allow_clear=True`)

    Drops the line (returns None) on invalid tokens or > `MAX_EXAMPLES_PER_GROUP` (50) numbers.
    """
    s = raw.strip()
    if not s:
        return None
    if allow_clear and _is_clear_value(s):
        return []

    body = _IMG_PREFIX_RE.sub("", s, count=1).strip()
    if not body:
        return None

    if "[[" in body:
        # Chip form: scan `[[image:N]]` separated by optional commas/whitespace.
        nums: list[int] = []
        pos = 0
        length = len(body)
        while pos < length:
            while pos < length and body[pos] in " \t,":
                pos += 1
            if pos >= length:
                break
            if not body.startswith("[[", pos):
                return None
            close = body.find("]]", pos + 2)
            if close == -1:
                return None
            token = body[pos:close + 2]
            m = _IMG_CHIP_TOKEN_RE.match(token)
            if m is None:
                return None
            n = int(m.group("n"))
            if n <= 0:
                return None
            nums.append(n)
            if len(nums) > content_grouping.MAX_EXAMPLES_PER_GROUP:
                return None
            pos = close + 2
        if not nums:
            return None
        return list(dict.fromkeys(nums))

    # Split on commas or whitespace; reject empty/non-numeric tokens cleanly.
    tokens = [t for t in re.split(r"[,\s]+", body) if t]
    if not tokens or len(tokens) > content_grouping.MAX_EXAMPLES_PER_GROUP:
        return None
    nums = []
    for tok in tokens:
        if not _PLAIN_NUM_RE.match(tok):
            return None
        n = int(tok)
        if n <= 0:
            return None
        nums.append(n)
    return list(dict.fromkeys(nums))


def _parse_verb_line(verb: str, name: str, rest: str) -> dict | None:
    clean_name = name.strip()
    if not clean_name or len(clean_name) > MAX_NAME_LEN:
        return None

    tail = rest.strip()
    if verb in ("pause", "enable", "remove"):
        if tail and tail != ".":
            return None
        return {"op": verb, "name": clean_name}

    # `add` or `edit`
    op: dict = {"op": verb, "name": clean_name}
    if verb == "add":
        op["phrases"] = []
        op["exclude_phrases"] = []
        op["example_refs"] = []
        op["enabled"] = True

    if not tail:
        # `add "Name"` alone is valid (name-fallback group); `edit "Name"` alone is empty -> drop.
        return op if verb == "add" else None

    if not tail.startswith("|"):
        return None

    seen_fields: set[str] = set()
    segments = tail[1:].split("|")
    for raw_seg in segments:
        seg = raw_seg.strip()
        if not seg:
            return None
        low = seg.lower().rstrip(".")
        if low in ("paused", "disabled"):
            if "enabled" in seen_fields:
                return None
            seen_fields.add("enabled")
            op["enabled"] = False
            continue
        if low == "enabled":
            if "enabled" in seen_fields:
                return None
            seen_fields.add("enabled")
            op["enabled"] = True
            continue

        key_raw, sep, val_raw = seg.partition(":")
        if not sep:
            return None
        field_key = _FIELD_MAP.get(key_raw.strip().lower())
        if field_key is None or field_key in seen_fields:
            return None
        if field_key == "rename" and verb != "edit":
            return None
        seen_fields.add(field_key)

        if field_key == "rename":
            val_s = val_raw.strip()
            m_q = _QUOTED_SINGLE_RE.match(val_s)
            new_name = (m_q.group("text") if m_q else val_s).strip()
            if not new_name or len(new_name) > MAX_NAME_LEN or any(c in new_name for c in '"\u201c\u201d\r\n'):
                return None
            op["rename"] = new_name
        elif field_key in ("phrases", "exclude_phrases"):
            # Accept `none` / `""` on both `add` and `edit` so small models writing
            # `add "X" | exclude: none` never encode literal "none" as a CLIP phrase.
            parsed = _parse_phrase_list(val_raw, allow_clear=True)
            if parsed is None:
                return None
            op[field_key] = parsed
        elif field_key == "example_refs":
            parsed_refs = _parse_example_refs(val_raw, allow_clear=True)
            if parsed_refs is None:
                return None
            op["example_refs"] = parsed_refs
            if verb == "add" and parsed_refs:
                op["_had_examples"] = True

    if verb == "edit" and not seen_fields:
        return None
    return op


def parse_content_groups_with_dropped(text: str) -> tuple[list[dict], list[str]]:
    """Parse every valid op from all `crucible-content-groups` blocks in `text`,
    returning `(ops, dropped_reasons)` where `dropped_reasons` are privacy-safe fixed
    explanations (never echoing group names or phrases).

    Linear time in input length; drops malformed lines strictly; returns at most `MAX_OPS`.
    """
    ops: list[dict] = []
    dropped: list[str] = []
    for block in BLOCK_RE.findall(text):
        for raw_line in block.splitlines():
            if len(raw_line) > MAX_LINE_LEN:
                dropped.append("content-group line was too long")
                continue
            line = _LIST_MARKER.sub("", raw_line).strip()
            if not line:
                continue
            if len(ops) >= MAX_OPS:
                dropped.append(f"past the limit of {MAX_OPS} content-group changes")
                continue
            parsed: dict | None = None
            if m := _MODE_RE.match(line):
                parsed = {"op": "mode", "independent": m.group("val").lower() == "independent"}
            elif m := _STRICTNESS_RE.match(line):
                parsed = {"op": "strictness", "strictness": m.group("val").lower()}
            elif _REGROUP_RE.match(line):
                parsed = {"op": "regroup"}
            elif m := _VERB_RE.match(line):
                verb = _VERB_MAP[m.group("verb").lower()]
                parsed = _parse_verb_line(verb, m.group("name"), m.group("rest"))
            if parsed is not None:
                ops.append(parsed)
            else:
                dropped.append("could not read content-group change")
    return ops, dropped


def parse_content_groups(text: str) -> list[dict]:
    """Parse every valid op from all `crucible-content-groups` blocks in `text`.

    Linear time in input length; drops malformed lines strictly; returns at most `MAX_OPS`.
    """
    return parse_content_groups_with_dropped(text)[0]


# --- Prompt section ----------------------------------------------------------------------


def prompt_section(*, tools: bool = True) -> str:
    """System-prompt instructions for the `crucible-content-groups` block.

    Appended by `analyst_actions.prompt_section` only when `update_content_groups` is
    offered (`numbers` and `identity` both on).
    """
    ex_part = " | examples: images:1,4" if tools else ""
    ex_rule = (
        "- Optional `examples:` uses chat image numbers from this chat (such as `images:1,4`), "
        "never file names or IDs; in `edit`, `examples:` **adds** to the group's existing "
        "examples, and `examples: none` clears them.\n"
        if tools else ""
    )
    return (
        "You can also propose creating, editing, pausing, enabling, removing, or regrouping "
        "custom CLIP content groups by ending your reply with one `crucible-content-groups` "
        "block. Write only the lines you want to add or change (a patch) — untouched saved "
        "groups stay as they are:\n\n"
        "```crucible-content-groups\n"
        "mode: independent\n"
        "strictness: balanced\n"
        f'add "Night city" | phrases: night cityscape; neon street | exclude: daytime{ex_part}\n'
        'edit "Indoor portraits" | phrases: indoor portrait; studio lighting | exclude: none\n'
        'pause "Draft idea"\n'
        "```\n\n"
        "Supported lines in `crucible-content-groups`:\n"
        '- `add "Name" | phrases: p1; p2 | exclude: e1; e2'
        + (" | examples: images:1,4" if tools else "")
        + " | paused` (all pipe fields are optional)\n"
        '- `edit "Name" | rename: "New name" | phrases: p1; p2 | exclude: e1; e2'
        + (" | examples: images:1,4" if tools else "")
        + "` (unspecified fields stay untouched; `phrases:` and `exclude:` replace the group's "
        "full list, so repeat any existing phrases you want to keep; "
        + ("`examples:` adds to existing examples; " if tools else "")
        + "use `phrases: none`, `exclude: none`"
        + (", or `examples: none`" if tools else "")
        + " to clear a field)\n"
        '- `pause "Name"`, `enable "Name"`, `remove "Name"`\n'
        "- `mode: linked` (each image joins at most one group) or `mode: independent` (each group matches on its own; images can be in multiple groups)\n"
        "- `strictness: off | loose | balanced | strict` (`off` is only valid in `linked` mode with 2+ enabled groups)\n"
        "- `regroup` (re-run grouping using the saved custom groups)\n"
        f"{ex_rule}"
        "- `update_content_groups` is an action, not a tool: never call it as a tool. All lines "
        "in the block become one confirmation card with Save & Regroup / Save only and Undo. "
        "Custom content groups are CLIP-estimated and approximate, not ground truth. Propose "
        "changes only when the user wants them."
    )


# --- Canonical config & fingerprinting ---------------------------------------------------


def _canonical_groups(groups: list[dict] | None) -> list[dict]:
    out = []
    for raw in groups or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        out.append({
            "name": name,
            "phrases": [s for p in (raw.get("phrases") or []) if (s := str(p).strip())],
            "exclude_phrases": [s for p in (raw.get("exclude_phrases") or []) if (s := str(p).strip())],
            "example_image_ids": [s for e in (raw.get("example_image_ids") or []) if (s := str(e).strip())],
            "enabled": bool(raw.get("enabled", True)),
        })
    return out


def _default_strictness(enabled_count: int, independent: bool) -> Strictness:
    return "balanced" if (independent or enabled_count == 1) else "loose"


def _config_snapshot(cfg: ContentCustomConfig | None) -> dict:
    if cfg is None:
        return {
            "had_config": False,
            "groups": [],
            "strictness": "loose",
            "independent": False,
        }
    groups = _canonical_groups(cfg.groups)
    independent = bool(cfg.independent)
    strictness = (
        cfg.strictness
        if cfg.strictness in content_grouping.STRICTNESS_VALUES
        else _default_strictness(
            sum(1 for g in groups if g["enabled"]), independent
        )
    )
    return {
        "had_config": True,
        "groups": groups,
        "strictness": strictness,
        "independent": independent,
    }


def config_fingerprint(cfg: ContentCustomConfig | None) -> str:
    """SHA-256 hex digest of the dataset's canonical `content_custom_configs` state."""
    snap = _config_snapshot(cfg)
    raw = json.dumps(snap, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# --- In-memory patch simulation ----------------------------------------------------------


@dataclass
class PatchPlan:
    effective_ops: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    target_groups: list[dict] = field(default_factory=list)
    target_strictness: Strictness = "loose"
    target_independent: bool = False
    has_config_changes: bool = False
    wants_regroup: bool = False
    example_image_ids: list[str] = field(default_factory=list)
    missing_ref_count: int = 0
    # Count of genuinely invalid ops dropped under `drop_invalid=True` (excludes harmless
    # no-ops such as `mode: linked` when already linked).
    dropped_invalid: int = 0


def _fmt_phrases(phrases: list[str]) -> str:
    shown = ", ".join(f'"{p}"' for p in phrases[:4])
    if len(phrases) > 4:
        shown += f", +{len(phrases) - 4} more"
    return shown


def _find_group_idx(groups: list[dict], name: str) -> int | None:
    key = name.casefold()
    for i, g in enumerate(groups):
        if g["name"].casefold() == key:
            return i
    return None


def _resolve_op_examples(
    refs: list[int], ref_map: dict[int, str],
) -> tuple[list[str], int]:
    ids: list[str] = []
    missing = 0
    for n in refs:
        img_id = ref_map.get(n)
        if img_id:
            if img_id not in ids:
                ids.append(img_id)
        else:
            missing += 1
    return ids, missing


def simulate_patch(
    cfg: ContentCustomConfig | None,
    ops: list[dict],
    ref_map: dict[int, str],
    *,
    drop_invalid: bool = False,
) -> PatchPlan:
    """Apply `ops` in memory onto `cfg`.

    When `drop_invalid=True` (used at `store` time), ops that cannot apply against `cfg`
    (unknown target, duplicate name, over-cap, explicit invalid strictness, or no-ops) are
    dropped cleanly so only valid ops are stored.
    When `drop_invalid=False` (used at `preview`/`confirm` time), invalid ops record clear
    human-readable messages in `plan.errors` so the card shows a refusal.
    """
    snap = _config_snapshot(cfg)
    had_config = snap["had_config"]
    groups: list[dict] = [
        {
            "name": g["name"],
            "phrases": list(g["phrases"]),
            "exclude_phrases": list(g["exclude_phrases"]),
            "example_image_ids": list(g["example_image_ids"]),
            "enabled": bool(g["enabled"]),
        }
        for g in snap["groups"]
    ]
    independent = bool(snap["independent"])
    strictness: Strictness = snap["strictness"]
    strictness_explicit = False

    plan = PatchPlan()
    example_ids_seen: set[str] = set()

    def _record_examples(img_ids: list[str]) -> None:
        for img_id in img_ids:
            if img_id not in example_ids_seen:
                example_ids_seen.add(img_id)
                plan.example_image_ids.append(img_id)

    for raw_op in ops:
        kind = raw_op.get("op")
        if kind == "mode":
            new_ind = bool(raw_op.get("independent"))
            if new_ind == independent:
                if drop_invalid:
                    continue
                # Still valid if user didn't change it manually — keep silent or note no-op.
                continue
            old_label = "Independent" if independent else "Linked"
            new_label = "Independent" if new_ind else "Linked"
            independent = new_ind
            plan.effective_ops.append({"op": "mode", "independent": new_ind})
            plan.notes.append(f"Matching mode: {old_label} \u2192 {new_label}.")
            plan.has_config_changes = True
            continue

        if kind == "strictness":
            new_s = str(raw_op.get("strictness") or "")
            if new_s not in content_grouping.STRICTNESS_VALUES:
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append(f"Invalid strictness: {new_s!r}.")
                continue
            strictness_explicit = True
            if had_config and new_s == strictness:
                if drop_invalid:
                    continue
                continue
            old_label = _STRICTNESS_LABELS.get(strictness, strictness)
            new_label = _STRICTNESS_LABELS[new_s]
            strictness = new_s  # type: ignore[assignment]
            plan.effective_ops.append({"op": "strictness", "strictness": new_s})
            if had_config:
                plan.notes.append(f"Strictness: {old_label} \u2192 {new_label}.")
            else:
                plan.notes.append(f"Strictness: {new_label}.")
            plan.has_config_changes = True
            continue

        if kind == "regroup":
            plan.wants_regroup = True
            plan.effective_ops.append({"op": "regroup"})
            continue

        if kind == "add":
            name = str(raw_op.get("name") or "").strip()
            if not name or len(name) > MAX_NAME_LEN:
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append("A group name in this update is invalid.")
                continue
            if _find_group_idx(groups, name) is not None:
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append(f'Cannot add "{name}" because a custom group with that name already exists.')
                continue
            if len(groups) >= content_grouping.MAX_CUSTOM_GROUPS:
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append(f"Cannot add \"{name}\": you can have at most {content_grouping.MAX_CUSTOM_GROUPS} custom groups.")
                continue
            phrases = list(raw_op.get("phrases") or [])
            excludes = list(raw_op.get("exclude_phrases") or [])
            refs = list(raw_op.get("example_refs") or [])
            ex_ids, missing = _resolve_op_examples(refs, ref_map)
            plan.missing_ref_count += missing
            if refs and not ex_ids and not phrases:
                # Every referenced example image was deleted since the reply: never silently
                # convert an example-only group into a name-fallback CLIP phrase query.
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append(
                        f'Cannot add "{name}": none of its referenced example images are still in this dataset.'
                    )
                continue
            enabled = bool(raw_op.get("enabled", True))
            groups.append({
                "name": name,
                "phrases": phrases,
                "exclude_phrases": excludes,
                "example_image_ids": ex_ids,
                "enabled": enabled,
            })
            _record_examples(ex_ids)
            clean_op = {
                "op": "add",
                "name": name,
                "phrases": phrases,
                "exclude_phrases": excludes,
                "example_refs": [n for n in refs if n in ref_map],
                "enabled": enabled,
            }
            plan.effective_ops.append(clean_op)
            parts: list[str] = []
            if phrases:
                parts.append(f"phrases: {_fmt_phrases(phrases)}")
            if excludes:
                parts.append(f"exclude: {_fmt_phrases(excludes)}")
            if ex_ids:
                parts.append(_plural(len(ex_ids), "example"))
            if not parts:
                parts.append("matches by name")
            if not enabled:
                parts.append("paused")
            plan.notes.append(f'Add "{name}" \u2014 {"; ".join(parts)}.')
            plan.has_config_changes = True
            continue

        if kind == "edit":
            name = str(raw_op.get("name") or "").strip()
            idx = _find_group_idx(groups, name)
            if idx is None:
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append(f'Cannot edit "{name}" because no saved custom group has that name.')
                continue
            cur = groups[idx]
            cur_name = cur["name"]
            candidate = {
                **cur,
                "phrases": list(cur["phrases"]),
                "exclude_phrases": list(cur["exclude_phrases"]),
                "example_image_ids": list(cur["example_image_ids"]),
            }
            diffs: list[str] = []
            clean_op: dict = {"op": "edit", "name": cur_name}
            examples_to_record: list[str] | None = None

            if "rename" in raw_op:
                new_name = str(raw_op["rename"]).strip()
                if not new_name or len(new_name) > MAX_NAME_LEN:
                    if drop_invalid:
                        plan.dropped_invalid += 1
                    else:
                        plan.errors.append(f'Invalid new name for "{cur_name}".')
                    continue
                other = _find_group_idx(groups, new_name)
                if other is not None and other != idx:
                    if drop_invalid:
                        plan.dropped_invalid += 1
                    else:
                        plan.errors.append(f'Cannot rename "{cur_name}" to "{new_name}" because that name is already in use.')
                    continue
                if new_name != cur_name:
                    candidate["name"] = new_name
                    clean_op["rename"] = new_name
                    diffs.append(f'rename "{cur_name}" \u2192 "{new_name}"')

            if "phrases" in raw_op:
                new_p = list(raw_op["phrases"] or [])
                if new_p != candidate["phrases"]:
                    old_s = _fmt_phrases(candidate["phrases"]) if candidate["phrases"] else "none"
                    new_s = _fmt_phrases(new_p) if new_p else "none"
                    candidate["phrases"] = new_p
                    clean_op["phrases"] = new_p
                    diffs.append(f"phrases: {old_s} \u2192 {new_s}")

            if "exclude_phrases" in raw_op:
                new_e = list(raw_op["exclude_phrases"] or [])
                if new_e != candidate["exclude_phrases"]:
                    old_s = _fmt_phrases(candidate["exclude_phrases"]) if candidate["exclude_phrases"] else "none"
                    new_s = _fmt_phrases(new_e) if new_e else "none"
                    candidate["exclude_phrases"] = new_e
                    clean_op["exclude_phrases"] = new_e
                    diffs.append(f"exclude: {old_s} \u2192 {new_s}")

            if "example_refs" in raw_op:
                refs = list(raw_op["example_refs"] or [])
                if not refs:
                    if candidate["example_image_ids"]:
                        old_n = len(candidate["example_image_ids"])
                        candidate["example_image_ids"] = []
                        clean_op["example_refs"] = []
                        diffs.append(f"examples cleared (was {old_n})")
                else:
                    ex_ids, missing = _resolve_op_examples(refs, ref_map)
                    plan.missing_ref_count += missing
                    if not ex_ids:
                        # Explicit example refs were all deleted since the reply: never silently
                        # mutate `groups[idx]` or wipe existing examples.
                        if drop_invalid:
                            plan.dropped_invalid += 1
                        else:
                            plan.errors.append(
                                f'Cannot add examples to "{cur_name}": none of the referenced example images are still in this dataset.'
                            )
                        continue
                    existing = candidate["example_image_ids"]
                    existing_set = set(existing)
                    added_ids = [eid for eid in ex_ids if eid not in existing_set]
                    if len(existing) + len(added_ids) > content_grouping.MAX_EXAMPLES_PER_GROUP:
                        if drop_invalid:
                            plan.dropped_invalid += 1
                        else:
                            plan.errors.append(
                                f'Cannot add examples to "{cur_name}": a group can have at most '
                                f'{content_grouping.MAX_EXAMPLES_PER_GROUP} example images.'
                            )
                        continue
                    if added_ids:
                        old_n = len(existing)
                        merged = [*existing, *added_ids]
                        added_set = set(added_ids)
                        candidate["example_image_ids"] = merged
                        clean_op["example_refs"] = [n for n in refs if ref_map.get(n) in added_set]
                        diffs.append(f"examples: +{len(added_ids)} ({old_n} \u2192 {len(merged)})")
                        examples_to_record = added_ids

            if "enabled" in raw_op:
                new_en = bool(raw_op["enabled"])
                if new_en != candidate["enabled"]:
                    candidate["enabled"] = new_en
                    clean_op["enabled"] = new_en
                    diffs.append("enabled" if new_en else "paused")

            if not diffs:
                if drop_invalid:
                    continue
                continue
            groups[idx] = candidate
            if examples_to_record is not None:
                _record_examples(examples_to_record)
            plan.effective_ops.append(clean_op)
            plan.notes.append(f'Edit "{cur_name}": {"; ".join(diffs)}.')
            plan.has_config_changes = True
            continue

        if kind == "pause":
            name = str(raw_op.get("name") or "").strip()
            idx = _find_group_idx(groups, name)
            if idx is None:
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append(f'Cannot pause "{name}" because no saved custom group has that name.')
                continue
            if not groups[idx]["enabled"]:
                if drop_invalid:
                    continue
                continue
            groups[idx]["enabled"] = False
            plan.effective_ops.append({"op": "pause", "name": groups[idx]["name"]})
            plan.notes.append(f'Pause "{groups[idx]["name"]}" (kept saved, excluded from grouping).')
            plan.has_config_changes = True
            continue

        if kind == "enable":
            name = str(raw_op.get("name") or "").strip()
            idx = _find_group_idx(groups, name)
            if idx is None:
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append(f'Cannot enable "{name}" because no saved custom group has that name.')
                continue
            if groups[idx]["enabled"]:
                if drop_invalid:
                    continue
                continue
            groups[idx]["enabled"] = True
            plan.effective_ops.append({"op": "enable", "name": groups[idx]["name"]})
            plan.notes.append(f'Enable "{groups[idx]["name"]}".')
            plan.has_config_changes = True
            continue

        if kind == "remove":
            name = str(raw_op.get("name") or "").strip()
            idx = _find_group_idx(groups, name)
            if idx is None:
                if drop_invalid:
                    plan.dropped_invalid += 1
                else:
                    plan.errors.append(f'Cannot remove "{name}" because no saved custom group has that name.')
                continue
            removed = groups.pop(idx)
            plan.effective_ops.append({"op": "remove", "name": removed["name"]})
            plan.notes.append(f'Remove "{removed["name"]}".')
            plan.has_config_changes = True
            continue

    enabled_count = sum(1 for g in groups if g["enabled"])

    # Standalone `mode:` / `strictness:` with no saved groups (including an existing empty
    # ContentCustomConfig row after all groups were removed) and none added: reject/drop.
    if not snap["groups"] and not groups and any(o.get("op") in ("mode", "strictness") for o in plan.effective_ops):
        if drop_invalid:
            removed_n = sum(1 for o in plan.effective_ops if o.get("op") in ("mode", "strictness"))
            plan.dropped_invalid += removed_n
            plan.effective_ops = [o for o in plan.effective_ops if o.get("op") not in ("mode", "strictness")]
            plan.has_config_changes = any(
                o.get("op") in ("add", "edit", "pause", "enable", "remove", "mode", "strictness")
                for o in plan.effective_ops
            )
        else:
            plan.errors.append("Cannot change mode or strictness without any custom content groups.")

    # Resolve strictness validity for the final target config.
    if not had_config and not strictness_explicit:
        strictness = _default_strictness(enabled_count, independent)
    elif strictness == "off" and (independent or enabled_count == 1):
        if strictness_explicit:
            why = "Independent mode" if independent else "a single enabled group"
            if drop_invalid:
                # Drop the invalid explicit `strictness: off` op and fall back cleanly if other ops remain,
                # or reject the whole patch if `strictness: off` was the only op.
                plan.dropped_invalid += sum(1 for o in plan.effective_ops if o.get("op") == "strictness")
                plan.effective_ops = [o for o in plan.effective_ops if o.get("op") != "strictness"]
                strictness = "balanced"
                if not plan.effective_ops:
                    plan.has_config_changes = False
            else:
                plan.errors.append(f"Strictness 'Off' cannot be used with {why}.")
        else:
            why = "Independent mode" if independent else "a single enabled group"
            strictness = "balanced"
            plan.notes.append(f"Strictness adjusted from Off to Balanced ({why} requires a cutoff).")

    # If the block only requested `regroup`, ensure there is at least one enabled saved group.
    if plan.wants_regroup and not plan.has_config_changes:
        if not groups or enabled_count == 0:
            if drop_invalid:
                plan.dropped_invalid += sum(1 for o in plan.effective_ops if o.get("op") == "regroup")
                plan.effective_ops = [o for o in plan.effective_ops if o.get("op") != "regroup"]
                plan.wants_regroup = False
            else:
                plan.errors.append("Cannot regroup: there are no enabled saved custom groups.")
        else:
            plan.notes.append(f"Regroup using {_plural(enabled_count, 'enabled custom group')}.")

    plan.target_groups = groups
    plan.target_strictness = strictness
    plan.target_independent = independent
    return plan


# --- Store-time preparation --------------------------------------------------------------


async def parse_and_prepare_with_dropped(
    db: AsyncSession, chat_id: str, dataset_id: str, content: str
) -> tuple[list[dict], list[tuple[str, bool]]]:
    """Parse `crucible-content-groups` blocks from `content`, resolve `images:...` refs
    through `analyst_refs.resolve_images`, validate against current `content_custom_configs`,
    and return `(effective_ops, dropped_items)` where each item in `dropped_items` is
    `(reason, partial)` — a privacy-safe fixed explanation and whether it describes a
    partial adjustment (`True`) rather than a dropped line (`False`)."""
    from backend.services import analyst_refs

    raw_ops, parse_dropped = parse_content_groups_with_dropped(content)
    dropped: list[tuple[str, bool]] = [(r, False) for r in parse_dropped]
    if not raw_ops:
        return [], dropped

    all_nums: list[int] = []
    for op in raw_ops:
        for n in op.get("example_refs") or []:
            if n not in all_nums:
                all_nums.append(n)
    found = await analyst_refs.resolve_images(db, chat_id, dataset_id, all_nums) if all_nums else []
    ref_map = dict(found)

    # Filter ops whose explicit `examples:` field resolved to zero live dataset images,
    # while tracking any skipped example numbers on surviving ops.
    filtered: list[dict] = []
    missing_examples: list[int] = []
    for op in raw_ops:
        if op.get("op") == "add":
            had_examples = bool(op.pop("_had_examples", False))
            raw_refs = list(op.get("example_refs") or [])
            refs = [n for n in raw_refs if n in ref_map]
            if had_examples and not refs and not op.get("phrases"):
                # Model intended an example-only group, but none of its image refs resolved.
                dropped.append(("example image numbers are not in this dataset", False))
                continue
            if len(refs) < len(raw_refs):
                missing_examples.extend(n for n in raw_refs if n not in ref_map)
            op["example_refs"] = refs
            filtered.append(op)
        elif op.get("op") == "edit":
            if "example_refs" in op and op["example_refs"]:
                raw_refs = list(op["example_refs"])
                refs = [n for n in raw_refs if n in ref_map]
                if not refs:
                    op = {k: v for k, v in op.items() if k != "example_refs"}
                    if set(op) <= {"op", "name"}:
                        dropped.append(("example image numbers are not in this dataset", False))
                        continue
                    missing_examples.extend(raw_refs)
                else:
                    if len(refs) < len(raw_refs):
                        missing_examples.extend(n for n in raw_refs if n not in ref_map)
                    op = {**op, "example_refs": refs}
            filtered.append(op)
        else:
            filtered.append(op)

    if not filtered:
        return [], dropped

    cfg = (await db.execute(
        select(ContentCustomConfig).where(ContentCustomConfig.dataset_id == dataset_id)
    )).scalar_one_or_none()
    plan = simulate_patch(cfg, filtered, ref_map, drop_invalid=True)
    for _ in range(plan.dropped_invalid):
        dropped.append(("content-group change could not be applied", False))
    # Harmless no-ops (e.g. `mode: linked` alongside a valid `add`) stay silent; only note
    # when the entire block produced no effective changes and no invalid drops already spoke.
    if not plan.effective_ops and not dropped:
        dropped.append(("content-group changes were already in effect", False))
    if plan.effective_ops and missing_examples:
        issued = await analyst_refs.issued_image_numbers(db, chat_id, missing_examples)
        reason = (
            "some example image numbers were not issued by this chat"
            if any(n not in issued for n in missing_examples)
            else "some example image numbers are no longer in this dataset"
        )
        dropped.append((reason, True))
    return plan.effective_ops, dropped


async def parse_and_prepare(
    db: AsyncSession, chat_id: str, dataset_id: str, content: str
) -> list[dict]:
    """Parse `crucible-content-groups` blocks from `content`, resolve `images:...` refs
    through `analyst_refs.resolve_images`, validate against current `content_custom_configs`,
    and return the cleaned op list (or `[]` if nothing valid remains)."""
    ops, _dropped = await parse_and_prepare_with_dropped(db, chat_id, dataset_id, content)
    return ops


# --- Live state & cached preview helper --------------------------------------------------


@dataclass
class _ExampleBuckets:
    valid_with_vec: set[str] = field(default_factory=set)
    no_vector: set[str] = field(default_factory=set)
    foreign: set[str] = field(default_factory=set)
    missing: set[str] = field(default_factory=set)


@dataclass
class _Prepared:
    cfg: ContentCustomConfig | None
    cfg_fp: str
    grouping: ContentGrouping | None
    with_vector: int
    image_total: int
    plan: PatchPlan
    can_regroup: bool
    regroup_reason: str | None
    vectorless_examples: int
    missing_saved_examples: int = 0
    foreign_examples: int = 0


async def _classify_examples(
    db: AsyncSession, dataset_id: str, example_ids: list[str]
) -> _ExampleBuckets:
    """Partition example image IDs into: in this dataset with a CLIP vector, in this
    dataset without a vector, moved to another dataset (`foreign`), or deleted (`missing`)."""
    unique = list(dict.fromkeys(example_ids))
    buckets = _ExampleBuckets()
    if not unique:
        return buckets
    from backend.utils import chunked

    seen: set[str] = set()
    for batch in chunked(unique, 900):
        rows = (await db.execute(
            select(Image.id, Image.dataset_id, case((_HAS_VECTOR, 1), else_=0))
            .where(Image.id.in_(batch))
        )).all()
        for img_id, ds_id, has_v in rows:
            seen.add(img_id)
            if ds_id != dataset_id:
                buckets.foreign.add(img_id)
            elif has_v:
                buckets.valid_with_vec.add(img_id)
            else:
                buckets.no_vector.add(img_id)
    buckets.missing.update(eid for eid in unique if eid not in seen)
    return buckets


def _needs_clip_text_from_buckets(
    enabled_groups: list[dict], valid_with_vec: set[str]
) -> bool:
    for g in enabled_groups:
        if g.get("phrases") or g.get("exclude_phrases"):
            return True
        # Example-only group falls back to `[name]` (needs CLIP) if none of its examples has a vector.
        if not any(eid in valid_with_vec for eid in (g.get("example_image_ids") or [])):
            return True
    return False


async def _prepare(db: AsyncSession, dataset_id: str, s: Scope, *, use_cache: bool = True) -> _Prepared:
    cache_key = "content_groups_prepared"
    if use_cache and cache_key in s.cache:
        return s.cache[cache_key]

    from backend.services import analyst_refs, look_for_service

    ops = list((s.refs or {}).get("ops") or [])
    all_nums: list[int] = []
    for op in ops:
        for n in op.get("example_refs") or []:
            if n not in all_nums:
                all_nums.append(n)
    ref_map: dict[int, str] = {}
    if all_nums and s.chat_id:
        ref_map = dict(await analyst_refs.resolve_images(db, s.chat_id, dataset_id, all_nums))

    cfg_stmt = select(ContentCustomConfig).where(ContentCustomConfig.dataset_id == dataset_id)
    grp_stmt = select(ContentGrouping).where(ContentGrouping.dataset_id == dataset_id)
    if not use_cache:
        # `AsyncSessionLocal` uses `expire_on_commit=False`, and `_confirm` already loaded
        # these rows into the session's identity map before acquiring `dataset_lock`.
        # `populate_existing=True` forces a fresh DB read so concurrent edits are never missed.
        cfg_stmt = cfg_stmt.execution_options(populate_existing=True)
        grp_stmt = grp_stmt.execution_options(populate_existing=True)
    cfg = (await db.execute(cfg_stmt)).scalar_one_or_none()
    grouping = (await db.execute(grp_stmt)).scalar_one_or_none()
    total_row = (await db.execute(indexed_by(
        select(func.count(Image.id), func.coalesce(func.sum(case((_HAS_VECTOR, 1), else_=0)), 0))
        .where(Image.dataset_id == dataset_id),
        Image, STATS_SCAN_INDEX,
    ))).one()
    image_total, with_vector = int(total_row[0] or 0), int(total_row[1] or 0)

    plan = simulate_patch(cfg, ops, ref_map, drop_invalid=False)

    # Strip any example image moved to another dataset from all target groups (enabled and
    # paused) so an untouched group's moved example never blocks saving or regrouping.
    all_target_ex = [
        eid for g in plan.target_groups for eid in (g.get("example_image_ids") or [])
    ]
    buckets = await _classify_examples(db, dataset_id, all_target_ex)
    if buckets.foreign:
        for g in plan.target_groups:
            if g.get("example_image_ids"):
                g["example_image_ids"] = [
                    eid for eid in g["example_image_ids"] if eid not in buckets.foreign
                ]
        if plan.example_image_ids:
            plan.example_image_ids = [
                eid for eid in plan.example_image_ids if eid not in buckets.foreign
            ]

    enabled_groups = [g for g in plan.target_groups if g["enabled"]]
    enabled_ex = list(dict.fromkeys(
        eid for g in enabled_groups for eid in (g.get("example_image_ids") or [])
    ))
    vectorless_ex = sum(1 for eid in enabled_ex if eid in buckets.no_vector)
    missing_saved_ex = sum(1 for eid in enabled_ex if eid in buckets.missing)
    needs_clip = _needs_clip_text_from_buckets(enabled_groups, buckets.valid_with_vec)

    can_regroup = True
    regroup_reason: str | None = None
    if not enabled_groups:
        can_regroup = False
        if not plan.target_groups:
            regroup_reason = "no custom groups remain after this update."
        else:
            regroup_reason = "all custom groups in this update are paused."
    elif with_vector < content_grouping.MIN_CUSTOM_VECTORS:
        can_regroup = False
        regroup_reason = (
            f"none of the {image_total} images have a CLIP vector yet "
            "(run CLIP embeddings on the Quality page first)."
        )
    elif needs_clip and not look_for_service.clip_available():
        can_regroup = False
        regroup_reason = (
            "CLIP text encoding requires PyTorch and open_clip "
            "(example-only groups still work without CLIP)."
        )

    prep = _Prepared(
        cfg=cfg,
        cfg_fp=config_fingerprint(cfg),
        grouping=grouping,
        with_vector=with_vector,
        image_total=image_total,
        plan=plan,
        can_regroup=can_regroup,
        regroup_reason=regroup_reason,
        vectorless_examples=vectorless_ex,
        missing_saved_examples=missing_saved_ex,
        foreign_examples=len(buckets.foreign),
    )
    if use_cache:
        s.cache[cache_key] = prep
    return prep


# --- Registered `Action` callables -------------------------------------------------------


def action_title(s: Scope, n: int) -> str:
    """Card heading built from `s.refs["ops"]` without DB queries."""
    ops = list((s.refs or {}).get("ops") or [])
    if not ops:
        return "Update custom content groups"
    kinds = [o.get("op") for o in ops]
    if all(k == "regroup" for k in kinds):
        return "Regroup custom content groups"
    group_ops = [o for o in ops if o.get("op") in ("add", "edit", "pause", "enable", "remove")]
    if group_ops and all(o.get("op") == "add" for o in group_ops):
        if len(group_ops) == 1 and len(ops) == 1:
            return f'Create custom content group "{group_ops[0].get("name", "")}"'
        return f"Create {_plural(len(group_ops), 'custom content group')}"
    if group_ops and all(o.get("op") == "remove" for o in group_ops) and len(group_ops) == len(ops):
        return f"Remove {_plural(len(group_ops), 'custom content group')}"
    if group_ops and all(o.get("op") == "pause" for o in group_ops) and len(group_ops) == len(ops):
        return f"Pause {_plural(len(group_ops), 'custom content group')}"
    if group_ops and all(o.get("op") == "enable" for o in group_ops) and len(group_ops) == len(ops):
        return f"Enable {_plural(len(group_ops), 'custom content group')}"
    count = n if n > 0 else len(ops)
    return f"Update custom content groups ({_plural(count, 'change')})"


async def scope_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    prep = await _prepare(db, dataset_id, s)
    return len(prep.plan.effective_ops)


async def scope_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    prep = await _prepare(db, dataset_id, s)
    return list(prep.plan.example_image_ids)


async def choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
    prep = await _prepare(db, dataset_id, s)
    if prep.plan.errors or not prep.plan.effective_ops:
        return []
    if prep.plan.wants_regroup and not prep.plan.has_config_changes:
        if not prep.can_regroup:
            return []
        return [ChoiceOut(
            key="apply",
            label="Action",
            options=[ChoiceOptionOut(
                value="save_and_regroup",
                label="Regroup now",
                note="Re-runs custom grouping with your saved groups.",
            )],
            default="save_and_regroup",
        )]

    save_only = ChoiceOptionOut(
        value="save_only",
        label="Save only",
        note=(
            "Removes all saved custom groups and clears any active custom grouping."
            if not prep.plan.target_groups
            else "Saves these custom group definitions as a draft without changing the active grouping."
        ),
    )
    if not prep.can_regroup:
        return [ChoiceOut(
            key="apply",
            label="Action",
            options=[save_only],
            default="save_only",
            note=f"Save & Regroup is unavailable: {prep.regroup_reason}",
        )]
    save_and_regroup = ChoiceOptionOut(
        value="save_and_regroup",
        label="Save & Regroup",
        note="Saves these custom groups and regroups the dataset now (CLIP-estimated, approximate).",
    )
    return [ChoiceOut(
        key="apply",
        label="Action",
        options=[save_and_regroup, save_only],
        default="save_and_regroup",
    )]


async def detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    prep = await _prepare(db, dataset_id, s)
    notes = list(prep.plan.notes)
    total_g = len(prep.plan.target_groups)
    enabled_g = sum(1 for g in prep.plan.target_groups if g["enabled"])
    paused_g = total_g - enabled_g
    mode_label = "Independent" if prep.plan.target_independent else "Linked"
    strict_label = _STRICTNESS_LABELS.get(prep.plan.target_strictness, prep.plan.target_strictness)
    if prep.plan.has_config_changes:
        if total_g == 0:
            notes.append("Result: no saved custom groups remaining (clears any active custom grouping).")
        else:
            status_bits = f"{enabled_g} enabled" + (f", {paused_g} paused" if paused_g else "")
            notes.append(
                f"Result: {_plural(total_g, 'custom group')} ({status_bits}), "
                f"{mode_label} mode, {strict_label} strictness."
            )
    if prep.plan.missing_ref_count:
        n = prep.plan.missing_ref_count
        notes.append(
            f"Note: {_plural(n, 'referenced example image')} "
            f"{'is' if n == 1 else 'are'} no longer in this dataset and will be skipped."
        )
    if prep.foreign_examples:
        n = prep.foreign_examples
        action_word = (
            "will be removed from the saved groups"
            if prep.plan.has_config_changes
            else "will be skipped when grouping"
        )
        notes.append(
            f"Note: {_plural(n, 'example image')} moved to another dataset and {action_word}."
        )
    if prep.vectorless_examples:
        n = prep.vectorless_examples
        notes.append(
            f"Note: {_plural(n, 'example image')} "
            f"{'has' if n == 1 else 'have'} no CLIP vector yet and will be skipped when grouping."
        )
    if prep.missing_saved_examples:
        n = prep.missing_saved_examples
        notes.append(
            f"Note: {_plural(n, 'saved example image')} "
            f"{'is' if n == 1 else 'are'} no longer in this dataset and will be skipped when grouping."
        )
    return {
        "config_fingerprint": prep.cfg_fp,
        "grouping_id": prep.grouping.id if prep.grouping is not None else None,
        "can_regroup": prep.can_regroup,
        "notes": notes,
    }


async def refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    prep = await _prepare(db, dataset_id, s)
    out = list(prep.plan.errors)
    if prep.plan.wants_regroup and not prep.plan.has_config_changes and not prep.can_regroup and not out:
        out.append(f"Cannot regroup right now: {prep.regroup_reason}")
    return out


async def _active_custom_snapshot(
    db: AsyncSession, grouping: ContentGrouping | None
) -> dict | None:
    """Capture the active custom grouping's own definition from `ContentGroup` rows so Undo
    can restore what was actually active even when saved drafts differed."""
    if grouping is None or grouping.mode != "custom":
        return None
    rows = (await db.execute(
        select(ContentGroup)
        .where(ContentGroup.grouping_id == grouping.id, ContentGroup.kind == "custom")
        .order_by(ContentGroup.index)
    )).scalars().all()
    ind = bool(grouping.independent)
    strict = (
        grouping.strictness
        if grouping.strictness in content_grouping.STRICTNESS_VALUES
        else _default_strictness(len(rows), ind)
    )
    return {
        "groups": [
            {
                "name": g.name,
                "phrases": list(g.phrases or []),
                "exclude_phrases": list(g.exclude_phrases or []),
                "example_image_ids": list(g.example_image_ids or []),
                "enabled": True,
            }
            for g in rows
        ],
        "strictness": strict,
        "independent": ind,
    }


async def _rebind_grouping_id(
    db: AsyncSession, dataset_id: str, *, old_gid: str, new_gid: str
) -> None:
    """After Undo re-runs a prior grouping (creating a new `ContentGrouping.id`), rebind
    any earlier still-undoable action on this dataset whose `after_grouping_id` pointed to
    `old_gid` so LIFO Undo of stacked Save & Regroup cards succeeds."""
    rows = (await db.execute(
        select(ChatActionChange)
        .join(ChatAction, ChatAction.id == ChatActionChange.action_id)
        .join(ChatMessage, ChatMessage.id == ChatAction.message_id)
        .join(Chat, Chat.id == ChatMessage.chat_id)
        .where(
            Chat.dataset_id == dataset_id,
            ChatActionChange.kind == "content_groups",
            ChatAction.status.in_(("done", "partial")),
        )
        .execution_options(populate_existing=True)
    )).scalars().all()
    changed = False
    for row in rows:
        if not row.before:
            continue
        try:
            payload = json.loads(row.before)
        except ValueError:
            continue
        if payload.get("after_grouping_id") == old_gid:
            payload["after_grouping_id"] = new_gid
            row.before = json.dumps(payload, separators=(",", ":"))
            changed = True
    if changed:
        await db.commit()


async def execute(
    db: AsyncSession,
    dataset_id: str,
    s: Scope,
    ids: list[str],
    choice: dict,
    *,
    action_id: int,
    confirmed: dict,
) -> Outcome:
    """Apply the custom content-group patch through `content_groups_service`, recording
    prior state in `ChatActionChange` for one-click Undo."""
    from backend.services import content_groups_service
    from backend.services.analyst_actions import Outcome

    # Serialize against concurrent modal edits/regroups under `dataset_lock` so the
    # fingerprint/grouping check and mutation are atomic (no TOCTOU, no AB-BA deadlock:
    # `_run_inline` committed `_claim` before calling `execute`).
    async with content_groups_service.dataset_lock(dataset_id):
        prep = await _prepare(db, dataset_id, s, use_cache=False)
        if prep.cfg_fp != confirmed.get("config_fingerprint"):
            return Outcome(
                "failed",
                error="Your custom content groups changed since the card was shown. "
                      "Check the updated preview and confirm again.",
            )
        live_gid = prep.grouping.id if prep.grouping is not None else None
        if live_gid != confirmed.get("grouping_id"):
            return Outcome(
                "failed",
                error="Active content groups changed since the card was shown. "
                      "Check the updated preview and confirm again.",
            )
        if prep.plan.errors:
            return Outcome("failed", error=prep.plan.errors[0])
        if not prep.plan.effective_ops:
            return Outcome("failed", error="Nothing in this update would change your current content groups.")

        before_snap = _config_snapshot(prep.cfg)
        before_grouping_mode = prep.grouping.mode if prep.grouping is not None else None
        before_grouping_id = live_gid
        before_active_custom = await _active_custom_snapshot(db, prep.grouping)

        apply_mode = choice.get("apply") or ("save_and_regroup" if prep.can_regroup else "save_only")
        specs = [CustomGroupSpec.model_validate(g) for g in prep.plan.target_groups]
        enabled_count = sum(1 for g in specs if g.enabled)
        did_regroup = False

        if apply_mode == "save_only":
            try:
                await content_groups_service.save_custom_config(
                    db,
                    ContentCustomConfigIn(
                        dataset_id=dataset_id,
                        groups=specs,
                        strictness=prep.plan.target_strictness,
                        independent=prep.plan.target_independent,
                    ),
                    _locked=True,
                )
            except HTTPException as exc:
                await db.rollback()
                return Outcome("failed", error=str(exc.detail))
        else:
            regroup_body = (
                ContentCustomRunRequest(
                    dataset_id=dataset_id,
                    groups=specs,
                    strictness=prep.plan.target_strictness,
                    independent=prep.plan.target_independent,
                )
                if prep.plan.has_config_changes
                else ContentCustomRunRequest(dataset_id=dataset_id)
            )
            try:
                await content_groups_service.regroup_custom(db, regroup_body, _locked=True)
                did_regroup = True
            except BaseException as exc:
                # Check if `regroup_custom`'s save-first step already committed the new config.
                import asyncio as _asyncio

                async def _check_partial() -> tuple[str, str | None]:
                    await db.rollback()
                    new_cfg = (await db.execute(
                        select(ContentCustomConfig)
                        .where(ContentCustomConfig.dataset_id == dataset_id)
                        .execution_options(populate_existing=True)
                    )).scalar_one_or_none()
                    after_fp = config_fingerprint(new_cfg)
                    after_grouping = (await db.execute(
                        select(ContentGrouping)
                        .where(ContentGrouping.dataset_id == dataset_id)
                        .execution_options(populate_existing=True)
                    )).scalar_one_or_none()
                    return after_fp, (after_grouping.id if after_grouping is not None else None)

                after_fp, after_gid = await _asyncio.shield(_check_partial())
                detail_msg = (
                    str(exc.detail) if isinstance(exc, HTTPException)
                    else "Request was cancelled during regrouping." if isinstance(exc, _asyncio.CancelledError)
                    else (str(exc) or type(exc).__name__)
                )
                if prep.plan.has_config_changes and after_fp != prep.cfg_fp:
                    # Save succeeded and committed before CLIP/vector/runtime failure or
                    # disconnect: record change so the card lands `partial` (amber warning,
                    # never stuck at `running`) and remains Undoable.
                    before_payload = {
                        "had_config": before_snap["had_config"],
                        "config_changed": True,
                        "config": {
                            "groups": before_snap["groups"],
                            "strictness": before_snap["strictness"],
                            "independent": before_snap["independent"],
                        },
                        "grouping_mode": before_grouping_mode,
                        "grouping_id": before_grouping_id,
                        "active_custom": before_active_custom,
                        "grouping_changed": before_grouping_id != after_gid,
                        "after_grouping_id": after_gid,
                    }
                    change_row = ChatActionChange(
                        action_id=action_id,
                        kind="content_groups",
                        before=json.dumps(before_payload, separators=(",", ":")),
                        after_hash=after_fp,
                    )
                    partial_outcome = Outcome(
                        "partial",
                        result={
                            "did_regroup": False,
                            "after_grouping_id": after_gid,
                            "after_fingerprint": after_fp,
                            "group_count": len(specs),
                            "enabled_count": enabled_count,
                            "regroup_error": detail_msg,
                        },
                        error=f"Saved your custom content groups, but could not regroup: {detail_msg}",
                        changes=[change_row],
                    )
                    if isinstance(exc, _asyncio.CancelledError):
                        # Return the partial outcome so `_run_inline` persists the owned
                        # `partial` row + `ChatActionChange` cleanly instead of leaving
                        # saved edits non-undoable.
                        return partial_outcome
                    return partial_outcome
                if isinstance(exc, HTTPException):
                    return Outcome("failed", error=detail_msg)
                raise

        after_cfg = (await db.execute(
            select(ContentCustomConfig)
            .where(ContentCustomConfig.dataset_id == dataset_id)
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()
        after_grouping = (await db.execute(
            select(ContentGrouping)
            .where(ContentGrouping.dataset_id == dataset_id)
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()
        after_fp = config_fingerprint(after_cfg)
        after_gid = after_grouping.id if after_grouping is not None else None
        grouping_changed = did_regroup or (before_grouping_id != after_gid)
        config_changed = after_fp != prep.cfg_fp

        before_payload = {
            "had_config": before_snap["had_config"],
            "config_changed": config_changed,
            "config": {
                "groups": before_snap["groups"],
                "strictness": before_snap["strictness"],
                "independent": before_snap["independent"],
            },
            "grouping_mode": before_grouping_mode,
            "grouping_id": before_grouping_id,
            "active_custom": before_active_custom,
            "grouping_changed": grouping_changed,
            "after_grouping_id": after_gid,
        }
        change_row = ChatActionChange(
            action_id=action_id,
            kind="content_groups",
            before=json.dumps(before_payload, separators=(",", ":")),
            after_hash=after_fp,
        )

        if did_regroup:
            vec_n = after_grouping.vector_count if after_grouping is not None else prep.with_vector
            if prep.plan.has_config_changes:
                summary = (
                    f"Saved {_plural(len(specs), 'custom content group')} "
                    f"({enabled_count} enabled) and regrouped {_plural(vec_n, 'image')}."
                )
            else:
                summary = f"Regrouped {_plural(vec_n, 'image')} using {_plural(enabled_count, 'custom content group')}."
        elif len(specs) == 0:
            summary = "Removed all saved custom content groups" + (
                " and cleared the active custom grouping." if grouping_changed else "."
            )
        else:
            summary = (
                f"Saved {_plural(len(specs), 'custom content group')} "
                f"({enabled_count} enabled) without regrouping."
            )

        return Outcome(
            "done",
            result={
                "summary": summary,
                "did_regroup": did_regroup,
                "after_grouping_id": after_gid,
                "after_fingerprint": after_fp,
                "group_count": len(specs),
                "enabled_count": enabled_count,
            },
            changes=[change_row],
        )


def _format_undo_msg(
    cfg_msg: str | None, group_msg: str | None, *, dropped_foreign: int = 0, is_error: bool = False
) -> str:
    if cfg_msg and group_msg:
        sep = ", " if is_error else " and "
        base = f"{cfg_msg}{sep}{group_msg}"
    elif cfg_msg:
        base = cfg_msg
    elif group_msg:
        base = group_msg[0].upper() + group_msg[1:]
    else:
        base = "Undone"
    if dropped_foreign:
        base += f" (dropped {_plural(dropped_foreign, 'example image')} now in another dataset)"
    return base if base.endswith(".") else base + "."


async def undo(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Undo a confirmed `update_content_groups` action:

    1. Inside `dataset_lock`, verify live `content_custom_configs` still matches
       `after_hash` (and active `ContentGrouping.id` still matches `after_grouping_id`
       when grouping changed); otherwise refuse with 409 before mutating anything.
    2. Restore `before_config` first when saved config changed (or delete
       `content_custom_configs` if none existed), dropping any example images that have
       since moved to another dataset.
    3. If grouping changed, restore the prior active grouping (`None` -> clear,
       `auto` -> re-run Auto, `custom` -> re-run the recorded prior active custom grouping
       without overwriting saved config), rebinding earlier undoable actions'
       `after_grouping_id` to the newly created grouping ID, and falling back cleanly if
       any error occurs at Undo time.
    """
    from backend.services import content_groups_service

    # Capture scalar IDs before any commit/rollback so error-path logging never touches
    # expired ORM attributes outside the greenlet context.
    action_id = a.id
    dataset_id = chat.dataset_id

    change = (await db.execute(
        select(ChatActionChange).where(
            ChatActionChange.action_id == action_id,
            ChatActionChange.kind == "content_groups",
        )
    )).scalar_one_or_none()
    if change is None or not change.before:
        return {"undo_summary": "No saved content-group change record was found to undo."}

    before_data = json.loads(change.before)

    async with content_groups_service.dataset_lock(dataset_id):
        live_cfg = (await db.execute(
            select(ContentCustomConfig)
            .where(ContentCustomConfig.dataset_id == dataset_id)
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()
        if config_fingerprint(live_cfg) != change.after_hash:
            raise HTTPException(
                409,
                "Your custom content groups were edited manually after this action ran, so it "
                "cannot be undone automatically. Edit them in the Content groups dialog instead.",
            )

        grouping_changed = bool(before_data.get("grouping_changed"))
        if grouping_changed:
            live_grouping = (await db.execute(
                select(ContentGrouping)
                .where(ContentGrouping.dataset_id == dataset_id)
                .execution_options(populate_existing=True)
            )).scalar_one_or_none()
            live_gid = live_grouping.id if live_grouping is not None else None
            if live_gid != before_data.get("after_grouping_id"):
                raise HTTPException(
                    409,
                    "Active content groups were regrouped or cleared after this action ran, so it "
                    "cannot be undone automatically. Edit them in the Content groups dialog instead.",
                )

        # Step 1: Restore prior saved custom config first (when this action changed it).
        had_config = bool(before_data.get("had_config"))
        config_changed = bool(before_data.get("config_changed", True))
        prev_cfg = before_data.get("config") or {}
        prev_raw_groups = [
            {
                **g,
                "example_image_ids": list(g.get("example_image_ids") or []),
            }
            for g in (prev_cfg.get("groups") or [])
        ]
        prev_strict: Strictness = prev_cfg.get("strictness") or "loose"
        prev_ind = bool(prev_cfg.get("independent", False))

        dropped_foreign: set[str] = set()
        if config_changed and had_config:
            prev_ex = [eid for g in prev_raw_groups for eid in g["example_image_ids"]]
            prev_buckets = await _classify_examples(db, dataset_id, prev_ex)
            if prev_buckets.foreign:
                dropped_foreign.update(prev_buckets.foreign)
                for g in prev_raw_groups:
                    g["example_image_ids"] = [
                        eid for eid in g["example_image_ids"] if eid not in prev_buckets.foreign
                    ]

        prev_groups = [CustomGroupSpec.model_validate(g) for g in prev_raw_groups]
        if prev_strict == "off" and (prev_ind or sum(1 for g in prev_groups if g.enabled) == 1):
            prev_strict = "balanced"

        cfg_msg: str | None
        if not config_changed:
            cfg_msg = None
        elif had_config:
            await content_groups_service.save_custom_config(
                db,
                ContentCustomConfigIn(
                    dataset_id=dataset_id,
                    groups=prev_groups,
                    strictness=prev_strict,
                    independent=prev_ind,
                ),
                _locked=True,
            )
            cfg_msg = "Restored your previous saved custom content groups"
        else:
            await content_groups_service.delete_custom_config(db, dataset_id, _locked=True)
            cfg_msg = "Removed the saved custom content groups added by this action"

        if not grouping_changed:
            return {
                "undo_summary": _format_undo_msg(cfg_msg, None, dropped_foreign=len(dropped_foreign)),
                "undo_restored_grouping": False,
            }

        # Step 2: Restore prior active grouping (with safe fallback on any non-cancel error
        # so the already-restored saved config always persists a clear `undo_summary`).
        prev_mode = before_data.get("grouping_mode")
        restored_from_gid = before_data.get("grouping_id")

        async def _maybe_rebind() -> None:
            if not restored_from_gid:
                return
            new_gid = (await db.execute(
                select(ContentGrouping.id)
                .where(ContentGrouping.dataset_id == dataset_id)
                .execution_options(populate_existing=True)
            )).scalar_one_or_none()
            if new_gid and new_gid != restored_from_gid:
                await _rebind_grouping_id(db, dataset_id, old_gid=restored_from_gid, new_gid=new_gid)

        if prev_mode is None:
            try:
                await content_groups_service.clear_grouping(
                    db, dataset_id, clear_saved=False, _locked=True
                )
                return {
                    "undo_summary": _format_undo_msg(
                        cfg_msg, "cleared the active grouping", dropped_foreign=len(dropped_foreign)
                    ),
                    "undo_restored_grouping": True,
                }
            except Exception as exc:  # noqa: BLE001 — keep Step 1 restored, persist summary
                await db.rollback()
                err = str(exc.detail) if isinstance(exc, HTTPException) else (str(exc) or type(exc).__name__)
                logger.warning("Undo clear_grouping failed for action %s", action_id, exc_info=True)
                return {
                    "undo_summary": _format_undo_msg(
                        cfg_msg,
                        f"but could not clear the active grouping ({err})",
                        dropped_foreign=len(dropped_foreign),
                        is_error=True,
                    ),
                    "undo_restored_grouping": False,
                }

        if prev_mode == "auto":
            try:
                await content_groups_service.regroup(db, dataset_id, _locked=True)
                await _maybe_rebind()
                return {
                    "undo_summary": _format_undo_msg(
                        cfg_msg, "restored the previous automatic grouping", dropped_foreign=len(dropped_foreign)
                    ),
                    "undo_restored_grouping": True,
                }
            except Exception as exc:  # noqa: BLE001 — keep Step 1 restored, persist summary
                await db.rollback()
                err = str(exc.detail) if isinstance(exc, HTTPException) else (str(exc) or type(exc).__name__)
                if not isinstance(exc, HTTPException):
                    logger.warning("Undo Auto regroup failed for action %s", action_id, exc_info=True)
                return {
                    "undo_summary": _format_undo_msg(
                        cfg_msg,
                        f"but could not restore the previous automatic grouping ({err})",
                        dropped_foreign=len(dropped_foreign),
                        is_error=True,
                    ),
                    "undo_restored_grouping": False,
                }

        if prev_mode == "custom":
            active_custom = before_data.get("active_custom")
            if active_custom is not None:
                active_raw = [
                    {**g, "example_image_ids": list(g.get("example_image_ids") or []), "enabled": True}
                    for g in (active_custom.get("groups") or [])
                ]
                active_ind = bool(active_custom.get("independent", False))
                active_strict: Strictness = active_custom.get("strictness") or _default_strictness(
                    len(active_raw), active_ind
                )
            else:
                # Fallback for action rows created before `active_custom` was recorded.
                active_raw = [g.model_dump() for g in prev_groups if g.enabled] if had_config else []
                active_ind = prev_ind
                active_strict = prev_strict

            if active_raw:
                active_ex = [eid for g in active_raw for eid in g["example_image_ids"]]
                active_buckets = await _classify_examples(db, dataset_id, active_ex)
                if active_buckets.foreign:
                    dropped_foreign.update(active_buckets.foreign)
                    for g in active_raw:
                        g["example_image_ids"] = [
                            eid for eid in g["example_image_ids"] if eid not in active_buckets.foreign
                        ]

            active_specs = [CustomGroupSpec.model_validate(g) for g in active_raw]
            if active_strict == "off" and (active_ind or len(active_specs) == 1):
                active_strict = "balanced"

            if not active_specs:
                try:
                    await content_groups_service.clear_grouping(
                        db, dataset_id, clear_saved=False, _locked=True
                    )
                    return {
                        "undo_summary": _format_undo_msg(
                            cfg_msg,
                            "cleared the active grouping (no enabled prior custom groups to re-run)",
                            dropped_foreign=len(dropped_foreign),
                        ),
                        "undo_restored_grouping": False,
                    }
                except Exception as exc:  # noqa: BLE001
                    await db.rollback()
                    err = str(exc.detail) if isinstance(exc, HTTPException) else (str(exc) or type(exc).__name__)
                    logger.warning("Undo clear_grouping failed for action %s", action_id, exc_info=True)
                    return {
                        "undo_summary": _format_undo_msg(
                            cfg_msg,
                            f"but could not clear the active grouping ({err})",
                            dropped_foreign=len(dropped_foreign),
                            is_error=True,
                        ),
                        "undo_restored_grouping": False,
                    }
            try:
                await content_groups_service.regroup_custom(
                    db,
                    ContentCustomRunRequest(
                        dataset_id=dataset_id,
                        groups=active_specs,
                        strictness=active_strict,
                        independent=active_ind,
                    ),
                    _locked=True,
                    _save_config=False,
                )
                await _maybe_rebind()
                return {
                    "undo_summary": _format_undo_msg(
                        cfg_msg, "restored the previous custom grouping", dropped_foreign=len(dropped_foreign)
                    ),
                    "undo_restored_grouping": True,
                }
            except Exception as exc:  # noqa: BLE001 — keep Step 1 restored, persist summary
                await db.rollback()
                err = str(exc.detail) if isinstance(exc, HTTPException) else (str(exc) or type(exc).__name__)
                if not isinstance(exc, HTTPException):
                    logger.warning("Undo custom regroup failed for action %s", action_id, exc_info=True)
                return {
                    "undo_summary": _format_undo_msg(
                        cfg_msg,
                        f"but could not re-run the previous custom grouping ({err})",
                        dropped_foreign=len(dropped_foreign),
                        is_error=True,
                    ),
                    "undo_restored_grouping": False,
                }

        return {
            "undo_summary": _format_undo_msg(cfg_msg, None, dropped_foreign=len(dropped_foreign)),
            "undo_restored_grouping": False,
        }

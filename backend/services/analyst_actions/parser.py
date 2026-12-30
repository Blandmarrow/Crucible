"""Parsing `crucible-actions` blocks, resolving scopes, and storing pending actions."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatAction, ChatMessage
from backend.schemas.health import Finding
from backend.services import analyst_content_groups as content_group_actions
from backend.services import analyst_recaption as recaption_actions
from backend.services import health_service
from backend.services.analyst_actions.contracts import (
    _ALL,
    _ARG,
    _ARG2,
    _FILTER,
    _FINDING,
    _IMAGES,
    _LIST_MARKER,
    _MAX_CLASSIFY_LINE_LEN,
    BLOCK_RE,
    MAX_ACTIONS,
    MAX_DROPPED_ACTIONS,
    MAX_SCOPE_IMAGES,
    Scope,
    _facade_attr,
)
from backend.services.analyst_actions.file_actions import _is_rejects_folder_arg
from backend.services.analyst_actions.registry import ACTIONS
from backend.services.analyst_actions.threshold_actions import (
    _THRESHOLD_HEAD_RE,
    _THRESHOLD_RE,
    _parse_threshold_spec,
)
from backend.services.gate_flags import REJECTS_FOLDER


@dataclass(frozen=True)
class ParsedAction:
    action: str
    finding_id: str | None
    scope_kind: str = "finding"
    # A filter's number, or the image numbers in the order written.
    numbers: tuple[int, ...] = ()
    arg: str | None = None
    arg2: str | None = None


def _names() -> str:
    # An action's `_` also matches a space or a hyphen ("move to rejects").
    # Actions with their own fenced block (`content_groups`, `recaption`) or dedicated
    # line grammar (`set_threshold`) are parsed separately.
    block_actions = [
        n for n, a in ACTIONS.items()
        if "content_groups" not in a.scopes and n not in ("recaption", "set_threshold")
    ]
    return "|".join(n.replace("_", "[ _-]+") for n in sorted(block_actions, key=len, reverse=True))


def _line_re() -> re.Pattern:
    # The name ends at a word boundary, and a colon or spaces separate it from the finding.
    # ASCII only: under IGNORECASE alone `ſ` matches `s` and `ı` matches `i`, and such a
    # name, lowercased, is in no registry.
    # One run of spaces is matched by one `\s*` or `\s+`, never by two side by side: with
    # `\s*(?::\s*|\s+)` a long run before something that is no finding was tried at every
    # split, quadratic in its length on a matcher that holds the GIL (3.6 s at 20,000
    # spaces, measured 2026-12-09). The text is a model's reply, so it is not trusted.
    # After the name, up to two quoted arguments and then the target: a filter, image
    # numbers or `all`, tried before the bare finding id, which would otherwise read
    # `filter` or `all` as one. The second argument starts with a quote, so after the
    # first one's `\s*(?::\s*)?` no second run of spaces can follow it side by side.
    return re.compile(
        rf"^(?P<action>{_names()})\b(?:\s*:\s*|\s+)(?:{_ARG}\s*(?::\s*)?(?:{_ARG2}\s*(?::\s*)?)?)?"
        rf"(?:{_FILTER}|{_IMAGES}|{_ALL}|{_FINDING})\s*\.?$",
        re.IGNORECASE | re.ASCII)


def _bare_re() -> re.Pattern:
    # An action named alone, as a model writes one that takes a single finding (Gemini 2.5
    # Flash in the 4e trials wrote `caption_uncaptioned`).
    # `(?::\s*)?`, not `:?\s*`: see `_line_re` on two runs of spaces side by side.
    return re.compile(rf"^(?P<action>{_names()})\s*(?::\s*)?\.?$", re.IGNORECASE | re.ASCII)


def _head_re() -> re.Pattern:
    # Linear-time check for whether an unparsed line begins with a known action name.
    return re.compile(rf"^(?P<action>{_names()})\b", re.IGNORECASE | re.ASCII)


_CG_HEAD_RE = re.compile(r"^update[ _-]+content[ _-]+groups\b", re.IGNORECASE | re.ASCII)
_RECAPTION_HEAD_RE = re.compile(r"^recaption\b", re.IGNORECASE | re.ASCII)
_IMG_LIST_HINT_RE = re.compile(r"(?:\bimages?\s*:|\[\[\s*image\s*:)", re.IGNORECASE | re.ASCII)


def _classify_unparsed_line(line: str, head_re: re.Pattern) -> dict:
    """Privacy-safe reason why an unparsed `crucible-actions` line could not be used.
    Never echoes raw line text, arguments, or unknown identifiers."""
    sample = line[:_MAX_CLASSIFY_LINE_LEN]
    if _CG_HEAD_RE.match(sample):
        return {
            "action": "update_content_groups",
            "reason": "update_content_groups uses a crucible-content-groups block",
        }
    if _RECAPTION_HEAD_RE.match(sample):
        return {
            "action": "recaption",
            "reason": "recaption uses a crucible-recaption block",
        }
    if _THRESHOLD_HEAD_RE.match(sample):
        return {
            "action": "set_threshold",
            "reason": "set_threshold needs a threshold name and a positive number, e.g. set_threshold blur_threshold 150",
        }
    m = head_re.match(sample)
    if m is None:
        return {"action": None, "reason": "unknown action"}
    action = re.sub(r"[ _-]+", "_", m.group("action").lower())
    if _IMG_LIST_HINT_RE.search(sample) and len(re.findall(r"\b\d{1,6}\b", sample)) > MAX_SCOPE_IMAGES:
        return {
            "action": action,
            "reason": f"too many images (limit {MAX_SCOPE_IMAGES}; use a filter)",
        }
    return {"action": action, "reason": f"could not read arguments or scope for {action}"}


def parse_with_dropped(text: str) -> tuple[list[ParsedAction], list[dict]]:
    """Every well-formed line of every `crucible-actions` block, in order, once each,
    at most `MAX_ACTIONS`, alongside privacy-safe reasons for lines dropped during parsing
    (Decision 25 Step 3). Whether the action takes the finding is `store`'s check.

    An action named with no finding is read as its one finding when it takes exactly one
    (`caption_uncaptioned` as `uncaptioned`); one that takes several is dropped, since
    which finding is meant would be a guess."""
    line_re, bare_re, head_re = _line_re(), _bare_re(), _head_re()
    out: list[ParsedAction] = []
    dropped: list[dict] = []

    def _note_drop(entry: dict) -> None:
        if len(dropped) < MAX_DROPPED_ACTIONS:
            dropped.append(entry)

    for block in BLOCK_RE.findall(text):
        for raw in block.splitlines():
            line = _LIST_MARKER.sub("", raw).strip()
            if not line:
                continue
            p: ParsedAction | None = None
            if m := _THRESHOLD_RE.match(line):
                setting_key, _val, formatted_val = _parse_threshold_spec(m.group("key"), m.group("val"))
                if setting_key is None:
                    _note_drop({"action": "set_threshold", "reason": formatted_val})
                    continue
                p = ParsedAction("set_threshold", None, "threshold", (), setting_key, formatted_val)
            elif m := line_re.match(line):
                action = re.sub(r"[ _-]+", "_", m.group("action").lower())
                arg, arg2 = m.group("arg"), m.group("arg2")
                if m.group("f1") or m.group("f2"):
                    p = ParsedAction(action, None, "filter", (int(m.group("f1") or m.group("f2")),), arg, arg2)
                elif m.group("imgs"):
                    # The digits after the word or inside each chip; `\d+` cannot backtrack.
                    nums = tuple(dict.fromkeys(int(n) for n in re.findall(r"\d+", m.group("imgs"))))
                    p = ParsedAction(action, None, "images", nums, arg, arg2)
                elif m.group("all"):
                    p = ParsedAction(action, None, "all", (), arg, arg2)
                else:
                    fid = (m.group("a") or m.group("b") or m.group("c")).lower()
                    p = ParsedAction(action, fid, arg=arg, arg2=arg2)
            elif m := bare_re.match(line):
                action = re.sub(r"[ _-]+", "_", m.group("action").lower())
                known = ACTIONS.get(action)
                # A miss must skip the line, never raise: the caller drops the whole
                # reply's actions on an exception.
                if known is None or len(known.findings) != 1:
                    if known is not None:
                        _note_drop({
                            "action": action,
                            "reason": f"{action} needs a scope (a finding, filter, or images)",
                        })
                    else:
                        _note_drop({"action": None, "reason": "unknown action"})
                    continue
                (fid,) = known.findings
                p = ParsedAction(action, fid)
            else:
                _note_drop(_classify_unparsed_line(line, head_re))
                continue
            if p in out:
                continue
            if len(out) >= MAX_ACTIONS:
                _note_drop({"action": p.action, "reason": f"past the limit of {MAX_ACTIONS} actions per reply"})
                continue
            out.append(p)
    return out, dropped


def parse(text: str) -> list[ParsedAction]:
    """Every well-formed line of every `crucible-actions` block, in order, once each,
    at most `MAX_ACTIONS`. Whether the action takes the finding is `store`'s check."""
    return parse_with_dropped(text)[0]


async def _active(db: AsyncSession, dataset_id: str) -> dict[str, Finding]:
    """The dataset's active findings that select images, by id. A dismissed finding is
    left out: the user has said it is fine as it is."""
    report = await health_service.get_health(db, dataset_id, write_back=False)
    return {f.id: f for f in (report.findings if report else []) if f.filter_spec is not None}


async def _scope_from(db: AsyncSession, chat_id: str, dataset_id: str, kind: str, finding_id: str | None,
                      numbers: list[int], arg: str | None, active: dict[str, Finding],
                      arg2: str | None = None) -> Scope | None:
    """Resolve what a line or a row names, against the chat and the dataset as they are now.
    None when it names nothing any more: a finding gone or dismissed, a filter number the
    chat never gave out, or image numbers none of which still resolve. `all` always
    resolves, to the empty filter: a dataset with no images counts 0, as an empty filter
    does."""
    if kind == "finding":
        f = active.get(finding_id or "")
        return Scope("finding", finding_id=finding_id, arg=arg, arg2=arg2, finding=f, chat_id=chat_id) if f is not None else None
    if kind == "all":
        return Scope("all", arg=arg, arg2=arg2, spec={}, chat_id=chat_id)
    if kind == "threshold":
        if not arg or arg2 is None:
            return None
        setting_key, val, formatted_val = _parse_threshold_spec(arg, arg2)
        if setting_key is None or val is None:
            return None
        return Scope(
            "threshold",
            refs={"setting_key": setting_key, "value": val},
            arg=setting_key,
            arg2=formatted_val,
            chat_id=chat_id,
        )
    from backend.services import analyst_refs

    if kind == "filter":
        spec = await analyst_refs.resolve_filter(db, chat_id, numbers[0]) if numbers else None
        if spec is None:
            return None
        if spec.get("image_set") and await analyst_refs.missing_filter_target(db, dataset_id, spec) == "image_set":
            return None
        return Scope("filter", refs={"filter": numbers[0]}, arg=arg, arg2=arg2, spec=spec, chat_id=chat_id)
    if kind == "images":
        found = await analyst_refs.resolve_images(db, chat_id, dataset_id, numbers)
        if not found:
            return None
        # The numbers stored are the ones that resolved here, sorted: a number never given
        # out is not kept to be named on the card, and the order the model wrote is no
        # part of what the images are. One gone later drops out of the ids then.
        return Scope("images", refs={"images": sorted(n for n, _i in found)}, arg=arg, arg2=arg2,
                     image_ids=[i for _n, i in found], chat_id=chat_id)
    return None


async def _resolve(db: AsyncSession, chat: Chat, a: ChatAction) -> Scope | None:
    """The row's scope as it is now, or None (the card is out of date)."""
    kind = a.scope_kind or "finding"
    refs = a.scope_refs or {}
    if kind == "content_groups":
        ops = refs.get("ops")
        return Scope("content_groups", refs=refs, chat_id=chat.id) if ops else None
    if kind == "threshold":
        raw_key = refs.get("setting_key") or a.arg
        raw_val = refs.get("value") if refs.get("value") is not None else a.arg2
        if not isinstance(raw_key, str) or raw_val is None:
            return None
        setting_key, val, formatted_val = _parse_threshold_spec(raw_key, str(raw_val))
        if setting_key is None or val is None:
            return None
        return Scope(
            "threshold",
            refs={"setting_key": setting_key, "value": val},
            arg=setting_key,
            arg2=formatted_val,
            chat_id=chat.id,
        )
    active = await _facade_attr("_active", _active)(db, chat.dataset_id) if kind == "finding" else {}
    numbers = [refs["filter"]] if kind == "filter" else list(refs.get("images") or [])
    s = await _scope_from(db, chat.id, chat.dataset_id, kind, a.finding_id, numbers, a.arg, active, a.arg2)
    if s is not None:
        s.chat_id = chat.id
        payload = {k: refs[k] for k in ("prompt", "style") if k in refs}
        if payload:
            s.refs = {**(s.refs or {}), **payload}
    return s


async def store(db: AsyncSession, msg: ChatMessage, dataset_id: str) -> None:
    """Parse a finished reply's block into its pending actions and record privacy-safe
    reasons for any lines dropped (`msg.dropped_actions`, Decision 25 Step 3). Kept only
    when the prompt offered the action and the action takes that kind of scope, and then:

    - a finding must be one the action takes (any, for one with no `findings` of its
      own, as the label actions), in the reply's own `findings_summary`
      (what its context showed), and still active;
    - a filter or image number must be one this chat gave out, with at least one image
      still in the dataset (an image number gone since drops out of the list);
    - an action that takes an argument needs one its `clean_arg` accepts, and one that
      takes none must have none.

    Does not commit: the caller stores them with the reply."""
    text = msg.content or ""
    offered_now = set(((msg.context_manifest or {}).get("actions_offered")) or [])
    dropped: list[dict] = []

    def _drop(action_name: str | None, reason: str, *, partial: bool = False) -> None:
        if len(dropped) < MAX_DROPPED_ACTIONS:
            entry: dict = {"action": action_name, "reason": reason}
            if partial:
                entry["partial"] = True
            dropped.append(entry)

    has_cg_lines = any(
        _LIST_MARKER.sub("", raw).strip()
        for block in content_group_actions.BLOCK_RE.findall(text)
        for raw in block.splitlines()
    )
    has_recaption_blocks = bool(recaption_actions.BLOCK_RE.search(text))
    if not offered_now or msg.findings_summary is None:
        for block in BLOCK_RE.findall(text):
            for raw in block.splitlines():
                if _LIST_MARKER.sub("", raw).strip():
                    _drop(None, "actions are not available under this chat's privacy settings")
        if has_recaption_blocks:
            _drop(
                "recaption",
                "recaption is not offered under this chat's privacy settings",
            )
        if has_cg_lines:
            _drop(
                "update_content_groups",
                "update_content_groups is not offered under this chat's privacy settings",
            )
        msg.dropped_actions = dropped or None
        return

    parsed, parse_dropped = parse_with_dropped(text)
    for d in parse_dropped:
        _drop(d["action"], d["reason"])
    seen = {s.get("id") for s in msg.findings_summary if isinstance(s, dict)}
    # A repeat after cleaning ("Keep" and "keep", images 4,7 and 7,4) is one card, as a
    # repeated line is in `parse`.
    stored: set[tuple] = set()
    active = await _facade_attr("_active", _active)(db, dataset_id) if any(p.scope_kind == "finding" for p in parsed) else {}
    seq = 0
    for p in parsed:
        action = ACTIONS.get(p.action)
        if action is None:
            _drop(None, "unknown action")
            continue
        if p.action not in offered_now:
            _drop(p.action, f"{p.action} is not offered under this chat's privacy settings")
            continue
        if p.scope_kind not in action.scopes:
            _drop(p.action, f"{p.action} does not accept a {p.scope_kind} scope")
            continue
        # An action with no `findings` of its own (a label action) takes any finding.
        if p.scope_kind == "finding":
            if action.findings and p.finding_id not in action.findings:
                _drop(p.action, f"{p.action} does not apply to that finding")
                continue
            if p.finding_id not in seen:
                _drop(p.action, "finding was not in this reply's report")
                continue
        arg = arg2 = None
        if p.scope_kind == "threshold":
            arg, arg2 = p.arg, p.arg2
        elif action.clean_args is not None:
            if not p.arg:
                _drop(p.action, f"{p.action} requires quoted arguments")
                continue
            cleaned = await action.clean_args(db, p.arg, p.arg2)
            if cleaned is None:
                _drop(p.action, f"invalid arguments for {p.action}")
                continue
            arg, arg2 = cleaned
        elif p.arg2 is not None:
            _drop(p.action, f"{p.action} takes fewer arguments")
            continue
        elif action.clean_arg is not None:
            if not p.arg:
                _drop(p.action, f"{p.action} requires a quoted argument")
                continue
            arg = await action.clean_arg(db, p.arg)
            if arg is None:
                if p.action == "remove_label":
                    reason = "label does not exist"
                elif p.action == "move_to_folder":
                    reason = (
                        f"use move_to_rejects to file images under {REJECTS_FOLDER}/"
                        if _is_rejects_folder_arg(p.arg)
                        else "invalid folder path for move_to_folder"
                    )
                else:
                    reason = f"invalid argument for {p.action}"
                _drop(p.action, reason)
                continue
        elif p.arg:
            _drop(p.action, f"{p.action} does not take a quoted argument")
            continue
        scope = await _scope_from(db, msg.chat_id, dataset_id, p.scope_kind, p.finding_id, list(p.numbers), arg,
                                  active, arg2)
        if scope is None:
            if p.scope_kind == "finding":
                _drop(p.action, "finding is no longer active")
            elif p.scope_kind == "filter":
                _drop(p.action, f"unknown filter number {p.numbers[0]}")
            elif p.scope_kind == "images":
                _drop(p.action, "none of those image numbers are in this dataset")
            else:
                _drop(p.action, "scope could not be resolved")
            continue
        # Label names match whatever their case, so the name does too; caption text and
        # subfolder paths do not (`fold_args`).
        fold = (lambda t: t.casefold()) if action.fold_args else (lambda t: t)
        key = (p.action, scope.kind, scope.finding_id, json.dumps(scope.refs, sort_keys=True),
               fold(arg) if arg is not None else None, fold(arg2) if arg2 is not None else None)
        if key in stored:
            continue
        stored.add(key)
        if p.scope_kind == "images":
            requested = list(dict.fromkeys(p.numbers))
            resolved = set(scope.refs.get("images") or [])
            missing = [n for n in requested if n not in resolved]
            if missing:
                from backend.services import analyst_refs

                issued = await analyst_refs.issued_image_numbers(db, msg.chat_id, missing)
                reason = (
                    "some image numbers were not issued by this chat"
                    if any(n not in issued for n in missing)
                    else "some image numbers are no longer in this dataset"
                )
                _drop(p.action, reason, partial=True)
        n = await action.count(db, dataset_id, scope)
        msg.actions.append(ChatAction(
            seq=seq, action=p.action, scope_kind=p.scope_kind, finding_id=p.finding_id, scope_refs=scope.refs,
            arg=arg, arg2=arg2, count_at_proposal=n,
        ))
        seq += 1

    if has_recaption_blocks:
        if "recaption" not in offered_now:
            _drop("recaption", "recaption is not offered under this chat's privacy settings")
        else:
            recap_items, recap_dropped = recaption_actions.parse_with_dropped(text)
            for reason in recap_dropped:
                _drop("recaption", reason)
            if any(r.scope_kind == "finding" for r in recap_items) and not active:
                active = await _facade_attr("_active", _active)(db, dataset_id)
            recap_action = ACTIONS["recaption"]
            for r in recap_items:
                if r.scope_kind == "finding" and r.finding_id not in seen:
                    _drop("recaption", "finding was not in this reply's report")
                    continue
                scope = await _scope_from(
                    db, msg.chat_id, dataset_id, r.scope_kind, r.finding_id, list(r.numbers), None, active, None
                )
                if scope is None:
                    if r.scope_kind == "finding":
                        _drop("recaption", "finding is no longer active")
                    elif r.scope_kind == "filter":
                        _drop("recaption", f"unknown filter number {r.numbers[0]}")
                    elif r.scope_kind == "images":
                        _drop("recaption", "none of those image numbers are in this dataset")
                    else:
                        _drop("recaption", "scope could not be resolved")
                    continue
                payload: dict = {"prompt": r.prompt}
                if r.style is not None:
                    payload["style"] = r.style
                full_refs = {**(scope.refs or {}), **payload}
                scope.refs = full_refs
                key = ("recaption", scope.kind, scope.finding_id, json.dumps(full_refs, sort_keys=True), None, None)
                if key in stored:
                    continue
                if seq >= MAX_ACTIONS:
                    _drop("recaption", f"past the limit of {MAX_ACTIONS} actions per reply")
                    continue
                stored.add(key)
                if r.scope_kind == "images":
                    requested = list(dict.fromkeys(r.numbers))
                    resolved = set(full_refs.get("images") or [])
                    missing = [n for n in requested if n not in resolved]
                    if missing:
                        from backend.services import analyst_refs

                        issued = await analyst_refs.issued_image_numbers(db, msg.chat_id, missing)
                        reason = (
                            "some image numbers were not issued by this chat"
                            if any(n not in issued for n in missing)
                            else "some image numbers are no longer in this dataset"
                        )
                        _drop("recaption", reason, partial=True)
                n = await recap_action.count(db, dataset_id, scope)
                msg.actions.append(ChatAction(
                    seq=seq,
                    action="recaption",
                    scope_kind=r.scope_kind,
                    finding_id=r.finding_id,
                    scope_refs=full_refs,
                    arg=None,
                    arg2=None,
                    count_at_proposal=n,
                ))
                seq += 1

    if has_cg_lines:
        if "update_content_groups" not in offered_now:
            _drop(
                "update_content_groups",
                "update_content_groups is not offered under this chat's privacy settings",
            )
        else:
            cg_ops, cg_dropped = await content_group_actions.parse_and_prepare_with_dropped(
                db, msg.chat_id, dataset_id, text
            )
            for reason, is_partial in cg_dropped:
                _drop("update_content_groups", reason, partial=is_partial)
            if cg_ops:
                msg.actions.append(ChatAction(
                    seq=seq,
                    action="update_content_groups",
                    scope_kind="content_groups",
                    finding_id=None,
                    scope_refs={"ops": cg_ops},
                    arg=None,
                    arg2=None,
                    count_at_proposal=len(cg_ops),
                ))
    msg.dropped_actions = dropped or None

"""Analyst action registry and system-prompt action section."""
from __future__ import annotations

from backend.services import analyst_caption_edits as caption_edits
from backend.services import analyst_content_groups as content_group_actions
from backend.services import analyst_recaption as recaption_actions
from backend.services import health_service
from backend.services.analyst_actions import (
    caption_actions,
    file_actions,
    label_actions,
    quality_actions,
    threshold_actions,
    upscale_actions,
    vision_actions,
)
from backend.services.analyst_actions.contracts import (
    MAX_ACTIONS,
    MAX_SCOPE_IMAGES,
    Action,
    Scope,
)

ACTIONS: dict[str, Action] = {a.name: a for a in (
    Action(
        name="score",
        findings=frozenset({"unscored_aesthetic", "unscored_technical", "stale_scores"}),
        prompt="measure scores on images (for a finding, the scores it lacks or stale scores; otherwise, "
               "the checks the user picks on the card)",
        title=quality_actions._score_title,
        execute=quality_actions._score_execute,
        pin_finding=False,
        choices=quality_actions._score_choices,
        detail=quality_actions._score_detail,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        queues_job=True,
    ),
    Action(
        name="move_to_rejects",
        findings=frozenset(health_service.FLAG_FINDING_KEYS),
        prompt="file images under rejects/, each keeping its folder there, and flag them so an export and "
               "kept counts leave them out; nothing is deleted",
        title=file_actions._rejects_title,
        execute=file_actions._rejects_execute,
        detail=file_actions._rejects_detail,
        scope_count=file_actions._rejects_count,
        scope_ids=file_actions._rejects_ids,
        scopes=frozenset({"finding", "filter", "images"}),
        preview_filter=file_actions._rejects_preview_filter,
        finding_sample_from_filter=True,
    ),
    Action(
        name="move_to_folder",
        findings=frozenset(),
        prompt="move images to a subfolder in this dataset (creating it if needed; moves them in the gallery "
               "only without renaming files; to reject images, use move_to_rejects). The user can undo it "
               "from the card",
        title=file_actions._folder_title,
        execute=file_actions._folder_execute,
        detail=file_actions._folder_detail,
        scope_count=file_actions._folder_count,
        scope_ids=file_actions._folder_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=file_actions._clean_folder,
        needs=frozenset({"file_names"}),
        inline=True,
        snapshot="never",
        undo=file_actions._folder_undo,
        arg_hint=file_actions._FOLDER_HINT,
        fold_args=False,
        invalidates="subfolders",
    ),
    Action(
        name="delete_duplicate_copies",
        findings=frozenset({"duplicates"}),
        prompt="delete duplicates, keeping one image per group (the user picks the best-scored or the first); "
               "the files are deleted, and the snapshot is the undo",
        title=quality_actions._dup_title,
        execute=quality_actions._dup_execute,
        choices=quality_actions._dup_choices,
        detail=quality_actions._dup_detail,
        refusals=quality_actions._dup_refusals,
        snapshot="always",
    ),
    Action(
        name="caption_uncaptioned",
        findings=frozenset({"uncaptioned"}),
        prompt="caption the images that have no caption, with the user's saved captioning setup and a model "
               "the user picks; captions already written are left alone",
        title=caption_actions._caption_title,
        execute=caption_actions._caption_execute,
        choices=caption_actions._caption_choices,
        detail=caption_actions._caption_detail,
        queues_job=True,
    ),
    Action(
        name="recaption",
        findings=frozenset(),
        prompt="recaption images with a custom multi-line prompt (and optional {previous_caption} to rewrite "
               "existing captions), using a prompt-taking model the user picks; written in its own "
               "crucible-recaption block",
        title=recaption_actions.action_title,
        execute=caption_actions._recaption_execute,
        choices=recaption_actions.choices,
        detail=recaption_actions.detail,
        refusals=recaption_actions.refusals,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        queues_job=True,
        snapshot="setting",
        asks=True,
    ),
    Action(
        name="check_captions",
        findings=frozenset({"captions_unchecked"}),
        prompt="check captions against their images with a vision model the user picks: the captioned images "
               "with no verdict, or whose caption or pixels changed since; current verdicts are left alone",
        title=vision_actions._check_title,
        execute=vision_actions._check_execute,
        pin_finding=False,
        choices=vision_actions._check_choices,
        detail=vision_actions._check_detail,
        refusals=vision_actions._check_refusals,
        scope_count=vision_actions._check_count,
        scope_ids=vision_actions._check_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        queues_job=True,
        preview_filter=vision_actions._check_preview_filter,
        finding_sample_from_filter=True,
    ),
    Action(
        name="upscale",
        findings=frozenset({"low_resolution"}),
        prompt="upscale images with a model from the user's upscale models folder, each result shrunk to the "
               "dataset's target resolution; the user picks the model and whether to replace the images or "
               "add copies",
        title=upscale_actions._upscale_title,
        execute=upscale_actions._upscale_execute,
        choices=upscale_actions._upscale_choices,
        detail=upscale_actions._upscale_detail,
        refusals=upscale_actions._upscale_refusals,
        scope_count=upscale_actions._upscale_count,
        scope_ids=upscale_actions._upscale_ids,
        scopes=frozenset({"finding", "filter", "images"}),
        queues_job=True,
        asks=("mode", "replace"),
    ),
    Action(
        name="look_for",
        findings=frozenset(),
        # "The card asks": Gemma 4 12B asked the user which model to use instead of writing
        # the line, in G2d's trials (2026-12-15).
        prompt="ask a vision model whether each image shows a visual detail you describe in a short phrase, "
               "one the captions may not mention, such as \"a red cape\"; the card asks the user which "
               "vision model, so never ask it yourself. It answers yes or no "
               "for each image, a trial on 25 images first unless the user picks all. Its matches come "
               "back to you as a filter number. It changes no image",
        title=vision_actions._look_for_title,
        execute=vision_actions._look_for_execute,
        choices=vision_actions._look_for_choices,
        detail=vision_actions._look_for_detail,
        refusals=vision_actions._look_for_refusals,
        scopes=frozenset({"filter", "images", "all"}),
        clean_args=vision_actions._clean_look_for,
        queues_job=True,
        snapshot="never",
        arg_hint=vision_actions._LOOK_FOR_HINT,
        changes_images=False,
    ),
    Action(
        name="add_label",
        findings=frozenset(),
        prompt="add a label to images, creating it if no label has that name; labels are shared by all "
               "datasets. The user can undo it from the card",
        title=label_actions._add_label_title,
        execute=label_actions._add_label_execute,
        detail=label_actions._add_label_detail,
        # `all` since E3's trials: asked to remove a label "from every image", Gemma 4 12B
        # wrote `remove_label "draft" all` in four of eight runs, which a label action
        # without it dropped (2026-12-12).
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=label_actions._clean_new_label,
        needs=frozenset({"tags"}),
        inline=True,
        snapshot="never",
        undo=label_actions._label_undo,
        arg_hint=label_actions._LABEL_HINT,
        invalidates="labels",
    ),
    Action(
        name="remove_label",
        findings=frozenset(),
        prompt="remove an existing label from images that have it. The user can undo it from the card",
        title=label_actions._remove_label_title,
        execute=label_actions._remove_label_execute,
        detail=label_actions._remove_label_detail,
        scope_count=label_actions._remove_label_count,
        scope_ids=label_actions._remove_label_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=label_actions._clean_existing_label,
        needs=frozenset({"tags"}),
        inline=True,
        snapshot="never",
        undo=label_actions._label_undo,
        arg_hint=label_actions._LABEL_HINT,
        invalidates="labels",
    ),
    # Caption edits (batch E, decision 21's batch E amendment): run at Confirm with no job
    # and no snapshot, undone by caption hash (`analyst_caption_edits`).
    Action(
        name="replace_text",
        findings=frozenset(),
        prompt="replace a word or phrase in captions with another, whole words only and case-sensitive, "
               "or delete it. The user can undo it from the card",
        title=caption_edits.replace_title,
        execute=caption_edits.replace_execute,
        detail=caption_edits.replace_detail,
        scope_count=caption_edits.replace_count,
        scope_ids=caption_edits.replace_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_args=caption_edits.clean_replace,
        needs=frozenset({"captions"}),
        inline=True,
        snapshot="never",
        undo=caption_edits.caption_undo,
        arg_hint='Syntax: replace_text "old words" "new words" {scope} ("" deletes).',
        fold_args=False,
        invalidates="captions",
    ),
    Action(
        name="add_trigger_word",
        findings=frozenset(),
        prompt="put a trigger word first in captions, moving it to the front where a tag-style caption has it "
               "further back; uncaptioned images are skipped. The user can undo it from the card",
        title=caption_edits.add_title,
        execute=caption_edits.add_execute,
        detail=caption_edits.add_detail,
        scope_count=caption_edits.add_count,
        scope_ids=caption_edits.add_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=caption_edits.clean_word,
        needs=frozenset({"captions"}),
        inline=True,
        snapshot="never",
        undo=caption_edits.caption_undo,
        arg_hint='Syntax: add_trigger_word "zxc" all.',
        fold_args=False,
        invalidates="captions",
    ),
    Action(
        name="remove_trigger_word",
        findings=frozenset(),
        prompt="remove a trigger word from captions wherever it stands. The user can undo it from the card",
        title=caption_edits.remove_title,
        execute=caption_edits.remove_execute,
        detail=caption_edits.remove_detail,
        scope_count=caption_edits.remove_count,
        scope_ids=caption_edits.remove_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=caption_edits.clean_word,
        needs=frozenset({"captions"}),
        inline=True,
        snapshot="never",
        undo=caption_edits.caption_undo,
        arg_hint='Syntax: remove_trigger_word "zxc" all.',
        fold_args=False,
        invalidates="captions",
    ),
    Action(
        name="merge_tags",
        findings=frozenset(),
        # "May be new": Gemma 4 12B refused twice in E3's eight `edit-merge` runs because
        # the tag to keep was not in any caption yet (2026-12-12).
        prompt="merge one tag into another in tag-style captions: each caption with the first tag gets the "
               "second instead, never twice, and the second may be a tag no caption has yet; prose "
               "captions are left alone. The user can undo it from the card",
        title=caption_edits.merge_title,
        execute=caption_edits.merge_execute,
        detail=caption_edits.merge_detail,
        scope_count=caption_edits.merge_count,
        scope_ids=caption_edits.merge_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_args=caption_edits.clean_merge,
        needs=frozenset({"tags"}),
        inline=True,
        snapshot="never",
        undo=caption_edits.caption_undo,
        arg_hint='Syntax: merge_tags "blond hair" "blonde hair" {scope} (old tag first, kept tag second).',
        fold_args=False,
        invalidates="captions",
    ),
    # Quality flag threshold (Decision 25 Step 16): inline global setting update with
    # before/after count preview on the current dataset and one-click Undo.
    Action(
        name="set_threshold",
        findings=frozenset(),
        prompt="change a global quality flag threshold shared by every dataset (previews how many images it "
               "would flag here; existing flags stay unchanged until re-flagged or re-scored). The user can "
               "undo it from the card",
        title=threshold_actions._threshold_title,
        execute=threshold_actions._threshold_execute,
        detail=threshold_actions._threshold_detail,
        scope_count=threshold_actions._threshold_count,
        scope_ids=threshold_actions._threshold_ids,
        refusals=threshold_actions._threshold_refusals,
        scopes=frozenset({"threshold"}),
        needs=frozenset({"numbers"}),
        inline=True,
        snapshot="never",
        undo=threshold_actions._threshold_undo,
        fold_args=False,
        invalidates="thresholds",
        changes_images=False,
    ),
    # Custom content groups (Decision 24 Stage 4): dedicated `crucible-content-groups`
    # patch block, inline at Confirm, no snapshot, one-click Undo.
    Action(
        name="update_content_groups",
        findings=frozenset(),
        prompt="create, edit, pause, enable, remove, or regroup custom CLIP content groups; "
               "written in its own crucible-content-groups block",
        title=content_group_actions.action_title,
        execute=content_group_actions.execute,
        choices=content_group_actions.choices,
        detail=content_group_actions.detail,
        refusals=content_group_actions.refusals,
        scope_count=content_group_actions.scope_count,
        scope_ids=content_group_actions.scope_ids,
        scopes=frozenset({"content_groups"}),
        needs=frozenset({"numbers", "identity"}),
        inline=True,
        snapshot="never",
        undo=content_group_actions.undo,
        invalidates="content_groups",
        changes_images=False,
    ),
)}


def action_title(name: str, finding_id: str | None, n: int, scope: Scope | None = None) -> str:
    """An action's card heading; an action no longer in the registry reads as its name."""
    action = ACTIONS.get(name)
    if action is None:
        return name
    return action.title_for(scope or Scope("finding", finding_id=finding_id), n)


def offered(privacy: dict[str, bool] | None = None) -> list[str]:
    """The actions a system prompt offers, by name: those whose `needs` the chat's
    privacy allows (a label name is a tag, so the label actions need Tags)."""
    return [n for n, a in ACTIONS.items() if privacy is None or all(privacy.get(c) for c in a.needs)]


def prompt_section(
    names: list[str] | None = None,
    tools: bool = True,
    *,
    privacy: dict[str, bool] | None = None,
    has_training_runs: bool = False,
) -> str:
    """The system prompt's action section, from the registry and only for the actions
    offered: added only when the `numbers` category is on, since without it the model
    saw no findings to act on.

    `tools` is whether the reply is offered tools. Without them nothing gives out a filter
    or image number, so the section offers findings alone: Qwen 4, told of numbers it had
    no way to get, sent the user to the gallery for one (D4's live check, 2026-12-11)."""
    all_actions = [ACTIONS[n] for n in (names if names is not None else list(ACTIONS)) if n in ACTIONS]
    all_names = [a.name for a in all_actions]
    has_content_groups = any(a.name == "update_content_groups" for a in all_actions)
    has_recaption = any(a.name == "recaption" for a in all_actions)
    actions = [a for a in all_actions if "content_groups" not in a.scopes and a.name != "recaption"]
    if not actions:
        if tools:
            from backend.services import analyst_guides

            return analyst_guides.guide_index_prompt(
                action_names=all_names, privacy=privacy, has_training_runs=has_training_runs,
            )
        extra = []
        if has_recaption:
            extra.append(recaption_actions.prompt_section(tools=tools))
        if has_content_groups:
            extra.append(content_group_actions.prompt_section(tools=tools))
        return "\n\n".join(extra)
    first = actions[0]
    if first.findings:
        example = f"{first.name} {sorted(first.findings)[0]}"
    elif first.name == "set_threshold":
        example = "set_threshold blur_threshold 150"
    else:
        # An action of any finding (today only the label ones, never first in practice):
        # its quoted name, and a scope the prompt offers.
        name = ' "needs review"' if first.clean_arg is not None else ""
        example = f"{first.name}{name} {'filter:1' if tools else 'uncaptioned'}"
    scope_doc = (
        "Scopes: a finding id (prefer the finding id whenever the user asks about a finding — write it even "
        "when an action takes only one, and even if a tool gave a filter number), "
        "a filter number from this chat (`filter:3`), "
        f"image numbers from this chat (`images:4,7,12`, max {MAX_SCOPE_IMAGES}), "
        "or `all` (every image) where listed."
        if tools
        else "Scopes: a finding id (write it even when an action takes only one), or `all` (every image) where listed."
    )
    lines = [
        "You can also suggest an action that Crucible runs on a finding's images"
        + (", or on a numbered filter or images from this chat" if tools else "")
        + ". End your reply with one block like this, one action per line:",
        "",
        "```crucible-actions",
        example,
        "```",
        "",
        scope_doc,
        "",
        "Actions:",
    ]
    for a in actions:
        if a.name == "set_threshold":
            lines.append(
                f"- {a.name}: {a.prompt}. Syntax: set_threshold <name> <number> (no scope — applies globally), "
                "e.g. set_threshold blur_threshold 150 (names: blur_threshold, noise_threshold, "
                "uniformity_threshold, watermark_threshold, nsfw_threshold)."
            )
            continue
        takes = []
        if a.findings:
            takes.append("findings " + ", ".join(sorted(a.findings)))
        elif "finding" in a.scopes:
            takes.append("any finding id")
        if tools and "filter" in a.scopes:
            takes.append("filter:N")
        if tools and "images" in a.scopes:
            takes.append("images:N,M")
        if "all" in a.scopes:
            takes.append("all")
        if "finding" in a.scopes:
            scope = "<finding_id or filter:N>" if tools else "uncaptioned"
        else:
            scope = "filter:N" if tools else "all"
        arg = " " + a.arg_hint.format(scope=scope, action=a.name) if a.arg_hint else ""
        lines.append(f"- {a.name}: {a.prompt}. Scopes: {' | '.join(takes)}.{arg}")
    lines += [""]
    if tools and any("finding" in a.scopes and a.scoped for a in actions):
        # Qwen 4 Q8, after batch E added four more actions whose hints name `filter:3`,
        # counted a finding's images with a tool and acted on the filter instead, in all
        # four `label-finding` runs (E3's trials, 2026-12-12); in D4's it named the finding.
        lines.append("When the user names or asks about a finding, write its finding id directly as the "
                     "action's scope — do not substitute filter:N even if a tool numbered the same images.")
    if tools and any(a.invalidates == "labels" for a in actions):
        # `breakdown` by label counts a label's images but numbers no filter, and Qwen 4
        # stopped there in half its `label-remove` trials (D4, 2026-12-11).
        lines.append("To act on the images that carry a label, count_images with a labels filter gives "
                     "you a filter number for them.")
    lines += [
        # Qwen 4 wrote an action as a tool call in its own syntax, in a reply's text, in a
        # third of its `label-finding` trials (D4, 2026-12-11); nothing reads that.
        "An action is not a tool: never call one. Write it only in the crucible-actions block, "
        f"at most {MAX_ACTIONS} per reply. Nothing runs until the user confirms it. Suggest an "
        "action only when the user wants that done.",
    ]
    out = "\n".join(lines)
    if tools:
        from backend.services import analyst_guides

        if guide_idx := analyst_guides.guide_index_prompt(
            action_names=all_names, privacy=privacy, has_training_runs=has_training_runs,
        ):
            out += "\n\n" + guide_idx
    else:
        if has_recaption:
            out += "\n\n" + recaption_actions.prompt_section(tools=tools)
        if has_content_groups:
            out += "\n\n" + content_group_actions.prompt_section(tools=tools)
    return out

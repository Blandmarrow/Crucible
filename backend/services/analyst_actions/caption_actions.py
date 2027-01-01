"""Captioning analyst actions: `caption_uncaptioned` and `recaption`."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.schemas.chat import ChoiceOptionOut, ChoiceOut
from backend.schemas.health import Finding
from backend.services import analyst_recaption as recaption_actions
from backend.services.analyst_actions.contracts import Outcome, Scope, _plural

# --- caption_uncaptioned ---------------------------------------------------------------
# The user's rulings 10 to 13 of 2026-12-06: the job runs the Captioning page's saved
# setup (`caption_setup`), with ruling 10's overrides; the model is a card choice from the
# server's list, started on the saved model; and a remote or billed provider gets a
# warning on the card and nothing more.

_PROMPT_SHOWN = 80
_CLEANUPS = (
    ("strip_refusals", "strip refusals"), ("strip_thinking", "strip thinking"),
    ("strip_underscores", "replace underscores"), ("strip_hedges", "strip hedges"),
    ("dedupe_tags", "remove duplicate tags"),
)


def _caption_title(finding_id: str, n: int) -> str:
    return f"Caption {_plural(n, 'image')} with no caption"


def _option_note(model: str, setup) -> str:
    from backend.services.caption_setup import prompt_needs_previous, prompt_styles, style_for, takes_prompt

    effective_prompt = "" if prompt_needs_previous(setup.custom_prompt) else setup.custom_prompt
    if model.startswith("wd14:"):
        note = f"Writes tags at threshold {setup.wd14_threshold:g}."
    else:
        style, changed = style_for(model, setup)
        note = f"Style: {style}" + (f", since it has no {setup.style} style." if changed else ".")
        if (model.startswith(("ollama:", "openai_compat:")) and not effective_prompt
                and style not in prompt_styles(model)):
            note += f" It has no {style} prompt, so it is asked with the detailed one."
    if effective_prompt and not takes_prompt(model):
        note += " It takes no prompt, so your saved prompt is not used."
    return note


def _option_warning(o) -> str | None:
    from backend.services.caption_setup import provider_warning

    return provider_warning(o.is_remote, o.is_billed, o.host)


async def _caption_choices(db: AsyncSession, dataset_id: str, f: Finding) -> list[ChoiceOut]:
    from backend.services.caption_setup import model_options, read_setup, saved_value

    setup = await read_setup(db)
    options = await model_options(db, setup)
    default = saved_value(setup, options)
    note = None
    if setup.model and default is None:
        note = f"Your saved model ({setup.model}) is not available now, so pick one."
    return [ChoiceOut(
        key="model", label="Captioning model",
        options=[ChoiceOptionOut(value=o.value, label=o.label, note=_option_note(o.value, setup),
                                 warning=_option_warning(o)) for o in options],
        default=default, note=note,
    )]


async def _caption_detail(db: AsyncSession, dataset_id: str, f: Finding) -> dict:
    from backend.services.caption_setup import model_options, prompt_needs_previous, providers_key, read_setup

    setup = await read_setup(db)
    # The providers' warnings are pinned with the setup (ruling 13): see `providers_key`.
    pkey = providers_key(await model_options(db, setup))
    dropped_prev_prompt = prompt_needs_previous(setup.custom_prompt)
    if setup.saved:
        parts = []
        if setup.custom_prompt and not dropped_prev_prompt:
            prompt = " ".join(setup.custom_prompt.split())
            shown = prompt if len(prompt) <= _PROMPT_SHOWN else prompt[:_PROMPT_SHOWN - 1] + "…"
            parts.append(f"your prompt “{shown}”")
        cleanups = [label for key, label in _CLEANUPS if getattr(setup, key)]
        if cleanups:
            parts.append("clean-up: " + ", ".join(cleanups))
        if setup.target_width and setup.target_height:
            parts.append(f"images sized to {setup.target_width}×{setup.target_height} first")
        notes = ["Captions them with your saved setup from the Captioning page"
                 + (f": {'; '.join(parts)}." if parts else ".")]
        if dropped_prev_prompt:
            notes.append(
                "Your saved prompt uses {previous_caption}, which needs an existing caption, "
                "so the model's style prompt runs instead."
            )
        if setup.extra_steps:
            notes.append(f"Your saved setup has {_plural(setup.extra_steps, 'more step')}; only step 1 runs here.")
    else:
        notes = ["Nothing is saved on the Captioning page, so the caption job's defaults apply."]
    if setup.ignored:
        notes.append(f"Part of your saved setup could not be read ({', '.join(setup.ignored)}), "
                     "so the defaults stand in for it.")
    return {"setup": setup.pinned(), "providers_key": pkey, "notes": notes}


async def _caption_execute(
    db: AsyncSession, dataset_id: str, f: Finding, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue the caption job the Captioning page queues, on exactly `ids`, with the saved
    setup the card showed and the model it picked. As with `score`, the action is done
    once the job is queued, and the card follows the job.

    Never an empty id list: `start_caption_job` widens one to the whole dataset."""
    from backend.routers.captioning import CaptionJobRequest, start_caption_job
    from backend.services.caption_setup import model_options, read_setup, request_fields

    if not ids:
        return Outcome("stale", error="No images were left to caption by the time the action ran.")
    if await _caption_detail(db, dataset_id, f) != confirmed:
        return Outcome("failed", error="Your Captioning page setup or a provider's settings changed after you "
                                       "confirmed, so this is no longer what the card showed. Nothing was "
                                       "captioned; ask again.")
    setup = await read_setup(db)
    options = {o.value: o for o in await model_options(db, setup)}
    model = choice.get("model")
    if model not in options:
        return Outcome("failed", error="The model you picked is no longer offered (Ollama stopped, or the provider "
                                       "changed). Nothing was captioned; ask again.")
    body = CaptionJobRequest(dataset_id=dataset_id, image_ids=ids, **request_fields(setup, model))
    res = await start_caption_job(db, body, label_prefix="Analyst: ",
                                  extra_config={"analyst_action_id": action_id})
    if res.get("job_id") is None:
        return Outcome("stale", error="None of the images was still without a caption by the time the action ran.")
    return Outcome("done", result={"images": len(ids), "model": options[model].label,
                                   "caption_job_id": res["job_id"]})


# --- recaption (Decision 25 Step 12) ----------------------------------------------------
# Dedicated `crucible-recaption` block with multi-line prompts (including
# `{previous_caption}` rewrites), prompt-taking model picker with remote/billed warnings,
# unconditional snapshot asking when the setting is off, and a 5-image trial first when
# over 5 images match. Keeps `start_caption_job` inside this package so
# `analyst_recaption.py` stays off `backend.routers` (`test_router_import_guard.py`).


async def _recaption_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue a caption job overwriting `ids` (or the first 5 when running a trial) with
    the custom prompt from `s.refs["prompt"]`.

    Never pass an empty id list to `start_caption_job`, which widens it to the whole
    dataset."""
    from backend.routers.captioning import CaptionJobRequest, start_caption_job
    from backend.services.caption_setup import providers_key, read_setup

    if not ids:
        return Outcome("stale", error="No images were left to recaption by the time the action ran.")
    setup = await read_setup(db)
    options_list = await recaption_actions.prompt_model_options(db, setup)
    options = {o.value: o for o in options_list}
    prompt = recaption_actions.prompt_of(s)
    exp_style = recaption_actions.explicit_style_of(s)
    if (
        setup.pinned() != confirmed.get("setup")
        or providers_key(options_list) != confirmed.get("providers_key")
        or prompt != confirmed.get("prompt")
        or (exp_style or "detailed") != confirmed.get("style")
    ):
        return Outcome("failed", error="Your Captioning page setup or a provider's settings changed after you "
                                       "confirmed, so this is no longer what the card showed. Nothing was "
                                       "captioned; ask again.")
    model = choice.get("model")
    if not model or model not in options:
        return Outcome("failed", error="The model you picked is no longer offered (Ollama stopped, or the provider "
                                       "changed). Nothing was captioned; ask again.")
    is_trial = len(ids) > recaption_actions.RECAPTION_TRIAL_SIZE and choice.get("run_mode", "trial") == "trial"
    run_ids = list(ids[:recaption_actions.RECAPTION_TRIAL_SIZE]) if is_trial else list(ids)
    if not run_ids:
        return Outcome("stale", error="No images were left to recaption by the time the action ran.")
    job_label = (
        f"Recaption trial ({_plural(len(run_ids))} of {len(ids)})"
        if is_trial else f"Recaption ({_plural(len(run_ids))})"
    )
    fields = recaption_actions.build_request_fields(setup, model, prompt, exp_style)
    trial_started_at = utcnow().isoformat() if is_trial else None
    body = CaptionJobRequest(dataset_id=dataset_id, image_ids=run_ids, label=job_label, **fields)
    res = await start_caption_job(db, body, label_prefix="Analyst: ",
                                  extra_config={"analyst_action_id": action_id})
    if res.get("job_id") is None:
        return Outcome("stale", error="None of the images was left to recaption by the time the action ran.")
    out_result: dict = {
        "images": len(run_ids),
        "total_scope": len(ids),
        "remaining_count": (len(ids) - len(run_ids)) if is_trial else 0,
        "model": options[model].label,
        "model_value": model,
        "caption_job_id": res["job_id"],
        "trial": is_trial,
        "trial_ids": list(run_ids) if is_trial else [],
    }
    if is_trial:
        out_result["trial_started_at"] = trial_started_at
        out_result["trial_settings"] = recaption_actions.trial_settings_from_fields(fields)
    return Outcome("done", result=out_result)

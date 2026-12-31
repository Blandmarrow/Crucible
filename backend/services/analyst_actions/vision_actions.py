"""Vision-LLM inspection analyst actions: `check_captions` and `look_for`."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Image
from backend.schemas.chat import ChoiceOptionOut, ChoiceOut
from backend.services.analyst_actions.contracts import (
    Outcome,
    Scope,
    _facade_attr,
    _filter_count,
    _filter_ids,
    _plural,
    _scope_note,
    _spec,
)
from backend.utils import chunked

# --- check_captions --------------------------------------------------------------------
# Phase 5b-4 (docs/dev/analyst/caption-check-job.md, caption-check-panel.md): the caption check the Captioning page's
# panel runs, on the finding's images. The model is a card choice from the providers that
# may receive images and the models that passed their logprobs probe; the user's ruling 15
# of 2026-12-08 starts the card on the configuration most of the dataset's current
# verdicts came from, so the new verdicts compare with them, else on the measured one.


@dataclass(frozen=True)
class _CheckOption:
    value: str
    label: str
    provider_id: str
    model: str
    config: str  # the `caption_match_model` its verdicts will carry
    measured: bool
    warning: str | None
    local: bool  # neither remote nor billed: preferred when two options are otherwise alike
    pin: tuple
    provider_pin: tuple
    thinking: str | None = None
    needs_probe: bool = False

    @property
    def same(self) -> str:
        return _model_and_side(self.config)


def _pin_hash(pin: tuple) -> str:
    return hashlib.sha256(repr(pin).encode()).hexdigest()[:16]


def _option_pins(options: list[_CheckOption]) -> dict[str, dict]:
    return {
        o.value: {
            "provider_pin": _pin_hash(o.provider_pin),
            "was_verified": not o.needs_probe,
            "thinking": o.thinking,
        }
        for o in options
    }


# `config_label`'s thinking part. A model probed with thinking off can still think on some
# images, and the job then labels that verdict thinking on (caption-check-job.md § The job):
# one option makes both labels, so ruling 15's match reads a verdict by model and side.
_THINKING_PART = re.compile(r" · thinking (?:on|off)(?= · |$)")


def _model_and_side(config: str) -> str:
    return _THINKING_PART.sub("", config)


def _check_title(s: Scope, n: int) -> str:
    return f"Check {_plural(n, 'caption')} against {'its image' if n == 1 else 'their images'}"


async def _check_scope_data(db: AsyncSession, dataset_id: str, s: Scope) -> tuple[list[str], int, int]:
    """Eligible image ids (captioned with no verdict or a stale verdict, matching
    `start_caption_check(..., recheck_all=False)`) plus `(skipped_uncaptioned,
    skipped_current)` counts for non-finding scopes. Cached on `s.cache`."""
    cached = s.cache.get("check")
    if cached is not None:
        return cached
    raw_ids = await _filter_ids(db, dataset_id, s)
    if s.kind == "finding" or not raw_ids:
        res = (raw_ids, 0, 0)
    else:
        from backend.utils import caption_match_clause

        eligible: set[str] = set()
        uncaptioned = 0
        # PK-only lookups (`raw_ids` are already limited to `dataset_id`); see `_rejects_scope_data`.
        for chunk in chunked(raw_ids, 900):
            eligible.update((await db.execute(
                select(Image.id).where(
                    Image.id.in_(chunk),
                    caption_match_clause("needs_check"),
                )
            )).scalars().all())
            uncaptioned += int(await db.scalar(
                select(func.count(Image.id)).where(
                    Image.id.in_(chunk), Image.caption_text == "",
                )
            ) or 0)
        kept = [i for i in raw_ids if i in eligible]
        current = max(len(raw_ids) - len(kept) - uncaptioned, 0)
        res = (kept, uncaptioned, current)
    s.cache["check"] = res
    return res


async def _check_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return (await _check_scope_data(db, dataset_id, s))[0]


async def _check_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _check_ids(db, dataset_id, s))


def _check_preview_filter(s: Scope) -> dict:
    spec = _spec(s)
    if s.kind in ("filter", "all") and "caption_match" not in spec:
        return {**spec, "caption_match": "needs_check"}
    return spec


async def _check_options(db: AsyncSession, *, include_all: bool = False) -> tuple[list[_CheckOption], int]:
    """The card's options: verified models (both logprobs and vision passed) first, then
    unchecked models on Send-images providers that have no stored fail or resolution cap
    (auto-probed at job Step 0); plus how many providers were left out for Send images off.
    When `include_all=True` (used at execute time), returns both verified and unchecked
    candidates so a picked unchecked model stays offered even if another model became
    verified while the action was queued."""
    from backend.services.caption_check import check_options, config_label

    out = await check_options(db)
    verified: list[_CheckOption] = []
    auto_candidates: list[_CheckOption] = []
    for p in out.providers:
        lp_by_model = {m.model: m for m in p.models}
        seen: set[str] = set()
        candidates: list[str] = []
        for m in p.models:
            if m.model not in seen:
                seen.add(m.model)
                candidates.append(m.model)
        for m_name in p.vision_probe:
            if m_name not in seen:
                seen.add(m_name)
                candidates.append(m_name)
        if p.default_model and p.default_model not in seen:
            seen.add(p.default_model)
            candidates.append(p.default_model)
        for m_name in candidates:
            lp = lp_by_model.get(m_name)
            v_entry = p.vision_probe.get(m_name)
            lp_state: bool | None = lp.ok if lp is not None else None
            if lp is not None:
                v_state = lp.vision_ok
            elif v_entry is not None:
                v_capped = (
                    v_entry.ok
                    and v_entry.capped_by_probe
                    and v_entry.failed_px == max(128, min(4096, p.max_image_px))
                )
                v_state = False if v_capped else v_entry.ok
            else:
                v_state = None
            # Hard blockers are never offered (failed logprobs, failed/capped vision).
            if lp_state is False or v_state is False:
                continue
            is_verified = lp_state is True and v_state is True
            thinking = lp.thinking if lp is not None else None
            provider_pin = (p.id, p.host, p.is_remote, p.is_billed, p.side, m_name)
            opt = _CheckOption(
                value=f"{p.id}:{m_name}",
                label=f"{p.name} · {m_name}",
                provider_id=p.id,
                model=m_name,
                config=config_label(m_name, thinking == "on", p.side),
                measured=bool(lp.measured) if lp is not None and is_verified else False,
                warning=p.warning,
                local=not (p.is_remote or p.is_billed),
                pin=(*provider_pin, thinking, lp_state, v_state),
                provider_pin=provider_pin,
                thinking=thinking,
                needs_probe=not is_verified,
            )
            if is_verified:
                verified.append(opt)
            else:
                auto_candidates.append(opt)
    if include_all:
        return (verified + auto_candidates), out.images_off
    # Offer verified models when any exist (preserving ruling 15's verdict matching);
    # otherwise offer unchecked non-failed models so fresh providers work on first use.
    return (verified if verified else auto_candidates), out.images_off


async def _validate_confirmed_pick(
    db: AsyncSession, choice: dict, confirmed: dict, *, verb: str,
) -> tuple[_CheckOption | None, str | None]:
    """Verify the picked model is still offered under the confirmed provider settings.
    Already-verified picks also require probe state and thinking mode to stay unchanged;
    unchecked picks may stay unchecked or finish passing before execution."""
    picked_val = choice.get("model") or ""
    options = {o.value: o for o in (await _check_options(db, include_all=True))[0]}
    picked = options.get(picked_val)
    if picked is None:
        return None, f"The model you picked is no longer offered. Nothing was {verb}; ask again."
    pinned = (confirmed.get("option_pins") or {}).get(picked_val)
    drift_err = (
        "A provider's settings or a model's logprobs or vision check changed after you "
        f"confirmed, so this is no longer what the card showed. Nothing was {verb}; ask again."
    )
    if pinned is None or _pin_hash(picked.provider_pin) != pinned.get("provider_pin"):
        return None, drift_err
    if pinned.get("was_verified") and (picked.needs_probe or picked.thinking != pinned.get("thinking")):
        return None, drift_err
    return picked, None


async def _verdict_split(db: AsyncSession, dataset_id: str) -> dict[str, int]:
    """How many of the dataset's current verdicts each model and image side made, largest
    first, thinking on or off counted together (`_model_and_side`). Current as the filter
    reads it: a caption, and a hash that still matches."""
    rows = (await db.execute(
        select(Image.caption_match_model, func.count(Image.id))
        .where(Image.dataset_id == dataset_id, Image.caption_text != "",
               Image.caption_match_verdict.is_not(None),
               Image.caption_match_hash.is_not_distinct_from(Image.caption_hash))
        .group_by(Image.caption_match_model)
    )).all()
    split: dict[str, int] = {}
    for m, n in rows:
        key = _model_and_side(m) if m else "unknown"
        split[key] = split.get(key, 0) + int(n)
    return dict(sorted(split.items(), key=lambda kv: (-kv[1], kv[0])))


async def _check_choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
    options, _ = await _check_options(db)
    if not options:
        return []  # nothing to pick: `_check_refusals` says why, and confirm answers with it
    split = await _verdict_split(db, dataset_id)
    # Where two providers offer one model, the card starts on one that keeps the images on
    # this machine and costs nothing, never on a paid one because its name sorts first.
    preferred = sorted(options, key=lambda o: (o.needs_probe, not o.local))
    top = next(iter(split), None)
    default = next((o.value for o in preferred if o.same == top), None) if top else None
    if default is None:
        default = next((o.value for o in preferred if o.measured), None)
    note = None
    if top and not any(o.same == top for o in options):
        note = f"Most current verdicts came from {top}, which is not offered now."
    elif len(split) > 1:
        note = "Current verdicts: " + ", ".join(f"{n} from {m}" for m, n in split.items()) + "."

    def option_note(o: _CheckOption) -> str:
        text = f"Writes verdicts as {o.config}."
        if o.needs_probe:
            text += " Checks vision and logprobs automatically on start."
        elif o.measured:
            text += " Measured: recommended."
        if split.get(o.same):
            text += f" Made {_plural(split[o.same], 'current verdict')}."
        return text

    return [ChoiceOut(
        key="model", label="Checking model",
        options=[ChoiceOptionOut(value=o.value, label=o.label, note=option_note(o), warning=o.warning)
                 for o in options],
        default=default, note=note,
    )]


async def _check_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    """Pins every option's provider and probe state, as `_caption_detail` pins
    `providers_key`: a switch turned off, a probe cleared or re-run, a new URL, billing or
    image side changes it, so confirm refuses and the job checks nothing."""
    options, _ = await _check_options(db)
    key = hashlib.sha256(repr(sorted(o.pin for o in options)).encode()).hexdigest()[:16]
    notes = await _scope_note(db, dataset_id, s)
    if s.kind != "finding":
        _ids, uncaptioned, current = await _check_scope_data(db, dataset_id, s)
        skipped_parts = []
        if uncaptioned:
            skipped_parts.append(_plural(uncaptioned, "uncaptioned image"))
        if current:
            skipped_parts.append(f"{_plural(current)} with a current verdict")
        if skipped_parts:
            verb = "is" if (uncaptioned + current) == 1 else "are"
            notes.append(f"{' and '.join(skipped_parts).capitalize()} {verb} left out.")
    notes += [
        "Checks each captioned image with no verdict, or whose caption or pixels changed since its "
        "verdict; current verdicts are kept.",
        "Each image is sent to the provider with its caption.",
    ]
    return {"options_key": key, "option_pins": _option_pins(options), "notes": notes}


async def _no_check_option_refusal(db: AsyncSession, lead: str) -> list[str]:
    """Why a caption check or a look-for has no model to run on: either no provider has
    Send images on, or every available model failed/capped its logprobs or vision check."""
    from backend.services.caption_check import check_options

    options, images_off = await _check_options(db)
    if options:
        return []
    out = await check_options(db)
    if not out.providers:
        why = (f" ({_plural(images_off, 'provider')} {'has' if images_off == 1 else 'have'} "
               "Send images off.)" if images_off else "")
        return [f"{lead}: turn on Send images for one in Settings → LLM Providers." + why]
    names = ", ".join(p.name for p in out.providers)
    return [
        f"{lead}: no eligible model is configured on {names} (every checked model failed or "
        "no default model is set). Configure or re-check a model in Settings → LLM Providers."
    ]


async def _check_refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return await _no_check_option_refusal(db, "No provider can check captions yet")


async def _check_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue the check the Captioning page's panel queues, on exactly `ids`, with the
    model the card picked. Done once the job is queued; the card follows the job."""
    from backend.schemas.caption_check import CaptionCheckRequest
    from backend.services.caption_check import start_caption_check

    if not ids:
        return Outcome("stale", error="No captions were left to check by the time the action ran.")
    # The picked model's pin only: a scoped action's confirmed detail also carries its
    # `scope_key`, which `_attempt` has already checked.
    picked, err = await _validate_confirmed_pick(db, choice, confirmed, verb="checked")
    if err is not None or picked is None:
        return Outcome("failed", error=err)
    body = CaptionCheckRequest(dataset_id=dataset_id, provider_id=picked.provider_id, model=picked.model,
                               image_ids=ids)
    res = await start_caption_check(db, body, label_prefix="Analyst: ",
                                    extra_config={"analyst_action_id": action_id})
    if res.get("job_id") is None:
        return Outcome("stale", error="None of the captions still needed checking by the time the action ran.")
    return Outcome("done", result={"images": len(ids), "model": picked.label, "check_job_id": res["job_id"]})


# --- look_for ----------------------------------------------------------------------------
# Batch G, rulings 13 to 19 (decision 21's batch G amendment): a vision model asked "does
# this image show <phrase>?" about each image, a trial first. The run is
# `services/look_for_service.py`'s, as the gallery's dialog starts it; this action only
# starts it on the images the card showed. It changes no image, so it takes no snapshot,
# and it takes a filter, images or `all` (ruling 17): it has no finding to stand on.

# The second argument names a look-alike to leave out: Qwen 4 wrote "no watermark" there
# after an example ("red flags") that read as anything negative (G2d's trials, 2026-12-15).
_LOOK_FOR_HINT = ('Write what to look for in quotes, a short phrase of a few words, and, when the user names '
                  'something that looks alike but should not count, that in quotes after it, before the scope, '
                  'as look_for "a red cape" "a red scarf" {scope}.')


async def _clean_look_for(db: AsyncSession, phrase: str, exclude: str | None) -> tuple[str, str | None] | None:
    """The phrase and "not this", cleaned as the dialog's request cleans them; None drops
    the line (a blank phrase, or a double quote, which the parser cannot let through anyway)."""
    from backend.schemas.look_for import clean_phrase

    try:
        cleaned = clean_phrase(phrase, field="phrase")
        not_this = clean_phrase(exclude, field='"not this"') if exclude is not None else None
    except ValueError:
        return None
    if not cleaned:
        return None
    return cleaned, (not_this or None)


def _look_for_title(s: Scope, n: int) -> str:
    return f'Look for "{s.arg or "…"}" in {_plural(n)}'


async def _look_for_choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
    from backend.schemas.look_for import TRIAL_SIZE

    options, _ = await _check_options(db)
    if not options:
        return []  # `_look_for_refusals` says why
    preferred = sorted(options, key=lambda o: (o.needs_probe, not o.local))
    default = next((o.value for o in preferred if o.measured), None)
    if default is None and len(options) == 1:
        default = options[0].value
    out = [ChoiceOut(
        key="model", label="Vision model", default=default,
        options=[ChoiceOptionOut(
            value=o.value,
            label=o.label,
            note=(
                f"Answers as {o.config}."
                + (" Checks vision and logprobs automatically on start." if o.needs_probe else "")
                + (" Measured: recommended." if o.measured else "")
            ),
            warning=o.warning,
        ) for o in options],
    )]
    n = await _facade_attr("_filter_count", _filter_count)(db, dataset_id, s)
    if n > TRIAL_SIZE:
        out.append(ChoiceOut(key="trial", label="First", default="trial", options=[
            ChoiceOptionOut(value="trial", label=f"Try on {TRIAL_SIZE}",
                            note=f"Asks {TRIAL_SIZE} images first, the likeliest where CLIP can order them; "
                                 "Run the rest on this card asks the others."),
            ChoiceOptionOut(value="all", label=f"All {n} at once", note=f"Asks every one of the {n} images now."),
        ]))
    return out


async def _look_for_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    """Pins every option's provider and probe state, as `_check_detail` does, and says what
    is asked in Crucible's words."""
    from backend.ml.yes_no_logprobs import look_for_question

    options, _ = await _check_options(db)
    key = hashlib.sha256(repr(sorted(o.pin for o in options)).encode()).hexdigest()[:16]
    return {"options_key": key, "option_pins": _option_pins(options), "notes": [
        f"Asks each image: {look_for_question(s.arg or '', s.arg2)}",
        "Each image is sent to the provider. No image is changed: the answers are kept with the run, and a "
        "label is added only if you ask for one.",
    ]}


async def _look_for_refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return await _no_check_option_refusal(db, "No provider can look at images yet")


async def _look_for_execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                            action_id: int, confirmed: dict) -> Outcome:
    """Start the run the gallery's dialog starts, on exactly `ids`, with the model and the
    trial the card picked. Done once its job is queued; the card follows the run."""
    from backend.schemas.look_for import TRIAL_SIZE, LookForRequest
    from backend.services.look_for_service import start_run

    if not ids:
        return Outcome("stale", error="No images were left to look at by the time the action ran.")
    # The picked model's pin only: a scoped action's confirmed detail also carries its
    # `scope_key`, which confirm has already checked.
    picked, err = await _validate_confirmed_pick(db, choice, confirmed, verb="asked")
    if err is not None or picked is None:
        return Outcome("failed", error=err)
    words = "every image in the dataset" if s.kind == "all" else f"{_plural(len(ids))} the analyst chose"
    body = LookForRequest(
        dataset_id=dataset_id, image_ids=ids, description=words, phrase=s.arg or "", exclude=s.arg2,
        provider_id=picked.provider_id, model=picked.model,
        trial_size=0 if choice.get("trial") == "all" else TRIAL_SIZE,
    )
    res = await start_run(db, body, chat_action_id=action_id, extra_config={"analyst_action_id": action_id})
    if res.get("run_id") is None:
        return Outcome("stale", error="There were no images to look at by the time the action ran.")
    return Outcome("done", result={"images": len(ids), "model": picked.label, "phrase": s.arg,
                                   "look_for_run_id": res["run_id"], "look_for_job_id": res["job_id"]})

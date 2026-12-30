"""Upscale analyst action: `upscale`."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Image
from backend.schemas.chat import ChoiceOptionOut, ChoiceOut
from backend.services import health_service
from backend.services.analyst_actions.contracts import (
    Outcome,
    Scope,
    _filter_ids,
    _plural,
)
from backend.utils import chunked

# --- upscale (batch D3) ------------------------------------------------------------------
# Ruling 7 of 2026-12-10 and the batch D amendment, rulings 6 and 7: the Upscale page's
# own job (`upscale_job.start_upscale_job`), on `low_resolution`, a filter or images; the
# model a card choice from the models folder; Replace pre-selected, Copy offered; each
# result shrunk to the dataset's target short side; and, with the setting off, the card
# asks whether to snapshot before it overwrites the originals.


def _upscale_models() -> list[dict]:
    from backend.config import settings
    from backend.ml.upscaler import scan_upscale_models

    return scan_upscale_models(settings.upscale_models_dir)


async def _upscale_target(db: AsyncSession, dataset_id: str) -> tuple[int, bool]:
    """The dataset's target short side, and whether it is the dataset's own (not the
    health report's default)."""
    from backend.models import Dataset

    ds = await db.get(Dataset, dataset_id)
    own = ds.target_resolution if ds is not None else None
    return (own or health_service.DEFAULT_TARGET_SHORT_SIDE), own is not None


def _upscale_title(s: Scope, n: int) -> str:
    return f"Upscale {_plural(n)}" + (" below the target resolution" if s.kind == "finding" else "")


async def _short_sides(db: AsyncSession, ids: list[str]) -> list[int]:
    out: list[int] = []
    for chunk in chunked(ids, 900):
        rows = (await db.execute(select(Image.width, Image.height).where(Image.id.in_(chunk)))).all()
        out.extend(min(w, h) for w, h in rows if w and h)
    return out


async def _upscale_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    """The scope's images whose short side is below the target, in the scope's order. A
    finding's are all below it already; a filter or image scope can hold images past it,
    and upscaling one only to shrink it back would be a lossy round trip (the Opus review
    of PR #240)."""
    ids = await _filter_ids(db, dataset_id, s)
    target, _own = await _upscale_target(db, dataset_id)
    below: set[str] = set()
    for chunk in chunked(ids, 900):
        below.update((await db.execute(select(Image.id).where(
            Image.id.in_(chunk), func.min(Image.width, Image.height) < target))).scalars().all())
    return [i for i in ids if i in below]


async def _upscale_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _upscale_ids(db, dataset_id, s))


async def _upscale_choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
    models = _upscale_models()
    if not models:
        return []
    target, _own = await _upscale_target(db, dataset_id)
    sides = await _short_sides(db, await _upscale_ids(db, dataset_id, s))
    options = []
    for m in models:
        scale = m.get("scale")
        if scale:
            below = sum(1 for side in sides if side * scale < target)
            note = (f"{scale}x: {_plural(below)} would still be below {target} px." if below
                    else f"{scale}x: every image reaches {target} px.")
        else:
            note = "Its name does not say its scale, so how far it reaches is not known."
        options.append(ChoiceOptionOut(value=m["path"], label=m["name"], note=note))
    model = ChoiceOut(key="model", label="Upscale model", options=options,
                      default=options[0].value if len(options) == 1 else None)
    mode = ChoiceOut(key="mode", label="Write", default="replace", options=[
        ChoiceOptionOut(value="replace", label="Replace the images",
                        note="Each image is overwritten with its upscaled version."),
        ChoiceOptionOut(value="copy", label="Add upscaled copies",
                        note="A copy goes beside each image; the originals stay, and so does the finding."),
    ])
    return [model, mode]


async def _upscale_refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    from backend.config import settings

    if not _upscale_models():
        return [f"No upscale model is installed. Put a .pth or .safetensors model in {settings.upscale_models_dir}, "
                "then ask again."]
    return []


async def _upscale_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    target, own = await _upscale_target(db, dataset_id)
    whose = "the dataset's target" if own else "the default target, since the dataset sets none"
    notes = [f"Each result is shrunk so its short side is {target} px, {whose}, never enlarged past "
             "what the model made."]
    if s.kind != "finding":
        notes.insert(0, f"The images: {s.words()}, those with a short side under {target} px; any "
                        "already at the target are left out.")
    return {"target_short_side": target, "verb": "upscale", "notes": notes}


async def _upscale_execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                           action_id: int, confirmed: dict) -> Outcome:
    from backend.schemas.upscale import UpscaleRunRequest
    from backend.services import upscale_job

    picked = next((m for m in _upscale_models() if m["path"] == choice.get("model")), None)
    if picked is None:
        return Outcome("failed", error="The model you picked is no longer in the models folder. Nothing was "
                                       "upscaled; ask again.")
    target = int(confirmed.get("target_short_side") or (await _upscale_target(db, dataset_id))[0])
    replace = choice.get("mode") == "replace"
    # The request the Upscale page would send, tagged as this action's work (`_in_flight`).
    # `batch_upscale` has no retry handler, so the Logs page offers no Retry for it.
    body = UpscaleRunRequest(dataset_id=dataset_id, image_ids=ids, model_path=picked["path"], replace=replace,
                             target_short_side=target)
    job = await upscale_job.start_upscale_job(
        db, dataset_id=dataset_id, image_ids=ids, model_path=picked["path"], replace=replace,
        config={**body.model_dump(), "analyst_action_id": action_id}, target_short_side=target,
        label=f"Analyst: Upscale {_plural(len(ids))}",
    )
    return Outcome("done", result={"images": len(ids), "model": picked["name"],
                                   "mode": "replace" if replace else "copy", "upscale_job_id": job.id})

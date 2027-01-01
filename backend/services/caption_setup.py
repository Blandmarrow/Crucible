"""The Captioning page's saved setup, read on the server (M12 4d).

The page remembers its form in `ThresholdSettings.captioning_workflow`, a blob only the
page used to read: it builds a caption request from it in `CaptioningPage.tsx`
(`buildStep1` and the run mutation). The analyst's `caption_uncaptioned` action captions
with that same setup (the user's ruling 10 of 2026-12-06,
decision 21's amendment of 2026-12-05), so this module is the server's reader of it,
and of the two rules the page applies around it: which style a model takes, and which
models a choice may offer (ruling 11).

Five things here are hand-mirrors of the frontend, each checked by
`backend/tests/test_caption_setup.py`: `SETUP_DEFAULTS` (`CAPTIONING_WORKFLOW_DEFAULTS`
in `constants/captioningWorkflow.ts`), `STYLE_LABELS` with `style_family`
(`constants/captionStyles.ts`), and `takes_prompt` with the provider-model join in
`parse_setup` (`takesPrompt` and `resolveModelId` in `constants/captionModels.ts`).
Change one side and the test names the other.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.threshold_settings import ThresholdSettings
from backend.services.caption_hygiene import PREVIOUS_CAPTION

logger = logging.getLogger(__name__)

# `CAPTIONING_WORKFLOW_DEFAULTS`, the keys a caption request is built from. The page
# fills a missing key from these, and so does `read_setup`.
SETUP_DEFAULTS: dict = {
    "selectedModel": "",
    "providerModelInput": "",
    "style": "detailed",
    "customPrompt": "",
    "wd14Threshold": 0.35,
    "targetWidth": None,
    "targetHeight": None,
    "delimiterParts": [",", " "],
    "stripRefusals": True,
    "stripThinking": False,
    "stripUnderscores": False,
    "stripHedges": False,
    "dedupeTags": False,
    "saveBackup": False,
    "temperature": None,
    "disableThinking": False,
}

# `STYLE_LABELS`: the styles a model family offers, the first being the one the page
# falls back to when a model does not offer the style it had.
STYLE_LABELS: dict[str, tuple[str, ...]] = {
    "florence2": ("short", "detailed", "tags"),
    "florence2_promptgen": ("short", "detailed", "promptgen"),
    "paligemma2": ("short", "detailed", "tags", "booru"),
    "ollama": ("detailed", "short", "tags", "booru"),
    "openai_compat": ("detailed", "short", "tags", "booru"),
    "joycaption": (
        "descriptive", "casual", "straightforward", "sd_prompt", "midjourney",
        "danbooru", "e621", "rule34", "booru_like", "art_critic", "product", "social_media",
    ),
}


def style_family(model: str) -> str | None:
    """`modelType`: which `STYLE_LABELS` list a model offers, or None for one with none."""
    if model.startswith("ollama:"):
        return "ollama"
    if model.startswith("openai_compat:"):
        return "openai_compat"
    if model == "paligemma2":
        return "paligemma2"
    if model == "florence2_promptgen":
        return "florence2_promptgen"
    if model.startswith("florence2"):
        return "florence2"
    if model.startswith("joycaption"):
        return "joycaption"
    return None


def takes_prompt(model: str) -> bool:
    """`takesPrompt`: the models a custom prompt reaches (`_resolve_prompt`)."""
    return model.startswith(("joycaption_", "ollama:", "openai_compat:"))


def prompt_needs_previous(prompt: str) -> bool:
    """True when `prompt` embeds `{previous_caption}`, which cannot run on uncaptioned images."""
    return PREVIOUS_CAPTION in prompt


def prompt_styles(model: str) -> frozenset[str]:
    """The styles an Ollama or OpenAI-compatible model has a prompt for. Another style
    still goes out as is (it decides the tag handling after the reply, `_TAG_STYLES`),
    but its prompt is the detailed one unless a custom prompt replaces it."""
    if model.startswith("ollama:"):
        from backend.ml.ollama_captioner import STYLE_PROMPTS
    else:
        from backend.ml.openai_compat_captioner import STYLE_PROMPTS
    return frozenset(STYLE_PROMPTS)


@dataclass(frozen=True)
class Setup:
    """The saved setup, each value checked against its default's type. `saved` is
    False when nothing is saved, and then every value is the default."""
    saved: bool
    model: str  # the page's saved model, resolved as `resolveModelId` does
    style: str
    custom_prompt: str
    wd14_threshold: float
    target_width: int | None
    target_height: int | None
    delimiter: str
    strip_refusals: bool
    strip_thinking: bool
    strip_underscores: bool
    strip_hedges: bool
    dedupe_tags: bool
    save_backup: bool
    temperature: float | None = None
    disable_thinking: bool = False
    extra_steps: int = 0
    ignored: list[str] = field(default_factory=list)  # keys whose saved value was the wrong type

    def pinned(self) -> dict:
        """What the card showed, for its `detail`: the job refuses to run another setup."""
        return {
            "saved": self.saved, "style": self.style, "custom_prompt": self.custom_prompt,
            "wd14_threshold": self.wd14_threshold, "target_width": self.target_width,
            "target_height": self.target_height, "strip_refusals": self.strip_refusals,
            "strip_thinking": self.strip_thinking, "strip_underscores": self.strip_underscores,
            "strip_hedges": self.strip_hedges, "dedupe_tags": self.dedupe_tags,
            "save_backup": self.save_backup, "temperature": self.temperature,
            "disable_thinking": self.disable_thinking, "extra_steps": self.extra_steps,
        }


def _typed(raw: dict, key: str, ignored: list[str]):
    """The saved value when it has its default's type, else the default. A blob the
    page wrote is well formed, but it is a JSON column anyone with the API can write."""
    default = SETUP_DEFAULTS[key]
    if key not in raw:
        return default
    v = raw[key]
    if key in ("targetWidth", "targetHeight"):
        ok = v is None or (isinstance(v, int) and not isinstance(v, bool) and v > 0)
    elif key == "wd14Threshold":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1
    elif key == "temperature":
        ok = v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 2)
    elif key == "delimiterParts":
        ok = isinstance(v, list) and all(isinstance(p, str) for p in v)
    else:
        ok = isinstance(v, type(default))
    if not ok:
        ignored.append(key)
        return default
    return v


def parse_setup(raw) -> Setup:
    """A `Setup` from the stored blob (None or not a dict: nothing saved)."""
    saved = isinstance(raw, dict)
    raw = raw if saved else {}
    ignored: list[str] = []
    g = lambda k: _typed(raw, k, ignored)  # noqa: E731
    model, provider_model = g("selectedModel"), g("providerModelInput")
    if model.startswith("openai_compat:") and provider_model:
        model = f"{model}:{provider_model}"
    steps = raw.get("additionalSteps")
    raw_temp = g("temperature")
    return Setup(
        saved=saved, model=model, style=g("style"), custom_prompt=g("customPrompt"),
        wd14_threshold=float(g("wd14Threshold")),
        target_width=g("targetWidth"), target_height=g("targetHeight"),
        delimiter="".join(g("delimiterParts")),
        strip_refusals=g("stripRefusals"), strip_thinking=g("stripThinking"),
        strip_underscores=g("stripUnderscores"), strip_hedges=g("stripHedges"),
        dedupe_tags=g("dedupeTags"), save_backup=g("saveBackup"),
        temperature=float(raw_temp) if raw_temp is not None else None,
        disable_thinking=g("disableThinking"),
        extra_steps=len(steps) if isinstance(steps, list) else 0,
        ignored=ignored,
    )


async def read_setup(db: AsyncSession) -> Setup:
    raw = await db.scalar(select(ThresholdSettings.captioning_workflow).where(ThresholdSettings.id == 1))
    return parse_setup(raw)


def style_for(model: str, setup: Setup) -> tuple[str, bool]:
    """The style a caption request for `model` carries, and whether it differs from
    the saved one. WD14 is always `tags`, as the page sends it. Models with a style
    list (Florence-2, PaliGemma-2, JoyCaption, Ollama, and OpenAI-compatible
    providers) keep the saved style when the list has it, else fall back to the
    list's default."""
    if model.startswith("wd14:"):
        return "tags", setup.style != "tags"
    family = style_family(model)
    if family in STYLE_LABELS:
        styles = STYLE_LABELS[family]
        style = setup.style if setup.style in styles else styles[0]
    else:
        style = setup.style
    return style, style != setup.style


def request_fields(setup: Setup, model: str) -> dict:
    """The caption request's fields for `model`, as `CaptioningPage`'s single-step run
    builds them from the form, with ruling 10's overrides: no overwrite, no rename, and
    `delimiter_mode` `overwrite`, since the images have no caption to add to. The scope
    is the caller's, and the saved setup's extra steps do not run."""
    style, _ = style_for(model, setup)
    # `caption_uncaptioned` targets images with no caption, so a saved prompt containing
    # `{previous_caption}` (e.g. Verify & Prune) would send an empty draft; fall back to
    # the model's style prompt instead.
    custom_prompt = "" if prompt_needs_previous(setup.custom_prompt) else setup.custom_prompt
    fields = {
        "model": model, "style": style, "custom_prompt": custom_prompt,
        "overwrite": False, "rename_on_caption": False, "delimiter_mode": "overwrite",
        "delimiter": setup.delimiter, "strip_refusals": setup.strip_refusals,
        "strip_thinking": setup.strip_thinking, "strip_underscores": setup.strip_underscores,
        "strip_hedges": setup.strip_hedges, "dedupe_tags": setup.dedupe_tags,
        "save_backup": setup.save_backup,
    }
    if setup.target_width and setup.target_height:
        fields["target_width"], fields["target_height"] = setup.target_width, setup.target_height
    if model.startswith("wd14:"):
        fields["wd14_threshold"] = setup.wd14_threshold
    if model.startswith("openai_compat:"):
        fields["temperature"] = setup.temperature
        fields["disable_thinking"] = setup.disable_thinking
    return fields


# --- The models a card may offer (ruling 11) ---------------------------------------


@dataclass(frozen=True)
class ModelOption:
    value: str
    label: str
    is_remote: bool = False
    is_billed: bool = False
    host: str = ""


def provider_warning(is_remote: bool, is_billed: bool, host: str) -> str | None:
    """What sending images to this provider means, for anything that offers it: the
    analyst's caption card and the Captioning page's caption check say it in one wording."""
    if is_remote and is_billed:
        return f"Sends the images to {host}, off this machine, and each image is a paid call."
    if is_remote:
        return f"Sends the images to {host}, off this machine."
    if is_billed:
        return "Each image is a paid call to this provider."
    return None


def provider_value(provider_id: str, model: str) -> str:
    return f"openai_compat:{provider_id}:{model}"


async def model_options(
    db: AsyncSession,
    setup: Setup | None = None,
    *,
    extra_provider_model: str | None = None,
) -> list[ModelOption]:
    """Every captioning model on offer now, in the Captioning page's order: the local
    captioners, the WD14 taggers, the models Ollama reports at this moment (none when it
    is down), and each OpenAI-compatible provider at its default model. A provider with
    no default model is left off, since a card has no free-text model name.

    One addition to ruling 11: when the saved setup names a provider with a model other
    than its default, that pairing is offered too. It is the server's value, read from
    what the user saved, not the model's, and ruling 12 starts the card on it.
    `extra_provider_model` lets a recaption continuation keep the provider+model pairing
    its trial used even if the user later changed `selectedModel` on the Captioning page,
    while still reading the provider's live host/remote/billing flags."""
    from backend.routers.captioning import list_models

    data = await list_models(db)
    out: list[ModelOption] = []
    for m in data["local_models"]:
        out.append(ModelOption(m["id"], m["name"]))
    for m in data["wd14_models"]:
        out.append(ModelOption(m["id"], m["name"]))
    for m in data["ollama_models"]:
        out.append(ModelOption(m["id"], f"Ollama: {m['name']}"))
    saved_provider = _saved_provider(setup)
    extra_provider = _provider_model_parts(extra_provider_model)
    for p in data["openai_compat_models"]:
        if not p.get("sends_images", True):
            continue
        host = urlparse(p["base_url"]).hostname or p["base_url"]
        kw = {"is_remote": bool(p["is_remote"]), "is_billed": bool(p["is_billed"]), "host": host}
        seen_models: set[str] = set()
        if p["default_model"]:
            out.append(ModelOption(provider_value(p["id"], p["default_model"]),
                                   f"{p['name']}: {p['default_model']}", **kw))
            seen_models.add(p["default_model"])
        if saved_provider and saved_provider[0] == p["id"] and saved_provider[1] not in seen_models:
            out.append(ModelOption(provider_value(p["id"], saved_provider[1]),
                                   f"{p['name']}: {saved_provider[1]} (your saved model)", **kw))
            seen_models.add(saved_provider[1])
        if extra_provider and extra_provider[0] == p["id"] and extra_provider[1] not in seen_models:
            out.append(ModelOption(provider_value(p["id"], extra_provider[1]),
                                   f"{p['name']}: {extra_provider[1]}", **kw))
            seen_models.add(extra_provider[1])
    return out


def providers_key(options: list[ModelOption]) -> str:
    """A fingerprint of every provider option and what its warning rests on (its host,
    whether it is remote, whether it bills), for an action's pinned `detail`. A provider
    edited between the card and the job (moved to a remote host, marked billed) would
    otherwise keep its value and send the images somewhere the card never warned
    about (ruling 13). Ollama's models are left out: its listing comes and goes with the
    server, and a flap should not void a card."""
    rows = sorted((o.value, o.host, o.is_remote, o.is_billed) for o in options if o.value.startswith("openai_compat:"))
    return hashlib.sha256(repr(rows).encode()).hexdigest()[:16]


def _provider_model_parts(model: str | None) -> tuple[str, str] | None:
    """Split `openai_compat:{provider_id}:{model}` into `(provider_id, model)`."""
    if not model or not model.startswith("openai_compat:"):
        return None
    parts = model.split(":", 2)
    if len(parts) < 3 or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


def _saved_provider(setup: Setup | None) -> tuple[str, str] | None:
    """The saved setup's provider and model, when it names a model of its own."""
    return _provider_model_parts(setup.model) if setup is not None else None


def saved_value(setup: Setup, options: list[ModelOption]) -> str | None:
    """The option the card starts on (ruling 12): the saved model when it is offered.
    A provider saved with no model of its own runs its default, so it starts there."""
    values = {o.value for o in options}
    if setup.model in values:
        return setup.model
    if setup.model.startswith("openai_compat:") and setup.model.count(":") == 1:
        pid = setup.model.split(":", 1)[1]
        return next((o.value for o in options if o.value.startswith(f"openai_compat:{pid}:")), None)
    return None

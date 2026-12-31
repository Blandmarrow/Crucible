from typing import Literal

from pydantic import BaseModel, Field, field_validator

from backend.schemas import UtcDatetime, mask_secret
from backend.schemas.chat import PRIVACY_CATEGORIES, check_privacy, lay_override

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}

# The most caption requests a job keeps in flight to one server (M10 T2), for a
# provider's `max_concurrent` and the app-wide Ollama setting alike. Local servers
# rarely run more parallel slots than this, a hosted free tier rate-limits long
# before it, and it bounds what a crash can leave out of the paid-call count
# (decision 16).
MAX_CONCURRENT_REQUESTS = 16

# The smallest typed context size accepted. Below it the system prompt alone would not
# fit, so a smaller number is a typo, not a model. 0 means "detect" (stored as NULL).
MIN_CONTEXT_TOKENS = 512


def _check_context_tokens(v: int | None) -> int | None:
    if v is not None and 0 < v < MIN_CONTEXT_TOKENS:
        raise ValueError(
            f"A context size must be at least {MIN_CONTEXT_TOKENS} tokens, or 0 to detect it")
    return v


def _is_remote(base_url: str) -> bool:
    try:
        from urllib.parse import urlparse
        host = urlparse(base_url).hostname or ""
        return host.lower() not in _LOCAL_HOSTS
    except Exception:
        return True


def provider_is_billed(row: object) -> bool:
    """Whether calls to this provider count as paid: the explicit `billed` setting,
    else (NULL) whether its URL is remote. Automated runs cap paid calls only."""
    billed = getattr(row, "billed", None)
    return billed if billed is not None else _is_remote(row.base_url)


def default_privacy(billed: bool) -> dict[str, bool]:
    """The analyst's defaults when nothing is stored: a billed provider gets numbers
    only, a free one every category, Images included (batch F). Whether an image can
    actually go is `analyst_images.image_gate`'s question, not this one's."""
    return {c: not billed or c == "numbers" for c in PRIVACY_CATEGORIES}


def provider_privacy(row: object) -> dict[str, bool]:
    """What the analyst may send this provider: its stored override over the defaults
    `provider_is_billed` picks. Flipping `billed` changes the defaults with no migration.
    `analyst_context.effective_privacy` lays a chat's own override on top of this."""
    out = default_privacy(provider_is_billed(row))
    lay_override(out, getattr(row, "analyst_privacy", None))
    return out


def tools_verdict(row: object, model: str | None) -> bool | None:
    """Whether `model` on this provider passed the tool-call probe: True, False, or None
    when it was never checked (or its stored entry is not a verdict). See
    services/tool_probe.py."""
    if not model:
        return None
    entry = _probe_dict(row).get(model)
    if not isinstance(entry, dict) or not isinstance(entry.get("ok"), bool):
        return None
    return entry["ok"]


def tools_ok(row: object, model: str | None) -> bool:
    """Whether the analyst may offer `model` on this provider tools: only when that model
    passed the tool-call probe. Never probed, or failed, means the chat runs without
    tools, as in phase 2. See services/tool_probe.py."""
    return tools_verdict(row, model) is True


def _probe_dict(row: object) -> dict:
    """The stored verdicts, or {} when the column holds anything but a dict."""
    stored = getattr(row, "tools_probe", None)
    return stored if isinstance(stored, dict) else {}


def _probe_entries(row: object) -> dict[str, "ToolProbeEntry"]:
    """The stored verdicts that validate. A malformed one (a hand edit, or an older
    shape) is skipped, never a 500 on every provider listing."""
    out = {}
    for model, entry in _probe_dict(row).items():
        try:
            out[model] = ToolProbeEntry.model_validate(entry)
        except Exception:  # noqa: BLE001 — skip what does not validate
            continue
    return out


def provider_sends_images(row: object) -> bool:
    """Whether the analyst's caption check may send this provider images: the explicit
    `send_images`, else (NULL) on for a local server and off for a remote one."""
    sends = getattr(row, "send_images", None)
    return sends if sends is not None else not _is_remote(row.base_url)


def _vision_dict(row: object) -> dict:
    stored = getattr(row, "vision_probe", None)
    return stored if isinstance(stored, dict) else {}


def vision_entries(row: object) -> dict[str, "VisionProbeEntry"]:
    """The stored vision verdicts that validate; a malformed one is skipped."""
    out = {}
    for model, entry in _vision_dict(row).items():
        try:
            out[model] = VisionProbeEntry.model_validate(entry)
        except Exception:  # noqa: BLE001 — skip what does not validate
            continue
    return out


def vision_verdict(row: object, model: str | None) -> bool | None:
    """Whether `model` on this provider passed the vision check: True, False, or None
    when it was never checked (or its stored entry is not a verdict). See
    services/vision_probe.py."""
    if not model:
        return None
    entry = _vision_dict(row).get(model)
    if not isinstance(entry, dict) or not isinstance(entry.get("ok"), bool):
        return None
    return entry["ok"]


def _current_probe_px(row: object) -> int:
    """The probe size Check vision draws for `row.max_image_px` (clamped 128..4096)."""
    raw = getattr(row, "max_image_px", None)
    try:
        px = int(raw) if raw is not None else 1024
    except (TypeError, ValueError):
        px = 1024
    if px <= 0:
        px = 1024
    return max(128, min(4096, px))


def vision_probe_capped_px(row: object, model: str | None) -> tuple[int, int] | None:
    """Return `(failed_px, probe_px)` when `model` only passed Check vision via the
    256 px fallback AND `failed_px` still matches the provider's current probe size.
    Otherwise return None."""
    if not model:
        return None
    entry = _vision_dict(row).get(model)
    if not isinstance(entry, dict) or entry.get("ok") is not True:
        return None
    if entry.get("capped_by_probe") is not True:
        return None
    failed_px = entry.get("failed_px")
    if isinstance(failed_px, bool) or not isinstance(failed_px, int) or failed_px <= 0:
        return None
    if failed_px != _current_probe_px(row):
        return None
    probe_px = entry.get("probe_px")
    if isinstance(probe_px, bool) or not isinstance(probe_px, int) or probe_px <= 0:
        probe_px = 256
    return failed_px, probe_px


def vision_is_stale_px(row: object, model: str | None) -> bool:
    """Whether a passing vision verdict needs re-measuring because the provider's
    `max_image_px` changed since it was probed (or was lowered after a 256 px cap).
    Returns False for unchecked, failed, currently-capped, or unmeasured legacy entries."""
    if not model:
        return False
    entry = _vision_dict(row).get(model)
    if not isinstance(entry, dict) or entry.get("ok") is not True:
        return False
    current_px = _current_probe_px(row)
    if entry.get("capped_by_probe") is True:
        failed_px = entry.get("failed_px")
        return (
            not isinstance(failed_px, bool)
            and isinstance(failed_px, int)
            and failed_px > 0
            and failed_px != current_px
        )
    measured_px = entry.get("max_image_px")
    if isinstance(measured_px, bool) or not isinstance(measured_px, int) or measured_px <= 0:
        return False
    return measured_px != current_px


def vision_capped_error(model: str, failed_px: int, probe_px: int = 256) -> str:
    return (
        f"{model} only passed Check vision at {probe_px} px (failed at {failed_px:,} px). "
        "Lower Max image size in Settings → LLM Providers and check again."
    )


class ToolProbeEntry(BaseModel):
    ok: bool
    checked_at: str
    detail: str


VISION_REGIMES = ("low_ceiling", "flat_cost", "area_scaled", "single_point", "unmeasured")
RECOMMENDED_BATCH_MODES = ("1x1", "multi_part", "contact_sheet")


class VisionProbeEntry(ToolProbeEntry):
    # Measured input tokens per image at `max_image_px` during Check vision;
    # None when the probe failed, the server omitted usage, or an older stored
    # entry predates measurement.
    image_tokens: int | None = None
    max_image_px: int | None = None
    # Two-point probe (M13 Phase 3): tokens at 512 px and the classified encoder
    # regime + recommended batching mode (`1x1` | `multi_part` | `contact_sheet`).
    image_tokens_512: int | None = None
    vision_regime: str | None = None
    recommended_batch_mode: str | None = None
    # Set when `max_image_px` (> 256) failed and the 256 px fallback passed (N14).
    probe_px: int | None = None
    capped_by_probe: bool = False
    failed_px: int | None = None

    @field_validator("image_tokens", "max_image_px", "image_tokens_512", "probe_px", "failed_px", mode="before")
    @classmethod
    def _strict_optional_int(cls, v):
        if isinstance(v, bool) or not isinstance(v, int):
            return None
        return v

    @field_validator("capped_by_probe", mode="before")
    @classmethod
    def _strict_bool(cls, v):
        return v if isinstance(v, bool) else False

    @field_validator("vision_regime", mode="before")
    @classmethod
    def _valid_regime(cls, v):
        if isinstance(v, str) and v in VISION_REGIMES:
            return v
        return None

    @field_validator("recommended_batch_mode", mode="before")
    @classmethod
    def _valid_recommended_batch_mode(cls, v):
        if isinstance(v, str) and v in RECOMMENDED_BATCH_MODES:
            return v
        return None


class LogprobsProbeEntry(ToolProbeEntry):
    # Whether the verdict needed the model to think first; None when it gave no verdict
    # on that (a failure before an answer).
    thinking: Literal["off", "on"] | None = None


def _logprobs_dict(row: object) -> dict:
    stored = getattr(row, "logprobs_probe", None)
    return stored if isinstance(stored, dict) else {}


def logprobs_entries(row: object) -> dict[str, LogprobsProbeEntry]:
    """The stored logprobs verdicts that validate; a malformed one is skipped."""
    out = {}
    for model, entry in _logprobs_dict(row).items():
        try:
            out[model] = LogprobsProbeEntry.model_validate(entry)
        except Exception:  # noqa: BLE001 — skip what does not validate
            continue
    return out


def logprobs_verdict(row: object, model: str | None) -> bool | None:
    """Whether `model` on this provider passed the logprobs probe: True, False, or None
    when it was never checked (or its stored entry is not a verdict). See
    services/logprobs_probe.py."""
    if not model:
        return None
    entry = _logprobs_dict(row).get(model)
    if not isinstance(entry, dict) or not isinstance(entry.get("ok"), bool):
        return None
    return entry["ok"]


def logprobs_ok(row: object, model: str | None) -> bool:
    """Whether `model` on this provider passed the logprobs probe. See
    services/logprobs_probe.py."""
    return logprobs_verdict(row, model) is True


class ToolProbeRequest(BaseModel):
    # None probes the provider's default model.
    model: str | None = Field(default=None, max_length=255)

    @field_validator("model")
    @classmethod
    def _strip_model(cls, v: str | None) -> str | None:
        return v.strip() if v is not None else None


class ToolProbeOut(ToolProbeEntry):
    model: str


class LogprobsProbeOut(LogprobsProbeEntry):
    model: str


class VisionProbeOut(VisionProbeEntry):
    model: str


class ContextWindowOut(BaseModel):
    """`services/context_window.detect`'s answer for one model. `tokens` is None unless
    the source is `typed` or `server`."""
    model: str
    tokens: int | None
    source: Literal["typed", "server", "not_loaded", "unknown"]
    detail: str


class OpenAIProviderCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    base_url: str = Field(..., min_length=1, max_length=1024)
    api_key: str = Field(default="", max_length=4096)
    default_model: str = Field(default="", max_length=255)
    # No resolution ceiling — a provider that accepts 4K frames should get them.
    # The bound left is the SQLite integer bind's, so an absurd value is a 422
    # rather than an OverflowError out of the commit. Encoding only ever
    # downscales, so a value above the image's long edge simply sends it as-is.
    max_image_px: int = Field(default=1024, ge=128, le=2**31 - 1)
    # The ceiling is not a real model limit — it keeps an absurd value a 422 rather
    # than an OverflowError out of the SQLite integer bind on commit.
    max_tokens: int = Field(default=2048, ge=1, le=2**31 - 1)
    timeout_s: int = Field(default=300, ge=10, le=3600)
    max_concurrent: int = Field(default=1, ge=1, le=MAX_CONCURRENT_REQUESTS)
    # None = unset, follow the URL (NULL in the column).
    billed: bool | None = None
    # None = follow the URL (NULL in the column); see OpenAIProvider.send_images.
    send_images: bool | None = None
    # None = follow `billed` (NULL in the column); see OpenAIProvider.analyst_privacy.
    analyst_privacy: dict[str, bool] | None = None
    # None or 0 = detect it from the server (NULL in the column); see
    # OpenAIProvider.context_tokens.
    context_tokens: int | None = Field(default=None, ge=0, le=2**31 - 1)

    @field_validator("base_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("default_model")
    @classmethod
    def _strip_default_model(cls, v: str) -> str:
        return v.strip()

    @field_validator("context_tokens")
    @classmethod
    def _context_tokens(cls, v: int | None) -> int | None:
        return _check_context_tokens(v) or None

    @field_validator("analyst_privacy")
    @classmethod
    def _check_privacy(cls, v: dict[str, bool] | None) -> dict[str, bool] | None:
        return check_privacy(v)


class OpenAIProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    base_url: str | None = Field(default=None, min_length=1, max_length=1024)
    api_key: str | None = Field(default=None, max_length=4096)
    default_model: str | None = Field(default=None, max_length=255)
    # Same ceiling as OpenAIProviderCreate — a 422 instead of an OverflowError.
    max_image_px: int | None = Field(default=None, ge=128, le=2**31 - 1)
    # Same ceiling as OpenAIProviderCreate — a 422 instead of an OverflowError.
    max_tokens: int | None = Field(default=None, ge=1, le=2**31 - 1)
    timeout_s: int | None = Field(default=None, ge=10, le=3600)
    max_concurrent: int | None = Field(default=None, ge=1, le=MAX_CONCURRENT_REQUESTS)
    # None = unchanged (PATCH uses exclude_none), so it can be set true/false but
    # not cleared back to NULL.
    billed: bool | None = None
    # None = unchanged, like `billed`. A base_url change resets it to NULL (follow the
    # URL) unless the same request sets it.
    send_images: bool | None = None
    # None = unchanged, like `billed`; `analyst_privacy_reset` is how it goes back to
    # NULL (follow `billed`). The router pops the flag before its setattr loop.
    analyst_privacy: dict[str, bool] | None = None
    analyst_privacy_reset: bool = False
    # None = unchanged (exclude_none); 0 = back to detecting it (NULL), which the router
    # maps, since exclude_none could not carry a None through.
    context_tokens: int | None = Field(default=None, ge=0, le=2**31 - 1)

    @field_validator("base_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str | None) -> str | None:
        return v.rstrip("/") if v else v

    @field_validator("default_model")
    @classmethod
    def _strip_default_model(cls, v: str | None) -> str | None:
        return v.strip() if v is not None else None

    @field_validator("context_tokens")
    @classmethod
    def _context_tokens(cls, v: int | None) -> int | None:
        return _check_context_tokens(v)

    @field_validator("analyst_privacy")
    @classmethod
    def _check_privacy(cls, v: dict[str, bool] | None) -> dict[str, bool] | None:
        return check_privacy(v)


class OpenAIProviderOut(BaseModel):
    id: str
    name: str
    base_url: str
    api_key_masked: str
    default_model: str
    max_image_px: int
    max_tokens: int
    timeout_s: int
    max_concurrent: int
    is_remote: bool
    billed: bool | None
    is_billed: bool
    # The stored override (None = follow `is_billed`) and what is in force either way.
    analyst_privacy: dict[str, bool] | None = None
    analyst_privacy_effective: dict[str, bool]
    # The tool-call probe's verdict per model; see OpenAIProvider.tools_probe.
    tools_probe: dict[str, ToolProbeEntry] = Field(default_factory=dict)
    # The stored switch (None = follow the URL) and what is in force either way.
    send_images: bool | None = None
    sends_images: bool
    # The logprobs probe's verdict per model; see OpenAIProvider.logprobs_probe.
    logprobs_probe: dict[str, LogprobsProbeEntry] = Field(default_factory=dict)
    # The vision check's verdict per model; see OpenAIProvider.vision_probe.
    vision_probe: dict[str, VisionProbeEntry] = Field(default_factory=dict)
    # The typed context size; None = detect it (GET /providers/{id}/context-window).
    context_tokens: int | None = None
    created_at: UtcDatetime

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_row(cls, row: object) -> "OpenAIProviderOut":
        # The remaining hand-maintained field list: a column added to the model and
        # to this schema but forgotten here fails *silently* (the field keeps its
        # default). Update this list when you add one.
        masked = mask_secret(getattr(row, "api_key", ""))
        return cls(
            id=row.id,
            name=row.name,
            base_url=row.base_url,
            api_key_masked=masked,
            default_model=row.default_model,
            max_image_px=row.max_image_px,
            max_tokens=getattr(row, "max_tokens", 2048),
            timeout_s=getattr(row, "timeout_s", 300),
            max_concurrent=getattr(row, "max_concurrent", 1),
            is_remote=_is_remote(row.base_url),
            billed=getattr(row, "billed", None),
            is_billed=provider_is_billed(row),
            analyst_privacy=getattr(row, "analyst_privacy", None),
            analyst_privacy_effective=provider_privacy(row),
            tools_probe=_probe_entries(row),
            send_images=getattr(row, "send_images", None),
            sends_images=provider_sends_images(row),
            logprobs_probe=logprobs_entries(row),
            vision_probe=vision_entries(row),
            context_tokens=getattr(row, "context_tokens", None),
            created_at=row.created_at,
        )


ProbeKind = Literal["tools", "vision", "logprobs"]
ProbeOutcomeStatus = Literal["passed", "failed", "cached", "inconclusive", "skipped"]


class ProbeAllRequest(BaseModel):
    model: str | None = Field(default=None, max_length=255)
    force: bool = False
    kinds: list[ProbeKind] | None = None

    @field_validator("model")
    @classmethod
    def _strip_model(cls, v: str | None) -> str | None:
        return v.strip() if v is not None else None


class ProbeOutcomeOut(BaseModel):
    status: ProbeOutcomeStatus
    verdict: ToolProbeOut | VisionProbeOut | LogprobsProbeOut | None = None
    error: str | None = None


class ProbeAllOut(BaseModel):
    model: str
    tools: ProbeOutcomeOut | None = None
    vision: ProbeOutcomeOut | None = None
    logprobs: ProbeOutcomeOut | None = None
    provider: OpenAIProviderOut


class LocalServerRuntimeOut(BaseModel):
    label: str
    base_url: str
    mode: Literal["full", "shrunk", "unloading", "unloaded"] = "full"
    reserve_mib: int | None = None
    unloading_reason: str = ""


class LocalSlotWaitOut(BaseModel):
    waiting_interactive: int = 0
    waiting_background: int = 0
    held: int = 0
    draining: bool = False
    in_grace: bool = False


class UrgentGpuStatusOut(BaseModel):
    kind: Literal["gpu_busy", "slot_wait"]
    label: str


class ProviderRuntimeStatusOut(BaseModel):
    """Live provider-agnostic local GPU handoff and slot-wait status (M13 UI Pass A)."""

    handoff_enabled: bool = False
    has_local_providers: bool = False
    exclusive_holds: list[str] = Field(default_factory=list)
    gpu_claims: list[str] = Field(default_factory=list)
    servers: list[LocalServerRuntimeOut] = Field(default_factory=list)
    local_slot_wait: LocalSlotWaitOut = Field(default_factory=LocalSlotWaitOut)
    urgent_status: UrgentGpuStatusOut | None = None

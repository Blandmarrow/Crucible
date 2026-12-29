"""Text-only LLM prompt generation via an OpenAI-compatible provider.

Used by the ComfyUI queue's "Generate prompts" feature. Sibling of
ml/openai_compat_captioner.py but without image input; not tracked by
model_manager (no local VRAM involved).

Diversity strategy: callers generate in small batches and pass everything
already generated/queued as `existing` — the LLM is explicitly instructed to
diverge from it. One big single-call list collapses into near-duplicates.
"""
import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import NamedTuple

from backend.ml import openai_compat_captioner
from backend.services import llm_limiter

logger = logging.getLogger(__name__)

_MAX_EXISTING_CONTEXT = 40

_SYSTEM = (
    "You generate image-generation prompts (for Stable Diffusion / ComfyUI). "
    "Return EXACTLY {count} prompts as a JSON array of strings — no markdown, no "
    "commentary, no numbering, no code fences. Each array element is one complete, "
    "self-contained prompt. Make the prompts clearly distinct from each other in "
    "subject, setting, composition, and mood."
)

# Fallback line parsing: leading list markers "1.", "2)", "-", "*", "•"
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")
# Conversational openers. High precision by construction: every single-word
# opener must be followed by whitespace/end (optionally after punctuation), so
# "sure-footed mountain goat on a ridge" is NOT chatter — a bare \b after
# "sure" would match the hyphen and silently eat a real prompt.
_COMMENTARY_RE = re.compile(
    r"^(?:"
    r"(?:sure|certainly|absolutely|of course|got it|understood)[,.!:]?(?:\s|$)"
    r"|here (?:are|is|you go)\b"
    r"|below (?:are|is)\b"
    r"|i(?:'ve| have) (?:generated|created|written|made|prepared)\b"
    r"|let me know\b"
    r"|hope (?:these|this|that)\b"
    r"|note:"
    r")",
    re.IGNORECASE,
)
# Self-referential lines about the output itself ("These prompts vary in mood as
# requested."). Both branches require the word "prompt(s)" to co-occur — a bare
# leading "these" would reject "these towering cliffs at dawn, volumetric light".
# Applied ONLY to the first and last surviving line (see _split_lines): a
# preamble or a sign-off, never a legitimate prompt in the middle of a list.
_META_LINE_RE = re.compile(
    r"^(?:these|those|the above|all|each)\b[^\n]{0,120}?\bprompts?\b"
    r"|\bprompts?\b[^\n]{0,120}?\b(?:as requested|as you asked|above|listed)\b",
    re.IGNORECASE,
)


class ParsedPrompts(NamedTuple):
    """`prompts` plus how many lines the fallback dropped as chatter/meta.

    The count is reported (`result_data["filtered"]`) rather than discarded
    because a background job inserts rows directly — there is no review
    textarea in which an over-filter would be visible.
    """

    prompts: list[str]
    filtered: int


def _split_lines(text: str) -> ParsedPrompts:
    """Line-splitting fallback: one prompt per line, chatter removed.

    Over- and under-filtering are NOT symmetric here. A surviving junk line
    becomes a queue row that may be rendered on GPU time; an over-filtered line
    is a paid generation silently thrown away. Both regexes are therefore
    precision-first, and neither is applied to the JSON branch — a JSON array
    element is a deliberate unit, and filtering there would make the reliable
    path lossy.
    """
    prompts: list[str] = []
    filtered = 0
    for line in text.splitlines():
        line = _LIST_MARKER_RE.sub("", line).strip().strip("\"'")
        if not line or line.startswith("```"):
            continue
        if _COMMENTARY_RE.match(line):
            logger.info("prompt_generator: dropped commentary line %r", line[:120])
            filtered += 1
            continue
        prompts.append(line)
    for edge in ("first", "last"):
        if not prompts:
            break
        idx = 0 if edge == "first" else -1
        if _META_LINE_RE.search(prompts[idx]):
            logger.info("prompt_generator: dropped %s-line meta text %r", edge, prompts[idx][:120])
            filtered += 1
            prompts.pop(idx)
    return ParsedPrompts(prompts, filtered)


def _strip_reasoning(raw: str) -> str:
    """The answer without inline <think> blocks or a wrapping markdown fence."""
    text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", raw, flags=re.DOTALL)
    # Unclosed <think> = the model got truncated mid-reasoning; the answer never
    # arrived. Drop everything from the tag on rather than parsing reasoning as output.
    text = re.sub(r"<think(?:ing)?>.*", "", text, flags=re.DOTALL).strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    return text


def _with_standing(system: str, instructions: str, lead: str) -> str:
    """`system` with the user's standing instructions in front of it, under `lead`.

    In front, so the format mandate at the end of `system` wins on conflict: an
    instruction such as "one prompt per line" must not beat "return a JSON array".
    Every call that sends the plan's saved instructions builds its system message
    here, so the three cannot drift apart again (the outline once put them last).
    """
    instructions = instructions.strip()
    return f"{lead}\n{instructions}\n\n{system}" if instructions else system


def _extract_complete_json_strings(text: str) -> list[str]:
    """Salvage complete JSON string elements from a truncated JSON array or
    `{"prompts": [...]}` payload without falling back to line splitting."""
    if not text:
        return []
    m = re.search(r'"prompts"\s*:\s*\[', text)
    if m:
        pos = m.end()
    else:
        arr_start = text.find("[")
        if arr_start < 0:
            return []
        pos = arr_start + 1

    decoder = json.JSONDecoder()
    out: list[str] = []
    n = len(text)
    while pos < n:
        while pos < n and text[pos] in " \t\r\n,":
            pos += 1
        if pos >= n or text[pos] == "]":
            break
        if text[pos] != '"':
            break
        try:
            val, next_pos = decoder.raw_decode(text, pos)
        except ValueError:
            break
        if not isinstance(val, str):
            break
        # Ensure the string actually closed before EOF (raw_decode only succeeds
        # on a closed JSON string, so `val` is complete).
        cleaned = val.strip()
        if cleaned:
            out.append(cleaned)
        pos = next_pos
    return out


def parse_prompts(raw: str, *, truncated: bool = False) -> ParsedPrompts:
    """Parse LLM output into prompts + a dropped-line count.

    Strips inline <think> blocks (thinking models that don't separate
    reasoning_content), then prefers JSON — either a bare array of strings or
    the structured-output shape {"prompts": [...]}, possibly wrapped in
    markdown fences or surrounding prose — falling back to line splitting with
    list-marker and commentary stripping.

    When `truncated=True` (`finish_reason == "length"`), never falls back to line
    splitting: only a valid JSON payload or complete closed JSON strings from a
    truncated array are accepted, so JSON punctuation (`{`, `"prompts": [`) is
    never saved as prompts.
    """
    text = _strip_reasoning(raw)
    candidate = text
    if not candidate.startswith(("[", "{")):
        m = re.search(r"[\[{].*[\]}]", candidate, re.DOTALL)
        candidate = m.group(0) if m else candidate
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            parsed = parsed.get("prompts")
        if isinstance(parsed, list):
            return ParsedPrompts([str(p).strip() for p in parsed if str(p).strip()], 0)
    except ValueError:
        pass
    if truncated:
        return ParsedPrompts(_extract_complete_json_strings(text), 0)
    return _split_lines(text)


def _slot_ctx(
    provider_id: str | None,
    base_url: str,
    max_concurrent: int,
    priority: int,
    stop: Callable[[], bool] | None,
):
    if not provider_id:
        return contextlib.nullcontext()
    return llm_limiter.slot(
        provider_id, max_concurrent, base_url=base_url, priority=priority, stop=stop,
    )


def _make_client(base_url: str, api_key: str, timeout_s: float):
    """Build an `AsyncOpenAI` client via the shared factory (`max_retries=0`, testable via
    `fake_llm`). Raises if the `openai` package is unavailable."""
    client = openai_compat_captioner.make_client(base_url, api_key, timeout_s)
    if client is None:
        raise RuntimeError("The openai package is not installed on this server.")
    return client


async def _record_call_usage(
    *,
    provider_id: str | None,
    billed: bool,
    source: str,
    job_id: str | None,
    response,
    est_in_chars: int,
) -> None:
    """Record one completion call to `llm_usage` (`source="batch_job"`, `chat_id=None`),
    shielded from cancellation and falling back to character-based token estimates when the
    server omits `usage` (matching `yes_no_call.py` / `attribute_tagger.py`)."""
    from backend.ml.chat_stream import cached_tokens, usage_tokens
    from backend.services import chat_runner

    raw_usage = getattr(response, "usage", None) if response is not None else None
    tin, tout = usage_tokens(raw_usage) if raw_usage is not None else (None, None)
    tcached = cached_tokens(raw_usage) if raw_usage is not None else None
    estimated = tin is None or tout is None
    content_len = 0
    if response is not None and getattr(response, "choices", None):
        msg = getattr(response.choices[0], "message", None)
        content_len = len(getattr(msg, "content", None) or "")
    rec_in = tin if tin is not None else max(1, chat_runner.estimate_tokens(est_in_chars))
    rec_out = tout if tout is not None else max(1, chat_runner.estimate_tokens(content_len))
    try:
        await asyncio.shield(
            chat_runner.record_llm_usage(
                provider_id=provider_id,
                tokens_in=rec_in,
                tokens_out=rec_out,
                tokens_cached=tcached,
                estimated=estimated,
                billed=billed,
                source=source,
                chat_id=None,
                job_id=job_id,
            )
        )
    except Exception:  # noqa: BLE001 — never mask the call's own outcome
        logger.error(
            "prompt_generator: could not record LlmUsage for provider %s",
            provider_id,
            exc_info=True,
        )


async def _call_completion(
    client,
    kwargs: dict,
    *,
    provider_id: str | None,
    base_url: str,
    max_concurrent: int,
    priority: int,
    stop: Callable[[], bool] | None,
    billed: bool,
    record_usage: bool,
    usage_source: str,
    job_id: str | None,
):
    """Send one chat completion under the provider limiter and record `LlmUsage` in
    `finally:` when `record_usage=True` (any reply, or a billed in-flight non-4xx error)."""
    est_in_chars = sum(len(str(m.get("content") or "")) for m in kwargs.get("messages", ()))
    resp = None
    sent = False
    refused = False
    try:
        async with _slot_ctx(provider_id, base_url, max_concurrent, priority, stop):
            sent = True
            resp = await client.chat.completions.create(**kwargs)
        return resp
    except Exception as exc:
        status = _status(exc)
        refused = status is not None and 400 <= status < 500
        raise
    finally:
        if record_usage and (resp is not None or (billed and sent and not refused)):
            await _record_call_usage(
                provider_id=provider_id,
                billed=billed,
                source=usage_source,
                job_id=job_id,
                response=resp,
                est_in_chars=est_in_chars,
            )


async def generate_prompts(
    base_url: str,
    api_key: str,
    model_name: str,
    instruction: str,
    batch_size: int,
    system_instructions: str = "",
    existing: list[str] | None = None,
    temperature: float = 0.9,
    max_tokens: int = 2048,
    timeout_s: float = 300.0,
    *,
    provider_id: str | None = None,
    max_concurrent: int = 1,
    priority: int = llm_limiter.BACKGROUND,
    stop: Callable[[], bool] | None = None,
    billed: bool = False,
    record_usage: bool = False,
    usage_source: str = "batch_job",
    job_id: str | None = None,
) -> ParsedPrompts:
    """One chat-completion call → one batch of prompts. Raises on provider errors.

    `system_instructions` are the user's standing rules for HOW prompts are
    written (style, format, constraints) — sent in the system message, before
    the output-format mandate so the mandate wins on conflict. `instruction` is
    the per-call ask (WHAT to generate). `existing` prompts are anti-similarity
    context: the model is told they already exist and to diverge.
    """
    system = _with_standing(
        _SYSTEM.format(count=batch_size), system_instructions,
        "Follow these standing instructions for how every prompt must be written:",
    )

    user = f"Generate {batch_size} prompts.\n\nRequest: {instruction.strip()}"
    if existing:
        shown = existing[-_MAX_EXISTING_CONTEXT:]
        joined = "\n".join(f"- {e}" for e in shown)
        cap_note = (
            f" (Showing the {len(shown)} most recent of {len(existing)} existing prompts.)"
            if len(existing) > _MAX_EXISTING_CONTEXT
            else ""
        )
        user += (
            f"\n\nThese prompts ALREADY EXIST.{cap_note} Match their general style and format, but make "
            f"the new prompts clearly different from all of them in subject, setting, and "
            f"composition:\n{joined}"
        )

    client = _make_client(base_url, api_key, timeout_s)
    kwargs = dict(
        model=model_name,
        max_tokens=max(1, int(max_tokens)),
        temperature=temperature,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    # Decoder-level structure enforcement: the model cannot emit prose/numbering.
    # Not universally reliable — providers may reject response_format, and some
    # local-server + thinking-model combos (LM Studio + Qwen3) return EMPTY
    # content under a schema constraint — so any failure (error or nothing
    # parseable) falls back to one plain call, where the prompt-level JSON
    # mandate + parse_prompts still apply.
    schema = {
        "name": "prompt_list",
        "schema": {
            "type": "object",
            "properties": {"prompts": {"type": "array", "items": {"type": "string"}}},
            "required": ["prompts"],
            "additionalProperties": False,
        },
    }

    def _extract(resp) -> tuple[ParsedPrompts, str | None]:
        choice = resp.choices[0] if resp.choices else None
        raw = (choice.message.content or "") if choice else ""
        reason = choice.finish_reason if choice else None
        return parse_prompts(raw, truncated=(reason == "length")), reason

    call_meta = dict(
        provider_id=provider_id,
        base_url=base_url,
        max_concurrent=max_concurrent,
        priority=priority,
        stop=stop,
        billed=billed,
        record_usage=record_usage,
        usage_source=usage_source,
        job_id=job_id,
    )
    parsed = ParsedPrompts([], 0)
    finish_reason: str | None = None
    try:
        try:
            resp = await _call_completion(
                client,
                {**kwargs, "response_format": {"type": "json_schema", "json_schema": schema}},
                **call_meta,
            )
            parsed, finish_reason = _extract(resp)
        except llm_limiter.SlotSkipped:
            raise
        except Exception as e:
            logger.info("prompt_generator: json_schema attempt failed (%s) — falling back to plain", e)
        if not parsed.prompts and finish_reason != "length":
            resp = await _call_completion(client, kwargs, **call_meta)
            parsed, finish_reason = _extract(resp)
    finally:
        await client.close()

    if not parsed.prompts and finish_reason == "length":
        raise RuntimeError(
            "the model ran out of tokens before finishing (thinking model?) — "
            "raise the provider's max tokens in Settings → LLM Providers"
        )
    logger.info(
        "prompt_generator: model %s returned %d prompts (%d lines filtered)",
        model_name, len(parsed.prompts), parsed.filtered,
    )
    return parsed


# ── Blueprint outline (M6 §2b, docs/dev/comfyui/structured-llm.md) ──────────────

_OUTLINE_SYSTEM = (
    "You design structured image datasets. From the user's brief, return ONE JSON object "
    "(no markdown, no commentary) describing:\n"
    "- axes: the kinds of entity the brief varies over (e.g. character, biome). Each axis has a "
    "name (lowercase letters, digits, _) and entities. Each entity has an id (short, lowercase, "
    "unique on its axis), a label and a descriptor. The label is the entity's human-readable "
    "name, written as a person would write it, with capitals and spaces (e.g. \"Sir Alric\", "
    "\"Thornwood Forest\"), never a copy of the id: it is shown to the user, read into prompts "
    "by {axis.label}, and turned into a folder name, so labels on one axis must differ from "
    "each other. The descriptor is a concrete visual description that will be pasted VERBATIM "
    "into every prompt that names it, so it must identify the entity on its own and stay "
    "consistent.\n"
    "- variations: sets of interchangeable prompt pieces that vary the shots without changing "
    "who or where (e.g. camera: low angle, wide shot; time: dawn, dusk). Each has a name "
    "(lowercase letters, digits, _) and pieces.\n"
    "- scenarios: how to combine axes. Each has a name; combine (a list of items, each "
    '{"axis": name, "take": N} where take 1 means one entity at a time and take 2 means pairs '
    "of distinct entities together); mode (\"full\" for every combination, or \"sample:K\" for K "
    "of them); count (images per folder); path (folder pattern using {axis} placeholders, e.g. "
    '"{biome}/{character}"); and template (the prompt pattern, using {axis} for descriptors, '
    "{axis.label} for labels and {variation} for one piece).\n"
    "Invent the entities; never enumerate the combinations yourself. Use only the placeholders "
    "of axes a scenario combines and of variations you defined."
)

# Axes and variations as *lists* of named entries: a dict with free-form keys is awkward
# to constrain with a strict JSON schema. parse_outline turns them into the spec's dicts.
_OUTLINE_SCHEMA = {
    "name": "blueprint_outline",
    "schema": {
        "type": "object",
        "properties": {
            "axes": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "entities": {"type": "array", "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"}, "label": {"type": "string"},
                            "descriptor": {"type": "string"},
                        },
                        "required": ["id", "label", "descriptor"],
                        "additionalProperties": False,
                    }},
                },
                "required": ["name", "entities"],
                "additionalProperties": False,
            }},
            "variations": {"type": "array", "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "pieces": {"type": "array", "items": {"type": "string"}}},
                "required": ["name", "pieces"],
                "additionalProperties": False,
            }},
            "scenarios": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "combine": {"type": "array", "items": {
                        "type": "object",
                        "properties": {"axis": {"type": "string"}, "take": {"type": "integer"}},
                        "required": ["axis", "take"],
                        "additionalProperties": False,
                    }},
                    "mode": {"type": "string"},
                    "count": {"type": "integer"},
                    "path": {"type": "string"},
                    "template": {"type": "string"},
                },
                "required": ["name", "combine", "mode", "count", "path", "template"],
                "additionalProperties": False,
            }},
        },
        "required": ["axes", "variations", "scenarios"],
        "additionalProperties": False,
    },
}


def _outline_system(instructions: str) -> str:
    return _with_standing(
        _OUTLINE_SYSTEM, instructions,
        "The prompts the templates produce must follow these standing instructions:",
    )


def _named_entries(value, inner: str) -> dict | None:
    """`[{name, <inner>}]` → `{name: <inner>}`; a dict passes through, null is empty.

    Two entries with one name are merged rather than the second replacing the first:
    a model that splits an axis in two would otherwise lose half its entities from a
    draft reported as a success.
    """
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if not isinstance(value, list):
        return None
    out: dict[str, list] = {}
    for item in value:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            entries = item.get(inner) or []
            out.setdefault(item["name"].strip(), []).extend(entries if isinstance(entries, list) else [entries])
    return out


def _outline_from(parsed) -> dict | None:
    if isinstance(parsed, dict) and isinstance(parsed.get("blueprint"), dict):
        parsed = parsed["blueprint"]
    if not isinstance(parsed, dict) or not ({"axes", "scenarios"} & parsed.keys()):
        return None
    axes = _named_entries(parsed.get("axes"), "entities")
    variations = _named_entries(parsed.get("variations"), "pieces")
    scenarios = parsed.get("scenarios") or []
    if axes is None or variations is None or not isinstance(scenarios, list):
        return None
    # An outline with nothing in it is no draft. Counting it as one would report
    # "draft ready" and let *Use it* replace the user's spec with an empty one (PM-004).
    if not axes and not scenarios:
        return None
    return {"axes": axes, "variations": variations, "scenarios": scenarios}


def parse_outline(raw: str) -> dict | None:
    """An outline response as a BlueprintSpec-shaped dict, or None when it holds none.

    Accepts the list form the schema asks for and the spec's own dict form, a
    `{"blueprint": {...}}` wrapper, <think> blocks, fences and surrounding prose.
    Structural validation is the caller's (`BlueprintSpec.model_validate`).

    Prose is scanned with `raw_decode` at each "{" rather than cut from the first
    "{" to the last "}": prose in this domain is full of `{axis}` placeholders, and
    "a set for {character} in {biome}: {...}" would make that slice invalid JSON.
    """
    text = _strip_reasoning(raw)
    decoder = json.JSONDecoder()
    for start in [i for i, ch in enumerate(text) if ch == "{"]:
        try:
            parsed, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        outline = _outline_from(parsed)
        if outline is not None:
            return outline
    return None


async def generate_outline(
    base_url: str,
    api_key: str,
    model_name: str,
    brief: str,
    system_instructions: str = "",
    temperature: float = 0.7,
    max_tokens: int = 2048,
    timeout_s: float = 300.0,
    *,
    provider_id: str | None = None,
    max_concurrent: int = 1,
    priority: int = llm_limiter.BACKGROUND,
    stop: Callable[[], bool] | None = None,
    billed: bool = False,
    record_usage: bool = False,
    usage_source: str = "batch_job",
    job_id: str | None = None,
) -> dict:
    """One outline call: a brief → a draft blueprint dict. Raises when none comes back.

    The brief goes in the **user** message with the instruction to keep descriptors
    usable verbatim. `system_instructions` are the plan's standing rules for how
    prompts are written; they shape the templates and are never written to here.
    Same structured-then-plain fallback as `generate_prompts`, for the same reason.
    """
    system = _outline_system(system_instructions)
    user = (
        f"Brief: {brief.strip()}\n\n"
        "Write each descriptor so it can be pasted verbatim into any prompt that names it."
    )

    client = _make_client(base_url, api_key, timeout_s)
    kwargs = dict(
        model=model_name,
        max_tokens=max(1, int(max_tokens)),
        temperature=temperature,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
    )

    def _extract(resp) -> tuple[dict | None, str | None]:
        choice = resp.choices[0] if resp.choices else None
        raw = (choice.message.content or "") if choice else ""
        return parse_outline(raw), (choice.finish_reason if choice else None)

    call_meta = dict(
        provider_id=provider_id,
        base_url=base_url,
        max_concurrent=max_concurrent,
        priority=priority,
        stop=stop,
        billed=billed,
        record_usage=record_usage,
        usage_source=usage_source,
        job_id=job_id,
    )
    outline: dict | None = None
    finish_reason: str | None = None
    try:
        try:
            resp = await _call_completion(
                client,
                {**kwargs, "response_format": {"type": "json_schema", "json_schema": _OUTLINE_SCHEMA}},
                **call_meta,
            )
            outline, finish_reason = _extract(resp)
        except llm_limiter.SlotSkipped:
            raise
        except Exception as e:
            logger.info("prompt_generator: outline json_schema attempt failed (%s) — falling back to plain", e)
        if outline is None:
            resp = await _call_completion(client, kwargs, **call_meta)
            outline, finish_reason = _extract(resp)
    finally:
        await client.close()

    if outline is None:
        if finish_reason == "length":
            raise RuntimeError(
                "the model ran out of tokens before finishing (thinking model?) — "
                "raise the provider's max tokens in Settings → LLM Providers"
            )
        raise RuntimeError("the model did not return a blueprint as JSON")
    return outline


# ── Rewrite pass (M6 §3, docs/dev/comfyui/structured-llm.md § The rewrite pass) ────────

_REWRITE_SYSTEM = (
    "You rewrite image-generation prompts into natural-language prose, for image models "
    "that read sentences rather than tag lists. Each input prompt was assembled from a "
    "template. Rewrite each one as fluent prose describing the same image: keep every "
    "subject, descriptor detail, setting and shot detail it contains, and add no new "
    "subjects, change no one's appearance and move no one elsewhere. Describe each named "
    "entity the same way in every prompt, so it stays recognisable. Return EXACTLY {count} "
    "prompts as a JSON array of strings, in the same order as the input — no markdown, no "
    "commentary, no numbering, no code fences."
)

_REWRITE_SCHEMA = {
    "name": "prompt_rewrite",
    "schema": {
        "type": "object",
        "properties": {"prompts": {"type": "array", "items": {"type": "string"}}},
        "required": ["prompts"],
        "additionalProperties": False,
    },
}


class RewriteError(Exception):
    """One rewrite attempt failed. `kind` tells the pass what to do next:

    - "transient": a timeout, a dropped connection, a 429 or a 5xx. Worth a retry.
    - "mismatch": the model answered, but not with a JSON list of one prompt per input.
      Worth asking again, never worth a backoff.
    - "rejected": the provider refused this request (a 400, 413 or 422: say, one leaf's
      descriptors overflowing the context). The leaf fails; the next may not.
    - "fatal": a refusal the next leaf would repeat (401, 403, an unknown model, a token
      limit). The pass stops.
    """

    def __init__(self, message: str, kind: str):
        super().__init__(message)
        self.kind = kind


class BudgetExhausted(Exception):
    """The next HTTP request would exceed the run's call budget."""


# Read off the exception rather than `isinstance` against the SDK's classes: `openai`
# is not in requirements-ci.txt, and this must classify a test's stand-in errors too.
# The SDK's APITimeoutError subclasses APIConnectionError, so one name covers both.
_TRANSIENT_NAMES = {"APIConnectionError", "APITimeoutError"}


def _status(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def _classify(exc: Exception) -> str:
    status = _status(exc)
    if status is not None:
        if status == 429 or status >= 500:
            return "transient"
        # Only these say something about the provider rather than the request.
        return "fatal" if status in (401, 403, 404) else "rejected"
    if isinstance(exc, (TimeoutError, ConnectionError)) or any(
        c.__name__ in _TRANSIENT_NAMES for c in type(exc).__mro__
    ):
        return "transient"
    return "fatal"


def parse_rewrite(raw: str) -> list[str] | None:
    """A rewrite answer as its list of prompts, or None when it is not one.

    Strict where `parse_prompts` is lenient: only a JSON list of strings, bare or as
    `{"prompts": [...]}`, after `_strip_reasoning`, and **never the line-splitting
    fallback**. A row takes whatever comes back as its prompt, so a reply cut off at the
    token limit (`{"prompts": ["An iron knight stands in the`) must not pass as one
    prompt for one template, and an answer under another key is no answer. Prose around
    the JSON is scanned with `raw_decode` at each bracket, as `parse_outline` does.
    """
    text = _strip_reasoning(raw)
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        if text[i] not in "[{":
            i += 1
            continue
        try:
            parsed, end = decoder.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        if isinstance(parsed, dict):
            parsed = parsed.get("prompts") if set(parsed) == {"prompts"} else None
        if isinstance(parsed, list) and parsed and all(isinstance(p, str) and p.strip() for p in parsed):
            return [p.strip() for p in parsed]
        # Past the whole value: a list nested in an off-schema object
        # (`{"rewritten": [...]}`) is not an answer either.
        i = end
    return None


class RewriteSession:
    """One rewrite pass's connection to the provider, and what it has learned about it.

    Probe state lives here, on a caller object, and never on `ParsedPrompts`: widening a
    shared return type for one caller is PM-005. `generate_prompts` is not used, so the
    one-shot endpoint and the flat job are untouched.

    `mode` starts unknown. The first attempt tries `json_schema`. A refusal of it, or
    content that does not parse, gets one plain request in the same attempt. Whichever
    request parses fixes the mode for the rest of the run, so a provider that answers
    schema requests with nothing (LM Studio with a thinking model) costs two requests
    once rather than on every batch. A refusal alone never fixes the mode: a 400 for a
    leaf whose context overflows is not a verdict on the schema.

    `requests` counts every HTTP request sent, which is the run's cost; `max_requests`
    is a hard stop enforced before each one.
    """

    def __init__(
        self, *, base_url: str, api_key: str, model_name: str, system_instructions: str = "",
        temperature: float = 0.7, max_tokens: int = 2048, timeout_s: float = 300.0,
        max_requests: int | None = None, client=None,
        provider_id: str | None = None, max_concurrent: int = 1,
        priority: int = llm_limiter.BACKGROUND, stop: Callable[[], bool] | None = None,
        billed: bool = False, record_usage: bool = False,
        usage_source: str = "batch_job", job_id: str | None = None,
        before_request: Callable[[], Awaitable[None]] | None = None,
    ):
        self._owns_client = client is None
        if client is None:
            client = _make_client(base_url, api_key, timeout_s)
        self._client = client
        self._base_url = base_url
        self._provider_id = provider_id
        self._max_concurrent = max_concurrent
        self._priority = priority
        self._stop = stop
        self._billed = billed
        self._record_usage = record_usage
        self._usage_source = usage_source
        self._job_id = job_id
        self._before_request = before_request
        self._model = model_name
        self._instructions = system_instructions
        self._temperature = temperature
        self._max_tokens = max(1, int(max_tokens))
        self.max_requests = max_requests
        self.mode: str | None = None
        self.requests = 0

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            close_fn = getattr(self._client, "close", None)
            if close_fn is not None:
                await close_fn()

    def _messages(self, templates: list[str], descriptors: list[str]) -> list[dict]:
        system = _with_standing(
            _REWRITE_SYSTEM.format(count=len(templates)), self._instructions,
            "The rewritten prompts must follow these standing instructions:",
        )
        user = ""
        if descriptors:
            user += "The entities these prompts name:\n" + "\n".join(f"- {d}" for d in descriptors) + "\n\n"
        user += f"Rewrite these {len(templates)} prompts:\n" + "\n".join(
            f"{i}. {t}" for i, t in enumerate(templates, 1)
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    async def _send(self, messages: list[dict], schema: bool) -> tuple[list[str] | None, str | None]:
        if self.max_requests is not None and self.requests >= self.max_requests:
            raise BudgetExhausted()
        if self._before_request is not None:
            await self._before_request()
        kwargs = dict(
            model=self._model, max_tokens=self._max_tokens, temperature=self._temperature,
            messages=messages,
        )
        if schema:
            kwargs["response_format"] = {"type": "json_schema", "json_schema": _REWRITE_SCHEMA}
        est_in_chars = sum(len(str(m.get("content") or "")) for m in messages)
        resp = None
        sent = False
        refused = False
        try:
            async with _slot_ctx(
                self._provider_id, self._base_url, self._max_concurrent, self._priority, self._stop,
            ):
                self.requests += 1
                sent = True
                resp = await self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            status = _status(exc)
            refused = status is not None and 400 <= status < 500
            raise
        finally:
            if self._record_usage and (resp is not None or (self._billed and sent and not refused)):
                await _record_call_usage(
                    provider_id=self._provider_id,
                    billed=self._billed,
                    source=self._usage_source,
                    job_id=self._job_id,
                    response=resp,
                    est_in_chars=est_in_chars,
                )
        choice = resp.choices[0] if resp.choices else None
        raw = (choice.message.content or "") if choice else ""
        return parse_rewrite(raw), (choice.finish_reason if choice else None)

    async def rewrite(self, templates: list[str], descriptors: list[str]) -> list[str]:
        """One attempt: `templates` → as many prose prompts, in order.

        Raises RewriteError (see its `kind`) or BudgetExhausted. One attempt is one
        request, or two while the mode is still being probed.
        """
        messages = self._messages(templates, descriptors)
        want = len(templates)
        try:
            prompts: list[str] | None = None
            finish = None
            if self.mode in (None, "schema"):
                try:
                    prompts, finish = await self._send(messages, schema=True)
                except (BudgetExhausted, llm_limiter.SlotSkipped):
                    raise
                except Exception as e:
                    # Probing, a refusal (a 400/422, or any error a provider without
                    # structured output raises) falls back to plain, as generate_prompts
                    # does. A transient error is retried by the pass with the mode still
                    # unknown; once the mode is "schema", it raises.
                    if self.mode == "schema" or _classify(e) == "transient":
                        raise
                    logger.info("prompt_generator: rewrite json_schema refused (%s) — trying plain", e)
                else:
                    if prompts is not None and self.mode is None:
                        self.mode = "schema"
            if self.mode == "plain" or (self.mode is None and prompts is None):
                prompts, finish = await self._send(messages, schema=False)
                if prompts is not None and self.mode is None:
                    self.mode = "plain"
        except (BudgetExhausted, RewriteError, llm_limiter.SlotSkipped):
            raise
        except Exception as e:
            raise RewriteError(str(e) or type(e).__name__, _classify(e)) from e

        # Whatever the count: a cut-off answer is not a finished one.
        if finish == "length":
            raise RewriteError(
                "the model ran out of tokens before finishing (thinking model?) — "
                "raise the provider's max tokens in Settings → LLM Providers",
                "fatal",
            )
        if prompts is None:
            raise RewriteError("the model did not return the prompts as a JSON list", "mismatch")
        if len(prompts) != want:
            raise RewriteError(f"the model returned {len(prompts)} prompts for {want}", "mismatch")
        return prompts

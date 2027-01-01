"""Interactive streaming execution and per-round tool dispatch loop."""
import asyncio
import logging

from backend.ml import openai_compat_captioner
from backend.ml.chat_stream import ChatStreamError, stream_chat
from backend.models import ChatMessage, ChatToolCall, Dataset
from backend.schemas.chat import ImagePart, TextPart, ToolCallOut
from backend.services import (
    analyst_images,
    analyst_tools,
    llm_limiter,
    llm_server,
)
from backend.services.analyst_context import (
    CHARS_PER_TOKEN,
    TOOL_RESULT_MIN_CHARS,
    Sizing,
    default_sizing,
    render_tool_result,
)
from backend.services.chat_runner.budgets import (
    _append_wrapup_notice,
    _budget_stop,
    _effective_prompt_tokens,
    _record_round,
    _request_chars,
    _wrapup_notice,
    effective_tool_turn_chars,
    first_token_limit,
    idle_limit,
    images_fitting_window,
    length_ending,
    overflow_detail,
    result_cap,
)
from backend.services.chat_runner.persistence import _finish, _finish_failed, _flush_loop
from backend.services.chat_runner.state import (
    ARGUMENTS_MAX_CHARS,
    INTERRUPTED_DETAIL,
    WRAPUP_REFUSAL,
    _facade_attr,
    _Provider,
    _Run,
    _runs,
    estimate_tokens,
    scrub,
)
from backend.services.tool_leak_guard import ToolCallLeakFilter

logger = logging.getLogger("backend.services.chat_runner")


async def _run_tools(run: _Run, rnd: int, calls: list, privacy: dict[str, bool],
                     max_chars: int | None = None, *, cfg: _Provider | None = None,
                     images_ok: bool = False, images_left: int = 0,
                     images_window_capped: bool = False, sizing: Sizing | None = None,
                     tool_chars: int = 0, first_round: bool = False,
                     window: int | None = None, prompt_chars: int | None = None,
                     viewed: int = 0,
                     last_actual_in: int | None = None, last_prompt_chars: int = 0,
                     has_attributes: bool = False, has_training_runs: bool = False,
                     has_attachments: bool = False, in_wakeup: bool = False) -> list[tuple]:
    """Run one round's calls, store each as a `ChatToolCall` row, and merge the
    categories their results carried into the reply's manifest in the same commit, so
    the history rule withholds this reply once one of them is turned off. Returns
    (call, result text, image parts) triples, in order, for the next request.

    **A result's images become pixels here** (batch F3), before the rows are stored, so a
    row's `images` and the manifest record only the images that really go: each is its
    `[[image:N]]` and its pixels at `cfg.max_image_px` (`analyst_images.materialize`), or a
    line saying it could not be read. `images_left` is the reply's remaining allowance;
    each call lowers it by the images it sent. When `sizing` is given, each call is capped
    against the turn's remaining characters (trimmed to what a known window leaves once more
    than `VIEW_RESERVE_MAX_IMAGES` images have been viewed) and stops once under
    `TOOL_RESULT_MIN_CHARS`, so `TOOL_RESULT_MIN_CHARS` times a round's calls never passes
    the effective turn cap. When `window` and `prompt_chars` are given, both remaining image
    room and remaining text room update after each call so mixed image and text calls in one
    round cannot bypass either check."""
    from backend.database import AsyncSessionLocal

    out: list[tuple] = []
    rows: list[ChatToolCall] = []
    sent: dict[str, int] = {}
    round_chars = 0
    round_viewed = 0
    round_sample_images = 0
    reply_images_left = images_left
    fallback = default_sizing() if sizing is None else sizing
    max_calls = fallback.max_calls_per_round
    max_images = fallback.max_images_per_reply
    per_image_tokens = cfg.image_tokens if cfg is not None else analyst_images.IMAGE_TOKENS
    per_image_chars = per_image_tokens * CHARS_PER_TOKEN
    async with AsyncSessionLocal() as s:
        ds = await s.get(Dataset, run.dataset_id)
        for i, call in enumerate(calls):
            run.emit("tool_call", {"round": rnd, "call_id": call.id, "name": call.name, "arguments": call.arguments})
            title = f"Result of {call.name}"
            if i >= max_calls:
                render = render_tool_result(title, [], privacy, error=(
                    f"Only {max_calls} tool call{'s' if max_calls != 1 else ''} run in one step; this one did not. "
                    "Call it again if you still need it."))
            elif ds is None:
                render = render_tool_result(title, [], privacy, error="The dataset no longer exists.")
            else:
                cur_prompt_chars = (
                    prompt_chars + round_chars + round_viewed * per_image_chars
                    if prompt_chars is not None else None
                )
                cur_prompt_tokens = (
                    _effective_prompt_tokens(cur_prompt_chars, last_actual_in, last_prompt_chars)
                    if cur_prompt_chars is not None else None
                )
                call_cap = max_chars
                over_budget = False
                if sizing is not None:
                    used = tool_chars + round_chars
                    turn_cap = (
                        effective_tool_turn_chars(
                            window, cur_prompt_chars, cfg.max_tokens, sizing, used, viewed + round_viewed,
                            prompt_tokens=cur_prompt_tokens, image_tokens=per_image_tokens,
                        )
                        if cur_prompt_chars is not None and cfg is not None
                        else sizing.tool_turn_chars
                    )
                    left = turn_cap - used
                    if left < TOOL_RESULT_MIN_CHARS and not (first_round and i == 0 and used == 0):
                        over_budget = True
                    else:
                        rem_calls = min(len(calls), max_calls) - i
                        call_cap = result_cap(sizing, used, rem_calls, turn_cap=turn_cap)
                        if left >= TOOL_RESULT_MIN_CHARS:
                            call_cap = min(call_cap, left)
                if over_budget:
                    render = render_tool_result(title, [], privacy, error=(
                        "This reply reached its tool-result size limit; this call did not run."))
                else:
                    if cur_prompt_chars is not None and cfg is not None:
                        call_images_left = images_fitting_window(
                            window, cur_prompt_chars, cfg.max_tokens, reply_images_left,
                            image_tokens=per_image_tokens, prompt_tokens=cur_prompt_tokens,
                        )
                        call_images_capped = images_window_capped or (call_images_left < reply_images_left)
                    else:
                        call_images_left = reply_images_left
                        call_images_capped = images_window_capped
                    render = await analyst_tools.run_tool(
                        s, ds, call.name, call.arguments, privacy, call_cap, chat_id=run.chat_id,
                        vision=images_ok, images_left=call_images_left,
                        images_window_capped=call_images_capped,
                        max_images=max_images,
                        has_attributes=has_attributes,
                        has_training_runs=has_training_runs,
                        has_attachments=has_attachments,
                        recommended_batch_mode=cfg.recommended_batch_mode if cfg is not None else "1x1",
                        in_wakeup=in_wakeup)
                    if render.staged_plan is not None:
                        run.staged_plan = render.staged_plan
                    round_chars += len(render.text)
                    # The numbers a call gave out (`analyst_refs`), committed now rather than
                    # with the round's rows: a flush holds SQLite's write lock, and a slower
                    # call later in the round would keep every job waiting on it. A commit
                    # that fails (a chat deleted mid-turn, or a handler that broke the
                    # session) is rolled back and loses only those numbers; a cited number
                    # nobody has resolves to plain text.
                    try:
                        await s.commit()
                    except Exception:  # noqa: BLE001 — the round goes on without the numbers
                        logger.warning("Chat %s: the numbers from %s were not stored", run.chat_id, call.name,
                                       exc_info=True)
                        await s.rollback()
                        ds = await s.get(Dataset, run.dataset_id)
            parts: list[dict] = []
            went: list[int] = []
            sample_encoded = 0
            categories = list(render.categories)
            if (render.images or render.sample_images) and cfg is None:
                if "images" in categories:
                    categories.remove("images")  # nothing to encode them with: none go
            else:
                if render.sample_images and ds is not None:
                    sample_parts, sample_encoded = await analyst_images.materialize_training_samples(
                        s, ds, render.sample_images, cfg,
                    )
                    parts.extend(sample_parts)
                if render.images:
                    img_parts: list[dict] = []
                    for n, image_id in render.images:
                        img_parts += [TextPart(text=f"[[image:{n}]]").model_dump(),
                                      ImagePart(number=n, image_id=image_id).model_dump()]
                    [msg_parts], unread = await analyst_images.materialize(s, [{"content": img_parts}], cfg)
                    parts.extend(msg_parts["content"])
                    went = [n for n, _ in render.images if n not in unread]
                total_encoded = len(went) + sample_encoded
                if total_encoded:
                    reply_images_left -= total_encoded
                    round_viewed += total_encoded
                    round_sample_images += sample_encoded
                elif (render.images or render.sample_images) and "images" in categories:
                    categories.remove("images")
            for c in categories:
                if c != "images":  # counted by the image, below
                    sent[c] = sent.get(c, 0) + render.chars
            rows.append(ChatToolCall(
                message_id=run.message_id, round=rnd, call_id=call.id[:128], name=call.name[:64],
                arguments=call.arguments[:ARGUMENTS_MAX_CHARS], status="error" if render.error else "ok",
                result_text=render.text, categories=categories, chars=render.chars, images=went or None,
            ))
            out.append((call, render.text, parts))
        msg = await s.get(ChatMessage, run.message_id)
        if msg is not None:
            s.add_all(rows)
            # A copy: an in-place edit of a loaded JSON column is not seen as a change.
            manifest = dict(msg.context_manifest or {})
            categories = {k: dict(v) for k, v in (manifest.get("categories") or {}).items()}
            for c, chars in sent.items():
                entry = categories.setdefault(c, {"sent": False, "chars": 0, "items": 0})
                entry["sent"] = True
                entry["chars"] = int(entry.get("chars") or 0) + chars
                entry["items"] = int(entry.get("items") or 0) + 1
            round_images = sum(len(r.images or []) for r in rows) + round_sample_images
            if round_images:
                # Images count by the image, and carry no characters.
                entry = categories.setdefault("images", {"sent": False, "chars": 0, "items": 0})
                entry["sent"] = True
                entry["items"] = int(entry.get("items") or 0) + round_images
            manifest["categories"] = categories
            manifest["tool_calls"] = int(manifest.get("tool_calls") or 0) + len(rows)
            msg.context_manifest = manifest
            await s.commit()
            for row in rows:
                payload = ToolCallOut.model_validate(row).model_dump(mode="json")
                run.tool_calls.append(payload)
                run.emit("tool_result", payload)
    return out


async def _rebuild_context_for_run(
    run: _Run,
    provider_id: str,
    model: str,
    window: int | None,
    *,
    allow_tools: bool = True,
    tools_omitted_reason=None,
):
    """Rebuild context, materialize attachments, and refresh the placeholder reply row."""
    from backend.database import AsyncSessionLocal
    from backend.models import Chat, OpenAIProvider
    from backend.schemas.chat import CategoryManifest
    from backend.services.analyst_context import build_context
    from backend.services.chat_runner.state import provider_snapshot

    async with AsyncSessionLocal() as s:
        chat_row = await s.get(Chat, run.chat_id)
        prov_row = await s.get(OpenAIProvider, provider_id)
        if chat_row is None or prov_row is None:
            raise ChatStreamError(
                "fatal", "The chat or provider was deleted before the reply started.", opened=False,
            )
        built = await build_context(
            s, chat_row, window=window,
            provider_override=prov_row, model_override=model,
            exclude_message_id=run.message_id,
            allow_tools=allow_tools,
            tools_omitted_reason=tools_omitted_reason,
        )
        messages, unread = await analyst_images.materialize(
            s, [m.model_dump() for m in built.messages], prov_row,
        )
        if unread:
            sent_imgs = [n for n in built.manifest.images_sent if n not in unread]
            built.manifest.images_sent = sent_imgs
            built.manifest.categories["images"] = CategoryManifest(
                sent=bool(sent_imgs), items=len(sent_imgs),
            )
        reply_row = await s.get(ChatMessage, run.message_id)
        if reply_row is not None:
            reply_row.context_manifest = built.manifest.model_dump()
            reply_row.findings_summary = built.findings_summary
            reply_row.image_count = built.image_count
            await s.commit()
        return provider_snapshot(prov_row, model), messages, built


async def _execute(
    run: _Run, cfg: _Provider, model: str, messages: list[dict], tools: list[dict], privacy: dict[str, bool],
    window: int | None = None, sizing: Sizing | None = None, *, images_ok: bool = False,
    has_attributes: bool = False, has_training_runs: bool = False,
    has_attachments: bool = False, auto_probe: tuple[bool, bool] | None = None,
) -> None:
    """`window` is the model's context size when known, for the wording of a reply that
    outgrew it (`overflow_detail`, `length_ending`). `sizing` is what `build_context`
    sized this send to: the tool turn's cap and one result's. `images_ok` is whether
    every image gate was open at the send, so `view_images` may run (batch F3)."""
    sizing = sizing or default_sizing()
    status, error_kind, detail = "complete", None, None
    # The current call's state, reset when a tool round's usage is recorded.
    opened = sent = refused = False
    result = None
    round_start = 0  # len(run.parts) when the current call began
    prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
    last_actual_in: int | None = None
    last_prompt_chars = 0
    # The tool rounds already recorded: tokens in, tokens out, any estimated, how many.
    totals: list = [0, 0, False, 0]
    rnd = 0
    tool_chars = 0
    viewed = 0  # images `view_images` sent this reply (up to `sizing.max_images_per_reply`)
    gap = False  # the next text starts a new round's: separate it from the last
    wrapup_notified = False
    wrapup_refused = False
    retried_without_tools = False
    round_leaked = False
    leak_guard: ToolCallLeakFilter | None = None

    def on_send() -> None:
        nonlocal sent
        sent = True

    def on_open() -> None:
        nonlocal opened
        opened = True

    def on_text(piece: str) -> None:
        nonlocal gap
        if gap:
            gap = False
            if run.text.strip():
                run.parts.append("\n\n")
                run.emit("delta", {"text": "\n\n"})
        run.parts.append(piece)
        run.emit("delta", {"text": piece})

    flusher = asyncio.create_task(_flush_loop(run))
    try:
        await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
        recheck_round0_budget = False
        if auto_probe is not None:
            from backend.services import model_probes

            need_tools_p, need_vision_p = auto_probe

            def _on_probe_status(msg: str) -> None:
                run.waiting_reason = msg
                run.emit("waiting_for_slot", {"reason": msg})

            try:
                await model_probes.ensure_for_chat(
                    cfg.id, model,
                    need_tools=need_tools_p, need_vision=need_vision_p,
                    on_status=_on_probe_status,
                )
            finally:
                if run.waiting_reason:
                    run.waiting_reason = ""
                    run.emit("waiting_for_slot", {"reason": ""})

            cfg, messages, built = await _rebuild_context_for_run(run, cfg.id, model, window)
            tools = built.tools
            privacy = built.privacy
            sizing = built.sizing
            images_ok = built.images_ok
            has_attributes = built.has_attributes
            has_training_runs = built.has_training_runs
            has_attachments = built.has_attachments
            prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
            # Re-check billed budgets on round 0 after auto-probing unlocked tools/images.
            recheck_round0_budget = True

        max_rounds = sizing.max_tool_rounds
        max_images = sizing.max_images_per_reply
        async with llm_limiter.interactive_turn(cfg.id, cfg.base_url, size=cfg.max_concurrent):
            while True:
                prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
                prompt_tokens = _effective_prompt_tokens(prompt_chars, last_actual_in, last_prompt_chars)
                turn_cap = effective_tool_turn_chars(
                    window, prompt_chars, cfg.max_tokens, sizing, tool_chars, viewed,
                    prompt_tokens=prompt_tokens, image_tokens=cfg.image_tokens,
                )
                has_result_room = (rnd == 0) or (turn_cap - tool_chars >= TOOL_RESULT_MIN_CHARS)
                offer = bool(tools) and rnd < max_rounds and tool_chars < turn_cap and has_result_room
                if bool(tools) and rnd > 0 and not offer and not wrapup_notified:
                    _append_wrapup_notice(messages, _wrapup_notice(rnd >= max_rounds, max_rounds))
                    wrapup_notified = True
                    prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
                    prompt_tokens = _effective_prompt_tokens(prompt_chars, last_actual_in, last_prompt_chars)
                if rnd or recheck_round0_budget:
                    recheck_round0_budget = False
                    stop = await _budget_stop(run, cfg, prompt_chars, prompt_tokens=prompt_tokens)
                    if stop is not None:
                        error_kind, detail = "budget", stop
                        if not run.text.strip():
                            status = "error"
                        break
                reply_images_left = max(0, max_images - viewed)
                opened = sent = refused = False
                result = None
                round_start = len(run.parts)
                round_leaked = False
                leak_guard = ToolCallLeakFilter(on_text)
                wait_s = _facade_attr("first_token_limit", first_token_limit)(cfg)
                waited = False

                def _on_wait() -> None:
                    nonlocal waited
                    waited = True
                    run.waiting_reason = "Waiting for another LLM request to finish…"
                    run.emit(
                        "waiting_for_slot",
                        {"reason": run.waiting_reason},
                    )

                try:
                    async with llm_limiter.slot(
                        cfg.id,
                        cfg.max_concurrent,
                        base_url=cfg.base_url,
                        priority=llm_limiter.INTERACTIVE,
                        on_wait=_on_wait,
                    ):
                        if waited:
                            run.waiting_reason = ""
                            run.emit("waiting_for_slot", {"reason": ""})
                        # Re-check after acquiring the slot: an exclusive GPU job (ComfyUI,
                        # JoyCaption, SAM 3) may have started and unloaded Strata between
                        # tool rounds. Fail fast rather than triggering Strata `auto_load`.
                        gpu_busy = await llm_server.active_exclusive_gpu_reason_if_enabled(cfg.base_url)
                        if gpu_busy is not None:
                            provider_label = cfg.name or "The local LLM server"
                            raise ChatStreamError(
                                "gpu_busy",
                                f"{provider_label} was unloaded while {gpu_busy} is using the GPU. "
                                "Wait for it to finish and try again.",
                                opened=False,
                                refused=True,
                            )
                        client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, wait_s)
                        if client is None:
                            raise ChatStreamError("fatal", "The openai package is not installed on this server.", opened=False)
                        try:
                            # Keep `tool_choice="auto"` on the wrap-up round too: local servers
                            # (Strata/Qwen, LM Studio/Gemma) disable tool-call parsing under "none"
                            # and leak raw tags instead (Decision 25 Step 1 `--probe-wrapup`).
                            result = await _facade_attr("stream_chat", stream_chat)(
                                client, model=model, messages=messages, max_tokens=cfg.max_tokens,
                                first_token_s=wait_s, idle_s=_facade_attr("idle_limit", idle_limit)(cfg),
                                on_text=leak_guard.feed, on_open=on_open,
                                on_send=on_send, tools=tools or None, tool_choice="auto",
                            )
                        finally:
                            await client.close()
                except ChatStreamError as exc:
                    if (
                        exc.kind == "context"
                        and rnd == 0
                        and window is None
                        and tools
                        and not retried_without_tools
                        and not run.text.strip()
                    ):
                        retried_without_tools = True
                        logger.info(
                            "Analyst chat %s: round-0 context overflow with unknown window; retrying once without tools",
                            run.chat_id,
                        )
                        cfg, messages, built = await _rebuild_context_for_run(
                            run, cfg.id, model, None,
                            allow_tools=False, tools_omitted_reason="context_window",
                        )
                        tools = built.tools
                        privacy = built.privacy
                        sizing = built.sizing
                        images_ok = built.images_ok
                        has_attributes = built.has_attributes
                        has_training_runs = built.has_training_runs
                        has_attachments = built.has_attachments
                        max_rounds = sizing.max_tool_rounds
                        max_images = sizing.max_images_per_reply
                        continue
                    raise
                finally:
                    run.waiting_reason = ""
                leak_guard.flush()
                round_leaked = leak_guard.stripped > 0
                if round_leaked:
                    logger.warning(
                        "Analyst chat %s: stripped %d leaked raw tool-call block(s) (model=%s, round=%d)",
                        run.chat_id, leak_guard.stripped, model, rnd,
                    )
                calls = [c for c in result.tool_calls if c.name]
                round_text = "".join(run.parts[round_start:])
                is_tool_round = offer and calls and result.finish_reason != "length"
                is_wrapup_retry = (
                    bool(tools)
                    and (not offer)
                    and (not wrapup_refused)
                    and bool(calls)
                    and result.finish_reason != "length"
                    and not round_text.strip()
                )
                if not (is_tool_round or is_wrapup_retry):
                    break
                # Record this round's usage first (shielded so a Stop cannot cut it short).
                round_raw = max(len(round_text), leak_guard.raw_chars)
                round_actual_in = result.tokens_in
                tokens = (
                    round_actual_in if round_actual_in is not None else prompt_tokens,
                    result.tokens_out if result.tokens_out is not None
                    else estimate_tokens(round_raw + sum(len(c.arguments) for c in calls)),
                    round_actual_in is None or result.tokens_out is None,
                )
                recording = asyncio.ensure_future(
                    _facade_attr("_record_round", _record_round)(run, cfg, tokens, totals, result.tokens_cached)
                )
                try:
                    await asyncio.shield(recording)
                except asyncio.CancelledError:
                    await asyncio.wait({recording})
                    if not recording.cancelled() and recording.exception() is None:
                        opened = sent = refused = False
                        result = None
                        round_start = len(run.parts)
                        leak_guard = None
                    raise
                if round_actual_in is not None:
                    last_actual_in = round_actual_in
                    last_prompt_chars = prompt_chars
                opened = sent = refused = False
                result = None
                round_start = len(run.parts)
                leak_guard = None
                if is_wrapup_retry:
                    # Refuse stubborn wrap-up tool calls once without running or storing them.
                    messages.append({
                        "role": "assistant",
                        "content": round_text.strip() or None,
                        "tool_calls": [c.as_message_call() for c in calls],
                    })
                    for call in calls:
                        messages.append({"role": "tool", "tool_call_id": call.id, "content": WRAPUP_REFUSAL})
                    wrapup_refused = True
                    gap = True
                    continue
                assistant_msg = {
                    "role": "assistant",
                    "content": round_text.strip() or None,
                    "tool_calls": [c.as_message_call() for c in calls],
                }
                round_base_chars = prompt_chars + analyst_images.request_chars([assistant_msg], image_tokens=cfg.image_tokens)
                answers = await _facade_attr("_run_tools", _run_tools)(
                    run, rnd, calls, privacy, cfg=cfg,
                    images_ok=images_ok, images_left=reply_images_left,
                    window=window, prompt_chars=round_base_chars,
                    sizing=sizing, tool_chars=tool_chars, viewed=viewed, first_round=(rnd == 0),
                    last_actual_in=last_actual_in, last_prompt_chars=last_prompt_chars,
                    has_attributes=has_attributes, has_training_runs=has_training_runs,
                    has_attachments=has_attachments)
                messages.append(assistant_msg)
                pictures: list[dict] = []
                picture_tools: set[str] = set()
                for call, text, parts in answers:
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
                    tool_chars += len(text)
                    if parts:
                        pictures += parts
                        picture_tools.add(call.name)
                if pictures:
                    # Pixels go in a user message right after the results (ruling 7): many
                    # servers, Gemini's among them, take only text in a tool message. It stays
                    # in the request for the reply's later rounds (the user's choice of
                    # 2026-12-12), and `_request_chars` counts each image as `cfg.image_tokens * 4`.
                    # Only an image whose pixels went counts against the reply's allowance.
                    viewed += sum(1 for p in pictures if p.get("type") == "image_url")
                    if picture_tools == {"view_images"}:
                        intro = "The images from view_images, as its result said:"
                    elif picture_tools == {"view_training_samples"}:
                        intro = "The training sample images from view_training_samples, as its result said:"
                    else:
                        intro = "The images from the tool results above, as their results said:"
                    messages.append({"role": "user", "content": [
                        {"type": "text", "text": intro}, *pictures]})
                rnd += 1
                gap = True
        if status == "complete" and error_kind is None and result is not None:
            # The last call's text: earlier rounds' "Let me look." is no answer.
            answer = "".join(run.parts[round_start:])
            if result.finish_reason == "length":
                error_kind, detail = length_ending(result.tokens_in, result.tokens_out, cfg.max_tokens, window)
                if not run.text.strip():
                    status = "error"
            elif not answer.strip() and (result.tool_calls or round_leaked):
                status, error_kind = "error", "tools"
                detail = (
                    "The model kept asking for tools after its limit and wrote no answer."
                    if wrapup_notified else
                    "The model wrote only a raw tool call and no answer."
                )
            elif not answer.strip():
                status, error_kind, detail = "error", "empty", "The model sent back an empty reply."
    except ChatStreamError as exc:
        status, error_kind, detail = "error", exc.kind, scrub(str(exc), cfg.api_key)
        if exc.kind == "context":
            est_in = _effective_prompt_tokens(prompt_chars, last_actual_in, last_prompt_chars)
            detail = scrub(overflow_detail(est_in, window, str(exc)), cfg.api_key)
        opened = opened or exc.opened
        refused = exc.refused
        logger.warning("Analyst chat %s: the call failed (%s)", run.chat_id, exc.kind)
    except asyncio.CancelledError:
        if run.user_cancelled:
            status = "cancelled"
        else:
            status, error_kind, detail = "error", "interrupted", INTERRUPTED_DETAIL
    except Exception as exc:  # noqa: BLE001 — never leave a row partial
        # The message only, scrubbed: an exception's text is the one place a key could ride.
        logger.error("Analyst chat %s: unexpected failure: %s: %s", run.chat_id,
                     type(exc).__name__, scrub(str(exc), cfg.api_key))
        status, error_kind, detail = "error", "fatal", "Something went wrong in Crucible; see the log."
    finally:
        # From here on, a Stop, a delete or a shutdown waits for the store (`_stop`).
        run.ending = True
        flusher.cancel()
        await asyncio.wait({flusher})

    # The last call: recorded once the server accepted it or text arrived, or, for a billed
    # provider, once it was sent and not refused (it may have been billed). Only an HTTP
    # refusal is known to have run nothing. Tool rounds were recorded as they ended.
    last_text = "".join(run.parts[round_start:])
    last_raw = leak_guard.raw_chars if leak_guard is not None else len(last_text)
    record = opened or bool(last_text) or last_raw > 0 or (cfg.billed and sent and not refused)
    tokens_in = result.tokens_in if result is not None else None
    tokens_out = result.tokens_out if result is not None else None
    cached = result.tokens_cached if result is not None else None
    estimated = tokens_in is None or tokens_out is None
    if record:
        fallback_in = _effective_prompt_tokens(prompt_chars, last_actual_in, last_prompt_chars)
        tokens_in = tokens_in if tokens_in is not None else fallback_in
        tokens_out = tokens_out if tokens_out is not None else estimate_tokens(max(len(last_text), last_raw))
    try:
        # Shielded: nothing that cancels this task can leave the row `partial` and the
        # listeners waiting. `_stop` no longer cancels once `ending` is set.
        await asyncio.shield(_facade_attr("_finish", _finish)(
            run, cfg, status, error_kind, detail, tokens_in, tokens_out, estimated, record, totals,
            cached=cached))
    except Exception:  # noqa: BLE001 — the store failed: still end the run for its listeners
        logger.error("Analyst chat %s: could not store the reply", run.chat_id, exc_info=True)
        await _finish_failed(run)
    finally:
        _runs.pop(run.message_id, None)

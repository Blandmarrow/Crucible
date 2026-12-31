from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models.chat import Chat
from backend.models.openai_provider import OpenAIProvider
from backend.services import context_window, llm_limiter, llm_server, model_probes
from backend.services.threshold_service import get_thresholds
from backend.schemas.openai_provider import (
    ContextWindowOut,
    LocalServerRuntimeOut,
    LocalSlotWaitOut,
    LogprobsProbeOut,
    OpenAIProviderCreate,
    OpenAIProviderOut,
    OpenAIProviderUpdate,
    ProbeAllOut,
    ProbeAllRequest,
    ProviderRuntimeStatusOut,
    ToolProbeOut,
    ToolProbeRequest,
    UrgentGpuStatusOut,
    VisionProbeOut,
    _is_remote,
    provider_is_billed,
)

router = APIRouter(prefix="/providers", tags=["providers"])


@router.get("/runtime-status", response_model=ProviderRuntimeStatusOut)
async def get_runtime_status(db: AsyncSession = Depends(get_db)):
    """Live provider-agnostic local GPU handoff & slot-wait snapshot (zero remote probes)."""
    thresholds = await get_thresholds(db)
    handoff_on = bool(thresholds.llm_gpu_handoff)

    result = await db.execute(select(OpenAIProvider).order_by(OpenAIProvider.created_at))
    all_rows = result.scalars().all()
    local_rows = [r for r in all_rows if not _is_remote(r.base_url)]
    has_local = bool(local_rows)

    server_snap = llm_server.get_runtime_snapshot()
    slot_snap = llm_limiter.get_local_slot_snapshot()

    tracked_by_root = {s["root_key"]: s for s in server_snap["servers"]}
    servers_out: list[LocalServerRuntimeOut] = []
    seen_roots: set[str] = set()

    for row in local_rows:
        root = llm_server.canonical_local_root(row.base_url)
        if root in seen_roots:
            continue
        seen_roots.add(root)
        st = tracked_by_root.get(root)
        mode = st["mode"] if (handoff_on and st) else "full"
        servers_out.append(
            LocalServerRuntimeOut(
                label=row.name,
                base_url=row.base_url,
                mode=mode,
                reserve_mib=st["reserve_mib"] if (handoff_on and st) else None,
                unloading_reason=st["unloading_reason"] if (handoff_on and st) else "",
            )
        )

    if handoff_on:
        for root, st in tracked_by_root.items():
            if root in seen_roots:
                continue
            servers_out.append(
                LocalServerRuntimeOut(
                    label=st["label"] or "Local LLM",
                    base_url=st["base_url"],
                    mode=st["mode"],
                    reserve_mib=st["reserve_mib"],
                    unloading_reason=st["unloading_reason"],
                )
            )

    exclusive_holds = list(server_snap["exclusive_holds"]) if handoff_on else []
    gpu_claims = list(server_snap["gpu_claims"]) if handoff_on else []

    urgent: UrgentGpuStatusOut | None = None
    if handoff_on:
        unloading_srv = next((s for s in servers_out if s.mode == "unloading"), None)
        unloaded_srv = next((s for s in servers_out if s.mode == "unloaded"), None)
        if unloading_srv is not None:
            reason = (exclusive_holds[0] if exclusive_holds else None) or unloading_srv.unloading_reason or "GPU job"
            urgent = UrgentGpuStatusOut(kind="gpu_busy", label=f"GPU busy · {reason}")
        elif exclusive_holds and (unloaded_srv is not None or has_local):
            urgent = UrgentGpuStatusOut(kind="gpu_busy", label=f"GPU busy · {exclusive_holds[0]}")

    if urgent is None and (slot_snap["waiting_interactive"] > 0 or slot_snap["draining"]):
        urgent = UrgentGpuStatusOut(kind="slot_wait", label="Waiting for LLM slot")

    return ProviderRuntimeStatusOut(
        handoff_enabled=handoff_on,
        has_local_providers=has_local,
        exclusive_holds=exclusive_holds,
        gpu_claims=gpu_claims,
        servers=servers_out,
        local_slot_wait=LocalSlotWaitOut(**slot_snap),
        urgent_status=urgent,
    )


@router.get("/", response_model=list[OpenAIProviderOut])
async def list_providers(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(OpenAIProvider).order_by(OpenAIProvider.created_at))
    rows = result.scalars().all()
    return [OpenAIProviderOut.from_orm_row(r) for r in rows]


@router.post("/", response_model=OpenAIProviderOut, status_code=201)
async def create_provider(body: OpenAIProviderCreate, db: AsyncSession = Depends(get_db)):
    existing = await db.execute(select(OpenAIProvider).where(OpenAIProvider.name == body.name))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail=f"Provider named '{body.name}' already exists")
    # Splatted, not an explicit field list: the old list omitted `max_tokens`, so a
    # POST carrying one silently stored the default and needed a follow-up PATCH.
    # OpenAIProviderCreate's fields map 1:1 onto the model's non-generated columns.
    row = OpenAIProvider(**body.model_dump())
    row.analyst_privacy = row.analyst_privacy or None  # {} is no override
    db.add(row)
    await db.commit()
    await db.refresh(row)
    llm_limiter.sync_provider(row.id, row.base_url, row.max_concurrent)
    return OpenAIProviderOut.from_orm_row(row)


@router.patch("/{provider_id}", response_model=OpenAIProviderOut)
async def update_provider(provider_id: str, body: OpenAIProviderUpdate, db: AsyncSession = Depends(get_db)):
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    data = body.model_dump(exclude_none=True)
    if data.pop("analyst_privacy_reset", False) or data.get("analyst_privacy") == {}:
        row.analyst_privacy = None
        data.pop("analyst_privacy", None)
    if data.get("context_tokens") == 0:
        # 0 is "detect it again": exclude_none could not carry a None this far.
        data["context_tokens"] = None
    was = (row.base_url, provider_is_billed(row))
    old_api_key = row.api_key or ""
    for field, value in data.items():
        setattr(row, field, value)
    if (row.base_url, provider_is_billed(row)) != was:
        # A chat's own privacy toggles were chosen for this provider as it was. A new
        # server, or a change in whether it bills, must not inherit "send everything".
        await db.execute(update(Chat).where(Chat.provider_id == row.id).values(privacy=None))
        # The probes' verdicts were for that server too (services/tool_probe.py).
        row.tools_probe = None
        row.logprobs_probe = None
        row.vision_probe = None
        if "analyst_privacy" not in data:
            # The provider's own override was the user's word about the old server too.
            # One sent with this same change is about the new one, and stays.
            row.analyst_privacy = None
    elif (row.api_key or "") != old_api_key:
        # A new API key may fix a bad-key 400 or point at a different account; clear stored
        # probe verdicts while keeping each chat's privacy choices intact.
        row.tools_probe = None
        row.logprobs_probe = None
        row.vision_probe = None
    if row.base_url != was[0] and body.send_images is None:
        # The switch was the user's word about the old server; a new address follows
        # the URL again, so a remote server never inherits "send images".
        row.send_images = None
    if row.base_url != was[0] and body.context_tokens is None:
        # A typed context size described the old server's model, like `send_images`.
        row.context_tokens = None
    await db.commit()
    # The shared limit in use, if any, takes the new size/server root now (services/llm_limiter.py).
    llm_limiter.sync_provider(row.id, row.base_url, row.max_concurrent, old_base_url=was[0])
    # A cached context size may describe the old address or the old typed value.
    context_window.forget(row.id)
    model_probes.clear_chat_holdoff(row.id)
    await db.refresh(row)
    return OpenAIProviderOut.from_orm_row(row)


@router.post("/{provider_id}/probe-tools", response_model=ToolProbeOut)
async def probe_tools(provider_id: str, body: ToolProbeRequest, db: AsyncSession = Depends(get_db)):
    """Check whether a model handles tool calls, and store the verdict (M12 phase 3b).
    A real call, so it can take a while and, on a billed provider, costs tokens."""
    return await model_probes.run_manual_probe(db, provider_id, body.model, "tools")


@router.post("/{provider_id}/probe-logprobs", response_model=LogprobsProbeOut)
async def probe_logprobs(provider_id: str, body: ToolProbeRequest, db: AsyncSession = Depends(get_db)):
    """Check whether a model returns usable yes/no logprobs for an image, and store the
    verdict (M12 phase 5b). Sends a small image, so it needs the provider's send-images
    switch on (409 otherwise)."""
    return await model_probes.run_manual_probe(db, provider_id, body.model, "logprobs")


@router.post("/{provider_id}/probe-vision", response_model=VisionProbeOut)
async def probe_vision(provider_id: str, body: ToolProbeRequest, db: AsyncSession = Depends(get_db)):
    """Check whether a model sees images, and store the verdict (M12 batch F1). Sends a
    small image, so it needs the provider's send-images switch on (409 otherwise)."""
    return await model_probes.run_manual_probe(db, provider_id, body.model, "vision")


@router.post("/{provider_id}/probe-all", response_model=ProbeAllOut)
async def probe_all(provider_id: str, body: ProbeAllRequest, db: AsyncSession = Depends(get_db)):
    """Run all applicable missing capability checks (tools, plus vision and logprobs when
    Send images is on) for one model in one request. Returns HTTP 200 with per-check
    outcomes (`inconclusive` for checks that could not finish); returns 404/409/422 for
    request-level refusals."""
    return await model_probes.probe_all(
        db, provider_id, body.model, force=body.force, kinds=body.kinds,
    )


@router.get("/{provider_id}/context-window", response_model=ContextWindowOut)
async def get_context_window(provider_id: str, model: str | None = None, db: AsyncSession = Depends(get_db)):
    """How many tokens one request to `model` (default: the provider's default model) may
    hold: the typed size, else what the server reports. Metadata only; never loads a
    model. See services/context_window.py."""
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    name = (model or row.default_model or "").strip()
    found = await context_window.detect(row, name or None)
    return ContextWindowOut(model=name, tokens=found.tokens, source=found.source, detail=found.detail)


@router.get("/{provider_id}/models")
async def fetch_provider_models(provider_id: str, db: AsyncSession = Depends(get_db)):
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider not found")

    import asyncio

    def _list_models(base_url: str, api_key: str) -> list[str]:
        try:
            from openai import OpenAI
            # max_retries=0 so this never-raises probe cannot spend 15 s on a 5 s timeout.
            client = OpenAI(base_url=base_url, api_key=api_key or "no-key", timeout=5.0, max_retries=0)
            result = client.models.list()
            return sorted(m.id for m in result.data)
        except Exception:
            return []

    loop = asyncio.get_running_loop()
    ids = await loop.run_in_executor(None, _list_models, row.base_url, row.api_key)
    return {"models": ids}


@router.delete("/{provider_id}", status_code=204)
async def delete_provider(provider_id: str, db: AsyncSession = Depends(get_db)):
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    base_url = row.base_url
    await db.delete(row)
    await db.commit()
    llm_limiter.forget_provider(provider_id, base_url=base_url)
    model_probes.clear_chat_holdoff(provider_id)

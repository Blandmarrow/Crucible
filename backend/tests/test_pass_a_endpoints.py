"""Tests for M13 UI Placement Pass A backend endpoints:

- `GET /api/v1/datasets/{dataset_id}/plans` and `GET /api/v1/plans`
- `GET /api/v1/datasets/{dataset_id}/exports`
- `GET /api/v1/providers/runtime-status`
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json

from backend.models import (
    AnalystPlan,
    AnalystPlanStep,
    BackgroundJob,
    ChatImageSet,
    ChatImageSetMember,
    DatasetExport,
)
from backend.services import llm_limiter, llm_server
from backend.services.export_service import EXPORT_SIDECAR_FILENAME
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job


def test_dataset_and_global_plans_list_endpoints(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds1 = await env.create_dataset("alpha-ds")
            ds2 = await env.create_dataset("beta-ds")

            prov_r = await env.client.post(
                f"{API}/providers/",
                json={"name": "Local Box", "base_url": "http://127.0.0.1:1234/v1", "default_model": "qwen3"},
            )
            assert prov_r.status_code == 201, prov_r.text
            prov_id = prov_r.json()["id"]

            chat1 = (await env.client.post(f"{API}/datasets/{ds1['id']}/chats", json={"title": "Curation run"})).json()
            chat2 = (await env.client.post(f"{API}/datasets/{ds2['id']}/chats", json={"title": "Other ds chat"})).json()

            now = datetime.utcnow()
            async with env.Session() as db:
                p_old = AnalystPlan(
                    chat_id=chat1["id"],
                    dataset_id=ds1["id"],
                    title="First pass",
                    goal="Score images",
                    status="completed",
                    provider_id=prov_id,
                    model="qwen3",
                    created_at=now - timedelta(minutes=10),
                )
                p_paused = AnalystPlan(
                    chat_id=chat1["id"],
                    dataset_id=ds1["id"],
                    title="Calibration pass",
                    goal="Tag attributes",
                    status="awaiting_calibration",
                    provider_id=prov_id,
                    model="qwen3",
                    pause_reason="Calibration ready for review",
                    created_at=now - timedelta(minutes=2),
                )
                p_other = AnalystPlan(
                    chat_id=chat2["id"],
                    dataset_id=ds2["id"],
                    title="Beta plan",
                    goal="Audit",
                    status="running",
                    provider_id=prov_id,
                    model="qwen3",
                    created_at=now - timedelta(minutes=1),
                )
                db.add_all([p_old, p_paused, p_other])
                await db.flush()
                db.add(
                    AnalystPlanStep(
                        plan_id=p_paused.id,
                        step_index=0,
                        kind="tag_attributes",
                        tier=0,
                        title="Tag lighting",
                        status="awaiting_calibration",
                    )
                )
                await db.commit()

            # 404 on missing dataset
            r404 = await env.client.get(f"{API}/datasets/missing-ds/plans")
            assert r404.status_code == 404

            # 400 on unknown or comma-only status
            r400 = await env.client.get(f"{API}/datasets/{ds1['id']}/plans", params={"status": "not_a_status"})
            assert r400.status_code == 400
            r400_commas = await env.client.get(f"{API}/datasets/{ds1['id']}/plans", params={"status": ",,,"})
            assert r400_commas.status_code == 400

            # Dataset-scoped list: newest first, enriched with chat/provider/dataset names
            r_ds1 = await env.client.get(f"{API}/datasets/{ds1['id']}/plans")
            assert r_ds1.status_code == 200, r_ds1.text
            rows = r_ds1.json()
            assert [row["title"] for row in rows] == ["Calibration pass", "First pass"]
            assert rows[0]["chat_title"] == "Curation run"
            assert rows[0]["provider_name"] == "Local Box"
            assert rows[0]["dataset_name"] == "alpha-ds"
            assert len(rows[0]["steps"]) == 1

            # Global list with comma-separated active/paused status filter
            r_active = await env.client.get(
                f"{API}/plans",
                params={"status": "running,awaiting_calibration"},
            )
            assert r_active.status_code == 200, r_active.text
            active_rows = r_active.json()
            assert [row["title"] for row in active_rows] == ["Beta plan", "Calibration pass"]

            # Global list filtered by dataset_id
            r_filtered = await env.client.get(
                f"{API}/plans",
                params={"dataset_id": ds2["id"]},
            )
            assert r_filtered.status_code == 200
            assert [row["title"] for row in r_filtered.json()] == ["Beta plan"]

    run(scenario())


def test_dataset_exports_list_provenance_and_sidecar_states(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("exports-ds")
            img_a = await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))
            img_b = await upload_image(env, ds["id"], "b.png", png_bytes((40, 50, 60)))
            await env.client.put(f"{API}/captions/image/{img_a['id']}", json={"caption_text": "alpha"})
            await env.client.put(f"{API}/captions/image/{img_b['id']}", json={"caption_text": "beta"})

            # Enable versioning and take a named snapshot so the export links cleanly to it
            r_set = await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
            assert r_set.status_code == 200
            r_snap = await env.client.post(f"{API}/datasets/{ds['id']}/versions", json={"name": "v1-clean"})
            assert r_snap.status_code == 200, r_snap.text
            snap_body = r_snap.json()
            if "job_id" in snap_body:
                snap_job = await wait_for_job(env, snap_body["job_id"])
                assert snap_job["status"] == "completed", snap_job
                snap_id = snap_job["result_data"]["version_id"]
            else:
                snap_id = snap_body["id"]

            # Create a fixed image set for the first export
            async with env.Session() as db:
                iset = ChatImageSet(
                    dataset_id=ds["id"],
                    kind="quota",
                    recipe={"target_total": 1},
                    privacy_categories=[],
                    member_count=1,
                )
                db.add(iset)
                await db.flush()
                db.add(ChatImageSetMember(set_id=iset.id, image_id=img_a["id"], part="keep", rank=0))
                await db.commit()
                set_id = iset.id

            # 1) Plain export with image set -> sidecar ok, clean snapshot
            out1 = tmp_path / "exp_plain_1"
            r1 = await env.client.post(
                f"{API}/export/plain",
                json={
                    "dataset_id": ds["id"],
                    "output_dir": str(out1),
                    "image_set": set_id,
                    "image_set_part": "keep",
                },
            )
            assert r1.status_code == 200, r1.text
            job1 = await wait_for_job(env, r1.json()["job_id"])
            assert job1["status"] == "completed", job1
            exp1_id = job1["result_data"]["export_id"]

            # Edit caption so dataset becomes dirty before second export
            await env.client.put(f"{API}/captions/image/{img_b['id']}", json={"caption_text": "beta-edited"})

            # 2) AI-Toolkit export -> dirty snapshot, then mark sidecar stale
            out2 = tmp_path / "exp_ait_2"
            r2 = await env.client.post(
                f"{API}/export/aitoolkit",
                json={"dataset_id": ds["id"], "output_dir": str(out2), "concept_name": "hero"},
            )
            assert r2.status_code == 200, r2.text
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            exp2_id = job2["result_data"]["export_id"]

            sidecar2 = out2 / "hero" / EXPORT_SIDECAR_FILENAME
            doc2 = json.loads(sidecar2.read_text(encoding="utf-8"))
            doc2["stale"] = True
            sidecar2.write_text(json.dumps(doc2), encoding="utf-8")

            # 3) Synthetic row pointing to a removed folder + job provenance_warning
            async with env.Session() as db:
                warn_job = BackgroundJob(
                    job_type="export",
                    dataset_id=ds["id"],
                    status="completed",
                    result_data={"provenance_warning": "Disk warning test"},
                )
                db.add(warn_job)
                await db.flush()
                exp3 = DatasetExport(
                    dataset_id=ds["id"],
                    version_id=None,
                    version_dirty=None,
                    job_id=warn_job.id,
                    export_kind="kohya",
                    output_dir=str(tmp_path / "does_not_exist"),
                    image_count=2,
                    image_ids=[img_a["id"], img_b["id"]],
                    config_json={},
                    created_at=datetime.utcnow() + timedelta(seconds=5),
                )
                db.add(exp3)
                await db.commit()
                exp3_id = exp3.id

            # 404 on unknown dataset
            assert (await env.client.get(f"{API}/datasets/no-such-ds/exports")).status_code == 404

            r_list = await env.client.get(f"{API}/datasets/{ds['id']}/exports")
            assert r_list.status_code == 200, r_list.text
            items = r_list.json()
            assert [it["id"] for it in items] == [exp3_id, exp2_id, exp1_id]

            # Compact payload: image_ids must be omitted
            for it in items:
                assert "image_ids" not in it

            # Row 3 (missing folder + provenance_warning)
            assert items[0]["sidecar_status"] == "missing"
            assert items[0]["provenance_warning"] == "Disk warning test"
            assert items[0]["version_id"] is None

            # Row 2 (stale sidecar + dirty snapshot)
            assert items[1]["export_kind"] == "aitoolkit"
            assert items[1]["sidecar_status"] == "stale"
            assert items[1]["version_id"] == snap_id
            assert items[1]["version_name"] == "v1-clean"
            assert items[1]["version_dirty"] is True

            # Row 1 (ok sidecar + clean snapshot + image set label)
            assert items[2]["export_kind"] == "plain"
            assert items[2]["sidecar_status"] == "ok"
            assert items[2]["version_dirty"] is False
            assert items[2]["image_set_id"] == set_id
            assert items[2]["image_set_part"] == "keep"
            assert items[2]["image_set_label"] is not None

            # Limit param works
            r_lim = await env.client.get(f"{API}/datasets/{ds['id']}/exports", params={"limit": 1})
            assert r_lim.status_code == 200
            assert len(r_lim.json()) == 1

    run(scenario())


def test_provider_runtime_status_handoff_and_slot_wait(tmp_path):
    async def scenario():
        llm_server.reset_state_for_tests()
        try:
            async with api_env(tmp_path) as env:
                # 1) Remote-only provider: urgent_status stays None even when handoff is on
                r_rem = await env.client.post(
                    f"{API}/providers/",
                    json={"name": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "default_model": "gpt-4o-mini"},
                )
                assert r_rem.status_code == 201
                rem_id = r_rem.json()["id"]

                await env.client.patch(f"{API}/settings/thresholds", json={"llm_gpu_handoff": True})

                # Remote slot wait must NEVER trigger urgent_status
                async with llm_limiter.slot(rem_id, 1, base_url="https://openrouter.ai/api/v1"):
                    waiter_task = asyncio.create_task(
                        _hold_slot_briefly(rem_id, "https://openrouter.ai/api/v1", priority=llm_limiter.INTERACTIVE)
                    )
                    await asyncio.sleep(0.05)
                    st_remote = (await env.client.get(f"{API}/providers/runtime-status")).json()
                    assert st_remote["has_local_providers"] is False
                    assert st_remote["urgent_status"] is None
                    waiter_task.cancel()
                    try:
                        await waiter_task
                    except asyncio.CancelledError:
                        pass

                # 2) Add local provider -> idle initially
                r_loc = await env.client.post(
                    f"{API}/providers/",
                    json={"name": "LM Studio", "base_url": "http://localhost:1234/v1", "default_model": "qwen3"},
                )
                assert r_loc.status_code == 201
                loc_id = r_loc.json()["id"]

                st_idle = (await env.client.get(f"{API}/providers/runtime-status")).json()
                assert st_idle["handoff_enabled"] is True
                assert st_idle["has_local_providers"] is True
                assert st_idle["urgent_status"] is None
                assert st_idle["servers"][0]["label"] == "LM Studio"
                assert st_idle["servers"][0]["mode"] == "full"

                # 3) Local interactive slot wait -> urgent_status = slot_wait
                async with llm_limiter.slot(loc_id, 1, base_url="http://localhost:1234/v1"):
                    waiter_task = asyncio.create_task(
                        _hold_slot_briefly(loc_id, "http://localhost:1234/v1", priority=llm_limiter.INTERACTIVE)
                    )
                    await asyncio.sleep(0.05)
                    st_wait = (await env.client.get(f"{API}/providers/runtime-status")).json()
                    assert st_wait["urgent_status"] == {
                        "kind": "slot_wait",
                        "label": "Waiting for LLM slot",
                    }
                    waiter_task.cancel()
                    try:
                        await waiter_task
                    except asyncio.CancelledError:
                        pass

                # 4) Exclusive GPU hold surfaces gpu_busy for any local provider (e.g. LM Studio)
                hold_tok = llm_server.acquire_exclusive_hold("ComfyUI generation")
                try:
                    st_busy_any_local = (await env.client.get(f"{API}/providers/runtime-status")).json()
                    assert st_busy_any_local["urgent_status"] == {
                        "kind": "gpu_busy",
                        "label": "GPU busy · ComfyUI generation",
                    }

                    llm_server._set_server_state(
                        "http://localhost:1234/v1", "unloaded", label="LM Studio"
                    )
                    st_busy = (await env.client.get(f"{API}/providers/runtime-status")).json()
                    assert st_busy["urgent_status"] == {
                        "kind": "gpu_busy",
                        "label": "GPU busy · ComfyUI generation",
                    }
                    assert st_busy["servers"][0]["mode"] == "unloaded"

                    # Disabling handoff clears urgent_status even if hold exists
                    await env.client.patch(f"{API}/settings/thresholds", json={"llm_gpu_handoff": False})
                    st_off = (await env.client.get(f"{API}/providers/runtime-status")).json()
                    assert st_off["handoff_enabled"] is False
                    assert st_off["urgent_status"] is None
                finally:
                    llm_server.release_exclusive_hold(hold_tok)
        finally:
            llm_server.reset_state_for_tests()

    run(scenario())


async def _hold_slot_briefly(provider_id: str, base_url: str, *, priority: int) -> None:
    async with llm_limiter.slot(provider_id, 1, base_url=base_url, priority=priority):
        await asyncio.sleep(0.1)

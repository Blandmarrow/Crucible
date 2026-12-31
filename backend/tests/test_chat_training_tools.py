"""End-to-end chat loop tests for M14 Phase 5b analyst training tools against `fake_llm`:
0-run zero overhead, `Also here:` count cue, `list_training_runs` / `compare_training_runs` /
`get_guide("training")` / `view_training_samples` (`1x1` and `sheet_2x2`), history withholding
when `Images` is turned off, shared `max_images_per_reply` budget with `view_images`, and
`include_nearest_neighbor=True` recording dataset culprit `[[image:N]]` in `ChatToolCall.images`."""
from __future__ import annotations

import base64
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image as PilImage
from sqlalchemy import select

from backend.models import (
    AnalystPlan,
    ChatMessage,
    ChatToolCall,
    Dataset,
    OpenAIProvider,
    TrainingCheckpoint,
    TrainingRun,
    TrainingSample,
)
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import chat_runner
from backend.services.analyst_context import WITHHELD_REPLY
from backend.services.training.storage import ensure_run_samples_dir
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.fake_llm import Reply, ToolCall
from backend.tests.test_chat_send import SECRET, _events

ALL_ON = {c: True for c in PRIVACY_CATEGORIES}
COLOURS = [(220, 20, 20), (20, 200, 20), (20, 20, 220), (220, 200, 20)]


def _call(name: str, arguments: dict | str = "{}") -> Reply:
    arg_str = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return Reply(text="", finish_reason="tool_calls", tool_calls=[ToolCall(name, arg_str)])


async def _setup_chat(env, *, name: str = "train-chat", images: int = 4, privacy: dict | None = None):
    ds = await env.create_dataset(name)
    img_ids: list[str] = []
    for i in range(images):
        row = await upload_image(
            env, ds["id"], name=f"train_img_{i:02d}.png", data=png_bytes(COLOURS[i % 4], size=(320, 240)),
        )
        img_ids.append(row["id"])
    body = {
        "name": name,
        "base_url": "http://localhost:9/v1",
        "api_key": SECRET,
        "default_model": "fake-chat",
        "max_tokens": 256,
        "max_image_px": 256,
    }
    prov = (await env.client.post(f"{API}/providers/", json=body)).json()
    assert (await env.client.post(f"{API}/providers/{prov['id']}/probe-tools", json={})).json()["ok"]
    assert (await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})).json()["ok"]
    chat_id = (await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]})).json()["id"]
    if privacy is not None:
        assert (await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": privacy})).status_code == 200
    return ds, prov, chat_id, img_ids


async def _seed_runs(env, ds_id: str, live_img_ids: list[str]) -> dict:
    """Seed two training runs with 4 samples on run 1 (one flagged) and 1 sample on run 2."""
    t0 = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc).replace(tzinfo=None)
    t1 = t0 + timedelta(hours=1)
    async with env.Session() as db:
        ds_row = await db.get(Dataset, ds_id)
        ds_folder = Path(ds_row.folder_path)

        r1 = TrainingRun(
            dataset_id=ds_id,
            name="LoRA v1",
            trainer="aitoolkit",
            status="completed",
            base_model="black-forest-labs/FLUX.1-dev",
            base_model_arch="flux",
            notes="Baseline 16-rank run",
            parsed_hyperparams_json={
                "network": {"linear": 16},
                "train": {"steps": 1000, "lr": 1e-4},
                "trigger_word": "mytrigger",
                "sample": {"prompts": ["a portrait in studio lighting"]},
            },
            dataset_summary_json={"numbers": {"source": "live", "image_count": len(live_img_ids)}},
            loss_summary_json={"min_loss": 0.16, "min_loss_step": 800, "final_loss": 0.19, "total_steps": 50},
            memorization_checked_at=t0,
            memorization_corpus_source="live",
            memorization_corpus_count=len(live_img_ids),
            memorization_corpus_embedded=len(live_img_ids),
            memorization_threshold=0.92,
            memorization_flagged_count=1,
            created_at=t0,
            updated_at=t0,
        )
        db.add(r1)
        await db.flush()

        r2 = TrainingRun(
            dataset_id=ds_id,
            parent_run_id=r1.id,
            name="LoRA v2",
            trainer="aitoolkit",
            status="completed",
            base_model="black-forest-labs/FLUX.1-dev",
            base_model_arch="flux",
            notes="Lower lr and rank 32",
            parsed_hyperparams_json={
                "network": {"linear": 32},
                "train": {"steps": 1000, "lr": 5e-5},
                "trigger_word": "mytrigger",
                "sample": {"prompts": ["a portrait in studio lighting"]},
            },
            dataset_summary_json={"numbers": {"source": "live", "image_count": len(live_img_ids)}},
            loss_summary_json={"min_loss": 0.13, "min_loss_step": 900, "final_loss": 0.15, "total_steps": 50},
            created_at=t1,
            updated_at=t1,
        )
        db.add(r2)
        await db.flush()

        sdir1 = ensure_run_samples_dir(ds_folder, r1.id)
        for idx, step in enumerate((250, 500, 750, 1000)):
            ck = TrainingCheckpoint(run_id=r1.id, step=step, loss_mean=round(0.4 - idx * 0.06, 3))
            db.add(ck)
            await db.flush()
            fname = f"step_{step:09d}_000.png"
            (sdir1 / fname).write_bytes(png_bytes(COLOURS[idx % 4], size=(320, 240)))
            db.add(TrainingSample(
                run_id=r1.id,
                checkpoint_id=ck.id,
                step=step,
                prompt_index=0,
                prompt_text="a portrait in studio lighting",
                seed=42,
                rel_path=f".training_runs/{r1.id}/samples/{fname}",
                source_filename=f"src_{step}.png",
                width=320,
                height=240,
                nn_image_id=live_img_ids[0] if step == 1000 else live_img_ids[1],
                nn_cosine=0.96 if step == 1000 else 0.72,
                nn_flagged=(step == 1000),
            ))

        sdir2 = ensure_run_samples_dir(ds_folder, r2.id)
        ck2 = TrainingCheckpoint(run_id=r2.id, step=500, loss_mean=0.22)
        db.add(ck2)
        await db.flush()
        (sdir2 / "step_000000500_000.png").write_bytes(png_bytes(COLOURS[2], size=(320, 240)))
        db.add(TrainingSample(
            run_id=r2.id,
            checkpoint_id=ck2.id,
            step=500,
            prompt_index=0,
            prompt_text="a portrait in studio lighting",
            seed=42,
            rel_path=f".training_runs/{r2.id}/samples/step_000000500_000.png",
            source_filename="v2_500.png",
            width=320,
            height=240,
        ))
        await db.commit()
        return {"r1_id": r1.id, "r2_id": r2.id}


async def _send(env, chat_id: str, content: str):
    r = await env.client.post(f"{API}/chats/{chat_id}/messages", json={"content": content})
    assert r.status_code == 200, r.text
    return _events(r.text)


def _chat_requests(fake) -> list[dict]:
    return [
        q["json"] for q in fake.requests
        if q["path"].endswith("/chat/completions")
        and (q["json"].get("messages") or [{}])[0].get("role") == "system"
    ]


def _offered(req: dict) -> list[str]:
    return [t["function"]["name"] for t in req.get("tools") or []]


def _image_parts(req: dict) -> list[dict]:
    return [
        p for m in req["messages"] if isinstance(m.get("content"), list)
        for p in m["content"] if p.get("type") == "image_url"
    ]


def _decode_image(part: dict) -> tuple[str, tuple[int, int]]:
    data = base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
    with PilImage.open(io.BytesIO(data)) as im:
        return (im.format or "").upper(), im.size


async def _calls(env) -> list[ChatToolCall]:
    async with env.Session() as db:
        return list((await db.execute(select(ChatToolCall).order_by(ChatToolCall.id))).scalars())


def test_zero_training_runs_adds_zero_tools_guide_or_cue(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id, _imgs = await _setup_chat(env, name="zero-runs")
            await _send(env, chat_id, "How is my dataset looking?")
            req = _chat_requests(fake_llm)[-1]
            tools = _offered(req)
            assert not ({"list_training_runs", "compare_training_runs", "view_training_samples"} & set(tools))
            guide = next(t for t in req["tools"] if t["function"]["name"] == "get_guide")
            assert "training" not in guide["function"]["parameters"]["properties"]["topic"]["enum"]
            sys_prompt = req["messages"][0]["content"]
            assert "training run" not in sys_prompt.lower()

    run(scenario())


def test_training_tools_end_to_end_and_view_1x1(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, imgs = await _setup_chat(env, name="runs-1x1")
            runs = await _seed_runs(env, ds["id"], imgs)

            fake_llm.replies.extend([
                _call("get_guide", {"topic": "training"}),
                _call("list_training_runs", {}),
                _call("compare_training_runs", {"run_id": runs["r2_id"], "other_run_id": runs["r1_id"]}),
                _call("view_training_samples", {"run_id": runs["r1_id"], "limit": 2, "batch_mode": "1x1"}),
                Reply(text="LoRA v2 reduced loss and the samples look cleaner."),
            ])
            events = await _send(env, chat_id, "Compare my training runs and inspect samples.")
            final = events[-1][1]
            assert final["status"] == "complete", final

            reqs = _chat_requests(fake_llm)
            first_req, last_req = reqs[0], reqs[-1]
            assert {"list_training_runs", "compare_training_runs", "view_training_samples"} <= set(_offered(first_req))
            guide = next(t for t in first_req["tools"] if t["function"]["name"] == "get_guide")
            assert "training" in guide["function"]["parameters"]["properties"]["topic"]["enum"]
            assert "2 training runs" in first_req["messages"][0]["content"]

            # The follow-up user message carries the training samples header and 2 real JPEG parts.
            pictures_msg = last_req["messages"][-1]
            assert pictures_msg["role"] == "user" and isinstance(pictures_msg["content"], list)
            assert pictures_msg["content"][0] == {
                "type": "text",
                "text": "The training sample images from view_training_samples, as its result said:",
            }
            img_parts = _image_parts(last_req)
            assert len(img_parts) == 2
            for part in img_parts:
                fmt, size = _decode_image(part)
                assert fmt == "JPEG" and max(size) <= 256

            calls = await _calls(env)
            assert [c.name for c in calls] == [
                "get_guide", "list_training_runs", "compare_training_runs", "view_training_samples",
            ]
            assert all(c.status == "ok" for c in calls), [(c.name, c.result_text) for c in calls]
            assert "images" in calls[3].categories
            assert calls[3].images is None

            async with env.Session() as db:
                reply = await db.get(ChatMessage, final["id"])
                img_cat = reply.context_manifest["categories"]["images"]
            assert img_cat["sent"] is True and img_cat["items"] == 2

    run(scenario())


def test_view_training_samples_sheet_2x2_in_chat(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, imgs = await _setup_chat(env, name="runs-sheet")
            runs = await _seed_runs(env, ds["id"], imgs)

            fake_llm.replies.extend([
                _call("view_training_samples", {"run_id": runs["r1_id"], "limit": 4, "batch_mode": "sheet_2x2"}),
                Reply(text="Progression from step 250 to 1000 looks consistent."),
            ])
            final = (await _send(env, chat_id, "Show me a 2x2 progression sheet."))[-1][1]
            assert final["status"] == "complete", final

            last_req = _chat_requests(fake_llm)[-1]
            img_parts = _image_parts(last_req)
            assert len(img_parts) == 1
            fmt, size = _decode_image(img_parts[0])
            assert fmt == "JPEG" and max(size) <= 256
            text_parts = "\n".join(
                p["text"] for p in last_req["messages"][-1]["content"] if p.get("type") == "text"
            )
            assert "A1" in text_parts and "B1" in text_parts and "A2" in text_parts and "B2" in text_parts

            async with env.Session() as db:
                reply = await db.get(ChatMessage, final["id"])
                img_cat = reply.context_manifest["categories"]["images"]
            assert img_cat["sent"] is True and img_cat["items"] == 1

    run(scenario())


def test_images_off_withholds_reply_that_viewed_training_samples(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, imgs = await _setup_chat(env, name="runs-withhold")
            runs = await _seed_runs(env, ds["id"], imgs)

            fake_llm.replies.extend([
                _call("view_training_samples", {"run_id": runs["r1_id"], "limit": 1, "batch_mode": "1x1"}),
                Reply(text="Sample step 250 shows crisp studio lighting."),
            ])
            await _send(env, chat_id, "Look at a sample.")

            # Disable Images on the chat; next turn must withhold the earlier reply and hide the vision tool.
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {**ALL_ON, "images": False}})
            assert r.status_code == 200, r.text
            await _send(env, chat_id, "Continue without images.")

            last_req = _chat_requests(fake_llm)[-1]
            assert "view_training_samples" not in _offered(last_req)
            contents = [m["content"] for m in last_req["messages"]]
            assert WITHHELD_REPLY in contents
            assert not any("crisp studio lighting" in str(c) for c in contents)

    run(scenario())


def test_shared_image_budget_with_view_images_and_combined_header(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, imgs = await _setup_chat(env, name="runs-budget")
            runs = await _seed_runs(env, ds["id"], imgs)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_images_per_reply": 3},
            )).status_code == 200

            # Round 1 calls BOTH view_training_samples (2) and view_images (2 -> clamped to 1 remaining);
            # Round 2 calls view_training_samples again -> refused (3-image reply cap exhausted).
            fake_llm.replies.extend([
                Reply(
                    text="",
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("view_training_samples", json.dumps({"run_id": runs["r1_id"], "limit": 2, "batch_mode": "1x1"})),
                        ToolCall("view_images", json.dumps({"limit": 2})),
                    ],
                ),
                _call("view_training_samples", {"run_id": runs["r1_id"], "limit": 1, "batch_mode": "1x1"}),
                Reply(text="Reviewed both samples and dataset images within budget."),
            ])
            final = (await _send(env, chat_id, "Show samples and dataset images."))[-1][1]
            assert final["status"] == "complete", final

            calls = await _calls(env)
            assert [c.name for c in calls] == ["view_training_samples", "view_images", "view_training_samples"]
            assert calls[0].status == "ok" and calls[1].status == "ok"
            assert len(calls[1].images or []) == 1
            assert calls[2].status == "error" and "3" in calls[2].result_text

            reqs = _chat_requests(fake_llm)
            # Round 2 request carries the combined header and exactly 3 encoded images (2 samples + 1 dataset image).
            round2_imgs_msg = next(
                m for m in reqs[1]["messages"]
                if m["role"] == "user" and isinstance(m.get("content"), list)
            )
            assert round2_imgs_msg["content"][0] == {
                "type": "text",
                "text": "The images from the tool results above, as their results said:",
            }
            assert len(_image_parts(reqs[1])) == 3

            async with env.Session() as db:
                reply = await db.get(ChatMessage, final["id"])
                img_cat = reply.context_manifest["categories"]["images"]
            assert img_cat["sent"] is True and img_cat["items"] == 3

    run(scenario())


def test_include_nearest_neighbor_records_dataset_culprit_in_chat_tool_call_images(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, imgs = await _setup_chat(env, name="runs-nn")
            runs = await _seed_runs(env, ds["id"], imgs)

            fake_llm.replies.extend([
                _call(
                    "view_training_samples",
                    {"run_id": runs["r1_id"], "flagged_only": True, "include_nearest_neighbor": True},
                ),
                Reply(text="Flagged sample closely matches [[image:1]]."),
            ])
            final = (await _send(env, chat_id, "Check flagged memorization samples side-by-side."))[-1][1]
            assert final["status"] == "complete", final

            last_req = _chat_requests(fake_llm)[-1]
            img_parts = _image_parts(last_req)
            # 1 training sample + 1 dataset nearest-neighbor culprit.
            assert len(img_parts) == 2

            [call] = await _calls(env)
            assert call.name == "view_training_samples" and call.status == "ok"
            assert call.images == [1]
            assert "images" in call.categories
            assert final["tool_calls"][0]["images"] == [1]

            async with env.Session() as db:
                reply = await db.get(ChatMessage, final["id"])
                img_cat = reply.context_manifest["categories"]["images"]
            assert img_cat["sent"] is True and img_cat["items"] == 2

    run(scenario())


def test_batch_mode_auto_uses_provider_contact_sheet_recommendation(fake_llm, tmp_path):
    """When a provider's vision_probe recommends `contact_sheet`, calling
    `view_training_samples` with `batch_mode='auto'` materializes a 2x2 sheet."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id, imgs = await _setup_chat(env, name="runs-auto-sheet")
            runs = await _seed_runs(env, ds["id"], imgs)

            async with env.Session() as db:
                p_row = await db.get(OpenAIProvider, prov["id"])
                vp = dict(p_row.vision_probe or {})
                vp["fake-chat"] = {**dict(vp.get("fake-chat") or {}), "recommended_batch_mode": "contact_sheet"}
                p_row.vision_probe = vp
                await db.commit()

            fake_llm.replies.extend([
                _call("view_training_samples", {"run_id": runs["r1_id"], "limit": 4, "batch_mode": "auto"}),
                Reply(text="Auto mode produced a 2x2 contact sheet."),
            ])
            final = (await _send(env, chat_id, "Inspect samples with auto batching."))[-1][1]
            assert final["status"] == "complete", final

            last_req = _chat_requests(fake_llm)[-1]
            img_parts = _image_parts(last_req)
            assert len(img_parts) == 1
            fmt, _size = _decode_image(img_parts[0])
            assert fmt == "JPEG"
            text_blob = "\n".join(
                p["text"] for p in last_req["messages"][-1]["content"] if p.get("type") == "text"
            )
            assert "Contact sheet (A1=" in text_blob and "B2=" in text_blob

    run(scenario())


def test_plan_wakeup_refuses_view_training_samples(fake_llm, tmp_path):
    """End-to-end `run_plan_wakeup` refuses `view_training_samples` while keeping the
    tool schema intact for KV-cache prefix stability."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id, imgs = await _setup_chat(env, name="runs-wakeup")
            runs = await _seed_runs(env, ds["id"], imgs)

            async with env.Session() as db:
                plan = AnalystPlan(
                    chat_id=chat_id,
                    dataset_id=ds["id"],
                    title="Review training",
                    goal="Summarize run",
                    status="waking",
                    provider_id=prov["id"],
                    model="fake-chat",
                )
                db.add(plan)
                await db.commit()
                plan_id = plan.id

            fake_llm.replies.extend([
                _call("view_training_samples", {"run_id": runs["r1_id"], "limit": 2}),
                Reply(text="Summarized without viewing sample pixels during wakeup."),
            ])
            await chat_runner.run_plan_wakeup(
                plan_id,
                reason="completed",
                summary_lines=["Plan completed cleanly."],
                next_status="completed",
                expect_waking=False,
            )

            calls = await _calls(env)
            assert len(calls) == 1 and calls[0].name == "view_training_samples"
            assert calls[0].status == "error"
            assert "automatic plan wakeups" in calls[0].result_text.lower()
            assert all(len(_image_parts(req)) == 0 for req in _chat_requests(fake_llm))

    run(scenario())


def test_two_turn_compare_digest_carries_both_runs(fake_llm, tmp_path):
    """After a two-run `compare_training_runs`, the next turn's `[Tools used: ...]`
    digest must carry both runs' checkpoint and memorization counts."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, imgs = await _setup_chat(env, name="runs-digest-turn")
            runs = await _seed_runs(env, ds["id"], imgs)

            async with env.Session() as db:
                r1 = await db.get(TrainingRun, runs["r1_id"])
                r2 = await db.get(TrainingRun, runs["r2_id"])
                r1.memorization_flagged_count = 0
                r2.memorization_flagged_count = 7
                r2.memorization_checked_at = r1.memorization_checked_at
                r2.memorization_threshold = 0.92
                await db.commit()

            fake_llm.replies.extend([
                _call("compare_training_runs", {"run_id": runs["r2_id"], "other_run_id": runs["r1_id"]}),
                Reply(text="v2 has 7 flagged samples vs 0 on v1."),
                Reply(text="Acknowledged both runs."),
            ])
            await _send(env, chat_id, "Compare v1 and v2.")
            await _send(env, chat_id, "What should I do next?")

            last_req = _chat_requests(fake_llm)[-1]
            last_user = last_req["messages"][-1]["content"]
            assert "[Tools used: compare_training_runs (2 runs, checkpoints 4 -> 1, flagged 0 -> 7)]" in last_user

    run(scenario())

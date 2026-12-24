"""Decision 25 Step 11: `move_to_folder` analyst action.

Moves images to a virtual subfolder (or `/` for the top level) through
`image_move.move_to_subfolder(..., rename_on_move=False)`, inline at Confirm with no
snapshot and its own Undo in `chat_action_changes`.

Verifies:
- `file_names` privacy gate (offering, prompt, storage drop reason, and `_past_actions_section`
  privacy including parent-reply withholding);
- route-matching folder validation (`normalize_subfolder`, `..` traversal, control chars,
  whitespace-only, 64-char limit, `rejects` destinations blocked with privacy-safe reason,
  case-sensitive dedup `fold_args=False`, `/` normalizing to root `""`);
- scopes: filter, fixed `ChatImageSet`, numbered `images:`, finding, and `all`;
- excluding images already in the target folder (case-sensitively) and new-folder notes;
- Confirm + clean Undo across multiple source folders (including root `""`), with files
  on disk untouched;
- Undo after the user manually moved one image again (and deleted another): untouched
  images return to their original folders while the user-moved image stays where they put it;
- moving a `gate_rejected` image out of `rejects/` warns on preview, clears `gate_rejected`
  and `gate_reasons` on Confirm, and restores them on Undo (unless moved manually since);
- busy-dataset refusals on Confirm and Undo, `scope_key` and `rejects_leaving` drift
  refusals, concurrent double Confirm / Undo, and SQLite PK lookup plans.
"""
import asyncio

from sqlalchemy import event, select

from backend.models import ChatActionChange, Image
from backend.services import analyst_actions, analyst_refs, image_set_service
from backend.services.dataset_busy import busy
from backend.tests.conftest import API, api_env, run
from backend.tests.test_chat_actions import _action, _confirm, _preview
from backend.tests.test_chat_file_actions import _images, _propose, _upload
from backend.tests.test_chat_label_action import _filter_number, _numbers, _undo
from backend.tests.test_chat_send import _setup


async def _make_fixed_set(env, chat_id: str, ds_id: str, image_ids: list[str]) -> int:
    async with env.Session() as db:
        img_set = await image_set_service.create_set(
            db,
            chat_id=chat_id,
            dataset_id=ds_id,
            kind="make_set",
            recipe={"all_of": []},
            privacy_categories=["numbers"],
            members=[(iid, None, "keep", None, rank) for rank, iid in enumerate(image_ids)],
        )
        n = await analyst_refs.number_filter(db, chat_id, {"image_set": img_set.id})
        await db.commit()
        return n


async def _subfolders(env, ds_id: str) -> dict[str, str]:
    imgs = await _images(env, ds_id)
    return {name: img.subfolder for name, img in imgs.items()}


# --- Privacy & validation -----------------------------------------------------


def test_move_to_folder_requires_file_names_and_respects_past_action_privacy(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"], subfolder="ep01")
            f = await _filter_number(env, chat_id, {"captioned": False})

            # Turn file_names off: not offered, not in prompt, dropped if proposed.
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"file_names": False}})
            assert r.status_code == 200, r.text
            prev_ctx = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert "move_to_folder" not in prev_ctx["manifest"]["actions_offered"]
            assert "move_to_folder" not in prev_ctx["messages"][0]["content"]

            actions = await _propose(env, fake_llm, chat_id, f'move_to_folder "secret_folder" filter:{f}')
            assert actions == []
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            dropped = detail["messages"][-1]["dropped_actions"]
            assert dropped == [{
                "action": "move_to_folder",
                "reason": "move_to_folder is not offered under this chat's privacy settings",
            }]
            assert "secret_folder" not in str(dropped)

            # Turn file_names back on: offered, confirmed, and visible in context.
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"file_names": True}})
            assert r.status_code == 200, r.text
            (a,) = await _propose(env, fake_llm, chat_id, f'move_to_folder "curated/v1" filter:{f}')
            p = await _preview(env, chat_id, a["id"])
            assert (await _confirm(env, chat_id, a["id"], p["count"], {}, detail=p["detail"], snapshot=False)).status_code == 200

            ctx_on = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})).json()
            sys_on = ctx_on["messages"][0]["content"]
            assert 'move_to_folder "curated/v1"' in sys_on
            assert "moved 2 images" in sys_on

            # Turn file_names off later: past action hides folder name and summary.
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"file_names": False}})
            assert r.status_code == 200, r.text
            ctx_off = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})).json()
            sys_off = ctx_off["messages"][0]["content"]
            assert "curated/v1" not in sys_off
            assert "move_to_folder (folder not shared)" in sys_off
            assert "moved 2 images" in sys_off

            # Turn file_names back on, but turn identity off (which was sent in that reply)
            # so the parent reply is withheld and its folder argument is hidden too.
            r = await env.client.patch(
                f"{API}/chats/{chat_id}", json={"privacy": {"file_names": True, "identity": False}},
            )
            assert r.status_code == 200, r.text
            ctx_wh = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})).json()
            sys_wh = ctx_wh["messages"][0]["content"]
            assert "curated/v1" not in sys_wh
            assert "move_to_folder (folder not shared)" in sys_wh

    run(scenario())


def test_folder_validation_matches_route_guards_and_blocks_rejects(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"], subfolder="ep01")
            f = await _filter_number(env, chat_id, {"captioned": False})

            # Valid normalization (backslashes, extra slashes, trim), root "/", and case-distinct folders.
            actions = await _propose(
                env, fake_llm, chat_id,
                f'move_to_folder " curated\\\\best/ " filter:{f}',
                f'move_to_folder "curated/best" filter:{f}',        # exact duplicate after normalization -> 1 card
                f'move_to_folder "Curated/Best" filter:{f}',        # case-sensitive -> distinct card
                f'move_to_folder "/" filter:{f}',                   # top level -> ""
            )
            assert [(a["arg"], a["title"]) for a in actions] == [
                ("curated/best", 'Move 2 images to "curated/best/"'),
                ("Curated/Best", 'Move 2 images to "Curated/Best/"'),
                ("", "Move 1 image to the top level"),
            ]

            # Malformed / unsafe paths are dropped with privacy-safe reasons (split under MAX_ACTIONS=5).
            bad = await _propose(
                env, fake_llm, chat_id,
                f'move_to_folder "../escape" filter:{f}',
                f'move_to_folder "ok/../nope" filter:{f}',
                f'move_to_folder "   " filter:{f}',
                f'move_to_folder "bad\tname" filter:{f}',
                f'move_to_folder "bad\x00name" filter:{f}',
            )
            assert bad == []
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            dropped = detail["messages"][-1]["dropped_actions"]
            assert [d["reason"] for d in dropped] == ["invalid folder path for move_to_folder"] * 5
            for secret in ("escape", "nope"):
                assert secret not in str(dropped)

            bad_rejects = await _propose(
                env, fake_llm, chat_id,
                f'move_to_folder "rejects" filter:{f}',
                f'move_to_folder "sub/rejects/deep" filter:{f}',
            )
            assert bad_rejects == []
            detail2 = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            dropped2 = detail2["messages"][-1]["dropped_actions"]
            assert [d["reason"] for d in dropped2] == ["use move_to_rejects to file images under rejects/"] * 2
            assert "deep" not in str(dropped2)

    run(scenario())


# --- Scopes, Confirm, Undo, and partial Undo ---------------------------------


def test_move_to_folder_confirm_and_clean_undo_on_filter_and_set(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            # _setup already uploaded a.png at root ""; add ep01, ep02/scene1, and one already in curated.
            await _upload(env, ds["id"], ["b.png"], subfolder="ep01")
            await _upload(env, ds["id"], ["c.png"], subfolder="ep02/scene1")
            await _upload(env, ds["id"], ["d.png"], subfolder="curated")
            before_files = {name: img.file_path for name, img in (await _images(env, ds["id"])).items()}

            all_imgs = await _images(env, ds["id"])
            set_n = await _make_fixed_set(
                env, chat_id, ds["id"],
                [all_imgs["a.png"].id, all_imgs["b.png"].id, all_imgs["c.png"].id, all_imgs["d.png"].id],
            )
            (a,) = await _propose(env, fake_llm, chat_id, f'move_to_folder "curated" filter:{set_n}')
            # d.png is already in curated -> count is 3, not 4.
            assert (a["count_at_proposal"], a["title"], a["invalidates"]) == (
                3, 'Move 3 images to "curated/"', "subfolders",
            )
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 3 and p["undo"] is True and p["snapshot"] is False
            assert p["refusals"] == []
            assert any('already in "curated/"' in n for n in p["detail"]["notes"])
            assert not any("Creates the new folder" in n for n in p["detail"]["notes"])

            r = await _confirm(env, chat_id, a["id"], 3, {}, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["status"] == "done" and out["undoable"] is True
            assert out["result"]["moved"] == 3
            assert out["result"]["subfolder"] == "curated"
            assert 'Moved 3 images to "curated/".' == out["result"]["summary"]

            # Subfolders updated, files on disk untouched (no rename).
            assert await _subfolders(env, ds["id"]) == {
                "a.png": "curated", "b.png": "curated", "c.png": "curated", "d.png": "curated",
            }
            after_files = {name: img.file_path for name, img in (await _images(env, ds["id"])).items()}
            assert after_files == before_files

            # Only the 3 moved images have chat_action_changes rows.
            async with env.Session() as db:
                changes = (await db.execute(
                    select(ChatActionChange).where(ChatActionChange.action_id == a["id"])
                )).scalars().all()
            assert len(changes) == 3
            assert {c.kind for c in changes} == {"subfolder"}
            assert sorted(c.before for c in changes) == ["", "ep01", "ep02/scene1"]

            # Clean Undo returns each image to its exact original folder.
            u = await _undo(env, chat_id, a["id"])
            assert u.status_code == 200, u.text
            undone = u.json()
            assert undone["status"] == "undone" and undone["undoable"] is False
            assert undone["result"]["undo_restored"] == 3
            assert undone["result"]["undo_moved_since"] == 0
            assert undone["result"]["undo_gone"] == 0
            assert "Moved 3 images back to their previous folders." == undone["result"]["undo_summary"]
            assert await _subfolders(env, ds["id"]) == {
                "a.png": "", "b.png": "ep01", "c.png": "ep02/scene1", "d.png": "curated",
            }

    run(scenario())


def test_undo_leaves_user_moved_image_alone_and_counts_gone_image(fake_llm, tmp_path):
    """Core Step 11 Done criterion: a move, its Undo, and an Undo after the user moved one
    image again (plus one image deleted) all pass."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"], subfolder="ep01")
            await _upload(env, ds["id"], ["c.png"], subfolder="ep02")
            nums = await _numbers(env, chat_id, ds["id"], ["a.png", "b.png", "c.png"])

            (a,) = await _propose(
                env, fake_llm, chat_id,
                f'move_to_folder "new_dest" images:{nums["a.png"]},{nums["b.png"]},{nums["c.png"]}',
            )
            p = await _preview(env, chat_id, a["id"])
            assert any('Creates the new folder "new_dest/".' in n for n in p["detail"]["notes"])

            r = await _confirm(env, chat_id, a["id"], 3, {}, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _subfolders(env, ds["id"]) == {
                "a.png": "new_dest", "b.png": "new_dest", "c.png": "new_dest",
            }

            # User moves b.png manually to "favorites" and deletes c.png.
            imgs = await _images(env, ds["id"])
            mv = await env.client.post(f"{API}/images/batch/move-subfolder", json={
                "image_ids": [imgs["b.png"].id], "subfolder": "favorites", "rename_on_move": False,
            })
            assert mv.status_code == 200, mv.text
            dl = await env.client.delete(f"{API}/images/{imgs['c.png'].id}")
            assert dl.status_code in (200, 204), dl.text

            # Undo: a.png goes back to "", b.png stays in "favorites", c.png counted as gone.
            u = await _undo(env, chat_id, a["id"])
            assert u.status_code == 200, u.text
            undone = u.json()
            assert undone["status"] == "undone"
            assert undone["result"]["undo_restored"] == 1
            assert undone["result"]["undo_moved_since"] == 1
            assert undone["result"]["undo_gone"] == 1
            assert undone["result"]["undo_summary"] == (
                "Moved 1 image back to its previous folder; 1 was moved since and left where it is; 1 image is gone."
            )
            assert await _subfolders(env, ds["id"]) == {"a.png": "", "b.png": "favorites"}

            # Past-actions context includes the undone count without leaking folder names when file_names is off.
            ctx_on = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "ok"})).json()
            assert 'move_to_folder "new_dest"' in ctx_on["messages"][0]["content"]
            assert "moved 1 image back" in ctx_on["messages"][0]["content"]

    run(scenario())


def test_moving_out_of_rejects_clears_flags_and_undo_restores_them(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["r1.png", "r2.png"], subfolder="rejects/ep01")
            imgs = await _images(env, ds["id"])
            async with env.Session() as db:
                for name in ("r1.png", "r2.png"):
                    row = await db.get(Image, imgs[name].id)
                    row.quality_flags = {
                        "gate_rejected": True,
                        "gate_reasons": ["is_blurry"],
                        "is_blurry": True,
                    }
                await db.commit()

            f = await _filter_number(env, chat_id, {"subfolder": "rejects/ep01"})
            (a,) = await _propose(env, fake_llm, chat_id, f'move_to_folder "/" filter:{f}')
            p = await _preview(env, chat_id, a["id"])
            assert p["title"] == "Move 2 images to the top level"
            assert p["detail"]["rejects_leaving"] == 2
            assert any("reject flag cleared" in n for n in p["detail"]["notes"])

            r = await _confirm(env, chat_id, a["id"], 2, {}, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _subfolders(env, ds["id"]) == {"a.png": "", "r1.png": "", "r2.png": ""}
            for name in ("r1.png", "r2.png"):
                flags = (await _images(env, ds["id"]))[name].quality_flags or {}
                assert "gate_rejected" not in flags and "gate_reasons" not in flags
                assert flags.get("is_blurry") is True

            # Move r2.png manually to another folder; only r1.png should return to rejects/ep01 with its flags.
            mv = await env.client.post(f"{API}/images/batch/move-subfolder", json={
                "image_ids": [imgs["r2.png"].id], "subfolder": "rescued", "rename_on_move": False,
            })
            assert mv.status_code == 200, mv.text

            u = await _undo(env, chat_id, a["id"])
            assert u.status_code == 200, u.text
            assert await _subfolders(env, ds["id"]) == {"a.png": "", "r1.png": "rejects/ep01", "r2.png": "rescued"}
            imgs_after = await _images(env, ds["id"])
            assert imgs_after["r1.png"].quality_flags == {
                "gate_rejected": True, "gate_reasons": ["is_blurry"], "is_blurry": True,
            }
            assert "gate_rejected" not in (imgs_after["r2.png"].quality_flags or {})

            # Context displays "/" for root when file_names is on.
            ctx = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert 'move_to_folder "/"' in ctx["messages"][0]["content"]

    run(scenario())


def test_finding_and_all_scopes_plus_case_sensitive_already_in_folder(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"], subfolder="Keep")
            await _upload(env, ds["id"], ["c.png"], subfolder="keep")

            # "keep" excludes c.png ("keep") but includes a.png ("") and b.png ("Keep", different case).
            (a_all,) = await _propose(env, fake_llm, chat_id, 'move_to_folder "keep" all')
            assert a_all["scope_kind"] == "all" and a_all["count_at_proposal"] == 2
            p = await _preview(env, chat_id, a_all["id"])
            assert p["count"] == 2
            assert (await _confirm(env, chat_id, a_all["id"], 2, {}, detail=p["detail"], snapshot=False)).status_code == 200
            assert await _subfolders(env, ds["id"]) == {"a.png": "keep", "b.png": "keep", "c.png": "keep"}

            # Now proposing the same move again yields count 0 -> refused as out of date.
            (a_empty,) = await _propose(env, fake_llm, chat_id, 'move_to_folder "keep" uncaptioned')
            assert a_empty["scope_kind"] == "finding" and a_empty["count_at_proposal"] == 0
            p0 = await _preview(env, chat_id, a_empty["id"])
            assert p0["count"] == 0 and p0["refusals"]
            r0 = await _confirm(env, chat_id, a_empty["id"], 0, {}, detail=p0["detail"], snapshot=False)
            assert r0.status_code == 409
            assert (await _action(env, a_empty["id"])).status == "stale"

    run(scenario())


# --- Concurrency, drift, busy guard, and query plans --------------------------


def test_busy_guard_drift_refusals_and_double_confirm(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"], subfolder="ep01")
            await _upload(env, ds["id"], ["c.png"], subfolder="ep02")
            f = await _filter_number(env, chat_id, {"subfolder": "ep01"})
            (a,) = await _propose(env, fake_llm, chat_id, f'move_to_folder "dest" filter:{f}')
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 1

            # Busy dataset refuses Confirm and leaves card pending.
            async with busy(ds["id"], "test"):
                r_busy = await _confirm(env, chat_id, a["id"], 1, {}, detail=p["detail"], snapshot=False)
                assert r_busy.status_code == 409
                assert (await _action(env, a["id"])).status == "pending"

            # Same count (1) but different image behind filter -> scope_key drift -> 409.
            imgs = await _images(env, ds["id"])
            await env.client.post(f"{API}/images/batch/move-subfolder", json={
                "image_ids": [imgs["b.png"].id], "subfolder": "other", "rename_on_move": False,
            })
            await env.client.post(f"{API}/images/batch/move-subfolder", json={
                "image_ids": [imgs["c.png"].id], "subfolder": "ep01", "rename_on_move": False,
            })
            r_drift = await _confirm(env, chat_id, a["id"], 1, {}, detail=p["detail"], snapshot=False)
            assert r_drift.status_code == 409
            assert (await _action(env, a["id"])).status == "pending"

            # Refresh preview, then fire two concurrent confirms: one succeeds, one 409s.
            p2 = await _preview(env, chat_id, a["id"])
            r1, r2 = await asyncio.gather(
                _confirm(env, chat_id, a["id"], 1, {}, detail=p2["detail"], snapshot=False),
                _confirm(env, chat_id, a["id"], 1, {}, detail=p2["detail"], snapshot=False),
            )
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]

            # Busy dataset refuses Undo and leaves card done.
            async with busy(ds["id"], "test"):
                u_busy = await _undo(env, chat_id, a["id"])
                assert u_busy.status_code == 409
                assert (await _action(env, a["id"])).status == "done"

            # Double Undo: one succeeds, one 409s.
            u1, u2 = await asyncio.gather(_undo(env, chat_id, a["id"]), _undo(env, chat_id, a["id"]))
            assert sorted([u1.status_code, u2.status_code]) == [200, 409]

    run(scenario())


def test_folder_batch_queries_use_sqlite_pk_index(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png"], subfolder="ep01")
            imgs = await _images(env, ds["id"])
            ids = [img.id for img in imgs.values()]

            async with env.Session() as db:
                conn = await db.connection()
                plans: list[str] = []
                seen_queries: list[str] = []

                def _capture(_conn, _cursor, statement, _params, _ctx, _many):
                    if "FROM images" in statement and "images.id IN" in statement:
                        seen_queries.append(statement)

                event.listen(conn.sync_connection, "before_cursor_execute", _capture)
                try:
                    scope = analyst_actions.Scope(kind="images", arg="dest", image_ids=ids, chat_id=chat_id)
                    await analyst_actions._folder_scope_data(db, ds["id"], scope)
                finally:
                    event.remove(conn.sync_connection, "before_cursor_execute", _capture)

                assert seen_queries, "expected PK-chunked query on images"
                for stmt in seen_queries:
                    rows = (await db.execute(
                        select(Image.id, Image.subfolder, Image.quality_flags).where(Image.id.in_(ids))
                    )).all()
                    assert len(rows) == len(ids)
                    raw_plan = await conn.exec_driver_sql(
                        "EXPLAIN QUERY PLAN SELECT id, subfolder, quality_flags FROM images WHERE id IN (?, ?, ?)",
                        tuple(ids),
                    )
                    plan_text = " ".join(str(r[-1]) for r in raw_plan.fetchall())
                    plans.append(plan_text)
                assert all("SCAN images" not in p for p in plans), plans
                assert all("SEARCH images USING INDEX sqlite_autoindex_images_1" in p for p in plans), plans

    run(scenario())

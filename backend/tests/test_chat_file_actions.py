"""Analyst actions on files (M12 phase 4c): `move_to_rejects` and
`delete_duplicate_copies`, each confirmed from a card and run behind a snapshot, and the
health report's flag findings leaving out `rejects/`. The user's rulings 6 to 9 of
2026-12-06 are in decision 21's amendment of 2026-12-05; the record is
docs/dev/analyst/action-kinds.md.
"""
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from backend.models import Image
from backend.services import version_service
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply
from backend.services.analyst_actions import _dup_shortfall
from backend.tests.test_chat_actions import _action, _confirm, _hold_worker, _preview, _versioning
from backend.tests.test_chat_send import _send, _setup
from backend.tests.test_duplicate_groups_http import _make_video


async def _propose(env, fake_llm, chat_id: str, *lines: str) -> list[dict]:
    fake_llm.replies.append(Reply(text="Here is what I would do.\n\n```crucible-actions\n"
                                       + "\n".join(lines) + "\n```\n"))
    r, events = await _send(env, chat_id, "What should I fix?")
    assert r.status_code == 200, r.text
    return events[-1][1]["actions"]


async def _images(env, ds_id: str) -> dict[str, Image]:
    async with env.Session() as db:
        rows = (await db.execute(select(Image).where(Image.dataset_id == ds_id))).scalars().all()
    return {img.filename: img for img in rows}


async def _patch(env, ds_id: str, per_name: dict[str, dict]) -> None:
    """Write columns straight onto images by filename, moving `updated_at` on so the
    health report's cache sees the change."""
    async with env.Session() as db:
        rows = (await db.execute(select(Image).where(Image.dataset_id == ds_id))).scalars().all()
        for i, img in enumerate(rows):
            for k, v in per_name.get(img.filename, {}).items():
                setattr(img, k, v)
            img.updated_at = datetime.utcnow() + timedelta(seconds=i + 1)
        await db.commit()


async def _upload(env, ds_id: str, names: list[str], subfolder: str = "") -> None:
    for i, name in enumerate(names):
        await upload_image(env, ds_id, name=name, data=png_bytes((20 * i % 255, 90, 160 + i)), subfolder=subfolder)


async def _restore(env, ds_id: str, version_id: str) -> None:
    async with env.Session() as db:
        await version_service.restore_snapshot(db, ds_id, version_id, pre_restore_snapshot=False,
                                               handle_extra_images="keep")


async def _health(env, ds_id: str) -> dict[str, dict]:
    r = await env.client.get(f"{API}/datasets/{ds_id}/health")
    assert r.status_code == 200, r.text
    return {f["id"]: f for f in r.json()["findings"]}


# --- The health report (ruling 9) -----------------------------------------------


def test_flag_findings_leave_out_rejects_and_still_select_their_count(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("h")
            await _upload(env, ds["id"], ["a.png", "b.png", "c.png", "d.png", "e.png"])
            blurry = {"quality_flags": {"is_blurry": True}}
            await _patch(env, ds["id"], {
                "a.png": blurry,
                "b.png": {**blurry, "subfolder": "rejects"},
                "c.png": {**blurry, "subfolder": "set1/rejects/old"},
                # Not the gate's folder: the segment rule is exact, as `gate_flags` is.
                "d.png": {**blurry, "subfolder": "Rejects"},
                "e.png": {**blurry, "subfolder": "rejectsish"},
            })
            f = (await _health(env, ds["id"]))["blurry"]
            assert f["count"] == 3
            spec = {k: v for k, v in f["filter_spec"].items() if v is not None}
            assert spec == {"quality_flag": "is_blurry", "in_rejects": False}
            r = await env.client.get(f"{API}/images/count",
                                     params={"dataset_id": ds["id"], **{k: str(v).lower() if isinstance(v, bool) else v
                                                                        for k, v in spec.items()}})
            assert r.status_code == 200 and r.json()["count"] == 3, r.text
            # And the other side of the filter: only those under rejects/.
            r = await env.client.get(f"{API}/images/count",
                                     params={"dataset_id": ds["id"], "in_rejects": "true"})
            assert r.json()["count"] == 2

    run(scenario())


# --- move_to_rejects (rulings 7 and 8) --------------------------------------------


def test_move_to_rejects_files_flags_and_restores(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["p1.png", "p2.png"], subfolder="portraits")
            await _upload(env, ds["id"], ["r1.png"])
            blurry = {"quality_flags": {"is_blurry": True}}
            await _patch(env, ds["id"], {
                "a.png": blurry, "p1.png": blurry, "p2.png": {"quality_flags": {"is_noisy": True}},
                # Already filed: left out of the scope.
                "r1.png": {**blurry, "subfolder": "rejects"},
            })
            (a,) = await _propose(env, fake_llm, chat_id, "move to rejects: [[finding:blurry]]")
            assert (a["action"], a["finding_id"], a["count_at_proposal"]) == ("move_to_rejects", "blurry", 2)
            assert a["title"] == "Move 2 blurry images to rejects/"

            p = await _preview(env, chat_id, a["id"])
            assert (p["count"], p["refusals"], p["choices"]) == (2, [], [])
            assert p["detail"]["folders"] == {"rejects": 1, "rejects/portraits": 1}
            assert "No file is moved or deleted" in p["detail"]["notes"][0]

            r = await _confirm(env, chat_id, a["id"], 2)
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id
            assert row.result["moved"] == 2 and row.result["folders"] == ["rejects", "rejects/portraits"]

            imgs = await _images(env, ds["id"])
            assert imgs["a.png"].subfolder == "rejects"
            assert imgs["p1.png"].subfolder == "rejects/portraits"
            assert imgs["p2.png"].subfolder == "portraits"  # noisy, not in this finding
            for name in ("a.png", "p1.png"):
                assert imgs[name].quality_flags["gate_rejected"] is True
                assert imgs[name].quality_flags["gate_reasons"] == ["is_blurry"]
                assert imgs[name].quality_flags["is_blurry"] is True
                assert Path(imgs[name].file_path).is_file()  # a label, not a file move
            # The finding is gone once its images are filed away.
            assert "blurry" not in await _health(env, ds["id"])

            await _restore(env, ds["id"], row.version_id)
            imgs = await _images(env, ds["id"])
            assert (imgs["a.png"].subfolder, imgs["p1.png"].subfolder) == ("", "portraits")
            assert "gate_rejected" not in imgs["a.png"].quality_flags

    run(scenario())


# --- delete_duplicate_copies (ruling 6) ------------------------------------------


async def _dup_dataset(env, ds_id: str) -> dict[str, str]:
    """Three groups: g1 (root a.png scored 5, copies b scored 7 and c unscored), g2 (root
    d, copy e, nothing scored) and g3 (root f, copy g, scored by two models)."""
    await _upload(env, ds_id, ["b.png", "c.png", "d.png", "e.png", "f.png", "g.png"])
    ids = {n: img.id for n, img in (await _images(env, ds_id)).items()}

    def copy_of(root: str) -> dict:
        return {"is_duplicate": True, "duplicate_of": ids[root]}

    await _patch(env, ds_id, {
        "a.png": {"aesthetic_score": 5.0, "aesthetic_model": "laion"},
        "b.png": {"quality_flags": copy_of("a.png"), "aesthetic_score": 7.0, "aesthetic_model": "laion"},
        "c.png": {"quality_flags": copy_of("a.png")},
        "e.png": {"quality_flags": copy_of("d.png")},
        "f.png": {"aesthetic_score": 5.0, "aesthetic_model": "laion"},
        "g.png": {"quality_flags": copy_of("f.png"), "aesthetic_score": 6.0, "aesthetic_model": "v2_5"},
    })
    # Created in name order, so each group's root leads it as the scan would have had it.
    async with env.Session() as db:
        for i, name in enumerate(sorted(ids)):
            img = await db.get(Image, ids[name])
            img.created_at = datetime(2026, 1, 1) + timedelta(minutes=i)
        await db.commit()
    return ids


def test_keep_best_keeps_the_best_scored_and_skips_what_it_cannot_rank(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            ids = await _dup_dataset(env, ds["id"])
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            assert a["count_at_proposal"] == 4  # copies, not groups
            assert a["title"] == "Delete duplicates, keeping one image per group (4 copies found)"

            p = await _preview(env, chat_id, a["id"])
            assert p["refusals"] == []
            (choice,) = p["choices"]
            assert choice["key"] == "keep" and choice["default"] == "best"
            assert [o["label"] for o in choice["options"]] == [
                "Keep best: delete 2 images in 1 group, skip 2", "Keep first: delete 4 images in 3 groups"]
            assert "1 group with nothing scored and 1 group scored by two aesthetic models" in choice["note"]
            best = {k: v for k, v in p["detail"]["keep_best"].items() if k != "ids_key"}
            assert best == {"delete": 2, "groups": 1, "skipped_unscored": 1, "skipped_mixed": 1}
            # Keep best deletes g1's root (a.png), which Show images does not list: said so.
            assert any("also deletes 1 image the scan kept" in n for n in p["detail"]["notes"])

            r = await _confirm(env, chat_id, a["id"], 4)
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a["id"])
            assert row.status == "done" and row.choice == {"keep": "best"}
            assert row.result["deleted"] == 2

            left = await _images(env, ds["id"])
            # g1 keeps b (7), deleting its root and the unscored copy; g2 and g3 are skipped.
            assert sorted(left) == ["b.png", "d.png", "e.png", "f.png", "g.png"]
            assert not Path(str(Path(left["b.png"].file_path).parent / "a.png")).exists()
            assert "is_duplicate" not in (left["b.png"].quality_flags or {})
            assert ids["a.png"] not in {i.id for i in left.values()}

            await _restore(env, ds["id"], row.version_id)
            back = await _images(env, ds["id"])
            assert sorted(back) == sorted(ids)
            assert all(Path(img.file_path).is_file() for img in back.values())

    run(scenario())


def test_keep_first_keeps_each_root(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _dup_dataset(env, ds["id"])
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            r = await _confirm(env, chat_id, a["id"], 4, {"keep": "first"})
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "done" and row.result["deleted"] == 4
            assert row.result["summary"] == "Deleted 4 images in 3 groups, keeping the first of each."
            assert sorted(await _images(env, ds["id"])) == ["a.png", "d.png", "f.png"]

    run(scenario())


def test_keep_best_is_not_offered_when_no_group_is_scored(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"])
            ids = {n: img.id for n, img in (await _images(env, ds["id"])).items()}
            await _patch(env, ds["id"], {"b.png": {"quality_flags": {"is_duplicate": True,
                                                                     "duplicate_of": ids["a.png"]}}})
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            (choice,) = (await _preview(env, chat_id, a["id"]))["choices"]
            assert [o["value"] for o in choice["options"]] == ["first"] and choice["default"] == "first"
            # A value the card did not offer is refused, with the 409 that reloads the card:
            # Keep best is what a card shown while a group was still scored would send.
            r = await _confirm(env, chat_id, a["id"], 1, {"keep": "best"})
            assert r.status_code == 409 and (await _action(env, a["id"])).status == "pending"

    run(scenario())


def test_a_group_that_lost_its_root_is_refused(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png", "c.png"])
            # Two copies of a root that no longer exists: deleting "the copies" would
            # delete the whole group.
            dup = {"quality_flags": {"is_duplicate": True, "duplicate_of": "gone-root"}}
            await _patch(env, ds["id"], {"b.png": dup, "c.png": dup})
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            p = await _preview(env, chat_id, a["id"])
            assert len(p["refusals"]) == 1 and "Scan for duplicates again" in p["refusals"][0]
            r = await _confirm(env, chat_id, a["id"], 2, {"keep": "first"})
            assert r.status_code == 409 and "Scan for duplicates again" in r.json()["detail"]
            assert (await _action(env, a["id"])).status == "pending"
            assert len(await _images(env, ds["id"])) == 3

    run(scenario())


def test_a_file_in_use_ends_the_action_partial(fake_llm, tmp_path, monkeypatch):
    from backend.routers import quality

    real = quality.unlink_files_for_rows

    async def one_in_use(db, rows, **kw):
        rows = sorted(rows, key=lambda r: r.id)
        deletable, in_use, failed = await real(db, rows[1:], **kw)
        return deletable, in_use + 1, failed

    monkeypatch.setattr(quality, "unlink_files_for_rows", one_in_use)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _dup_dataset(env, ds["id"])
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            r = await _confirm(env, chat_id, a["id"], 4, {"keep": "first"})
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            row = await _action(env, a["id"])
            assert row.status == "partial"
            assert (row.result["deleted"], row.result["in_use"]) == (3, 1)
            assert row.error == "Deleted 3 of 4. Not deleted: 1 in use. Those files are kept."
            assert len(await _images(env, ds["id"])) == 4
            # The job ends `completed`, so its row carries what the Logs page's amber line
            # reads (PM-023): without it the job list showed a clean success.
            data = job["result_data"]
            assert (data["failed_count"], data["failure_summary"]) == (1, row.error)
            assert (data["deleted"], data["in_use"]) == (3, 1)

    run(scenario())


def test_a_card_scans_the_duplicate_groups_once(fake_llm, tmp_path, monkeypatch):
    """The card's count, choices, detail and refusals each ask for the plan; one preview
    ran the whole group scan three times and a confirm three more."""
    from backend.routers import quality

    real = quality.get_duplicates
    scans: list[str] = []

    async def counted(dataset_id, db):
        scans.append(dataset_id)
        return await real(dataset_id, db)

    monkeypatch.setattr(quality, "get_duplicates", counted)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            ids = await _dup_dataset(env, ds["id"])
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            scans.clear()
            p = await _preview(env, chat_id, a["id"])
            assert len(scans) == 1, scans
            # Not kept past the request: a change in between shows on the next card.
            await _patch(env, ds["id"], {"c.png": {"quality_flags": {}}})
            scans.clear()
            again = await _preview(env, chat_id, a["id"])
            assert len(scans) == 1 and again["count"] == p["count"] - 1
            assert again["detail"]["keep_first"]["delete"] == 3

            gate = await _hold_worker(env)
            scans.clear()
            r = await _confirm(env, chat_id, a["id"], 3, {"keep": "first"}, detail=again["detail"])
            assert r.status_code == 200, r.text
            assert len(scans) == 1, scans
            scans.clear()
            gate.set()
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            assert len(scans) == 1, scans  # the job's checks and its plan share one too
            assert sorted(await _images(env, ds["id"])) == ["a.png", "c.png", "d.png", "f.png"]
            assert ids

    run(scenario())


def test_the_card_warns_about_video_frames_and_edits(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"])
            ids = {n: img.id for n, img in (await _images(env, ds["id"])).items()}
            v1 = await _make_video(env, ds["id"], "clip.mp4")
            await _patch(env, ds["id"], {
                "a.png": {"source_video_id": v1, "scores_stale": True},
                "b.png": {"source_video_id": v1,
                          "quality_flags": {"is_duplicate": True, "duplicate_of": ids["a.png"]}},
            })
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            notes = (await _preview(env, chat_id, a["id"]))["detail"]["notes"]
            assert any("1 group is frames of one video" in n for n in notes)
            assert any("1 image in these groups was edited" in n for n in notes)

    run(scenario())


def test_a_scope_over_the_cap_is_refused(fake_llm, tmp_path, monkeypatch):
    from backend.routers import images

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png"])
            await _patch(env, ds["id"], {n: {"quality_flags": {"is_blurry": True}} for n in ("a.png", "b.png")})
            (a,) = await _propose(env, fake_llm, chat_id, "move_to_rejects blurry")
            monkeypatch.setattr(images, "SELECT_ALL_ID_CAP", 1)
            p = await _preview(env, chat_id, a["id"])
            assert any("more than one action can take" in r for r in p["refusals"])
            r = await _confirm(env, chat_id, a["id"], 2)
            assert r.status_code == 409 and (await _action(env, a["id"])).status == "pending"

    run(scenario())


def test_keep_best_keeps_a_root_that_scored_highest(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png"])
            ids = {n: img.id for n, img in (await _images(env, ds["id"])).items()}
            await _patch(env, ds["id"], {
                "a.png": {"aesthetic_score": 8.0, "aesthetic_model": "laion"},
                "b.png": {"aesthetic_score": 4.0, "aesthetic_model": "laion",
                          "quality_flags": {"is_duplicate": True, "duplicate_of": ids["a.png"]}},
            })
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            p = await _preview(env, chat_id, a["id"])
            assert not any("the scan kept" in n for n in p["detail"]["notes"])
            r = await _confirm(env, chat_id, a["id"], 1, {"keep": "best"})
            await wait_for_job(env, r.json()["job_id"])
            assert (await _action(env, a["id"])).status == "done"
            assert sorted(await _images(env, ds["id"])) == ["a.png"]

    run(scenario())


def test_other_images_behind_the_same_numbers_are_not_deleted(fake_llm, tmp_path):
    """A re-score between confirm and the job changes which image Keep best keeps, with
    every count the same: the job must not delete images the card's numbers were not about."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _dup_dataset(env, ds["id"])
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a["id"], 4, {"keep": "best"})
            assert r.status_code == 200, r.text
            # g1's root now outscores its copy: Keep best would keep a.png, delete b.png.
            await _patch(env, ds["id"], {"a.png": {"aesthetic_score": 9.0}})
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "failed" and "Nothing was deleted" in row.error and row.version_id
            assert len(await _images(env, ds["id"])) == 7

    run(scenario())


def test_other_images_behind_the_same_folders_are_not_moved(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png"])
            await _patch(env, ds["id"], {"a.png": {"quality_flags": {"is_blurry": True}}})
            (a,) = await _propose(env, fake_llm, chat_id, "move_to_rejects blurry")
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a["id"], 1)
            assert r.status_code == 200, r.text
            # A re-score moves the flag to the other image: one image, one folder, as before.
            await _patch(env, ds["id"], {"a.png": {"quality_flags": {}}, "b.png": {"quality_flags": {"is_blurry": True}}})
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "failed" and "Nothing was moved" in row.error
            assert {img.subfolder for img in (await _images(env, ds["id"])).values()} == {""}

    run(scenario())


def test_the_shortfall_says_what_was_not_deleted():
    assert _dup_shortfall(4, 3, 1, 0) == "Deleted 3 of 4. Not deleted: 1 in use. Those files are kept."
    # A row gone before the delete is neither in use nor failed (the review's case).
    assert _dup_shortfall(4, 3, 0, 0) == "Deleted 3 of 4. Not deleted: 1 already gone."
    assert _dup_shortfall(2, 0, 1, 1) == ("Nothing was deleted. Not deleted: 1 in use, 1 would not delete. "
                                          "Those files are kept.")

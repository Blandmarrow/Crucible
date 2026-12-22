"""The analyst's snapshot setting (M12 follow-up batch D1): "Take a snapshot before each
action" in Settings -> Analyst, pinned at confirm. Off, an action runs without one and
the versioning-off refusal lifts; `delete_duplicate_copies` snapshots whatever it says.
The rulings are decision 21's batch D amendment; the record is
docs/dev/analyst/action-lifecycle.md § Preview, confirm, reject and undo.
"""
import asyncio

from sqlalchemy import select

from backend.models import BackgroundJob, ChatAction, DatasetVersion
from backend.services import analyst_actions
from backend.tests.conftest import API, api_env, run, wait_for_job
from backend.tests.test_chat_actions import (
    _action, _actions_reply, _confirm, _hold_worker, _preview, _record_score_jobs, _versioning,
)
from backend.tests.test_chat_file_actions import _dup_dataset, _propose
from backend.tests.test_chat_send import _setup


async def _snapshot_setting(env, on: bool) -> None:
    r = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_snapshot_before_action": on})
    assert r.status_code == 200, r.text
    assert r.json()["analyst_snapshot_before_action"] is on


async def _analyst_versions(env) -> list[str]:
    async with env.Session() as db:
        return list((await db.execute(
            select(DatasetVersion.id).where(DatasetVersion.source == "analyst_action"))).scalars().all())


def test_the_setting_is_on_by_default(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.get(f"{API}/settings/thresholds")
            assert r.json()["analyst_snapshot_before_action"] is True

    run(scenario())


def test_with_the_setting_off_an_action_runs_without_a_snapshot(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _snapshot_setting(env, False)
            # Versioning stays off: with no snapshot planned, that is no refusal.
            technical, _ = await _actions_reply(env, chat_id)
            p = await _preview(env, chat_id, technical["id"])
            assert p["snapshot"] is False and p["refusals"] == []
            r = await _confirm(env, chat_id, technical["id"], 1, snapshot=False)
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed"
            row = await _action(env, technical["id"])
            assert row.status == "done" and row.snapshot is False and row.version_id is None
            assert len(calls) == 1 and calls[0]["versions"] == []
            assert await _analyst_versions(env) == []
            async with env.Session() as db:
                assert (await db.get(BackgroundJob, job["id"])).config["snapshot"] is False

    run(scenario())


def test_with_the_setting_on_an_action_still_snapshots(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            assert (await _preview(env, chat_id, technical["id"]))["snapshot"] is True
            r = await _confirm(env, chat_id, technical["id"], 1, snapshot=True)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, technical["id"])
            assert row.status == "done" and row.snapshot is True and row.version_id is not None
            assert calls[0]["versions"] == [row.version_id]

    run(scenario())


def test_deleting_duplicates_snapshots_whatever_the_setting_says(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _snapshot_setting(env, False)
            await _dup_dataset(env, ds["id"])
            (a,) = await _propose(env, fake_llm, chat_id, "delete_duplicate_copies duplicates")
            p = await _preview(env, chat_id, a["id"])
            assert p["snapshot"] is True
            assert p["refusals"] == [analyst_actions.VERSIONING_OFF_ALWAYS_MSG]
            r = await _confirm(env, chat_id, a["id"], 4, {"keep": "first"}, snapshot=True)
            assert r.status_code == 409 and r.json()["detail"] == analyst_actions.VERSIONING_OFF_ALWAYS_MSG
            # A card that claims no snapshot is refused too: the plan is not the card's.
            await _versioning(env, "auto")
            r = await _confirm(env, chat_id, a["id"], 4, {"keep": "first"}, snapshot=False)
            assert r.status_code == 409 and r.json()["detail"] == analyst_actions.SNAPSHOT_CHANGED_MSG
            r = await _confirm(env, chat_id, a["id"], 4, {"keep": "first"}, snapshot=True)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "done" and row.snapshot is True and row.version_id is not None

    run(scenario())


def test_a_setting_changed_since_the_card_is_refused(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            assert (await _preview(env, chat_id, technical["id"]))["snapshot"] is True
            await _snapshot_setting(env, False)
            r = await _confirm(env, chat_id, technical["id"], 1, snapshot=True)
            assert r.status_code == 409 and r.json()["detail"] == analyst_actions.SNAPSHOT_CHANGED_MSG
            assert (await _action(env, technical["id"])).status == "pending"
            assert calls == []
            # The refreshed card says no snapshot, and confirming that goes ahead.
            assert (await _preview(env, chat_id, technical["id"]))["snapshot"] is False
            r = await _confirm(env, chat_id, technical["id"], 1, snapshot=False)
            assert r.status_code == 200, r.text

    run(scenario())


def test_the_job_keeps_the_plan_confirm_pinned(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, aesthetic = await _actions_reply(env, chat_id)

            # Confirmed with a snapshot, then the setting turned off while the job waits:
            # it still takes one.
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, technical["id"], 1, snapshot=True)
            assert r.status_code == 200, r.text
            await _snapshot_setting(env, False)
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            assert (await _action(env, technical["id"])).version_id is not None

            # Confirmed without one, then the setting on and versioning off while it waits:
            # it takes none, and the versioning check does not stop it.
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, aesthetic["id"], 1, {"aesthetic_model": "laion"}, snapshot=False)
            assert r.status_code == 200, r.text
            await _snapshot_setting(env, True)
            await _versioning(env, "off")
            gate.set()
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed"
            row = await _action(env, aesthetic["id"])
            assert row.status == "done" and row.version_id is None
            assert len(calls) == 2 and calls[1]["versions"] == calls[0]["versions"]

    run(scenario())


def test_an_action_with_no_snapshot_is_settled_in_its_own_words(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            technical, aesthetic = await _actions_reply(env, chat_id)
            async with env.Session() as db:
                # Started: a job still queued at a restart did nothing, and the sweep says so.
                from datetime import datetime
                job = BackgroundJob(job_type="analyst_action", label="x", dataset_id=ds["id"],
                                    started_at=datetime.utcnow())
                db.add(job)
                await db.flush()
                for aid in (technical["id"], aesthetic["id"]):
                    row = await db.get(ChatAction, aid)
                    row.status, row.snapshot, row.job_id = "running", False, job.id
                await db.commit()
                job_id = job.id

            # A job that ended without recording an outcome: no snapshot to send the user to.
            assert await analyst_actions.settle_after_job(job_id, "failed", "boom") == 2
            a = await _action(env, technical["id"])
            assert a.status == "failed" and "It took no snapshot" in a.error and "Versions page" not in a.error

            # The startup sweep: a no-snapshot action leaves no mark of having begun.
            async with env.Session() as db:
                (await db.get(ChatAction, aesthetic["id"])).status = "running"
                await db.commit()
            assert await analyst_actions.mark_interrupted() == 1
            b = await _action(env, aesthetic["id"])
            assert b.status == "failed" and b.error == analyst_actions.INTERRUPTED_NO_SNAPSHOT_MSG

    run(scenario())


def test_a_chat_deleted_as_a_no_snapshot_job_starts_runs_nothing(fake_llm, tmp_path, monkeypatch):
    # The snapshot path learns this from its conditional UPDATE; the no-snapshot path
    # probes the row the same way, so a deleted card never hands on a paid run.
    calls = _record_score_jobs(monkeypatch)
    real_active = analyst_actions._active
    deleting: dict = {}

    async def active_then_delete(db, dataset_id):
        out = await real_active(db, dataset_id)
        if deleting.get("now"):
            deleting["now"] = False
            r = await deleting["env"].client.delete(f"{API}/chats/{deleting['chat_id']}")
            assert r.status_code == 204, r.text
        return out

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _snapshot_setting(env, False)
            technical, _ = await _actions_reply(env, chat_id)
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, technical["id"], 1, snapshot=False)
            assert r.status_code == 200, r.text
            # The job's own `_active` call deletes the chat, after the row was loaded.
            monkeypatch.setattr(analyst_actions, "_active", active_then_delete)
            deleting.update(now=True, env=env, chat_id=chat_id)
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            assert deleting["now"] is False
            assert calls == []

    run(scenario())


def test_a_forced_stop_with_no_snapshot_says_there_is_none(fake_llm, tmp_path, monkeypatch):
    _record_score_jobs(monkeypatch, raise_with=asyncio.CancelledError())

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _snapshot_setting(env, False)
            technical, _ = await _actions_reply(env, chat_id)
            r = await _confirm(env, chat_id, technical["id"], 1, snapshot=False)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, technical["id"])
            assert row.status == "failed" and row.error == analyst_actions.STOPPED_NO_SNAPSHOT_MSG

    run(scenario())


def test_the_startup_sweep_words_every_kind_of_row(fake_llm, tmp_path):
    from datetime import datetime

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            # Five actions: two replies of two, and one more.
            ids = [a["id"] for a in await _actions_reply(env, chat_id)]
            ids += [a["id"] for a in await _actions_reply(env, chat_id)]
            ids += [(await _actions_reply(env, chat_id))[0]["id"]]
            async with env.Session() as db:
                version = DatasetVersion(dataset_id=ds["id"], name="before", source="analyst_action")
                queued = BackgroundJob(job_type="analyst_action", label="q", dataset_id=ds["id"])
                started = BackgroundJob(job_type="analyst_action", label="s", dataset_id=ds["id"],
                                        started_at=datetime.utcnow())
                db.add_all([version, queued, started])
                await db.flush()
                kinds = [
                    (None, version.id, None),   # confirmed before the setting, snapshot taken
                    (None, None, None),         # confirmed before the setting, still queued
                    (False, None, queued.id),   # no snapshot, its job never started
                    (False, None, started.id),  # no snapshot, its job had started
                    (False, None, None),        # no snapshot, its job pruned since
                ]
                for aid, (snap, vid, jid) in zip(ids, kinds):
                    row = await db.get(ChatAction, aid)
                    row.status, row.snapshot, row.version_id, row.job_id = "running", snap, vid, jid
                await db.commit()
            assert await analyst_actions.mark_interrupted() == 5
            errors = [(await _action(env, aid)).error for aid in ids]
            assert "Check its snapshot on the Versions page" in errors[0]
            assert errors[1] == analyst_actions.INTERRUPTED_EARLY_MSG
            assert errors[2] == analyst_actions.INTERRUPTED_EARLY_MSG
            assert errors[3] == analyst_actions.INTERRUPTED_NO_SNAPSHOT_MSG
            assert errors[4] == analyst_actions.INTERRUPTED_NO_SNAPSHOT_MSG

    run(scenario())

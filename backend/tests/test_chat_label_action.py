"""The analyst's label actions and the scopes beyond a finding (M12 follow-up batch D2):
`add_label "name" <scope>` and `remove_label "name" <scope>` on a finding, a filter the
chat numbered or images it numbered; run at confirm with no job and no snapshot; their own
Undo from `chat_action_changes`. The rulings are decision 21's batch D amendment and
rulings 2 and 3 of 2026-12-10; the record is docs/dev/analyst/actions.md § Scopes and
docs/dev/analyst/action-kinds.md § add_label and remove_label.
"""
import asyncio
import time

from sqlalchemy import select

from backend.models import ChatActionChange, ChatMessage, Image, ImageLabel, Label
from backend.services import analyst_actions, analyst_refs
from backend.services.analyst_actions import MAX_SCOPE_IMAGES, parse
from backend.services.dataset_busy import busy
from backend.tests.conftest import API, api_env, run
from backend.tests.test_chat_actions import _action, _confirm, _preview
from backend.tests.test_chat_file_actions import _images, _propose, _upload
from backend.tests.test_chat_send import _setup

# --- The parser ---------------------------------------------------------------


def _blk(*lines: str) -> str:
    return "```crucible-actions\n" + "\n".join(lines) + "\n```"


def test_the_parser_reads_scopes_and_a_quoted_name():
    got = parse(_blk(
        'add_label "needs review" filter:3',
        'add label: “blurry hands” images: 4, 7,12',
        'remove_label "x" [[image:2]] [[image:5]], [[image:9]]',
        'add_label "y" [[finding:uncaptioned]]',
        'score [[filter: 4]]',
    ))
    assert [(p.action, p.scope_kind, p.finding_id, p.numbers, p.arg) for p in got] == [
        ("add_label", "filter", None, (3,), "needs review"),
        ("add_label", "images", None, (4, 7, 12), "blurry hands"),
        ("remove_label", "images", None, (2, 5, 9), "x"),
        ("add_label", "finding", "uncaptioned", (), "y"),
        ("score", "filter", None, (4,), None),
    ]


def test_the_parser_drops_malformed_scopes():
    too_many = "images:" + ",".join(str(i) for i in range(1, MAX_SCOPE_IMAGES + 2))
    assert parse(_blk(
        "add_label needs review filter:3",  # no quotes: the name is not one word
        'add_label "" filter:3',            # an empty name
        'add_label "a"b" filter:3',         # a quote inside
        'add_label "x" filter:',            # no number
        'add_label "x" filter:3 extra',     # words after the scope
        f'add_label "x" {too_many}',        # more numbers than one line may name
        'add_label "' + "n" * 65 + '" filter:3',
    )) == []


def test_long_runs_of_spaces_stay_linear():
    gap = " " * 40_000
    lines = [
        'add_label "x"' + gap + "!",
        'add_label "x' + gap + "!",
        "add_label images:1" + gap + ",x",
        "add_label images:" + gap + "1" + gap + "x",
        "add_label [[image:1]]" + gap + "!",
        "add_label filter:" + gap + "!",
        'add_label "x"' + gap + ":" + gap + "!",
    ]
    began = time.perf_counter()
    assert parse(_blk(*lines)) == []
    assert time.perf_counter() - began < 2.0


# --- Helpers ------------------------------------------------------------------


async def _numbers(env, chat_id: str, ds_id: str, names: list[str]) -> dict[str, int]:
    """Number the named images in the chat, as a tool would."""
    imgs = await _images(env, ds_id)
    async with env.Session() as db:
        got = await analyst_refs.number_images(db, chat_id, [imgs[n].id for n in names])
        await db.commit()
    return {n: got[imgs[n].id] for n in names}


async def _filter_number(env, chat_id: str, spec: dict) -> int:
    async with env.Session() as db:
        n = await analyst_refs.number_filter(db, chat_id, spec)
        await db.commit()
    return n


async def _labels_on(env, ds_id: str, name: str) -> list[str]:
    async with env.Session() as db:
        label = (await db.execute(select(Label).where(Label.name == name))).scalars().first()
        if label is None:
            return []
        rows = (await db.execute(
            select(Image.filename).join(ImageLabel, ImageLabel.image_id == Image.id)
            .where(ImageLabel.label_id == label.id, Image.dataset_id == ds_id)
        )).scalars().all()
    return sorted(rows)


async def _label(env, name: str) -> str:
    r = await env.client.post(f"{API}/labels/", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _assign(env, ds_id: str, label_id: str, names: list[str], *, remove: bool = False) -> None:
    imgs = await _images(env, ds_id)
    body = {"image_ids": [imgs[n].id for n in names], ("remove" if remove else "add"): [label_id]}
    r = await env.client.post(f"{API}/labels/assign", json=body)
    assert r.status_code == 200, r.text


async def _undo(env, chat_id: str, aid: int):
    return await env.client.post(f"{API}/chats/{chat_id}/actions/{aid}/undo")


# --- Storing ------------------------------------------------------------------


def test_only_numbers_this_chat_gave_out_are_kept(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png"])
            nums = await _numbers(env, chat_id, ds["id"], ["b.png", "c.png"])
            f = await _filter_number(env, chat_id, {"captioned": False})
            actions = await _propose(
                env, fake_llm, chat_id,
                f'add_label "keep" filter:{f}',
                'add_label "drop" filter:99',                       # never given out
                f'add_label "some" images:{nums["b.png"]},77',      # 77 drops, b stays
                f'add_label "Some" images:77,{nums["b.png"]}',      # the same card again
                'add_label "none" images:77,78',                    # nothing resolves
                f'score "x" filter:{f}',                            # score takes no name
                f'delete_duplicate_copies filter:{f}',              # duplicates takes no filter
                'remove_label "nobody" uncaptioned',                # no such label
            )
            got = [(a["action"], a["scope_kind"], a["arg"], a["scope_refs"], a["count_at_proposal"]) for a in actions]
            assert got == [
                ("add_label", "filter", "keep", {"filter": f}, 3),
                # Only the numbers that resolved are kept, so the card never names 77.
                ("add_label", "images", "some", {"images": [nums["b.png"]]}, 1),
            ]
            assert actions[0]["title"] == 'Add the label "keep" to 3 images'

    run(scenario())


def test_the_label_actions_need_tags(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"tags": False}})
            assert r.status_code == 200, r.text
            body = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            offered = body["manifest"]["actions_offered"]
            assert "add_label" not in offered and "remove_label" not in offered and "score" in offered
            assert "add_label" not in body["messages"][0]["content"]
            assert await _propose(env, fake_llm, chat_id, 'add_label "x" uncaptioned') == []

    run(scenario())


def test_the_prompt_offers_numbered_scopes_only_with_tools():
    # D4's live check: Qwen 4, offered no tools but told of filter and image numbers, sent
    # the user to the gallery for one. Without tools nothing gives a number out.
    names = ["score", "upscale", "add_label", "remove_label"]
    without = analyst_actions.prompt_section(names, tools=False)
    assert "filter:" not in without and "images:" not in without and "from this chat" not in without
    assert 'add_label "needs review" uncaptioned' in without
    assert "count_images" not in without
    # With tools: both scopes, the label hint, and the line against calling an action.
    with_tools = analyst_actions.prompt_section(names, tools=True)
    assert "a filter number from this chat" in with_tools and "images:4,7,12" in with_tools
    assert "count_images with a labels filter" in with_tools
    assert "count_images" not in analyst_actions.prompt_section(["score", "upscale"], tools=True)
    for text in (without, with_tools):
        assert "An action is not a tool: never call one." in text
    # A label action first (never so in practice) still shows a scope the prompt offers.
    assert '```crucible-actions\nadd_label "needs review" uncaptioned\n```' in \
        analyst_actions.prompt_section(["add_label"], tools=False)
    assert '```crucible-actions\nadd_label "needs review" filter:1\n```' in \
        analyst_actions.prompt_section(["add_label"], tools=True)


# --- Running and undoing -------------------------------------------------------


def test_add_creates_the_label_and_undo_deletes_it_when_unused(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png"])
            nums = await _numbers(env, chat_id, ds["id"], ["a.png", "c.png"])
            (a,) = await _propose(env, fake_llm, chat_id,
                                  f'add_label "needs review" images:{nums["a.png"]},{nums["c.png"]}')
            p = await _preview(env, chat_id, a["id"])
            assert p["snapshot"] is False and p["undo"] is True and p["refusals"] == []
            assert p["scope_words"] == f'images {nums["a.png"]} and {nums["c.png"]}'
            assert len(p["sample_ids"]) == 2 and p["filter_spec"] is None
            assert p["detail"]["label_id"] == "new"
            assert any("Creates the new label" in n for n in p["detail"]["notes"])

            # Inline: done when confirm answers, with no job and no snapshot.
            r = await _confirm(env, chat_id, a["id"], 2, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["status"] == "done" and out["job_id"] is None and out["version_id"] is None
            assert out["undoable"] is True
            assert out["result"]["summary"] == 'Added the label "needs review" to 2 images. The label "needs review" is new.'
            assert await _labels_on(env, ds["id"], "needs review") == ["a.png", "c.png"]

            r = await _undo(env, chat_id, a["id"])
            assert r.status_code == 200, r.text
            assert r.json()["status"] == "undone" and r.json()["undoable"] is False
            assert "The label it created is deleted" in r.json()["result"]["undo_summary"]
            async with env.Session() as db:
                assert (await db.execute(select(Label).where(Label.name == "needs review"))).first() is None
            # Once only.
            assert (await _undo(env, chat_id, a["id"])).status_code == 409

    run(scenario())


def test_a_label_with_a_non_ascii_capital_is_found_in_any_case(fake_llm, tmp_path):
    """SQLite's `lower()` folds ASCII only, so "Überprüfen" never matched itself: `add_label`
    offered to create a label that exists, every Confirm answered 409, and `remove_label`
    was dropped when stored (the final review of 2026-12-16)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            label_id = await _label(env, "Überprüfen")
            nums = await _numbers(env, chat_id, ds["id"], ["a.png"])
            (add,) = await _propose(env, fake_llm, chat_id, f'add_label "überprüfen" images:{nums["a.png"]}')
            p = await _preview(env, chat_id, add["id"])
            assert p["detail"]["label_id"] == label_id and p["refusals"] == []
            assert not any("Creates the new label" in n for n in p["detail"]["notes"])
            r = await _confirm(env, chat_id, add["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _labels_on(env, ds["id"], "Überprüfen") == ["a.png"]

            # Dropped when stored before: no card at all.
            (remove,) = await _propose(env, fake_llm, chat_id, f'remove_label "ÜBERPRÜFEN" images:{nums["a.png"]}')
            p = await _preview(env, chat_id, remove["id"])
            r = await _confirm(env, chat_id, remove["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _labels_on(env, ds["id"], "Überprüfen") == []

    run(scenario())


def test_undo_takes_back_only_what_the_action_did(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png", "d.png"])
            lid = await _label(env, "keep")
            await _assign(env, ds["id"], lid, ["b.png"])  # had it before the action
            f = await _filter_number(env, chat_id, {})
            (a,) = await _propose(env, fake_llm, chat_id, f'add_label "Keep" filter:{f}')
            assert a["arg"] == "keep"  # the label's own spelling
            p = await _preview(env, chat_id, a["id"])
            assert p["detail"]["label_id"] == lid and p["scope_words"] == f"filter {f}"
            assert any("1 image already has it" in n for n in p["detail"]["notes"])
            r = await _confirm(env, chat_id, a["id"], 4, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _labels_on(env, ds["id"], "keep") == ["a.png", "b.png", "c.png", "d.png"]

            # By hand since: c loses it, so Undo has nothing to take there.
            await _assign(env, ds["id"], lid, ["c.png"], remove=True)
            r = await _undo(env, chat_id, a["id"])
            assert r.status_code == 200, r.text
            # b had it before, so it keeps it; the label was not created, so it stays.
            assert await _labels_on(env, ds["id"], "keep") == ["b.png"]
            assert "(1 no longer had it)" in r.json()["result"]["undo_summary"]
            async with env.Session() as db:
                assert await db.get(Label, lid) is not None

    run(scenario())


def test_remove_and_undo_put_it_back_only_where_it_was_taken(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png"])
            lid = await _label(env, "reject")
            await _assign(env, ds["id"], lid, ["a.png", "b.png"])
            nums = await _numbers(env, chat_id, ds["id"], ["a.png", "b.png", "c.png"])
            (a,) = await _propose(env, fake_llm, chat_id,
                                  f'remove_label "reject" images:{nums["a.png"]},{nums["b.png"]},{nums["c.png"]}')
            # Only the images that carry it count.
            assert a["count_at_proposal"] == 2
            p = await _preview(env, chat_id, a["id"])
            r = await _confirm(env, chat_id, a["id"], 2, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert r.json()["result"]["summary"] == 'Removed the label "reject" from 2 images.'
            assert await _labels_on(env, ds["id"], "reject") == []
            async with env.Session() as db:
                kinds = (await db.execute(select(ChatActionChange.kind).where(
                    ChatActionChange.action_id == a["id"]))).scalars().all()
            assert sorted(kinds) == ["label_removed", "label_removed"]

            r = await _undo(env, chat_id, a["id"])
            assert r.status_code == 200, r.text
            assert await _labels_on(env, ds["id"], "reject") == ["a.png", "b.png"]

    run(scenario())


def test_a_busy_dataset_refuses_and_leaves_the_card_pending(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'add_label "x" uncaptioned')
            p = await _preview(env, chat_id, a["id"])
            with busy(ds["id"], "restore"):
                r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
                assert r.status_code == 409 and "busy" in r.json()["detail"]
            assert (await _action(env, a["id"])).status == "pending"
            assert await _labels_on(env, ds["id"], "x") == []
            async with env.Session() as db:
                assert (await db.execute(select(Label).where(Label.name == "x"))).first() is None
            # And the undo of a done one, while busy, waits too.
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            with busy(ds["id"], "restore"):
                assert (await _undo(env, chat_id, a["id"])).status_code == 409
            assert (await _action(env, a["id"])).status == "done"

    run(scenario())


def test_a_filter_whose_images_changed_is_refused(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"])
            f = await _filter_number(env, chat_id, {"captioned": False})
            (a,) = await _propose(env, fake_llm, chat_id, f'add_label "x" filter:{f}')
            p = await _preview(env, chat_id, a["id"])
            # Same count, other images: b captioned, c added.
            imgs = await _images(env, ds["id"])
            r = await env.client.put(f"{API}/captions/image/{imgs['b.png'].id}", json={"caption_text": "a b"})
            assert r.status_code == 200, r.text
            await _upload(env, ds["id"], ["c.png"])
            r = await _confirm(env, chat_id, a["id"], 2, detail=p["detail"], snapshot=False)
            assert r.status_code == 409 and "changed since the card" in r.json()["detail"]
            assert (await _action(env, a["id"])).status == "pending"

    run(scenario())


def test_two_confirms_at_once_run_once(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'add_label "x" uncaptioned')
            p = await _preview(env, chat_id, a["id"])
            r1, r2 = await asyncio.gather(*(
                _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False) for _ in range(2)))
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]
            async with env.Session() as db:
                assert len((await db.execute(select(Label).where(Label.name == "x"))).scalars().all()) == 1
                changes = (await db.execute(select(ChatActionChange).where(
                    ChatActionChange.action_id == a["id"]))).scalars().all()
            assert sorted(c.kind for c in changes) == ["label_added", "label_created"]

    run(scenario())


def test_a_stored_reply_keeps_scope_and_name_on_the_row(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            f = await _filter_number(env, chat_id, {"captioned": False})
            (a,) = await _propose(env, fake_llm, chat_id, f'add_label "x" filter:{f}')
            row = await _action(env, a["id"])
            assert (row.scope_kind, row.finding_id, row.scope_refs, row.arg) == ("filter", None, {"filter": f}, "x")
            async with env.Session() as db:
                msg = await db.get(ChatMessage, row.message_id)
            assert 'add_label "x"' in msg.content
            assert analyst_actions.ACTIONS["add_label"].inline

    run(scenario())


def test_undo_of_an_add_that_changed_nothing_says_so(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            lid = await _label(env, "keep")
            await _assign(env, ds["id"], lid, ["a.png"])
            (a,) = await _propose(env, fake_llm, chat_id, 'add_label "keep" uncaptioned')
            p = await _preview(env, chat_id, a["id"])
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            r = await _undo(env, chat_id, a["id"])
            assert r.status_code == 200, r.text
            assert r.json()["result"]["undo_summary"] == "There was nothing to take back."
            assert await _labels_on(env, ds["id"], "keep") == ["a.png"]

    run(scenario())


def test_a_failure_after_the_claim_leaves_the_card_pending(fake_llm, tmp_path, monkeypatch):
    from fastapi import HTTPException

    from backend.services import label_service

    async def refuse(*_a, **_k):
        raise HTTPException(409, "Dataset is busy (restore). Try again when it finishes.")

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'add_label "x" uncaptioned')
            p = await _preview(env, chat_id, a["id"])
            # The claim and the new label are made before the assignment refuses.
            monkeypatch.setattr(label_service, "assign", refuse)
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 409, r.text
            assert (await _action(env, a["id"])).status == "pending"
            async with env.Session() as db:
                assert (await db.execute(select(Label).where(Label.name == "x"))).first() is None
                assert (await db.execute(select(ChatActionChange))).first() is None

    run(scenario())


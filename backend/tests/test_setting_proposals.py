"""Proposals that set the dataset's goal, target resolution, caption token limit or
default licence, or
dismiss a finding (M12 follow-up batch C): the `set` and `dismiss` lines of the
`crucible-notes` block, against the fake LLM server. See docs/dev/analyst/proposals.md.
"""
from sqlalchemy import select

from backend.models import ChatProposal
from backend.models.notes import DatasetNoteItem, NoteItemHistory
from backend.services.note_proposals import parse
from backend.tests.conftest import API, api_env, run
from backend.tests.fake_llm import SETTINGS_MALFORMED_TEXT, Reply
from backend.tests.test_chat_send import _send, _setup
from backend.tests.test_note_proposals import _act

ALL_ON = {"numbers": True, "identity": True, "notes": True, "tags": True, "captions": True,
          "file_names": True, "sources": True, "images": False}


def _block(*lines: str) -> str:
    return "```crucible-notes\n" + "\n".join(lines) + "\n```"


# --- The parser ---------------------------------------------------------------


def test_set_and_dismiss_lines_parse_forgivingly():
    ops = [(p.op, p.section, p.text, p.finding_id) for p in parse(_block(
        "- SET Goal: A LoRA of Pip.",
        "set target resolution 1024px",
        "set caption token limit 512 tokens",
        "Set Token-Limit: 256.",
        "set default licence: cc-by-4.0.",
        "set license `CC0-1.0`",
        "dismiss [[finding:tag_everywhere]]: The tag is the trigger word.",
        "Dismiss finding:Blurry   They are soft on purpose.",
    ))]
    assert ops == [
        ("set", "goal", "A LoRA of Pip.", None),
        ("set", "target_resolution", "1024", None),
        ("set", "caption_token_limit", "512", None),
        ("set", "caption_token_limit", "256", None),
        ("set", "license", "CC-BY-4.0", None),
        ("set", "license", "CC0-1.0", None),
        ("dismiss", "dismissal", "The tag is the trigger word.", "tag_everywhere"),
        ("dismiss", "dismissal", "They are soft on purpose.", "blurry"),
    ]


def test_set_and_dismiss_lines_are_strict_about_meaning():
    # The fake's corpus: only the unknown finding parses (store drops it, since the
    # context never showed it); everything else is no value its field takes.
    assert [(p.op, p.finding_id) for p in parse(SETTINGS_MALFORMED_TEXT)] == [("dismiss", "not_a_finding")]
    assert parse(_block(
        "set goal",                              # no value
        "set goal: " + "x" * 2001,               # past GOAL_MAX_LEN: dropped, never cut
        "set target_resolution: 99999",          # out of range
        "set target_resolution: twelve",
        "set target_resolution: 1024x768",
        "set caption_token_limit: 4097",         # out of range
        "set caption_token_limit: lots",
        "set caption_token_limit: 512x2",
        "set license: other:mine",               # free text is never a licence here
        "set goalkeeper: x",                     # the field ends at a word boundary
        "dismiss tag_everywhere: " + "y" * 501,  # past the dismiss route's 500
        "dismiss duplicates found: ok",          # a bare finding needs its colon
        "dismiss blurry soft on purpose",
        "clear goal",
    )) == []


# --- Store, accept, reject, undo ------------------------------------------------


async def _dataset(env, ds_id: str) -> dict:
    return (await env.client.get(f"{API}/datasets/{ds_id}")).json()


async def _health(env, ds_id: str) -> dict:
    return (await env.client.get(f"{API}/datasets/{ds_id}/health")).json()


def test_a_settings_reply_proposes_each_change_to_accept_and_undo(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            assert "small_dataset" in {f["id"] for f in (await _health(env, ds["id"]))["findings"]}
            _r, events = await _send(env, chat_id, "[[fake:settings]] Set it up")
            props = events[-1][1]["proposals"]
            assert [(p["op"], p["section"], p["target_text"], p["new_text"]) for p in props] == [
                ("set", "goal", "", "A LoRA of the character Pip."),
                ("set", "target_resolution", "", "1024"),
                ("set", "license", "", "CC-BY-4.0"),
                ("dismiss", "dismissal", None, "It is a test set; its size does not matter."),
                ("set", "caption_token_limit", "", "512"),
            ]
            goal, res, lic, dismiss, tokens = props
            assert lic["count_at_proposal"] == 1  # the one image takes the default
            assert dismiss["finding_id"] == "small_dataset"

            for p in props:
                r = await _act(env, chat_id, p["id"], "accept")
                assert r.status_code == 200, r.text
            d = await _dataset(env, ds["id"])
            assert (d["goal"], d["target_resolution"], d["license"]) == ("A LoRA of the character Pip.", 1024, "CC-BY-4.0")
            assert d["caption_token_limit"] == 512
            # The limit reaches the Stats buckets at once.
            stats = (await env.client.get(f"{API}/datasets/{ds['id']}/stats")).json()
            assert stats["caption_token_edges"][-1] == 512
            health = await _health(env, ds["id"])
            assert "small_dataset" in {f["id"] for f in health["dismissed"]}
            async with env.Session() as db:
                note = (await db.execute(select(DatasetNoteItem))).scalars().one()
                assert (note.finding_id, note.source_chat_id, note.permanent) == ("small_dataset", chat_id, False)
                (h,) = (await db.execute(select(NoteItemHistory))).scalars().all()
                assert (h.op, h.actor, h.chat_id) == ("add", "llm", chat_id)

            # Undo puts every field back and takes the dismissal away.
            for p in props:
                r = await _act(env, chat_id, p["id"], "undo")
                assert r.status_code == 200, r.text
                assert r.json()["status"] == "pending"
            d = await _dataset(env, ds["id"])
            assert (d["goal"], d["target_resolution"], d["license"]) == ("", None, "")
            assert d["caption_token_limit"] is None
            assert "small_dataset" in {f["id"] for f in (await _health(env, ds["id"]))["findings"]}

            # Reject changes nothing.
            assert (await _act(env, chat_id, res["id"], "reject")).json()["status"] == "rejected"
            assert (await _dataset(env, ds["id"]))["target_resolution"] is None
            assert (await _act(env, chat_id, tokens["id"], "reject")).json()["status"] == "rejected"
            assert (await _dataset(env, ds["id"]))["caption_token_limit"] is None
    run(scenario())


def test_a_line_the_context_did_not_show_is_dropped(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            # Identity off: the goal was not shown, so it cannot be set.
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {**ALL_ON, "identity": False}})
            assert r.status_code == 200, r.text
            _r, events = await _send(env, chat_id, "[[fake:settings]] Set it up")
            assert [p["section"] for p in events[-1][1]["proposals"]] == [
                "target_resolution", "license", "dismissal", "caption_token_limit",
            ]

            # Numbers off: no resolution, token limit, licence or findings were shown; only
            # the goal is left.
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {**ALL_ON, "numbers": False}})
            assert r.status_code == 200, r.text
            _r, events = await _send(env, chat_id, "[[fake:settings]] Again")
            assert [p["section"] for p in events[-1][1]["proposals"]] == ["goal"]

            # Malformed lines, an unknown finding, and a value the field already holds.
            _r, events = await _send(env, chat_id, "[[fake:settings-malformed]] Once more")
            assert events[-1][1]["proposals"] == []
            r = await env.client.patch(f"{API}/datasets/{ds['id']}", json={"target_resolution": 1024})
            assert r.status_code == 200, r.text
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": ALL_ON})
            fake_llm.replies.append(Reply(text=_block("set target_resolution: 1024", "set target_resolution: 768")))
            _r, events = await _send(env, chat_id, "Same again")
            assert [p["new_text"] for p in events[-1][1]["proposals"]] == ["768"]

            # A second line for one field or one finding: the first stands.
            fake_llm.replies.append(Reply(text=_block(
                "set target_resolution: 768", "set target_resolution: 512",
                "dismiss small_dataset: first reason", "dismiss small_dataset: second reason",
            )))
            _r, events = await _send(env, chat_id, "Twice")
            assert [p["new_text"] for p in events[-1][1]["proposals"]] == ["768", "first reason"]
    run(scenario())


def test_the_baseline_is_what_the_reply_saw_not_the_value_at_its_end(fake_llm, tmp_path):
    """An edit by hand while the reply is written must make the proposal stale, never
    become its "before": accepting would otherwise overwrite a value the model never saw."""
    from backend.services import chat_runner

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            real_finish = chat_runner._finish

            async def finish_after_a_hand_edit(*args, **kwargs):
                r = await env.client.patch(f"{API}/datasets/{ds['id']}", json={"target_resolution": 768})
                assert r.status_code == 200, r.text
                return await real_finish(*args, **kwargs)

            chat_runner._finish = finish_after_a_hand_edit
            try:
                _r, events = await _send(env, chat_id, "[[fake:settings]] Set it up")
            finally:
                chat_runner._finish = real_finish
            res = next(p for p in events[-1][1]["proposals"] if p["section"] == "target_resolution")
            assert res["target_text"] == ""  # what the context showed: unset
            assert (await _act(env, chat_id, res["id"], "accept")).status_code == 409
            assert (await _dataset(env, ds["id"]))["target_resolution"] == 768
    run(scenario())


def test_the_prompt_offers_only_what_the_context_shows(fake_llm, tmp_path):
    from backend.tests.test_analyst_context import _build

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            prompt = lambda built: built.messages[0].content.split("# Context", 1)[0]  # noqa: E731
            everything = prompt(await _build(env, chat_id, ALL_ON))
            assert "set goal:" in everything and "set license:" in everything and "dismiss tag_everywhere" in everything
            goal_only = prompt(await _build(env, chat_id, {**ALL_ON, "numbers": False}))
            assert "set goal:" in goal_only and "set license:" not in goal_only and "dismiss " not in goal_only
            numbers_only = prompt(await _build(env, chat_id, {**ALL_ON, "identity": False}))
            assert "set goal:" not in numbers_only and "set target_resolution:" in numbers_only
            assert "set caption_token_limit:" in numbers_only
            assert "set caption_token_limit:" not in goal_only
            neither = prompt(await _build(env, chat_id, {**ALL_ON, "identity": False, "numbers": False}))
            assert "set goal" not in neither and "set target_resolution" not in neither
            assert "dismiss tag_everywhere" not in neither
            assert "A licence is one of" not in neither
    run(scenario())


def test_a_setting_changed_by_hand_is_never_overwritten(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            _r, events = await _send(env, chat_id, "[[fake:settings]] Set it up")
            goal, res, *_rest = events[-1][1]["proposals"]

            # Changed since the reply: accepting would replace a value the card never showed.
            await env.client.patch(f"{API}/datasets/{ds['id']}", json={"target_resolution": 768})
            assert (await _act(env, chat_id, res["id"], "accept")).status_code == 409
            async with env.Session() as db:
                assert (await db.get(ChatProposal, res["id"])).status == "stale"
            assert (await _dataset(env, ds["id"]))["target_resolution"] == 768

            # Accepted, then changed by hand: Undo leaves the hand's value alone.
            assert (await _act(env, chat_id, goal["id"], "accept")).status_code == 200
            await env.client.patch(f"{API}/datasets/{ds['id']}", json={"goal": "My own goal"})
            assert (await _act(env, chat_id, goal["id"], "undo")).status_code == 409
            assert (await _dataset(env, ds["id"]))["goal"] == "My own goal"
            async with env.Session() as db:
                assert (await db.get(ChatProposal, goal["id"])).status == "accepted"
    run(scenario())


def test_a_dismissal_of_a_finding_gone_since_is_stale(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            _r, events = await _send(env, chat_id, "[[fake:settings]] Set it up")
            dismiss = events[-1][1]["proposals"][3]
            r = await env.client.post(f"{API}/datasets/{ds['id']}/health/dismiss",
                                      json={"finding_id": "small_dataset", "reason": "Mine"})
            assert r.status_code == 201, r.text
            assert (await _act(env, chat_id, dismiss["id"], "accept")).status_code == 409
            async with env.Session() as db:
                assert (await db.get(ChatProposal, dismiss["id"])).status == "stale"
                notes = (await db.execute(select(DatasetNoteItem))).scalars().all()
            assert [n.text for n in notes] == ["Mine"]
    run(scenario())


def test_a_resurfaced_finding_is_dismissed_again_and_undo_restores_the_old_reason(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            r = await env.client.post(f"{API}/datasets/{ds['id']}/health/dismiss",
                                      json={"finding_id": "small_dataset", "reason": "Old reason"})
            old_id = r.json()["id"]
            # The count then was 0, so today's count is more than twice it: resurfaced.
            async with env.Session() as db:
                old = await db.get(DatasetNoteItem, old_id)
                old.fingerprint = {"count": 0, "bucket": 0}
                await db.commit()
            finding = next(f for f in (await _health(env, ds["id"]))["findings"] if f["id"] == "small_dataset")
            assert finding["resurfaced"] is True

            _r, events = await _send(env, chat_id, "[[fake:settings]] Set it up")
            dismiss = events[-1][1]["proposals"][3]
            assert (await _act(env, chat_id, dismiss["id"], "accept")).status_code == 200
            async with env.Session() as db:
                live = (await db.execute(select(DatasetNoteItem).where(DatasetNoteItem.deleted_at.is_(None)))).scalars().all()
            assert [n.text for n in live] == ["It is a test set; its size does not matter."]

            assert (await _act(env, chat_id, dismiss["id"], "undo")).status_code == 200
            async with env.Session() as db:
                live = (await db.execute(select(DatasetNoteItem).where(DatasetNoteItem.deleted_at.is_(None)))).scalars().all()
            assert [(n.id, n.text) for n in live] == [(old_id, "Old reason")]
    run(scenario())


def test_the_context_states_the_default_licence_but_never_a_custom_ones_text(fake_llm, tmp_path):
    from backend.tests.test_analyst_context import _build

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            for value, line in (
                ("", "Default licence: not set"),
                ("CC-BY-4.0", "Default licence: CC-BY-4.0 ("),
                ("other:Ask me first", "Default licence: a custom licence (its text is not shared)."),
            ):
                r = await env.client.patch(f"{API}/datasets/{ds['id']}", json={"license": value})
                assert r.status_code == 200, r.text
                system = (await _build(env, chat_id, ALL_ON)).messages[0].content
                assert line in system
                assert "Ask me first" not in system
            # It is a number, so it goes with the numbers.
            system = (await _build(env, chat_id, {**ALL_ON, "numbers": False})).messages[0].content
            assert "Default licence" not in system.split("# Context", 1)[1]
    run(scenario())

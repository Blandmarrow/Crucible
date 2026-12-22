"""Decision 25 Step 3 — Analyst memory and feedback:

1. One-line pure tool-call digest under past replies in `_history` (never carrying
   arguments, never reading `<dataset-data>`, omitted on withheld replies).
2. Stored privacy-safe reasons for dropped action lines (`dropped_actions`), shown under
   the reply and passed to the next turn, plus `## Actions in this chat` with privacy
   filtering on labels, folders, caption text, and content-group names.
3. Reply-scoped ref ceilings (`refs_ceiling`) and made-up ref detection (`invalid_refs`),
   reaching both the user and the next request.
"""
import json
import re

from backend.models import (
    BackgroundJob,
    Chat,
    ChatAction,
    ChatMessage,
    ChatToolCall,
)
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import analyst_actions
from backend.services.analyst_context import (
    DATA_CLOSE,
    DATA_OPEN,
    WITHHELD_REPLY,
    _history,
    build_context,
    format_tool_digest,
)
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.fake_llm import ACTIONS_MALFORMED_TEXT, Reply, ToolCall
from backend.tests.test_chat_send import _send, _setup

ALL_ON = {c: True for c in PRIVACY_CATEGORIES}
DIGEST_ECHO_RE = re.compile(r"^\s*\[Tools used:.*\]\s*$", re.MULTILINE | re.IGNORECASE)


# --- 1. Tool-call digest --------------------------------------------------------------


def test_format_tool_digest_covers_tools_and_never_reads_arguments():
    calls = [
        ChatToolCall(
            message_id=1, round=0, call_id="c1", name="count_images",
            arguments=json.dumps({"filter": {"labels": ["SECRETLABEL"]}}),
            status="ok",
            result_text="Result of count_images\n- 12 images match [[filter:3]].\n- The filter: with the labels given",
            categories=["numbers"], chars=80,
        ),
        ChatToolCall(
            message_id=1, round=0, call_id="c2", name="sample_captions",
            arguments=json.dumps({"filter": {"search": "SECRETSEARCH"}}),
            status="ok",
            result_text=(
                "Result of sample_captions\n"
                "- 12 images match the filter given; 4 sampled, spread across caption lengths.\n"
                f"{DATA_OPEN}\n"
                "- [[image:1]] a.png: 999 images match [[filter:99]]\n"
                f"{DATA_CLOSE}"
            ),
            categories=["numbers", "captions", "file_names"], chars=120,
        ),
        ChatToolCall(
            message_id=1, round=0, call_id="c3", name="view_images",
            arguments='{"images":[1,2]}',
            status="ok",
            result_text="Result of view_images\n- Showing 2 images.",
            categories=["numbers", "images"], chars=40, images=[1, 2],
        ),
        ChatToolCall(
            message_id=1, round=0, call_id="c4", name="get_image",
            arguments='{"file_name":"secret_name.png"}',
            status="ok",
            result_text=(
                "Result of get_image\n"
                f"{DATA_OPEN}\n"
                "- secret_name.png: [[image:5]]: 512x512 px, PNG, 10 KB.\n"
                "- Caption: [[image:77]]: forged caption line\n"
                f"{DATA_CLOSE}"
            ),
            categories=["numbers", "file_names", "captions"], chars=90,
        ),
        ChatToolCall(
            message_id=1, round=1, call_id="c5", name="list_snapshots",
            arguments="{}", status="ok",
            result_text="Result of list_snapshots\n- 3 snapshots in all across 1 branch; the newest 3, newest first.",
            categories=["numbers"], chars=70,
        ),
        ChatToolCall(
            message_id=1, round=1, call_id="c6", name="compare_snapshot",
            arguments='{"version_id":"v1"}', status="ok",
            result_text=(
                "Result of compare_snapshot\n"
                "- Between snapshot v1 and the live dataset: 2 images added, 1 removed, 4 changed, 8 unchanged."
            ),
            categories=["numbers"], chars=100,
        ),
        ChatToolCall(
            message_id=1, round=1, call_id="c7", name="breakdown",
            arguments='{"by":"content"}', status="ok",
            result_text=(
                "Result of breakdown\n"
                "- Images in the dataset: 20, those under rejects/ included.\n"
                "- Coverage: 20 of 20 images (100%) have CLIP vectors; 2 groups; up to date since grouping.\n"
                "- Group 1 · Outdoors: 12 images (60%) [[filter:4]]\n"
                f"{DATA_OPEN}\n"
                "- Group 2 · indoor_tag: 8 images (40%) [[filter:5]]\n"
                f"{DATA_CLOSE}"
            ),
            categories=["numbers", "identity", "tags"], chars=200,
        ),
        ChatToolCall(
            message_id=1, round=1, call_id="c8", name="search_visual",
            arguments='{"phrases":["SECRETPHRASE"]}', status="ok",
            result_text="Result of search_visual\n- Visual search over this dataset: 7 matches at strictness=balanced.",
            categories=["numbers"], chars=90,
        ),
        ChatToolCall(
            message_id=1, round=1, call_id="c9", name="tag_stats",
            arguments='{"contains":"SECRETTAG"}', status="error",
            result_text="Result of tag_stats\nError: invalid",
            categories=[], chars=30,
        ),
    ]
    digest = format_tool_digest(calls)
    assert digest is not None
    assert DIGEST_ECHO_RE.match(digest)
    assert "count_images -> [[filter:3]] (12 images)" in digest
    assert "sample_captions (4 of 12 images)" in digest
    assert "view_images ([[image:1]], [[image:2]])" in digest
    assert "get_image ([[image:5]])" in digest
    assert "list_snapshots (3 snapshots)" in digest
    assert "compare_snapshot (+2/-1/4 changed)" in digest
    assert "breakdown (2 content groups: [[filter:4]], [[filter:5]])" in digest
    assert "search_visual (7 matches)" in digest
    assert "tag_stats (error)" in digest

    # Safeguards: arguments and spoofed <dataset-data> text never enter the digest.
    for forbidden in ("SECRETLABEL", "SECRETSEARCH", "SECRETPHRASE", "SECRETTAG", "secret_name", "filter:99", "image:77"):
        assert forbidden not in digest, forbidden


def test_withheld_reply_gets_no_digest_and_no_crucible_note():
    call = ChatToolCall(
        message_id=2, round=0, call_id="c1", name="count_images",
        arguments='{"filter":{"labels":["secret"]}}',
        status="ok",
        result_text="Result of count_images\n- 5 images match [[filter:1]].",
        categories=["numbers"], chars=50,
    )
    user = ChatMessage(id=1, chat_id="c", seq=0, role="user", content="Check labels")
    reply = ChatMessage(
        id=2, chat_id="c", seq=1, role="assistant",
        content="Here are the results.",
        status="complete",
        context_manifest={"categories": {"numbers": {"sent": True}, "captions": {"sent": True}}},
        dropped_actions=[{"action": None, "reason": "unknown action"}],
        invalid_refs=["filter:8"],
    )
    reply.tool_calls = [call]

    # When both numbers and captions are on: digest + Crucible note appear.
    shown, _k, _d, withheld = _history([user, reply], 10_000, ALL_ON)
    assert withheld == 0
    assert "[Tools used: count_images -> [[filter:1]] (5 images)]" in shown[1].content
    assert "[Crucible note:" in shown[1].content
    assert "unknown action" in shown[1].content
    assert "[[filter:8]]" in shown[1].content

    # When captions is off: reply is withheld with NO digest and NO Crucible note.
    no_caps = {**ALL_ON, "captions": False}
    hidden, _k, _d, withheld = _history([user, reply], 10_000, no_caps)
    assert withheld == 1
    assert hidden[1].content == WITHHELD_REPLY
    assert "[Tools used:" not in hidden[1].content
    assert "[Crucible note:" not in hidden[1].content


# --- 2. Dropped action lines ----------------------------------------------------------


def test_dropped_actions_recorded_shown_and_sent_to_next_turn(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)

            # A reply with `set license: research-only` inside a crucible-actions block
            # plus an invalid filter ref and a non-existent label on remove_label.
            fake_llm.replies.append(Reply(text=(
                "I suggest these.\n\n"
                "```crucible-actions\n"
                "set license: research-only\n"
                'remove_label "SECRETLABEL_NEVER_EXIST" all\n'
                'add_label "ok" filter:99\n'
                "update_content_groups all\n"
                "```\n"
            )))
            r, events = await _send(env, chat_id, "Apply these actions.")
            assert r.status_code == 200, r.text
            done = events[-1][1]
            assert done["actions"] == []
            dropped = done["dropped_actions"]
            assert dropped is not None and len(dropped) == 4
            reasons = [d["reason"] for d in dropped]
            assert "unknown action" in reasons
            assert "label does not exist" in reasons
            assert "unknown filter number 99" in reasons
            assert "update_content_groups uses a crucible-content-groups block" in reasons
            # Safeguard: label name never leaks into stored dropped reasons.
            assert "SECRETLABEL_NEVER_EXIST" not in json.dumps(dropped)

            # GET /chats/{id} returns the stored dropped reasons for the UI.
            chat_data = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert chat_data["messages"][-1]["dropped_actions"] == dropped

            # Next turn's request to the model carries the Crucible note with the reasons.
            fake_llm.replies.append(Reply(text="Understood."))
            r2, _ = await _send(env, chat_id, "Why did nothing appear?")
            assert r2.status_code == 200, r2.text
            req_msgs = fake_llm.requests[-1]["json"]["messages"]
            prior_assistant = [m["content"] for m in req_msgs if m["role"] == "assistant"][-1]
            assert "[Crucible note:" in prior_assistant
            note_line = prior_assistant.split("[Crucible note:", 1)[1]
            assert "4 action suggestions dropped" in note_line
            assert "unknown action" in note_line
            assert "SECRETLABEL_NEVER_EXIST" not in note_line

    run(scenario())


def test_malformed_corpus_and_privacy_off_blocks_record_dropped_reasons(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            fake_llm.replies.append(Reply(text=ACTIONS_MALFORMED_TEXT))
            r, events = await _send(env, chat_id, "Try malformed actions.")
            assert r.status_code == 200, r.text
            done = events[-1][1]
            assert done["actions"] == []
            dropped = done["dropped_actions"]
            assert dropped and len(dropped) == 5
            reasons = [d["reason"] for d in dropped]
            assert "unknown action" in reasons
            assert any("does not apply to that finding" in x for x in reasons)
            assert any("needs a scope" in x for x in reasons)

            # With numbers turned off, a crucible-actions block still records why it was dropped.
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {**ALL_ON, "numbers": False}})
            fake_llm.replies.append(Reply(text="Try.\n\n```crucible-actions\nscore stale_scores\n```"))
            r2, events2 = await _send(env, chat_id, "Score now.")
            assert r2.status_code == 200, r2.text
            done2 = events2[-1][1]
            assert done2["actions"] == []
            assert done2["dropped_actions"] == [
                {"action": None, "reason": "actions are not available under this chat's privacy settings"}
            ]

    run(scenario())


def test_content_groups_dropped_lines_are_privacy_safe(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            fake_llm.replies.append(Reply(text=(
                "Trying content groups.\n\n"
                "```crucible-content-groups\n"
                "bogus line SECRETGROUP_X\n"
                'add "SECRETGROUP_Y" | examples: images:999\n'
                "```\n"
            )))
            r, events = await _send(env, chat_id, "Update groups.")
            assert r.status_code == 200, r.text
            done = events[-1][1]
            assert done["actions"] == []
            dropped = done["dropped_actions"]
            assert dropped and len(dropped) == 2
            assert all(d["action"] == "update_content_groups" for d in dropped)
            assert "SECRETGROUP_X" not in json.dumps(dropped)
            assert "SECRETGROUP_Y" not in json.dumps(dropped)

    run(scenario())


# --- 3. Past actions in context (with privacy safeguards) -----------------------------


def test_past_actions_in_context_respect_privacy_safeguards(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("act-ds")
            await upload_image(env, ds["id"], name="a.png", data=png_bytes((200, 10, 10)), subfolder="SECRETFOLDER")
            prov = (await env.client.post(
                f"{API}/providers/", json={"name": "local", "base_url": "http://localhost:9/v1"},
            )).json()
            chat_id = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]

            async with env.Session() as db:
                job = BackgroundJob(
                    dataset_id=ds["id"], job_type="quality_score", status="completed",
                    label="Analyst: Score", total_items=4, done_items=4,
                )
                db.add(job)
                await db.flush()
                m0 = ChatMessage(chat_id=chat_id, seq=0, role="user", content="Run actions")
                m1 = ChatMessage(
                    chat_id=chat_id, seq=1, role="assistant", content="Done.", status="complete",
                    context_manifest={"categories": {"numbers": {"sent": True}}},
                )
                db.add_all([m0, m1])
                await db.flush()
                db.add_all([
                    ChatAction(
                        message_id=m1.id, seq=0, action="add_label", scope_kind="all",
                        arg="SECRETLABEL", count_at_proposal=4, status="done",
                        result={"label": "SECRETLABEL", "added": 4, "summary": 'Added "SECRETLABEL" to 4 images.'},
                    ),
                    ChatAction(
                        message_id=m1.id, seq=1, action="move_to_rejects", scope_kind="finding",
                        finding_id="blurry", count_at_proposal=2, status="done",
                        result={"moved": 2, "folders": ["rejects/SECRETFOLDER"], "summary": "Moved 2."},
                    ),
                    ChatAction(
                        message_id=m1.id, seq=2, action="replace_text", scope_kind="all",
                        arg="SECRETCAP_OLD", arg2="SECRETCAP_NEW", count_at_proposal=3, status="undone",
                        result={"changed": 3, "undo_restored": 3},
                    ),
                    ChatAction(
                        message_id=m1.id, seq=3, action="merge_tags", scope_kind="all",
                        arg="SECRETTAG_A", arg2="SECRETTAG_B", count_at_proposal=1, status="rejected",
                    ),
                    ChatAction(
                        message_id=m1.id, seq=4, action="update_content_groups", scope_kind="content_groups",
                        scope_refs={"ops": [{"op": "add", "name": "SECRETGROUP"}]}, count_at_proposal=1,
                        status="done",
                        result={"did_regroup": True, "summary": 'Created custom group "SECRETGROUP".'},
                    ),
                    ChatAction(
                        message_id=m1.id, seq=5, action="score", scope_kind="finding",
                        finding_id="unscored_technical", count_at_proposal=4, status="done",
                        result={"images": 4, "checks": ["technical"], "score_job_id": job.id},
                    ),
                ])
                await db.commit()

            async def build_with(overrides: dict[str, bool]):
                async with env.Session() as db:
                    chat = await db.get(Chat, chat_id)
                    chat.privacy = {**ALL_ON, **overrides}
                    await db.commit()
                    return await build_context(db, chat)

            # All categories ON: every action, state, count, and name appears.
            full = await build_with({})
            sys_full = full.messages[0].content
            assert "## Actions in this chat" in sys_full
            assert "SECRETLABEL" in sys_full and "labeled 4 images" in sys_full
            assert "rejects/SECRETFOLDER/" in sys_full and "moved 2 images" in sys_full
            assert "SECRETCAP_OLD" in sys_full and "SECRETCAP_NEW" in sys_full and "undone" in sys_full
            assert "SECRETTAG_A" in sys_full and "rejected by user" in sys_full
            assert "SECRETGROUP" in sys_full
            assert "job completed" in sys_full
            # Manifest marks exposed categories as sent.
            for cat in ("tags", "file_names", "captions", "identity"):
                assert full.manifest.categories[cat].sent is True, cat

            # Tags OFF: label & tag names disappear; counts stay.
            no_tags = (await build_with({"tags": False})).messages[0].content
            assert "SECRETLABEL" not in no_tags and "SECRETTAG_A" not in no_tags and "SECRETTAG_B" not in no_tags
            assert "labeled 4 images" in no_tags

            # File names OFF: subfolder path disappears; generic rejects/ and count stay.
            no_names = (await build_with({"file_names": False})).messages[0].content
            assert "SECRETFOLDER" not in no_names
            assert "moved 2 images to rejects/" in no_names

            # Captions OFF: caption edit strings disappear; count + undone stay.
            no_caps = (await build_with({"captions": False})).messages[0].content
            assert "SECRETCAP_OLD" not in no_caps and "SECRETCAP_NEW" not in no_caps
            assert "changed 3 captions" in no_caps

            # Identity OFF: content-group summary disappears; op count + regrouped stay.
            no_ident = (await build_with({"identity": False})).messages[0].content
            assert "SECRETGROUP" not in no_ident
            assert "1 change (regrouped)" in no_ident

            # Numbers OFF: entire section disappears.
            no_nums = (await build_with({"numbers": False})).messages[0].content
            assert "## Actions in this chat" not in no_nums

    run(scenario())


# --- 4. Reply-scoped ref ceilings and made-up numbers ---------------------------------


def test_reply_scoped_ref_ceiling_and_made_up_numbers(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            # Mark model as tool-capable so turn 2 can issue real refs via tools.
            r_probe = await env.client.post(f"{API}/providers/{prov['id']}/probe-tools", json={})
            assert r_probe.status_code == 200 and r_probe.json()["ok"] is True

            # Turn 1 invents [[filter:1]] and [[image:1]] before any refs exist in the chat.
            fake_llm.replies.append(Reply(text="Check [[filter:1]] and [[image:1]] right now."))
            r1, ev1 = await _send(env, chat_id, "What should I inspect?")
            assert r1.status_code == 200, r1.text
            done1 = ev1[-1][1]
            assert done1["refs_ceiling"] == {"image": 0, "filter": 0}
            assert done1["invalid_refs"] == ["filter:1", "image:1"]

            # Turn 2 uses tools to genuinely issue image 1 and filter 1, and cites both.
            fake_llm.replies.append(Reply(
                text="",
                tool_calls=[
                    ToolCall("sample_captions", "{}"),
                    ToolCall("count_images", json.dumps({"filter": {"captioned": False}})),
                ],
                finish_reason="tool_calls",
            ))
            fake_llm.replies.append(Reply(text="Real refs: [[filter:1]] and [[image:1]]."))
            r2, ev2 = await _send(env, chat_id, "Now actually check.")
            assert r2.status_code == 200, r2.text
            done2 = ev2[-1][1]
            assert done2["refs_ceiling"] == {"image": 1, "filter": 1}
            assert done2["invalid_refs"] is None

            # Turn 2's first request warned the model about Turn 1's made-up numbers.
            # Requests: [probe_call1, probe_call2, turn1, turn2_round0, turn2_round1]
            turn2_round0 = fake_llm.requests[-2]["json"]["messages"]
            turn1_in_history = [m["content"] for m in turn2_round0 if m["role"] == "assistant"][-1]
            assert "[Crucible note:" in turn1_in_history
            assert "[[filter:1]]" in turn1_in_history and "[[image:1]]" in turn1_in_history

            # Turn 3's request carries Turn 2's tool-call digest and NO Crucible note on Turn 2.
            fake_llm.replies.append(Reply(text="Got it."))
            r3, _ = await _send(env, chat_id, "Go on.")
            assert r3.status_code == 200, r3.text
            turn3_msgs = fake_llm.requests[-1]["json"]["messages"]
            turn2_in_history = [m["content"] for m in turn3_msgs if m["role"] == "assistant"][-1]
            assert "[Tools used:" in turn2_in_history
            assert "count_images -> [[filter:1]]" in turn2_in_history
            assert "[Crucible note:" not in turn2_in_history

            # GET /chats/{id} preserves Turn 1's 0/0 ceiling even after Turn 2 issued 1/1.
            chat = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assistant_msgs = [m for m in chat["messages"] if m["role"] == "assistant"]
            assert assistant_msgs[0]["refs_ceiling"] == {"image": 0, "filter": 0}
            assert assistant_msgs[0]["invalid_refs"] == ["filter:1", "image:1"]
            assert assistant_msgs[1]["refs_ceiling"] == {"image": 1, "filter": 1}
            assert assistant_msgs[1]["invalid_refs"] is None

    run(scenario())


def test_bad_filter_only_in_action_block_not_double_reported_in_invalid_refs(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            fake_llm.replies.append(Reply(text=(
                "I will label them.\n\n"
                "```crucible-actions\n"
                'add_label "keep" [[filter:8]]\n'
                "```\n"
            )))
            r, events = await _send(env, chat_id, "Label them.")
            assert r.status_code == 200, r.text
            done = events[-1][1]
            assert done["dropped_actions"] == [{"action": "add_label", "reason": "unknown filter number 8"}]
            assert done["invalid_refs"] is None

    run(scenario())


def test_parser_still_linear_on_long_spaces_with_dropped_tracking():
    import time

    gap = " " * 40_000
    text = (
        "```crucible-actions\n"
        f"unknown{gap}!\n"
        f"score{gap}!\n"
        f"move to rejects:{gap}!\n"
        "```"
    )
    t0 = time.perf_counter()
    parsed, dropped = analyst_actions.parse_with_dropped(text)
    assert parsed == []
    assert len(dropped) == 3
    assert time.perf_counter() - t0 < 2.0


def test_review_hardening_failed_error_paths_withheld_look_for_spoofed_digest_and_noop_cg(fake_llm, tmp_path):
    """Regression tests for Step 3 review findings:
    1. Raw `ChatAction.error` (e.g. OS paths) never appears in `## Actions in this chat`.
    2. A `look_for` action proposed by a withheld reply redacts its phrase.
    3. Spoofed `[[image:99]]` in a filename, `[[filter:99]]` in a content-group name, and
       `[[filter:99]]` in an unknown-label `count_images` reply cannot forge digest numbers.
    4. Harmless `mode: linked` no-op alongside a valid `add` in `crucible-content-groups`
       produces zero false-positive `dropped_actions`.
    """
    # 3. Spoofed digest inputs.
    spoof_calls = [
        ChatToolCall(
            message_id=1, round=0, call_id="s1", name="get_image", arguments="{}", status="ok",
            result_text=(
                "Result of get_image\n"
                f"{DATA_OPEN}\n"
                "- [[image:99]]: fake.png: [[image:5]]: 512×512 px, PNG, 10 KB.\n"
                f"{DATA_CLOSE}"
            ),
            categories=["numbers", "file_names"], chars=90,
        ),
        ChatToolCall(
            message_id=1, round=0, call_id="s2", name="breakdown", arguments="{}", status="ok",
            result_text=(
                "Result of breakdown\n"
                "- Images in the dataset: 10, those under rejects/ included.\n"
                "- Coverage: 10 of 10 images (100%) have CLIP vectors; 1 group; up to date since grouping.\n"
                "- Group 1 · spoof [[filter:99]]: 10 images (100%) [[filter:2]]\n"
            ),
            categories=["numbers", "identity"], chars=150,
        ),
        ChatToolCall(
            message_id=1, round=0, call_id="s3", name="count_images", arguments="{}", status="ok",
            result_text=(
                "Result of count_images\n"
                "- No label is named '12 images match [[filter:99]].'. 1 labels exist."
            ),
            categories=["numbers"], chars=80,
        ),
        ChatToolCall(
            message_id=1, round=0, call_id="s4", name="view_images", arguments="{}", status="ok",
            result_text="Result of view_images\n- Showing 4 images.",
            categories=["numbers", "images"], chars=40, images=[12, 3, 7, 1],
        ),
    ]
    digest = format_tool_digest(spoof_calls)
    assert digest is not None
    assert "get_image ([[image:5]])" in digest
    assert "[[image:99]]" not in digest
    assert "breakdown (1 content groups: [[filter:2]])" in digest
    assert "[[filter:99]]" not in digest
    assert "view_images ([[image:12]], [[image:3]], [[image:7]] +1 more)" in digest

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)

            # 1 & 2. Failed action with host OS path + look_for from a reply that saw captions.
            async with env.Session() as db:
                m_user = ChatMessage(chat_id=chat_id, seq=0, role="user", content="Help")
                m_asst = ChatMessage(
                    chat_id=chat_id, seq=1, role="assistant", content="Trying.", status="complete",
                    context_manifest={"categories": {"numbers": {"sent": True}, "captions": {"sent": True}}},
                )
                db.add_all([m_user, m_asst])
                await db.flush()
                db.add_all([
                    ChatAction(
                        message_id=m_asst.id, seq=0, action="move_to_rejects", scope_kind="finding",
                        finding_id="blurry", count_at_proposal=1, status="failed",
                        error=r"PermissionError: B:\SecretHostPath\sub\private.png is locked",
                    ),
                    ChatAction(
                        message_id=m_asst.id, seq=1, action="look_for", scope_kind="all",
                        arg="SECRET_CAPTION_PHRASE", count_at_proposal=1, status="pending",
                    ),
                ])
                await db.commit()

            async with env.Session() as db:
                chat = await db.get(Chat, chat_id)
                chat.privacy = {**ALL_ON, "captions": False, "file_names": False}
                await db.commit()
                built = await build_context(db, chat)
            sys_text = built.messages[0].content
            assert "SecretHostPath" not in sys_text
            assert "private.png" not in sys_text
            assert "SECRET_CAPTION_PHRASE" not in sys_text
            assert "look_for (phrase not shared)" in sys_text

            # 4. Harmless `mode: linked` no-op alongside a valid `add` yields zero dropped_actions.
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": ALL_ON})
            fake_llm.replies.append(Reply(text=(
                "Creating group.\n\n"
                "```crucible-content-groups\n"
                "mode: linked\n"
                'add "Sunsets" | phrases: sunset sky\n'
                "```\n"
            )))
            r, events = await _send(env, chat_id, "Create sunset group.")
            assert r.status_code == 200, r.text
            done = events[-1][1]
            assert len(done["actions"]) == 1
            assert done["dropped_actions"] is None

    run(scenario())

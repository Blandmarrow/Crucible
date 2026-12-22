"""Confirmed custom content-group action (`update_content_groups`, Decision 24 Stage 4):
dedicated `crucible-content-groups` fenced block, linear-time patch parser, privacy gating,
example ref resolution, preview/confirm (Save & Regroup vs Save only), stale config 409,
save-first partial fallback, and Undo restoring prior saved config + active grouping.
"""
import time

import numpy as np
import pytest
from sqlalchemy import select

from backend.ml import clip_text
from backend.models import Chat, ChatAction, ChatActionChange, ContentCustomConfig, ContentGrouping, Dataset, Image
from backend.services import analyst_refs, analyst_tools, content_groups_service, look_for_service
from backend.services.analyst_content_groups import parse_content_groups
from backend.tests.conftest import API, api_env, run
from backend.tests.fake_llm import Reply
from backend.tests.test_chat_actions import _confirm as _raw_confirm
from backend.tests.test_chat_actions import _preview
from backend.tests.test_chat_send import _send, _setup


async def _confirm(env, chat_id: str, aid: int, prev: dict, *, choice: dict | None = None):
    return await _raw_confirm(
        env, chat_id, aid, prev["count"], choice=choice, detail=prev["detail"], snapshot=prev["snapshot"]
    )


def _blk(*lines: str) -> str:
    return "```crucible-content-groups\n" + "\n".join(lines) + "\n```"


def _unit_vec(axis: int) -> np.ndarray:
    v = np.zeros(768, np.float32)
    v[axis] = 1.0
    return v


def _planted_blob(rng: np.random.Generator, axis: int) -> bytes:
    v = np.zeros(768, np.float32)
    v[axis] = 1.0
    v[4:] = rng.normal(0, 0.01, 764)
    v /= np.linalg.norm(v)
    return v.astype(np.float16).tobytes()


async def _seed_vectors(env, ds_id: str, counts: tuple[int, ...] = (12, 10, 8), *, seed: int = 11) -> list[list[str]]:
    """Seed images with orthogonal planted CLIP vectors (no torch needed)."""
    rng = np.random.default_rng(seed)
    out: list[list[str]] = []
    idx = 0
    async with env.Session() as db:
        for axis, count in enumerate(counts):
            ids: list[str] = []
            for _ in range(count):
                img = Image(
                    dataset_id=ds_id,
                    filename=f"cg_{idx:04d}.png",
                    file_path=f"/nowhere/cg_{idx:04d}.png",
                    caption_text=f"sample cluster {axis}",
                    clip_embedding=_planted_blob(rng, axis),
                )
                db.add(img)
                await db.flush()
                ids.append(img.id)
                idx += 1
            out.append(ids)
        await db.commit()
    return out


async def _propose_cg(env, fake_llm, chat_id: str, *lines: str) -> list[dict]:
    fake_llm.replies.append(Reply(text="Proposed custom groups:\n\n" + _blk(*lines) + "\n"))
    r, events = await _send(env, chat_id, "Please update my custom content groups.")
    assert r.status_code == 200, r.text
    return events[-1][1]["actions"]


async def _undo(env, chat_id: str, aid: int):
    return await env.client.post(f"{API}/chats/{chat_id}/actions/{aid}/undo")


async def _custom_cfg(env, ds_id: str) -> dict:
    r = await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds_id})
    assert r.status_code == 200, r.text
    return r.json()


async def _summary(env, ds_id: str) -> dict:
    r = await env.client.get(f"{API}/content-groups/", params={"dataset_id": ds_id})
    assert r.status_code == 200, r.text
    return r.json()


def _mock_clip_encoder(monkeypatch, phrase_axes: dict[str, int]):
    """Patch `look_for_service.clip_available` and `clip_text.encode_texts` to deterministic
    unit vectors, recording `(phrases, on_cpu)` calls."""
    calls: list[tuple[list[str], bool]] = []

    async def fake_encode(phrases: list[str], *, on_cpu: bool = False) -> np.ndarray:
        calls.append((list(phrases), bool(on_cpu)))
        if not phrases:
            return np.empty((0, 768), dtype=np.float32)
        rows = [_unit_vec(phrase_axes.get(p.lower(), 3)) for p in phrases]
        return np.stack(rows, axis=0)

    monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
    monkeypatch.setattr(clip_text, "encode_texts", fake_encode)
    return calls


# --- Parser tests -------------------------------------------------------------


def test_parser_reads_forgiving_forms():
    ops = parse_content_groups(
        "Here you go.\n\n"
        "```Crucible-Content-Groups\n"
        "- mode: independent\n"
        "* strictness: Balanced.\n"
        '1. add "Night city" | phrases: "night cityscape"; neon street | exclude: daytime; bright sky | examples: images:1,4, 7 | paused\n'
        '2) add: “Studio portraits” | examples: images: [[image:2]] [[image:5]]\n'
        'add "Clean add" | phrases: sunset | exclude: none | examples: none\n'
        'edit "Night city" | rename: "Night streets" | phrases: rainy night | exclude: none | examples: none\n'
        'pause: "Night streets".\n'
        'enable "Studio portraits"\n'
        'remove "Old group"\n'
        "regroup\n"
        "```\n"
    )
    assert ops == [
        {"op": "mode", "independent": True},
        {"op": "strictness", "strictness": "balanced"},
        {
            "op": "add",
            "name": "Night city",
            "phrases": ["night cityscape", "neon street"],
            "exclude_phrases": ["daytime", "bright sky"],
            "example_refs": [1, 4, 7],
            "enabled": False,
            "_had_examples": True,
        },
        {
            "op": "add",
            "name": "Studio portraits",
            "phrases": [],
            "exclude_phrases": [],
            "example_refs": [2, 5],
            "enabled": True,
            "_had_examples": True,
        },
        {
            "op": "add",
            "name": "Clean add",
            "phrases": ["sunset"],
            "exclude_phrases": [],
            "example_refs": [],
            "enabled": True,
        },
        {
            "op": "edit",
            "name": "Night city",
            "rename": "Night streets",
            "phrases": ["rainy night"],
            "exclude_phrases": [],
            "example_refs": [],
        },
        {"op": "pause", "name": "Night streets"},
        {"op": "enable", "name": "Studio portraits"},
        {"op": "remove", "name": "Old group"},
        {"op": "regroup"},
    ]


def test_parser_drops_malformed_lines():
    too_many_examples = ",".join(str(i) for i in range(1, 52))
    too_many_phrases = "; ".join(f"p{i}" for i in range(21))
    long_name = "n" * 121
    long_phrase = "p" * 201
    bad = _blk(
        'add "" | phrases: foo',                                 # empty name
        f'add "{long_name}" | phrases: foo',                     # >120 chars
        f'add "A" | phrases: {too_many_phrases}',                # >20 phrases
        f'add "A" | phrases: {long_phrase}',                     # >200 chars phrase
        f'add "A" | examples: images:{too_many_examples}',       # >50 examples
        'add "A" | unknown: bar',                                # unknown key
        'add "A" | phrases: a | phrases: b',                     # duplicate key
        'add "A" trailing junk',                                 # missing pipe
        'edit "A"',                                              # empty edit
        'pause "A" extra words',                                 # trailing words
        'mode: auto',                                            # not linked/independent
        'strictness: extreme',                                   # unknown strictness
        'add "A" | examples: images:abc',                        # non-numeric ref
        'add "A" | rename: "B"',                                 # rename on add
        'random sentence',                                       # unknown verb
    )
    assert parse_content_groups(bad) == []


def test_parser_linear_time_on_long_whitespace():
    # Test both under `MAX_LINE_LEN` (8192, actually exercising every regex) and over-cap.
    for gap_len in (7_500, 40_000):
        gap = " " * gap_len
        lines = [
            'add' + gap + '"A"!',
            'add "A"' + gap + "!",
            'edit "A" | examples: images:1' + gap + "x",
            'mode' + gap + 'invalid',
            'strictness' + gap + 'invalid',
        ]
        began = time.perf_counter()
        assert parse_content_groups(_blk(*lines)) == []
        assert time.perf_counter() - began < 2.0


# --- Privacy, prompt, and tool error tests ------------------------------------


def test_identity_off_hides_and_ignores_update_content_groups(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            # With identity ON (default for free provider): offered + prompt section shown.
            body = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert "update_content_groups" in body["manifest"]["actions_offered"]
            assert "```crucible-content-groups" in body["messages"][0]["content"]

            # Turn identity OFF: not offered, prompt omits block, and a reply's block is ignored.
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"identity": False}})
            assert r.status_code == 200, r.text
            body2 = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert "update_content_groups" not in body2["manifest"]["actions_offered"]
            assert "crucible-content-groups" not in body2["messages"][0]["content"]
            assert "score" in body2["manifest"]["actions_offered"]

            actions = await _propose_cg(env, fake_llm, chat_id, 'add "Night" | phrases: night')
            assert actions == []

            # Calling update_content_groups as a tool gives the right block hint when offered.
            async with env.Session() as db:
                ds_row = await db.get(Dataset, _ds["id"])
                out = await analyst_tools.run_tool(
                    db, ds_row, "update_content_groups", "{}",
                    {"numbers": True, "identity": True}, max_chars=2000, chat_id=chat_id,
                )
            assert "update_content_groups is an action, not a tool" in out.text
            assert "crucible-content-groups block" in out.text

    run(scenario())


# --- Example ref resolution & create/edit/pause/remove flows ------------------


def test_create_batch_save_and_regroup_and_undo_to_empty(fake_llm, tmp_path, monkeypatch):
    calls = _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1, "green": 2})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            clusters = await _seed_vectors(env, ds["id"], (8, 6, 4))
            other_ds = await env.create_dataset("foreign")
            other_clusters = await _seed_vectors(env, other_ds["id"], (2,))

            # Number 2 live images + 1 foreign image in chat refs.
            async with env.Session() as db:
                nums = await analyst_refs.number_images(
                    db, chat_id, [clusters[0][0], clusters[1][0], other_clusters[0][0]]
                )
                await db.commit()
            n_a, n_b, n_foreign = nums[clusters[0][0]], nums[clusters[1][0]], nums[other_clusters[0][0]]

            actions = await _propose_cg(
                env, fake_llm, chat_id,
                "mode: independent",
                "strictness: balanced",
                f'add "Cluster A" | phrases: red | exclude: green | examples: images:{n_a},{n_foreign},999',
                f'add "Cluster B" | examples: images:{n_b}',
                'add "Draft C" | phrases: green | paused',
                'add "Ghost" | examples: images:999',  # example-only with invalid ref -> dropped
            )
            assert len(actions) == 1
            a = actions[0]
            assert a["action"] == "update_content_groups"
            assert a["scope_kind"] == "content_groups"
            assert a["invalidates"] == "content_groups"
            assert a["changes_images"] is False
            # Foreign and nonexistent refs stripped; Ghost dropped.
            ops = a["scope_refs"]["ops"]
            assert [o["op"] for o in ops] == ["mode", "strictness", "add", "add", "add"]
            assert ops[2]["example_refs"] == [n_a]
            assert ops[3]["example_refs"] == [n_b]

            prev = await _preview(env, chat_id, a["id"])
            assert prev["filter_spec"] is None
            assert prev["snapshot"] is False
            assert prev["undo"] is True
            assert prev["changes_images"] is False
            assert prev["refusals"] == []
            assert prev["sample_ids"] == [clusters[0][0], clusters[1][0]]
            assert prev["scope_words"] == "Example images"
            assert prev["choices"][0]["key"] == "apply"
            assert prev["choices"][0]["default"] == "save_and_regroup"
            assert [o["value"] for o in prev["choices"][0]["options"]] == ["save_and_regroup", "save_only"]
            assert prev["detail"]["config_fingerprint"]

            # Turn on clip_text_on_cpu and verify it is respected on Confirm.
            r_set = await env.client.patch(f"{API}/settings/thresholds", json={"clip_text_on_cpu": True})
            assert r_set.status_code == 200, r_set.text

            r = await _confirm(env, chat_id, a["id"], prev, choice={"apply": "save_and_regroup"})
            assert r.status_code == 200, r.text
            done = r.json()
            assert done["status"] == "done"
            assert done["undoable"] is True
            assert done["result"]["did_regroup"] is True
            assert len(calls) == 1 and calls[0][1] is True  # on_cpu=True

            # Double confirm is refused (idempotent).
            r2 = await _confirm(env, chat_id, a["id"], prev, choice={"apply": "save_and_regroup"})
            assert r2.status_code == 409

            cfg = await _custom_cfg(env, ds["id"])
            assert cfg["independent"] is True
            assert cfg["strictness"] == "balanced"
            assert [(g["name"], g["enabled"]) for g in cfg["groups"]] == [
                ("Cluster A", True), ("Cluster B", True), ("Draft C", False),
            ]
            summ = await _summary(env, ds["id"])
            assert summ["grouping"]["mode"] == "custom"
            assert summ["grouping"]["independent"] is True
            assert [g["name"] for g in summ["groups"] if g["kind"] == "custom"] == ["Cluster A", "Cluster B"]

            # Undo restores both empty saved config and cleared active grouping.
            ru = await _undo(env, chat_id, a["id"])
            assert ru.status_code == 200, ru.text
            undone = ru.json()
            assert undone["status"] == "undone"
            assert "cleared the active grouping" in undone["result"]["undo_summary"]

            cfg_after = await _custom_cfg(env, ds["id"])
            assert cfg_after["groups"] == []
            summ_after = await _summary(env, ds["id"])
            assert summ_after["grouping"] is None

    run(scenario())


def test_partial_edit_preserves_untouched_groups_and_save_only(fake_llm, tmp_path, monkeypatch):
    _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1, "green": 2})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            clusters = await _seed_vectors(env, ds["id"], (6, 6, 4))

            # Seed an initial saved config with 3 groups.
            r_init = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "loose",
                "independent": False,
                "groups": [
                    {"name": "Alpha", "phrases": ["red"], "exclude_phrases": ["green"], "example_image_ids": [clusters[0][0]], "enabled": True},
                    {"name": "Beta", "phrases": ["blue"], "exclude_phrases": [], "example_image_ids": [], "enabled": True},
                    {"name": "Gamma", "phrases": ["green"], "exclude_phrases": [], "example_image_ids": [], "enabled": False},
                ],
            })
            assert r_init.status_code == 200, r_init.text

            actions = await _propose_cg(
                env, fake_llm, chat_id,
                'edit "Alpha" | rename: "Alpha v2" | exclude: none | examples: none',
                'enable "Gamma"',
                'pause "Beta"',
            )
            assert len(actions) == 1
            aid = actions[0]["id"]
            prev = await _preview(env, chat_id, aid)
            notes_joined = "\n".join(prev["detail"]["notes"])
            assert 'rename "Alpha" → "Alpha v2"' in notes_joined
            assert "examples cleared" in notes_joined
            assert 'Enable "Gamma"' in notes_joined
            assert 'Pause "Beta"' in notes_joined

            # Choose Save only: no active grouping created, Beta untouched except paused.
            r = await _confirm(env, chat_id, aid, prev, choice={"apply": "save_only"})
            assert r.status_code == 200, r.text
            assert r.json()["result"]["did_regroup"] is False

            cfg = await _custom_cfg(env, ds["id"])
            assert [(g["name"], g["phrases"], g["exclude_phrases"], g["example_image_ids"], g["enabled"]) for g in cfg["groups"]] == [
                ("Alpha v2", ["red"], [], [], True),
                ("Beta", ["blue"], [], [], False),
                ("Gamma", ["green"], [], [], True),
            ]
            assert (await _summary(env, ds["id"]))["grouping"] is None

            # Undo restores exact prior saved config.
            ru = await _undo(env, chat_id, aid)
            assert ru.status_code == 200, ru.text
            cfg2 = await _custom_cfg(env, ds["id"])
            assert [(g["name"], g["exclude_phrases"], g["example_image_ids"], g["enabled"]) for g in cfg2["groups"]] == [
                ("Alpha", ["green"], [clusters[0][0]], True),
                ("Beta", [], [], True),
                ("Gamma", [], [], False),
            ]

    run(scenario())


def test_stale_config_refused_on_confirm_and_undo_after_manual_edit(fake_llm, tmp_path, monkeypatch):
    _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _seed_vectors(env, ds["id"], (6, 6))

            await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "loose",
                "independent": False,
                "groups": [{"name": "Alpha", "phrases": ["red"], "example_image_ids": [], "enabled": True}],
            })

            actions = await _propose_cg(env, fake_llm, chat_id, 'edit "Alpha" | phrases: blue')
            aid = actions[0]["id"]
            prev = await _preview(env, chat_id, aid)

            # User manually edits saved config via modal route before clicking Confirm.
            await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "strict",
                "independent": False,
                "groups": [{"name": "Alpha", "phrases": ["red"], "example_image_ids": [], "enabled": True}],
            })

            # Confirm with stale preview detail is refused with 409 and leaves card pending.
            r_stale = await _confirm(env, chat_id, aid, prev, choice={"apply": "save_and_regroup"})
            assert r_stale.status_code == 409, r_stale.text

            # Re-previewing and confirming succeeds.
            prev2 = await _preview(env, chat_id, aid)
            assert prev2["detail"]["config_fingerprint"] != prev["detail"]["config_fingerprint"]
            r_ok = await _confirm(env, chat_id, aid, prev2, choice={"apply": "save_and_regroup"})
            assert r_ok.status_code == 200, r_ok.text

            # Manual edit AFTER Confirm blocks Undo with 409 (leaving action done).
            await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "balanced",
                "independent": False,
                "groups": [{"name": "Alpha", "phrases": ["blue"], "example_image_ids": [], "enabled": True}],
            })
            ru = await _undo(env, chat_id, aid)
            assert ru.status_code == 409, ru.text
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert detail["messages"][-1]["actions"][0]["status"] == "done"

    run(scenario())


def test_undo_restores_auto_and_custom_groupings_and_handles_clip_unavailable(fake_llm, tmp_path, monkeypatch):
    _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1, "green": 2})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            # 32 vectors (>= MIN_VECTORS=30) so Auto regroup works.
            await _seed_vectors(env, ds["id"], (12, 10, 10))

            # Start with an active Auto grouping.
            r_auto = await env.client.post(f"{API}/content-groups/", json={"dataset_id": ds["id"]})
            assert r_auto.status_code == 200, r_auto.text
            assert r_auto.json()["grouping"]["mode"] == "auto"

            # Action 1: create custom groups and regroup over Auto.
            actions1 = await _propose_cg(
                env, fake_llm, chat_id,
                'add "Red" | phrases: red',
                'add "Blue" | phrases: blue',
            )
            aid1 = actions1[0]["id"]
            prev1 = await _preview(env, chat_id, aid1)
            r1 = await _confirm(env, chat_id, aid1, prev1, choice={"apply": "save_and_regroup"})
            assert r1.status_code == 200, r1.text
            assert (await _summary(env, ds["id"]))["grouping"]["mode"] == "custom"

            # Undo restores Auto grouping and removes the saved config.
            ru1 = await _undo(env, chat_id, aid1)
            assert ru1.status_code == 200, ru1.text
            assert "previous automatic grouping" in ru1.json()["result"]["undo_summary"]
            assert (await _summary(env, ds["id"]))["grouping"]["mode"] == "auto"
            assert (await _custom_cfg(env, ds["id"]))["groups"] == []

            # Now set up an active Custom grouping with phrases.
            r_c = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "loose",
                "independent": False,
                "groups": [
                    {"name": "Red", "phrases": ["red"], "example_image_ids": [], "enabled": True},
                    {"name": "Blue", "phrases": ["blue"], "example_image_ids": [], "enabled": True},
                ],
            })
            assert r_c.status_code == 200, r_c.text

            # Action 2: edit "Red" and regroup.
            actions2 = await _propose_cg(env, fake_llm, chat_id, 'edit "Red" | phrases: green')
            aid2 = actions2[0]["id"]
            prev2 = await _preview(env, chat_id, aid2)
            r2 = await _confirm(env, chat_id, aid2, prev2, choice={"apply": "save_and_regroup"})
            assert r2.status_code == 200, r2.text

            # Simulate CLIP becoming unavailable before Undo: saved config is still restored
            # cleanly with a fallback message!
            monkeypatch.setattr(look_for_service, "clip_available", lambda: False)
            ru2 = await _undo(env, chat_id, aid2)
            assert ru2.status_code == 200, ru2.text
            assert ru2.json()["status"] == "undone"
            assert ru2.json()["result"]["undo_restored_grouping"] is False
            assert "could not re-run the previous custom grouping" in ru2.json()["result"]["undo_summary"]
            cfg_restored = await _custom_cfg(env, ds["id"])
            assert cfg_restored["groups"][0]["phrases"] == ["red"]

    run(scenario())


def test_save_first_partial_on_clip_failure_and_example_only_without_clip(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            clusters = await _seed_vectors(env, ds["id"], (6, 6))

            # 1) Example-only Save & Regroup works even when CLIP is unavailable.
            monkeypatch.setattr(look_for_service, "clip_available", lambda: False)
            async with env.Session() as db:
                nums = await analyst_refs.number_images(db, chat_id, [clusters[0][0], clusters[1][0]])
                await db.commit()
            n0, n1 = nums[clusters[0][0]], nums[clusters[1][0]]

            actions_ex = await _propose_cg(
                env, fake_llm, chat_id,
                f'add "Ex A" | examples: images:{n0}',
                f'add "Ex B" | examples: images:{n1}',
            )
            aid_ex = actions_ex[0]["id"]
            prev_ex = await _preview(env, chat_id, aid_ex)
            assert prev_ex["choices"][0]["default"] == "save_and_regroup"
            r_ex = await _confirm(env, chat_id, aid_ex, prev_ex, choice={"apply": "save_and_regroup"})
            assert r_ex.status_code == 200, r_ex.text
            assert r_ex.json()["status"] == "done"
            assert (await _summary(env, ds["id"]))["grouping"]["mode"] == "custom"

            # 2) Phrase-bearing patch when CLIP is unavailable: Save & Regroup omitted with note.
            actions_ph = await _propose_cg(env, fake_llm, chat_id, 'add "With phrase" | phrases: sunset')
            aid_ph = actions_ph[0]["id"]
            prev_ph = await _preview(env, chat_id, aid_ph)
            assert [o["value"] for o in prev_ph["choices"][0]["options"]] == ["save_only"]
            assert "PyTorch and open_clip" in (prev_ph["choices"][0]["note"] or "")

            # 3) Save-before-regroup failure mid-Confirm: CLIP available at preview, fails at encode.
            monkeypatch.setattr(look_for_service, "clip_available", lambda: True)

            async def boom(_phrases, *, on_cpu=False):
                raise RuntimeError("VRAM OOM")

            monkeypatch.setattr(clip_text, "encode_texts", boom)
            prev_ph2 = await _preview(env, chat_id, aid_ph)
            assert prev_ph2["choices"][0]["default"] == "save_and_regroup"
            r_part = await _confirm(env, chat_id, aid_ph, prev_ph2, choice={"apply": "save_and_regroup"})
            assert r_part.status_code == 200, r_part.text
            part = r_part.json()
            assert part["status"] == "partial"
            assert part["undoable"] is True
            assert "VRAM OOM" in (part["error"] or "")
            # Config was saved (save-first guarantee)!
            cfg_mid = await _custom_cfg(env, ds["id"])
            assert "With phrase" in [g["name"] for g in cfg_mid["groups"]]

            # Undo still works on the `partial` card and removes the newly saved group!
            ru = await _undo(env, chat_id, aid_ph)
            assert ru.status_code == 200, ru.text
            assert ru.json()["status"] == "undone"
            cfg_after = await _custom_cfg(env, ds["id"])
            assert "With phrase" not in [g["name"] for g in cfg_after["groups"]]

    run(scenario())


def test_strictness_off_auto_adjust_and_remove_all_groups(fake_llm, tmp_path, monkeypatch):
    _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _seed_vectors(env, ds["id"], (5, 5))

            # Start with 2 linked groups and strictness="off".
            await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "off",
                "independent": False,
                "groups": [
                    {"name": "Red", "phrases": ["red"], "example_image_ids": [], "enabled": True},
                    {"name": "Blue", "phrases": ["blue"], "example_image_ids": [], "enabled": True},
                ],
            })

            # Switch to independent mode without naming strictness -> auto-adjusts off -> balanced.
            actions = await _propose_cg(env, fake_llm, chat_id, "mode: independent")
            aid = actions[0]["id"]
            prev = await _preview(env, chat_id, aid)
            assert any("Off to Balanced" in n for n in prev["detail"]["notes"])
            r = await _confirm(env, chat_id, aid, prev, choice={"apply": "save_and_regroup"})
            assert r.status_code == 200, r.text
            assert (await _custom_cfg(env, ds["id"]))["strictness"] == "balanced"

            # Explicit strictness: off in independent mode is dropped at store time.
            actions_bad = await _propose_cg(env, fake_llm, chat_id, "strictness: off")
            assert actions_bad == []

            # Removing all saved groups: only Save only offered, clears active custom grouping,
            # and Undo restores both the saved config AND the active custom grouping!
            actions_rm = await _propose_cg(env, fake_llm, chat_id, 'remove "Red"', 'remove "Blue"')
            aid_rm = actions_rm[0]["id"]
            prev_rm = await _preview(env, chat_id, aid_rm)
            assert [o["value"] for o in prev_rm["choices"][0]["options"]] == ["save_only"]
            r_rm = await _confirm(env, chat_id, aid_rm, prev_rm, choice={"apply": "save_only"})
            assert r_rm.status_code == 200, r_rm.text
            assert (await _custom_cfg(env, ds["id"]))["groups"] == []
            assert (await _summary(env, ds["id"]))["grouping"] is None

            ru_rm = await _undo(env, chat_id, aid_rm)
            assert ru_rm.status_code == 200, ru_rm.text
            assert len((await _custom_cfg(env, ds["id"]))["groups"]) == 2
            assert (await _summary(env, ds["id"]))["grouping"]["mode"] == "custom"

    run(scenario())


def test_regroup_only_and_zero_vector_save_only(fake_llm, tmp_path, monkeypatch):
    _mock_clip_encoder(monkeypatch, {"red": 0})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            # Dataset has 1 image with NO CLIP vector (from _setup).
            actions = await _propose_cg(env, fake_llm, chat_id, 'add "Red" | phrases: red')
            aid = actions[0]["id"]
            prev = await _preview(env, chat_id, aid)
            assert [o["value"] for o in prev["choices"][0]["options"]] == ["save_only"]
            assert "CLIP vector" in (prev["choices"][0]["note"] or "")
            r = await _confirm(env, chat_id, aid, prev, choice={"apply": "save_only"})
            assert r.status_code == 200, r.text
            assert (await _summary(env, ds["id"]))["grouping"] is None

            # Plant vectors now, then propose a `regroup`-only patch.
            await _seed_vectors(env, ds["id"], (4,))
            actions_rg = await _propose_cg(env, fake_llm, chat_id, "regroup")
            assert len(actions_rg) == 1
            assert actions_rg[0]["title"] == "Regroup custom content groups"
            aid_rg = actions_rg[0]["id"]
            prev_rg = await _preview(env, chat_id, aid_rg)
            assert [o["value"] for o in prev_rg["choices"][0]["options"]] == ["save_and_regroup"]
            r_rg = await _confirm(env, chat_id, aid_rg, prev_rg, choice={"apply": "save_and_regroup"})
            assert r_rg.status_code == 200, r_rg.text
            assert (await _summary(env, ds["id"]))["grouping"]["mode"] == "custom"

            # Undo clears the grouping while keeping the saved config intact.
            ru_rg = await _undo(env, chat_id, aid_rg)
            assert ru_rg.status_code == 200, ru_rg.text
            assert (await _summary(env, ds["id"]))["grouping"] is None
            assert len((await _custom_cfg(env, ds["id"]))["groups"]) == 1

            # Verify no orphaned ContentCustomConfig / ContentGrouping corruption.
            async with env.Session() as db:
                cfgs = (await db.execute(select(ContentCustomConfig).where(ContentCustomConfig.dataset_id == ds["id"]))).scalars().all()
                grps = (await db.execute(select(ContentGrouping).where(ContentGrouping.dataset_id == ds["id"]))).scalars().all()
                assert len(cfgs) == 1
                assert len(grps) == 0

    run(scenario())


def test_undo_refused_after_manual_regroup_and_deleted_examples_and_standalone_mode(
    fake_llm, tmp_path, monkeypatch
):
    _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            clusters = await _seed_vectors(env, ds["id"], (12, 10, 10))

            # 1) Standalone `mode:` / `strictness:` with no saved groups is dropped at store.
            assert await _propose_cg(env, fake_llm, chat_id, "mode: independent") == []
            assert await _propose_cg(env, fake_llm, chat_id, "strictness: balanced") == []

            # 2) Confirm a custom grouping, then manually clear/regroup WITHOUT changing
            # content_custom_configs -> Undo must refuse with 409 and keep status="done".
            actions = await _propose_cg(
                env, fake_llm, chat_id,
                'add "Red" | phrases: red',
                'add "Blue" | phrases: blue',
            )
            aid = actions[0]["id"]
            prev = await _preview(env, chat_id, aid)
            r = await _confirm(env, chat_id, aid, prev, choice={"apply": "save_and_regroup"})
            assert r.status_code == 200, r.text

            # Manual regroup to Auto leaves content_custom_configs untouched, changes active grouping.
            r_auto = await env.client.post(f"{API}/content-groups/", json={"dataset_id": ds["id"]})
            assert r_auto.status_code == 200, r_auto.text
            ru = await _undo(env, chat_id, aid)
            assert ru.status_code == 409, ru.text
            assert "regrouped or cleared" in ru.json()["detail"]
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert detail["messages"][-1]["actions"][0]["status"] == "done"

            # 3) Example images deleted BETWEEN store and preview/confirm:
            #    - `edit "Red" | examples: images:n` must refuse instead of wiping existing examples.
            #    - example-only `add "ExOnly" | examples: images:n` must refuse instead of name-fallback.
            r_put = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "loose",
                "independent": False,
                "groups": [
                    {"name": "Red", "phrases": ["red"], "example_image_ids": [clusters[0][0]], "enabled": True},
                ],
            })
            assert r_put.status_code == 200, r_put.text

            del_id = clusters[1][0]
            async with env.Session() as db:
                nums = await analyst_refs.number_images(db, chat_id, [del_id])
                await db.commit()
            n_del = nums[del_id]

            act_edit = await _propose_cg(env, fake_llm, chat_id, f'edit "Red" | examples: images:{n_del}')
            act_add = await _propose_cg(env, fake_llm, chat_id, f'add "ExOnly" | examples: images:{n_del}')
            assert len(act_edit) == 1 and len(act_add) == 1

            # Delete the referenced image before preview/confirm.
            async with env.Session() as db:
                img_row = await db.get(Image, del_id)
                await db.delete(img_row)
                await db.commit()

            prev_edit = await _preview(env, chat_id, act_edit[0]["id"])
            assert any("Cannot add examples to" in m for m in prev_edit["refusals"])
            prev_add = await _preview(env, chat_id, act_add[0]["id"])
            assert any('Cannot add "ExOnly"' in m for m in prev_add["refusals"])
            # Existing examples on "Red" stayed untouched.
            assert (await _custom_cfg(env, ds["id"]))["groups"][0]["example_image_ids"] == [clusters[0][0]]

    run(scenario())


def test_save_only_http_error_reverts_running_to_pending(fake_llm, tmp_path, monkeypatch):
    """If `save_custom_config` raises HTTPException on `save_only`, the card reverts to
    `pending` instead of staying wedged at `running`."""
    from fastapi import HTTPException

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _seed_vectors(env, ds["id"], (6,))
            actions = await _propose_cg(env, fake_llm, chat_id, 'add "Red" | phrases: red')
            aid = actions[0]["id"]
            prev = await _preview(env, chat_id, aid)

            async def _boom(*_a, **_kw):
                raise HTTPException(400, "1 example image belongs to another dataset.")

            monkeypatch.setattr(content_groups_service, "save_custom_config", _boom)
            r = await _confirm(env, chat_id, aid, prev, choice={"apply": "save_only"})
            assert r.status_code == 409, r.text
            assert "another dataset" in r.json()["detail"]

            async with env.Session() as db:
                row = await db.get(ChatAction, aid)
                assert row is not None and row.status == "pending"

    run(scenario())


def test_edit_missing_examples_does_not_half_mutate_and_empty_config_rejects_standalone_mode(
    fake_llm, tmp_path
):
    """1) An `edit` op whose `examples:` refs are all missing must not mutate `groups[idx]`
    with its earlier `rename`/`phrases` fields.
    2) After all groups are deleted (leaving an empty `ContentCustomConfig` row with
    `groups=[]`), standalone `mode:` / `strictness:` is still rejected."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            clusters = await _seed_vectors(env, ds["id"], (4, 4))

            # Seed one saved group and a reference to an image we will delete.
            r_put = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "balanced",
                "independent": False,
                "groups": [
                    {"name": "Alpha", "phrases": ["alpha"], "example_image_ids": [clusters[0][0]], "enabled": True},
                ],
            })
            assert r_put.status_code == 200, r_put.text

            async with env.Session() as db:
                nums = await analyst_refs.number_images(db, chat_id, [clusters[1][0]])
                await db.commit()
            n_del = nums[clusters[1][0]]

            actions = await _propose_cg(
                env, fake_llm, chat_id,
                f'edit "Alpha" | rename: "Beta" | phrases: beta | examples: images:{n_del}',
                'pause "Alpha"',
            )
            aid = actions[0]["id"]

            # Delete the referenced image so `edit` fails on missing examples.
            async with env.Session() as db:
                row = await db.get(Image, clusters[1][0])
                await db.delete(row)
                await db.commit()

            prev = await _preview(env, chat_id, aid)
            # `edit` fails on missing examples, while `pause "Alpha"` must STILL find "Alpha"
            # (proving `edit` did not half-mutate "Alpha" to "Beta").
            assert any("Cannot add examples to" in m for m in prev["refusals"])
            assert not any('Cannot pause "Alpha"' in m for m in prev["refusals"])

            # Clear all groups via PUT (retains ContentCustomConfig row with groups=[]).
            r_clear = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds["id"],
                "strictness": "balanced",
                "independent": False,
                "groups": [],
            })
            assert r_clear.status_code == 200, r_clear.text
            assert await _propose_cg(env, fake_llm, chat_id, "mode: independent") == []
            assert await _propose_cg(env, fake_llm, chat_id, "strictness: strict") == []

    run(scenario())


def test_deleted_chat_during_confirm_or_undo_returns_404_and_never_corrupts_reused_id(
    fake_llm, tmp_path, monkeypatch
):
    """PM-039 guard: deleting a chat while `committed_claim` Confirm or Undo is in flight
    returns 404 cleanly and never overwrites a new chat's action that reuses the row id."""
    _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_a = await _setup(env)
            await _seed_vectors(env, ds["id"], (8, 8))

            actions_a = await _propose_cg(env, fake_llm, chat_a, 'add "Red" | phrases: red')
            aid = actions_a[0]["id"]
            prev_a = await _preview(env, chat_a, aid)

            # Intercept `regroup_custom` to delete chat_a mid-flight and create chat_b whose
            # action row reuses `aid`.
            orig_regroup = content_groups_service.regroup_custom
            reused: dict[str, int | str] = {}

            async def _regroup_and_swap(db, body, *, _locked=False):
                res = await orig_regroup(db, body, _locked=_locked)
                r_del = await env.client.delete(f"{API}/chats/{chat_a}")
                assert r_del.status_code == 204, r_del.text
                r_c2 = await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]})
                assert r_c2.status_code == 201, r_c2.text
                chat_b = r_c2.json()["id"]
                await env.client.patch(f"{API}/chats/{chat_b}", json={"privacy": {"numbers": True, "identity": True}})
                acts_b = await _propose_cg(env, fake_llm, chat_b, 'add "Blue" | phrases: blue')
                reused["chat_b"] = chat_b
                reused["aid_b"] = acts_b[0]["id"]
                return res

            monkeypatch.setattr(content_groups_service, "regroup_custom", _regroup_and_swap)
            r_conf = await _confirm(env, chat_a, aid, prev_a, choice={"apply": "save_and_regroup"})
            assert r_conf.status_code == 404, r_conf.text

            # Chat B's action must remain untouched at `pending` with zero ChatActionChange rows.
            assert reused["aid_b"] == aid
            async with env.Session() as db:
                row_b = await db.get(ChatAction, reused["aid_b"])
                assert row_b is not None and row_b.status == "pending"
                chg = (await db.execute(
                    select(ChatActionChange).where(ChatActionChange.action_id == reused["aid_b"])
                )).scalars().all()
                assert chg == []

            # Now test Undo when chat_b is deleted mid-flight: returns 404, no 500 crash.
            monkeypatch.setattr(content_groups_service, "regroup_custom", orig_regroup)
            chat_b = str(reused["chat_b"])
            aid_b = int(reused["aid_b"])
            prev_b = await _preview(env, chat_b, aid_b)
            r_ok = await _confirm(env, chat_b, aid_b, prev_b, choice={"apply": "save_only"})
            assert r_ok.status_code == 200, r_ok.text

            orig_save = content_groups_service.save_custom_config

            async def _save_and_delete(db, body, *, _locked=False):
                out = await orig_save(db, body, _locked=_locked)
                r_del = await env.client.delete(f"{API}/chats/{chat_b}")
                assert r_del.status_code == 204, r_del.text
                return out

            monkeypatch.setattr(content_groups_service, "save_custom_config", _save_and_delete)
            r_u = await _undo(env, chat_b, aid_b)
            assert r_u.status_code == 404, r_u.text

    run(scenario())


def test_undo_cancelled_before_mutation_reverts_undone_to_done(fake_llm, tmp_path, monkeypatch):
    """If Undo is cancelled before Step 1 mutates `content_custom_configs` (e.g. while
    waiting on `dataset_lock`), the action reverts from `undone` back to `done`."""
    import asyncio
    from contextlib import asynccontextmanager

    from backend.services import analyst_actions

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _seed_vectors(env, ds["id"], (6,))
            actions = await _propose_cg(env, fake_llm, chat_id, 'add "Red" | phrases: red')
            aid = actions[0]["id"]
            prev = await _preview(env, chat_id, aid)
            r = await _confirm(env, chat_id, aid, prev, choice={"apply": "save_only"})
            assert r.status_code == 200, r.text

            @asynccontextmanager
            async def _cancel_lock(_ds_id: str):
                raise asyncio.CancelledError()
                yield  # pragma: no cover

            monkeypatch.setattr(content_groups_service, "dataset_lock", _cancel_lock)
            async with env.Session() as db:
                chat = await db.get(Chat, chat_id)
                act = await db.get(ChatAction, aid)
                with pytest.raises(asyncio.CancelledError):
                    await analyst_actions.undo(db, chat, act)

            async with env.Session() as db:
                row = await db.get(ChatAction, aid)
                assert row is not None and row.status == "done"

    run(scenario())


# --- Review finding regression tests (2026-12-22) -----------------------------


def test_concurrent_confirms_and_queued_manual_edit_do_not_lose_groups(
    fake_llm, tmp_path, monkeypatch
):
    """Finding 1: `populate_existing=True` inside `dataset_lock` prevents stale identity-map
    reads from overwriting a concurrent Confirm or a manual PUT queued ahead on the lock."""
    import asyncio

    _mock_clip_encoder(monkeypatch, {"a": 0, "b": 1, "c": 2, "manual": 3})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            d = ds["id"]
            await _seed_vectors(env, d, (6, 6, 6))

            # 1) Two cards confirmed concurrently: exactly one succeeds, the other gets 409
            #    and stays `pending`, and no saved group is silently overwritten.
            r_put = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": d, "strictness": "loose", "independent": False,
                "groups": [{"name": "A", "phrases": ["a"], "example_image_ids": [], "enabled": True}],
            })
            assert r_put.status_code == 200, r_put.text

            a_card = (await _propose_cg(env, fake_llm, chat_id, 'add "B" | phrases: b'))[0]
            b_card = (await _propose_cg(env, fake_llm, chat_id, 'add "C" | phrases: c'))[0]
            pa = await _preview(env, chat_id, a_card["id"])
            pb = await _preview(env, chat_id, b_card["id"])

            ra, rb = await asyncio.gather(
                _confirm(env, chat_id, a_card["id"], pa, choice={"apply": "save_only"}),
                _confirm(env, chat_id, b_card["id"], pb, choice={"apply": "save_only"}),
            )
            statuses = sorted([ra.status_code, rb.status_code])
            assert statuses == [200, 409], (ra.status_code, rb.status_code, ra.text, rb.text)
            names = [g["name"] for g in (await _custom_cfg(env, d))["groups"]]
            assert names in (["A", "B"], ["A", "C"])

            loser_id = b_card["id"] if rb.status_code == 409 else a_card["id"]
            async with env.Session() as db:
                loser = await db.get(ChatAction, loser_id)
                assert loser is not None and loser.status == "pending"

            # 2) Manual PUT committed while Confirm waits on `dataset_lock`: Confirm gets 409
            #    and the manual edit survives.
            r_reset = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": d, "strictness": "loose", "independent": False,
                "groups": [{"name": "A", "phrases": ["a"], "example_image_ids": [], "enabled": True}],
            })
            assert r_reset.status_code == 200, r_reset.text

            c_card = (await _propose_cg(env, fake_llm, chat_id, 'add "Beta" | phrases: b'))[0]
            pc = await _preview(env, chat_id, c_card["id"])
            lock = content_groups_service.dataset_lock(d)
            await lock.acquire()
            try:
                conf_task = asyncio.create_task(
                    _confirm(env, chat_id, c_card["id"], pc, choice={"apply": "save_only"})
                )
                for _ in range(200):
                    await asyncio.sleep(0.01)
                    if lock._waiters:
                        break
                assert lock._waiters, "Confirm did not block on dataset_lock"

                async with env.Session() as db:
                    from backend.schemas.content_groups import ContentCustomConfigIn
                    await content_groups_service.save_custom_config(
                        db,
                        ContentCustomConfigIn(
                            dataset_id=d,
                            strictness="loose",
                            independent=False,
                            groups=[
                                {"name": "A", "phrases": ["a"], "example_image_ids": [], "enabled": True},
                                {"name": "ManualEdit", "phrases": ["manual"], "example_image_ids": [], "enabled": True},
                            ],
                        ),
                        _locked=True,
                    )
            finally:
                lock.release()

            rc = await conf_task
            assert rc.status_code == 409, rc.text
            assert [g["name"] for g in (await _custom_cfg(env, d))["groups"]] == ["A", "ManualEdit"]

    run(scenario())


def test_undo_of_regroup_restores_prior_active_grouping_without_overwriting_saved_draft(
    fake_llm, tmp_path, monkeypatch
):
    """Finding 2: when active custom groups differed from saved drafts before `regroup`,
    Undo restores the prior *active* grouping while keeping the saved draft intact."""
    _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1, "green": 2})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            d = ds["id"]
            await _seed_vectors(env, d, (12, 10, 8))

            # Active custom grouping = [Red] (+ Other).
            r0 = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": d, "strictness": "loose", "independent": False,
                "groups": [{"name": "Red", "phrases": ["red"], "example_image_ids": [], "enabled": True}],
            })
            assert r0.status_code == 200, r0.text
            assert [g["name"] for g in (await _summary(env, d))["groups"] if g["kind"] == "custom"] == ["Red"]

            # Save only: add "Blue" to saved draft while active stays [Red].
            a = (await _propose_cg(env, fake_llm, chat_id, 'add "Blue" | phrases: blue'))[0]
            pa = await _preview(env, chat_id, a["id"])
            ra = await _confirm(env, chat_id, a["id"], pa, choice={"apply": "save_only"})
            assert ra.status_code == 200, ra.text
            assert [g["name"] for g in (await _custom_cfg(env, d))["groups"]] == ["Red", "Blue"]
            assert [g["name"] for g in (await _summary(env, d))["groups"] if g["kind"] == "custom"] == ["Red"]

            # Regroup: active becomes [Red, Blue].
            b = (await _propose_cg(env, fake_llm, chat_id, "regroup"))[0]
            pb = await _preview(env, chat_id, b["id"])
            rb = await _confirm(env, chat_id, b["id"], pb, choice={"apply": "save_and_regroup"})
            assert rb.status_code == 200, rb.text
            assert [g["name"] for g in (await _summary(env, d))["groups"] if g["kind"] == "custom"] == ["Red", "Blue"]

            # Undo `regroup`: active returns to [Red] ONLY, while saved draft keeps [Red, Blue].
            ru = await _undo(env, chat_id, b["id"])
            assert ru.status_code == 200, ru.text
            assert ru.json()["result"]["undo_restored_grouping"] is True
            assert [g["name"] for g in (await _summary(env, d))["groups"] if g["kind"] == "custom"] == ["Red"]
            assert [g["name"] for g in (await _custom_cfg(env, d))["groups"]] == ["Red", "Blue"]

    run(scenario())


def test_lifo_undo_of_stacked_save_and_regroup_cards_and_manual_regroup_guard(
    fake_llm, tmp_path, monkeypatch
):
    """Finding 6: undoing card B rebinds card A's `after_grouping_id` to the restored
    grouping so LIFO Undo (B then A) succeeds, while a manual regroup between A and B
    still causes Undo A to fail with 409."""
    _mock_clip_encoder(monkeypatch, {"a": 0, "b": 1, "c": 2})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            d = ds["id"]
            await _seed_vectors(env, d, (10, 10, 10))

            # 1) Stacked Save & Regroup: Confirm A -> Confirm B -> Undo B -> Undo A.
            card_a = (await _propose_cg(env, fake_llm, chat_id, 'add "A" | phrases: a'))[0]
            pa = await _preview(env, chat_id, card_a["id"])
            assert (await _confirm(env, chat_id, card_a["id"], pa, choice={"apply": "save_and_regroup"})).status_code == 200

            card_b = (await _propose_cg(env, fake_llm, chat_id, 'add "B" | phrases: b'))[0]
            pb = await _preview(env, chat_id, card_b["id"])
            assert (await _confirm(env, chat_id, card_b["id"], pb, choice={"apply": "save_and_regroup"})).status_code == 200

            ru_b = await _undo(env, chat_id, card_b["id"])
            assert ru_b.status_code == 200, ru_b.text
            assert [g["name"] for g in (await _summary(env, d))["groups"] if g["kind"] == "custom"] == ["A"]

            ru_a = await _undo(env, chat_id, card_a["id"])
            assert ru_a.status_code == 200, ru_a.text
            assert (await _summary(env, d))["grouping"] is None
            assert (await _custom_cfg(env, d))["groups"] == []

            # 2) Confirm A -> manual regroup to Auto -> Confirm B -> Undo B -> Undo A must 409.
            card_a2 = (await _propose_cg(env, fake_llm, chat_id, 'add "A" | phrases: a'))[0]
            pa2 = await _preview(env, chat_id, card_a2["id"])
            assert (await _confirm(env, chat_id, card_a2["id"], pa2, choice={"apply": "save_and_regroup"})).status_code == 200

            r_auto = await env.client.post(f"{API}/content-groups/", json={"dataset_id": d})
            assert r_auto.status_code == 200, r_auto.text

            card_b2 = (await _propose_cg(env, fake_llm, chat_id, 'add "B" | phrases: b'))[0]
            pb2 = await _preview(env, chat_id, card_b2["id"])
            assert (await _confirm(env, chat_id, card_b2["id"], pb2, choice={"apply": "save_and_regroup"})).status_code == 200

            ru_b2 = await _undo(env, chat_id, card_b2["id"])
            assert ru_b2.status_code == 200, ru_b2.text
            assert (await _summary(env, d))["grouping"]["mode"] == "auto"

            ru_a2 = await _undo(env, chat_id, card_a2["id"])
            assert ru_a2.status_code == 409, ru_a2.text
            assert "regrouped or cleared" in ru_a2.json()["detail"]

    run(scenario())


def test_moved_example_image_does_not_block_edits_or_undo(fake_llm, tmp_path, monkeypatch):
    """Finding 3: an example image moved to another dataset is reported distinctly in
    preview and dropped cleanly on Confirm and Undo rather than blocking with 400/409."""
    from sqlalchemy import update

    _mock_clip_encoder(monkeypatch, {"red": 0, "blue": 1, "green": 2})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            d = ds["id"]
            other = await env.create_dataset("other_ds")
            ids = await _seed_vectors(env, d, (8, 8, 8))

            r_put = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": d, "strictness": "loose", "independent": False,
                "groups": [
                    {"name": "Red", "phrases": ["red"], "example_image_ids": ids[0][:2], "enabled": True},
                    {"name": "Blue", "phrases": ["blue"], "example_image_ids": [], "enabled": True},
                ],
            })
            assert r_put.status_code == 200, r_put.text

            # Confirm edit to Blue (Save only), then move one of Red's examples to another dataset.
            a = (await _propose_cg(env, fake_llm, chat_id, 'edit "Blue" | phrases: green'))[0]
            pa = await _preview(env, chat_id, a["id"])
            assert (await _confirm(env, chat_id, a["id"], pa, choice={"apply": "save_only"})).status_code == 200

            moved_id = ids[0][0]
            async with env.Session() as db:
                await db.execute(update(Image).where(Image.id == moved_id).values(dataset_id=other["id"]))
                await db.commit()

            # Undo must succeed and drop the moved example with a clear note.
            ru = await _undo(env, chat_id, a["id"])
            assert ru.status_code == 200, ru.text
            assert "another dataset" in ru.json()["result"]["undo_summary"]
            cfg_after_undo = await _custom_cfg(env, d)
            assert cfg_after_undo["groups"][0]["example_image_ids"] == [ids[0][1]]

            # Re-plant a moved example on Red (simulate move happening after a prior save), then
            # confirm an unrelated edit (pause Blue): preview distinguishes moved vs vectorless
            # and Confirm succeeds cleanly.
            moved_id2 = ids[0][1]
            async with env.Session() as db:
                await db.execute(update(Image).where(Image.id == moved_id2).values(dataset_id=other["id"]))
                await db.commit()

            b = (await _propose_cg(env, fake_llm, chat_id, 'pause "Blue"'))[0]
            pb = await _preview(env, chat_id, b["id"])
            assert pb["refusals"] == []
            notes = pb["detail"]["notes"]
            assert any("moved to another dataset" in n for n in notes), notes
            assert not any("no CLIP vector yet" in n for n in notes), notes

            rb = await _confirm(env, chat_id, b["id"], pb, choice={"apply": "save_and_regroup"})
            assert rb.status_code == 200, rb.text
            cfg_final = await _custom_cfg(env, d)
            assert cfg_final["groups"][0]["example_image_ids"] == []
            assert cfg_final["groups"][1]["enabled"] is False

    run(scenario())


def test_edit_examples_appends_and_breakdown_shows_full_phrases(fake_llm, tmp_path, monkeypatch):
    """Finding 4: `edit ... | examples:` appends to existing examples (`examples: none`
    clears, duplicates ignored, 50-example cap enforced) and `breakdown(by="content")`
    renders full phrases/excludes without truncation."""
    from backend.services import analyst_breakdown

    _mock_clip_encoder(monkeypatch, {})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            d = ds["id"]
            ids = await _seed_vectors(env, d, (12, 4))
            long_phrases = [f"a fairly long phrase number {i} of the night sky" for i in range(6)]
            long_excludes = [f"unwanted studio background number {i} with bright lights" for i in range(4)]

            r_put = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": d, "strictness": "loose", "independent": False,
                "groups": [{
                    "name": "Night",
                    "phrases": long_phrases,
                    "exclude_phrases": long_excludes,
                    "example_image_ids": ids[0],
                    "enabled": True,
                }],
            })
            assert r_put.status_code == 200, r_put.text

            # 1) `breakdown(by="content")` emits every phrase and exclude in full.
            async with env.Session() as db:
                ds_row = await db.get(Dataset, d)
                bd_items = await analyst_breakdown.breakdown(db, ds_row, "content", 20, chat_id=chat_id)
                nums = await analyst_refs.number_images(db, chat_id, [ids[0][0], ids[1][0], ids[1][1]])
                await db.commit()
            bd_text = "\n".join(it.text for it in bd_items)
            for p in long_phrases:
                assert p in bd_text, f"truncated phrase: {p}"
            for e in long_excludes:
                assert e in bd_text, f"truncated exclude: {e}"
            assert "+2 more" not in bd_text and "…" not in bd_text

            # 2) `edit "Night" | examples: images:<dup>,<new>` appends only the new image (12 -> 13).
            n_dup, n_new = nums[ids[0][0]], nums[ids[1][0]]
            a = (await _propose_cg(env, fake_llm, chat_id, f'edit "Night" | examples: images:{n_dup},{n_new}'))[0]
            pa = await _preview(env, chat_id, a["id"])
            assert any("examples: +1 (12 → 13)" in n for n in pa["detail"]["notes"]), pa["detail"]["notes"]
            assert pa["sample_ids"] == [ids[1][0]]

            ra = await _confirm(env, chat_id, a["id"], pa, choice={"apply": "save_only"})
            assert ra.status_code == 200, ra.text
            ex_after = (await _custom_cfg(env, d))["groups"][0]["example_image_ids"]
            assert len(ex_after) == 13
            assert ex_after[:12] == ids[0]
            assert ex_after[12] == ids[1][0]

            # 3) Adding an already-present example alone is a no-op (dropped at store).
            assert await _propose_cg(env, fake_llm, chat_id, f'edit "Night" | examples: images:{n_dup}') == []

            # 4) `examples: none` explicitly clears all examples.
            b = (await _propose_cg(env, fake_llm, chat_id, 'edit "Night" | examples: none'))[0]
            pb = await _preview(env, chat_id, b["id"])
            assert any("examples cleared (was 13)" in n for n in pb["detail"]["notes"]), pb["detail"]["notes"]
            rb = await _confirm(env, chat_id, b["id"], pb, choice={"apply": "save_only"})
            assert rb.status_code == 200, rb.text
            assert (await _custom_cfg(env, d))["groups"][0]["example_image_ids"] == []

    run(scenario())


def test_undo_non_http_error_returns_clean_summary_without_missing_greenlet(
    fake_llm, tmp_path, monkeypatch
):
    """Finding 7: a non-HTTPException raised in Step 2 of Undo (after `db.rollback()`)
    logs the pre-captured `action_id` scalar instead of touching expired `a.id`, returning
    200 with a clear `undo_summary` rather than a 500 `MissingGreenlet`."""
    _mock_clip_encoder(monkeypatch, {"blue": 0})

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            d = ds["id"]
            await _seed_vectors(env, d, (12, 10, 10))
            assert (await env.client.post(f"{API}/content-groups/", json={"dataset_id": d})).status_code == 200

            a = (await _propose_cg(env, fake_llm, chat_id, 'add "Blue" | phrases: blue'))[0]
            pa = await _preview(env, chat_id, a["id"])
            assert (await _confirm(env, chat_id, a["id"], pa, choice={"apply": "save_and_regroup"})).status_code == 200

            async def _boom(db, *_a, **_kw):
                await db.execute(select(ContentGrouping))
                raise RuntimeError("database is locked")

            monkeypatch.setattr(content_groups_service, "regroup", _boom)
            ru = await _undo(env, chat_id, a["id"])
            assert ru.status_code == 200, ru.text
            body = ru.json()
            assert body["status"] == "undone"
            assert body["result"]["undo_restored_grouping"] is False
            assert "database is locked" in body["result"]["undo_summary"]
            assert "Removed the saved custom content groups" in body["result"]["undo_summary"]
            assert (await _custom_cfg(env, d))["groups"] == []

    run(scenario())

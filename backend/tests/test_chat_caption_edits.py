"""The analyst's caption-edit actions (M12 follow-up batch E): `replace_text "old" "new"
<scope>`, a second quoted argument and the `all` scope; run at confirm with no job and no
snapshot; the card's before and after examples; Undo by caption hash. The rulings are
decision 21's batch E amendment and rulings 7 and 8 of 2026-12-10; the record is
docs/dev/analyst/caption-edits.md.
"""
import time
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select

from backend.models import ChatActionChange
from backend.services import analyst_actions, caption_service
from backend.services.analyst_actions import parse
from backend.services.caption_service import add_trigger, merge_tag, remove_trigger, replace_words, tidy_caption
from backend.services.dataset_busy import busy
from backend.tests.conftest import API, api_env, run
from backend.tests.test_chat_actions import _action, _confirm, _preview
from backend.tests.test_chat_file_actions import _images, _propose, _upload
from backend.tests.test_chat_label_action import _filter_number, _numbers, _undo
from backend.tests.test_chat_send import _setup


def _blk(*lines: str) -> str:
    return "```crucible-actions\n" + "\n".join(lines) + "\n```"


# --- The text edit ------------------------------------------------------------


def test_replace_words_is_literal_whole_word_and_case_sensitive():
    assert replace_words("a cat, category, Cat", "cat", "dog") == "a dog, category, Cat"
    assert replace_words("cat.cat", "cat", "dog") == "dog.dog"
    # Nothing in the replacement is read as a template or a pattern.
    assert replace_words("a cat", "cat", r"\1 $0") == r"a \1 $0"
    assert replace_words("a (red) hat", "(red)", "blue") == "a blue hat"
    assert replace_words("a.b axb", "a.b", "c") == "c axb"
    # No match: byte for byte, untidied.
    assert replace_words("a  cat ,, b", "dog", "x") == "a  cat ,, b"


def test_a_deletion_is_tidied():
    assert replace_words("red, cat, blue", "cat", "") == "red, blue"
    assert replace_words("cat, red", "cat", "") == "red"
    assert replace_words("red, cat", "cat", "") == "red"
    assert replace_words("a cat sat", "cat", "") == "a sat"
    assert tidy_caption("1,000 px, , sharp,") == "1,000 px, sharp"
    assert replace_words("a cat, dog.", "dog", "") == "a cat."


def test_only_a_line_with_a_match_is_tidied():
    # The Opus review of E1: tidying the whole caption flattened its line breaks.
    text = "a  cat\n\nsecond  paragraph"
    assert replace_words(text, "cat", "dog") == "a dog\n\nsecond  paragraph"
    assert replace_words("cat\n\nsecond paragraph cat", "cat", "dog") == "dog\n\nsecond paragraph dog"


# --- The parser ---------------------------------------------------------------


def test_the_parser_reads_two_arguments_and_all():
    got = parse(_blk(
        'replace_text "cat" "dog" all',
        'replace text: “cat” “” filter:3',
        'replace_text "a b" : "c" [[image:4]] [[image:7]]',
        'replace_text "x" "y" uncaptioned',
        'add_label "keep" all',
    ))
    assert [(p.action, p.scope_kind, p.finding_id, p.numbers, p.arg, p.arg2) for p in got] == [
        ("replace_text", "all", None, (), "cat", "dog"),
        ("replace_text", "filter", None, (3,), "cat", ""),
        ("replace_text", "images", None, (4, 7), "a b", "c"),
        ("replace_text", "finding", "uncaptioned", (), "x", "y"),
        ("add_label", "all", None, (), "keep", None),
    ]


def test_the_parser_drops_malformed_arguments():
    assert parse(_blk(
        'replace_text "a" "b" "c" all',        # three arguments
        'replace_text "" "b" all',             # an empty first
        'replace_text "a" "' + "n" * 65 + '" all',
        'replace_text "a" "b"',                # no scope
        'replace_text "a" "b" all extra',
    )) == []


def test_two_arguments_and_long_runs_of_spaces_stay_linear():
    gap = " " * 40_000
    start = time.monotonic()
    for line in ('replace_text "x"' + gap + '"y"' + gap + "!",
                 'replace_text "x"' + gap + ":" + gap + '"y"' + gap + "all!",
                 'replace_text' + gap + '"x" "y"' + gap):
        assert parse(_blk(line)) == []
    assert time.monotonic() - start < 2


# --- Storing ------------------------------------------------------------------


async def _caption(env, ds_id: str, per_name: dict[str, str]) -> None:
    imgs = await _images(env, ds_id)
    for name, text in per_name.items():
        r = await env.client.put(f"{API}/captions/image/{imgs[name].id}", json={"caption_text": text})
        assert r.status_code == 200, r.text


async def _captions(env, ds_id: str) -> dict[str, str]:
    return {n: img.caption_text for n, img in (await _images(env, ds_id)).items()}


def _sidecar(img) -> str:
    p = Path(img.file_path).with_suffix(".txt")
    return p.read_text(encoding="utf-8") if p.exists() else ""


def test_store_keeps_only_well_formed_caption_edits(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _caption(env, ds["id"], {"a.png": "a cat"})
            got = await _propose(env, fake_llm, chat_id,
                                 'replace_text "cat" "dog" all',
                                 'replace_text "Cat" "dog" all',     # case matters: another card
                                 'replace_text "cat" "dog" all',     # a repeat: one card
                                 'replace_text "cat" all',           # no replacement
                                 'replace_text "cat" "cat" all',     # the same text twice
                                 )
            assert [(a["action"], a["arg"], a["arg2"], a["scope_kind"]) for a in got] == [
                ("replace_text", "cat", "dog", "all"), ("replace_text", "Cat", "dog", "all")]
            assert got[0]["title"] == 'Replace "cat" with "dog" in 1 caption'
            assert got[1]["count_at_proposal"] == 0
            assert got[0]["invalidates"] == "captions"
            # A label action takes no second argument; it takes `all` since E3's trials.
            assert await _propose(env, fake_llm, chat_id, 'add_label "a" "b" uncaptioned') == []
            (lab,) = await _propose(env, fake_llm, chat_id, 'add_label "a" all')
            assert lab["scope_kind"] == "all" and lab["title"] == 'Add the label "a" to 1 image'

    run(scenario())


def test_the_caption_edits_need_captions(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"captions": False}})
            assert r.status_code == 200, r.text
            body = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert "replace_text" not in body["manifest"]["actions_offered"]
            assert "replace_text" not in body["messages"][0]["content"]
            assert await _propose(env, fake_llm, chat_id, 'replace_text "a" "b" all') == []

    run(scenario())


def test_the_prompt_offers_all_and_the_arguments():
    for tools in (False, True):
        text = analyst_actions.prompt_section(["score", "replace_text"], tools=tools)
        assert "all, for every image in the dataset" in text
        assert 'replace_text "old words" "new words"' in text and '""' in text
        # The label hint is the label actions' only.
        assert "count_images with a labels filter" not in text


# --- Running and undoing -------------------------------------------------------


def test_replace_runs_at_confirm_and_undo_puts_back_only_unedited_captions(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png"])
            await _caption(env, ds["id"], {"a.png": "a cat, category", "b.png": "cat", "c.png": "dog"})
            (a,) = await _propose(env, fake_llm, chat_id, 'replace_text "cat" "kitten" all')
            p = await _preview(env, chat_id, a["id"])
            assert p["snapshot"] is False and p["undo"] is True and p["refusals"] == []
            assert p["count"] == 2 and p["scope_words"] == "every image in the dataset"
            assert p["filter_spec"] == {} and len(p["sample_ids"]) == 2
            assert sorted((e["before"], e["after"]) for e in p["detail"]["examples"]) == [
                ("a cat, category", "a kitten, category"), ("cat", "kitten")]
            assert any("Whole words only" in n for n in p["detail"]["notes"])

            r = await _confirm(env, chat_id, a["id"], 2, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["status"] == "done" and out["job_id"] is None and out["version_id"] is None
            assert out["undoable"] is True
            assert out["result"]["summary"] == 'Replaced "cat" with "kitten" in 2 captions.'
            assert await _captions(env, ds["id"]) == {"a.png": "a kitten, category", "b.png": "kitten",
                                                      "c.png": "dog"}
            imgs = await _images(env, ds["id"])
            assert _sidecar(imgs["a.png"]) == "a kitten, category"

            # b is edited by hand since: its caption is the user's now.
            await _caption(env, ds["id"], {"b.png": "kitten, sitting"})
            r = await _undo(env, chat_id, a["id"])
            assert r.status_code == 200, r.text
            assert r.json()["status"] == "undone"
            assert r.json()["result"]["undo_summary"] == \
                "Put back 1 caption; 1 was edited since and left as it is."
            assert await _captions(env, ds["id"]) == {"a.png": "a cat, category", "b.png": "kitten, sitting",
                                                      "c.png": "dog"}
            imgs = await _images(env, ds["id"])
            assert _sidecar(imgs["a.png"]) == "a cat, category"
            assert (await _undo(env, chat_id, a["id"])).status_code == 409

    run(scenario())


def test_a_deletion_on_numbered_images_and_a_gone_image(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png"])
            await _caption(env, ds["id"], {"a.png": "red, cat, blue", "b.png": "cat", "c.png": "cat"})
            nums = await _numbers(env, chat_id, ds["id"], ["a.png", "b.png"])
            (a,) = await _propose(env, fake_llm, chat_id,
                                  f'replace_text "cat" "" images:{nums["a.png"]},{nums["b.png"]}')
            p = await _preview(env, chat_id, a["id"])
            assert p["title"] == 'Delete "cat" from 2 captions'
            r = await _confirm(env, chat_id, a["id"], 2, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _captions(env, ds["id"]) == {"a.png": "red, blue", "b.png": "", "c.png": "cat"}
            imgs = await _images(env, ds["id"])
            assert not Path(imgs["b.png"].file_path).with_suffix(".txt").exists()

            r = await env.client.delete(f"{API}/images/{imgs['b.png'].id}")
            assert r.status_code in (200, 204), r.text
            r = await _undo(env, chat_id, a["id"])
            assert r.status_code == 200, r.text
            assert r.json()["result"]["undo_summary"] == "Put back 1 caption; 1 image is gone."
            assert (await _captions(env, ds["id"]))["a.png"] == "red, cat, blue"

    run(scenario())


def test_a_filter_scope_counts_only_captions_that_change(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"])
            await _caption(env, ds["id"], {"a.png": "a cat", "b.png": "a dog"})
            f = await _filter_number(env, chat_id, {"captioned": True})
            (a,) = await _propose(env, fake_llm, chat_id, f'replace_text "cat" "kitten" filter:{f}')
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 1 and p["scope_words"] == f"filter {f}"

    run(scenario())


def test_a_caption_changed_since_the_card_is_refused(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _caption(env, ds["id"], {"a.png": "a cat"})
            (a,) = await _propose(env, fake_llm, chat_id, 'replace_text "cat" "dog" all')
            p = await _preview(env, chat_id, a["id"])
            # The same image would still change, but not as the card showed.
            await _caption(env, ds["id"], {"a.png": "the cat"})
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 409 and "changed since the card" in r.json()["detail"]
            assert (await _action(env, a["id"])).status == "pending"
            assert (await _captions(env, ds["id"]))["a.png"] == "the cat"

    run(scenario())


def test_a_busy_dataset_refuses_and_leaves_the_card_pending(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _caption(env, ds["id"], {"a.png": "a cat"})
            (a,) = await _propose(env, fake_llm, chat_id, 'replace_text "cat" "dog" all')
            p = await _preview(env, chat_id, a["id"])
            with busy(ds["id"], "restore"):
                r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
                assert r.status_code == 409 and "busy" in r.json()["detail"]
            assert (await _action(env, a["id"])).status == "pending"
            assert (await _captions(env, ds["id"]))["a.png"] == "a cat"

    run(scenario())


def test_a_failed_sidecar_write_leaves_the_card_pending_and_the_caption_alone(fake_llm, tmp_path, monkeypatch):
    async def refuse(*_a, **_k):
        raise HTTPException(409, "The disk said no.")

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _caption(env, ds["id"], {"a.png": "a cat"})
            (a,) = await _propose(env, fake_llm, chat_id, 'replace_text "cat" "dog" all')
            p = await _preview(env, chat_id, a["id"])
            # The claim, the caption and its change record are staged before the write.
            monkeypatch.setattr(caption_service, "_write_sidecars_async", refuse)
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 409, r.text
            assert (await _action(env, a["id"])).status == "pending"
            assert (await _captions(env, ds["id"]))["a.png"] == "a cat"
            async with env.Session() as db:
                assert (await db.execute(select(ChatActionChange))).first() is None

    run(scenario())


def test_a_write_that_fails_partway_puts_the_written_files_back(fake_llm, tmp_path, monkeypatch):
    real = caption_service._write_sidecars_async
    calls = []

    async def first_then_fail(pairs):
        calls.append(list(pairs))
        if len(calls) == 1:
            await real(pairs[:1])  # one file written, then the disk fails
            raise HTTPException(409, "The disk said no.")
        await real(pairs)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"])
            await _caption(env, ds["id"], {"a.png": "a cat", "b.png": "the cat"})
            (a,) = await _propose(env, fake_llm, chat_id, 'replace_text "cat" "dog" all')
            p = await _preview(env, chat_id, a["id"])
            monkeypatch.setattr(caption_service, "_write_sidecars_async", first_then_fail)
            r = await _confirm(env, chat_id, a["id"], 2, detail=p["detail"], snapshot=False)
            assert r.status_code == 409, r.text
            assert len(calls) == 2  # the write, then the put-back
            imgs = await _images(env, ds["id"])
            assert {n: _sidecar(imgs[n]) for n in ("a.png", "b.png")} == {"a.png": "a cat", "b.png": "the cat"}
            assert await _captions(env, ds["id"]) == {"a.png": "a cat", "b.png": "the cat"}

    run(scenario())


# --- Trigger words and tag merges (E2) ------------------------------------------


def test_a_trigger_word_goes_first_once_and_skips_the_uncaptioned():
    assert add_trigger("a, b, zxc, c", "zxc") == "zxc, a, b, c"        # moved, not doubled
    assert add_trigger("zxc, a, b", "zxc") == "zxc, a, b"              # first already
    assert add_trigger("a photo of a cat", "zxc") == "zxc, a photo of a cat"
    assert add_trigger("zxc a photo of a cat", "zxc") == "zxc a photo of a cat"
    assert add_trigger("", "zxc") == "" and add_trigger("  ", "zxc") == "  "
    # The Opus review of E2: prose with the word at its end had it twice.
    assert add_trigger("a photo of a woman standing in a park at sunset, zxc", "zxc") == \
        "zxc, a photo of a woman standing in a park at sunset"
    # A multi-line caption keeps its lines, and the word is never doubled across them.
    assert add_trigger("a, b,\nc, d", "zxc") == "zxc, a, b,\nc, d"
    assert add_trigger("a, b\nzxc, d", "zxc") == "zxc, a, b\nd"


def test_removing_a_trigger_word_takes_whole_tags_and_words_only():
    assert remove_trigger("zxc, a, b", "zxc") == "a, b"
    assert remove_trigger("a, zxc style, b", "zxc") == "a, zxc style, b"  # another tag
    assert remove_trigger("zxc, a photo of a dog sitting", "zxc") == "a photo of a dog sitting"
    assert remove_trigger("a, b", "zxc") == "a, b"
    assert remove_trigger("a, b\nzxc, d", "zxc") == "a, b\nd"


def test_a_merge_swaps_whole_tags_in_tag_style_captions_only():
    assert merge_tag("blond hair, smile, blonde hair", "blond hair", "blonde hair") == "blonde hair, smile"
    assert merge_tag("long blond hair, smile", "blond hair", "blonde hair") == "long blond hair, smile"
    prose = "a girl with blond hair smiling at the camera"
    assert merge_tag(prose, "blond hair", "blonde hair") == prose


def test_store_cleans_trigger_words_and_merges(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _caption(env, ds["id"], {"a.png": "a, b"})
            got = await _propose(env, fake_llm, chat_id,
                                 'add_trigger_word " zxc " all',
                                 'add_trigger_word "a, b" all',          # a comma splits it
                                 'add_trigger_word "zxc" "x" all',        # takes one argument
                                 'merge_tags "a" "b" all',
                                 'merge_tags "a" all',                    # no tag to keep
                                 'merge_tags "a" "a" all')
            assert [(a["action"], a["arg"], a["arg2"]) for a in got] == [
                ("add_trigger_word", "zxc", None), ("merge_tags", "a", "b")]
            assert got[0]["title"] == 'Add the trigger word "zxc" to 1 caption'
            assert got[1]["title"] == 'Merge the tag "a" into "b" in 1 caption'

    run(scenario())


def test_a_trigger_word_runs_skips_the_uncaptioned_and_undoes(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png"])
            await _caption(env, ds["id"], {"b.png": "red, zxc, blue", "c.png": "zxc, green"})
            (a,) = await _propose(env, fake_llm, chat_id, 'add_trigger_word "zxc" all')
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 1
            assert any("1 uncaptioned image is skipped" in n for n in p["detail"]["notes"])
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _captions(env, ds["id"]) == {"a.png": "", "b.png": "zxc, red, blue", "c.png": "zxc, green"}

            (rm,) = await _propose(env, fake_llm, chat_id, 'remove_trigger_word "zxc" all')
            p = await _preview(env, chat_id, rm["id"])
            r = await _confirm(env, chat_id, rm["id"], 2, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _captions(env, ds["id"]) == {"a.png": "", "b.png": "red, blue", "c.png": "green"}
            # The add's Undo now finds b edited since (by the remove), and leaves it.
            r = await _undo(env, chat_id, a["id"])
            assert r.json()["result"]["undo_summary"] == \
                "Put back 0 captions; 1 was edited since and left as it is."
            r = await _undo(env, chat_id, rm["id"])
            assert r.status_code == 200, r.text
            assert await _captions(env, ds["id"]) == {"a.png": "", "b.png": "zxc, red, blue", "c.png": "zxc, green"}

    run(scenario())


def test_a_merge_runs_on_tag_style_captions_and_names_the_prose_it_leaves(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png"])
            await _caption(env, ds["id"], {"a.png": "blond hair, smile, blonde hair",
                                           "b.png": "a girl with blond hair smiling at the camera"})
            (a,) = await _propose(env, fake_llm, chat_id, 'merge_tags "blond hair" "blonde hair" all')
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 1
            assert any('1 prose caption mentions "blond hair"' in n for n in p["detail"]["notes"])
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert r.json()["result"]["summary"] == 'Merged the tag "blond hair" into "blonde hair" in 1 caption.'
            caps = await _captions(env, ds["id"])
            assert caps["a.png"] == "blonde hair, smile"
            assert caps["b.png"].startswith("a girl with blond hair")

    run(scenario())


def test_merge_needs_tags_and_trigger_words_need_captions(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            for off, gone, kept in (({"tags": False}, "merge_tags", "add_trigger_word"),
                                    ({"captions": False}, "add_trigger_word", "merge_tags")):
                r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"tags": True, "captions": True,
                                                                                        **off}})
                assert r.status_code == 200, r.text
                body = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
                offered = body["manifest"]["actions_offered"]
                assert gone not in offered and kept in offered

    run(scenario())


def test_remove_label_takes_all_and_acts_only_where_the_label_is(fake_llm, tmp_path):
    # E3's trials: asked to remove a label "from every image", Gemma 4 12B wrote `all`.
    from backend.tests.test_chat_label_action import _assign, _label, _labels_on

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _upload(env, ds["id"], ["b.png", "c.png"])
            lid = await _label(env, "draft")
            await _assign(env, ds["id"], lid, ["a.png", "c.png"])
            (a,) = await _propose(env, fake_llm, chat_id, 'remove_label "draft" all')
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 2 and p["scope_words"] == "every image in the dataset"
            r = await _confirm(env, chat_id, a["id"], 2, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            assert await _labels_on(env, ds["id"], "draft") == []
            assert (await _undo(env, chat_id, a["id"])).status_code == 200
            assert await _labels_on(env, ds["id"], "draft") == ["a.png", "c.png"]

    run(scenario())

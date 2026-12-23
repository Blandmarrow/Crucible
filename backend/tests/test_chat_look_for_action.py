"""The analyst's `look_for` action (M12 batch G2c): the run the gallery's "Look for…" dialog
starts, on a filter, images or `all` (ruling 17), its phrase and optional "not this" as the
line's two quoted arguments, the model and the trial card choices. The run's matches come
back to the model in the context as a filter number, which `add_label` can label with its
own Undo (ruling 16). The record is docs/dev/analyst/look-for.md § The chat action.

The run asks the fake LLM for real; it answers a logprobs request "yes".
"""
from sqlalchemy import select

from backend.models import BackgroundJob, ChatRef, LookForResult, LookForRun
from backend.services import analyst_actions, analyst_refs
from backend.tests.conftest import API, api_env, run, wait_for_job
from backend.tests.test_caption_check_options import _probe
from backend.tests.test_chat_actions import _action, _confirm, _preview
from backend.tests.test_chat_file_actions import _propose, _upload
from backend.tests.test_chat_send import _send, _setup

MODEL = "fake-chat"


async def _ready(env) -> tuple[dict, dict, str]:
    """A dataset of three images and a chat whose provider may look at them."""
    ds, prov, chat_id = await _setup(env)
    await _upload(env, ds["id"], ["b.png", "c.png"])
    await _probe(env, prov["id"], {MODEL: (True, "off")})
    return ds, prov, chat_id


async def _run_card(env, chat_id: str, a: dict) -> tuple[dict, LookForRun]:
    p = await _preview(env, chat_id, a["id"])
    r = await _confirm(env, chat_id, a["id"], p["count"], detail=p["detail"])
    assert r.status_code == 200, r.text
    await wait_for_job(env, r.json()["job_id"])
    row = await _action(env, a["id"])
    assert row.status == "done", (row.status, row.error)
    async with env.Session() as db:
        run_row = await db.get(LookForRun, row.result["look_for_run_id"])
    await wait_for_job(env, row.result["look_for_job_id"])
    return row.result, run_row


def test_the_line_takes_a_phrase_and_an_optional_exclusion():
    text = ('```crucible-actions\nlook_for "a red cape" all\nlook_for "magic" "glare on glasses" filter:2\n'
            "look_for all\n```")
    parsed = analyst_actions.parse(text)
    # The third, with no phrase, parses; `store` drops it (the test below).
    assert [(p.scope_kind, p.arg, p.arg2) for p in parsed] == [
        ("all", "a red cape", None), ("filter", "magic", "glare on glasses"), ("all", None, None)]


def test_a_finding_is_not_a_scope_it_takes():
    assert analyst_actions.ACTIONS["look_for"].scopes == frozenset({"filter", "images", "all"})


def test_the_card_runs_the_dialogs_run_on_its_images(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _ready(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "a red cape" "red flags" all')
            assert a["title"] == 'Look for "a red cape" in 3 images'
            p = await _preview(env, chat_id, a["id"])
            (model,) = p["choices"]  # three images: no trial to choose
            assert model["key"] == "model" and model["default"] == f"{prov['id']}:{MODEL}"
            assert p["detail"]["notes"][0] == ('Asks each image: Does this image show: "a red cape"? '
                                               "Do not count red flags. Answer with one word, yes or no.")
            # Nothing changes an image: no snapshot, whatever the setting.
            assert p["snapshot"] is False
            # It changes no image: the card says so, rather than blaming the setting.
            assert p["changes_images"] is False and p["undo"] is False

            result, run_row = await _run_card(env, chat_id, a)
            assert result["phrase"] == "a red cape" and result["images"] == 3
            assert (run_row.phrase, run_row.exclude, run_row.chat_action_id) == ("a red cape", "red flags", a["id"])
            assert run_row.trial_size == 0 and run_row.scope["description"] == "every image in the dataset"
            async with env.Session() as db:
                job = await db.get(BackgroundJob, result["look_for_job_id"])
                answers = (await db.execute(select(LookForResult.answer).where(
                    LookForResult.run_id == run_row.id))).scalars().all()
            assert job.config["analyst_action_id"] == a["id"]
            assert sorted(answers) == ["yes", "yes", "yes"]
            assert (await _action(env, a["id"])).version_id is None

    run(scenario())


def test_a_large_scope_offers_the_trial_first(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _ready(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "a sword" all')

            async def forty(db, dataset_id, s):
                return 40

            monkeypatch.setattr(analyst_actions, "_filter_count", forty)
            p = await _preview(env, chat_id, a["id"])
            model, trial = p["choices"]
            assert trial["key"] == "trial" and trial["default"] == "trial"
            assert [o["value"] for o in trial["options"]] == ["trial", "all"]
            assert trial["options"][1]["label"] == "All 40 at once"

    run(scenario())


def test_no_provider_that_can_look_is_a_refusal(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "a sword" all')
            p = await _preview(env, chat_id, a["id"])
            assert p["choices"] == []
            (refusal,) = p["refusals"]
            assert refusal.startswith("No provider can look at images yet")
            # The local provider already sends images: the card names the logprobs check
            # it is missing, never a Send images switch that is already on.
            assert "no model has passed Check logprobs" in refusal and prov["name"] in refusal
            assert "Send images" not in refusal

            # A model that failed the check is counted, so the user knows one was tried.
            await _probe(env, prov["id"], {MODEL: (False, "off")})
            (refusal,) = (await _preview(env, chat_id, a["id"]))["refusals"]
            assert refusal.endswith("(1 model tried it and failed.)")

    run(scenario())


def test_a_line_with_a_quote_less_or_blank_phrase_is_dropped(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _ready(env)
            actions = await _propose(env, fake_llm, chat_id, 'look_for " " all', "look_for all")
            assert actions == []

    run(scenario())


def test_the_context_numbers_the_runs_yeses_and_add_label_labels_them(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _ready(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "a red cape" all')
            _result, run_row = await _run_card(env, chat_id, a)

            # The next send lists the run with a filter number for its yeses.
            r, _events = await _send(env, chat_id, "What did it find?")
            assert r.status_code == 200, r.text
            system = fake_llm.requests[-1]["json"]["messages"][0]["content"]
            assert "## Look-for runs in this chat" in system
            assert 'Look for "a red cape": 3 yes, 0 no of 3.' in system
            async with env.Session() as db:
                ref = (await db.execute(select(ChatRef).where(
                    ChatRef.chat_id == chat_id, ChatRef.kind == "filter"))).scalars().one()
            assert ref.filter_spec == {"look_for_run": run_row.id}
            assert f"Its yeses: [[filter:{ref.n}]]." in system

            (label,) = await _propose(env, fake_llm, chat_id, f'add_label "red cape" filter:{ref.n}')
            assert label["action"] == "add_label"
            p = await _preview(env, chat_id, label["id"])
            r = await _confirm(env, chat_id, label["id"], p["count"], detail=p["detail"])
            assert r.status_code == 200, r.text
            assert (await _action(env, label["id"])).status == "done"
            assert p["count"] == 3

    run(scenario())


def test_the_chip_names_the_phrase():
    words = analyst_refs.describe_filter({"look_for_run": "r1"}, {}, {"r1": "a red cape"})
    assert words == 'found by looking for "a red cape"'
    assert analyst_refs.describe_filter({"look_for_run": "r1"}) == "found by a look-for run"


def _system(fake_llm) -> str:
    return fake_llm.requests[-1]["json"]["messages"][0]["content"]


def test_the_preview_peeks_at_the_number_and_writes_none(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _ready(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "a red cape" all')
            await _run_card(env, chat_id, a)
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})
            assert r.status_code == 200, r.text
            assert "Its yeses: [[filter:1]]." in r.json()["messages"][0]["content"]
            async with env.Session() as db:
                assert (await db.execute(select(ChatRef).where(ChatRef.chat_id == chat_id))).first() is None
            # The send gives the number the preview showed.
            await _send(env, chat_id, "What did it find?")
            assert "Its yeses: [[filter:1]]." in _system(fake_llm)

    run(scenario())


def test_a_run_whose_action_id_now_names_another_action_is_not_listed(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _ready(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "a red cape" all')
            _result, run_row = await _run_card(env, chat_id, a)
            (other,) = await _propose(env, fake_llm, chat_id, 'add_label "x" all')
            # As if the look_for action's chat were deleted and SQLite gave its id to
            # another action: the id alone matches, the result does not.
            async with env.Session() as db:
                (await db.get(LookForRun, run_row.id)).chat_action_id = other["id"]
                await db.commit()
            await _send(env, chat_id, "What did it find?")
            assert "Look-for runs in this chat" not in _system(fake_llm)

    run(scenario())


def test_run_the_rest_tags_its_job_as_the_actions(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _ready(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "a red cape" all')
            _result, run_row = await _run_card(env, chat_id, a)
            async with env.Session() as db:
                row = (await db.execute(select(LookForResult).where(
                    LookForResult.run_id == run_row.id))).scalars().first()
                row.answer = None
                await db.commit()
            r = await env.client.post(f"{API}/look-for/runs/{run_row.id}/rest")
            assert r.status_code == 200 and r.json()["job_id"], r.text
            async with env.Session() as db:
                job = await db.get(BackgroundJob, r.json()["job_id"])
            assert job.config["analyst_action_id"] == a["id"]
            await wait_for_job(env, job.id)

    run(scenario())


def test_the_context_numbers_no_answers_and_preview_peeks_both(fake_llm, tmp_path):
    """Decision 25 Step 5: `_look_for_lines` numbers both yeses and noes (and noes alone
    when a run has 0 yeses), with preview peeking without writes and matching send."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _ready(env)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "a red cape" all')
            _result, run_row = await _run_card(env, chat_id, a)
            async with env.Session() as db:
                rows = (await db.execute(
                    select(LookForResult).where(LookForResult.run_id == run_row.id).order_by(LookForResult.rank)
                )).scalars().all()
                rows[0].answer = "yes"
                rows[1].answer = "no"
                rows[2].answer = "no"
                await db.commit()

            prev = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "check"})
            assert prev.status_code == 200, prev.text
            assert "Its yeses: [[filter:1]]. Its noes: [[filter:2]]." in prev.json()["messages"][0]["content"]
            async with env.Session() as db:
                assert (await db.execute(select(ChatRef).where(ChatRef.chat_id == chat_id))).first() is None

            await _send(env, chat_id, "Check both")
            assert "Its yeses: [[filter:1]]. Its noes: [[filter:2]]." in _system(fake_llm)
            async with env.Session() as db:
                refs = (await db.execute(
                    select(ChatRef).where(ChatRef.chat_id == chat_id, ChatRef.kind == "filter").order_by(ChatRef.n)
                )).scalars().all()
            assert [(r.n, r.filter_spec) for r in refs] == [
                (1, {"look_for_run": run_row.id}),
                (2, {"look_for_run": run_row.id, "look_for_answer": "no"}),
            ]

            # When all answers are "no", only `Its noes:` appears.
            async with env.Session() as db:
                for row in (await db.execute(
                    select(LookForResult).where(LookForResult.run_id == run_row.id)
                )).scalars().all():
                    row.answer = "no"
                await db.commit()
            prev_no_only = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "noes"})
            sys_no = prev_no_only.json()["messages"][0]["content"]
            assert "Its yeses:" not in sys_no
            assert "Its noes: [[filter:2]]." in sys_no

    run(scenario())

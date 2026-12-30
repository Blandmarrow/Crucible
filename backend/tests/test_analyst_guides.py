"""Tests for on-demand analyst guides (`analyst_guides.py` and `get_guide` tool)."""
from __future__ import annotations

import json

from backend.models import ChatToolCall
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import (
    analyst_actions,
    analyst_context,
    analyst_guides,
    analyst_tools,
)
from backend.tests.conftest import api_env, run
from backend.tests.fake_llm import Reply, ToolCall
from backend.tests.test_chat_send import _send
from backend.tests.test_chat_tools import _setup

ALL_ON = {c: True for c in PRIVACY_CATEGORIES}


def _privacy(on: set[str]) -> dict[str, bool]:
    return {c: c in on for c in PRIVACY_CATEGORIES}


def test_every_guide_fits_inside_tool_result_min_chars():
    """No registered guide may be truncated even at the smallest tool-result cap."""
    for topic, guide in analyst_guides.GUIDES.items():
        items = [analyst_context.ContextItem("numbers", sec, own=True) for sec in guide.render(True)]
        rendered = analyst_context.render_tool_result(
            "Result of get_guide", items, ALL_ON, max_chars=analyst_context.TOOL_RESULT_MIN_CHARS,
        )
        assert rendered.cut == 0, f"Guide {topic!r} was truncated at TOOL_RESULT_MIN_CHARS ({rendered.chars} chars)"
        assert rendered.withheld == {}
        assert rendered.categories == ["numbers"]
        assert f"- Guide: {topic} " in rendered.text
        if topic == "recaption":
            assert "```crucible-recaption" in rendered.text
            assert "{previous_caption}" in rendered.text
        elif topic == "content_groups":
            assert "```crucible-content-groups" in rendered.text
            assert "mode: independent" in rendered.text
        elif topic == "attributes":
            assert "propose_plan" in rendered.text
            assert "create_axes" in rendered.text
            assert 'get_guide("plan")' in rendered.text
        elif topic == "training":
            assert "list_training_runs" in rendered.text
            assert "compare_training_runs" in rendered.text
            assert "view_training_samples" in rendered.text


def test_privacy_gates_offered_guides_and_dynamic_enum(monkeypatch):
    # Default (PLAN_DRAFTING_ENABLED=True): `plan` guide is offered whenever `numbers` is on.
    assert analyst_tools.PLAN_DRAFTING_ENABLED is True
    all_specs_on = {s["function"]["name"]: s["function"] for s in analyst_tools.tool_specs(ALL_ON)}
    assert all_specs_on["get_guide"]["parameters"]["properties"]["topic"]["enum"] == [
        "recaption", "content_groups", "attributes", "plan",
    ]

    # Numbers only (identity off): `recaption` and `plan` are offered; identity-gated guides are hidden.
    num_only = _privacy({"numbers"})
    num_specs_on = {s["function"]["name"]: s["function"] for s in analyst_tools.tool_specs(num_only)}
    assert num_specs_on["get_guide"]["parameters"]["properties"]["topic"]["enum"] == ["recaption", "plan"]
    num_only_prompt_on = analyst_actions.prompt_section(analyst_actions.offered(num_only), tools=True, privacy=num_only)
    assert "- plan:" in num_only_prompt_on
    assert "attributes" not in num_only_prompt_on
    assert "content_groups" not in num_only_prompt_on
    assert "recaption" in num_only_prompt_on

    # Numbers off: get_guide is not offered at all.
    no_num = _privacy({"identity", "captions", "tags"})
    assert "get_guide" not in {t.name for t in analyst_tools.offered(no_num)}

    # Training guide is gated behind has_training_runs=True (+ numbers).
    assert "training" not in {g.topic for g in analyst_guides.offered_guides(ALL_ON)}
    assert "training" in {g.topic for g in analyst_guides.offered_guides(ALL_ON, has_training_runs=True)}
    assert "training" in {g.topic for g in analyst_guides.offered_guides(num_only, has_training_runs=True)}
    assert "training" not in {g.topic for g in analyst_guides.offered_guides(no_num, has_training_runs=True)}
    tr_specs = {s["function"]["name"]: s["function"] for s in analyst_tools.tool_specs(ALL_ON, has_training_runs=True)}
    assert "training" in tr_specs["get_guide"]["parameters"]["properties"]["topic"]["enum"]
    tr_prompt = analyst_actions.prompt_section(
        analyst_actions.offered(num_only), tools=True, privacy=num_only, has_training_runs=True,
    )
    assert "- training:" in tr_prompt
    assert "- training:" not in num_only_prompt_on

    # Kill-switch (PLAN_DRAFTING_ENABLED=False): `plan` guide is hidden from live chats.
    monkeypatch.setattr(analyst_tools, "PLAN_DRAFTING_ENABLED", False)
    all_specs = {s["function"]["name"]: s["function"] for s in analyst_tools.tool_specs(ALL_ON)}
    assert all_specs["get_guide"]["parameters"]["properties"]["topic"]["enum"] == [
        "recaption", "content_groups", "attributes",
    ]
    num_specs = {s["function"]["name"]: s["function"] for s in analyst_tools.tool_specs(num_only)}
    assert num_specs["get_guide"]["parameters"]["properties"]["topic"]["enum"] == ["recaption"]
    num_only_prompt = analyst_actions.prompt_section(analyst_actions.offered(num_only), tools=True, privacy=num_only)
    assert "attributes" not in num_only_prompt
    assert "content_groups" not in num_only_prompt
    assert "- plan:" not in num_only_prompt
    assert "recaption" in num_only_prompt
    assert "get_guide" not in {t.name for t in analyst_tools.offered(no_num)}
    attr_sections = "\n".join(analyst_guides.GUIDES["attributes"].render(True))
    assert "propose_plan" not in attr_sections
    assert 'get_guide("plan")' not in attr_sections


def test_prompt_switches_between_inline_and_guide_index():
    with_tools = analyst_actions.prompt_section(tools=True)
    without_tools = analyst_actions.prompt_section(tools=False)

    # With tools: compact guide index instead of full fenced DSL blocks.
    assert "get_guide(topic)" in with_tools
    assert "`crucible-recaption` block" in with_tools
    assert "`crucible-content-groups` block" in with_tools
    assert "```crucible-recaption" not in with_tools
    assert "```crucible-content-groups" not in with_tools

    # Without tools: full inline blocks so unprobed models still have exact syntax.
    assert "get_guide(topic)" not in without_tools
    assert "```crucible-recaption" in without_tools
    assert "```crucible-content-groups" in without_tools

    # Action-only subsets also respect the tools flag.
    assert "get_guide(topic)" in analyst_actions.prompt_section(["recaption"], tools=True)
    assert "content_groups" not in analyst_actions.prompt_section(["recaption"], tools=True)
    assert "```crucible-recaption" in analyst_actions.prompt_section(["recaption"], tools=False)


def test_format_tool_digest_reads_topic_from_facts_only():
    call = ChatToolCall(
        name="get_guide",
        arguments='{"topic": "SECRET_ARG_NEVER_ECHOED"}',
        status="ok",
        result_text="Result of get_guide\n- Guide: content_groups — Custom CLIP content groups\n- ...",
    )
    digest = analyst_context.format_tool_digest([call])
    assert digest == "[Tools used: get_guide (content_groups)]"
    assert "SECRET_ARG" not in digest


def test_guide_registry_matches_action_privacy_and_look_for_scope():
    """Every action-backed guide must match its action's privacy needs (+ numbers), and
    `look_for` (which does not accept finding IDs) must never advertise finding scopes."""
    for g in analyst_guides.GUIDES.values():
        if g.action is not None:
            assert g.action in analyst_actions.ACTIONS
            assert g.needs == (analyst_actions.ACTIONS[g.action].needs | {"numbers"})

    for tools in (True, False):
        text = analyst_actions.prompt_section(tools=tools)
        lf_line = next(l for l in text.splitlines() if l.startswith("- look_for:"))
        assert "finding_id" not in lf_line and "uncaptioned" not in lf_line
        assert ("filter:N" in lf_line) if tools else ('"a red scarf" all.' in lf_line)


def test_fixed_prompt_and_tool_schema_size_ceiling():
    """Guard against accidental fixed-prompt bloat (baseline before diet was 40,807 chars)."""
    static_prompt = "\n\n".join([
        analyst_context.SYSTEM_PROMPT,
        analyst_context.settings_prompt(ALL_ON) or "",
        analyst_context.TOOLS_PROMPT,
        analyst_context.VIEW_PROMPT,
        analyst_actions.prompt_section(tools=True),
    ])
    tools_json = json.dumps(analyst_tools.tool_specs(ALL_ON, vision=True))
    total_chars = len(static_prompt) + len(tools_json)
    assert total_chars <= 33_000, f"Fixed prompt + tools grew to {total_chars:,} chars"


def test_get_guide_runtime_privacy_unknown_topic_and_action_hint(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("guides-unit")
            async with env.Session() as db:
                from backend.models import Dataset

                ds_row = await db.get(Dataset, ds["id"])
                # Valid call returns full guide with zero truncation.
                ok = await analyst_tools.run_tool(
                    db, ds_row, "get_guide", '{"topic": "content_groups"}', ALL_ON,
                    analyst_context.TOOL_RESULT_MIN_CHARS, chat_id="c1",
                )
                assert not ok.error and ok.cut == 0 and "```crucible-content-groups" in ok.text

                # Privacy-gated topic refused when identity is off.
                denied = await analyst_tools.run_tool(
                    db, ds_row, "get_guide", '{"topic": "content_groups"}', _privacy({"numbers"}),
                    chat_id="c1",
                )
                assert denied.error and "not available under this chat's privacy" in denied.text

                # Unknown topic rejected without leaking privacy-gated topics or raw input.
                bad = await analyst_tools.run_tool(
                    db, ds_row, "get_guide", '{"topic": "SECRET_NONEXISTENT"}', _privacy({"numbers"}),
                    chat_id="c1",
                )
                assert bad.error and "Unknown guide topic" in bad.text
                assert "SECRET_NONEXISTENT" not in bad.text
                assert "content_groups" not in bad.text
                assert "recaption" in bad.text

                # Calling update_content_groups or recaption as a tool points at get_guide.
                cg_err = await analyst_tools.run_tool(
                    db, ds_row, "update_content_groups", "{}", ALL_ON, chat_id="c1",
                )
                assert cg_err.error
                assert "update_content_groups is an action, not a tool" in cg_err.text
                assert "get_guide(topic='content_groups')" in cg_err.text
                assert "crucible-content-groups block" in cg_err.text

                rec_err = await analyst_tools.run_tool(
                    db, ds_row, "recaption", "{}", ALL_ON, chat_id="c1",
                )
                assert rec_err.error
                assert "recaption is an action, not a tool" in rec_err.text
                assert "get_guide(topic='recaption')" in rec_err.text
                assert "crucible-recaption block" in rec_err.text

    run(scenario())


def test_get_guide_round_trip_produces_content_groups_card(fake_llm, tmp_path):
    """End-to-end fake_llm flow: probed chat calls `get_guide(topic="content_groups")` and
    then emits a valid `crucible-content-groups` action card."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env, privacy=ALL_ON)
            fake_llm.replies += [
                Reply(
                    text="",
                    finish_reason="tool_calls",
                    tool_calls=[ToolCall("get_guide", '{"topic": "content_groups"}')],
                ),
                Reply(
                    text=(
                        "Here is the proposed group:\n\n"
                        "```crucible-content-groups\n"
                        "mode: independent\n"
                        'add "Night city" | phrases: night cityscape; neon street\n'
                        "```\n"
                    ),
                ),
            ]
            r, events = await _send(env, chat_id, "Create a Night city content group.")
            assert r.status_code == 200, r.text
            final = events[-1][1]
            assert final["status"] == "complete"
            assert [c["name"] for c in final["tool_calls"]] == ["get_guide"]
            assert final["tool_calls"][0]["status"] == "ok"
            assert "```crucible-content-groups" in final["tool_calls"][0]["result_text"]
            assert len(final["actions"]) == 1
            assert final["actions"][0]["action"] == "update_content_groups"

    run(scenario())

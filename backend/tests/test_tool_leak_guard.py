"""Unit tests for the streaming and history tool-call leak guard (Decision 25 Step 2)."""
import pytest

from backend.services.tool_leak_guard import ToolCallLeakFilter, strip_leaked_tool_calls


def _run_chunked(text: str, chunk_size: int) -> tuple[str, int, int]:
    parts: list[str] = []
    filt = ToolCallLeakFilter(parts.append)
    for i in range(0, len(text), chunk_size):
        filt.feed(text[i:i + chunk_size])
    filt.flush()
    return "".join(parts), filt.stripped, filt.raw_chars


@pytest.mark.parametrize("payload,expected,expected_stripped", [
    # Qwen XML format (observed on Strata in Step 1)
    (
        "<tool_call><function=breakdown><parameter=by>subfolder</parameter></function></tool_call>",
        "",
        1,
    ),
    (
        "Here are the counts.\n<tool_call><function=count_images></function></tool_call>\nAll set.",
        "Here are the counts.\n\nAll set.",
        1,
    ),
    # Qwen / Hermes JSON format (object and array, with whitespace)
    (
        '<tool_call>\n{"name": "list_snapshots", "arguments": {}}\n</tool_call>',
        "",
        1,
    ),
    (
        'Summary first. <tool_call>[{"name": "tag_stats", "arguments": {}}]</tool_call>',
        "Summary first. ",
        1,
    ),
    # Empty leaked pair
    ("<tool_call></tool_call>", "", 1),
    # Gemma 4 formats (observed on LM Studio in Step 1)
    ("<|tool_call>call:breakdown{}<tool_call|>", "", 1),
    ("Done.<|tool_call>call:count_images{captioned:false}<tool_call|> Next.", "Done. Next.", 1),
    ("<|call:breakdown{by:subfolder}<call|>", "", 1),
    ("Before <|call:list_snapshots{}<call|> after", "Before  after", 1),
    # Multiple leaked blocks in one reply
    (
        "<tool_call><function=a></tool_call>\n<tool_call><function=b></tool_call>",
        "\n",
        2,
    ),
    # Unclosed blocks at EOF
    ('<tool_call>{"name": "count_images", "arguments": ', "", 1),
    ("Partial answer.\n<tool_call><function=breakdown><parameter=by>subfolder", "Partial answer.\n", 1),
    ("<|tool_call>call:breakdown{", "", 1),
    ("<|call:breakdown{by:subfolder", "", 1),
    # Leading `<` immediately before a real leaked tag
    ("a <<tool_call><function=x></tool_call>", "a <", 1),
    # Inline code immediately followed (no space) by a real leaked tag
    ("`code`<tool_call><function=x></tool_call>", "`code`", 1),
    # Stray unmatched backtick on line 1 must not blind the guard on line 2
    ("A stray ` backtick.\n<tool_call><function=x></tool_call>", "A stray ` backtick.\n", 1),
])
@pytest.mark.parametrize("chunk_size", [1, 2, 3, 7, 1000])
def test_leaked_blocks_stripped_identically_across_chunk_sizes(payload, expected, expected_stripped, chunk_size):
    out, stripped, raw = _run_chunked(payload, chunk_size)
    assert out == expected
    assert stripped == expected_stripped
    assert raw == len(payload)
    assert strip_leaked_tool_calls(payload) == expected


@pytest.mark.parametrize("prose", [
    # Exact tag matching only
    "<tool_calling>{foo}</tool_calling>",
    "<tool_call_extra><function=x></tool_call_extra>",
    "<|tool_calls>call:breakdown{}<tool_call|>",
    # Plain prose discussing the tags
    "The server emitted a raw <tool_call> tag when tool parsing turned off.",
    "In Qwen's template, calls sit between <tool_call> and </tool_call>.",
    "The <|tool_call> token and <|call: prefix belong to Gemma 4.",
    "A sentence ending with <tool_call>",
    "Comparison: a < b and c < d and <",
    # Inline backticks (single and multi-tick)
    'Tool calls look like `<tool_call>{"name": "count_images"}</tool_call>` in Qwen.',
    'Or ``<|tool_call>call:breakdown{}<tool_call|>`` in Gemma 4.',
    '```<tool_call>{"name": "inline_triple"}</tool_call>```',
    # Fenced code blocks (backticks and tildes)
    "Example:\n```xml\n<tool_call><function=breakdown></function></tool_call>\n```\nDone.",
    "Example:\n~~~\n<|tool_call>call:breakdown{}<tool_call|>\n~~~\nDone.",
])
@pytest.mark.parametrize("chunk_size", [1, 3, 1000])
def test_prose_and_code_blocks_are_preserved(prose, chunk_size):
    out, stripped, _raw = _run_chunked(prose, chunk_size)
    assert out == prose
    assert stripped == 0
    assert strip_leaked_tool_calls(prose) == prose


@pytest.mark.parametrize("chunk_size", [1, 4, 1000])
def test_leak_after_closing_code_fence_is_still_stripped(chunk_size):
    text = (
        "Example:\n```xml\n<tool_call><function=keep_me></function></tool_call>\n```\n"
        "<tool_call><function=strip_me></function></tool_call>"
    )
    expected = "Example:\n```xml\n<tool_call><function=keep_me></function></tool_call>\n```\n"
    out, stripped, _raw = _run_chunked(text, chunk_size)
    assert out == expected
    assert stripped == 1


@pytest.mark.parametrize("chunk_size", [1, 3, 1000])
def test_prose_tag_immediately_before_real_leak(chunk_size):
    text = "Prose <tool_call> <tool_call><function=x></tool_call>"
    out, stripped, _raw = _run_chunked(text, chunk_size)
    assert out == "Prose <tool_call> "
    assert stripped == 1

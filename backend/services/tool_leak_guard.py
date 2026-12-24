"""Streaming and history guard against leaked raw tool-call tags (Decision 25 Step 2).

Some local inference servers (Strata/llama.cpp for Qwen, LM Studio for Gemma 4) occasionally
emit raw tool-call markup as plain assistant text instead of structured `tool_calls` — both
on wrap-up rounds and on normal rounds (measured in Step 1, `docs/dev/analyst/trial-runs-2026-12.md`).

`ToolCallLeakFilter` wraps `on_text` during a stream so raw leaked blocks are held back and
dropped before they reach SSE listeners, `run.parts`, or the database. `strip_leaked_tool_calls`
runs the exact same filter over stored assistant rows in `_history` so older chats are cleaned
on read without a migration.

Safeguards:
- Exact tag matching only (`<tool_call>`, `<|tool_call>`, `<|call:`), never `<tool_calling>` etc.
- Prose and code preservation: fenced code blocks (` ``` ` / `~~~`) and single-line inline
  backtick spans pass through untouched; outside code, an opening tag is only confirmed as a
  leak when followed by a real tool-call payload (`{`, `[`, `<function=`, `call:`, an immediate
  closing tag, or an identifier after `<|call:`), so prose such as "the `<tool_call>` tag" or
  "between `<tool_call>` and `</tool_call>`" streams normally.
- Linear time, character-by-character state machine (no backtracking regexes): identical output
  regardless of how a server splits chunks, and bounded memory inside a leaked block.
"""
from __future__ import annotations

from collections.abc import Callable

# Exact opening tags recognized outside Markdown code.
_OPEN_TAGS = ("<tool_call>", "<|tool_call>", "<|call:")

# For `<tool_call>` and `<|tool_call>`, payload prefixes (after optional whitespace) that
# confirm a real leaked tool call rather than prose mentioning the tag.
_PAYLOAD_SIGNATURES: dict[str, tuple[str, ...]] = {
    "<tool_call>": ("{", "[", "<function=", "call:", "</tool_call>"),
    "<|tool_call>": ("call:", "{", "[", "<function=", "<tool_call|>"),
}
_IMMEDIATE_CLOSE: dict[str, str] = {
    "<tool_call>": "</tool_call>",
    "<|tool_call>": "<tool_call|>",
}
_CLOSE_TAGS: dict[str, tuple[str, ...]] = {
    "<tool_call>": ("</tool_call>",),
    "<|tool_call>": ("<tool_call|>", "</tool_call>"),
    "<|call:": ("<call|>", "<tool_call|>"),
}

_MAX_WHITESPACE_WAIT = 128
_WS = frozenset((" ", "\t", "\r", "\n"))

_NORMAL = 0
_MATCH_TAG = 1
_CONFIRM_PAYLOAD = 2
_IN_LEAK = 3


class ToolCallLeakFilter:
    """Incremental filter that holds back and drops leaked raw tool-call blocks.

    Feed streamed pieces with `feed(piece)` and call `flush()` once the stream completes
    normally. `stripped` counts dropped leaked blocks (including an unclosed confirmed block
    dropped at `flush()`); `raw_chars` counts all characters fed before stripping.
    """

    def __init__(self, on_text: Callable[[str], None]) -> None:
        self._on_text = on_text
        self.stripped: int = 0
        self.raw_chars: int = 0

        self._state: int = _NORMAL
        self._tag_buf: str = ""
        self._open_tag: str = ""
        self._ws_buf: str = ""
        self._sig_buf: str = ""
        self._close_tags: tuple[str, ...] = ()
        self._max_close: int = 0
        self._leak_tail: str = ""

        # Markdown fenced-code and single-line inline-backtick state (only updated on
        # text that actually passes through as normal output).
        self._at_line_start: bool = True
        self._line_indent: int = 0
        self._fence_run_char: str = ""
        self._fence_run_len: int = 0
        self._pending_fence: tuple[str, int] | None = None
        self._in_fence: bool = False
        self._fence_char: str = ""
        self._fence_len: int = 0
        self._close_fence_indent: int = 0
        self._close_fence_run: int = 0
        self._close_fence_valid: bool = True

        # Single-line inline backtick span tracking.
        self._tick_run: int = 0
        self._inline_ticks: int = 0

    def feed(self, piece: str) -> None:
        if not piece:
            return
        self.raw_chars += len(piece)
        out: list[str] = []
        for ch in piece:
            self._step(ch, out)
        if out:
            self._on_text("".join(out))

    def flush(self) -> None:
        """Finalize at normal end of stream.

        An unclosed confirmed leaked block is dropped (and counted in `stripped`).
        An unconfirmed partial tag prefix (e.g. a trailing `<` or prose ending with
        `<tool_call>`) is emitted so normal text is never truncated.
        """
        out: list[str] = []
        if self._state == _IN_LEAK:
            self.stripped += 1
        elif self._state == _MATCH_TAG:
            for ch in self._tag_buf:
                self._emit_normal(ch, out)
        elif self._state == _CONFIRM_PAYLOAD:
            for ch in self._open_tag + self._ws_buf + self._sig_buf:
                self._emit_normal(ch, out)
        self._state = _NORMAL
        self._tag_buf = ""
        self._open_tag = ""
        self._ws_buf = ""
        self._sig_buf = ""
        self._close_tags = ()
        self._max_close = 0
        self._leak_tail = ""
        if out:
            self._on_text("".join(out))

    # --- Internal state machine -------------------------------------------------------

    def _in_code(self) -> bool:
        return self._in_fence or self._inline_ticks > 0 or self._tick_run > 0

    def _step(self, ch: str, out: list[str]) -> None:
        if self._state == _NORMAL:
            self._step_normal(ch, out)
        elif self._state == _MATCH_TAG:
            self._step_match_tag(ch, out)
        elif self._state == _CONFIRM_PAYLOAD:
            self._step_confirm_payload(ch, out)
        else:
            self._step_in_leak(ch)

    def _step_normal(self, ch: str, out: list[str]) -> None:
        if ch != "`" and self._tick_run:
            self._finish_tick_run()
        if ch == "<" and not self._in_code():
            self._state = _MATCH_TAG
            self._tag_buf = "<"
            return
        self._emit_normal(ch, out)

    def _step_match_tag(self, ch: str, out: list[str]) -> None:
        cand = self._tag_buf + ch
        if cand in _OPEN_TAGS:
            self._open_tag = cand
            self._tag_buf = ""
            self._ws_buf = ""
            self._sig_buf = ""
            self._state = _CONFIRM_PAYLOAD
            return
        if any(tag.startswith(cand) for tag in _OPEN_TAGS):
            self._tag_buf = cand
            return
        # Not an opening tag: emit everything buffered before `ch`, then process `ch` normally.
        held = self._tag_buf
        self._tag_buf = ""
        self._state = _NORMAL
        for prev in held:
            self._emit_normal(prev, out)
        self._step_normal(ch, out)

    def _step_confirm_payload(self, ch: str, out: list[str]) -> None:
        if self._open_tag == "<|call:":
            if ch.isascii() and (ch.isalpha() or ch == "_"):
                self._enter_leak(self._open_tag, ch)
                return
            self._abort_confirm(ch, out)
            return

        if not self._sig_buf and ch in _WS:
            if len(self._ws_buf) < _MAX_WHITESPACE_WAIT:
                self._ws_buf += ch
                return
            self._abort_confirm(ch, out)
            return

        cand = self._sig_buf + ch
        sigs = _PAYLOAD_SIGNATURES[self._open_tag]
        if cand == _IMMEDIATE_CLOSE[self._open_tag]:
            # Empty leaked tag pair (e.g. `<tool_call></tool_call>`): drop immediately.
            self.stripped += 1
            self._reset_confirm()
            self._state = _NORMAL
            return
        if cand in sigs:
            self._enter_leak(self._open_tag, cand)
            return
        if any(s.startswith(cand) for s in sigs):
            self._sig_buf = cand
            return
        self._abort_confirm(ch, out)

    def _enter_leak(self, open_tag: str, initial: str) -> None:
        close_tags = _CLOSE_TAGS[open_tag]
        self._close_tags = close_tags
        self._max_close = max(len(t) for t in close_tags)
        self._leak_tail = initial[-self._max_close:]
        self._reset_confirm()
        self._state = _IN_LEAK

    def _reset_confirm(self) -> None:
        self._open_tag = ""
        self._ws_buf = ""
        self._sig_buf = ""

    def _abort_confirm(self, ch: str, out: list[str]) -> None:
        """The matched tag turned out to be prose: emit the tag itself, then replay the
        buffered lookahead + `ch` through normal state so newlines, code fences, backticks,
        or an immediately following real tag are all handled properly."""
        open_tag = self._open_tag
        replay = self._ws_buf + self._sig_buf + ch
        self._reset_confirm()
        self._state = _NORMAL
        for prev in open_tag:
            self._emit_normal(prev, out)
        for nxt in replay:
            self._step(nxt, out)

    def _step_in_leak(self, ch: str) -> None:
        self._leak_tail = (self._leak_tail + ch)[-self._max_close:]
        if any(self._leak_tail.endswith(tag) for tag in self._close_tags):
            self.stripped += 1
            self._leak_tail = ""
            self._close_tags = ()
            self._max_close = 0
            self._state = _NORMAL

    # --- Normal emission & Markdown code tracking -------------------------------------

    def _finish_tick_run(self) -> None:
        if not self._tick_run:
            return
        run = self._tick_run
        self._tick_run = 0
        if self._inline_ticks == 0:
            self._inline_ticks = run
        elif run == self._inline_ticks:
            self._inline_ticks = 0

    def _emit_normal(self, ch: str, out: list[str]) -> None:
        out.append(ch)

        if self._in_fence:
            if ch == "\n":
                if self._close_fence_valid and self._close_fence_run >= self._fence_len:
                    self._in_fence = False
                    self._fence_char = ""
                    self._fence_len = 0
                self._reset_line_state()
                return
            if self._at_line_start:
                if ch == " " and self._close_fence_run == 0 and self._close_fence_indent < 3:
                    self._close_fence_indent += 1
                elif ch == self._fence_char:
                    self._close_fence_run += 1
                else:
                    self._at_line_start = False
                    if self._close_fence_run < self._fence_len or ch not in (" ", "\t", "\r"):
                        self._close_fence_valid = False
            else:
                if self._close_fence_valid and ch not in (" ", "\t", "\r"):
                    self._close_fence_valid = False
            return

        # Outside a fenced code block.
        if ch == "\n":
            self._finish_tick_run()
            self._inline_ticks = 0
            if self._pending_fence is not None:
                self._in_fence = True
                self._fence_char, self._fence_len = self._pending_fence
            self._reset_line_state()
            return

        if self._at_line_start:
            if ch == " " and self._fence_run_len == 0 and self._line_indent < 3:
                self._line_indent += 1
                return
            if ch in ("`", "~") and (self._fence_run_len == 0 or ch == self._fence_run_char):
                self._fence_run_char = ch
                self._fence_run_len += 1
                if self._fence_run_len >= 3:
                    self._pending_fence = (ch, self._fence_run_len)
                if ch == "`":
                    self._tick_run += 1
                return
            # Left the leading indent / fence-character run on this line.
            self._at_line_start = False
            if self._tick_run:
                self._finish_tick_run()
            if ch == "`":
                # Could only happen after a `~` run (not a backtick run); start an inline tick run.
                self._tick_run = 1
            return

        # Mid-line outside a fenced code block.
        if ch == "`":
            # CommonMark: a backtick fence's info string cannot contain backticks; seeing one
            # means the leading backticks were inline code (e.g. ```<tool_call>```).
            if self._pending_fence is not None and self._pending_fence[0] == "`":
                self._pending_fence = None
            self._tick_run += 1
        else:
            if self._tick_run:
                self._finish_tick_run()

    def _reset_line_state(self) -> None:
        self._at_line_start = True
        self._line_indent = 0
        self._fence_run_char = ""
        self._fence_run_len = 0
        self._pending_fence = None
        self._close_fence_indent = 0
        self._close_fence_run = 0
        self._close_fence_valid = True


def strip_leaked_tool_calls(text: str) -> str:
    """Return `text` with any leaked raw tool-call blocks removed."""
    if not text or "<" not in text:
        return text
    parts: list[str] = []
    filt = ToolCallLeakFilter(parts.append)
    filt.feed(text)
    filt.flush()
    return "".join(parts)

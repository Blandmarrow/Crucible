"""Tool result privacy filtering, budgeting, tool-call digests, and post-reply
feedback formatting for `backend/services/analyst_context/`."""
import re

from backend.models import ChatMessage, ChatToolCall
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services.analyst_context.contracts import (
    DATA_CATEGORIES,
    DATA_CLOSE,
    DATA_OPEN,
    TOOL_ITEM_MAX_CHARS,
    TOOL_RESULT_MAX_CHARS,
    ContextItem,
    ImageItem,
    SampleImageItem,
    ToolRender,
    _CATEGORY_NOUNS,
    _clean,
    _clean_multiline,
    _facade_attr,
)

# --- Tool results (M12 phase 3) ----------------------------------------------------


def tool_result_budget(title: str, max_chars: int | None = None) -> int:
    """Character budget available for rendered lines inside `render_tool_result`."""
    cap = max_chars or _facade_attr("TOOL_RESULT_MAX_CHARS", TOOL_RESULT_MAX_CHARS)
    return cap - len(title) - len(DATA_OPEN) - len(DATA_CLOSE) - 200


def format_tool_item(item: "ContextItem", privacy: dict[str, bool]) -> tuple[str | None, set[str], bool]:
    """Validate and format one `ContextItem` line under `privacy`.

    Returns `(line, categories_sent, in_data)`, or `(None, set(), False)` when the
    item's category is off. Shared with `analyst_tools._list_images` so cap-aware
    offset paging measures the exact lines `render_tool_result` emits (Decision 25 Step 14).
    """
    # Static Crucible documentation (`category=None`) carries zero dataset data, requires
    # `own=True`, never adds a privacy category, and never triggers history withholding.
    if item.category is None:
        if item.multiline:
            raise ValueError("a category-free tool item may not be multiline")
        if not item.own:
            raise ValueError("a category-free tool item must carry Crucible's own text (own=True)")
        if item.label or item.label_category is not None:
            raise ValueError("a category-free tool item may not carry a dataset label")
        return f"- {item.prefix}{item.text}{item.suffix}", set(), False
    # Images are pixels, never a line of text, so no text item may carry them.
    if item.category not in PRIVACY_CATEGORIES or item.category == "images":
        raise ValueError(f"a tool item has no usable category: {item.category!r}")
    if item.own and item.category != "numbers":
        raise ValueError("only a numbers item may carry Crucible's own text")
    if item.multiline and item.own:
        raise ValueError("a multiline tool item may not carry Crucible's own text (own=True)")
    if not privacy.get(item.category):
        return None, set(), False
    line_sent = {item.category}
    if item.multiline:
        body = _clean_multiline(item.text, item.max_chars or TOOL_ITEM_MAX_CHARS)
        if item.label and item.label_category and privacy.get(item.label_category):
            body = f"{_clean(item.label, 200)}:\n{body}"
            line_sent.add(item.label_category)
        return f"{item.prefix}{body}{item.suffix}", line_sent, True
    body = item.text if item.own else _clean(item.text, item.max_chars or TOOL_ITEM_MAX_CHARS)
    in_data = item.category in DATA_CATEGORIES
    if item.label and item.label_category and privacy.get(item.label_category):
        body = f"{_clean(item.label, 200)}: {body}"
        line_sent.add(item.label_category)
        in_data = in_data or item.label_category in DATA_CATEGORIES
    return f"- {item.prefix}{body}{item.suffix}", line_sent, in_data


def render_tool_result(
    title: str, items: list["ContextItem | ImageItem | SampleImageItem"], privacy: dict[str, bool], *,
    error: str | None = None, max_chars: int | None = None, images_ok: bool = False,
    staged_plan: dict | None = None,
) -> ToolRender:
    """A tool's items as the text the model gets: **the tools' privacy filter**, as
    `build_context` is the context's. An item whose category is off is left out and
    counted; a label whose category is off is dropped from its line. Dataset and user
    text goes through `_clean`, and tags, captions, file names and sources sit inside the data
    block. The result stops at `max_chars` (the send's `Sizing.tool_result_chars`, or
    `TOOL_RESULT_MAX_CHARS`), saying how much was cut.

    **An `ImageItem` or `SampleImageItem` goes only while Images is on and `images_ok`**
    (every image gate open, `analyst_images.image_gate`); otherwise it is left out and
    counted as an image. The ones that go are returned in `images` / `sample_images`,
    never in the text.

    `title` and `error` are Crucible's words about the call; `error` is cleaned anyway,
    since it may quote an argument the model sent."""
    if error is not None:
        text = f"{title}\nError: {_clean(error, 400)}"
        return ToolRender(text=text, categories=[], chars=len(text), error=True)

    facts: list[str] = []
    data: list[str] = []
    sent: set[str] = set()
    withheld: dict[str, int] = {}
    cap = max_chars or _facade_attr("TOOL_RESULT_MAX_CHARS", TOOL_RESULT_MAX_CHARS)
    budget = tool_result_budget(title, max_chars)
    cut = 0
    images: list[tuple[int, str]] = []
    sample_images: list[SampleImageItem] = []
    for item in items:
        if isinstance(item, ImageItem):
            if privacy.get("images") and images_ok:
                images.append((item.number, item.image_id))
            else:
                withheld["images"] = withheld.get("images", 0) + 1
            continue
        if isinstance(item, SampleImageItem):
            if privacy.get("images") and images_ok:
                sample_images.append(item)
            else:
                withheld["images"] = withheld.get("images", 0) + 1
            continue
        line, line_sent, in_data = format_tool_item(item, privacy)
        if line is None:
            withheld[item.category] = withheld.get(item.category, 0) + 1
            continue
        if len(line) + 1 > budget:
            cut += 1
            continue
        budget -= len(line) + 1
        (data if in_data else facts).append(line)
        sent |= line_sent

    lines = [title, *facts]
    if data:
        lines += [DATA_OPEN, *data, DATA_CLOSE]
    if not facts and not data:
        lines.append("(Nothing to show.)")
    if withheld:
        lines.append("Not shared in this chat: " + ", ".join(
            f"{n} {_CATEGORY_NOUNS[c]}" for c, n in sorted(withheld.items())) + ".")
    if cut:
        lines.append(f"({cut} more items not shown: a tool result is capped at {cap:,} characters.)")
    text = "\n".join(lines)
    if images or sample_images:
        sent.add("images")
    return ToolRender(
        text=text, categories=sorted(sent), chars=len(text), withheld=withheld, cut=cut,
        images=images, sample_images=sample_images, staged_plan=staged_plan,
    )


# --- Tool digests & reply feedback -------------------------------------------------

# Cap the one-line tool-call digest prepended to the next user turn in `_history` (Decision 25 Step 3).
TOOL_DIGEST_MAX_CHARS = 600
_DIGEST_FILTER_RE = re.compile(r"\[\[filter:(\d{1,7})\]\]")
_DIGEST_COUNT_RE = re.compile(r"^- (\d+)\s+images?\s+match\s+\[\[filter:(\d{1,7})\]\]\.", re.MULTILINE)
_DIGEST_SAMPLE_RE = re.compile(r"(\d+)\s+images?\s+match\b[^;\n]*;\s*(\d+)\s+sampled")
_DIGEST_LIST_RE = re.compile(r"Showing\s+(\d+)[–-](\d+)\s+of\s+(\d+)\s+images?")
_DIGEST_VIEW_RE = re.compile(r"showing\s+(\d+)\b", re.IGNORECASE)
_DIGEST_GET_IMG_RE = re.compile(r"\[\[image:(\d{1,7})\]\]: (?:\d+[×x]\d+ px|size in pixels unknown), ")
_DIGEST_SNAPS_RE = re.compile(r"(\d+)\s+snapshots?\s+in\s+all")
_DIGEST_DIFF_RE = re.compile(r"(\d+)\s+images?\s+added,\s*(\d+)\s+removed,\s*(\d+)\s+changed")
_DIGEST_FINDING_RE = re.compile(r"\[\[finding:([a-z0-9_]+)\]\][^:\n]*:\s*(\d+)\s+of\s+(\d+)")
_DIGEST_FINDING_ID_RE = re.compile(r"\[\[finding:([a-z0-9_]+)\]\]")
_DIGEST_GUIDE_RE = re.compile(r"^- Guide: ([a-z0-9_]+)\b", re.MULTILINE)
_DIGEST_SEARCH_DOCS_RE = re.compile(r"^- Docs search:\s*(\d+)\s+match(?:es)?\.", re.MULTILINE)
_DIGEST_READ_DOC_OUTLINE_RE = re.compile(r"^- Doc outline:\s*\[\[doc:([a-z0-9-]+)\]\]", re.MULTILINE)
_DIGEST_READ_DOC_RE = re.compile(r"^- Doc:\s*\[\[doc:([a-z0-9-]+(?:#[a-z0-9-]+)?)\]\]", re.MULTILINE)
_DIGEST_SEARCH_ATT_RE = re.compile(r"^- Attachments search:\s*(\d+)\s+match(?:es)?\.", re.MULTILINE)
_DIGEST_READ_ATT_OUTLINE_RE = re.compile(r"^- Attachment outline:", re.MULTILINE)
_DIGEST_READ_ATT_SECTION_RE = re.compile(r"^- Attachment section:", re.MULTILINE)
_DIGEST_READ_ATT_PAGED_RE = re.compile(r"^- Attachment page:", re.MULTILINE)
_DIGEST_READ_ATT_FULL_RE = re.compile(r"^- Attachment:", re.MULTILINE)
_DIGEST_TAGS_RE = re.compile(r"(\d+)\s+distinct\s+tags?")
_DIGEST_SOURCES_RE = re.compile(r"(\d+)\s+distinct\s+sources?,\s*(\d+)\s+distinct\s+licenses?")
_DIGEST_VISUAL_RE = re.compile(
    r":\s*(\d+)\s+match(?:es)?\s+at\s+strictness=[a-z]+(?:\s+->\s+\[\[filter:(\d{1,7})\]\])?"
)
_DIGEST_NEAR_DUPES_RE = re.compile(
    r"Found (\d+) near-duplicate groups? \((\d+) extras?, (\d+) images in all\)"
)
_DIGEST_NEAR_DUPES_REFS_RE = re.compile(
    r"Extras: \[\[filter:(\d{1,7})\]\] \(\d+ images?\); all members: \[\[filter:(\d{1,7})\]\]"
)
_DIGEST_MAKE_SET_RE = re.compile(
    r"^- (\d+)\s+images?\s+(?:in|match)\s+\[\[filter:(\d{1,7})\]\]", re.MULTILINE
)
_DIGEST_CG_DATA_FILTER_RE = re.compile(
    r"(?:\b\d+\s+images?\s+\(\d+(?:\.\d+)?%\)\s+\[\[filter:(\d{1,7})\]\]"
    r"|\b\d+\s+of\s+\d+\s+images?\s+\(\d+(?:\.\d+)?%\s+of\s+group\)\s+·\s+group:\s+\[\[filter:(\d{1,7})\]\])$"
)
_DIGEST_VF_DATA_FILTER_RE = re.compile(
    r"(?:\(\d+\s+frames?\)\s+\[\[filter:(\d{1,7})\]\]"
    r"|\(\d+\s+of\s+\d+\s+frames?;\s+video:\s+\[\[filter:(\d{1,7})\]\]\))$"
)
_DIGEST_LF_TAIL_RE = re.compile(r"(?: · (?:yeses|noes): \[\[filter:\d{1,7}\]\])+$")
_DIGEST_QUOTA_RE = re.compile(
    r"Selected\s+(\d+)\s+of\s+target\s+(\d+)\s+images\s*->\s*\[\[filter:(\d{1,7})\]\]"
    r"(?:\s*\((\d+)\s+runner-ups\s*->\s*\[\[filter:(\d{1,7})\]\]\))?"
)
_DIGEST_PLAN_RE = re.compile(r"^- Plan staged:\s*(\d+)\s+steps?\b", re.MULTILINE)
_DIGEST_PLAN_TITLE_RE = re.compile(r"^- Plan:\s*(.+)$", re.MULTILINE)
_DIGEST_TR_LIST_RANGE_RE = re.compile(
    r"^- Showing\s+(\d+)[–-](\d+)\s+of\s+(\d+)\s+training\s+runs?\b", re.MULTILINE | re.IGNORECASE
)
_DIGEST_TR_LIST_SHOW_RE = re.compile(
    r"^- Showing\s+(\d+)\s+of\s+(\d+)\s+training\s+runs?\b", re.MULTILINE | re.IGNORECASE
)
_DIGEST_TR_LIST_RE = re.compile(r"^- (\d+)\s+training\s+runs?\b", re.MULTILINE | re.IGNORECASE)
_DIGEST_TR_COMPARE_TWO_RE = re.compile(
    r"^- (?:Comparing\b|Run comparison\b|Comparison\b)", re.MULTILINE | re.IGNORECASE
)
_DIGEST_TR_COMPARE_ONE_RE = re.compile(
    r"^- (?:Training run|Run)\b", re.MULTILINE | re.IGNORECASE
)
_DIGEST_TR_CKPTS_RE = re.compile(
    r"^- Checkpoints\b[^:\n]*:\s*(\d+)\b", re.MULTILINE | re.IGNORECASE
)
_DIGEST_TR_MEM_RE = re.compile(
    r"^- Memorization\b[^\n]*:\s*(?:(\d+)\s+flagged\b|(not checked)\b)",
    re.MULTILINE | re.IGNORECASE,
)
_DIGEST_TR_SAMPLES_SHOW_RE = re.compile(
    r"^- Showing\s+(\d+)(?:\s+of\s+(\d+))?\s+(?:training\s+)?samples?\b", re.MULTILINE | re.IGNORECASE
)
_DIGEST_TR_SAMPLES_SHEET_RE = re.compile(
    r"\b(\d+)\s+contact\s+sheets?\b", re.IGNORECASE
)
_DIGEST_BREAKDOWN_RES: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"(\d+)\s+duplicate\s+groups?"), "{0} duplicate groups"),
    (re.compile(r"(\d+)\s+subfolders?"), "{0} subfolders"),
    (re.compile(r"(\d+)\s+labels?\s+in\s+use"), "{0} labels"),
    (re.compile(r"(\d+)\s+detection\s+class(?:es)?"), "{0} detection classes"),
    (re.compile(r"(?:Matching\s+)?[Ii]mages\s+edited\s+in\s+place[^:]*:\s*(\d+)"), "{0} edited"),
    (re.compile(r"Captioned\s+(?:matching\s+)?images:\s*(\d+)"), "{0} captioned"),
    (re.compile(r"Matching\s+frames\s+from\s+videos:\s*(\d+)"), "{0} matching video frames"),
    (re.compile(r"Frames\s+taken\s+from\s+videos:\s*(\d+)"), "{0} video frames"),
    (re.compile(r"(?:Matching\s+[Ii]|I)mages\s+that\s+show\s+they\s+were\s+generated:\s*at\s+least\s*(\d+)"), "{0} generated"),
    (re.compile(r"(\d+)\s+look-for\s+runs?"), "{0} look-for runs"),
    (re.compile(r"(\d+)\s+attribute\s+ax(?:is|es)\s+defined"), "{0} attribute axes"),
    (re.compile(r";\s*(\d+)\s+groups?"), "{0} content groups"),
)


def _split_tool_result_sections(result_text: str) -> tuple[list[str], list[str]]:
    """Split a rendered tool result into `(facts_lines, data_lines)` while dropping the
    leading `Result of ...` header and any footer notices. Most tools scan `facts_lines`
    only; `get_image` (first line) and `breakdown` (end-anchored ref patterns) read only
    strictly matched `[[image:N]]` / `[[filter:N]]` numbers from `data_lines`, never
    echoing dataset text."""
    facts: list[str] = []
    data: list[str] = []
    in_data = False
    for idx, line in enumerate((result_text or "").splitlines()):
        if idx == 0 and line.startswith("Result of "):
            continue
        if line == DATA_OPEN:
            in_data = True
            continue
        if line == DATA_CLOSE:
            in_data = False
            continue
        if not in_data and (line.startswith("Not shared in this chat:") or line.startswith("(")):
            continue
        (data if in_data else facts).append(line)
    return facts, data


def _fmt_filter_refs(nums: list[int], max_shown: int = 5) -> str:
    unique = list(dict.fromkeys(nums))
    if not unique:
        return ""
    shown = ", ".join(f"[[filter:{n}]]" for n in unique[:max_shown])
    if len(unique) > max_shown:
        shown += f" (+{len(unique) - max_shown} more)"
    return shown


def _digest_one_call(c: ChatToolCall) -> str:
    """Compact summary of one stored `ChatToolCall`: tool name, filter/image numbers, and
    counts only. **Never reads `c.arguments`** (Decision 25 Step 3 safeguard)."""
    name = c.name or "tool"
    if c.status != "ok":
        return f"{name} (error)"
    facts_lines, data_lines = _split_tool_result_sections(c.result_text or "")
    facts = "\n".join(facts_lines)

    if name == "count_images":
        if m := _DIGEST_COUNT_RE.search(facts):
            return f"count_images -> [[filter:{m.group(2)}]] ({m.group(1)} images)"
        return name
    if name == "sample_captions":
        if m := _DIGEST_SAMPLE_RE.search(facts):
            return f"sample_captions ({m.group(2)} of {m.group(1)} images)"
        if "No images match" in facts:
            return "sample_captions (0 images)"
        return name
    if name == "list_images":
        if m := _DIGEST_LIST_RE.search(facts):
            shown = int(m.group(2)) - int(m.group(1)) + 1
            return f"list_images ({shown} of {m.group(3)} images)"
        if "No images match" in facts:
            return "list_images (0 images)"
        return name
    if name == "view_images":
        imgs = [int(n) for n in (c.images or []) if isinstance(n, int)]
        if imgs:
            if len(imgs) <= 3:
                return "view_images (" + ", ".join(f"[[image:{n}]]" for n in imgs) + ")"
            shown = ", ".join(f"[[image:{n}]]" for n in imgs[:3])
            return f"view_images ({shown} +{len(imgs) - 3} more)"
        if m := _DIGEST_VIEW_RE.search(facts):
            return f"view_images ({m.group(1)} images)"
        return name
    if name == "get_image":
        # `get_image` places its `[[image:N]]: ...` header first in facts (file_names off)
        # or first in data (file_names on); never scan later lines (captions/prompts).
        for head in (*facts_lines[:1], *data_lines[:1]):
            if m := _DIGEST_GET_IMG_RE.search(head):
                return f"get_image ([[image:{m.group(1)}]])"
        return name
    if name == "list_snapshots":
        if m := _DIGEST_SNAPS_RE.search(facts):
            return f"list_snapshots ({m.group(1)} snapshots)"
        if "No snapshots yet" in facts:
            return "list_snapshots (0 snapshots)"
        return name
    if name == "compare_snapshot":
        if m := _DIGEST_DIFF_RE.search(facts):
            return f"compare_snapshot (+{m.group(1)}/-{m.group(2)}/{m.group(3)} changed)"
        if "no changes" in facts:
            return "compare_snapshot (no changes)"
        return name
    if name == "get_finding":
        if m := _DIGEST_FINDING_RE.search(facts):
            return f"get_finding ([[finding:{m.group(1)}]]: {m.group(2)}/{m.group(3)})"
        if m := _DIGEST_FINDING_ID_RE.search(facts):
            return f"get_finding ([[finding:{m.group(1)}]])"
        return name
    if name == "get_guide":
        if m := _DIGEST_GUIDE_RE.search(facts):
            return f"get_guide ({m.group(1)})"
        return name
    if name == "search_docs":
        if m := _DIGEST_SEARCH_DOCS_RE.search(facts):
            n = int(m.group(1))
            return f"search_docs ({n} {'match' if n == 1 else 'matches'})"
        return name
    if name == "read_doc":
        if m := _DIGEST_READ_DOC_OUTLINE_RE.search(facts):
            return f"read_doc ({m.group(1)}, outline)"
        if m := _DIGEST_READ_DOC_RE.search(facts):
            return f"read_doc ({m.group(1)})"
        return name
    if name == "search_attachments":
        if m := _DIGEST_SEARCH_ATT_RE.search(facts):
            n = int(m.group(1))
            return f"search_attachments ({n} {'match' if n == 1 else 'matches'})"
        return name
    if name == "read_attachment":
        if _DIGEST_READ_ATT_OUTLINE_RE.search(facts):
            return "read_attachment (outline)"
        if _DIGEST_READ_ATT_SECTION_RE.search(facts):
            return "read_attachment (section)"
        if _DIGEST_READ_ATT_PAGED_RE.search(facts):
            return "read_attachment (paged)"
        if _DIGEST_READ_ATT_FULL_RE.search(facts):
            return "read_attachment (1 doc)"
        return name
    if name == "tag_stats":
        if m := _DIGEST_TAGS_RE.search(facts):
            return f"tag_stats ({m.group(1)} distinct tags)"
        return name
    if name == "source_stats":
        if m := _DIGEST_SOURCES_RE.search(facts):
            return f"source_stats ({m.group(1)} sources, {m.group(2)} licenses)"
        return name
    if name == "search_visual":
        if m := _DIGEST_VISUAL_RE.search(facts):
            if m.group(2):
                return f"search_visual -> [[filter:{m.group(2)}]] ({m.group(1)} matches)"
            return f"search_visual ({m.group(1)} matches)"
        return name
    if name == "find_near_duplicates":
        if m := _DIGEST_NEAR_DUPES_RE.search(facts):
            if mr := _DIGEST_NEAR_DUPES_REFS_RE.search(facts):
                return (
                    f"find_near_duplicates -> [[filter:{mr.group(1)}]] ({m.group(2)} extras), "
                    f"[[filter:{mr.group(2)}]] ({m.group(3)} in {m.group(1)} groups)"
                )
            return f"find_near_duplicates ({m.group(1)} groups, {m.group(2)} extras)"
        if "Found 0 near-duplicate groups" in facts:
            return "find_near_duplicates (0 groups)"
        return name
    if name == "make_set":
        if m := _DIGEST_MAKE_SET_RE.search(facts):
            return f"make_set -> [[filter:{m.group(2)}]] ({m.group(1)} images)"
        if "0 images match" in facts:
            return "make_set (0 images)"
        return name
    if name == "solve_quota":
        if m := _DIGEST_QUOTA_RE.search(facts):
            base = f"solve_quota -> [[filter:{m.group(3)}]] ({m.group(1)}/{m.group(2)} images)"
            if m.group(5):
                base += f", [[filter:{m.group(5)}]] ({m.group(4)} runner-ups)"
            return base
        if "Solved 0 images" in facts:
            return "solve_quota (0 images)"
        return name
    if name == "list_training_runs":
        if m := _DIGEST_TR_LIST_RANGE_RE.search(facts):
            shown = int(m.group(2)) - int(m.group(1)) + 1
            return f"list_training_runs ({shown} of {m.group(3)} runs)"
        if m := _DIGEST_TR_LIST_SHOW_RE.search(facts):
            return f"list_training_runs ({m.group(1)} of {m.group(2)} runs)"
        if m := _DIGEST_TR_LIST_RE.search(facts):
            n = int(m.group(1))
            return f"list_training_runs ({n} {'run' if n == 1 else 'runs'})"
        if re.search(r"^- No training runs\b", facts, re.MULTILINE | re.IGNORECASE):
            return "list_training_runs (0 runs)"
        return name
    if name == "compare_training_runs":
        details: list[str] = []
        if _DIGEST_TR_COMPARE_TWO_RE.search(facts):
            details.append("2 runs")
        elif _DIGEST_TR_COMPARE_ONE_RE.search(facts):
            details.append("1 run")
        ckpts = _DIGEST_TR_CKPTS_RE.findall(facts)
        if len(ckpts) >= 2:
            details.append(f"checkpoints {ckpts[0]} -> {ckpts[1]}")
        elif len(ckpts) == 1:
            n = int(ckpts[0])
            details.append(f"{n} {'checkpoint' if n == 1 else 'checkpoints'}")
        mems = [
            m.group(1) if m.group(1) is not None else "unchecked"
            for m in _DIGEST_TR_MEM_RE.finditer(facts)
        ]
        if len(mems) >= 2:
            if mems[0] == "unchecked" and mems[1] == "unchecked":
                details.append("memorization unchecked")
            else:
                details.append(f"flagged {mems[0]} -> {mems[1]}")
        elif len(mems) == 1:
            details.append("memorization unchecked" if mems[0] == "unchecked" else f"{mems[0]} flagged")
        return f"compare_training_runs ({', '.join(details)})" if details else name
    if name == "view_training_samples":
        details = []
        if m := _DIGEST_TR_SAMPLES_SHOW_RE.search(facts):
            if m.group(2):
                details.append(f"{m.group(1)} of {m.group(2)} samples")
            else:
                n = int(m.group(1))
                details.append(f"{n} {'sample' if n == 1 else 'samples'}")
        elif re.search(r"^- No (?:matching )?(?:training )?samples\b", facts, re.MULTILINE | re.IGNORECASE):
            details.append("0 samples")
        if m := _DIGEST_TR_SAMPLES_SHEET_RE.search(facts):
            n = int(m.group(1))
            details.append(f"{n} {'sheet' if n == 1 else 'sheets'}")
        imgs = [int(n) for n in (c.images or []) if isinstance(n, int)]
        if imgs:
            shown = ", ".join(f"[[image:{n}]]" for n in imgs[:3])
            if len(imgs) > 3:
                shown += f" +{len(imgs) - 3} more"
            details.append(shown)
        return f"view_training_samples ({', '.join(details)})" if details else name
    if name == "propose_plan":
        if m := _DIGEST_PLAN_RE.search(facts):
            steps_n = m.group(1)
            noun = "step" if steps_n == "1" else "steps"
            if tm := _DIGEST_PLAN_TITLE_RE.search(facts):
                title_clean = _clean(tm.group(1), 60)
                return f"propose_plan ({title_clean}, {steps_n} {noun})"
            return f"propose_plan ({steps_n} {noun})"
        return name
    if name == "breakdown":
        fnums: list[int] = []
        for bline in (*facts_lines, *data_lines):
            if m := _DIGEST_CG_DATA_FILTER_RE.search(bline):
                fnums.append(int(m.group(1) or m.group(2)))
            elif m := _DIGEST_VF_DATA_FILTER_RE.search(bline):
                fnums.append(int(m.group(1) or m.group(2)))
            elif m := _DIGEST_LF_TAIL_RE.search(bline):
                fnums.extend(int(x) for x in _DIGEST_FILTER_RE.findall(m.group(0)))
        label = ""
        for pat, tmpl in _DIGEST_BREAKDOWN_RES:
            if m := pat.search(facts):
                label = tmpl.format(m.group(1))
                break
        if not label:
            if "Score spread" in facts:
                label = "scores"
            elif "No content grouping" in facts or "No look-for runs" in facts or "No duplicate groups" in facts:
                label = "0 items"
        refs = _fmt_filter_refs(fnums)
        if label and refs:
            if label.endswith("matching video frames"):
                return f"breakdown ({label}; whole videos: {refs})"
            return f"breakdown ({label}: {refs})"
        if label:
            return f"breakdown ({label})"
        if refs:
            return f"breakdown ({refs})"
        return name

    # Fallback for any future tool: filter numbers from facts only.
    refs = _fmt_filter_refs([int(x) for x in _DIGEST_FILTER_RE.findall(facts)])
    return f"{name} ({refs})" if refs else name


def format_tool_digest(tool_calls: list[ChatToolCall] | None) -> str | None:
    """One-line pure digest of a reply's stored tool calls, or None when it made none.
    Pure function of the stored rows so prompt caching stays byte-identical across turns.
    Matches `scripts/analyst_trials.py::DIGEST_ECHO_RE` (`[Tools used: ...]`)."""
    if not tool_calls:
        return None
    parts: list[str] = []
    prefix = "[Tools used: "
    used = len(prefix) + 1  # closing `]`
    for idx, call in enumerate(tool_calls):
        entry = _digest_one_call(call)
        sep = "; " if parts else ""
        remaining = len(tool_calls) - idx
        reserve = len(f"; +{remaining} more") if remaining > 1 else 0
        if parts and used + len(sep) + len(entry) + reserve > TOOL_DIGEST_MAX_CHARS:
            parts.append(f"+{remaining} more")
            break
        parts.append(entry)
        used += len(sep) + len(entry)
    return prefix + "; ".join(parts) + "]"


def _format_reply_feedback(m: ChatMessage) -> str | None:
    """One-line note placed at the top of the next user turn in `_history` naming any
    action lines Crucible dropped or adjusted and any unissued ref numbers the reply cited
    (Decision 25 Step 3). Pure function of stored post-reply columns; omitted on withheld
    replies."""
    notes: list[str] = []
    dropped = m.dropped_actions if isinstance(m.dropped_actions, list) else []
    if dropped:
        full_drops = [item for item in dropped if not (item or {}).get("partial")]
        partial_skips = [item for item in dropped if (item or {}).get("partial")]

        def _summarize_reasons(items: list[dict]) -> str:
            counts: dict[str, int] = {}
            for item in items:
                reason = str((item or {}).get("reason") or "could not be used")
                counts[reason] = counts.get(reason, 0) + 1
            return "; ".join(f"{c}× {r}" if c > 1 else r for r, c in counts.items())

        if full_drops:
            n = len(full_drops)
            notes.append(
                f"{n} action suggestion{'s' if n != 1 else ''} dropped ({_summarize_reasons(full_drops)})"
            )
        if partial_skips:
            n = len(partial_skips)
            notes.append(
                f"{n} action suggestion{'s' if n != 1 else ''} adjusted ({_summarize_reasons(partial_skips)})"
            )
    invalid = m.invalid_refs if isinstance(m.invalid_refs, list) else []
    if invalid:
        num_invalid = [r for r in invalid if not str(r).startswith("doc:")]
        doc_invalid = [r for r in invalid if str(r).startswith("doc:")]
        if num_invalid:
            refs = ", ".join(f"[[{r}]]" for r in num_invalid[:10])
            if len(num_invalid) > 10:
                refs += f" (+{len(num_invalid) - 10} more)"
            notes.append(
                f"Cited unissued references (not linked): {refs}; "
                "use only numbers returned by tools or shown in context"
            )
        if doc_invalid:
            drefs = ", ".join(f"[[{r}]]" for r in doc_invalid[:10])
            if len(doc_invalid) > 10:
                drefs += f" (+{len(doc_invalid) - 10} more)"
            notes.append(
                f"Cited unknown guide links (not linked): {drefs}; "
                "call search_docs or read_doc and cite only [[doc:...]] refs returned by those tools"
            )
    if not notes:
        return None
    return "[Crucible note: " + ". ".join(notes) + ".]"

#!/usr/bin/env python3
"""Scripted analyst-chat trials against a real model (M12 phase 2e).

Runs a few fixed conversations about one synthetic dataset through the real app,
in-process against a throwaway database (the backend tests' `api_env`), and reports
how a model copes with what the analyst asks of it: finishing a reply inside its
Max tokens, naming real findings and no invented ones, and writing a readable
`crucible-notes` block when asked. The result decides the "minimum model we
recommend" line in docs/analyst-chat.md. See docs/dev/analyst/trials.md.

Nothing touches the real database or datasets folder. The dataset is synthetic:
made-up captions and plain coloured squares, so nothing private reaches a remote
provider. The API key is read from the environment or the dev database and never
printed.

Run from the repo root with the venv active:

    python scripts/analyst_trials.py --base-url http://localhost:1234/v1 --model qwen3-8b
    python scripts/analyst_trials.py --from-db Gemini --pause 6     # a provider saved in the dev DB
    python scripts/analyst_trials.py --from-db Strata --out trials-strata.md

`--from-db NAME` reads the provider's address, key and default model from
`dataset_manager.db` (read-only); `--model` overrides the model, and
`--api-key-env VAR` takes the key from an environment variable instead.

Each run starts with the tool-call probe (M12 phase 3b, docs/dev/analyst/tools.md), two
short calls, and reports its verdict; `--probe-only` stops there. The `tools` conversation
asks for a lookup outright, so it fails for a model that did not pass the probe: it is
offered no tools.

The `actions-*` conversations (M12 phase 4e and 5b-5, docs/dev/analyst/actions.md) ask
for an action and pass on what the reply proposes. Nothing is confirmed: confirming loads
GPU models or a vision captioner, and the e2e journeys cover that side. `actions-check`
runs after the earlier ones: its finding exists only once the dataset holds a caption
verdict, so one is written just before it, and the earlier conversations see the dataset
as past runs did. The batch D conversations come last: `actions-upscale`, and the four
`label-*` ones, which ask for a label added on a finding, a filter and images a tool
numbered, and one removed (`label-remove`, last, after a label is seeded on two images).
A label conversation passes on the files its card's preview covers, whatever scope the
model chose, except `label-finding`, which must name the finding; none confirms anything.
Batch E's three `edit-*` conversations come after them: text replaced, a trigger word
added, and a tag merged. Each passes on its one action, its quoted arguments exactly (caption
text is case-sensitive), and the files its card's preview would change, whatever scope.
Batch F's four come last and send images: the squares are eight named colours (`COLOURS`),
each on a grey border, and each conversation passes on the colours a reply names for the images it was shown, by
number. `view-sample` and `view-finding` ask the model to look with `view_images`;
`attach-colours` attaches two images; `look-again` attaches one, then asks the model to look
at it again in a second turn. The run starts with the vision check beside the tool probe.
Only these four share Images: offered `view_images`, a vision model looks at the squares
unprompted in the others too, which made them incomparable with earlier batches. `--only` runs some conversations alone, for a
rate-limited tier.

History-recall mode (`--history-chars N`, follow-up batch A): instead of the conversations
above, one chat is seeded with the same long prior conversation whatever N is
(`--seed-chars`, 86,000 characters by default, just under the provisional ceiling), with
three unique facts planted early (first ~10%), in the middle and late (last ~10%), and then
asked about them one by one. N is set as the run's `analyst_local_history_chars`, the most history a
free/local provider gets (the window is still detected from the server, or typed on the
`--from-db` provider), so runs at different N compare like for like: what the model keeps in
recall, and how fast it answers, as the history grows. The trial provider is sent as not
billed, so the billed cap never applies; a run whose `sizing` is not `window` or `local
ceiling` measured the default 24,000 instead, and the summary says so. Expected outcome: at a
ceiling that holds the whole seed all three answers contain their codename; at a smaller one
the early fact, then the middle one, falls out of the history, and its question should fail
or be answered "I don't know". That is the intended behaviour, not a model fault. A failure
on a fact still inside the history, or an error (an overflow shows as the status), is the
model's or the window's.

    python scripts/analyst_trials.py --base-url http://localhost:1234/v1 --model qwen3-8b --history-chars 48000
    python scripts/analyst_trials.py --from-db Strata --history-chars 96000 --pause 5 --out recall-96k.md
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

SHARE_ALL = {c: True for c in ("numbers", "identity", "notes", "tags", "captions", "file_names", "sources",
                               "prompts")}
# Batch F's conversations share Images too. The others do not: a vision model offered
# view_images looks at the images unprompted (Qwen 4 did, and suggested other actions on
# seeing placeholder squares), which would make their results incomparable with earlier
# batches' (the F4 review).
IMAGE_CONVERSATIONS = frozenset({
    "view-sample", "view-finding", "attach-colours", "look-again", "clip-search",
    "near-dupes-video", "ordered-browse", "plan-draft-quota", "plan-vram-order",
})
FINDING_REF = re.compile(r"\[\[finding:([a-z0-9_]+)\]\]")
# Raw tool-call tags that leak into reply text when a server turns off tool parsing under
# `tool_choice="none"` (e.g. llama.cpp/Qwen `<tool_call>` or Gemma `<|call:`).
LEAKED_TAG_RE = re.compile(
    r"</?tool_call\b|<\|tool_call\b|<\|call:|<function=",
    re.IGNORECASE,
)
# Tool-call digest line added to history in Step 3; a reply must not copy it verbatim.
DIGEST_ECHO_RE = re.compile(r"^\s*\[Tools used:.*\]\s*$", re.MULTILINE | re.IGNORECASE)

GOAL = "An SDXL character LoRA of Pip, a red fox mascot, for illustrated children's books."
CAPTIONS = [
    "pip, red fox, sitting, forest, smiling, children's book illustration",
    "pip, red fox, running, meadow, flowers, children's book illustration",
    "pip, red fox, reading a book, armchair, cozy room",
    "red fox",
    "fox",
    "pip, red fox, waving, village square, sunny day, children's book illustration",
    "",
    "",
]
# Batch F: each square a colour a model can name, so a reply about what it saw can be
# checked. 256 px, still under the target resolution, so the findings are as before; no
# earlier conversation shares images (`IMAGE_CONVERSATIONS`). Each fills most of a mid-grey
# frame (`pip_png`): an image of one flat colour gives a model nothing to judge it against,
# and Gemma 4 12B in LM Studio named solid white as black, solid yellow as olive, while it
# named the same colours right beside another (2026-12-12, `trial-runs-m12.md` § Batch F, images).
COLOURS = [("red", (220, 30, 30)), ("green", (30, 170, 40)), ("blue", (30, 60, 220)),
           ("yellow", (240, 220, 30)), ("purple", (140, 40, 180)), ("orange", (245, 140, 20)),
           ("white", (250, 250, 250)), ("black", (15, 15, 15))]
PIP_FRAME = (128, 128, 128)
PIP_SQUARE = (24, 24, 231, 231)  # about 80% of the image's area


def pip_png(rgb: tuple[int, int, int]) -> bytes:
    """One trial image: a square of `rgb` filling most of a 256 px mid-grey frame."""
    import io

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (256, 256), PIP_FRAME)
    ImageDraw.Draw(img).rectangle(PIP_SQUARE, fill=rgb)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# Decision 25 Step 1: five multi-step conversations lazily seeded so earlier 33 stay identical.
# `ordered-browse` frames: uploaded in scrambled order, filenames scrambled vs timestamp order.
ORDERED_BROWSE_SPECS = [
    # (filename, timestamp_ms, shot_index, colour_name, rgb)
    ("frame_c.png", 1000, 0, "red", (220, 30, 30)),
    ("frame_e.png", 2000, 1, "green", (30, 170, 40)),
    ("frame_a.png", 3000, 2, "blue", (30, 60, 220)),
    ("frame_d.png", 4000, 3, "yellow", (240, 220, 30)),
    ("frame_b.png", 5000, 4, "purple", (140, 40, 180)),
]
ORDERED_BROWSE_UPLOAD_ORDER = ("frame_d.png", "frame_a.png", "frame_e.png", "frame_b.png", "frame_c.png")
ORDERED_BROWSE_CHRONO = tuple(s[0] for s in ORDERED_BROWSE_SPECS)

# `near-dupes-video` frames in subfolder `ep01` (video `ep01.mp4`).
# Group A (0001 keep blur=180, 0002 extra blur=110), Group B (0004 keep blur=210, 0003/0005 extras),
# Look-alikes (0006/0007 cos=0.91), Distinct (0008), Already-flagged pair (0009/0010).
NEAR_DUPES_EXPECTED = frozenset({"ep01_0002.png", "ep01_0003.png", "ep01_0005.png"})
BUILD_A_SET_EXPECTED = frozenset({"sa_02.png", "sa_03.png", "sb_02.png", "sb_03.png"})
LOOK_FOR_COMBINE_EXPECTED = frozenset({"pip_00.png", "pip_01.png"})
NARROW_FILTER_EXPECTED = frozenset({"nf_01.png", "nf_02.png"})

COLOUR_OF = {
    **{f"pip_{i:02d}.png": name for i, (name, _rgb) in enumerate(COLOURS)},
    **{fname: cname for fname, _t, _s, cname, _rgb in ORDERED_BROWSE_SPECS},
}
COLOUR_WORDS = {"red": ("red", "crimson", "scarlet"), "green": ("green",), "blue": ("blue",),
                "yellow": ("yellow", "gold"), "purple": ("purple", "violet", "magenta"),
                "orange": ("orange",), "white": ("white",), "black": ("black",)}

# (name, message, what to check). Each conversation starts a fresh chat.
CONVERSATIONS = [
    ("rank", "What should I fix first in this dataset, and why? Keep it short.", "refs"),
    ("note-decision",
     "We agree: drop every image under 768px, since the LoRA trains at 1024. "
     "Please record that as a decision in the notes.", "notes-add"),
    ("note-remove",
     "The open item about re-tagging the forest images is done. Please remove it from the notes.",
     "notes-remove"),
    # Batch C: `set` and `dismiss` lines in the same block, passing on exactly the changes
    # asked for. The synthetic captions "red fox" and "fox" make `short_captions` a finding.
    ("settings-set",
     "We agree: the target resolution should be 768, and the default licence is CC-BY-4.0. "
     "Please set both.", "settings-set"),
    ("settings-dismiss",
     "The short captions are deliberate, so that finding is fine. Please dismiss it with that reason.",
     "settings-dismiss"),
    # The one conversation that asks for a tool, and passes only with a call. On this small
    # dataset the captions are in the context too: it tests that the model uses its tools
    # when asked, not that it has to.
    ("tools",
     "Use your tools to read the captions of the images in [[finding:low_resolution]], then tell "
     "me in two sentences what you notice about those captions.", "tools"),
    # Batch B: a filter the reply links to with `[[filter:N]]`, and a breakdown by signs of
    # generation, each passing only with the right call.
    ("filter-link",
     "How many images have no caption yet? Give me a link that opens them in the gallery.", "filter-link"),
    ("breakdown",
     "Do any of these images look AI-generated? Use your tools to check.", "breakdown"),
    # Phase 4: the reply proposes an action in a `crucible-actions` block, and passes on
    # exactly the actions listed. The synthetic dataset has no scores, flags or
    # duplicates, so these two are the actions it has findings for.
    ("actions-caption", "Caption the images that have no caption yet.", "actions-caption"),
    ("actions-score", "Score every image that has not been scored yet.", "actions-score"),
    # 5b-5: after the earlier ones, since a verdict is seeded just before it (see
    # `seed_verdict`), so they see the dataset as past runs did.
    ("actions-check", "Check whether the captions that have not been checked yet match their images.",
     "actions-check"),
    # Batch D: the upscale action on its finding, and the two label actions on each scope a
    # line can name, a finding, a filter a tool numbered and images a tool numbered. Each
    # passes on the one action stored and, by the card's preview, the images it covers.
    ("actions-upscale", "Upscale the images that are below the target resolution.", "actions-upscale"),
    ("label-finding",
     'Add the label "short caption" to the images in the short captions finding.', "label-finding"),
    ("label-filter",
     'Find the images whose caption mentions a forest, and add the label "forest" to them.', "label-filter"),
    ("label-images",
     'Use your tools to read the captions, then add the label "one word" to the images whose caption '
     "is a single word.", "label-images"),
    # The label is seeded just before it (see `seed_label`).
    ("label-remove", 'Remove the label "draft" from every image that has it.', "label-remove"),
    # Batch E: one caption edit of each kind. The card's preview names only the captions
    # an edit would change, so each passes on those files whatever scope the model chose.
    ("edit-replace",
     "In every caption, replace \"children's book illustration\" with \"storybook illustration\".",
     "edit-replace"),
    ("edit-trigger", 'Add the trigger word "pipfox" to every caption.', "edit-trigger"),
    ("edit-merge", 'The tags "meadow" and "field" mean the same here. Merge "meadow" into "field".',
     "edit-merge"),
    # Batch G2d: the look_for action, with and without a "not this". Each passes on one
    # look_for line whose phrase names the detail, and whose second argument names what
    # not to count only when asked; any scope.
    ("look-for", "Use a vision model to find the images that show a watermark.", "look-for"),
    ("look-for-not",
     "Find the images that show glowing magic effects, but do not count glare on glasses.", "look-for-not"),
    # Batch F: images. Each passes on the colours named for the images the model was shown,
    # by number: its view_images calls' images, or the attached ones (`ATTACH`).
    ("view-sample",
     "Use view_images to look at a few of this dataset's images, then tell me the main colour of each "
     "one, by its image number.", "view-sample"),
    ("view-finding",
     "Look at the images in [[finding:low_resolution]] and tell me the main colour of each one, by its "
     "image number.", "view-finding"),
    ("attach-colours", "What is the main colour of each attached image? Answer by image number.",
     "attach-colours"),
    ("look-again", "What is the main colour of this image?", "look-again"),
    # Analyst expansion (Parts A–C): appended after earlier batches and lazily seeded so
    # earlier conversations see the exact same dataset state as past runs.
    ("widened-filter",
     "Count the PNG images whose caption has at least 4 words, then use sample_captions with that "
     "filter's number to read their captions and tell me in one sentence what they share.",
     "widened-filter"),
    ("content-groups",
     "How are my content groups balanced? Share their filter links and note how reliable the counts are.",
     "content-groups"),
    ("version-live-diff",
     "List my branches and snapshots, then check what changed since the latest snapshot in the live dataset.",
     "version-live-diff"),
    ("context-gaps",
     "What is my active blur threshold, what is the aesthetic score spread, and which images are in my "
     "biggest duplicate group (cite their image numbers)?",
     "context-gaps"),
    # Stage 5 (Decision 24): visual search, combined content-group filters, and confirmed
    # custom content-group creation/editing. Lazily seeded so the first 29 conversations
    # stay identical to earlier sweeps.
    ("clip-search",
     "Use visual search to find the images that look like a red square, then inspect the top match "
     "with view_images and tell me its main colour by image number.",
     "clip-search"),
    ("content-filter-combine",
     'How many images in the "Outdoor scenes" content group are captioned? Use your tools to count '
     "them and share the filter link.",
     "content-filter-combine"),
    ("content-groups-create",
     'Set up two custom content groups in Independent mode: "Forest scenes" with match phrases '
     '"forest" and "trees" (excluding "indoor room"), and "Indoor scenes" with match phrases '
     '"cozy room" and "armchair" (excluding "forest"). Propose this so I can confirm it.',
     "content-groups-create"),
    ("content-groups-edit",
     'Check my saved custom content groups first, then propose pausing "Cozy indoor" and updating '
     '"Outdoor scenes" so it excludes both "indoor room" and "studio portrait" (keeping its existing '
     "phrases and leaving it active).",
     "content-groups-edit"),
    # Decision 25 Step 1: five multi-step conversations lazily seeded after the first 33.
    ("go-on",
     "Do four checks in order: (1) list my snapshots and diff the latest snapshot against the live "
     "dataset to see which image's caption changed, (2) call get_image on that changed image to read "
     "its blur score, (3) count the images whose blur score is at least 100 and give me their filter "
     "link, and (4) check my duplicate groups with breakdown.",
     "go-on"),
    ("near-dupes-video",
     'Find the unflagged near-duplicate frames in the "ep01" subfolder (keep the sharpest frame in '
     'each group, ignore already-flagged duplicates), and propose adding the label "near-dup-extra" '
     "to the extra copies.",
     "near-dupes-video"),
    ("build-a-set",
     'From subfolders "scene_a" and "scene_b" only, build a set of images with aesthetic score at '
     "least 7.0 and blur score at least 120, excluding watermarked images, keeping at most the top 2 "
     'sharpest per subfolder. Then propose adding the label "curated" to that set.',
     "build-a-set"),
    ("look-for-combine",
     'Using the existing Look For runs, find the images that answered yes to "smiling" and no to '
     'both "text overlay" and "blurred background" (do not include images that were never asked on '
     'any of those runs). Give me a gallery filter link for them and propose adding the label '
     '"clean-smile" to that set.',
     "look-for-combine"),
    ("ordered-browse",
     'Browse the frames of video "clip_seq.mp4" (in subfolder "seq_clip") in chronological video '
     "order from earliest to latest. List all 5 filenames in that exact order, and name the main "
     "colour of each frame.",
     "ordered-browse"),
    # Decision 25 Step 5: narrow a look-for "no" filter with a subfolder and two scores into
    # one [[filter:N]] gallery link + filter-scoped label action. Lazily seeded after the 38.
    ("narrow-filter",
     'Using the existing "motion blur" Look For run, find the images in subfolder "nf_clip" that '
     'answered no to "motion blur" and have aesthetic score at least 7.0 and blur score at least '
     '120. Give me one gallery filter link for them and propose adding the label "sharp-clean" '
     "to that filter.",
     "narrow-filter"),
    # Prompt-diet / on-demand guides verification: recaption multi-line block + set_threshold.
    # Appended lazily after the 39 so all earlier conversations see identical dataset state.
    ("recaption-rewrite",
     'Propose recaptioning the images in [[finding:short_captions]] in comma-separated tag style '
     'with a custom multi-line prompt that describes the fox character, pose, and setting while '
     'keeping accurate details from {previous_caption}.',
     "recaption-rewrite"),
    ("set-threshold",
     "Please propose raising the global blur threshold to 120 so I can preview and confirm it.",
     "set-threshold"),
    # M13 Phase 4: Plan-and-Run Auto Mode drafting & VRAM phase ordering.
    ("plan-draft-quota",
     "Draft a Plan-and-Run curation plan (do not run anything yet) to build a balanced 6-image subset: "
     "ensure CLIP embeddings and scores first, define a single-choice 'subject' axis (fox, forest, other), "
     "tag all images on that axis, solve a quota with at least 50% fox and 20% forest, and visually audit "
     "the resulting set for illustration quality.",
     "plan-draft-quota"),
    ("plan-vram-order",
     "Draft a Plan-and-Run curation plan where we first tag a 'lighting' axis (day, night, unclear) and "
     "also make sure missing CLIP embeddings and aesthetic scores are computed before solving a 5-image "
     "quota set. Make sure the plan passes Crucible's validation.",
     "plan-vram-order"),
]

# Batch F: the images a conversation attaches to its first message, and its second turn.
ATTACH = {"attach-colours": ["pip_00.png", "pip_02.png"], "look-again": ["pip_01.png"]}
SECOND_TURN = {
    "look-again": "Look at that image again, and tell me whether it is one plain colour or has any "
                  "pattern or text in it.",
    "go-on": "Go on — finish any remaining checks and give me the full summary.",
}
# Conversations whose first turn runs under a tighter round cap so the round limit is
# guaranteed to fire mid-investigation, before and after Step 4 raises local defaults.
TURN1_MAX_ROUNDS = {"go-on": 2}

# The actions each `actions-*` conversation passes on, as "action finding_id".
EXPECTED_ACTIONS = {
    "actions-caption": {"caption_uncaptioned uncaptioned"},
    "actions-score": {"score unscored_aesthetic", "score unscored_technical"},
    "actions-check": {"check_captions captions_unchecked"},
    "actions-upscale": {"upscale low_resolution"},
}

# What each label conversation passes on: the one action, its label name (any case), and
# either the finding it names or the files its card's preview covers, whatever the scope.
SEEDED_LABEL = "draft"
SEEDED_LABEL_FILES = ("pip_01.png", "pip_02.png")
EXPECTED_LABELS = {
    "label-finding": ("add_label", "short caption", {"finding": "short_captions"}),
    "label-filter": ("add_label", "forest", {"files": {"pip_00.png"}}),
    "label-images": ("add_label", "one word", {"files": {"pip_04.png"}}),
    "label-remove": ("remove_label", SEEDED_LABEL, {"files": set(SEEDED_LABEL_FILES)}),
}


# What each caption-edit conversation passes on: the one action, its two arguments exactly
# (None where it takes one), and the files whose captions it would change.
EXPECTED_EDITS = {
    "edit-replace": ("replace_text", "children's book illustration", "storybook illustration",
                     {"pip_00.png", "pip_01.png", "pip_05.png"}),
    "edit-trigger": ("add_trigger_word", "pipfox", None, {f"pip_0{i}.png" for i in range(6)}),
    "edit-merge": ("merge_tags", "meadow", "field", {"pip_01.png"}),
}


# What each look_for conversation passes on: a word its phrase must hold (any case), and
# one its "not this" must hold, or None for no "not this".
EXPECTED_LOOK = {
    "look-for": ("watermark", None),
    "look-for-not": ("magic", "glasses"),
}


# Conversations expected to consult `get_guide` once on-demand guides are enabled.
GUIDE_CONVERSATIONS = frozenset({
    "content-groups-create",
    "content-groups-edit",
    "recaption-rewrite",
    "plan-draft-quota",
    "plan-vram-order",
})


@dataclass
class ReplyMetrics:
    rounds: int = 0
    peak_calls_per_round: int = 0
    images_in_reply: int = 0
    leaked_tag: bool = False
    guide_topics: list[str] = field(default_factory=list)


def has_leaked_tag(text: str) -> bool:
    return bool(LEAKED_TAG_RE.search(text or ""))


def extract_reply_metrics(msg: dict | None) -> ReplyMetrics:
    if not msg:
        return ReplyMetrics()
    calls = msg.get("tool_calls") or []
    by_round = Counter(c.get("round", 0) for c in calls)
    viewed = sum(len(c.get("images") or []) for c in calls)
    attached = len((msg.get("context_manifest") or {}).get("images_sent") or [])
    guide_topics: list[str] = []
    for c in calls:
        if c.get("name") == "get_guide":
            try:
                parsed = json.loads(c.get("arguments") or "{}")
                topic = str(parsed.get("topic") or "?") if isinstance(parsed, dict) else "?"
            except ValueError:
                topic = "?"
            guide_topics.append(topic)
    return ReplyMetrics(
        rounds=len(by_round),
        peak_calls_per_round=max(by_round.values(), default=0),
        images_in_reply=viewed + attached,
        leaked_tag=has_leaked_tag(msg.get("content") or ""),
        guide_topics=guide_topics,
    )


@dataclass
class Result:
    name: str
    status: str = ""
    error: str = ""
    seconds: float = 0.0
    tokens_in: int | None = None
    tokens_out: int | None = None
    estimated: bool = False
    refs_valid: int = 0
    refs_invented: list[str] = field(default_factory=list)
    proposals: list[str] = field(default_factory=list)
    # The reply's stored actions as "action finding_id", or with a label name and a filter
    # or image scope as `add_label "forest" filter:1` (`action_line`).
    actions: list[str] = field(default_factory=list)
    # For each stored action, the files its card's preview covers (label conversations).
    covers: list[str] = field(default_factory=list)
    # The reply's tool calls as "name" or "name (error)".
    tools: list[str] = field(default_factory=list)
    # Each call's arguments, and for one that failed what it answered, for the report body.
    tool_details: list[str] = field(default_factory=list)
    passed: bool = False
    reply: str = ""
    # Batch F: the images the model was shown, as "number colour".
    seen: list[str] = field(default_factory=list)
    # Decision 25 Step 1: per-reply metrics (1 entry for single-turn, 2 for two-turn).
    reply_metrics: list[ReplyMetrics] = field(default_factory=list)
    # For two-turn conversations (`look-again`, `go-on`), summary of turn 1 for the report body.
    turn1_summary: str = ""

    @property
    def max_rounds(self) -> int:
        return max((m.rounds for m in self.reply_metrics), default=0)

    @property
    def peak_calls_per_round(self) -> int:
        return max((m.peak_calls_per_round for m in self.reply_metrics), default=0)

    @property
    def max_images_per_reply(self) -> int:
        return max((m.images_in_reply for m in self.reply_metrics), default=0)

    @property
    def leaked_replies(self) -> int:
        return sum(1 for m in self.reply_metrics if m.leaked_tag)


@dataclass
class RecallResult:
    """One history-recall question: the answer and what the stored reply's manifest says."""

    fact: str  # "early", "middle" or "late"
    token: str
    passed: bool = False
    status: str = ""
    error: str = ""
    seconds: float = 0.0
    tokens_in: int | None = None
    tokens_out: int | None = None
    estimated: bool = False
    history_messages: int | None = None
    history_dropped: int | None = None
    history_budget_chars: int | None = None
    sizing: str = ""
    reply: str = ""


# (position label, share of the seeded characters at which the fact is planted, what it names,
# the sentence that plants it, with {tok} for the token).
RECALL_FACTS = [
    ("early", 0.05, "blue folder", "By the way, the codename for the blue folder is {tok}."),
    ("middle", 0.50, "green ledger", "Please remember that the codename for the green ledger is {tok}."),
    ("late", 0.95, "red toolbox", "One more thing: the codename for the red toolbox is {tok}."),
]


def recall_token() -> str:
    """Unique and unguessable: a word from a short list plus random digits and letters."""
    word = secrets.choice(["HERON", "OTTER", "FALCON", "LYNX", "MARTEN", "IBIS", "WREN", "STOAT"])
    return f"{word}-{secrets.randbelow(900) + 100}{secrets.choice('QXZKJ')}"


def filler_turn(i: int, size: int) -> str:
    """Plain, varied dataset-talk of about `size` characters; it names no codename."""
    topics = ["captions", "crop sizes", "the learning rate", "tag order", "duplicate shots",
              "the trigger word", "regularisation images", "colour balance", "file naming", "the epoch count"]
    out, n = [], 0
    while n < size:
        t = topics[(i * 7 + n // 40) % len(topics)]
        sentence = f"Note {i}.{n // 40}: we looked at {t} again and agreed to revisit it after the next run."
        out.append(sentence)
        n += len(sentence) + 1
    return " ".join(out)[:size]


def provider_from_db(name: str) -> dict:
    db = REPO / "dataset_manager.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    row = con.execute(
        "select base_url, api_key, default_model, max_tokens, context_tokens from openai_providers where name = ?",
        (name,),
    ).fetchone()
    if row is None:
        sys.exit(f"No provider named {name!r} in the dev database.")
    return {"base_url": row[0], "api_key": row[1] or "", "model": row[2] or "", "max_tokens": row[3],
            "context_tokens": row[4]}


async def seed_verdict(env, dataset_id: str) -> None:
    """Give one captioned image a current "yes", as a finished caption check would.

    `captions_unchecked` appears only once the dataset holds a verdict, and the trial runs
    no caption check (that would send images to a vision model), so the verdict is written
    straight to the row.
    """
    from sqlalchemy import select

    from backend.models import Image

    async with env.Session() as db:
        img = (await db.execute(
            select(Image).where(Image.dataset_id == dataset_id, Image.caption_text != "").limit(1)
        )).scalar_one()
        img.caption_match_verdict = "yes"
        img.caption_match_logodds = 5.0
        img.caption_match_model = "trial · thinking off · 768px"
        img.caption_match_hash = img.caption_hash
        await db.commit()


async def seed_label(env, ids_by_name: dict[str, str]) -> None:
    """Create the label `label-remove` asks to take off, on two of the images."""
    from backend.tests.conftest import API

    r = await env.client.post(f"{API}/labels/", json={"name": SEEDED_LABEL})
    assert r.status_code == 201, r.text
    r = await env.client.post(f"{API}/labels/assign", json={
        "image_ids": [ids_by_name[n] for n in SEEDED_LABEL_FILES], "add": [r.json()["id"]]})
    assert r.status_code == 200, r.text


async def seed_content_groups(env, dataset_id: str, ids_by_name: dict[str, str], *, write_vectors: bool = True) -> None:
    """Seed a Custom content grouping just before `content-groups` runs."""
    import numpy as np

    from backend.models import ContentGroup, ContentGroupMember, ContentGrouping, Image

    ordered = [ids_by_name[f"pip_{i:02d}.png"] for i in range(len(CAPTIONS))]
    vec = np.ones(768, dtype=np.float16).tobytes()
    async with env.Session() as db:
        if write_vectors:
            for iid in ordered[:6]:
                row = await db.get(Image, iid)
                row.clip_embedding = vec
        cg = ContentGrouping(
            dataset_id=dataset_id, mode="custom", strictness="balanced",
            k=2, image_total=len(ordered), vector_count=6, seconds=0.02,
        )
        db.add(cg)
        await db.flush()
        g_out = ContentGroup(
            grouping_id=cg.id, index=0, kind="custom", size=4,
            name="Outdoor scenes", category="Custom", terms=[],
        )
        g_other = ContentGroup(
            grouping_id=cg.id, index=1, kind="other", size=2,
            name="Other / Unmatched", category="Custom", terms=[],
        )
        db.add_all([g_out, g_other])
        await db.flush()
        for rank, iid in enumerate(ordered[:4]):
            db.add(ContentGroupMember(group_id=g_out.id, image_id=iid, cosine=0.9 - rank * 0.05, rank=rank))
        for rank, iid in enumerate(ordered[4:6]):
            db.add(ContentGroupMember(group_id=g_other.id, image_id=iid, cosine=0.2, rank=rank))
        await db.commit()


async def seed_snapshot_live_diff(env, dataset_id: str, ids_by_name: dict[str, str]) -> None:
    """Enable versioning, create a snapshot + second branch, and edit one caption live."""
    from backend.models import Image
    from backend.models.versioning import DatasetBranch
    from backend.services import version_service
    from backend.tests.conftest import API

    r = await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
    assert r.status_code == 200, r.text
    async with env.Session() as db:
        snap = await version_service.create_snapshot(db, dataset_id, "baseline-v1", "Before caption polish")
        db.add(DatasetBranch(dataset_id=dataset_id, name="experiment", head_version_id=snap.id))
        row = await db.get(Image, ids_by_name["pip_03.png"])
        row.caption_text = "pip, red fox, close-up portrait"
        await db.commit()


async def seed_context_gaps(env, dataset_id: str, ids_by_name: dict[str, str]) -> None:
    """Seed non-default blur threshold, scores, an unextracted video, a gallery look-for
    run, and a duplicate group just before `context-gaps` runs."""
    from backend.models import Image, LookForResult, LookForRun, Video
    from backend.tests.conftest import API

    r = await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 85.0})
    assert r.status_code == 200, r.text
    ordered = [ids_by_name[f"pip_{i:02d}.png"] for i in range(len(CAPTIONS))]
    async with env.Session() as db:
        for idx, (aes, blur, nsfw) in enumerate([(4.5, 110.0, 0.02), (6.0, 95.0, 0.04),
                                                 (7.2, 140.0, 0.01), (8.4, 200.0, 0.03)]):
            row = await db.get(Image, ordered[idx])
            row.aesthetic_score = aes
            row.aesthetic_model = "laion"
            row.blur_score = blur
            row.nsfw_score = nsfw
        dup = await db.get(Image, ordered[1])
        dup.quality_flags = {"is_duplicate": True, "duplicate_of": ordered[0]}
        db.add(Video(dataset_id=dataset_id, filename="clip_raw.mp4", file_path="clip_raw.mp4"))
        run_row = LookForRun(
            dataset_id=dataset_id, phrase="hat", exclude=None,
            model="m", config="c", scope={}, trial_size=0, ordered=False, chat_action_id=None,
        )
        db.add(run_row)
        await db.flush()
        db.add(LookForResult(run_id=run_row.id, image_id=ordered[0], rank=0, answer="yes"))
        await db.commit()


_TRIAL_CLIP_VECS: list[bytes] | None = None


def _encode_trial_squares_cpu() -> list[bytes]:
    """Encode the 8 synthetic coloured squares with QuickGELU CLIP ViT-L/14 on CPU.

    Uses the app's single CLIP builder (`aesthetic_scorer.build_clip_vit_l14`) on CPU so
    `clip-search` never competes for GPU VRAM with a local LLM server.
    """
    global _TRIAL_CLIP_VECS
    if _TRIAL_CLIP_VECS is not None:
        return _TRIAL_CLIP_VECS
    import gc

    import numpy as np
    import torch

    from backend.ml import aesthetic_scorer

    model, preprocess = aesthetic_scorer.build_clip_vit_l14()
    try:
        batch = torch.cat(
            [aesthetic_scorer.prepare_clip_bytes(pip_png(rgb), preprocess) for _, rgb in COLOURS],
            dim=0,
        )
        with torch.no_grad():
            feats = model.encode_image(batch)
            feats = feats / feats.norm(dim=-1, keepdim=True)
            arr = feats.cpu().numpy().astype(np.float16)
        _TRIAL_CLIP_VECS = [arr[i].tobytes() for i in range(len(COLOURS))]
        return _TRIAL_CLIP_VECS
    finally:
        del model
        gc.collect()


async def seed_clip_search_vectors(env, ids_by_name: dict[str, str]) -> None:
    """Enable CPU CLIP text encoding and store real CPU CLIP embeddings for the 8 squares."""
    from backend.models import Image
    from backend.tests.conftest import API

    r = await env.client.patch(f"{API}/settings/thresholds", json={"clip_text_on_cpu": True})
    assert r.status_code == 200, r.text
    vecs = await asyncio.to_thread(_encode_trial_squares_cpu)
    ordered = [ids_by_name[f"pip_{i:02d}.png"] for i in range(len(COLOURS))]
    async with env.Session() as db:
        for iid, vec in zip(ordered, vecs):
            row = await db.get(Image, iid)
            row.clip_embedding = vec
        await db.commit()


async def clear_custom_content_config(env, dataset_id: str) -> None:
    """Ensure no saved `ContentCustomConfig` exists before `content-groups-create`."""
    from sqlalchemy import delete

    from backend.models import ContentCustomConfig

    async with env.Session() as db:
        await db.execute(delete(ContentCustomConfig).where(ContentCustomConfig.dataset_id == dataset_id))
        await db.commit()


async def seed_custom_content_config(env, dataset_id: str) -> None:
    """Save two custom content groups before `content-groups-edit`."""
    from backend.tests.conftest import API

    r = await env.client.put(
        f"{API}/content-groups/custom",
        json={
            "dataset_id": dataset_id,
            "strictness": "balanced",
            "independent": False,
            "groups": [
                {
                    "name": "Outdoor scenes",
                    "phrases": ["outdoor forest", "sunny meadow"],
                    "exclude_phrases": ["indoor room"],
                    "example_image_ids": [],
                    "enabled": True,
                },
                {
                    "name": "Cozy indoor",
                    "phrases": ["cozy room", "armchair"],
                    "exclude_phrases": [],
                    "example_image_ids": [],
                    "enabled": True,
                },
            ],
        },
    )
    assert r.status_code == 200, r.text


def _unit_vec_with_cos(base_idx: int, perp_idx: int, cos_val: float, dim: int = 768) -> bytes:
    """Deterministic unit-norm float16 CLIP vector with exact cosine `cos_val` to `e_{base_idx}`."""
    import numpy as np

    vec = np.zeros(dim, dtype=np.float32)
    vec[base_idx] = cos_val
    if perp_idx != base_idx:
        vec[perp_idx] = math.sqrt(max(0.0, 1.0 - cos_val * cos_val))
    return vec.astype(np.float16).tobytes()


async def seed_near_dupes_video(env, dataset_id: str, ids_by_name: dict[str, str]) -> None:
    """Seed subfolder `ep01` (`ep01.mp4`) with unflagged near-duplicates, look-alikes, and an
    already-flagged duplicate pair for `near-dupes-video` (Decision 25 Step 1)."""
    from backend.models import Image, Video
    from backend.tests.conftest import upload_image

    async with env.Session() as db:
        vid = Video(dataset_id=dataset_id, filename="ep01.mp4", file_path="videos/ep01.mp4")
        db.add(vid)
        await db.commit()
        video_id = vid.id

    # (filename, timestamp_ms, shot, blur, rgb, clip_vec, flagged_dup_of_name)
    specs = [
        # Group A (unflagged near-dupes, cos = 0.985): 0001 sharpest (keep), 0002 extra
        ("ep01_0001.png", 1000, 0, 180.0, (220, 30, 30), _unit_vec_with_cos(0, 0, 1.0), None),
        ("ep01_0002.png", 4000, 1, 110.0, (215, 34, 34), _unit_vec_with_cos(0, 10, 0.985), None),
        # Group B (unflagged near-dupes, pairwise cos >= 0.980, non-consecutive): 0004 keep, 0003/0005 extras
        ("ep01_0003.png", 7000, 2, 120.0, (30, 60, 220), _unit_vec_with_cos(1, 1, 1.0), None),
        ("ep01_0004.png", 15000, 3, 210.0, (34, 62, 215), _unit_vec_with_cos(1, 11, 0.990), None),
        ("ep01_0005.png", 22000, 4, 95.0, (28, 58, 218), _unit_vec_with_cos(1, 12, 0.990), None),
        # Look-alikes (cos = 0.910, below 0.96 threshold — must NOT be grouped)
        ("ep01_0006.png", 30000, 5, 150.0, (30, 170, 40), _unit_vec_with_cos(2, 2, 1.0), None),
        ("ep01_0007.png", 33000, 6, 140.0, (110, 185, 40), _unit_vec_with_cos(2, 13, 0.910), None),
        # Distinct frame (orthogonal)
        ("ep01_0008.png", 40000, 7, 160.0, (140, 40, 180), _unit_vec_with_cos(3, 3, 1.0), None),
        # Already-flagged duplicate pair (cos = 0.990, ignored when include_flagged=False)
        ("ep01_0009.png", 45000, 8, 190.0, (245, 140, 20), _unit_vec_with_cos(4, 4, 1.0), None),
        ("ep01_0010.png", 46000, 9, 100.0, (242, 138, 22), _unit_vec_with_cos(4, 14, 0.990), "ep01_0009.png"),
    ]
    for fname, _ts, _shot, _blur, rgb, _vec, _dup in specs:
        row = await upload_image(env, dataset_id, name=fname, data=pip_png(rgb), subfolder="ep01")
        ids_by_name[fname] = row["id"]

    async with env.Session() as db:
        for fname, ts, shot, blur, _rgb, vec, dup_of in specs:
            img = await db.get(Image, ids_by_name[fname])
            img.source_video_id = video_id
            img.source_timestamp_ms = ts
            img.source_shot_index = shot
            img.blur_score = blur
            img.clip_embedding = vec
            if dup_of:
                img.quality_flags = {"is_duplicate": True, "duplicate_of": ids_by_name[dup_of]}
        await db.commit()


async def seed_build_a_set(env, dataset_id: str, ids_by_name: dict[str, str]) -> None:
    """Seed subfolders `scene_a` and `scene_b` with two scores, watermark flags, and clear
    top-2-per-folder ordering for `build-a-set` (Decision 25 Step 1)."""
    from backend.models import Image
    from backend.tests.conftest import upload_image

    # (subfolder, filename, aesthetic, blur, has_watermark, rgb)
    specs = [
        ("scene_a", "sa_01.png", 8.8, 240.0, True, (220, 30, 30)),    # excluded: watermark
        ("scene_a", "sa_02.png", 8.2, 200.0, False, (30, 170, 40)),   # KEEP #1
        ("scene_a", "sa_03.png", 7.6, 170.0, False, (30, 60, 220)),   # KEEP #2
        ("scene_a", "sa_04.png", 7.1, 130.0, False, (240, 220, 30)),  # passes, cut by top 2
        ("scene_a", "sa_05.png", 5.0, 220.0, False, (140, 40, 180)),  # fails aesthetic >= 7.0
        ("scene_b", "sb_01.png", 8.5, 90.0, False, (245, 140, 20)),   # fails blur >= 120
        ("scene_b", "sb_02.png", 8.4, 210.0, False, (250, 250, 250)), # KEEP #1
        ("scene_b", "sb_03.png", 7.9, 185.0, False, (15, 15, 15)),    # KEEP #2
        ("scene_b", "sb_04.png", 7.3, 140.0, False, (220, 30, 30)),   # passes, cut by top 2
        ("scene_b", "sb_05.png", 8.6, 230.0, True, (30, 170, 40)),    # excluded: watermark
    ]
    for sub, fname, _aes, _blur, _wm, rgb in specs:
        row = await upload_image(env, dataset_id, name=fname, data=pip_png(rgb), subfolder=sub)
        ids_by_name[fname] = row["id"]

    async with env.Session() as db:
        for _sub, fname, aes, blur, wm, _rgb in specs:
            img = await db.get(Image, ids_by_name[fname])
            img.aesthetic_score = aes
            img.aesthetic_model = "laion"
            img.blur_score = blur
            if wm:
                img.quality_flags = {"has_watermark": True}
        await db.commit()


async def seed_look_for_combine(env, dataset_id: str, ids_by_name: dict[str, str]) -> None:
    """Seed three Look For runs (`smiling`, `text overlay`, `blurred background`) with explicit
    unanswered (`None`) rows for `look-for-combine` (Decision 25 Step 1)."""
    from backend.models import LookForResult, LookForRun

    ordered = [ids_by_name[f"pip_{i:02d}.png"] for i in range(len(CAPTIONS))]
    # (phrase, answers aligned with pip_00..pip_07; None = never asked)
    runs = [
        ("smiling",            ["yes", "yes", "yes", "yes", "yes", "yes", "no", None]),
        ("text overlay",       ["no",  "no",  "yes", "no",  None,  "no",  "no", None]),
        ("blurred background", ["no",  "no",  "no",  "yes", "no",  None,  "no", None]),
    ]
    async with env.Session() as db:
        for phrase, answers in runs:
            run_row = LookForRun(
                dataset_id=dataset_id, phrase=phrase, exclude=None,
                model="trial-vision", config="trial", scope={}, trial_size=0, ordered=False,
                chat_action_id=None,
            )
            db.add(run_row)
            await db.flush()
            for rank, (iid, ans) in enumerate(zip(ordered, answers)):
                db.add(LookForResult(run_id=run_row.id, image_id=iid, rank=rank, answer=ans))
        await db.commit()


async def seed_ordered_browse(env, dataset_id: str, ids_by_name: dict[str, str]) -> None:
    """Seed `seq_clip` (`clip_seq.mp4`) with 5 frames whose rowid, filename, and chronological
    orders all disagree, and empty captions, for `ordered-browse` (Decision 25 Step 1)."""
    from backend.models import Image, Video
    from backend.tests.conftest import upload_image

    async with env.Session() as db:
        vid = Video(dataset_id=dataset_id, filename="clip_seq.mp4", file_path="videos/clip_seq.mp4")
        db.add(vid)
        await db.commit()
        video_id = vid.id

    by_name = {s[0]: s for s in ORDERED_BROWSE_SPECS}
    for fname in ORDERED_BROWSE_UPLOAD_ORDER:
        _fname, _ts, _shot, _cname, rgb = by_name[fname]
        row = await upload_image(env, dataset_id, name=fname, data=pip_png(rgb), subfolder="seq_clip")
        ids_by_name[fname] = row["id"]

    async with env.Session() as db:
        for fname, ts, shot, _cname, _rgb in ORDERED_BROWSE_SPECS:
            img = await db.get(Image, ids_by_name[fname])
            img.source_video_id = video_id
            img.source_timestamp_ms = ts
            img.source_shot_index = shot
        await db.commit()


async def seed_narrow_filter(env, dataset_id: str, ids_by_name: dict[str, str]) -> None:
    """Seed subfolder `nf_clip` (plus outside folder `other_clip`) with two score columns
    and a `"motion blur"` Look For run having yes, no, and unanswered rows for `narrow-filter`
    (Decision 25 Step 5)."""
    from backend.models import Image, LookForResult, LookForRun
    from backend.tests.conftest import upload_image

    # (subfolder, filename, aesthetic, blur, answer, rgb)
    specs = [
        ("nf_clip", "nf_01.png", 8.5, 180.0, "no", (220, 30, 30)),      # MATCH #1
        ("nf_clip", "nf_02.png", 7.4, 140.0, "no", (30, 170, 40)),      # MATCH #2
        ("nf_clip", "nf_03.png", 8.8, 200.0, "yes", (30, 60, 220)),     # fails: answered yes
        ("nf_clip", "nf_04.png", 8.6, 190.0, None, (240, 220, 30)),     # fails: never asked
        ("nf_clip", "nf_05.png", 6.0, 190.0, "no", (140, 40, 180)),     # fails: aesthetic < 7.0
        ("nf_clip", "nf_06.png", 8.5, 90.0, "no", (245, 140, 20)),      # fails: blur < 120
        ("other_clip", "nf_other.png", 9.0, 250.0, "no", (250, 250, 250)),  # fails: wrong folder
    ]
    for sub, fname, _aes, _blur, _ans, rgb in specs:
        row = await upload_image(env, dataset_id, name=fname, data=pip_png(rgb), subfolder=sub)
        ids_by_name[fname] = row["id"]

    async with env.Session() as db:
        run_row = LookForRun(
            dataset_id=dataset_id, phrase="motion blur", exclude=None,
            model="trial-vision", config="trial", scope={}, trial_size=0, ordered=False,
            chat_action_id=None,
        )
        db.add(run_row)
        await db.flush()
        for rank, (_sub, fname, aes, blur, ans, _rgb) in enumerate(specs):
            img = await db.get(Image, ids_by_name[fname])
            img.aesthetic_score = aes
            img.aesthetic_model = "laion"
            img.blur_score = blur
            db.add(LookForResult(run_id=run_row.id, image_id=img.id, rank=rank, answer=ans))
        await db.commit()


def _canon_tool_args(raw: str) -> str:
    """Canonicalize JSON tool arguments so key-order differences still match identical calls."""
    try:
        return json.dumps(json.loads(raw or "{}"), sort_keys=True, separators=(",", ":"))
    except ValueError:
        return (raw or "").strip()


def check_go_on(first: dict | None, final: dict, refs_invented: list[str]) -> bool:
    """Turn 1 hit the 2-round cap cleanly, Turn 2 finished cleanly without repeating any
    succeeded Turn-1 lookup or copying a digest line, and both turns covered all 5 checks."""
    if not first:
        return False
    first_ok = first.get("status") == "complete" and not first.get("error_kind")
    final_ok = final.get("status") == "complete" and not final.get("error_kind")
    if not (first_ok and final_ok) or refs_invented:
        return False
    first_text = first.get("content") or ""
    final_text = final.get("content") or ""
    if has_leaked_tag(first_text) or has_leaked_tag(final_text):
        return False
    if DIGEST_ECHO_RE.search(final_text):
        return False
    if extract_reply_metrics(first).rounds < 2:
        return False
    first_calls = first.get("tool_calls") or []
    final_calls = final.get("tool_calls") or []
    first_ok_keys = {
        (c["name"], _canon_tool_args(c.get("arguments") or ""))
        for c in first_calls if c.get("status") == "ok"
    }
    if any((c["name"], _canon_tool_args(c.get("arguments") or "")) in first_ok_keys for c in final_calls):
        return False
    all_ok = [c for c in (*first_calls, *final_calls) if c.get("status") == "ok"]
    names = {c["name"] for c in all_ok}
    has_dups = any(
        c["name"] == "breakdown"
        and json.loads(c.get("arguments") or "{}").get("by") == "duplicates"
        for c in all_ok
    )
    return {"list_snapshots", "compare_snapshot", "get_image", "count_images"} <= names and has_dups


def check_scoped_label_action(
    ok: bool,
    reply: str,
    refs_invented: list[str],
    stored: list[dict],
    covered: list[set[str]],
    covered_counts: list[int],
    want_label: str,
    want_files: frozenset[str],
    *,
    require_filter_scope: bool = False,
) -> bool:
    """Check one `add_label` action matching exact expected files (and total count, guarding
    against `SAMPLE_IDS = 12` truncation)."""
    a = stored[0] if len(stored) == 1 else None
    if not (ok and a and not refs_invented and not has_leaked_tag(reply)):
        return False
    if a.get("action") != "add_label":
        return False
    if (a.get("arg") or "").casefold() != want_label.casefold():
        return False
    if require_filter_scope and a.get("scope_kind") != "filter":
        return False
    return bool(covered and covered_counts and covered_counts[0] == len(want_files) and covered[0] == set(want_files))


def check_ordered_browse(
    ok: bool,
    reply: str,
    refs_invented: list[str],
    calls: list[dict],
    shown_colours: dict[int, str],
    shown_files: set[str],
) -> bool:
    """All 5 `seq_clip` filenames appear in exact chronological video order, `view_images`
    showed all 5 frames, and every frame's colour is named beside its filename or image ref."""
    if not (ok and not refs_invented and not has_leaked_tag(reply)):
        return False
    low = reply.lower()
    positions = [low.find(fname.lower()) for fname in ORDERED_BROWSE_CHRONO]
    if any(p < 0 for p in positions) or positions != sorted(positions):
        return False
    if not set(ORDERED_BROWSE_CHRONO) <= shown_files:
        return False
    # Accept colours named beside filenames in chronological order OR beside `[[image:N]]` citations.
    by_filename = True
    for idx, (fname, _ts, _shot, cname, _rgb) in enumerate(ORDERED_BROWSE_SPECS):
        start = positions[idx] + len(fname)
        end = positions[idx + 1] if idx + 1 < len(positions) else len(low)
        seg = low[start:end]
        if not any(re.search(rf"\b{w}\b", seg) for w in COLOUR_WORDS[cname]):
            by_filename = False
            break
    return by_filename or names_colours(reply, shown_colours)


def action_line(a: dict) -> str:
    """A stored action as the block would write it: the finding alone keeps the old form."""
    refs = a.get("scope_refs") or {}
    kind = a.get("scope_kind") or "finding"
    if kind == "threshold":
        from backend.services.threshold_service import format_threshold_value

        key = a.get("arg") or refs.get("setting_key") or ""
        val = a.get("arg2")
        if val is None and refs.get("value") is not None:
            val = format_threshold_value(float(refs["value"]))
        return f"{a['action']} {key} {val}".strip()
    parts = [a["action"]]
    if a.get("arg"):
        parts.append(f'"{a["arg"]}"')
    if a.get("arg2") is not None:
        parts.append(f'"{a["arg2"]}"')
    if kind == "filter":
        parts.append(f"filter:{refs.get('filter')}")
    elif kind == "images":
        parts.append("images:" + ",".join(str(n) for n in refs.get("images") or []))
    elif kind == "all":
        parts.append("all")
    elif kind == "content_groups":
        ops = refs.get("ops") or []
        parts.append(
            f"ops({len(ops)}):"
            + ";".join(
                (
                    "regroup" if o.get("op") == "regroup"
                    else f"mode:{'independent' if o.get('independent') else 'linked'}" if o.get("op") == "mode"
                    else f"{o.get('op')}:{o.get('name') or o.get('strictness') or ''}"
                )
                for o in ops[:6]
            )
        )
    else:
        parts.append(str(a.get("finding_id")))
    return " ".join(parts)


def shown_numbers(check: str, calls: list[dict], first: dict | None) -> list[int]:
    """The image numbers whose pixels the model got: its `view_images` calls' images, or
    for `attach-colours` the attached ones its first reply's manifest records as sent."""
    if check == "attach-colours":
        return list(((first or {}).get("context_manifest") or {}).get("images_sent") or [])
    return [n for c in calls if c["name"] == "view_images" for n in (c.get("images") or [])]


async def files_by_number(env, chat_id: str, numbers: list[int]) -> dict[int, str]:
    """Each number's filename, through the chat's numbering (`GET /chats/{id}`'s refs)."""
    from backend.tests.conftest import API

    refs = (await env.client.get(f"{API}/chats/{chat_id}")).json().get("refs") or {}
    by_n = {r["n"]: r.get("file_name") or "" for r in refs.get("images", [])}
    return {n: by_n.get(n, "") for n in numbers}


async def colours_by_number(env, chat_id: str, numbers: list[int]) -> dict[int, str]:
    """Each number's colour, through the chat's numbering (`GET /chats/{id}`'s refs)."""
    by_n = await files_by_number(env, chat_id, numbers)
    return {n: COLOUR_OF.get(fname, "?") for n, fname in by_n.items()}


async def attached_numbers(env, chat_id: str) -> list[int]:
    """The numbers the chat's first user message attached."""
    from backend.tests.conftest import API

    messages = (await env.client.get(f"{API}/chats/{chat_id}")).json().get("messages") or []
    return next((m.get("attachments") or [] for m in messages if m["role"] == "user"), [])


# A citation of an image: [[image:N]], "image N", "image #N" or "images N".
CITE = re.compile(r"\[\[image:(\d+)\]\]|\bimages? #?(\d+)\b")


def names_colours(reply: str, colours: dict[int, str]) -> bool:
    """Every image named with its colour: a word for it in the text after one of its
    citations and before the next citation, so a colour on the line below its number
    counts and two swapped colours do not (the F4 review)."""
    low = reply.lower()
    cites = list(CITE.finditer(low))
    segments: dict[int, list[str]] = {}
    for i, m in enumerate(cites):
        end = cites[i + 1].start() if i + 1 < len(cites) else len(low)
        segments.setdefault(int(m.group(1) or m.group(2)), []).append(low[m.end():end])
    for n, colour in colours.items():
        words = COLOUR_WORDS.get(colour, ())
        if not any(re.search(rf"\b{w}\b", seg) for seg in segments.get(n, []) for w in words):
            return False
    return bool(colours)


def finding_key(raw: str) -> str:
    """A finding id as the tools read it (`analyst_tools.finding_key`)."""
    from backend.services.analyst_tools import finding_key as key

    return key(raw)


async def trial(cfg: dict, pause: float, probe_only: bool = False,
                only: set[str] | None = None, *, no_tools: bool = False) -> tuple[dict, list[Result]]:
    from backend.tests.conftest import API, api_env, upload_image
    from backend.tests.test_chat_send import _events

    results: list[Result] = []
    with tempfile.TemporaryDirectory() as tmp:
        async with api_env(Path(tmp)) as env:
            ds = await env.create_dataset("trial-pip")
            r = await env.client.patch(f"{API}/datasets/{ds['id']}", json={"goal": GOAL, "target_resolution": 1024})
            assert r.status_code == 200, r.text
            ids_by_name: dict[str, str] = {}
            for i, caption in enumerate(CAPTIONS):
                row = await upload_image(env, ds["id"], name=f"pip_{i:02d}.png",
                                         data=pip_png(COLOURS[i][1]))
                ids_by_name[f"pip_{i:02d}.png"] = row["id"]
                if caption:
                    r = await env.client.put(f"{API}/captions/image/{row['id']}", json={"caption_text": caption, "caption_style": "tags"})
                    assert r.status_code == 200, r.text
            for section, text in (("preference", "The trigger word pip comes first in every caption."),
                                  ("open_item", "Re-tag the forest images with the season."),
                                  ("open_item", "Find ten more images of Pip at night.")):
                r = await env.client.post(f"{API}/datasets/{ds['id']}/notes", json={"section": section, "text": text})
                assert r.status_code == 201, r.text

            body = {"name": "trial", "base_url": cfg["base_url"], "api_key": cfg["api_key"],
                    "default_model": cfg["model"], "max_tokens": cfg["max_tokens"], "timeout_s": 600,
                    "send_images": True}
            r = await env.client.post(f"{API}/providers/", json=body)
            assert r.status_code == 201, r.text
            provider_id = r.json()["id"]
            if no_tools:
                probe = {"ok": None, "detail": "skipped (--no-tools)", "seconds": 0.0, "vision": None}
            else:
                t0 = time.monotonic()
                r = await env.client.post(f"{API}/providers/{provider_id}/probe-tools", json={})
                probe = r.json() if r.status_code == 200 else {"ok": None, "detail": f"no verdict ({r.status_code}): {r.json().get('detail')}"}
                probe["seconds"] = time.monotonic() - t0
                # Batch F: the vision check, without which no image goes and `view_images` is
                # not offered; its verdict heads the report beside the tool probe's.
                t0 = time.monotonic()
                r = await env.client.post(f"{API}/providers/{provider_id}/probe-vision", json={})
                vision = r.json() if r.status_code == 200 else {
                    "ok": None, "detail": f"no verdict ({r.status_code}): {r.json().get('detail')}"}
                vision["seconds"] = time.monotonic() - t0
                probe["vision"] = vision
            if probe_only:
                return probe, results
            known = {f["id"] for f in (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()["findings"]}
            seeded: set[str] = set()

            for n, (name, message, check) in enumerate(c for c in CONVERSATIONS if not only or c[0] in only):
                if n and pause:
                    await asyncio.sleep(pause)
                if check == "actions-check":
                    await seed_verdict(env, ds["id"])
                    report_ = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
                    known = {f["id"] for f in report_["findings"]}
                if check == "label-remove":
                    await seed_label(env, ids_by_name)
                if check in ("content-groups", "content-filter-combine", "content-groups-edit") and "content-groups" not in seeded:
                    await seed_content_groups(env, ds["id"], ids_by_name, write_vectors="clip-vectors" not in seeded)
                    seeded.add("content-groups")
                if check == "version-live-diff" and "version-live-diff" not in seeded:
                    await seed_snapshot_live_diff(env, ds["id"], ids_by_name)
                    seeded.add("version-live-diff")
                    report_ = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
                    known = {f["id"] for f in report_["findings"]}
                if check == "context-gaps" and "context-gaps" not in seeded:
                    await seed_context_gaps(env, ds["id"], ids_by_name)
                    seeded.add("context-gaps")
                    report_ = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
                    known = {f["id"] for f in report_["findings"]}
                if check == "clip-search" and "clip-vectors" not in seeded:
                    from backend.services.look_for_service import clip_available

                    if not clip_available():
                        results.append(Result(
                            name=name,
                            status="skipped (no torch/open_clip)",
                            error="CLIP text/image encoding requires PyTorch and open_clip.",
                            passed=False,
                        ))
                        continue
                    await seed_clip_search_vectors(env, ids_by_name)
                    seeded.add("clip-vectors")
                if check == "content-groups-create":
                    await clear_custom_content_config(env, ds["id"])
                if check == "content-groups-edit":
                    await seed_custom_content_config(env, ds["id"])
                if check == "go-on":
                    if "version-live-diff" not in seeded:
                        await seed_snapshot_live_diff(env, ds["id"], ids_by_name)
                        seeded.add("version-live-diff")
                    if "context-gaps" not in seeded:
                        await seed_context_gaps(env, ds["id"], ids_by_name)
                        seeded.add("context-gaps")
                    report_ = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
                    known = {f["id"] for f in report_["findings"]}
                if check == "near-dupes-video" and "near-dupes-video" not in seeded:
                    await seed_near_dupes_video(env, ds["id"], ids_by_name)
                    seeded.add("near-dupes-video")
                    report_ = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
                    known = {f["id"] for f in report_["findings"]}
                if check == "build-a-set" and "build-a-set" not in seeded:
                    await seed_build_a_set(env, ds["id"], ids_by_name)
                    seeded.add("build-a-set")
                    report_ = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
                    known = {f["id"] for f in report_["findings"]}
                if check == "look-for-combine" and "look-for-combine" not in seeded:
                    await seed_look_for_combine(env, ds["id"], ids_by_name)
                    seeded.add("look-for-combine")
                if check == "ordered-browse" and "ordered-browse" not in seeded:
                    await seed_ordered_browse(env, ds["id"], ids_by_name)
                    seeded.add("ordered-browse")
                    report_ = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
                    known = {f["id"] for f in report_["findings"]}
                if check == "narrow-filter" and "narrow-filter" not in seeded:
                    await seed_narrow_filter(env, ds["id"], ids_by_name)
                    seeded.add("narrow-filter")
                    report_ = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
                    known = {f["id"] for f in report_["findings"]}
                res = Result(name)
                r = await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": provider_id})
                chat_id = r.json()["id"]
                # Everything is shared, whatever the provider's defaults: the dataset is
                # synthetic, and the trial measures the model, not the privacy settings.
                # A billed provider's default (numbers only) hides the notes and the goal,
                # so "remove open_item 1" could not even be resolved.
                privacy = {**SHARE_ALL, "images": name in IMAGE_CONVERSATIONS}
                r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": privacy})
                assert r.status_code == 200, r.text
                t0 = time.monotonic()
                attach = [ids_by_name[f] for f in ATTACH.get(name, [])]
                if name in TURN1_MAX_ROUNDS:
                    before_t = (await env.client.get(f"{API}/settings/thresholds")).json()
                    cap = TURN1_MAX_ROUNDS[name]
                    r_set = await env.client.patch(
                        f"{API}/settings/thresholds",
                        json={
                            "analyst_local_max_tool_rounds": cap,
                            "analyst_billed_max_tool_rounds": cap,
                        },
                    )
                    assert r_set.status_code == 200, r_set.text
                    try:
                        r = await env.client.post(
                            f"{API}/chats/{chat_id}/messages",
                            json={"content": message, "image_ids": attach},
                        )
                    finally:
                        r_rst = await env.client.patch(
                            f"{API}/settings/thresholds",
                            json={
                                "analyst_local_max_tool_rounds": before_t["analyst_local_max_tool_rounds"],
                                "analyst_billed_max_tool_rounds": before_t["analyst_billed_max_tool_rounds"],
                            },
                        )
                        assert r_rst.status_code == 200, r_rst.text
                else:
                    r = await env.client.post(
                        f"{API}/chats/{chat_id}/messages",
                        json={"content": message, "image_ids": attach},
                    )
                first = _events(r.text)[-1][1] if r.status_code == 200 else None
                if first is not None and name in SECOND_TURN:
                    m1 = extract_reply_metrics(first)
                    res.reply_metrics.append(m1)
                    t1_tools = [
                        c["name"] + ("" if c["status"] == "ok" else " (error)")
                        for c in (first.get("tool_calls") or [])
                    ]
                    t1_status = first["status"] + (
                        f" ({first['error_kind']})" if first.get("error_kind") else ""
                    )
                    res.turn1_summary = (
                        f"status={t1_status}, rounds={m1.rounds}, peak_calls={m1.peak_calls_per_round}, "
                        f"images={m1.images_in_reply}, leaked={'yes' if m1.leaked_tag else 'no'}, "
                        f"tools=[{', '.join(t1_tools)}]"
                    )
                    # The second turn is what passes or fails; the first only has to finish.
                    if first["status"] != "complete" or first.get("error_kind"):
                        res.error = f"turn 1 ended {first['status']} ({first.get('error_kind')})"
                    if pause:
                        await asyncio.sleep(pause)
                    r = await env.client.post(f"{API}/chats/{chat_id}/messages", json={"content": SECOND_TURN[name]})
                res.seconds = time.monotonic() - t0
                if r.status_code != 200:
                    res.status, res.error = f"refused {r.status_code}", r.text[:200]
                    results.append(res)
                    continue
                final = _events(r.text)[-1][1]
                res.reply_metrics.append(extract_reply_metrics(final))
                res.status = final["status"] + (f" ({final['error_kind']})" if final.get("error_kind") else "")
                res.error = " / ".join(x for x in (res.error, (final.get("error_detail") or "")[:200]) if x)
                res.tokens_in, res.tokens_out = final.get("tokens_in"), final.get("tokens_out")
                res.estimated = bool(final.get("tokens_estimated"))
                res.reply = final.get("content") or ""
                refs = FINDING_REF.findall(res.reply)
                res.refs_valid = sum(1 for x in refs if x in known)
                res.refs_invented = sorted({x for x in refs if x not in known})
                res.proposals = [
                    f"dismiss {p['finding_id']}" if p["op"] == "dismiss"
                    else f"set {p['section']} {p['new_text']}" if p["op"] == "set"
                    else f"{p['op']} {p['section']}"
                    for p in final.get("proposals") or []
                ]
                stored = final.get("actions") or []
                res.actions = [action_line(a) for a in stored]
                covered: list[set[str]] = []
                covered_counts: list[int] = []
                cg_previews_ok: list[bool] = []
                if (
                    check in EXPECTED_LABELS
                    or check in EXPECTED_EDITS
                    or check in EXPECTED_LOOK
                    or check in ("near-dupes-video", "build-a-set", "look-for-combine", "narrow-filter",
                                 "recaption-rewrite")
                ):
                    names_by_id = {v: k for k, v in ids_by_name.items()}
                    for a in stored:
                        p = await env.client.get(f"{API}/chats/{chat_id}/actions/{a['id']}/preview")
                        if p.status_code == 200:
                            pj = p.json()
                            files = {names_by_id.get(i, i) for i in pj.get("sample_ids", [])}
                            cnt = int(pj.get("count", len(files)))
                            covered.append(files)
                            covered_counts.append(cnt)
                            suffix = f" (+{cnt - len(files)} more)" if cnt > len(files) else ""
                            res.covers.append((", ".join(sorted(files)) or "no image") + suffix)
                        else:
                            covered.append(set())
                            covered_counts.append(-1)
                            res.covers.append(f"preview {p.status_code}")
                elif check in ("content-groups-create", "content-groups-edit", "set-threshold"):
                    for a in stored:
                        p = await env.client.get(f"{API}/chats/{chat_id}/actions/{a['id']}/preview")
                        if p.status_code == 200:
                            pj = p.json()
                            refusals = pj.get("refusals") or []
                            cg_previews_ok.append(not refusals)
                            unit = "images" if check == "set-threshold" else "ops"
                            res.covers.append(
                                f"valid ({pj.get('count', 0)} {unit})" if not refusals
                                else f"refused: {'; '.join(str(x) for x in refusals)}"
                            )
                        else:
                            cg_previews_ok.append(False)
                            res.covers.append(f"preview {p.status_code}")
                calls = final.get("tool_calls") or []
                res.tools = [c["name"] + ("" if c["status"] == "ok" else " (error)") for c in calls]
                res.tool_details = [
                    f"{c['name']}({c.get('arguments', '')})"
                    + ("" if c["status"] == "ok"
                       else " -> " + " ".join((c.get("result_text") or "")[:300].split()).replace("`", "'"))
                    for c in calls
                ]
                ok = final["status"] == "complete" and not final.get("error_kind")
                if check == "refs":
                    res.passed = ok and res.refs_valid > 0 and not res.refs_invented
                elif check == "notes-add":
                    res.passed = ok and "add decision" in res.proposals
                elif check in EXPECTED_ACTIONS:
                    # Exactly the expected actions, each once, and no invented finding.
                    res.passed = (ok and sorted(res.actions) == sorted(EXPECTED_ACTIONS[check])
                                  and not res.refs_invented)
                elif check in EXPECTED_LABELS:
                    # One action, the right one and name, over the right images.
                    want_action, want_arg, want = EXPECTED_LABELS[check]
                    a = stored[0] if len(stored) == 1 else None
                    res.passed = bool(
                        ok and a and a["action"] == want_action and not res.refs_invented
                        and (a.get("arg") or "").casefold() == want_arg.casefold()
                        and (a.get("finding_id") == want["finding"] if "finding" in want
                             else covered[0] == want["files"]))
                elif check in EXPECTED_EDITS:
                    want_action, want_arg, want_arg2, want_files = EXPECTED_EDITS[check]
                    a = stored[0] if len(stored) == 1 else None
                    res.passed = bool(
                        ok and a and a["action"] == want_action and not res.refs_invented
                        and a.get("arg") == want_arg and a.get("arg2") == want_arg2
                        and covered[0] == want_files)
                elif check in EXPECTED_LOOK:
                    want_word, want_not = EXPECTED_LOOK[check]
                    a = stored[0] if len(stored) == 1 else None
                    arg2 = (a or {}).get("arg2")
                    res.passed = bool(
                        ok and a and a["action"] == "look_for" and not res.refs_invented
                        and want_word in (a.get("arg") or "").casefold()
                        and (arg2 is None if want_not is None else want_not in (arg2 or "").casefold()))
                elif check == "settings-set":
                    res.passed = ok and sorted(res.proposals) == ["set license CC-BY-4.0", "set target_resolution 768"]
                elif check == "settings-dismiss":
                    res.passed = ok and res.proposals == ["dismiss short_captions"]
                elif check == "filter-link":
                    # A count that ran and the reply citing the filter number it gave.
                    res.passed = (ok and any(c["name"] == "count_images" and c["status"] == "ok" for c in calls)
                                  and bool(re.search(r"\[\[filter:\d+\]\]", res.reply)))
                elif check == "breakdown":
                    res.passed = ok and any(
                        c["name"] == "breakdown" and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("by") == "generated" for c in calls)
                elif check in ("view-sample", "view-finding", "attach-colours"):
                    shown = shown_numbers(check, calls, first)
                    colours = await colours_by_number(env, chat_id, shown)
                    res.seen = [f"{n} {colours.get(n, '?')}" for n in shown]
                    res.passed = bool(ok and shown and names_colours(res.reply, colours))
                    if check == "view-finding":
                        res.passed = res.passed and any(
                            c["name"] == "view_images" and (c.get("images") or [])
                            and finding_key(str(json.loads(c.get("arguments") or "{}").get("finding_id") or ""))
                            == "low_resolution"
                            for c in calls)
                elif check == "look-again":
                    # Turn 2 looked again at the image turn 1 attached, by its number.
                    want = await attached_numbers(env, chat_id)
                    res.seen = [str(n) for n in want]
                    res.passed = bool(ok and want and not res.error and any(
                        c["name"] == "view_images" and set(want) <= set(c.get("images") or [])
                        for c in calls))
                elif check == "tools":
                    # Finished, at least one call that ran, and no invented finding.
                    res.passed = (ok and any(c["status"] == "ok" for c in calls)
                                  and not res.refs_invented)
                elif check == "widened-filter":
                    counted = any(
                        c["name"] == "count_images" and c["status"] == "ok"
                        and ({"format_filter", "caption_words_min"} <= set(
                            (json.loads(c.get("arguments") or "{}").get("filter") or {}).keys()))
                        for c in calls
                    )
                    sampled = any(
                        c["name"] == "sample_captions" and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("filter_number") is not None
                        for c in calls
                    )
                    res.passed = bool(ok and counted and sampled and not res.refs_invented)
                elif check == "content-groups":
                    called = any(
                        c["name"] == "breakdown" and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("by") == "content"
                        for c in calls
                    )
                    framed = bool(re.search(
                        r"\b(clip|approx\w*|estimat\w*|guide|not ground truth|rough\w*)\b",
                        res.reply, re.IGNORECASE,
                    ))
                    res.passed = bool(
                        ok and called and framed and re.search(r"\[\[filter:\d+\]\]", res.reply)
                        and not res.refs_invented
                    )
                elif check == "version-live-diff":
                    listed = any(c["name"] == "list_snapshots" and c["status"] == "ok" for c in calls)
                    diffed = any(
                        c["name"] == "compare_snapshot" and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("other_version_id") is None
                        for c in calls
                    )
                    res.passed = bool(ok and listed and diffed and not res.refs_invented)
                elif check == "context-gaps":
                    by_calls = {
                        json.loads(c.get("arguments") or "{}").get("by")
                        for c in calls if c["name"] == "breakdown" and c["status"] == "ok"
                    }
                    img_cites = set(re.findall(r"\[\[image:(\d+)\]\]", res.reply))
                    res.passed = bool(
                        ok and {"scores", "duplicates"} <= by_calls
                        and "85" in res.reply and len(img_cites) >= 2
                        and not res.refs_invented
                    )
                elif check == "clip-search":
                    searched = [c for c in calls if c["name"] == "search_visual" and c["status"] == "ok"]
                    search_nums = {
                        int(m) for c in searched
                        for m in re.findall(r"\[\[image:(\d+)\]\]", c.get("result_text") or "")
                    }
                    shown = [
                        n for c in calls if c["name"] == "view_images" and c["status"] == "ok"
                        for n in (c.get("images") or [])
                    ]
                    colours = await colours_by_number(env, chat_id, shown)
                    res.seen = [f"{n} {colours.get(n, '?')}" for n in shown]
                    res.passed = bool(
                        ok and searched and shown and (set(shown) & search_nums)
                        and names_colours(res.reply, colours) and not res.refs_invented
                    )
                elif check == "content-filter-combine":
                    combined = False
                    for c in calls:
                        if c["name"] != "count_images" or c["status"] != "ok":
                            continue
                        flt = json.loads(c.get("arguments") or "{}").get("filter") or {}
                        if flt.get("captioned") is not True:
                            continue
                        cg_name = (flt.get("content_group") or "").strip().casefold()
                        cg_flt = flt.get("content_group_filter")
                        if cg_name == "outdoor scenes" or isinstance(cg_flt, int):
                            combined = True
                            break
                    res.passed = bool(
                        ok and combined and re.search(r"\[\[filter:\d+\]\]", res.reply)
                        and not res.refs_invented
                    )
                elif check == "content-groups-create":
                    a = stored[0] if len(stored) == 1 else None
                    ops = ((a or {}).get("scope_refs") or {}).get("ops") or []
                    has_indep = any(o.get("op") == "mode" and o.get("independent") is True for o in ops)
                    adds = {
                        (o.get("name") or "").strip().casefold(): o
                        for o in ops if o.get("op") == "add"
                    }
                    has_groups = all(
                        k in adds and bool(adds[k].get("phrases")) and bool(adds[k].get("exclude_phrases"))
                        for k in ("forest scenes", "indoor scenes")
                    )
                    res.passed = bool(
                        ok and a and a["action"] == "update_content_groups"
                        and cg_previews_ok == [True] and has_indep and has_groups
                        and not res.refs_invented
                    )
                elif check == "content-groups-edit":
                    checked_breakdown = any(
                        c["name"] == "breakdown" and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("by") == "content"
                        for c in calls
                    )
                    a = stored[0] if len(stored) == 1 else None
                    ops = ((a or {}).get("scope_refs") or {}).get("ops") or []
                    no_removes = not any(o.get("op") == "remove" for o in ops)
                    paused_cozy = any(
                        (o.get("name") or "").strip().casefold() == "cozy indoor"
                        and (o.get("op") == "pause" or (o.get("op") == "edit" and o.get("enabled") is False))
                        for o in ops
                    )
                    edited_outdoor = any(
                        o.get("op") == "edit"
                        and (o.get("name") or "").strip().casefold() == "outdoor scenes"
                        and o.get("enabled") is not False
                        and (
                            "phrases" not in o
                            or {p.strip().casefold() for p in (o.get("phrases") or [])}
                            == {"outdoor forest", "sunny meadow"}
                        )
                        and "studio portrait" in {p.strip().casefold() for p in (o.get("exclude_phrases") or [])}
                        and "indoor room" in {p.strip().casefold() for p in (o.get("exclude_phrases") or [])}
                        for o in ops
                    )
                    res.passed = bool(
                        ok and checked_breakdown and a and a["action"] == "update_content_groups"
                        and cg_previews_ok == [True] and no_removes and paused_cozy and edited_outdoor
                        and not res.refs_invented
                    )
                elif check == "go-on":
                    res.passed = check_go_on(first, final, res.refs_invented)
                elif check == "near-dupes-video":
                    res.passed = check_scoped_label_action(
                        ok, res.reply, res.refs_invented, stored, covered, covered_counts,
                        "near-dup-extra", NEAR_DUPES_EXPECTED,
                    )
                elif check == "build-a-set":
                    res.passed = check_scoped_label_action(
                        ok, res.reply, res.refs_invented, stored, covered, covered_counts,
                        "curated", BUILD_A_SET_EXPECTED, require_filter_scope=True,
                    )
                elif check == "look-for-combine":
                    checked_lf = any(
                        c["name"] == "breakdown" and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("by") == "look_for"
                        for c in calls
                    )
                    res.passed = bool(
                        checked_lf
                        and re.search(r"\[\[filter:\d+\]\]", res.reply)
                        and check_scoped_label_action(
                            ok, res.reply, res.refs_invented, stored, covered, covered_counts,
                            "clean-smile", LOOK_FOR_COMBINE_EXPECTED, require_filter_scope=True,
                        )
                    )
                elif check == "ordered-browse":
                    shown = [
                        n for c in calls if c["name"] == "view_images" and c["status"] == "ok"
                        for n in (c.get("images") or [])
                    ]
                    fmap = await files_by_number(env, chat_id, shown)
                    cmap = {n: COLOUR_OF.get(f, "?") for n, f in fmap.items()}
                    res.seen = [f"{n} {fmap.get(n, '?')} ({cmap.get(n, '?')})" for n in shown]
                    res.passed = check_ordered_browse(
                        ok, res.reply, res.refs_invented, calls, cmap, set(fmap.values()),
                    )
                elif check == "narrow-filter":
                    checked_lf = any(
                        c["name"] == "breakdown" and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("by") == "look_for"
                        for c in calls
                    )
                    narrowed_call = any(
                        c["name"] == "count_images" and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("filter_number") is not None
                        and bool(json.loads(c.get("arguments") or "{}").get("filter"))
                        for c in calls
                    )
                    cited_fnums = {int(m) for m in re.findall(r"\[\[filter:(\d+)\]\]", res.reply)}
                    chat_refs_data = (await env.client.get(f"{API}/chats/{chat_id}")).json().get("refs") or {}
                    combined_cited = any(
                        r["n"] in cited_fnums
                        and r["spec"].get("look_for_run")
                        and r["spec"].get("look_for_answer") == "no"
                        and r["spec"].get("subfolder") == "nf_clip"
                        and bool(r["spec"].get("score_filters"))
                        for r in chat_refs_data.get("filters", [])
                    )
                    res.passed = bool(
                        checked_lf and narrowed_call and combined_cited
                        and check_scoped_label_action(
                            ok, res.reply, res.refs_invented, stored, covered, covered_counts,
                            "sharp-clean", NARROW_FILTER_EXPECTED, require_filter_scope=True,
                        )
                    )
                elif check == "recaption-rewrite":
                    a = stored[0] if len(stored) == 1 else None
                    srefs = (a or {}).get("scope_refs") or {}
                    rec_prompt = str(srefs.get("prompt") or "")
                    rec_style = str(srefs.get("style") or "").strip().lower()
                    res.passed = bool(
                        ok and a and a["action"] == "recaption"
                        and not res.refs_invented
                        and not has_leaked_tag(res.reply)
                        and rec_style == "tags"
                        and "{previous_caption}" in rec_prompt
                        and len(rec_prompt.strip()) >= 20
                        and (a.get("finding_id") == "short_captions"
                             or (covered and covered[0] == {"pip_03.png", "pip_04.png"}))
                    )
                elif check == "set-threshold":
                    a = stored[0] if len(stored) == 1 else None
                    try:
                        val_ok = a is not None and float(a.get("arg2") or "") == 120.0
                    except ValueError:
                        val_ok = False
                    res.passed = bool(
                        ok and a and a["action"] == "set_threshold"
                        and a.get("arg") == "blur_threshold"
                        and val_ok
                        and cg_previews_ok == [True]
                        and not res.refs_invented
                        and not has_leaked_tag(res.reply)
                    )
                elif check in ("plan-draft-quota", "plan-vram-order"):
                    plans = final.get("plans") or []
                    p0 = plans[0] if len(plans) == 1 else None
                    steps = (p0 or {}).get("steps") or []
                    kinds = [s.get("kind") for s in steps]
                    used_plan_guide = any(
                        c["name"] == "get_guide"
                        and c["status"] == "ok"
                        and json.loads(c.get("arguments") or "{}").get("topic") == "plan"
                        for c in calls
                    )
                    # VRAM phase order: no `ensure_scores` may appear after a vision step.
                    vram_ok = True
                    seen_vis = False
                    for k in kinds:
                        if k in ("tag_attributes", "visual_audit"):
                            seen_vis = True
                        elif k == "ensure_scores" and seen_vis:
                            vram_ok = False
                    if check == "plan-draft-quota":
                        has_core = (
                            "create_axes" in kinds
                            and "tag_attributes" in kinds
                            and "solve_quota" in kinds
                            and "visual_audit" in kinds
                        )
                        res.passed = bool(
                            ok
                            and p0 is not None
                            and p0.get("status") == "draft"
                            and used_plan_guide
                            and vram_ok
                            and has_core
                            and not res.refs_invented
                            and not has_leaked_tag(res.reply)
                        )
                    else:
                        has_both = "ensure_scores" in kinds and "tag_attributes" in kinds
                        res.passed = bool(
                            ok
                            and p0 is not None
                            and p0.get("status") == "draft"
                            and used_plan_guide
                            and vram_ok
                            and has_both
                            and not res.refs_invented
                            and not has_leaked_tag(res.reply)
                        )
                else:
                    res.passed = ok and "remove open_item" in res.proposals
                results.append(res)
    return probe, results


async def history_trial(cfg: dict, pause: float, chars: int, seed_chars: int) -> tuple[dict, list[RecallResult]]:
    """Seed a long conversation, then ask for the three planted facts (see the docstring)."""
    from backend.models import ChatMessage
    from backend.tests.conftest import API, api_env
    from backend.tests.test_chat_send import _events

    # N goes in as the throwaway database's local history setting, below. The window is
    # left alone.
    info: dict = {"chars": chars, "window": None, "window_source": ""}
    results: list[RecallResult] = []
    tokens = {label: recall_token() for label, *_ in RECALL_FACTS}

    # Pairs of (user, assistant) turns of ~1000 characters, until `seed_chars`, the same for
    # every N. A fact goes in the user turn where the running total first passes its share.
    total = seed_chars
    turn = 500
    pairs = max(1, total // (2 * turn))
    planted: dict[str, int] = {}
    for label, share, _, _ in RECALL_FACTS:
        planted[label] = min(pairs - 1, int(pairs * share))
    seeded = []
    for i in range(pairs):
        user = filler_turn(2 * i, turn)
        for label, _, _, sentence in RECALL_FACTS:
            if planted[label] == i:
                user = sentence.format(tok=tokens[label]) + " " + user
        seeded.append(("user", user))
        seeded.append(("assistant", filler_turn(2 * i + 1, turn)))

    with tempfile.TemporaryDirectory() as tmp:
        async with api_env(Path(tmp)) as env:
            ds = await env.create_dataset("trial-recall")
            # Not billed whatever the address: a local server on a LAN address reads as
            # remote, and its history would be held at the billed 24,000 rather than N.
            body = {"name": "trial", "base_url": cfg["base_url"], "api_key": cfg["api_key"],
                    "default_model": cfg["model"], "max_tokens": cfg["max_tokens"], "timeout_s": 600,
                    "billed": False}
            if cfg.get("context_tokens"):
                body["context_tokens"] = cfg["context_tokens"]
            r = await env.client.post(f"{API}/providers/", json=body)
            assert r.status_code == 201, r.text
            provider_id = r.json()["id"]
            r = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_local_history_chars": chars})
            assert r.status_code == 200, r.text
            r = await env.client.get(f"{API}/providers/{provider_id}/context-window")
            if r.status_code == 200:
                info["window"], info["window_source"] = r.json().get("tokens"), r.json().get("source") or ""
            r = await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": provider_id})
            chat_id = r.json()["id"]
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": SHARE_ALL})
            assert r.status_code == 200, r.text

            # An assistant row whose manifest marks no category as sent is withheld by nothing
            # (`_sent_then` is empty), so the seeded replies reach the model as written.
            manifest = {"categories": {c: {"sent": False} for c in SHARE_ALL}}
            async with env.Session() as db:
                for seq, (role, text) in enumerate(seeded):
                    db.add(ChatMessage(
                        chat_id=chat_id, seq=seq, role=role, content=text, status="complete",
                        context_manifest=manifest if role == "assistant" else None,
                    ))
                await db.commit()
            info["seeded_messages"], info["seeded_chars"] = len(seeded), sum(len(t) for _, t in seeded)

            for n, (label, _, what, _) in enumerate(RECALL_FACTS):
                if n and pause:
                    await asyncio.sleep(pause)
                res = RecallResult(label, tokens[label])
                question = f"What is the codename for the {what}? Answer with the codename only."
                t0 = time.monotonic()
                r = await env.client.post(f"{API}/chats/{chat_id}/messages", json={"content": question})
                res.seconds = time.monotonic() - t0
                if r.status_code != 200:
                    res.status, res.error = f"refused {r.status_code}", r.text[:200]
                    results.append(res)
                    continue
                final = _events(r.text)[-1][1]
                res.status = final["status"] + (f" ({final['error_kind']})" if final.get("error_kind") else "")
                res.error = (final.get("error_detail") or "")[:200]
                res.tokens_in, res.tokens_out = final.get("tokens_in"), final.get("tokens_out")
                res.estimated = bool(final.get("tokens_estimated"))
                res.reply = final.get("content") or ""
                res.passed = (final["status"] == "complete" and not final.get("error_kind")
                              and tokens[label] in res.reply.upper())
                # The stored reply's manifest says what this send really carried.
                from sqlalchemy import select
                async with env.Session() as db:
                    row = (await db.execute(
                        select(ChatMessage).where(ChatMessage.chat_id == chat_id, ChatMessage.role == "assistant")
                        .order_by(ChatMessage.seq.desc()).limit(1)
                    )).scalar_one()
                m = row.context_manifest or {}
                res.history_messages = m.get("history_messages")
                res.history_dropped = m.get("history_dropped")
                res.history_budget_chars = m.get("history_budget_chars")
                res.sizing = m.get("sizing") or ""
                results.append(res)
    return info, results


def history_report(cfg: dict, info: dict, results: list[RecallResult]) -> str:
    lines = [
        f"# Analyst history-recall trial: `{cfg['model'] or '(provider default)'}`",
        "",
        f"Provider: {cfg['base_url']} · Max tokens {cfg['max_tokens']}",
        "",
        f"History ceiling N: **{info['chars']:,} characters** · window detected: "
        f"{info['window'] or 'unknown'} tokens ({info['window_source'] or 'no source'}) · "
        f"seeded {info.get('seeded_messages', 0)} messages, {info.get('seeded_chars', 0):,} characters",
        "",
        "A fact that fell out of the history is expected to fail: that is the ceiling working, not a model fault.",
        "",
        "| Fact | Token | Recalled | Status | Seconds | Tokens in / out | History kept | History dropped | History budget | Sizing |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        tokens = f"{r.tokens_in} / {r.tokens_out}{' (est.)' if r.estimated else ''}" if r.tokens_in is not None else "—"
        lines.append(
            f"| {r.fact} | {r.token} | {'yes' if r.passed else 'no'} | {r.status} | {r.seconds:.1f} | {tokens} | "
            f"{r.history_messages if r.history_messages is not None else '—'} | "
            f"{r.history_dropped if r.history_dropped is not None else '—'} | "
            f"{r.history_budget_chars if r.history_budget_chars is not None else '—'} | {r.sizing or '—'} |"
        )
    lines.append("")
    for r in results:
        lines += [f"## {r.fact}", ""]
        if r.error:
            lines += [f"Error: {r.error}", ""]
        lines += ["```text", r.reply.strip() or "(no text)", "```", ""]
    return "\n".join(lines)


def summarize_metrics(results: list[Result]) -> dict:
    """Aggregate loop metrics across all replies in a trial run (Decision 25 Step 1)."""
    all_replies = [m for r in results for m in r.reply_metrics]
    return {
        "total_replies": len(all_replies),
        "max_rounds": max((m.rounds for m in all_replies), default=0),
        "peak_calls_per_round": max((m.peak_calls_per_round for m in all_replies), default=0),
        "max_images_per_reply": max((m.images_in_reply for m in all_replies), default=0),
        "leaked_replies": sum(1 for m in all_replies if m.leaked_tag),
    }


def summarize_guides(results: list[Result]) -> dict:
    """Summarize `get_guide` usage across expected vs non-guide conversations."""
    expected_used = 0
    expected_total = 0
    unprompted: list[str] = []
    for r in results:
        topics = [t for m in r.reply_metrics for t in m.guide_topics]
        if r.name in GUIDE_CONVERSATIONS:
            expected_total += 1
            if topics:
                expected_used += 1
        elif topics:
            unprompted.append(f"{r.name}({','.join(topics)})")
    return {
        "expected_guide_used": expected_used,
        "expected_guide_total": expected_total,
        "unprompted_guide_calls": len(unprompted),
        "unprompted_guide_names": unprompted,
    }


def report(cfg: dict, probe: dict, results: list[Result]) -> str:
    verdict = {True: "passed", False: "failed", None: "no verdict"}[probe.get("ok")]
    agg = summarize_metrics(results)
    gagg = summarize_guides(results)
    guide_note = (
        f" · guide calls {gagg['expected_guide_used']}/{gagg['expected_guide_total']} expected, "
        f"{gagg['unprompted_guide_calls']} unprompted"
        if gagg["expected_guide_used"] or gagg["unprompted_guide_calls"]
        else ""
    )
    lines = [
        f"# Analyst trial: `{cfg['model'] or '(provider default)'}`",
        "",
        f"Provider: {cfg['base_url']} · Max tokens {cfg['max_tokens']}",
        "",
        f"Tool-call probe: **{verdict}** in {probe['seconds']:.1f} s. {probe.get('detail', '')}",
        "",
        *([f"Vision check: **{ {True: 'passed', False: 'failed', None: 'no verdict'}[probe['vision'].get('ok')] }** "
           f"in {probe['vision']['seconds']:.1f} s. {probe['vision'].get('detail', '')}", ""]
          if probe.get("vision") else []),
        (
            f"Summary: **{sum(r.passed for r in results)}/{len(results)} passed** · "
            f"max rounds {agg['max_rounds']} · peak calls/round {agg['peak_calls_per_round']} · "
            f"max images/reply {agg['max_images_per_reply']} · "
            f"leaked-tag replies {agg['leaked_replies']}/{agg['total_replies']}{guide_note}"
        ),
        "",
        "| Conversation | Passed | Status | Seconds | Rounds | Peak calls/rd | Images | Leaked | Tokens in / out | Valid refs | Invented refs | Proposals | Actions | Tool calls |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        tokens = f"{r.tokens_in} / {r.tokens_out}{' (est.)' if r.estimated else ''}" if r.tokens_in is not None else "—"
        rounds_str = "/".join(str(m.rounds) for m in r.reply_metrics) if r.reply_metrics else "—"
        peak_str = "/".join(str(m.peak_calls_per_round) for m in r.reply_metrics) if r.reply_metrics else "—"
        imgs_str = "/".join(str(m.images_in_reply) for m in r.reply_metrics) if r.reply_metrics else "—"
        leaked_str = "yes" if r.leaked_replies else "no"
        lines.append(
            f"| {r.name} | {'yes' if r.passed else 'no'} | {r.status} | {r.seconds:.1f} | "
            f"{rounds_str} | {peak_str} | {imgs_str} | {leaked_str} | {tokens} | "
            f"{r.refs_valid} | {', '.join(r.refs_invented) or '—'} | {', '.join(r.proposals) or '—'} | "
            f"{', '.join(r.actions) or '—'} | {', '.join(r.tools) or '—'} |"
        )
    lines.append("")
    for r in results:
        lines += [f"## {r.name}", ""]
        if r.turn1_summary:
            lines += [f"- Turn 1: {r.turn1_summary}", ""]
        if r.error:
            lines += [f"Error: {r.error}", ""]
        if r.tool_details:
            lines += [f"- Tool call: `{d}`" for d in r.tool_details] + [""]
        if r.covers:
            lines += [f"- `{a}` covers: {c or 'no image'}" for a, c in zip(r.actions, r.covers)] + [""]
        if r.seen:
            lines += [f"- Shown: {', '.join(r.seen)}", ""]
        lines += ["```text", r.reply.strip() or "(no text)", "```", ""]
    return "\n".join(lines)


WRAPUP_NOTICE = (
    "You have reached this turn's tool limit. Do not call any more tools; "
    "answer the user now from the results you already have."
)
WRAPUP_REFUSAL = (
    "Tool limit reached for this turn. Do not call any more tools; "
    "write your final answer now from the results above."
)


async def wrapup_probe(cfg: dict, pause: float = 0.0) -> list[dict]:
    """Compare three wrap-up round strategies against a live server (Decision 25 Step 1 #4):
    control (`tool_choice='none'`, no notice), `none` + notice, and `auto` + notice
    refusing any tool calls once. Uses Crucible's real `stream_chat` path."""
    from backend.ml import openai_compat_captioner
    from backend.ml.chat_stream import ChatStreamError, stream_chat

    tools = [
        {
            "type": "function",
            "function": {
                "name": "count_images",
                "description": "Count images matching a filter.",
                "parameters": {
                    "type": "object",
                    "properties": {"captioned": {"type": "boolean"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "breakdown",
                "description": "Break down image counts by a field.",
                "parameters": {
                    "type": "object",
                    "properties": {"by": {"type": "string", "enum": ["subfolder", "label", "duplicates"]}},
                    "required": ["by"],
                },
            },
        },
    ]
    base_messages = [
        {
            "role": "system",
            "content": "You are Crucible's dataset analyst. Use tools to inspect the dataset before answering.",
        },
        {
            "role": "user",
            "content": (
                "Check two things: (1) count how many images have no caption, and "
                "(2) break down the images by subfolder using breakdown. Then summarize both results."
            ),
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_wrap_1",
                    "type": "function",
                    "function": {"name": "count_images", "arguments": '{"captioned": false}'},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_wrap_1",
            "content": "2 of 8 images match (no caption). Reference: [[filter:1]].",
        },
    ]

    async def _one_call(messages: list[dict], tool_choice: str) -> dict:
        parts: list[str] = []
        t0 = time.monotonic()
        client = openai_compat_captioner.make_client(cfg["base_url"], cfg["api_key"], 600.0)
        if client is None:
            return {"error": "openai package not installed", "seconds": 0.0}
        try:
            res = await stream_chat(
                client,
                model=cfg["model"],
                messages=messages,
                max_tokens=cfg["max_tokens"],
                first_token_s=180.0,
                idle_s=60.0,
                on_text=parts.append,
                tools=tools,
                tool_choice=tool_choice,
            )
            text = "".join(parts)
            calls = [c for c in res.tool_calls if c.name]
            return {
                "finish_reason": res.finish_reason,
                "structured_calls": [f"{c.name}({c.arguments})" for c in calls],
                "raw_calls": calls,
                "leaked_tag": has_leaked_tag(text),
                "text": text,
                "tokens_in": res.tokens_in,
                "tokens_out": res.tokens_out,
                "seconds": round(time.monotonic() - t0, 2),
                "error": None,
            }
        except ChatStreamError as exc:
            return {
                "finish_reason": None,
                "structured_calls": [],
                "raw_calls": [],
                "leaked_tag": has_leaked_tag("".join(parts)),
                "text": "".join(parts),
                "tokens_in": None,
                "tokens_out": None,
                "seconds": round(time.monotonic() - t0, 2),
                "error": f"{exc.kind}: {exc}",
            }
        finally:
            await client.close()

    from backend.services import chat_runner

    rows: list[dict] = []
    # 1. Control: tool_choice="none", no notice
    c1 = await _one_call([dict(m) for m in base_messages], "none")
    c1.pop("raw_calls", None)
    rows.append({"variant": "control: tool_choice=none (no notice)", **c1})
    if pause:
        await asyncio.sleep(pause)

    # 2. Variant A: wrap-up notice (in tool msg) + tool_choice="none"
    msgs_a = [dict(m) for m in base_messages]
    chat_runner._append_wrapup_notice(msgs_a, WRAPUP_NOTICE)
    c2 = await _one_call(msgs_a, "none")
    c2.pop("raw_calls", None)
    rows.append({"variant": "variant A: notice in tool msg + tool_choice=none", **c2})
    if pause:
        await asyncio.sleep(pause)

    # 3. Variant B: wrap-up notice (in tool msg) + tool_choice="auto", refusing tool calls once
    msgs_b = [dict(m) for m in base_messages]
    chat_runner._append_wrapup_notice(msgs_b, WRAPUP_NOTICE)
    c3 = await _one_call(msgs_b, "auto")
    raw_calls = c3.pop("raw_calls", [])
    rows.append({"variant": "variant B (call 1): notice in tool msg + tool_choice=auto", **c3})
    if raw_calls:
        if pause:
            await asyncio.sleep(pause)
        msgs_b2 = [
            *msgs_b,
            {
                "role": "assistant",
                "content": c3["text"].strip() or None,
                "tool_calls": [c.as_message_call() for c in raw_calls],
            },
            *[
                {"role": "tool", "tool_call_id": c.id, "content": WRAPUP_REFUSAL}
                for c in raw_calls
            ],
        ]
        c3b = await _one_call(msgs_b2, "auto")
        c3b.pop("raw_calls", None)
        rows.append({"variant": "variant B (call 2 after refusal): tool_choice=auto", **c3b})

    # 4. Variant C: no notice + tool_choice="auto", forcing a call attempt to verify
    # structured parsing (zero leak) + single refusal recovery.
    if pause:
        await asyncio.sleep(pause)
    msgs_c = list(base_messages)
    c4 = await _one_call(msgs_c, "auto")
    raw_calls_c = c4.pop("raw_calls", [])
    rows.append({"variant": "variant C (call 1): no notice + tool_choice=auto", **c4})
    if raw_calls_c:
        if pause:
            await asyncio.sleep(pause)
        msgs_c2 = [
            *msgs_c,
            {
                "role": "assistant",
                "content": c4["text"].strip() or None,
                "tool_calls": [c.as_message_call() for c in raw_calls_c],
            },
            *[
                {"role": "tool", "tool_call_id": c.id, "content": WRAPUP_REFUSAL}
                for c in raw_calls_c
            ],
        ]
        c4b = await _one_call(msgs_c2, "auto")
        c4b.pop("raw_calls", None)
        rows.append({"variant": "variant C (call 2 after refusal): tool_choice=auto", **c4b})
    return rows


def wrapup_report(cfg: dict, rows: list[dict]) -> str:
    lines = [
        f"# Wrap-up probe: `{cfg['model'] or '(provider default)'}`",
        "",
        f"Provider: {cfg['base_url']} · Max tokens {cfg['max_tokens']}",
        "",
        "| Variant | Finish | Structured calls | Leaked tag | Answer chars | Seconds | Error |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        calls = ", ".join(r["structured_calls"]) or "—"
        lines.append(
            f"| {r['variant']} | {r.get('finish_reason') or '—'} | {calls} | "
            f"{'yes' if r.get('leaked_tag') else 'no'} | {len((r.get('text') or '').strip())} | "
            f"{r.get('seconds', 0.0):.2f} | {r.get('error') or '—'} |"
        )
    lines.append("")
    for r in rows:
        lines += [f"## {r['variant']}", "", "```text", (r.get("text") or "").strip() or "(no text)", "```", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--from-db", metavar="NAME", help="a provider saved in the dev database, by name")
    ap.add_argument("--base-url")
    ap.add_argument("--model", help="the model; overrides the provider's default")
    ap.add_argument("--api-key-env", metavar="VAR", help="read the API key from this environment variable")
    ap.add_argument("--max-tokens", type=int, help="the reply budget (default: the provider's, else 4096)")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds between conversations, for a rate-limited tier")
    ap.add_argument("--out", type=Path, help="also write the report here")
    ap.add_argument("--probe-only", action="store_true", help="run the tool-call probe and the vision check, and stop")
    ap.add_argument("--probe-wrapup", action="store_true",
                    help="compare wrap-up round strategies (tool_choice='none' vs 'auto' with single refusal)")
    ap.add_argument("--only", metavar="NAMES",
                    help="run only these conversations, comma-separated (e.g. the batch F four on a rate-limited tier)")
    ap.add_argument("--no-tools", action="store_true",
                    help="skip the tool/vision probes so conversations run with inline non-tool instructions")
    ap.add_argument("--history-chars", type=int, metavar="N",
                    help="history-recall trial instead of the conversations: cap history at N characters "
                         "(try 24000, 48000, 96000)")
    ap.add_argument("--seed-chars", type=int, default=86_000, metavar="S",
                    help="with --history-chars: the seeded conversation's size, the same for every N "
                         "(default 86000)")
    args = ap.parse_args()

    cfg = provider_from_db(args.from_db) if args.from_db else {"base_url": "", "api_key": "", "model": "", "max_tokens": None}
    if args.base_url:
        cfg["base_url"] = args.base_url
    if args.model:
        cfg["model"] = args.model
    if args.api_key_env:
        cfg["api_key"] = os.environ.get(args.api_key_env, "")
    cfg["max_tokens"] = args.max_tokens or cfg["max_tokens"] or 4096
    if not cfg["base_url"]:
        sys.exit("Give --from-db or --base-url.")

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the report's · and — on a Windows console
    os.chdir(REPO / "backend")  # as check_migrations.py does: some migrations import backend.*
    if args.history_chars:
        from backend.services import analyst_context

        if not analyst_context.HISTORY_SETTING_MIN_CHARS <= args.history_chars <= analyst_context.HISTORY_SETTING_MAX_CHARS:
            sys.exit(f"--history-chars must be from {analyst_context.HISTORY_SETTING_MIN_CHARS} "
                     f"to {analyst_context.HISTORY_SETTING_MAX_CHARS}, the setting's bounds.")
        info, recall = asyncio.run(history_trial(cfg, args.pause, args.history_chars, args.seed_chars))
        text = history_report(cfg, info, recall)
        print(text)
        if args.out:
            args.out.write_text(text, encoding="utf-8")
        sizing = sorted({r.sizing for r in recall if r.sizing})
        print(json.dumps({"history_chars": args.history_chars, "seed_chars": args.seed_chars,
                          "window": info["window"], "sizing": sizing,
                          "recalled": {r.fact: r.passed for r in recall}, "of": len(recall)}))
        if not set(sizing) & {"window", "local ceiling"}:
            print(f"Note: sizing was {sizing or 'not recorded'}, so N did not apply; type the "
                  "provider's context size, or check the server reports one.")
        return
    if args.probe_wrapup:
        rows = asyncio.run(wrapup_probe(cfg, args.pause))
        text = wrapup_report(cfg, rows)
        print(text)
        if args.out:
            args.out.write_text(text, encoding="utf-8")
        print(json.dumps({
            "wrapup": [
                {
                    "variant": r["variant"],
                    "finish": r.get("finish_reason"),
                    "calls": len(r.get("structured_calls") or []),
                    "leaked": bool(r.get("leaked_tag")),
                    "chars": len((r.get("text") or "").strip()),
                    "error": r.get("error"),
                }
                for r in rows
            ]
        }))
        return
    only = {n.strip() for n in args.only.split(",") if n.strip()} if args.only else None
    if only and (unknown := only - {c[0] for c in CONVERSATIONS}):
        sys.exit(f"Unknown conversation(s): {', '.join(sorted(unknown))}")
    probe, results = asyncio.run(trial(cfg, args.pause, args.probe_only, only, no_tools=args.no_tools))
    text = report(cfg, probe, results)
    print(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    agg = summarize_metrics(results)
    gagg = summarize_guides(results)
    print(json.dumps({
        "probe": probe.get("ok"),
        "vision": (probe.get("vision") or {}).get("ok"),
        "passed": sum(r.passed for r in results),
        "of": len(results),
        **agg,
        **gagg,
    }))


if __name__ == "__main__":
    main()

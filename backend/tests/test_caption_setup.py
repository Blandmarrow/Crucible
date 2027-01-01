"""The Captioning page's saved setup, read on the server (`services/caption_setup.py`,
M12 4d), and the five pieces of the frontend it hand-mirrors.

The mirrors follow `test_captioning_model_registry.py`'s pattern: parse the TypeScript,
compare with the Python, and fail naming the file to reconcile.
"""
import json
import re
from pathlib import Path

from backend.services.caption_setup import (
    SETUP_DEFAULTS, STYLE_LABELS, parse_setup, request_fields, style_family, style_for, takes_prompt,
)

_CONSTANTS = Path(__file__).parents[2] / "frontend" / "src" / "constants"


# --- The mirrors -------------------------------------------------------------------


def _ts_style_labels() -> dict[str, tuple[str, ...]]:
    src = (_CONSTANTS / "captionStyles.ts").read_text(encoding="utf-8")
    body = re.search(r"STYLE_LABELS[^=]*=\s*\{(.*?)\n\};", src, re.S).group(1)
    return {k: tuple(re.findall(r'"([^"]+)"', v)) for k, v in re.findall(r"(\w+):\s*\[(.*?)\]", body, re.S)}


def _ts_model_type():
    """`modelType` as a list of (op, literal, result), and an evaluator over it."""
    src = (_CONSTANTS / "captionStyles.ts").read_text(encoding="utf-8")
    body = re.search(r"export function modelType\(.*?\{(.*?)\n\}", src, re.S).group(1)
    branches = re.findall(
        r'if \(model(?:\.(startsWith)\("([^"]+)"\)| (===) "([^"]+)")\) return "([^"]+)";', body)
    chain = [(a or b, c or d, r) for a, c, b, d, r in branches]
    # Every statement but the final `return null` must be a branch read above: one
    # written in another shape (`includes`, a ternary) would otherwise vanish unseen.
    statements = [s.strip() for s in body.splitlines() if s.strip()]
    assert statements[-1] == "return null;" and len(statements) - 1 == len(chain), statements

    def evaluate(model: str) -> str | None:
        for op, lit, result in chain:
            if (op == "startsWith" and model.startswith(lit)) or (op == "===" and model == lit):
                return result
        return None
    return chain, evaluate


def test_style_labels_mirror_the_frontend():
    assert _ts_style_labels() == STYLE_LABELS, (
        "frontend/src/constants/captionStyles.ts STYLE_LABELS drifted from caption_setup.STYLE_LABELS")


def test_style_family_mirrors_model_type():
    chain, evaluate = _ts_model_type()
    assert len(chain) == 6, chain  # a branch the regex could not read would vanish silently
    for model in ("ollama:llava", "paligemma2", "florence2_promptgen", "florence2_large", "florence2",
                  "joycaption_alpha_two", "wd14:vit", "openai_compat:p:m", "unknown", ""):
        assert evaluate(model) == style_family(model), (
            f"modelType and caption_setup.style_family disagree on {model!r}")


# The saved keys the server does not read, each for a reason: ruling 10 overrides the
# first four, step 1 of an uncaptioned scope never includes the previous caption, and
# the last five belong to the page's detection run and pipeline.
NOT_READ = {
    "scope", "delimiterMode", "renameOnCaption", "additionalSteps",
    "usePreviousCaption",
    "detectTask", "detectPrompt", "detectUseCaptions", "detectOverwrite",
}


def _ts_workflow_defaults() -> dict:
    src = (_CONSTANTS / "captioningWorkflow.ts").read_text(encoding="utf-8")
    body = re.search(r"CAPTIONING_WORKFLOW_DEFAULTS[^=]*=\s*\{(.*?)\n\};", src, re.S).group(1)
    return {k: json.loads(v) for k, v in re.findall(r"^\s*(\w+):\s*(.+?),\s*$", body, re.M)}


def test_setup_defaults_mirror_the_frontend():
    ts = _ts_workflow_defaults()
    for key, value in SETUP_DEFAULTS.items():
        assert key in ts, f"CAPTIONING_WORKFLOW_DEFAULTS has no {key}"
        assert ts[key] == value, f"CAPTIONING_WORKFLOW_DEFAULTS.{key} is {ts[key]!r}, the server's {value!r}"


def test_every_saved_key_is_read_or_left_out_on_purpose():
    """A key added to the page's setup (a new clean-up option) must be read by the
    server or named in NOT_READ, or the action would silently caption without it."""
    ts = set(_ts_workflow_defaults())
    assert len(ts) >= 20, ts  # the parse found the object
    assert ts == set(SETUP_DEFAULTS) | NOT_READ, (
        f"read on neither side: {sorted(ts - set(SETUP_DEFAULTS) - NOT_READ)}; "
        f"gone from the page: {sorted((set(SETUP_DEFAULTS) | NOT_READ) - ts)}")


def test_takes_prompt_mirrors_the_frontend():
    src = (_CONSTANTS / "captionModels.ts").read_text(encoding="utf-8")
    body = re.search(r"export function takesPrompt\(.*?\{(.*?)\n\}", src, re.S).group(1)
    backends = set(re.findall(r'backend === "([^"]+)"', body))
    assert backends == {"joycaption_", "ollama:", "openai_compat:"}, backends
    for model in ("joycaption_alpha_two", "ollama:llava", "openai_compat:p:m", "florence2_large",
                  "paligemma2", "wd14:vit"):
        assert takes_prompt(model) == any(model.startswith(b) for b in backends), model


def test_the_provider_model_is_joined_as_the_page_joins_it():
    # `resolveModelId` lives beside `captionBackend` since the page's Write/Check split.
    src = (_CONSTANTS / "captionModels.ts").read_text(encoding="utf-8")
    body = re.search(r"function resolveModelId\(.*?\{(.*?)\n\}", src, re.S).group(1)
    assert 'base.startsWith("openai_compat:") && providerModelInput' in body
    assert "return `${base}:${providerModelInput}`" in body


def test_the_request_has_the_fields_the_page_sends():
    """`request_fields` against the keys `CaptioningPage`'s single-step run sends, apart
    from the scope and filters, which the action's finding replaces."""
    src = (Path(__file__).parents[2] / "frontend" / "src" / "pages" / "CaptioningPage.tsx").read_text(encoding="utf-8")
    body = re.search(r"return captioningApi\.run\(\{(.*?)\n\s*\}\);", src, re.S).group(1)
    page = set(re.findall(r"(?:^\s*|\{\s*|,\s*)(\w+):", body, re.M))
    page -= {
        "dataset_id", "image_ids", "subfolder", "caption_match",
        "min_aesthetic_score", "exclude_flags", "label",
    }
    s = parse_setup({"targetWidth": 512, "targetHeight": 512})
    ours = set(request_fields(s, "wd14:vit")) | set(request_fields(s, "openai_compat:p:m"))
    assert page == ours, f"the page sends {sorted(page - ours)} too; the action sends {sorted(ours - page)} too"


# --- Reading the blob ----------------------------------------------------------------


def test_nothing_saved_reads_as_the_defaults():
    for raw in (None, "not a dict", ["a"]):
        s = parse_setup(raw)
        assert not s.saved
        assert (s.model, s.style, s.custom_prompt, s.delimiter) == ("", "detailed", "", ", ")
        assert s.strip_refusals and not s.strip_hedges and s.extra_steps == 0


def test_a_provider_model_is_resolved_as_the_page_resolves_it():
    assert parse_setup({"selectedModel": "openai_compat:p1", "providerModelInput": "m"}).model == "openai_compat:p1:m"
    assert parse_setup({"selectedModel": "openai_compat:p1"}).model == "openai_compat:p1"
    # Only a provider takes the second field.
    assert parse_setup({"selectedModel": "ollama:llava", "providerModelInput": "m"}).model == "ollama:llava"


def test_a_value_of_the_wrong_type_falls_back_to_its_default():
    s = parse_setup({"style": 3, "stripHedges": "yes", "wd14Threshold": 7, "targetWidth": -1,
                     "delimiterParts": [1], "customPrompt": "ok", "additionalSteps": [{}, {}]})
    assert (s.style, s.strip_hedges, s.wd14_threshold, s.target_width, s.delimiter) == ("detailed", False, 0.35,
                                                                                         None, ", ")
    assert s.custom_prompt == "ok" and s.extra_steps == 2
    assert sorted(s.ignored) == ["delimiterParts", "stripHedges", "style", "targetWidth", "wd14Threshold"]


def test_the_style_follows_the_model():
    s = parse_setup({"style": "detailed"})
    assert style_for("florence2_large", s) == ("detailed", False)
    assert style_for("joycaption_alpha_two", s) == ("descriptive", True)  # its list's first
    assert style_for("wd14:vit", s) == ("tags", True)
    # Ollama and OpenAI-compatible models expose the 4 built-in styles (detailed, short, tags, booru),
    # so an unsupported saved style (like JoyCaption's danbooru) coerces to the list's first.
    assert style_for("openai_compat:p:m", parse_setup({"style": "danbooru"})) == ("detailed", True)
    assert style_for("ollama:llava", parse_setup({"style": "booru"})) == ("booru", False)
    assert style_for("florence2_promptgen", parse_setup({"style": "booru"})) == ("short", True)


def test_the_request_keeps_the_setup_and_overrides_ruling_10s_five():
    s = parse_setup({
        "style": "short", "customPrompt": "Say what is shown.", "stripHedges": True, "dedupeTags": True,
        "renameOnCaption": True, "delimiterMode": "append", "scope": "all", "saveBackup": True,
        "delimiterParts": [";", " "], "targetWidth": 512, "targetHeight": 768, "wd14Threshold": 0.5,
        "additionalSteps": [{"model": "wd14:vit"}],
    })
    f = request_fields(s, "openai_compat:p:m")
    assert f["model"] == "openai_compat:p:m" and f["style"] == "short"
    assert (f["overwrite"], f["rename_on_caption"], f["delimiter_mode"]) == (False, False, "overwrite")
    assert f["custom_prompt"] == "Say what is shown." and f["strip_hedges"] and f["dedupe_tags"]
    assert (f["target_width"], f["target_height"], f["delimiter"], f["save_backup"]) == (512, 768, "; ", True)
    assert "wd14_threshold" not in f and "image_ids" not in f and "subfolder" not in f
    assert request_fields(s, "wd14:vit")["wd14_threshold"] == 0.5
    # A size is sent only with both sides, as the page sends it.
    assert "target_width" not in request_fields(parse_setup({"targetWidth": 512}), "florence2_large")


def test_request_fields_drops_previous_caption_prompt_for_uncaptioned_runs():
    s = parse_setup({"customPrompt": "Audit this draft:\n\n{previous_caption}\n\nKeep only visible details."})
    assert request_fields(s, "openai_compat:p:m")["custom_prompt"] == ""
    clean = parse_setup({"customPrompt": "Describe the image."})
    assert request_fields(clean, "openai_compat:p:m")["custom_prompt"] == "Describe the image."

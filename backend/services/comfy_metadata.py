"""Read a ComfyUI API-format prompt graph into the fields the detail page shows.

Pure functions, no torch and no I/O. ComfyUI embeds the graph in a PNG's `prompt`
chunk; the text a sampler reads usually arrives through links (a prompt node, a
combiner, an LLM node), so reading each encoder's own literal `text` labels the
negative prompt as "Prompt". This module follows the links from the main sampler's
`positive` and `negative` inputs instead.

What counts as prompt text is deliberate. Static text comes only from an
allowlist of nodes whose value is stored in the file. Anything else that produces
text (an LLM node, a wildcard picker, an unknown custom node) is a *run-time*
entry: its output is not in the file, and its own input is an instruction to
something, never prompt text. When unsure, runtime: a wrong "Prompt" label is the
bug this module exists to fix.

Contract (docs in the plan; keys only when non-empty): `prompt`, `negative_prompt`,
`prompt_runtime`, `negative_prompt_runtime`, `seed`, `steps`, `cfg_scale`, `sampler`,
`scheduler`, `model`, `size`, `loras`, `trace`. `parser_version` is stamped by the
caller (`image_service._generation_metadata`).
"""
from __future__ import annotations

import re

# Bump when the parser's output changes shape or meaning; `needs_reparse` and the
# startup sweep use it to re-read images stored by an older parser.
COMFY_PARSER_VERSION = 2

# Inputs that name the model a loader node reads. One list for the parser and for
# `routers/comfy.py::_comfy_source_meta`.
_MODEL_LOADER_INPUTS = ("ckpt_name", "unet_name", "model_name")

_DEPTH_CAP = 40

_SAMPLER_CLASSES = {"KSampler", "KSamplerAdvanced", "SamplerCustom", "CFGGuider"}
_ENCODER_TEXT_KEYS = ("text", "text_g", "text_l", "clip_l", "t5xxl", "prompt")

# class_type -> input names holding a literal string. Only these are "static".
_STATIC_TEXT_NODES: dict[str, tuple[str, ...]] = {
    "CR Prompt Text": ("prompt",),
    "PrimitiveString": ("value",),
    "PrimitiveStringMultiline": ("value",),
    "String Literal": ("string",),
    "StringConstant": ("string",),
    "StringConstantMultiline": ("string",),
    "Text Multiline": ("text",),
    "Text String": ("text",),
    "CR Text": ("text",),
}
# Nodes that join several text inputs with a delimiter.
_COMBINER_NODES = {
    "Bjornulf_CombineTexts", "StringConcatenate", "Text Concatenate",
    "CR Text Concatenate", "JoinStrings",
}
_COMBINER_PART = re.compile(r"^(text|string)_?[a-z0-9]+$")
_DELIMITER_KEYS = ("delimiter", "separator")
_DELIMITER_NAMES = {"newline": "\n", "comma": ", ", "space": " ", "none": "", "": "\n"}
_INSTRUCTION_KEYS = ("user_prompt", "prompt", "text")
_LATENT_KEYS = ("latent_image", "samples", "latent")
# A guider's positive conditioning: CFGGuider's `positive`, BasicGuider's `conditioning`
# (stock Flux), DualCFGGuider's `cond1`/`cond2`.
_POSITIVE_KEYS = ("positive", "conditioning", "cond1", "cond2")
# The longest prompt kept. A graph can join a node's text to itself level after level,
# doubling it each time, and the file is untrusted.
_TEXT_CAP = 20_000


def _cap(text: str) -> str:
    return text if len(text) <= _TEXT_CAP else text[:_TEXT_CAP]


def _merge(into: list, more: list) -> list:
    """Append the runtime entries not already present (a node reached twice is one entry)."""
    for e in more:
        if e not in into:
            into.append(e)
    return into


def _is_guider(node: dict) -> bool:
    return _cls(node).endswith("Guider")


def needs_reparse(meta) -> bool:
    """True for a stored ComfyUI result written by an older parser."""
    if not isinstance(meta, dict) or meta.get("source") != "comfyui":
        return False
    v = meta.get("parser_version")
    return not isinstance(v, int) or v < COMFY_PARSER_VERSION


# --- graph helpers ----------------------------------------------------------------


def _is_link(v) -> bool:
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], (str, int)) and isinstance(v[1], int) \
        and not isinstance(v[0], bool)


def _node(graph: dict, ref) -> dict | None:
    n = graph.get(str(ref))
    return n if isinstance(n, dict) else None


def _cls(node: dict) -> str:
    c = node.get("class_type")
    return c if isinstance(c, str) else ""


def _inputs(node: dict) -> dict:
    i = node.get("inputs")
    return i if isinstance(i, dict) else {}


def _literal(graph: dict, value, keys: tuple[str, ...], _depth: int = 0):
    """A literal number/string, following one link to a primitive-style node."""
    if _is_link(value):
        n = _node(graph, value[0])
        if n is None or _depth > 3:
            return None
        inp = _inputs(n)
        for k in keys + ("value",):
            v = inp.get(k)
            if isinstance(v, (int, float, str)) and not isinstance(v, bool):
                return v
        return None
    if isinstance(value, (int, float, str)) and not isinstance(value, bool):
        return value
    return None


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            return int(v)
        except ValueError:
            try:
                return float(v)
            except ValueError:
                return None
    return None


# --- text resolution --------------------------------------------------------------


class _Walk:
    """One positive or negative walk: collects node ids for `trace`."""

    def __init__(self, graph: dict):
        self.graph = graph
        self.trace: list[str] = []
        # A node's result, once resolved. `seen` only stops cycles along one path, so
        # without this a chain whose nodes each link both inputs to the node before is
        # walked once per path: 2^depth times (a crafted 4 KB graph ran for days).
        self._memo: dict[tuple, tuple[str, list[dict]]] = {}

    def note(self, nid) -> None:
        s = str(nid)
        if s not in self.trace:
            self.trace.append(s)

    # -- text ---------------------------------------------------------------------

    def text(self, value, seen: frozenset, depth: int) -> tuple[str, list[dict]]:
        """(static text, runtime entries) for a value feeding a text input."""
        if isinstance(value, str):
            return value.strip(), []
        if not _is_link(value):
            return "", []
        nid = str(value[0])
        node = _node(self.graph, nid)
        if node is None or nid in seen or depth > _DEPTH_CAP:
            return "", []
        key = ("t", nid)
        if key not in self._memo:
            text, runtime = self._text(nid, node, seen | {nid}, depth)
            self._memo[key] = (_cap(text), runtime)
        text, runtime = self._memo[key]
        return text, list(runtime)

    def _text(self, nid: str, node: dict, seen: frozenset, depth: int) -> tuple[str, list[dict]]:
        self.note(nid)
        cls = _cls(node)
        inp = _inputs(node)

        if cls in _STATIC_TEXT_NODES:
            parts, runtime = [], []
            for k in _STATIC_TEXT_NODES[cls]:
                t, r = self.text(inp.get(k), seen, depth + 1)
                if t:
                    parts.append(t)
                _merge(runtime, r)
            return "\n".join(parts), runtime

        if cls in _COMBINER_NODES:
            return self._combine(inp, seen, depth)

        if cls == "Reroute":
            for v in inp.values():
                if _is_link(v):
                    return self.text(v, seen, depth + 1)
            return "", []

        return "", [self._runtime(nid, node, seen, depth)]

    def _combine(self, inp: dict, seen: frozenset, depth: int) -> tuple[str, list[dict]]:
        delim = "\n"
        for k in _DELIMITER_KEYS:
            d = inp.get(k)
            if isinstance(d, str):
                delim = _DELIMITER_NAMES.get(d.strip().lower(), d.replace("\\n", "\n"))
                break
        keys = [k for k in inp if _COMBINER_PART.match(k)]
        keys.sort(key=lambda k: [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", k)])
        n = inp.get("number_of_inputs")
        if isinstance(n, int) and not isinstance(n, bool) and n > 0:
            keys = [k for k in keys if not re.search(r"(\d+)$", k) or int(re.search(r"(\d+)$", k).group(1)) <= n]
        parts, runtime = [], []
        for k in keys:
            t, r = self.text(inp[k], seen, depth + 1)
            if t:
                parts.append(t)
            _merge(runtime, r)
        return delim.join(parts), runtime

    def _runtime(self, nid: str, node: dict, seen: frozenset, depth: int) -> dict:
        entry: dict = {"node_id": nid, "class_type": _cls(node)}
        inp = _inputs(node)
        for k in _INSTRUCTION_KEYS:
            if k not in inp:
                continue
            # Resolve statically only: a link to an unknown node yields nothing.
            t, _ = self.text(inp[k], seen, depth + 1)
            if t:
                entry["instruction"] = t
                break
        return entry

    # -- conditioning -------------------------------------------------------------

    def cond(self, value, slot_hint: int, seen: frozenset, depth: int) -> tuple[str, list[dict]]:
        if not _is_link(value):
            return "", []
        nid = str(value[0])
        node = _node(self.graph, nid)
        if node is None or nid in seen or depth > _DEPTH_CAP:
            return "", []
        key = ("c", nid, value[1], slot_hint)
        if key not in self._memo:
            text, runtime = self._cond(value, nid, node, slot_hint, seen | {nid}, depth)
            self._memo[key] = (_cap(text), runtime)
        text, runtime = self._memo[key]
        return text, list(runtime)

    def _cond(self, value, nid: str, node: dict, slot_hint: int, seen: frozenset, depth: int):
        self.note(nid)
        cls = _cls(node)
        inp = _inputs(node)

        if cls == "ConditioningZeroOut":
            return "", []

        if "TextEncode" in cls:
            parts, runtime = [], []
            for k in _ENCODER_TEXT_KEYS:
                if k not in inp:
                    continue
                t, r = self.text(inp[k], seen, depth + 1)
                if t and t not in parts:
                    parts.append(t)
                _merge(runtime, r)
            return "\n".join(parts), runtime

        # A modifier with both inputs (ControlNetApplyAdvanced): the output slot says which.
        if "positive" in inp and "negative" in inp:
            key = "positive" if value[1] == 0 else "negative"
            return self.cond(inp[key], value[1], seen, depth + 1)

        follow = [v for k, v in inp.items() if k.startswith("conditioning") and _is_link(v)]
        if follow:
            parts, runtime = [], []
            for v in follow:
                t, r = self.cond(v, slot_hint, seen, depth + 1)
                if t and t not in parts:
                    parts.append(t)
                _merge(runtime, r)
            return "\n".join(parts), runtime

        if cls == "Reroute":
            for v in inp.values():
                if _is_link(v):
                    return self.cond(v, slot_hint, seen, depth + 1)
            return "", []

        if any(k.startswith("conditioning") for k in inp):
            return "", []  # a conditioning node whose inputs are not linked: nothing there
        # Produces conditioning from something we do not understand.
        return "", [self._runtime(nid, node, seen, depth)]


# --- sampler choice ---------------------------------------------------------------


def _is_sampler_like(node: dict) -> bool:
    cls = _cls(node)
    return cls in _SAMPLER_CLASSES or "ksampler" in cls.lower() or cls == "SamplerCustomAdvanced"


def _candidates(graph: dict) -> list[str]:
    out = []
    for nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        cls = _cls(node)
        inp = _inputs(node)
        if _is_guider(node):
            # A guider carries the conditioning; its SamplerCustomAdvanced the rest.
            if any(_is_link(inp.get(k)) for k in _POSITIVE_KEYS):
                out.append(str(nid))
            continue
        if not (cls in _SAMPLER_CLASSES or "ksampler" in cls.lower()):
            continue
        if _is_link(inp.get("positive")) and _is_link(inp.get("negative")):
            out.append(str(nid))
    return out


def _id_key(nid: str):
    return (0, int(nid), "") if nid.isdigit() else (1, 0, nid)


def _guider_user(graph: dict, guider_id: str) -> tuple[str, dict] | None:
    for nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        g = _inputs(node).get("guider")
        if _is_link(g) and str(g[0]) == guider_id:
            return str(nid), node
    return None


def _traces_to_empty_latent(graph: dict, start, depth: int = 0, seen: set | None = None):
    """The Empty*Latent* node a latent input comes from, without crossing a sampler.

    `seen` is shared by the whole search, so each node is explored once: a node that led
    nowhere the first time leads nowhere again, and per-path bookkeeping would let a
    chain of doubled links take 2^depth steps.
    """
    if seen is None:
        seen = set()
    if not _is_link(start) or depth > _DEPTH_CAP:
        return None
    nid = str(start[0])
    node = _node(graph, nid)
    if node is None or nid in seen:
        return None
    seen.add(nid)
    cls = _cls(node)
    if "empty" in cls.lower() and "latent" in cls.lower():
        return node
    inp = _inputs(node)
    if _is_sampler_like(node) or "positive" in inp:
        return None
    for k in _LATENT_KEYS:
        if k in inp:
            found = _traces_to_empty_latent(graph, inp[k], depth + 1, seen)
            if found is not None:
                return found
    return None


def _latent_source(graph: dict, sid: str):
    """(latent link, node holding it) for a candidate; a guider's lives on its user."""
    node = graph[sid]
    if _is_guider(node):
        user = _guider_user(graph, sid)
        if user:
            return _inputs(user[1]).get("latent_image"), user[1]
        return None, None
    return _inputs(node).get("latent_image"), node


def _choose_sampler(graph: dict) -> str | None:
    cands = sorted(_candidates(graph), key=_id_key)
    if not cands:
        return None
    for sid in cands:
        link, _ = _latent_source(graph, sid)
        if _traces_to_empty_latent(graph, link) is not None:
            return sid
    return cands[0]


# --- parameters -------------------------------------------------------------------


def _model_chain(graph: dict, link) -> tuple[str | None, list[dict]]:
    loras: list[dict] = []
    seen: set[str] = set()
    for _ in range(_DEPTH_CAP):
        if not _is_link(link):
            return None, loras
        nid = str(link[0])
        node = _node(graph, nid)
        if node is None or nid in seen:
            return None, loras
        seen.add(nid)
        inp = _inputs(node)
        for k in _MODEL_LOADER_INPUTS:
            name = inp.get(k)
            if isinstance(name, str) and name:
                return name, loras
        if "lora" in _cls(node).lower():
            name = inp.get("lora_name")
            if isinstance(name, str) and name and name != "None":
                strength = _num(_literal(graph, inp.get("strength_model", inp.get("strength")), ("strength_model",)))
                loras.append({"name": name, "strength": strength if strength is not None else 1.0})
        link = inp.get("model")
    return None, loras


def _params(graph: dict, sid: str) -> dict:
    node = graph[sid]
    out: dict = {}
    sampler_node = node
    guider_inp = _inputs(node)
    if _is_guider(node):
        user = _guider_user(graph, sid)
        if user:
            sampler_node = user[1]
    inp = _inputs(sampler_node)

    # seed
    seed = None
    for key in ("seed", "noise_seed"):
        if key in inp:
            seed = _num(_literal(graph, inp[key], (key, "seed", "noise_seed")))
            if seed is not None:
                break
    if seed is None and _is_link(inp.get("noise")):
        n = _node(graph, inp["noise"][0])
        if n is not None:
            seed = _num(_literal(graph, _inputs(n).get("noise_seed"), ("noise_seed",)))
    if seed is not None:
        out["seed"] = int(seed) if float(seed).is_integer() else seed

    # cfg
    cfg = _num(_literal(graph, guider_inp.get("cfg", inp.get("cfg")), ("cfg",)))
    if cfg is not None:
        out["cfg_scale"] = cfg

    # steps and scheduler
    steps = _num(_literal(graph, inp.get("steps"), ("steps",))) if "steps" in inp else None
    scheduler = None
    if isinstance(inp.get("scheduler"), str):
        scheduler = inp["scheduler"]
    sig = inp.get("sigmas")
    if _is_link(sig):
        sn = _node(graph, sig[0])
        if sn is not None:
            sin = _inputs(sn)
            if steps is None:
                steps = _num(_literal(graph, sin.get("steps"), ("steps",)))
            if scheduler is None and isinstance(sin.get("scheduler"), str):
                scheduler = sin["scheduler"]
    if steps is not None:
        out["steps"] = int(steps)
    if scheduler:
        out["scheduler"] = scheduler

    # sampler name
    name = inp.get("sampler_name")
    if not isinstance(name, str) and _is_link(inp.get("sampler")):
        sn = _node(graph, inp["sampler"][0])
        if sn is not None:
            name = _inputs(sn).get("sampler_name")
    if isinstance(name, str) and name:
        out["sampler"] = name

    # model and loras
    model_link = guider_inp.get("model", inp.get("model"))
    model, loras = _model_chain(graph, model_link)
    if model:
        out["model"] = model
    if loras:
        out["loras"] = loras

    # size, from the empty latent this sampler starts at
    link, _ = _latent_source(graph, sid)
    empty = _traces_to_empty_latent(graph, link)
    if empty is not None:
        w = _num(_literal(graph, _inputs(empty).get("width"), ("width",)))
        h = _num(_literal(graph, _inputs(empty).get("height"), ("height",)))
        if w is not None and h is not None:
            out["size"] = f"{int(w)}x{int(h)}"
    return out


# --- public -----------------------------------------------------------------------


def _fallback_prompt(graph: dict) -> str | None:
    """No sampler: the literal text of every plain encoder, joined (the v1 behaviour)."""
    texts = []
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        if _cls(node) in ("CLIPTextEncode", "CLIPTextEncodeSDXL"):
            t = _inputs(node).get("text")
            if isinstance(t, str) and t.strip():
                texts.append(t.strip())
    return "\n".join(texts) if texts else None


def parse_comfy_prompt(prompt_graph) -> dict:
    """Fields for the metadata contract, from an API-format prompt graph.

    Returns `{}` for something that is not a graph. Never raises on odd graphs:
    dangling links and cycles end their branch.
    """
    if not isinstance(prompt_graph, dict):
        return {}
    graph = {str(k): v for k, v in prompt_graph.items() if isinstance(v, dict)}
    try:
        sid = _choose_sampler(graph)
    except Exception:
        sid = None
    if sid is None:
        text = _fallback_prompt(graph)
        return {"prompt": text} if text else {}

    result: dict = {}
    inp = _inputs(graph[sid])
    traces: dict[str, list[str]] = {}
    for role, keys in (("positive", _POSITIVE_KEYS), ("negative", ("negative",))):
        walk = _Walk(graph)
        parts: list[str] = []
        runtime: list[dict] = []
        for key in keys:
            t, r = walk.cond(inp.get(key), 0 if role == "positive" else 1, frozenset({sid}), 0)
            if t and t not in parts:
                parts.append(t)
            _merge(runtime, r)
        text = _cap("\n".join(parts))
        if text:
            result["prompt" if role == "positive" else "negative_prompt"] = text
        if runtime:
            result["prompt_runtime" if role == "positive" else "negative_prompt_runtime"] = runtime
        traces[role] = walk.trace
    try:
        result.update(_params(graph, sid))
    except Exception:
        pass
    result["trace"] = {"sampler": sid, "positive": traces["positive"], "negative": traces["negative"]}
    return result


def _workflow_checkpoints(workflow: dict | None) -> list[str]:
    """Model names loaded by an API-format workflow, in node order.

    Read from the workflow itself rather than from the PNG's embedded metadata:
    ComfyUI's own output carries the whole prompt graph under `prompt`/`workflow`
    and never a flat `checkpoint` key, so scanning `generation_metadata` for one
    finds nothing for genuine ComfyUI images.

    Not only `CheckpointLoader*`: Flux and SD3 workflows load their model through
    `UNETLoader` (`unet_name`) or a `*ModelLoader` (`model_name`), so matching on
    the class name alone recorded no model at all for them.
    """
    out: list[str] = []
    for node in (workflow or {}).values():
        if not isinstance(node, dict):
            continue
        cls = str(node.get("class_type", "")).lower()
        if not any(k in cls for k in ("checkpoint", "unet", "model")):
            continue
        inputs = node.get("inputs") or {}
        for key in _MODEL_LOADER_INPUTS:
            name = inputs.get(key)
            if isinstance(name, str) and name and name not in out:
                out.append(name)
    return out

"""M12 phase 5a: caption–image agreement — offline, read-only measurement harness.

Answers one question before anything is built into the app: **can a model tell a caption
that describes its image from one that does not, well enough to point at the worst
captions in a dataset?** The bar and the results are in
`docs/dev/analyst/caption-agreement.md`; the rulings in decision 21's phase 5 amendment
(`docs/dev/decisions/21-dataset-analyst-phases.md`).

Three steps, all writing to a work folder **outside the repo** (it holds the dataset's
captions and file paths, which never go in a tracked file). `build` and the ``vqa`` scoring
save as they go and resume; the CLIP-type scorers take minutes and simply rerun:

    python -m backend.scripts.caption_agreement build  --dataset NAME --work DIR --provider NAME
    python -m backend.scripts.caption_agreement score  --work DIR --method clip
    python -m backend.scripts.caption_agreement report --work DIR

`build` makes the test set: every image with its own caption (``true``), with a random other
image's caption (``random``), with the caption of its nearest neighbour by stored DINO vector
from a different shot (``near``), and, for a sample, with its caption after an LLM changed
one visible detail (``edit``). `score` scores every pair two ways — the whole caption, cut
at the model's limit, and each sentence alone — and caches every score. `report` turns the
caches into the numbers the bar is set on.

Methods: ``clip`` (the app's own CLIP ViT-L/14, the baseline), ``longclip`` (needs
``--longclip-src``, the Long-CLIP repo's checkout, and ``--longclip-weights``),
``fgclip2-base`` and ``fgclip2-large`` (``--fgclip2-path``, a pinned snapshot; runs the
repo's remote code) and ``vqa`` (an OpenAI-compatible server returning logprobs; asks
"does this image show: …?" and reads P(yes) / (P(yes) + P(no)) on the first yes/no
answer token, so thinking models work given room).

**The real ``dataset_manager.db`` is read and NEVER written**: stdlib ``sqlite3`` over a
``file:…?mode=ro`` URI, as in ``style_gate.py``. A provider's API key is read from its row
and never printed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import io
import json
import math
import random
import re
import sqlite3
import statistics
import sys
import time
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB = REPO_ROOT / "dataset_manager.db"
KINDS = ("true", "random", "near", "edit")
SEED = 5

# ── Shared helpers ─────────────────────────────────────────────────────────────

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def sentences(text: str) -> list[str]:
    """Split a prose caption into sentences. Plain punctuation rule: captions here are
    model-written prose, where abbreviations are rare, and a rare bad split only makes
    two shorter units."""
    return [s.strip() for s in _SENT_SPLIT.split(text.strip()) if s.strip()]


def text_key(image_id: str, text: str, sentence: bool = False) -> str:
    """A cache key for one (image, text) score. A sentence scored alone is keyed apart from
    the same words scored as a whole caption: FG-CLIP 2 encodes the two differently."""
    return image_id + "|" + text_hash(text, sentence)


def text_hash(text: str, sentence: bool = False) -> str:
    return hashlib.sha1((("S:" if sentence else "") + text).encode("utf-8")).hexdigest()[:16]


def connect_ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)


def image_path(work: Path, im: dict) -> str:
    """The image to read: the work folder's own copy once `export` made one (so a work
    folder can travel to another machine), else the dataset's file."""
    local = im.get("local")
    if local and (work / local).is_file():
        return str(work / local)
    return im["path"]


def load_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


# ── build ──────────────────────────────────────────────────────────────────────

_SHOT_SUFFIX = re.compile(r"_\d+$")


def _shot_of(filename: str) -> str:
    """Frames extracted from one shot share a stem up to a trailing ``_NN``; a neighbour
    from the same shot may be truly described by this caption, so ``near`` skips it."""
    return _SHOT_SUFFIX.sub("", Path(filename).stem)


def random_partners(order: list[int], shots: list[str]) -> dict[int, int]:
    """``random``: each image takes the caption of the next image in a shuffled order whose
    shot differs from its own, since a frame of the same shot may be truly described by it.
    No image keeps its own caption. If every image shares one shot, the next one is taken."""
    n = len(order)
    out = {}
    for k, i in enumerate(order):
        step = next((s for s in range(1, n) if shots[order[(k + s) % n]] != shots[i]), 1)
        out[i] = order[(k + step) % n]
    return out


def near_partners(sims: np.ndarray, shots: list[str]) -> dict[int, int]:
    """``near``: the nearest other image by cosine on the stored DINO CLS vector, from a
    different shot where one exists, else the nearest other image at all."""
    out = {}
    for i in range(len(shots)):
        ranked = [int(j) for j in np.argsort(-sims[i]) if j != i]
        out[i] = next((j for j in ranked if shots[j] != shots[i]), ranked[0])
    return out


EDIT_KINDS = ("colour", "side", "count", "object", "clothing", "action")

EDIT_PROMPT = """You help test whether an image-caption checker can catch small mistakes.

For each caption below, pick ONE sentence that describes something visible, and change
exactly ONE concrete visual detail in it so the sentence becomes false for the image but
still sounds natural. Each caption names the kind of detail to change: a colour, left versus
right (side), a count, an object, a piece of clothing, or an action. If the caption has
nothing of that kind, change the closest kind it does have, and report the kind you used.
Change as few words as possible. Do not change anything else.

Reply with only a JSON array, one object per caption, in this form:
[{"id": "<id>", "before": "<the sentence exactly as written>", "after": "<the changed sentence>", "kind": "colour|side|count|object|clothing|action"}]

Captions:
"""


def _llm_client(db: Path, provider: str):
    # `db` is the database holding the provider row, which need not be the one holding the
    # dataset (`build --provider-db`): the dev DB has the Gemini row, the prod DB the data.
    from openai import OpenAI

    row = connect_ro(db).execute(
        "select base_url, api_key, default_model from openai_providers where name=?", (provider,)
    ).fetchone()
    if row is None:
        sys.exit(f"no provider named {provider!r}")
    base_url, key, model = row
    return OpenAI(base_url=base_url, api_key=key or "no-key", timeout=300, max_retries=0), model


def _parse_json_array(text: str) -> list[dict]:
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        raise ValueError("no JSON array in the reply")
    return json.loads(m.group(0))


def cmd_build(args) -> None:
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    set_path = work / "set.json"
    data = load_json(set_path, None)
    if data is not None and (data["dataset"] != args.dataset or len(data["edit_targets"]) != args.edits):
        print(f"note: {set_path} already holds a set for {data['dataset']!r} with "
              f"{len(data['edit_targets'])} edit targets; it is resumed as it is, not rebuilt")

    if data is None:
        con = connect_ro(Path(args.db))
        ds = con.execute("select id from datasets where name=?", (args.dataset,)).fetchone()
        if ds is None:
            sys.exit(f"no dataset named {args.dataset!r}")
        # `--no-dino` takes every captioned image and makes no `near` pairs: a dataset only
        # partly embedded (Warcraft has 236 DINO vectors for 661 captions) would otherwise
        # shrink to the embedded few. VQAScore asks about `true` and `edit` only.
        rows = con.execute(
            "select id, filename, file_path, caption_text, dino_embedding from images "
            "where dataset_id=? and caption_text is not null and trim(caption_text) != '' "
            + ("" if args.no_dino else "and dino_embedding is not null ") + "order by filename",
            (ds[0],),
        ).fetchall()
        rows = [r for r in rows if Path(r[2]).is_file()]
        if len(rows) < 50:
            sys.exit(f"only {len(rows)} captioned images with a file on disk"
                     + ("" if args.no_dino else " and a DINO vector"))
        images = [{"id": r[0], "filename": r[1], "path": r[2], "caption": r[3]} for r in rows]
        rng = random.Random(SEED)
        shots = [_shot_of(im["filename"]) for im in images]
        order = list(range(len(images)))
        rng.shuffle(order)
        random_of = random_partners(order, shots)

        near_of, sims = {}, None
        if not args.no_dino:
            vecs = np.stack([np.frombuffer(r[4], dtype=np.float16).astype(np.float32) for r in rows])
            vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
            sims = vecs @ vecs.T
            near_of = near_partners(sims, shots)

        pairs = []
        for i, im in enumerate(images):
            pairs.append({"image": im["id"], "kind": "true", "text": im["caption"]})
            pairs.append({"image": im["id"], "kind": "random", "text": images[random_of[i]]["caption"],
                          "from": images[random_of[i]]["id"]})
            if i in near_of:
                pairs.append({"image": im["id"], "kind": "near", "text": images[near_of[i]]["caption"],
                              "from": images[near_of[i]]["id"], "dino_cos": round(float(sims[i, near_of[i]]), 4)})
        edit_ids = [images[i]["id"] for i in sorted(rng.sample(range(len(images)), args.edits))]
        data = {"dataset": args.dataset, "images": images, "pairs": pairs,
                "edit_targets": edit_ids, "edits": {}, "edit_failures": {}}
        save_json(set_path, data)
        print(f"set: {len(images)} images, {len(pairs)} pairs; {len(edit_ids)} edits to make")

    # edits, in batches, resumable, paced for a free tier
    if args.provider:
        client, model = _llm_client(Path(args.provider_db or args.db), args.provider)
        model = args.model or model
        by_id = {im["id"]: im for im in data["images"]}
        # kinds assigned in rotation, so the set is not mostly colour changes (the LLM's
        # own pick, and the detail CLIP-type models are known to handle best)
        kind_of = {i: EDIT_KINDS[n % len(EDIT_KINDS)] for n, i in enumerate(data["edit_targets"])}
        todo = [i for i in data["edit_targets"] if i not in data["edits"]]
        for b in range(0, len(todo), args.batch):
            batch = todo[b:b + args.batch]
            body = "\n".join(f'id: {i}\nchange: {kind_of[i]}\ncaption: {by_id[i]["caption"]}\n' for i in batch)
            t = time.time()
            try:
                resp = client.chat.completions.create(
                    model=model, messages=[{"role": "user", "content": EDIT_PROMPT + body}], temperature=0.7
                )
                items = _parse_json_array(resp.choices[0].message.content or "")
            except Exception as exc:  # a 429 or a bad reply: record and move on; rerun to retry
                print(f"batch {b // args.batch + 1}: {type(exc).__name__}: {str(exc)[:200]}")
                items = []
            got = 0
            for it in items:
                if not isinstance(it, dict):
                    continue
                i, before, after = it.get("id"), it.get("before", ""), it.get("after", "")
                cap = by_id.get(i, {}).get("caption", "")
                if i not in batch or not before or not after or before == after or cap.count(before) != 1:
                    if i in batch:
                        data["edit_failures"][i] = {"before": before, "after": after}
                    continue
                data["edits"][i] = {"before": before, "after": after, "kind": it.get("kind", "?"), "asked": kind_of[i],
                                    "text": cap.replace(before, after)}
                data["edit_failures"].pop(i, None)
                got += 1
            save_json(set_path, data)
            print(f"batch {b // args.batch + 1}: {got}/{len(batch)} edits kept "
                  f"({len(data['edits'])}/{len(data['edit_targets'])} total)", flush=True)
            if b + args.batch < len(todo):
                time.sleep(max(0.0, args.pace - (time.time() - t)))


def cmd_export(args) -> None:
    """Copy every image into the work folder as a JPEG no larger than `--side`, so the
    folder carries its own images to another machine; `image_path` reads them first.
    EXIF orientation is applied (``open_rgb``), so the copy is upright without its tags."""
    work = Path(args.work)
    data = load_json(work / "set.json", None)
    if data is None:
        sys.exit("run build first")
    out = work / "images"
    out.mkdir(exist_ok=True)
    made = 0
    for im in data["images"]:
        rel = f"images/{im['id']}.jpg"
        if not (work / rel).is_file():
            img = _open(im["path"])
            img.thumbnail((args.side, args.side))
            img.save(work / rel, "JPEG", quality=92)
            img.close()
            made += 1
        im["local"] = rel
    save_json(work / "set.json", data)
    print(f"export: {made} written, {len(data['images'])} in {out}")


# ── score ──────────────────────────────────────────────────────────────────────


def all_pairs(data: dict) -> list[dict]:
    """The scored pairs: the stored ones, plus one ``edit`` pair per edit made."""
    pairs = list(data["pairs"])
    for image_id, e in data["edits"].items():
        pairs.append({"image": image_id, "kind": "edit", "text": e["text"]})
    return pairs


class Encoder:
    """A CLIP-type scorer: image and text vectors, compared by cosine."""

    limit_tokens: int

    def image_vecs(self, paths: list[str]) -> np.ndarray: ...
    def text_vecs(self, texts: list[str], sentence: bool) -> np.ndarray: ...


def _open(path: str):
    from backend.ml.image_utils import open_rgb
    return open_rgb(path)


class ClipEncoder(Encoder):
    limit_tokens = 77

    def __init__(self, device):
        import open_clip
        from backend.ml.aesthetic_scorer import build_clip_vit_l14
        self.model, self.pre = build_clip_vit_l14()
        self.model = self.model.to(device)
        self.tok = open_clip.get_tokenizer("ViT-L-14")
        self.device = device

    def image_vecs(self, paths):
        import torch
        out = []
        for p in paths:
            img = _open(p)
            x = self.pre(img).unsqueeze(0).to(self.device)
            img.close()
            with torch.no_grad():
                out.append(self.model.encode_image(x).float().cpu().numpy()[0])
        return np.stack(out)

    def text_vecs(self, texts, sentence):
        import torch
        with torch.no_grad():
            return self.model.encode_text(self.tok(texts).to(self.device)).float().cpu().numpy()


class LongClipEncoder(Encoder):
    """Long-CLIP through its own repo's ``model_longclip.build_model``: the text tower adds
    its positions in two parts (the first 20 kept from CLIP, the rest stretched), which
    open_clip cannot express. The checkpoint is loaded with ``weights_only=True``; the
    repo's own ``load`` is not called."""

    limit_tokens = 248

    def __init__(self, device, src: str, weights: str):
        import torch
        sys.path.insert(0, str(Path(src) / "model"))
        from model_longclip import build_model  # noqa: E402  (the checkout's module)
        from simple_tokenizer import SimpleTokenizer  # noqa: E402
        from torchvision.transforms import CenterCrop, Compose, InterpolationMode, Normalize, Resize, ToTensor

        state = torch.load(weights, map_location="cpu", weights_only=True)
        self.model = build_model(state, load_from_clip=False).float().to(device).eval()
        self.tokenizer = SimpleTokenizer()
        n = self.model.visual.input_resolution
        self.pre = Compose([
            Resize(n, interpolation=InterpolationMode.BICUBIC), CenterCrop(n), ToTensor(),
            Normalize((0.48145466, 0.4578275, 0.40821073), (0.26862954, 0.26130258, 0.27577711)),
        ])
        self.device = device

    def _tokenize(self, texts):
        import torch
        sot, eot = self.tokenizer.encoder["<|startoftext|>"], self.tokenizer.encoder["<|endoftext|>"]
        out = torch.zeros(len(texts), self.limit_tokens, dtype=torch.int)
        for i, t in enumerate(texts):
            toks = [sot] + self.tokenizer.encode(t) + [eot]
            if len(toks) > self.limit_tokens:
                toks = toks[: self.limit_tokens]
                toks[-1] = eot
            out[i, : len(toks)] = torch.tensor(toks)
        return out

    def image_vecs(self, paths):
        import torch
        out = []
        for p in paths:
            img = _open(p)
            x = self.pre(img).unsqueeze(0).to(self.device)
            img.close()
            with torch.no_grad():
                out.append(self.model.encode_image(x).float().cpu().numpy()[0])
        return np.stack(out)

    def text_vecs(self, texts, sentence):
        import torch
        with torch.no_grad():
            return self.model.encode_text(self._tokenize(texts).to(self.device)).float().cpu().numpy()


class FgClip2Encoder(Encoder):
    """FG-CLIP 2 as its model card runs it: text lower-cased and padded to the full length,
    ``walk_type="long"`` at 196 tokens for a whole caption and ``"short"`` at 64 for a
    sentence; the image's patch budget picked from its size. Runs the snapshot's own
    ``modeling_fgclip2.py`` (``trust_remote_code``), read before the first run."""

    limit_tokens = 196

    def __init__(self, device, path: str):
        from transformers import AutoImageProcessor, AutoModelForCausalLM, AutoTokenizer
        self.model = AutoModelForCausalLM.from_pretrained(path, trust_remote_code=True, local_files_only=True)
        self.model = self.model.to(device).eval()
        self.tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self.proc = AutoImageProcessor.from_pretrained(path, local_files_only=True)
        self.device = device

    @staticmethod
    def _patches(w: int, h: int) -> int:
        n = (w // 16) * (h // 16)
        return 1024 if n > 784 else 784 if n > 576 else 576 if n > 256 else 256 if n > 128 else 128

    def image_vecs(self, paths):
        import torch
        out = []
        for p in paths:
            img = _open(p)
            x = self.proc(images=img, max_num_patches=self._patches(*img.size), return_tensors="pt").to(self.device)
            img.close()
            with torch.no_grad():
                out.append(self.model.get_image_features(**x).float().cpu().numpy()[0])
        return np.stack(out)

    def text_vecs(self, texts, sentence):
        import torch
        n, walk = (64, "short") if sentence else (196, "long")
        x = self.tok([t.lower() for t in texts], padding="max_length", max_length=n, truncation=True,
                     return_tensors="pt").to(self.device)
        with torch.no_grad():
            return self.model.get_text_features(**x, walk_type=walk).float().cpu().numpy()


def make_encoder(args, device) -> Encoder:
    if args.method == "clip":
        return ClipEncoder(device)
    if args.method == "longclip":
        if not (args.longclip_src and args.longclip_weights):
            sys.exit("longclip needs --longclip-src and --longclip-weights")
        return LongClipEncoder(device, args.longclip_src, args.longclip_weights)
    if args.method.startswith("fgclip2"):
        if not args.fgclip2_path:
            sys.exit(f"{args.method} needs --fgclip2-path")
        return FgClip2Encoder(device, args.fgclip2_path)
    sys.exit(f"unknown method {args.method!r}")


def score_encoder(args, data: dict, cache_path: Path) -> None:
    """Every image vector once, every distinct text once; cosine for every pair's whole
    text and each of its sentences. Also the mean cosine of every text over all images,
    so `report` can centre a sentence on how well it matches images in general."""
    import torch

    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    t0 = time.time()
    enc = make_encoder(args, device)
    load_s = time.time() - t0

    images = data["images"]
    t0 = time.time()
    iv = []
    for b in range(0, len(images), 32):
        iv.append(enc.image_vecs([image_path(Path(args.work), im) for im in images[b:b + 32]]))
    iv = np.concatenate(iv)
    iv /= np.linalg.norm(iv, axis=1, keepdims=True)
    image_s = time.time() - t0
    row_of = {im["id"]: n for n, im in enumerate(images)}

    wholes = sorted({p["text"] for p in all_pairs(data)})
    sents = sorted({s for p in all_pairs(data) for s in sentences(p["text"])})
    t0 = time.time()
    vecs = {}
    for texts, sentence in ((wholes, False), (sents, True)):
        tv = np.concatenate([enc.text_vecs(texts[b:b + 64], sentence) for b in range(0, len(texts), 64)])
        tv /= np.linalg.norm(tv, axis=1, keepdims=True)
        vecs[sentence] = ({t: n for n, t in enumerate(texts)}, tv, (iv @ tv.T).mean(axis=0))
    text_s = time.time() - t0
    n_texts = len(wholes) + len(sents)

    cache = {"scores": {}, "text_mean": {}, "meta": {}}
    for p in all_pairs(data):
        i = row_of[p["image"]]
        for t, sentence in [(p["text"], False), *((s, True) for s in sentences(p["text"]))]:
            col_of, tv, mean_over_images = vecs[sentence]
            cache["scores"][text_key(p["image"], t, sentence)] = float(iv[i] @ tv[col_of[t]])
            cache["text_mean"][text_hash(t, sentence)] = float(mean_over_images[col_of[t]])
    cache["meta"] = {
        "method": args.method, "limit_tokens": enc.limit_tokens, "device": device,
        "weights": args.fgclip2_path or args.longclip_weights,
        "load_s": round(load_s, 1), "image_s_per_image": round(image_s / len(images), 4),
        "text_s_per_text": round(text_s / n_texts, 5), "n_texts": n_texts,
        "peak_vram_gb": round(torch.cuda.max_memory_allocated() / 2**30, 2) if device == "cuda" else None,
    }
    save_json(cache_path, cache)
    # The whole-caption matrix for the swap check in `report`: every image against every
    # image's own caption, and every image against every image (to set near-duplicates
    # aside). Rows follow `data["images"]`.
    col_of, tv, _ = vecs[False]
    own = tv[[col_of[im["caption"]] for im in images]]
    np.savez_compressed(cache_path.with_suffix(".npz"), image_caption=iv @ own.T, image_image=iv @ iv.T)
    print(json.dumps(cache["meta"]))


# ── VQAScore ───────────────────────────────────────────────────────────────────

VQA_SYSTEM = "You answer with exactly one word, yes or no, and nothing else."

# 5a asked the plain question. `negation` adds one sentence for its two "no visible
# architecture" flags: a caption may say what is absent, and that is true when it is absent.
VQA_PROMPTS = {
    "plain": 'Does this image show: "{text}"? Answer with one word, yes or no.',
    "negation": ('Does this image match this description: "{text}"? Where the description says '
                 "something is absent or not visible, that part is true if it is indeed absent. "
                 "Answer with one word, yes or no."),
}


def _data_url(path: str, side: int) -> str:
    img = _open(path)
    img.thumbnail((side, side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    img.close()
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def vqa_ask(client, model: str, url: str, text: str, thinking: bool, cap: int | None = None,
            prompt: str = "plain") -> dict:
    body = {
        "model": model, "temperature": 0, "max_tokens": cap or (4096 if thinking else 8),
        "logprobs": True, "top_logprobs": 20,
        "messages": [
            {"role": "system", "content": VQA_SYSTEM},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": url}},
                {"type": "text", "text": VQA_PROMPTS[prompt].format(text=text)},
            ]},
        ],
    }
    extra = {} if thinking else {"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False}}
    t = time.time()
    r = client.chat.completions.create(**body, extra_body=extra or None)
    secs = time.time() - t
    ch = r.choices[0]
    lp = (ch.logprobs.content if ch.logprobs else None) or []
    # A server that sends the thinking inline (not in a separate field, as LM Studio does)
    # puts it before `</think>`; a yes or no in there is not the answer.
    ends = [n for n, x in enumerate(lp) if "</think>" in x.token]
    if ends:
        lp = lp[ends[-1] + 1:]
    # Cut off at the token cap: whatever came out is not an answer (counted as unsure).
    tok = None if ch.finish_reason == "length" else next(
        (x for x in lp if x.token.strip().lower() in ("yes", "no")), None)
    py = pn = 0.0
    if tok is not None:
        for c in tok.top_logprobs:
            w = c.token.strip().lower()
            if w == "yes":
                py += math.exp(c.logprob)
            elif w == "no":
                pn += math.exp(c.logprob)
    usage = r.usage
    reasoning = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None) if usage else None
    return {
        "score": py / (py + pn) if py + pn else None, "p_yes": py, "p_no": pn,
        "answer": (ch.message.content or "").strip()[:20], "finish": ch.finish_reason,
        "reasoning_tokens": reasoning, "s": round(secs, 2), "cap": body["max_tokens"],
    }


def score_vqa(args, data: dict, cache_path: Path) -> None:
    """Resumable: every answer is cached as it arrives. Whole captions for every pair;
    sentences only for the images that have an edit (true and edited caption), where the
    question is which sentence is wrong — per sentence for all of them would be hours."""
    from openai import OpenAI

    if not (args.base_url and args.model):
        sys.exit("vqa needs --base-url and --model")
    client = OpenAI(base_url=args.base_url, api_key="no-key", timeout=900, max_retries=0)
    cache = load_json(cache_path, {"scores": {}, "raw": {}, "meta": {}})
    cache["meta"] = {"method": args.method, "model": args.model, "thinking": args.thinking,
                     "image_side": args.image_side, "base_url": args.base_url,
                     "prompt": args.prompt, "cap": args.cap, "retry_cap": args.retry_cap}
    work = Path(args.work)
    path_of = {im["id"]: image_path(work, im) for im in data["images"]}
    edited = set(data["edits"])
    # `--said-no CACHE`: the images whose true caption that run answered no to, so a prompt
    # or cap change can be tried on the answers that matter without a whole run.
    said_no: set[str] = set()
    if args.said_no:
        other = load_json(work / f"scores-{args.said_no}.json", None)
        if other is None:
            sys.exit(f"no cache scores-{args.said_no}.json")
        said_no = {im["id"] for im in data["images"]
                   if (v := other["scores"].get(text_key(im["id"], im["caption"]))) is not None and v < 0.5}
        print(f"vqa: {len(said_no)} images that {args.said_no} said no to")
    subset = args.only_edited or args.said_no

    jobs = []
    for p in all_pairs(data):
        if args.kinds and p["kind"] not in args.kinds:
            continue
        if subset and not ((args.only_edited and p["image"] in edited) or p["image"] in said_no):
            continue
        jobs.append((p["image"], p["text"], False))
        if not args.no_sentences and p["image"] in edited and p["kind"] in ("true", "edit"):
            jobs.extend((p["image"], s, True) for s in sentences(p["text"]))
    seen, todo = set(), []
    for j in jobs:
        k = text_key(*j)
        # `--redo-unanswered` asks again what has no score (a cut-off or no yes/no token)
        cached = k in cache["scores"] and not (args.redo_unanswered and cache["scores"][k] is None)
        if k not in seen and not cached:
            seen.add(k)
            todo.append(j)
    print(f"vqa: {len(todo)} questions to ask, {len(cache['scores'])} cached", flush=True)

    urls: dict[str, str] = {}
    t0, done = time.time(), 0
    for image_id, text, sentence in todo:
        if image_id not in urls:
            urls = {image_id: _data_url(path_of[image_id], args.image_side)}  # keep one
        try:
            res = vqa_ask(client, args.model, urls[image_id], text, args.thinking, args.cap, args.prompt)
            # one retry with a bigger cap for an answer cut off mid-thought (5b's rule)
            if res["finish"] == "length" and args.retry_cap:
                first = res
                res = vqa_ask(client, args.model, urls[image_id], text, args.thinking, args.retry_cap, args.prompt)
                res["first_try"] = {k: first[k] for k in ("finish", "reasoning_tokens", "s", "cap")}
        except Exception as exc:
            print(f"  error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            continue
        k = text_key(image_id, text, sentence)
        cache["scores"][k] = res["score"]
        cache["raw"][k] = res
        done += 1
        if done % 20 == 0:
            save_json(cache_path, cache)
            rate = (time.time() - t0) / done
            print(f"  {done}/{len(todo)}  {rate:.1f} s each, ~{rate * (len(todo) - done) / 60:.0f} min left", flush=True)
    save_json(cache_path, cache)
    print(f"vqa: done, {len(cache['scores'])} cached")


def cmd_score(args) -> None:
    work = Path(args.work)
    data = load_json(work / "set.json", None)
    if data is None:
        sys.exit("run build first")
    # A cache holds one configuration: a different model, thinking switch or image size gets
    # its own file rather than mixing answers into another run's.
    name = args.method if args.method != "vqa" else (
        f"vqa-{re.sub(r'[^A-Za-z0-9.-]+', '_', args.model or '')}"
        f"-{'think' if args.thinking else 'nothink'}-{args.image_side}"
        + ("" if args.prompt == "plain" else f"-{args.prompt}")
        + (f"-cap{args.cap}" if args.cap else "") + (f"-retry{args.retry_cap}" if args.retry_cap else ""))
    if args.method.startswith("fgclip2") and args.method.removeprefix("fgclip2-") not in (args.fgclip2_path or ""):
        sys.exit(f"--fgclip2-path does not look like the {args.method} snapshot")
    cache_path = work / f"scores-{name}.json"
    if args.method == "vqa":
        score_vqa(args, data, cache_path)
    else:
        score_encoder(args, data, cache_path)


# ── report ─────────────────────────────────────────────────────────────────────


def auc(pos: list[float], neg: list[float]) -> float:
    """P(a positive outscores a negative), ties counted half."""
    if not pos or not neg:
        return float("nan")
    allv = sorted([(v, 1) for v in pos] + [(v, 0) for v in neg])
    rank_sum, i = 0.0, 0
    while i < len(allv):
        j = i
        while j < len(allv) and allv[j][0] == allv[i][0]:
            j += 1
        avg = (i + j + 1) / 2
        rank_sum += avg * sum(1 for k in range(i, j) if allv[k][1] == 1)
        i = j
    return (rank_sum - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def pair_score(cache: dict, image_id: str, text: str, way: str) -> float | None:
    s = cache["scores"]
    if way == "whole":
        return s.get(text_key(image_id, text))
    vals = []
    for t in sentences(text):
        v = s.get(text_key(image_id, t, sentence=True))
        if v is None:
            return None
        if way == "sent-rel":
            v -= cache.get("text_mean", {}).get(text_hash(t, sentence=True), 0.0)
        vals.append(v)
    return min(vals) if vals else None


def evaluate(data: dict, cache: dict, way: str) -> dict | None:
    by = {k: {} for k in KINDS}
    for p in all_pairs(data):
        v = pair_score(cache, p["image"], p["text"], way)
        if v is not None:
            by[p["kind"]][p["image"]] = v
    edits = by["edit"]
    if not by["true"]:
        return None
    out = {"n": {k: len(v) for k, v in by.items()}}
    true_all = list(by["true"].values())
    out["auc_random"] = auc(true_all, list(by["random"].values()))
    out["auc_near"] = auc(true_all, list(by["near"].values()))
    out["auc_edit"] = auc(true_all, list(edits.values()))
    paired = [(by["true"][i], e) for i, e in edits.items() if i in by["true"]]
    out["paired_win"] = (sum(1.0 if t > e else 0.5 if t == e else 0.0 for t, e in paired) / len(paired)
                         if paired else float("nan"))
    # the same, per kind of edit: CLIP-type models are expected to differ most here
    out["paired_by_kind"] = {}
    for i, e in edits.items():
        if i in by["true"]:
            k = data["edits"][i]["kind"]
            t = by["true"][i]
            out["paired_by_kind"].setdefault(k, []).append(1.0 if t > e else 0.5 if t == e else 0.0)
    # planted recall: the edited captions hidden among the true captions of the other images.
    # Skipped where those were not scored (VQAScore asks sentence by sentence only for the
    # images with an edit), since a pool of edits alone says nothing.
    others = [v for i, v in by["true"].items() if i not in edits]
    if len(others) < 10 * max(1, len(edits)) // 2:
        out["planted"] = None
        out["low15_true"] = []
        return out
    pool = [(v, False) for v in others] + [(v, True) for v in edits.values()]
    rng = random.Random(SEED)
    rng.shuffle(pool)  # ties fall in a fixed random order, not edits-first
    pool.sort(key=lambda x: x[0])
    n5 = max(1, round(0.05 * len(pool)))
    out["planted"] = {"pool": len(pool), "edits": len(edits),
                      "in_low15": sum(1 for _, e in pool[:15] if e), "low5_size": n5,
                      "in_low5pct": sum(1 for _, e in pool[:n5] if e)}
    out["low15_true"] = sorted(by["true"], key=lambda i: by["true"][i])[:15]
    return out


def _fmt(x: float) -> str:
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.3f}"


def cmd_report(args) -> None:
    work = Path(args.work)
    data = load_json(work / "set.json", None)
    caches = {p.stem.removeprefix("scores-"): load_json(p, {}) for p in sorted(work.glob("scores-*.json"))}
    if data is None or not caches:
        sys.exit("nothing to report: run build and score first")

    lines = ["| Method | Scored as | AUC random | AUC near | AUC edit | Paired win | Edits in lowest 15 | Edits in lowest 5% |",
             "|---|---|---|---|---|---|---|---|"]
    review = {}
    lines_flag: list[str] = []
    by_id_caption = {im["id"]: im["caption"] for im in data["images"]}
    edit_kinds = sorted({e["kind"] for e in data["edits"].values()})
    by_kind = ["| Method | Scored as | " + " | ".join(edit_kinds) + " |",
               "|---|---|" + "---|" * len(edit_kinds)]
    for name, cache in caches.items():
        ways = ["whole", "sent-min"] + (["sent-rel"] if cache.get("text_mean") else [])
        for way in ways:
            ev = evaluate(data, cache, way)
            if ev is None:
                continue
            pk = ev["paired_by_kind"]
            by_kind.append(f"| {name} | {way} | " + " | ".join(
                f"{statistics.mean(pk[k]):.2f} (n={len(pk[k])})" if pk.get(k) else "—" for k in edit_kinds) + " |")
            pl = ev["planted"]
            low15, low5 = ((f"{pl['in_low15']} / {pl['edits']} (chance {15 * pl['edits'] / pl['pool']:.1f})",
                            f"{pl['in_low5pct']} of {pl['low5_size']} "
                            f"(chance {pl['low5_size'] * pl['edits'] / pl['pool']:.1f})")
                           if pl else ("—", "—"))
            lines.append(
                f"| {name} | {way} | {_fmt(ev['auc_random'])} | {_fmt(ev['auc_near'])} | {_fmt(ev['auc_edit'])} "
                f"| {_fmt(ev['paired_win'])} | {low15} | {low5} |"
            )
            if ev["low15_true"] and not cache.get("raw"):
                review[f"{name} · {way}"] = ev["low15_true"]
        if cache.get("raw"):
            # VQAScore answers yes or no, so its list is every true caption it said no to
            said_no = [im["id"] for im in data["images"]
                       if (v := pair_score(cache, im["id"], im["caption"], "whole")) is not None and v < 0.5]
            review[f"{name} · says no"] = said_no
            # part 3 of the bar judges the lowest 15, which takes in the lowest "yes"
            # answers when there are fewer than 15 "no"s
            low = evaluate(data, cache, "whole")
            if low and low["low15_true"]:
                review[f"{name} · lowest 15"] = low["low15_true"]
            n_true = sum(1 for im in data["images"]
                         if pair_score(cache, im["id"], im["caption"], "whole") is not None)
            lines_flag.append(f"- {name}: said no to {len(said_no)} of {n_true} true captions "
                              "(the rest said yes, or ran out of tokens).")
            # its paired win read as a flag: yes against yes is a tie, whatever the decimals say
            flag = []
            for i, e in data["edits"].items():
                t = pair_score(cache, i, by_id_caption[i], "whole")
                x = pair_score(cache, i, e["text"], "whole")
                if t is not None and x is not None:
                    ty, xy = t >= 0.5, x >= 0.5
                    flag.append(1.0 if ty and not xy else 0.0 if xy and not ty else 0.5)
            if flag:
                lines_flag.append(f"- {name}: paired win read as a yes/no flag, ties counted half: "
                                  f"{statistics.mean(flag):.3f} over {len(flag)} pairs.")
    if args.review:
        review = {k: v for k, v in review.items() if any(s in k for s in args.review)}
    n_edits = len(data["edits"])
    pool = len(data["images"])
    lines += ["", "Chance is worked out per row from the pool that row scored. The bar, set before the "
              "run: paired win ≥ 0.8, edits in the lowest 5% ≥ 3 × chance, and the user finds at least "
              "half of the lowest 15 true captions really wrong.", "",
              "Paired win by kind of edit (how often the true caption beats its own edit):", "",
              *by_kind, "", *lines_flag, ""]
    meta = ["| Method | Detail |", "|---|---|"]
    for name, cache in caches.items():
        m = cache.get("meta", {})
        if "raw" in cache and cache["raw"]:
            raw = list(cache["raw"].values())
            secs = [r["s"] for r in raw]
            rt = [r["reasoning_tokens"] for r in raw if r.get("reasoning_tokens") is not None]
            none = sum(1 for r in raw if r["score"] is None)
            mid = sum(1 for r in raw if r["score"] is not None and 0.05 < r["score"] < 0.95)
            meta.append(f"| {name} | {len(raw)} questions, median {statistics.median(secs):.1f} s"
                        + (f", median {statistics.median(rt):.0f} thinking tokens" if rt else "")
                        + f"; no yes/no token {none}; scores strictly between 0.05 and 0.95: {mid} |")
        else:
            meta.append(f"| {name} | limit {m.get('limit_tokens')} tokens; load {m.get('load_s')} s; "
                        f"{m.get('image_s_per_image')} s per image; {m.get('text_s_per_text')} s per text; "
                        f"peak VRAM {m.get('peak_vram_gb')} GB |")

    meta += ["", *swap_check(work, data, args.dup_from)]
    if args.judged:
        meta += ["", *part3(data, caches, load_json(Path(args.judged), {}))]

    kinds = {}
    for e in data["edits"].values():
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    summary = (f"{pool} images; {n_edits} edits made of {len(data['edit_targets'])} asked "
               f"({', '.join(f'{k} {v}' for k, v in sorted(kinds.items()))}).")
    out = "\n".join([f"# Caption agreement run ({time.strftime('%Y-%m-%d')})", "", summary, "", *lines, *meta, ""])
    (work / "report.md").write_text(out, encoding="utf-8")
    print(out)
    _review_sheet(work, data, review)


def part3(data: dict, caches: dict, judged: dict) -> list[str]:
    """Part 3 of the bar from the user's judgements (`review.html`'s export): how many of
    each VQAScore run's lowest 15 true captions are really wrong. Passes at 8 of 15."""
    out = ["Part 3, the user's review (lowest 15 true captions per run; passes at 8 wrong):", "",
           "| Run | Wrong | Unclear | Fine | Not judged | Its \"no\" answers judged wrong |",
           "|---|---|---|---|---|---|"]
    for name, cache in caches.items():
        if not cache.get("raw"):
            continue
        ev = evaluate(data, cache, "whole")
        low = ev["low15_true"] if ev else []
        if not low:
            continue
        got = [judged.get(i) for i in low]
        said_no = [im["id"] for im in data["images"]
                   if (v := pair_score(cache, im["id"], im["caption"], "whole")) is not None and v < 0.5]
        no_wrong = sum(1 for i in said_no if judged.get(i) == "wrong")
        no_judged = sum(1 for i in said_no if i in judged)
        out.append(f"| {name} | {got.count('wrong')} | {got.count('unclear')} | {got.count('fine')} "
                   f"| {got.count(None)} | {no_wrong} of {no_judged} judged ({len(said_no)} in all) |")
    return out + [""]


DUP_PERCENTILE = 10  # same-shot pairs below this image cosine percentile are not near-duplicates


def swap_check(work: Path, data: dict, dup_from: str | None) -> list[str]:
    """5b's FG-CLIP 2 bar: does "another image matches this caption better than its own"
    catch a caption that belongs to another image (the `random` pairs, always from another
    shot) without flagging true captions? An image's near-duplicates are set aside, since a
    caption may truly describe them: images whose cosine to it is at least a threshold,
    the 10th percentile of same-shot pairs' cosine in the set the threshold comes from.
    `--dup-from DIR` takes the thresholds another work folder fixed (Warcraft has no shots)."""
    mats = {p.stem.removeprefix("scores-"): p for p in sorted(work.glob("scores-*.npz"))}
    if not mats:
        return []
    ths_path = work / "dup-thresholds.json"
    if dup_from:
        ths = load_json(Path(dup_from) / "dup-thresholds.json", None)
        if ths is None:
            sys.exit(f"no dup-thresholds.json in {dup_from}")
        source = f"fixed on {dup_from}"
    else:
        ths, source = {}, "fixed on this set's same-shot pairs"
    shots = [_shot_of(im["filename"]) for im in data["images"]]
    row = {im["id"]: n for n, im in enumerate(data["images"])}
    swaps = [(row[p["image"]], row[p["from"]]) for p in data["pairs"] if p["kind"] == "random"]
    out = ["Swap check (a caption that belongs to another image), " + source + ":", "",
           "| Method | Near-duplicate cosine | Swaps flagged | True captions flagged |", "|---|---|---|---|"]
    for name, path in mats.items():
        m = np.load(path)
        s, ii = m["image_caption"], m["image_image"]
        n = len(shots)
        if not dup_from:
            same = [ii[a, b] for a in range(n) for b in range(a + 1, n) if shots[a] == shots[b]]
            if not same:
                out.append(f"| {name} | no same-shot pairs to fix it on | — | — |")
                continue
            ths[name] = float(np.percentile(same, DUP_PERCENTILE))
        t = ths.get(name)
        if t is None:
            out.append(f"| {name} | no threshold in --dup-from | — | — |")
            continue
        far = ii < t  # far[i, k]: k is not a near-duplicate of i (an image is its own duplicate)

        def flagged(i: int, c: int) -> bool:
            return bool(np.any(far[i] & (s[:, c] > s[i, c])))

        sw = [flagged(i, c) for i, c in swaps]
        tr = [flagged(i, i) for i in range(n)]
        out.append(f"| {name} | {t:.3f} | {sum(sw)} of {len(sw)} ({sum(sw) / len(sw):.1%}) "
                   f"| {sum(tr)} of {n} ({sum(tr) / n:.1%}) |")
    if not dup_from:
        save_json(ths_path, ths)
    out += ["", "The bar, set before the run: at least 90% of swaps flagged and at most 2% of true "
            "captions, on both datasets.", ""]
    return out


def _review_sheet(work: Path, data: dict, review: dict) -> None:
    """The lowest 15 true captions per method, as one HTML page for the user to judge,
    with every image once and the methods that put it there."""
    by_id = {im["id"]: im for im in data["images"]}
    who: dict[str, list[str]] = {}
    for label, ids in review.items():
        for i in ids:
            who.setdefault(i, []).append(label)
    # One judgement per caption (wrong / fine / unclear), kept in the browser as it is made
    # and exported as judgements.json for `report --judged`, which scores part 3 for every
    # run from it. The method labels are hidden by default so they cannot sway a judgement.
    key = f"ca-review-{data['dataset']}"
    parts = ["<!doctype html><meta charset=utf-8><title>Lowest true captions</title>",
             "<style>body{font:14px sans-serif;max-width:1100px;margin:auto}figure{display:flex;gap:16px;"
             "border-bottom:1px solid #ccc;padding:12px 0}img{width:420px;height:auto}.who{display:none;color:#666}"
             "body.show .who{display:block}label{margin-right:14px}#bar{position:sticky;top:0;background:#fff;"
             "padding:8px 0;border-bottom:2px solid #333}</style>",
             f"<div id=bar><b>{len(who)} captions to review</b> · <span id=done>0</span> judged · "
             "<button onclick=exp()>Export judgements.json</button> "
             "<label><input type=checkbox onchange=\"document.body.classList.toggle('show',this.checked)\">"
             "show which runs listed it</label></div>",
             "<p>For each caption: is it <b>really wrong</b> about the image (a detail that is not there, "
             "a wrong person, colour, side, count, action)? <b>Unclear</b> is for what the image cannot "
             "settle. Vague but not false is <b>fine</b>.</p>"]
    order = sorted(who.items(), key=lambda kv: kv[0])  # a fixed order that says nothing of rank
    for i, labels in order:
        im = by_id[i]
        radios = "".join(f"<label><input type=radio name='{i}' value={v} onchange=save()> {v}</label>"
                         for v in ("wrong", "fine", "unclear"))
        parts.append(f"<figure><img src='{_data_url(image_path(work, im), 640)}'><figcaption>"
                     f"<b>{html.escape(im['filename'])}</b><div class=who>{html.escape(', '.join(labels))}</div>"
                     f"<p>{html.escape(im['caption'])}</p>{radios}</figcaption></figure>")
    parts.append(
        "<script>const K=" + json.dumps(key) + ";const S=JSON.parse(localStorage.getItem(K)||'{}');"
        "for(const [i,v] of Object.entries(S)){const e=document.querySelector(`input[name='${i}'][value=${v}]`);if(e)e.checked=true}"
        "function save(){const o={};document.querySelectorAll('input[type=radio]:checked').forEach(e=>o[e.name]=e.value);"
        "localStorage.setItem(K,JSON.stringify(o));document.getElementById('done').textContent=Object.keys(o).length}"
        "function exp(){save();const a=document.createElement('a');a.href=URL.createObjectURL(new Blob("
        "[localStorage.getItem(K)],{type:'application/json'}));a.download='judgements.json';a.click()}save()</script>")
    (work / "review.html").write_text("\n".join(parts), encoding="utf-8")
    print(f"review sheet: {work / 'review.html'}")


# ── main ───────────────────────────────────────────────────────────────────────


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build")
    b.add_argument("--dataset", required=True)
    b.add_argument("--work", required=True)
    b.add_argument("--edits", type=int, default=100)
    b.add_argument("--provider", help="LLM provider row (by name) that writes the edits; omit to skip edits")
    b.add_argument("--model", help="override the provider's default model")
    b.add_argument("--batch", type=int, default=10)
    b.add_argument("--pace", type=float, default=65.0, help="seconds between batch starts")
    b.add_argument("--provider-db", help="the database holding the provider row, if not --db")
    b.add_argument("--no-dino", action="store_true", help="take images without a DINO vector; no near pairs")

    e = sub.add_parser("export")
    e.add_argument("--work", required=True)
    e.add_argument("--side", type=int, default=768)

    s = sub.add_parser("score")
    s.add_argument("--work", required=True)
    s.add_argument("--method", required=True, choices=["clip", "longclip", "fgclip2-base", "fgclip2-large", "vqa"])
    s.add_argument("--longclip-src")
    s.add_argument("--longclip-weights")
    s.add_argument("--fgclip2-path")
    s.add_argument("--base-url")
    s.add_argument("--model")
    s.add_argument("--thinking", action="store_true", help="vqa: let the model think (a large token budget)")
    s.add_argument("--kinds", nargs="*", choices=KINDS, help="vqa: only these pair kinds")
    s.add_argument("--only-edited", action="store_true", help="vqa: only the images that have an edit")
    s.add_argument("--no-sentences", action="store_true", help="vqa: whole captions only")
    s.add_argument("--image-side", type=int, default=768)
    s.add_argument("--prompt", choices=sorted(VQA_PROMPTS), default="plain", help="vqa: the question's wording")
    s.add_argument("--cap", type=int, help="vqa: max_tokens (default 4096 thinking, 8 not)")
    s.add_argument("--retry-cap", type=int, help="vqa: ask once more with this cap when an answer is cut off")
    s.add_argument("--redo-unanswered", action="store_true", help="vqa: ask again what has no score")
    s.add_argument("--said-no", metavar="CACHE", help="vqa: only the images CACHE said no to (with --only-edited, both)")

    r = sub.add_parser("report")
    r.add_argument("--work", required=True)
    r.add_argument("--review", nargs="*", help="put only these lists on the review page (substring of the label)")
    r.add_argument("--dup-from", help="swap check: take the near-duplicate thresholds this work folder fixed")
    r.add_argument("--judged", help="part 3: the judgements.json exported from review.html")

    args = ap.parse_args()
    {"build": cmd_build, "export": cmd_export, "score": cmd_score, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    main()

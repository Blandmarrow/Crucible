"""Detail finding — offline, read-only measurement harness: **can the app find the images that
show a small detail ("a sword") — by a CLIP text search, and by asking a vision model yes or
no?** Nothing is built into the app until the numbers pass the marks set at the top of this
file. It is modelled on `caption_agreement.py` and reuses its helpers and the app's own yes/no
question (`backend/ml/yes_no_logprobs.py`).

Everything is written to a work folder **outside the repo** (it holds captions and file
paths, which never go in a tracked file; only `report.md`, which holds numbers and detail
phrases alone, is meant to be copied in by hand). The dataset database is opened read-only
and NEVER written. Each step saves as it goes and resumes:

    python -m backend.scripts.look_for pick   --db DB --dataset NAME --captioned-only --name ALIAS --work DIR
    (write DIR/details.json by hand from candidates-ALIAS.md)
    python -m backend.scripts.look_for build  --db DB --dataset NAME --captioned-only --name ALIAS --work DIR
    python -m backend.scripts.look_for rank   --db DB --dataset NAME --captioned-only --name ALIAS --work DIR
    python -m backend.scripts.look_for ask    --name ALIAS --work DIR --base-url URL --model M
    python -m backend.scripts.look_for review --name ALIAS --work DIR --runs "ask-*.json"
    python -m backend.scripts.look_for review --name ALIAS --work DIR --stratified --ref RUN --per-set 25,15,10
    python -m backend.scripts.look_for ask    --name ALIAS --work DIR ... --extra-keys review-ALIAS-keys.txt
    python -m backend.scripts.look_for report --names A B --work DIR --runs "ask-*.json" [--judged J] [--stratified]

`details.json` is a list of `{"key", "phrase", "synonyms", "kind": "captioned"|"uncaptioned",
"label" (optional)}`. A *captioned* detail is one the captions mention, so a caption (or label)
hit is a provisional truth; an *uncaptioned* one is not mentioned there, so only a human
judgement (`review`) is a truth. A judgement always beats the caption.

The yes/no is the app's question read as log-odds from the answer's logprobs, with no
temperature sent. On a 400/422 the request is retried once without the thinking-off fields, and
only if that plain retry goes through are they dropped for the rest of the run, as the app does.
An answer cut off at its token cap is asked once more at `RETRY_CAP_FACTOR` times the cap; one
still cut off is cached as a cut-off and left out of every metric. The API key is read from an environment variable or a provider row and is
never printed.
"""

from __future__ import annotations

import argparse
import glob
import html
import json
import math
import os
import random
import re
import statistics
import sys
import time
from collections import Counter
from fractions import Fraction
from pathlib import Path

from backend.scripts.caption_agreement import (
    _data_url,
    connect_ro,
    load_json,
    save_json,
)

# ── The pass marks ─────────────────────────────────────────────────────────────

CLIP_TOP_FRAC = 0.20         # the share of the ranking a search result page is taken to show
CLIP_RECALL_PASS = 0.90      # a detail passes if the best text form finds this share of its positives
CLIP_DETAIL_SHARE = 0.75     # CLIP passes on a dataset if this share of eligible details pass
CLIP_MIN_POSITIVES = 5       # a detail with fewer positives is too thin to judge
RUN_RECALL_PASS = 0.80       # a yes/no run passes if pooled recall is at least this
RUN_FALSE_YES_MAX = 0.05     # ... and pooled false-yes rate is at most this
TOP_FRACS = (0.05, 0.10, 0.20, 0.50)
RETRY_CAP_FACTOR = 4         # a cut-off answer is asked once more at this many times the cap
TEXT_FORMS = ("bare", "photo")
KINDS = ("captioned", "uncaptioned")

# ── Pure logic ─────────────────────────────────────────────────────────────────


def word_hit(text: str | None, synonyms: list[str]) -> bool:
    """Whole-word, case-insensitive match of any synonym. `re` is fine here: the patterns are
    `re.escape`d literals between word-boundary lookarounds, which cannot backtrack catastrophically."""
    if not text:
        return False
    for syn in synonyms:
        s = syn.strip()
        if s and re.search(r"(?<!\w)" + re.escape(s) + r"(?!\w)", text, re.IGNORECASE):
            return True
    return False


def logodds_to_prob(logodds: float | None) -> float | None:
    """P(yes) from log P(yes) - log P(no); None (unsure, cut off) stays None."""
    if logodds is None:
        return None
    if logodds >= 0:
        return 1.0 / (1.0 + math.exp(-logodds))
    e = math.exp(logodds)  # avoids overflow for a very negative value
    return e / (1.0 + e)


def said_yes(logodds: float | None) -> bool | None:
    """The answer a log-odds stands for, as the app reads it (`caption_check.verdict_of`):
    no if below 0, yes from 0 up; None when unsure."""
    return None if logodds is None else logodds >= 0


def is_cutoff(ans: dict) -> bool:
    """A cached answer that hit its token cap: flagged by this code, or (an older cache) a
    finish of "length"."""
    return bool(ans.get("cutoff")) or ans.get("finish") == "length"


def sample_keys(image_ids: list[str], hit_ids: set[str], n: int, hits_cap: int,
                seed: int, detail_key: str) -> list[str]:
    """The images to ask about for one detail: every hit up to `hits_cap`, then random others
    up to `n` in all. Seeded by (seed, detail) over *sorted* inputs, so the same seed gives
    the same sample whatever order the images came in or the run was resumed in."""
    ids = sorted(set(image_ids))
    hits = [i for i in ids if i in hit_ids]
    others = [i for i in ids if i not in hit_ids]
    rng = random.Random(f"{seed}|{detail_key}")
    rng.shuffle(hits)
    rng.shuffle(others)
    chosen = hits[:min(hits_cap, n)]
    chosen += others[: max(0, n - len(chosen))]
    return sorted(chosen)


def topk_recall(scores: dict[str, float], positives: set[str], frac: float) -> float | None:
    """The share of `positives` among the top `frac` of the ranking (highest score first,
    ties by id); None when no positive is in the ranking."""
    pos = positives & scores.keys()
    if not pos:
        return None
    k = max(1, math.ceil(round(frac * len(scores), 9)))
    top = sorted(scores, key=lambda i: (-scores[i], i))[:k]
    return len(pos & set(top)) / len(pos)


def merge_truth(kind: str, caption_hit: bool | None, label_hit: bool,
                judgement: str | None) -> bool | None:
    """Final truth for one (image, detail): a yes/no judgement wins; "unclear" excludes the
    item (None); otherwise a captioned detail is yes on a caption or label hit and no
    without one; an uncaptioned detail has no truth until judged (None)."""
    if judgement in ("yes", "no"):
        return judgement == "yes"
    if judgement == "unclear":
        return None
    if kind == "uncaptioned":
        return None
    return bool(caption_hit) or bool(label_hit)


def pooled_metrics(items: list[tuple[bool, bool | None]]) -> dict:
    """`items` are (truth, answer) with answer True (yes), False (no) or None (unsure, not
    cut off; cut-offs are removed before this). Recall = positives answered yes / positives;
    an unsure positive is a miss. False-yes rate = negatives answered yes / negatives; an
    unsure negative is not a yes."""
    pos = sum(1 for t, _ in items if t)
    neg = len(items) - pos
    tp = sum(1 for t, a in items if t and a is True)
    fp = sum(1 for t, a in items if not t and a is True)
    return {
        "pos": pos, "neg": neg, "tp": tp, "fp": fp,
        "unsure": sum(1 for _, a in items if a is None),
        "recall": tp / pos if pos else None,
        "false_yes": fp / neg if neg else None,
    }


def clip_ceiling(positives: int, images: int) -> float | None:
    """The most a top-`CLIP_TOP_FRAC` page can recall: k / positives, k = ceil(frac * images)."""
    if not positives or not images:
        return None
    k = max(1, math.ceil(round(CLIP_TOP_FRAC * images, 9)))
    return min(1.0, k / positives)


def clip_verdict(details: list[tuple]) -> tuple[bool | None, int, int]:
    """`details` are (positives, best top-20% recall) or (positives, recall, ceiling). A
    detail is eligible with enough positives, a recall and, when given, a ceiling that can
    reach `CLIP_RECALL_PASS`. Returns (passed, eligible, passing); passed is None when none
    is eligible. The share test is exact (a Fraction), not float."""
    eligible = []
    for t in details:
        n, r = t[0], t[1]
        ceiling = t[2] if len(t) > 2 else None
        if n >= CLIP_MIN_POSITIVES and r is not None and (ceiling is None or ceiling >= CLIP_RECALL_PASS):
            eligible.append(r)
    passing = sum(1 for r in eligible if r >= CLIP_RECALL_PASS)
    if not eligible:
        return None, 0, 0
    return passing >= Fraction(str(CLIP_DETAIL_SHARE)) * len(eligible), len(eligible), passing


def run_verdict(m: dict) -> bool | None:
    if m["recall"] is None or m["false_yes"] is None:
        return None
    return m["recall"] >= RUN_RECALL_PASS and m["false_yes"] <= RUN_FALSE_YES_MAX


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "model"


# ── Candidate nouns for `pick` ──────────────────────────────────────────────────

STOPWORDS = frozenset("""
a about above across after against all also an and any are around as at back be because been
behind being below between both but by can could do does down during each either else even
every for from front further had has have having her here hers him his how if in into is it
its just like made make many may more most much must near next no not of off on one only onto
or other our out over own same she should side so some such than that the their them then
there these they this those through to too top toward towards under until up upon us very was
we were what when where which while who whom why will with within without would you your
image photo picture shows showing shown appears appear seems seem looks look visible scene
background foreground left right center centre middle another which's it's
""".split())


def candidate_counts(captions: list[str]) -> tuple[Counter, Counter]:
    """Document frequencies (one count per caption) of single words and of adjacent
    two-word phrases, neither word a stopword; phrases do not cross punctuation."""
    words: Counter = Counter()
    pairs: Counter = Counter()
    for cap in captions:
        w_seen: set[str] = set()
        p_seen: set[str] = set()
        for chunk in re.split(r"[.,;:!?()\[\]\"\n]+", cap.lower()):
            toks = re.findall(r"[a-z][a-z'-]*", chunk)
            ok = [len(t) >= 3 and t not in STOPWORDS for t in toks]
            for t, good in zip(toks, ok):
                if good:
                    w_seen.add(t)
            for a, b, ga, gb in zip(toks, toks[1:], ok, ok[1:]):
                if ga and gb:
                    p_seen.add(f"{a} {b}")
        words.update(w_seen)
        pairs.update(p_seen)
    return words, pairs


# ── Data access ────────────────────────────────────────────────────────────────


def load_images(db: Path, dataset: str, captioned_only: bool) -> tuple[list[dict], int]:
    """The dataset's images (read-only), with their label names and stored CLIP bytes; rows
    whose file is missing are dropped and counted."""
    con = connect_ro(db)
    try:
        ds = con.execute("select id from datasets where name=?", (dataset,)).fetchone()
        if ds is None:
            sys.exit(f"no dataset named {dataset!r}")
        rows = con.execute(
            "select id, filename, file_path, caption_text, clip_embedding from images "
            "where dataset_id=? "
            + ("and caption_text is not null and trim(caption_text) != '' " if captioned_only else "")
            + "order by filename",
            (ds[0],),
        ).fetchall()
        labels: dict[str, set[str]] = {}
        for image_id, name in con.execute(
            "select il.image_id, l.name from image_labels il join labels l on l.id = il.label_id"
        ):
            labels.setdefault(image_id, set()).add(name.strip().lower())
    finally:
        con.close()
    images, missing = [], 0
    for image_id, filename, path, caption, emb in rows:
        if not path or not Path(path).is_file():
            missing += 1
            continue
        images.append({"id": image_id, "filename": filename, "path": path,
                       "caption": caption or "", "clip": emb, "labels": labels.get(image_id, set())})
    return images, missing


def load_details(work: Path) -> list[dict]:
    path = work / "details.json"
    if not path.is_file():
        sys.exit(f"no {path}: write it by hand after `pick` (see the module docstring)")
    details = json.loads(path.read_text(encoding="utf-8"))
    seen = set()
    for d in details:
        if not d.get("key") or not d.get("phrase"):
            sys.exit(f"a detail needs a key and a phrase: {d}")
        if d["key"] in seen:
            sys.exit(f"duplicate detail key {d['key']!r}")
        seen.add(d["key"])
        if d.get("kind") not in KINDS:
            sys.exit(f"detail {d['key']!r}: kind must be one of {KINDS}")
        d.setdefault("synonyms", [])
    return details


def load_set(work: Path, name: str) -> dict:
    path = work / f"set-{name}.json"
    data = load_json(path, None)
    if data is None:
        sys.exit(f"no {path}: run `build` first")
    return data


def pair_key(image_id: str, detail_key: str) -> str:
    return f"{image_id}|{detail_key}"


# ── pick ───────────────────────────────────────────────────────────────────────


def cmd_pick(args) -> None:
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    images, missing = load_images(Path(args.db), args.dataset, args.captioned_only)
    words, pairs = candidate_counts([im["caption"] for im in images if im["caption"].strip()])
    n = max(1, len(images))
    lines = [f"# Candidate details for {args.name}", "",
             f"{len(images)} images ({missing} dropped: file missing). Counts are images whose "
             "caption mentions the phrase; use them to choose details with a clear visual "
             "form, then write `details.json`.", ""]
    for title, counter in (("Words", words), ("Two-word phrases", pairs)):
        lines += [f"## {title}", "", "| phrase | images | share |", "|---|---:|---:|"]
        lines += [f"| {p} | {c} | {c / n:.1%} |" for p, c in counter.most_common(args.top)]
        lines.append("")
    out = work / f"candidates-{args.name}.md"
    out.write_text("\n".join(lines), encoding="utf-8", newline="")
    print(f"wrote {out}")


# ── build ──────────────────────────────────────────────────────────────────────


def build_set(images: list[dict], details: list[dict]) -> list[dict]:
    out = []
    for im in images:
        hits = {}
        for d in details:
            label = (d.get("label") or "").strip().lower()
            hits[d["key"]] = {
                "caption_hit": word_hit(im["caption"], d["synonyms"]) if d["kind"] == "captioned" else None,
                "label_hit": bool(label) and label in im["labels"],
            }
        out.append({"id": im["id"], "file_path": im["path"], "hits": hits})
    return out


def cmd_build(args) -> None:
    work = Path(args.work)
    details = load_details(work)
    images, missing = load_images(Path(args.db), args.dataset, args.captioned_only)
    all_labels = {x for im in images for x in im["labels"]}
    for d in details:
        if d.get("label") and d["label"].strip().lower() not in all_labels:
            print(f"note: no image of this set carries the label {d['label']!r} (detail {d['key']})")
    rows = build_set(images, details)
    data = {"name": args.name, "dataset": args.dataset, "captioned_only": bool(args.captioned_only),
            "missing_files": missing, "details": details, "images": rows}
    save_json(work / f"set-{args.name}.json", data)
    print(f"{len(rows)} images ({missing} dropped: file missing)")
    for d in details:
        c = sum(1 for r in rows if r["hits"][d["key"]]["caption_hit"])
        lab = sum(1 for r in rows if r["hits"][d["key"]]["label_hit"])
        print(f"  {d['key']}: caption hits {c if d['kind'] == 'captioned' else '-'}, label hits {lab}")


# ── rank ───────────────────────────────────────────────────────────────────────


def text_for(form: str, phrase: str) -> str:
    return phrase if form == "bare" else "a photo of " + phrase


def cmd_rank(args) -> None:
    import numpy as np
    import torch

    work = Path(args.work)
    data = load_set(work, args.name)
    details = data["details"]
    wanted = {r["id"] for r in data["images"]}
    dataset = data.get("dataset") or args.dataset
    captioned_only = data.get("captioned_only", args.captioned_only)
    if dataset != args.dataset or bool(captioned_only) != bool(args.captioned_only):
        print(f"warning: the command line says dataset {args.dataset!r}, captioned-only "
              f"{bool(args.captioned_only)}; the set was built with {dataset!r}, {bool(captioned_only)}: using the set's")
    images = [im for im in load_images(Path(args.db), dataset, bool(captioned_only))[0] if im["id"] in wanted]

    def parity(vec):  # what a stored vector is: normalised, float16
        vec = vec / np.linalg.norm(vec, axis=-1, keepdims=True)
        return vec.astype(np.float16).astype(np.float32)

    vecs: dict[str, np.ndarray] = {}
    source: dict[str, str] = {}
    for im in images:
        if im["clip"] is not None and len(im["clip"]) == 768 * 2:
            vecs[im["id"]] = np.frombuffer(im["clip"], np.float16).astype(np.float32)
            source[im["id"]] = "stored"

    device = "cuda" if torch.cuda.is_available() else "cpu"
    from backend.ml.aesthetic_scorer import build_clip_vit_l14, prepare_clip
    model, preprocess = build_clip_vit_l14()
    model = model.to(device)

    # Computed vectors are kept in the work folder so a rerun does not redo them.
    cache_path = work / f"clip-computed-{args.name}.npz"
    if cache_path.is_file():
        with np.load(cache_path) as z:
            for i, v in zip(z["ids"].tolist(), z["vecs"]):
                if i in wanted and i not in vecs:
                    vecs[i] = v.astype(np.float32)
                    source[i] = "computed"
    todo = [im for im in images if im["id"] not in vecs]
    failed = 0

    def save_computed() -> None:
        done = sorted(i for i, s in source.items() if s == "computed")
        if done:
            np.savez(cache_path, ids=np.array(done), vecs=np.stack([vecs[i] for i in done]))
    print(f"rank: {len(vecs)} vectors ready ({sum(1 for s in source.values() if s == 'stored')} stored), "
          f"{len(todo)} to compute on {device}", flush=True)
    for start in range(0, len(todo), args.batch):
        chunk = todo[start:start + args.batch]
        tensors, ok = [], []
        for im in chunk:
            try:
                tensors.append(prepare_clip(im["path"], preprocess))
                ok.append(im["id"])
            except Exception as exc:  # an unreadable file is skipped and counted
                failed += 1
                print(f"  skipped an unreadable image: {type(exc).__name__}", flush=True)
        if not tensors:
            continue
        with torch.no_grad():
            feats = model.encode_image(torch.cat(tensors).to(device)).float().cpu().numpy()
        for i, v in zip(ok, parity(feats)):
            vecs[i] = v
            source[i] = "computed"
        print(f"  computed {min(start + args.batch, len(todo))}/{len(todo)}", flush=True)
        if (start // args.batch + 1) % 10 == 0:
            save_computed()
    computed = sorted(i for i, s in source.items() if s == "computed")
    save_computed()

    import open_clip
    tokenizer = open_clip.get_tokenizer("ViT-L-14")
    texts = [(d["key"], form, text_for(form, d["phrase"])) for d in details for form in TEXT_FORMS]
    with torch.no_grad():
        tf = model.encode_text(tokenizer([t for _, _, t in texts]).to(device)).float().cpu().numpy()
    tf = parity(tf)
    ids = sorted(vecs)
    mat = np.stack([vecs[i] for i in ids])
    sims = mat @ tf.T
    scores: dict = {d["key"]: {f: {} for f in TEXT_FORMS} for d in details}
    for col, (key, form, _) in enumerate(texts):
        scores[key][form] = {i: float(sims[row, col]) for row, i in enumerate(ids)}
    meta = {"name": args.name, "images": len(ids), "stored": sum(1 for i in ids if source[i] == "stored"),
            "computed": len(computed), "failed": failed, "device": device}
    save_json(work / f"rank-{args.name}.json", {"meta": meta, "source": source, "scores": scores})
    print(f"wrote rank-{args.name}.json: {meta}")


# ── ask ────────────────────────────────────────────────────────────────────────


def ask_one(client, model: str, url: str, text: str, *, thinking: bool, retry_cap: int | None,
            state: dict) -> dict:
    """One yes/no question. `state["extra"]` holds the thinking-off fields. On a 400/422 with
    them set the request is sent once more without them; only if that plain request goes
    through are they dropped for the rest of the run (`state["extra"] = None`, `state["fallback"]`),
    as the app does; if it fails too the error is raised and the fields stay. No temperature
    is sent. An answer cut off at its cap is asked once more at `RETRY_CAP_FACTOR` times the
    cap (thinking: `retry_cap` if given); one still cut off comes back with `cutoff` True and
    no log-odds."""
    from backend.ml import yes_no_logprobs as yn

    def create(cap: int):
        def send(extra):
            return client.chat.completions.create(
                model=model, messages=yn.messages(url, text), max_tokens=cap,
                logprobs=True, top_logprobs=20, extra_body=extra or None)

        extra = state["extra"]
        try:
            return send(extra)
        except Exception as exc:
            if getattr(exc, "status_code", None) in (400, 422) and extra:
                res = send(None)  # a failure here is the real error: raised, fields kept
                state["extra"] = None
                state["fallback"] = True
                return res
            raise

    cap = yn.CAP_THINKING if thinking else yn.CAP_OFF
    t0 = time.time()
    res = yn.read_yes_no(create(cap).choices[0])
    retried = False
    if res.finish == "length":
        retried = True
        res = yn.read_yes_no(create((retry_cap or cap * RETRY_CAP_FACTOR) if thinking
                                    else cap * RETRY_CAP_FACTOR).choices[0])
    cutoff = res.finish == "length"
    return {"logodds": None if cutoff else res.logodds, "answer": res.answer, "finish": res.finish,
            "seconds": round(time.time() - t0, 2), "retried": retried, "cutoff": cutoff}


def make_client(args):
    from openai import OpenAI

    if args.provider:
        from backend.scripts.caption_agreement import _llm_client
        client, default_model = _llm_client(Path(args.provider_db or sys.exit("--provider needs --provider-db")),
                                            args.provider)
        return client, args.model or default_model
    if not (args.base_url and args.model):
        sys.exit("ask needs --base-url and --model (or --provider and --provider-db)")
    key = os.environ.get(args.api_key_env, "") if args.api_key_env else ""
    return OpenAI(base_url=args.base_url, api_key=key or "no-key", timeout=900, max_retries=0), args.model


def plan_questions(data: dict, sample: int | None, hits_cap: int, seed: int) -> list[tuple[str, str]]:
    """The (image id, detail key) pairs a run asks, in a fixed order (image, then detail)."""
    ids = [r["id"] for r in data["images"]]
    wanted: set[tuple[str, str]] = set()
    for d in data["details"]:
        key = d["key"]
        if sample is None:
            chosen = ids
        else:
            hit_ids = {r["id"] for r in data["images"]
                       if r["hits"][key]["caption_hit"] or r["hits"][key]["label_hit"]}
            chosen = sample_keys(ids, hit_ids, sample, hits_cap, seed, key)
        wanted.update((i, key) for i in chosen)
    return sorted(wanted)


def read_extra_keys(path: Path, data: dict) -> tuple[list[tuple[str, str]], int]:
    """The pairs listed in a keys file (`imageid|detailkey` per line; blank lines ignored) whose
    image and detail are both in the set, and how many lines were skipped for not being."""
    images = {r["id"] for r in data["images"]}
    details = {d["key"] for d in data["details"]}
    pairs: list[tuple[str, str]] = []
    skipped = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        image_id, _, key = line.partition("|")
        if image_id in images and key in details:
            pairs.append((image_id, key))
        else:
            skipped += 1
    return pairs, skipped


def merge_extra(planned: list[tuple[str, str]], extra: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The planned questions plus the extra pairs, de-duplicated, in the planner's fixed order."""
    return sorted(set(planned) | set(extra))


def fmt_secs(s: float) -> str:
    h, rem = divmod(int(s), 3600)
    return f"{h}h{rem // 60:02d}m" if h else f"{rem // 60}m{rem % 60:02d}s"


RESUME_KEYS = ("image_side", "sample", "hits_cap", "seed", "thinking")  # retry_cap may differ


def meta_clash(old: dict, new: dict) -> str:
    """The settings a resumed cache was made under that differ from this run's ('' if none
    or the cache is new)."""
    if not old:
        return ""
    return ", ".join(f"{k}: {old.get(k)!r} in the cache, {new.get(k)!r} now"
                     for k in RESUME_KEYS if old.get(k) != new.get(k))


def cmd_ask(args) -> None:
    from backend.ml import yes_no_logprobs as yn

    work = Path(args.work)
    data = load_set(work, args.name)
    client, model = make_client(args)
    mode = "think" if args.thinking else "nothink"
    cache_path = work / f"ask-{args.name}-{slug(model)}-{mode}.json"
    cache = load_json(cache_path, {"meta": {}, "answers": {}})
    old_meta = cache.get("meta") or {}
    cache["meta"] = {"name": args.name, "model": model, "thinking": bool(args.thinking),
                     "image_side": args.image_side, "retry_cap": args.retry_cap,
                     "sample": args.sample, "hits_cap": args.hits_cap, "seed": args.seed,
                     "question": yn.QUESTION}
    # --extra-keys is not a setting (it is not in RESUME_KEYS): only its file name is recorded.
    extra_file = getattr(args, "extra_keys", None)
    used = list(old_meta.get("extra_keys") or [])
    if extra_file and Path(extra_file).name not in used:
        used.append(Path(extra_file).name)
    if used:
        cache["meta"]["extra_keys"] = used
    clash = meta_clash(old_meta, cache["meta"])
    if clash and not args.force_meta:
        sys.exit(f"{cache_path.name} was made with different settings ({clash}); answers made under "
                 "two settings must not mix. Use another --work folder or settings that match, or "
                 "pass --force-meta to resume anyway.")
    dropped_before = bool(old_meta.get("thinking_off_dropped"))
    path_of = {r["id"]: r["file_path"] for r in data["images"]}
    phrase_of = {d["key"]: d["phrase"] for d in data["details"]}
    planned = plan_questions(data, args.sample, args.hits_cap, args.seed)
    if extra_file:
        extra, skipped = read_extra_keys(Path(extra_file), data)
        before = len(planned)
        planned = merge_extra(planned, extra)
        print(f"extra keys: {len(extra)} usable, {skipped} skipped (image or detail not in the set), "
              f"{len(planned) - before} not already planned", flush=True)
    todo = [(i, k) for i, k in planned
            if pair_key(i, k) not in cache["answers"]
            or (args.redo_unsure and cache["answers"][pair_key(i, k)].get("logodds") is None)]
    print(f"ask: {len(planned)} planned, {len(planned) - len(todo)} cached, {len(todo)} to ask", flush=True)

    state = {"extra": None if args.thinking else dict(yn.THINKING_OFF), "fallback": False}
    new: list[dict] = []
    url_id, url = None, ""
    try:
        for image_id, key in todo:
            if args.limit is not None and len(new) >= args.limit:
                break
            try:
                if image_id != url_id:
                    url, url_id = _data_url(path_of[image_id], args.image_side), image_id
                res = ask_one(client, model, url, phrase_of[key], thinking=args.thinking,
                              retry_cap=args.retry_cap, state=state)
            except Exception as exc:  # left uncached, so a rerun asks it again
                print(f"  error: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
                continue
            cache["answers"][pair_key(image_id, key)] = res
            new.append(res)
            if len(new) % 20 == 0:
                cache["meta"]["thinking_off_dropped"] = state["fallback"] or dropped_before
                save_json(cache_path, cache)
                print(f"  {len(new)} asked", flush=True)
    finally:
        cache["meta"]["thinking_off_dropped"] = state["fallback"] or dropped_before
        save_json(cache_path, cache)
    secs = [r["seconds"] for r in new]
    unsure = sum(1 for r in new if r["logodds"] is None)
    cut = sum(1 for r in new if r.get("cutoff"))
    print(f"asked {len(new)}; unsure {unsure} (of which cut off {cut}); cache {cache_path.name}")
    if state["fallback"]:
        print("note: the server refused the thinking-off fields; they were dropped for this run")
    if secs:
        left = len(todo) - len(new)
        print(f"seconds: median {statistics.median(secs):.2f}, mean {statistics.fmean(secs):.2f}; "
              f"estimate for the {left} remaining: {fmt_secs(left * statistics.fmean(secs))}")


# ── review ─────────────────────────────────────────────────────────────────────


def expand_runs(patterns: list[str], work: Path) -> list[str]:
    """`--runs` entries as file paths: a path that exists stays as given; otherwise a glob (or
    a bare file name, with or without `.json`) is looked up relative to `work` (an absolute
    pattern is globbed as is). A pattern that matches nothing is an error."""
    out: list[str] = []
    for pat in patterns:
        if Path(pat).exists():
            out.append(pat)
            continue
        base = pat if Path(pat).is_absolute() else str(work / pat)
        found = sorted(glob.glob(base)) or sorted(glob.glob(base + ".json"))
        if not found:
            sys.exit(f"--runs {pat!r} matches no file (looked in {work})")
        out += [f for f in found if f not in out]
    return out


def load_runs(paths: list[str], name: str | None = None) -> list[dict]:
    runs = []
    for p in paths:
        run = load_json(Path(p), None)
        if run is None or "answers" not in run:
            sys.exit(f"{p} is not an ask cache")
        if name is None or run["meta"].get("name") == name:
            run["file"] = Path(p).name
            runs.append(run)
    return runs


def run_label(run: dict) -> str:
    """Model, mode and the cache file's name, so two runs never share a label."""
    m = run["meta"]
    label = f"{m['model']} ({'thinking' if m['thinking'] else 'no thinking'})"
    return f"{label} [{run['file']}]" if run.get("file") else label


def _votes(runs: list[dict], image_id: str, key: str) -> list[bool]:
    """The yes/no answers the runs gave one pair; unsure and cut-off answers say nothing."""
    out = []
    for run in runs:
        a = run["answers"].get(pair_key(image_id, key))
        if a is not None and not is_cutoff(a) and said_yes(a["logodds"]) is not None:
            out.append(said_yes(a["logodds"]))
    return out


def review_plan(data: dict, runs: list[dict], audit: int, uncaptioned_noes: int, seed: int,
                audit_yes: int = 0) -> dict:
    """What a human judges, and why. Per detail, de-duplicated across runs.
    Captioned: every disagreement of any answering run with the caption/label truth
    (`disagree`), `audit` random pairs every answering run and the caption call no
    (`audit_no`), `audit_yes` random pairs they all call yes (`audit_yes`). Uncaptioned: every
    model yes (`unc_yes`), plus `uncaptioned_noes` random pairs no run called yes (`unc_no`).
    Returns {"items": {key: [image ids]}, "buckets": {pair key: bucket}, "populations":
    {key: {agreed_no, agreed_yes, unc_yes, unc_no}}} (the sizes the samples were drawn from).
    Pairs whose image or detail is not in the set are skipped."""
    hits = {r["id"]: r["hits"] for r in data["images"]}
    items: dict[str, list[str]] = {}
    buckets: dict[str, str] = {}
    pops: dict[str, dict[str, int]] = {}
    for d in data["details"]:
        key = d["key"]
        asked = sorted({i for run in runs for i, k in (x.split("|", 1) for x in run["answers"] if "|" in x)
                        if k == key and i in hits and key in hits[i]})
        disagree: list[str] = []
        agreed_no: list[str] = []
        agreed_yes: list[str] = []
        unc_yes: list[str] = []
        unc_no: list[str] = []
        for image_id in asked:
            votes = _votes(runs, image_id, key)
            if not votes:
                continue
            h = hits[image_id][key]
            if d["kind"] == "captioned":
                truth = bool(h["caption_hit"]) or bool(h["label_hit"])
                if any(v != truth for v in votes):
                    disagree.append(image_id)
                elif truth:
                    agreed_yes.append(image_id)
                else:
                    agreed_no.append(image_id)
            elif any(votes):
                unc_yes.append(image_id)
            else:
                unc_no.append(image_id)
        pops[key] = {"agreed_no": len(agreed_no), "agreed_yes": len(agreed_yes),
                     "unc_yes": len(unc_yes), "unc_no": len(unc_no)}

        def draw(pool: list[str], n: int, tag: str) -> list[str]:
            pool = sorted(pool)
            random.Random(f"{seed}|{tag}|{key}").shuffle(pool)
            return pool[:n]

        picks = [("disagree", disagree), ("unc_yes", unc_yes),
                 ("audit_no", draw(agreed_no, audit, "review")),
                 ("audit_yes", draw(agreed_yes, audit_yes, "review-yes")),
                 ("unc_no", draw(unc_no, uncaptioned_noes, "review"))]
        chosen: set[str] = set()
        for bucket, ids in picks:  # disagree is first, so it wins a pair that is in several
            for i in ids:
                if i not in chosen:
                    chosen.add(i)
                    buckets[pair_key(i, key)] = bucket
        items[key] = sorted(chosen)
    return {"items": items, "buckets": buckets, "populations": pops}


def review_items(data: dict, runs: list[dict], audit: int, uncaptioned_noes: int,
                 seed: int, audit_yes: int = 0) -> dict[str, list[str]]:
    """The (image, detail) pairs for a human to judge, per detail key (see `review_plan`)."""
    return review_plan(data, runs, audit, uncaptioned_noes, seed, audit_yes)["items"]


REVIEW_JS = """
const K=%s;const S=Object.assign({},JSON.parse(localStorage.getItem(K)||'{}'));
document.querySelectorAll('input[type=radio]').forEach(e=>{if(S[e.name]===e.value)e.checked=true});
function save(){const o=Object.assign({},S,JSON.parse(localStorage.getItem(K)||'{}'));
document.querySelectorAll('input[type=radio]:checked').forEach(e=>o[e.name]=e.value);
Object.assign(S,o);localStorage.setItem(K,JSON.stringify(o));document.getElementById('done').textContent=Object.keys(o).length}
function exp(){save();const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(
[localStorage.getItem(K)],{type:'application/json'}));a.download='judgements.json';a.click()}
save()
"""


def write_review_page(work: Path, name: str, seed: int, cards: list[tuple[str, str]],
                      phrase_of: dict, path_of: dict) -> Path:
    """The review sheet for `cards` ((image id, detail key) pairs): a fixed hashed order, so
    position says nothing of which run, truth or stratum raised a pair; the page's script keeps
    earlier judgements."""
    total = len(cards)
    cards = sorted(cards, key=lambda c: (hash_order(seed, c[0], c[1])))
    storage = f"lf-review|{work.resolve().as_posix()}|{name}"
    parts = ["<!doctype html><meta charset=utf-8><title>Is the detail in the image?</title>",
             "<style>body{font:14px sans-serif;max-width:900px;margin:auto}figure{display:flex;gap:16px;"
             "border-bottom:1px solid #ccc;padding:12px 0;margin:0}img{width:512px;max-width:60vw;height:auto}"
             "label{margin-right:14px}#bar{position:sticky;top:0;background:#fff;padding:8px 0;"
             "border-bottom:2px solid #333}</style>",
             f"<div id=bar><b>{total} to judge</b> · <span id=done>0</span> judged · "
             "<button onclick=exp()>Export judgements.json</button></div>",
             "<p>For each image: does it show the detail named? <b>Unclear</b> is for what the image "
             "cannot settle.</p>"]
    for image_id, key in cards:
        pname = pair_key(image_id, key)
        radios = "".join(f"<label><input type=radio name='{html.escape(pname)}' value={v} onchange=save()> {v}</label>"
                         for v in ("yes", "no", "unclear"))
        parts.append(f"<figure><img loading=lazy src='{_data_url(path_of[image_id], 512)}'><figcaption>"
                     f"<p>Does this image show: <b>{html.escape(phrase_of[key])}</b>?</p>{radios}</figcaption></figure>")
    parts.append("<script>" + REVIEW_JS % json.dumps(storage) + "</script>")
    out = work / f"review-{name}.html"
    out.write_text("\n".join(parts), encoding="utf-8", newline="")
    return out


def cmd_review(args) -> None:
    work = Path(args.work)
    data = load_set(work, args.name)
    if getattr(args, "stratified", False):
        return cmd_review_stratified(args, work, data)
    if not args.runs:
        sys.exit("review needs --runs (or --stratified with --ref)")
    runs = load_runs(expand_runs(args.runs, work), args.name)
    if not runs:
        sys.exit(f"none of the --runs files is a run for {args.name!r}")
    plan = review_plan(data, runs, args.audit, args.uncaptioned_noes, args.seed, args.audit_yes)
    phrase_of = {d["key"]: d["phrase"] for d in data["details"]}
    path_of = {r["id"]: r["file_path"] for r in data["images"]}
    cards = []
    for key, ids in plan["items"].items():
        here = [(i, key) for i in ids if Path(path_of[i]).is_file()]  # a missing file gets no card
        print(f"  {phrase_of[key]}: {len(here)}")
        cards += here
    total = len(cards)
    print(f"total: {total} items")
    if total > args.max_items and not args.force:
        sys.exit(f"{total} items is over --max-items {args.max_items}; lower --audit/--audit-yes/"
                 "--uncaptioned-noes or pass --force")
    out = write_review_page(work, args.name, args.seed, cards, phrase_of, path_of)
    # Which bucket each pair came from: for the report's weighting, not for the reviewer.
    written = {pair_key(i, k) for i, k in cards}
    save_json(work / f"review-{args.name}-items.json",
              {"buckets": {k: b for k, b in plan["buckets"].items() if k in written},
               "populations": plan["populations"]})
    print(f"review sheet: {out}")
    print(f"bucket file (do not show to the reviewer): review-{args.name}-items.json")


# ── stratified review: judge a random sample per stratum, scale the rates up ────

STRATA = ("AY", "AN", "YN", "NY", "UY")
SAMPLED_STRATA = ("YN", "NY", "UY")       # the strata a human judges; AY and AN are assumed right
POP_KEYS = STRATA + ("ref_unsure",)


def assign_strata(data: dict, ref_run: dict) -> dict[str, str]:
    """Pair key -> stratum, from the reference run's answers and the caption/label truth.
    Captioned: AY (ref yes, truth yes), YN (ref yes, truth no), NY (ref no, truth yes), AN (ref
    no, truth no). Uncaptioned: UY (ref yes); its no answers are in no stratum and are absent
    here. A pair the reference cut off or left unsure is `ref_unsure`. Pairs whose image or
    detail is not in the set, or that the reference did not answer, are absent."""
    kind = {d["key"]: d["kind"] for d in data["details"]}
    hits = {r["id"]: r["hits"] for r in data["images"]}
    out: dict[str, str] = {}
    for k, ans in ref_run["answers"].items():
        if "|" not in k:
            continue
        image_id, key = k.split("|", 1)
        if key not in kind or image_id not in hits or key not in hits[image_id]:
            continue
        yes = None if is_cutoff(ans) else said_yes(ans.get("logodds"))
        if yes is None:
            out[k] = "ref_unsure"
            continue
        h = hits[image_id][key]
        if kind[key] == "captioned":
            truth = bool(h["caption_hit"]) or bool(h["label_hit"])
            out[k] = ("AY" if truth else "YN") if yes else ("NY" if truth else "AN")
        elif yes:
            out[k] = "UY"
    return out


def strata_populations(data: dict, strata: dict[str, str]) -> dict:
    """{"overall": {stratum: count}, "per_detail": {detail key: {stratum: count}}}, with
    `ref_unsure` as a stratum of its own."""
    per = {d["key"]: dict.fromkeys(POP_KEYS, 0) for d in data["details"]}
    for pk, s in strata.items():
        per[pk.split("|", 1)[1]][s] += 1
    overall = {s: sum(p[s] for p in per.values()) for s in POP_KEYS}
    return {"overall": overall, "per_detail": per}


def parse_per_set(text: str) -> tuple[int, int, int]:
    try:
        parts = [int(x) for x in text.split(",")]
    except ValueError:
        parts = []
    if len(parts) != 3 or any(n < 0 for n in parts):
        sys.exit(f"--per-set must be three counts for YN,NY,UY, like 25,15,10 (got {text!r})")
    return parts[0], parts[1], parts[2]


def stratified_sample(strata: dict[str, str], per_set: tuple[int, int, int], seed: int,
                      eligible: set[str] | None = None) -> dict[str, str]:
    """A seeded uniform draw per stratum over all its pairs (all details together): `per_set`
    pairs from YN, NY and UY (fewer if the stratum is smaller). Sorted before the shuffle, so
    the same seed gives the same sample whatever order the answers came in. `eligible` limits
    the pool (a pair whose image file is missing cannot be shown)."""
    out: dict[str, str] = {}
    for stratum, n in zip(SAMPLED_STRATA, per_set):
        pool = sorted(pk for pk, s in strata.items()
                      if s == stratum and (eligible is None or pk in eligible))
        random.Random(f"{seed}|strata|{stratum}").shuffle(pool)
        out.update((pk, stratum) for pk in pool[:n])
    return out


def cmd_review_stratified(args, work: Path, data: dict) -> None:
    if not args.ref:
        sys.exit("review --stratified needs --ref (the reference run)")
    files = expand_runs([args.ref], work)
    if len(files) != 1:
        sys.exit(f"--ref {args.ref!r} must match exactly one run file, it matches {len(files)}")
    refs = load_runs(files, args.name)
    if not refs:
        sys.exit(f"--ref {args.ref!r} is not a run for {args.name!r}")
    ref = refs[0]
    per_set = parse_per_set(args.per_set)
    strata = assign_strata(data, ref)
    pops = strata_populations(data, strata)
    phrase_of = {d["key"]: d["phrase"] for d in data["details"]}
    path_of = {r["id"]: r["file_path"] for r in data["images"]}
    eligible = {pk for pk in strata if Path(path_of[pk.split("|", 1)[0]]).is_file()}
    sampled = stratified_sample(strata, per_set, args.seed, eligible)
    print("populations: " + ", ".join(f"{s} {pops['overall'][s]}" for s in POP_KEYS))
    for s in SAMPLED_STRATA:
        print(f"  {s}: {sum(1 for v in sampled.values() if v == s)} sampled")
    total = len(sampled)
    print(f"total: {total} items")
    if total > args.max_items and not args.force:
        sys.exit(f"{total} items is over --max-items {args.max_items}; lower --per-set or pass --force")
    cards = [tuple(pk.split("|", 1)) for pk in sampled]
    out = write_review_page(work, args.name, args.seed, cards, phrase_of, path_of)
    save_json(work / f"review-{args.name}-strata.json",
              {"ref": ref["file"], "seed": args.seed, "per_set": list(per_set),
               "sampled": dict(sorted(sampled.items())), "populations": pops})
    keys_path = work / f"review-{args.name}-keys.txt"
    keys_path.write_text("".join(f"{pk}\n" for pk in sorted(sampled)), encoding="utf-8", newline="")
    print(f"review sheet: {out}")
    print(f"strata file (do not show to the reviewer): review-{args.name}-strata.json")
    print(f"sampled keys (for `ask --extra-keys`): {keys_path.name}")


def hash_order(seed: int, image_id: str, key: str) -> str:
    import hashlib
    return hashlib.sha1(f"{seed}|{image_id}|{key}".encode()).hexdigest()


# ── report ─────────────────────────────────────────────────────────────────────


def truth_table(data: dict, judged: dict[str, str]) -> dict[str, dict[str, bool | None]]:
    """detail key -> image id -> final truth (None = excluded)."""
    kind = {d["key"]: d["kind"] for d in data["details"]}
    out: dict[str, dict[str, bool | None]] = {d["key"]: {} for d in data["details"]}
    for r in data["images"]:
        for key, h in r["hits"].items():
            if key not in kind:
                continue
            out[key][r["id"]] = merge_truth(kind[key], h["caption_hit"], h["label_hit"],
                                            judged.get(pair_key(r["id"], key)))
    return out


def score_run(data: dict, truth: dict, run: dict, only_keys: set[str] | None = None) -> dict:
    """Per-detail metrics of one run over the pairs it answered (and, if given, only the
    pairs in `only_keys`) that have a truth; pairs whose image or detail is not in the set are
    skipped. A cut-off answer is neither hit nor miss: it is left out and counted in
    `cutoff`. `pooled` covers the captioned details only."""
    per: dict[str, list] = {d["key"]: [] for d in data["details"]}
    cut: dict[str, int] = {d["key"]: 0 for d in data["details"]}
    secs = []
    for k, ans in run["answers"].items():
        if only_keys is not None and k not in only_keys:
            continue
        if "|" not in k:
            continue
        image_id, key = k.split("|", 1)
        if key not in per:
            continue
        t = truth.get(key, {}).get(image_id)
        if t is None:
            continue
        secs.append(ans["seconds"])
        if is_cutoff(ans):
            cut[key] += 1
            continue
        per[key].append((t, said_yes(ans["logodds"])))
    capt = [d["key"] for d in data["details"] if d["kind"] == "captioned"]
    pooled = pooled_metrics([x for key in capt for x in per[key]])
    pooled["cutoff"] = sum(cut[key] for key in capt)
    return {"per": {k: {**pooled_metrics(v), "cutoff": cut[k]} for k, v in per.items()}, "pooled": pooled,
            "median_s": statistics.median(secs) if secs else None}


def audit_stats(data: dict, items_file: dict, judged: dict[str, str]) -> dict[str, dict]:
    """Per captioned detail, what the judgements of the audited agreed pairs say: of the
    agreed-no audits, how many were judged yes (hidden positives); of the agreed-yes audits,
    how many were judged no (false truths). `unclear` and unjudged audits count as neither."""
    out = {}
    buckets = items_file.get("buckets", {})
    for d in data["details"]:
        if d["kind"] != "captioned":
            continue
        key = d["key"]
        s = {"no_judged": 0, "no_yes": 0, "yes_judged": 0, "yes_no": 0,
             "pop_no": items_file.get("populations", {}).get(key, {}).get("agreed_no", 0),
             "pop_yes": items_file.get("populations", {}).get(key, {}).get("agreed_yes", 0)}
        for pk, bucket in buckets.items():
            if pk.split("|", 1)[-1] != key or judged.get(pk) not in ("yes", "no"):
                continue
            if bucket == "audit_no":
                s["no_judged"] += 1
                s["no_yes"] += judged[pk] == "yes"
            elif bucket == "audit_yes":
                s["yes_judged"] += 1
                s["yes_no"] += judged[pk] == "no"
        out[key] = s
    return out


def adjusted_recall(tp: int, pos: int, audits: dict[str, dict]) -> tuple[float | None, float]:
    """Pooled recall corrected by the audits, per detail, over the pairs nobody judged (the
    judged ones already carry their judgement in `tp` and `pos`):
    - hidden positives = hidden-positive rate x the unjudged agreed-no pairs; the model said
      no to them, so they join the positives and not the hits;
    - false truths = false-truth rate x the unjudged agreed-yes pairs; the model said yes and
      the caption agreed, so they leave both the hits and the positives.
    A detail with no judged audit on a side adds nothing on that side. Returns
    (adjusted recall, hidden positives)."""
    hidden = sum(a["no_yes"] / a["no_judged"] * max(0, a["pop_no"] - a["no_judged"])
                 for a in audits.values() if a["no_judged"])
    false_truth = sum(a["yes_no"] / a["yes_judged"] * max(0, a["pop_yes"] - a["yes_judged"])
                      for a in audits.values() if a.get("yes_judged"))
    denom = pos - false_truth + hidden
    return ((tp - false_truth) / denom if denom > 0 else None), hidden


def estimate_uncaptioned(pop_yes: int, yes_judged_yes: int, yes_judged: int,
                         pop_quiet: int, quiet_judged_yes: int, quiet_judged: int) -> dict:
    """Estimates for a detail no caption names, from judged samples. precision = judged-yes /
    judged among the model's yeses; hidden rate = judged-yes / judged among the quiet pairs
    (no yes). Estimated positives = precision x model-yes pop + hidden rate x quiet pop;
    recall = (precision x model-yes pop) / that; false-yes rate = (1 - precision) x model-yes
    pop / ((1 - hidden rate) x quiet pop + (1 - precision) x model-yes pop)."""
    prec = yes_judged_yes / yes_judged if yes_judged else None
    hid = quiet_judged_yes / quiet_judged if quiet_judged else None
    out = {"precision": prec, "hidden_rate": hid, "est_pos": None, "est_recall": None, "est_false_yes": None}
    if prec is None or hid is None:
        return out
    found = prec * pop_yes
    out["est_pos"] = found + hid * pop_quiet
    out["est_recall"] = found / out["est_pos"] if out["est_pos"] else None
    fp = (1 - prec) * pop_yes
    neg = (1 - hid) * pop_quiet + fp
    out["est_false_yes"] = fp / neg if neg else None
    return out


def pct(x: float | None) -> str:
    return "-" if x is None else f"{x:.0%}"


def mark(ok: bool | None) -> str:
    return "n/a" if ok is None else ("PASS" if ok else "FAIL")


def clip_caption_lines(name: str, data: dict, rank: dict | None, truth: dict,
                       final_verdict: bool = True) -> list[str]:
    """The CLIP section on the caption/judgement truth. `final_verdict` False leaves the verdict
    line to the corrected table (stratified mode)."""
    details = data["details"]
    lines: list[str] = []
    if rank:
        lines += ["### CLIP text search", "",
                  "Recall of the true positives within the top share of the ranking. Prevalence is "
                  "positives / ranked images. A detail whose ceiling (what a top "
                  f"{CLIP_TOP_FRAC:.0%} page could recall at most) is under {CLIP_RECALL_PASS:.0%} is "
                  "left out of the verdict. Unjudged images of an uncaptioned detail stay in the "
                  "ranking but count as neither positive nor negative.", "",
                  "| detail | positives | prevalence | text form | " + " | ".join(f"top {f:.0%}" for f in TOP_FRACS) + " |",
                  "|---|---:|---:|---|" + "---:|" * len(TOP_FRACS)]
        verdict_in = []
        for d in details:
            if d["key"] not in rank["scores"]:
                lines.append(f"| {d['phrase']} | - | - | not in rank-{name}.json | " + " | ".join("-" for _ in TOP_FRACS) + " |")
                continue
            best = None
            pos = set()
            ceiling = None
            for form in TEXT_FORMS:
                sc = rank["scores"][d["key"]][form]
                pos = {i for i, t in truth[d["key"]].items() if t} & sc.keys()
                ceiling = clip_ceiling(len(pos), len(sc))
                prev = len(pos) / len(sc) if sc else None
                rec = [topk_recall(sc, pos, f) for f in TOP_FRACS]
                r20 = topk_recall(sc, pos, CLIP_TOP_FRAC)
                if r20 is not None and (best is None or r20 > best):
                    best = r20
                note = ""
                if len(pos) >= CLIP_MIN_POSITIVES and ceiling is not None and ceiling < CLIP_RECALL_PASS:
                    note = f" (excluded: ceiling {pct(ceiling)})"
                lines.append(f"| {d['phrase']}{note} | {len(pos)} | {pct(prev)} | {form} | "
                             + " | ".join(pct(x) for x in rec) + " |")
            verdict_in.append((len(pos), best, ceiling))
        ok, eligible, passing = clip_verdict(verdict_in)
        if final_verdict:
            lines += ["", f"**CLIP on {name}: {mark(ok)}** — {passing} of {eligible} details with "
                          f"{CLIP_MIN_POSITIVES}+ positives (and a ceiling that allows it) reach "
                          f"{CLIP_RECALL_PASS:.0%} top-{CLIP_TOP_FRAC:.0%} recall with their best text form "
                          f"(pass: {CLIP_DETAIL_SHARE:.0%} of them).", ""]
        else:
            lines += ["", "(Caption-truth table; the CLIP verdict in stratified mode uses the corrected "
                          "recall below.)", ""]
    else:
        lines += ["### CLIP text search", "", f"No rank-{name}.json; `rank` was not run.", ""]
    return lines


def report_dataset(name: str, data: dict, rank: dict | None, runs: list[dict],
                   judged: dict[str, str], items: dict | None = None) -> list[str]:
    truth = truth_table(data, judged)
    details = data["details"]
    capt = [d for d in details if d["kind"] == "captioned"]
    unc = [d for d in details if d["kind"] == "uncaptioned"]
    ids = {r["id"] for r in data["images"]}
    n_judged = len(judged_in_set(data, judged))
    lines = [f"## {name}", "",
             f"{len(data['images'])} images, {len(details)} details, {n_judged} judgements applied.", ""]

    lines += clip_caption_lines(name, data, rank, truth)

    audits = None
    if capt:
        lines += ["### Audit of the pairs the caption and the runs agreed on", ""]
        if items is None:
            lines += [f"No review-{name}-items.json; audit results skipped.", ""]
        elif not judged:
            lines += ["No judgements given; audit results skipped.", ""]
        else:
            audits = audit_stats(data, items, judged)
            lines += ["Hidden-positive rate: agreed-no audits judged yes / judged. False-truth rate: "
                      "agreed-yes audits judged no / judged.", "",
                      "| detail | agreed-no pairs | audited, judged | judged yes | hidden-positive rate "
                      "| agreed-yes pairs | audited, judged | judged no | false-truth rate |",
                      "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
            for d in capt:
                a = audits[d["key"]]
                lines.append(
                    f"| {d['phrase']} | {a['pop_no']} | {a['no_judged']} | {a['no_yes']} | "
                    f"{pct(a['no_yes'] / a['no_judged'] if a['no_judged'] else None)} | {a['pop_yes']} | "
                    f"{a['yes_judged']} | {a['yes_no']} | "
                    f"{pct(a['yes_no'] / a['yes_judged'] if a['yes_judged'] else None)} |")
            lines.append("")

    scored = []
    for run in runs:
        s = score_run(data, truth, run)
        scored.append((run, s))
        label = run_label(run)
        lines += [f"### Yes/no: {label}", "",
                  f"{len(run['answers'])} answers cached. Captioned details only (uncaptioned ones are "
                  "estimated below). An unsure answer counts as a miss for a positive and as not-yes for "
                  "a negative; a cut-off answer is left out and counted in its own column.", "",
                  "| detail | positives | negatives | recall | false-yes | unsure | cut off |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        for d in capt:
            m = s["per"][d["key"]]
            lines.append(f"| {d['phrase']} | {m['pos']} | {m['neg']} | {pct(m['recall'])} | "
                         f"{pct(m['false_yes'])} | {m['unsure']} | {m['cutoff']} |")
        p = s["pooled"]
        med = "-" if s["median_s"] is None else f"{s['median_s']:.2f}s"
        lines += [f"| **pooled** | {p['pos']} | {p['neg']} | {pct(p['recall'])} | {pct(p['false_yes'])} | "
                  f"{p['unsure']} | {p['cutoff']} |", ""]
        cap_only = score_run(data, truth_table(data, {}), run)["pooled"]
        lines += [f"Caption-only truth (judgements ignored): pooled recall {pct(cap_only['recall'])}, "
                  f"false-yes {pct(cap_only['false_yes'])}, {cap_only['pos']} positives, "
                  f"{cap_only['neg']} negatives, {cap_only['cutoff']} cut off.", "",
                  f"Median seconds per question: {med}.",
                  f"**{label} on {name}: {mark(run_verdict(p))}** — pooled recall "
                  f"{pct(p['recall'])} (need {RUN_RECALL_PASS:.0%}), false-yes {pct(p['false_yes'])} "
                  f"(at most {RUN_FALSE_YES_MAX:.0%}). Verdict uses the post-review numbers.", ""]
        if audits is not None:
            adj, hidden = adjusted_recall(p["tp"], p["pos"], audits)
            lines += [f"Audit-adjusted pooled recall: {pct(adj)} (hidden positives estimated at "
                      f"{hidden:.1f}; positives {p['pos']}, found {p['tp']}). Not the verdict: audited "
                      "rates are scaled over the unjudged agreed pairs only.", ""]

    if unc:
        lines += ["### Uncaptioned details: estimates from a judged sample", "",
                  "No caption names these, so only a judgement is a truth, and only a sample of the "
                  "pairs was judged. Everything here is an estimate from that sample, not a measurement, "
                  "and is kept out of the pooled numbers and the verdict above.", ""]
        if items is None or not judged:
            lines += [f"Details: {', '.join(d['phrase'] for d in unc)}. No review-{name}-items.json "
                      "or no judgements; estimates skipped.", ""]
        else:
            pops = items.get("populations", {})
            buckets = items.get("buckets", {})
            for run in runs:
                lines += [f"**{run_label(run)}**", "",
                          "| detail | model yeses | judged | precision | quiet pairs | judged | hidden rate | "
                          "est. positives | est. recall | est. false-yes |",
                          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
                for d in unc:
                    key = d["key"]
                    yes_pairs = [pair_key(i, key) for i in ids
                                 if pair_key(i, key) in run["answers"]
                                 and not is_cutoff(run["answers"][pair_key(i, key)])
                                 and said_yes(run["answers"][pair_key(i, key)]["logodds"])]
                    yj = [judged[k] for k in yes_pairs if judged.get(k) in ("yes", "no")]
                    qj = [judged[k] for k, b in buckets.items()
                          if b == "unc_no" and k.split("|", 1)[-1] == key and judged.get(k) in ("yes", "no")]
                    pop_q = pops.get(key, {}).get("unc_no", 0)
                    e = estimate_uncaptioned(len(yes_pairs), yj.count("yes"), len(yj),
                                             pop_q, qj.count("yes"), len(qj))
                    est = "-" if e["est_pos"] is None else f"{e['est_pos']:.1f}"
                    lines.append(f"| {d['phrase']} | {len(yes_pairs)} | {len(yj)} | {pct(e['precision'])} | "
                                 f"{pop_q} | {len(qj)} | {pct(e['hidden_rate'])} | {est} | "
                                 f"{pct(e['est_recall'])} | {pct(e['est_false_yes'])} |")
                lines.append("")

    pairs = [(a, b) for a, _ in scored for b, _ in scored if a is not b and set(a["answers"]) != set(b["answers"])]
    if pairs:
        lines += ["### Runs compared on the same items", "",
                  "Each run scored only on the keys another run answered (captioned details).", "",
                  "| run | on the items of | items | recall | false-yes | unsure | cut off |",
                  "|---|---|---:|---:|---:|---:|---:|"]
        for a, b in pairs:
            common = set(a["answers"]) & set(b["answers"])
            m = score_run(data, truth, a, common)["pooled"]
            lines.append(f"| {run_label(a)} | {run_label(b)} | {m['pos'] + m['neg']} | "
                         f"{pct(m['recall'])} | {pct(m['false_yes'])} | {m['unsure']} | {m['cutoff']} |")
        lines.append("")
    return lines


# ── stratified report ──────────────────────────────────────────────────────────


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """The 95% Wilson score interval for k successes in n trials; None when n is 0."""
    if n <= 0:
        return None
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def stratum_rates(sampled: dict[str, str], judged: dict[str, str]) -> dict[str, dict | None]:
    """Per sampled stratum: judged yes / judged yes-or-no, with its Wilson interval. `unclear`
    and unjudged pairs are left out; a stratum with no judged pair has rate None."""
    out: dict[str, dict | None] = {}
    for stratum in SAMPLED_STRATA:
        js = [judged[pk] for pk, st in sampled.items() if st == stratum and judged.get(pk) in ("yes", "no")]
        w = wilson(js.count("yes"), len(js))
        out[stratum] = None if w is None else {"p": js.count("yes") / len(js), "lo": w[0], "hi": w[1],
                                               "n": len(js), "k": js.count("yes")}
    return out


def _rate_triple(rate: dict | None, pop: int) -> tuple[float, float, float] | None:
    """(p, lo, hi) for a stratum; an empty stratum needs no rate; an unmeasured one gives None."""
    if pop == 0:
        return 0.0, 0.0, 0.0
    return None if rate is None else (rate["p"], rate["lo"], rate["hi"])


def _ref_point(pops: dict, pyn: float, pny: float) -> dict:
    tp = pops["AY"] + pyn * pops["YN"]
    fn = pny * pops["NY"]
    fp = (1 - pyn) * pops["YN"]
    tn = pops["AN"] + (1 - pny) * pops["NY"]
    return {"tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "recall": tp / (tp + fn) if tp + fn > 0 else None,
            "false_yes": fp / (fp + tn) if fp + tn > 0 else None}


def ref_expected(pops: dict, r_yn: dict | None, r_ny: dict | None) -> dict | None:
    """The reference run's expected counts and rates over the captioned details pooled, from the
    stratum populations (`AY`, `AN`, `YN`, `NY`) and the judged rates of YN and NY. Agreed pairs
    (AY, AN) are taken as right. The ranges are the min and max over the four corners of the
    (p_YN, p_NY) Wilson intervals. None when a needed rate was not measured."""
    yn, ny = _rate_triple(r_yn, pops["YN"]), _rate_triple(r_ny, pops["NY"])
    if yn is None or ny is None:
        return None
    out = _ref_point(pops, yn[0], ny[0])
    corners = [_ref_point(pops, a, b) for a in yn[1:] for b in ny[1:]]
    for key in ("recall", "false_yes"):
        vals = [c[key] for c in corners if c[key] is not None]
        out[key + "_range"] = (min(vals), max(vals)) if vals else None
    return out


def stratum_truth(stratum: str | None, r_yn: dict | None, r_ny: dict | None) -> float | None:
    """The expected truth of a pair from its reference stratum: AY 1, AN 0, YN p_YN, NY p_NY;
    None for a pair in no stratum (or with a rate nobody measured)."""
    if stratum == "AY":
        return 1.0
    if stratum == "AN":
        return 0.0
    if stratum == "YN":
        return None if r_yn is None else r_yn["p"]
    if stratum == "NY":
        return None if r_ny is None else r_ny["p"]
    return None


def other_run_on_judged(run: dict, ref_run: dict, sampled: dict[str, str],
                        judged: dict[str, str]) -> dict[str, dict]:
    """By stratum, over the judged (yes/no) sampled pairs this run answered (cut-offs left out):
    n, how many it got right, and how many the reference got right on the same pairs. An unsure
    answer is not a yes."""
    out = {s: {"n": 0, "right": 0, "ref_right": 0} for s in SAMPLED_STRATA}
    for pk, st in sampled.items():
        j = judged.get(pk)
        ans = run["answers"].get(pk)
        if j not in ("yes", "no") or ans is None or is_cutoff(ans):
            continue
        row = out[st]
        row["n"] += 1
        row["right"] += (said_yes(ans["logodds"]) is True) == (j == "yes")
        ref_yes = said_yes((ref_run["answers"].get(pk) or {}).get("logodds"))
        row["ref_right"] += ref_yes is not None and ref_yes == (j == "yes")
    return out


def other_run_expected(data: dict, run: dict, strata: dict[str, str], judged: dict[str, str],
                       r_yn: dict | None, r_ny: dict | None) -> dict:
    """Expected metrics of a non-reference run over the captioned pairs it answered. t = the
    judgement if judged yes/no, else the pair's stratum truth; a pair in no stratum, a judged
    `unclear` and a cut-off answer are excluded; another unsure answer counts as no. The ranges
    are the min and max over the four corners of the (p_YN, p_NY) Wilson intervals, as in
    `ref_expected`; None when a rate was not measured."""
    out = _other_point(data, run, strata, judged, r_yn, r_ny)
    if r_yn is None or r_ny is None:
        out["recall_range"] = out["false_yes_range"] = None
        return out
    corners = [_other_point(data, run, strata, judged, {"p": a}, {"p": b})
               for a in (r_yn["lo"], r_yn["hi"]) for b in (r_ny["lo"], r_ny["hi"])]
    for key in ("recall", "false_yes"):
        vals = [c[key] for c in corners if c[key] is not None]
        out[key + "_range"] = (min(vals), max(vals)) if vals else None
    return out


def _other_point(data: dict, run: dict, strata: dict[str, str], judged: dict[str, str],
                 r_yn: dict | None, r_ny: dict | None) -> dict:
    kind = {d["key"]: d["kind"] for d in data["details"]}
    ids = {r["id"] for r in data["images"]}
    tp = fn = fp = tn = 0.0
    used = excluded = 0
    for pk, ans in run["answers"].items():
        if "|" not in pk:
            continue
        image_id, key = pk.split("|", 1)
        if kind.get(key) != "captioned" or image_id not in ids or is_cutoff(ans):
            continue
        j = judged.get(pk)
        if j in ("yes", "no"):
            t = 1.0 if j == "yes" else 0.0
        elif j == "unclear":
            t = None
        else:
            t = stratum_truth(strata.get(pk), r_yn, r_ny)
        if t is None:
            excluded += 1
            continue
        used += 1
        if said_yes(ans["logodds"]) is True:
            tp += t
            fp += 1 - t
        else:
            fn += t
            tn += 1 - t
    return {"tp": tp, "fn": fn, "fp": fp, "tn": tn, "used": used, "excluded": excluded,
            "recall": tp / (tp + fn) if tp + fn > 0 else None,
            "false_yes": fp / (fp + tn) if fp + tn > 0 else None}


def expected_truths(data: dict, key: str, image_ids, judged: dict[str, str], strata: dict[str, str],
                    r_yn: dict | None, r_ny: dict | None) -> dict[str, float]:
    """Image id -> expected truth for one captioned detail: the judgement if judged yes/no (an
    `unclear` image is left out), else the stratum truth, else the caption truth."""
    hits = {r["id"]: r["hits"][key] for r in data["images"] if key in r["hits"]}
    out: dict[str, float] = {}
    for i in image_ids:
        pk = pair_key(i, key)
        j = judged.get(pk)
        if j == "unclear" or i not in hits:
            continue
        if j in ("yes", "no"):
            out[i] = 1.0 if j == "yes" else 0.0
            continue
        t = stratum_truth(strata.get(pk), r_yn, r_ny)
        out[i] = t if t is not None else float(bool(hits[i]["caption_hit"]) or bool(hits[i]["label_hit"]))
    return out


def corrected_topk_recall(scores: dict[str, float], t: dict[str, float], frac: float) -> float | None:
    """Sum of the expected truth in the top `frac` of the ranking over the sum of it in all of
    it; None when the expected positives sum to zero."""
    tt = {i: v for i, v in t.items() if i in scores}
    total = sum(tt.values())
    if total <= 0:
        return None
    k = max(1, math.ceil(round(frac * len(scores), 9)))
    top = sorted(scores, key=lambda i: (-scores[i], i))[:k]
    return sum(tt.get(i, 0.0) for i in top) / total


def pct1(x: float | None) -> str:
    return "-" if x is None else f"{x:.1%}"


def rate_text(rate: dict | None) -> str:
    if rate is None:
        return "not measured (nothing judged)"
    return f"{pct1(rate['p'])} ({rate['k']} of {rate['n']} judged; 95% interval {pct1(rate['lo'])} to {pct1(rate['hi'])})"


def _straddles(rng: tuple[float, float] | None, mark_at: float) -> bool:
    return rng is not None and rng[0] < rng[1] and rng[0] <= mark_at <= rng[1]


def report_stratified(name: str, data: dict, rank: dict | None, runs: list[dict], judged: dict[str, str],
                      strata_file: dict, ref_run: dict) -> list[str]:
    """One dataset's report from its stratified review (see `cmd_review_stratified`)."""
    details = data["details"]
    capt = [d for d in details if d["kind"] == "captioned"]
    unc = [d for d in details if d["kind"] == "uncaptioned"]
    sampled = strata_file["sampled"]
    strata = assign_strata(data, ref_run)
    pops = strata_populations(data, strata)
    rates = stratum_rates(sampled, judged)
    r_yn, r_ny, r_uy = rates["YN"], rates["NY"], rates["UY"]
    n_sampled = {s: sum(1 for v in sampled.values() if v == s) for s in SAMPLED_STRATA}
    n_judged_set = len(judged_in_set(data, judged))
    n_judged_sampled = sum(1 for pk in sampled if pk in judged)
    labels: dict[int, str] = {}
    seen: Counter = Counter()
    for run in [ref_run] + runs:
        base = f"{run['meta']['model']} ({'thinking' if run['meta']['thinking'] else 'no thinking'})"
        seen[base] += 1
        labels[id(run)] = base if seen[base] == 1 else f"{base} #{seen[base]}"
    ref_label = labels[id(ref_run)]
    lines = [f"## {name} (stratified)", "",
             f"Reference run: {ref_label}, seed {strata_file.get('seed')}. {len(sampled)} pairs were "
             f"sampled for a human to judge, and {n_judged_sampled} of them are judged; "
             f"{n_judged_set} judgements in all apply to this set. The stratum rates below come from "
             "the yes/no judgements of the sampled pairs only (unclear and unjudged are left out); "
             "a judgement of any other pair is used as that pair's truth.", "",
             "### Strata", "",
             "Each pair is put in a stratum by the reference answer (yes is log-odds of 0 or more) and "
             "the caption/label truth. AY and AN (they agree) are assumed right and not judged. A "
             "pair the reference cut off or left unsure is in no stratum. The reference's no "
             "answers on uncaptioned details are not sampled.", "",
             "| stratum | population | sampled | judged yes/no | judged yes | rate (95% interval) |",
             "|---|---:|---:|---:|---:|---|"]
    for s in STRATA:
        if s in SAMPLED_STRATA:
            r = rates[s]
            lines.append(f"| {s} | {pops['overall'][s]} | {n_sampled[s]} | {r['n'] if r else 0} | "
                         f"{r['k'] if r else 0} | "
                         f"{'-' if r is None else pct1(r['p']) + ' (' + pct1(r['lo']) + ' to ' + pct1(r['hi']) + ')'} |")
        else:
            lines.append(f"| {s} | {pops['overall'][s]} | - | - | - | assumed |")
    lines += [f"| reference unsure / cut off | {pops['overall']['ref_unsure']} | - | - | - | excluded |", "",
              "| detail | AY | AN | YN | NY | UY | unsure |", "|---|---:|---:|---:|---:|---:|---:|"]
    for d in details:
        p = pops["per_detail"][d["key"]]
        lines.append(f"| {d['phrase']} | " + " | ".join(str(p[s]) for s in POP_KEYS) + " |")
    lines.append("")

    # reference run, captioned details pooled
    o = pops["overall"]
    lines += [f"### Reference run: {ref_label}", "",
              "Captioned details pooled, expected counts: TP = AY + p_YN x YN, FN = p_NY x NY, "
              "FP = (1 - p_YN) x YN, TN = AN + (1 - p_NY) x NY. Agreed pairs are assumed right, so "
              "recall is an upper bound if some AN pairs hide positives; the reference's unsure pairs "
              "are excluded.", "",
              f"- p_YN: {rate_text(r_yn)}", f"- p_NY: {rate_text(r_ny)}"]
    e = ref_expected(o, r_yn, r_ny)
    if e is None:
        lines += ["", "Not computed: YN or NY has pairs but none was judged yes/no.", ""]
    else:
        rr, fr = e["recall_range"], e["false_yes_range"]
        ok = run_verdict(e)
        lines += ["", f"Expected counts: TP {e['tp']:.1f}, FN {e['fn']:.1f}, FP {e['fp']:.1f}, TN {e['tn']:.1f}.",
                  f"- recall {pct1(e['recall'])} (interval {pct1(rr[0]) if rr else '-'} to {pct1(rr[1]) if rr else '-'})",
                  f"- false-yes {pct1(e['false_yes'])} (interval {pct1(fr[0]) if fr else '-'} to {pct1(fr[1]) if fr else '-'})",
                  "", f"**{ref_label} on {name}: {mark(ok)}** — recall {pct1(e['recall'])} (need "
                      f"{RUN_RECALL_PASS:.0%}), false-yes {pct1(e['false_yes'])} (at most "
                      f"{RUN_FALSE_YES_MAX:.0%}), on the point estimates."]
        if _straddles(rr, RUN_RECALL_PASS):
            lines.append(f"Note: the recall interval straddles the {RUN_RECALL_PASS:.0%} mark; the verdict is not settled.")
        if _straddles(fr, RUN_FALSE_YES_MAX):
            lines.append(f"Note: the false-yes interval straddles the {RUN_FALSE_YES_MAX:.0%} mark; the verdict is not settled.")
        lines.append("")

    # every other run
    for run in runs:
        label = labels[id(run)]
        lines += [f"### Run: {label}", "",
                  "(a) On the judged pairs this run also answered: how many it got right (its yes/no "
                  "against the judgement; unsure counts as no; cut-offs left out), next to the "
                  "reference on the same pairs. This is the clean comparison.", "",
                  f"| stratum | judged and answered | {label} right | reference right |",
                  "|---|---:|---:|---:|"]
        on = other_run_on_judged(run, ref_run, sampled, judged)
        for s in SAMPLED_STRATA:
            lines.append(f"| {s} | {on[s]['n']} | {on[s]['right']} | {on[s]['ref_right']} |")
        x = other_run_expected(data, run, strata, judged, r_yn, r_ny)
        lines += ["", "(b) Approximation, expected metrics over the captioned pairs it answered. The "
                      "truth of a pair is its judgement if judged, else its reference stratum "
                      "(AY 1, AN 0, YN p_YN, NY p_NY); pairs in no stratum are excluded. It assumes "
                      "the run's answers are independent of the truth within a reference stratum, "
                      "except on judged pairs, and a sampled run's pairs over-represent caption hits.", "",
                  f"Pairs used {x['used']}, excluded {x['excluded']}. Expected: TP {x['tp']:.1f}, "
                  f"FN {x['fn']:.1f}, FP {x['fp']:.1f}, TN {x['tn']:.1f}.",
                  f"**{label} on {name} (approximate): {mark(run_verdict(x))}** — recall "
                  f"{pct1(x['recall'])}{_range_note(x['recall_range'])} (need {RUN_RECALL_PASS:.0%}), "
                  f"false-yes {pct1(x['false_yes'])}{_range_note(x['false_yes_range'])} "
                  f"(at most {RUN_FALSE_YES_MAX:.0%}). The ranges carry only the p_YN and p_NY "
                  "intervals, not the approximation's own error.", ""]

    # uncaptioned details
    if unc:
        lines += ["### Uncaptioned details", "",
                  f"Precision of the reference's yes answers (UY): {rate_text(r_uy)}. UY population "
                  f"{o['UY']}. Recall is not measured: the reference's no answers on these details "
                  "were not sampled.", ""]

    # CLIP
    # clip_caption_lines writes the section's heading (and its no-rank note) itself, and labels
    # its table as the caption-truth one: one heading, not two
    lines += clip_caption_lines(name, data, rank, truth_table(data, judged), final_verdict=False)
    if rank:
        lines += ["Corrected recall: the truth of an image is its judgement if judged, else its "
                  "reference stratum (AY 1, AN 0, YN p_YN, NY p_NY), else the caption truth; recall at a "
                  "share is the expected positives in the top of the ranking over all expected positives. "
                  f"A detail is eligible with {CLIP_MIN_POSITIVES}+ expected positives and a ceiling "
                  f"(top {CLIP_TOP_FRAC:.0%} page) of at least {CLIP_RECALL_PASS:.0%}.", "",
                  "| detail | expected positives | text form | " + " | ".join(f"top {f:.0%}" for f in TOP_FRACS) + " |",
                  "|---|---:|---|" + "---:|" * len(TOP_FRACS)]
        verdict_in = []
        for d in capt:
            if d["key"] not in rank["scores"]:
                continue
            best, npos, ceiling = None, 0.0, None
            for form in TEXT_FORMS:
                sc = rank["scores"][d["key"]][form]
                t = expected_truths(data, d["key"], sc.keys(), judged, strata, r_yn, r_ny)
                npos = sum(t.values())
                ceiling = clip_ceiling(npos, len(sc))
                rec = [corrected_topk_recall(sc, t, f) for f in TOP_FRACS]
                r20 = corrected_topk_recall(sc, t, CLIP_TOP_FRAC)
                if r20 is not None and (best is None or r20 > best):
                    best = r20
                note = ""
                if npos >= CLIP_MIN_POSITIVES and ceiling is not None and ceiling < CLIP_RECALL_PASS:
                    note = f" (excluded: ceiling {pct(ceiling)})"
                lines.append(f"| {d['phrase']}{note} | {npos:.1f} | {form} | " + " | ".join(pct(x) for x in rec) + " |")
            verdict_in.append((npos, best, ceiling))
        ok, eligible, passing = clip_verdict(verdict_in)
        lines += ["", f"**CLIP on {name} (corrected): {mark(ok)}** — {passing} of {eligible} details with "
                      f"{CLIP_MIN_POSITIVES}+ expected positives (and a ceiling that allows it) reach "
                      f"{CLIP_RECALL_PASS:.0%} top-{CLIP_TOP_FRAC:.0%} recall with their best text form "
                      f"(pass: {CLIP_DETAIL_SHARE:.0%} of them).", ""]
    return lines


def judged_in_set(data: dict, judged: dict[str, str]) -> dict[str, str]:
    """The judgements whose image is in this set (a judgements file may hold several sets')."""
    ids = {r["id"] for r in data["images"]}
    return {k: v for k, v in judged.items() if k.split("|", 1)[0] in ids}


def _range_note(rng: tuple[float, float] | None) -> str:
    return "" if rng is None else f" ({pct1(rng[0])} to {pct1(rng[1])})"


def resolve_judged(arg: str | None, work: Path) -> dict[str, str]:
    """The judgements `--judged` names: the path as given, else relative to the work folder.
    A file in neither place is an error, never an empty set: an empty one reads as "nothing
    judged" and quietly produces a report without the review (G1b, 2026-12-15)."""
    if not arg:
        return {}
    for path in (Path(arg), work / arg):
        if path.is_file():
            return load_json(path, {})
    sys.exit(f"--judged {arg!r}: no such file, as given or in the work folder {work}")


def cmd_report(args) -> None:
    work = Path(args.work)
    judged = resolve_judged(args.judged, work)
    run_files = expand_runs(args.runs, work) if args.runs else []
    lines = ["# Detail finding: measurement report", "",
             "Numbers and detail phrases only. Marks: "
             f"CLIP passes on a dataset if {CLIP_DETAIL_SHARE:.0%} of details with {CLIP_MIN_POSITIVES}+ "
             f"positives reach {CLIP_RECALL_PASS:.0%} recall in the top {CLIP_TOP_FRAC:.0%}; a yes/no run passes "
             f"if pooled recall is at least {RUN_RECALL_PASS:.0%} and the pooled false-yes rate at most "
             f"{RUN_FALSE_YES_MAX:.0%}, over the captioned details.", ""]
    if args.judged and not any(judged_in_set(load_set(work, name), judged) for name in args.names):
        sys.exit(f"--judged {args.judged!r}: none of its {len(judged)} judgements is of an image in "
                 f"{', '.join(args.names)}; is it the right file?")
    for name in args.names:
        data = load_set(work, name)
        rank = load_json(work / f"rank-{name}.json", None)
        items = load_json(work / f"review-{name}-items.json", None)
        runs = load_runs(run_files, name)
        strata_file = load_json(work / f"review-{name}-strata.json", None) if args.stratified else None
        if strata_file is None:
            if args.stratified:
                print(f"note: no review-{name}-strata.json; {name} is reported the ordinary way")
            lines += report_dataset(name, data, rank, runs, judged, items)
            continue
        ref_path = work / strata_file["ref"]
        ref = load_runs([str(ref_path)], name) if ref_path.is_file() else []
        if not ref:
            sys.exit(f"the reference run {strata_file['ref']} of {name} is not in {work}")
        lines += report_stratified(name, data, rank, [r for r in runs if r["file"] != ref[0]["file"]],
                                   judged, strata_file, ref[0])
    out = work / "report.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    print(f"wrote {out}")


# ── main ───────────────────────────────────────────────────────────────────────


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def spec(p):
        p.add_argument("--db", required=True, help="the dataset database, opened read-only")
        p.add_argument("--dataset", required=True)
        p.add_argument("--captioned-only", action="store_true")
        p.add_argument("--name", required=True, help="alias used in the work folder's file names")
        p.add_argument("--work", required=True)

    p = sub.add_parser("pick")
    spec(p)
    p.add_argument("--top", type=int, default=80)
    spec(sub.add_parser("build"))
    p = sub.add_parser("rank")
    spec(p)
    p.add_argument("--batch", type=int, default=32)

    p = sub.add_parser("ask")
    p.add_argument("--name", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--base-url")
    p.add_argument("--model")
    p.add_argument("--api-key-env", help="environment variable holding the API key")
    p.add_argument("--provider", help="LLM provider row (by name), as caption_agreement")
    p.add_argument("--provider-db")
    p.add_argument("--thinking", action="store_true")
    p.add_argument("--sample", type=int)
    p.add_argument("--hits-cap", type=int, default=50)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--limit", type=int)
    p.add_argument("--image-side", type=int, default=768)
    p.add_argument("--retry-cap", type=int,
                   help="thinking: tokens for the cut-off retry (default 4 x the thinking cap)")
    p.add_argument("--redo-unsure", action="store_true",
                   help="ask again the cached answers that have no log-odds (unsure or cut off)")
    p.add_argument("--extra-keys", help="a file of imageid|detailkey lines, asked on top of the plan")
    p.add_argument("--force-meta", action="store_true",
                   help="resume a cache made with a different image side, sample, hits cap or seed")

    p = sub.add_parser("review")
    p.add_argument("--name", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--runs", nargs="+", help="cache files, globs or bare names (relative to --work)")
    p.add_argument("--stratified", action="store_true",
                   help="judge a random sample per stratum of the --ref run against the caption truth")
    p.add_argument("--ref", help="with --stratified: the reference run (a file, glob or bare name)")
    p.add_argument("--per-set", default="25,15,10", help="with --stratified: pairs from YN,NY,UY")
    p.add_argument("--audit", type=int, default=10, help="agreed-no pairs per captioned detail")
    p.add_argument("--audit-yes", type=int, default=10, help="agreed-yes pairs per captioned detail")
    p.add_argument("--uncaptioned-noes", type=int, default=30)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--max-items", type=int, default=400)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("report")
    p.add_argument("--names", nargs="+", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--runs", nargs="+")
    p.add_argument("--judged")
    p.add_argument("--stratified", action="store_true",
                   help="datasets with a review-NAME-strata.json are reported from their strata")

    args = ap.parse_args()
    {"pick": cmd_pick, "build": cmd_build, "rank": cmd_rank, "ask": cmd_ask,
     "review": cmd_review, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    main()

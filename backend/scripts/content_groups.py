"""Content balance — offline, read-only measurement harness (M12 batch H, H1): **does
spherical k-means over the stored CLIP vectors give groups a person calls one kind of
content, and do names taken from the captions fit them?** Nothing is built into the app
until the numbers pass the marks set at the top of this file, which decision 21's batch H
amendment fixed before the run (`docs/dev/decisions/21-dataset-analyst-content-balance.md`;
the record is `docs/dev/analyst/content-measurement.md`).

Everything is written to a work folder **outside the repo** (it holds file paths and
caption words); only the report, which holds numbers and the groups' names alone, is meant
to be copied in by hand. The dataset database is opened read-only and NEVER written.
Torch-free: the vectors are the stored ones, or `look_for.py rank`'s cached computed ones
(`--vectors-npz`).

    python -m backend.scripts.content_groups group --db DB --dataset NAME [--captioned-only] [--vectors-npz F] --name ALIAS --work DIR
    python -m backend.scripts.content_groups sheet --names A B --work DIR
    python -m backend.scripts.content_groups odd    --names A B --work DIR
    python -m backend.scripts.content_groups report --names A B [--data-only C] --work DIR --judged J [--odd O]
    python -m backend.scripts.content_groups time --db DB --dataset NAME --work DIR [--sizes 20000 40000]

`group` keeps two groupings per set: the one with the silhouette's pick of k and the one
with k from the image count. Which one is judged is decided over **all** the sets named
to `sheet`, by `K_RULE` below: the silhouette's, if its pick is within `SIL_K_OK` on every
set, else the count's on every set. `report` applies the same rule.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

from backend.scripts.caption_agreement import _data_url, connect_ro, load_json, save_json

# ── The algorithm and the pass marks, fixed before the run ─────────────────────

SEED = 0
K_MIN, K_MAX = 2, 12          # the range the silhouette picks from
SIL_K_OK = (4, 12)            # a silhouette pick outside this, on any set, is not sensible
COUNT_K_DIVISOR = 20          # the count rule: k = clamp(round(sqrt(n / 20)), 2, 12)
SIL_SAMPLE = 2000             # the silhouette is scored on a fixed seeded sample of this many
FIT_CAP = 20000               # above this many vectors, centres come from a sample of this many
N_INIT = 4                    # k-means++ starts; the best total cosine wins
MAX_ITER = 50
MIN_VECTORS = 30              # a grouping needs at least this many vectors

NAME_TERMS = 3                # a name is this many terms
NAME_MIN_SHARE = 0.25         # a term must be in at least this share of the group's captions
NAME_MIN_COUNT = 3            # ... and in at least this many of its images
NAME_MIN_LIFT = 1.5           # ... and this many times as often as in the rest of the dataset
NAME_MIN_CAPTIONED = 5        # a group with fewer captioned images is "Group N"

TYPICAL_N = 12                # thumbnails nearest the centre on the sheet
ACROSS_N = 8                  # thumbnails at even steps through the rest of the group's order
EDGE_N = 4                    # thumbnails farthest from the centre
THUMB_SIDE = 256
ALL_SIDE = 160                # the whole group, behind a fold

PASS_COHERENT_SHARE = 0.80    # per set: groups judged one kind hold at least this share
PASS_NAME_SHARE = 2 / 3       # pooled: right or partly right names, "Group N" counted wrong
UNCLEAR_MAX_SHARE = 0.20      # per set: above this share of images in unclear groups, no verdict
# What "one kind" means, printed on the sheet so every call is made against the same rule.
ONE_KIND_RULE = ("<b>One kind</b>: one short phrase naming a subject or a scene, narrower than "
                 "the dataset as a whole, fits about 9 in 10 of the images shown. Otherwise "
                 "<b>mixed</b>.")
SMALL_GROUP_SHARES = (0.03, 0.05, 0.08)   # the threshold data for `content_thin`

GROUP_CALLS = ("one", "mixed", "unclear")
NAME_CALLS = ("right", "partly", "wrong")

# ── Vectors ────────────────────────────────────────────────────────────────────


def normalise(mat: np.ndarray) -> np.ndarray:
    """Rows as float32 unit vectors; a zero row stays zero."""
    mat = np.asarray(mat, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    return mat / np.where(norms == 0, 1, norms)


def vector_from_blob(blob: bytes | None) -> np.ndarray | None:
    """A stored `clip_embedding`: 768 float16s. Anything else is no vector."""
    if blob is None or len(blob) != 768 * 2:
        return None
    return np.frombuffer(blob, np.float16).astype(np.float32)


# ── Spherical k-means ──────────────────────────────────────────────────────────


def _kpp_init(x: np.ndarray, k: int, rng: np.random.Generator) -> np.ndarray:
    """k-means++ on the sphere: the next centre is drawn with probability proportional to
    1 - cos to the nearest centre so far (half the squared chord distance)."""
    n = len(x)
    centres = [int(rng.integers(n))]
    best = x @ x[centres[0]]
    for _ in range(1, k):
        d = np.clip(1.0 - best, 0.0, None).astype(np.float64)
        total = d.sum()
        if total <= 0:  # every point sits on a centre: take any not yet used
            free = np.setdiff1d(np.arange(n), centres)
            nxt = int(free[0]) if len(free) else int(rng.integers(n))
        else:
            nxt = int(rng.choice(n, p=d / total))
        centres.append(nxt)
        best = np.maximum(best, x @ x[nxt])
    return x[centres].copy()


def _one_run(x: np.ndarray, k: int, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray, float]:
    centres = _kpp_init(x, k, rng)
    labels = None
    for _ in range(MAX_ITER):
        sims = x @ centres.T
        new = sims.argmax(axis=1)
        own = sims[np.arange(len(x)), new]
        counts = np.bincount(new, minlength=k)
        # An empty group takes the point farthest from its own centre, one point per group.
        taken: set[int] = set()
        for j in np.flatnonzero(counts == 0):
            order = np.argsort(own, kind="stable")
            pick = next(int(i) for i in order if int(i) not in taken and counts[new[i]] > 1)
            taken.add(pick)
            counts[new[pick]] -= 1
            new[pick] = j
            counts[j] = 1
            own[pick] = 1.0
        if labels is not None and np.array_equal(new, labels):
            break
        labels = new
        # A one-hot matmul, not `np.add.at`, which is about 25x slower at 20,000 x 768 and
        # would distort the timing ruling 5 rests on.
        onehot = np.zeros((k, len(x)), np.float32)
        onehot[labels, np.arange(len(x))] = 1.0
        centres = normalise(onehot @ x)
    sims = x @ centres.T
    objective = float(sims[np.arange(len(x)), labels].sum())
    return labels, centres, objective


def canonical(labels: np.ndarray, centres: np.ndarray, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Groups renumbered largest first (ties by their lowest member index), so the same
    grouping always reads the same."""
    k = len(centres)
    counts = np.bincount(labels, minlength=k)
    first = np.array([np.flatnonzero(labels == j)[0] if counts[j] else len(labels) for j in range(k)])
    order = sorted(range(k), key=lambda j: (-counts[j], first[j]))
    remap = np.empty(k, dtype=np.int64)
    remap[order] = np.arange(k)
    return remap[labels], centres[order]


def spherical_kmeans(x: np.ndarray, k: int, seed: int = SEED) -> tuple[np.ndarray, np.ndarray]:
    """Labels and unit centres for `x` (unit rows), the best of `N_INIT` seeded starts.
    Above `FIT_CAP` rows the centres come from a seeded sample of `FIT_CAP` rows and every
    row then goes to its nearest centre (ruling 5)."""
    rng = np.random.default_rng(seed)
    fit = x
    if len(x) > FIT_CAP:
        fit = x[np.sort(rng.choice(len(x), FIT_CAP, replace=False))]
    best = None
    for _ in range(N_INIT):
        labels, centres, obj = _one_run(fit, k, rng)
        if best is None or obj > best[2]:
            best = (labels, centres, obj)
    _, centres, _ = best
    labels = (x @ centres.T).argmax(axis=1)
    # Exact duplicate vectors (black frames, title cards) can leave tied centres, and the
    # final assignment (or the sample path's) can leave a group empty: drop it, so k may
    # come out smaller than asked and no group is ever empty.
    kept = np.flatnonzero(np.bincount(labels, minlength=len(centres)))
    if len(kept) < len(centres):
        remap = np.full(len(centres), -1)
        remap[kept] = np.arange(len(kept))
        labels, centres = remap[labels], centres[kept]
    return canonical(labels, centres, x)


# ── Choosing k ─────────────────────────────────────────────────────────────────


def silhouette_sample(n: int, seed: int = SEED) -> np.ndarray:
    if n <= SIL_SAMPLE:
        return np.arange(n)
    return np.sort(np.random.default_rng(seed + 1).choice(n, SIL_SAMPLE, replace=False))


def silhouette(xs: np.ndarray, labels: np.ndarray) -> float:
    """The mean cosine silhouette of the rows `xs` under `labels`; a point alone in its
    group scores 0, as is usual."""
    d = np.clip(1.0 - xs @ xs.T, 0.0, None)
    groups = np.unique(labels)
    if len(groups) < 2:
        return 0.0
    n = len(xs)
    means = np.zeros((n, len(groups)))
    sizes = np.zeros(len(groups))
    for gi, g in enumerate(groups):
        mask = labels == g
        sizes[gi] = mask.sum()
        means[:, gi] = d[:, mask].sum(axis=1)
    own = np.searchsorted(groups, labels)
    own_size = sizes[own]
    a = np.where(own_size > 1, means[np.arange(n), own] / np.maximum(own_size - 1, 1), 0.0)
    other = means / sizes
    other[np.arange(n), own] = np.inf
    b = other.min(axis=1)
    s = np.where(own_size > 1, (b - a) / np.maximum(np.maximum(a, b), 1e-12), 0.0)
    return float(s.mean())


def count_k(n: int) -> int:
    return int(min(K_MAX, max(K_MIN, round(math.sqrt(n / COUNT_K_DIVISOR)))))


def sil_k_ok(k: int) -> bool:
    return SIL_K_OK[0] <= k <= SIL_K_OK[1]


def choose_groupings(x: np.ndarray, seed: int = SEED) -> dict:
    """Every k from `K_MIN` to `K_MAX` (and below n), scored by the silhouette; returns the
    curve, the silhouette's pick (best score, ties to the smaller k), the count rule's k, the
    labels and centres of both, and the seconds spent on k-means and on the silhouette."""
    n = len(x)
    sample = silhouette_sample(n, seed)
    xs = x[sample]
    runs: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    curve: dict[int, float] = {}
    t_km = t_sil = 0.0
    for k in range(K_MIN, min(K_MAX, n - 1) + 1):
        t0 = time.perf_counter()
        runs[k] = spherical_kmeans(x, k, seed)
        t1 = time.perf_counter()
        curve[k] = silhouette(xs, runs[k][0][sample])
        t_sil += time.perf_counter() - t1
        t_km += t1 - t0
    k_sil = max(curve, key=lambda k: (curve[k], -k))
    k_cnt = count_k(n)
    if k_cnt not in runs:  # only when n is tiny: fit it on its own
        runs[k_cnt] = spherical_kmeans(x, k_cnt, seed)
    return {"curve": curve, "k_silhouette": k_sil, "k_count": k_cnt,
            "runs": {"silhouette": runs[k_sil], "count": runs[k_cnt]},
            "seconds_kmeans": t_km, "seconds_silhouette": t_sil}


def judged_rule(sets: list[dict]) -> str:
    """`K_RULE`: the silhouette's groupings if its pick is sensible on every set, else the
    count rule's on every set."""
    return "silhouette" if all(sil_k_ok(s["k_silhouette"]) for s in sets) else "count"


# ── Names from the captions ────────────────────────────────────────────────────


def caption_terms(text: str | None) -> tuple[str | None, set[str]]:
    """(kind, normalised terms) by the app's own split: `tags` for a tag-style caption,
    else `prose` words, with the app's stopwords and tag normaliser."""
    from backend.services.similar_captions_service import _terms_with_spelling, is_tag_like

    if not text or not text.strip():
        return None, set()
    kind = "tags" if is_tag_like(text) else "prose"
    return kind, set(_terms_with_spelling(text, kind))


def name_groups(labels: np.ndarray, captions: list[str | None], k: int) -> list[dict]:
    """Per group: its name (None means "Group N"), its category and the evidence. A term
    qualifies when the group has it in at least `NAME_MIN_SHARE` of its captioned images
    and `NAME_MIN_COUNT` images, and `NAME_MIN_LIFT` times as often as the rest of the
    dataset; the top `NAME_TERMS` by share difference, ties by the term, make the name."""
    parsed = [caption_terms(c) for c in captions]
    per_group: list[Counter] = [Counter() for _ in range(k)]
    captioned = np.zeros(k, dtype=int)
    tag_like = np.zeros(k, dtype=int)
    total: Counter = Counter()
    for g, (kind, terms) in zip(labels.tolist(), parsed):
        if kind is None:
            continue
        captioned[g] += 1
        tag_like[g] += kind == "tags"
        per_group[g].update(terms)
        total.update(terms)
    all_captioned = int(captioned.sum())
    out = []
    for g in range(k):
        cg = int(captioned[g])
        cr = all_captioned - cg
        cands = []
        for term, c in per_group[g].items():
            share = c / cg
            rest = (total[term] - c) / cr if cr else 0.0
            if c >= NAME_MIN_COUNT and share >= NAME_MIN_SHARE and share >= NAME_MIN_LIFT * rest:
                cands.append((share - rest, term, share, rest))
        cands.sort(key=lambda t: (-t[0], t[1]))
        top = cands[:NAME_TERMS] if cg >= NAME_MIN_CAPTIONED else []
        out.append({
            "name": ", ".join(t[1] for t in top) if top else None,
            "category": "Tags" if cg and tag_like[g] * 2 > cg else "Captions",
            "captioned": cg,
            "terms": [{"term": t[1], "group": round(t[2], 4), "rest": round(t[3], 4)} for t in top],
        })
    return out


def label_of(names: list[dict], g: int) -> str:
    return names[g]["name"] or f"Group {g + 1}"


# ── One grouping, as stored ────────────────────────────────────────────────────


def describe(ids: list[str], x: np.ndarray, labels: np.ndarray, centres: np.ndarray,
             captions: list[str | None]) -> dict:
    """A grouping as `groups-ALIAS.json` keeps it: per group its size, names and members
    ordered from the centre out, with their cosine to it."""
    k = len(centres)
    cos = (x * centres[labels]).sum(axis=1)
    names = name_groups(labels, captions, k)
    groups = []
    for g in range(k):
        idx = np.flatnonzero(labels == g)
        assert len(idx), "spherical_kmeans never returns an empty group"
        order =sorted(idx.tolist(), key=lambda i: (-float(cos[i]), ids[i]))
        groups.append({"index": g, "size": len(idx), **names[g],
                       "members": [[ids[i], round(float(cos[i]), 5)] for i in order]})
    return {"k": k, "groups": groups}


def size_stats(sizes: list[int]) -> dict:
    n = sum(sizes)
    out = {"images": n, "largest_share": round(max(sizes) / n, 4) if n else None}
    for frac in SMALL_GROUP_SHARES:
        small = [s for s in sizes if s < frac * n]
        out[f"under_{round(frac * 100)}pct"] = {"groups": len(small), "images": sum(small)}
    return out


# ── Loading a set ──────────────────────────────────────────────────────────────


def load_rows(db: Path, dataset: str, captioned_only: bool) -> tuple[list[tuple], int]:
    """(id, file_path, caption, clip bytes) per image, read-only; rows whose file is
    missing are dropped and counted, since the sheet needs every file."""
    con = connect_ro(db)
    try:
        ds = con.execute("select id from datasets where name=?", (dataset,)).fetchone()
        if ds is None:
            sys.exit(f"no dataset named {dataset!r}")
        rows = con.execute(
            "select id, file_path, caption_text, clip_embedding from images where dataset_id=? "
            + ("and caption_text is not null and trim(caption_text) != '' " if captioned_only else "")
            + "order by id",
            (ds[0],),
        ).fetchall()
    finally:
        con.close()
    kept = [r for r in rows if r[1] and Path(r[1]).is_file()]
    return kept, len(rows) - len(kept)


def assemble(rows: list[tuple], npz: Path | None) -> tuple[list[str], np.ndarray, list, list, dict]:
    """The ids with a vector, their unit vectors, paths and captions, and the counts: a
    stored vector wins, then a computed one from `npz`; an image with neither is left out
    and counted (ruling 3)."""
    computed: dict[str, np.ndarray] = {}
    if npz is not None:
        with np.load(npz) as z:
            computed = {i: v.astype(np.float32) for i, v in zip(z["ids"].tolist(), z["vecs"])}
    ids, vecs, paths, caps = [], [], [], []
    counts = Counter()
    for image_id, path, caption, blob in rows:
        v = vector_from_blob(blob)
        src = "stored"
        if v is None and image_id in computed:
            v, src = computed[image_id], "computed"
        if v is None:
            counts["no_vector"] += 1
            continue
        counts[src] += 1
        ids.append(image_id)
        vecs.append(v)
        paths.append(path)
        caps.append(caption)
    x = normalise(np.stack(vecs)) if vecs else np.zeros((0, 768), np.float32)
    return ids, x, paths, caps, dict(counts)


# ── group ──────────────────────────────────────────────────────────────────────


def cmd_group(args) -> None:
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    rows, missing = load_rows(Path(args.db), args.dataset, args.captioned_only)
    ids, x, paths, caps, counts = assemble(rows, Path(args.vectors_npz) if args.vectors_npz else None)
    if len(ids) < MIN_VECTORS:
        sys.exit(f"{len(ids)} vectors: a grouping needs at least {MIN_VECTORS}")
    t0 = time.perf_counter()
    chosen = choose_groupings(x, SEED)
    seconds = time.perf_counter() - t0
    groupings = {rule: describe(ids, x, lab, cen, caps) for rule, (lab, cen) in chosen["runs"].items()}
    data = {
        "name": args.name, "dataset": args.dataset, "captioned_only": bool(args.captioned_only),
        "images": len(rows), "missing_files": missing, "vectors": counts,
        "captions": dict(Counter(caption_terms(c)[0] or "none" for c in caps)),
        "k_silhouette": chosen["k_silhouette"], "k_count": chosen["k_count"],
        "silhouette": {str(k): round(v, 5) for k, v in chosen["curve"].items()},
        "seconds": {"total": round(seconds, 3), "kmeans": round(chosen["seconds_kmeans"], 3),
                    "silhouette": round(chosen["seconds_silhouette"], 3)},
        "paths": dict(zip(ids, paths)),
        "groupings": groupings,
    }
    save_json(work / f"groups-{args.name}.json", data)
    print(f"{args.name}: {len(ids)} vectors {counts}, {missing} dropped (file missing), "
          f"captions {data['captions']}")
    print("  silhouette: " + ", ".join(f"k={k} {v:.4f}" for k, v in chosen["curve"].items()))
    print(f"  silhouette pick k={chosen['k_silhouette']} "
          f"({'within' if sil_k_ok(chosen['k_silhouette']) else 'outside'} {SIL_K_OK}), "
          f"count rule k={chosen['k_count']}")
    for rule, g in groupings.items():
        print(f"  {rule}: sizes {[grp['size'] for grp in g['groups']]}")
    print(f"  {seconds:.2f} s (k-means {chosen['seconds_kmeans']:.2f} s, "
          f"silhouette {chosen['seconds_silhouette']:.2f} s); wrote groups-{args.name}.json")


def load_groups(work: Path, name: str) -> dict:
    data = load_json(work / f"groups-{name}.json", None)
    if data is None:
        sys.exit(f"no groups-{name}.json in {work}: run `group` first")
    return data


# ── sheet ──────────────────────────────────────────────────────────────────────

SHEET_JS = """
const K=%s, FP=%s;
function load(){return JSON.parse(localStorage.getItem(K)||'{}')}
function sync(card){
 const g=card.querySelector('input[data-kind=grp]:checked');
 card.querySelector('.name').hidden=!g;
 card.querySelectorAll('input[data-kind=grp]').forEach(e=>e.disabled=!!g);
 const n=card.querySelector('input[data-kind=name]:checked'), ev=card.querySelector('.evidence');
 if(ev)ev.hidden=!n}
function save(){const o=load();o._sheet=FP;
 document.querySelectorAll('input[type=radio]:checked').forEach(e=>o[e.name]=e.value);
 document.querySelectorAll('input[type=text]').forEach(e=>{if(e.value)o[e.name]=e.value;else delete o[e.name]});
 localStorage.setItem(K,JSON.stringify(o));
 document.querySelectorAll('.card').forEach(sync);
 document.getElementById('done').textContent=document.querySelectorAll('input[data-kind=grp]:checked').length}
function exp(){save();const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(
 [localStorage.getItem(K)],{type:'application/json'}));a.download='judgements.json';a.click()}
const S=load();
document.querySelectorAll('input[type=radio]').forEach(e=>{if(S[e.name]===e.value)e.checked=true});
document.querySelectorAll('input[type=text]').forEach(e=>{if(S[e.name])e.value=S[e.name]});
save()
"""


def fingerprint(sets: list[dict], rule: str) -> str:
    """What a set of judgements was made on: the rule, and per set its k and each group's
    members. `report` refuses judgements made on any other grouping, so a regrouped set or
    another `--names` list can never score old calls against new groups."""
    shape = [[s["name"], rule, s["groupings"][rule]["k"],
              [sorted(m[0] for m in g["members"]) for g in s["groupings"][rule]["groups"]]]
             for s in sets]
    return hashlib.sha1(json.dumps(shape, sort_keys=True).encode()).hexdigest()[:16]


def card_order(seed: int, name: str, index: int) -> str:
    return hashlib.sha1(f"{seed}|{name}|{index}".encode()).hexdigest()


def thumbs(members: list) -> tuple[list[str], list[str], list[str]]:
    """The sheet's ids for one group, from the centre out, never one image twice: the
    `TYPICAL_N` nearest the centre, `ACROSS_N` at even steps through the middle of the
    order (so the bulk of the group is seen, not only its most alike part), and the
    `EDGE_N` farthest."""
    ids = [m[0] for m in members]
    near = ids[:TYPICAL_N]
    rest = ids[TYPICAL_N:]
    edge = rest[-EDGE_N:] if len(rest) > EDGE_N else []
    middle = rest[:len(rest) - len(edge)]
    if len(middle) <= ACROSS_N:
        across = middle
    else:
        step = len(middle) / ACROSS_N
        across = [middle[int((i + 0.5) * step)] for i in range(ACROSS_N)]
    return near, across, edge


def radios(name: str, values: tuple, kind: str) -> str:
    return "".join(f"<label><input type=radio data-kind={kind} name='{html.escape(name)}' value={v} "
                   f"onchange=save()> {v}</label>" for v in values)


def card_html(set_name: str, grp: dict, n_images: int, paths: dict, img_url) -> str:
    g = grp["index"]
    near, across, edge = thumbs(grp["members"])

    def grid(ids: list[str], side: int = THUMB_SIDE) -> str:
        return "<div class=grid>" + "".join(f"<img loading=lazy src='{img_url(paths[i], side)}'>"
                                            for i in ids) + "</div>"

    key = f"{set_name}|{g}"
    size = f"<p>A group of {grp['size']} images, {grp['size'] / n_images:.0%} of the set.</p>"
    if grp["name"]:
        rows = "".join(f"<tr><td>{html.escape(t['term'])}</td><td>{t['group']:.0%}</td>"
                       f"<td>{t['rest']:.0%}</td></tr>" for t in grp["terms"])
        name_part = (f"{size}<p>The app would name it: <b>{html.escape(grp['name'])}</b></p>"
                     f"<p>Is the name right? {radios('name|' + key, NAME_CALLS, 'name')}</p>"
                     f"<div class=evidence hidden><p>Why ({grp['category']}, from {grp['captioned']} "
                     f"captions):</p><table><tr><th>term</th><th>in this group</th><th>in the rest</th>"
                     f"</tr>{rows}</table></div>")
    else:
        name_part = (f"{size}<p>No name: it would read <b>Group {g + 1}</b> (too few captions, or no "
                     "term it has far more often than the rest). It counts as a wrong name.</p>")
    sections = [("Nearest the centre", near), ("Across the group", across), ("At the edge", edge)]
    shown = "".join(f"<p class=lab>{title}</p>{grid(ids)}" for title, ids in sections if ids)
    everyone = [m[0] for m in grp["members"]]
    return (f"<section class=card><h3>{html.escape(set_name)}</h3>{shown}"
            f"<details><summary>Show all {len(everyone)}, from the centre out</summary>"
            f"{grid(everyone, ALL_SIDE)}</details>"
            f"<p>Is this one kind of content? {radios('grp|' + key, GROUP_CALLS, 'grp')}</p>"
            f"<p><input type=text name='note|{html.escape(key)}' size=60 oninput=save() "
            f"placeholder='optional: what would you call it?'></p>"
            f"<div class=name hidden>{name_part}</div></section>")


def write_sheet(work: Path, sets: list[dict], rule: str, img_url=None) -> tuple[Path, int]:
    img_url = img_url or _data_url
    fp = fingerprint(sets, rule)
    cards = []
    for s in sets:
        grouping = s["groupings"][rule]
        n = sum(g["size"] for g in grouping["groups"])
        for grp in grouping["groups"]:
            cards.append((card_order(SEED, s["name"], grp["index"]), s["name"], grp, n, s["paths"]))
    cards.sort(key=lambda c: c[0])
    storage = "cg-review|" + work.resolve().as_posix() + "|" + fp
    parts = ["<!doctype html><meta charset=utf-8><title>Is each group one kind of content?</title>",
             "<style>body{font:14px sans-serif;max-width:1100px;margin:auto}.card{border-bottom:2px solid #999;"
             "padding:14px 0}.grid{display:grid;grid-template-columns:repeat(6,1fr);gap:4px}"
             ".grid img{width:100%;height:170px;object-fit:contain;background:#eee}details .grid{"
             "grid-template-columns:repeat(10,1fr)}details .grid img{height:100px}.lab{margin:6px 0 2px;"
             "color:#555}label{margin-right:14px}table{border-collapse:collapse}td,th{padding:2px 10px;"
             "text-align:left}#bar{position:sticky;top:0;background:#fff;padding:8px 0;border-bottom:2px solid #333;"
             "z-index:1}</style>",
             f"<div id=bar><b>{len(cards)} groups to judge</b> · <span id=done>0</span> judged · "
             "<button onclick=exp()>Export judgements.json</button></div>",
             f"<p>For each group: is it one kind of content, or mixed? {ONE_KIND_RULE} "
             "<b>Unclear</b> is for a group the pictures cannot settle. Judge from the pictures; the "
             "group call then locks, and the group's size and the name the app would give it show. "
             "Judge the name: <b>right</b>, <b>partly</b> right (fits part of the group, or too vague) "
             "or <b>wrong</b>; why it was chosen shows after that.</p>"]
    for _, set_name, grp, n, paths in cards:
        parts.append(card_html(set_name, grp, n, paths, img_url))
    parts.append("<script>" + SHEET_JS % (json.dumps(storage), json.dumps(fp)) + "</script>")
    out = work / ("sheet-" + "-".join(s["name"] for s in sets) + ".html")
    out.write_text("\n".join(parts), encoding="utf-8", newline="")
    return out, len(cards)


def cmd_sheet(args) -> None:
    work = Path(args.work)
    sets = [load_groups(work, n) for n in args.names]
    rule = judged_rule(sets)
    print(f"judged groupings: {rule} "
          f"(silhouette picks {[s['k_silhouette'] for s in sets]}, sensible range {SIL_K_OK})")
    out, n = write_sheet(work, sets, rule)
    print(f"{n} groups; sheet: {out} (fingerprint {fingerprint(sets, rule)})")


# ── odd one out ────────────────────────────────────────────────────────────────
# Added in H1b at the user's call (2026-12-16), after the first sheet passed every group:
# "is it one kind?" cannot fail, since CLIP groups on no single axis and some phrase fits
# any group once its axis is guessed. The odd-one-out test needs no axis: 5 images from a
# group and 1 from another group of the same set; the judge picks the one that does not
# belong. Guessing finds it 1 time in 6.

ODD_ROUNDS = 10               # rounds per group
ODD_SHOWN = 5                 # images from the group in a round; one intruder makes six
PASS_ODD_SHARE = 0.70         # per set: the intruder found in at least this share of rounds
WEAK_GROUP_SHARE = 0.50       # a group under this is reported as weak, pass or fail


def plan_odd(sets: list[dict], rule: str, seed: int = SEED) -> list[dict]:
    """The rounds, in the order the sheet shows them. Per group, `ODD_ROUNDS` rounds of
    `ODD_SHOWN` members drawn from the **whole** group (without reuse until it runs out),
    plus one intruder: a member of another group of the same set, picked at random, from
    the half of that group nearest its centre, so it clearly belongs elsewhere. Its place
    among the six is random. Rounds of both sets are shuffled together."""
    rng = np.random.default_rng(seed + 3)
    rounds = []
    for s in sets:
        groups = s["groupings"][rule]["groups"]
        for grp in groups:
            ids = [m[0] for m in grp["members"]]
            others = [g for g in groups if g["index"] != grp["index"]]
            pool: list[str] = []
            for r in range(ODD_ROUNDS):
                shown = []
                while len(shown) < min(ODD_SHOWN, len(ids)):
                    if not pool:
                        pool = [ids[i] for i in rng.permutation(len(ids))]
                    pick = pool.pop()
                    if pick not in shown:
                        shown.append(pick)
                other = others[int(rng.integers(len(others)))]
                typical = [m[0] for m in other["members"][:max(1, len(other["members"]) // 2)]]
                intruder = typical[int(rng.integers(len(typical)))]
                pos = int(rng.integers(len(shown) + 1))
                shown.insert(pos, intruder)
                rounds.append({"set": s["name"], "group": grp["index"], "round": r,
                               "ids": shown, "odd": pos, "odd_group": other["index"]})
    order = rng.permutation(len(rounds))
    return [dict(rounds[i], n=k) for k, i in enumerate(order)]


def odd_fingerprint(sets: list[dict], rule: str, rounds: list[dict]) -> str:
    shape = [fingerprint(sets, rule), [[r["ids"], r["odd"]] for r in rounds]]
    return hashlib.sha1(json.dumps(shape).encode()).hexdigest()[:16]


ODD_JS = """
const K=%s, FP=%s;
function load(){return JSON.parse(localStorage.getItem(K)||'{}')}
function save(){const o=load();o._sheet=FP;
 document.querySelectorAll('input[type=radio]:checked').forEach(e=>o[e.name]=e.value);
 localStorage.setItem(K,JSON.stringify(o));
 document.getElementById('done').textContent=document.querySelectorAll('input[type=radio]:checked').length}
function exp(){save();const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(
 [localStorage.getItem(K)],{type:'application/json'}));a.download='odd-one-out.json';a.click()}
const S=load();
document.querySelectorAll('input[type=radio]').forEach(e=>{if(S[e.name]===e.value)e.checked=true});
save()
"""


def write_odd_sheet(work: Path, sets: list[dict], rule: str, rounds: list[dict], img_url=None) -> Path:
    """The page shows only the six images of each round: nothing on it says which set or
    group a round tests, or where the intruder is. The answer key stays in the work folder."""
    img_url = img_url or _data_url
    paths = {i: p for s in sets for i, p in s["paths"].items()}
    fp = odd_fingerprint(sets, rule, rounds)
    storage = "cg-odd|" + work.resolve().as_posix() + "|" + fp
    parts = ["<!doctype html><meta charset=utf-8><title>Which one does not belong?</title>",
             "<style>body{font:14px sans-serif;max-width:1200px;margin:auto}.round{border-bottom:2px solid #999;"
             "padding:10px 0}.six{display:grid;grid-template-columns:repeat(6,1fr);gap:6px}"
             ".six label{cursor:pointer;border:4px solid transparent}.six input{display:none}"
             ".six label:has(input:checked){border-color:#d22}.six img{width:100%;height:180px;"
             "object-fit:contain;background:#eee;display:block}#bar{position:sticky;top:0;background:#fff;"
             "padding:8px 0;border-bottom:2px solid #333;z-index:1}</style>",
             f"<div id=bar><b>{len(rounds)} rounds</b> · <span id=done>0</span> answered · "
             "<button onclick=exp()>Export odd-one-out.json</button></div>",
             "<p>Each row holds six images. Five come from one group, and one from another group. "
             "<b>Click the one that does not belong.</b> When you cannot tell, make your best guess: "
             "a guess is part of the measure. Clicking another image changes your answer.</p>"]
    for r in rounds:
        cells = "".join(f"<label><input type=radio name='odd|{r['n']}' value={pos} onchange=save()>"
                        f"<img loading=lazy src='{img_url(paths[i], THUMB_SIDE)}'></label>"
                        for pos, i in enumerate(r["ids"]))
        parts.append(f"<div class=round><p>Round {r['n'] + 1}</p><div class=six>{cells}</div></div>")
    parts.append("<script>" + ODD_JS % (json.dumps(storage), json.dumps(fp)) + "</script>")
    out = work / ("odd-" + "-".join(s["name"] for s in sets) + ".html")
    out.write_text("\n".join(parts), encoding="utf-8", newline="")
    return out


def cmd_odd(args) -> None:
    work = Path(args.work)
    sets = [load_groups(work, n) for n in args.names]
    rule = judged_rule(sets)
    rounds = plan_odd(sets, rule)
    fp = odd_fingerprint(sets, rule, rounds)
    save_json(work / "odd-key.json", {"rule": rule, "fingerprint": fp, "rounds": rounds})
    out = write_odd_sheet(work, sets, rule, rounds)
    print(f"{len(rounds)} rounds over the {rule} groupings; sheet: {out}; key: odd-key.json "
          f"(do not open it before judging); fingerprint {fp}")


def score_odd(sets: list[dict], rounds: list[dict], answers: dict[str, str]) -> dict:
    """Per set, the share of rounds whose intruder was found; per group, the same, a
    group under `WEAK_GROUP_SHARE` marked weak. An unanswered round leaves the set open."""
    per_set: dict = {}
    per_group: dict = {}
    for s in sets:
        per_set[s["name"]] = {"rounds": 0, "found": 0, "missing": 0}
    for r in rounds:
        got = answers.get(f"odd|{r['n']}")
        st = per_set[r["set"]]
        g = per_group.setdefault((r["set"], r["group"]), {"rounds": 0, "found": 0, "missing": 0})
        if got is None:
            st["missing"] += 1
            g["missing"] += 1
            continue
        hit = int(got) == r["odd"]
        for d in (st, g):
            d["rounds"] += 1
            d["found"] += hit
    for d in list(per_set.values()) + list(per_group.values()):
        d["share"] = d["found"] / d["rounds"] if d["rounds"] else None
    for s in per_set.values():
        s["pass"] = None if s["missing"] or s["share"] is None else s["share"] >= PASS_ODD_SHARE
    for g in per_group.values():
        g["weak"] = g["share"] is not None and g["share"] < WEAK_GROUP_SHARE
    return {"per_set": per_set, "per_group": per_group}


# ── report ─────────────────────────────────────────────────────────────────────


def score(sets: list[dict], rule: str, judged: dict[str, str]) -> dict:
    """The pass mark over the judged groupings: per set, the share of images in groups
    judged one kind (unclear left out, but a set with more than `UNCLEAR_MAX_SHARE` of its
    images unclear has no verdict); pooled, the share of names right or partly right, an
    unnamed group counting as wrong."""
    per_set = {}
    names = Counter()
    missing = []
    for s in sets:
        one = mixed = unclear = 0
        for grp in s["groupings"][rule]["groups"]:
            key = f"{s['name']}|{grp['index']}"
            call = judged.get("grp|" + key)
            if call not in GROUP_CALLS:
                missing.append("grp|" + key)
            elif call == "one":
                one += grp["size"]
            elif call == "mixed":
                mixed += grp["size"]
            else:
                unclear += grp["size"]
            if grp["name"] is None:
                names["unnamed"] += 1
            else:
                ncall = judged.get("name|" + key)
                if ncall not in NAME_CALLS:
                    missing.append("name|" + key)
                else:
                    names[ncall] += 1
        called = one + mixed + unclear
        unclear_share = unclear / called if called else None
        too_unclear = unclear_share is not None and unclear_share > UNCLEAR_MAX_SHARE
        share = one / (one + mixed) if one + mixed else None
        per_set[s["name"]] = {"one": one, "mixed": mixed, "unclear": unclear, "share": share,
                              "unclear_share": unclear_share, "too_unclear": too_unclear,
                              "pass": None if share is None or too_unclear else share >= PASS_COHERENT_SHARE}
    judged_names = names["right"] + names["partly"] + names["wrong"] + names["unnamed"]
    name_share = (names["right"] + names["partly"]) / judged_names if judged_names else None
    sets_pass = [v["pass"] for v in per_set.values()]
    verdict = None
    if not missing and None not in sets_pass and name_share is not None:
        verdict = all(sets_pass) and name_share >= PASS_NAME_SHARE
    return {"per_set": per_set, "names": dict(names), "name_share": name_share,
            "names_pass": None if name_share is None else name_share >= PASS_NAME_SHARE,
            "missing": missing, "verdict": verdict}


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.1%}"


def verdict_word(v: bool | None) -> str:
    return "not complete" if v is None else ("pass" if v else "fail")


def odd_lines(sets: list[dict], odd: dict, res: dict) -> list[str]:
    """The odd-one-out section and the verdict it decides: the intruder found in at least
    `PASS_ODD_SHARE` of rounds on every set, and the names' pooled bar. The group calls stay
    in the report for the record; they no longer decide."""
    lines = ["The group calls above are kept for the record: \"one kind\" could not fail, so the "
             "odd-one-out test below decides the groups (the user's call of 2026-12-16).", "",
             "## Odd one out", "",
             f"| Set | Rounds | Found | Share (chance 1 in {ODD_SHOWN + 1}) | Pass (>= {PASS_ODD_SHARE:.0%}) |",
             "|---|---:|---:|---:|---|"]
    for s in sets:
        r = odd["per_set"][s["name"]]
        lines.append(f"| {s['name']} | {r['rounds']} | {r['found']} | {pct(r['share'])} | {r['pass']}"
                     + (f" ({r['missing']} unanswered)" if r["missing"] else "") + " |")
    lines += ["", f"Per group (weak under {WEAK_GROUP_SHARE:.0%}):", "",
              "| Set | Group | Size | Name | Found | Share | Weak |", "|---|---:|---:|---|---:|---:|---|"]
    for s in sets:
        rule = judged_rule(sets)
        for grp in s["groupings"][rule]["groups"]:
            g = odd["per_group"].get((s["name"], grp["index"]))
            if g is None:
                continue
            lines.append(f"| {s['name']} | {grp['index'] + 1} | {grp['size']} | {grp['name'] or '(none)'} | "
                         f"{g['found']} / {g['rounds']} | {pct(g['share'])} | {'weak' if g['weak'] else ''} |")
    passes = [r["pass"] for r in odd["per_set"].values()]
    verdict = None if None in passes or res["names_pass"] is None else (all(passes) and res["names_pass"])
    lines += ["", f"**Verdict: {verdict_word(verdict)}** (odd one out per set, and the names pooled)"]
    return lines


def load_judged(arg: str, work: Path) -> dict:
    """A judgements file, looked for as given, then in the work folder; a file in neither
    place stops the report rather than reading as nothing judged."""
    path = Path(arg)
    if not path.is_file():
        path = work / arg
    if not path.is_file():
        sys.exit(f"no judgements file {arg!r}, as given or in the work folder")
    return json.loads(path.read_text(encoding="utf-8"))


def cmd_report(args) -> None:
    work = Path(args.work)
    sets = [load_groups(work, n) for n in args.names]
    extra = [load_groups(work, n) for n in (args.data_only or [])]
    rule = judged_rule(sets)
    judged = load_judged(args.judged, work)
    fp = fingerprint(sets, rule)
    if judged.get("_sheet") != fp:
        sys.exit(f"the judgements were made on sheet {judged.get('_sheet')!r}, not on these groupings "
                 f"({fp}): regrouped since, or another --names list")
    res = score(sets, rule, judged)
    odd = None
    if getattr(args, "odd", None):
        answers = load_judged(args.odd, work)
        key = load_json(work / "odd-key.json", None)
        if key is None:
            sys.exit("no odd-key.json in the work folder: run `odd` first")
        ofp = odd_fingerprint(sets, rule, key["rounds"])
        if key.get("fingerprint") != ofp or answers.get("_sheet") != ofp:
            sys.exit(f"the odd-one-out answers ({answers.get('_sheet')!r}) or key ({key.get('fingerprint')!r}) "
                     f"were not made on these groupings ({ofp})")
        odd = score_odd(sets, key["rounds"], answers)
    picks = ", ".join(f"{s['name']} k={s['k_silhouette']}" for s in sets)
    lines = ["# Content balance: the measurement's report", "",
             f"Judged groupings: **{rule}** (silhouette picks {picks}; sensible "
             f"{SIL_K_OK[0]} to {SIL_K_OK[1]}). Sheet {fp}.", "",
             "## Coverage", "",
             "| Set | Dataset | Captioned only | Images | File missing | Stored | Computed | No vector | "
             "Tag captions | Prose captions | No caption |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in sets + extra:
        v, c = s["vectors"], s.get("captions", {})
        lines.append(f"| {s['name']} | {s['dataset']} | {s['captioned_only']} | {s['images'] + s['missing_files']} | "
                     f"{s['missing_files']} | {v.get('stored', 0)} | {v.get('computed', 0)} | {v.get('no_vector', 0)} | "
                     f"{c.get('tags', 0)} | {c.get('prose', 0)} | {c.get('none', 0)} |")
    lines += ["", "## The pass mark", "",
              f"| Set | Groups | Images one kind | Mixed | Unclear | Unclear share (max {UNCLEAR_MAX_SHARE:.0%}) | "
              f"Share one kind | Pass (>= {PASS_COHERENT_SHARE:.0%}) |",
              "|---|---:|---:|---:|---:|---:|---:|---|"]
    for s in sets:
        r = res["per_set"][s["name"]]
        lines.append(f"| {s['name']} | {s['groupings'][rule]['k']} | {r['one']} | {r['mixed']} | "
                     f"{r['unclear']} | {pct(r['unclear_share'])} | {pct(r['share'])} | {r['pass']} |")
    n = res["names"]
    lines += ["", f"Names, pooled: right {n.get('right', 0)}, partly {n.get('partly', 0)}, "
              f"wrong {n.get('wrong', 0)}, unnamed {n.get('unnamed', 0)}: "
              f"{pct(res['name_share'])} right or partly (pass at {PASS_NAME_SHARE:.0%}): {res['names_pass']}.",
              ""]
    if odd is None:
        lines.append(f"**Verdict: {verdict_word(res['verdict'])}**"
                     + (f" ({len(res['missing'])} calls missing)" if res["missing"] else "")
                     + ("; a set is over the unclear cap" if any(r["too_unclear"] for r in res["per_set"].values()) else ""))
    else:
        lines += odd_lines(sets, odd, res)
    lines += [
              "", "## Group sizes (the findings' threshold data)", "",
              "| Set | Rule | k | Images | Largest share | "
              + " | ".join(f"Under {round(f * 100)}%: groups / images" for f in SMALL_GROUP_SHARES) + " |",
              "|---|---|---:|---:|---:|" + "---:|" * len(SMALL_GROUP_SHARES)]
    for s in sets + extra:
        for r in ("silhouette", "count"):
            g = s["groupings"][r]
            st = size_stats([grp["size"] for grp in g["groups"]])
            cells = " | ".join(f"{st[f'under_{round(f * 100)}pct']['groups']} / {st[f'under_{round(f * 100)}pct']['images']}"
                               for f in SMALL_GROUP_SHARES)
            lines.append(f"| {s['name']} | {r} | {g['k']} | {st['images']} | {pct(st['largest_share'])} | {cells} |")
    lines += ["", "## Timing", "", "| Set | Vectors | Total s | k-means s | Silhouette s |", "|---|---:|---:|---:|---:|"]
    for s in sets + extra:
        v = sum(s["vectors"].get(k, 0) for k in ("stored", "computed"))
        t = s["seconds"]
        lines.append(f"| {s['name']} | {v} | {t['total']} | {t['kmeans']} | {t['silhouette']} |")
    for t in load_json(work / "timing.json", {}).get("runs", []):
        lines.append(f"| resampled | {t['vectors']} | {t['total']} | {t['kmeans']} | {t['silhouette']} |")
    out = work / "report.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    print("\n".join(lines))
    print(f"\nwrote {out}")


# ── time ───────────────────────────────────────────────────────────────────────


def resample(x: np.ndarray, size: int, seed: int = SEED, jitter: float = 0.007) -> np.ndarray:
    """`size` unit vectors drawn from the rows of `x` with a little Gaussian jitter, so a
    larger set keeps real vectors' structure (a jitter of 0.007 per dimension leaves a
    cosine of about 0.98 to the source row)."""
    rng = np.random.default_rng(seed + 2)
    base = x[rng.integers(len(x), size=size)]
    return normalise(base + rng.normal(0.0, jitter, base.shape).astype(np.float32))


def cmd_time(args) -> None:
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    rows, _ = load_rows(Path(args.db), args.dataset, False)
    _, x, _, _, counts = assemble(rows, None)
    print(f"numpy {np.__version__}, {os.cpu_count()} CPUs, OMP_NUM_THREADS="
          f"{os.environ.get('OMP_NUM_THREADS', 'unset')}; {len(x)} source vectors {counts}")
    runs = []
    for size in args.sizes:
        xs = resample(x, size)
        t0 = time.perf_counter()
        chosen = choose_groupings(xs, SEED)
        total = time.perf_counter() - t0
        runs.append({"vectors": size, "total": round(total, 3), "kmeans": round(chosen["seconds_kmeans"], 3),
                     "silhouette": round(chosen["seconds_silhouette"], 3), "k_silhouette": chosen["k_silhouette"]})
        print(f"  {size} vectors: {total:.2f} s (k-means {chosen['seconds_kmeans']:.2f} s, "
              f"silhouette {chosen['seconds_silhouette']:.2f} s), silhouette pick k={chosen['k_silhouette']}")
    save_json(work / "timing.json", {"numpy": np.__version__, "cpus": os.cpu_count(), "runs": runs})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("group")
    p.add_argument("--db", required=True, help="the dataset database, opened read-only")
    p.add_argument("--dataset", required=True)
    p.add_argument("--captioned-only", action="store_true")
    p.add_argument("--vectors-npz", help="computed vectors (look_for.py rank's clip-computed-*.npz)")
    p.add_argument("--name", required=True, help="alias used in the work folder's file names")
    p.add_argument("--work", required=True)

    p = sub.add_parser("sheet")
    p.add_argument("--names", nargs="+", required=True)
    p.add_argument("--work", required=True)

    p = sub.add_parser("report")
    p.add_argument("--names", nargs="+", required=True, help="the judged sets")
    p.add_argument("--data-only", nargs="*", help="sets grouped for the size and timing data only")
    p.add_argument("--work", required=True)
    p.add_argument("--judged", required=True)
    p.add_argument("--odd", help="the odd-one-out answers (odd-one-out.json): they then decide the groups")

    p = sub.add_parser("odd")
    p.add_argument("--names", nargs="+", required=True)
    p.add_argument("--work", required=True)

    p = sub.add_parser("time")
    p.add_argument("--db", required=True)
    p.add_argument("--dataset", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--sizes", nargs="+", type=int, default=[20000, 40000])

    args = ap.parse_args()
    {"group": cmd_group, "sheet": cmd_sheet, "odd": cmd_odd, "report": cmd_report,
     "time": cmd_time}[args.cmd](args)


if __name__ == "__main__":
    main()

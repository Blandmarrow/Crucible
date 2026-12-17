"""Content groups' algorithm (M12 batch H): spherical k-means over the stored CLIP vectors,
and names for the groups from the captions. Pure numpy and torch-free, so CI runs it.

Moved word for word from `backend/scripts/content_groups.py`, the H1 harness that measured
it (`docs/dev/analyst/content-measurement.md`); the harness now imports it from here, so
what was measured and what the app runs cannot drift apart. The silhouette stayed in the
harness: the app picks k by the count rule alone (batch H's ruling 17). The app's use of it
is `services/content_groups_service.py`; the record is `docs/dev/analyst/content-groups.md`.
"""

from __future__ import annotations

import math
from collections import Counter

import numpy as np

SEED = 0
K_MIN, K_MAX = 2, 12          # the range of k
COUNT_K_DIVISOR = 20          # the count rule: k = clamp(round(sqrt(n / 20)), 2, 12)
FIT_CAP = 20000               # above this many vectors, centres come from a sample of this many
N_INIT = 4                    # k-means++ starts; the best total cosine wins
MAX_ITER = 50
MIN_VECTORS = 30              # a grouping needs at least this many vectors

NAME_TERMS = 3                # a name is this many terms
NAME_MIN_SHARE = 0.25         # a term must be in at least this share of the group's captions
NAME_MIN_COUNT = 3            # ... and in at least this many of its images
NAME_MIN_LIFT = 1.5           # ... and this many times as often as in the rest of the dataset
NAME_MIN_CAPTIONED = 5        # a group with fewer captioned images is "Group N"

# A stored CLIP ViT-L/14 vector: 768 float16 values.
VECTOR_BYTES = 768 * 2

# ── Vectors ────────────────────────────────────────────────────────────────────


def normalise(mat: np.ndarray) -> np.ndarray:
    """Rows as float32 unit vectors; a zero row stays zero."""
    mat = np.asarray(mat, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    return mat / np.where(norms == 0, 1, norms)


def vector_from_blob(blob: bytes | None) -> np.ndarray | None:
    """A stored `clip_embedding`: 768 float16s. Anything else is no vector."""
    if blob is None or len(blob) != VECTOR_BYTES:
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


def count_k(n: int) -> int:
    return int(min(K_MAX, max(K_MIN, round(math.sqrt(n / COUNT_K_DIVISOR)))))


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
    # From the n x k product, not `x * centres[labels]`, which would hold two more arrays
    # the size of `x` (the H2a review measured 1.2 GB at 100,000 vectors).
    cos = (x @ centres.T)[np.arange(len(x)), labels]
    names = name_groups(labels, captions, k)
    groups = []
    for g in range(k):
        idx = np.flatnonzero(labels == g)
        assert len(idx), "spherical_kmeans never returns an empty group"
        order = sorted(idx.tolist(), key=lambda i: (-float(cos[i]), ids[i]))
        groups.append({"index": g, "size": len(idx), **names[g],
                       "members": [[ids[i], round(float(cos[i]), 5)] for i in order]})
    return {"k": k, "groups": groups}


def group_by_count(ids: list[str], x: np.ndarray, captions: list[str | None],
                   seed: int = SEED) -> dict:
    """The app's grouping (ruling 17): k by the count rule, then `describe`. `x` holds the
    vectors of `ids` as float32, in the same order; they are normalised here, **in place**,
    to save a copy. CPU-bound: the caller runs it off the event loop."""
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    x /= np.where(norms == 0, 1, norms)
    labels, centres = spherical_kmeans(x, count_k(len(x)), seed)
    return describe(ids, x, labels, centres, captions)

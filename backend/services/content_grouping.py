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
MIN_VECTORS = 30              # an auto grouping needs at least this many vectors
MIN_CUSTOM_VECTORS = 1        # a custom grouping works from 1 vector upwards
MAX_CUSTOM_GROUPS = 100
MAX_PHRASES_PER_GROUP = 20
MAX_EXAMPLES_PER_GROUP = 50

STRICTNESS_VALUES = ("off", "loose", "balanced", "strict")
OTHER_GROUP_NAME = "Other / Unmatched"

# Scale-free cutoffs on the globally z-scored score matrix Z (mean=0, std=1).
# 2+ groups: require top1 >= floor AND (top1 - top2) >= min_gap.
CUTOFF_MULTI: dict[str, tuple[float, float]] = {
    "loose": (0.0, 0.15),
    "balanced": (0.35, 0.30),
    "strict": (0.70, 0.50),
}
# 1 group: `off` is disallowed; require top1 >= floor on Z[:, 0].
CUTOFF_SINGLE: dict[str, float] = {
    "loose": 0.0,
    "balanced": 0.50,
    "strict": 1.00,
}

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
    if not np.isfinite(x).all():
        np.nan_to_num(x, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    x /= np.where(norms == 0, 1, norms)
    labels, centres = spherical_kmeans(x, count_k(len(x)), seed)
    return describe(ids, x, labels, centres, captions)


# ── User-chosen custom groups (Decision 22) ───────────────────────────────────


# Gentle vector subtraction weight for optional custom-group `exclude_phrases`
# (`normalize(v_pos - EXCLUDE_WEIGHT * v_neg)`). Measured offline on Warcraft and
# Anime-2000s: 0.25 gave steady gains on single-group and multi-group splits without
# collapsing close pairs the way 0.5–1.0 plain subtraction did.
EXCLUDE_WEIGHT = 0.25


def resolve_custom_specs(
    ids: list[str],
    specs: list[dict],
    *,
    example_vecs: dict[str, np.ndarray] | None = None,
) -> list[dict]:
    """Resolve each custom group spec against the dataset's valid vector-bearing `ids`
    (plus any external same-dataset vectors passed via `example_vecs`, e.g. when
    `search_visual` scopes candidate `ids` to a `filter_number` subset).

    - Missing/vectorless example IDs are skipped cleanly.
    - If a group has explicit `phrases`, those are used.
    - If it has no `phrases` and at least one valid example, it is example-only (no GPU text
      encoding needed unless `exclude_phrases` are supplied).
    - If it has neither explicit `phrases` nor valid examples, it falls back to `[name]`.
    """
    valid_set = set(ids)
    if example_vecs:
        valid_set |= set(example_vecs)
    resolved: list[dict] = []
    for spec in specs:
        name = spec["name"]
        raw_phrases = list(spec.get("phrases") or [])
        exclude_phrases = list(spec.get("exclude_phrases") or [])
        valid_examples = list(dict.fromkeys(
            eid for eid in (spec.get("example_image_ids") or []) if eid in valid_set
        ))
        if raw_phrases:
            eff_phrases = raw_phrases
        elif valid_examples:
            eff_phrases = []
        else:
            eff_phrases = [name]
        resolved.append({
            "name": name,
            "phrases": eff_phrases,
            "exclude_phrases": exclude_phrases,
            "example_image_ids": valid_examples,
        })
    return resolved


def _global_z(mat: np.ndarray) -> np.ndarray:
    """Standardise an entire score matrix using its global mean and standard deviation,
    preserving true class imbalance across groups."""
    mean = float(mat.mean())
    std = float(mat.std())
    if not np.isfinite(mean) or not np.isfinite(std) or std < 1e-6:
        return np.zeros_like(mat, dtype=np.float32)
    return ((mat - mean) / std).astype(np.float32)


def _unit_mean(vecs: list[np.ndarray]) -> np.ndarray:
    proto = np.stack(vecs).astype(np.float32).mean(axis=0)
    norm = float(np.linalg.norm(proto))
    if not np.isfinite(norm) or norm <= 1e-12:
        return np.zeros_like(proto, dtype=np.float32)
    return proto / norm


def _normalize_vec(v: np.ndarray) -> np.ndarray:
    arr = np.asarray(v, dtype=np.float32)
    if not np.isfinite(arr).all():
        arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    norm = float(np.linalg.norm(arr))
    if not np.isfinite(norm) or norm <= 1e-12:
        return np.zeros_like(arr, dtype=np.float32)
    return arr / norm


def group_custom(
    ids: list[str],
    x: np.ndarray,
    specs: list[dict],
    phrase_vecs: dict[str, np.ndarray],
    strictness: str,
    *,
    independent: bool = False,
    example_vecs: dict[str, np.ndarray] | None = None,
) -> dict:
    """Assign each vector in `x` (normalised in place) to one of the user's custom groups or
    to `Other / Unmatched`, blending text phrases and example images 50/50 after global
    modality z-scoring (Decision 22).

    When `independent=True`, each group is scored, z-scored, and thresholded on its own
    (`CUTOFF_SINGLE[strictness]`) so images can belong to multiple groups and adding,
    editing, or pausing one group never changes another group's members or scores.
    Pure numpy and CPU-bound."""
    n = len(ids)
    g = len(specs)
    if n < MIN_CUSTOM_VECTORS:
        raise ValueError("At least one vector is required for custom grouping")
    if g < 1 or g > MAX_CUSTOM_GROUPS:
        raise ValueError(f"Custom grouping requires 1 to {MAX_CUSTOM_GROUPS} groups")
    if independent and strictness == "off":
        raise ValueError("Strictness 'off' is not allowed in independent mode")
    if g == 1 and strictness == "off":
        raise ValueError("Strictness 'off' is not allowed with a single custom group")
    if strictness not in STRICTNESS_VALUES:
        raise ValueError(f"Invalid strictness: {strictness}")

    if not np.isfinite(x).all():
        np.nan_to_num(x, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    x /= np.where(norms == 0, 1, norms)
    id_to_idx = {img_id: i for i, img_id in enumerate(ids)}
    norm_examples = (
        {eid: _normalize_vec(v) for eid, v in example_vecs.items()}
        if example_vecs else {}
    )

    def _example_vec(eid: str) -> np.ndarray:
        return x[id_to_idx[eid]] if eid in id_to_idx else norm_examples[eid]

    resolved = resolve_custom_specs(ids, specs, example_vecs=norm_examples or None)

    if independent:
        floor = CUTOFF_SINGLE[strictness]
        text_cols: list[int] = []
        text_protos: list[np.ndarray] = []
        img_cols: list[int] = []
        img_protos: list[np.ndarray] = []
        img_only_neg_cols: list[int] = []
        img_only_neg_protos: list[np.ndarray] = []

        for gi, spec in enumerate(resolved):
            neg_proto = (
                _unit_mean([phrase_vecs[p] for p in spec["exclude_phrases"]])
                if spec["exclude_phrases"]
                else None
            )
            if spec["phrases"]:
                pos_proto = _unit_mean([phrase_vecs[p] for p in spec["phrases"]])
                if neg_proto is not None:
                    shifted = pos_proto - EXCLUDE_WEIGHT * neg_proto
                    s_norm = float(np.linalg.norm(shifted))
                    pos_proto = (shifted / s_norm) if (np.isfinite(s_norm) and s_norm > 1e-12) else pos_proto
                text_cols.append(gi)
                text_protos.append(pos_proto)
            elif neg_proto is not None:
                img_only_neg_cols.append(gi)
                img_only_neg_protos.append(neg_proto)
            if spec["example_image_ids"]:
                img_cols.append(gi)
                img_protos.append(_unit_mean([_example_vec(eid) for eid in spec["example_image_ids"]]))

        t_mat = x @ np.stack(text_protos).T if text_protos else None
        t_idx = {gi: col_i for col_i, gi in enumerate(text_cols)}
        i_mat = x @ np.stack(img_protos).T if img_protos else None
        i_idx = {gi: col_i for col_i, gi in enumerate(img_cols)}
        neg_mat = x @ np.stack(img_only_neg_protos).T if img_only_neg_protos else None
        neg_idx = {gi: col_i for col_i, gi in enumerate(img_only_neg_cols)}

        matched_any = np.zeros(n, dtype=bool)
        best_z = np.full(n, -np.inf, dtype=np.float32)
        groups: list[dict] = []
        for gi, spec in enumerate(resolved):
            t_z: np.ndarray | None = None
            if gi in t_idx:
                assert t_mat is not None
                ti = t_idx[gi]
                t_z = _global_z(t_mat[:, ti:ti + 1])[:, 0]

            i_z: np.ndarray | None = None
            if gi in i_idx:
                assert i_mat is not None
                ii = i_idx[gi]
                i_z = _global_z(i_mat[:, ii:ii + 1])[:, 0]
                if t_z is None and gi in neg_idx:
                    assert neg_mat is not None
                    ni = neg_idx[gi]
                    neg_z = _global_z(neg_mat[:, ni:ni + 1])[:, 0]
                    i_z = i_z - EXCLUDE_WEIGHT * neg_z

            if t_z is not None and i_z is not None:
                col = 0.5 * t_z + 0.5 * i_z
            elif t_z is not None:
                col = t_z
            else:
                assert i_z is not None
                col = i_z

            z_col = _global_z(col[:, None])[:, 0]
            idx = np.flatnonzero(z_col >= floor)
            ranked = sorted(idx.tolist(), key=lambda i: (-float(z_col[i]), ids[i]))
            matched_any[idx] = True
            best_z = np.maximum(best_z, z_col)
            groups.append({
                "index": gi,
                "kind": "custom",
                "size": len(ranked),
                "name": spec["name"],
                "category": "Custom",
                "terms": [],
                "phrases": spec["phrases"],
                "exclude_phrases": spec["exclude_phrases"],
                "example_image_ids": spec["example_image_ids"],
                "members": [[ids[i], round(float(z_col[i]), 5)] for i in ranked],
            })

        other_idx = np.flatnonzero(~matched_any)
        if len(other_idx) > 0:
            # Lowest best-match score first: rank 0 is the clearest unmatched image.
            other_ranked = sorted(other_idx.tolist(), key=lambda i: (float(best_z[i]), ids[i]))
            groups.append({
                "index": g,
                "kind": "other",
                "size": len(other_ranked),
                "name": OTHER_GROUP_NAME,
                "category": "Custom",
                "terms": [],
                "phrases": [],
                "exclude_phrases": [],
                "example_image_ids": [],
                "members": [[ids[i], round(float(best_z[i]), 5)] for i in other_ranked],
            })

        return {"k": len(groups), "groups": groups}

    text_cols: list[int] = []
    text_protos: list[np.ndarray] = []
    img_cols: list[int] = []
    img_protos: list[np.ndarray] = []
    img_only_neg_protos: dict[int, np.ndarray] = {}

    for gi, spec in enumerate(resolved):
        neg_proto = (
            _unit_mean([phrase_vecs[p] for p in spec["exclude_phrases"]])
            if spec["exclude_phrases"]
            else None
        )
        if spec["phrases"]:
            pos_proto = _unit_mean([phrase_vecs[p] for p in spec["phrases"]])
            if neg_proto is not None:
                shifted = pos_proto - EXCLUDE_WEIGHT * neg_proto
                s_norm = float(np.linalg.norm(shifted))
                pos_proto = (shifted / s_norm) if (np.isfinite(s_norm) and s_norm > 1e-12) else pos_proto
            text_cols.append(gi)
            text_protos.append(pos_proto)
        elif neg_proto is not None:
            # Example-only group with explicit exclude phrases: apply the same gentle
            # weight against the negative text vector's z-scored cosines below.
            img_only_neg_protos[gi] = neg_proto
        if spec["example_image_ids"]:
            img_cols.append(gi)
            img_protos.append(_unit_mean([_example_vec(eid) for eid in spec["example_image_ids"]]))

    text_z_map: dict[int, np.ndarray] = {}
    if text_protos:
        t_mat = x @ np.stack(text_protos).T
        t_z = _global_z(t_mat)
        for col_i, gi in enumerate(text_cols):
            text_z_map[gi] = t_z[:, col_i]

    img_z_map: dict[int, np.ndarray] = {}
    if img_protos:
        i_mat = x @ np.stack(img_protos).T
        i_z = _global_z(i_mat)
        for col_i, gi in enumerate(img_cols):
            col_scores = i_z[:, col_i]
            if gi in img_only_neg_protos:
                neg_z = _global_z((x @ img_only_neg_protos[gi])[:, None])[:, 0]
                col_scores = col_scores - EXCLUDE_WEIGHT * neg_z
            img_z_map[gi] = col_scores

    scores = np.empty((n, g), dtype=np.float32)
    for gi in range(g):
        has_t = gi in text_z_map
        has_i = gi in img_z_map
        if has_t and has_i:
            scores[:, gi] = 0.5 * text_z_map[gi] + 0.5 * img_z_map[gi]
        elif has_t:
            scores[:, gi] = text_z_map[gi]
        else:
            scores[:, gi] = img_z_map[gi]

    # Re-standardise combined scores globally so the scale-free cutoff sees exact mean=0, std=1
    # regardless of whether groups used text-only, example-only, or a 50/50 blend.
    z = _global_z(scores)

    if g == 1:
        top1 = z[:, 0]
        floor = CUTOFF_SINGLE[strictness]
        assigned = np.where(top1 >= floor, 0, -1)
    else:
        order = np.argsort(-z, axis=1, kind="stable")
        top1_idx = order[:, 0]
        top1 = z[np.arange(n), top1_idx]
        top2 = z[np.arange(n), order[:, 1]]
        gap = top1 - top2
        if strictness == "off":
            assigned = top1_idx
        else:
            floor, min_gap = CUTOFF_MULTI[strictness]
            assigned = np.where((top1 >= floor) & (gap >= min_gap), top1_idx, -1)

    groups: list[dict] = []
    for gi, spec in enumerate(resolved):
        idx = np.flatnonzero(assigned == gi)
        ranked = sorted(idx.tolist(), key=lambda i: (-float(z[i, gi]), ids[i]))
        groups.append({
            "index": gi,
            "kind": "custom",
            "size": len(ranked),
            "name": spec["name"],
            "category": "Custom",
            "terms": [],
            "phrases": spec["phrases"],
            "exclude_phrases": spec["exclude_phrases"],
            "example_image_ids": spec["example_image_ids"],
            "members": [[ids[i], round(float(z[i, gi]), 5)] for i in ranked],
        })

    other_idx = np.flatnonzero(assigned == -1)
    if len(other_idx) > 0:
        # Lowest best-match score first: rank 0 is the clearest unmatched image.
        other_ranked = sorted(other_idx.tolist(), key=lambda i: (float(top1[i]), ids[i]))
        groups.append({
            "index": g,
            "kind": "other",
            "size": len(other_ranked),
            "name": OTHER_GROUP_NAME,
            "category": "Custom",
            "terms": [],
            "phrases": [],
            "exclude_phrases": [],
            "example_image_ids": [],
            "members": [[ids[i], round(float(top1[i]), 5)] for i in other_ranked],
        })

    return {"k": len(groups), "groups": groups}

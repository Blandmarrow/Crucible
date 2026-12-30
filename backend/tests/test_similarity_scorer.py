"""The blend weights and the layer slicer — the two things `combined` scoring is.

`backend/ml/similarity_scorer.py` is numpy-only by design, so all of this runs on a
torch-free runner. That is the point: while `slice_layer_embedding` lived in
`dino_scorer` (which is `import torch` at module scope), the quality router's
combined branch could not even be imported in CI, and the blend weights had no
coverage of any kind.

A silent retune has no symptom a user could report — every score simply moves — so
the constants are asserted directly, and so is the fact that the two independent
implementations of the blend agree.
"""
import ast
from pathlib import Path

import numpy as np
import pytest

from backend.ml.similarity_scorer import (
    DEFAULT_DINO_LAYER,
    STYLE_CLIP_WEIGHT,
    STYLE_DINO_WEIGHT,
    _LAYER_BLOB_SIZE,
    blend_scores,
    compute_combined_similarity,
    compute_style_similarity,
    slice_layer_embedding,
)

_DIM = 768
_LAYERS = 12


def _emb(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(_DIM).astype(np.float32)
    v /= np.linalg.norm(v)
    return v.astype(np.float16).tobytes()


def _layer_emb(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    m = rng.standard_normal((_LAYERS, _DIM)).astype(np.float32)
    m /= np.linalg.norm(m, axis=1, keepdims=True)
    return m.astype(np.float16).tobytes()


def test_the_shipped_blend_is_30_70():
    """The constants *and* that the function actually applies them.

    Asserting only the constants would pass a `blend_scores` that ignored them, and
    a silent retune has no other symptom — every score simply moves.
    """
    assert STYLE_CLIP_WEIGHT == 0.30
    assert STYLE_DINO_WEIGHT == 0.70
    assert blend_scores([0.5], [0.9]) == [round(0.30 * 0.5 + 0.70 * 0.9, 4)]


def test_the_weights_sum_to_one():
    """A `0.30/0.62` typo puts every score off-scale with nothing else to see."""
    assert STYLE_CLIP_WEIGHT + STYLE_DINO_WEIGHT == pytest.approx(1.0)


def test_the_default_dino_layer_is_the_measured_one():
    """Layer 7, not the final embedding. The sweep in `style_gate_report.md` put the
    final embedding last on every model and every dataset tested, and the crossed
    runs that followed put the style-over-subject crossover at about layer 7 — see
    `docs/dev/quality/style-evaluation.md` § Which layer, and why it moved twice."""
    assert DEFAULT_DINO_LAYER == 7
    assert 1 <= DEFAULT_DINO_LAYER <= _LAYERS


def test_blend_scores_matches_compute_combined_similarity():
    """The test that makes the single source of truth real.

    `compute_combined_similarity` and `routers/quality.py`'s per-layer loop are two
    implementations of one blend; both now route through `blend_scores`. This pins
    the first half of that — that delegating changed nothing.
    """
    ref_clip = [_emb(1), _emb(2)]
    cand_clip = [_emb(10), _emb(11), _emb(12)]
    ref_dino = [_emb(21), _emb(22)]
    cand_dino = [_emb(30), _emb(31), _emb(32)]

    combined = compute_combined_similarity(ref_clip, cand_clip, ref_dino, cand_dino)
    by_hand = blend_scores(
        compute_style_similarity(ref_clip, cand_clip),
        compute_style_similarity(ref_dino, cand_dino),
    )
    assert combined == by_hand


def test_blend_scores_returns_json_serialisable_floats():
    """A numpy scalar reaching the `dino_layer_scores` JSON column is not encodable."""
    clip = compute_style_similarity([_emb(1)], [_emb(2)])
    dino = compute_style_similarity([_emb(3)], [_emb(4)])
    for v in blend_scores(clip, dino):
        assert type(v) is float


def test_slice_layer_embedding_returns_the_right_slice():
    blob = _layer_emb(7)
    for layer in range(1, _LAYERS + 1):
        got = slice_layer_embedding(blob, layer)
        assert got == blob[(layer - 1) * _DIM * 2 : layer * _DIM * 2]
        assert len(got) == _DIM * 2


def test_slice_layer_embedding_rejects_a_wrong_sized_blob():
    """Travels with the moved function. A `dino_embedding` (768 dims) passed where a
    per-layer blob (12 × 768) belongs must raise rather than silently slice garbage."""
    with pytest.raises(ValueError):
        slice_layer_embedding(_emb(1), 3)
    assert len(_layer_emb(1)) == _LAYER_BLOB_SIZE


@pytest.mark.parametrize("layer", [0, 13, -1])
def test_slice_layer_embedding_rejects_an_out_of_range_layer(layer):
    with pytest.raises(ValueError):
        slice_layer_embedding(_layer_emb(1), layer)


def test_the_frontend_default_layer_agrees_with_the_backend():
    """Cross-language drift guard.

    `frontend/src/constants/styleModes.ts` carries its own `DEFAULT_DINO_LAYER` —
    it has to, since the pickers cannot read Python — and nothing at runtime
    couples the two. If they drift, the picker offers a layer whose value is not
    the one the `*_all_layers` modes store as the headline, and the only symptom is
    a number that quietly disagrees with itself. Precedent: `test_scores_stale.py`'s
    AST guard and `test_video_lineage_mirrors.py`'s structural check.
    """
    import re

    ts = Path(__file__).resolve().parents[2] / "frontend/src/constants/styleModes.ts"
    m = re.search(r"export const DEFAULT_DINO_LAYER\s*=\s*(\d+)", ts.read_text(encoding="utf-8"))
    assert m, f"DEFAULT_DINO_LAYER not found in {ts} — was it renamed?"
    assert int(m.group(1)) == DEFAULT_DINO_LAYER, (
        f"{ts.name} says {m.group(1)}, similarity_scorer says {DEFAULT_DINO_LAYER}"
    )


def _torch_imports_in_module(mod_path: Path) -> list[str]:
    """Return relative paths under `mod_path` that import `torch`.

    When `mod_path` is a package `__init__.py`, every `.py` file under the
    package directory is scanned so splitting `similarity_scorer.py` into a
    package cannot hide a `torch` import in a submodule.
    """
    paths = sorted(mod_path.parent.rglob("*.py")) if mod_path.name == "__init__.py" else [mod_path]
    root = mod_path.parent
    hits: list[str] = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        if "torch" in imported:
            hits.append(path.relative_to(root).as_posix())
    return hits


def test_the_module_imports_no_torch():
    """The whole reason the slicer moved here. Structural, not a string search — the
    module docstring says "import torch" while explaining why it must not do it."""
    import backend.ml.similarity_scorer as mod

    hits = _torch_imports_in_module(Path(mod.__file__))
    assert not hits, f"similarity_scorer must stay numpy-only; torch imported in {hits}"


def test_no_torch_guard_scans_package_submodules(tmp_path):
    """Splitting `similarity_scorer.py` into a package must not hide a torch import (PM-028)."""
    pkg = tmp_path / "similarity_scorer"
    pkg.mkdir()
    init = pkg / "__init__.py"
    init.write_text("from .blend import blend_scores\n", encoding="utf-8")
    (pkg / "blend.py").write_text(
        "def blend_scores():\n    import torch\n    return torch\n",
        encoding="utf-8",
    )

    assert _torch_imports_in_module(init) == ["blend.py"]

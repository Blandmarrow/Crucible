"""Compatibility guards for SAM 3 on PyTorch >=2.16 (removed torch.jit.script)."""
from __future__ import annotations

import sys
import types

from backend.ml import sam3_predictor


def _make_fake_torch(*, with_script: bool) -> types.ModuleType:
    torch_mod = types.ModuleType("torch")
    torch_mod.__version__ = "2.16.0+cu132" if not with_script else "2.12.0+cu128"
    jit_mod = types.ModuleType("torch.jit")
    if with_script:
        jit_mod.script = object()  # type: ignore[attr-defined]
    torch_mod.jit = jit_mod  # type: ignore[attr-defined]
    return torch_mod


def test_ensure_torch_jit_script_shims_when_absent(monkeypatch) -> None:
    fake_torch = _make_fake_torch(with_script=False)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    sam3_predictor._ensure_torch_jit_script()

    assert hasattr(fake_torch.jit, "script")

    def sample(x: int) -> int:
        return x + 1

    # @torch.jit.script
    assert fake_torch.jit.script(sample) is sample
    # @torch.jit.script()
    assert fake_torch.jit.script()(sample) is sample
    # torch.jit.script(obj, optimize=True)
    sentinel = object()
    assert fake_torch.jit.script(sentinel, optimize=True) is sentinel


def test_ensure_torch_jit_script_preserves_existing(monkeypatch) -> None:
    fake_torch = _make_fake_torch(with_script=True)
    original = fake_torch.jit.script
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    sam3_predictor._ensure_torch_jit_script()

    assert fake_torch.jit.script is original


def test_load_sam3_sync_shims_before_importing_sam3(monkeypatch) -> None:
    """_ensure_torch_jit_script must run before `from sam3.model_builder import ...`."""
    fake_torch = _make_fake_torch(with_script=False)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    fake_safetensors_torch = types.ModuleType("safetensors.torch")
    fake_safetensors_torch.load_file = lambda *a, **kw: {}  # type: ignore[attr-defined]
    fake_safetensors = types.ModuleType("safetensors")
    fake_safetensors.torch = fake_safetensors_torch  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "safetensors", fake_safetensors)
    monkeypatch.setitem(sys.modules, "safetensors.torch", fake_safetensors_torch)

    seen_script_during_import = []

    class _ImportProbe:
        def find_spec(self, fullname, path, target=None):
            if fullname in ("sam3", "sam3.model_builder"):
                seen_script_during_import.append(hasattr(fake_torch.jit, "script"))
                raise RuntimeError("stop-after-import-check")
            return None

    # Ensure a real installed sam3 in sys.modules doesn't short-circuit the probe.
    for key in [k for k in list(sys.modules) if k == "sam3" or k.startswith("sam3.")]:
        monkeypatch.delitem(sys.modules, key, raising=False)

    probe = _ImportProbe()
    monkeypatch.setattr(sys, "meta_path", [probe, *sys.meta_path])

    try:
        sam3_predictor._load_sam3_sync()
    except RuntimeError as exc:
        assert "stop-after-import-check" in str(exc)

    assert seen_script_during_import == [True]

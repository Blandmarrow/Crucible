"""The caption check's storage: the hash, staleness, the filter and the sort (M12 5b-1).

A verdict is stale when the caption hash it was given (`caption_match_hash`) is not the
caption's current one (`caption_hash`, kept by `caption_text`'s ORM listener). A caption
edit changes `caption_hash`; a pixel rewrite NULLs `caption_match_hash` in
`utils.record_in_place`. Nothing sets a "stale" flag, so nothing can forget to.

The filter's four values come from one expression, `utils.caption_match_clause`, which
5b-2's health findings share. A Core `update(Image)` that wrote `caption_text` would skip
the listener and leave the hash wrong, so an AST guard here fails CI on one.
"""
import ast
from datetime import datetime
from pathlib import Path

from sqlalchemy import update

from backend.models.image import Image
from backend.models.versioning import VersionImageState
from backend.services import version_service
from backend.tests.conftest import API, api_env, run, upload_image
from backend.utils import CAPTION_MATCH_VALUES, caption_hash, record_in_place

BACKEND = Path(__file__).resolve().parent.parent


async def _caption(env, img_id: str, text: str) -> None:
    r = await env.client.put(f"{API}/captions/image/{img_id}", json={"caption_text": text})
    assert r.status_code == 200, r.text


async def _verdict(env, img_id: str, verdict: str = "no", logodds: float = -2.0) -> None:
    """Record a verdict on the caption as it stands, as 5b-2's job will."""
    async with env.Session() as db:
        img = await db.get(Image, img_id)
        img.caption_match_verdict = verdict
        img.caption_match_logodds = logodds
        img.caption_match_model = "fake-vision · thinking off · 768"
        img.caption_match_hash = img.caption_hash
        img.caption_match_at = datetime(2026, 12, 7, 12, 0)
        await db.commit()


async def _ids(env, ds_id: str, value: str) -> set[str]:
    r = await env.client.get(f"{API}/images/ids", params={"dataset_id": ds_id, "caption_match": value})
    assert r.status_code == 200, r.text
    count = await env.client.get(f"{API}/images/count", params={"dataset_id": ds_id, "caption_match": value})
    assert count.json()["count"] == len(r.json()["ids"])
    return set(r.json()["ids"])


# ── the hash ─────────────────────────────────────────────────────────────────


def test_the_hash_is_short_exact_and_total():
    assert caption_hash("a cat") == caption_hash("a cat")
    assert len(caption_hash("a cat")) == 16
    # Whitespace counts: the verdict was given on the text as sent.
    assert caption_hash("a cat") != caption_hash("a cat ")
    assert caption_hash(None) == caption_hash("")


def test_the_listener_keeps_the_hash_on_construction_and_assignment():
    img = Image(dataset_id="d", filename="a.png", file_path="/x/a.png", caption_text="a cat")
    assert img.caption_hash == caption_hash("a cat")
    img.caption_text = "a dog"
    assert img.caption_hash == caption_hash("a dog")
    assert img.caption_token_count == 2


def test_a_pixel_rewrite_forgets_the_hash_but_keeps_the_verdict():
    img = Image(dataset_id="d", filename="a.png", file_path="/x/a.png", caption_text="a cat")
    img.caption_match_verdict = "no"
    img.caption_match_hash = img.caption_hash
    record_in_place(img, "crop", x=0, y=0)
    assert img.caption_match_hash is None
    assert img.caption_match_verdict == "no"


# ── the filter ───────────────────────────────────────────────────────────────


def test_the_four_filter_values(tmp_path):
    """`no` is a *current* "no" only (the user's ruling of 2026-12-07); a stale one
    moves to `stale` and `needs_check`. An uncaptioned image is in none of them."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("d"))["id"]
            ids = {}
            for name in ("no", "yes", "unchecked", "blank", "edited", "cropped"):
                ids[name] = (await upload_image(env, ds, f"{name}.png"))["id"]
            for name in ("no", "yes", "unchecked", "edited", "cropped"):
                await _caption(env, ids[name], f"a picture called {name}")
            await _verdict(env, ids["no"], "no")
            await _verdict(env, ids["yes"], "yes", 3.0)
            await _verdict(env, ids["edited"], "no")
            await _caption(env, ids["edited"], "a better caption")
            await _verdict(env, ids["cropped"], "yes", 2.0)
            r = await env.client.post(
                f"{API}/images/{ids['cropped']}/crop",
                json={"x": 0, "y": 0, "width": 8, "height": 8, "replace": True},
            )
            assert r.status_code == 200, r.text

            assert await _ids(env, ds, "no") == {ids["no"]}
            assert await _ids(env, ds, "unchecked") == {ids["unchecked"]}
            assert await _ids(env, ds, "stale") == {ids["edited"], ids["cropped"]}
            assert await _ids(env, ds, "needs_check") == {
                ids["unchecked"], ids["edited"], ids["cropped"],
            }
    run(scenario())


def test_editing_a_caption_back_makes_the_verdict_current_again(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("d"))["id"]
            img = (await upload_image(env, ds, "a.png"))["id"]
            await _caption(env, img, "a cat")
            await _verdict(env, img, "no")
            await _caption(env, img, "a dog")
            assert await _ids(env, ds, "stale") == {img}
            await _caption(env, img, "a cat")
            assert await _ids(env, ds, "no") == {img}
            assert await _ids(env, ds, "stale") == set()
    run(scenario())


def test_an_unknown_value_is_a_400_on_all_three_endpoints(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("d"))["id"]
            for path in ("/images/", "/images/count", "/images/ids"):
                r = await env.client.get(f"{API}{path}", params={"dataset_id": ds, "caption_match": "maybe"})
                assert r.status_code == 400, (path, r.text)
                assert "caption_match" in r.json()["detail"]
    run(scenario())


def test_the_values_are_one_list():
    from typing import get_args

    from backend.schemas.health import FilterSpec

    literal = FilterSpec.model_fields["caption_match"].annotation
    assert set(get_args(get_args(literal)[0])) == set(CAPTION_MATCH_VALUES)


# ── the sort ─────────────────────────────────────────────────────────────────


def test_the_log_odds_sort_puts_unchecked_images_last(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("d"))["id"]
            ids = {}
            for name, lo in (("low", -4.0), ("none", None), ("high", 3.0), ("mid", -0.5)):
                ids[name] = (await upload_image(env, ds, f"{name}.png"))["id"]
                await _caption(env, ids[name], name)
                if lo is not None:
                    await _verdict(env, ids[name], "no" if lo < 0 else "yes", lo)
            for order, expected in (("asc", ["low", "mid", "high", "none"]),
                                    ("desc", ["high", "mid", "low", "none"])):
                r = await env.client.get(f"{API}/images/ids", params={
                    "dataset_id": ds, "sort": "caption_match_logodds", "order": order,
                })
                assert r.json()["ids"] == [ids[n] for n in expected], order
    run(scenario())


# ── restore of an old caption ─────────────────────────────────────────────────


def test_restoring_an_older_caption_from_an_unrecorded_snapshot_reads_as_stale(tmp_path):
    """A snapshot from before the mirror (NULL) leaves the verdict alone, but the
    caption it restores is not the one the verdict judged."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("d"))["id"]
            img = (await upload_image(env, ds, "a.png"))["id"]
            await _caption(env, img, "the old caption")
            async with env.Session() as db:
                vid = (await version_service.create_snapshot(db, ds, "v1", "")).id
                await db.execute(
                    update(VersionImageState).where(VersionImageState.version_id == vid)
                    .values(caption_match=None)
                )
                await db.commit()
            await _caption(env, img, "the new caption")
            await _verdict(env, img, "yes", 2.5)

            async with env.Session() as db:
                await version_service.restore_snapshot(db, ds, vid, pre_restore_snapshot=False)
            async with env.Session() as db:
                row = await db.get(Image, img)
            assert row.caption_text == "the old caption"
            assert row.caption_match_verdict == "yes"
            assert await _ids(env, ds, "stale") == {img}
    run(scenario())


# ── the guard: no Core write to caption_text ─────────────────────────────────


def _is_update_of_image(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call) or not node.args:
        return False
    name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
    first = node.args[0]
    return name in ("update", "sa_update") and isinstance(first, ast.Name) and first.id == "Image"


def _names_caption_text(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        if any(k.arg == "caption_text" for k in node.keywords):
            return True
        return any(_names_caption_text(a) for a in node.args)
    if isinstance(node, ast.Dict):
        return any(isinstance(k, ast.Constant) and k.value == "caption_text" for k in node.keys)
    if isinstance(node, (ast.List, ast.Tuple)):
        return any(_names_caption_text(e) for e in node.elts)
    return False


def _core_caption_writes(source: str, label: str) -> list[str]:
    """Every Core `update(Image)` that names `caption_text`: in a `.values(...)`
    keyword or dict, or in an executemany list passed beside it, plus raw SQL.

    Blind to a `**spread` whose keys are built elsewhere — no site spreads
    `caption_text` today, and `routers/captioning.py`'s spread is a rename's."""
    hits = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = " ".join(node.value.lower().split())
            if "update images set" in text and "caption_text" in text:
                hits.append(f"{label}:{node.lineno}")
        if not isinstance(node, ast.Call):
            continue
        # update(Image).where(...).values(caption_text=...) — walk down the chain.
        if isinstance(node.func, ast.Attribute) and node.func.attr == "values":
            inner = node.func.value
            while isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute):
                inner = inner.func.value
            if _is_update_of_image(inner) and _names_caption_text(node):
                hits.append(f"{label}:{node.lineno}")
        # db.execute(update(Image), [{"id": ..., "caption_text": ...}]) — executemany.
        if node.args and _is_update_of_image(node.args[0]) and any(
            _names_caption_text(a) for a in node.args[1:]
        ):
            hits.append(f"{label}:{node.lineno}")
    return hits


def _scan_core_caption_writes(backend_dir: Path = BACKEND) -> list[str]:
    hits = []
    for folder in ("routers", "services", "workers"):
        root = backend_dir / folder
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.py")):
            hits += _core_caption_writes(
                path.read_text(encoding="utf-8"),
                path.relative_to(backend_dir).as_posix(),
            )
    return hits


def test_no_router_or_service_writes_caption_text_through_core():
    hits = _scan_core_caption_writes()
    assert hits == [], (
        "A Core update(Image) writes caption_text, which skips the ORM listener and "
        f"leaves caption_hash and caption_token_count wrong: {hits}"
    )


def test_the_guard_scans_nested_subpackages(tmp_path):
    """Splitting a router/service/worker into a subpackage must not bypass the guard (PM-028)."""
    sub = tmp_path / "services" / "pkg" / "sub.py"
    sub.parent.mkdir(parents=True)
    sub.write_text(
        "def bad(db, img_id, text):\n"
        "    return db.execute(update(Image).where(Image.id == img_id).values(caption_text=text))\n",
        encoding="utf-8",
    )
    assert _scan_core_caption_writes(tmp_path) == ["services/pkg/sub.py:2"]


def test_the_guard_can_see_each_shape():
    shapes = [
        "update(Image).where(Image.id == i).values(caption_text=t)",
        "sa_update(Image).values({'caption_text': t})",
        "db.execute(update(Image), [{'id': i, 'caption_text': t}])",
        "db.execute(text('UPDATE images SET caption_text = :t'))",
    ]
    for src in shapes:
        assert _core_caption_writes(src, "x"), src
    assert not _core_caption_writes("update(Image).values(filename=f)", "x")
    assert not _core_caption_writes("img.caption_text = t", "x")


def test_every_mirror_and_derived_column_is_accounted_for():
    """The five verdict columns are mirrored as one dict, and none is a `*_score`,
    so the quality job's clear predicate never sees them."""
    from backend.utils import score_columns

    cols = {c.key for c in Image.__table__.columns}
    verdict_cols = {c for c in cols if c.startswith("caption_match_")}
    assert verdict_cols == set(version_service.caption_match_columns({}))
    assert not verdict_cols & score_columns(Image)
    assert set(version_service._PIXEL_QUALIFIERS) >= verdict_cols
    col = VersionImageState.__table__.columns["caption_match"]
    assert col.nullable is True and col.server_default is None
    assert "caption_match" in version_service._DIFF_COMPARE_FIELDS
    assert VersionImageState.caption_match in version_service._DIFF_COLS

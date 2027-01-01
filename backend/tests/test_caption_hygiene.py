"""Tests for ``backend/services/caption_hygiene.py``, live write-path sync, and the
``has_negations`` Alembic backfill migration (``c2e8a5d1f4b9``).
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from backend.models import Dataset, Image
from backend.routers import captioning as captioning_router
from backend.services import caption_hygiene, caption_service, dataset_service, tag_consolidation_service
from backend.services.caption_hygiene import has_negations, sync_negation_flag
from backend.tests.conftest import api_env, png_bytes, run, upload_image
from backend.utils import ALLOWED_FLAG_KEYS


# ── Phase 0 re-export contract ────────────────────────────────────────────────


def test_captioning_router_reexports_extracted_hygiene_helpers():
    names = (
        "_REFUSAL_RE",
        "_strip_refusals",
        "_THINKING_PREAMBLE_RE",
        "_has_thinking",
        "_strip_thinking",
        "_UNDERSCORE_RE",
        "_has_underscores",
        "_normalize_underscores",
        "_HEDGE_PREFIX_RE",
        "_has_hedges",
        "_strip_hedges",
        "_merge_tags_ci",
        "PREVIOUS_CAPTION",
        "_resolve_prompt",
    )
    for name in names:
        assert getattr(captioning_router, name) is getattr(caption_hygiene, name), name
    assert "has_negations" in ALLOWED_FLAG_KEYS


# ── has_negations: positives, negatives, tag-style skip ───────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "A misty valley at sunrise with no visible architecture.",
        "There are no people walking along the quiet pier.",
        "There is no text anywhere on the vintage poster.",
        "There's no background clutter behind the ceramic vase.",
        "There were no clouds above the snowy ridge.",
        "A portrait with no apparent logos or badges.",
        "The marble floor has no discernible cracks.",
        "A dark corridor with no other figures around.",
        "A serene forest clearing with no people in sight.",
        "An empty wooden bench with no signs of recent use.",
        "A sandy shoreline with no trace of footprints.",
        "A minimalist studio shot without any distractions.",
        "A clean product photograph without visible watermarks.",
        "The quiet plaza shows an absence of shadows.",
        "The barren hilltop is devoid of trees.",
        "The smooth stone wall lacks any texture.",
        "A clean banner free of text and watermarks.",
        "A coastal horizon free from any clouds.",
        "Her hands are not visible in the cropped frame.",
        "The driver's face isn't clearly shown behind the glass.",
        "The subject is not wearing a hat in this portrait.",
        "The far mountains cannot be seen through the fog.",
        "His expression couldn't be seen from this angle.",
        "Nothing else is visible in the dark studio backdrop.",
        "Nothing is in the background behind the brass lamp.",
        "None are present on the wooden dining table.",
        "No people appear anywhere along the cobblestone lane.",
        "A sunlit meadow stretches wide. No buildings line the horizon.",
    ],
)
def test_has_negations_detects_prose_visual_absence(text: str):
    assert has_negations(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   \n\t  ",
        # Tag-style captions (Danbooru / WD14) are skipped intentionally.
        "1girl, solo, no humans, outdoors, blue sky",
        "no_shoes, no_pupils, standing, park, sunlight",
        "scenery, no humans, mountain, sunset, clouds",
        "masterpiece, no text, no watermark, portrait",
        # Substring traps: must never match inside words.
        "A brass nozzle attached to a coiled green garden hose.",
        "A noble knight stands in a stone courtyard at dawn.",
        "A leather notebook rests beside a fountain pen on the desk.",
        "A wooden notice board hangs outside the village hall.",
        "A grand piano sits in the corner of a bright parlor.",
        "A woman in a silk kimono holds a red paper umbrella.",
        "A glowing neon sign reflects across the wet pavement.",
        # -less adjectives are positive descriptive phrasing, not visual-absence clauses.
        "She wears a sleeveless black dress under a cloudless blue sky.",
        "An endless golden wheat field stretches toward a flawless horizon.",
        # Ordinary descriptive prose.
        "A red fox standing alert in fresh powder snow at dusk.",
        "A steaming ceramic mug rests on a weathered oak table beside a window.",
        "A cheerful golden retriever runs freely across the wet grass.",
    ],
)
def test_has_negations_skips_clean_prose_traps_and_tags(text: str):
    assert has_negations(text) is False


def test_has_negations_handles_crlf_leading_spaces_and_stays_linear_on_newlines():
    assert has_negations("A quiet courtyard.\r\n  No people are present.") is True
    assert has_negations("  \tNo buildings line the horizon.") is True
    assert has_negations("A quiet courtyard.\n\nNo cars sit on the street.") is True

    # Disjoint sentence-boundary classes prevent O(N^2) backtracking on repeated newlines.
    adversarial = "\n" * 50_000 + "A sunny forest clearing."
    t0 = time.perf_counter()
    assert has_negations(adversarial) is False
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5, f"has_negations took {elapsed:.3f}s on 50k newlines"


# ── sync_negation_flag: never mutate JSON in place ────────────────────────────


def test_sync_negation_flag_copies_dict_and_handles_all_transitions():
    original = {"is_blurry": True}
    img = SimpleNamespace(quality_flags=original)

    # Clean caption on unflagged image -> no-op, same dict object untouched.
    assert sync_negation_flag(img, "A sunny meadow with wildflowers.") is False
    assert img.quality_flags is original
    assert original == {"is_blurry": True}

    # Negation caption -> copies dict, sets has_negations=True, preserves siblings.
    assert sync_negation_flag(img, "A sunny meadow with no visible buildings.") is True
    assert img.quality_flags is not original
    assert original == {"is_blurry": True}  # original was never mutated in place
    assert img.quality_flags == {"is_blurry": True, "has_negations": True}

    # Still negated -> no-op.
    flagged_ref = img.quality_flags
    assert sync_negation_flag(img, "There are no people on the hill.") is True
    assert img.quality_flags is flagged_ref

    # Edited to clean prose -> copies dict, clears to False, original flagged dict untouched.
    assert sync_negation_flag(img, "A sunlit hillside with pine trees.") is False
    assert img.quality_flags is not flagged_ref
    assert flagged_ref == {"is_blurry": True, "has_negations": True}
    assert img.quality_flags == {"is_blurry": True, "has_negations": False}

    # Already False -> no-op on empty caption.
    cleared_ref = img.quality_flags
    assert sync_negation_flag(img, "") is False
    assert img.quality_flags is cleared_ref


# ── Live write-path coverage ──────────────────────────────────────────────────


def test_live_caption_write_paths_sync_has_negations(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("neg-sync")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))

            # 1) set_caption sets & clears the flag.
            async with env.Session() as db:
                await caption_service.set_caption(
                    db, img["id"], "A quiet lakeside dock with no visible boats."
                )
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).quality_flags.get("has_negations") is True

            # 2) bulk_edit_captions find_replace (literal) clears it.
            async with env.Session() as db:
                res = await caption_service.bulk_edit_captions(
                    db, ds["id"], "find_replace", "with no visible boats", "at sunset"
                )
                assert res["affected"] == 1
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).quality_flags.get("has_negations") is False

            # 3) bulk_edit_captions append sets it again, then clear clears it.
            async with env.Session() as db:
                await caption_service.bulk_edit_captions(
                    db, ds["id"], "append", "There are no people nearby."
                )
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).quality_flags.get("has_negations") is True

            async with env.Session() as db:
                await caption_service.bulk_edit_captions(db, ds["id"], "clear", "")
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).quality_flags.get("has_negations") is False

            # 4) find_replace_captions (literal + regex) syncs it.
            async with env.Session() as db:
                await caption_service.set_caption(db, img["id"], "A bright wooden room.")
                await caption_service.find_replace_captions(
                    db, ds["id"], "wooden room", "room devoid of furniture", use_regex=False
                )
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).quality_flags.get("has_negations") is True

            async with env.Session() as db:
                await caption_service.find_replace_captions(
                    db, ds["id"], r"devoid of \w+", "with oak shelves", use_regex=True
                )
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).quality_flags.get("has_negations") is False

            # 5) tag_consolidation_service.apply & subsume sync it when rewriting captions.
            async with env.Session() as db:
                await caption_service.set_caption(
                    db, img["id"], "A bright room devoid of furniture."
                )
            async with env.Session() as db:
                await tag_consolidation_service.apply(
                    db, ds["id"],
                    {"A bright room devoid of furniture.": "A bright room with wooden chairs."},
                    None, "job-tc",
                )
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).quality_flags.get("has_negations") is False

    run(scenario())


def test_import_rescan_and_caption_import_sync_has_negations(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("neg-import")

            # 1) Folder import with a sidecar containing negative phrasing.
            src_dir = tmp_path / "src_folder"
            src_dir.mkdir()
            (src_dir / "one.png").write_bytes(png_bytes((20, 40, 60)))
            (src_dir / "one.txt").write_text(
                "A mountain road at twilight with no visible traffic.", encoding="utf-8"
            )
            (src_dir / "two.png").write_bytes(png_bytes((60, 40, 20)))
            (src_dir / "two.txt").write_text("1girl, solo, no humans, outdoors", encoding="utf-8")

            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                out = await dataset_service.import_images_from_folder(db, ds_row, str(src_dir))
                assert out["added"] == 2
                rows = {
                    r.original_filename: r
                    for r in (await db.execute(sa.select(Image).where(Image.dataset_id == ds["id"]))).scalars().all()
                }
                assert rows["one.png"].quality_flags.get("has_negations") is True
                assert not (rows["two.png"].quality_flags or {}).get("has_negations")

            # 2) Rescan picks up a newly dropped file AND an edited sidecar on an existing file.
            images_dir = Path(ds["folder_path"]) / "images"
            (images_dir / "three.png").write_bytes(png_bytes((80, 90, 100)))
            (images_dir / "three.txt").write_text(
                "A calm beach where nothing else is visible in the background.", encoding="utf-8"
            )
            (images_dir / "one.txt").write_text(
                "A winding mountain road at twilight.", encoding="utf-8"
            )
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                res = await dataset_service.rescan_dataset(db, ds_row)
                assert res["added"] == 1 and res["captions_updated"] == 1
                rows = {
                    r.filename: r
                    for r in (await db.execute(sa.select(Image).where(Image.dataset_id == ds["id"]))).scalars().all()
                }
                assert rows["three.png"].quality_flags.get("has_negations") is True
                assert rows["one.png"].quality_flags.get("has_negations") is False

            # 3) Standalone import_captions_from_folder syncs the flag too.
            cap_dir = tmp_path / "cap_folder"
            cap_dir.mkdir()
            (cap_dir / "one.txt").write_text(
                "There is no text on the weathered road sign.", encoding="utf-8"
            )
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                imp = await dataset_service.import_captions_from_folder(db, ds_row, str(cap_dir))
                assert imp["matched"] == 1
                one = (await db.execute(
                    sa.select(Image).where(Image.dataset_id == ds["id"], Image.filename == "one.png")
                )).scalar_one()
                assert one.quality_flags.get("has_negations") is True

    run(scenario())


# ── Alembic data migration c2e8a5d1f4b9 ───────────────────────────────────────


_MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic" / "versions" / "c2e8a5d1f4b9_backfill_caption_negations.py"
)
_spec = importlib.util.spec_from_file_location("_backfill_negations", _MIGRATION)
_mig_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mig_mod)


def _run_migration(db_path: Path, monkeypatch, fn: str = "upgrade") -> None:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            fake_alembic = types.ModuleType("alembic")
            fake_alembic.op = types.SimpleNamespace(get_bind=lambda: conn)
            monkeypatch.setitem(sys.modules, "alembic", fake_alembic)
            getattr(_mig_mod, fn)()
    finally:
        engine.dispose()


def test_backfill_migration_upgrade_batches_and_downgrade(tmp_path, monkeypatch):
    db_path = tmp_path / "neg_backfill.db"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE images (id TEXT PRIMARY KEY, caption_text TEXT, quality_flags JSON)")
    con.executemany(
        "INSERT INTO images VALUES (?, ?, ?)",
        [
            ("neg-bare", "A snowy pine forest with no visible buildings.", "{}"),
            ("neg-sibling", "There are no people in this sunlit room.", json.dumps({"is_blurry": True})),
            ("neg-null", "A minimalist backdrop devoid of clutter.", None),
            ("clean-prose", "A red fox stands in deep powder snow at dusk.", json.dumps({"is_blurry": True})),
            ("tag-list", "1girl, solo, no humans, outdoors, blue sky", "{}"),
            ("empty", "", "{}"),
        ],
    )
    con.commit()
    con.close()

    # Force multi-batch pagination even on 6 rows.
    monkeypatch.setattr(_mig_mod, "_BATCH_SIZE", 2)
    _run_migration(db_path, monkeypatch, "upgrade")
    # Second run is idempotent.
    _run_migration(db_path, monkeypatch, "upgrade")

    con = sqlite3.connect(db_path)
    flags = {
        img_id: (json.loads(raw) if raw else None)
        for img_id, raw in con.execute("SELECT id, quality_flags FROM images")
    }
    con.close()

    assert flags["neg-bare"] == {"has_negations": True}
    assert flags["neg-sibling"] == {"is_blurry": True, "has_negations": True}
    assert flags["neg-null"] == {"has_negations": True}
    # Clean prose, tag-style, and empty rows remain untouched.
    assert flags["clean-prose"] == {"is_blurry": True}
    assert flags["tag-list"] == {}
    assert flags["empty"] == {}

    # Downgrade removes only has_negations and preserves sibling flags.
    _run_migration(db_path, monkeypatch, "downgrade")
    con = sqlite3.connect(db_path)
    after_down = {
        img_id: (json.loads(raw) if raw else None)
        for img_id, raw in con.execute("SELECT id, quality_flags FROM images")
    }
    con.close()

    assert after_down["neg-bare"] == {}
    assert after_down["neg-sibling"] == {"is_blurry": True}
    assert after_down["neg-null"] == {}
    assert after_down["clean-prose"] == {"is_blurry": True}
    assert after_down["tag-list"] == {}
    assert after_down["empty"] == {}

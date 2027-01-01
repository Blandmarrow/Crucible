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

from backend.models import Dataset, Image, VersionImageState
from backend.routers import captioning as captioning_router
from backend.services import (
    caption_hygiene,
    caption_service,
    dataset_service,
    tag_consolidation_service,
    version_service,
)
from backend.services.caption_hygiene import has_negations, sync_negation_flag
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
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
        # Widened prose absence phrasings (Finding 5).
        "A misty coastline with no horizon line visible.",
        "A studio portrait with no background.",
        "A figure stands with no clothing.",
        "A plain wall with no distinguishable objects.",
        "No legible text is present.",
        "The background contains no objects.",
        "The photo does not contain any text.",
        "There isn't any text in the image.",
        "There are not any people in the scene.",
        "There\u2019s no text in the image.",
        "The subject isn\u2019t wearing a hat.",
        # Comma-heavy multi-sentence prose must not be skipped as tag-like.
        "A close-up portrait of a woman with long, wavy, auburn hair, green eyes, and freckles. There is no text in the image.",
        "A bowl of fresh fruit with apples, oranges, grapes, kiwis, and bananas sits on a wooden table. There are no people in the scene.",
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
        # Idiomatic non-absence phrases and opening-quoted sign text.
        "A quiet valley where rain no longer falls.",
        "A classic portrait with no doubt about its vintage style.",
        "A warm hearth that glows no matter the season.",
        'A faded street sign reads "No parking" beside the brick wall.',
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

            # 5) tag_consolidation_service.apply syncs it when rewriting captions.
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

            # 6) tag_consolidation_service.subsume syncs it when dropping a subsumed tag
            #    changes whether the caption reads as tag-like vs prose.
            async with env.Session() as db:
                await caption_service.set_caption(
                    db,
                    img["id"],
                    "no people, blue sky, a sunlit valley under a clear blue sky at golden dawn",
                )
            async with env.Session() as db:
                # 2 of 3 parts <= 4 words -> tag-like -> unflagged before subsume.
                assert not ((await db.get(Image, img["id"])).quality_flags or {}).get("has_negations")
                res = await tag_consolidation_service.subsume(
                    db, ds["id"], None, False, image_ids=[img["id"]],
                )
                assert res["affected"] == 1
            async with env.Session() as db:
                # "blue sky" was subsumed; 1 of 2 parts <= 4 words -> prose -> flagged now.
                assert (await db.get(Image, img["id"])).quality_flags.get("has_negations") is True

    run(scenario())


def test_comfy_save_syncs_has_negations(tmp_path, monkeypatch):
    from backend.tests.fake_comfy import FakeComfy
    from backend.tests.test_comfy_run_body import (
        _add_row,
        _images as _comfy_images,
        _run as _comfy_run,
        _setup as _comfy_setup,
        _workflow,
    )

    async def scenario():
        async with api_env(tmp_path) as env:
            fake = FakeComfy(canvas_running=False, complete=True)
            ds, plan_id = await _comfy_setup(env, monkeypatch, fake, _workflow(("9", "SaveImage")), ["9"])
            await _add_row(env, plan_id, "A sunlit meadow with no visible buildings.")
            job = await _comfy_run(env, plan_id, set_caption=True)
            assert job["status"] == "completed", job
            [saved] = await _comfy_images(env, ds["id"])
            assert saved["caption_text"] == "A sunlit meadow with no visible buildings."
            assert (saved["quality_flags"] or {}).get("has_negations") is True

    run(scenario())


def test_restore_and_duplicate_from_pre_upgrade_snapshot_sync_has_negations(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
            assert r.status_code == 200, r.text
            ds = await env.create_dataset("neg-restore")
            img_a = await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))
            img_b = await upload_image(env, ds["id"], "b.png", png_bytes((30, 20, 10)))

            async with env.Session() as db:
                await caption_service.set_caption(db, img_a["id"], "A quiet dock with no visible boats.")
                await caption_service.set_caption(db, img_b["id"], "A red fox in fresh snow.")

            # Create a snapshot, then strip has_negations from its VersionImageState rows
            # to simulate a snapshot recorded before the upgrade.
            async with env.Session() as db:
                ver = await version_service.create_snapshot(db, ds["id"], name="pre-upgrade", description="")
                states = (
                    await db.execute(
                        sa.select(VersionImageState).where(VersionImageState.version_id == ver.id)
                    )
                ).scalars().all()
                for st in states:
                    st.quality_flags = {"is_blurry": True} if st.image_id == img_a["id"] else {}
                await db.commit()
                ver_id = ver.id

            # Duplicate from that pre-upgrade snapshot: new image must gain has_negations.
            async with env.Session() as db:
                src_ds = await db.get(Dataset, ds["id"])
                dup = await dataset_service.duplicate_dataset(
                    db, src_ds, "neg-restore-dup", "job-dup", source_version_id=ver_id,
                )
                dup_rows = {
                    row.filename: row
                    for row in (
                        await db.execute(sa.select(Image).where(Image.dataset_id == dup["dataset_id"]))
                    ).scalars().all()
                }
                assert dup_rows["a.png"].quality_flags.get("has_negations") is True
                assert dup_rows["a.png"].quality_flags.get("is_blurry") is True
                assert not (dup_rows["b.png"].quality_flags or {}).get("has_negations")

            # Flip live captions, then restore the pre-upgrade snapshot:
            # a.png must regain has_negations=True (and keep is_blurry), b.png must clear to False.
            async with env.Session() as db:
                await caption_service.set_caption(db, img_a["id"], "A quiet wooden dock at dawn.")
                await caption_service.set_caption(db, img_b["id"], "There are no people here.")
            async with env.Session() as db:
                await version_service.restore_snapshot(
                    db, ds["id"], ver_id, pre_restore_snapshot=False, handle_extra_images="keep",
                )
            async with env.Session() as db:
                a_after = await db.get(Image, img_a["id"])
                b_after = await db.get(Image, img_b["id"])
                assert a_after.quality_flags.get("has_negations") is True
                assert a_after.quality_flags.get("is_blurry") is True
                assert not (b_after.quality_flags or {}).get("has_negations")

            # Failed-content reconcile (Pass 3b): pre-restore pixel flags survive, while
            # has_negations still follows the restored snapshot's caption_text.
            async with env.Session() as db:
                a_row = await db.get(Image, img_a["id"])
                a_row.quality_flags = {"is_noisy": True}
                a_row.caption_text = "A clean dock."
                # Force needs_restore=True by changing the on-disk pixels, then make the
                # object-store restore raise so Pass 3b reconciles from pre_pixel.
                Path(a_row.file_path).write_bytes(png_bytes((200, 10, 10)))
                await db.commit()

            async def _boom(*_args, **_kwargs):
                raise OSError("disk full")

            monkeypatch.setattr(version_service, "_write_object_atomically", _boom)
            async with env.Session() as db:
                await version_service.restore_snapshot(
                    db, ds["id"], ver_id, pre_restore_snapshot=False, handle_extra_images="keep",
                )
            async with env.Session() as db:
                a_rec = await db.get(Image, img_a["id"])
                assert a_rec.caption_text == "A quiet dock with no visible boats."
                assert a_rec.quality_flags.get("is_noisy") is True
                assert a_rec.quality_flags.get("has_negations") is True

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
    con.execute(
        "CREATE TABLE version_image_states (id TEXT PRIMARY KEY, caption_text TEXT, quality_flags JSON)"
    )
    seed_rows = [
        ("neg-bare", "A snowy pine forest with no visible buildings.", "{}"),
        ("neg-sibling", "There are no people in this sunlit room.", json.dumps({"is_blurry": True})),
        ("neg-null", "A minimalist backdrop devoid of clutter.", None),
        ("neg-widened", "A studio portrait with no background.", "{}"),
        ("clean-prose", "A red fox stands in deep powder snow at dusk.", json.dumps({"is_blurry": True})),
        ("tag-list", "1girl, solo, no humans, outdoors, blue sky", "{}"),
        ("empty", "", "{}"),
    ]
    con.executemany("INSERT INTO images VALUES (?, ?, ?)", seed_rows)
    con.executemany("INSERT INTO version_image_states VALUES (?, ?, ?)", seed_rows)
    con.commit()
    con.close()

    # Force multi-batch pagination even on 7 rows.
    monkeypatch.setattr(_mig_mod, "_BATCH_SIZE", 2)
    _run_migration(db_path, monkeypatch, "upgrade")
    # Second run is idempotent.
    _run_migration(db_path, monkeypatch, "upgrade")

    con = sqlite3.connect(db_path)
    for table in ("images", "version_image_states"):
        flags = {
            row_id: (json.loads(raw) if raw else None)
            for row_id, raw in con.execute(f"SELECT id, quality_flags FROM {table}")
        }
        assert flags["neg-bare"] == {"has_negations": True}, table
        assert flags["neg-sibling"] == {"is_blurry": True, "has_negations": True}, table
        assert flags["neg-null"] == {"has_negations": True}, table
        assert flags["neg-widened"] == {"has_negations": True}, table
        # Clean prose, tag-style, and empty rows remain untouched.
        assert flags["clean-prose"] == {"is_blurry": True}, table
        assert flags["tag-list"] == {}, table
        assert flags["empty"] == {}, table
    con.close()

    # Downgrade removes only has_negations and preserves sibling flags on both tables.
    _run_migration(db_path, monkeypatch, "downgrade")
    con = sqlite3.connect(db_path)
    for table in ("images", "version_image_states"):
        after_down = {
            row_id: (json.loads(raw) if raw else None)
            for row_id, raw in con.execute(f"SELECT id, quality_flags FROM {table}")
        }
        assert after_down["neg-bare"] == {}, table
        assert after_down["neg-sibling"] == {"is_blurry": True}, table
        assert after_down["neg-null"] == {}, table
        assert after_down["neg-widened"] == {}, table
        assert after_down["clean-prose"] == {"is_blurry": True}, table
        assert after_down["tag-list"] == {}, table
        assert after_down["empty"] == {}, table
    con.close()

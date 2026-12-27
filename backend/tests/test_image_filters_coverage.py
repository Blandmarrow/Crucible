"""Exhaustive HTTP filter coverage and caller tests for `ImageFilterParams`.

Written ahead of Step 4b (moving gallery filters out of `backend/routers/images.py`
into `backend/services/image_filters.py`) so every single field, boundary condition,
malformed `score_filters` branch, and service caller is pinned *before* code moves.
All filter assertions go through HTTP (`GET /images/`, `GET /images/count`,
`GET /images/ids`), so they need no edits when the implementation relocates.
"""
import json

import numpy as np
from sqlalchemy import func, select, update as sa_update

from backend.models import (
    AttributeAxis,
    Chat,
    ChatImageSet,
    ChatImageSetMember,
    ChatMessage,
    ContentGroup,
    ContentGroupMember,
    ContentGrouping,
    Image,
    ImageAttribute,
    ImageLabel,
    Label,
    LookForResult,
    LookForRun,
    OpenAIProvider,
    Video,
)
from backend.models.detection import Detection
from backend.schemas.health import FilterSpec
from backend.schemas.image import ImageFilterParams
from backend.services import (
    analyst_actions,
    analyst_caption_edits,
    analyst_context,
    analyst_refs,
    analyst_tools,
    content_grouping,
    content_groups_service,
)
from backend.tests.conftest import API, api_env, run


def _vec_bytes(vals: list[float]) -> bytes:
    dim = content_grouping.VECTOR_BYTES // 2
    arr = np.zeros(dim, dtype=np.float16)
    arr[:len(vals)] = vals
    return arr.tobytes()


def _mk_img(dataset_id: str, key: str, **kw) -> Image:
    return Image(
        dataset_id=dataset_id,
        filename=f"{key}.png",
        original_filename=kw.pop("original_filename", f"{key}.png"),
        file_path=f"/tmp/{dataset_id}/{key}.png",
        **kw,
    )


async def _seed_rich_dataset(env):
    """Seed one dataset with 6 carefully shaped images covering every filter field.

    Each image has distinct, non-overlapping combinations so every single field test
    proves exact inclusion AND exclusion (including inclusive vs. exclusive bounds and
    falsy values like `subfolder=""` or `detection_label_exact=""`).
    """
    ds = await env.create_dataset("filter-coverage")
    ds_id = ds["id"]

    async with env.Session() as db:
        vid = Video(
            dataset_id=ds_id,
            filename="clip.mp4",
            original_filename="clip.mp4",
            file_path=f"/tmp/{ds_id}/videos/clip.mp4",
        )
        db.add(vid)
        await db.flush()

        # 6 images with exact geometry, scores, sizes, captions, licenses, flags, folders.
        img_a = _mk_img(
            ds_id, "img_a",
            original_filename="alpha_cat.png",
            width=1000, height=1000,          # 1.0 MP, AR 1.0, short_side 1000
            file_size_bytes=1_000,
            format="PNG",
            subfolder="",                     # dataset root
            caption_text="one two",           # 2 words, ~2 tokens
            aesthetic_score=5.0,
            blur_score=100.0,
            luminance_score=0.5,
            quality_flags={"is_blurry": True},
            scores_stale=True,
            license="CC-BY-4.0",
            source_video_id=vid.id,
            source_timestamp_ms=1000,
            clip_embedding=_vec_bytes([1.0, 0.0, 0.0, 0.0]),
        )
        img_b = _mk_img(
            ds_id, "img_b",
            original_filename="beta_dog.jpg",
            width=2000, height=1000,          # 2.0 MP, AR 2.0, short_side 1000
            file_size_bytes=2_000,
            format="JPEG",
            subfolder="sub",
            caption_text="one two three four",  # 4 words
            aesthetic_score=7.5,
            blur_score=200.0,
            luminance_score=0.8,
            quality_flags={"is_noisy": True},
            scores_stale=False,
            license="MIT",
            clip_embedding=_vec_bytes([0.9, 0.1, 0.0, 0.0]),
        )
        img_c = _mk_img(
            ds_id, "img_c",
            original_filename="gamma_fox.webp",
            width=1000, height=2000,          # 2.0 MP, AR 0.5, short_side 1000
            file_size_bytes=3_000,
            format="WEBP",
            subfolder="sub/deep",
            caption_text="one two three four five six",  # 6 words
            aesthetic_score=9.0,
            blur_score=300.0,
            luminance_score=0.2,
            quality_flags={},
            scores_stale=False,
            license=None,                     # missing license (dataset has none)
            clip_embedding=_vec_bytes([0.0, 1.0, 0.0, 0.0]),
        )
        img_d = _mk_img(
            ds_id, "img_d",
            original_filename="delta_owl.png",
            width=400, height=200,            # 0.08 MP, AR 2.0, short_side 200
            file_size_bytes=4_000,
            format="PNG",
            subfolder="Sub",                  # different case from "sub"
            caption_text="",                  # uncaptioned (0 words, 0 tokens)
            aesthetic_score=None,             # unscored aesthetic
            blur_score=50.0,
            luminance_score=None,
            quality_flags={},
            scores_stale=True,
            license="",
            clip_embedding=_vec_bytes([0.0, 0.0, 1.0, 0.0]),
        )
        img_e = _mk_img(
            ds_id, "img_e",
            original_filename="epsilon_bat.png",
            width=600, height=400,            # 0.24 MP, AR 1.5, short_side 400
            file_size_bytes=5_000,
            format="PNG",
            subfolder="sub/rejects/bad",      # under lowercase `rejects`
            caption_text="   ",               # whitespace-only caption (0 words, non-empty string)
            aesthetic_score=6.0,
            blur_score=150.0,
            quality_flags={"gate_rejected": True},
            scores_stale=False,
            license="CC0-1.0",
            clip_embedding=_vec_bytes([float("nan"), 0.0, 0.0, 0.0]),
        )
        img_f = _mk_img(
            ds_id, "img_f",
            original_filename="zeta_elk.png",
            width=800, height=800,            # 0.64 MP, AR 1.0, short_side 800
            file_size_bytes=6_000,
            format="PNG",
            subfolder="Rejects",              # capitalized Rejects — NOT under_rejects()
            caption_text="alpha beta gamma delta epsilon zeta eta theta iota kappa",
            aesthetic_score=8.0,
            blur_score=250.0,
            quality_flags={},
            scores_stale=False,
            license="CC-BY-4.0",
            clip_embedding=None,
        )

        imgs = [img_a, img_b, img_c, img_d, img_e, img_f]
        db.add_all(imgs)
        await db.flush()

        # Caption-match verdicts:
        # img_a: current "no" verdict
        img_a.caption_match_verdict = "no"
        img_a.caption_match_hash = img_a.caption_hash
        img_a.caption_match_logodds = -2.0
        # img_b: stale "yes" verdict (hash mismatch)
        img_b.caption_match_verdict = "yes"
        img_b.caption_match_hash = "0000000000000000"
        img_b.caption_match_logodds = 1.5
        # img_c: current "yes" verdict (checked & fresh)
        img_c.caption_match_verdict = "yes"
        img_c.caption_match_hash = img_c.caption_hash
        img_c.caption_match_logodds = 2.0
        # img_e, img_f: captioned but unchecked (caption_match_verdict is None)
        # img_d: uncaptioned

        # Force deterministic caption_token_count values (including a NULL to test coalesce)
        await db.execute(sa_update(Image).where(Image.id == img_a.id).values(caption_token_count=2))
        await db.execute(sa_update(Image).where(Image.id == img_b.id).values(caption_token_count=5))
        await db.execute(sa_update(Image).where(Image.id == img_c.id).values(caption_token_count=10))
        await db.execute(sa_update(Image).where(Image.id == img_d.id).values(caption_token_count=None))
        await db.execute(sa_update(Image).where(Image.id == img_e.id).values(caption_token_count=1))
        await db.execute(sa_update(Image).where(Image.id == img_f.id).values(caption_token_count=20))

        # Detections:
        # img_a: 2 detections -> ("cat", score=0.4, mask_area=0.30) and ("dog", score=0.9, mask_area=0.25)
        #        total mask coverage = 0.55; proves detection_label_exact + score apply to SAME row!
        # img_b: 2 detections -> ("cat", score=0.8, mask_area=0.70) and ("cat", score=None, mask_area=0.60)
        #        sum(mask_area)=1.30 clamped to 1.0!
        # img_c: 1 detection  -> ("", score=0.5, mask_area=0.10)  (empty label tests is-not-None)
        # img_d, img_e, img_f: 0 detections (tests detection_count == 0 and mask_coverage excludes 0-det)
        db.add_all([
            Detection(image_id=img_a.id, label="cat", bbox=[0, 0, 10, 10], score=0.4, model="m", task="detect", mask_area=0.30),
            Detection(image_id=img_a.id, label="dog", bbox=[0, 0, 10, 10], score=0.9, model="m", task="detect", mask_area=0.25),
            Detection(image_id=img_b.id, label="cat", bbox=[0, 0, 10, 10], score=0.8, model="m", task="detect", mask_area=0.70),
            Detection(image_id=img_b.id, label="cat", bbox=[0, 0, 10, 10], score=None, model="m", task="detect", mask_area=0.60),
            Detection(image_id=img_c.id, label="", bbox=[0, 0, 10, 10], score=0.5, model="m", task="detect", mask_area=0.10),
        ])

        # Labels:
        lbl1 = Label(name=f"cov-l1-{ds_id[:8]}", color="#ef4444")
        lbl2 = Label(name=f"cov-l2-{ds_id[:8]}", color="#3b82f6")
        db.add_all([lbl1, lbl2])
        await db.flush()
        # img_a has lbl1+lbl2; img_b has lbl1 only; img_c..f have none
        db.add_all([
            ImageLabel(image_id=img_a.id, label_id=lbl1.id),
            ImageLabel(image_id=img_a.id, label_id=lbl2.id),
            ImageLabel(image_id=img_b.id, label_id=lbl1.id),
        ])

        prov = OpenAIProvider(
            name="test-prov",
            base_url="http://127.0.0.1:1234/v1",
            api_key="test",
        )
        db.add(prov)
        await db.flush()

        # Look-for run: img_a -> yes, img_b -> no, img_c -> unanswered (NULL)
        lf_run = LookForRun(
            dataset_id=ds_id,
            phrase="a cat",
            provider_id=prov.id,
            model="m1",
            scope={"kind": "all"},
            trial_size=3,
        )
        db.add(lf_run)
        await db.flush()
        db.add_all([
            LookForResult(run_id=lf_run.id, image_id=img_a.id, rank=0, answer="yes"),
            LookForResult(run_id=lf_run.id, image_id=img_b.id, rank=1, answer="no"),
            LookForResult(run_id=lf_run.id, image_id=img_c.id, rank=2, answer=None),
        ])

        # Content grouping: 4 members in one group (ranks 0..3 -> quarter = 1 -> most={rank 0}, least={rank 3})
        grouping = ContentGrouping(
            dataset_id=ds_id, mode="auto", k=1, image_total=6, vector_count=4, seconds=0.1,
        )
        db.add(grouping)
        await db.flush()
        grp = ContentGroup(
            grouping_id=grouping.id, index=0, kind="cluster", size=4, name="Group 0", category="",
        )
        db.add(grp)
        await db.flush()
        db.add_all([
            ContentGroupMember(group_id=grp.id, image_id=img_a.id, cosine=0.99, rank=0),
            ContentGroupMember(group_id=grp.id, image_id=img_b.id, cosine=0.80, rank=1),
            ContentGroupMember(group_id=grp.id, image_id=img_c.id, cosine=0.60, rank=2),
            ContentGroupMember(group_id=grp.id, image_id=img_d.id, cosine=0.40, rank=3),
        ])

        # Image set: img_a (keep, rank 0), img_b (extra, rank 1), img_c (no part, rank 2)
        chat = Chat(dataset_id=ds_id, title="coverage-chat")
        db.add(chat)
        await db.flush()
        img_set = ChatImageSet(
            chat_id=chat.id,
            dataset_id=ds_id,
            kind="visual_search",
            recipe={"phrases": ["cat"], "strictness": "balanced"},
            privacy_categories=["numbers"],
            member_count=3,
        )
        db.add(img_set)
        await db.flush()
        db.add_all([
            ChatImageSetMember(set_id=img_set.id, image_id=img_a.id, group_id=0, part="keep", score=0.95, rank=0),
            ChatImageSetMember(set_id=img_set.id, image_id=img_b.id, group_id=0, part="extra", score=0.85, rank=1),
            ChatImageSetMember(set_id=img_set.id, image_id=img_c.id, group_id=None, part=None, score=0.75, rank=2),
        ])

        # Attributes: single axis `subject_type` and multi axis `scene_tags`.
        # img_a: subject_type=character (fresh), scene_tags=[outdoors, night] (fresh)
        # img_b: subject_type=scenery (STALE via mismatched pixel_tag), scene_tags=[outdoors] (fresh)
        # img_c: subject_type=prop (STALE model via mismatched rubric_hash)
        ax_subj = AttributeAxis(
            dataset_id=ds_id,
            key="subject_type",
            display_name="Subject type",
            kind="single",
            allowed_values=[
                {"key": "character", "label": "Character", "desc": ""},
                {"key": "scenery", "label": "Scenery", "desc": ""},
                {"key": "prop", "label": "Prop", "desc": ""},
            ],
            rubric="",
            rubric_hash="hash_v2_current",
        )
        ax_tags = AttributeAxis(
            dataset_id=ds_id,
            key="scene_tags",
            display_name="Scene tags",
            kind="multi",
            allowed_values=[
                {"key": "outdoors", "label": "Outdoors", "desc": ""},
                {"key": "night", "label": "Night", "desc": ""},
            ],
            rubric="",
            rubric_hash="tags_v1",
        )
        db.add_all([ax_subj, ax_tags])
        await db.flush()
        db.add_all([
            ImageAttribute(image_id=img_a.id, axis_id=ax_subj.id, value_key="character", source="manual", pixel_tag=img_a.pixel_tag),
            ImageAttribute(image_id=img_a.id, axis_id=ax_tags.id, value_key="outdoors", source="manual", pixel_tag=img_a.pixel_tag),
            ImageAttribute(image_id=img_a.id, axis_id=ax_tags.id, value_key="night", source="manual", pixel_tag=img_a.pixel_tag),
            ImageAttribute(image_id=img_b.id, axis_id=ax_subj.id, value_key="scenery", source="manual", pixel_tag="stale_pixel_tag"),
            ImageAttribute(image_id=img_b.id, axis_id=ax_tags.id, value_key="outdoors", source="manual", pixel_tag=img_b.pixel_tag),
            ImageAttribute(image_id=img_c.id, axis_id=ax_subj.id, value_key="prop", source="model", rubric_hash="hash_v1_old", pixel_tag=img_c.pixel_tag),
        ])

        await db.commit()
        return {
            "ds_id": ds_id,
            "prov_id": prov.id,
            "vid_id": vid.id,
            "lbl1": lbl1.id,
            "lbl2": lbl2.id,
            "lf_run": lf_run.id,
            "group_id": grp.id,
            "set_id": img_set.id,
            "ids": {
                "a": img_a.id,
                "b": img_b.id,
                "c": img_c.id,
                "d": img_d.id,
                "e": img_e.id,
                "f": img_f.id,
            },
        }


# Every non-`dataset_id` field of `ImageFilterParams` explicitly exercised in
# `test_every_filter_field_matches_expected_images_via_http`.
TESTED_FILTER_FIELDS: frozenset[str] = frozenset({
    "captioned",
    "search",
    "min_score",
    "max_score",
    "max_score_lt",
    "score_field",
    "score_is_null",
    "quality_flag",
    "file_size_min",
    "file_size_max",
    "mp_min",
    "mp_max",
    "ar_min",
    "ar_max",
    "short_side_max",
    "scores_stale",
    "in_rejects",
    "format_filter",
    "score_filters",
    "subfolder",
    "source_video_id",
    "detection_label",
    "detection_label_exact",
    "detection_score_min",
    "detection_score_max",
    "detection_score_null",
    "mask_coverage_min",
    "mask_coverage_max",
    "detection_count_min",
    "detection_count_max",
    "caption_words_min",
    "caption_words_max",
    "caption_tokens_min",
    "caption_tokens_max",
    "license_filter",
    "license_missing",
    "label_filter",
    "label_match",
    "label_missing",
    "caption_match",
    "look_for_run",
    "look_for_answer",
    "content_group",
    "content_typical",
    "image_set",
    "image_set_part",
    "attr_filter",
    "attr_stale",
})


def test_every_image_filter_param_field_is_tested():
    """Fails whenever a new field is added to `ImageFilterParams` without adding an HTTP
    filter test for it in this module."""
    actual = set(ImageFilterParams.model_fields) - {"dataset_id"}
    missing = actual - TESTED_FILTER_FIELDS
    extra = TESTED_FILTER_FIELDS - actual
    assert not missing, f"Untested ImageFilterParams fields: {sorted(missing)}"
    assert not extra, f"Removed fields still listed in TESTED_FILTER_FIELDS: {sorted(extra)}"


def test_every_filter_field_matches_expected_images_via_http(tmp_path):
    """Every single field on `ImageFilterParams` returns the exact expected image IDs
    identically across `GET /images/`, `GET /images/count`, and `GET /images/ids`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            fx = await _seed_rich_dataset(env)
            ds_id = fx["ds_id"]
            id_to_key = {v: k for k, v in fx["ids"].items()}

            cases: list[tuple[str, dict, set[str]]] = [
                # captioned (is not None gated; whitespace-only img_e has caption_text != "")
                ("captioned=true", {"captioned": "true"}, {"a", "b", "c", "e", "f"}),
                ("captioned=false", {"captioned": "false"}, {"d"}),
                # search (filename OR original_filename OR caption_text, case-insensitive)
                ("search original_filename", {"search": "FOX"}, {"c"}),
                ("search filename", {"search": "IMG_B"}, {"b"}),
                ("search caption", {"search": "theta"}, {"f"}),
                # min_score / max_score (inclusive) / max_score_lt (exclusive) / score_field / score_is_null
                ("min_score inclusive", {"min_score": "7.5"}, {"b", "c", "f"}),
                ("max_score inclusive", {"max_score": "6.0"}, {"a", "e"}),
                ("max_score_lt exclusive", {"max_score_lt": "6.0"}, {"a"}),
                ("score_field blur_score", {"score_field": "blur_score", "min_score": "200", "max_score": "250"}, {"b", "f"}),
                ("score_is_null skips bounds", {"score_field": "aesthetic_score", "score_is_null": "true", "min_score": "99"}, {"d"}),
                # quality_flag
                ("quality_flag is_blurry", {"quality_flag": "is_blurry"}, {"a"}),
                # file_size_min / file_size_max (both inclusive)
                ("file_size range", {"file_size_min": "2000", "file_size_max": "4000"}, {"b", "c", "d"}),
                # mp_min (inclusive) / mp_max (exclusive)
                ("mp_min inclusive", {"mp_min": "1.0"}, {"a", "b", "c"}),
                ("mp_max exclusive", {"mp_max": "1.0"}, {"d", "e", "f"}),
                # ar_min (inclusive) / ar_max (exclusive)
                ("ar_min inclusive", {"ar_min": "1.5"}, {"b", "d", "e"}),
                ("ar_max exclusive", {"ar_max": "1.5"}, {"a", "c", "f"}),
                ("ar band [1.0, 2.0)", {"ar_min": "1.0", "ar_max": "2.0"}, {"a", "e", "f"}),
                # short_side_max (exclusive)
                ("short_side_max exclusive", {"short_side_max": "400"}, {"d"}),
                ("short_side_max 801", {"short_side_max": "801"}, {"d", "e", "f"}),
                # scores_stale (true / false)
                ("scores_stale=true", {"scores_stale": "true"}, {"a", "d"}),
                ("scores_stale=false", {"scores_stale": "false"}, {"b", "c", "e", "f"}),
                # in_rejects (case-sensitive segment: `sub/rejects/bad` matches, `Rejects` does not)
                ("in_rejects=true", {"in_rejects": "true"}, {"e"}),
                ("in_rejects=false", {"in_rejects": "false"}, {"a", "b", "c", "d", "f"}),
                # format_filter
                ("format_filter WEBP", {"format_filter": "WEBP"}, {"c"}),
                # score_filters (JSON array, both bounds inclusive)
                (
                    "score_filters multi",
                    {"score_filters": json.dumps([
                        {"field": "aesthetic_score", "min": 6.0, "max": 8.0},
                        {"field": "blur_score", "min": 200.0},
                    ])},
                    {"b", "f"},
                ),
                # subfolder (exact root "", parent+descendants, case-sensitive)
                ("subfolder root", {"subfolder": ""}, {"a"}),
                ("subfolder subtree", {"subfolder": "sub"}, {"b", "c", "e"}),
                ("subfolder case-sensitive", {"subfolder": "Sub"}, {"d"}),
                # source_video_id (exact match, unknown -> empty, "" -> no filter)
                ("source_video_id match", {"source_video_id": fx["vid_id"]}, {"a"}),
                ("source_video_id unknown", {"source_video_id": "no-such-video"}, set()),
                ("source_video_id blank=none", {"source_video_id": ""}, {"a", "b", "c", "d", "e", "f"}),
                # detection_label (substring ILIKE)
                ("detection_label substring", {"detection_label": "CA"}, {"a", "b"}),
                # detection_label_exact (including "" empty label) + detection_score_min/max/null
                ("detection_label_exact empty", {"detection_label_exact": ""}, {"c"}),
                # On img_a, cat=0.4 and dog=0.9. Requiring exact="cat" AND score>=0.7 must NOT match img_a!
                ("detection same-row score_min", {"detection_label_exact": "cat", "detection_score_min": "0.7"}, {"b"}),
                ("detection_score_min inclusive", {"detection_score_min": "0.5"}, {"a", "b", "c"}),
                ("detection_score_max exclusive", {"detection_score_max": "0.5"}, {"a"}),
                ("detection_score_null", {"detection_label_exact": "cat", "detection_score_null": "true"}, {"b"}),
                # mask_coverage_min (inclusive) / mask_coverage_max (exclusive), clamped to 1.0, excludes 0-det
                ("mask_coverage_min 0.55 inclusive", {"mask_coverage_min": "0.55"}, {"a", "b"}),
                ("mask_coverage_min 1.0 clamped", {"mask_coverage_min": "1.0"}, {"b"}),
                ("mask_coverage_max 0.55 exclusive", {"mask_coverage_max": "0.55"}, {"c"}),
                ("mask_coverage_max 1.0 excludes clamped", {"mask_coverage_max": "1.0"}, {"a", "c"}),
                # detection_count_min / detection_count_max (both inclusive, 0 bucket works)
                ("detection_count 0 bucket", {"detection_count_min": "0", "detection_count_max": "0"}, {"d", "e", "f"}),
                ("detection_count 1..1", {"detection_count_min": "1", "detection_count_max": "1"}, {"c"}),
                ("detection_count >=2", {"detection_count_min": "2"}, {"a", "b"}),
                # caption_words_min (inclusive) / caption_words_max (exclusive)
                ("caption_words 0..1 (empty + whitespace)", {"caption_words_min": "0", "caption_words_max": "1"}, {"d", "e"}),
                ("caption_words [2, 6)", {"caption_words_min": "2", "caption_words_max": "6"}, {"a", "b"}),
                ("caption_words >=6", {"caption_words_min": "6"}, {"c", "f"}),
                # caption_tokens_min (inclusive) / caption_tokens_max (exclusive), NULL coalesced to 0
                ("caption_tokens_max 2 (includes NULL=0 & 1)", {"caption_tokens_max": "2"}, {"d", "e"}),
                ("caption_tokens [2, 10)", {"caption_tokens_min": "2", "caption_tokens_max": "10"}, {"a", "b"}),
                ("caption_tokens >=10", {"caption_tokens_min": "10"}, {"c", "f"}),
                # license_filter / license_missing
                ("license_filter CC-BY-4.0", {"license_filter": json.dumps(["CC-BY-4.0"])}, {"a", "f"}),
                ("license_missing=true", {"license_missing": "true"}, {"c", "d"}),
                ("license_missing=false", {"license_missing": "false"}, {"a", "b", "e", "f"}),
                # label_filter / label_match / label_missing
                ("label_filter any", {"label_filter": json.dumps([fx["lbl1"], fx["lbl2"]]), "label_match": "any"}, {"a", "b"}),
                ("label_filter all", {"label_filter": json.dumps([fx["lbl1"], fx["lbl2"]]), "label_match": "all"}, {"a"}),
                ("label_missing=true", {"label_missing": "true"}, {"c", "d", "e", "f"}),
                ("label_missing=false", {"label_missing": "false"}, {"a", "b"}),
                # caption_match
                ("caption_match no", {"caption_match": "no"}, {"a"}),
                ("caption_match stale", {"caption_match": "stale"}, {"b"}),
                ("caption_match unchecked", {"caption_match": "unchecked"}, {"e", "f"}),
                ("caption_match needs_check", {"caption_match": "needs_check"}, {"b", "e", "f"}),
                # look_for_run / look_for_answer
                ("look_for default yes", {"look_for_run": fx["lf_run"]}, {"a"}),
                ("look_for explicit no", {"look_for_run": fx["lf_run"], "look_for_answer": "no"}, {"b"}),
                # content_group / content_typical
                ("content_group all", {"content_group": fx["group_id"]}, {"a", "b", "c", "d"}),
                ("content_typical most", {"content_group": fx["group_id"], "content_typical": "most"}, {"a"}),
                ("content_typical least", {"content_group": fx["group_id"], "content_typical": "least"}, {"d"}),
                # image_set / image_set_part
                ("image_set all", {"image_set": fx["set_id"]}, {"a", "b", "c"}),
                ("image_set_part keep", {"image_set": fx["set_id"], "image_set_part": "keep"}, {"a"}),
                ("image_set_part extra", {"image_set": fx["set_id"], "image_set_part": "extra"}, {"b"}),
                # attr_filter / attr_stale
                ("attr_filter in", {"attr_filter": json.dumps([{"axis": "subject_type", "op": "in", "values": ["character", "prop"]}])}, {"a", "c"}),
                ("attr_filter all", {"attr_filter": json.dumps([{"axis": "scene_tags", "op": "all", "values": ["outdoors", "night"]}])}, {"a"}),
                ("attr_filter not_in", {"attr_filter": json.dumps([{"axis": "subject_type", "op": "not_in", "values": ["character", "scenery"]}])}, {"c", "d", "e", "f"}),
                ("attr_filter present", {"attr_filter": json.dumps([{"axis": "subject_type", "op": "present"}])}, {"a", "b", "c"}),
                ("attr_filter missing", {"attr_filter": json.dumps([{"axis": "subject_type", "op": "missing"}])}, {"d", "e", "f"}),
                ("attr_stale=true", {"attr_stale": "true"}, {"b", "c"}),
                ("attr_stale=false", {"attr_stale": "false"}, {"a", "d", "e", "f"}),
            ]

            # Sanity-check that every declared field in TESTED_FILTER_FIELDS appeared in at least one case.
            seen_keys = {k for _name, params, _exp in cases for k in params}
            assert TESTED_FILTER_FIELDS <= seen_keys, f"Missing in cases: {sorted(TESTED_FILTER_FIELDS - seen_keys)}"

            for name, extra_params, expected_keys in cases:
                params = {"dataset_id": ds_id, **extra_params}
                r_list = await env.client.get(f"{API}/images/", params={**params, "limit": 50})
                r_cnt = await env.client.get(f"{API}/images/count", params=params)
                r_ids = await env.client.get(f"{API}/images/ids", params=params)
                assert r_list.status_code == 200, f"{name}: list {r_list.status_code} {r_list.text}"
                assert r_cnt.status_code == 200, f"{name}: count {r_cnt.status_code} {r_cnt.text}"
                assert r_ids.status_code == 200, f"{name}: ids {r_ids.status_code} {r_ids.text}"

                got_list = {id_to_key[row["id"]] for row in r_list.json()}
                got_ids = {id_to_key[i] for i in r_ids.json()["ids"]}
                assert got_list == expected_keys, f"{name}: list got {got_list}, expected {expected_keys}"
                assert got_ids == expected_keys, f"{name}: ids got {got_ids}, expected {expected_keys}"
                assert r_cnt.json()["count"] == len(expected_keys), f"{name}: count mismatch"
                assert r_ids.json()["count"] == len(expected_keys), f"{name}: ids count mismatch"
                assert [row["id"] for row in r_list.json()] == r_ids.json()["ids"], f"{name}: order mismatch"

    run(scenario())


def test_score_filters_unknown_and_malformed_branches(tmp_path):
    """Pin `_apply_image_filters`'s silent-skip handling of unknown fields and malformed
    `score_filters` JSON across `/images/`, `/images/count`, and `/images/ids`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            fx = await _seed_rich_dataset(env)
            ds_id = fx["ds_id"]
            id_to_key = {v: k for k, v in fx["ids"].items()}
            all_keys = set(fx["ids"])

            cases = [
                ("unknown field skipped", json.dumps([{"field": "not_a_score", "min": 5}]), all_keys),
                (
                    "mixed valid and unknown",
                    json.dumps([
                        {"field": "nsfw_score", "min": 0.9},  # not in _ALLOWED_SCORE_FIELDS
                        {"field": "blur_score", "min": 250.0},
                    ]),
                    {"c", "f"},
                ),
                ("malformed JSON", "{not-json", all_keys),
                ("non-numeric bound ValueError", json.dumps([{"field": "blur_score", "min": "abc"}]), all_keys),
                ("non-object entry AttributeError", json.dumps(["blur_score"]), all_keys),
            ]
            for name, raw, expected in cases:
                params = {"dataset_id": ds_id, "score_filters": raw}
                r_list = await env.client.get(f"{API}/images/", params=params)
                r_cnt = await env.client.get(f"{API}/images/count", params=params)
                r_ids = await env.client.get(f"{API}/images/ids", params=params)
                assert r_list.status_code == 200, f"{name}: {r_list.text}"
                assert r_cnt.status_code == 200, f"{name}: {r_cnt.text}"
                assert r_ids.status_code == 200, f"{name}: {r_ids.text}"
                assert {id_to_key[r["id"]] for r in r_list.json()} == expected, name
                assert r_cnt.json()["count"] == len(expected), name
                assert {id_to_key[i] for i in r_ids.json()["ids"]} == expected, name

    run(scenario())


def test_all_service_filter_callers_end_to_end(tmp_path):
    """Exercise every non-router caller of the filter helpers:
    - `analyst_actions._filtered`, `_filter_ids`, `_cap`, `_sample_ids`
    - `analyst_caption_edits._captions`
    - `analyst_context._filter_attachments`
    - `analyst_tools._sample_page` (stratified + content_group ranked) and `_count_images`
    - `content_groups_service._read_filtered_vectors`
    """
    async def scenario():
        async with api_env(tmp_path) as env:
            fx = await _seed_rich_dataset(env)
            ds_id = fx["ds_id"]
            ids = fx["ids"]

            async with env.Session() as db:
                # 1. analyst_actions: _filtered, _filter_ids, _cap, _sample_ids
                scope_sub = analyst_actions.Scope(kind="filter", spec={"subfolder": "sub"})
                cnt = int(await db.scalar(
                    analyst_actions._filtered(select(func.count(Image.id)), ds_id, scope_sub)
                ) or 0)
                assert cnt == 3
                f_ids = await analyst_actions._filter_ids(db, ds_id, scope_sub)
                assert set(f_ids) == {ids["b"], ids["c"], ids["e"]}
                assert analyst_actions._cap() > 0

                add_label_action = analyst_actions.ACTIONS["add_label"]
                sampled = await analyst_actions._sample_ids(db, ds_id, add_label_action, scope_sub, len(f_ids))
                assert sampled == f_ids

                # 2. analyst_caption_edits: _captions (with and without case-sensitive needle)
                all_sub_caps = await analyst_caption_edits._captions(db, ds_id, scope_sub, None)
                assert {i for i, _ in all_sub_caps} == {ids["b"], ids["c"], ids["e"]}
                narrow_caps = await analyst_caption_edits._captions(db, ds_id, scope_sub, "five")
                assert [i for i, _ in narrow_caps] == [ids["c"]]

                # 3. analyst_context: _filter_attachments (live attached filter count)
                chat = Chat(dataset_id=ds_id, title="t", provider_id=fx["prov_id"], model="m", privacy={})
                db.add(chat)
                await db.flush()
                ref_n = await analyst_refs.number_filter(db, chat.id, {"subfolder": "sub"})
                msg = ChatMessage(chat_id=chat.id, seq=0, role="user", content="check", attached_filter=ref_n)
                db.add(msg)
                await db.flush()
                privacy = {
                    "numbers": True, "file_names": True, "captions": True,
                    "tags": True, "identity": True, "images": False,
                }
                lines, draft_line, _warnings, _exposed = await analyst_context._filter_attachments(
                    db, chat, [msg], {"format_filter": "PNG"}, privacy, is_live_send=True,
                )
                assert "3 matching images" in lines[msg.id]
                assert "4 matching images" in draft_line

                # 4. analyst_tools: _sample_page (stratified + content_group rank order) & _count_images
                from backend.models import Dataset
                ds_row = await db.get(Dataset, ds_id)
                strat = await analyst_tools._sample_page(
                    db, ds_row, FilterSpec(subfolder="sub"), "subfolder sub", limit=2, page=1,
                )
                assert strat.total == 3 and len(strat.ids) == 2
                assert set(strat.ids) <= {ids["b"], ids["c"], ids["e"]}

                cg_page = await analyst_tools._sample_page(
                    db, ds_row, FilterSpec(content_group=fx["group_id"]), "group", limit=4, page=1,
                )
                assert cg_page.total == 4
                assert cg_page.ids == [ids["a"], ids["b"], ids["c"], ids["d"]]

                cg_least = await analyst_tools._sample_page(
                    db, ds_row,
                    FilterSpec(content_group=fx["group_id"], content_typical="least"),
                    "group least", limit=4, page=1,
                )
                assert cg_least.ids == [ids["d"]]

                ctx = analyst_tools.ToolCtx(privacy=privacy, chat_id=chat.id)
                outcome = await analyst_tools._count_images(
                    db, ds_row,
                    analyst_tools.CountImagesArgs(filter=analyst_tools.ToolFilter(subfolder="sub")),
                    ctx,
                )
                assert any("3 images match" in item.text for item in outcome.items)

                # 5. content_groups_service: _read_filtered_vectors
                # Filter joins Dataset (license_filter): matches img_a (finite vec) and img_f (no vec).
                fp = ImageFilterParams(
                    dataset_id=ds_id,
                    license_filter=json.dumps(["CC-BY-4.0"]),
                )
                vec_ids, vec_blobs, total = await content_groups_service._read_filtered_vectors(db, fp)
                assert total == 2
                assert vec_ids == [ids["a"]]
                assert len(vec_blobs) == 1

                # Subfolder "sub" matches img_b (finite), img_c (finite), img_e (NaN -> skipped)
                fp_sub = ImageFilterParams(dataset_id=ds_id, subfolder="sub")
                vec_ids2, vec_blobs2, total2 = await content_groups_service._read_filtered_vectors(db, fp_sub)
                assert total2 == 3
                assert vec_ids2 == sorted([ids["b"], ids["c"]])
                assert len(vec_blobs2) == 2

    run(scenario())


def test_search_matches_video_frames_and_renamed_filenames(tmp_path):
    """Decision 25 Step 5 safeguard: `search` matches `Image.filename` as well as
    `original_filename` and `caption_text` across `/images/`, `/images/count`, `/images/ids`,
    and analyst `count_images` — covering extracted video frames and renamed images."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("search-filename")
            ds_id = ds["id"]
            async with env.Session() as db:
                vid = Video(
                    dataset_id=ds_id,
                    filename="episode01.mp4",
                    original_filename="episode01.mp4",
                    file_path=f"/tmp/{ds_id}/videos/episode01.mp4",
                )
                db.add(vid)
                await db.flush()
                frame = Image(
                    dataset_id=ds_id,
                    filename="ep01_00042.png",
                    original_filename="episode01.mp4",
                    file_path=f"/tmp/{ds_id}/ep01_00042.png",
                    caption_text="a forest trail",
                    source_video_id=vid.id,
                    source_timestamp_ms=42_000,
                )
                renamed = Image(
                    dataset_id=ds_id,
                    filename="curated_hero_007.png",
                    original_filename="IMG_9999.jpg",
                    file_path=f"/tmp/{ds_id}/curated_hero_007.png",
                    caption_text="a mountain sunrise",
                )
                other = Image(
                    dataset_id=ds_id,
                    filename="plain_01.png",
                    original_filename="plain_01.png",
                    file_path=f"/tmp/{ds_id}/plain_01.png",
                    caption_text="an ocean wave",
                )
                db.add_all([frame, renamed, other])
                await db.commit()
                ids = {"frame": frame.id, "renamed": renamed.id, "other": other.id}

            for query, want in (
                ("00042", {ids["frame"]}),               # video frame `filename`
                ("EPISODE01", {ids["frame"]}),           # video frame `original_filename` (case-insensitive)
                ("curated_hero", {ids["renamed"]}),      # renamed image's new `filename`
                ("img_9999", {ids["renamed"]}),          # renamed image's old `original_filename`
                ("sunrise", {ids["renamed"]}),           # caption text still works
            ):
                params = {"dataset_id": ds_id, "search": query}
                r_list = await env.client.get(f"{API}/images/", params=params)
                r_cnt = await env.client.get(f"{API}/images/count", params=params)
                r_ids = await env.client.get(f"{API}/images/ids", params=params)
                assert {r["id"] for r in r_list.json()} == want, query
                assert r_cnt.json()["count"] == len(want), query
                assert set(r_ids.json()["ids"]) == want, query

            # Analyst `count_images` sees the same match via `image_filters`.
            async with env.Session() as db:
                from backend.models import Dataset

                chat = Chat(dataset_id=ds_id, title="t", privacy={})
                db.add(chat)
                await db.flush()
                ds_row = await db.get(Dataset, ds_id)
                priv = {"numbers": True, "file_names": True, "captions": True}
                out = await analyst_tools._count_images(
                    db, ds_row,
                    analyst_tools.CountImagesArgs(filter=analyst_tools.ToolFilter(search="ep01_00042")),
                    analyst_tools.ToolCtx(privacy=priv, chat_id=chat.id),
                )
                assert any("1 images match" in i.text for i in out.items)

    run(scenario())

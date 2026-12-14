"""`backend/scripts/look_for.py`: the pure logic and the `build` round trip. Torch-free: the
CLIP and LLM steps are not run here."""
import argparse
import json
import sqlite3
from types import SimpleNamespace

import pytest

from backend.scripts import look_for as lf

# ── whole-word hits ────────────────────────────────────────────────────────────


def test_word_hit_is_whole_word_and_case_insensitive():
    assert lf.word_hit("A knight holds a Sword.", ["sword"])
    assert not lf.word_hit("The category is large.", ["cat"])
    assert not lf.word_hit("a swordfish", ["sword"])
    assert lf.word_hit("two blades crossed", ["sword", "blades"])  # a plural synonym
    assert not lf.word_hit("two blades crossed", ["blade"])         # no stemming
    assert not lf.word_hit(None, ["sword"])
    assert not lf.word_hit("anything", [])
    assert lf.word_hit("a (c++) program", ["c++"])  # regex metacharacters are literal


# ── sampling ───────────────────────────────────────────────────────────────────


def test_sample_is_deterministic_and_order_independent():
    ids = [f"i{n:02d}" for n in range(40)]
    hits = {"i03", "i07", "i11"}
    a = lf.sample_keys(ids, hits, 10, 50, 0, "sword")
    b = lf.sample_keys(list(reversed(ids)), hits, 10, 50, 0, "sword")
    assert a == b
    assert len(a) == 10 and hits <= set(a)
    assert lf.sample_keys(ids, hits, 10, 50, 1, "sword") != a  # another seed, another sample


def test_sample_caps_hits_and_keeps_n_total():
    ids = [f"i{n:02d}" for n in range(30)]
    hits = set(ids[:20])
    got = lf.sample_keys(ids, hits, 12, 5, 0, "k")
    assert len(got) == 12
    assert len(set(got) & hits) == 5          # hits up to the cap, the rest are others
    assert len(lf.sample_keys(ids, hits, 3, 5, 0, "k")) == 3  # n smaller than the cap wins


# ── top-K% recall ──────────────────────────────────────────────────────────────


def test_topk_recall_on_a_tiny_ranking():
    scores = {"a": 0.9, "b": 0.8, "c": 0.7, "d": 0.2, "e": 0.1}
    pos = {"a", "d"}
    assert lf.topk_recall(scores, pos, 0.2) == 0.5   # top 1 of 5: only "a"
    assert lf.topk_recall(scores, pos, 0.6) == 0.5   # top 3: "a"
    assert lf.topk_recall(scores, pos, 0.8) == 1.0   # top 4 reaches "d"
    assert lf.topk_recall(scores, set(), 0.5) is None
    assert lf.topk_recall(scores, {"zzz"}, 0.5) is None
    # k never rounds down to 0, and 0.1 * 30 is not 4 because of float noise
    assert lf.topk_recall({"a": 1.0}, {"a"}, 0.05) == 1.0
    many = {f"i{n:02d}": float(-n) for n in range(30)}
    assert lf.topk_recall(many, {"i02"}, 0.1) == 1.0 and lf.topk_recall(many, {"i03"}, 0.1) == 0.0


# ── truth merge ────────────────────────────────────────────────────────────────


def test_merge_truth():
    m = lf.merge_truth
    assert m("captioned", True, False, None) is True
    assert m("captioned", False, True, None) is True
    assert m("captioned", False, False, None) is False
    assert m("captioned", True, False, "no") is False          # a judgement beats the caption
    assert m("captioned", False, False, "yes") is True
    assert m("captioned", True, False, "unclear") is None      # excluded
    assert m("uncaptioned", None, False, None) is None         # unjudged: no truth
    assert m("uncaptioned", None, True, None) is None
    assert m("uncaptioned", None, False, "yes") is True
    assert m("uncaptioned", None, False, "no") is False


# ── log-odds ───────────────────────────────────────────────────────────────────


def test_logodds_to_prob():
    assert lf.logodds_to_prob(None) is None
    assert lf.logodds_to_prob(0.0) == 0.5
    assert lf.logodds_to_prob(2.0) == pytest.approx(0.8807970779778823)
    assert lf.logodds_to_prob(-2.0) == pytest.approx(1 - 0.8807970779778823)
    assert lf.logodds_to_prob(-2000.0) == 0.0 and lf.logodds_to_prob(2000.0) == 1.0  # no overflow
    assert lf.said_yes(0.1) is True and lf.said_yes(0.0) is False and lf.said_yes(None) is None


# ── pooled metrics and verdicts ────────────────────────────────────────────────


def test_pooled_metrics_counts_unsure_as_a_miss():
    items = [(True, True), (True, False), (True, None), (False, True), (False, False), (False, None)]
    m = lf.pooled_metrics(items)
    assert (m["pos"], m["neg"], m["tp"], m["fp"], m["unsure"]) == (3, 3, 1, 1, 2)
    assert m["recall"] == pytest.approx(1 / 3) and m["false_yes"] == pytest.approx(1 / 3)
    empty = lf.pooled_metrics([])
    assert empty["recall"] is None and empty["false_yes"] is None


def test_run_verdict_edges():
    def v(tp, pos, fp, neg):
        return lf.run_verdict(lf.pooled_metrics(
            [(True, True)] * tp + [(True, False)] * (pos - tp)
            + [(False, True)] * fp + [(False, False)] * (neg - fp)))

    assert v(80, 100, 5, 100) is True        # exactly 0.80 and exactly 0.05
    assert v(79, 100, 5, 100) is False
    assert v(80, 100, 6, 100) is False
    assert lf.run_verdict(lf.pooled_metrics([(True, True)])) is None  # no negatives


def test_clip_verdict_edges():
    ok = (10, 0.90)
    bad = (10, 0.89)
    assert lf.clip_verdict([ok, ok, ok, bad]) == (True, 4, 3)     # exactly 3 of 4
    assert lf.clip_verdict([ok, ok, bad, bad]) == (False, 4, 2)
    assert lf.clip_verdict([ok, (4, 0.0)]) == (True, 1, 1)        # under 5 positives: not eligible
    assert lf.clip_verdict([(4, 1.0)]) == (None, 0, 0)
    assert lf.clip_verdict([(5, None)]) == (None, 0, 0)


# ── ask: the 400/422 fallback ──────────────────────────────────────────────────


class _Refused(Exception):
    status_code = 400


def _choice(logodds_token="yes"):
    top = [SimpleNamespace(token="yes", logprob=-0.1), SimpleNamespace(token="no", logprob=-3.0)]
    tok = SimpleNamespace(token=logodds_token, top_logprobs=top)
    return SimpleNamespace(
        message=SimpleNamespace(content="yes", reasoning_content=None),
        finish_reason="stop", logprobs=SimpleNamespace(content=[tok]))


class _FakeClient:
    def __init__(self, refuse_extra):
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.refuse_extra = refuse_extra

    def _create(self, **kw):
        self.calls.append(kw)
        if self.refuse_extra and kw.get("extra_body"):
            raise _Refused("no")
        return SimpleNamespace(choices=[_choice()])


def test_ask_one_drops_thinking_off_after_a_400_and_remembers():
    from backend.ml import yes_no_logprobs as yn
    client = _FakeClient(refuse_extra=True)
    state = {"extra": dict(yn.THINKING_OFF), "fallback": False}
    res = lf.ask_one(client, "m", "data:x", "a sword", thinking=False, retry_cap=None, state=state)
    assert res["logodds"] == pytest.approx(2.9)
    assert state["extra"] is None and state["fallback"] is True
    assert len(client.calls) == 2 and client.calls[1]["extra_body"] is None
    lf.ask_one(client, "m", "data:x", "a sword", thinking=False, retry_cap=None, state=state)
    assert len(client.calls) == 3 and client.calls[2]["extra_body"] is None  # remembered
    assert all("temperature" not in c for c in client.calls)


# ── build round trip ───────────────────────────────────────────────────────────


def _make_db(tmp_path):
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.executescript("""
        create table datasets (id text primary key, name text);
        create table images (id text primary key, dataset_id text, filename text, file_path text,
                             caption_text text, clip_embedding blob);
        create table labels (id integer primary key, name text);
        create table image_labels (image_id text, label_id integer);
    """)
    con.execute("insert into datasets values ('d1', 'demo')")
    con.execute("insert into datasets values ('d2', 'other')")
    files = {}
    for n in range(5):
        p = tmp_path / f"img{n}.png"
        p.write_bytes(b"x")
        files[n] = str(p)
    rows = [
        ("i0", "d1", "img0.png", files[0], "A knight with a Sword.", None),
        ("i1", "d1", "img1.png", files[1], "A category of cats.", None),
        ("i2", "d1", "img2.png", files[2], "", None),                       # uncaptioned
        ("i3", "d1", "img3.png", str(tmp_path / "gone.png"), "A sword.", None),  # file missing
        ("i4", "d2", "img4.png", files[4], "A sword.", None),               # another dataset
    ]
    con.executemany("insert into images values (?,?,?,?,?,?)", rows)
    con.execute("insert into labels values (1, 'VFX')")
    con.execute("insert into image_labels values ('i1', 1)")
    con.commit()
    con.close()
    return db


def test_build_round_trip(tmp_path, capsys):
    db = _make_db(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    (work / "details.json").write_text(json.dumps([
        {"key": "sword", "phrase": "a sword", "synonyms": ["sword", "swords"], "kind": "captioned"},
        {"key": "cat", "phrase": "a cat", "synonyms": ["cat"], "kind": "captioned", "label": "vfx"},
        {"key": "hat", "phrase": "a hat", "synonyms": ["hat"], "kind": "uncaptioned", "label": "VFX"},
    ]), encoding="utf-8")
    args = argparse.Namespace(db=str(db), dataset="demo", captioned_only=False, name="t", work=str(work))
    lf.cmd_build(args)
    data = json.loads((work / "set-t.json").read_text(encoding="utf-8"))
    assert data["missing_files"] == 1
    by = {r["id"]: r for r in data["images"]}
    assert set(by) == {"i0", "i1", "i2"}                      # missing file and other dataset dropped
    assert by["i0"]["hits"]["sword"] == {"caption_hit": True, "label_hit": False}
    assert by["i1"]["hits"]["cat"] == {"caption_hit": False, "label_hit": True}  # "cats" is not "cat"; label is
    assert by["i2"]["hits"]["sword"]["caption_hit"] is False
    assert by["i0"]["hits"]["hat"] == {"caption_hit": None, "label_hit": False}
    assert by["i1"]["hits"]["hat"]["label_hit"] is True
    assert by["i0"]["file_path"].endswith("img0.png")

    # captioned-only drops the empty caption as well
    args.captioned_only = True
    lf.cmd_build(args)
    data = json.loads((work / "set-t.json").read_text(encoding="utf-8"))
    assert {r["id"] for r in data["images"]} == {"i0", "i1"}

    # the database was only read
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from images").fetchone()[0] == 5
    con.close()


def test_pick_counts_documents_not_occurrences():
    words, pairs = lf.candidate_counts(["A sword, a sword!", "The red sword.", "A shield."])
    assert words["sword"] == 2 and words["shield"] == 1
    assert pairs["red sword"] == 1 and "a sword" not in pairs


def test_review_items_and_report(tmp_path):
    data = {"name": "t", "dataset": "demo", "details": [
        {"key": "s", "phrase": "a sword", "synonyms": ["sword"], "kind": "captioned"},
        {"key": "h", "phrase": "a hat", "synonyms": [], "kind": "uncaptioned"}],
        "images": [{"id": f"i{n}", "file_path": "x", "hits": {
            "s": {"caption_hit": n < 3, "label_hit": False},
            "h": {"caption_hit": None, "label_hit": False}}} for n in range(8)]}

    def ans(lo):
        return {"logodds": lo, "answer": "", "finish": "stop", "seconds": 1.0, "retried": False}

    answers = {}
    for n in range(8):
        answers[f"i{n}|s"] = ans(1.0 if n in (0, 5) else -1.0)   # i5: model yes, no hit; i1,i2: model no, hit
        answers[f"i{n}|h"] = ans(1.0 if n == 4 else -1.0)
    run = {"meta": {"name": "t", "model": "m", "thinking": False}, "answers": answers}
    items = lf.review_items(data, [run], audit=2, uncaptioned_noes=3, seed=0)
    assert {"i5", "i1", "i2"} <= set(items["s"]) and "i0" not in items["s"]
    assert len(items["s"]) == 3 + 2                                # disagreements + audit
    assert "i4" in items["h"] and len(items["h"]) == 1 + 3
    assert items == lf.review_items(data, [run], audit=2, uncaptioned_noes=3, seed=0)

    judged = {"i4|h": "yes", "i5|s": "unclear"}
    lines = lf.report_dataset("t", data, None, [run], judged)
    text = "\n".join(lines)
    assert "a sword" in text and "a hat" in text and "No rank-t.json" in text
    truth = lf.truth_table(data, judged)
    assert truth["h"]["i4"] is True and truth["h"]["i0"] is None and truth["s"]["i5"] is None

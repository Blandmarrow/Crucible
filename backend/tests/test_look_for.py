"""`backend/scripts/look_for.py`: the pure logic and the `build` round trip. Torch-free: the
CLIP and LLM steps are not run here."""
import argparse
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest
from PIL import Image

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
    # the app's verdict_of: no below 0, yes from 0 up
    assert lf.said_yes(0.1) is True and lf.said_yes(0.0) is True
    assert lf.said_yes(-0.1) is False and lf.said_yes(None) is None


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
    """`refuse_extra`: a 400 whenever extra_body is sent. `refuse_all`: a 400 always.
    `lengths`: finish reasons to return in order (then "stop")."""

    def __init__(self, refuse_extra=False, refuse_all=False, lengths=()):
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.refuse_extra, self.refuse_all = refuse_extra, refuse_all
        self.lengths = list(lengths)

    def _create(self, **kw):
        self.calls.append(kw)
        if self.refuse_all or (self.refuse_extra and kw.get("extra_body")):
            raise _Refused("no")
        ch = _choice()
        if self.lengths and self.lengths.pop(0):
            ch.finish_reason = "length"
            ch.message.content = ""
        return SimpleNamespace(choices=[ch])


def _state():
    from backend.ml import yes_no_logprobs as yn
    return {"extra": dict(yn.THINKING_OFF), "fallback": False}


def test_ask_one_drops_thinking_off_after_a_400_and_remembers():
    client = _FakeClient(refuse_extra=True)
    state = _state()
    res = lf.ask_one(client, "m", "data:x", "a sword", thinking=False, retry_cap=None, state=state)
    assert res["logodds"] == pytest.approx(2.9)
    assert state["extra"] is None and state["fallback"] is True
    assert len(client.calls) == 2 and client.calls[1]["extra_body"] is None
    lf.ask_one(client, "m", "data:x", "a sword", thinking=False, retry_cap=None, state=state)
    assert len(client.calls) == 3 and client.calls[2]["extra_body"] is None  # remembered
    assert all("temperature" not in c for c in client.calls)


def test_ask_one_keeps_the_fields_when_the_plain_retry_fails_too():
    client = _FakeClient(refuse_all=True)
    state = _state()
    with pytest.raises(_Refused):
        lf.ask_one(client, "m", "data:x", "a sword", thinking=False, retry_cap=None, state=state)
    assert state["extra"] is not None and state["fallback"] is False
    assert len(client.calls) == 2 and client.calls[1]["extra_body"] is None


def test_ask_one_retries_a_cutoff_at_four_times_the_cap():
    from backend.ml import yes_no_logprobs as yn
    client = _FakeClient(lengths=[True, False])
    res = lf.ask_one(client, "m", "u", "a sword", thinking=False, retry_cap=None, state=_state())
    assert [c["max_tokens"] for c in client.calls] == [yn.CAP_OFF, yn.CAP_OFF * lf.RETRY_CAP_FACTOR]
    assert res["retried"] is True and res["cutoff"] is False and res["logodds"] is not None
    # thinking: --retry-cap if given, else 4 x the thinking cap
    for given, want in ((9000, 9000), (None, yn.CAP_THINKING * 4)):
        client = _FakeClient(lengths=[True, False])
        lf.ask_one(client, "m", "u", "a sword", thinking=True, retry_cap=given,
                   state={"extra": None, "fallback": False})
        assert [c["max_tokens"] for c in client.calls] == [yn.CAP_THINKING, want]


def test_a_still_cut_off_answer_is_cached_as_cutoff_and_left_out_of_the_metrics():
    client = _FakeClient(lengths=[True, True])
    res = lf.ask_one(client, "m", "u", "a sword", thinking=False, retry_cap=None, state=_state())
    assert res["cutoff"] is True and res["logodds"] is None and res["finish"] == "length"
    data = _tiny_set()
    run = _run({"i0|s": res, "i1|s": _ans(-1.0), "i2|s": _ans(1.0)})
    old = _ans(None)
    old["finish"] = "length"                      # an older cache: no "cutoff" key
    run["answers"]["i3|s"] = old
    s = lf.score_run(data, lf.truth_table(data, {}), run)
    p = s["pooled"]
    assert p["cutoff"] == 2 and p["unsure"] == 0
    assert (p["pos"], p["neg"], p["tp"], p["fp"]) == (1, 1, 0, 1)   # i1 hit but said no; i2 no hit but said yes


def test_unsure_but_not_cut_off_is_a_miss():
    data = _tiny_set()
    run = _run({"i0|s": _ans(None), "i4|s": _ans(None)})
    p = lf.score_run(data, lf.truth_table(data, {}), run)["pooled"]
    assert (p["pos"], p["tp"], p["neg"], p["fp"], p["unsure"], p["cutoff"]) == (1, 0, 1, 0, 2, 0)


# ── helpers for the set/run tests ───────────────────────────────────────────────


def _ans(lo):
    return {"logodds": lo, "answer": "", "finish": "stop", "seconds": 1.0, "retried": False, "cutoff": False}


def _run(answers, **meta):
    return {"meta": {"name": "t", "model": "m", "thinking": False, **meta}, "answers": answers, "file": "ask-t.json"}


def _tiny_set(n=10, captioned_hits=(0, 1, 3)):
    """Ten images; captioned detail `s` has caption hits at `captioned_hits`; uncaptioned `h`."""
    return {"name": "t", "dataset": "demo", "details": [
        {"key": "s", "phrase": "a sword", "synonyms": ["sword"], "kind": "captioned"},
        {"key": "h", "phrase": "a hat", "synonyms": [], "kind": "uncaptioned"}],
        "images": [{"id": f"i{k}", "file_path": "x", "hits": {
            "s": {"caption_hit": k in captioned_hits, "label_hit": False},
            "h": {"caption_hit": None, "label_hit": False}}} for k in range(n)]}


def test_resume_with_other_settings_is_refused(tmp_path):
    old = {"image_side": 768, "sample": 100, "hits_cap": 50, "seed": 0, "thinking": False, "retry_cap": None}
    assert lf.meta_clash({}, old) == ""
    assert lf.meta_clash(old, dict(old, retry_cap=9)) == ""          # retry cap may differ
    assert "sample" in lf.meta_clash(old, dict(old, sample=200))
    assert "image_side" in lf.meta_clash(old, dict(old, image_side=512))
    work = tmp_path
    (work / "set-t.json").write_text(json.dumps(_tiny_set()), encoding="utf-8")
    cache = {"meta": dict(old, name="t", model="m"), "answers": {}}
    (work / "ask-t-m-nothink.json").write_text(json.dumps(cache), encoding="utf-8")
    args = argparse.Namespace(work=str(work), name="t", base_url="http://x", model="m", api_key_env=None,
                              provider=None, provider_db=None, thinking=False, sample=200, hits_cap=50,
                              seed=0, limit=None, image_side=768, retry_cap=None, redo_unsure=False,
                              force_meta=False)
    import sys
    sys.modules.setdefault("openai", SimpleNamespace(OpenAI=lambda **kw: object()))
    with pytest.raises(SystemExit) as e:
        lf.cmd_ask(args)
    assert "different settings" in str(e.value)


# ── review buckets and the report's weighting ───────────────────────────────────


def _bucket_plan():
    data = _tiny_set(n=10, captioned_hits=(0, 1, 2, 3))   # s: caption yes at i0..i3
    # run says: i0,i1 yes (agree yes); i2 no (disagree); i3 no (disagree); i4 yes (disagree);
    # i5..i9 no (agreed no, five of them)
    answers = {f"i{k}|s": _ans(1.0 if k in (0, 1, 4) else -1.0) for k in range(10)}
    answers.update({f"i{k}|h": _ans(1.0 if k in (6, 7) else -1.0) for k in range(10)})
    answers["i9|s"] = {**_ans(None), "finish": "length", "cutoff": True}    # cut off: no vote, not sampled
    run = _run(answers)
    return data, run, lf.review_plan(data, [run], audit=2, uncaptioned_noes=3, seed=0, audit_yes=1)


def test_review_buckets_and_populations():
    data, run, plan = _bucket_plan()
    b = plan["buckets"]
    assert {k for k, v in b.items() if v == "disagree"} == {"i2|s", "i3|s", "i4|s"}
    assert len([1 for k, v in b.items() if v == "audit_no"]) == 2
    assert len([1 for k, v in b.items() if v == "audit_yes"]) == 1
    assert {k for k, v in b.items() if v == "unc_yes"} == {"i6|h", "i7|h"}
    assert len([1 for k, v in b.items() if v == "unc_no"]) == 3
    assert plan["populations"]["s"] == {"agreed_no": 4, "agreed_yes": 2, "unc_yes": 0, "unc_no": 0}
    assert plan["populations"]["h"] == {"agreed_no": 0, "agreed_yes": 0, "unc_yes": 2, "unc_no": 8}
    assert set(plan["items"]["s"]) == {k.split("|")[0] for k in b if k.endswith("|s")}
    assert all(k.split("|")[0] != "i9" for k in b if k.endswith("|s"))
    # the pair is in one bucket only; the plan is repeatable; a pair outside the set is skipped
    assert plan == lf.review_plan(data, [run], audit=2, uncaptioned_noes=3, seed=0, audit_yes=1)
    run["answers"]["zz|s"] = _ans(1.0)
    run["answers"]["i1|nokey"] = _ans(1.0)
    assert lf.review_plan(data, [run], 2, 3, 0, 1) == plan


def test_review_writes_items_file_without_leaking_buckets_into_the_html(tmp_path):
    data, run, plan = _bucket_plan()
    for r in data["images"]:
        r["file_path"] = str(tmp_path / f"{r['id']}.png")
    for r in data["images"][:9]:                    # i9 has no file: no card, no bucket entry
        Image.new("RGB", (8, 8)).save(tmp_path / f"{r['id']}.png")
    (tmp_path / "set-t.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "ask-t.json").write_text(json.dumps(run), encoding="utf-8")
    args = argparse.Namespace(work=str(tmp_path), name="t", runs=["ask-*.json"], audit=2, audit_yes=1,
                              uncaptioned_noes=3, seed=0, max_items=400, force=False)
    lf.cmd_review(args)
    page = (tmp_path / "review-t.html").read_text(encoding="utf-8")
    for word in ("disagree", "audit_no", "audit_yes", "unc_yes", "unc_no", "agreed"):
        assert word not in page
    items = json.loads((tmp_path / "review-t-items.json").read_text(encoding="utf-8"))
    assert items["buckets"] == {k: v for k, v in plan["buckets"].items()}
    assert page.count("<figure>") == len(plan["buckets"])


def test_expand_runs_globs_relative_to_work(tmp_path):
    for n in ("ask-a-x.json", "ask-a-y.json", "other.json"):
        (tmp_path / n).write_text("{}", encoding="utf-8")
    got = lf.expand_runs(["ask-a-*.json", "other"], tmp_path)
    assert [os.path.basename(g) for g in got] == ["ask-a-x.json", "ask-a-y.json", "other.json"]
    with pytest.raises(SystemExit):
        lf.expand_runs(["nope-*.json"], tmp_path)


def test_adjusted_recall_arithmetic():
    audits = {"a": {"no_judged": 10, "no_yes": 2, "pop_no": 50,     # 20% of the 40 unjudged = 8 hidden
                    "yes_judged": 10, "yes_no": 1, "pop_yes": 30},  # 10% of the 20 unjudged = 2 false
              "b": {"no_judged": 4, "no_yes": 1, "pop_no": 20,      # 25% of 16 = 4 hidden
                    "yes_judged": 0, "yes_no": 0, "pop_yes": 9},    # nothing judged: adds none
              "c": {"no_judged": 0, "no_yes": 0, "pop_no": 99,
                    "yes_judged": 0, "yes_no": 0, "pop_yes": 0}}
    adj, hidden = lf.adjusted_recall(tp=45, pos=60, audits=audits)
    assert hidden == pytest.approx(12.0)
    assert adj == pytest.approx((45 - 2) / (60 - 2 + 12))


def test_audit_stats_and_report_lines():
    data, run, plan = _bucket_plan()
    items = {"buckets": plan["buckets"], "populations": plan["populations"]}
    judged = {}
    for k, b in plan["buckets"].items():
        if b == "audit_no":
            judged[k] = "yes"
        elif b == "audit_yes":
            judged[k] = "no"
    a = lf.audit_stats(data, items, judged)["s"]
    assert (a["no_judged"], a["no_yes"], a["yes_judged"], a["yes_no"], a["pop_no"], a["pop_yes"]) == (2, 2, 1, 1, 4, 2)
    text = "\n".join(lf.report_dataset("t", data, None, [run], judged, items))
    assert "Caption-only truth" in text and "Audit-adjusted pooled recall" in text
    assert "[ask-t.json]" in text                               # the label carries the file name
    no_items = "\n".join(lf.report_dataset("t", data, None, [run], judged, None))
    assert "audit results skipped" in no_items


def test_uncaptioned_estimates_hand_computed():
    # 20 model yeses, 10 judged, 5 yes: precision 0.5. 100 quiet pairs, 30 judged, 3 yes: hidden 0.1.
    e = lf.estimate_uncaptioned(20, 5, 10, 100, 3, 30)
    assert e["precision"] == 0.5 and e["hidden_rate"] == pytest.approx(0.1)
    assert e["est_pos"] == pytest.approx(0.5 * 20 + 0.1 * 100)            # 20
    assert e["est_recall"] == pytest.approx(10 / 20)
    assert e["est_false_yes"] == pytest.approx(10 / (0.9 * 100 + 10))     # 0.1
    assert lf.estimate_uncaptioned(20, 0, 0, 100, 3, 30)["est_pos"] is None


def test_uncaptioned_stay_out_of_the_pooled_numbers():
    data, run, plan = _bucket_plan()
    items = {"buckets": plan["buckets"], "populations": plan["populations"]}
    judged = {"i6|h": "yes", "i7|h": "no"}
    truth = lf.truth_table(data, judged)
    s = lf.score_run(data, truth, run)
    assert s["pooled"]["pos"] + s["pooled"]["neg"] == sum(
        s["per"]["s"][k] for k in ("pos", "neg"))
    text = "\n".join(lf.report_dataset("t", data, None, [run], judged, items))
    assert "estimates from a judged sample" in text and "a hat" in text


# ── CLIP ceiling and prevalence ─────────────────────────────────────────────────


def test_clip_ceiling_excludes_a_detail_that_cannot_reach_the_mark():
    assert lf.clip_ceiling(10, 100) == 1.0                  # k = 20 >= 10 positives
    assert lf.clip_ceiling(40, 100) == 0.5                  # k = 20 of 40
    assert lf.clip_ceiling(0, 100) is None
    ok = (10, 0.95, 1.0)
    thin = (40, 0.5, 0.5)                                    # ceiling 50%: excluded, not a fail
    assert lf.clip_verdict([ok, thin]) == (True, 1, 1)
    assert lf.clip_verdict([thin]) == (None, 0, 0)
    assert lf.clip_verdict([ok, (10, 0.5, 1.0)]) == (False, 2, 1)
    # the share is exact: 3 of 4 passes, with no float edge
    good = (10, 0.9, 1.0)
    assert lf.clip_verdict([good, good, good, (10, 0.1, 1.0)])[0] is True


def test_report_clip_table_has_prevalence_and_skips_a_missing_detail():
    data = _tiny_set()
    scores = {f"i{k}": float(-k) for k in range(10)}
    rank = {"scores": {"s": {"bare": scores, "photo": scores}}}   # "h" missing from rank
    text = "\n".join(lf.report_dataset("t", data, rank, [], {}))
    assert "prevalence" in text and "30%" in text and "not in rank-t.json" in text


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

"""`backend/scripts/content_groups.py`: the grouping, the choice of k, the names, the pass
mark and the read-only round trip. numpy only: no torch, no images decoded but the sheet's."""
import json
import sqlite3
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from backend.scripts import content_groups as cg
from backend.services import content_grouping


def planted(k: int, per: int, dim: int = 64, spread: float = 0.05, seed: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """`k` tight clusters of `per` unit vectors around random directions."""
    rng = np.random.default_rng(seed)
    centres = cg.normalise(rng.normal(size=(k, dim)))
    truth = np.repeat(np.arange(k), per)
    x = cg.normalise(centres[truth] + rng.normal(0, spread, (k * per, dim)))
    return x, truth


def same_partition(a: np.ndarray, b: np.ndarray) -> bool:
    """Whether two labelings split the points the same way, whatever the group numbers."""
    pairs = set(zip(a.tolist(), b.tolist()))
    return len(pairs) == len(set(a.tolist())) == len(set(b.tolist()))


# ── the grouping ───────────────────────────────────────────────────────────────


def test_planted_clusters_are_recovered():
    x, truth = planted(5, 40)
    labels, centres = cg.spherical_kmeans(x, 5)
    assert same_partition(labels, truth)
    assert np.allclose(np.linalg.norm(centres, axis=1), 1.0, atol=1e-5)


def test_the_same_vectors_give_the_same_groups():
    x, _ = planted(4, 30, spread=0.3)
    a, ca = cg.spherical_kmeans(x, 6)
    b, cb = cg.spherical_kmeans(x.copy(), 6)
    assert np.array_equal(a, b) and np.array_equal(ca, cb)


def test_groups_are_numbered_largest_first():
    rng = np.random.default_rng(0)
    centres = cg.normalise(rng.normal(size=(3, 32)))
    truth = np.array([0] * 10 + [1] * 50 + [2] * 25)
    x = cg.normalise(centres[truth] + rng.normal(0, 0.03, (len(truth), 32)))
    labels, _ = cg.spherical_kmeans(x, 3)
    sizes = np.bincount(labels)
    assert sizes.tolist() == [50, 25, 10]


def test_an_empty_group_is_reseeded(monkeypatch):
    # Three seeds on copies of one point leave two groups empty after the first step; the
    # reseed must hand each a point of its own.
    rng = np.random.default_rng(1)
    a, b, c = cg.normalise(rng.normal(size=(3, 16)))
    x = np.stack([a] * 6 + [b, c])
    # The algorithm lives in the app module since H2a; patch it there.
    monkeypatch.setattr(content_grouping, "_kpp_init", lambda xx, k, r: xx[[0, 1, 2]].copy())
    labels, _ = cg.spherical_kmeans(x, 3)
    assert sorted(np.bincount(labels, minlength=3).tolist()) == [1, 1, 6]


def test_exact_duplicates_never_leave_an_empty_group():
    # Two distinct vectors, many copies each: k=3 and k=4 can only make two groups.
    rng = np.random.default_rng(4)
    a, b = cg.normalise(rng.normal(size=(2, 16)))
    x = np.stack([a] * 30 + [b] * 10)
    for k in (3, 4):
        labels, centres = cg.spherical_kmeans(x, k)
        sizes = np.bincount(labels).tolist()
        assert 0 not in sizes and len(centres) == len(sizes)
        assert sorted(sizes, reverse=True) == sizes


def test_above_the_cap_centres_come_from_a_sample(monkeypatch):
    monkeypatch.setattr(content_grouping, "FIT_CAP", 60)
    x, truth = planted(3, 50)
    labels, centres = cg.spherical_kmeans(x, 3)
    assert len(labels) == 150            # every vector is placed, not just the sample
    assert same_partition(labels, truth)


# ── choosing k ─────────────────────────────────────────────────────────────────


def test_the_silhouette_finds_the_planted_k():
    x, _ = planted(6, 30, spread=0.04)
    chosen = cg.choose_groupings(x)
    assert chosen["k_silhouette"] == 6
    assert set(chosen["curve"]) == set(range(2, 13))
    lab, _ = chosen["runs"]["silhouette"]
    assert len(set(lab.tolist())) == 6


def test_silhouette_is_high_for_clean_clusters_and_low_for_noise():
    x, truth = planted(3, 30, spread=0.02)
    assert cg.silhouette(x, truth) > 0.8
    noise = cg.normalise(np.random.default_rng(2).normal(size=(90, 64)))
    assert cg.silhouette(noise, np.arange(90) % 3) < 0.05


def _brute_silhouette(x, labels):
    d = np.clip(1 - x @ x.T, 0, None)
    out = []
    for i in range(len(x)):
        own = labels == labels[i]
        if own.sum() == 1:
            out.append(0.0)
            continue
        a = d[i, own].sum() / (own.sum() - 1)
        b = min(d[i, labels == g].mean() for g in set(labels.tolist()) if g != labels[i])
        out.append((b - a) / max(a, b))
    return float(np.mean(out))


def test_silhouette_matches_brute_force_with_a_point_alone():
    x, truth = planted(2, 10, spread=0.3)
    labels = truth.copy()
    labels[0] = 2                         # alone in its group: scores 0
    assert cg.silhouette(x, labels) == pytest.approx(_brute_silhouette(x, labels), abs=1e-6)


def test_count_rule_and_sensible_range():
    assert cg.count_k(804) == 6 and cg.count_k(661) == 6
    assert cg.count_k(40) == 2           # held at the floor
    assert cg.count_k(10051) == 12       # held at the ceiling
    assert cg.sil_k_ok(4) and cg.sil_k_ok(12) and not cg.sil_k_ok(3)


def test_one_set_outside_the_range_sends_every_set_to_the_count_rule():
    assert cg.judged_rule([{"k_silhouette": 5}, {"k_silhouette": 9}]) == "silhouette"
    assert cg.judged_rule([{"k_silhouette": 5}, {"k_silhouette": 2}]) == "count"


def test_the_silhouette_sample_is_fixed_and_capped():
    assert np.array_equal(cg.silhouette_sample(5000), cg.silhouette_sample(5000))
    assert len(cg.silhouette_sample(5000)) == cg.SIL_SAMPLE
    assert len(cg.silhouette_sample(100)) == 100


# ── names ──────────────────────────────────────────────────────────────────────


def test_tag_names_rank_by_share_difference():
    labels = np.array([0] * 6 + [1] * 6)
    caps = (["sword, armor, beard, castle"] * 4 + ["sword, armor", "sword, night"]
            + ["forest, elf, night"] * 6)
    names = cg.name_groups(labels, caps, 2)
    assert names[0]["name"] == "sword, armor, beard"
    assert names[0]["category"] == "Tags"
    assert names[0]["terms"][0] == {"term": "sword", "group": 1.0, "rest": 0.0}
    assert names[1]["name"] == "elf, forest, night"   # equal differences: by the term


def test_prose_names_skip_stopwords_and_count_once_per_image():
    labels = np.array([0] * 5 + [1] * 5)
    caps = ["The dragon breathes fire over the dragon."] * 5 + ["A quiet harbour at dawn."] * 5
    names = cg.name_groups(labels, caps, 2)
    assert names[0]["category"] == "Captions"
    assert names[0]["name"] == "breathes, dragon, fire"   # "the" is a stopword; "over" ties and sorts fourth
    assert names[0]["terms"][1]["group"] == 1.0       # counted once per image, not twice


def test_a_term_needs_share_count_and_lift():
    labels = np.array([0] * 10 + [1] * 10)
    caps = (["castle, rare"] * 2 + ["castle"] * 8            # rare: 20% of the group, under the floor
            + ["castle, field"] * 10)                        # castle: everywhere, no lift
    names = cg.name_groups(labels, caps, 2)
    assert names[0]["name"] is None
    assert names[1]["name"] == "field"


def test_few_captions_or_none_is_group_n():
    labels = np.array([0] * 4 + [1] * 6)
    caps = ["sword, armor"] * 4 + [None] * 6
    names = cg.name_groups(labels, caps, 2)
    assert names[0]["name"] is None and names[0]["captioned"] == 4
    assert names[1]["name"] is None and names[1]["captioned"] == 0
    assert cg.label_of(names, 1) == "Group 2"


# ── the pass mark ──────────────────────────────────────────────────────────────


def _set(name, groups):
    return {"name": name, "k_silhouette": 5, "groupings": {"silhouette": {
        "k": len(groups), "groups": [{"index": i, "size": s, "name": nm} for i, (s, nm) in enumerate(groups)]}}}


def test_score_weights_groups_by_size_and_counts_unnamed_as_wrong():
    a = _set("a", [(80, "x"), (20, None)])
    b = _set("b", [(50, "y"), (40, "z"), (10, "w")])
    judged = {"grp|a|0": "one", "grp|a|1": "mixed", "name|a|0": "right",
              "grp|b|0": "one", "grp|b|1": "one", "grp|b|2": "unclear",
              "name|b|0": "partly", "name|b|1": "wrong", "name|b|2": "right"}
    res = cg.score([a, b], "silhouette", judged)
    assert res["per_set"]["a"]["share"] == 0.8 and res["per_set"]["a"]["pass"]
    assert res["per_set"]["b"]["share"] == 1.0 and res["per_set"]["b"]["unclear"] == 10
    assert res["names"] == {"right": 2, "partly": 1, "wrong": 1, "unnamed": 1}
    assert res["name_share"] == pytest.approx(3 / 5)
    assert res["names_pass"] is False and res["verdict"] is False


def test_too_much_unclear_leaves_the_verdict_open():
    # One small group called one kind and the rest unclear would score 100% without the cap.
    a = _set("a", [(70, "x"), (30, "y")])
    res = cg.score([a], "silhouette", {"grp|a|0": "unclear", "grp|a|1": "one",
                                       "name|a|0": "right", "name|a|1": "right"})
    r = res["per_set"]["a"]
    assert r["share"] == 1.0 and r["unclear_share"] == 0.7 and r["too_unclear"]
    assert r["pass"] is None and res["verdict"] is None
    # At the cap exactly, it still counts.
    b = _set("b", [(80, "x"), (20, "y")])
    res = cg.score([b], "silhouette", {"grp|b|0": "one", "grp|b|1": "unclear",
                                       "name|b|0": "right", "name|b|1": "right"})
    assert res["per_set"]["b"]["pass"] is True and res["verdict"] is True


def test_a_missing_call_leaves_the_verdict_open():
    a = _set("a", [(10, "x")])
    res = cg.score([a], "silhouette", {"grp|a|0": "one"})
    assert res["missing"] == ["name|a|0"] and res["verdict"] is None


def _members(n):
    return [[f"m{i:03}", 1 - i / 1000] for i in range(n)]


@pytest.mark.parametrize("n, near, across, edge", [
    (5, 5, 0, 0),          # all near the centre
    (12, 12, 0, 0),
    (15, 12, 3, 0),        # 3 past the twelve, no more than EDGE_N: shown as the middle
    (16, 12, 4, 0),
    (20, 12, 4, 4),        # 8 past the twelve: 4 middle, 4 edge
    (200, 12, 8, 4),
])
def test_thumbs_never_repeat_an_image(n, near, across, edge):
    a, b, c = cg.thumbs(_members(n))
    shown = a + b + c
    assert len(shown) == len(set(shown))
    assert (len(a), len(b), len(c)) == (near, across, edge)
    if n == 200:
        assert c == [f"m{i:03}" for i in range(196, 200)]
        assert b[0] > a[-1] and b[-1] < c[0]    # the middle lies between the two


def test_size_stats():
    st = cg.size_stats([60, 30, 6, 4])
    assert st["largest_share"] == 0.6
    assert st["under_5pct"] == {"groups": 1, "images": 4}
    assert st["under_8pct"] == {"groups": 2, "images": 10}


# ── the read-only round trip ───────────────────────────────────────────────────


def _db(tmp_path, n_per=12):
    db = tmp_path / "d.db"
    con = sqlite3.connect(db)
    con.executescript("create table datasets (id text primary key, name text);"
                      "create table images (id text primary key, dataset_id text, file_path text,"
                      " caption_text text, clip_embedding blob);")
    con.execute("insert into datasets values ('ds', 'Set')")
    x, truth = planted(3, n_per, dim=768, spread=0.02)
    captions = ["sword, armor, knight", "forest, elf, bow", "harbour, ship, sea"]
    for i, (v, t) in enumerate(zip(x, truth)):
        p = tmp_path / f"im{i:03}.png"
        Image.new("RGB", (8, 8), (int(t) * 80, 0, 0)).save(p)
        blob = v.astype(np.float16).tobytes() if i % 7 else None   # some without a stored vector
        con.execute("insert into images values (?,?,?,?,?)",
                    (f"i{i:03}", "ds", str(p), captions[t], blob))
    con.execute("insert into images values ('gone', 'ds', ?, 'x, y', null)", (str(tmp_path / "gone.png"),))
    con.commit()
    con.close()
    return db, x


def test_group_sheet_and_report_round_trip(tmp_path, monkeypatch):
    db, x = _db(tmp_path)
    before = db.read_bytes()
    npz = tmp_path / "computed.npz"
    ids = [f"i{i:03}" for i in range(0, 36, 7)]
    np.savez(npz, ids=np.array(ids), vecs=np.stack([x[int(i[1:])] for i in ids]))
    work = tmp_path / "work"
    monkeypatch.setattr(cg, "MIN_VECTORS", 10)
    cg.cmd_group(SimpleNamespace(db=str(db), dataset="Set", captioned_only=False, vectors_npz=str(npz),
                                 name="s", work=str(work)))
    assert db.read_bytes() == before                         # never written
    data = json.loads((work / "groups-s.json").read_text(encoding="utf-8"))
    assert data["missing_files"] == 1
    assert data["vectors"] == {"stored": 30, "computed": 6}
    sil = data["groupings"]["silhouette"]
    assert sil["k"] == 3 and [g["size"] for g in sil["groups"]] == [12, 12, 12]
    assert {g["name"] for g in sil["groups"]} == {"armor, knight, sword", "bow, elf, forest",
                                                  "harbour, sea, ship"}
    cos = [m[1] for m in sil["groups"][0]["members"]]
    assert cos == sorted(cos, reverse=True)

    # k=3 is outside the sensible range, so the sheet and report use the count rule.
    cg.cmd_sheet(SimpleNamespace(names=["s"], work=str(work)))
    sheet = (work / "sheet-s.html").read_text(encoding="utf-8")
    count = data["groupings"]["count"]
    assert sheet.count("class=card") == count["k"]
    assert "<div class=name hidden>" in sheet               # the name waits for the group call
    assert "<div class=evidence hidden>" in sheet           # the terms wait for the name call
    fp = cg.fingerprint([data], "count")
    assert json.dumps(fp) in sheet                          # stamped into every export

    # Every card the sheet shows is a call the report scores.
    keys = {f"grp|s|{g['index']}" for g in count["groups"]}
    keys |= {f"name|s|{g['index']}" for g in count["groups"] if g["name"]}
    assert keys <= {k for k in (f"{kind}|s|{g['index']}" for kind in ("grp", "name")
                                for g in count["groups"]) if f"name='{k}'" in sheet}

    judged = {k: ("one" if k.startswith("grp") else "right") for k in keys}
    judged["_sheet"] = fp
    (work / "j.json").write_text(json.dumps(judged), encoding="utf-8")
    cg.cmd_report(SimpleNamespace(names=["s"], data_only=None, work=str(work), judged="j.json"))
    report = (work / "report.md").read_text(encoding="utf-8")
    assert "Judged groupings: **count**" in report
    assert "**Verdict: pass**" in report or "**Verdict: fail**" in report
    assert "| s | Set | False | 37 | 1 | 30 | 6 | 0 | 36 | 0 | 0 |" in report   # coverage

    # Judgements made on another grouping are refused, never scored.
    judged["_sheet"] = "0123456789abcdef"
    (work / "j.json").write_text(json.dumps(judged), encoding="utf-8")
    with pytest.raises(SystemExit, match="not on these groupings"):
        cg.cmd_report(SimpleNamespace(names=["s"], data_only=None, work=str(work), judged="j.json"))


def test_report_refuses_a_missing_judgements_file(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    (work / "groups-s.json").write_text(json.dumps({"name": "s", "k_silhouette": 5}), encoding="utf-8")
    with pytest.raises(SystemExit):
        cg.cmd_report(SimpleNamespace(names=["s"], data_only=None, work=str(work), judged="nope.json"))


def test_resample_keeps_unit_vectors_near_their_source():
    x, _ = planted(3, 20, dim=768)
    xs = cg.resample(x, 500)
    assert xs.shape == (500, 768)
    assert np.allclose(np.linalg.norm(xs, axis=1), 1.0, atol=1e-5)
    assert (xs @ x.T).max(axis=1).min() > 0.95


# ── odd one out (H1b) ──────────────────────────────────────────────────────────


def _grouped(name, sizes):
    """A set with groups of the given sizes, members ordered from the centre out."""
    groups, start = [], 0
    for gi, size in enumerate(sizes):
        members = [[f"{name}-{start + i:03}", 1 - i / 1000] for i in range(size)]
        groups.append({"index": gi, "size": size, "name": f"n{gi}", "members": members})
        start += size
    paths = {m[0]: f"/x/{m[0]}.png" for g in groups for m in g["members"]}
    return {"name": name, "k_silhouette": 2, "paths": paths,
            "groupings": {"count": {"k": len(sizes), "groups": groups},
                          "silhouette": {"k": len(sizes), "groups": groups}}}


def test_odd_rounds_are_fair_and_fixed():
    sets = [_grouped("a", [40, 30, 20]), _grouped("b", [25, 12])]
    rounds = cg.plan_odd(sets, "count")
    assert rounds == cg.plan_odd(sets, "count")                  # the same plan every time
    assert len(rounds) == 5 * cg.ODD_ROUNDS
    assert [r["n"] for r in rounds] == list(range(len(rounds)))
    owner = {m[0]: (s["name"], g["index"], j) for s in sets
             for g in s["groupings"]["count"]["groups"] for j, m in enumerate(g["members"])}
    sizes = {(s["name"], g["index"]): g["size"] for s in sets for g in s["groupings"]["count"]["groups"]}
    for r in rounds:
        assert len(r["ids"]) == 6 and len(set(r["ids"])) == 6
        for pos, i in enumerate(r["ids"]):
            st, g, j = owner[i]
            assert st == r["set"]                                  # never across sets
            if pos == r["odd"]:
                assert g == r["odd_group"] != r["group"]
                assert j < max(1, sizes[(st, g)] // 2)             # typical of its own group
            else:
                assert g == r["group"]
    assert len({r["odd"] for r in rounds}) == 6                   # every place is used
    # The group's images come from the whole group, not only its centre.
    seen = {i for r in rounds if (r["set"], r["group"]) == ("a", 0) for p, i in enumerate(r["ids"]) if p != r["odd"]}
    assert max(owner[i][2] for i in seen) >= 30


def test_the_odd_sheet_reveals_nothing(tmp_path):
    sets = [_grouped("a", [20, 20])]
    rounds = cg.plan_odd(sets, "count")
    out = cg.write_odd_sheet(tmp_path, sets, "count", rounds, img_url=lambda p, side: "data:" + str(abs(hash(p))))  # opaque, like a real data URL
    page = out.read_text(encoding="utf-8")
    assert page.count("class=round") == len(rounds)
    for word in ("n0", "n1", "odd_group", '"odd"', "a-0"):        # no name, key or image id
        assert word not in page
    assert json.dumps(cg.odd_fingerprint(sets, "count", rounds)) in page


def test_score_odd():
    sets = [_grouped("a", [20, 20])]
    rounds = cg.plan_odd(sets, "count")
    answers = {f"odd|{r['n']}": str(r["odd"] if r["group"] == 0 or r["round"] < 4 else (r["odd"] + 1) % 6)
               for r in rounds}
    res = cg.score_odd(sets, rounds, answers)
    assert res["per_set"]["a"] == {"rounds": 20, "found": 14, "missing": 0, "share": 0.7, "pass": True}
    assert res["per_group"][("a", 1)]["share"] == 0.4 and res["per_group"][("a", 1)]["weak"]
    del answers["odd|0"]
    res = cg.score_odd(sets, rounds, answers)
    assert res["per_set"]["a"]["missing"] == 1 and res["per_set"]["a"]["pass"] is None


def test_report_with_odd_decides_by_it(tmp_path):
    work = tmp_path
    s = _grouped("a", [20, 20])
    s.update({"dataset": "A", "captioned_only": True, "images": 40, "missing_files": 0,
              "vectors": {"stored": 40}, "captions": {"tags": 40}, "silhouette": {},
              "seconds": {"total": 0, "kmeans": 0, "silhouette": 0}})
    (work / "groups-a.json").write_text(json.dumps(s), encoding="utf-8")
    rule = cg.judged_rule([s])
    judged = {"_sheet": cg.fingerprint([s], rule), "grp|a|0": "one", "grp|a|1": "one",
              "name|a|0": "right", "name|a|1": "partly"}
    (work / "j.json").write_text(json.dumps(judged), encoding="utf-8")
    rounds = cg.plan_odd([s], rule)
    ofp = cg.odd_fingerprint([s], rule, rounds)
    (work / "odd-key.json").write_text(json.dumps({"rule": rule, "fingerprint": ofp, "rounds": rounds}),
                                       encoding="utf-8")
    wrong = {f"odd|{r['n']}": str((r["odd"] + 1) % 6) for r in rounds}   # never found: 0%
    (work / "o.json").write_text(json.dumps({"_sheet": ofp, **wrong}), encoding="utf-8")
    args = SimpleNamespace(names=["a"], data_only=None, work=str(work), judged="j.json", odd="o.json")
    cg.cmd_report(args)
    report = (work / "report.md").read_text(encoding="utf-8")
    assert "## Odd one out" in report and "**Verdict: fail**" in report    # names pass, groups do not
    (work / "o.json").write_text(json.dumps({"_sheet": "stale", **wrong}), encoding="utf-8")
    with pytest.raises(SystemExit, match="not made on these groupings"):
        cg.cmd_report(args)

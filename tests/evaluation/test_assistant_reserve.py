"""평가셋 확장 환자 떼어 두기(evaluation/assistant_reserve.py, 튜닝 설계 §5.1 "분할 격리") — 수·뽑기·겹침 검사"""

import json
import random

import pytest

from evaluation import assistant_reserve as rv
from generator.verify.assistant_scenarios import ASSISTANT_TYPE_COUNTS


def _sc(split, type_, chart):
    gold = {"tools": ["query_patient"], "args": {"chart_no": chart}, "end": None}
    return {"id": chart, "split": split, "type": type_, "turns": [{"user": "", "gold": gold}]}


def test_type_counts_follow_dev_ratio():
    for n in rv.RESERVE.values():
        got = rv.type_counts(n)
        assert sum(got.values()) == n and set(got) == set(ASSISTANT_TYPE_COUNTS)
    assert rv.type_counts(sum(ASSISTANT_TYPE_COUNTS.values())) == ASSISTANT_TYPE_COUNTS


def test_pick_fills_from_first_pool_and_skips_used():
    used = {"C-1"}
    got = rv.pick([("a", ["C-1", "C-2"]), ("b", ["C-2", "C-3", "C-4"])], 2, used, random.Random(1))
    assert [p["source"] for p in got] == ["a", "b"] and got[0]["chart_no"] == "C-2"
    assert {p["chart_no"] for p in got} <= used and "C-1" not in {p["chart_no"] for p in got}
    again = rv.pick([("b", ["C-2", "C-3", "C-4"])], 5, used, random.Random(1))
    assert len(again) == 1  # 이미 고른 환자는 다시 고르지 않는다


def test_reserved_patients_reads_file_or_empty(tmp_path):
    file = tmp_path / "assistant_reserved.json"
    assert rv.reserved_patients(file) == set()
    data = {"patients": {"dev2": {"booking": [{"chart_no": "C-7", "source": "calls"}]}}}
    file.write_text(json.dumps(data), encoding="utf-8")
    assert rv.reserved_patients(file) == {"C-7"}


def test_problems_flag_overlap_with_gold_patients():
    scenarios = [_sc("dev", t, f"C-{i}") for i, t in enumerate(ASSISTANT_TYPE_COUNTS)]
    want = rv.quotas(scenarios)
    ok = {
        name: {t: [{"chart_no": f"{name}-{t}-{i}"} for i in range(n)] for t, n in by.items()}
        for name, by in want.items()
    }
    assert rv.problems({"patients": ok}, scenarios, []) == []
    train = [_sc("train", "lookup", ok["dev2"]["lookup"][0]["chart_no"])]
    assert any("train 정답 환자" in x for x in rv.problems({"patients": ok}, scenarios, train))
    short = {**ok, "dev2": {**ok["dev2"], "lookup": ok["dev2"]["lookup"][:1]}}
    assert any("명 <" in x for x in rv.problems({"patients": short}, scenarios, []))


def test_extra_patients_are_reserved_but_kept_apart_from_base(tmp_path):
    """모양별 추가분도 떼어 둔 환자다 — 다만 유형별 몫(base)과 따로 읽을 수 있다(앞 단계 학습 뼈대는 base만 피했다)"""
    file = tmp_path / "assistant_reserved.json"
    data = {
        "patients": {"dev2": {"booking": [{"chart_no": "C-7", "source": "calls"}]}},
        "extra": {"dev2": {"homonym": [{"chart_no": "C-8", "source": "name:가"}]}},
    }
    file.write_text(json.dumps(data), encoding="utf-8")
    assert rv.reserved_patients(file) == {"C-7", "C-8"} and rv.base_patients(file) == {"C-7"}


def test_problems_flag_extra_overlap():
    scenarios = [_sc("dev", t, f"C-{i}") for i, t in enumerate(ASSISTANT_TYPE_COUNTS)]
    ok = {
        name: {t: [{"chart_no": f"{name}-{t}-{i}"} for i in range(n)] for t, n in by.items()}
        for name, by in rv.quotas(scenarios).items()
    }
    extra = {"dev2": {"homonym": [{"chart_no": "X-1"}, {"chart_no": "X-2"}]}}
    assert rv.problems({"patients": ok, "extra": extra}, scenarios, []) == []
    train = [_sc("train", "lookup", "X-2")]
    bad = rv.problems({"patients": ok, "extra": extra}, scenarios, train)
    assert len(bad) == 1 and "extra homonym" in bad[0]
    twice = {"dev2": {"homonym": [{"chart_no": ok["dev2"]["lookup"][0]["chart_no"]}]}}
    assert any("두 번" in x for x in rv.problems({"patients": ok, "extra": twice}, scenarios, []))


def test_pick_extra_homonym_takes_whole_name_groups(monkeypatch):
    """동명이인은 이름째 뗀다 — 이미 쓴 환자가 하나라도 있는 이름은 고르지 않는다"""

    class Conn:
        def execute(self, sql):
            return [("가", "C-1"), ("가", "C-2"), ("나", "C-3"), ("나", "C-4"), ("다", "C-5")]

    visited = [f"C-{i}" for i in range(1, 9)]
    monkeypatch.setattr(rv, "sources", lambda *a, **k: {"booking": [("visited", visited)]})
    monkeypatch.setattr(rv, "nochart_lists", lambda *a, **k: [])
    monkeypatch.setattr(rv, "EXTRA", {"dev2": dict.fromkeys(rv.EXTRA["dev2"], 1)})
    scenarios = [_sc("dev", "lookup", "C-9"), _sc("test", "lookup", "C-10")]
    used = {"C-3"}
    got = rv.build_extra(Conn(), None, scenarios, used, 7)["dev2"]
    assert [p["chart_no"] for p in got["homonym"]] == ["C-1", "C-2"]
    picked = [p["chart_no"] for ps in got.values() for p in ps]
    assert len(picked) == len(set(picked)) == 4 and "C-3" not in picked


def test_weeks_before_today_without_other_side():
    """그 쪽 날짜가 든 지난주 월요일(날짜 순) — 기준일 주와 반대쪽 날짜가 든 주는 뺀다(sources·nochart_lists 공용)"""
    from datetime import date

    clinic = type("C", (), {"today": date(2026, 11, 25)})()  # 수요일
    own = {"2026-11-03", "2026-11-04", "2026-11-10", "2026-11-17", "2026-11-24"}
    other = {"2026-11-12"}
    assert rv._weeks(clinic, own, other) == [date(2026, 11, 2), date(2026, 11, 16)]


# ── holdout — dev3·시험지 환자(4B RL 설계 §9.1·§6.5) ──────────────────────────


def _holdout_data():
    return {
        "patients": {"dev2": {"booking": [{"chart_no": "C-07001", "source": "calls"}]}},
        "extra": {"dev2": {"homonym": [{"chart_no": "C-07002", "source": "name:가"}]}},
        "holdout": {
            "dev3": {
                "patients": {"booking": [{"chart_no": "C-09991", "source": "visited"}]},
                "extra": {"ask_back": [{"chart_no": "C-09993", "source": "visited"}]},
            },
            "probe": ["C-09992"],
        },
    }


def test_holdout_not_in_five_avoid_sets(tmp_path):
    """holdout은 5차 단계가 읽는 reserved_patients·base_patients에 들지 않고 holdout_patients로만 읽는다"""
    f = tmp_path / "assistant_reserved.json"
    assert rv.holdout_patients(f) == set()
    f.write_text(json.dumps(_holdout_data()), encoding="utf-8")
    five = rv.reserved_patients(f) | rv.base_patients(f)
    assert five == {"C-07001", "C-07002"}
    assert not {"C-09991", "C-09992", "C-09993"} & five
    assert rv.holdout_patients(f) == {"C-09991", "C-09992", "C-09993"}
    assert rv.holdout_patients(f, "dev3") == {"C-09991", "C-09993"}
    assert rv.holdout_patients(f, "probe") == {"C-09992"}
    no_key = {k: v for k, v in _holdout_data().items() if k != "holdout"}
    f.write_text(json.dumps(no_key), encoding="utf-8")
    assert rv.holdout_patients(f) == set()


def test_holdout_keeps_five_avoid_set(tmp_path):
    """5차 재현(4B RL 설계 §9.1) — holdout 키를 더해도 examples·phrasing이 쓰는 피할 집합
    avoid_patients(taken_keys())가 그대로"""
    from evaluation.finetune.tools import skeletons as sks

    sc_file = tmp_path / "assistant_scenarios.json"
    sc_file.write_text(json.dumps([_sc("dev", "lookup", "C-00001")]), encoding="utf-8")
    f = tmp_path / "assistant_reserved.json"
    no_key = {k: v for k, v in _holdout_data().items() if k != "holdout"}
    f.write_text(json.dumps(no_key), encoding="utf-8")
    before = sks.taken_keys(sc_file)
    f.write_text(json.dumps(_holdout_data()), encoding="utf-8")
    after = sks.taken_keys(sc_file)
    assert after == before
    assert sks.avoid_patients(after) == sks.avoid_patients(before)
    assert sks.avoid_patients(after) == {"C-00001", "C-07001", "C-07002"}


def test_largest_remainder_floors_then_adds_by_fraction_then_order():
    """내림한 뒤 소수 부분이 큰 차례로 1씩, 같으면 weights 차례(4B RL 설계 §9.1)"""
    assert rv.largest_remainder({"a": 1.5, "b": 1.5, "c": 1.0}, 4) == {"a": 2, "b": 1, "c": 1}
    assert rv.largest_remainder({"b": 1.5, "a": 1.5, "c": 1.0}, 4) == {"b": 2, "a": 1, "c": 1}
    assert rv.largest_remainder({"a": 0.2, "b": 0.7, "c": 2.1}, 3) == {"a": 0, "b": 1, "c": 2}
    # 합이 가중치 합과 안 맞으면(남는 수가 0 미만이거나 가중치 수 초과) 조용히 틀리지 않고 멈춘다
    for total in (2, 7):
        with pytest.raises(AssertionError, match="합"):
            rv.largest_remainder({"a": 1.5, "b": 1.5, "c": 1.0}, total)
    want = rv.holdout_extra_counts()
    assert want == {"homonym": 18, "nochart_list": 18, "ambiguous": 14, "ask_back": 27}
    assert set(want) == set(rv.EXTRA["dev2"])


def _fake_world(monkeypatch, n=600):
    """환자 n명(둘씩 같은 이름인 묶음 앞 120명) — sources·nochart_lists는 모든 환자를 후보로"""
    charts = [f"C-{i:05d}" for i in range(n)]
    names = {c: (f"동{i // 2}" if i < 120 else f"홀{i}") for i, c in enumerate(charts)}

    class Conn:
        def execute(self, sql):
            return [(names[c], c) for c in charts]

    pools = {
        t: [("first", charts[::3]), ("visited", charts)]
        for t in ("booking", "reference", "lookup", "refuse")
    }
    monkeypatch.setattr(rv, "sources", lambda *a, **k: pools)
    monkeypatch.setattr(rv, "nochart_lists", lambda *a, **k: charts[1::2])
    return Conn(), charts, names


def test_build_holdout_dev3_first_from_never_seen(monkeypatch):
    """dev3 유형별 몫 = type_counts(HOLDOUT) × 시나리오당 환자 수 × MARGIN, 모양별 추가분 = dev2 × 1.5(최대 나머지)
    — 모두 never_seen 안, dev·test·dev2·test2·train 정답·기존 떼어 둔 환자·EXT_BANNED 밖. probe = 그 나머지"""
    import math

    from generator.verify.assistant_scenarios import EXT_BANNED

    conn, charts, names = _fake_world(monkeypatch)
    banned = next(iter(EXT_BANNED))
    charts.append(banned)
    names[banned] = EXT_BANNED[banned]
    scenarios = [
        _sc("dev", "booking", "C-00130"),
        _sc("dev", "lookup", "C-00131"),
        _sc("dev", "refuse", "C-00132"),
        _sc("dev", "reference", "C-00133"),
        _sc("dev", "delegate", None),
        _sc("test", "lookup", "C-00134"),
        _sc("dev2", "lookup", "C-00135"),
        _sc("test2", "lookup", "C-00136"),
        _sc("train", "lookup", "C-00137"),
    ]
    gold = {f"C-{i:05d}" for i in range(130, 138)}
    reserved = {"C-00138", "C-00139", "C-00000"}  # C-00000은 동명이인 묶음 '동0'의 하나
    seen = {f"C-{i:05d}" for i in range(500, 600)}
    never_seen = set(charts) - seen
    got = rv.build_holdout(conn, None, scenarios, never_seen, 7, reserved=reserved)
    assert set(got) == {"dev3", "probe"} and set(got["dev3"]) == {"patients", "extra"}

    share = rv.patient_share(scenarios)
    want = {
        t: math.ceil(k * share[t] * rv.MARGIN)
        for t, k in rv.type_counts(rv.HOLDOUT["dev3"]).items()
        if share[t]
    }
    assert {t: len(ps) for t, ps in got["dev3"]["patients"].items()} == want
    extra = got["dev3"]["extra"]
    counts = rv.holdout_extra_counts()
    assert len({p["source"] for p in extra["homonym"]}) == counts["homonym"]
    for shape in ("nochart_list", "ambiguous", "ask_back"):
        assert len(extra[shape]) == counts[shape]
    for p in extra["homonym"]:  # 이름째 — 그 이름의 환자 전부
        assert {c for c in charts if names[c] == p["source"][5:]} <= {
            q["chart_no"] for q in extra["homonym"]
        }
    assert "name:동0" not in {p["source"] for p in extra["homonym"]}  # 떼어 둔 환자가 든 이름

    dev3 = [p["chart_no"] for sec in got["dev3"].values() for ps in sec.values() for p in ps]
    assert len(dev3) == len(set(dev3))
    out = gold | reserved | set(EXT_BANNED)
    assert set(dev3) <= never_seen and not set(dev3) & out
    assert got["probe"] == sorted(never_seen - out - set(dev3))
    assert got == rv.build_holdout(conn, None, scenarios, never_seen, 7, reserved=reserved)


def test_build_extra_by_split_keeps_all_splits_result(monkeypatch):
    """build_extra를 분할 하나로 돌려도 기존(EXTRA 전부) 결과의 그 분할과 같다"""
    conn, _, _ = _fake_world(monkeypatch)
    scenarios = [_sc("dev", "lookup", "C-00130"), _sc("test", "lookup", "C-00131")]
    every = rv.build_extra(conn, None, scenarios, {"C-00001"}, 7)
    one = rv.build_extra(conn, None, scenarios, {"C-00001"}, 7, split="dev2")
    assert set(every) == set(rv.EXTRA) and one == {"dev2": every["dev2"]}


def test_never_seen_patients_reads_chart_numbers_in_rows(tmp_path):
    """5차 줄 글 어디든(정답·카드·직원 말·도구 결과) chart_no가 나오면 본 환자"""
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_text(
        json.dumps({"messages": [{"content": "C-00001 홍길동"}]}) + "\n", encoding="utf-8"
    )
    b.write_text(json.dumps({"gold": {"chart_no": "C-00003"}}) + "\n", encoding="utf-8")
    charts = {"C-00001", "C-00002", "C-00003", "C-00004"}
    assert rv.never_seen_patients([a, b], charts) == {"C-00002", "C-00004"}


def _sha(p):
    import hashlib

    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_holdout_command_keeps_existing_keys_and_source_db(tmp_path, monkeypatch):
    """holdout 명령은 기존 patients·extra를 그대로 두고 holdout만 더한다, 이미 있으면 멈춘다,
    source.sqlite는 바뀌지 않는다(4B RL 설계 §9.1)"""
    import sqlite3

    src, app = tmp_path / "source.sqlite", tmp_path / "app.sqlite"
    with sqlite3.connect(src) as c:
        c.execute("CREATE TABLE emr_patients (chart_no TEXT, name TEXT)")
        c.executemany(
            "INSERT INTO emr_patients VALUES (?, ?)", [("C-00001", "가"), ("C-00002", "나")]
        )
    sqlite3.connect(app).close()
    sc_file = tmp_path / "assistant_scenarios.json"
    sc_file.write_text(json.dumps([_sc("dev", "lookup", "C-00001")]), encoding="utf-8")
    paths = {"assistant_scenarios": sc_file, "source": src, "app": app}
    monkeypatch.setattr(rv, "output_paths", lambda: paths)
    rows = tmp_path / "rows.jsonl"
    rows.write_text('{"x": "C-00001"}\n', encoding="utf-8")
    monkeypatch.setattr(rv, "FIVE_ROWS", [rows])
    monkeypatch.setattr(rv, "load_clinic", lambda: None)
    calls = []

    def fake_build(conn, clinic, scenarios, never_seen, seed, reserved=frozenset()):
        calls.append((never_seen, reserved))
        return {"dev3": {"patients": {}, "extra": {}}, "probe": sorted(never_seen - reserved)}

    monkeypatch.setattr(rv, "build_holdout", fake_build)
    out = rv.path()
    assert rv.main(["holdout"]) == 1  # 파일 없음
    old = {k: v for k, v in _holdout_data().items() if k != "holdout"}
    out.write_text(json.dumps(old, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    before = _sha(src)
    assert rv.main(["holdout"]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert {k: data[k] for k in old} == old
    assert data["holdout"]["probe"] == ["C-00002"]
    assert calls == [({"C-00002"}, {"C-07001", "C-07002"})]
    assert _sha(src) == before
    text = out.read_text(encoding="utf-8")
    assert rv.main(["holdout"]) == 1  # 이미 있으면 다시 뽑지 않는다
    assert out.read_text(encoding="utf-8") == text

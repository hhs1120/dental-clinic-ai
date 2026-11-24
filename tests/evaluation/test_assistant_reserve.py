"""평가셋 확장 환자 떼어 두기(evaluation/assistant_reserve.py, 튜닝 설계 §5.1 "분할 격리") — 수·뽑기·겹침 검사"""

import json
import random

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

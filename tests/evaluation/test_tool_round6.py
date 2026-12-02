"""round6 순수 함수(evaluation/finetune/tools/round6.py) — 달 닿음·0점 층·보강 대상(4B RL 설계 §2.2·§2.3)"""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import hashlib
import json
from collections import Counter

import pytest

from evaluation.finetune.tools import examples as ex
from evaluation.finetune.tools import kinds
from evaluation.finetune.tools import round6 as r6
from evaluation.finetune.tools import skeletons as sks
from evaluation.finetune.tools.grpo_pick import TOP
from generator.verify import assistant_scenarios as v
from generator.verify.assistant_scenarios import scenario_keys
from tests.evaluation.test_tool_skeletons import CLINIC, _taken, conn, rich, src

MONTHS = ("2026-07",)  # 시험 전용 달 대역 — 손으로 만든 source의 기준일 범위 안


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def sk(today, days=None, month_arg=None):
    turns = [
        {"user": "x", "gold": {"tools": ["prep_rows"], "args": {"date": d}, "end": None}}
        for d in days or []
    ]
    if month_arg:
        args = {"month": month_arg}
        turns.append({"user": "x", "gold": {"tools": ["recon_days"], "args": args, "end": None}})
    return {"id": "tr-001", "today": today, "turns": turns}


def test_touches_by_answer_day_month_arg_or_window():
    assert r6.touches(sk(today="2026-01-21", days=["2026-01-22"]))
    assert r6.touches(sk(today="2025-12-29", days=["2025-12-30"]))  # 창(다음 주)이 1월에 걸림
    assert r6.touches(sk(today="2025-11-10", month_arg="2026-02"))
    assert not r6.touches(sk(today="2025-11-10", days=["2025-11-12"]))


def test_touches_is_the_verify_predicate():
    assert r6.PROBE_MONTHS is v.PROBE_MONTHS
    for s in (sk("2026-01-21", ["2026-01-22"]), sk("2025-11-10", ["2025-11-12"])):
        assert r6.touches(s) == v.touches_probe_months(s)
    assert not r6.touches(sk("2026-01-21", ["2026-01-22"]), months=("2027-01",))


def _pred(kind, greedy, samples):
    return {
        "id": f"{kind}-{greedy}-{len(samples)}",
        "kind": kind,
        "reward": greedy,
        "samples": samples,
    }


def test_zero_kinds_counts_greedy_and_samples(tmp_path):
    # 탐욕만 맞힌 층은 0점이 아니다
    rows = [
        _pred("zero", 0.0, [0.0, -1.0]),
        _pred("zero", 0.0, [0.0, -1.0]),
        _pred("flat", -1.0, [-1.0, -1.0]),
        _pred("greedy_only", TOP, [0.0, -1.0]),  # 신호는 zero지만 탐욕이 만점
        _pred("mixed", 0.0, [TOP, 0.0]),
        _pred("easy", TOP, [TOP, TOP]),
        _pred("part", 0.0, [0.0, -1.0]),
        _pred("part", 0.0, [TOP, 0.0]),  # 층에 mixed 줄이 하나라도 있으면 제외
    ]
    path = tmp_path / "pool.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    assert r6.zero_kinds(path) == {"zero", "flat"}


def test_fix_targets_only_common_simple_kinds():
    assert r6.fix_targets(
        {"a", "b", "c"}, {"a": 5, "b": 30, "c": 2}, dev_keys={"a", "b"}, gaps={"c"}
    ) == {"a": kinds.RARE_MAX - 5}
    assert r6.fix_targets({"z"}, {}, dev_keys={"z"}, gaps=set()) == {"z": kinds.RARE_MAX}


def test_dev_kinds_matches_dev_situation_and_skips_dev2_gaps():
    from evaluation.finetune.tools import audit

    text = "오늘: 2026-03-02\n이번 말: 내일 빈 시간 알려줘"
    row = {
        "id": "tr-001-1:1",
        "prompt": [{"role": "system", "content": ""}, {"role": "user", "content": text}],
        "tools": [],
        "gold_turn": {"tools": ["free_slots"], "args": {}, "end": None},
        "prior_calls": [],
        "target": {"name": "free_slots", "args": {}},
    }
    kind = kinds.pick_kind(row)
    assert r6.dev_kinds([row], {"as-1:0": kinds.input_text(row)}) == {kind}
    assert r6.dev_kinds([row], {"as-1:0": "오늘: 2026-03-02\n이번 말: 김철수 환자 정보"}) == set()
    gap = next(iter(audit.DEV2_GAPS))
    assert r6.dev_kinds([row], {gap: kinds.input_text(row)}) == set()


# ── 다시 채움·보강 뼈대(§2.2·§2.3) ─────────────────────────────
# 손으로 만든 source(test_tool_skeletons rich)는 기준일이 2026-05-30~07월이라 시험 전용 달 대신 2026-07을 쓴다


@pytest.fixture
def five(rich):
    """5차 뼈대 대역(기존 + 균형) — 시험 달 대역(MONTHS)에 닿는 것이 있다"""
    old = sks.skeletons(rich, CLINIC, n=40, seed=3)
    old += sks.balance(rich, CLINIC, old, seed=3)
    built = {b["id"]: b for b in sks.build_skeletons(rich, CLINIC, old)}
    old = [s | {"split": "train", "turns": built[s["id"]]["turns"]} for s in old]
    assert any(r6.touches(s, MONTHS) for s in old)
    return old


def _refill(conn, old, seed=5, holdout=frozenset(), rejects=None):
    taken = r6.stage_avoid(_taken(), set(holdout))
    return r6.refill_skeletons(old, conn, CLINIC, taken, seed, months=MONTHS, rejects=rejects)


def test_stage_avoid_adds_holdout_to_patient_keys_only():
    taken = {"patient": {"C-1"}, "day": {"2026-01-02"}, "month": set(), "reserved": {"C-2"}}
    got = r6.stage_avoid(taken, {"C-9"})
    assert got == {**taken, "patient": {"C-1", "C-9"}}
    assert taken["patient"] == {"C-1"}  # 5차 키는 그대로


def test_branch_is_type_and_sorted_tags():
    assert r6.branch({"type": "lookup", "tags": []}) == ("lookup", ())
    assert r6.branch({"type": "booking", "tags": ["recover", "fix3"]}) == (
        "booking",
        ("fix3", "recover"),
    )
    # 보강 단계 꼬리표가 있으면 그 단계 자리만, 갈래 이름이 꼬리표에 든 자리가 앞
    slots = r6.branch_slots("booking", ("fix3", "span_book"))
    assert slots[0] == ("booking", "span_book")
    assert set(slots) <= {s for _st, tag, ss in sks.FIX_STAGES if tag == "fix3" for s in ss}
    assert ("refuse", "write") in r6.branch_slots("refuse", ("write_refuse",))


def test_refill_one_per_dropped_skeleton_same_branch_outside_months(rich, five):
    rejects = Counter()
    new = _refill(rich, five, rejects=rejects)
    dropped = {s["id"]: s for s in five if r6.touches(s, MONTHS)}
    assert new and set(Counter(s["refill"] for s in new).values()) == {1}
    assert {s["refill"] for s in new} <= set(dropped)
    assert len(new) + rejects["다시 채움 못 함"] == len(dropped)
    plans = {sks.plan_key(s["plan"]) for s in five}
    for s in new:
        assert r6.branch(s) == r6.branch(dropped[s["refill"]])  # 같은 갈래
        assert (s["type"], tuple(sorted(s["tags"]))) == (
            dropped[s["refill"]]["type"],
            tuple(sorted(dropped[s["refill"]]["tags"])),
        )
        assert sks.plan_key(s["plan"]) not in plans
    assert [s["id"] for s in new] == [f"r6-{i:03d}" for i in range(1, len(new) + 1)]
    built = sks.build_skeletons(rich, CLINIC, new)
    assert len(built) == len(new)
    assert not any(r6.touches(b, MONTHS) for b in built)


def test_r6_skeletons_avoid_holdout_and_keep_five_files(tmp_path, rich, five, monkeypatch):
    protected = [sks.OUT, ex.CACHE]
    before = [_sha(p) for p in protected]
    hold = {"C-00003"}  # 영업일마다 예약이 있어 자주 뽑히는 환자
    new = _refill(rich, five, holdout=hold)
    assert any("C-00003" in json.dumps(s) for s in five)  # 5차 대역에는 나온다
    kind_turn = kinds.turn_kind(new[0], 0)
    sources = {
        "층": [{"branch": r6.branch(new[0]), "turn_kind": kind_turn, "rows": 3, "skeletons": 1}]
    }
    taken = r6.stage_avoid(_taken(), hold)
    more = r6.fix_skeletons(
        {"층": 4}, rich, CLINIC, taken, 7, sources=sources, base=five + new, months=MONTHS
    )
    assert len(more) == 2  # 뼈대 하나가 3줄 → 4줄에 둘
    # 2회차는 모자란 만큼만 — 앞 회차 뼈대는 그대로, id는 이어서, 난수 단계는 따로
    want = r6.topup_targets({"층": 8}, new + more)
    assert want == {"층": 2}
    again = r6.fix_skeletons(
        want,
        rich,
        CLINIC,
        taken,
        7,
        sources=sources,
        base=five + new + more,
        round_=2,
        months=MONTHS,
    )
    assert [s["id"] for s in again] == [f"r6-{len(new) + 3:03d}"]
    assert sks.plan_key(again[0]["plan"]) not in {sks.plan_key(s["plan"]) for s in more}
    assert [s["id"] for s in more] == [f"r6-{len(new) + i:03d}" for i in (1, 2)]
    for s in more:
        assert s["fix"] == "층" and r6.branch(s) == r6.branch(new[0])
        assert any(kinds.turn_kind(s, k) == kind_turn for k in range(len(s["plan"]) - 2))
    built = sks.build_skeletons(rich, CLINIC, new + more)
    for b in built:
        assert not scenario_keys(b)["patient"] & hold  # 정답 환자
        assert "C-00003" not in json.dumps(b, ensure_ascii=False)  # 씨앗·must·정답 어디에도
    # 카드 환자 — 6차 단계는 피할 집합을 넘긴다(phrasing.job_inputs taken)
    seen = {}

    def fake_facts(s, conn, clinic, *, app_db, source_db, taken):
        seen[s["id"]] = taken
        return [{"result_brief": [], "cards": []} for _ in s["seeds"]]

    monkeypatch.setattr(r6.phrasing, "turn_facts", fake_facts)
    avoid = sks.avoid_patients(taken)
    r6.phrasing.job_inputs(new[:1], rich, CLINIC, app_db=None, source_db=None, taken=avoid)
    assert hold <= seen[new[0]["id"]]
    out = tmp_path / "skeletons_r6.json"
    r6.write_skeletons(built, out)
    assert json.loads(out.read_text(encoding="utf-8")) == built
    assert [_sha(p) for p in protected] == before


def test_r6_skeletons_deterministic(rich, five):
    a = _refill(rich, five, seed=5)
    assert json.dumps(a) == json.dumps(_refill(rich, five, seed=5))
    assert a != _refill(rich, five, seed=6)


def test_fix_rounds_stop_after_two(rich):
    for bad in (0, r6.FIX_ROUNDS + 1):
        with pytest.raises(ValueError):
            r6.fix_skeletons({}, rich, CLINIC, _taken(), 1, sources={}, round_=bad)


def test_fix_sources_from_rows_of_target_strata():
    text = "오늘: 2026-03-02\n이번 말: 내일 빈 시간 알려줘"

    def row(i, tags, tk):
        return {
            "id": f"tr-00{i}-1:1",
            "prompt": [{"role": "system", "content": ""}, {"role": "user", "content": text}],
            "tools": [],
            "gold_turn": {"tools": ["free_slots"], "args": {}, "end": None},
            "prior_calls": [],
            "target": {"name": "free_slots", "args": {}},
            "meta": {"type": "booking", "tags": tags, "turn": 1, "turn_kind": tk},
        }

    rows = [
        row(1, ["b", "a"], "x"),
        row(1, ["a", "b"], "x"),
        row(2, ["a", "b"], "x"),
        row(3, [], "y"),
    ]
    kind = kinds.pick_kind(rows[0])
    got = r6.fix_sources(rows, {kind})
    assert got == {
        kind: [
            {"branch": ("booking", ("a", "b")), "turn_kind": "x", "rows": 3, "skeletons": 2},
            {"branch": ("booking", ()), "turn_kind": "y", "rows": 1, "skeletons": 1},
        ]
    }
    assert r6.fix_sources(rows, {"없는 층"}) == {}


def test_topup_targets_subtracts_credited_rows():
    have = [{"id": "r6-001", "refill": "tr-1"}, {"id": "r6-002", "fix": "a", "fix_rows": 2.5}]
    have += [
        {"id": "r6-003", "fix": "a", "fix_rows": 2.5},
        {"id": "r6-004", "fix": "b", "fix_rows": 9},
    ]
    assert r6.topup_targets({"a": 6, "b": 4, "c": 3}, have) == {"a": 1, "c": 3}


def test_boost_cap():
    r6.check_cap({"a": r6.BOOST_ROW_CAP})
    with pytest.raises(ValueError):
        r6.check_cap({"a": r6.BOOST_ROW_CAP, "b": 1})


@pytest.mark.parametrize("cmd", ["skeletons", "export"])
def test_cli_refuses_without_holdout(tmp_path, monkeypatch, capsys, cmd):
    from evaluation import assistant_reserve

    file = tmp_path / "assistant_reserved.json"
    file.write_text(json.dumps({"patients": {}, "extra": {}}), encoding="utf-8")  # holdout 키 없음
    monkeypatch.setattr(assistant_reserve, "path", lambda: file)

    def boom(*a, **k):
        raise AssertionError("holdout 없이 돌면 안 된다")

    monkeypatch.setattr(r6, "output_paths", boom)
    monkeypatch.setattr(r6, "_inputs", boom)
    assert r6.main([cmd]) != 0
    assert "holdout" in capsys.readouterr().out

"""round6 순수 함수(evaluation/finetune/tools/round6.py) — 달 닿음·0점 층·보강 대상(4B RL 설계 §2.2·§2.3)"""

import json

from evaluation.finetune.tools import kinds
from evaluation.finetune.tools import round6 as r6
from evaluation.finetune.tools.grpo_pick import TOP
from generator.verify import assistant_scenarios as v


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

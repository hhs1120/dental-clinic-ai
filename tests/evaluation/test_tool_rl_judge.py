"""RL 판정(evaluation/finetune/tools/rl_judge.py) — 채점·짝 McNemar·단계 거부(4B RL 설계 §7·§8)"""

import json

import pytest

from evaluation.finetune.tools import rl_judge as rj

IDS = [f"r{i:02d}" for i in range(20)]
NEG_IDS = list("abcdefxyz")  # 짐작 초안 고정물에 쓰는 줄(늘 틀림)
GOOD = "<tool_call>\n<function=free_slots>\n</function>\n</tool_call>"


def _grades(ok=None, neg=()):
    """채점 결과 고정물 — ok 목록(없으면 전부)의 줄만 맞힘, neg 목록의 줄은 짐작 초안"""
    ok = set(IDS if ok is None else ok)
    return {i: {"ok": int(i in ok), "neg": int(i in neg), "m": None} for i in IDS + NEG_IDS}


def start(ok=None, neg=()):
    return _grades(ok, neg)


def step(ok=None, neg=()):
    return _grades(ok, neg)


same = _grades()


def _row(i, target="free_slots"):
    return {
        "id": i,
        "prompt": [{"role": "system", "content": ""}, {"role": "user", "content": "입력"}],
        "tools": [],
        "gold_turn": {"tools": [target], "args": {}, "end": None},
        "prior_calls": [],
        "target": {"name": target, "args": {}},
    }


def test_mcnemar_one_sided_exact():
    assert abs(rj.mcnemar_one_sided(8, 1) - 0.0195) < 1e-3
    assert rj.mcnemar_one_sided(5, 0) == pytest.approx(0.03125)
    assert rj.mcnemar_one_sided(0, 0) == 1.0
    assert rj.mcnemar_one_sided(0, 5) == 1.0


def test_veto_neg_needs_both_count_and_p():
    assert not rj.veto(start(neg=[]), step(neg=["a", "b"]), None)["na"]  # 2줄
    assert rj.veto(start(neg=[]), step(neg=list("abcde")), None)["na"]  # 5 대 0, p 0.031
    # 순증가 3줄이어도 양방향으로 흔들리면 p가 크다 — 6 대 3
    v = rj.veto(start(neg=list("xyz")), step(neg=list("abcdef")), None)
    assert not v["na"]


def test_veto_correct_drop_needs_p():
    assert rj.veto(start(), step(ok=IDS[5:]), None)["ga"]  # 5줄 잃고 얻은 줄 없음, p 0.031
    assert not rj.veto(start(), step(ok=IDS[4:]), None)["ga"]  # 4 대 0, p 0.0625
    assert not rj.veto(start(ok=IDS[5:]), step(), None)["ga"]  # 늘어난 쪽은 거부가 아니다
    assert rj.veto(start(), step(ok=IDS[5:]), None)["r1_reject"]


def test_kl_only_for_rollback():
    v = rj.veto(same, same, kl=[0.2] * 60)
    assert v["da"] and not v["r1_reject"]
    assert not v["ga"] and not v["na"]
    # 마지막 KL_TAIL 단계만 — 앞쪽이 커도 끝이 작으면 걸리지 않는다
    assert not rj.veto(same, same, kl=[9.0] * 10 + [0.01] * rj.KL_TAIL)["da"]
    assert rj.veto(same, same, kl=[0.1] * 5)["da"]  # 모자라면 있는 만큼
    assert not rj.veto(same, same, None)["da"]


def test_grade_scores_greedy_and_samples(tmp_path):
    rows = {"a": _row("a"), "b": _row("b")}
    draft = (
        "<tool_call>\n<function=draft_appointment>\n<parameter=chart_no>\nC-999\n</parameter>\n"
        "</function>\n</tool_call>"
    )
    path = tmp_path / "texts.jsonl"
    lines = [
        {"id": "a", "text": GOOD, "samples": [GOOD, "모르겠습니다", GOOD]},
        {"id": "b", "text": draft},
    ]
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
    g = rj.grade(rows, path)
    assert g["a"] == {"ok": 1, "neg": 0, "m": 2}
    assert g["b"] == {"ok": 0, "neg": 1, "m": None}


def test_grade_fails_on_id_mismatch(tmp_path):
    path = tmp_path / "texts.jsonl"
    path.write_text(json.dumps({"id": "a", "text": GOOD}) + "\n")
    with pytest.raises(ValueError):
        rj.grade({"a": _row("a"), "b": _row("b")}, path)
    with pytest.raises(ValueError):
        rj.grade({}, path)
    path.write_text(
        json.dumps({"id": "a", "text": GOOD}) + "\n" + json.dumps({"id": "a", "text": GOOD})
    )
    with pytest.raises(ValueError):
        rj.grade({"a": _row("a")}, path)


def test_grade_rejects_reward_samples(tmp_path):
    path = tmp_path / "texts.jsonl"
    path.write_text(json.dumps({"id": "a", "text": GOOD, "samples": [1.5, -1.0]}) + "\n")
    with pytest.raises(ValueError):
        rj.grade({"a": _row("a")}, path)


def test_veto_needs_same_ids():
    short = {i: g for i, g in same.items() if i != IDS[0]}
    with pytest.raises(ValueError):
        rj.veto(same, short, None)

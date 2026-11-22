"""GRPO 프롬프트 고르기(evaluation/finetune/tools/grpo_pick.py) — 표본·신호 없는 줄·틀린 줄 위주 고르기"""

from evaluation.finetune.tools import grpo_pick as gp

DRAFT_GOLD = {
    "tools": ["draft_appointment"],
    "args": {"chart_no": "C-00003"},
    "end": {"draft": {}},
}


def _row(i, target="free_slots", gold=None, prompt="입력"):
    return {
        "id": f"tr-{i:03d}-1:1",
        "prompt": [{"role": "user", "content": prompt}],
        "tools": [],
        "gold_turn": gold or {"tools": [target], "args": {}, "end": None},
        "prior_calls": [],
        "target": {"name": target, "args": {}},
    }


def test_no_signal_when_name_lookup_but_patient_visible():
    seen = _row(1, "query_patient", DRAFT_GOLD, "카드 C-00003")
    hidden = _row(2, "query_patient", DRAFT_GOLD, "카드 없음")
    assert gp.no_signal(seen) and not gp.no_signal(hidden)
    assert [r["id"] for r in gp.sample([seen, hidden], 10, 1)] == [hidden["id"]]


def test_sample_is_seeded_and_capped():
    rows = [_row(i) for i in range(20)]
    a, b = gp.sample(rows, 5, 1), gp.sample(list(reversed(rows)), 5, 1)
    assert len(a) == 5 and [r["id"] for r in a] == [r["id"] for r in b]


def test_score_uses_train_reward():
    row = _row(1, "free_slots")
    good = "<tool_call>\n<function=free_slots>\n</function>\n</tool_call>"
    assert gp.score(row, good)["reward"] == gp.TOP
    assert gp.score(row, "모르겠습니다")["reward"] < 0


def test_pick_keeps_all_wrong_and_share_of_right():
    rows = [_row(i) for i in range(40)]
    preds = {r["id"]: {"reward": 0.0 if i < 6 else gp.TOP} for i, r in enumerate(rows)}
    got = gp.pick(rows, preds, 1, share=0.25)
    wrong = [r for r in got if preds[r["id"]]["reward"] < gp.TOP]
    assert len(wrong) == 6 and len(got) == 8  # 6 / (1 − 0.25) = 8
    assert [r["id"] for r in got] == [r["id"] for r in rows if r in got]  # 원래 순서

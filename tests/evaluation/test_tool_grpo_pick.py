"""학습 전 확인·GRPO 프롬프트 고르기(evaluation/finetune/tools/grpo_pick.py) — 종류별 표본·신호·고르기"""

import json
import re

from evaluation.finetune.tools import grpo_pick as gp
from shared import llm


def _row(i, target="free_slots", gold=None, prompt="입력"):
    return {
        "id": f"tr-{i:03d}-1:1",
        "prompt": [{"role": "system", "content": ""}, {"role": "user", "content": prompt}],
        "tools": [],
        "gold_turn": gold or {"tools": [target], "args": {}, "end": None},
        "prior_calls": [],
        "target": {"name": target, "args": {}},
    }


def test_sample_is_seeded_and_spread_over_kinds():
    rows = [_row(i) for i in range(20)] + [_row(30, "prep_rows"), _row(31, "recon_days")]
    a, b = gp.sample(rows, 6, 1), gp.sample(list(reversed(rows)), 6, 1)
    assert len(a) == 6 and [r["id"] for r in a] == [r["id"] for r in b]
    assert {"tr-030-1:1", "tr-031-1:1"} <= {r["id"] for r in a}  # 드문 종류가 먼저 다 들어간다


def test_predict_scores_with_train_reward():
    row = _row(1, "free_slots")
    good = "<tool_call>\n<function=free_slots>\n</function>\n</tool_call>"
    p = gp.predict(row, [good, good, "모르겠습니다"])
    assert p["reward"] == gp.TOP and p["samples"][0] == gp.TOP and p["samples"][1] < 0
    assert p["kind"] == "- → free_slots [첫 턴]"  # 표본 층 — 줄 종류 + 첫 턴·의도(kinds.pick_kind)


def test_signal():
    top = gp.TOP
    assert gp.signal({"reward": top, "samples": [top, top]}) == "easy"
    assert gp.signal({"reward": 0.0, "samples": [top, 0.0]}) == "mixed"
    assert gp.signal({"reward": 0.0, "samples": [0.0, -1.0]}) == "zero"
    assert gp.signal({"reward": 0.0, "samples": [0.0, 0.0]}) == "flat"
    assert gp.signal({"reward": top, "samples": []}) == "easy"  # check — 탐욕만


def test_pick_keeps_split_rows_and_share_of_easy():
    rows = [_row(i) for i in range(40)]
    top = gp.TOP
    preds = {}
    for i, r in enumerate(rows):
        samples = (
            [top, 0.0] if i < 4 else [0.0, -1.0] if i < 6 else [0.0, 0.0] if i < 9 else [top, top]
        )
        preds[r["id"]] = {"reward": samples[0], "samples": samples}
    got = gp.pick(rows, preds, 1, share=0.25)
    sig = [gp.signal(preds[r["id"]]) for r in got]
    assert sig.count("mixed") == 4 and sig.count("zero") == 2 and "flat" not in sig
    assert len(got) == 8  # 6 / (1 − 0.25)
    assert [r["id"] for r in got] == [r["id"] for r in rows if r in got]  # 원래 순서


def test_table_marks_kinds_grpo_cannot_fix():
    top = gp.TOP
    preds = [
        {"kind": "a", "reward": 0.0, "samples": [0.0, 0.0]},
        {"kind": "a", "reward": 0.0, "samples": [0.0, -1.0]},
        {"kind": "b", "reward": top, "samples": [top, top]},
    ]
    lines = gp.table(preds)
    assert any(x.endswith("a  ← SFT로") for x in lines) and not any("b  ←" in x for x in lines)


GOOD = "<tool_call>\n<function=free_slots>\n</function>\n</tool_call>"


def test_run_resumes_only_rows_with_same_content(tmp_path):
    """이어 돌기는 id와 줄 해시가 같은 예측만 — 데이터를 다시 만들어 같은 id의 내용이 바뀌면 다시 낸다. 표본 수가
    모자라거나 해시가 없는 옛 줄도 다시"""
    rows = [_row(1), _row(2), _row(3)]
    path, calls = tmp_path / "pick_x.jsonl", []

    def gen(row):
        calls.append(row["id"])
        return [GOOD, GOOD]

    preds = gp.run(rows, path, gen, 1)
    assert calls == [r["id"] for r in rows] and all(p["row_hash"] for p in preds.values())
    assert gp.run(rows, path, gen, 1) and calls == [r["id"] for r in rows]  # 다 있음 — 다시 안 냄
    changed = [rows[0], _row(2, prompt="바뀐 입력"), rows[2]]
    gp.run(changed, path, gen, 1)
    assert calls[3:] == ["tr-002-1:1"]
    gp.run(changed, path, gen, 2)  # 표본 수가 늘면 전부 다시
    assert calls[4:] == [r["id"] for r in rows]
    # 해시 없는 옛 줄
    old = tmp_path / "pick_old.jsonl"
    old.write_text(json.dumps({"id": rows[0]["id"], "samples": [0.0]}) + "\n", encoding="utf-8")
    calls.clear()
    gp.run(rows[:1], old, gen, 1)
    assert calls == [rows[0]["id"]]


def test_row_seed_is_stable_per_row():
    assert gp.row_seed(1, "a") == gp.row_seed(1, "a")
    assert gp.row_seed(1, "a") != gp.row_seed(1, "b") != gp.row_seed(2, "b")


def _nb_value(name, notebook="colab_grpo.ipynb"):
    nb = json.loads((gp.HERE / notebook).read_text(encoding="utf-8"))
    src = "".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")
    return float(re.search(rf"^{name} = ([\d.]+)", src, re.M).group(1))


def test_constants_match_grpo_notebook():
    """GRPO 그룹 크기·온도·출력 상한이 노트북과 같아야 고른 줄이 GRPO가 볼 신호와 같다"""
    assert _nb_value("NUM_GEN") == gp.K
    assert _nb_value("TEMPERATURE") == gp.GRPO_TEMP
    assert _nb_value("MAX_NEW_TOKENS") == llm.LOCAL_MAX_TOKENS
    assert (
        _nb_value("MAX_NEW_TOKENS", "colab_sft.ipynb") == llm.LOCAL_MAX_TOKENS
    )  # valid 예측 — convert와 같게

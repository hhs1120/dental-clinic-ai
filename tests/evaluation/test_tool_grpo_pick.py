"""학습 전 확인·GRPO 프롬프트 고르기(evaluation/finetune/tools/grpo_pick.py) — 종류별 표본·신호·고르기"""

import hashlib
import json
import re
from collections import Counter

import pytest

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


def test_pick_keeps_mixed_rows_and_share_of_easy_without_zero():
    """만점이 있는 갈린 줄(mixed) 전부 + 쉬운 줄 몫 — 만점이 한 번도 없는 줄(zero)·보상이 같은 줄(flat)은 뺀다"""
    rows = [_row(i) for i in range(40)]
    top = gp.TOP
    preds = {}
    for i, r in enumerate(rows):
        samples = (
            [top, 0.0] if i < 6 else [0.0, -1.0] if i < 8 else [0.0, 0.0] if i < 11 else [top, top]
        )
        preds[r["id"]] = {"reward": samples[0], "samples": samples}
    got = gp.pick(rows, preds, 1, share=0.25)
    sig = [gp.signal(preds[r["id"]]) for r in got]
    assert sig.count("mixed") == 6 and sig.count("easy") == 2 and len(got) == 8  # 6 / (1 − 0.25)
    assert gp.pick(rows, preds, 1, share=0.25) == got  # 같은 시드면 같은 줄·차례


def test_pick_caps_rows_spread_over_kinds():
    """합 cap 이하 — 갈린 줄이 많으면 종류마다 돌아가며 고른다"""
    top = gp.TOP
    rows = [_row(i) for i in range(30)] + [_row(100 + i, "prep_rows") for i in range(30)]
    preds = {r["id"]: {"reward": 0.0, "samples": [top, 0.0]} for r in rows}
    got = gp.pick(rows, preds, 1, share=0.25, cap=8)
    assert len(got) == 6  # 쉬운 줄이 없어 갈린 줄 cap × 0.75만
    kinds = [r["target"]["name"] for r in got]
    assert kinds.count("prep_rows") == kinds.count("free_slots") == 3


def _runs(xs):
    best = cur = 1
    for a, b in zip(xs, xs[1:], strict=False):
        cur = cur + 1 if a == b else 1
        best = max(best, cur)
    return best


def test_pick_order_head_has_every_kind_and_tools_do_not_bunch(monkeypatch):
    """앞 HEAD줄에 모든 종류가 들고, 덩어리 안을 섞어 같은 목표 도구가 길게 이어지지 않는다 — 종류 이름은 목표
    도구로 정렬돼 종류 돌기 차례만으로는 같은 깊이에서 도구별로 뭉친다"""
    monkeypatch.setattr(gp, "HEAD", 40)
    monkeypatch.setattr(
        gp.kinds,
        "pick_kind",
        lambda r, procs=(): f"{r['target']['name']} #{r['prompt'][1]['content']}",
    )
    top = gp.TOP
    tools = ("free_slots", "prep_rows", "query_patient", "find_calls")
    rows = [
        _row(t * 100 + k * 10 + i, tool, prompt=f"입력 {k}")
        for t, tool in enumerate(tools)
        for k in range(5)
        for i in range(6)
    ]
    preds = {r["id"]: {"reward": 0.0, "samples": [top, 0.0]} for r in rows}
    got = gp.pick(rows, preds, 1, share=0.25, cap=200)
    kinds = {gp.kinds.pick_kind(r) for r in rows}
    assert {gp.kinds.pick_kind(r) for r in got[:40]} == kinds
    plain = gp.sample(rows, len(rows), "1:order")
    assert _runs([r["target"]["name"] for r in plain]) == 5  # 섞기 전 — 도구별로 뭉친다
    assert _runs([r["target"]["name"] for r in got]) <= 4
    assert gp.pick(rows, preds, 1, share=0.25, cap=200) == got


def test_run_orders_rows_by_prompt_head():
    """앞부분(시스템 + 도구 설명)이 같은 줄을 이어서 낸다 — 앞부분 상태를 다시 쓰게"""
    a = [_row(i) for i in range(4)]
    for i, r in enumerate(a):
        r["tools"] = [{"day": i % 2}]
    seen = []

    def gen(row):
        seen.append(gp.prefix_key(row))
        return [GOOD]

    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        gp.run(a, Path(d) / "p.jsonl", gen, 0)
    assert seen == sorted(seen) and len(set(seen)) == 2


def test_source_of():
    assert gp.source_of("gr-001-1:1", set()) == "C"
    assert gp.source_of("tr-001-3:1", {"tr-001-3:1"}) == "A"
    assert gp.source_of("tr-001-1:1", {"tr-001-3:1"}) == "학습 줄"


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


def _nb_src(notebook):
    """노트북 코드 셀 글을 이어 붙인 것(_nb_value와 같은 읽기)"""
    nb = json.loads((gp.HERE / notebook).read_text(encoding="utf-8"))
    return "".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")


def test_sft_notebook_round6_and_ctl_mode():
    """SFT 노트북이 4B 6차 데이터(data/r6)를 읽고, 대조군 모드는 고른 파일 차례 그대로 섞지 않고 학습률 후보 둘로 돈다
    (4B RL 설계 §2.5·§5.1·§10.3) — 4비트는 쓰지 않는다(§1.4)"""
    src = _nb_src("colab_sft.ipynb")
    assert 'MODEL_SIZE = "4B"' in src and _nb_value("DATA_ROUND", "colab_sft.ipynb") == 6
    assert '"data/r6/' in src and "ctl_train_4b-sft6.jsonl" in src
    assert "SequentialSampler" in src or "shuffle=False" in src  # ctl은 섞지 않는다
    assert "CTL_LRS = (1e-4, 3e-5)" in src
    assert "LOAD_4BIT = False" in src


def _sft_settings(monkeypatch, **subs):
    """colab_sft 설정 셀을 가짜 torch(bf16 GPU)로 실행한 이름공간 — subs는 셀 글의 바꿔 끼울 줄"""
    import sys
    import types

    nb = json.loads((gp.HERE / "colab_sft.ipynb").read_text(encoding="utf-8"))
    src = "".join(next(c for c in nb["cells"] if c.get("id") == "colab-sft-02")["source"])
    for old, new in subs.items():
        assert src.count(old) == 1, old
        src = src.replace(old, new)
    cuda = types.SimpleNamespace(
        get_device_capability=lambda: (8, 9), get_device_name=lambda: "L4"
    )
    fake = types.SimpleNamespace(cuda=cuda, bfloat16="bf16", float16="fp16")
    monkeypatch.setitem(sys.modules, "torch", fake)
    ns = {}
    exec(src, ns)
    return ns


def test_sft_notebook_ctl_settings(monkeypatch):
    """대조군 설정 — 실행 이름 4b-ctl6-<학습률 꼬리>-s<시드>, 줄 단위 누적 8(4B RL 설계 §5.1·§10.3)"""
    ctl = {'MODE = "sft"': 'MODE = "ctl"'}
    ns = _sft_settings(monkeypatch, **ctl)
    assert ns["RUN"] == "4b-ctl6-1e4-s1" and ns["LR"] == 1e-4 and ns["SEED"] == 1
    assert ns["GRAD_ACC"] == 8 and ns["MERGE_TURNS"] is False
    ns = _sft_settings(monkeypatch, **ctl, **{"else CTL_LRS[0]": "else CTL_LRS[1]"})
    assert ns["RUN"] == "4b-ctl6-3e5-s1"
    assert _sft_settings(monkeypatch)["RUN"] == "4b-sft6"


def test_constants_match_grpo_notebook():
    """GRPO 그룹 크기·온도·출력 상한이 노트북과 같아야 고른 줄이 GRPO가 볼 신호와 같다"""
    assert _nb_value("NUM_GEN") == gp.K
    assert _nb_value("TEMPERATURE") == gp.GRPO_TEMP
    assert _nb_value("MAX_NEW_TOKENS") == llm.LOCAL_MAX_TOKENS
    assert (
        _nb_value("MAX_NEW_TOKENS", "colab_sft.ipynb") == llm.LOCAL_MAX_TOKENS
    )  # valid 예측 — convert와 같게


def test_grpo_notebook_reads_pool_files_and_keeps_kl_reference():
    """노트북이 pool6 build가 쓰는 6차 묶음·검증 줄 파일 이름으로 읽고(출처 확인·단계 거부), 약한 KL·고른 차례 그대로
    고른 줄 수만큼 돈다(4B RL 설계 §4.3·§10.3)"""
    from evaluation.finetune.tools import pool6

    src = _nb_src("colab_grpo.ipynb")
    assert pool6.R6.name == "r6"
    assert f'"data/r6/{pool6.POOL6.name}"' in src and f'"data/r6/{pool6.HOLD6.name}"' in src
    assert 0.02 <= _nb_value("BETA") <= 0.04
    assert "MAX_STEPS = PASSES * len(rows)" in src  # 단계 수 = 고른 줄 수(데이터 셀이 정한다)
    assert "shuffle_dataset=False" in src and 'selected_adapters=["default"]' in src


def test_grpo_notebook_round6():
    """4B 6차 — 한 바퀴·그룹 8·β 0.04, 6차 파일, 2B 고르기 규칙(FORGET_MAX)은 지우고 판정은 로컬 rl_judge(4B RL 설계 §10.3)"""
    from evaluation.finetune.tools import rl_judge

    assert (
        _nb_value("PASSES") == 1
        and _nb_value("NUM_GEN") == gp.K == 8
        and _nb_value("BETA") == 0.04
    )
    assert _nb_value("NUM_GEN") == rl_judge.SAMPLE_N  # ㉳ 표본 수
    src = _nb_src("colab_grpo.ipynb")
    assert (
        '"data/r6/pool.jsonl"' in src
        and '"data/r6/hold.jsonl"' in src
        and "grpo_train_hard_4b-sft6" in src
    )
    assert "FORGET_MAX" not in src  # 2B 고르기 규칙 지움 — 판정은 로컬 rl_judge
    assert "selected_adapters" in src and "shuffle_dataset=False" in src
    assert "LOAD_4BIT = False" in src and "logging_steps=1" in src  # kl.json = 단계마다 값 하나
    assert (
        "torch.equal(p.detach().cpu(), t.to(p.dtype))" in src
    )  # 어댑터 값은 매개변수 dtype으로 비교


def _grpo_settings(monkeypatch, cap=(8, 9), **subs):
    """colab_grpo 설정 셀을 가짜 torch(cap 세대 GPU, 24GiB)로 실행한 이름공간 — subs는 셀 글의 바꿔 끼울 줄"""
    import sys
    import types

    nb = json.loads((gp.HERE / "colab_grpo.ipynb").read_text(encoding="utf-8"))
    src = "".join(next(c for c in nb["cells"] if c.get("id") == "colab-grpo-02")["source"])
    for old, new in subs.items():
        assert src.count(old) == 1, old
        src = src.replace(old, new)
    cuda = types.SimpleNamespace(
        get_device_capability=lambda: cap,
        get_device_name=lambda: "L4",
        get_device_properties=lambda i: types.SimpleNamespace(total_memory=24 * 2**30),
    )
    fake = types.SimpleNamespace(cuda=cuda, bfloat16="bf16", float16="fp16")
    monkeypatch.setitem(sys.modules, "torch", fake)
    ns = {}
    exec(src, ns)
    return ns


def test_grpo_notebook_settings(monkeypatch):
    """실행 이름 4b-grpo6-s<시드>·S 어댑터·고른 파일 이름(grpo_pick이 쓰는 이름), bf16이 없으면 멈춘다(4B RL 설계 §1.2·§1.4)"""
    import pytest

    from evaluation.finetune.tools import pool6

    ns = _grpo_settings(monkeypatch)
    assert ns["RUN"] == "4b-grpo6-s1" and ns["SEED"] == 1 and ns["PASSES"] == 1
    assert ns["LOAD_4BIT"] is False and ns["MAX_STEPS"] is None
    assert ns["HARD"].name == gp.hard_path("4b-sft6", pool6.R6).name
    assert ns["SFT_ADAPTER"].parts[-3:] == ("out", "4b-sft6", "adapter")
    assert _grpo_settings(monkeypatch, **{"SEED = 1": "SEED = 2"})["RUN"] == "4b-grpo6-s2"
    with pytest.raises(AssertionError, match="bf16"):
        _grpo_settings(monkeypatch, cap=(7, 5))


def test_grpo_notebook_source_of_matches_local():
    """노트북 출처 표의 source_of가 로컬 grpo_pick.source_of와 같다 — C′를 따로 센다(4B RL 설계 §4.1)"""
    import ast

    nb = json.loads((gp.HERE / "colab_grpo.ipynb").read_text(encoding="utf-8"))
    src = "".join(next(c for c in nb["cells"] if c.get("id") == "colab-grpo-04")["source"])
    fn = next(
        n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "source_of"
    )
    ns = {}
    exec(ast.get_source_segment(src, fn), ns)
    pool = {"gq-001-1:1", "a-4"}
    for i in ("gq-001-1:1", "gr-002-1:1", "tr-003-1:1", "a-4"):
        assert ns["source_of"](i, pool) == gp.source_of(i, pool)
    assert ns["source_of"]("gq-001-1:1", pool) == "C′"


def _nb_funcs(cell_id, names, ns):
    """노트북 셀(cell_id)의 함수 정의 중 names만 ns에서 실행한다"""
    import ast

    nb = json.loads((gp.HERE / "colab_grpo.ipynb").read_text(encoding="utf-8"))
    src = "".join(next(c for c in nb["cells"] if c.get("id") == cell_id)["source"])
    found = [n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in found} == set(names)
    for n in found:
        exec(ast.get_source_segment(src, n), ns)
    return src


def test_grpo_notebook_text_files_feed_rl_judge(tmp_path):
    """노트북이 쓰는 글 파일(탐욕 글·㉳ 표본)·kl 목록이 로컬 rl_judge가 읽는 꼴과 같다 — grade·_shaky·veto(4B RL 설계 §7·§8)"""
    import types
    from pathlib import Path

    from evaluation.finetune.tools import rl_judge

    bad = "모르겠습니다"
    ns = {"json": json, "Path": Path, "NUM_GEN": gp.K}
    _nb_funcs("colab-grpo-04", ("read_jsonl", "_check_ids", "write_texts", "write_samples"), ns)
    ns["model"] = types.SimpleNamespace(eval=lambda: None)
    ns["greedy_text"] = lambda r: GOOD if int(r["id"][3:6]) % 2 else bad
    ns["sample_texts"] = lambda r, n, seed: (
        [GOOD] * (int(r["id"][3:6]) % (n + 1)) + [bad] * (n - int(r["id"][3:6]) % (n + 1))
    )
    rows = [_row(i) for i in range(10)]
    ns["write_texts"](rows[:4], tmp_path / "probe.jsonl")
    ns["write_texts"](rows, tmp_path / "probe.jsonl")  # 이어 돎
    ns["write_samples"](
        rows,
        tmp_path / "samples.jsonl",
        tmp_path / "probe.jsonl",
        [r["id"] for r in rows[:9]],
        lambda i: 0,
    )
    by_id = {r["id"]: r for r in rows}
    g = rl_judge.grade(by_id, tmp_path / "samples.jsonl")
    assert [g[r["id"]]["ok"] for r in rows] == [i % 2 for i in range(10)]
    assert [g[r["id"]]["m"] for r in rows] == [i % (gp.K + 1) for i in range(9)] + [None]
    assert rl_judge.grade(by_id, tmp_path / "probe.jsonl")[rows[0]["id"]]["m"] is None

    # ㉳ 2단계 — 노트북이 채점 파일에서 고르는 문항 = rl_judge._shaky
    nb = json.loads((gp.HERE / "colab_grpo.ipynb").read_text(encoding="utf-8"))
    src = "".join(next(c for c in nb["cells"] if c.get("id") == "colab-grpo-12-samples")["source"])
    line = next(x.strip() for x in src.splitlines() if x.strip().startswith("shaky = "))
    scored = [{"id": i, **x} for i, x in g.items()]
    ns2 = {"scored": scored, "NUM_GEN": gp.K}
    exec(line, ns2)
    o_m = {i: x["m"] for i, x in g.items()}
    assert sorted(ns2["shaky"]) == rl_judge._shaky(o_m, o_m) and ns2["shaky"]

    # 단계 셀 kl 목록 → veto의 kl(값 하나 = 단계 하나)
    _nb_funcs("colab-grpo-12-hold", ("kl_steps",), ns)
    state = {"log_history": [{"kl": 0.1 * s, "step": s} for s in (2, 1, 3)] + [{"step": 3}]}
    _, kl = ns["kl_steps"](state, 3)
    assert kl == [0.1 * s for s in (1, 2, 3)]
    (tmp_path / "kl.json").write_text(json.dumps(kl))
    assert rl_judge._kl(tmp_path / "kl.json") == kl
    assert rl_judge.veto(g, g, kl)["da"] is True


def test_grpo_notebook_pool_samples_feed_rl_judge_report(tmp_path):
    """㉳ (가) 참고(4B RL 설계 §7.3 (가)·§7.6) — 고른 줄 셀이 노트북 도우미로 쓴 표본 파일(탐욕 글 없이 m만)이 로컬
    rl_judge grade·report --pool 경로에 들어가고, 2단계에서 고르는 줄 = rl_judge._shaky"""
    import types
    from pathlib import Path

    from evaluation.finetune.tools import rl_judge

    bad = "모르겠습니다"
    ns = {"json": json, "Path": Path, "NUM_GEN": gp.K}
    _nb_funcs("colab-grpo-04", ("read_jsonl", "_check_ids", "write_samples"), ns)
    ns["model"] = types.SimpleNamespace(eval=lambda: None)
    picked = [_row(i) for i in range(10)]
    by_id = {r["id"]: r for r in picked}

    def m_of(r, arm):  # O는 i % 9, G는 흔들린 줄을 늘 만점, K는 그대로
        m = int(r["id"][3:6]) % (gp.K + 1)
        return gp.K if arm == "G" and 1 <= m < gp.K else m

    grades = {}
    for arm in ("O", "G", "K"):
        ns["sample_texts"] = lambda r, n, seed, arm=arm: (
            [GOOD] * m_of(r, arm) + [bad] * (n - m_of(r, arm))
        )
        if arm == "O":
            ids = [r["id"] for r in picked]
        else:  # 2단계 — 노트북 고른 줄 셀이 O 채점 파일에서 고르는 줄
            src = _nb_funcs("colab-grpo-12-pool", (), ns)
            line = next(x.strip() for x in src.splitlines() if x.strip().startswith("shaky = "))
            ns2 = {"scored": [{"id": i, **x} for i, x in grades["O"].items()], "NUM_GEN": gp.K}
            exec(line, ns2)
            ids = ns2["shaky"]
            o_m = {i: x["m"] for i, x in grades["O"].items()}
            assert sorted(ids) == rl_judge._shaky(o_m, o_m) and ids
        path = tmp_path / f"{arm}.jsonl"
        ns["write_samples"](picked, path, None, ids, lambda i: 0)
        grades[arm] = rl_judge.grade(by_id, path)
    assert [grades["O"][r["id"]]["m"] for r in picked] == [i % (gp.K + 1) for i in range(10)]
    (tmp_path / "picked.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in picked), encoding="utf-8"
    )
    for arm in grades:
        (tmp_path / f"{arm}_scored.jsonl").write_text(
            "".join(json.dumps({"id": i, **x}) + "\n" for i, x in grades[arm].items()),
            encoding="utf-8",
        )
    pool = {
        a: rl_judge._grades(tmp_path / f"{b}_scored.jsonl")
        for a, b in (("O", "O"), ("G1", "G"), ("K1", "K"))
    }
    lines = rl_judge._stab_lines(pool, "(가) 참고")
    row = next(x for x in lines if x.startswith("| G1 대 K1"))
    assert "| 7 | 100.0% | 0.0% |" in row


def test_two_part_run_matches_one_run(tmp_path):
    """고르기를 두 번에 나눠(1부 목록 → 1부 + 2부 목록) 같은 예측 파일에 이어 써도 한 번에 돈 것과 예측·고른 줄이 같다"""
    top = gp.TOP
    rows = [_row(i) for i in range(12)] + [_row(100 + i, "prep_rows") for i in range(12)]

    def gen(row):  # 줄마다 정해진 글(표본 난수가 줄 id로 정해지는 것과 같은 성질)
        n = int(row["id"][3:6])
        bad = "모르겠습니다"
        return [GOOD if n % 3 else bad, GOOD, bad if n % 2 else GOOD]

    one = gp.run(rows, tmp_path / "one.jsonl", gen, 2)
    gp.run(rows[:10], tmp_path / "two.jsonl", gen, 2)
    two = gp.run(rows, tmp_path / "two.jsonl", gen, 2)
    assert {k: v for k, v in one.items()} == {k: two[k] for k in one}
    assert gp.pick(rows, one, 1) == gp.pick(rows, two, 1) and any(
        p["samples"].count(top) == 1 for p in one.values()
    )


# ── 6차 고르기·관문(4B RL 설계 §3.1·§3.2·§4.2) ─────────────────


def _m(m, k=gp.K):
    """표본 k개 중 만점 m개인 예측 줄 — m=0이면 보상이 갈리는 zero"""
    top = gp.TOP
    samples = [top] * m + [0.0] * (k - m - 1) + ([-1.0] if m < k else [])
    return {"reward": samples[0], "samples": samples}


def _bucket_rows(**counts):
    """버킷(mid=m4·m1·m7·easy·zero·flat)마다 줄 수 → (rows, preds)"""
    make = {
        "mid": lambda: _m(4),
        "m2": lambda: _m(2),
        "m6": lambda: _m(6),
        "m1": lambda: _m(1),
        "m7": lambda: _m(gp.K - 1),
        "easy": lambda: _m(gp.K),
        "zero": lambda: _m(0),
        "flat": lambda: {"reward": 0.0, "samples": [0.0] * gp.K},
    }
    rows, preds, i = [], {}, 0
    for name, n in counts.items():
        for _ in range(n):
            r = _row(i, ("free_slots", "prep_rows")[i % 2], prompt=f"입력 {name}")
            rows.append(r)
            preds[r["id"]] = {**make[name](), "id": r["id"], "bucket": name}
            i += 1
    return rows, preds


def _buckets(got, preds):
    return Counter(preds[r["id"]]["bucket"] for r in got)


def test_m_of_counts_top_samples():
    top = gp.TOP
    assert gp.m_of({"reward": 0.0, "samples": [top, 0.0, top, -1.0]}) == 2
    assert gp.m_of(_m(gp.K)) == gp.K and gp.m_of(_m(0)) == 0


def test_pick6_order_mid_then_m1_then_m7_capped():
    """가운데 전부 → m=1 → m=7(신호의 ≤ 25%), easy = 고른 파일의 10%, 합 ≤ cap, zero·flat 없음"""
    rows, preds = _bucket_rows(mid=10, m2=3, m6=3, m1=4, m7=20, easy=20, zero=3, flat=3)
    got = gp.pick6(rows, preds, 1)
    b = _buckets(got, preds)
    assert b["mid"] == 10 and b["m2"] == 3 and b["m6"] == 3 and b["m1"] == 4  # 가운데·m=1 전부
    assert b["m7"] == (16 + 4) // 3  # floor((가운데 + m1) / 3)
    signal_n = len(got) - b["easy"]
    assert b["m7"] <= gp.M7_SHARE * signal_n
    assert signal_n == 26 and b["easy"] == 3  # 고른 파일의 10%: round(26 × 0.1 / 0.9)
    assert b["zero"] == b["flat"] == 0
    assert len({r["id"] for r in got}) == len(got)
    assert gp.pick6(rows, preds, 1) == got  # 같은 시드면 같은 줄·차례
    # cap이 묶으면 가운데 → m=1 → m=7 차례로 채운다: 신호 몫 round(20 × 0.9) = 18
    rows, preds = _bucket_rows(mid=15, m1=10, m7=20, easy=20)
    got = gp.pick6(rows, preds, 1, cap=20)
    b = _buckets(got, preds)
    assert (b["mid"], b["m1"], b["m7"], b["easy"]) == (15, 3, 0, 2) and len(got) <= 20
    rows, preds = _bucket_rows(mid=12, m1=0, m7=20, easy=0)
    b = _buckets(gp.pick6(rows, preds, 1, cap=14), preds)
    assert (b["mid"], b["m7"]) == (12, 1)  # m=7은 cap 남은 몫(1)과 25% 상한(4) 중 작은 쪽


def test_selectable_equals_signal_rows_of_pick():
    """관문의 고를 줄 == pick6가 실제로 고른 신호 줄 수(cap 안일 때) — 관문을 넘었는데 고른 줄이 모자라지 않게"""
    for counts in (
        dict(mid=10, m1=4, m7=20, easy=20, zero=3, flat=3),
        dict(mid=0, m1=7, m7=9, easy=5),
        dict(mid=30, m1=0, m7=2, easy=0, zero=1),
        dict(easy=5, zero=5),
    ):
        rows, preds = _bucket_rows(**counts)
        got = gp.pick6(rows, preds, 1)
        signal_rows = [r for r in got if gp.signal(preds[r["id"]]) != "easy"]
        assert gp.selectable(preds) == len(signal_rows)


def preds_with(selectable):
    return _bucket_rows(mid=selectable, easy=3, zero=2)[1]


def test_gate_thresholds():
    assert gp.gate(preds_with(selectable=600), expanded=False) == "pass"
    assert gp.gate(preds_with(selectable=599), expanded=False) == "more"
    assert gp.gate(preds_with(selectable=300), expanded=True) == "pass"
    assert gp.gate(preds_with(selectable=299), expanded=True) == "stop"


def test_gate_table_has_both_criteria_and_verdict():
    lines = gp.gate_table(preds_with(selectable=299), expanded=True)
    text = "\n".join(lines)
    assert f"{gp.GATE_PICK}" in text and f"{gp.GATE_MIN}" in text
    assert lines[-1].startswith("판정") and "stop" in lines[-1]


def test_easy_share_is_ten_percent():
    assert gp.EASY_SHARE == 0.10


def test_pick_result_unchanged_for_round5(monkeypatch):
    """5차 재현 — 차례 도우미로 뗀 뒤에도 pick의 고른 줄·차례가 그대로(기본 쉬운 줄 몫 0.25 포함)"""
    top = gp.TOP
    tools = ("free_slots", "prep_rows", "query_patient", "find_calls")
    rows = [
        _row(t * 100 + k * 10 + i, tool, prompt=f"입력 {k}")
        for t, tool in enumerate(tools)
        for k in range(5)
        for i in range(6)
    ]
    preds = {}
    for j, r in enumerate(rows):
        s = [top, 0.0] if j % 3 else [top, top]
        preds[r["id"]] = {"reward": s[0], "samples": s}

    def digest(got):
        return hashlib.sha256("\n".join(r["id"] for r in got).encode()).hexdigest()[:16]

    assert digest(gp.pick(rows, preds, 1)) == "843dc2d4e07b43ae"
    assert digest(gp.pick(rows, preds, 1, cap=60)) == "789ff3403b9d5964"
    monkeypatch.setattr(gp, "HEAD", 40)
    assert digest(gp.pick(rows, preds, 1)) == "c019aab329bfc242"
    assert digest(gp.pick(rows, preds, 1, cap=60)) == "1e2ac126b076dbd7"


def test_write_hard_r6_only_when_gate_passes(tmp_path):
    """6차 고른 파일은 관문 pass일 때만 — more·stop이면 쓰지 않고 옛 파일도 지운다(노트북이 이름으로 읽는다,
    4B RL 설계 §3.2). 5차(verdict 없음)는 늘 쓴다"""
    out = tmp_path / "grpo_train_hard_x.jsonl"
    rows = [_row(1), _row(2)]
    assert gp.write_hard(out, rows, "pass") is True
    assert len(out.read_text(encoding="utf-8").splitlines()) == 2
    for verdict in ("more", "stop"):
        out.write_text("옛 파일\n", encoding="utf-8")
        assert gp.write_hard(out, rows, verdict) is False and not out.exists()
    assert gp.write_hard(out, rows) is True
    assert len(out.read_text(encoding="utf-8").splitlines()) == 2


def test_main_r6_gate_failure_writes_no_hard_file(tmp_path, monkeypatch, capsys):
    """pick --data r6에서 관문이 more·stop이면 종료 코드 1, 고른 파일 없음(옛 파일도 지움), 판정 줄"""
    import sqlite3

    from evaluation.finetune.tools import audit, pool6, probe, skeletons

    rows, preds = _bucket_rows(mid=3, easy=1)  # 고를 줄 3 — 처음 기준 GATE_PICK 미달
    (tmp_path / "models" / "m").mkdir(parents=True)
    (tmp_path / "models" / "m" / "config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "out").mkdir()
    pick = tmp_path / "picklist.jsonl"
    pick.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    db = tmp_path / "source.sqlite"
    sqlite3.connect(db).close()
    monkeypatch.setattr(gp, "MODELS", tmp_path / "models")
    monkeypatch.setattr(gp, "HERE", tmp_path)
    monkeypatch.setattr(gp, "output_paths", lambda: {"source": db})
    monkeypatch.setattr(audit, "proc_words", lambda conn: ())
    monkeypatch.setattr(skeletons, "_seed", lambda: 1)
    monkeypatch.setattr(pool6, "PICK6", pick)
    monkeypatch.setattr(pool6, "R6", tmp_path)
    monkeypatch.setattr(gp, "make_generate", lambda *a: None)
    monkeypatch.setattr(
        gp, "run", lambda rows, *a: {r["id"]: {**preds[r["id"]], "kind": "k"} for r in rows}
    )
    monkeypatch.setattr(probe, "seal_problem", lambda: None)
    c7 = tmp_path / "skeletons_c7.json"
    monkeypatch.setattr(pool6, "C7_SKELETONS_FILE", c7)
    hard = gp.hard_path("m", tmp_path)
    # 늘렸는지는 파일에서 — C′ 뼈대에 GRPO7_MORE_STAGE 뼈대가 있으면 늘린 뒤 기준(GATE_MIN)
    first = [{"id": "gq-0", "stage": pool6.GRPO7_STAGE}]
    more = [
        {"id": pool6._sk(rows[0]["id"]), "stage": pool6.GRPO7_MORE_STAGE}
    ]  # 고르기 목록에 든 뼈대
    for skels, verdict in ((first, "more"), (first + more, "stop")):
        c7.write_text(json.dumps(skels))
        hard.write_text("옛 파일\n", encoding="utf-8")
        assert gp.main(["pick", "m", "--data", "r6"]) == 1
        assert not hard.exists()
        out = capsys.readouterr().out
        assert f"관문 {verdict} — 고른 파일을 쓰지 않음" in out
        assert ("--more" in out) == (verdict == "more")  # 늘린 뒤에는 늘리기 안내 없음
    with pytest.raises(SystemExit):
        gp.main(["pick", "m", "--data", "r6", "--expanded"])  # 사람 플래그 없음
    # 늘렸는데 고르기 목록에 늘린 뼈대 줄이 없다 — 늘린 뒤 pool6 build를 안 돌렸다(관문·고르기 모두 멈춤)
    c7.write_text(json.dumps(first + [{"id": "gq-999", "stage": pool6.GRPO7_MORE_STAGE}]))
    for extra in ([], ["--gate"]):
        hard.write_text("옛 파일\n", encoding="utf-8")
        assert gp.main(["pick", "m", "--data", "r6", *extra]) == 1
        assert "pool6 build를 먼저" in capsys.readouterr().out and hard.exists()


def test_main_r6_pick_stops_when_probe_seal_stale(tmp_path, monkeypatch, capsys):
    """고르기(관문 아님)는 시험지 봉인 뒤 비교 줄(pool·hold)이 바뀌었으면 생성 전에 멈춘다 — C′를 늘리면 시험지
    격리·낯섦을 다시 본다(4B RL 설계 §3.2·§6.5). --gate는 막지 않는다"""
    import sqlite3

    from evaluation.finetune.tools import audit, pool6, probe

    (tmp_path / "models" / "m").mkdir(parents=True)
    (tmp_path / "models" / "m" / "config.json").write_text("{}", encoding="utf-8")
    pick = tmp_path / "picklist.jsonl"
    pick.write_text("", encoding="utf-8")
    monkeypatch.setattr(gp, "MODELS", tmp_path / "models")
    monkeypatch.setattr(pool6, "PICK6", pick)
    monkeypatch.setattr(probe, "seal_problem", lambda: "봉인 낡음 — 다시")
    db = tmp_path / "source.sqlite"
    sqlite3.connect(db).close()
    monkeypatch.setattr(gp, "output_paths", lambda: {"source": db})
    monkeypatch.setattr(audit, "proc_words", lambda conn: ())
    monkeypatch.setattr(pool6, "C7_SKELETONS_FILE", tmp_path / "skeletons_c7.json")  # 늘리지 않음
    called = []
    monkeypatch.setattr(gp, "run", lambda *a: called.append(1) or {})
    assert gp.main(["pick", "m", "--data", "r6"]) == 1
    assert "봉인 낡음" in capsys.readouterr().out and not called
    # --gate는 봉인을 보지 않는다 — 생성까지 간다
    from evaluation.finetune.tools import skeletons

    (tmp_path / "out").mkdir()
    monkeypatch.setattr(gp, "HERE", tmp_path)
    monkeypatch.setattr(skeletons, "_seed", lambda: 1)
    monkeypatch.setattr(gp, "make_generate", lambda *a: None)
    gp.main(["pick", "m", "--data", "r6", "--gate"])
    assert called and "봉인 낡음" not in capsys.readouterr().out

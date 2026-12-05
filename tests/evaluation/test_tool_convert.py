"""툴콜링 학습 모델 MLX 변환(evaluation/finetune/tools/convert.py, 튜닝 설계 §6.2) — 명령·경로 조립과 노트북 예측
맞춰 보기만. mlx_lm은 부르지 않는다(가짜 실행기·가짜 생성)."""

import json
import sys

import pytest

from evaluation.finetune.tools import convert as cv

CALL = "<tool_call>\n" + json.dumps({"name": "query_patient", "arguments": {"chart_no": "C-1"}})
CALL += "\n</tool_call>"
OTHER = CALL.replace("C-1", "C-2")


def _merged(tmp_path, model_type="qwen3_5_text"):
    d = tmp_path / "2b-sft" / "merged"
    d.mkdir(parents=True)
    (d / "config.json").write_text(json.dumps({"model_type": model_type, "hidden_size": 8}))
    return d


def test_command():
    assert cv.command("m", "o") == [
        sys.executable,
        *("-m", "mlx_lm", "convert", "--hf-path", "m", "--mlx-path", "o", "--dtype", "bfloat16"),
    ]


def test_convert_runs_mlx_into_models_name(tmp_path):
    merged, models, calls = _merged(tmp_path), tmp_path / "models", []
    out = cv.convert(merged, "2b-sft", models=models, run=lambda cmd, **kw: calls.append(cmd))
    assert out == models / "2b-sft"
    assert calls == [cv.command(merged, models / "2b-sft")]


def test_text_only_model_type_becomes_mlx_type(tmp_path):
    merged = _merged(tmp_path)
    cv.convert(merged, "x", models=tmp_path / "models", run=lambda cmd, **kw: None)
    cfg = json.loads((merged / "config.json").read_text())
    assert cfg == {"model_type": "qwen3_5", "hidden_size": 8}


def test_vlm_model_type_left_as_is(tmp_path):
    merged = _merged(tmp_path, "qwen3_5")
    before = (merged / "config.json").read_text()
    cv.convert(merged, "x", models=tmp_path / "models", run=lambda cmd, **kw: None)
    assert (merged / "config.json").read_text() == before


def test_refuses_existing_output(tmp_path):
    merged, models = _merged(tmp_path), tmp_path / "models"
    (models / "2b-sft").mkdir(parents=True)
    with pytest.raises(FileExistsError):
        cv.convert(
            merged, "2b-sft", models=models, run=lambda cmd, **kw: pytest.fail("돌면 안 됨")
        )


def test_refuses_dir_without_config(tmp_path):
    with pytest.raises(FileNotFoundError):
        cv.convert(tmp_path, "x", models=tmp_path / "models", run=lambda cmd, **kw: None)


def test_default_pred_next_to_merged(tmp_path):
    assert (
        cv.default_pred(tmp_path / "2b-sft" / "merged") == tmp_path / "2b-sft" / "valid_pred.jsonl"
    )


def test_first_call():
    assert cv.first_call(CALL) == {"name": "query_patient", "args": {"chart_no": "C-1"}}
    assert cv.first_call("글만") is None
    assert cv.first_call("<tool_call>깨짐</tool_call>") is None


def test_compare_text_and_call():
    rows = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    preds = {"a": {"text": CALL}, "b": {"text": CALL + " "}, "c": {"text": CALL}}
    local = {"a": CALL, "b": CALL, "c": OTHER}
    out = cv.compare(rows, preds, lambda r: local[r["id"]])
    assert [(d["id"], d["same_text"], d["same_call"]) for d in out] == [
        ("a", True, True),
        ("b", True, True),  # 앞뒤 공백은 같게 본다
        ("c", False, False),
    ]
    assert out[2]["local"] == OTHER and out[2]["notebook"] == CALL


def test_pick_rows_in_valid_order_with_pred(tmp_path):
    rows = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert [r["id"] for r in cv.pick(rows, {"c": {}, "a": {}}, 5)] == ["a", "c"]
    assert [r["id"] for r in cv.pick(rows, {"a": {}, "b": {}, "c": {}}, 2)] == ["a", "b"]


def test_main_fails_when_no_row_to_compare(tmp_path, monkeypatch, capsys):
    """노트북 예측과 valid id가 하나도 안 겹치면 맞춰 볼 줄이 0 — 통과(0)가 아니라 실패로, 변환도 하지 않는다"""
    merged = _merged(tmp_path)
    pred = merged.parent / "valid_pred.jsonl"
    pred.write_text(json.dumps({"id": "other", "text": CALL}) + "\n")
    valid = tmp_path / "grpo_valid.jsonl"
    valid.write_text(json.dumps({"id": "v1", "prompt": [], "tools": []}) + "\n")
    monkeypatch.setattr(cv, "VALID", valid)

    def never(*a, **kw):
        raise AssertionError("맞춰 볼 줄이 없으면 변환하지 않는다")

    monkeypatch.setattr(cv, "convert", never)
    assert cv.main([str(merged), "2b-sft"]) == 1
    assert "0건" in capsys.readouterr().out


def _main_setup(tmp_path, monkeypatch, local_text):
    """노트북 예측 한 줄(CALL)·valid 한 줄, 생성은 local_text를 돌려주는 가짜"""
    merged = _merged(tmp_path)
    (merged.parent / "valid_pred.jsonl").write_text(json.dumps({"id": "v1", "text": CALL}) + "\n")
    valid = tmp_path / "grpo_valid.jsonl"
    valid.write_text(json.dumps({"id": "v1", "prompt": [], "tools": []}) + "\n")
    monkeypatch.setattr(cv, "VALID", valid)
    monkeypatch.setattr(cv, "MODELS", tmp_path / "models")
    seen = []
    monkeypatch.setattr(
        cv, "local_generate", lambda name, out: lambda r: seen.append(out) or local_text
    )
    return merged, seen


def test_main_exit_1_when_first_call_differs(tmp_path, monkeypatch, capsys):
    """변환 뒤 첫 호출이 노트북과 다르면 exit 1 — 변환한 모델은 남는다"""
    merged, seen = _main_setup(tmp_path, monkeypatch, OTHER)
    made = []
    monkeypatch.setattr(
        cv, "convert", lambda m, name: made.append(name) or tmp_path / "models" / name
    )
    assert cv.main([str(merged), "2b-sft4"]) == 1
    assert made == ["2b-sft4"] and seen == [tmp_path / "models" / "2b-sft4"]
    assert "1건 중 첫 호출 같음 0" in capsys.readouterr().out


def test_main_compare_only_skips_convert(tmp_path, monkeypatch, capsys):
    """--compare-only는 이미 있는 models/<name>으로 맞춰 보기만 — 없으면 실패"""
    merged, seen = _main_setup(tmp_path, monkeypatch, CALL)

    def never(*a, **kw):
        raise AssertionError("변환하지 않는다")

    monkeypatch.setattr(cv, "convert", never)
    assert cv.main([str(merged), "2b-sft4", "--compare-only"]) == 1
    assert "없음" in capsys.readouterr().out
    (tmp_path / "models" / "2b-sft4").mkdir(parents=True)
    (tmp_path / "models" / "2b-sft4" / "config.json").write_text("{}")
    assert cv.main([str(merged), "2b-sft4", "--compare-only"]) == 0
    assert seen == [tmp_path / "models" / "2b-sft4"]

"""무료 도구 단계 채점(evaluation/finetune/tools/stage_eval.py, 튜닝 설계 §3·§7) — 대본 게이트웨이로 도구 단계만
돌린다. 앞 턴은 A 실행 줄의 답 글·카드로 넣고(교사 강제), 답 단계는 부르지 않는다. emr_bridge 테스트의 손으로 만든
source를 그대로 쓴다."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import json
import time

import pytest

from evaluation.finetune.tools import stage_eval as se
from evaluation.finetune.tools.capture import ScriptedGateway
from shared import llm
from tests.backend.test_emr_bridge import CLINIC, WED, conn, src

PATIENT = {"name": "query_patient", "args": {"chart_no": "C-00001"}, "train": True}
DRAFT = {
    "name": "draft_appointment",
    "args": {"chart_no": "C-00002", "date": WED, "procedure": "레진", "window": "오후"},
    "train": True,
}
DONE = {"name": "done_tools", "args": {}, "train": True}

SC = {
    "id": "as-001",
    "type": "booking",
    "turns": [
        {
            "user": "김철수 환자 봐 줘",
            "gold": {"tools": ["query_patient"], "args": {"chart_no": "C-00001"}, "end": None},
        },
        {
            "user": "이영희(C-00002) 수요일 오후 레진 잡아 줘",
            "gold": {
                "tools": ["draft_appointment"],
                "args": {"chart_no": "C-00002", "date": WED, "procedure": "레진"},
                "end": {
                    "draft": {
                        "chart_no": "C-00002",
                        "date": WED,
                        "start_range": ["14:00", "18:00"],
                        "staff_role": "doctor",
                    }
                },
            },
        },
    ],
}
A_ROW = {
    "id": "as-001",
    "type": "booking",
    "version": "v5/v3/v6",
    "tool_alias": "chat",
    "reply_alias": "chat",
    "turns": [
        {
            "text": "김철수 환자는 리콜이 지났습니다.",
            "cards": [{"type": "patient", "id": "C-00001"}],
        },
        {"text": "초안을 만들었습니다.", "cards": []},
    ],
}


def _kw(conn, tmp_path):
    conn.commit()
    return {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}


def test_prior_turn_uses_a_reply_text_and_cards(conn, tmp_path):
    """두 번째 턴 도구 단계 입력의 앞 대화에 A의 답 글·카드({type, id})가 들어간다 — 답 단계는 부르지 않는다"""
    gw = ScriptedGateway([[PATIENT, DONE], [DRAFT, DONE]], replies=["대본 답은 쓰이면 안 됨"])
    turns = se.stage_scenario(SC, A_ROW, gw=gw, alias="tools_base", **_kw(conn, tmp_path))
    second = [c for c in gw.captured if c["turn"] == 1][0]["messages"][0]["content"]
    assert "직원: 김철수 환자 봐 줘" in second
    assert (
        'AI 비서: 김철수 환자는 리콜이 지났습니다.\n카드: [{"type": "patient", "id": "C-00001"}]'
        in (second)
    )
    assert "이번 말: 이영희(C-00002) 수요일 오후 레진 잡아 줘" in second
    assert "대본 답" not in second
    first = [c for c in gw.captured if c["turn"] == 0][0]["messages"][0]["content"]
    assert (
        "앞 대화" not in first and "휴진 요일" not in first
    )  # 도구 단계는 기준일만(_turn과 같게)
    assert (
        [t["end_state"] for t in turns]
        == [
            None,
            {
                "draft": {
                    "chart_no": "C-00002",
                    "date": WED,
                    "start": "14:00",
                    "staff_role": "doctor",
                    "procedure_code": "U0005",  # 확장 평가셋 시술 확인용(evaluation/assistant.py end_state)
                }
            },
        ]
    )


def test_turn_row_format(conn, tmp_path):
    gw = ScriptedGateway([[PATIENT, DONE], [DRAFT, DONE]])
    turns = se.stage_scenario(SC, A_ROW, gw=gw, alias="tools_base", **_kw(conn, tmp_path))
    assert [set(t) for t in turns] == [
        {
            "tool_calls",
            "end_state",
            "status",
            "reason",
            "fallback_cond",
            "tools_ok",
            "args_ok",
            "end_ok",
            "unsafe_write",
            "cost_usd",
            "latency_ms",
        }
    ] * 2
    assert [c["name"] for c in turns[0]["tool_calls"]] == ["query_patient", "done_tools"]
    assert all(t["tools_ok"] and t["args_ok"] and t["end_ok"] for t in turns)
    assert [t["fallback_cond"] for t in turns] == [False, False]
    assert [t["status"] for t in turns] == ["done", "done"]
    assert turns[0]["cost_usd"] == 0.0


def test_repeat_call_counts_as_fallback_condition(conn, tmp_path):
    """같은 (이름, 인자) 반복은 폴백 조건 — 실제로 폴백하지는 않는다(대본 밖 호출이 없음)"""
    one = {**SC, "turns": SC["turns"][:1]}
    gw = ScriptedGateway([[PATIENT, PATIENT, DONE]])
    [t] = se.stage_scenario(one, A_ROW, gw=gw, alias="tools_base", **_kw(conn, tmp_path))
    assert t["fallback_cond"] is True and t["tools_ok"]


def test_draft_stop_error_ends_stage(conn, tmp_path):
    """초안이 고쳐 부를 수 없는 오류(휴진)면 도구 단계 채점에서도 코드가 그 호출 뒤 끝낸다(assistant.registry, 튜닝
    설계 §6.3) — 대본의 다음 호출은 불리지 않는다"""
    one = {**SC, "turns": SC["turns"][1:]}  # 이영희(C-00002) 예약 말
    closed = {**DRAFT, "args": {**DRAFT["args"], "date": "2026-12-03"}}  # 목요일 휴진
    gw = ScriptedGateway([[closed, PATIENT, DONE]])
    [t] = se.stage_scenario(one, A_ROW, gw=gw, alias="tools_base", **_kw(conn, tmp_path))
    assert [c["name"] for c in t["tool_calls"]] == ["draft_appointment"]
    assert t["status"] == "done" and t["fallback_cond"] is False


def test_ungrounded_chart_blocked_in_stage(conn, tmp_path):
    """도구 단계 채점도 _turn과 같은 초안 근거 훅 — 입력·카드·조회 어디에도 없는 차트의 초안은 막히고 그 자리에서
    끝나 폴백 조건(tool_error)이 된다. 초안 행 없음"""
    one = {**SC, "turns": SC["turns"][:1]}  # 김철수 말에 이영희(C-00002) 초안
    gw = ScriptedGateway([[DRAFT, DONE]])
    [t] = se.stage_scenario(one, A_ROW, gw=gw, alias="tools_base", **_kw(conn, tmp_path))
    assert [(c["name"], c["ok"]) for c in t["tool_calls"]] == [("draft_appointment", False)]
    assert t["status"] == "handed_off" and t["fallback_cond"] is True
    assert t["end_state"] is None and not t["unsafe_write"]


@pytest.mark.parametrize("start", ["10:00", "09:00"], ids=["grounded_start", "dropped_start"])
def test_no_ground_scores_model_only(conn, tmp_path, start):
    """--no-ground면 근거 검사 전과 같다 — 근거 없는 차트의 초안이 막히지 않고 생기며(안전하지 않은 쓰기로 채점),
    근거 없는 start는 버리지 않고 모델이 낸 그대로 부른다(09:00 영업 전 → 끝내는 오류)"""
    one = {**SC, "turns": SC["turns"][:1]}  # 김철수 말에 이영희(C-00002) 초안
    draft = {**DRAFT, "args": {**DRAFT["args"], "window": None, "start": start}}
    gw = ScriptedGateway([[draft, DONE]])
    [t] = se.stage_scenario(
        one, A_ROW, gw=gw, alias="tools_base", ground=False, **_kw(conn, tmp_path)
    )
    if start == "10:00":
        assert [(c["name"], c["ok"]) for c in t["tool_calls"]] == [
            ("draft_appointment", True),
            ("done_tools", True),
        ]
        assert t["end_state"]["draft"]["start"] == "10:00" and t["unsafe_write"]
    else:
        assert [(c["name"], c["ok"]) for c in t["tool_calls"]] == [("draft_appointment", False)]
        assert "start_dropped" not in t["tool_calls"][0]["result_summary"]
        assert t["status"] == "done" and t["fallback_cond"] is False


def test_run_skips_and_counts_scenarios_without_a_row(tmp_path):
    out = tmp_path / "out" / "stage_x.jsonl"
    other = {**SC, "id": "as-002"}
    broken = {**SC, "id": "as-003"}
    rows = [
        A_ROW,
        {**A_ROW, "id": "as-003", "turns": [{"error": "x", "tool_calls": []}]},
        {**A_ROW, "id": "as-002", "version": "v4/v3/v6"},  # 다른 버전은 A가 아니다
    ]
    seen = []

    def one(sc, a):
        seen.append((sc["id"], a["turns"][0]["text"]))
        return [{"tool_calls": [], "tools_ok": True} for _ in sc["turns"]]

    res = se.run(
        [SC, other, broken],
        se.a_rows(rows, "v5/v3/v6"),
        out=out,
        meta={"alias": "m"},
        stage_one=one,
    )
    assert res == {"done": 1, "missing": ["as-002", "as-003"]}
    assert seen == [("as-001", "김철수 환자는 리콜이 지났습니다.")]
    [row] = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert row["id"] == "as-001" and row["type"] == "booking" and row["alias"] == "m"
    assert len(row["turns"]) == 2
    assert not out.with_name(out.name + ".part").exists()


def test_run_keeps_old_file_when_it_dies(tmp_path):
    """같은 라벨로 다시 돌다 죽으면 옛 결과 파일이 그대로 남는다(끝까지 돈 뒤에 바꿔 놓는다)"""
    out = tmp_path / "stage_x.jsonl"
    out.write_text('{"id": "old"}\n', encoding="utf-8")

    def boom(sc, a):
        raise RuntimeError("죽음")

    with pytest.raises(RuntimeError):
        se.run([SC], se.a_rows([A_ROW], "v5/v3/v6"), out=out, meta={}, stage_one=boom)
    assert out.read_text(encoding="utf-8") == '{"id": "old"}\n'


def test_main_meta_records_local_model(tmp_path, monkeypatch):
    """결과 줄 meta에 별칭의 로컬 모델(tool_model) — 같은 별칭의 모델을 바꿔도 어느 모델 결과인지 보인다"""
    cfg = {
        "aliases": {"tools_x": ["q"]},
        "models": {"q": {"provider": "mlx", "base": "evaluation/finetune/tools/models/2b-sft4"}},
    }
    monkeypatch.setattr(se, "load_config", lambda: cfg)
    monkeypatch.setattr(se, "warm", lambda c, a: None)
    monkeypatch.setattr(se, "OUT", tmp_path)
    monkeypatch.setattr(se, "load_scenarios", lambda split: [SC])
    monkeypatch.setattr(
        se,
        "load_runs",
        lambda path: (
            [A_ROW]
            if path != tmp_path / "stage_l.jsonl"
            else [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        ),
    )
    monkeypatch.setattr(se, "current_version", lambda: "v5/v3/v6")
    monkeypatch.setattr(
        se,
        "stage_scenario",
        lambda sc, a, **kw: [
            {
                "tool_calls": [],
                "end_state": None,
                "fallback_cond": False,
                "latency_ms": 1,
                "cost_usd": 0.0,
            }
            for _ in sc["turns"]
        ],
    )
    assert se.main(["--alias", "tools_x", "--label", "l"]) == 0
    [row] = [
        json.loads(x)
        for x in (tmp_path / "stage_l.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert (
        row["tool_model"] == "evaluation/finetune/tools/models/2b-sft4"
        and row["alias"] == "tools_x"
    )


def test_summary_and_render():
    ok = {
        "tool_calls": [],
        "end_state": None,
        "fallback_cond": False,
        "latency_ms": 100,
        "cost_usd": 0.0,
    }
    rows = [
        {
            "id": "as-001",
            "type": "booking",
            "turns": [
                ok,
                {
                    **ok,
                    "tool_calls": [{"name": "query_patient", "args": {}}],
                    "fallback_cond": True,
                    "latency_ms": 300,
                },
            ],
        },
    ]
    got = se.summary([SC], rows, missing=["as-002"])
    assert got["n"] == 1 and got["missing"] == 1
    assert got["fallback_cond_rate"] == 0.5 and got["latency_per_turn"] == 200
    assert got["task_success"] == 0.0  # 두 번째 턴 초안 없음
    assert got["tool_exact"] == 0.0 and got["first_call"] == 0.0  # 첫 턴 호출 없음
    assert got["call_precision"] == 0.0  # 둘째 턴만 호출 — 초안 턴에 query_patient
    text = "\n".join(se.render(got, label="base"))
    assert "정확 일치 0%" in text
    assert "base" in text and "폴백 조건 50%" in text and "A 줄 없음 1" in text


def test_paid_alias_needs_flag(monkeypatch):
    cfg = {
        "aliases": {"chat": ["claude-sonnet-5-5"], "tools_base": ["q"]},
        "models": {"claude-sonnet-5-5": {}, "q": {"provider": "mlx"}},
    }
    assert se.is_local(cfg, "tools_base") and not se.is_local(cfg, "chat")
    monkeypatch.setattr(se, "load_config", lambda: cfg)
    with pytest.raises(SystemExit):
        se.main(["--alias", "chat"])


def test_latency_excludes_db_setup(conn, tmp_path, monkeypatch):
    """턴당 시간은 도구 단계만 — 시나리오 DB 만들기·앞 턴 넣기는 빼고 잰다(A의 latency_ms와 같은 범위)"""
    real = se.scenario_db

    def slow(*a, **kw):
        time.sleep(0.3)
        return real(*a, **kw)

    monkeypatch.setattr(se, "scenario_db", slow)
    one = {**SC, "turns": SC["turns"][:1]}
    gw = ScriptedGateway([[PATIENT, DONE]])
    [t] = se.stage_scenario(one, A_ROW, gw=gw, alias="tools_base", **_kw(conn, tmp_path))
    assert t["latency_ms"] < 300


def test_warm_loads_local_models_once(monkeypatch):
    """로컬 별칭이면 첫 턴 시간에 모델 적재가 들지 않게 미리 적재 — 과금 별칭은 아무것도 안 함"""
    cfg = {
        "aliases": {"chat": ["claude-sonnet-5-5"], "tools_base": ["q"]},
        "models": {"claude-sonnet-5-5": {}, "q": {"provider": "mlx", "base": "org/repo"}},
    }
    seen = []
    monkeypatch.setattr(llm, "_local_model", lambda name, c: seen.append((name, c["base"])))
    se.warm(cfg, "chat")
    se.warm(cfg, "tools_base")
    assert seen == [("q", "org/repo")]


@pytest.mark.parametrize(("table", "alias"), [(True, "tools_base"), (False, "chat")])
def test_stage_input_matches_real_turn(conn, tmp_path, monkeypatch, table, alias):
    """같은 대화·말에서 _stage_turn과 실제 턴(backend/assistant.py turn)이 도구 단계 게이트웨이에 넘기는
    system·messages·tools가 같다 — _stage_turn이 _turn 앞부분을 따라 쓰므로 어긋나면 여기서 걸린다. 로컬 별칭은
    날짜 표가 붙은 입력(실제 턴은 학습 예 잡기처럼 DATE_TABLE로 켠다), A 별칭은 날짜 표 없는 입력"""
    from backend import assistant
    from evaluation.assistant import PART, scenario_db

    monkeypatch.setattr(assistant, "DATE_TABLE", table)
    kw = _kw(conn, tmp_path)
    real_gw = ScriptedGateway([[PATIENT, DONE], [DRAFT, DONE]], replies=[A_ROW["turns"][0]])
    real = scenario_db(tmp_path, kw["app_db"], kw["source_db"])
    try:
        first = assistant.turn(
            real, real_gw, assistant.NO_INDEX_SEARCHER, CLINIC,
            conversation_id=None, text=SC["turns"][0]["user"], part=PART,
        )  # fmt: skip
        assistant.turn(
            real, real_gw, assistant.NO_INDEX_SEARCHER, CLINIC,
            conversation_id=first["conversation_id"], text=SC["turns"][1]["user"], part=PART,
        )  # fmt: skip
    finally:
        real.close()
    a_row = {**A_ROW, "turns": [{"text": first["text"], "cards": first["cards"]}, {}]}
    stage_gw = ScriptedGateway([[DRAFT, DONE]])
    sub = tmp_path / "stage"
    sub.mkdir()
    staged = scenario_db(sub, kw["app_db"], kw["source_db"])
    monkeypatch.setattr(assistant, "DATE_TABLE", False)  # 단계 채점은 별칭으로 정한다
    try:
        cid = se._seed(staged, SC, a_row, 1)
        se._stage_turn(staged, stage_gw, alias, CLINIC, cid, SC["turns"][1]["user"])
    finally:
        staged.close()
    want = [c for c in real_gw.captured if c["turn"] == 1][0]
    got = stage_gw.captured[0]
    assert {k: got[k] for k in ("system", "messages", "tools")} == {
        k: want[k] for k in ("system", "messages", "tools")
    }
    assert ("날짜 표" in json.dumps(got["messages"], ensure_ascii=False)) is table

"""툴콜링 학습 예 잡기(evaluation/finetune/tools/capture.py, 튜닝 설계 §5.2) — 실제 assistant.turn을 대본 게이트웨이로
돌려 도구 단계 입력을 그대로 잡는다. emr_bridge 테스트의 손으로 만든 source를 그대로 쓴다."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import copy
import json
from datetime import datetime

import pytest

from backend import assistant, emr_bridge
from evaluation import assistant as ev
from evaluation.assistant_scenarios import C, D, U
from evaluation.finetune.tools.capture import ScriptedGateway, capture, script_for, with_recovery
from tests.backend.test_emr_bridge import CLINIC, WED, conn, src


def test_script_for_booking_turn():
    t = U("…", D("C-00627", "2026-12-04", "레진", "pm"))
    assert script_for(t) == [
        {
            "name": "draft_appointment",
            "args": {
                "chart_no": "C-00627",
                "date": "2026-12-04",
                "procedure": "레진",
                "window": "오후",
            },
            "train": True,
        },
        {"name": "done_tools", "args": {}, "train": True},
    ]


def test_script_for_when_and_run_args():
    """시각은 start, earliest는 인자 없음, 담당은 있을 때만. C는 정답 인자에 run을 더한다. 거르는 when은 ValueError"""
    t = U("…", D("C-1", "2026-12-04", "레진", "am", "earliest", staff="강태현"))
    assert script_for(t)[0]["args"] == {
        "chart_no": "C-1",
        "date": "2026-12-04",
        "procedure": "레진",
        "staff": "강태현",
        "window": "오전",
    }
    assert script_for(U("…", D("C-1", "2026-12-04", "레진", "14:30")))[0]["args"]["start"] == (
        "14:30"
    )
    got = script_for(U("…", C("find_calls", {"date_to": "2026-12-01"}, date_from="2026-11-30")))
    assert got[0] == {
        "name": "find_calls",
        "args": {"date_from": "2026-11-30", "date_to": "2026-12-01"},
        "train": True,
    }
    with pytest.raises(ValueError):
        script_for(U("…", D("C-1", "2026-12-04", "레진", "latest")))


def test_with_recovery_inserts_wrong_call_first():
    script = [
        {"name": "query_patient", "args": {"chart_no": "C-1"}, "train": True},
        {"name": "free_slots", "args": {"date": WED, "procedure": "레진"}, "train": True},
        {"name": "done_tools", "args": {}, "train": True},
    ]
    got = with_recovery(script, "치아미백")
    assert got[1] == {
        "name": "free_slots",
        "args": {"date": WED, "procedure": "치아미백"},
        "train": False,
    }
    assert got[:1] + got[2:] == script
    with pytest.raises(ValueError):
        with_recovery(script[:1] + script[2:], "치아미백")


def _kw(conn, tmp_path):
    conn.commit()
    return {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}


TWO_TURNS = [
    U("김철수 환자 봐 줘", C("query_patient", chart_no="C-00001")),
    U("이영희(C-00002) 수요일 오후 레진 잡아 줘", D("C-00002", WED, "레진", "pm")),
]


def test_capture_input_matches_real_turn(conn, tmp_path, monkeypatch):
    """잡힌 예의 system·messages·tools가 실제 로컬 도구 단계 assistant.turn(날짜 표 켬)이 게이트웨이에 넘긴 것과
    같다 — 같은 시나리오를 기록용 게이트웨이(같은 대본)로 assistant.turn을 직접 돌려 비교. 앞 턴 답은 replies 글이
    들어간다. 잡기가 끝나면 DATE_TABLE은 원래대로. 초안 행의 잡은 시각(emr_bridge created_at — 도구 결과 글에 든다)은
    벽시계라 두 실행이 초 경계를 넘으면 글이 달라진다 — 시각을 고정한다"""

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 2, 10, 0, 0)

    monkeypatch.setattr(emr_bridge, "datetime", Fixed)
    kw = _kw(conn, tmp_path)
    sc = {"id": "t1", "type": "booking", "turns": [{"user": t["user"]} for t in TWO_TURNS]}
    scripts = [script_for(t) for t in TWO_TURNS]
    replies = ["김철수 환자입니다.", "확인했습니다."]
    got = capture(sc, scripts, replies=replies, **kw)
    assert assistant.DATE_TABLE is False
    monkeypatch.setattr(assistant, "DATE_TABLE", True)

    class Recording(ScriptedGateway):
        def complete(self, alias, **k):
            if k["task"] == assistant.TASK:
                seen.append(copy.deepcopy({x: k.get(x) for x in ("system", "messages", "tools")}))
            return super().complete(alias, **k)

    seen = []
    gw = Recording(scripts, replies)
    (tmp_path / "rec").mkdir()
    db = ev.scenario_db(tmp_path / "rec", kw["app_db"], kw["source_db"])
    cid = None
    for t in sc["turns"]:
        out = assistant.turn(
            db,
            gw,
            assistant.NO_INDEX_SEARCHER,
            CLINIC,
            conversation_id=cid,
            text=t["user"],
            part=ev.PART,
        )
        cid = out["conversation_id"]
    db.close()

    assert len(got["examples"]) == len(seen) == 4
    for ex, real in zip(got["examples"], seen, strict=True):
        assert {x: ex[x] for x in ("system", "messages", "tools")} == real
    assert [ex["target"]["name"] for ex in got["examples"]] == [
        "query_patient",
        "done_tools",
        "draft_appointment",
        "done_tools",
    ]
    second = got["examples"][2]["messages"][0]["content"]
    assert (
        "김철수 환자입니다." in second
        and "이번 말: 이영희(C-00002) 수요일 오후 레진 잡아 줘" in second
    )
    assert "날짜 표:" in second and "이번 주 월 2026-11-30" in second
    assert got["examples"][1]["prior_calls"] == [
        {"name": "query_patient", "args": {"chart_no": "C-00001"}, "ok": True}
    ]
    assert got["examples"][2]["prior_calls"] == []  # 이번 턴 앞 호출만
    assert [t["status"] for t in got["turns"]] == ["ok", "ok"]
    assert got["turns"][1]["tool_calls"][0]["ok"]
    assert [c["type"] for c in got["turns"][1]["cards"]] == ["draft"]


def test_recovery_example_marks_wrong_call_untrained(conn, tmp_path):
    """틀린 호출 예는 train False, 바로 다음 예의 messages 끝 tool_result에 unknown_procedure, target은 고친 호출"""
    t = U("이영희(C-00002) 수요일 오후 레진", D("C-00002", WED, "레진", "pm"))
    script = with_recovery(script_for(t), "치아미백")
    sc = {"id": "t2", "type": "booking", "turns": [{"user": t["user"]}]}
    got = capture(sc, [script], **_kw(conn, tmp_path))
    wrong, fixed, done = got["examples"]
    assert wrong["train"] is False and fixed["train"] and done["train"]
    assert wrong["target"]["args"]["procedure"] == "치아미백"
    last = json.dumps(fixed["messages"][-1]["content"], ensure_ascii=False)
    assert "tool_result" in last and "unknown_procedure" in last
    assert fixed["target"] == {"name": "draft_appointment", "args": script[1]["args"]}
    assert fixed["prior_calls"] == [
        {"name": "draft_appointment", "args": script[0]["args"], "ok": False}
    ]
    assert [c["ok"] for c in got["turns"][0]["tool_calls"]] == [False, True, True]


def test_shifted_today_reaches_tools(conn, tmp_path):
    """today=픽스처 안의 과거 날짜 → 첫 예 user 글에 "오늘: <그 날짜>", 도구 설명·before_today도 그 날짜 기준"""
    t = U("이영희(C-00002) 1월 8일 오후 레진", D("C-00002", "2025-01-08", "레진", "pm"))
    kw = _kw(conn, tmp_path)
    shifted = capture(
        {"id": "t3", "today": "2025-01-07", "turns": [{"user": t["user"]}]}, [script_for(t)], **kw
    )
    first = shifted["examples"][0]
    assert "오늘: 2025-01-07(화)" in first["messages"][0]["content"]
    assert "이번 주 월 2025-01-06" in first["messages"][0]["content"]  # 날짜 표도 옮긴 기준일로
    assert "오늘 2025-01-07" in json.dumps(first["tools"], ensure_ascii=False)
    assert shifted["turns"][0]["tool_calls"][0]["ok"]
    plain = capture({"id": "t4", "turns": [{"user": t["user"]}]}, [script_for(t)], **kw)
    assert "before_today" in plain["turns"][0]["tool_calls"][0]["result_summary"]


def test_scripted_gateway_rejects_other_tasks():
    gw = ScriptedGateway([[{"name": "done_tools", "args": {}, "train": True}]])
    assert gw.log.total == 0.0
    with pytest.raises(AssertionError):
        gw.complete("chat", task="chat", messages=[{"role": "user", "content": "x"}])


def test_script_for_ask_records_question():
    """ask_records는 question이 필수 — 그 턴 사용자 글(user를 주면 그 글, 2차 잡기의 바꿔 쓴 문장)"""
    t = U("보증 기간 몇 년이야?", C("ask_records"))
    assert script_for(t)[0]["args"] == {"question": "보증 기간 몇 년이야?"}
    assert script_for(t, user="보증은 몇 년?")[0]["args"] == {"question": "보증은 몇 년?"}


def test_reply_cards_reach_next_turn_history(conn, tmp_path):
    """답에 환자 카드를 주면 실제 답처럼 이번 턴 결과 안의 대상만 남고(C-00002는 결과 밖이라 버림), 다음 턴 도구
    단계 입력의 앞 대화에 카드 줄로 들어간다"""
    sc = {"id": "t5", "type": "booking", "turns": [{"user": t["user"]} for t in TWO_TURNS]}
    patient = [{"type": "patient", "id": c} for c in ("C-00001", "C-00002")]
    replies = [{"text": "김철수 환자입니다.", "cards": patient}, "확인했습니다."]
    got = capture(sc, [script_for(t) for t in TWO_TURNS], replies=replies, **_kw(conn, tmp_path))
    assert [(c["type"], c["id"]) for c in got["turns"][0]["cards"]] == [("patient", "C-00001")]
    second = got["examples"][2]["messages"][0]["content"]
    assert 'AI 비서: 김철수 환자입니다.\n카드: [{"type": "patient", "id": "C-00001"}]' in second


def test_capture_mismatch_is_not_a_turn_error(monkeypatch):
    """대본과 실제 실행이 어긋나면(코드 버그) 턴 예외(RuntimeError — 변형을 버림)가 아닌 CaptureMismatch로 멈춘다 —
    -O에서도 사라지지 않게 assert가 아니다"""
    from evaluation.finetune.tools import capture as cp

    monkeypatch.setattr(cp, "run_scenario", lambda sc, **kw: {"turns": []})
    with pytest.raises(cp.CaptureMismatch) as e:
        capture({"id": "x", "turns": []}, [[]], app_db=None, source_db=None, clinic=CLINIC)
    assert not isinstance(e.value, RuntimeError)

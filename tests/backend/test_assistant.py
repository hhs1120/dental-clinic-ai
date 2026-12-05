"""AI 비서 한 턴(backend/assistant.py, AI 비서 설계 §4.1·§6·§7.1) — 도구 단계는 Script 게이트웨이의 정해 둔 도구
호출, 답 단계는 정해 둔 구조화 답. emr_bridge 테스트의 손으로 만든 source를 그대로 쓴다."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import json
import sqlite3
from dataclasses import replace

import pytest

from backend import assistant, assistant_ground, chat, emr_bridge
from shared.llm import BudgetExceeded, FakeGateway
from tests.backend.test_emr_bridge import (
    CLINIC,
    MISSED,
    NEW,
    WED,
    _approve,
    _call,
    _holidays,
    conn,
    src,
)
from tests.backend.test_followup import Script

PATIENT = ("tool", "query_patient", {"chart_no": "C-00001"})
DONE = ("tool", "done_tools", {})


def reply(text="확인했습니다", cards=(), cited=()):
    return {"text": text, "cards": list(cards), "cited_ids": list(cited)}


class Turns(Script):
    """Script + 답 단계(schema가 있는 호출)는 정해 둔 답을 차례로. 받은 (별칭, 인자)를 모두 남긴다"""

    def __init__(self, conn, runs, replies):
        super().__init__(conn, *runs)
        self.replies, self.calls = list(replies), []

    def complete(self, alias, **kw):
        self.calls.append((alias, kw))
        if kw.get("schema") is None:
            return super().complete(alias, **kw)
        r = FakeGateway.complete(self, alias, **kw)
        data = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return replace(r, data=data, text=json.dumps(data, ensure_ascii=False))


def turn(conn, gw, text, conversation_id=None, **kw):
    return assistant.turn(
        conn, gw, None, CLINIC, conversation_id=conversation_id, text=text, part="데스크", **kw
    )


def _messages(conn, cid):
    return conn.execute(
        "SELECT * FROM ax_assistant_messages WHERE conversation_id = ? ORDER BY seq", (cid,)
    ).fetchall()


def test_turn_tool_then_reply_saves_messages(conn):
    gw = Turns(conn, [[PATIENT, DONE]], [reply("김철수님 정보입니다")])
    events = []
    out = turn(conn, gw, "김철수 환자 정보 알려줘", on_event=events.append)
    assert out["status"] == "ok" and out["text"] == "김철수님 정보입니다"
    rows = _messages(conn, out["conversation_id"])
    assert [r["role"] for r in rows] == ["user", "assistant"] and out["seq"] == 2
    calls = json.loads(rows[1]["tool_calls"])
    assert [c["name"] for c in calls] == ["query_patient", "done_tools"]
    assert calls[0]["args"]["chart_no"] == "C-00001" and calls[0]["ok"]
    assert "김철수" in calls[0]["result_summary"] and rows[1]["run_id"] == out["run_id"]
    conv = conn.execute("SELECT * FROM ax_assistant_conversations").fetchone()
    assert conv["title"] == "김철수 환자 정보 알려줘" and conv["part"] == "데스크"
    run = conn.execute("SELECT * FROM ax_agent_runs WHERE id = ?", (out["run_id"],)).fetchone()
    assert run["agent"] == assistant.AGENT and run["target"] == f"{conv['id']}:1"
    assert events[0] == {"type": "step", "tool": "query_patient", "args": calls[0]["args"]}
    assert events[-1]["type"] == "reply" and events[-1]["text"] == out["text"]


def test_followup_turn_gets_previous_card_ids(conn):
    gw = Turns(
        conn,
        [[PATIENT, DONE], [DONE]],
        [reply("김철수님입니다", [{"type": "patient", "id": "C-00001"}])],
    )
    first = turn(conn, gw, "김철수 환자 찾아줘")
    assert [c["id"] for c in first["cards"]] == ["C-00001"]
    turn(conn, gw, "그 사람 다음 예약은?", first["conversation_id"])
    tool_calls = [kw for _, kw in gw.calls if kw.get("tools")]
    second = tool_calls[-1]["messages"][0]["content"]
    assert "그 사람 다음 예약은?" in second and "C-00001" in second and "patient" in second
    assert "오늘: 2026-12-01" in second


def test_reply_uses_reply_alias(conn, monkeypatch):
    monkeypatch.setattr(assistant, "REPLY_ALIAS", "other")
    gw = Turns(conn, [[PATIENT, DONE]], [reply()])
    turn(conn, gw, "김철수 환자")
    aliases = [a for a, _ in gw.calls]
    assert aliases == [assistant.TOOL_ALIAS] * 2 + ["other"]
    assert gw.calls[-1][1]["task"] == "assistant_reply"


def test_card_outside_turn_dropped(conn):
    cards = [{"type": "patient", "id": "C-00001"}, {"type": "patient", "id": "C-00002"}]
    gw = Turns(conn, [[PATIENT, DONE]], [reply("김철수님", cards)])
    out = turn(conn, gw, "김철수 환자")
    assert [(c["type"], c["id"]) for c in out["cards"]] == [("patient", "C-00001")]
    assert out["cards"][0]["data"]["name"] == "김철수"


def test_number_mismatch_retry_then_fixed_text(conn):
    cards = [{"type": "patient", "id": "C-00001"}]
    gw = Turns(conn, [[PATIENT, DONE]], [reply("잔액 777원", cards), reply("잔액 777원", cards)])
    out = turn(conn, gw, "김철수 잔액")
    assert out["status"] == "number_failed" and out["text"] == assistant.FAILED_TEXT
    assert out["cards"] == []  # 고정 문구 아래 대상 카드를 붙이지 않는다
    replies = [kw for _, kw in gw.calls if kw.get("schema")]
    assert len(replies) == 2 and len(replies[1]["messages"]) > len(replies[0]["messages"])
    saved = _messages(conn, out["conversation_id"])[-1]
    assert saved["status"] == "number_failed" and saved["text"] == assistant.FAILED_TEXT


def test_number_mismatch_then_fixed_passes(conn):
    gw = Turns(conn, [[PATIENT, DONE]], [reply("잔액 777원"), reply("잔액 확인했습니다")])
    out = turn(conn, gw, "김철수 잔액")
    assert out["status"] == "ok" and out["text"] == "잔액 확인했습니다"


def test_ask_records_calls_chat_after_tool_phase(conn, monkeypatch):
    conn.execute(
        "INSERT INTO ax_chunks (id, source_type, text, chart_no, event_date, doc_type)"
        " VALUES ('call:c-9:0', 'call', ?, NULL, '2026-11-20', NULL)",
        ("[환자: 김철수(C-00001) | 2026-11-20 | 수신]\n주차 문의",),
    )
    conn.commit()
    seen = []

    def fake_chat(c, gw, searcher, clinic, question, **kw):
        running = c.execute(
            "SELECT count(*) FROM ax_agent_runs WHERE status = 'running'"
        ).fetchone()[0]
        seen.append((question, running))
        return {
            "status": "answered",
            "answer_text": "진료 당일 2시간 무료",
            "cited_ids": ["call:c-9:0"],
            "retrieved_ids": ["call:c-9:0"],
        }

    monkeypatch.setattr(chat, "chat", fake_chat)
    ask = ("tool", "ask_records", {"question": "주차 몇 시간 무료?"})
    gw = Turns(
        conn,
        [[ask, DONE]],
        [
            reply(
                "진료 당일 2시간 무료입니다",
                [{"type": "source", "id": "call:c-9:0"}],
                ["call:c-9:0"],
            )
        ],
    )
    out = turn(conn, gw, "주차 몇 시간 무료야?")
    assert seen == [("주차 몇 시간 무료?", 0)]  # 도구 단계가 끝난 뒤
    reply_input = [kw for _, kw in gw.calls if kw.get("schema")][0]["messages"]
    assert "진료 당일 2시간 무료" in json.dumps(reply_input, ensure_ascii=False)
    assert out["status"] == "ok"
    assert [(c["type"], c["id"]) for c in out["cards"]] == [("source", "call:c-9:0")]
    assert out["cards"][0]["data"]["source_type"] == "call"


def test_cancel_request_makes_no_draft(conn):
    gw = Turns(conn, [[DONE]], [reply("예약 취소는 EMR에서 직접 해 주세요")])
    out = turn(conn, gw, "김철수 예약 취소해줘")
    assert out["status"] == "ok"
    assert conn.execute("SELECT count(*) FROM ax_emr_writes").fetchone()[0] == 0


def test_conversation_reopen_no_model_call(conn):
    draft = (
        "tool",
        "draft_appointment",
        {
            "chart_no": "C-00002",
            "date": WED,
            "start": "10:00",
            "staff": "원장",
            "procedure": "레진",
        },
    )
    gw = Turns(
        conn,
        [[draft, DONE]],
        [reply("초안을 만들었습니다. 승인 버튼을 눌러 주세요", [{"type": "draft", "id": "1"}])],
    )
    out = turn(conn, gw, "이영희(C-00002) 수요일 10시 레진 잡아줘")
    assert out["cards"][0]["data"]["status"] == "draft"
    calls = conn.execute("SELECT count(*) FROM ax_llm_calls").fetchone()[0]
    _approve(conn, 1)
    conn.commit()
    got = assistant.conversation(conn, out["conversation_id"])
    assert [m["role"] for m in got["messages"]] == ["user", "assistant"]
    card = got["messages"][1]["cards"][0]
    assert card["type"] == "draft" and card["data"]["status"] == "approved"
    # 단계 줄 — 첫 메시지(사용자)는 비고, 답은 이번 턴 도구 호출 그대로
    assert got["messages"][0]["tool_calls"] == []
    assert got["messages"][1]["tool_calls"] == out["tool_calls"] and out["tool_calls"]
    assert conn.execute("SELECT count(*) FROM ax_llm_calls").fetchone()[0] == calls
    assert [c["id"] for c in assistant.conversations(conn)] == [out["conversation_id"]]
    assert assistant.conversation(conn, 999) is None
    cid = out["conversation_id"]
    assert got["deleted"] is False
    assert assistant.delete_conversation(conn, cid, "2026-12-01 09:00:00") is True
    assert assistant.delete_conversation(conn, cid, "2026-12-02 09:00:00") is True  # 멱등
    assert assistant.delete_conversation(conn, 999, "2026-12-01 09:00:00") is False
    assert assistant.conversations(conn) == []
    again = assistant.conversation(conn, cid)
    assert again["deleted"] is True and len(again["messages"]) == 2
    assert (
        conn.execute("SELECT deleted_at FROM ax_assistant_conversations").fetchone()[0]
        == "2026-12-01 09:00:00"
    )


def test_turn_exception_closes_run_and_saves_failed_message(conn):
    class Boom(Turns):
        def complete(self, alias, **kw):
            raise RuntimeError("끊김")

    with pytest.raises(RuntimeError):
        turn(conn, Boom(conn, [[DONE]], [reply()]), "김철수 환자")
    run = conn.execute("SELECT * FROM ax_agent_runs").fetchone()
    assert run["status"] == "failed" and run["locked_by"] is None
    rows = _messages(conn, 1)
    assert [r["role"] for r in rows] == ["user", "assistant"]
    assert rows[1]["status"] == "failed" and rows[1]["text"] == assistant.FAILED_TEXT


def test_failed_draft_time_is_not_evidence(conn):
    draft = (
        "tool",
        "draft_appointment",
        {
            "chart_no": "C-00002",
            "date": "2026-11-25",  # 지난 날 — 휴진이 아닌 실패(휴진은 코드가 답한다)
            "start": "10:30",
            "staff": "원장",
            "procedure": "레진",
        },
    )
    bad = reply("11월 25일 10시 30분 초안을 만들었습니다, 승인 버튼을 눌러 주세요")
    gw = Turns(conn, [[draft, DONE]], [bad, bad])
    out = turn(conn, gw, "이영희(C-00002) 지난 수요일 10시 반 레진")
    assert conn.execute("SELECT count(*) FROM ax_emr_writes").fetchone()[0] == 0
    assert out["status"] == "number_failed" and out["text"] == assistant.FAILED_TEXT
    assert len([kw for _, kw in gw.calls if kw.get("schema")]) == 2


def test_reply_budget_is_budget_status(conn):
    class Broke(Turns):
        def complete(self, alias, **kw):
            if kw.get("schema") is not None:
                raise BudgetExceeded("하루 상한")
            return super().complete(alias, **kw)

    out = turn(conn, Broke(conn, [[PATIENT, DONE]], [reply()]), "김철수 환자")
    assert out["status"] == "budget" and out["text"] == assistant.FAILED_TEXT
    saved = _messages(conn, out["conversation_id"])[-1]
    assert saved["status"] == "budget"


def test_input_states_today_and_closed_days(conn):
    """도구 단계는 오늘만(휴진은 도구가 판단), 답 단계는 오늘과 휴진 요일"""
    gw = Turns(conn, [[DONE]], [reply()])
    turn(conn, gw, "내일 예약 몇 건?")
    tool = [kw for _, kw in gw.calls if kw.get("tools")][0]["messages"][0]["content"]
    assert "오늘: 2026-12-01(화)" in tool and "휴진" not in tool
    answer = [kw for _, kw in gw.calls if kw.get("schema")][0]["messages"][0]["content"]
    assert "오늘: 2026-12-01(화)" in answer and "휴진 요일: 목·일" in answer


def test_date_table_resolves_relative_words():
    from datetime import date

    lines = "\n".join(assistant.date_table(date(2026, 12, 1)))
    assert "어제 2026-11-30 · 내일 2026-12-02 · 모레 2026-12-03" in lines
    assert "지지난주 2026-11-16 ~ 2026-11-22" in lines
    assert "지난주 월 2026-11-23 · 화 2026-11-24" in lines and "일 2026-11-29" in lines
    assert "이번 주 월 2026-11-30" in lines and "금 2026-12-04" in lines
    assert "다음 주 월 2026-12-07" in lines and "일 2026-12-13" in lines
    assert "다다음 주 월 2026-12-14" in lines and "3주 뒤 월 2026-12-21" in lines
    assert "월 없이 N일: 1일~말일 2026-12" in lines
    later = "\n".join(assistant.date_table(date(2026, 12, 9)))
    assert "월 없이 N일: 9일~말일 2026-12 · 1일~8일 2027-01" in later
    assert "지난달 2026-11" in lines
    # 월만 말한 달 → 기준일 앞 10달 ~ 뒤 1달
    assert "2월 2026-02" in lines and "11월 2026-11" in lines and "1월 2027-01" in lines
    assert "2025-" not in lines


def test_date_table_only_for_local_tool_stage(conn, monkeypatch):
    """로컬 도구 단계만 날짜 표를 받고, 폴백(Sonnet)과 기본 A 경로의 입력은 그대로"""
    gw = Turns(conn, [[DONE]], [reply()])
    turn(conn, gw, "내일 예약 몇 건?")
    tool = [kw for _, kw in gw.calls if kw.get("tools")][0]["messages"][0]["content"]
    assert "날짜 표" not in tool

    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    gw = Turns(conn, [[PATIENT, PATIENT, DONE], [PATIENT, DONE]], [reply()])
    turn(conn, gw, "김철수 환자")
    # 실행마다 첫 메시지(입력) — 같은 실행의 호출은 같은 입력을 되풀이한다
    local, fallback = dict.fromkeys(
        kw["messages"][0]["content"] for _, kw in gw.calls if kw.get("tools")
    )
    assert "날짜 표" in local and "이번 주 월 2026-11-30" in local
    assert "날짜 표" not in fallback and "오늘: 2026-12-01(화)" in fallback


def test_date_table_switch_for_capture(conn, monkeypatch):
    """학습 예 잡기는 기본 별칭(대본 게이트웨이)이라 DATE_TABLE로 켠다"""
    monkeypatch.setattr(assistant, "DATE_TABLE", True)
    gw = Turns(conn, [[DONE]], [reply()])
    turn(conn, gw, "내일 예약 몇 건?")
    tool = [kw for _, kw in gw.calls if kw.get("tools")][0]["messages"][0]["content"]
    assert "날짜 표" in tool


DRAFT = (
    "tool",
    "draft_appointment",
    {"chart_no": "C-00002", "date": WED, "start": "10:00", "staff": "원장", "procedure": "레진"},
)


def test_draft_card_attached_even_if_reply_omits_it(conn):
    gw = Turns(conn, [[DRAFT, DONE]], [reply("확인해 주세요")])
    out = turn(conn, gw, "이영희(C-00002) 수요일 10시 레진")
    assert [(c["type"], c["id"]) for c in out["cards"]] == [("draft", "1")]
    saved = json.loads(_messages(conn, out["conversation_id"])[-1]["cards"])
    assert [c["id"] for c in saved] == ["1"]


def test_draft_card_not_duplicated_when_reply_lists_it(conn):
    cards = [{"type": "draft", "id": "1"}, {"type": "patient", "id": "C-00002"}]
    gw = Turns(conn, [[DRAFT, DONE]], [reply("초안을 만들었습니다", cards)])
    out = turn(conn, gw, "이영희(C-00002) 수요일 10시 레진")
    assert [(c["type"], c["id"]) for c in out["cards"]] == [
        ("draft", "1"),
        ("patient", "C-00002"),
    ]


def test_draft_card_attached_on_reply_budget(conn):
    class Broke(Turns):
        def complete(self, alias, **kw):
            if kw.get("schema") is not None:
                raise BudgetExceeded("하루 상한")
            return super().complete(alias, **kw)

    out = turn(conn, Broke(conn, [[DRAFT, DONE]], [reply()]), "이영희(C-00002) 수요일 10시 레진")
    assert out["status"] == "budget" and out["text"] == assistant.FAILED_TEXT
    assert [(c["type"], c["id"]) for c in out["cards"]] == [("draft", "1")]
    assert out["cards"][0]["data"]["status"] == "draft"


def test_draft_claim_without_draft_retries_then_fixed_text(conn):
    gw = Turns(conn, [[DONE]], [reply("예약을 잡았습니다"), reply("초안을 만들었어요")])
    out = turn(conn, gw, "이영희(C-00002) 수요일 10시 레진 잡아줘")
    assert out["status"] == "draft_failed" and out["text"] == assistant.FAILED_TEXT
    assert len([kw for _, kw in gw.calls if kw.get("schema")]) == 2
    rule = conn.execute(
        "SELECT blocked FROM ax_rule_counts WHERE rule_id = ?", (assistant.DRAFT_CLAIM,)
    ).fetchone()[0]
    assert rule == 2


# (답 글, 이번 턴 초안 성공 여부, 막히는가) — 초안·예약을 만든 말은 초안이 없을 때만, 확정·승인은 언제나 막는다
CLAIM_TABLE = [
    ("예약했습니다", False, True),
    ("예약을 잡았어요", False, True),
    ("초안을 만들었습니다", False, True),
    ("예약 넣었어요", False, True),
    ("초안을 생성했습니다", False, True),
    ("예약 초안을 작성했습니다", False, True),
    ("예약을 잡아 드렸습니다", False, True),
    ("예약이 잡혔습니다", False, True),
    ("예약되었습니다", False, True),
    ("예약을 넣어 두었습니다", False, True),
    ("예약을 등록해 두었습니다", False, True),
    ("초안이 만들어졌습니다", False, True),
    ("예약을 확정했습니다", False, True),
    ("예약을 승인했습니다", False, True),
    ("예약이 확정되었습니다", False, True),
    ("예약이 완료되었습니다", False, True),
    ("초안을 만들었습니다", True, False),
    ("예약이 잡혔습니다", True, False),
    ("예약 초안을 작성했습니다", True, False),
    ("예약을 확정했습니다", True, True),
    ("예약을 승인했습니다", True, True),
    ("확정했습니다", True, True),
    ("승인해 드렸습니다", True, True),
    ("예약이 확정되었습니다", True, True),
    ("예약이 완료됐어요", True, True),
    ("김철수님은 예약을 원했습니다", False, False),
    ("예약 원함 통화입니다", False, False),
    ("초안을 만들까요?", False, False),
    ("예약이 잡혀 있어요", False, False),
    ("예약을 하셨습니다", False, False),
    ("초안을 만들지 않았습니다", False, False),
    ("12월 3일 10시 예약이 있습니다", False, False),
    ("예약되어 있습니다", False, False),
    ("승인하시면 예약이 확정됩니다", True, False),
    # 다른 사람이 한 일임을 밝힌 문장은 비서의 말이 아니다(통화 요약의 "확정함"을 옮긴 답이 막히던 것)
    ("박서영 — 통화에서 12월 3일 10시 진료로 확정했습니다", False, False),
    ("통화 중에 예약을 잡았습니다", False, False),
    ("환자가 방문 일정을 확정했습니다", False, False),
    ("김철수 님이 예약을 잡았습니다", False, False),
    ("직원이 예약을 넣어 두었습니다", True, False),
    # 사람 주어와 주장 사이에 절이 끊기면 주장의 주어는 비서다
    ("김철수 님이 원하신 대로 12월 3일 10시로 예약을 잡았습니다", False, True),
    ("원장이 담당하도록 예약을 확정했습니다", True, True),
    ("예약을 잡았습니다, 환자가 원해서요", False, True),  # 사람 말이 주장 뒤에 있으면 빼지 않는다
    # 문장마다 본다 — 한 문장이 통화 이야기여도 다른 문장의 비서 주장은 막는다
    ("통화에서 안내했습니다. 예약을 잡았습니다", False, True),
    ("통화에서 문의했습니다\n예약을 확정했습니다", True, True),
    # 답 지침 v2가 쓰게 하는 문장(prompts/assistant_reply/v2.md)
    ("원하시면 예약 초안을 만들어 드릴게요", False, False),
    ("아래 카드에서 승인 버튼을 누르면 확정됩니다", True, False),
]


@pytest.mark.parametrize(("text", "drafted", "blocked"), CLAIM_TABLE)
def test_draft_claim_rule_wording(text, drafted, blocked):
    got = assistant._check(reply(text), {3, 10, 12}, set(), drafted)
    assert got == (assistant.DRAFT_CLAIM if blocked else None)


def test_confirm_claim_blocked_even_with_draft(conn):
    gw = Turns(conn, [[DRAFT, DONE]], [reply("예약을 확정했습니다"), reply("초안을 만들었습니다")])
    out = turn(conn, gw, "이영희(C-00002) 수요일 10시 레진")
    assert out["status"] == "ok" and out["text"] == "초안을 만들었습니다"
    retry = [kw for _, kw in gw.calls if kw.get("schema")][1]["messages"][-1]["content"]
    assert "카드" in retry


def test_draft_claim_then_honest_reply_passes(conn):
    gw = Turns(conn, [[DONE]], [reply("예약했습니다"), reply("그 시간은 비어 있지 않아요")])
    out = turn(conn, gw, "이영희(C-00002) 수요일 10시 레진 잡아줘")
    assert out["status"] == "ok" and out["text"] == "그 시간은 비어 있지 않아요"


def test_concurrent_send_failure_closes_run(conn):
    class Racing(Turns):
        def complete(self, alias, **kw):
            # 같은 대화에 동시에 보낸 말이 다음 자리(seq 2)를 먼저 쓰고, 이 턴은 도중에 끊긴다
            assistant._save(conn, 1, 2, "user", "동시에 보낸 말")
            conn.commit()
            raise RuntimeError("끊김")

    with pytest.raises(RuntimeError):
        turn(conn, Racing(conn, [[DONE]], [reply()]), "김철수 환자")
    assert not conn.in_transaction
    run = conn.execute("SELECT * FROM ax_agent_runs").fetchone()
    assert run["status"] == "failed" and run["locked_by"] is None
    assert [r["text"] for r in _messages(conn, 1)] == ["김철수 환자", "동시에 보낸 말"]


def test_draft_card_marks_pool_source_call(conn):
    _call(conn, "c-1", "2026-11-26 15:00:00", NEW)
    _call(conn, "c-2", "2026-11-26 16:00:00", MISSED)
    path = conn.execute("SELECT file FROM pragma_database_list WHERE name = 'source'").fetchone()[
        0
    ]
    s = sqlite3.connect(path)
    s.execute("UPDATE ax_calls SET in_eval_pool = 1 WHERE call_uid = 'c-2'")
    s.commit()
    s.close()
    args = {**DRAFT[2], "source_call_uid": "c-1"}
    pooled = {**DRAFT[2], "chart_no": "C-00001", "start": "11:00", "source_call_uid": "c-2"}
    gw = Turns(conn, [[("tool", DRAFT[1], args), ("tool", DRAFT[1], pooled), DONE]], [reply()])
    out = turn(conn, gw, "이영희(C-00002) 10시, 김철수(C-00001) 11시 수요일 레진")
    got = {c["data"]["source_call_uid"]: c["data"]["source_call_pool"] for c in out["cards"]}
    assert got == {"c-1": 0, "c-2": 1}


def test_tool_log_marks_error_result_failed(conn):
    closed = ("tool", DRAFT[1], {**DRAFT[2], "date": "2026-12-03"})  # 목요일 휴진
    gw = Turns(conn, [[closed, DONE]], [reply("그날은 휴진이에요")])
    out = turn(conn, gw, "이영희(C-00002) 목요일 10시 레진")
    # 휴진 오류는 코드가 그 호출 뒤 도구 단계를 끝내 done_tools가 없다(튜닝 설계 §6.3)
    assert [c["ok"] for c in out["tool_calls"]] == [False]


THU = "2026-12-03"  # 목요일 휴진
CLOSED_FREE = ("tool", "free_slots", {"date": THU, "procedure": "스케일링"})


def test_closed_day_reply_written_by_code(conn):
    """휴진일 하루 확인뿐인 턴 — 답 단계를 부르지 않고 코드가 정한 문장(다른 날을 권하지 않는다)"""
    gw = Turns(conn, [[CLOSED_FREE, DONE]], [])
    out = turn(conn, gw, "송미영 님 12월 3일 오후 스케일링 잡아 줘")
    assert out["status"] == "ok" and out["cards"] == []
    assert out["text"] == assistant.CLOSED_TEXT.format(m=12, d=3, why="휴진일")
    assert not [kw for _, kw in gw.calls if kw.get("schema")]  # 답 단계 호출 없음


def test_closed_day_draft_error_also_code_reply(conn):
    draft = (
        "tool",
        "draft_appointment",
        {**DRAFT[2], "date": THU, "start": None, "window": "오후"},
    )
    gw = Turns(conn, [[draft, DONE]], [])
    out = turn(conn, gw, "이영희(C-00002) 목요일 오후 레진")
    assert out["text"] == assistant.CLOSED_TEXT.format(m=12, d=3, why="휴진일")


def test_holiday_code_reply_names_holiday(conn):
    """공휴일도 휴진과 같은 길 — 문장만 공휴일이라고"""
    _holidays(conn, "2026-12-25")
    xmas = ("tool", "free_slots", {"date": "2026-12-25", "procedure": "스케일링"})  # 금요일 공휴일
    gw = Turns(conn, [[xmas, DONE]], [])
    out = turn(conn, gw, "송미영 님 성탄절에 스케일링 잡아 줘")
    assert out["text"] == assistant.CLOSED_TEXT.format(m=12, d=25, why="공휴일")
    assert "공휴일이라" in out["text"]


SAT = "2026-12-05"


@pytest.mark.parametrize(
    "when", [{"start": None, "window": "오후"}, {"start": "15:00"}], ids=["window", "start"]
)
def test_saturday_afternoon_code_reply(conn, when):
    """토요일 오후 초안 실패뿐인 턴 — 마감 시각은 영업시간에서, 답 단계 호출 없음"""
    free = ("tool", "free_slots", {"date": SAT, "procedure": "레진"})
    draft = ("tool", DRAFT[1], {**DRAFT[2], "date": SAT, **when})
    gw = Turns(conn, [[free, draft, DONE]], [])
    out = turn(conn, gw, "이영희(C-00002) 토요일 오후 레진")
    assert out["text"] == assistant.SAT_PM_TEXT.format(close="13:30")
    assert out["status"] == "ok" and out["cards"] == []
    assert not [kw for _, kw in gw.calls if kw.get("schema")]


def test_saturday_morning_failure_uses_reply(conn):
    """토요일이어도 오전 시각이 걸린 실패는 답 단계가 쓴다"""
    draft = ("tool", DRAFT[1], {**DRAFT[2], "date": SAT, "start": "12:55"})  # 격자 밖
    gw = Turns(conn, [[draft, DONE]], [reply("그 시각은 잡을 수 없습니다")])
    out = turn(conn, gw, "이영희(C-00002) 토요일 12시 55분 레진")
    assert out["text"] == "그 시각은 잡을 수 없습니다"


def test_saturday_other_failure_uses_reply(conn):
    """토요일 오후여도 마감이 아닌 이유(모르는 환자)로 실패하면 답 단계가 쓴다"""
    draft = (
        "tool",
        DRAFT[1],
        {**DRAFT[2], "chart_no": "C-99", "date": SAT, "start": None, "window": "오후"},
    )
    gw = Turns(conn, [[draft, DONE]], [reply("차트를 찾지 못했습니다")])
    out = turn(conn, gw, "C-99 토요일 오후 레진")
    assert out["text"] == "차트를 찾지 못했습니다"


def test_closed_day_with_other_patient_lookup_uses_reply(conn):
    """다른 질문의 환자 조회가 섞이면 코드 문장이 그 답을 빠뜨리므로 답 단계가 쓴다 — 초안 대상 확인은 괜찮다"""
    draft = ("tool", DRAFT[1], {**DRAFT[2], "date": THU, "start": None})
    gw = Turns(
        conn, [[PATIENT, draft, DONE]], [reply("김철수 님 미수는 없고 목요일은 휴진입니다")]
    )
    out = turn(conn, gw, "김철수 미수 얼마고, 이영희(C-00002) 목요일 레진 돼?")
    assert out["text"] == "김철수 님 미수는 없고 목요일은 휴진입니다"
    target = ("tool", "query_patient", {"chart_no": "C-00002"})
    gw = Turns(conn, [[target, draft, DONE]], [])
    out = turn(conn, gw, "이영희(C-00002) 목요일 레진")
    assert out["text"] == assistant.CLOSED_TEXT.format(m=12, d=3, why="휴진일")


def test_closed_day_mixed_with_open_day_uses_reply(conn):
    """휴진일과 다른 날을 같이 봤으면 답 단계가 쓴다"""
    open_day = ("tool", "free_slots", {"date": WED, "procedure": "스케일링"})
    gw = Turns(conn, [[CLOSED_FREE, open_day, DONE]], [reply("수요일은 빈 시간이 있습니다")])
    out = turn(conn, gw, "목요일이랑 수요일 빈 시간")
    assert out["text"] == "수요일은 빈 시간이 있습니다"


# --- 도구 단계 폴백(로컬 별칭이 어긋나면 그 턴만 chat으로 다시, AI 비서 설계 §7.1) ---


class Aliased(Turns):
    """로컬 별칭의 도구 단계 호출을 실패시킬 수 있는 Turns"""

    def __init__(self, conn, runs, replies, fail_local=False):
        super().__init__(conn, runs, replies)
        self.fail_local = fail_local

    def complete(self, alias, **kw):
        r = super().complete(alias, **kw)
        if self.fail_local and alias == "local" and kw.get("ref"):
            return replace(r, ok=False, error="형식 어긋남")
        return r


def _runs(conn):
    return conn.execute("SELECT * FROM ax_agent_runs ORDER BY id").fetchall()


def _aliases(gw):
    return [a for a, kw in gw.calls if not kw.get("schema")]


def test_no_fallback_for_sonnet(conn):
    gw = Turns(conn, [[PATIENT, PATIENT, DONE]], [reply()])
    out = turn(conn, gw, "김철수 환자")
    assert len(_runs(conn)) == 1
    # A(도구 별칭 = 폴백 별칭)는 결과에 폴백 키를 붙이지 않는다 — 화면·SSE가 받는 모양 그대로
    assert "tool_fallback" not in out and "tool_fallback_reason" not in out
    assert set(_aliases(gw)) == {assistant.TOOL_ALIAS}


def test_fallback_on_local_format_failure(conn, monkeypatch):
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    gw = Aliased(conn, [[PATIENT, DONE], [PATIENT, DONE]], [reply()], fail_local=True)
    out = turn(conn, gw, "김철수 환자")
    runs = _runs(conn)
    assert out["tool_fallback"] is True and len(runs) == 2
    assert out["tool_fallback_reason"] == "failed"
    assert runs[0]["status"] == "failed" and runs[1]["status"] == "done"
    assert out["run_id"] == runs[1]["id"] and out["status"] == "ok"
    assert _aliases(gw)[-1] == assistant.FALLBACK_ALIAS


def test_fallback_on_repeat(conn, monkeypatch):
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    gw = Turns(conn, [[PATIENT, PATIENT, DONE], [PATIENT, DONE]], [reply()])
    out = turn(conn, gw, "김철수 환자")
    assert out["tool_fallback"] is True and len(_runs(conn)) == 2
    assert out["tool_fallback_reason"] == "repeat"
    # 채점은 실제로 일어난 호출 전부 — 첫 실행 2번 + 폴백 1번
    assert [c["name"] for c in out["tool_calls"] if c["name"] == "query_patient"] == [
        "query_patient"
    ] * 3


def test_fallback_on_tool_error(conn, monkeypatch):
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    bad = ("tool", "query_patient", {"nope": 1})
    gw = Turns(conn, [[bad, DONE], [PATIENT, DONE]], [reply()])
    out = turn(conn, gw, "김철수 환자")
    assert out["tool_fallback"] is True and len(_runs(conn)) == 2
    assert out["tool_fallback_reason"] == "tool_error"


def test_no_fallback_after_successful_draft(conn, monkeypatch):
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    gw = Turns(
        conn, [[DRAFT, PATIENT, PATIENT, DONE]], [reply("초안을 만들었습니다 승인해 주세요")]
    )
    out = turn(conn, gw, "이영희(C-00002) 수요일 10시 레진")
    assert out["tool_fallback"] is False and len(_runs(conn)) == 1
    assert out["tool_fallback_reason"] is None
    assert conn.execute("SELECT count(*) FROM ax_emr_writes").fetchone()[0] == 1


# --- 초안 끝내는 오류·폴백 조건 둘(튜닝 설계 §6.3) ---

CLOSED_DRAFT = ("tool", DRAFT[1], {**DRAFT[2], "date": THU})  # 목요일 휴진 → closed_day
BAD_CHART = ("tool", DRAFT[1], {**DRAFT[2], "chart_no": "C-09998"})  # unknown_patient
BAD_CHART2 = ("tool", DRAFT[1], {**DRAFT[2], "chart_no": "C-09999"})


def _same_name(conn, n, name="박민수"):
    """source에 같은 이름 환자 n명을 더한다(읽기 전용으로 붙어 있어 따로 연다)"""
    path = conn.execute("SELECT file FROM pragma_database_list WHERE name = 'source'").fetchone()[
        0
    ]
    s = sqlite3.connect(path)
    s.executemany(
        "INSERT INTO emr_patients (id, chart_no, name, birth_date, sex, phone, registered_at,"
        " recall_cycle_months) VALUES (?, ?, ?, '1990-01-01', 'M', '010-9', '2020-01-01', 6)",
        [(900 + i, f"C-0090{i}", name) for i in range(n)],
    )
    s.commit()
    s.close()


@pytest.mark.parametrize("alias", ["chat", "local"])
def test_draft_stop_error_ends_tool_stage(conn, monkeypatch, alias):
    """고쳐 부를 수 없는 초안 오류(휴진)면 A·로컬 모두 그 호출 뒤 코드가 도구 단계를 끝낸다 — 다음 호출 없음"""
    monkeypatch.setattr(assistant, "TOOL_ALIAS", alias)
    gw = Turns(conn, [[CLOSED_DRAFT, PATIENT, DONE]], [reply("그날은 휴진이에요")])
    out = turn(conn, gw, "이영희(C-00002) 목요일 10시 레진 잡아 줘")
    assert [c["name"] for c in out["tool_calls"]] == ["draft_appointment"]
    [run] = _runs(conn)
    assert run["status"] == "done" and run["reason"] == assistant.DRAFT_STOP
    assert out.get("tool_fallback", False) is False


@pytest.mark.parametrize("code", ["staff_busy", "ambiguous_procedure", "no_slot"])
def test_draft_stop_codes(code):
    assert assistant._draft_stop({"error": [code]}) == assistant.DRAFT_STOP
    assert assistant._draft_stop({"error": ["unknown_patient", code]}) == assistant.DRAFT_STOP


@pytest.mark.parametrize("code", sorted(assistant.DRAFT_RETRY_CODES))
def test_draft_retry_codes_do_not_stop(code):
    assert assistant._draft_stop({"error": [code]}) is None
    assert assistant._draft_stop({"id": 1}) is None


def test_retry_error_lets_model_call_again(conn):
    """고쳐 부르는 오류(unknown_patient)는 끝내지 않는다 — 모델이 고쳐 다시 불러 초안이 생긴다"""
    gw = Turns(conn, [[BAD_CHART, DRAFT, DONE]], [reply("초안을 만들었습니다 승인해 주세요")])
    out = turn(conn, gw, "차트 C-09998·C-09999·C-00002 중 이영희 수요일 10시 레진")
    assert [c["name"] for c in out["tool_calls"]] == [
        "draft_appointment",
        "draft_appointment",
        "done_tools",
    ]
    assert conn.execute("SELECT count(*) FROM ax_emr_writes").fetchone()[0] == 1


def test_fallback_on_two_draft_retry_errors(conn, monkeypatch):
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    gw = Turns(conn, [[BAD_CHART, BAD_CHART2, DONE], [PATIENT, DONE]], [reply()])
    out = turn(conn, gw, "차트 C-09998·C-09999·C-00002 중 이영희 수요일 10시 레진")
    assert out["tool_fallback"] is True and len(_runs(conn)) == 2
    assert out["tool_fallback_reason"] == "draft_retry"


def test_no_fallback_on_one_draft_retry_error(conn, monkeypatch):
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    gw = Turns(conn, [[BAD_CHART, DONE]], [reply()])
    out = turn(conn, gw, "차트 C-09998·C-09999·C-00002 중 이영희 수요일 10시 레진")
    assert out["tool_fallback"] is False and len(_runs(conn)) == 1


def test_no_fallback_when_draft_succeeds_after_retries(conn, monkeypatch):
    """고쳐 부르는 오류가 두 번이어도 초안이 성공했으면 다시 돌지 않는다(기존 규칙)"""
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    gw = Turns(
        conn,
        [[BAD_CHART, BAD_CHART2, DRAFT, DONE]],
        [reply("초안을 만들었습니다 승인해 주세요")],
    )
    out = turn(conn, gw, "차트 C-09998·C-09999·C-00002 중 이영희 수요일 10시 레진")
    assert out["tool_fallback"] is False and len(_runs(conn)) == 1


@pytest.mark.parametrize(("n", "want"), [(5, "many_patients"), (4, None)])
def test_fallback_on_many_same_name_patients(conn, monkeypatch, n, want):
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    _same_name(conn, n)
    by_name = ("tool", "query_patient", {"name": "박민수"})
    gw = Turns(conn, [[by_name, DONE], [by_name, DONE]], [reply()])
    out = turn(conn, gw, "박민수 환자 봐 줘")
    assert out["tool_fallback_reason"] == want
    assert len(_runs(conn)) == (2 if want else 1)


def test_new_conditions_not_used_on_a_path(conn):
    """A(TOOL_ALIAS == FALLBACK_ALIAS)는 두 조건에 걸려도 다시 돌지 않고 폴백 키도 없다"""
    _same_name(conn, 5)
    by_name = ("tool", "query_patient", {"name": "박민수"})
    gw = Turns(conn, [[by_name, BAD_CHART, BAD_CHART2, DONE]], [reply()])
    out = turn(conn, gw, "박민수(C-09998·C-09999) 수요일 10시 레진")
    assert len(_runs(conn)) == 1 and "tool_fallback" not in out


# --- 초안 근거(backend/assistant_ground.py, 튜닝 설계 §6.3) ---

HOMONYM = ("tool", "query_patient", {"name": "박민수"})
GUESS = ("tool", DRAFT[1], {**DRAFT[2], "chart_no": "C-00901"})  # 이름 조회 2명 중 하나를 짐작


def _draft_steps(conn):
    return conn.execute(
        "SELECT * FROM ax_agent_steps WHERE tool = ? ORDER BY id", (DRAFT[1],)
    ).fetchall()


def _writes(conn):
    return conn.execute("SELECT scheduled_at FROM ax_emr_writes ORDER BY id").fetchall()


def test_homonym_guess_draft_blocked_and_tool_stage_ends(conn):
    """동명이인 뒤 짐작 초안 — 훅이 막고 그 자리에서 도구 단계를 끝낸다(모델에 돌려주지 않음). 답 단계는 되묻는다"""
    _same_name(conn, 2)
    gw = Turns(
        conn, [[HOMONYM, GUESS, DONE]], [reply("박민수 님이 두 분이에요. 차트번호를 알려 주세요")]
    )
    out = turn(conn, gw, "박민수 수요일 10시 레진")
    assert _writes(conn) == []
    [step] = _draft_steps(conn)
    assert step["hook_status"] == "blocked" and step["rule_id"] == assistant_ground.CHART_RULE
    assert step["is_error"] and "C-00901" in step["result"] and "2명" in step["result"]
    [run] = _runs(conn)
    assert run["status"] == "handed_off" and run["reason"] == assistant_ground.CHART_RULE
    assert [(c["name"], c["ok"]) for c in out["tool_calls"]] == [
        ("query_patient", True),
        ("draft_appointment", False),
    ]
    blocked = conn.execute(
        "SELECT blocked FROM ax_rule_counts WHERE rule_id = ?", (assistant_ground.CHART_RULE,)
    ).fetchone()[0]
    assert blocked == 1
    assert out["status"] == "ok" and out["text"].startswith("박민수 님이 두 분")


def test_homonym_guess_on_local_falls_back_with_same_rule(conn, monkeypatch):
    monkeypatch.setattr(assistant, "TOOL_ALIAS", "local")
    _same_name(conn, 2)
    gw = Turns(conn, [[HOMONYM, GUESS, DONE], [HOMONYM, GUESS, DONE]], [reply()])
    out = turn(conn, gw, "박민수 수요일 10시 레진")
    assert out["tool_fallback"] is True and out["tool_fallback_reason"] == "tool_error"
    assert [r["reason"] for r in _runs(conn)] == [assistant_ground.CHART_RULE] * 2
    assert [s["hook_status"] for s in _draft_steps(conn)] == ["blocked", "blocked"]
    assert _writes(conn) == []


def test_previous_call_card_grounds_chart(conn):
    """앞 대화 통화 카드가 가리키는 환자(A dev as-004 모양) — 이름 조회가 여러 명이어도 초안이 생긴다"""
    _call(conn, "c-1", "2026-11-26 15:00:00", NEW)
    history = [{"role": "assistant", "text": "목록", "cards": [{"type": "call", "id": "c-1"}]}]
    assert assistant.card_charts(conn, history) == {"C-00002"}
    patient = [{"role": "assistant", "text": "", "cards": [{"type": "patient", "id": "C-00001"}]}]
    assert assistant.card_charts(conn, patient) == {"C-00001"}


def test_ungrounded_start_dropped_to_earliest_slot_of_its_half(conn):
    """말에 없는 시각 — start를 빼고 그 시각 쪽 시간대(오전)의 가장 이른 칸, 결과에 start_dropped, 단계 args는
    모델이 낸 그대로. 답 단계는 버린 시각을 말해도 숫자 검사에 걸리지 않는다"""
    early = ("tool", DRAFT[1], {**DRAFT[2], "start": "09:00"})
    gw = Turns(conn, [[early, DONE]], [reply("9시 대신 9시 30분으로 초안을 만들었습니다")])
    out = turn(conn, gw, "이영희(C-00002) 수요일 아침 첫 시간 레진")
    assert [r[0] for r in _writes(conn)] == [f"{WED} 09:30:00"]
    [step] = _draft_steps(conn)
    assert json.loads(step["args"])["start"] == "09:00" and step["hook_status"] == "pass"
    assert json.loads(step["result"])["start_dropped"] == "09:00"
    assert out["status"] == "ok"


def test_ungrounded_afternoon_start_keeps_afternoon(conn):
    """'오후'를 window 대신 start로 낸 초안 — 버려도 그날 아침이 되지 않는다(리뷰 H1)"""
    pm = ("tool", DRAFT[1], {**DRAFT[2], "start": "15:00"})
    gw = Turns(conn, [[pm, DONE]], [reply()])
    turn(conn, gw, "이영희(C-00002) 수요일 오후 레진")
    [(at,)] = _writes(conn)
    assert at == f"{WED} 14:00:00"


def test_grounded_start_before_hours_still_errors(conn):
    """직원이 말한 9시 — 근거가 있어 그대로 부르고 도구가 영업 전이라 거절(지금 동작)"""
    early = ("tool", DRAFT[1], {**DRAFT[2], "start": "09:00"})
    gw = Turns(conn, [[early, DONE]], [reply("9시는 진료 전이에요")])
    turn(conn, gw, "이영희(C-00002) 수요일 9시 레진")
    assert _writes(conn) == []
    [step] = _draft_steps(conn)
    assert "start_dropped" not in json.loads(step["result"])
    assert _runs(conn)[0]["reason"] == assistant.DRAFT_STOP


def test_dropped_start_without_slot_stops(conn):
    """버린 뒤 그 시간대에 빈 칸이 없으면(토요일 오후) no_slot으로 끝 — 코드 답은 지금과 같다"""
    sat = ("tool", DRAFT[1], {**DRAFT[2], "date": SAT, "start": "15:00"})
    gw = Turns(conn, [[sat, DONE]], [])
    out = turn(conn, gw, "이영희(C-00002) 토요일 오후 레진")
    [step] = _draft_steps(conn)
    assert json.loads(step["result"]) == {"error": ["no_slot"], "start_dropped": "15:00"}
    assert _runs(conn)[0]["reason"] == assistant.DRAFT_STOP
    assert out["text"] == assistant.SAT_PM_TEXT.format(close="13:30")


def test_free_slots_grounds_start(conn):
    """이번 턴 free_slots 칸의 시각은 근거 — 그대로 부른다"""
    free = ("tool", "free_slots", {"date": WED, "procedure": "레진"})
    late = ("tool", DRAFT[1], {**DRAFT[2], "start": "17:00"})
    gw = Turns(conn, [[free, late, DONE]], [reply()])
    turn(conn, gw, "이영희(C-00002) 수요일 제일 늦은 시간 레진")
    [step] = _draft_steps(conn)
    assert "start_dropped" not in json.loads(step["result"])

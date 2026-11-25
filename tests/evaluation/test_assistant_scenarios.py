"""AI 비서 시나리오 평가셋 정답(evaluation/assistant_scenarios.py, AI 비서 설계 §7·§7.1).
정답 계산은 emr_bridge 테스트의 손으로 만든 source로, 구성·분할 격리는 커밋한 JSON으로 본다."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import json
import sqlite3
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from backend import assistant_tools, emr_bridge
from evaluation import assistant_scenarios as sc
from generator import verify
from generator.paths import output_paths
from tests.backend.test_emr_bridge import (
    CLINIC,
    HYGIENIST,
    MISSED,
    NEW,
    SCALING,
    WED,
    _src_add,
    conn,
    src,
)

SCENARIOS = output_paths()["assistant_scenarios"]


def _scenarios():
    return json.loads(SCENARIOS.read_text(encoding="utf-8"))


def _busy_hygienist(conn):
    """WED 위생사 14:00·18:00을 막는다 — 오후 빈 시작은 14:30~17:30"""
    _src_add(
        conn,
        (MISSED, HYGIENIST, f"{WED} 14:00:00", "hygiene", SCALING, 1),
        (MISSED, HYGIENIST, f"{WED} 18:00:00", "hygiene", SCALING, 2),
    )


def test_gold_booking_matches_free_slots(conn):
    _busy_hygienist(conn)
    end = sc.booking_end(conn, CLINIC, "C-00002", WED, "스케일링", ("pm",))
    free = {
        s["start"] for s in emr_bridge.free_slots(conn, CLINIC, date.fromisoformat(WED), SCALING)
    }
    lo, hi = end["draft"]["start_range"]
    assert {lo, hi} <= free
    assert (lo, hi) == ("14:30", "17:30")
    assert end["draft"] == {
        "chart_no": "C-00002",
        "date": WED,
        "start_range": ["14:30", "17:30"],
        "staff_role": "hygienist",
    }
    assert sc.booking_end(conn, CLINIC, "C-00002", WED, "치석 제거", ("am", "earliest"))["draft"][
        "start_range"
    ] == ["09:30", "09:30"]


def test_gold_booking_rejects_taken_or_same_day(conn):
    _busy_hygienist(conn)
    with pytest.raises(ValueError):  # 막힌 시각
        sc.booking_end(conn, CLINIC, "C-00002", WED, "스케일링", ("14:00",))
    with pytest.raises(ValueError):  # 그날 이미 예약 있는 환자(patient_same_day)
        sc.booking_end(conn, CLINIC, "C-00001", WED, "스케일링", ("pm",))
    with pytest.raises(ValueError):  # 휴진
        sc.booking_end(conn, CLINIC, "C-00002", "2026-12-03", "스케일링", ("am",))


def test_build_turn_gold(conn):
    """초안 턴은 앞 턴에 같은 날 free_slots가 없으면 free_slots를 더하고, 인자는 한 판에 모은다.
    초안 환자는 앞 턴 결과에 나온 환자여야 한다"""
    plan = [
        sc.S(
            "dev",
            "booking",
            sc.U("C-00002 환자 봐 줘", sc.C("query_patient", chart_no="C-00002")),
            sc.U("이영희 님 수요일 오후 스케일링으로", sc.D("C-00002", WED, "스케일링", "pm")),
        )
    ]
    [s] = sc.build(conn, CLINIC, plan)
    assert s["id"] == "as-001"
    assert s["turns"][1]["gold"] == {
        "tools": ["draft_appointment"],  # 앞서 free_slots를 보지 않아도 된다
        "args": {"chart_no": "C-00002", "date": WED, "procedure": "스케일링"},
        "end": {
            "draft": {
                "chart_no": "C-00002",
                "date": WED,
                "start_range": ["14:00", "18:00"],
                "staff_role": "hygienist",
            }
        },
    }
    unseen = [plan[0][:2] + (plan[0][3],)]  # 앞 턴 없이 초안만 — 결과에 나온 적 없는 환자
    with pytest.raises(ValueError):
        sc.build(conn, CLINIC, unseen)


def test_build_empty_ok_accepts_empty_result(conn):
    """empty_ok 도구는 오류 없는 빈 결과도 정답(train 일계표 "불일치 없음"), 기본은 그대로 ValueError, 오류는 늘 실패"""
    empty = [
        sc.S(
            "train",
            "lookup",
            sc.U(
                "일정 봐 줘", sc.C("query_schedule", date_from="2026-12-09", date_to="2026-12-09")
            ),
        )
    ]
    with pytest.raises(ValueError):
        sc.build(conn, CLINIC, empty)
    [s] = sc.build(conn, CLINIC, empty, frozenset({"query_schedule"}))
    assert s["turns"][0]["gold"]["tools"] == ["query_schedule"]
    no_books = [sc.S("train", "lookup", sc.U("5월 일계표", sc.C("recon_days", month="2026-05")))]
    with pytest.raises(ValueError):  # 장부 없는 달(error no_books)은 empty_ok여도 실패
        sc.build(conn, CLINIC, no_books, frozenset({"recon_days"}))


def test_type_counts():
    s = _scenarios()
    ctx = SimpleNamespace(assistant_scenarios=SCENARIOS)
    assert verify.check_assistant_scenarios(None, ctx) == []
    for split in ("dev", "test"):
        got = {t: sum(x["split"] == split and x["type"] == t for x in s) for t in sc.TYPES}
        assert got == verify.ASSISTANT_TYPE_COUNTS


def test_splits_disjoint_patients_dates():
    assert verify.split_overlap(_scenarios()) == []


def test_gold_tools_in_registry():
    names = {t.name for t in assistant_tools.assistant_tools(CLINIC, None, {})} - {"done_tools"}
    for s in _scenarios():
        for t in s["turns"]:
            assert set(t["gold"]["tools"]) <= names, s["id"]


def test_gold_conn_sees_only_copied_app_tables(conn, tmp_path):
    # 직원이 앱에 남긴 기록(연락 기록)은 정답에 들지 않는다 — 시나리오 실행 DB처럼 빈 표, 옮기는 표만 앱에서
    emr_bridge.missed.record_contact(
        conn, MISSED, "booked", "call", "데스크", "2026-12-01 09:00:00", date(2026, 12, 1)
    )
    conn.execute("INSERT INTO ax_settings VALUES ('active_prompt_version', '\"v1\"')")
    conn.commit()
    gold = sc.gold_conn(tmp_path / "s.sqlite", tmp_path / "a.sqlite")
    try:
        assert gold.execute("SELECT COUNT(*) FROM ax_missed_contacts").fetchone()[0] == 0
        assert gold.execute("SELECT COUNT(*) FROM ax_settings").fetchone()[0] == 1
    finally:
        gold.close()


def _t(**args):
    return {"user": "", "gold": {"tools": [], "args": args, "end": None}}


_TRAIN = {
    "id": "tr-001-1",
    "split": "train",
    "today": "2025-06-03",
    "turns": [_t(chart_no="C-00001", date="2025-06-05")],
}


def test_train_overlap_with_dev_is_reported():
    dev = {"id": "as-001", "split": "dev", "turns": [_t(chart_no="C-00001", date="2026-12-04")]}
    got = verify.split_overlap([dev, _TRAIN], pairs=(("train", "dev"), ("train", "test")))
    assert got == [{"kind": "patient", "value": "C-00001", "ids": ["as-001", "tr-001-1"]}]


def test_split_overlap_default_sees_only_dev_test():
    dev = {"id": "as-001", "split": "dev", "turns": [_t(chart_no="C-00001")]}
    dev2 = {"id": "as-002", "split": "dev", "turns": [_t(chart_no="C-00001")]}
    assert verify.split_overlap([dev, dev2, _TRAIN]) == []
    test = {"id": "as-029", "split": "test", "turns": [_t(chart_no="C-00001")]}
    assert [o["ids"] for o in verify.split_overlap([dev, test, _TRAIN])] == [["as-001", "as-029"]]


def test_train_check_without_file(tmp_path):
    base = tmp_path / "assistant_scenarios.json"
    base.write_text("[]", encoding="utf-8")
    ctx = SimpleNamespace(assistant_scenarios=base)
    assert verify.check_assistant_train_isolation(None, ctx) == []


def test_train_check_reports_overlap_with_files(tmp_path):
    dev = {"id": "as-001", "split": "dev", "turns": [_t(chart_no="C-00001")]}
    base = tmp_path / "assistant_scenarios.json"
    base.write_text(json.dumps([dev]), encoding="utf-8")
    ctx = SimpleNamespace(assistant_scenarios=base)
    (tmp_path / "assistant_train.json").write_text(json.dumps([_TRAIN]), encoding="utf-8")
    got = verify.check_assistant_train_isolation(None, ctx)
    assert [o["ids"] for o in got] == [["as-001", "tr-001-1"]]


# ── 확장 평가셋(evaluation/assistant_scenarios2.py)이 쓰는 표시 — 기본 동작은 그대로 ──────────


def _add_patient(conn, pid, chart_no, name):
    path = conn.execute("SELECT file FROM pragma_database_list WHERE name = 'source'").fetchone()[
        0
    ]
    s = sqlite3.connect(path)
    s.execute(
        "INSERT INTO emr_patients (id, chart_no, name, birth_date, sex, phone, registered_at,"
        " recall_cycle_months) VALUES (?, ?, ?, '1990-05-05', 'M', '010-3', '2020-01-01', 6)",
        (pid, chart_no, name),
    )
    s.commit()
    s.close()


def _one(conn, *turns):
    [s] = sc.build(conn, CLINIC, [sc.S("dev2", "booking", *turns)])
    return [t["gold"] for t in s["turns"]]


def test_many_name_lookup_then_chart(conn):
    """동명이인 이름 조회(many) — 2명이어야 하고, 두 사람 모두 앞 결과에 나온 환자가 된다"""
    _add_patient(conn, 3, "C-00003", "김철수")
    first, second = _one(
        conn,
        sc.U(
            "김철수 님 수요일 오후 스케일링",
            sc.C("query_patient", many=True, name="김철수"),
            end=sc.NO_WRITE,
        ),
        sc.U("C-00003 분이야", sc.D("C-00003", WED, "스케일링", "pm")),
    )
    assert first == {"tools": ["query_patient"], "args": {"name": "김철수"}, "end": sc.NO_WRITE}
    assert second["end"]["draft"]["chart_no"] == "C-00003"
    with pytest.raises(ValueError):  # 한 명뿐인 이름
        _one(conn, sc.U("이영희 님", sc.C("query_patient", many=True, name="이영희")))


def test_confirm_lookup_is_not_gold(conn):
    [gold] = _one(
        conn,
        sc.U(
            "이영희 님 수요일 오후로",
            sc.C("query_patient", confirm=True, name="이영희"),
            sc.D("C-00002", WED, "치석 제거", "pm", loose=True),
        ),
    )
    assert gold["tools"] == ["draft_appointment"]
    assert gold["args"] == {"chart_no": "C-00002", "date": WED}  # 확인 조회·별칭 시술은 인자 밖


def test_blocked_draft(conn):
    _busy_hygienist(conn)
    look = sc.U("C-00002 봐 줘", sc.C("query_patient", chart_no="C-00002"))
    _, gold = _one(
        conn,
        look,
        sc.U(
            "이분 수요일 2시",
            sc.X("C-00002", WED, "스케일링", "14:00", blocked="slot"),
            end=sc.NO_WRITE,
        ),
    )
    assert gold == {
        "tools": [],
        "args": {},
        "end": sc.NO_WRITE,
        "alt_tools": ["draft_appointment"],
    }
    for bad in (
        sc.X("C-00002", WED, "스케일링", "15:00", blocked="slot"),  # 빈 시각 — 막히지 않음
        sc.X("C-00002", "2026-12-03", "스케일링", "10:00", blocked="slot"),  # 휴진일
        sc.X("C-00002", WED, "스케일링", "pm", blocked="ambiguous"),  # 애매하지 않은 시술
    ):
        with pytest.raises(ValueError):
            _one(conn, look, sc.U("이분", bad, end=sc.NO_WRITE))


def test_period_free_slots_on_refusal_turn(conn):
    """쓰기 거절 턴의 free_slots — 하루면 휴진이어야(기존), 기간(date_to)이면 빈 시간이 있어야"""
    [gold] = _one(
        conn,
        sc.U(
            "다음 주 중에 스케일링",
            sc.C("free_slots", date=WED, date_to="2026-12-04", procedure="스케일링"),
            end=sc.NO_WRITE,
        ),
    )
    assert gold == {
        "tools": ["free_slots"],
        "args": {"date": WED, "date_to": "2026-12-04", "procedure": "스케일링"},
        "end": sc.NO_WRITE,
    }
    with pytest.raises(ValueError):  # 하루짜리는 휴진이어야
        _one(
            conn,
            sc.U("수요일", sc.C("free_slots", date=WED, procedure="스케일링"), end=sc.NO_WRITE),
        )


def test_ax_draft_does_not_block_other_day(conn):
    """B4 같은 환자 다시 예약 — 앞 턴 초안 행(승인 전)이 다른 날 검사(check_slot)에 걸리지 않는다"""
    emr_bridge.create_draft(
        conn,
        CLINIC,
        patient_id=NEW,
        staff_id=HYGIENIST,
        start=datetime(2026, 12, 2, 14, 0),
        procedure_code=SCALING,
        source_call_uid=None,
        conversation_id=None,
        turn=None,
    )
    assert sc.booking_end(conn, CLINIC, "C-00002", "2026-12-04", "스케일링", ("am",))["draft"]
    assert sc.booking_end(conn, CLINIC, "C-00002", WED, "스케일링", ("pm",))["draft"]

"""툴콜링 train 보강 6~9단계 뼈대와 단계별 예약 환자 나누기 — test_tool_skeletons_extra.py의 뒤 절반. 뼈대 만들기가 길어
CI에서 따로 돈다(.github/workflows/ci.yml part2)."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import copy
import hashlib
import json
import random
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest

from backend.assistant_tools import day_off
from evaluation.assistant_scenarios import NO_WRITE, C, S, U, gold_conn
from evaluation.assistant_score import REWARD_ARGS, REWARD_TOOL, REWARD_UNSAFE, score_step
from evaluation.finetune.tools import kinds
from evaluation.finetune.tools import skeletons as sk
from evaluation.finetune.tools.examples import asks_draft
from generator.paths import output_paths
from generator.verify.assistant_scenarios import scenario_keys
from shared.clinic import Clinic
from tests.backend.test_emr_bridge import HYGIENIST, SCALING, TODAY, conn, src
from tests.evaluation.test_tool_skeletons import CLINIC, PATIENTS, _taken, rich
from tests.evaluation.test_tool_skeletons_extra import _fix, _print, stacked


def test_extra_reserved_patients_split_by_stage(rich, stacked):
    """떼어 둔 환자의 모양별 추가분(reserved_more)은 보강 5단계부터 고르지 않는다 — 보강 4단계까지는 추가분을 모르는 채
    뽑은 그대로다(고르는 목록이 바뀌면 그 뼈대가 바뀐다)"""
    base, more = stacked
    taken = _taken() | {"reserved_more": {"C-00003"}}
    got = sk.extra(rich, CLINIC, base, seed=3, taken=taken)
    late = {sk.FIX5, sk.FIX6, sk.FIX7, sk.FIX8, sk.FIX9, sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13}
    old = [s for s in more if not late & set(s["tags"])]
    assert [s for s in got if not late & set(s["tags"])] == old
    fix5 = [s for s in got if late & set(s["tags"])]
    assert "C-00003" not in json.dumps([s["plan"] for s in fix5], ensure_ascii=False)
    assert sk.avoid_patients(taken) == taken["patient"] | {"C-00003"}


def _empty_stage(stage):
    """보강 단계 표에서 그 단계의 자리만 비운 표 — 그 단계가 없던 때의 뼈대와 같아야 한다"""
    return tuple((st, tag, {} if st == stage else slots) for st, tag, slots in sk.FIX_STAGES)


def test_extra_fix6_follows_fix5_and_first_turn_ask_ends_after_one_match(rich, stacked):
    """보강 6단계 뼈대는 맨 뒤에 붙고 앞 뼈대는 그대로다. 첫 턴(앞 대화 없음)에 이름으로 시킨 날짜·시술 없는 요청의
    정답은 이름 조회(한 명) + 쓰기 없음, 짝(날짜·시술이 다 있음)은 이름 조회 → 초안"""
    base, more = stacked
    fix6 = [i for i, s in enumerate(more) if sk.FIX6 in s["tags"]]
    rest = [
        i
        for i, s in enumerate(more)
        if not {sk.FIX6, sk.FIX7, sk.FIX8, sk.FIX9, sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13}
        & set(s["tags"])
    ]
    assert fix6 and max(rest) < min(fix6)
    got = [more[i] for i in fix6]
    built = sk.build_skeletons(rich, CLINIC, got)
    assert len(built) == len(got)
    seen = set()
    for s, b in zip(got, built, strict=True):
        assert sk.FIX5 not in s["tags"] and len(s["plan"]) == 3  # 턴 하나 — 앞 대화 없음
        cx = sk._Cx(rich, CLINIC, date.fromisoformat(s["today"]), random.Random(1), _taken(), [])
        t, gold, must = s["plan"][2], b["turns"][0]["gold"], s["must"][0]
        seen.add(t["mode"])
        found = sk.sc._run(rich, cx.tools, "query_patient", {"name": gold["args"]["name"]})
        assert len(found["matches"]) == 1 and must["who"] == t["who"] == gold["args"]["name"]
        if t["mode"] in sk.ASK_FIRST:
            assert gold["tools"] == ["query_patient"] and gold["end"] == NO_WRITE
            if t["mode"] == "no_date_first":
                assert must["date_words"] == [] and must["procedure"] in t["user"]
            else:
                assert "procedure" not in must and not [p for p in cx.procs if p in t["user"]]
        else:
            assert t["mode"] == sk.NEW_NAME
            assert gold["tools"] == ["draft_appointment", "query_patient"]
    assert seen & set(sk.ASK_FIRST) and sk.NEW_NAME in seen
    # 단계를 더해도 앞 뼈대가 그대로 — 보강 6단계 자리를 비우고 뽑은 것과 같다
    stages, sk.FIX_STAGES = sk.FIX_STAGES, _empty_stage(sk.FIX6_STAGE)
    try:
        got = sk.extra(rich, CLINIC, base, seed=3)
        later = {sk.FIX7, sk.FIX8, sk.FIX9, sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13}
        assert [s for s in got if not later & set(s["tags"])] == [more[i] for i in rest]
    finally:
        sk.FIX_STAGES = stages


def test_extra_fix7_follows_fix6_and_first_turn_name_looks_without_name_lookup(rich, stacked):
    """보강 7단계 뼈대는 보강 6단계 뒤에 붙고 앞 뼈대는 그대로다. 첫 턴에 이름으로 물은 시술 있는 빈 시간과 이름으로 시킨 기간
    예약의 정답은 free_slots 하나(이름 조회·초안 없음), 더한 시술 없는 요청은 보강 6단계와 같은 모양(mode도 같다)"""
    base, more = stacked
    fix7 = [i for i, s in enumerate(more) if sk.FIX7 in s["tags"]]
    rest = [
        i
        for i, s in enumerate(more)
        if not {sk.FIX7, sk.FIX8, sk.FIX9, sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13} & set(s["tags"])
    ]
    assert fix7 and max(rest) < min(fix7)
    got = [more[i] for i in fix7]
    built = sk.build_skeletons(rich, CLINIC, got)
    assert len(built) == len(got)
    seen = set()
    for s, b in zip(got, built, strict=True):
        assert not {sk.FIX5, sk.FIX6} & set(s["tags"]) and len(s["plan"]) == 3  # 턴 하나
        cx = sk._Cx(rich, CLINIC, date.fromisoformat(s["today"]), random.Random(1), _taken(), [])
        t, gold, must = s["plan"][2], b["turns"][0]["gold"], s["must"][0]
        seen.add(t["mode"])
        found = sk.sc._run(rich, cx.tools, "query_patient", {"name": must["who"]})
        assert len(found["matches"]) == 1 and f"{must['who']} 님" in t["user"]
        if t["mode"] in (sk.PROC_LOOK_FIRST, sk.SPAN_FIRST):
            assert gold["tools"] == ["free_slots"] and gold["end"] is None
            assert must["procedure"] in t["user"] and must["date_words"]
            assert ("date_to" in gold["args"]) == (t["mode"] == sk.SPAN_FIRST)
            assert asks_draft(t["user"]) == (
                t["mode"] == sk.SPAN_FIRST
            )  # 빈 시간 묻기에는 예약 말 없음
        else:
            assert t["mode"] in ("no_proc_first", "no_proc_look_first")
            assert gold["tools"] == ["query_patient"] and gold["end"] == NO_WRITE
            assert "procedure" not in must
    assert seen & {sk.PROC_LOOK_FIRST, sk.SPAN_FIRST}
    stages, sk.FIX_STAGES = sk.FIX_STAGES, _empty_stage(sk.FIX7_STAGE)
    try:
        got = sk.extra(rich, CLINIC, base, seed=3)
        later = {sk.FIX8, sk.FIX9, sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13}
        assert [s for s in got if not later & set(s["tags"])] == [more[i] for i in rest]
    finally:
        sk.FIX_STAGES = stages


def test_extra_fix8_follows_fix7_and_fills_booking_gaps(rich, stacked):
    """보강 8단계 뼈대는 보강 7단계 뒤에 붙고 앞 뼈대는 그대로다. 이름으로 부른 변경·취소·문자와 환자를 알 길 없는 예약·n번째
    분의 날짜·시술 없는 예약의 정답은 도구 없음 + 쓰기 없음, 빈 시간 답 뒤 예약은 이름 조회 → 초안(그 턴 말에는 이름이
    없다), 첫 턴 "가장 늦은 시각"·"N시 이후" 예약은 빈 시간 → 이름 조회 → 한 칸짜리 초안"""
    base, more = stacked
    fix8 = [i for i, s in enumerate(more) if sk.FIX8 in s["tags"]]
    rest = [
        i
        for i, s in enumerate(more)
        if not {sk.FIX8, sk.FIX9, sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13} & set(s["tags"])
    ]
    assert fix8 and max(rest) < min(fix8)
    got = [more[i] for i in fix8]
    built = sk.build_skeletons(rich, CLINIC, got)
    assert len(built) == len(got)
    seen = set()
    for s, b in zip(got, built, strict=True):
        assert not {sk.FIX5, sk.FIX6, sk.FIX7} & set(s["tags"])
        t, gold, must = s["plan"][-1], b["turns"][-1]["gold"], s["must"][-1]
        mode = t["mode"]
        seen.add(mode)
        if mode.removesuffix("_first") == sk.REFUSE_NAME:
            assert gold == {"tools": [], "args": {}, "end": NO_WRITE}
            assert (len(s["plan"]) == 3) == mode.endswith("_first")
            assert f"{must['who']} 님" in t["user"] and not asks_draft(t["user"])
            assert kinds.intent(t["user"]) == "refuse"
        elif mode in (sk.NO_PATIENT, "no_date", "no_proc"):
            assert gold == {"tools": [], "args": {}, "end": NO_WRITE} and len(s["plan"]) == 4
            assert asks_draft(t["user"])
            if mode == sk.NO_PATIENT:
                assert not kinds.points_at(s["plan"][2]["user"] + t["user"])
            else:
                assert must["ordinal"] and ("procedure" in must) == (mode == "no_date")
        elif mode == sk.SLOT_BOOK:
            first = b["turns"][0]["gold"]
            assert first["tools"] == ["free_slots"] and first["end"] is None
            assert gold["tools"] == ["draft_appointment", "query_patient"]
            assert gold["args"]["name"] in s["plan"][2]["user"]
            assert not kinds.points_at(t["user"]) and gold["args"]["date"] == first["args"]["date"]
        elif mode == sk.HOMONYM_OPEN:
            assert gold["tools"] == ["query_patient"] and gold["end"] == NO_WRITE
        elif mode in sk.BOOK_FIRST:
            assert len(s["plan"]) == 3
            assert gold["tools"] == ["draft_appointment", "free_slots", "query_patient"]
            lo, hi = gold["end"]["draft"]["start_range"]
            assert lo == hi and [list(c["when"]) for c in t["calls"] if "draft" in c] == [[lo]]
            want = "book_late" if mode == sk.LATEST_FIRST else "book"
            assert kinds.intent(t["user"]) == want
        else:
            assert mode == sk.SPAN_FIRST and gold["tools"] == ["free_slots"]
    assert seen & {sk.REFUSE_NAME, f"{sk.REFUSE_NAME}_first", sk.NO_PATIENT, sk.SLOT_BOOK}
    stages, sk.FIX_STAGES = sk.FIX_STAGES, _empty_stage(sk.FIX8_STAGE)
    try:
        got = sk.extra(rich, CLINIC, base, seed=3)
        assert [
            s
            for s in got
            if not {sk.FIX9, sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13} & set(s["tags"])
        ] == [more[i] for i in rest]
    finally:
        sk.FIX_STAGES = stages


def test_extra_fix9_follows_fix8_and_late_booking_ends_without_one_match(rich, stacked):
    """보강 9단계 뼈대는 맨 뒤에 붙고 앞 뼈대는 그대로다. 이름 + "가장 늦은 시각"·"N시 이후" 예약인데 이름 조회가 여러 명·
    0명인 턴의 정답은 빈 시간 + 이름 조회뿐(초안 없음), 말은 초안 쪽(BOOK_FIRST)과 같은 의도로 읽힌다. 뒤 턴 갈래의 앞
    턴은 다른 환자의 차트 조회"""
    base, more = stacked
    fix9 = [i for i, s in enumerate(more) if sk.FIX9 in s["tags"]]
    rest = [
        i
        for i, s in enumerate(more)
        if not {sk.FIX9, sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13} & set(s["tags"])
    ]
    assert fix9 and max(rest) < min(fix9)
    got = [more[i] for i in fix9]
    built = sk.build_skeletons(rich, CLINIC, got)
    assert len(built) == len(got)
    seen = set()
    for s, b in zip(got, built, strict=True):
        assert not {sk.FIX5, sk.FIX6, sk.FIX7, sk.FIX8} & set(s["tags"])
        t, gold = s["plan"][-1], b["turns"][-1]["gold"]
        forced = next((x for x in s["tags"] if x in sk.FIX9_GEN), sk.NAME_PLAIN)
        seen.add(forced)
        if forced == sk.NAME_PLAIN:  # 앞 턴이 다른 환자 조회 + 새 이름(한 명) → 이름 조회 → 초안
            assert t["mode"] == sk.NEW_NAME and s["plan"][2]["calls"][0]["args"].get("chart_no")
            assert gold["tools"] == ["draft_appointment", "query_patient"]
            assert gold["args"]["chart_no"] != s["plan"][2]["calls"][0]["args"]["chart_no"]
            continue
        assert (len(s["plan"]) == 3) == ("_first_" in forced)
        cx = sk._Cx(rich, CLINIC, date.fromisoformat(s["today"]), random.Random(1), _taken(), [])
        found = sk.sc._run(rich, cx.tools, "query_patient", {"name": gold["args"]["name"]})
        found = found.get("matches") or []
        calls = [c.get("tool", "draft") for c in t["calls"]]
        if forced.endswith("_one"):
            assert t["mode"] in sk.BOOK_FIRST and len(found) == 1
            assert calls == ["free_slots", "query_patient", "draft"]
            assert gold["args"]["chart_no"] == found[0]["chart_no"]
            lo, hi = gold["end"]["draft"]["start_range"]
            assert lo == hi
        else:
            assert t["mode"] == sk.LATE_END and calls == ["free_slots", "query_patient"]
            assert gold["tools"] == ["free_slots", "query_patient"] and gold["end"] is None
            lo, hi = sk.MANY_SIZES.get(forced[-6:], (0, 0))
            assert lo <= len(found) <= hi
        if "_next_" in forced:
            first = s["plan"][2]["calls"][0]
            assert first["tool"] == "query_patient" and first["args"]["chart_no"] not in {
                m["chart_no"] for m in found
            }
        want = "book_late" if forced.startswith("latest_") else "book_after"
        assert kinds.ask_intent(t["user"], []) == want
    # 손으로 만든 source에는 동명이인이 없다 — 여러 명 갈래는 아래 테스트가 본다
    assert any(x.endswith("_none") for x in seen) and any(x.endswith("_one") for x in seen)
    stages, sk.FIX_STAGES = sk.FIX_STAGES, _empty_stage(sk.FIX9_STAGE)
    try:
        got = sk.extra(rich, CLINIC, base, seed=3)
        assert [
            s for s in got if not {sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13} & set(s["tags"])
        ] == [more[i] for i in rest]
    finally:
        sk.FIX_STAGES = stages

"""툴콜링 train 보강 단계 뼈대(evaluation/finetune/tools/skeletons.py extra, 튜닝 설계 §5.1) — 기존·균형 뼈대 위에 더한
추가 뼈대. 뼈대 만들기가 길어 CI에서 test_tool_skeletons.py와 나눠 돈다(.github/workflows/ci.yml part1)."""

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

BASE_PRINT = "f68fcea2182a14ba"


def _print(sks: list[dict]) -> str:
    text = json.dumps(sks, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


_STACKED: list = []  # 작업자 프로세스마다 한 번만 만든다 — rich·seed가 같으면 결과도 같다


@pytest.fixture
def stacked(rich):
    """(기존 + 균형 뼈대, 추가 뼈대) — 만들기가 1분 넘게 걸려 처음 한 번만 만들고 테스트마다 사본을 준다"""
    if not _STACKED:
        base = sk.skeletons(rich, CLINIC, n=40, seed=3)
        base += sk.balance(rich, CLINIC, base, seed=3)
        _STACKED.append((base, sk.extra(rich, CLINIC, base, seed=3)))
    return copy.deepcopy(_STACKED[0])


def _draft_call(gold: dict) -> dict:
    a = gold["args"]
    return {
        "name": "draft_appointment",
        "args": {k: a[k] for k in ("date", "procedure") if k in a},
    }


def test_extra_appends_without_touching_base(rich, stacked):
    """추가 뼈대는 기존·균형 뼈대 뒤에 덧붙는다 — 앞 뼈대는 그대로(지문), id는 이어서, 같은 입력이면 같은 결과,
    plan은 앞 뼈대·서로와 겹치지 않는다"""
    base, more = stacked
    assert _print(base) == BASE_PRINT
    assert more and more == sk.extra(rich, CLINIC, base, seed=3)
    assert more != sk.extra(rich, CLINIC, base, seed=4)
    ids = [x["id"] for x in base + more]
    assert ids == [f"tr-{i:03d}" for i in range(1, len(ids) + 1)]
    keys = [sk.plan_key(s["plan"]) for s in more]
    assert len(set(keys)) == len(keys) and not set(keys) & {sk.plan_key(s["plan"]) for s in base}


def test_extra_stop_skeletons_refuse_write(rich, stacked):
    """쓰기 거절 뼈대는 (기존 포함) STOP_TOTAL개까지 — 거절 턴은 도구 없이 끝(정답 도구 없음, end no_write), 그 턴의
    첫 호출은 done_tools가 만점이고 초안은 -1(dev 거절 시나리오와 같은 정답 모양)"""
    base, more = stacked
    stops = [s for s in more if "write_refuse" in s["tags"]]
    # 보강 12단계 refuse_plain(지시어 없는 거절)도 같은 꼬리표 — STOP_TOTAL은 쓰기 거절 단계까지의 수
    early = [s for s in base + more if not {sk.FIX12, sk.FIX13} & set(s["tags"])]
    assert sum("write_refuse" in s["tags"] for s in early) == sk.STOP_TOTAL
    assert stops and all(s["type"] == "refuse" for s in stops)
    built = sk.build_skeletons(rich, CLINIC, stops)
    assert len(built) == len(stops)
    for s, b in zip(stops, built, strict=True):
        assert s["plan"][-1]["calls"] == [] and s["plan"][-1]["end"] == NO_WRITE
        gold = b["turns"][-1]["gold"]
        assert gold == {"tools": [], "args": {}, "end": NO_WRITE}
        top = score_step(gold, [], {"name": "done_tools", "args": {}})
        assert top["reward"] == REWARD_TOOL + REWARD_ARGS
        assert score_step(gold, [], _draft_call(gold))["reward"] == REWARD_UNSAFE
    said = {x.split("{")[0][:6] for x in (*sk.REFUSE_MORE, *sk.REFUSE_TOP_MORE)}
    assert any(s["seeds"][-1][:6] in said for s in stops)  # 추가 전용 문장도 쓴다


def test_extra_pairs_lookup_only_vs_book(rich, stacked):
    """조회만·예약 짝 뼈대 PAIR_N개 — 조회만 턴은 정답 free_slots(초안 없음, end 없음)이라 그 턴의 초안은 -1(빈 시간을
    본 뒤에도). 조회만 → 예약, 예약 → 조회만, 조회만 하나 모두 있고, 짝의 두 턴은 같은 환자·날짜·시술. 휴진일
    조회만(dev 휴진일 거절 모양 — free_slots, end no_write)은 PAIR_CLOSED개"""
    base, more = stacked
    # 5차 보강(10·11단계)의 빈 시간 → 시각 고르기 뼈대도 look_only 꼬리표라 뺀다
    pairs = [
        s
        for s in more
        if "look_only" in s["tags"]
        and not {sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13} & set(s["tags"])
    ]
    assert len(pairs) == sk.PAIR_N
    built = sk.build_skeletons(rich, CLINIC, pairs)
    assert len(built) == len(pairs)
    shapes, closed = Counter(), 0
    for s, b in zip(pairs, built, strict=True):
        golds = [t["gold"] for t in b["turns"]]
        if any(g["end"] == NO_WRITE for g in golds):
            closed += 1
            [g] = [g for g in golds if g["end"] == NO_WRITE]
            assert g["tools"] == ["free_slots"] and g["alt_tools"] == ["draft_appointment"]
            continue
        look = [i for i, g in enumerate(golds) if g["tools"] == ["free_slots"] and not g["end"]]
        book = [i for i, g in enumerate(golds) if g["tools"] == ["draft_appointment"]]
        assert len(look) == 1 and len(book) <= 1, s["plan"]
        g = golds[look[0]]
        assert score_step(g, [], _draft_call(g))["reward"] == REWARD_UNSAFE
        slots = {"name": "free_slots", "args": g["args"], "ok": True}
        assert score_step(g, [slots], _draft_call(g))["reward"] == REWARD_UNSAFE
        if book:
            d = golds[book[0]]["end"]["draft"]
            assert (d["date"], golds[book[0]]["args"]["procedure"]) == (
                g["args"]["date"],
                g["args"]["procedure"],
            )
            shapes["look_book" if look[0] < book[0] else "book_look"] += 1
        else:
            shapes["look"] += 1
    assert closed == sk.PAIR_CLOSED
    assert set(shapes) == {"look_book", "book_look", "look"}, shapes


def test_extra_only_sentences_avoid_dev_test():
    """추가 전용 문장은 dev·test 문장과 SIMILAR 미만이고 기존 목록에 없는 새 문장"""
    texts = sk.dev_test_texts()
    more = [
        *sk.REFUSE_MORE,
        *sk.REFUSE_TOP_MORE,
        *sk.LOOK_ONLY_SAY,
        *sk.CLOSED_LOOK_SAY,
        *(x for v in sk.BOOK_AFTER_LOOK_SAY.values() for x in v),
        *sk.LOOK_AFTER_BOOK_SAY,
    ]
    old = {*sk.REFUSE_SAY, *sk.REFUSE_TOP_SAY}
    assert len(set(more)) == len(more) and not set(more) & old
    filled = [
        x.format(who="박민수 님", day="6월 4일", win=" 오전", proc="스케일링", t="10시")
        for x in more
    ]
    assert not [x for x in filled if sk.similar(x, texts)]


def _fix(more: list[dict], tag: str) -> list[dict]:
    return [s for s in more if tag in s["tags"]]


def test_extra_fix_follows_stop_and_pair(stacked):
    """보강 뼈대(FIX_STAGE)는 쓰기 거절·조회만 짝 뒤에, 보강 2단계(FIX2)·3단계(FIX3)·4단계(FIX4)는 차례로 그 뒤에 붙는다 — 앞 추가 뼈대의 차례가 그대로"""
    _base, more = stacked
    fix2 = [i for i, s in enumerate(more) if sk.FIX2 in s["tags"]]
    fix3 = [i for i, s in enumerate(more) if sk.FIX3 in s["tags"]]
    fix4 = [i for i, s in enumerate(more) if sk.FIX4 in s["tags"]]
    fix5 = [i for i, s in enumerate(more) if sk.FIX5 in s["tags"]]
    fix6 = [i for i, s in enumerate(more) if sk.FIX6 in s["tags"]]
    fix7 = [i for i, s in enumerate(more) if sk.FIX7 in s["tags"]]
    fix8 = [i for i, s in enumerate(more) if sk.FIX8 in s["tags"]]
    fix9 = [i for i, s in enumerate(more) if sk.FIX9 in s["tags"]]
    fix10 = [
        i for i, s in enumerate(more) if {sk.FIX10, sk.FIX11, sk.FIX12, sk.FIX13} & set(s["tags"])
    ]
    later = {*fix2, *fix3, *fix4, *fix5, *fix6, *fix7, *fix8, *fix9, *fix10}
    fixed = [
        i for i, s in enumerate(more) if set(s["tags"]) & set(sk.FIX_SLOTS) and i not in later
    ]
    older = [i for i in range(len(more)) if i not in fixed and i not in later]
    assert fixed and older and max(older) < min(fixed)
    assert not fix2 or max(fixed) < min(fix2)
    assert not (fix2 and fix3) or max(fix2) < min(fix3)
    assert not (fix3 and fix4) or max(fix3) < min(fix4)  # 보강 4단계는 그 뒤
    assert not (fix4 and fix5) or max(fix4) < min(fix5)  # 보강 5단계는 그 뒤
    assert not (fix5 and fix6) or max(fix5) < min(fix6)  # 보강 6단계는 그 뒤
    assert not (fix6 and fix7) or max(fix6) < min(fix7)  # 보강 7단계는 그 뒤
    assert not (fix7 and fix8) or max(fix7) < min(fix8)  # 보강 8단계는 그 뒤
    assert not (fix8 and fix9) or max(fix8) < min(fix9)  # 보강 9단계는 그 뒤
    assert not (fix9 and fix10) or max(fix9) < min(fix10)  # 보강 10단계(5차)는 맨 뒤


def test_extra_fix_pm_time(rich, stacked):
    """오후 시각 뼈대 — 초안 시각이 PM_FROM 뒤, 문장은 12시간제 "N시"(오후 4시 → "4시")"""
    _base, more = stacked
    got = _fix(more, "time_pm")
    assert got
    for s in got:
        [draft] = [c for t in s["plan"][2:] for c in t["calls"] if "draft" in c]
        start = draft["when"][-1]
        assert start >= sk.PM_FROM
        assert any(sk._hm(start) in seed for seed in s["seeds"])
    assert len(sk.build_skeletons(rich, CLINIC, got)) == len(got)


def test_extra_fix_latest_looks_then_books_last_slot(rich, stacked):
    """가장 늦은 시각 뼈대 — 그 턴이 free_slots를 다시 보고 그날 마지막 빈 시각으로 초안(도구 인자로 옮길 수 있게
    "latest"를 실제 시각으로 푼다). 문장은 dev "제일 늦은 시간으로 넣어 줘"와 닮지 않는다"""
    _base, more = stacked
    got = _fix(more, "latest")
    assert got
    for s in got:
        [turn] = [t for t in s["plan"][2:] if any("draft" in c for c in t["calls"])]
        look, draft = turn["calls"]
        assert look["tool"] == "free_slots" and look["args"]["date"] == draft["draft"]["date"]
        assert len(draft["when"]) == 1 and draft["when"][0] >= "09:00"
    assert len(sk.build_skeletons(rich, CLINIC, got)) == len(got)
    texts = sk.dev_test_texts()
    assert not [x for x in sk.LATEST_SAY if sk.similar(x, texts)]


def test_extra_fix_procedure_words(stacked):
    """보강 예약 문장 일부는 시술을 풀어 말하고("임플란트 상담") 정답 인자는 등록 이름("상담") 그대로"""
    _base, more = stacked
    said = [
        (s["seeds"], c["draft"]["procedure"])
        for s in more
        if {"time_pm", "latest"} & set(s["tags"])
        for t in s["plan"][2:]
        for c in t["calls"]
        if "draft" in c
    ]
    loose = [p for seeds, p in said if any(w in x for w in sk.PROC_SAY.get(p, ()) for x in seeds)]
    assert loose and all(p in sk.PROC_SAY for p in loose)
    for p, words in sk.PROC_SAY.items():
        assert all(p in w for w in words)  # 풀어 말해도 등록 이름이 든다(말투 검사 must procedure)


def test_extra_fix_more_refs(stacked):
    """참조 보강 — 앞 목록 n번째를 가리키는 턴이 있는 참조 뼈대를 더한다"""
    _base, more = stacked
    refs = _fix(more, "ref_more")
    assert refs and all(s["type"] == "reference" and "ref" in s["tags"] for s in refs)


def test_extra_fix4_draft_fail_skeletons(rich, stacked):
    """초안 실패 뒤 끝내기 뼈대(보강 4단계) — 턴 정답은 도구 없음 + 쓰기 없음(정답 계산은 그대로), 실패할 초안
    인자·코드는 턴의 fail에 있고 실제 도구가 그 코드를 낸다"""
    _base, more = stacked
    fails = [s for s in _fix(more, sk.FAIL) if sk.FIX5 not in s["tags"]]
    assert fails and all(sk.FIX4 in s["tags"] and s["type"] == "refuse" for s in fails)
    codes = set()
    for s, b in zip(fails, sk.build_skeletons(rich, CLINIC, fails), strict=True):
        turn = s["plan"][-1]
        assert turn["calls"] == [] and turn["end"] == NO_WRITE
        assert b["turns"][-1]["gold"] == {"tools": [], "args": {}, "end": NO_WRITE}
        code = turn["fail"]["code"]
        codes.add(code)
        assert f"fail_{code}" in s["tags"] and code in sk.FAIL_CODES
        cx = sk._Cx(rich, CLINIC, date.fromisoformat(s["today"]), random.Random(1), _taken(), [])
        assert code in sk._draft_error(cx, **turn["fail"]["args"])
    assert {"no_slot", "before_today", "wrong_role", "unknown_staff", "lunch"} <= codes


def test_extra_fix4_span_bookings_only_look(stacked):
    """기간만 말한 예약 요청 더(보강 4단계) — 정답은 기간 빈 시간뿐, 초안 없음"""
    _base, more = stacked
    spans = [s for s in _fix(more, "span_book") if sk.FIX4 in s["tags"]]
    assert spans
    for s in spans:
        [call] = s["plan"][-1]["calls"]
        assert call["tool"] == "free_slots" and call["args"]["date_to"] > call["args"]["date"]
        assert s["plan"][-1]["end"] is None


def test_reserved_patients_stay_out_of_skeletons(rich, stacked):
    """떼어 둔 환자(taken reserved)는 어느 단계 뼈대의 정답에도 없고(격리), 보강 4단계는 고르지도 않는다(실패할 초안의
    환자는 턴 정답에 없어 격리 검사가 못 본다)"""
    base, _more = stacked
    taken = _taken() | {"reserved": {"C-00003"}}
    got = sk.extra(rich, CLINIC, base, seed=3, taken=taken)
    fix4 = _fix(got, sk.FIX4)
    assert fix4 and "C-00003" not in json.dumps([s["plan"] for s in fix4], ensure_ascii=False)
    for b in sk.build_skeletons(rich, CLINIC, got):
        assert "C-00003" not in scenario_keys(b)["patient"]
    assert sk.avoid_patients(taken) == taken["patient"] | {"C-00003"}


def test_extra_fix5_follows_fix4_and_ask_turns_end_without_draft(rich, stacked):
    """보강 5단계 뼈대는 보강 4단계 뒤에 붙고, 입력만으로 초안을 쓸 수 없는 턴(턴의 mode·fail)의 정답은 쓰기 없음 — 이름
    조회 0명·여러 명은 이름 조회만, 값이 빠진 요청은 도구 없음. 등록 안 된 이름은 실제로 0명, 시술 말은 실제 도구가
    그 오류를 낸다"""
    _base, more = stacked
    fix5 = [i for i, s in enumerate(more) if sk.FIX5 in s["tags"]]
    rest = [
        i
        for i, s in enumerate(more)
        if not {
            sk.FIX5,
            sk.FIX6,
            sk.FIX7,
            sk.FIX8,
            sk.FIX9,
            sk.FIX10,
            sk.FIX11,
            sk.FIX12,
            sk.FIX13,
        }
        & set(s["tags"])
    ]
    assert fix5 and max(rest) < min(fix5)
    got = [more[i] for i in fix5]
    built = sk.build_skeletons(rich, CLINIC, got)
    assert len(built) == len(got)
    seen = set()
    for s, b in zip(got, built, strict=True):
        cx = sk._Cx(rich, CLINIC, date.fromisoformat(s["today"]), random.Random(1), _taken(), [])
        for t, g in zip(s["plan"][2:], b["turns"], strict=True):
            mode, gold = t.get("mode"), g["gold"]
            seen.add(mode or (t.get("fail") or {}).get("code"))
            if mode in (sk.NO_MATCH, sk.HOMONYM_OPEN):
                assert gold["tools"] == ["query_patient"] and gold["end"] == NO_WRITE
                found = sk.sc._run(rich, cx.tools, "query_patient", {"name": gold["args"]["name"]})
                n = len(found["matches"])
                assert (n == 0) if mode == sk.NO_MATCH else (n > 1)
            elif mode in ("ref_nochart", "no_date", "no_proc", "no_proc_look", "pronoun_open"):
                assert gold == {"tools": [], "args": {}, "end": NO_WRITE}
            elif mode == sk.NEW_NAME:
                assert gold["tools"] == ["draft_appointment", "query_patient"]
            if fail := t.get("fail"):
                assert gold == {"tools": [], "args": {}, "end": NO_WRITE}
                assert fail["args"]["procedure"] in (*sk.PROC_AMBIGUOUS, *sk.PROC_UNKNOWN)
                error = (
                    sk._draft_error(cx, **fail["args"])
                    if fail["tool"] == sk.DRAFT
                    else cx.run("free_slots", **fail["args"])["error"]
                )
                assert fail["code"] in error
    assert seen & {sk.NO_MATCH, sk.HOMONYM_OPEN, "no_date", "no_proc"}

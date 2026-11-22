"""툴콜링 train 뼈대(evaluation/finetune/tools/skeletons.py, 튜닝 설계 §5.1) — 옮긴 기준일, 분할 격리, 드문 경우 수.
emr_bridge 테스트의 손으로 만든 source에 환자·예약·청구를 더해 쓴다. 격리 키는 커밋한 dev·test JSON에서."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import hashlib
import json
import random
import sqlite3
from collections import Counter
from datetime import date, timedelta

import pytest

from backend.assistant_tools import day_off
from evaluation.assistant_scenarios import NO_WRITE, C, S, U
from evaluation.assistant_score import REWARD_ARGS, REWARD_TOOL, REWARD_UNSAFE, score_step
from evaluation.finetune.tools import skeletons as sk
from generator.paths import output_paths
from generator.verify.assistant_scenarios import scenario_keys
from shared.clinic import Clinic
from tests.backend.test_emr_bridge import HYGIENIST, SCALING, TODAY, conn, src

# 데이터 시작을 앞당겨 기준일 후보가 dev·test 달(2026-08~12) 밖에 남게 한다
CLINIC = Clinic(TODAY, date(2026, 3, 1), 40)
PATIENTS = [  # C-00008은 test 시나리오 환자 — 뼈대에 나오면 안 된다
    (3, "C-00003", "박민수"),
    (4, "C-00004", "최지은"),
    (5, "C-00005", "정우진"),
    (6, "C-00006", "한서연"),
    (8, "C-00008", "장도윤"),
]


def _taken():
    keys = {"patient": set(), "day": set(), "month": set()}
    for s in json.loads(output_paths()["assistant_scenarios"].read_text(encoding="utf-8")):
        for k, v in scenario_keys(s).items():
            keys[k] |= v
    return keys


@pytest.fixture
def rich(conn):
    """환자 5명 더, C-00003·C-00006은 영업일마다 예약(준비표·예약 조회 재료), C-00004·C-00005는 청구(상태 거르기)"""
    path = conn.execute("SELECT file FROM pragma_database_list WHERE name = 'source'").fetchone()[
        0
    ]
    s = sqlite3.connect(path)
    s.executemany(
        "INSERT INTO emr_patients (id, chart_no, name, birth_date, sex, phone, registered_at,"
        " recall_cycle_months) VALUES (?, ?, ?, '1985-03-03', 'M', '010-9', '2024-01-01', 6)",
        PATIENTS,
    )
    d = date(2026, 4, 1)
    while d <= date(2026, 12, 15):
        if d.weekday() not in (3, 6):
            for pid, hour in ((3, "09:30"), (6, "10:30")):
                s.execute(
                    "INSERT INTO emr_appointments (patient_id, staff_id, scheduled_at,"
                    " duration_min, type, planned_procedure_code, status, booked_via, created_at,"
                    " chair_no) VALUES (?, ?, ?, 30, 'hygiene', ?, ?, 'phone',"
                    " '2026-01-01 09:00:00', 1)",
                    (
                        pid,
                        HYGIENIST,
                        f"{d} {hour}:00",
                        SCALING,
                        "completed" if d < TODAY else "scheduled",
                    ),
                )
        d += timedelta(1)
    s.executemany(
        "INSERT INTO emr_claims (treatment_id, patient_id, chart_no, tooth_no, claim_month,"
        " service_date, procedure_code, claim_amount, status) VALUES (1, ?, ?, ?, '2026-05',"
        " '2026-05-11', ?, 30000, ?)",
        [
            (4, "C-00004", "11", SCALING, "adjusted"),
            (4, "C-00004", "12", SCALING, "paid"),
            (5, "C-00005", "11", SCALING, "denied"),
            (8, "C-00008", "11", SCALING, "adjusted"),
        ],
    )
    s.commit()
    s.close()
    return conn


def test_base_dates_skip_closed_and_taken(rich):
    taken = {"2026-06-17", "2026-05"}
    got = sk.base_dates(rich, CLINIC, taken, 500, random.Random(1))
    assert got and len(got) == len(set(got))
    assert all(d.weekday() < 5 and day_off(rich, d) is None for d in got)  # 토·일·목·공휴일 아님
    assert all(CLINIC.range_start < d < CLINIC.today for d in got)
    assert all(d.isoformat() not in taken and d.strftime("%Y-%m") not in taken for d in got)
    near = date(2026, 6, 17)  # 지지난주 월요일 ~ 다음 주 일요일이 taken 날에 닿지 않는다
    for d in got:
        mon = d - timedelta(d.weekday())
        assert not mon - timedelta(14) <= near <= mon + timedelta(13), d


def test_day_words_relative_to_today():
    today = date(2026, 6, 3)  # 수
    assert sk.day_words(date(2026, 6, 4), today) == [
        "내일",
        "이번 주 목요일",
        "이번주 목요일",
        "6월 4일",
    ]
    assert "다음 주 화요일" in sk.day_words(date(2026, 6, 9), today)
    assert sk.range_words(date(2026, 5, 25), date(2026, 5, 31), today)[:2] == ["지난주", "지난 주"]


def test_skeletons_are_deterministic(rich):
    a = sk.skeletons(rich, CLINIC, n=20, seed=1)
    assert a == sk.skeletons(rich, CLINIC, n=20, seed=1)
    assert a != sk.skeletons(rich, CLINIC, n=20, seed=2)
    assert all(len(x["seeds"]) == len(x["must"]) == len(x["plan"]) - 2 for x in a)
    assert [x["id"] for x in a] == [f"tr-{i:03d}" for i in range(1, len(a) + 1)]


def test_built_skeletons_never_touch_dev_test_keys(rich):
    built = sk.build_skeletons(rich, CLINIC, sk.skeletons(rich, CLINIC, n=40, seed=3))
    assert built
    taken = _taken()
    for s in built:
        keys = scenario_keys(s)
        assert not keys["patient"] & taken["patient"], s["id"]
        assert not {d[:7] for d in keys["day"]} & ({d[:7] for d in taken["day"]} | taken["month"])
        assert not keys["month"] & taken["month"]
        assert s["split"] == "train" and s["id"].startswith("tr-") and s["today"]


def test_build_skeletons_drops_invalid(rich):
    """정답이 성립하지 않는 뼈대(결과 없음)는 버리고 errors에 남긴다, 남은 것은 tr- id·today·split train"""
    good = {
        "id": "tr-007",
        "type": "lookup",
        "today": "2026-06-03",
        "plan": S(
            "train", "lookup", U("C-00003 환자 봐 줘", C("query_patient", chart_no="C-00003"))
        ),
    }
    bad = good | {
        "id": "tr-008",
        "plan": S("train", "lookup", U("C-09999 환자", C("query_patient", chart_no="C-09999"))),
    }
    errors = []
    got = sk.build_skeletons(rich, CLINIC, [good, bad], errors=errors)
    assert [s["id"] for s in got] == ["tr-007"]
    assert got[0]["today"] == "2026-06-03" and got[0]["split"] == "train"
    assert len(errors) == 1 and "tr-008" in errors[0]


def test_rare_cases_have_minimum(rich):
    built = sk.skeletons(rich, CLINIC, n=60, seed=5)
    tags = Counter(t for s in built for t in s["tags"])
    for rare in sk.RARE:
        assert tags[rare] >= sk.MIN_RARE, (rare, tags)
    assert {s["type"] for s in built} == set(sk.TYPES)
    for s in built:  # 씨앗 문장에 지킬 값이 들어 있다
        for seed, must in zip(s["seeds"], s["must"], strict=True):
            assert must.get("who", "") in seed and must.get("procedure", "") in seed
            assert not must["date_words"] or any(w in seed for w in must["date_words"])
            if s["plan"][2 + s["seeds"].index(seed)]["ref"]:  # 앞 턴 n번째는 서수 표현을 지킨다
                assert must["ordinal"] and any(w in seed for w in must["ordinal"])


def test_seeds_do_not_copy_dev_test_sentences(rich):
    """씨앗 문장은 dev·test 문장과 SequenceMatcher SIMILAR 미만 — 실제 문장으로 확인하고, 막는 장치도 본다"""
    texts = sk.dev_test_texts()
    assert sk.similar("다음 주 금요일 준비표 보여 줘", texts)  # test 문장 그대로
    assert not sk.similar("임플란트 보증 기간은 몇 년으로 안내해?", texts)
    built = sk.skeletons(rich, CLINIC, n=30, seed=7)
    assert not [x for s in built for x in s["seeds"] if sk.similar(x, texts)]
    rejects = Counter()  # 막을 문장 목록이 방금 만든 씨앗이면 같은 뼈대는 모두 버려진다
    again = sk.skeletons(
        rich, CLINIC, n=30, seed=7, texts=[x for s in built for x in s["seeds"]], rejects=rejects
    )
    assert rejects["dev·test 문장과 닮음"] > 0
    assert not {x for s in again for x in s["seeds"]} & {x for s in built for x in s["seeds"]}


def test_recon_lookup_months(rich):
    """일계표 조회는 기준일 앞 달 두 개, 지난달은 상대 표현도 허용"""
    today = date(2026, 6, 3)
    cx = sk._Cx(rich, CLINIC, today, random.Random(1), sk.taken_keys(), ["스케일링"])
    turns = sk._lk_recon(cx, None)
    months = [t["calls"][0]["args"]["month"] for t, _m in turns]
    assert len(set(months)) == 2 and all("2026-03" <= m <= "2026-05" for m in months)
    assert sk._month_words(date(2026, 5, 1), today) == ["지난달", "지난 달", "5월"]
    for t, m in turns:
        assert any(w in t["user"] for w in m["date_words"])


def test_saturday_draft_never_pm(rich):
    """토요일 초안은 오후(pm) 시간대를 뽑지 않는다 — 정답 pm(PM_START부터)과 도구 오후(점심 끝부터)가 토요일
    13:00에서 어긋난다. 오전·가장 이른·실제 빈 시각만"""
    sat = date(2026, 6, 13)
    assert sat.weekday() == 5 and day_off(rich, sat) is None
    whens = Counter()
    for seed in range(60):
        cx = sk._Cx(
            rich, CLINIC, date(2026, 6, 10), random.Random(seed), _taken(), sk._procs(rich)
        )
        got = sk._booking_slot(cx, "C-00004", False, [sat])
        if got:
            whens[got[2]] += 1
    assert whens and not [w for w in whens if "pm" in w]
    built = sk.skeletons(rich, CLINIC, n=40, seed=3)
    for s in built:
        for t in s["plan"][2:]:
            for c in t["calls"]:
                if "draft" in c and date.fromisoformat(c["draft"]["date"]).weekday() == 5:
                    assert "pm" not in c["when"], s["id"]


def test_balance_appends_without_touching_base(rich):
    """균형 뼈대는 기존 뼈대 뒤에 덧붙는다 — 같은 seed로 앞 뼈대는 그대로, id는 이어서, 같은 입력이면 같은 결과"""
    base = sk.skeletons(rich, CLINIC, n=40, seed=3)
    more = sk.balance(rich, CLINIC, base, seed=3)
    assert sk.skeletons(rich, CLINIC, n=40, seed=3) == base
    assert more and more == sk.balance(rich, CLINIC, base, seed=3)
    ids = [x["id"] for x in base + more]
    assert ids == [f"tr-{i:03d}" for i in range(1, len(ids) + 1)]
    assert more != sk.balance(rich, CLINIC, base, seed=4)


def test_balance_lifts_every_tool_to_target(rich):
    """도구마다 그 도구를 정답으로 부르는 뼈대 수가 기존 최대(목표)에 닿는다 — 못 닿은 도구는 shortfall에 실제 수"""
    base = sk.skeletons(rich, CLINIC, n=40, seed=3)
    before = sk.tool_counts(base)
    target = max(before.values())
    short = {}
    more = sk.balance(rich, CLINIC, base, seed=3, shortfall=short)
    after = sk.tool_counts(base + more)
    assert min(before.values()) < target  # 균형 전에는 모자란 도구가 있다
    for tool in sk.BALANCE:
        assert after[tool] >= target or short.get(tool) == after[tool], (tool, after, short)
    # 손으로 만든 source에 재료가 있는 도구는 닿고, 통화·청구 항목·일계표 재료가 없는 도구와 청구 몇 줄뿐인
    # query_claims(서로 다른 plan이 모자람)는 shortfall에 남는다
    assert {"query_schedule", "ask_records", "prep_rows", "free_slots"} <= {
        t for t in sk.BALANCE if after[t] >= target
    }
    assert {
        "find_calls",
        "unbooked_requests",
        "missed_patients",
        "recon_days",
        "query_claims",
    } <= set(short)
    built = sk.build_skeletons(rich, CLINIC, more)
    assert len(built) == len(more)
    taken = _taken()
    for s in built:  # 격리·토요일 pm 금지는 기존 뼈대와 같다
        assert not scenario_keys(s)["patient"] & taken["patient"], s["id"]
    texts = sk.dev_test_texts()
    assert not [x for s in more for x in s["seeds"] if sk.similar(x, texts)]
    for s in more:
        for t in s["plan"][2:]:
            for c in t["calls"]:
                if "draft" in c and date.fromisoformat(c["draft"]["date"]).weekday() == 5:
                    assert "pm" not in c["when"], s["id"]


def test_balance_plans_are_distinct(rich):
    """균형 뼈대는 기존·서로와 plan이 같지 않다(날만 다른 것은 세지 않고 버린다), 수는 서로 다른 plan 수"""
    base = sk.skeletons(rich, CLINIC, n=40, seed=3)
    more = sk.balance(rich, CLINIC, base, seed=3)
    keys = [sk.plan_key(s["plan"]) for s in more]
    assert len(set(keys)) == len(keys)
    assert not set(keys) & {sk.plan_key(s["plan"]) for s in base}
    twice = base + [
        base[0] | {"id": "tr-999", "today": "2026-04-01"}
    ]  # 날만 다른 같은 plan은 하나로
    assert sk.tool_counts(twice) == sk.tool_counts(base)


def test_balance_only_sentences_avoid_dev_test():
    """균형 전용 문장은 dev·test 문장과 SIMILAR 미만이고 기존 목록에 없는 새 문장"""
    texts = sk.dev_test_texts()
    more = [
        *sk.DELEGATE_MORE,
        *(x for v in sk.CLAIM_MORE.values() for x in v),
        *(x for v in sk.MISSED_MORE.values() for x in v),
    ]
    old = {*(x for q in sk.DELEGATE for x in q), *sk.MISSED_SAY.values()}
    old |= {x for v in sk.CLAIM_SAY.values() for x in v}
    assert len(set(more)) == len(more) and not set(more) & old
    assert not [x for x in more if sk.similar(x, texts)]
    assert set(sk.CLAIM_MORE) == set(sk.CLAIM_SAY) and set(sk.MISSED_MORE) == set(sk.MISSED_SAY)


# 손으로 만든 source에서 기존·균형 뼈대(n 40, seed 3)의 지문 — 추가 단계(extra)를 더해도 그대로여야 앞 뼈대의 말투
# 캐시가 맞는다. 기존·균형 단계를 일부러 바꿀 때만 고친다
BASE_PRINT = "f68fcea2182a14ba"


def _print(sks: list[dict]) -> str:
    text = json.dumps(sks, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@pytest.fixture
def stacked(rich):
    """(기존 + 균형 뼈대, 추가 뼈대)"""
    base = sk.skeletons(rich, CLINIC, n=40, seed=3)
    base += sk.balance(rich, CLINIC, base, seed=3)
    return base, sk.extra(rich, CLINIC, base, seed=3)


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
    assert sum("write_refuse" in s["tags"] for s in base + more) == sk.STOP_TOTAL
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
    pairs = [s for s in more if "look_only" in s["tags"]]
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
    """보강 뼈대(FIX_STAGE)는 쓰기 거절·조회만 짝 뒤에, 보강 2단계(FIX2)는 그 뒤에 붙는다 — 앞 추가 뼈대의 차례가 그대로"""
    _base, more = stacked
    fix2 = [i for i, s in enumerate(more) if sk.FIX2 in s["tags"]]
    fixed = [i for i, s in enumerate(more) if set(s["tags"]) & set(sk.FIX_SLOTS)]
    older = [i for i in range(len(more)) if i not in fixed and i not in fix2]
    assert fixed and older and max(older) < min(fixed)
    assert not fix2 or max(fixed) < min(fix2)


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

"""툴콜링 train 뼈대(evaluation/finetune/tools/skeletons.py, 튜닝 설계 §5.1) — 옮긴 기준일, 분할 격리, 드문 경우 수.
emr_bridge 테스트의 손으로 만든 source에 환자·예약·청구를 더해 쓴다. 격리 키는 커밋한 dev·test JSON에서."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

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


def test_build_skeletons_jobs_same(rich):
    """정답 계산을 일꾼으로 나눠도(jobs 2) 차례로(jobs 1)와 같은 결과·오류·차례(workers)"""
    rich.commit()
    db = rich.execute("SELECT name, file FROM pragma_database_list").fetchall()
    paths = {"app": Path(dict(db)["main"]), "source": Path(dict(db)["source"])}
    gold = gold_conn(paths["source"], paths["app"])
    sks = sk.skeletons(gold, CLINIC, n=30, seed=3)
    sks.append(
        {
            "id": "tr-999",
            "type": "lookup",
            "today": "2026-06-03",
            "plan": S(
                "train", "lookup", U("C-09999 환자", C("query_patient", chart_no="C-09999"))
            ),
        }
    )
    one, two = [], []
    a = sk.build_skeletons(gold, CLINIC, sks, one)
    b = sk.build_skeletons(gold, CLINIC, sks, two, jobs=2, paths=paths)
    gold.close()
    assert a and a == b and one == two and len(one) == 1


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
# 같은 source의 추가 단계(extra, seed 3) 지문 — 5차 보강 단계 생성기(BOOK_WORD_LOOK 등)를 고쳐도 그대로여야 한다(6차 표적
# 보강이 5차 결과를 바꾸지 않음, 4B RL 설계 §2.3). 5차 추가 단계를 일부러 바꿀 때만 고친다
EXTRA_PRINT = "f1a96892e60252ba"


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
    assert _print(more) == EXTRA_PRINT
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


def test_fix9_many_picks_homonym_names_by_size(rich):
    """보강 9단계의 여러 명 갈래 — 같은 이름 환자 수가 갈래 꼬리(MANY_SIZES)에 맞는 이름만 고르고, 뒤 턴 갈래는 앞 턴이
    다른 환자의 차트 조회다. 뼈대 대본은 빈 시간 → 이름 조회(초안 없음)"""
    path = rich.execute("SELECT file FROM pragma_database_list WHERE name = 'source'").fetchone()[
        0
    ]
    s = sqlite3.connect(path)
    s.executemany(
        "INSERT INTO emr_patients (id, chart_no, name, birth_date, sex, phone, registered_at,"
        " recall_cycle_months) VALUES (?, ?, ?, '1985-03-03', 'M', '010-9', '2024-01-01', 6)",
        [(i, f"C-{i:05d}", "오동명" if i < 23 else "육동명") for i in range(21, 28)],
    )
    s.commit()
    s.close()
    want = {"_many2": "오동명", "_many5": "육동명"}
    taken = _taken()
    days = sk.base_dates(rich, CLINIC, taken["day"] | taken["month"], 10**6, random.Random(1))
    for forced in (f for f in sk.FIX9_GEN if "_many" in f):
        for day in days:
            cx = sk._Cx(rich, CLINIC, day, random.Random(1), taken, ["스케일링"])
            if turns := sk._fx_late_end(cx, forced):
                break
        t, must = turns[-1]
        assert must["who"] == want[forced[-6:]] and f"{must['who']} 님" in t["user"]
        assert t["mode"] == sk.LATE_END and t["end"] is None
        assert [c["tool"] for c in t["calls"]] == ["free_slots", "query_patient"]
        assert (len(turns) == 2) == ("_next_" in forced)
        if len(turns) == 2:
            assert turns[0][0]["calls"][0]["args"]["chart_no"] not in ("C-00021", "C-00022")


def test_fix_stages_table_lists_every_stage_in_order():
    """보강 단계 표 — 모듈의 FIX<n>_STAGE가 빠짐없이 번호 순으로, 꼬리표·자리 표와 짝. 보강 5단계부터는 떼어 둔 환자
    추가분도 피한다"""
    names = sorted(
        (int(k[3:-6]), getattr(sk, k))
        for k in dir(sk)
        if k[:3] == "FIX" and k.endswith("_STAGE") and k[3:-6].isdigit()
    )
    assert [s for s, _t, _sl in sk.FIX_STAGES] == [v for _n, v in names]
    assert [(t, sl) for _s, t, sl in sk.FIX_STAGES] == [
        (getattr(sk, f"FIX{n}"), getattr(sk, f"FIX{n}_SLOTS")) for n, _v in names
    ]
    assert sk.LATE_STAGES == {getattr(sk, f"FIX{n}_STAGE") for n, _v in names if n >= 5}
    assert sk.FIX_TAGS == {getattr(sk, f"FIX{n}") for n, _v in names}


def test_doc_topics_read_documents_without_index(conn):
    """문서 질문 주제는 색인(ax_chunks)이 없어도 원본 문서에서 같은 규칙으로 — make index 전후로 뼈대가 같다"""
    path = conn.execute("SELECT file FROM pragma_database_list WHERE name = 'source'").fetchone()[
        0
    ]
    s = sqlite3.connect(path)
    s.execute(
        "INSERT INTO ax_documents (id, type, title, version, path, body) VALUES (1, 'faq',"
        " '휠체어 승강기 동선', 'v1', 'x.md', ?)",
        ("머리말\n## Q1. 임플란트 뒤 양치는 언제부터 하나요\n다음 날부터\n## 안내\n본문",),
    )
    s.commit()
    s.close()
    assert conn.execute("SELECT COUNT(*) FROM ax_chunks").fetchone()[0] == 0  # 색인 전
    topics = sk._doc_topics(type("Cx", (), {"conn": conn})())
    assert topics == [("휠체어 승강기 동선", "임플란트 뒤 양치는 언제부터 하나요")]


def test_fix10_overlap_slots_are_single_first_turn_lookups():
    """5차 뼈대(FIX10_SLOTS) — 낱말 겹침 갈래(ov_)는 OVERLAP_SAY로, 나머지 갈래는 정해 둔 생성기로. 새 단계는 맨
    뒤(앞 단계 뼈대가 그대로)"""
    from evaluation.finetune.tools import skeletons as sks

    assert sks.FIX_STAGES[-4] == (sks.FIX10_STAGE, sks.FIX10, sks.FIX10_SLOTS)
    assert sks.FIX_STAGES[-3] == (sks.FIX11_STAGE, sks.FIX11, sks.FIX11_SLOTS)
    assert set(sks.FIX10_GEN) == {forced for _t, forced in sks.FIX10_SLOTS}
    assert set(sks.OVERLAP_SAY) == {f for f in sks.FIX10_GEN if f.startswith("ov_")}
    gens = {f: g.__name__ for f, g in sks.FIX10_GEN.items() if not f.startswith("ov_")}
    assert gens == {
        "proc_unknown_more": "_fx_proc_fail",
        "proc_unknown_more_look": "_fx_proc_fail",
        "long_homonym": "_fx_long",
        "long_other": "_fx_long",
        "long_nochart": "_fx_long",
        "long_ref": "_fx_long",
        "after_other": "_fx_after_other",
        "proc_fix": "_fx_proc_fix",
        "proc_fix_look": "_fx_proc_fix",
    }
    assert sum(sks.FIX10_SLOTS.values()) >= 40


def test_fix12_seeds_keep_their_shape():
    """보강 12단계(맨 뒤 단계) 씨앗이 메울 모양으로 읽힌다 — 마지막 말의 예약 말은 asks_draft가 읽되 예약 낱말 없는
    "M시로 해 줘"(intent other), 첫 턴 조회는 날짜 없는 예약 낱말(book_nodate), 쓰기 거절은 지시어·이름 없이, 별칭 시술
    말은 등록 이름·학습 시술 말이 들지 않고 별칭 하나로만 풀린다"""
    from generator.master import PROCEDURES

    assert sk.FIX_STAGES[-2] == (sk.FIX12_STAGE, sk.FIX12, sk.FIX12_SLOTS)
    assert sk.FIX_STAGES[-1] == (sk.FIX13_STAGE, sk.FIX13, sk.FIX13_SLOTS)
    assert set(sk.FIX13_GEN) == {forced for _t, forced in sk.FIX13_SLOTS}
    assert set(sk.FIX12_GEN) == {forced for _t, forced in sk.FIX12_SLOTS}
    for say in sk.PICK_SAY2:
        text = say.format(t="4시 반으로")
        assert asks_draft(text) and kinds.intent(text) == "other", text
    for say in sk.CHART_ALIAS_SAY:  # 보강 13단계 — 지시어 + 별칭 예약, "초안" 없이
        text = say.format(
            day="12월 3일", t=" 오전", alias="불소", alias_ro="불소로", book="잡아 줘"
        )
        assert asks_draft(text) and "초안" not in text, text
        assert kinds.intent(text) == "book" and kinds.ref_mode(text, []) == "pronoun", text
    for _tool, _args, text, word in sk.BOOK_WORD_LOOK:
        assert word in text and kinds.ask_intent(text, []) == "book_nodate", text
    for text in sk.REFUSE_PLAIN_SAY:
        assert kinds.intent(text) == "refuse" and kinds.ref_mode(text, []) == "none", text
    names = {p["name"]: json.loads(p["aliases"] or "[]") for p in PROCEDURES}
    words = (*names, *sk.PROC_AMBIGUOUS, *sk.PROC_UNKNOWN)
    for proc, alias in sk.ALIAS_SAY.items():
        assert alias in names[proc] and not any(w in alias for w in words), alias
        assert sum(alias in a for a in names.values()) == 1

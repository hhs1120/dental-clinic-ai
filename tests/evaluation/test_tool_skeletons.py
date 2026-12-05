"""툴콜링 train 뼈대(evaluation/finetune/tools/skeletons.py, 튜닝 설계 §5.1) — 옮긴 기준일, 분할 격리, 드문 경우 수.
emr_bridge 테스트의 손으로 만든 source에 환자·예약·청구를 더해 쓴다. 격리 키는 커밋한 dev·test JSON에서."""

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

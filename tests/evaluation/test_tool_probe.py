"""probe(evaluation/finetune/tools/probe.py) — 시험지 뼈대의 갈래·몫·크기 규칙(4B RL 설계 §6.2·§6.4·§6.5)"""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import json
import math
from collections import Counter
from datetime import date

import pytest

from evaluation.assistant_reserve import largest_remainder
from evaluation.finetune.tools import kinds
from evaluation.finetune.tools import probe as pr
from evaluation.finetune.tools import skeletons as sks
from generator.verify import assistant_scenarios as v
from generator.verify.assistant_scenarios import scenario_keys
from tests.evaluation.test_tool_skeletons import CLINIC, _taken, conn, rich, src

MONTHS = (
    "2026-06",
    "2026-07",
)  # 손으로 만든 source의 기준일 범위 안에서 기준일 창이 들어가는 두 달
PROBE = {
    "C-00003",
    "C-00004",
    "C-00005",
    "C-00006",
    "C-00008",
}  # 시험지 환자(손으로 만든 source의 환자 일부)


def test_family_examples():
    assert pr.family("- → query_patient(name) [첫 턴]") == "F2"
    assert pr.family("query_patient#many → find_calls(wants_appt=true)") == "F7"
    assert (
        pr.family("query_patient > draft_appointment!unknown_procedure → draft_appointment")
        == "F8"
    )
    assert pr.family("- → done_tools [book_nodate]") == "F6"


def test_family_covers_every_rule():
    fam = {
        "- → ask_records [첫 턴]": "F1",
        "- → query_patient(chart_no) [첫 턴]": "F1",
        "find_calls → query_patient(chart_no)": "F1",  # 앞 호출이 있어도 조회 호출이면 F1
        "- → draft_appointment(window)": "F3",
        "query_patient#pick > find_calls → draft_appointment(source_call_uid)": "F3",
        "- → free_slots(date_to) [첫 턴 · look]": "F4",
        "query_patient > free_slots → draft_appointment(start)": "F3",  # 끝 행동이 초안
        "query_patient#pick > find_calls → free_slots": "F4",
        "draft_appointment → done_tools [book]": "F5",
        "query_patient#none → done_tools [book]": "F5",  # 0명 조회 뒤 끝은 결과 뒤 끝
        "query_patient#many → unbooked_requests": "F7",
        "free_slots!unknown_procedure → free_slots": "F8",
        "free_slots!unknown_procedure#nomatch → done_tools [look]": "F8",
    }
    for kind, f in fam.items():
        assert pr.family(kind) == f, kind


def test_quotas():
    assert pr.quotas(1200) == {
        "F1": 216,
        "F2": 120,
        "F3": 264,
        "F4": 144,
        "F5": 192,
        "F6": 144,
        "F7": 48,
        "F8": 72,
    }
    assert pr.quotas(1200) is not pr.FAMILY_QUOTA_1200  # 호출 쪽이 고쳐도 상수가 안 바뀐다
    q = pr.quotas(1500)
    assert sum(q.values()) == 1500
    assert q == {f: n * 5 // 4 for f, n in pr.FAMILY_QUOTA_1200.items()}  # 1.25배(모두 정수)
    # 그 밖의 합은 비율 최대 나머지
    odd = pr.quotas(1001)
    assert sum(odd.values()) == 1001
    assert odd == largest_remainder(
        {f: n * 1001 / 1200 for f, n in pr.FAMILY_QUOTA_1200.items()}, 1001
    )


def test_size_rule():
    assert pr.size_rule({f: q for f, q in pr.quotas(1500).items()}) == 1500
    assert pr.size_rule({**pr.quotas(1500), "F7": 50}) == 1200
    # 채움 비교 기준은 몫 — 1.5배 몫을 못 채워도 1,200 몫을 채우면 1,200
    assert pr.size_rule(pr.quotas(1200)) == 1200
    # 모자란 18은 F1·F5에 나눠 받는다 — F1·F5에 여유가 있으면 1,200, 없으면 채운 수(F17)
    assert pr.size_rule({**pr.quotas(1200), "F7": 30, "F1": 216 + 18, "F5": 192 + 18}) == 1200
    assert pr.size_rule({**pr.quotas(1200), "F7": 30}) == 1182
    # F1이 몫 그대로라 못 받으면 F5가 받는다(거꾸로도) — 한쪽 여유만 있어도 1,200
    assert pr.size_rule({**pr.quotas(1200), "F7": 30, "F5": 192 + 100}) == 1200
    assert pr.size_rule({**pr.quotas(1200), "F7": 30, "F1": 216 + 100}) == 1200
    assert (
        pr.size_rule({**pr.quotas(1200), "F7": 30, "F5": 192 + 10}) == 1192
    )  # 받을 수 있는 만큼만
    # 한 갈래도 못 채움(0)이어도 같은 규칙, 1,200 아래로 내려도 규칙을 안 바꾼다
    assert pr.size_rule({**pr.quotas(1200), "F7": 0}) == 1200 - 48
    # 갈래가 채움 표에 없으면 0
    assert pr.size_rule({f: q for f, q in pr.quotas(1200).items() if f != "F7"}) == 1200 - 48


def test_probe_skeletons_path_is_verifys():
    assert pr.PROBE_SKELETONS is v.PROBE_SKELETONS_FILE
    assert pr.PROBE_SKELETONS.name == "skeletons_probe.json"


def test_lines_follow_scripts_and_families():
    """뼈대 한 턴의 대본(capture.script_for) 줄마다 갈래 — 이름 조회가 앞에 붙고 끝 줄은 결과 뒤 끝"""
    draft = {"chart_no": "C-00003", "date": "2026-06-10", "procedure": "스케일링", "staff": None}
    sk = {
        "plan": [
            "train",
            "booking",
            {
                "user": "박민수 님 내일 오전에 잡아 줘",
                "calls": [{"draft": draft, "when": ["am"]}],
                "end": None,
                "ref": None,
                "who": "박민수",
            },
            {"user": "그냥 끝", "calls": [], "end": {"no_write": True}, "ref": None, "who": None},
        ]
    }
    got = [(x["turn"], x["call"], x["family"]) for x in pr.lines(sk)]
    assert got == [(0, 0, "F2"), (0, 1, "F3"), (0, 2, "F5"), (1, 0, "F6")]


def test_inside_months_checks_gold_days_months_and_window():
    def sk(today, day=None, month=None):
        args = {"date": day} if day else {"month": month}
        tool = "prep_rows" if day else "recon_days"
        return {"today": today, "turns": [{"gold": {"tools": [tool], "args": args, "end": None}}]}

    assert pr.inside_months(sk("2026-01-21", day="2026-01-22"))
    assert not pr.inside_months(sk("2026-01-21", day="2026-03-02"))  # 정답 날이 밖
    assert not pr.inside_months(sk("2026-01-21", month="2026-04"))  # 달 인자가 밖
    assert not pr.inside_months(sk("2025-12-29", day="2026-01-02"))  # 기준일 창이 12월에 걸림
    assert not pr.inside_months(sk("2026-02-20", day="2026-02-21"))  # 창이 3월에 걸림


def test_failed_calls_mark_their_code_whatever_it_is():
    """실패한 호출 뒤 줄은 코드가 시술 이름이 아니어도 앞 호출에 !코드가 붙어 회복 F8(kinds.prior_of)"""
    fail = {"args": {"chart_no": "C-00003", "date": "2026-06-10", "procedure": "스케일링"}}
    for code in ("no_slot", "unknown_procedure"):
        t = {
            "user": "C-00003 내일 잡아 줘",
            "calls": [],
            "end": {"no_write": True},
            "ref": None,
            "who": "C-00003",
            "fail": {**fail, "code": code},
        }
        got = pr.lines({"plan": ["train", "booking", t]})
        assert [x["family"] for x in got] == ["F3", "F8"], code
        assert got[1]["kind"] == f"draft_appointment!{code} → done_tools"


def test_recovery_without_a_callable_turn_is_counted():
    t = {"user": "x", "calls": [], "end": None, "ref": None, "who": None, "said_proc": "임플"}
    rejects = Counter()
    pr.lines({"plan": ["train", "booking", t]}, rejects)
    assert rejects["회복 호출 자리 없음(said_proc)"] == 1


def _make(rich, n=6, **kw):
    return pr.make_skeletons(
        rich,
        CLINIC,
        _taken(),
        5,
        probe=PROBE,
        months=MONTHS,
        texts=[],
        target=n,
        **{"base": [], **kw},
    )


def test_probe_skeletons_inside_months_and_probe_patients(rich):
    out = _make(rich)
    assert out
    assert [s["id"] for s in out] == [f"pb-{i:03d}" for i in range(1, len(out) + 1)]
    built = {b["id"]: b for b in sks.build_skeletons(rich, CLINIC, out)}
    assert set(built) == {s["id"] for s in out}
    for s in out:
        b = built[s["id"]]
        keys = scenario_keys(b)
        days = {d.isoformat()[:7] for d in v.window_days(date.fromisoformat(s["today"]))}
        assert days <= set(MONTHS)  # 기준일 창
        assert {d[:7] for d in keys["day"]} | keys["month"] <= set(MONTHS)  # 정답 날·달
        assert keys["patient"] <= PROBE  # 정답 환자
        assert pr.inside_months(b, MONTHS)
        assert s["stage"] == pr.PROBE_STAGE and s["family"] in pr.FAMILY_QUOTA_1200
        # 고른 줄은 그 뼈대 줄 중 그 갈래의 하나
        ls = [(x["turn"], x["call"]) for x in pr.lines(s) if x["family"] == s["family"]]
        assert (s["line"]["turn"], s["line"]["call"]) in ls
    assert len({sks.plan_key(s["plan"]) for s in out}) == len(out)  # 서로 같은 뼈대 없음


def test_probe_skeletons_skip_existing_plans(rich):
    first = _make(rich, 3)
    again = _make(rich, 3, base=first)
    assert not {sks.plan_key(s["plan"]) for s in first} & {sks.plan_key(s["plan"]) for s in again}


def test_probe_skeletons_fill_quota_times_over_and_are_deterministic(rich):
    a = _make(rich)
    fill = Counter(s["family"] for s in a)
    need = pr.need(6)
    assert all(fill[f] <= n for f, n in need.items())  # 갈래 몫(× PROBE_OVER)을 넘지 않는다
    everyone = {c for (c,) in rich.execute("SELECT chart_no FROM source.emr_patients")}
    big = pr.make_skeletons(
        rich, CLINIC, _taken(), 5, probe=everyone, months=MONTHS, texts=[], base=[], target=40
    )
    got = {s["family"] for s in big}
    assert {"F1", "F3", "F4", "F5", "F6"} <= got <= set(pr.FAMILY_QUOTA_1200)  # 갈래를 고루 뽑는다
    assert json.dumps(a) == json.dumps(_make(rich))


def test_need_is_quota_times_over():
    q = pr.quotas(pr.PROBE_TARGET)
    n = pr.need()
    assert n["F1"] == 351 and n["F7"] == 78  # 270 × 1.3, 60 × 1.3
    assert all(n[f] == math.ceil(round(q[f] * pr.PROBE_OVER, 6)) for f in q)


def test_no_probe_patients_means_nothing_to_draw(rich):
    with pytest.raises(ValueError, match="시험지 환자"):
        pr.make_skeletons(rich, CLINIC, _taken(), 5, probe=set(), months=MONTHS, base=[])

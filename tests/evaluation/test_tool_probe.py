"""probe(evaluation/finetune/tools/probe.py) — 시험지 뼈대의 갈래·몫·크기 규칙(4B RL 설계 §6.2·§6.4·§6.5)"""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import hashlib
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
    # 셈은 남긴 뼈대 기준 — 턴이 둘이어도 뼈대 하나, 회복 없는 뼈대는 세지 않는다
    ok = {**t, "said_proc": None}
    assert (
        pr.recovery_misses([{"plan": ["train", "booking", t, t]}, {"plan": ["a", "b", ok]}]) == 1
    )


def test_draw_does_not_count_recovery_of_dropped_attempts(rich, monkeypatch):
    """뽑기(make_skeletons)는 뽑다 버린 시도의 회복 자리 셈을 rejects에 섞지 않는다"""
    seen = []
    real = pr.lines
    monkeypatch.setattr(pr, "lines", lambda sk, rejects=None: seen.append(rejects) or real(sk))
    assert _make(rich, 3) and seen and all(r is None for r in seen)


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


# GRPO 말투 지시(prompts/tool_train_phrasing_grpo.md)의 특징 낱말 — 처음 보는 말투 지시에 들어가면 G·K가 묶음에서
# 본 말투가 시험지에서 "처음"이 되지 않는다(4B RL 설계 §6.3)
GRPO_FEATURE_WORDS = (
    "어순",
    "군말",
    "돌려 말",
    "끝맺음",
    "서로 다른 사람",
    "데스크에서 쓰는 말",
    "잠깐만",
    "혹시 바쁘면",
    "손님 기다리셔서",
)


def test_grpo_feature_words_are_in_the_grpo_prompt():
    grpo = (pr.ROOT / "prompts" / "tool_train_phrasing_grpo.md").read_text(encoding="utf-8")
    assert [w for w in GRPO_FEATURE_WORDS if w not in grpo] == []


def test_probe_prompt_path():
    assert pr.PROBE_PROMPT == pr.ROOT / "prompts" / "tool_probe_phrasing.md"
    assert pr.PROBE_PROMPT.is_file()


def test_probe_prompt_excludes_grpo_prompt_features():
    text = pr.PROBE_PROMPT.read_text(encoding="utf-8")
    assert [w for w in GRPO_FEATURE_WORDS if w in text] == []


def test_probe_prompt_names_the_probe_features():
    """§6.3 지시가 적을 특징: 메모·메신저 투, 높임과 말끝 섞기, 드문 동사, must 값 글자 그대로"""
    text = pr.PROBE_PROMPT.read_text(encoding="utf-8")
    assert all(w in text for w in ("메모", "메신저", "높임", "말끝", "글자 그대로"))


def test_phrase_clauses_of_texts_are_found_in_a_prompt():
    """dev 절 검사 함수의 동작 — 절이 지시에 있으면 걸리고 없으면 통과"""
    got = pr.prompt_dev_phrases(
        "이분 원장님께서 꼭 보자고 하셨거든요 참고",
        ["이분 원장님께서 꼭 보자고 하셨거든, 잡아 줘"],
    )
    assert got and all(len(p) >= 8 for p in got)
    assert (
        pr.prompt_dev_phrases("메모 투로 쓴다", ["이분 원장님께서 꼭 보자고 하셨거든, 잡아 줘"])
        == []
    )


def test_probe_prompt_has_no_dev_clause():
    """dev·dev2 직원 말의 8자 이상 절(이름·날짜·시술 뺀 것 — grpo_pool.dev2_phrases 방식)이 지시에 없다. test·test2는
    읽지 않는다(load_scenarios는 분할 이름 그대로만 거른다)"""
    from evaluation.assistant import load_scenarios

    texts = [t["user"] for sp in ("dev", "dev2") for s in load_scenarios(sp) for t in s["turns"]]
    assert len(texts) > 100
    assert pr.prompt_dev_phrases(pr.PROBE_PROMPT.read_text(encoding="utf-8"), texts) == []


# ── audit --probe(4B RL 설계 §6.5) — 생성 코드보다 먼저 ─────────────────────────


def _input(users: list[str], said: str) -> str:
    """backend.assistant._input과 같은 모양의 도구 단계 입력 글(답은 짧게)"""
    parts = []
    if users:
        parts.append("앞 대화:\n" + "\n".join(f"직원: {u}\nAI 비서: 확인했습니다." for u in users))
    parts += ["오늘: 2026-01-21(수)\n날짜 표:", f"이번 말: {said}"]
    return '<external_data source="input">\n' + "\n\n".join(parts) + "\n</external_data>"


def _row(rid, users, said, chart="C-00003", target=None):
    return {
        "id": rid,
        "prompt": [
            {"role": "system", "content": "지침"},
            {"role": "user", "content": _input(users, said)},
        ],
        "tools": [],
        "gold_turn": {"tools": ["query_patient"], "args": {"chart_no": chart}, "end": None},
        "target": target or {"name": "query_patient", "args": {"chart_no": chart}},
        "prior_calls": [],
        "meta": {"turn": len(users)},
    }


def test_audit_staff_texts_are_history_users_and_said():
    from evaluation.finetune.tools import audit

    row = _row("pb-001-f:2", ["박민수 님 봐 줘", "그분 내일 잡아"], "아니 모레로")
    assert audit.staff_texts(row) == ["박민수 님 봐 줘", "그분 내일 잡아", "아니 모레로"]
    assert audit.staff_texts(_row("pb-002-f:1", [], "박민수 님 봐 줘")) == ["박민수 님 봐 줘"]


def test_audit_probe_sentences_same_or_similar():
    from evaluation.finetune.tools import audit

    refs = audit.probe_refs(["박민수 님 내일 스케일링 잡아 줘", "청구 목록 보여 줘"])
    same = audit.probe_row_problems(
        _row("a", [], "박민수 님  내일 스케일링 잡아 줘"), refs, set(), {"C-00003"}, None
    )
    assert same == ["같은 문장"]  # 띄어쓰기만 다르면 같은 문장
    like = audit.probe_row_problems(
        _row("b", [], "박민수 님 내일 스케일링 잡아 줘요"), refs, set(), {"C-00003"}, None
    )
    assert like == ["닮은 문장"]  # skeletons.SIMILAR 이상
    far = audit.probe_row_problems(
        _row("c", [], "박민수 모레 스케일링 ㄱㄱ"), refs, set(), {"C-00003"}, None
    )
    assert far == []
    # 앞 대화의 직원 말도 본다
    hist = audit.probe_row_problems(
        _row("d", ["청구 목록 보여 줘"], "다른 거"), refs, set(), {"C-00003"}, None
    )
    assert hist == ["같은 문장"]


def test_audit_probe_dev_clauses():
    from evaluation.finetune.tools import audit, grpo_pool

    phrases = grpo_pool.dev2_phrases(["이분 원장님께서 꼭 보자고 하셨거든, 잡아 줘"])
    refs = audit.probe_refs([])
    bad = audit.probe_row_problems(
        _row("a", [], "박민수 님 이분 원장님께서 꼭 보자고 하셨거든 내일로"),
        refs,
        phrases,
        {"C-00003"},
        None,
    )
    assert len(bad) == 1 and bad[0].startswith("dev 구절 ")
    ok = audit.probe_row_problems(
        _row("b", [], "박민수 님 내일로"), refs, phrases, {"C-00003"}, None
    )
    assert ok == []


def test_audit_probe_patients_only_probe_in_gold_and_staff_words():
    from evaluation.finetune.tools import audit

    names = {
        "C-00003": "박민수",
        "C-00004": "최지은",
        "C-00005": "박민수",
    }  # 동명이인은 가릴 수 없어 뺀다
    others = audit.other_names(names, {"C-00003"})
    refs = audit.probe_refs([])

    def bad(row):
        return audit.probe_row_problems(row, refs, set(), {"C-00003"}, others)

    assert bad(_row("a", [], "박민수 님 봐 줘")) == []
    assert bad(_row("b", ["최지은 님 봐 줘"], "그분 내일")) == ["직원 말 환자 이름 최지은"]
    assert bad(_row("c", [], "C-00004 봐 줘")) == ["직원 말 환자 C-00004"]
    assert bad(_row("d", [], "그분 봐 줘", chart="C-00004")) == ["정답 환자 C-00004"]
    # 이름은 낱말째 — 다른 낱말 안의 같은 글자는 아니다
    assert bad(_row("e", [], "박최지은 님 봐 줘")) == []
    rows = [_row("f", [], "C-00004 봐 줘"), _row("g", [], "박민수 님 봐 줘")]
    assert audit.check_probe_rows(rows, refs, set(), {"C-00003"}, others) == [
        "f 직원 말 환자 C-00004"
    ]


def test_audit_probe_plans_differ_from_other_skeletons():
    from evaluation.finetune.tools import audit

    plan = ["train", "lookup", {"user": "x"}]
    probe = [{"id": "pb-001", "plan": plan}, {"id": "pb-002", "plan": [*plan[:2], {"user": "y"}]}]
    assert audit.check_probe_plans(probe, [{"id": "tr-001", "plan": list(plan)}]) == [
        "pb-001 같은 plan"
    ]


def test_audit_cli_probe_flag(monkeypatch):
    from evaluation.finetune.tools import audit

    monkeypatch.setattr(audit, "probe_main", lambda: 7)
    assert audit.main(["--probe"]) == 7
    with pytest.raises(SystemExit):
        audit.main(["--probe", "--grpo"])
    with pytest.raises(SystemExit):
        audit.main(["--probe", "--data", "r6"])


# ── probe build — 짝·블라인드 검사·몫 자르기·낯섦·봉인(4B RL 설계 §6.1~§6.5) ─────────────


@pytest.fixture
def made(conn, tmp_path, monkeypatch):
    """examples 테스트의 손으로 만든 뼈대·말투(변형 둘째 = 첫째 말 뒤에 "~")"""
    from evaluation.finetune.tools import examples as ex
    from tests.evaluation import test_tool_examples as tex

    none = {k: set() for k in ("patient", "day", "month", "reserved", "reserved_more")}
    monkeypatch.setattr(ex.sks, "taken_keys", lambda: none)
    conn.commit()
    skels = tex._sks(conn)
    kw = {
        "app_db": tmp_path / "a.sqlite",
        "source_db": tmp_path / "s.sqlite",
        "clinic": tex.CLINIC,
    }
    familiar = {e["item"]: e for e in tex._cache(skels)}
    return skels, familiar, kw


def _unseen(familiar, change=None):
    """처음 보는 쪽 캐시 모양(직원 말만) — 익숙한 쪽 둘째 변형의 말, change(뼈대 id, 턴, 말) → 바꾼 말"""
    out = {}
    for item, e in familiar.items():
        turns = [{"user": t["user"]} for t in e["output"]["variants"][1]["turns"]]
        if change:
            turns = [{"user": change(item, k, t["user"])} for k, t in enumerate(turns)]
        out[item] = {"output": {"variants": [{"turns": turns}]}, "cards": e["cards"]}
    return out


def test_probe_pair_differs_only_in_user_turns(made):
    from evaluation.finetune.tools import audit

    skels, familiar, kw = made
    pairs, drops = pr.pair_rows(
        skels, familiar, _unseen(familiar), seed=7, procs=(), taken=set(), **kw
    )
    assert len(pairs) == len(skels) and not drops
    by_id = {s["id"]: s for s in skels}
    for f, u in pairs:
        assert (f["meta"]["side"], u["meta"]["side"]) == ("familiar", "unseen")
        pair = f["meta"]["pair"]
        assert u["meta"]["pair"] == pair and pair in by_id
        assert f["id"].startswith(f"{pair}-f:") and u["id"] == f["id"].replace("-f:", "-u:")
        for k in ("family", "cluster", "kind", "must", "turn"):
            assert f["meta"][k] == u["meta"][k]
        assert f["meta"]["cluster"] == pr.cluster_of(by_id[pair])
        assert f["meta"]["family"] == pr.family(kinds.pick_kind(f))
        # 프롬프트에서 role user 글만 다르고 나머지는 바이트 같다
        assert len(f["prompt"]) == len(u["prompt"])
        for a, b in zip(f["prompt"], u["prompt"], strict=True):
            assert a["role"] == b["role"]
            if a["role"] != "user":
                assert json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)
        for k in ("tools", "target", "gold_turn", "prior_calls"):
            assert json.dumps(f[k], ensure_ascii=False) == json.dumps(u[k], ensure_ascii=False)
        # user 글 안에서도 직원 말만 다르다 — 앞 답·카드는 같고, 직원 말을 되돌리면 글자째 같다
        fu, uu = audit.staff_texts(f), audit.staff_texts(u)
        assert fu != uu and all(x.endswith("~") for x in uu)
        pf, pu = kinds.parse_input(kinds.input_text(f)), kinds.parse_input(kinds.input_text(u))
        assert [(t["reply"], t["cards"]) for t in pf["turns"]] == [
            (t["reply"], t["cards"]) for t in pu["turns"]
        ]
        assert pr.swap_users(u, uu, fu)["prompt"] == f["prompt"]
    # 앞 호출에 ask_records가 있는 줄(질문 글이 익숙한 말)은 고르지 않는다
    assert not any(c["name"] == "ask_records" for f, _u in pairs for c in f["prior_calls"])


def test_probe_pair_dropped_when_unseen_changes_input_reading(made):
    """처음 보는 말이 입력 읽기(상황 열쇠)를 바꾸면 짝째 빠진다 — 예약 말이 빠진 초안 턴"""
    skels, familiar, kw = made
    booking = {s["id"] for s in skels if s["type"] == "booking"}
    for s in skels:
        if s["id"] in booking:
            s["family"], s["line"] = "F3", {"turn": 1, "call": 0}  # 초안 줄을 고르게

    def change(item, k, user):
        return "수요일 오후 레진은 어때" if item in booking and k == 1 else user

    pairs, drops = pr.pair_rows(
        skels, familiar, _unseen(familiar, change), seed=7, procs=(), taken=set(), **kw
    )
    got = {f["meta"]["pair"] for f, _u in pairs}
    assert booking and not got & booking
    assert got == {s["id"] for s in skels} - booking
    assert sum(drops.values()) == len(booking)


def test_probe_pair_needs_a_passing_variant_on_both_sides(made):
    """두 쪽 모두 통과 변형의 첫째를 쓴다 — 한쪽이라도 없으면 짝째 버린다(§6.2)"""
    skels, familiar, kw = made
    unseen = _unseen(familiar)
    a, b = skels[0]["id"], skels[1]["id"]
    del unseen[a]
    unseen[b] = {"output": {"variants": []}, "cards": unseen[b]["cards"]}
    fam = dict(familiar)
    c = skels[2]["id"]
    fam[c] = {**fam[c], "output": {"variants": []}}
    pairs, drops = pr.pair_rows(skels, fam, unseen, seed=7, procs=(), taken=set(), **kw)
    assert {f["meta"]["pair"] for f, _u in pairs} == {s["id"] for s in skels} - {a, b, c}
    assert drops == {"처음 보는 쪽 통과 변형 없음": 2, "익숙한 쪽 통과 변형 없음": 1}
    assert pr.first_variant({"output": {"variants": [{"turns": 1}, {"turns": 2}]}}) == {"turns": 1}
    assert pr.first_variant(None) is None


def test_probe_side_jobs_use_probe_variants_and_users_only(made):
    from evaluation.finetune.tools import phrasing

    skels, _familiar, _kw = made
    sk = skels[1]
    facts = [{"result_brief": ["query_patient: 1명"], "cards": []} for _ in sk["seeds"]]
    payload, checks = phrasing.job_input(sk, facts)
    x = {"item": sk["id"], "payload": payload, "checks": checks}
    fam, uns = pr.side_input(sk, x, "familiar"), pr.side_input(sk, x, "unseen")
    assert fam["payload"]["variants"] == uns["payload"]["variants"] == pr.PROBE_VARIANTS
    assert "users_only" not in fam["checks"] and uns["checks"]["users_only"] is True
    assert fam["checks"]["min_variants"] == 1  # 익숙한 쪽도 통과 변형 하나면 된다(§6.2)
    assert "min_variants" not in uns["checks"]  # 처음 보는 쪽은 users_only로 이미 1
    assert fam["payload"]["turns"] == payload["turns"]


def test_probe_unseen_import_stops_on_mixed_or_foreign_source(tmp_path):
    assert pr.source_problem(["gemini-cli:pro", "gemini-cli:pro"]) is None
    assert pr.source_problem([]) is None
    assert "등급" in pr.source_problem(["gemini-cli:pro", "gemini-cli:flash"])
    assert pr.source_problem(["claude-code"]) is not None
    assert pr.source_problem(["gemini-cli:"]) is not None
    res = tmp_path / "results"
    res.mkdir()
    lines = [
        {"key": "k1", "output": {}, "source": "gemini-cli:pro"},
        {"key": "k2", "output": {}, "source": "gemini-cli:flash"},
    ]
    (res / "phrasing-000.gemini.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8"
    )
    assert pr.import_side("unseen", root=tmp_path) == 1
    assert (res / "phrasing-000.gemini.jsonl").exists()  # 들여오지 않고 멈춘다
    assert not (tmp_path / "cache.jsonl").exists()


def _pair(n, family="F1", kind="k", side_rows=True):
    pid = f"pb-{n:03d}"
    meta = {"pair": pid, "family": family, "kind": kind, "cluster": "sk:" + pid}
    return [
        {"id": f"{pid}-f:1", "meta": {**meta, "side": "familiar"}},
        {"id": f"{pid}-u:1", "meta": {**meta, "side": "unseen"}},
    ]


def test_trim_follows_quota_order():
    """1.3배에서 갈래 몫만큼, 갈래 안은 표본 층을 돌아가며 — 같은 씨앗이면 같은 결과, 몫 없는 갈래는 0"""
    pairs = [_pair(i, "F1", "a") for i in range(1, 6)] + [_pair(i, "F1", "b") for i in range(6, 8)]
    pairs += [_pair(i, "F1", "c") for i in range(8, 9)]
    pairs += [_pair(i, "F7", "z") for i in range(9, 12)] + [_pair(12, "F8", "y")]
    got = pr.trim(pairs, {"F1": 3, "F7": 2}, seed=5)
    fam = Counter(p[0]["meta"]["family"] for p in got)
    assert fam == {"F1": 3, "F7": 2}
    assert Counter(p[0]["meta"]["kind"] for p in got if p[0]["meta"]["family"] == "F1") == {
        "a": 1,
        "b": 1,
        "c": 1,
    }  # 층을 돌아가며 하나씩
    more = pr.trim(pairs, {"F1": 6}, seed=5)
    kinds_ = Counter(p[0]["meta"]["kind"] for p in more)
    assert kinds_ == {"a": 3, "b": 2, "c": 1}  # 작은 층이 다 쓰이면 남은 층에서 계속
    assert [p[0]["id"] for p in got] == [
        p[0]["id"] for p in pr.trim(pairs, {"F1": 3, "F7": 2}, seed=5)
    ]
    assert [p[0]["meta"]["pair"] for p in got] == sorted(p[0]["meta"]["pair"] for p in got)
    assert all(len(p) == 2 for p in got)  # 짝은 함께 남는다


def test_plan_quotas_sum_is_size_rule():
    full = pr.quotas(pr.PROBE_TARGET)
    assert pr.plan_quotas(full) == full
    base = pr.quotas(pr.PROBE_FLOOR)
    for fill in (
        {**base, "F7": 30, "F1": 216 + 18, "F5": 192 + 18},
        {**base, "F7": 30},
        {**base, "F7": 30, "F5": 192 + 100},
        {**base, "F7": 30, "F5": 192 + 10},
        {**base, "F8": 0, "F7": 0, "F1": 500, "F5": 500},
    ):
        q = pr.plan_quotas(fill)
        assert sum(q.values()) == pr.size_rule(fill)
        assert all(q[f] <= fill.get(f, 0) for f in q)  # 있는 만큼만
        assert all(q[f] == min(base[f], fill.get(f, 0)) for f in q if f not in pr.SHARE_FAMILIES)


def test_novelty_ignores_must_values():
    assert pr.novelty(
        ["김철수 님 내일 스케일링 ㄱㄱ"],
        ["김철수 님 내일 스케일링 잡아 줘"],
        [["김철수", "내일", "스케일링"]],
    ) == [1.0]


def test_novelty_counts_word_pairs_missing_from_ref():
    must = [["김철수", "내일", "스케일링"]]
    ref = ["박영희 님 내일 스케일링 잡아 줘"]
    assert pr.novelty(["김철수 님 내일 스케일링 잡아 줘"], ref, must) == [
        0.0
    ]  # must 말만 다르면 0
    half = pr.novelty(["김철수 님 내일 스케일링 잡아 둬"], ref, must)
    assert half == [0.5]  # 님 잡아 ✓ · 잡아 둬 ✗
    # 턴 사이(줄바꿈)는 묶지 않는다
    assert pr.novelty(["님 잡아\n줘"], ["님 잡아 줘"], [[]]) == [0.0]


def _side_row(side, users, said, must):
    r = _row(f"pb-001-{side[0]}:1", users, said)
    r["meta"] |= {"side": side, "must": must}
    return r


def test_manip_check_thresholds():
    assert (pr.MANIP_SFT_MIN, pr.MANIP_POOL_MIN) == (0.10, 0.05)
    must = ["박민수", "내일"]
    rows = [
        _side_row("familiar", [], "박민수 님 내일 잡아 줘", must),
        _side_row("unseen", [], "박민수 내일 ㄱㄱ 부탁염", must),
    ]
    sft = ["최지은 님 내일 잡아 줘"]
    got = pr.manip_check(rows, sft, sft)
    assert got["sft"] == got["pool"] == 1.0 and got["ok"]
    # 묶음 글에 처음 보는 쪽 말투가 있으면 묶음 기준 차가 0 — 둘 다 넘어야 ok
    got = pr.manip_check(rows, sft, sft + ["ㄱㄱ 부탁염"])
    assert got["sft"] == 1.0 and got["pool"] == 0.0 and not got["ok"]
    assert set(got) == {"sft", "pool", "pool_self", "ok"}
    assert pr.manip_check(rows, ["ㄱㄱ 부탁염"], sft)["ok"] is False


def _refs(folder, text="a"):
    for n in pr.SEAL_REF_FILES:
        (folder / n).write_text(f'{{"id": "{n}-{text}"}}\n', encoding="utf-8")


def test_seal_refuses_before_r6_text_final(tmp_path):
    """build가 남긴 기록(시험지·비교 줄 파일 전부 sha256)과 지금 파일이 같고 audit --probe가 통과해야 봉인 — 비교 파일이
    없거나 build 뒤 바뀌었거나, 시험지가 바뀌었거나, audit이 실패하면 멈춤"""
    ok = lambda: True  # noqa: E731
    assert set(pr.SEAL_REF_FILES) >= {"sft_train.jsonl", pr.pool6_rows().name}
    with pytest.raises(ValueError, match="build"):
        pr.seal(tmp_path, audit_ok=ok)
    (tmp_path / "probe.jsonl").write_text('{"id": "pb-001-f:1"}\n', encoding="utf-8")
    pr.write_record(tmp_path)  # 비교 파일 없을 때 build
    with pytest.raises(ValueError, match="sft_train"):
        pr.seal(tmp_path, audit_ok=ok)
    _refs(tmp_path)
    with pytest.raises(ValueError, match="sft_train"):
        pr.seal(tmp_path, audit_ok=ok)  # 비교 파일이 build 뒤에 생겼다
    pr.write_record(tmp_path)
    with pytest.raises(ValueError, match="audit"):
        pr.seal(tmp_path, audit_ok=lambda: False)  # audit --probe 실패면 쓰지 않는다
    assert not (tmp_path / "probe.sha256").exists()
    sha = pr.seal(tmp_path, audit_ok=ok)
    assert sha == hashlib.sha256((tmp_path / "probe.jsonl").read_bytes()).hexdigest()
    assert (tmp_path / "probe.sha256").read_text(encoding="utf-8").split()[0] == sha
    for n in pr.SEAL_REF_FILES:  # 비교 파일 어느 하나라도 바뀌면 멈춤
        before = (tmp_path / n).read_text(encoding="utf-8")
        (tmp_path / n).write_text('{"id": "changed"}\n', encoding="utf-8")
        with pytest.raises(ValueError, match=n):
            pr.seal(tmp_path, audit_ok=ok)
        (tmp_path / n).write_text(before, encoding="utf-8")
    (tmp_path / "hold.jsonl").unlink()
    with pytest.raises(ValueError, match="hold.jsonl"):
        pr.seal(tmp_path, audit_ok=ok)
    _refs(tmp_path)
    pr.write_record(tmp_path)
    (tmp_path / "probe.jsonl").write_text('{"id": "pb-002-f:1"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="probe"):
        pr.seal(tmp_path, audit_ok=ok)  # 시험지가 build 뒤 바뀌었다


def test_clusters_have_no_empty_id():
    def sk(sid, *args):
        return {
            "id": sid,
            "turns": [{"gold": {"tools": ["x"], "args": a, "end": None}} for a in args],
        }

    assert pr.cluster_of(sk("pb-001", {"date": "2026-01-21"})) == "sk:pb-001"
    assert pr.cluster_of(sk("pb-002", {"chart_no": "C-00003"})) == "C-00003"
    assert (
        pr.cluster_of(sk("pb-003", {"chart_no": "C-00004"}, {"chart_no": "C-00003"}))
        == "C-00003+C-00004"
    )
    assert pr.cluster_of(sk("pb-004")) == "sk:pb-004"
    assert all(pr.cluster_of(sk(f"pb-{i:03d}", {})) for i in range(1, 4))


def test_flagged_side_drops_pair(tmp_path):
    """블라인드 검사에서 한쪽만 걸려도 짝째 빠지고 다시 채우지 않는다. 판정 없는 짝은 따로 알린다"""
    from evaluation.finetune.tools import ctx_check as cc

    def pair(n):
        rows = []
        for side, said in (("familiar", f"박민수 님 {n}번 봐 줘"), ("unseen", f"박민수 {n}번 ㄱ")):
            r = _row(f"pb-{n:03d}-{side[0]}:1", [], said)
            r["meta"] |= {"pair": f"pb-{n:03d}", "side": side, "family": "F1", "kind": "k"}
            rows.append(r)
        return rows

    pairs = [pair(1), pair(2), pair(3)]
    root, private = tmp_path / "llm", tmp_path / "private"
    paths = pr.check_export(pairs[:2], root, private, seed=5)
    chunk = "".join(p.read_text(encoding="utf-8") for p in paths)
    assert (
        "familiar" not in chunk and "unseen" not in chunk and "pb-0" not in chunk
    )  # 쪽·짝 표시 없음
    blind = json.loads(cc.blind_map_path(private, pr.PROBE_SET).read_text(encoding="utf-8"))
    bad = next(i for i, m in blind.items() if m["key"] == "pb-001-u")
    cc.results_dir(root).mkdir(parents=True)

    def answer(paths, bad):
        for p in paths:
            out = [
                {
                    "id": d["id"],
                    "verdict": "flag" if d["id"] == bad else "pass",
                    "reason": "② 이어지지 않음" if d["id"] == bad else "",
                }
                for d in (json.loads(x) for x in p.read_text(encoding="utf-8").splitlines())
            ]
            (cc.results_dir(root) / f"{p.stem}.claude-code.jsonl").write_text(
                "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in out), encoding="utf-8"
            )

    answer(paths, bad)
    assert cc.import_verdicts(pr.PROBE_SET, root, private)["flag"] == 1
    kept, missing, changed = pr.after_check(pairs, root, private)
    assert [p[0]["meta"]["pair"] for p in kept] == ["pb-002"]
    assert missing == ["pb-003"] and changed == []  # 판정이 없는 짝은 남기지 않고 알린다
    assert cc.to_refill(root, pr.PROBE_SET, private) == set()  # 다시 채우지 않는다
    # 다시 빌드한 글이 판정받은 글과 다르면 판정을 쓰지 않고 뺀다
    again = json.loads(json.dumps(pairs))
    again[1][1]["prompt"][1]["content"] = again[1][1]["prompt"][1]["content"].replace(
        "2번 ㄱ", "2번 ㄱㄱ"
    )
    kept, missing, changed = pr.after_check(again, root, private)
    assert kept == [] and changed == ["pb-002"]
    # 판정 글에 들지 않는 것(도구 결과의 실행 시각 등)이 달라도 같은 짝
    again = json.loads(json.dumps(pairs))
    again[1][0]["prompt"].append({"role": "tool", "content": "created_at 2026-12-03T10:00"})
    assert [p[0]["meta"]["pair"] for p in pr.after_check(again, root, private)[0]] == ["pb-002"]
    # 다시 내면(import 전) 옛 회차 판정은 쓰지 않는다 — 낸 뒤 회차의 판정만 받는다
    paths = pr.check_export(pairs[:2], root, private, seed=5)
    kept, missing, changed = pr.after_check(pairs, root, private)
    assert kept == [] and missing == ["pb-001", "pb-002", "pb-003"] and changed == []
    answer(paths, None)
    assert cc.import_verdicts(pr.PROBE_SET, root, private)["flag"] == 0
    kept, missing, changed = pr.after_check(pairs, root, private)
    assert [p[0]["meta"]["pair"] for p in kept] == ["pb-002"] and missing == ["pb-003"]
    # 옛 모양 judged(값이 해시 글)는 판정 없음으로 — 오류 없이 다시 내기를 기다린다
    path = pr.judged_path(private)
    old = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({k: v["hash"] for k, v in old.items()}), encoding="utf-8")
    kept, missing, changed = pr.after_check(pairs, root, private)
    assert kept == [] and missing == ["pb-001", "pb-002", "pb-003"]


def _sk_family(n, fam):
    return {"id": f"pb-{n:04d}", "family": fam}


def test_size_is_decided_by_skeleton_counts_not_built_rows():
    """크기 규칙은 말투 작업 전 뼈대 채움 수로만(§6.2) — 빌드한 줄의 갈래가 달라도 크기·몫이 그대로, 자르기만 줄 갈래로"""
    full = pr.quotas(pr.PROBE_TARGET)
    skels, n = [], 0
    for f, q in full.items():
        for _ in range(q):
            n += 1
            skels.append(_sk_family(n, f))
    assert pr.skeleton_fill(skels) == full
    size, q = pr.size_plan(skels)
    assert (size, q) == (pr.PROBE_TARGET, full)
    # 빌드 뒤 줄은 모두 F1로 읽혔다고 해도 크기는 뼈대 수로 정해진 그대로 — 자르기는 줄의 갈래로 몫만큼
    pairs = [_pair(i, "F1", "a") for i in range(1, 401)]
    got_size, got_q, final = pr.finish(skels, pairs, seed=5)
    assert (got_size, got_q) == (size, q)
    assert len(final) == full["F1"] and {p[0]["meta"]["family"] for p in final} == {"F1"}
    # 뼈대가 F7 몫을 못 채우면 1,200 규칙 — 줄이 아무리 많아도
    short = [s for s in skels if s["family"] != "F7"]
    assert pr.size_plan(short)[0] == pr.size_rule(pr.skeleton_fill(short)) < pr.PROBE_TARGET


def test_novelty_removes_only_own_must_at_word_start():
    """그 줄의 must 값만 낱말째 지운다 — 다른 줄의 must "2"가 "12월"의 2를 지우지 않는다"""
    # 비교 글에 "1 월"이 있어도 첫째 줄의 "12월"은 둘째 줄 must "2"로 깨지지 않는다
    got = pr.novelty(
        ["12월 잡아 줘", "김철수 2번 잡아 줘"], ["1 월 잡아 줘"], [[], ["김철수", "2"]]
    )
    assert got[0] == 0.5  # (12월, 잡아) ✗ · (잡아, 줘) ✓
    # 다른 줄의 must 이름은 이 줄에서 지우지 않는다
    got = pr.novelty(["김철수 잡아 줘", "박영희 잡아 줘"], ["잡아 줘"], [["박영희"], ["김철수"]])
    assert got == [0.5, 0.5]


def test_novelty_one_word_compares_words():
    """지운 뒤 낱말이 하나면 비교 글의 낱말과 견준다(묶음과 견주어 늘 1이 되지 않게)"""
    assert pr.novelty(["네"], ["네 알겠어요"], [[]]) == [0.0]
    assert pr.novelty(["ㅇㅋ"], ["네 알겠어요"], [[]]) == [1.0]


def test_size_rule_is_plan_quotas_sum():
    for fill in (pr.quotas(1500), {**pr.quotas(1200), "F7": 30}, {"F1": 3}):
        assert pr.size_rule(fill) == sum(pr.plan_quotas(fill).values())


def test_skeletons_default_jobs_stays_one(monkeypatch):
    got = {}
    monkeypatch.setattr(pr, "skeletons_cmd", lambda jobs: got.setdefault("jobs", jobs) and 0)
    pr.main(["skeletons"])
    assert got["jobs"] == 1


def test_seal_problem_when_refs_change_after_seal(tmp_path):
    """고르기(grpo_pick --data r6) 앞 확인 — 봉인이 없거나, 봉인 뒤 비교 줄 파일(C′를 늘려 pool·hold)이 바뀌면 다시 돌
    차례(audit --probe → probe build → probe manip → probe seal)를 낸다(4B RL 설계 §3.2·§6.5)"""
    ok = lambda: True  # noqa: E731
    order = "audit --probe → probe build → probe manip → probe seal"
    (tmp_path / "probe.jsonl").write_text('{"id": "pb-001-f:1"}\n', encoding="utf-8")
    _refs(tmp_path)
    pr.write_record(tmp_path)
    assert order in pr.seal_problem(tmp_path)  # 봉인 전
    pr.seal(tmp_path, audit_ok=ok)
    assert pr.seal_problem(tmp_path) is None
    (tmp_path / "pool.jsonl").write_text('{"id": "늘린 묶음"}\n', encoding="utf-8")
    why = pr.seal_problem(tmp_path)
    assert "pool.jsonl" in why and order in why
    _refs(tmp_path)
    assert pr.seal_problem(tmp_path) is None
    sealed = (tmp_path / "probe.jsonl").read_text(encoding="utf-8")
    (tmp_path / "probe.jsonl").write_text('{"id": "봉인 뒤 고친 문항"}\n', encoding="utf-8")
    assert order in pr.seal_problem(tmp_path)  # 봉인 뒤 시험지를 고쳤다
    (tmp_path / "probe.jsonl").write_text(sealed, encoding="utf-8")
    assert pr.seal_problem(tmp_path) is None
    # 다시 build만 하고 봉인 안 함 — 시험지가 바뀌었으면 봉인과 기록이 다르다
    pr.write_record(tmp_path)
    (tmp_path / "probe.jsonl").write_text('{"id": "pb-002-f:1"}\n', encoding="utf-8")
    pr.write_record(tmp_path)
    assert order in pr.seal_problem(tmp_path)

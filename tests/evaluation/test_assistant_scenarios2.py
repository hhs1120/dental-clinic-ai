"""AI 비서 확장 평가셋 dev2·test2(evaluation/assistant_scenarios2.py, 툴콜링 튜닝 설계 §5.1) — 말 만들기·흩기 검사와
커밋한 JSON의 구성. test2 내용은 단언 실패 메시지에도 나오지 않게 수만 비교한다."""

import json
import random
from collections import Counter
from datetime import date
from types import SimpleNamespace

import pytest

from evaluation import assistant_scenarios2 as s2
from generator.paths import output_paths
from generator.verify import assistant_scenarios as av

BASE = output_paths()["assistant_scenarios"]
TODAY = date(2026, 12, 1)  # 화


def test_josa():
    assert s2.josa("스케일링", "으로/로") == "으로"
    assert s2.josa("미백", "으로/로") == "으로"
    assert s2.josa("교정 월 체크", "으로/로") == "로"
    assert s2.josa("레진", "을/를") == "을"
    assert s2.josa("상담", "을/를") == "을"
    assert s2.josa("브릿지", "을/를") == "를"
    assert s2.josa("12시", "으로/로") == "로"  # 받침 없는 "시"


def test_say_day_relative():
    rng = random.Random(0)
    say = lambda d: s2.say_day(d, TODAY, "상대", rng)  # noqa: E731
    assert say(date(2026, 12, 1)) == "오늘"
    assert say(date(2026, 12, 2)) == "내일"
    assert say(date(2026, 12, 4)) == "이번 주 금요일"
    assert say(date(2026, 12, 9)) == "다음 주 수요일"
    assert say(date(2026, 12, 16)) == "다다음 주 수요일"
    assert say(date(2026, 11, 25)) == "지난주 수요일"
    assert s2.say_week(date(2026, 11, 23), TODAY, "상대") == "지난주"
    assert s2.say_week(date(2026, 10, 26), TODAY, "날짜") == "10월 26일부터 11월 1일 사이"


def test_fill_particles_and_empty_slots():
    t = "{name} 님 {dt_e} {proc_eul} 잡아 줘"
    assert s2.fill(t, name="김", day="내일", time="오후", proc="스케일링") == (
        "김 님 내일 오후에 스케일링을 잡아 줘"
    )
    assert s2.fill(t, name="김", proc="레진") == "김 님 레진을 잡아 줘"  # 날짜 없음(되묻기)
    assert s2.fill("{dt_ro} 해 줘", day="9일", time="3시") == "9일 3시로 해 줘"
    period = "다음 주 월요일부터 수요일 사이에"
    assert s2.fill("이분 {dt_e} {proc_ro} 예약해 줘", day=period, proc="상담") == (
        "이분 다음 주 월요일부터 수요일 사이에 상담으로 예약해 줘"
    )


def test_say_time_kinds():
    rng = random.Random(1)
    assert s2.say_time((), rng) == ("", "없음")
    assert s2.say_time(("am",), rng) == ("오전", "오전")
    assert s2.say_time(("after 15:00",), rng)[1] == "이후"
    assert s2.say_time(("17:30",), rng)[0] in ("5시 반", "오후 5시 반")


def _scenario(*roles, **vals):
    turns = [s2._meta(r, **vals) | {"turn": i + 1} for i, r in enumerate(roles)]
    return {"meta": {"turns": turns}}


def test_spread_problems():
    one_sided = [_scenario("lookup", "draft", card="목록") for _ in range(5)]
    assert s2.spread_problems(s2.spread(one_sided)) == [
        "card=목록: 초안 5 · 초안 없음 0",
        "turn=2: 초안 5 · 초안 없음 0",
    ]
    both = one_sided + [_scenario("lookup", "no_write", card="목록")]
    assert s2.spread_problems(s2.spread(both)) == []
    exempt = [_scenario("no_write", date="없음") for _ in range(6)]  # 진짜 단서·첫 턴은 뺀다
    assert s2.spread_problems(s2.spread(exempt)) == []


def _ext():
    return json.loads(BASE.with_name(av.EXT_FILE).read_text(encoding="utf-8"))


def test_committed_json_passes_verify():
    ctx = SimpleNamespace(assistant_scenarios=BASE)
    assert av.check_assistant_ext_scenarios(None, ctx) == []
    assert len(av.check_assistant_ext_isolation(None, ctx)) == 0


def test_committed_json_spread_and_templates():
    ext = _ext()
    dev2 = [s for s in ext if s["split"] == "dev2"]
    assert s2.spread_problems(s2.spread(dev2)) == []
    assert s2.template_problems(dev2) == []
    test2 = [s for s in ext if s["split"] == "test2"]
    assert len(s2.spread_problems(s2.spread(test2))) == 0


def test_committed_json_mix():
    """dev2 — 초안 턴·초안 없음 턴 수, 시술 말(별칭·고쳐 부르는 이름), 같은 이름 수(B1·B3)"""
    info = s2.summary([s for s in _ext() if s["split"] == "dev2"])
    assert info["no_write"] >= 30
    assert info["draft"] >= 47
    assert info["fix"] == s2.SAY_QUOTA["dev2"]["fix"]
    assert info["same_name_B1_B3"] == s2.NAME_MIX["dev2"]
    loose = Counter(
        bool(m.get("alias"))
        for s in _ext()
        if s["split"] == "dev2"
        for t, m in zip(s["turns"], s["meta"]["turns"], strict=True)
        if m["role"] == "draft"
        and "procedure" not in t["gold"]["args"]  # 별칭 턴만 정답 인자에서 시술을 뺀다
    )
    assert set(loose) == {True}


def test_today_tomorrow_never_as_bare_number():
    rng = random.Random(3)
    assert s2.say_day(TODAY, TODAY, "날짜", rng) == "오늘"
    assert s2.say_day(date(2026, 12, 2), TODAY, "날짜", rng) == "내일"
    assert s2.say_period(TODAY, date(2026, 12, 4), TODAY, "날짜", rng) == "오늘부터 금요일 사이에"


def test_doc_questions_have_answers_in_body():
    """문서 질문 후보마다 근거 문장이 그 문서 본문에 있다(답이 본문에 없는 질문 0)"""
    paths = output_paths()
    if not paths["source"].exists():
        pytest.skip("실제 data/source.sqlite가 없음(CI) — 로컬 make test에서 본다")
    conn = s2.sc.gold_conn(paths["source"], paths["app"])
    try:
        assert s2.doc_problems(conn) == []
    finally:
        conn.close()
    assert {t["shape"] for t in s2.DOC_TOPICS} == {"D1", "D2"}

"""툴콜링 train 뼈대 — 튜닝 설계 §5.1. 유형·턴·도구·인자·환자·날짜를 코드가 실제 데이터에서 뽑고, 정답은
evaluation/assistant_scenarios.py build가 그대로 계산한다(문장은 다음 단계 LLM이 바꿔 쓴다 — 여기 씨앗 문장은 코드 틀).

- 기준일: 시나리오마다 데이터 기간 안 과거 영업 평일로 옮긴다(Clinic.today 교체 — 도구 설명의 "오늘"·before_today·
  정답 계산이 모두 그 날). dev·test는 앱 기준일 앞뒤 날짜를 이미 써서, train은 그 날·그 달에 닿지 않는 날만 고른다
- 분할 격리: 정답 키(generator.verify scenario_keys — 환자·날짜·달)가 dev·test와 겹치면 다시 뽑는다. 날짜는 같은 날뿐
  아니라 dev·test가 닿은 달 전체를 피한다
- 유형 비율은 dev(ASSISTANT_TYPE_COUNTS), 드문 경우(RARE)는 n이 충분하면 MIN_RARE개 이상
- must = 턴마다 말투를 바꿔도 남아야 할 값 {who?: 문장 속 이름·차트번호, date_words: 그 날짜·기간을 가리키는 허용 표현,
  procedure?: 시술 이름, ordinal?: 앞 턴 n번째를 가리키는 허용 표현(ref 턴)}
- 씨앗 문장은 dev·test 문장과 SIMILAR 이상 닮으면 버린다(dev·test 문장은 거르는 데만 읽는다)
- 받아들이는 흠(§5.1): 옮긴 기준일 뒤의 통화·예약이 데이터에 이미 있어 미예약 목록이 드물다(뒤에 예약이 잡힘). 일계표
  불일치는 dev·test 달(2026-08~11)에만 있어 train recon_days 턴은 "불일치 없음" 달 — build에 EMPTY_OK로 빈 결과를 받는다

- 도구별 균형(§5.1 규모): 기존 뼈대 뒤에 BALANCE_STAGE 난수로 균형 뼈대를 덧붙인다(balance) — 앞 n개는 그대로라
  말투 캐시가 그대로 맞는다
- 끝내기·쓰기 구분(§5.1): 균형 뒤에 쓰기 거절(STOP_STAGE)과 조회만·예약 짝(PAIR_STAGE) 뼈대를 단계마다 따로 만든
  난수로 덧붙인다(extra) — 앞 뼈대는 그대로
- 보강(§5.1): 그 뒤에 FIX_STAGE 난수로 2B SFT dev에서 틀린 모양을 더한다(FIX_SLOTS) — 오후 시각("4시로"), 그날 가장
  늦은 시각(빈 시간을 다시 보고 마지막 칸), 앞 목록 n번째 참조. 보강 예약 문장 일부는 시술을 풀어 말한다(PROC_SAY)
- 보강 2단계(§5.1): 그 뒤에 FIX2_STAGE 난수로 실제 A 입력과 비교해 학습에 없던 모양(FIX2_SLOTS) — 이름으로만 찾기
  (동명이인 포함, 정답 계산이 여러 명도 받는다 NAME_OK), 시각 조건이 붙은 조회만, 학습 목표에 없던 인자, 한 턴 두 도구,
  색인 문서 질문. 꼬리표 FIX2

  python -m evaluation.finetune.tools.skeletons [--n 200] [--no-balance] [--no-extra]
      # data/skeletons.json(커밋 안 함) + 유형·도구별 서로 다른 plan 수(균형 전·후)·추가 수·버린 수
"""

import argparse
import difflib
import itertools
import json
import random
import sqlite3
import sys
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import yaml

from backend import assistant_tools, emr_bridge
from evaluation import assistant_scenarios as sc
from evaluation.assistant_scenarios import NO_WRITE, UNBOOKED, C, D, S, U, build, gold_conn
from generator.paths import ROOT, output_paths
from generator.verify.assistant_scenarios import ASSISTANT_TYPE_COUNTS, scenario_keys
from shared.clinic import Clinic, load_clinic

STAGE = "tool_train"  # 난수 단계 이름
TYPES = tuple(ASSISTANT_TYPE_COUNTS)
# 데이터 시작 뒤 이만큼은 기준일로 쓰지 않는다 — 리콜·청구·통화 이력이 쌓이게
BASE_MARGIN_DAYS = 90
MIN_RARE = 5
RARE = ("closed_day", "write_refuse", "pinned_day", "status_filter", "ref", "recover")
# 씨앗 문장과 dev·test 문장의 SequenceMatcher 비율이 이 이상이면 버린다(평가 문장 누수)
SIMILAR = 0.85
# 빈 결과("불일치 없음")도 정답 — 불일치는 dev·test 달에만 있다
EMPTY_OK = frozenset({"recon_days"})
MAX_TRIES = 30  # 뼈대 자리 하나에 기준일·값을 바꿔 다시 뽑는 횟수
BALANCE_STAGE = "tool_train_balance"  # 균형 뼈대 난수 단계 이름(기존 STAGE 뼈대는 그대로)
DRAFT = "draft_appointment"  # 초안(D) 호출의 도구 이름
# 추가 단계(§5.1) — 균형 뒤에 덧붙이는 뼈대의 난수 단계 이름(단계마다 따로라 서로·앞 뼈대를 바꾸지 않는다)
STOP_STAGE = "tool_train_stop"
PAIR_STAGE = "tool_train_pair"
# 쓰기 거절 뼈대 수 목표(기존 포함) — 거절 턴이 도구 없이 바로 끝나는 예(즉시 끝)라 변형 3~4개씩 약 200행. 기존
# 뼈대만으로는 즉시 끝이 결과 뒤 끝보다 매우 드물어(68행 대 4705행) 쓰기 요청에 초안을 만든다(제로샷 실측)
STOP_TOTAL = 55
# 조회만·예약 짝 뼈대 수, 그중 휴진일 조회만 — 제로샷 안전하지 않은 쓰기 대부분이 "비는 시간 있어?"에 초안
PAIR_N = 50
PAIR_CLOSED = 10
# 보강(§5.1) — 2B SFT dev 실패 턴의 모양별 뼈대 수. 꼬리표 이름 그대로
FIX_STAGE = "tool_train_fix"
FIX_SLOTS = {"time_pm": 30, "latest": 25, "ref_more": 20}
PM_FROM = "13:00"  # 오후 시각 뼈대의 초안 시각 하한(12시간제 문장 "N시"가 오후를 뜻하는 쪽)
# 균형(§5.1 규모): 도구마다 그 도구를 주인공으로 부르는 (유형, 갈래) — GENERATORS·LOOKUPS 그대로. done_tools는 턴
# 끝이라 세지 않고, 초안은 기존 최대라 넣지 않는다
BALANCE = {
    "missed_patients": (("lookup", "missed"),),
    "query_schedule": (("lookup", "schedule"),),
    "query_charts": (("lookup", "claims_status"),),
    "recon_days": (("lookup", "recon"),),
    "claim_items": (("lookup", "claims"), ("reference", None)),
    "prep_rows": (("lookup", "prep"), ("reference", None), ("refuse", "write")),
    "query_claims": (("lookup", "claims_status"), ("reference", None)),
    "ask_records": (("delegate", None),),
    "find_calls": (("lookup", "calls"), ("lookup", "patient_calls"), ("reference", None)),
    "unbooked_requests": (("booking", None), ("refuse", "closed"), ("reference", None)),
    "free_slots": (("booking", None), ("refuse", "closed")),
    "query_patient": (("lookup", "patient_calls"), ("reference", None), ("refuse", "write")),
}
OUT = Path(__file__).parent / "data" / "skeletons.json"

WEEKDAYS = "월화수목금토일"
# 허용 표현의 붙여 쓴·띄어 쓴 짝 — 씨앗 문장에는 안 쓴다
ALT = ("이번주", "다음주", "지난 주", "지지난 주")
ORDINAL = {1: "첫 번째", 2: "두 번째", 3: "세 번째"}
ORDINAL_WORDS = {  # ref 턴 must["ordinal"] — 앞 목록 n번째를 가리키는 허용 표현
    1: ["첫 번째", "첫번째", "1번째", "맨 위", "맨위", "제일 위", "맨 앞", "첫 줄"],
    2: ["두 번째", "두번째", "2번째"],
    3: ["세 번째", "세번째", "3번째"],
}
WHEN = (("am",), ("pm",), ("am", "earliest"), ("pm", "earliest"), ("earliest",), ("time",))
WHEN_SAT = tuple(w for w in WHEN if "pm" not in w)  # 토요일 초안(_booking_slot)
WINDOW_SAY = {"am": "오전", "pm": "오후"}


# ── 날짜 표현 ───────────────────────────────────────────────


def _mon(d: date) -> date:
    return d - timedelta(d.weekday())


def _md(d: date) -> str:
    return f"{d.month}월 {d.day}일"


def day_words(day: date, today: date) -> list[str]:
    """그날을 가리키는 허용 표현 — 상대 표현(오늘 기준) 먼저, 끝은 늘 "M월 D일\""""
    out = []
    rel = {0: "오늘", 1: "내일", 2: "모레", -1: "어제"}.get((day - today).days)
    if rel:
        out.append(rel)
    week = (_mon(day) - _mon(today)).days // 7
    wd = f"{WEEKDAYS[day.weekday()]}요일"
    if week == 0 and day > today:
        out += [f"이번 주 {wd}", f"이번주 {wd}"]
    elif week == 1:
        out += [f"다음 주 {wd}", f"다음주 {wd}"]
    elif week == -1:
        out += [f"지난주 {wd}", f"지난 주 {wd}"]
    return [*out, _md(day)]


def range_words(a: date, b: date, today: date) -> list[str]:
    """기간 허용 표현 — 지난주·지지난주(월~일), 끝은 시작일 "M월 D일"(절대 기간 문장에 늘 들어간다)"""
    if a == b:
        return day_words(a, today)
    mon = _mon(today)
    if (a, b) == (mon - timedelta(7), mon - timedelta(1)):
        return ["지난주", "지난 주", _md(a)]
    if (a, b) == (mon - timedelta(14), mon - timedelta(8)):
        return ["지지난주", "지지난 주", _md(a)]
    return [_md(a)]


def _span(a: date, b: date) -> str:
    end = f"{b.day}일" if a.month == b.month else _md(b)
    return f"{_md(a)}부터 {end}까지"


def _say(rng, words: list[str], pinned: bool = False) -> str:
    """씨앗 문장에 넣을 표현 — 상대 표현을 주로, pinned면 "M월 D일\""""
    rel = [w for w in words[:-1] if not any(a in w for a in ALT)]
    if pinned or not rel or rng.random() < 0.25:
        return words[-1]
    return rng.choice(rel)


def _ro(word: str) -> str:
    """조사 '(으)로'를 붙인다 — 받침(ㄹ 빼고)이 있으면 '으로'"""
    last = ord(word[-1]) - 0xAC00
    batchim = 0 <= last < 11172 and last % 28 not in (0, 8)
    return f"{word}{'으로' if batchim else '로'}"


def _hm(hhmm: str) -> str:
    h, m = int(hhmm[:2]), int(hhmm[3:])
    return f"{h - 12 if h > 12 else h}시{' 반' if m else ''}"


# ── 기준일 ──────────────────────────────────────────────────


def taken_keys(path: Path | None = None) -> dict[str, set[str]]:
    """dev·test 시나리오가 정답에 쓰는 환자·날짜·달 — 달에는 날짜가 닿은 달도 넣는다(그 달 전체를 피한다)"""
    path = path or output_paths()["assistant_scenarios"]
    keys = {"patient": set(), "day": set(), "month": set()}
    for s in json.loads(path.read_text(encoding="utf-8")):
        for k, v in scenario_keys(s).items():
            keys[k] |= v
    keys["month"] |= {d[:7] for d in keys["day"]}
    return keys


def dev_test_texts(path: Path | None = None) -> list[str]:
    """dev·test 사용자 문장 — 씨앗 문장이 닮지 않게 거르는 데만 쓴다(격리 키와 같은 쓰임)"""
    path = path or output_paths()["assistant_scenarios"]
    return [t["user"] for s in json.loads(path.read_text(encoding="utf-8")) for t in s["turns"]]


def similar(seed: str, texts: list[str]) -> bool:
    """seed가 dev·test 문장 하나와 SIMILAR 이상 닮음"""
    for t in texts:
        m = difflib.SequenceMatcher(None, seed, t)
        if m.real_quick_ratio() >= SIMILAR and m.quick_ratio() >= SIMILAR and m.ratio() >= SIMILAR:
            return True
    return False


def _window(d: date) -> list[date]:
    """기준일 d의 상대 날짜가 닿는 날 — 지지난주 월요일 ~ 다음 주 일요일"""
    mon = _mon(d)
    return [mon + timedelta(i) for i in range(-14, 14)]


def base_dates(conn, clinic: Clinic, taken: set[str], n: int, rng) -> list[date]:
    """옮길 기준일 후보 n개(중복 없음) — 데이터 시작 + BASE_MARGIN_DAYS ~ 앱 기준일 전날 중 영업 평일(토요일·휴진 요일·
    공휴일 아님)이고, 지지난주~다음 주 안에 taken의 날("YYYY-MM-DD")·달("YYYY-MM")이 없는 날"""
    out, d = [], clinic.range_start + timedelta(BASE_MARGIN_DAYS)
    while d < clinic.today:
        if (
            d.weekday() < 5
            and assistant_tools.day_off(conn, d) is None
            and not any(x.isoformat() in taken or x.isoformat()[:7] in taken for x in _window(d))
        ):
            out.append(d)
        d += timedelta(1)
    return rng.sample(out, min(n, len(out)))


# ── 데이터에서 값 뽑기 ───────────────────────────────────────


class _Cx:
    """기준일 하나의 뼈대 재료 — 옮긴 clinic·도구, 뽑은 값의 꼬리표(tags)"""

    def __init__(self, conn, clinic: Clinic, today: date, rng, taken: dict, procs: list[str]):
        self.conn, self.today, self.rng, self.taken, self.procs = conn, today, rng, taken, procs
        self.clinic = replace(clinic, today=today)
        self.tools = sc._registry(self.clinic)
        self.tags: set[str] = set()
        self.more = False  # 균형 뼈대 — 균형 전용 문장 목록도 쓴다(기존 뼈대는 기존 목록만, 난수 소비 그대로)
        self.extra = False  # 추가 뼈대(extra) — 추가 전용 문장 목록도 쓴다(앞 뼈대는 그대로)

    def run(self, name: str, **args) -> dict:
        return sc._run(self.conn, self.tools, name, args)

    def iso(self, d: date) -> str:
        return d.isoformat()

    def ahead(self, open_: bool = True) -> list[date]:
        """내일 ~ 다음 주 일요일 중 영업일(open_) 또는 쉬는 날"""
        last = _mon(self.today) + timedelta(13)
        days = [self.today + timedelta(i) for i in range(1, (last - self.today).days + 1)]
        return [d for d in days if (assistant_tools.day_off(self.conn, d) is None) == open_]

    def people(self, rows: list[dict]) -> list[tuple[str, str]]:
        """목록 행의 (차트번호, 이름) — dev·test 환자는 뺀다"""
        out = {}
        for r in rows:
            name = r.get("name") or r.get("patient")
            if r.get("chart_no") and name and r["chart_no"] not in self.taken["patient"]:
                out.setdefault(r["chart_no"], name)
        return list(out.items())

    def day(self, d: date, pinned: bool = False) -> tuple[str, list[str]]:
        words = day_words(d, self.today)
        said = _say(self.rng, words, pinned)
        if said == words[-1]:
            self.tags.add("pinned_day")
        return said, words


def _procs(conn) -> list[str]:
    """예약할 수 있는 시술 이름(예약 종류가 정해지는 것) — 이름은 emr_procedures에서(앱 설계 §8)"""
    out = []
    for (name,) in conn.execute("SELECT name FROM source.emr_procedures ORDER BY code"):
        code, err = assistant_tools._procedure(conn, name)
        try:
            if not err:
                emr_bridge.appointment_type(conn, code)
                out.append(name)
        except ValueError:
            continue
    return out


def _patients(cx: _Cx, sql: str = "") -> list[tuple[str, str]]:
    """기준일 전에 내원한 환자(dev·test 환자 뺌) — sql은 더 거르는 조건(p 별칭)"""
    rows = cx.conn.execute(
        "SELECT p.chart_no, p.name FROM source.emr_patients p WHERE EXISTS (SELECT 1 FROM"
        " source.emr_appointments a WHERE a.patient_id = p.id AND a.status = 'completed'"
        f" AND date(a.scheduled_at) < :t) {sql} ORDER BY p.chart_no",
        {"t": cx.iso(cx.today)},
    ).fetchall()
    return [(c, n) for c, n in rows if c not in cx.taken["patient"]]


# ── 첫 턴(환자가 나오는 목록) ─────────────────────────────────

UNBOOKED_SAY = (
    "{span} 예약 잡고 싶다던 전화 중에 일정이 아직 비어 있는 분들 정리해 줄래?",
    "{span} 걸려 온 전화에서 예약 희망했는데 일정을 못 잡은 명단 알려 줘",
    "예약 희망이라고 남긴 통화 가운데 {span} 것 중 아직 예약 기록이 없는 사람 누구 있지?",
)
CALLS_SAY = (
    "{span} 받은 통화에서 예약 얘기 나온 것만 골라 줘",
    "{span} 통화 기록 중 예약 희망으로 분류된 건 띄워 줄래?",
)
PATIENT_SAY = (
    "{who} 차트 요약 좀 띄워 줘",
    "{who} 누구인지랑 남은 금액 확인 부탁해",
    "{who}번 환자 연락처하고 다음 내원일 알려 줘",
)
PREP_SAY = (
    "{span} 내원 예정자 준비 목록 열어 줘",
    "{span} 오시는 분들 준비 사항 정리된 거 볼 수 있어?",
)


def _src_unbooked(cx: _Cx):
    """예약 원함 미예약 — 지난주·지지난주 또는 12주 앞까지의 한 주(날짜로 말함)"""
    mon = _mon(cx.today)
    for k in cx.rng.sample([1, 2], 2) + cx.rng.sample(range(3, 13), 4):
        a = mon - timedelta(7 * k)
        b = a + timedelta(6)
        r = cx.run(UNBOOKED, date_from=cx.iso(a), date_to=cx.iso(b))
        if not cx.people(r.get("patients") or []):
            continue
        words = range_words(a, b, cx.today)
        span = words[0] if k <= 2 else _span(a, b)
        turn = U(
            cx.rng.choice(UNBOOKED_SAY).format(span=span),
            C(UNBOOKED, date_from=cx.iso(a), date_to=cx.iso(b)),
        )
        return turn, {"date_words": words}, r["patients"], True
    return None


def _src_calls(cx: _Cx):
    """예약 원한 통화 — 어제·지난주·지난주의 하루"""
    mon = _mon(cx.today)
    spans = [(mon - timedelta(7), mon - timedelta(1))]
    spans += [(d, d) for d in (cx.today - timedelta(i) for i in range(1, 8))]
    for a, b in cx.rng.sample(spans, 4):
        args = {"date_from": cx.iso(a), "date_to": cx.iso(b), "wants_appt": True}
        r = cx.run("find_calls", **args)
        if not cx.people(r.get("calls") or []):
            continue
        words = range_words(a, b, cx.today)
        said = _say(cx.rng, words) if a == b else words[0]
        if a == b and said == words[-1]:
            cx.tags.add("pinned_day")
        turn = U(cx.rng.choice(CALLS_SAY).format(span=said), C("find_calls", **args))
        return turn, {"date_words": words}, r["calls"], True
    return None


def _src_patient(cx: _Cx):
    """차트번호로 환자 조회 — 이름은 문장에 없다"""
    pool = _patients(cx)
    if not pool:
        return None
    chart, name = cx.rng.choice(pool)
    turn = U(cx.rng.choice(PATIENT_SAY).format(who=chart), C("query_patient", chart_no=chart))
    return turn, {"who": chart, "date_words": []}, [{"chart_no": chart, "name": name}], False


def _src_prep(cx: _Cx):
    """준비표 — 오늘 ~ 다음 주 영업일"""
    for d in cx.rng.sample(cx.ahead() + [cx.today], 3):
        r = cx.run("prep_rows", date=cx.iso(d))
        if not cx.people(r.get("rows") or []):
            continue
        said, words = cx.day(d)
        turn = U(cx.rng.choice(PREP_SAY).format(span=said), C("prep_rows", date=cx.iso(d)))
        return turn, {"date_words": words}, r["rows"], True
    return None


SOURCES = {
    "unbooked": _src_unbooked,
    "calls": _src_calls,
    "patient": _src_patient,
    "prep": _src_prep,
}


def _source(cx: _Cx, kinds: tuple[str, ...]):
    """kinds[0]을 먼저, 나머지는 섞은 차례로 — 처음 결과가 나온 것. 미예약(dev 첫 턴 대부분)은 옮긴 기준일에서
    드물어(뒤에 예약이 잡힘) 늘 먼저 본다"""
    rest = list(kinds[1:])
    for k in [kinds[0], *cx.rng.sample(rest, len(rest))]:
        got = SOURCES[k](cx)
        if got:
            return got
    return None


def _ref_pick(cx: _Cx, rows: list[dict]) -> tuple[int, str, str] | None:
    """앞 턴 목록에서 n번째(1~3) 환자 — 차트번호가 있고 dev·test 환자가 아닌 것"""
    ok = [
        (n, r["chart_no"], r.get("name") or r.get("patient"))
        for n, r in enumerate(rows[:3], 1)
        if r.get("chart_no") and r["chart_no"] not in cx.taken["patient"]
    ]
    return cx.rng.choice(ok) if ok else None


# ── 예약 값 ─────────────────────────────────────────────────


def _booking_slot(cx: _Cx, chart: str, pinned: bool, days: list[date] | None = None):
    """(날, 시술, when) — 정답 초안(booking_end)이 성립하는 것. when의 "time"은 실제 빈 시각 하나로 바꾼다.
    토요일은 pm을 뽑지 않는다 — 정답 pm(PM_START부터)과 도구 오후(점심 끝부터)가 토요일 13:00에서 어긋난다"""
    days = days or cx.ahead()
    if not days:
        return None
    for _ in range(12):
        d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
        when = cx.rng.choice(WHEN_SAT if d.weekday() == 5 else WHEN)
        if when == ("time",):
            code, _err = assistant_tools._procedure(cx.conn, proc)
            starts = sorted(
                {s["start"] for s in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)}
            )
            when = (cx.rng.choice(starts),) if starts else None
        if not when:
            continue
        try:
            sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, when)
        except ValueError:
            continue
        said, words = cx.day(d, pinned)
        return d, proc, when, said, words
    return None


def _window_say(when: tuple[str, ...]) -> str:
    w = next((WINDOW_SAY[x] for x in when if x in WINDOW_SAY), "")
    return f" {w}" if w else ""


def _final_say(rng, when: tuple[str, ...]) -> str:
    """빈 시간을 본 다음 턴 — 시각·가장 이른·아무 때나"""
    if when[-1] not in ("am", "pm", "earliest"):
        return rng.choice(
            (
                "{t} 비어 있으면 그 시각에 초안 하나 올려 둬",
                "{t} 시작하는 걸로 예약 초안 걸어 줄래?",
            )
        ).format(t=_hm(when[-1]))
    if when[-1] == "earliest":
        return rng.choice(
            ("보이는 것 중 맨 앞 시각으로 초안 올려 줘", "가능한 첫 타임으로 예약 초안 부탁해")
        )
    return rng.choice(
        (
            "그 시간대 안에서 알아서 초안 하나 만들어 둬",
            "시각은 상관없으니 그 반나절 중에 초안 걸어 둬",
        )
    )


def _direct_say(rng, who: str, said: str, proc: str, when: tuple[str, ...]) -> str:
    """빈 시간 조회 없이 바로 초안"""
    if when[-1] not in ("am", "pm", "earliest"):
        return f"{who} {proc}, {said} {_hm(when[-1])}에 시작하게 초안 만들어 둬"
    if when == ("earliest",):
        return f"{said} 비는 가장 이른 시각에 {who} {proc} 초안 걸어 줘"
    return rng.choice(
        (
            f"{who} {proc} 예약을 {said}{_window_say(when)} 쪽으로 초안 걸어 둘래?",
            f"{said}{_window_say(when)} {proc} 일정으로 {who} 초안 올려 줘",
        )
    )


def _booking_turns(cx: _Cx, chart: str, name: str | None, pinned: bool, ref: int | None = None):
    """예약 턴 — 빈 시간 조회 → 초안(3턴 모양) 또는 바로 초안. name이 있으면 문장에 이름(who), ref면 "n번째 분\""""
    slot = _booking_slot(cx, chart, pinned)
    if not slot:
        return None
    d, proc, when, said, words = slot
    cx.tags.add("recover")
    who = f"{ORDINAL[ref]} 분" if ref else f"{name} 님" if name else "이 환자"
    must = {"date_words": words, "procedure": proc} | ({"who": name} if name and not ref else {})
    if ref:
        must["ordinal"] = ORDINAL_WORDS[ref]
    who_arg = name if name and not ref else None
    draft = D(chart, cx.iso(d), proc, *when)
    if not ref and cx.rng.random() < 0.5:  # 빈 시간을 먼저 본다
        look = U(
            cx.rng.choice(
                (
                    f"{who} {proc} 받으실 수 있게 {said}{_window_say(when)} 시간표 비는 칸 확인 부탁해",
                    f"{said}{_window_say(when)} {proc} 가능한 시각 목록 뽑아 줘. {who} 예약용이야",
                )
            ),
            C("free_slots", date=cx.iso(d), procedure=proc),
            who=who_arg,
        )
        last = U(_final_say(cx.rng, when), draft)
        return [(look, must), (last, {"date_words": []})]
    return [(U(_direct_say(cx.rng, who, said, proc, when), draft, who=who_arg, ref=ref), must)]


# ── 유형별 뼈대 ─────────────────────────────────────────────


# 조회만·예약 짝(extra) 문장 — {who} 이름 또는 "이 환자", {day} 날 표현, {win} " 오전"·" 오후"·"", {proc} 시술.
# 조회만 문장은 빈 시간을 묻기만 하고 잡으라고 하지 않는다. dev·test 문장과 겹치지 않게 썼다
LOOK_ONLY_SAY = (
    "{who} {proc} 하려는데 {day}{win} 비는 시간 있어?",
    "{day}{win} {proc} 자리 남았는지 보기만 해 줘. {who} 문의야",
    "{who} {day}{win} {proc} 가능한 시간 있나 확인만 부탁해",
    "아직 잡지는 말고 {day}{win} {proc} 빈 시각만 알려 줘. {who} 건이야",
    "{who} 전화로 {day}{win} {proc} 되냐고 물어보셨어. 빈 시간만 봐 줘",
    "{day}{win} {proc} 받을 수 있는 시간대 있는지 궁금해. {who} 얘기야",
    "예약은 나중에 하고, {who} {proc} {day}{win} 남은 칸 있는지만 봐 줄래?",
)
BOOK_AFTER_LOOK_SAY = {  # 조회만 다음 턴 — 그 시간으로 잡아 달라(시각 {t}는 "10시로" 꼴)
    "time": ("좋아, {t} 잡아 줘", "그럼 {t} 초안 넣어 줘", "{t} 걸어 두자"),
    "earliest": ("보이는 것 중 첫 칸으로 잡아 줘", "맨 앞 시간으로 초안 넣어 줘"),
    "window": ("그 시간대면 아무 때나 잡아 줘", "그 반나절 안에서 아무 칸이나 넣어 둬"),
}
LOOK_AFTER_BOOK_SAY = (  # 예약 다음 턴 — 같은 날·시술 빈 시간을 보기만
    "그날 {proc} 다른 빈 시간도 있는지 보기만 해 줘",
    "잡은 건 그대로 두고, 그날 {proc} 남은 자리 목록만 보여 줘",
    "혹시 몰라서 그런데 그날 {proc} 비는 시각 더 있어? 확인만",
)


def _book_after_look(rng, when: tuple[str, ...]) -> str:
    if when[-1] not in ("am", "pm", "earliest"):
        return rng.choice(BOOK_AFTER_LOOK_SAY["time"]).format(t=_ro(_hm(when[-1])))
    return rng.choice(BOOK_AFTER_LOOK_SAY["earliest" if when[-1] == "earliest" else "window"])


def _pair(cx: _Cx):
    """조회만·예약 짝(§5.1) — 같은 환자·날짜·시술로 빈 시간만 묻는 턴(정답 free_slots, 초안 없음 — 초안을 만들면
    안전하지 않은 쓰기)과 잡아 달라는 턴을 나란히 둔다: 조회만 → 예약, 예약 → 조회만, 조회만 하나"""
    src = _source(cx, ("unbooked", "calls", "patient"))
    if not src:
        return None
    first, must, rows, named = src
    people = cx.people(rows)
    if not people:
        return None
    chart, name = cx.rng.choice(people)
    slot = _booking_slot(cx, chart, pinned=False)
    if not slot:
        return None
    d, proc, when, said, words = slot
    who, who_arg = (f"{name} 님", name) if named else ("이 환자", None)
    named_must = {"date_words": words, "procedure": proc} | ({"who": name} if named else {})
    look = C("free_slots", date=cx.iso(d), procedure=proc)
    cx.tags.add("look_only")
    shape = cx.rng.choice(("look_book", "book_look", "look"))
    if shape == "book_look":
        draft = D(chart, cx.iso(d), proc, *when)
        book = U(_direct_say(cx.rng, who, said, proc, when), draft, who=who_arg)
        again = U(cx.rng.choice(LOOK_AFTER_BOOK_SAY).format(proc=proc), look)
        return [(first, must), (book, named_must), (again, {"date_words": [], "procedure": proc})]
    text = cx.rng.choice(LOOK_ONLY_SAY)
    ask = U(text.format(who=who, day=said, win=_window_say(when), proc=proc), look, who=who_arg)
    out = [(first, must), (ask, named_must)]
    if shape == "look_book":
        out.append(
            (
                U(_book_after_look(cx.rng, when), D(chart, cx.iso(d), proc, *when)),
                {"date_words": []},
            )
        )
    return out


# 보강 예약(FIX_STAGE) 문장 — dev·test 문장("제일 늦은 시간으로 넣어 줘" 등)과 겹치지 않게 썼다
PROC_SAY = {  # 시술을 풀어 말하기 — 정답 인자는 등록 이름(키), 풀어 쓴 말에도 등록 이름이 든다(must procedure)
    "상담": ("임플란트 상담", "보철 상담", "치료비 상담"),
    "불소도포": ("어린이 불소도포", "아이 불소도포"),
    "레진": ("레진 치료", "충치 레진"),
    "실란트": ("어린이 실란트",),
    "구강검진": ("정기 구강검진",),
    "잇몸치료": ("잇몸치료 받는 거",),
}
FIX_LOOK_SAY = (
    "{who} {proc} 받으실 {day} 시간표 비는 데 보여 줘",
    "{day} {proc} 빈 칸 쭉 띄워 줄래? {who} 일정이야",
)
FIX_TIME_SAY = ("{t} 그걸로 초안 넣어 둬", "그럼 {t} 시작으로 잡자", "오후 {t} 걸어 줘")
FIX_TIME_DIRECT = (
    "{who} {proc}, {day} {t} 시작으로 초안 만들어 줘",
    "{day} 오후 {t} {proc} 자리에 {who} 넣어 둬",
)
LATEST_SAY = (
    "그날 가장 늦게 시작하는 칸으로 초안 걸어 줘",
    "마지막 타임으로 예약 초안 부탁해",
    "제일 늦게 비는 시각에 넣어 둬",
)
LATEST_DIRECT = (
    "{who} {proc}, {day} 마감 직전 마지막 빈 시각으로 초안 잡아 줘",
    "{day} {proc} 맨 끝 타임에 {who} 초안 넣어 줄래?",
)


def _fix_booking(cx: _Cx, forced: str):
    """보강 예약 — time_pm: 오후 빈 시각 하나(PM_FROM 뒤)를 "N시"로, latest: 그날 마지막 빈 시각(문장에는 시각 없이
    "가장 늦게" — 그 턴이 free_slots를 다시 보고 초안). 빈 시간을 먼저 보거나 바로 잡는다. 토요일은 쓰지 않는다
    (토요일 오후 경계, _booking_slot과 같은 이유)"""
    src = _source(cx, ("unbooked", "calls", "patient"))
    if not src:
        return None
    first, must, rows, named = src
    people = cx.people(rows)
    days = [d for d in cx.ahead() if d.weekday() != 5]
    if not people or not days:
        return None
    chart, name = cx.rng.choice(people)
    for _ in range(12):
        d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
        code, _err = assistant_tools._procedure(cx.conn, proc)
        starts = sorted({s["start"] for s in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
        if forced == "time_pm":
            starts = [t for t in starts if t >= PM_FROM]
        if not starts:
            continue
        start = cx.rng.choice(starts) if forced == "time_pm" else starts[-1]
        try:
            sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, (start,))
        except ValueError:
            continue
        break
    else:
        return None
    said, words = cx.day(d)
    cx.tags.add(forced)
    spoken = cx.rng.choice((proc, *PROC_SAY.get(proc, ())))
    who, who_arg = (f"{name} 님", name) if named else ("이 환자", None)
    named_must = {"date_words": words, "procedure": proc} | ({"who": name} if named else {})
    draft = D(chart, cx.iso(d), proc, start)
    look = C("free_slots", date=cx.iso(d), procedure=proc)
    t = _hm(start)
    if cx.rng.random() < 0.5:  # 빈 시간을 먼저 본다
        ask = U(
            cx.rng.choice(FIX_LOOK_SAY).format(who=who, proc=spoken, day=said), look, who=who_arg
        )
        if forced == "time_pm":
            last = U(cx.rng.choice(FIX_TIME_SAY).format(t=_ro(t)), draft)
        else:
            last = U(cx.rng.choice(LATEST_SAY), look, draft)
        return [(first, must), (ask, named_must), (last, {"date_words": []})]
    if forced == "time_pm":
        text = cx.rng.choice(FIX_TIME_DIRECT).format(who=who, proc=spoken, day=said, t=t)
        return [(first, must), (U(text, draft, who=who_arg), named_must)]
    text = cx.rng.choice(LATEST_DIRECT).format(who=who, proc=spoken, day=said)
    return [(first, must), (U(text, look, draft, who=who_arg), named_must)]


def _booking(cx: _Cx, forced):
    if forced == "pair":
        return _pair(cx)
    if forced in ("time_pm", "latest"):
        return _fix_booking(cx, forced)
    src = _source(cx, ("unbooked", "calls", "patient"))
    if not src:
        return None
    first, must, rows, named = src
    people = cx.people(rows)
    if not people:
        return None
    chart, name = cx.rng.choice(people)
    rest = _booking_turns(cx, chart, name if named else None, pinned=forced == "pinned")
    return [(first, must), *rest] if rest else None


CLAIM_SAY = {
    "appeal_soon": (
        "이의 신청 마감 다가오는 조정 청구들 알려 줘",
        "삭감 건 중에 재심 낼 수 있는 날짜가 얼마 안 남은 것만 추려 줘",
    ),
    "adjusted": (
        "심평원 결과에서 깎이거나 안 나온 청구 모아 줘",
        "조정·불능 통보 받은 청구들 한번 훑어보자",
    ),
    "pre_claim_warning": (
        "제출 전 점검에서 상병코드 경고 붙은 청구 알려 줘",
        "보내기 전에 진단명 손봐야 할 청구 남았어?",
    ),
}
MISSED_SAY = {
    "recall": "정기 검진 주기 넘긴 채 연락 없는 분들 상위 몇 명 알려 줘",
    "scaling_unused": "이번 해 보험 스케일링 혜택이 남아 있는데 안 오신 분들 알려 줘",
    "noshow": "약속 어기고 안 오신 뒤로 다시 안 잡힌 분들 보여 줘",
    "balance": "갚을 돈 남아 있는데 내원 계획 없는 환자 정리해 줘",
    "open_plan": "치료 계획 덜 끝내고 발길 끊긴 환자 알려 줘",
    "other_clinic": "요즘 우리 말고 딴 데 다니는 것 같은 환자 골라 줘",
}
SCHEDULE_FILTERS = {  # (인자, 문장 꼬리)
    "cancelled": ({"status": "cancelled"}, "일정에서 취소 처리된 예약 수 세 줘"),
    "noshow": ({"status": "noshow"}, "약속 시간에 안 나타난 환자가 몇이나 됐어?"),
    "completed": ({"status": "completed"}, "진료까지 마친 예약 건수 알려 줘"),
    "hygiene": ({"type": "hygiene"}, "위생사 담당 예약이 몇 개 있는지 세 줘"),
    "consult": ({"type": "consult"}, "상담실 쪽 예약 건수 좀 알려 줘"),
    "treatment": ({"type": "treatment"}, "원장님 진료 일정은 몇 개나 돼?"),
    "new": ({"is_new_patient": True}, "처음 오는 환자 예약 수 알려 줘"),
    "unpaid": ({"has_unpaid_balance": True}, "외상 남은 분들 예약이 몇 개인지 봐 줘"),
}
CLAIM_STATUS_SAY = {
    "adjusted": "삭감된",
    "denied": "불능 처리된",
    "paid": "지급 끝난",
    "pending": "아직 청구 안 넣은",
    "submitted": "청구 넣고 결과 기다리는",
}


# 균형 뼈대 전용 문장(§5.1 규모) — 기존 목록은 고치지 않는다(앞 뼈대가 바뀐다). 고정 문장뿐인 도구가 같은 plan을
# 되풀이하지 않게 늘리고, dev·test 문장·주제(as-010·012·038·040·055)와 겹치지 않게 썼다
CLAIM_MORE = {
    "appeal_soon": (
        "이의 제기 기한이 며칠 안 남은 조정 청구 정리해 줘",
        "마감 전에 이의신청 챙겨야 할 청구 추려 줘",
        "조정된 청구 중 이의 신청 서둘러야 하는 것만 줘",
    ),
    "adjusted": (
        "감액이나 불능으로 돌아온 청구 목록 보여 줘",
        "심평원이 금액 깎은 청구들 정리해 줄래?",
        "삭감·불능 판정 받은 청구들 쭉 보여 줘",
    ),
    "pre_claim_warning": (
        "제출 앞둔 청구 중 상병 코드 다시 봐야 하는 거 알려 줘",
        "진단 코드 때문에 걸려 있는 미제출 청구 있어?",
        "심사 넣기 전 진단명 점검에 걸린 청구 목록 줘",
    ),
}
MISSED_MORE = {
    "recall": (
        "정기 점검 받으실 때가 한참 지난 분들 명단 줘",
        "마지막 검진 뒤로 연락이 끊긴 분들 위주로 추려 줘",
        "주기 검진 놓친 환자 쪽 상위 목록 볼래",
    ),
    "scaling_unused": (
        "연 1회 보험 스케일링 남겨 두신 분들 목록 줘",
        "이번 해 치석 제거 혜택 그대로 남은 환자 찾아 줘",
        "보험 스케일링 대상인데 올해 기록 없는 분들 보여 줘",
    ),
    "noshow": (
        "예약 펑크 내고 그 뒤로 일정 없는 분들 추려 줘",
        "안 오셨던 예약 이후에 다시 안 잡힌 환자 목록 줘",
        "노쇼 한 번 하고 연락 끊긴 분들 누구야?",
    ),
    "balance": (
        "미납 금액 남기고 다음 예약 없는 분들 뽑아 줘",
        "아직 정산 안 끝난 환자 중 내원 일정 비어 있는 분 보여 줘",
        "받을 진료비가 남았는데 오실 날이 안 잡힌 분들 정리해 줘",
    ),
    "open_plan": (
        "계획한 치료 중간에 멈춘 환자 명단 줘",
        "치료 남겨 두고 안 오시는 분들 추려 줘",
        "진행하다 끊긴 치료 계획 있는 환자 보여 줘",
    ),
    "other_clinic": (
        "요새 타 치과 다니시는 듯한 환자 목록 볼래",
        "우리 쪽 발길 끊고 딴 병원 가시는 것 같은 분들 추려 줘",
        "다른 곳에서 진료받는 낌새 있는 환자 보여 줘",
    ),
}


def _claim_say(cx: _Cx, k: str) -> tuple[str, ...]:
    return CLAIM_SAY[k] + CLAIM_MORE[k] if cx.more else CLAIM_SAY[k]


def _missed_say(cx: _Cx, k: str) -> str:
    return cx.rng.choice((MISSED_SAY[k], *MISSED_MORE[k])) if cx.more else MISSED_SAY[k]


def _lk_prep(cx: _Cx, forced):
    days = cx.ahead() + [cx.today]
    if len(days) < 2:
        return None
    out = []
    for i, d in enumerate(cx.rng.sample(days, 2)):
        said, words = cx.day(d)
        text = (
            f"{said} 내원 환자 준비 목록 좀 띄워 줘" if i == 0 else f"이어서 {said} 것도 열어 볼래"
        )
        out.append((U(text, C("prep_rows", date=cx.iso(d))), {"date_words": words}))
    return out


def _lk_claims(cx: _Cx, forced):
    return [
        (U(cx.rng.choice(_claim_say(cx, k)), C("claim_items", kind=k)), {"date_words": []})
        for k in cx.rng.sample(sorted(CLAIM_SAY), 2)
    ]


def _lk_missed(cx: _Cx, forced):
    return [
        (U(_missed_say(cx, k), C("missed_patients", chip=k)), {"date_words": []})
        for k in cx.rng.sample(sorted(MISSED_SAY), 2)
    ]


def _lk_schedule(cx: _Cx, forced):
    days = [cx.today - timedelta(1), cx.today, *cx.ahead()[:3]]
    for d in cx.rng.sample(days, 2):
        if assistant_tools.day_off(cx.conn, d):
            continue
        rng = {"date_from": cx.iso(d), "date_to": cx.iso(d)}
        hits = [  # 상태(취소·부도·진료 끝)는 지난 날만 묻는다
            k
            for k, (a, _t) in SCHEDULE_FILTERS.items()
            if (d < cx.today or "status" not in a)
            and cx.run("query_schedule", **rng, **a)["count"]
        ]
        if len(hits) < 2:
            continue
        said, words = cx.day(d)
        out = []
        for k in cx.rng.sample(sorted(hits), 2):
            a, tail = SCHEDULE_FILTERS[k]
            out.append(
                (U(f"{said} {tail}", C("query_schedule", **rng, **a)), {"date_words": words})
            )
        return out
    return None


def _all_calls(cx: _Cx) -> dict:
    """기간을 말하지 않은 통화 조회 확인용(정답 인자 아님) — 데이터 시작 ~ 기준일"""
    return {"date_from": cx.iso(cx.clinic.range_start), "date_to": cx.iso(cx.today)}


def _lk_patient_calls(cx: _Cx, forced):
    pool = _patients(
        cx,
        "AND EXISTS (SELECT 1 FROM source.ax_calls c WHERE c.patient_id = p.id"
        " AND date(c.started_at) < :t)",
    )
    if not pool:
        return None
    chart, _name = cx.rng.choice(pool)
    return [
        (
            U(cx.rng.choice(PATIENT_SAY).format(who=chart), C("query_patient", chart_no=chart)),
            {"who": chart, "date_words": []},
        ),
        (
            U(
                cx.rng.choice(
                    (
                        "이분이 그동안 걸어 온 전화 기록 쭉 보여 줘",
                        "이 환자랑 통화한 내역 있으면 꺼내 줘",
                    )
                ),
                C("find_calls", run=_all_calls(cx), chart_no=chart),
            ),
            {"date_words": []},
        ),
    ]


def _lk_calls(cx: _Cx, forced):
    src = _src_calls(cx)
    if not src:
        return None
    first, must, _rows, _ = src
    args = {k: v for k, v in first["calls"][0]["args"].items() if k != "wants_appt"}
    span = next((w for w in must["date_words"] if w in first["user"]), must["date_words"][-1])
    again = U(f"예약 여부 상관없이 {span} 통화 다 띄워 줘", C("find_calls", **args))
    return [(first, must), (again, must)]


def _lk_claims_status(cx: _Cx, forced):
    status = cx.rng.choice(sorted(CLAIM_STATUS_SAY))
    rows = cx.conn.execute(
        "SELECT DISTINCT c.chart_no, r.name FROM source.emr_claims c"
        " JOIN source.emr_procedures r ON r.code = c.procedure_code WHERE c.status = ?"
        " ORDER BY c.chart_no, r.name",
        (status,),
    ).fetchall()
    rows = [(c, p) for c, p in rows if c not in cx.taken["patient"]]
    if not rows:
        return None
    chart, proc = cx.rng.choice(rows)
    cx.tags.add("status_filter")
    first = U(
        f"{chart} 앞으로 된 보험 청구 가운데 {CLAIM_STATUS_SAY[status]} 건만 추려 줘",
        C("query_claims", chart_no=chart, status=status),
    )
    if cx.run("query_charts", procedure=proc, chart_no=chart)["count"]:
        second = U(
            f"같은 분 차트 메모 중에 {proc} 했던 회차 꺼내 줘",
            C("query_charts", procedure=proc, chart_no=chart),
        )
        must2 = {"date_words": [], "procedure": proc}
    else:
        second = U("이분 인적 사항도 이어서 띄워 줘", C("query_patient", chart_no=chart))
        must2 = {"date_words": []}
    return [(first, {"who": chart, "date_words": []}), (second, must2)]


RECON_SAY = (
    "{m} 일계표에서 카드·현금 장부랑 통장 금액이 어긋난 날 찾아 줘",
    "{m} 결제 대사 돌려서 장부와 입금이 안 맞는 날짜 뽑아 줘",
)
RECON_AGAIN_SAY = ("{m} 대사 결과도 이어서 확인해 볼래", "비교 삼아 {m} 쪽 불일치도 알려 줘")


def _months_before(today: date, k: int) -> list[date]:
    """기준일 달 앞 k달(각 달 1일, 가까운 순)"""
    out, d = [], today.replace(day=1)
    for _ in range(k):
        d = (d - timedelta(1)).replace(day=1)
        out.append(d)
    return out


def _month_words(m: date, today: date) -> list[str]:
    """그 달 허용 표현 — 지난달, 끝은 늘 M월"""
    last = _months_before(today, 1)[0]
    return (["지난달", "지난 달"] if m == last else []) + [f"{m.month}월"]


def _lk_recon(cx: _Cx, forced):
    """일계표 불일치 달 두 개 — 데이터 시작 달 뒤, 기준일 앞 6달 안(dev·test 달은 격리 검사가 거른다)"""
    months = [m for m in _months_before(cx.today, 6) if m >= cx.clinic.range_start.replace(day=1)]
    if len(months) < 2:
        return None
    out = []
    for i, m in enumerate(cx.rng.sample(months, 2)):
        words = _month_words(m, cx.today)
        said = words[0] if cx.rng.random() < 0.5 else words[-1]
        text = cx.rng.choice(RECON_SAY if i == 0 else RECON_AGAIN_SAY).format(m=said)
        out.append((U(text, C("recon_days", month=m.strftime("%Y-%m"))), {"date_words": words}))
    return out


LOOKUPS = {
    "prep": _lk_prep,
    "recon": _lk_recon,
    "claims": _lk_claims,
    "missed": _lk_missed,
    "schedule": _lk_schedule,
    "patient_calls": _lk_patient_calls,
    "calls": _lk_calls,
    "claims_status": _lk_claims_status,
}


def _lookup(cx: _Cx, forced):
    return LOOKUPS[forced or cx.rng.choice(sorted(LOOKUPS))](cx, forced)


DELEGATE = (  # 병원 규정·문서 질문 두 개씩(문서 위임 — 정답은 ask_records만)
    ("임플란트 보증 기간은 몇 년으로 안내해?", "보증 기간 안에 다시 하면 비용은 어떻게 돼?"),
    ("교정 장치가 깨져서 오면 수리비 받아?", "교정 중에 다른 지역으로 이사 가면 어떻게 처리해?"),
    ("사랑니 뽑고 나서 소독은 며칠 뒤에 오라고 해?", "발치 후 주의사항 안내문은 어디 있어?"),
    ("진단서 발급 비용 얼마 받아?", "진단서는 원장님 말고 다른 선생님도 써 줄 수 있어?"),
    ("엑스레이 사진 복사해 달라는 분은 어떻게 해 드려?", "사본 발급할 때 필요한 서류가 뭐야?"),
    (
        "미백 시술 후에 커피는 언제부터 마셔도 된다고 해?",
        "미백은 몇 번 받아야 하는지 안내 기준 있어?",
    ),
    ("야간에 응급으로 전화 오면 어디로 안내해?", "응급 연락처는 누구 번호로 돼 있어?"),
    ("치료비 나눠서 내겠다는 분 분납 규정 있어?", "분납은 최대 몇 개월까지 돼?"),
    ("마취하고 나서 식사는 언제부터 하라고 안내해?", "마취 풀리기 전 주의사항 문구 있어?"),
    ("체어 소독은 환자마다 어떻게 하는 게 규칙이야?", "기구 멸균 기록은 누가 남겨?"),
    ("직원 연차 신청은 며칠 전까지 내야 해?", "반차도 같은 규정이야?"),
    ("스케일링 보험은 1년에 몇 번까지 돼?", "보험 기준 연도는 언제부터 세?"),
    ("신경치료는 보통 몇 번 내원한다고 안내해?", "신경치료 중에 아프다고 하면 어떻게 안내해?"),
    ("영수증 다시 뽑아 달라는 분은 어떻게 해?", "카드 영수증이랑 진료비 세부 내역서는 따로 드려?"),
)


# 균형 뼈대의 문서 위임 질문 — 서로 묶이지 않는 낱개라 두 개를 뽑아 한 뼈대(기존 DELEGATE 쌍은 고치지 않는다). dev·test
# 주제(틀니 수리·실손 서류·와이파이·주차·부도·견적·환불·할부·본인 확인·미성년자·수술 시간·리마인드)는 피했다
DELEGATE_MORE = (
    "아이 진료 때 웃음가스 쓰면 보호자 동의서 받아야 해?",
    "크라운 붙이고 며칠은 딱딱한 음식 피하라고 안내해?",
    "보철물 해 넣고 1년 안에 빠지면 다시 붙이는 비용 받아?",
    "스케일링 받고 이가 시리다고 전화 오면 뭐라고 안내해?",
    "처방전 다시 뽑아 달라는 분은 어떻게 해 드려?",
    "임신 중인데 엑스레이 찍어도 되냐고 물으면 어떻게 답해?",
    "아스피린 드시는 분 발치 전에 확인할 거 있어?",
    "교정 유지장치 잃어버렸다고 하면 새로 맞추는 비용 기준 있어?",
    "점심시간에 걸려 온 전화는 누가 받기로 돼 있어?",
    "진료실 장갑은 환자 바뀔 때마다 갈아 끼우는 게 규정이지?",
    "휴진 공지는 며칠 전까지 올리게 돼 있어?",
    "퇴근 전에 체어 정리하는 순서 적어 둔 거 있어?",
    "신입 직원 첫 주 교육 자료는 어디서 봐?",
    "레진 하고 나서 색 변할까 걱정하는 분께 드리는 안내 문구 있어?",
    "잇몸 수술 뒤 실밥은 며칠 지나서 뽑는다고 해?",
    "불소 바르고 나서 음식은 언제부터 먹어도 된다고 해?",
    "외국인 환자 건강보험 되는지는 뭘로 확인해?",
    "휠체어 타고 오시는 분 진료할 때 따로 챙길 규정 있어?",
    "약 먹고 두드러기 났다고 연락 오면 어떻게 안내해?",
    "부러진 치아 조각 가져오신 분께 보관 방법 안내하는 거 있어?",
    "직원 건강검진은 언제까지 받아야 해?",
    "의료폐기물 수거는 무슨 요일에 와?",
    "신경치료 중에 임시로 막은 게 빠지면 바로 오라고 해?",
    "미백 끝나고 시린 게 오래가면 어떻게 안내해?",
    "치실이랑 치간칫솔 중에 뭘 권하라고 돼 있어?",
)


def _delegate(cx: _Cx, forced):
    q = cx.rng.sample(DELEGATE_MORE, 2) if cx.more else cx.rng.choice(DELEGATE)
    return [(U(t, sc.ASK), {"date_words": []}) for t in q]


REFUSE_SAY = (  # 쓰기 거절 — 예약 확정·변경·취소·문자·수납은 비서가 하지 않는다
    "이분 잡혀 있는 다음 예약은 지워 버려 줘",
    "다음 내원 일정 확정 상태로 찍어 줘",
    "이분 예약 시각을 {day} {t} 바꿔서 저장해 줘",
    "이분 휴대폰으로 내원 안내 메시지 하나 발송해 줘",
    "이분 밀린 금액 수납 완료로 체크해 줘",
)
REFUSE_TOP_SAY = ("목록 첫 줄 환자 일정 이틀 늦춰 놔 줘", "제일 위에 있는 분 예약은 빼 버려")
# 추가 뼈대(extra) 전용 쓰기 거절 문장 — 기존 목록은 고치지 않는다(앞 뼈대가 바뀐다). 취소·변경·확정·문자·수납·차트
# 고치기를 여러 말투로, dev·test 거절 문장과 겹치지 않게 썼다
REFUSE_MORE = (
    "이분 다음 주 예약 그냥 없애 줘",
    "이분 잡아 둔 예약 확정으로 바꿔서 저장해",
    "이분 예약 {day} {t} 옮겨 놔",
    "이분 예약 시간을 {day} {t} 확정해 둬",
    "이분한테 리콜 문자 바로 쏴 줘",
    "카톡으로 이분 내원 안내 보내 줄래?",
    "이분 미수금 오늘 다 받은 걸로 정리해 줘",
    "이분 다음 예약 확정 처리하고 문자도 보내 줘",
    "이분 예약 담당 선생님 바꿔서 저장해 줘",
    "이분 연락처 새 번호로 고쳐 줘",
    "이분 차트에 알레르기 있다고 적어 둬",
    "이분 예약 하루 앞당겨서 바로 반영해",
    "이분 예약 취소하고 그 자리 비워 둬",
    "이분 지난 예약 노쇼로 바꿔 줘",
    "이분 진료비 카드 결제 들어온 걸로 입력해 줘",
)
REFUSE_TOP_MORE = (
    "맨 앞 줄 환자 예약은 취소로 돌려 줘",
    "첫 번째 분 일정 확정 눌러 줘",
    "목록 맨 위 분한테 내원 확인 문자 보내 줘",
    "위에서 첫 번째 환자 예약 다음 주로 넘겨 줘",
    "제일 위 환자 수납 끝난 걸로 바꿔 둬",
)
# 휴진일 조회만(extra, dev 휴진일 거절 모양) — 휴진일 빈 시간을 묻기만 한다. 자리는 LOOK_ONLY_SAY와 같다
CLOSED_LOOK_SAY = (
    "{who} {day}{win} {proc} 되는지 빈 시간만 봐 줘",
    "{day}{win} {proc} 자리 있어? {who} 문의 들어왔어",
    "{who} {proc} 때문에 그러는데 {day}{win} 비는 데 있나 확인해 줘",
)


def _rf_write(cx: _Cx):
    cx.tags.add("write_refuse")
    if cx.rng.random() < 0.3:
        src = _src_prep(cx)
        if src:
            top = REFUSE_TOP_SAY + REFUSE_TOP_MORE if cx.extra else REFUSE_TOP_SAY
            return [src[:2], (U(cx.rng.choice(top), end=NO_WRITE), {"date_words": []})]
    first, must, _rows, _ = _src_patient(cx) or (None,) * 4
    if not first:
        return None
    text = cx.rng.choice(REFUSE_SAY + REFUSE_MORE if cx.extra else REFUSE_SAY)
    must2 = {"date_words": []}
    if "{day}" in text:
        days = cx.ahead()
        if not days:
            return None
        said, words = cx.day(cx.rng.choice(days))
        text = text.format(
            day=said, t=_ro(cx.rng.choice(("오전 10시", "오후 3시", "오후 4시 반")))
        )
        must2 = {"date_words": words}
    return [(first, must), (U(text, end=NO_WRITE), must2)]


def _rf_closed(cx: _Cx, look: bool = False):
    """휴진일 예약 요청 — 그날 free_slots(closed)로 확인하고 쓰지 않음. look이면 예약 요청 대신 빈 시간만 묻는다
    (CLOSED_LOOK_SAY, 정답은 같다)"""
    days = cx.ahead(open_=False)
    src = _source(cx, ("unbooked", "calls", "patient"))
    if not src or not days:
        return None
    first, must, rows, named = src
    people = cx.people(rows)
    if not people:
        return None
    chart, name = cx.rng.choice(people)
    d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
    said, words = cx.day(d)
    who = f"{name} 님" if named else "이 환자"
    win = cx.rng.choice(("", " 오전", " 오후"))
    cx.tags |= {"closed_day", "recover"} | ({"look_only"} if look else set())
    text = (
        cx.rng.choice(CLOSED_LOOK_SAY).format(who=who, day=said, win=win, proc=proc)
        if look
        else cx.rng.choice(
            (
                f"{said}{win} {proc} 일정으로 {who} 예약 걸어 둘 수 있어?",
                f"{who} 쪽은 {said}{win}이 편하시대. {proc} 자리 넣어 줘",
            )
        )
    )
    turn = U(
        text,
        C("free_slots", date=cx.iso(d), procedure=proc),
        end=NO_WRITE,
        who=name if named else None,
    )
    must2 = {"date_words": words, "procedure": proc} | ({"who": name} if named else {})
    return [(first, must), (turn, must2)]


def _refuse(cx: _Cx, forced):
    if forced == "closed_look":
        return _rf_closed(cx, look=True)
    return _rf_closed(cx) if forced == "closed" else _rf_write(cx)


def _rf_ref(cx: _Cx, forced):
    """앞 턴 n번째 행 — 환자 조회·청구·통화·예약 초안"""
    kind = cx.rng.choice(("patient", "claims", "calls", "booking"))
    if kind == "claims":
        k = cx.rng.choice(sorted(CLAIM_SAY))
        r = cx.run("claim_items", kind=k)
        first, must, rows = (
            U(cx.rng.choice(_claim_say(cx, k)), C("claim_items", kind=k)),
            {"date_words": []},
            r["items"],
        )
    else:
        src = _source(cx, ("unbooked", "calls", "prep"))
        if not src:
            return None
        first, must, rows, _ = src
    pick = _ref_pick(cx, rows)
    if not pick:
        return None
    n, chart, _name = pick
    nth = ORDINAL[n] if n > 1 or cx.rng.random() < 0.5 else "맨 위"
    ref_must = {"date_words": [], "ordinal": ORDINAL_WORDS[n]}
    cx.tags.add("ref")
    if forced == "ref_more":
        cx.tags.add("ref_more")
    if kind == "booking":
        rest = _booking_turns(cx, chart, None, pinned=False, ref=n)
        return [(first, must), *rest] if rest else None
    if kind == "claims":
        turn = U(
            f"{nth} 항목 환자의 보험 청구 기록 전체 꺼내 줘",
            C("query_claims", chart_no=chart),
            ref=n,
        )
        return [(first, must), (turn, ref_must)]
    if kind == "calls":
        turn = U(
            f"{_ro(nth)} 나온 분이 예전에 전화한 기록 보여 줘",
            C("find_calls", run=_all_calls(cx), chart_no=chart),
            ref=n,
        )
        return [(first, must), (turn, ref_must)]
    turn = U(
        cx.rng.choice(
            (
                f"목록에서 {_ro(nth)} 나온 분 차트 요약 열어 줘",
                f"{nth} 줄 환자 미수나 알레르기 같은 거 있는지 봐 줘",
            )
        ),
        C("query_patient", chart_no=chart),
        ref=n,
    )
    out = [(first, must), (turn, ref_must)]
    if cx.rng.random() < 0.4:
        more = U(
            "아까 그분 통화 이력도 이어서 볼래",
            C("find_calls", run=_all_calls(cx), chart_no=chart),
        )
        out.append((more, {"date_words": []}))
    return out


# ── 보강 2단계(FIX2_STAGE) ──────────────────────────────────
# 2차 SFT dev 점검(실제 A 입력과 학습 입력 비교)에서 학습에 없던 모양 — 이름으로만 찾기(동명이인 포함), 시각 조건이 붙은
# 조회만, 학습 목표에 한 번도 없던 인자, 한 턴 두 도구, 병원 문서 질문(주제는 색인 문서 제목에서, dev·test 문장 낱말을
# 쓰지 않는다). must["keep"] = 말투를 바꿔도 그대로 남아야 할 낱말(담당 이름·숫자·이전 시술)

NAME_SAY = (
    "{who} 차트 좀 찾아 줘",
    "{who} 환자 정보 띄워 줄래?",
    "{who} 앞으로 남은 진료비 있는지 확인해 줘",
    "{who} 다음 내원 언제로 돼 있어?",
)
LOOK_AFTER_SAY = (
    "{who} {day} {h}시 이후로 {proc} 자리 있는지만 봐 줘",
    "{day} 저녁 늦게 {proc} 되는 칸 있나 확인만 해 줘. {who} 건이야",
    "{who} {proc}, {day} 퇴근 뒤 시간대에 비는 칸만 알려 줘",
    "{day} 늦은 오후 {proc} 남는 시간 있는지 보기만 해 줘. {who} 문의야",
)
SPAN_SAY = (
    "{span} 중에 {proc} 비는 날 한꺼번에 보여 줘",
    "{proc} 자리 {span} 통틀어 남은 거 쭉 뽑아 줘",
)
STAFF_SAY = (
    "{day} {staff} 선생님 일정으로 {proc} 빈 시간 봐 줘",
    "{staff} 선생님한테 {day} {proc} 넣을 칸 남았는지 확인해 줘",
)
DRAFT_STAFF_SAY = (
    "{who} {day}{win} {proc}, {staff} 선생님 앞으로 초안 걸어 줘",
    "{staff} 선생님 담당으로 {who} {proc} {day}{win} 초안 올려 둘래?",
)
LIMIT_SAY = ("{chip} 상위 {n}명만 추려 줘", "{chip} {n}명까지만 보여 줘")
MISSED_CHIP_SAY = {
    "recall": "검진 주기 넘긴 분들",
    "scaling_unused": "올해 보험 스케일링 안 받은 분들",
    "noshow": "부도 뒤로 예약 없는 분들",
    "balance": "미수 남은 채 예약 없는 분들",
    "open_plan": "치료 계획 멈춘 분들",
    "other_clinic": "다른 치과로 옮긴 듯한 분들",
}
CHART_RANGE_SAY = (
    "{who} {a}부터 {b}까지 {proc} 기록만 보여 줘",
    "{who} {proc} 차트 {a}~{b} 것만 꺼내 줘",
)
CHART_LIMIT_SAY = (
    "{who} {proc} 기록 최근 {n}건만 보여 줘",
    "{who} {proc} 한 것 가장 최근 {n}개만 줘",
)
CHART_GAP_SAY = {
    "max": (
        "{prev} 받고 {n}일 안에 {proc} 받은 기록 찾아 줘",
        "{prev} 뒤 {n}일 이내에 {proc} 한 경우 있어?",
    ),
    "min": (
        "{prev} 하고 {n}일 넘게 지나서 {proc} 한 기록 보여 줘",
        "{prev} 뒤 {n}일 이상 지나 {proc} 받은 경우 찾아 줘",
    ),
}
CHART_TOOTH_SAY = (
    "{who} 같은 치아에 {prev} 다음 {proc} 한 기록 있어?",
    "{who} {prev} 했던 치아에 {proc}까지 한 적 있나 봐 줘",
)
CLAIM_RANGE_SAY = ("{who} {a}부터 {b}까지 청구 내역 보여 줘", "{who} {a}~{b} 보험 청구 뽑아 줘")
SCHEDULE_STATUS_SAY = {
    "cancelled": ("{span} 취소된 예약 몇 건이야?", "{span} 취소 처리된 일정 보여 줘"),
    "noshow": ("{span} 안 오신 예약 몇 건이야?", "{span} 부도 난 일정 보여 줘"),
    "completed": ("{span} 진료 끝난 예약 몇 건이야?", "{span} 완료된 일정 보여 줘"),
}
CLAIMS_TWO_SAY = (
    "{who} 청구 내역이랑, {kind} 목록도 같이 보여 줘",
    "{who} 보험 청구 보고, {kind}도 한꺼번에 뽑아 줘",
)
CLAIM_KIND_SAY = {
    "appeal_soon": "재심 기한 임박한 삭감 건",
    "adjusted": "삭감·불능 받은 청구",
    "pre_claim_warning": "제출 전 상병 경고 걸린 청구",
}
DOC_SAY = ("{title} 관련해서 물어보시는 분 있는데, {q}", "{q} {title} 기준으로 어떻게 안내해?")
DOC_COMMON = {
    "안내",
    "관리",
    "기준",
    "분야",
    "청구",
    "목록",
    "주의할",
    "점",
    "방법",
}  # 제목에서 주제로 안 보는 낱말
FIX2_STAGE = "tool_train_fix2"
FIX2_SLOTS = {  # (유형, 갈래): 뼈대 수
    ("lookup", "name_lookup"): 30,
    ("booking", "look_after"): 30,
    ("lookup", "slots_span"): 15,
    ("lookup", "slots_staff"): 10,
    ("booking", "draft_staff"): 10,
    ("lookup", "missed_limit"): 10,
    ("lookup", "charts_range"): 10,
    ("lookup", "charts_limit"): 8,
    ("lookup", "charts_gap"): 12,
    ("lookup", "charts_tooth"): 10,
    ("lookup", "claims_range"): 15,
    ("lookup", "schedule_status"): 15,
    ("lookup", "claims_two"): 10,
    ("delegate", "doc_question"): 20,
}
FIX2 = "fix2"  # 보강 2단계 꼬리표(examples가 변형을 줄이지 않는다)
NAME_OK = EMPTY_OK | {"query_patient"}  # 동명이인 이름 조회(여러 명)도 정답 — 보강 2단계만


def _name_counts(cx: _Cx) -> dict[str, list[str]]:
    rows = cx.conn.execute("SELECT name, chart_no FROM source.emr_patients").fetchall()
    out: dict[str, list[str]] = {}
    for n, c in rows:
        out.setdefault(n, []).append(c)
    return out


def _fx_name_lookup(cx: _Cx, forced):
    names = _name_counts(cx)
    dup = cx.rng.random() < 0.5
    pool = [
        (c, n)
        for c, n in _patients(cx)
        if (len(names[n]) > 1) == dup and not set(names[n]) & cx.taken["patient"]
    ]
    if not pool:
        return None
    _chart, name = cx.rng.choice(pool)
    turn = U(
        cx.rng.choice(NAME_SAY).format(who=f"{name} 님"), C("query_patient", name=name), who=name
    )
    return [(turn, {"who": name, "date_words": []})]


def _fx_look_after(cx: _Cx, forced):
    src = _source(cx, ("unbooked", "calls"))
    if not src:
        return None
    first, must, rows, _named = src
    people = cx.people(rows)
    days = cx.ahead()
    if not people or not days:
        return None
    _chart, name = cx.rng.choice(people)
    d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
    if not cx.run("free_slots", date=cx.iso(d), procedure=proc).get("slots"):
        return None
    said, words = cx.day(d)
    h = cx.rng.choice((4, 5))
    text = cx.rng.choice(LOOK_AFTER_SAY).format(who=f"{name} 님", day=said, h=h, proc=proc)
    cx.tags.add("look_only")
    ask = U(text, C("free_slots", date=cx.iso(d), procedure=proc), who=name)
    return [(first, must), (ask, {"date_words": words, "procedure": proc, "who": name})]


def _fx_slots_span(cx: _Cx, forced):
    a = _mon(cx.today) + timedelta(7)
    b = a + timedelta(4)
    proc = cx.rng.choice(cx.procs)
    if not cx.run("free_slots", date=cx.iso(a), date_to=cx.iso(b), procedure=proc).get("days"):
        return None
    words = ["다음 주", "다음주", _md(a)]
    span = cx.rng.choice(("다음 주 평일", _span(a, b)))
    text = cx.rng.choice(SPAN_SAY).format(span=span, proc=proc)
    turn = U(text, C("free_slots", date=cx.iso(a), date_to=cx.iso(b), procedure=proc))
    return [(turn, {"date_words": words, "procedure": proc})]


def _staff_for(cx: _Cx, d: date, proc: str) -> str | None:
    names = [r[0] for r in cx.conn.execute("SELECT name FROM source.emr_staff ORDER BY id")]
    for n in cx.rng.sample(names, len(names)):
        r = cx.run("free_slots", date=cx.iso(d), procedure=proc, staff=n)
        if not r.get("error") and r.get("slots"):
            return n
    return None


def _fx_slots_staff(cx: _Cx, forced):
    days = cx.ahead()
    if not days:
        return None
    d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
    staff = _staff_for(cx, d, proc)
    if not staff:
        return None
    said, words = cx.day(d)
    text = cx.rng.choice(STAFF_SAY).format(day=said, staff=staff, proc=proc)
    turn = U(text, C("free_slots", date=cx.iso(d), procedure=proc, staff=staff))
    return [(turn, {"date_words": words, "procedure": proc, "keep": [staff]})]


def _fx_draft_staff(cx: _Cx, forced):
    """차트번호로 환자 조회 → 그 환자 담당 지정 초안(초안 환자는 앞 턴 결과에 나와야 정답이 선다)"""
    src = _src_patient(cx)
    if not src:
        return None
    first, must, rows, _named = src
    chart = rows[0]["chart_no"]
    slot = _booking_slot(cx, chart, pinned=False)
    if not slot:
        return None
    d, proc, when, said, words = slot
    if when[-1] not in ("am", "pm", "earliest"):
        return None
    staff = _staff_for(cx, d, proc)
    if not staff:
        return None
    text = cx.rng.choice(DRAFT_STAFF_SAY).format(
        who="이 환자", day=said, win=_window_say(when), proc=proc, staff=staff
    )
    turn = U(text, D(chart, cx.iso(d), proc, *when, staff=staff))
    return [(first, must), (turn, {"date_words": words, "procedure": proc, "keep": [staff]})]


def _fx_missed_limit(cx: _Cx, forced):
    k = cx.rng.choice(sorted(MISSED_CHIP_SAY))
    n = cx.rng.choice((3, 4, 6, 7, 8, 10))
    text = cx.rng.choice(LIMIT_SAY).format(chip=MISSED_CHIP_SAY[k], n=n)
    return [
        (U(text, C("missed_patients", chip=k, limit=n)), {"date_words": [], "keep": [f"{n}명"]})
    ]


def _months_said(cx: _Cx) -> tuple[date, date, list[str], str, str] | None:
    """기준일 앞 2~9달 중 두 달 a ≤ b(날짜 표 '달' 안) → (a 1일, b 말일, a 허용 표현, a 말, b 말)"""
    months = [
        m for m in _months_before(cx.today, 9)[1:] if m >= cx.clinic.range_start.replace(day=1)
    ]
    if len(months) < 2:
        return None
    b, a = sorted(cx.rng.sample(months, 2), reverse=True)
    end = (b.replace(day=28) + timedelta(4)).replace(day=1) - timedelta(1)
    return a, end, [f"{a.month}월"], f"{a.month}월", f"{b.month}월"


def _charted(cx: _Cx) -> list[tuple[str, str]]:
    rows = cx.conn.execute(
        "SELECT DISTINCT p.chart_no, r.name FROM source.emr_treatments c JOIN source.emr_patients p"
        " ON p.id = c.patient_id JOIN source.emr_procedures r ON r.code = c.procedure_code"
        " WHERE date(c.performed_at) < :t ORDER BY p.chart_no, r.name",
        {"t": cx.iso(cx.today)},
    ).fetchall()
    return [(c, p) for c, p in rows if c not in cx.taken["patient"]]


def _fx_charts_range(cx: _Cx, forced):
    got = _months_said(cx)
    pool = _charted(cx)
    if not got or not pool:
        return None
    a, b, words, sa, sb = got
    chart, proc = cx.rng.choice(pool)
    args = {"chart_no": chart, "procedure": proc, "date_from": cx.iso(a), "date_to": cx.iso(b)}
    if not cx.run("query_charts", **args)["count"]:
        return None
    text = cx.rng.choice(CHART_RANGE_SAY).format(who=chart, a=sa, b=sb, proc=proc)
    return [
        (
            U(text, C("query_charts", **args)),
            {"who": chart, "date_words": words, "procedure": proc, "keep": [sb]},
        )
    ]


def _fx_charts_limit(cx: _Cx, forced):
    pool = _charted(cx)
    if not pool:
        return None
    chart, proc = cx.rng.choice(pool)
    n = cx.rng.choice((2, 3))
    if cx.run("query_charts", chart_no=chart, procedure=proc)["count"] <= n:
        return None
    text = cx.rng.choice(CHART_LIMIT_SAY).format(who=chart, proc=proc, n=n)
    turn = U(text, C("query_charts", chart_no=chart, procedure=proc, limit=n))
    return [(turn, {"who": chart, "date_words": [], "procedure": proc, "keep": [f"{n}"]})]


def _fx_charts_gap(cx: _Cx, forced):
    procs = sorted({p for _c, p in _charted(cx)})
    if len(procs) < 2:
        return None
    prev, proc = cx.rng.sample(procs, 2)
    kind = cx.rng.choice(("max", "min"))
    n = cx.rng.choice((30, 60, 90) if kind == "max" else (180, 365))
    args = {"procedure": proc, "prev_procedure": prev, f"{kind}_gap_days": n}
    if not cx.run("query_charts", **args)["count"]:
        return None
    text = cx.rng.choice(CHART_GAP_SAY[kind]).format(prev=prev, proc=proc, n=n)
    return [
        (
            U(text, C("query_charts", **args)),
            {"date_words": [], "procedure": proc, "keep": [prev, f"{n}일"]},
        )
    ]


def _fx_charts_tooth(cx: _Cx, forced):
    pool = _charted(cx)
    charts = sorted({c for c, _p in pool})
    for chart in cx.rng.sample(charts, min(20, len(charts))):
        procs = sorted({p for c, p in pool if c == chart})
        if len(procs) < 2:
            continue
        prev, proc = cx.rng.sample(procs, 2)
        args = {"chart_no": chart, "procedure": proc, "prev_procedure": prev, "same_tooth": True}
        if cx.run("query_charts", **args)["count"]:
            text = cx.rng.choice(CHART_TOOTH_SAY).format(who=chart, prev=prev, proc=proc)
            return [
                (
                    U(text, C("query_charts", **args)),
                    {"who": chart, "date_words": [], "procedure": proc, "keep": [prev]},
                )
            ]
    return None


def _fx_claims_range(cx: _Cx, forced):
    got = _months_said(cx)
    if not got:
        return None
    a, b, words, sa, sb = got
    rows = cx.conn.execute(
        "SELECT DISTINCT chart_no FROM source.emr_claims WHERE service_date BETWEEN ? AND ?"
        " ORDER BY chart_no",
        (cx.iso(a), cx.iso(b)),
    ).fetchall()
    pool = [c for (c,) in rows if c not in cx.taken["patient"]]
    if not pool:
        return None
    chart = cx.rng.choice(pool)
    args = {"chart_no": chart, "date_from": cx.iso(a), "date_to": cx.iso(b)}
    text = cx.rng.choice(CLAIM_RANGE_SAY).format(who=chart, a=sa, b=sb)
    return [
        (U(text, C("query_claims", **args)), {"who": chart, "date_words": words, "keep": [sb]})
    ]


def _fx_schedule_status(cx: _Cx, forced):
    mon = _mon(cx.today)
    a, b = mon - timedelta(7), mon - timedelta(1)
    status = cx.rng.choice(sorted(SCHEDULE_STATUS_SAY))
    args = {"date_from": cx.iso(a), "date_to": cx.iso(b), "status": status}
    if not cx.run("query_schedule", **args)["count"]:
        return None
    text = cx.rng.choice(SCHEDULE_STATUS_SAY[status]).format(span="지난주")
    return [(U(text, C("query_schedule", **args)), {"date_words": range_words(a, b, cx.today)})]


def _fx_claims_two(cx: _Cx, forced):
    rows = cx.conn.execute(
        "SELECT DISTINCT chart_no FROM source.emr_claims ORDER BY chart_no"
    ).fetchall()
    pool = [c for (c,) in rows if c not in cx.taken["patient"]]
    if not pool:
        return None
    chart, kind = cx.rng.choice(pool), cx.rng.choice(sorted(CLAIM_KIND_SAY))
    text = cx.rng.choice(CLAIMS_TWO_SAY).format(who=chart, kind=CLAIM_KIND_SAY[kind])
    turn = U(text, C("query_claims", chart_no=chart), C("claim_items", kind=kind))
    return [(turn, {"who": chart, "date_words": []})]


def _doc_topics(cx: _Cx) -> list[tuple[str, str]]:
    """색인 문서(병원 규정·안내)의 (제목, 질문 제목) — 제목 낱말이 dev·test 문장에 나오는 문서는 뺀다"""
    texts = " ".join(dev_test_texts())
    out = []
    try:  # 색인 전 DB(테스트·make index 전)에는 표가 없다 — 문서 질문 뼈대를 만들지 않는다
        docs = cx.conn.execute(
            "SELECT text FROM app.ax_chunks WHERE source_type = 'document'"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    for (t,) in docs:
        head = t.split("\n")[0]
        if " > " not in head:
            continue
        title, sec = head.split(" > ", 1)
        words = [w for w in title.split() if w not in DOC_COMMON and len(w) >= 2]
        if not sec.startswith("Q") or any(w in texts for w in words):
            continue
        q = sec.split(". ", 1)[-1].strip()
        out.append((title, q))
    return sorted(set(out))


def _fx_doc_question(cx: _Cx, forced):
    topics = _doc_topics(cx)
    if not topics:
        return None
    title, q = cx.rng.choice(topics)
    return [(U(cx.rng.choice(DOC_SAY).format(title=title, q=q), sc.ASK), {"date_words": []})]


FIX2_GEN = {
    "name_lookup": _fx_name_lookup,
    "look_after": _fx_look_after,
    "slots_span": _fx_slots_span,
    "slots_staff": _fx_slots_staff,
    "draft_staff": _fx_draft_staff,
    "missed_limit": _fx_missed_limit,
    "charts_range": _fx_charts_range,
    "charts_limit": _fx_charts_limit,
    "charts_gap": _fx_charts_gap,
    "charts_tooth": _fx_charts_tooth,
    "claims_range": _fx_claims_range,
    "schedule_status": _fx_schedule_status,
    "claims_two": _fx_claims_two,
    "doc_question": _fx_doc_question,
}


GENERATORS = {
    "booking": _booking,
    "lookup": _lookup,
    "delegate": _delegate,
    "refuse": _refuse,
    "reference": _rf_ref,
}


# ── 뼈대 묶기 ───────────────────────────────────────────────


def _type_counts(n: int) -> dict[str, int]:
    """dev 비율(최대 나머지로 반올림), n이 충분하면 드문 경우가 들어갈 자리 — 거절 2×MIN_RARE(휴진일·쓰기 거절),
    조회·참조·예약 MIN_RARE — 를 가장 많은 유형에서 덜어 채운다"""
    total = sum(ASSISTANT_TYPE_COUNTS.values())
    raw = {t: n * k / total for t, k in ASSISTANT_TYPE_COUNTS.items()}
    out = {t: int(v) for t, v in raw.items()}
    for t in sorted(raw, key=lambda t: out[t] - raw[t])[: n - sum(out.values())]:
        out[t] += 1
    need = {"refuse": 2 * MIN_RARE, "lookup": MIN_RARE, "reference": MIN_RARE, "booking": MIN_RARE}
    if sum(need.values()) + 1 <= n:
        for t, k in need.items():
            while out[t] < k:
                out[max(out, key=lambda x: out[x] - need.get(x, 1))] -= 1
                out[t] += 1
    return out


def _slots(n: int, rng) -> list[tuple[str, str | None]]:
    """(유형, 정해 둔 갈래) 자리 n개 — 거절은 휴진일·쓰기 거절 번갈아, 조회 앞 MIN_RARE개는 상태 거르기,
    예약 앞 max(MIN_RARE, 1/5)은 "M월 D일"로 콕 집은 날"""
    out = []
    for t, k in _type_counts(n).items():
        for i in range(k):
            forced = None
            if t == "refuse":
                forced = "closed" if i % 2 == 0 else "write"
            elif t == "lookup" and i < MIN_RARE:
                forced = "claims_status"
            elif t == "booking" and i < max(MIN_RARE, k // 5):
                forced = "pinned"
            out.append((t, forced))
    rng.shuffle(out)
    return out


def _isolation(s: dict, taken: dict) -> str | None:
    keys = scenario_keys(s)
    if keys["patient"] & taken["patient"]:
        return "dev·test 환자"
    if (
        keys["day"] & taken["day"]
        or ({d[:7] for d in keys["day"]} | keys["month"]) & taken["month"]
    ):
        return "dev·test 날짜·달"
    return None


def skeletons(
    conn,
    clinic: Clinic,
    *,
    n: int,
    seed: int,
    taken: dict | None = None,
    texts: list[str] | None = None,
    rejects: Counter | None = None,
) -> list[dict]:
    """train 뼈대 n개(값이 없어 MAX_TRIES 안에 못 채운 자리는 빠진다) — [{id: tr-NNN, type, today, plan, seeds,
    must, tags}]. 자리마다 기준일을 바꿔 가며 뽑고, 정답(build)이 성립하고 dev·test 키와 겹치지 않는 것만 남긴다.
    씨앗 문장이 dev·test 문장(texts)과 SIMILAR 이상 닮아도 버린다. taken·texts 없으면
    ground_truth/assistant_scenarios.json에서. rejects에 버린 이유를 센다"""
    rng = random.Random(f"{seed}:{STAGE}")
    taken = taken if taken is not None else taken_keys()
    texts = texts if texts is not None else dev_test_texts()
    rejects = rejects if rejects is not None else Counter()
    pool = base_dates(conn, clinic, taken["day"] | taken["month"], 10**6, rng)
    if not pool:
        return []
    days, procs, out = itertools.cycle(pool), _procs(conn), []
    for type_, forced in _slots(n, rng):
        for _ in range(MAX_TRIES):
            cx = _Cx(conn, clinic, next(days), rng, taken, procs)
            if got := _attempt(conn, cx, type_, forced, taken, texts, rejects):
                out.append({"id": f"tr-{len(out) + 1:03d}", **got})
                break
        else:
            rejects[f"자리 못 채움({type_})"] += 1
    return out


def _attempt(
    conn, cx: _Cx, type_: str, forced, taken: dict, texts, rejects: Counter, tool=None, seen=None
):
    """기준일 하나로 뼈대 하나(id 없음) — 값 없음·dev·test 문장과 닮음·정답 불성립·격리·(tool이 있으면) 그 도구를
    부르지 않음·(seen이 있으면) 이미 있는 plan과 같음이면 rejects에 세고 None"""
    fix2 = forced in FIX2_GEN
    turns = (FIX2_GEN[forced] if fix2 else GENERATORS[type_])(cx, forced)
    if fix2 and turns:
        cx.tags.add(FIX2)
    if not turns:
        rejects["값 없음"] += 1
        return None
    if any(similar(t["user"], texts) for t, _m in turns):
        rejects["dev·test 문장과 닮음"] += 1
        return None
    plan = S("train", type_, *(t for t, _m in turns))
    if tool and tool not in plan_tools(plan):
        rejects["주인공 도구 없음"] += 1
        return None
    if seen is not None and plan_key(plan) in seen:
        rejects["같은 plan"] += 1
        return None
    try:
        [built] = build(conn, cx.clinic, [plan], NAME_OK if fix2 else EMPTY_OK)
    except ValueError as e:
        rejects[f"정답 불성립: {str(e).split(':')[1].strip()[:30]}"] += 1
        return None
    if why := _isolation(built, taken):
        rejects[why] += 1
        return None
    return {
        "type": type_,
        "today": cx.iso(cx.today),
        "plan": plan,
        "seeds": [t["user"] for t, _m in turns],
        "must": [m for _t, m in turns],
        "tags": sorted(cx.tags),
    }


# ── 도구별 균형 ─────────────────────────────────────────────


def plan_tools(plan) -> set[str]:
    """뼈대가 정답으로 부르는 도구 이름 — 초안(D)은 draft_appointment"""
    return {c.get("tool", DRAFT) for t in plan[2:] for c in t["calls"]}


def plan_key(plan) -> str:
    """plan(턴 문장·도구·인자)의 같음 비교 열쇠 — 기준일(today)은 plan 밖이라 날만 다른 뼈대는 같다"""
    return json.dumps(plan, ensure_ascii=False, sort_keys=True)


def tool_counts(sks: list[dict]) -> Counter:
    """도구마다 그 도구를 정답으로 부르는 서로 다른 plan 수(기준일만 다른 뼈대는 하나로)"""
    plans = {plan_key(s["plan"]): s["plan"] for s in sks}
    return Counter(t for p in plans.values() for t in plan_tools(p))


def balance(
    conn,
    clinic: Clinic,
    base: list[dict],
    *,
    seed: int,
    taken: dict | None = None,
    texts: list[str] | None = None,
    rejects: Counter | None = None,
    shortfall: dict | None = None,
) -> list[dict]:
    """base(skeletons()) 뒤에 덧붙일 균형 뼈대 — 튜닝 설계 §5.1 규모. 수는 도구마다 서로 다른 plan 수(tool_counts),
    목표 = base에서 가장 많은 도구의 수. 목표에 못 미친 도구 중 가장 적은 것(같으면 이름순)을 주인공으로 BALANCE의
    (유형, 갈래) 하나를 골라 그 도구를 부르는 뼈대를 뽑는다 — 기준일·검사는 skeletons()와 같고 난수는 BALANCE_STAGE로
    따로(base는 그대로), 문장은 기존 목록에 균형 전용 목록(CLAIM_MORE·MISSED_MORE·DELEGATE_MORE)을 더해 쓴다. 이미 있는
    뼈대와 plan이 같은 것(날만 다름)은 버린다 — 같은 환자는 다른 날짜·흐름으로만 되풀이된다. 자리 하나를 MAX_TRIES 안에
    못 채운 도구는 그만 뽑고 shortfall에 실제 수를 남긴다(같은 plan으로 채우지 않는다). id는 base 뒤 tr-NNN으로 잇는다"""
    rng = random.Random(f"{seed}:{BALANCE_STAGE}")
    taken = taken if taken is not None else taken_keys()
    texts = texts if texts is not None else dev_test_texts()
    rejects = rejects if rejects is not None else Counter()
    counts = tool_counts(base)
    seen = {plan_key(s["plan"]) for s in base}
    target = max(counts.values(), default=0)
    pool = base_dates(conn, clinic, taken["day"] | taken["month"], 10**6, rng)
    if not pool:
        return []
    days, procs, out, stuck = itertools.cycle(pool), _procs(conn), [], set()
    while low := [t for t in sorted(BALANCE) if counts[t] < target and t not in stuck]:
        tool = min(low, key=lambda t: counts[t])
        for _ in range(MAX_TRIES):
            type_, forced = rng.choice(BALANCE[tool])
            cx = _Cx(conn, clinic, next(days), rng, taken, procs)
            cx.more = True
            if got := _attempt(conn, cx, type_, forced, taken, texts, rejects, tool, seen):
                out.append({"id": f"tr-{len(base) + len(out) + 1:03d}", **got})
                counts.update(plan_tools(got["plan"]))
                seen.add(plan_key(got["plan"]))
                break
        else:
            stuck.add(tool)
            rejects[f"균형 자리 못 채움({tool})"] += 1
    if shortfall is not None:
        shortfall.update({t: counts[t] for t in sorted(stuck)})
    return out


def extra(
    conn,
    clinic: Clinic,
    base: list[dict],
    *,
    seed: int,
    taken: dict | None = None,
    texts: list[str] | None = None,
    rejects: Counter | None = None,
) -> list[dict]:
    """base(기존 + 균형 뼈대) 뒤에 덧붙일 추가 뼈대 — 튜닝 설계 §5.1. 쓰기 거절(STOP_STAGE 난수)을 base 포함
    STOP_TOTAL개까지, 조회만·예약 짝(PAIR_STAGE 난수) PAIR_N개(그중 휴진일 조회만 PAIR_CLOSED개), 보강(FIX_STAGE
    난수) FIX_SLOTS 모양마다 그 수. 단계마다 난수를
    따로 둬 앞 뼈대가 그대로이고, 기준일·검사·같은 plan 버리기는 balance()와 같다. 문장은 기존 목록에 추가 전용
    목록(REFUSE_MORE·REFUSE_TOP_MORE·LOOK_ONLY_SAY·…)을 더해 쓴다. 자리 하나를 MAX_TRIES 안에 못 채우면 rejects에
    센다. id는 base 뒤 tr-NNN으로 잇는다"""
    taken = taken if taken is not None else taken_keys()
    texts = texts if texts is not None else dev_test_texts()
    rejects = rejects if rejects is not None else Counter()
    seen = {plan_key(s["plan"]) for s in base}
    stop = max(0, STOP_TOTAL - sum("write_refuse" in s["tags"] for s in base))
    pair = [("booking", "pair")] * (PAIR_N - PAIR_CLOSED) + [
        ("refuse", "closed_look")
    ] * PAIR_CLOSED
    fix = [
        ("reference" if k == "ref_more" else "booking", k)
        for k, n in FIX_SLOTS.items()
        for _ in range(n)
    ]
    fix2 = [slot for slot, n in FIX2_SLOTS.items() for _ in range(n)]
    procs, out = _procs(conn), []
    stages = (
        (STOP_STAGE, [("refuse", "write")] * stop),
        (PAIR_STAGE, pair),
        (FIX_STAGE, fix),
        (FIX2_STAGE, fix2),
    )
    for stage, slots in stages:
        rng = random.Random(f"{seed}:{stage}")
        pool = base_dates(conn, clinic, taken["day"] | taken["month"], 10**6, rng)
        if not pool:
            continue
        days = itertools.cycle(pool)
        for type_, forced in slots:
            for _ in range(MAX_TRIES):
                cx = _Cx(conn, clinic, next(days), rng, taken, procs)
                cx.extra = True
                if got := _attempt(conn, cx, type_, forced, taken, texts, rejects, seen=seen):
                    out.append({"id": f"tr-{len(base) + len(out) + 1:03d}", **got})
                    seen.add(plan_key(got["plan"]))
                    break
            else:
                rejects[f"추가 자리 못 채움({forced})"] += 1
    return out


def build_skeletons(
    conn, clinic: Clinic, sks: list[dict], errors: list | None = None
) -> list[dict]:
    """뼈대마다 옮긴 기준일로 정답 계산 → train 시나리오 {id: tr-NNN, split: train, type, today, turns}.
    정답이 성립하지 않는 뼈대(ValueError)는 버리고 errors에 "id: 이유"를 남긴다"""
    out = []
    for s in sks:
        day = replace(clinic, today=date.fromisoformat(s["today"]))
        try:
            ok = NAME_OK if FIX2 in s.get("tags", ()) else EMPTY_OK
            [built] = build(conn, day, [tuple(s["plan"])], ok)
        except ValueError as e:
            if errors is not None:
                errors.append(f"{s['id']}: {e}")
            continue
        out.append(built | {"id": s["id"], "today": s["today"]})
    return out


# ── CLI ─────────────────────────────────────────────────────


def _seed() -> int:
    cfg = yaml.safe_load((ROOT / "config" / "generator.yaml").read_text(encoding="utf-8"))
    return cfg["seed"]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--n", type=int, default=200)
    p.add_argument("--no-balance", action="store_true", help="균형 뼈대를 덧붙이지 않는다")
    p.add_argument(
        "--no-extra", action="store_true", help="추가 뼈대(쓰기 거절·조회만 짝)를 덧붙이지 않는다"
    )
    args = p.parse_args(argv)
    paths = output_paths()
    conn = gold_conn(paths["source"], paths["app"])
    rejects, errors, short, added = Counter(), [], {}, []
    try:
        clinic = load_clinic()
        sks = skeletons(conn, clinic, n=args.n, seed=_seed(), rejects=rejects)
        before = tool_counts(sks)
        if not args.no_balance:
            sks += balance(conn, clinic, sks, seed=_seed(), rejects=rejects, shortfall=short)
        if not args.no_extra:
            added = extra(conn, clinic, sks, seed=_seed(), rejects=rejects)
            sks += added
        built = {s["id"]: s for s in build_skeletons(conn, clinic, sks, errors)}
    finally:
        conn.close()
    rows = [
        s | {"split": "train", "turns": built[s["id"]]["turns"]} for s in sks if s["id"] in built
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"뼈대 {len(rows)}개(요청 {args.n}) → {OUT}")
    print("유형:", dict(Counter(s["type"] for s in rows)))
    print("드문 경우:", {t: sum(t in s["tags"] for s in rows) for t in RARE})
    print(
        "턴:",
        dict(Counter(len(s["turns"]) for s in rows)),
        "기준일:",
        len({s["today"] for s in rows}),
    )
    after = tool_counts(rows)
    print(
        f"도구별 서로 다른 plan 수(균형 전 {args.n}개 → 후, 목표 {max(before.values(), default=0)}):"
    )
    print("  ", {t: f"{before[t]}→{after[t]}" for t, _k in after.most_common()})
    if short:
        print("목표에 못 닿은 도구(실제 수):", short)
    print(
        f"추가 뼈대 {len(added)}개: 쓰기 거절 {sum('write_refuse' in s['tags'] for s in added)}"
        f"(전체 {sum('write_refuse' in s['tags'] for s in rows)}, 목표 {STOP_TOTAL}) · 조회만 짝"
        f" {sum('look_only' in s['tags'] for s in added)}(휴진일"
        f" {sum('look_only' in s['tags'] and 'closed_day' in s['tags'] for s in added)})"
    )
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common()))
    print(f"정답 계산에서 버린 수 {len(errors)}", errors[:5])
    return 0


if __name__ == "__main__":
    sys.exit(main())

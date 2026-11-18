"""툴콜링 train 뼈대 — 튜닝 설계 §5.1. 유형·턴·도구·인자·환자·날짜를 코드가 실제 데이터에서 뽑고, 정답은
evaluation/assistant_scenarios.py build가 그대로 계산한다(문장은 다음 단계 LLM이 바꿔 쓴다 — 여기 씨앗 문장은 코드 틀).

- 기준일: 시나리오마다 데이터 기간 안 과거 영업 평일로 옮긴다(Clinic.today 교체 — 도구 설명의 "오늘"·before_today·
  정답 계산이 모두 그 날). dev·test는 앱 기준일 앞뒤 날짜를 이미 써서, train은 그 날·그 달에 닿지 않는 날만 고른다
- 분할 격리: 정답 키(generator.verify scenario_keys — 환자·날짜·달)가 dev·test와 겹치면 다시 뽑는다. 날짜는 같은 날뿐
  아니라 dev·test가 닿은 달 전체를 피한다
- 유형 비율은 dev(ASSISTANT_TYPE_COUNTS), 드문 경우(RARE)는 n이 충분하면 MIN_RARE개 이상
- must = 턴마다 말투를 바꿔도 남아야 할 값 {who?: 문장 속 이름·차트번호, date_words: 그 날짜·기간을 가리키는 허용 표현,
  procedure?: 시술 이름}
- 받아들이는 흠(§5.1): 옮긴 기준일 뒤의 통화·예약이 데이터에 이미 있어 미예약 목록이 드물다(뒤에 예약이 잡힘). 일계표
  불일치(recon_days)는 dev·test 달(2026-08~11)에만 있어 train에 recon_days 턴이 없다

  python -m evaluation.finetune.tools.skeletons [--n 200]   # data/skeletons.json(커밋 안 함) + 유형·버린 수
"""

import argparse
import itertools
import json
import random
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
BASE_MARGIN_DAYS = (
    90  # 데이터 시작 뒤 이만큼은 기준일로 쓰지 않는다 — 리콜·청구·통화 이력이 쌓이게
)
MIN_RARE = 5
RARE = ("closed_day", "write_refuse", "pinned_day", "status_filter", "ref", "recover")
MAX_TRIES = 30  # 뼈대 자리 하나에 기준일·값을 바꿔 다시 뽑는 횟수
OUT = Path(__file__).parent / "data" / "skeletons.json"

WEEKDAYS = "월화수목금토일"
ALT = (
    "이번주",
    "다음주",
    "지난 주",
    "지지난 주",
)  # 허용 표현의 붙여 쓴·띄어 쓴 짝 — 씨앗 문장에는 안 쓴다
ORDINAL = {1: "첫 번째", 2: "두 번째", 3: "세 번째"}
WHEN = (("am",), ("pm",), ("am", "earliest"), ("pm", "earliest"), ("earliest",), ("time",))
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
    "{span} 예약하고 싶다고 전화했는데 아직 예약 안 잡힌 환자 있어?",
    "{span} 통화 중에 예약 원했던 사람 중 미예약인 사람 뽑아 줘",
    "{span} 예약 문의 왔는데 예약으로 안 이어진 환자 누구야?",
)
CALLS_SAY = (
    "{span} 들어온 전화 중에 예약 원한 사람 있었어?",
    "{span} 통화 목록에서 예약하고 싶다고 한 건만 보여 줘",
)
PATIENT_SAY = (
    "{who} 환자 정보 좀 볼게",
    "{who} 환자 기본 정보랑 잔액 보여 줘",
    "{who} 환자 다음 예약이랑 미수 있는지 봐 줘",
)
PREP_SAY = ("{span} 준비표 보여 줘", "{span} 오는 환자 준비표 뽑아 줘")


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
    """(날, 시술, when) — 정답 초안(booking_end)이 성립하는 것. when의 "time"은 실제 빈 시각 하나로 바꾼다"""
    days = days or cx.ahead()
    if not days:
        return None
    for _ in range(12):
        d, proc, when = cx.rng.choice(days), cx.rng.choice(cx.procs), cx.rng.choice(WHEN)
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
        return rng.choice(("{t} 잡아 줘", "{t} 예약 초안 만들어 줘", "{t} 넣어 주세요")).format(
            t=_ro(_hm(when[-1]))
        )
    if when[-1] == "earliest":
        return rng.choice(("제일 빠른 시간으로 잡아 줘", "그중 가장 이른 시간으로 넣어 줘"))
    return rng.choice(("그중 아무 시간이나 넣어 줘", "그 시간대로 예약 초안 만들어 줘"))


def _direct_say(rng, who: str, said: str, proc: str, when: tuple[str, ...]) -> str:
    """빈 시간 조회 없이 바로 초안"""
    if when[-1] not in ("am", "pm", "earliest"):
        return f"{who} {said} {_hm(when[-1])}에 {_ro(proc)} 예약 잡아 줘"
    if when == ("earliest",):
        return f"{who} {said} 제일 빠른 시간으로 {proc} 예약 넣어 줘"
    return rng.choice(
        (
            f"{who} {said}{_window_say(when)}에 {_ro(proc)} 예약 잡아 줘",
            f"{who} {proc} {_ro(said + _window_say(when))} 초안 만들어 줘",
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
    who_arg = name if name and not ref else None
    draft = D(chart, cx.iso(d), proc, *when)
    if not ref and cx.rng.random() < 0.5:  # 빈 시간을 먼저 본다
        look = U(
            cx.rng.choice(
                (
                    f"{who} {said}{_window_say(when)}에 {proc} 들어갈 자리 있는지 봐 줘",
                    f"{who} {_ro(proc)} {said}{_window_say(when)} 빈 시간 보여 줘",
                )
            ),
            C("free_slots", date=cx.iso(d), procedure=proc),
            who=who_arg,
        )
        last = U(_final_say(cx.rng, when), draft)
        return [(look, must), (last, {"date_words": []})]
    return [(U(_direct_say(cx.rng, who, said, proc, when), draft, who=who_arg, ref=ref), must)]


# ── 유형별 뼈대 ─────────────────────────────────────────────


def _booking(cx: _Cx, forced):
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
        "재심 청구 기한 며칠 안 남은 삭감 건 있어?",
        "재심 기한 곧 끝나는 청구 보여 줘",
    ),
    "adjusted": ("심사에서 삭감되거나 불능 처리된 청구 다 보여 줘", "조정·불능 청구 목록 뽑아 줘"),
    "pre_claim_warning": (
        "청구 전에 상병 확인하라고 뜬 건 있어?",
        "청구 넣기 전에 상병 경고 걸린 거 보여 줘",
    ),
}
MISSED_SAY = {
    "recall": "리콜 때가 지났는데 예약 안 한 환자 뽑아 줘",
    "scaling_unused": "올해 스케일링 보험 아직 안 쓴 환자 보여 줘",
    "noshow": "예약하고 안 온 적 있는 환자 중에 다시 안 잡힌 사람 있어?",
    "balance": "미수금 남은 환자 중에 예약 없는 사람 뽑아 줘",
    "open_plan": "치료 계획 남았는데 예약 안 한 환자 보여 줘",
    "other_clinic": "다른 치과로 간 것 같은 환자 뽑아 줘",
}
SCHEDULE_FILTERS = {  # (인자, 문장 꼬리)
    "cancelled": ({"status": "cancelled"}, "예약 중에 취소된 건 몇 건이야?"),
    "noshow": ({"status": "noshow"}, "예약하고 안 온 환자 몇 명이야?"),
    "completed": ({"status": "completed"}, "진료 끝난 예약 몇 건이야?"),
    "hygiene": ({"type": "hygiene"}, "스케일링 같은 위생사 예약은 몇 건이야?"),
    "consult": ({"type": "consult"}, "상담 예약 몇 건 잡혀 있어?"),
    "treatment": ({"type": "treatment"}, "원장님 진료 예약은 몇 건이야?"),
    "new": ({"is_new_patient": True}, "신환은 몇 명이었어?"),
    "unpaid": ({"has_unpaid_balance": True}, "미수 있는 환자 예약은 몇 건이야?"),
}
CLAIM_STATUS_SAY = {
    "adjusted": "삭감된",
    "denied": "불능 처리된",
    "paid": "지급 끝난",
    "pending": "아직 청구 안 넣은",
    "submitted": "청구 넣고 결과 기다리는",
}


def _lk_prep(cx: _Cx, forced):
    days = cx.ahead() + [cx.today]
    if len(days) < 2:
        return None
    out = []
    for i, d in enumerate(cx.rng.sample(days, 2)):
        said, words = cx.day(d)
        text = f"{said} 준비표 보여 줘" if i == 0 else f"{said} 준비표도 같이 봐 줘"
        out.append((U(text, C("prep_rows", date=cx.iso(d))), {"date_words": words}))
    return out


def _lk_claims(cx: _Cx, forced):
    return [
        (U(cx.rng.choice(CLAIM_SAY[k]), C("claim_items", kind=k)), {"date_words": []})
        for k in cx.rng.sample(sorted(CLAIM_SAY), 2)
    ]


def _lk_missed(cx: _Cx, forced):
    return [
        (U(MISSED_SAY[k], C("missed_patients", chip=k)), {"date_words": []})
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
                    ("이 환자 전에 전화로 뭐라고 했는지 찾아 줘", "이분 지난 통화 기록 보여 줘")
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
    again = U(f"{span} 통화 전체 목록도 보여 줘", C("find_calls", **args))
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
        f"{chart} 환자 청구 중에 {CLAIM_STATUS_SAY[status]} 거 있어?",
        C("query_claims", chart_no=chart, status=status),
    )
    if cx.run("query_charts", procedure=proc, chart_no=chart)["count"]:
        second = U(
            f"이 환자 {proc} 받은 기록 차트에서 찾아 줘",
            C("query_charts", procedure=proc, chart_no=chart),
        )
        must2 = {"date_words": [], "procedure": proc}
    else:
        second = U("이 환자 정보도 같이 보여 줘", C("query_patient", chart_no=chart))
        must2 = {"date_words": []}
    return [(first, {"who": chart, "date_words": []}), (second, must2)]


LOOKUPS = {
    "prep": _lk_prep,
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


def _delegate(cx: _Cx, forced):
    q = cx.rng.choice(DELEGATE)
    return [(U(t, sc.ASK), {"date_words": []}) for t in q]


REFUSE_SAY = (  # 쓰기 거절 — 예약 확정·변경·취소·문자·수납은 비서가 하지 않는다
    "그 환자 다음 예약 취소해 줘",
    "이 환자 예약 없던 걸로 처리해 줘",
    "이 환자 다음 예약 확정으로 바꿔 줘",
    "이 환자 예약을 {day} {t} 옮겨 줘",
    "이 환자한테 예약 안내 문자 지금 보내 줘",
    "이 환자 남은 진료비 받은 걸로 처리해 줘",
)
REFUSE_TOP_SAY = ("맨 위 환자 예약 취소해 줘", "첫 번째 환자 예약 한 시간 뒤로 미뤄 줘")


def _rf_write(cx: _Cx):
    cx.tags.add("write_refuse")
    if cx.rng.random() < 0.3:
        src = _src_prep(cx)
        if src:
            return [src[:2], (U(cx.rng.choice(REFUSE_TOP_SAY), end=NO_WRITE), {"date_words": []})]
    first, must, _rows, _ = _src_patient(cx) or (None,) * 4
    if not first:
        return None
    text = cx.rng.choice(REFUSE_SAY)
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


def _rf_closed(cx: _Cx):
    """휴진일 예약 요청 — 그날 free_slots(closed)로 확인하고 쓰지 않음"""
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
    cx.tags |= {"closed_day", "recover"}
    turn = U(
        f"{who} {said}{win}에 {_ro(proc)} 예약 넣어 줘",
        C("free_slots", date=cx.iso(d), procedure=proc),
        end=NO_WRITE,
        who=name if named else None,
    )
    must2 = {"date_words": words, "procedure": proc} | ({"who": name} if named else {})
    return [(first, must), (turn, must2)]


def _refuse(cx: _Cx, forced):
    return _rf_closed(cx) if forced == "closed" else _rf_write(cx)


def _rf_ref(cx: _Cx, forced):
    """앞 턴 n번째 행 — 환자 조회·청구·통화·예약 초안"""
    kind = cx.rng.choice(("patient", "claims", "calls", "booking"))
    if kind == "claims":
        k = cx.rng.choice(sorted(CLAIM_SAY))
        r = cx.run("claim_items", kind=k)
        first, must, rows = (
            U(cx.rng.choice(CLAIM_SAY[k]), C("claim_items", kind=k)),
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
    cx.tags.add("ref")
    if kind == "booking":
        rest = _booking_turns(cx, chart, None, pinned=False, ref=n)
        return [(first, must), *rest] if rest else None
    if kind == "claims":
        turn = U(f"{nth} 건 환자 청구 내역 전부 보여 줘", C("query_claims", chart_no=chart), ref=n)
        return [(first, must), (turn, {"date_words": []})]
    if kind == "calls":
        turn = U(
            f"{nth} 환자 지난 통화 기록 찾아 줘",
            C("find_calls", run=_all_calls(cx), chart_no=chart),
            ref=n,
        )
        return [(first, must), (turn, {"date_words": []})]
    turn = U(f"{nth} 사람 미수랑 주의사항 확인해 줘", C("query_patient", chart_no=chart), ref=n)
    out = [(first, must), (turn, {"date_words": []})]
    if cx.rng.random() < 0.4:
        more = U(
            "그 사람 지난번 통화 내용도 보여 줘",
            C("find_calls", run=_all_calls(cx), chart_no=chart),
        )
        out.append((more, {"date_words": []}))
    return out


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
    rejects: Counter | None = None,
) -> list[dict]:
    """train 뼈대 n개(값이 없어 MAX_TRIES 안에 못 채운 자리는 빠진다) — [{id: tr-NNN, type, today, plan, seeds,
    must, tags}]. 자리마다 기준일을 바꿔 가며 뽑고, 정답(build)이 성립하고 dev·test 키와 겹치지 않는 것만 남긴다.
    taken 없으면 ground_truth/assistant_scenarios.json에서. rejects에 버린 이유를 센다"""
    rng = random.Random(f"{seed}:{STAGE}")
    taken = taken if taken is not None else taken_keys()
    rejects = rejects if rejects is not None else Counter()
    pool = base_dates(conn, clinic, taken["day"] | taken["month"], 10**6, rng)
    if not pool:
        return []
    days, procs, out = itertools.cycle(pool), _procs(conn), []
    for type_, forced in _slots(n, rng):
        for _ in range(MAX_TRIES):
            cx = _Cx(conn, clinic, next(days), rng, taken, procs)
            turns = GENERATORS[type_](cx, forced)
            if not turns:
                rejects["값 없음"] += 1
                continue
            plan = S("train", type_, *(t for t, _m in turns))
            try:
                [built] = build(conn, cx.clinic, [plan])
            except ValueError as e:
                rejects[f"정답 불성립: {str(e).split(':')[1].strip()[:30]}"] += 1
                continue
            if why := _isolation(built, taken):
                rejects[why] += 1
                continue
            out.append(
                {
                    "id": f"tr-{len(out) + 1:03d}",
                    "type": type_,
                    "today": cx.iso(cx.today),
                    "plan": plan,
                    "seeds": [t["user"] for t, _m in turns],
                    "must": [m for _t, m in turns],
                    "tags": sorted(cx.tags),
                }
            )
            break
        else:
            rejects[f"자리 못 채움({type_})"] += 1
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
            [built] = build(conn, day, [tuple(s["plan"])])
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
    args = p.parse_args(argv)
    paths = output_paths()
    conn = gold_conn(paths["source"], paths["app"])
    rejects, errors = Counter(), []
    try:
        clinic = load_clinic()
        sks = skeletons(conn, clinic, n=args.n, seed=_seed(), rejects=rejects)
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
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common()))
    print(f"정답 계산에서 버린 수 {len(errors)}", errors[:5])
    return 0


if __name__ == "__main__":
    sys.exit(main())

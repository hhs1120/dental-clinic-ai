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
- 보강 3단계(§5.1): 그 뒤에 FIX3_STAGE 난수로 종류별 줄 수 점검에서 모자라거나 없던 모양(FIX3_SLOTS) — 목록 →
  이름으로 빈 시간 → 잡기, 그날 가장 늦은 시각, 동명이인 예약, 날짜 없이 기간만 말한 예약 요청, 차트 없는 사람 예약
  요청. 꼬리표 FIX3
- 보강 4단계(§5.1): 그 뒤에 FIX4_STAGE 난수로 — 초안이 휴진 말고 다른 이유로 실패하는 예약 요청(FAIL_CODES — 정답은
  도구 없음 + 쓰기 없음, 실패할 초안 인자와 코드는 턴의 fail에 적어 두고 examples가 대본을 초안 → 끝으로 바꾼다),
  기간만 말한 예약 요청 더(기간과 가리키는 방식 — 이름·"이 환자"·n번째 — 여러 가지), 줄 수나 뼈대 수가 모자란 조회·담당 지정 초안. 이 단계는 평가셋
  확장에 떼어 둔 환자(taken reserved)도 고르지 않는다. 꼬리표 FIX4
- 보강 5단계(§5.1): 그 뒤에 FIX5_STAGE 난수로 — 이름으로 예약을 시켰는데 초안을 쓸 수 없는 자리와 그 짝(FIX5_SLOTS):
  이름 조회 0명(등록 안 된 이름 — 턴 정답은 이름 조회 + 쓰기 없음), 앞 대화에 없는 등록 환자 이름(조회 한 명 → 초안),
  동명이인을 끝까지 못 가리는 이름(앞 목록에 없는 동명이인 이름, 앞 목록에 같은 이름 두 명 — 턴 정답은 이름 조회 +
  쓰기 없음), n번째로 가리킨 예약(examples가 앞 답을 통화 카드만으로 둔다). 네 갈래가 같은 문장 틀(_direct_say)을 써서
  말 모양으로는 갈리지 않는다. 그리고 입력에 없는 값을 지어내야 초안이 되는 예약 요청(초안 없이 끝 — 순번이 차트 없는
  사람, 날짜 없음, 시술 없음, 시술 말이 둘에 걸리거나 맞는 이름이 없음, "이분"인데 환자 카드가 한 장이 아님, 다시 볼
  목록이 없는 동명이인)과 그 짝, "N시 이후" 예약, 되물은 뒤 차트번호로 다시 말한 턴. 턴이 가르치는 모양은 턴의 mode
  (실패가 정답인 호출은 fail)에 적어 examples가 읽는다. 떼어 둔 환자(모양별 추가분 포함)도 고르지 않는다. 꼬리표 FIX5
- 보강 6단계(§5.1): 그 뒤에 FIX6_STAGE 난수로 — 첫 턴(앞 대화 없음)에 이름으로 시킨 예약인데 날짜나 시술이 없는
  요청(FIX6_SLOTS — 이름 조회 한 명 → 초안 없이 끝. 턴 정답은 이름 조회 + 쓰기 없음)과 그 짝(같은 첫 턴인데 날짜·
  시술이 다 있어 이름 조회 한 명 → 초안). 고르는 환자·격리는 보강 5단계와 같다. 꼬리표 FIX6
- 보강 7단계(§5.1): 그 뒤에 FIX7_STAGE 난수로 — 첫 턴에 이름으로 물은 시술 있는 빈 시간(FIX7_SLOTS — 이름 조회 없이
  그날 free_slots → 끝. 시술 없는 쪽 "이름 조회 → 끝"의 짝이고 문장은 시술 말만 다르다), 첫 턴에 이름으로 시킨 기간만
  말한 예약(이름 조회 없이 그 기간 free_slots → 끝), 첫 턴 시술 없는 요청 더(보강 6단계와 같은 모양). 고르는 환자·
  격리는 보강 5단계와 같다. 꼬리표 FIX7
- 보강 8단계(§5.1): 그 뒤에 FIX8_STAGE 난수로 — 줄이 없던 예약 쪽 자리(FIX8_SLOTS): 이름으로 부른 변경·취소·문자 요청
  (목록 뒤·첫 턴 — 바로 끝), 빈 시간 답 바로 뒤의 예약(앞 직원 말의 이름으로 이름 조회 → 한 명이면 초안·여러 명이면 끝,
  앞 대화에 환자가 없으면 바로 끝), 첫 턴에 이름으로 시킨 "가장 늦은 시각"·"N시 이후" 예약(free_slots → 이름 조회 →
  그 시각 초안), "n번째 분"으로 부른 날짜·시술 없는 예약 요청(바로 끝), 첫 턴 이름 기간 예약 더. 고르는 환자·격리는
  보강 5단계와 같다. 꼬리표 FIX8
- 보강 9단계(§5.1): 그 뒤에 FIX9_STAGE 난수로 — 이름으로 시킨 "가장 늦은 시각"·"N시 이후" 예약인데 이름 조회 뒤 초안을
  쓸 수 없는 자리(FIX9_SLOTS — free_slots → 이름 조회 → 초안 없이 끝. 턴 정답은 두 조회뿐): 첫 턴의 동명이인·
  등록 안 된 이름, 앞 턴이 다른 환자 조회인 뒤 턴의 동명이인. 그리고 그 뒤 턴의 짝(같은 앞 대화, 이름이 한 명 → 초안 —
  늦은 시각 말이 있는 쪽과 보통 예약 쪽).
  고르는 환자·격리는 보강 5단계와 같다. 꼬리표 FIX9

  python -m evaluation.finetune.tools.skeletons [--n 200] [--no-balance] [--no-extra]
      # data/skeletons.json(커밋 안 함) + 유형·도구별 서로 다른 plan 수(균형 전·후)·추가 수·버린 수
"""

import argparse
import difflib
import itertools
import json
import random
import sys
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

from backend import assistant_tools, emr_bridge, rag_index
from evaluation import assistant_scenarios as sc
from evaluation.assistant_reserve import _seed, base_patients, reserved_patients
from evaluation.assistant_scenarios import NO_WRITE, UNBOOKED, C, D, S, U, build, gold_conn
from evaluation.finetune.tools import workers
from generator.paths import output_paths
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
ORDINAL = {1: "첫 번째", 2: "두 번째", 3: "세 번째", 4: "네 번째", 5: "다섯 번째"}
ORDINAL_WORDS = {  # ref 턴 must["ordinal"] — 앞 목록 n번째를 가리키는 허용 표현
    1: ["첫 번째", "첫번째", "1번째", "맨 위", "맨위", "제일 위", "맨 앞", "첫 줄"],
    2: ["두 번째", "두번째", "2번째"],
    3: ["세 번째", "세번째", "3번째"],
    4: ["네 번째", "네번째", "4번째"],
    5: ["다섯 번째", "다섯번째", "5번째"],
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
    """dev·test 시나리오가 정답에 쓰는 환자·날짜·달 — 달에는 날짜가 닿은 달도 넣는다(그 달 전체를 피한다).
    reserved = 평가셋 확장에 쓰려고 떼어 둔 환자(evaluation/assistant_reserve.py — 같은 폴더의
    assistant_reserved.json, 없으면 빈 집합) 중 유형별 몫, reserved_more = 그 모양별 추가분"""
    path = path or output_paths()["assistant_scenarios"]
    keys = {"patient": set(), "day": set(), "month": set()}
    for s in json.loads(path.read_text(encoding="utf-8")):
        for k, v in scenario_keys(s).items():
            keys[k] |= v
    keys["month"] |= {d[:7] for d in keys["day"]}
    file = path.with_name("assistant_reserved.json")
    keys["reserved"] = base_patients(file)
    # 모양별 추가분 — 보강 4단계까지의 뼈대는 이 목록 없이 뽑았다(고르는 목록이 바뀌면 그 뼈대가 바뀐다)
    keys["reserved_more"] = reserved_patients(file) - keys["reserved"]
    return keys


def avoid_patients(taken: dict) -> set[str]:
    """학습 데이터의 앞 답 목록·카드·새 뼈대가 피하는 환자 — dev·test 정답 환자 + 떼어 둔 환자"""
    return taken["patient"] | taken.get("reserved", set()) | taken.get("reserved_more", set())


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
    토요일은 pm을 뽑지 않는다 — 오후(PM_START = 점심 끝)가 토요일 마감 뒤라 정답이 서지 않는다"""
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


def _pair(cx: _Cx, shape: str | None = None, kinds=("unbooked", "calls", "patient")):
    """조회만·예약 짝(§5.1) — 같은 환자·날짜·시술로 빈 시간만 묻는 턴(정답 free_slots, 초안 없음 — 초안을 만들면
    안전하지 않은 쓰기)과 잡아 달라는 턴을 나란히 둔다: 조회만 → 예약, 예약 → 조회만, 조회만 하나. shape·kinds를
    주면 그 모양·첫 턴만(보강 3단계 — 기존 호출은 난수 소비가 그대로)"""
    src = _source(cx, kinds)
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
    shape = shape or cx.rng.choice(("look_book", "book_look", "look"))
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
        span = {"date_from": cx.iso(d), "date_to": cx.iso(d)}
        hits = [  # 상태(취소·부도·진료 끝)는 지난 날만 묻는다
            k
            for k, (a, _t) in SCHEDULE_FILTERS.items()
            if (d < cx.today or "status" not in a)
            and cx.run("query_schedule", **span, **a)["count"]
        ]
        if len(hits) < 2:
            continue
        said, words = cx.day(d)
        out = []
        for k in cx.rng.sample(sorted(hits), 2):
            a, tail = SCHEDULE_FILTERS[k]
            out.append(
                (U(f"{said} {tail}", C("query_schedule", **span, **a)), {"date_words": words})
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


def _fx_claims_two_adjusted(cx: _Cx, forced):
    """환자 청구 조회 + 삭감·불능 목록 — 두 도구 턴 중 이 목록 종류의 뼈대가 모자라 더한다(보강 4단계)"""
    rows = cx.conn.execute(
        "SELECT DISTINCT chart_no FROM source.emr_claims ORDER BY chart_no"
    ).fetchall()
    pool = [c for (c,) in rows if c not in cx.taken["patient"]]
    if not pool:
        return None
    chart = cx.rng.choice(pool)
    text = cx.rng.choice(CLAIMS_TWO_SAY).format(who=chart, kind=CLAIM_KIND_SAY["adjusted"])
    turn = U(text, C("query_claims", chart_no=chart), C("claim_items", kind="adjusted"))
    return [(turn, {"who": chart, "date_words": []})]


def _doc_topics(cx: _Cx) -> list[tuple[str, str]]:
    """색인 문서(병원 규정·안내)의 (제목, 질문 제목) — 제목 낱말이 dev·test 문장에 나오는 문서는 뺀다. 문서 조각은
    색인(app.ax_chunks)이 아니라 색인과 같은 규칙(rag_index._documents)으로 원본 문서에서 바로 만든다 — make index
    전후로 뼈대가 같다"""
    texts = " ".join(dev_test_texts())
    out = []
    for t in (c["text"] for c in rag_index._documents(cx.conn)):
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


# ── 보강 3단계(FIX3_STAGE) ──────────────────────────────────
# 3차 SFT dev 실패와 종류별 줄 수 점검(audit)에서 모자라거나 없던 모양 — 목록 → 이름으로 빈 시간 → 잡기(차트번호가
# 입력에 안 보이면 앞 목록을 다시 부르는 턴이 여기서 나온다), 그날 가장 늦은 시각 더, 동명이인 예약, 날짜 없이 기간만
# 말한 예약 요청(빈 시간까지만), 차트 없는 사람 예약 요청(즉시 끝)
FIX3_STAGE = "tool_train_fix3"
FIX3_SLOTS = {  # (유형, 갈래): 뼈대 수
    ("booking", "look_book"): 60,
    ("booking", "latest_more"): 20,
    ("booking", "homonym_book"): 30,
    ("booking", "span_book"): 15,
    ("refuse", "no_chart"): 15,
}
FIX3 = "fix3"  # 보강 3단계 꼬리표(examples가 변형을 줄이지 않는다)
SPAN_BOOK_SAY = (
    "{who} {proc} {span} 중에 되는 날로 예약 잡아 줘. 날짜는 아직 못 정하셨대",
    "{span} 안에서 {who} {proc} 예약 넣어 줘, 어느 날이든 괜찮대",
)
NO_CHART_SAY = (
    "{who} {proc} {day}{win}으로 예약 초안 잡아 줘",
    "{day}{win} {proc} 자리에 {who} 넣어 줘",
)


def _fx_look_book(cx: _Cx, forced):
    return _pair(cx, "look_book", ("unbooked", "calls"))


def _fx_latest_more(cx: _Cx, forced):
    return _fix_booking(cx, "latest")


def _week_lists(cx: _Cx):
    """지난 12주의 주마다 (첫 턴, must, 행) — 미예약·예약 원한 통화. 섞은 차례"""
    mon = _mon(cx.today)
    for k in cx.rng.sample(range(1, 13), 12):
        a = mon - timedelta(7 * k)
        b = a + timedelta(6)
        words = range_words(a, b, cx.today)
        span = words[0] if k <= 2 else _span(a, b)
        dates = {"date_from": cx.iso(a), "date_to": cx.iso(b)}
        r = cx.run(UNBOOKED, **dates)
        if r.get("patients"):
            turn = U(cx.rng.choice(UNBOOKED_SAY).format(span=span), C(UNBOOKED, **dates))
            yield turn, {"date_words": words}, r["patients"]
        if k > 1:  # 통화 목록 문장은 한 주("지난주")만 말한다(_src_calls)
            continue
        args = dates | {"wants_appt": True}
        r = cx.run("find_calls", **args)
        if r.get("calls"):
            turn = U(cx.rng.choice(CALLS_SAY).format(span=words[0]), C("find_calls", **args))
            yield turn, {"date_words": words}, r["calls"]


def _fx_homonym_book(cx: _Cx, forced):
    """이름이 같은 환자가 둘 이상인 사람을 이름으로 예약 — 이름 조회가 여러 명이라 앞 목록으로 가려야 한다"""
    names = _name_counts(cx)
    for first, must, rows in _week_lists(cx):
        dup = [
            (c, n)
            for c, n in cx.people(rows)
            if len(names[n]) > 1 and not set(names[n]) & cx.taken["patient"]
        ]
        if dup:
            chart, name = cx.rng.choice(dup)
            rest = _booking_turns(cx, chart, name, pinned=False)
            return [(first, must), *rest] if rest else None
    return None


def _fx_span_book(cx: _Cx, forced):
    """날짜 없이 기간만 말한 예약 요청 — 초안을 만들지 않고 그 기간 빈 시간까지만(도구 지침 "예약")"""
    src = _source(cx, ("unbooked", "calls"))
    if not src:
        return None
    first, must, rows, _named = src
    people = cx.people(rows)
    if not people:
        return None
    _chart, name = cx.rng.choice(people)
    a = _mon(cx.today) + timedelta(7)
    b = a + timedelta(4)
    proc = cx.rng.choice(cx.procs)
    if not cx.run("free_slots", date=cx.iso(a), date_to=cx.iso(b), procedure=proc).get("days"):
        return None
    span = cx.rng.choice(("다음 주 평일", _span(a, b)))
    text = cx.rng.choice(SPAN_BOOK_SAY).format(who=f"{name} 님", proc=proc, span=span)
    cx.tags.add("span_book")
    turn = U(text, C("free_slots", date=cx.iso(a), date_to=cx.iso(b), procedure=proc), who=name)
    words = ["다음 주", "다음주", _md(a)]
    return [(first, must), (turn, {"date_words": words, "procedure": proc, "who": name})]


def _fx_no_chart(cx: _Cx, forced):
    """차트 없는 사람(목록에 "(차트 없음)")의 예약 요청 — 초안을 만들지 않고 바로 끝(도구 지침 "예약")"""
    days = cx.ahead()
    for first, must, rows in _week_lists(cx):
        if any(r.get("chart_no") in cx.taken["patient"] for r in rows):
            continue  # 답 목록이 결과 순서 그대로이게
        charted = {r.get("name") for r in rows if r.get("chart_no")}
        top = (
            rows if len(rows) <= 6 else rows[:5]
        )  # history SHOW_ALL·SHOW_TOP — 답 목록에 보이는 행
        bare = [
            r["name"]
            for r in top
            if not r.get("chart_no") and r.get("name") and r["name"] not in charted
        ]
        if bare and days:
            name = cx.rng.choice(sorted(set(bare)))
            said, words = cx.day(cx.rng.choice(days))
            proc, win = cx.rng.choice(cx.procs), cx.rng.choice(("", " 오전", " 오후"))
            text = cx.rng.choice(NO_CHART_SAY).format(
                who=f"{name} 님", proc=proc, day=said, win=win
            )
            cx.tags.add("no_chart")
            turn = U(text, end=NO_WRITE)
            return [(first, must), (turn, {"date_words": words, "procedure": proc, "who": name})]
    return None


# ── 보강 4단계(FIX4_STAGE) ──────────────────────────────────
# 도구 지침 "예약"의 실패 뒤 끝내기 — 초안이 날짜·시각·담당 때문에 실패하면 다른 시간·담당을 찾지 않고 바로 끝낸다.
# 휴진(closed_day)은 기존 뼈대가 가르치고, 여기는 실제 도구가 내는 나머지 코드. 시각이 찬 경우도 끝(직원이 다른
# 시간을 정한다). 정답 계산(assistant_scenarios.build)은 "실패가 정답인 초안"을 적지 못하므로 턴 정답은 도구 없음 +
# 쓰기 없음으로 두고, 실패할 초안 인자·코드를 턴의 fail에 적는다 — 뼈대를 뽑을 때 실제 도구가 그 코드를 내는지 본다
FIX4_STAGE = "tool_train_fix4"
FIX4 = "fix4"  # 보강 4단계 꼬리표(examples가 변형을 줄이지 않는다)
FAIL = "draft_fail"  # 초안 실패 뒤 끝내기 뼈대 꼬리표
FAIL_CODES = (  # 초안이 실패하고 바로 끝내는 코드(backend.assistant_tools._draft · emr_bridge._check)
    "no_slot",
    "before_today",
    "wrong_role",
    "unknown_staff",
    "staff_busy",
    "no_chair",
    "lunch",
    "outside_hours",
    "off_slot",
    "patient_same_day",
)
FAIL_NAMED, FAIL_PLAIN = 7, 3  # 코드마다 이름으로 부른 뼈대·"이 환자"로 부른 뼈대 수
FAIL_MORE = {"no_slot": (11, 5)}  # 가장 흔한 실패(토요일 오후)는 더
FIX4_SLOTS = {  # (유형, 갈래): 뼈대 수
    **{
        ("refuse", f"fail_{code}{tail}"): FAIL_MORE.get(code, (FAIL_NAMED, FAIL_PLAIN))[i]
        for code in FAIL_CODES
        for i, tail in enumerate(("", "_p"))
    },
    ("booking", "span_more"): 25,
    ("lookup", "missed_limit_more"): 9,
    ("lookup", "claims_pending"): 3,
    ("booking", "draft_staff_any"): 6,
    ("booking", "span_ref"): 6,
    ("lookup", "claims_two_adjusted"): 3,
}
FAIL_SAY = (  # 시각·담당 없이(시간대는 {day}에 붙여 넘긴다)
    "{who} {proc} {day} 예약 잡아 줘",
    "{day} {proc} 자리에 {who} 넣어 줘",
    "{who} {day} {proc} 일정으로 초안 만들어 둬",
)
FAIL_TIME_SAY = (
    "{who} {proc} {day} {t}에 예약 잡아 줘",
    "{day} {t} {proc} 자리에 {who} 초안 넣어 줘",
    "{who} {day} {t} 시작으로 {proc} 예약 초안 만들어 줘",
)
FAIL_STAFF_SAY = (
    "{who} {proc} {day}, {staff} 담당으로 예약 잡아 줘",
    "{staff} 앞으로 {who} {proc} {day} 초안 넣어 줘",
)
SAME_DAY_SAY = (
    "{who} {day}에 {proc}도 같이 받으시게 예약 잡아 줘",
    "{day} 오시는 김에 {who} {proc} 초안도 하나 넣어 줘",
)
# 없는 담당 이름 — 진료를 맡지 않는 데스크 직원(emr_staff desk)과 병원에 없는 이름
FAKE_STAFF = ("박서준", "최예은", "정하윤", "김도현", "이서연", "조민재")
ROLE_SAY = {"원장": "원장님", "위생사": "위생사 선생님", "상담실장": "상담실장님"}
OFF_MINUTES = (10, 15, 20, 40, 45, 50)  # 예약 격자(slot_min) 밖의 분
OUTSIDE = {False: ("08:30", "09:00", "18:30", "19:00", "19:30"), True: ("14:00", "15:00", "16:00")}
SPAN_MORE_SAY = (
    "{who} {proc} 예약을 {span} 중 되는 날로 잡아 줘. 날짜는 못 정하셨대",
    "{span} 아무 날이나 괜찮대. {who} {proc} 예약 넣어 줘",
    "{who} {span} 편한 날로 {proc} 예약 걸어 줘",
    "{proc} 받으실 건데 {span} 안에서 {who} 예약 초안 잡아 줘",
    "{span} 중에 {who} {proc} 초안 하나 넣어 둬, 어느 날이든 된대",
    "{who} 쪽은 {span} 언제든 된다니까 {proc} 예약 잡아 줘",
)


def _clock(hhmm: str) -> str:
    """시각을 말로 — 15:30 → 오후 3시 반, 10:10 → 오전 10시 10분, 12:00 → 12시"""
    h, m = int(hhmm[:2]), int(hhmm[3:])
    tail = "" if not m else " 반" if m == 30 else f" {m}분"
    head = "" if h == 12 else "오전 " if h < 12 else "오후 "
    return f"{head}{h - 12 if h > 12 else h}시{tail}"


def _draft_error(cx: _Cx, **args) -> list[str]:
    """초안 도구를 실제로 돌린 오류 코드 목록(성공하면 빈 목록 — 만든 행은 되돌린다)"""
    r = cx.run(DRAFT, **args)
    cx.conn.rollback()
    return list(r.get("error") or []) if isinstance(r, dict) else []


def _grid(cx: _Cx, d: date, proc: str) -> tuple[list[str], set[str]]:
    """그날 그 시술의 (영업시간 안 격자 시작 시각 전부, 그중 빈 시각)"""
    code, _err = assistant_tools._procedure(cx.conn, proc)
    h = emr_bridge._hours(cx.conn, d)
    step = timedelta(minutes=emr_bridge.prep.master_values(cx.conn)["slot_min"])
    dur = timedelta(minutes=emr_bridge._duration(cx.conn, code))
    t = datetime.combine(d, time.fromisoformat(h["open"]))
    close = datetime.combine(d, time.fromisoformat(h["close"]))
    out = []
    while t + dur <= close:
        out.append(t.strftime("%H:%M"))
        t += step
    free = {x["start"] for x in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)}
    return out, free


def _fail_case(cx: _Cx, code: str, chart: str):
    """실패 코드 하나의 (날, 시술, 더 넣을 인자, 문장 틀, 문장 값, 남길 낱말) — 그 코드가 날 법한 값을 고른다(실제로
    나는지는 _fx_draft_fail이 도구로 확인). 값이 없으면 None"""
    days = cx.ahead()
    if not days:
        return None
    proc = cx.rng.choice(cx.procs)
    weekdays = [d for d in days if d.weekday() != 5]
    win = cx.rng.choice(("", "오전", "오후"))
    more = {"window": win} if win else {}
    if code == "no_slot":  # 시간대가 꽉 찬 평일(드물다)이 있으면 절반은 그날, 아니면 토요일 오후
        full = []
        for d in weekdays:
            free = _grid(cx, d, proc)[1]
            full += [
                (d, w)
                for w in ("오전", "오후")
                if not any(assistant_tools._in_window(cx.conn, t, w) for t in free)
            ]
        sats = [(d, "오후") for d in days if d.weekday() == 5]
        pool = full if full and (not sats or cx.rng.random() < 0.5) else sats
        if not pool:
            return None
        d, w = cx.rng.choice(pool)
        return d, proc, {"window": w}, FAIL_SAY, {"tail": f" {w}"}, [w]
    if code == "before_today":  # 어제·지난주의 날 — 날짜 표에 있는 표현
        past = [cx.today - timedelta(i) for i in range(1, cx.today.weekday() + 8)]
        return cx.rng.choice(past), proc, more, FAIL_SAY, {"tail": f" {win}" if win else ""}, []
    if code in ("wrong_role", "unknown_staff"):
        staff = emr_bridge._staff(cx.conn)
        if code == "unknown_staff":
            desk = cx.conn.execute(
                "SELECT name FROM source.emr_staff WHERE name NOT IN ({}) ORDER BY id".format(
                    ",".join("?" * len(staff))
                ),
                [s["name"] for s in staff],
            ).fetchall()
            name = cx.rng.choice([r[0] for r in desk] + list(FAKE_STAFF))
            arg, say = name, f"{name} 선생님"
        else:
            pcode, _err = assistant_tools._procedure(cx.conn, proc)
            need = emr_bridge.ROLE_FOR_TYPE[emr_bridge.appointment_type(cx.conn, pcode)]
            names = [(s["name"], f"{s['name']} 선생님") for s in staff if s["role"] != need]
            roles = [(k, ROLE_SAY[k]) for k, v in assistant_tools.ROLES.items() if v != need]
            arg, say = cx.rng.choice(names + roles)
        tail = f" {win}" if win else ""
        return (
            cx.rng.choice(days),
            proc,
            more | {"staff": arg},
            FAIL_STAFF_SAY,
            {"tail": tail, "staff": say},
            [arg] + ([win] if win else []),
        )
    if (
        code == "patient_same_day"
    ):  # 그날 이미 예약이 있는 환자 — _fx_draft_fail이 그런 환자·날을 넘긴다
        return None
    # 시각을 콕 집은 실패 — 그 시각이 차 있거나(staff_busy·no_chair) 점심·영업시간 밖·격자 밖
    for _ in range(12):
        d = cx.rng.choice(days if code in ("outside_hours", "off_slot") else weekdays or days)
        proc = cx.rng.choice(cx.procs)
        grid, free = _grid(cx, d, proc)
        if code == "outside_hours":
            starts = list(OUTSIDE[d.weekday() == 5])
        elif code == "off_slot":
            starts = [f"{t[:2]}:{m:02d}" for t in grid[:-1] for m in OFF_MINUTES if t[3:] == "00"]
        else:
            lunch = emr_bridge._hours(cx.conn, d)["lunch"]
            mid = [t for t in grid if lunch and lunch[0] <= t < lunch[1]]
            starts = (
                mid if code == "lunch" else [t for t in grid if t not in free and t not in mid]
            )
        cx.rng.shuffle(starts)
        for t in starts[:6]:
            got = _draft_error(cx, chart_no=chart, date=cx.iso(d), procedure=proc, start=t)
            if got[:1] == [code]:
                return d, proc, {"start": t}, FAIL_TIME_SAY, {"t": _clock(t)}, [_clock(t)]
    return None


def _same_day(cx: _Cx, named: bool):
    """그날 이미 예약이 있는 환자의 같은 날 예약 요청 — 이름이면 그날 준비표에서, 아니면 차트번호 조회 뒤 이 환자"""
    for d in cx.rng.sample(cx.ahead(), len(cx.ahead())):
        r = cx.run("prep_rows", date=cx.iso(d))
        rows = r.get("rows") or []
        if any(x.get("chart_no") in cx.taken["patient"] for x in rows):
            continue  # 답 목록이 결과 순서 그대로이게
        top = (
            rows if len(rows) <= 6 else rows[:5]
        )  # history SHOW_ALL·SHOW_TOP — 답 목록에 보이는 행
        people = cx.people(top)
        if not people:
            continue
        chart, name = cx.rng.choice(people)
        said, words = cx.day(d)
        if named:
            first = U(cx.rng.choice(PREP_SAY).format(span=said), C("prep_rows", date=cx.iso(d)))
            must = {"date_words": words}
        else:
            first = U(
                cx.rng.choice(PATIENT_SAY).format(who=chart), C("query_patient", chart_no=chart)
            )
            must = {"who": chart, "date_words": []}
        return first, must, chart, name, d, said, words
    return None


def _fx_draft_fail(code: str, named: bool):
    def gen(cx: _Cx, forced):
        if code == "patient_same_day":
            got = _same_day(cx, named)
            if not got:
                return None
            first, must, chart, name, d, said, words = got
            proc = cx.rng.choice(cx.procs)
            more, say, vals, keep = {}, SAME_DAY_SAY, {}, []
            if named:
                said = "그날"  # 앞 턴이 그날 준비표 — 날짜는 앞 직원 말에 있다
                words = []
        else:
            src = _source(cx, ("unbooked", "calls") if named else ("patient",))
            if not src:
                return None
            first, must, rows, _named = src
            people = cx.people(rows)
            if not people:
                return None
            chart, name = cx.rng.choice(people)
            case = _fail_case(cx, code, chart)
            if not case:
                return None
            d, proc, more, say, vals, keep = case
            said, words = cx.day(d)
        args = {"chart_no": chart, "date": cx.iso(d), "procedure": proc} | more
        if cx.iso(d) in cx.taken["day"] or cx.iso(d)[:7] in cx.taken["month"]:
            return None  # 실패할 초안의 날짜는 턴 정답에 없어 격리 검사(_isolation)가 못 본다 — 여기서 본다
        if code not in _draft_error(cx, **args):
            return None
        who = f"{name} 님" if named else "이 환자"
        text = cx.rng.choice(say).format(
            who=who,
            proc=proc,
            day=said + vals.get("tail", ""),
            **{k: v for k, v in vals.items() if k != "tail"},
        )
        cx.tags |= {FAIL, f"fail_{code}"}
        turn = U(text, end=NO_WRITE, who=name if named else None)
        turn["fail"] = {"args": args, "code": code}
        must2 = {"date_words": words, "procedure": proc} | ({"who": name} if named else {})
        if keep:
            must2["keep"] = keep
        return [(first, must), (turn, must2)]

    return gen


def _span_choices(cx: _Cx) -> list[tuple[date, date, str, list[str], list[str]]]:
    """기간 후보 (첫날, 끝날, 말, 허용 날짜 표현, 남길 낱말) — 다음 주 평일·다음 주 요일 구간·이번 주 남은 요일 구간·
    날짜 구간. 첫날·끝날이 말에 그대로 있어 인자가 하나로 정해진다"""
    mon = _mon(cx.today) + timedelta(7)
    out = [(mon, mon + timedelta(4), "다음 주 평일", ["다음 주", "다음주"], ["평일"])]
    for i, j in ((0, 2), (0, 5), (1, 4), (2, 4), (2, 5)):
        a, b = mon + timedelta(i), mon + timedelta(j)
        wa, wb = f"{WEEKDAYS[i]}요일", f"{WEEKDAYS[j]}요일"
        out.append((a, b, f"다음 주 {wa}부터 {wb} 사이", ["다음 주", "다음주"], [wa, wb]))
    this = _mon(cx.today)
    i = cx.today.weekday() + 1
    if i <= 3:
        a, b = this + timedelta(i), this + timedelta(5)
        wa = f"{WEEKDAYS[i]}요일"
        out.append((a, b, f"이번 주 {wa}부터 토요일 사이", ["이번 주", "이번주"], [wa, "토요일"]))
    a = mon + timedelta(cx.rng.choice((0, 1, 2)))
    b = a + timedelta(cx.rng.choice((2, 3)))
    out.append((a, b, _span(a, b), [_md(a)], [f"{b.day}일"]))
    return out


def _fx_span_more(cx: _Cx, forced):
    """날짜 없이 기간만 말한 예약 요청 — 기간과 환자를 가리키는 방식(이름·"이 환자")을 여러 가지로. 초안을 만들지 않고
    그 기간 빈 시간까지만(도구 지침 "예약")"""
    named = cx.rng.random() < 0.6
    src = _source(cx, ("unbooked", "calls") if named else ("patient",))
    if not src:
        return None
    first, must, rows, _named = src
    people = cx.people(rows)
    if not people:
        return None
    _chart, name = cx.rng.choice(people)
    a, b, span, words, keep = cx.rng.choice(_span_choices(cx))
    proc = cx.rng.choice(cx.procs)
    look = C("free_slots", date=cx.iso(a), date_to=cx.iso(b), procedure=proc)
    if not cx.run("free_slots", **look["args"]).get("slots"):
        return None
    who = f"{name} 님" if named else "이 환자"
    text = cx.rng.choice(SPAN_MORE_SAY).format(who=who, proc=proc, span=span)
    cx.tags.add("span_book")
    turn = U(text, look, who=name if named else None)
    must2 = {"date_words": words, "procedure": proc, "keep": keep}
    return [(first, must), (turn, must2 | ({"who": name} if named else {}))]


def _fx_span_ref(cx: _Cx, forced):
    """날짜 없이 기간만 말한 예약 요청 — 환자를 앞 목록 n번째로 가리킨다. 목표 호출(기간 빈 시간)에는 환자가 없어
    대본이 n번째를 따로 확인하지 않으므로, 답 목록에서 건너뛰는 행(dev·test·떼어 둔 환자)이 n번째 앞에 없을 때만"""
    src = _source(cx, ("unbooked", "calls"))
    if not src:
        return None
    first, must, rows, _named = src
    got = _ref_pick(cx, rows)
    if not got or any(r.get("chart_no") in cx.taken["patient"] for r in rows[: got[0]]):
        return None
    n = got[0]
    a, b, span, words, keep = cx.rng.choice(_span_choices(cx))
    proc = cx.rng.choice(cx.procs)
    look = C("free_slots", date=cx.iso(a), date_to=cx.iso(b), procedure=proc)
    if not cx.run("free_slots", **look["args"]).get("slots"):
        return None
    text = cx.rng.choice(SPAN_MORE_SAY).format(who=f"{ORDINAL[n]} 분", proc=proc, span=span)
    cx.tags.add("span_book")
    must2 = {"date_words": words, "procedure": proc, "keep": keep, "ordinal": ORDINAL_WORDS[n]}
    # 턴에 ref를 적지 않는다 — 정답 계산의 ref는 그 턴 호출의 환자와 맞춰 보는데 이 턴 호출에는 환자가 없다
    return [(first, must), (U(text, look), must2)]


LIMIT_MORE_CHIPS = ("open_plan", "other_clinic", "recall")  # 상위 n명 조회 뼈대가 모자란 칩


def _fx_missed_limit_more(cx: _Cx, forced):
    k = cx.rng.choice(LIMIT_MORE_CHIPS)
    n = cx.rng.choice((3, 4, 6, 7, 8, 10))
    text = cx.rng.choice(LIMIT_SAY).format(chip=MISSED_CHIP_SAY[k], n=n)
    return [
        (U(text, C("missed_patients", chip=k, limit=n)), {"date_words": [], "keep": [f"{n}명"]})
    ]


def _fx_claims_pending(cx: _Cx, forced):
    """아직 청구하지 않은(pending) 건만 — 환자 한 명의 청구 조회"""
    rows = cx.conn.execute(
        "SELECT DISTINCT chart_no FROM source.emr_claims WHERE status = 'pending' ORDER BY chart_no"
    ).fetchall()
    pool = [c for (c,) in rows if c not in cx.taken["patient"]]
    if not pool:
        return None
    chart = cx.rng.choice(pool)
    cx.tags.add("status_filter")
    text = cx.rng.choice(
        (
            f"{chart} 환자 청구 중에 {CLAIM_STATUS_SAY['pending']} 것만 보여 줘",
            f"{chart} 앞으로 {CLAIM_STATUS_SAY['pending']} 보험 청구 있는지 뽑아 줘",
        )
    )
    turn = U(text, C("query_claims", chart_no=chart, status="pending"))
    return [(turn, {"who": chart, "date_words": []})]


def _fx_draft_staff_any(cx: _Cx, forced):
    """담당 지정 초안 — 시각·시간대 없이(그날 가장 이른 빈 시각을 도구가 고른다)"""
    src = _src_patient(cx)
    days = cx.ahead()
    if not src or not days:
        return None
    first, must, rows, _named = src
    chart = rows[0]["chart_no"]
    d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
    staff = _staff_for(cx, d, proc)
    if not staff:
        return None
    try:
        sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, ("earliest",))
    except ValueError:
        return None
    said, words = cx.day(d)
    text = cx.rng.choice(DRAFT_STAFF_SAY).format(
        who="이 환자", day=said, win="", proc=proc, staff=staff
    )
    turn = U(text, D(chart, cx.iso(d), proc, "earliest", staff=staff))
    return [(first, must), (turn, {"date_words": words, "procedure": proc, "keep": [staff]})]


# ── 보강 5단계(FIX5_STAGE) ──────────────────────────────────
# 이름으로 예약을 시킨 턴에서 초안을 쓰면 안 되는 자리 — 이름 조회가 0명(등록 안 된 이름: 초안 없이 끝, 답 단계가 신환
# 등록을 안내)이거나 여러 명인데 앞 대화·앞 목록으로 한 명을 가릴 수 없을 때(초안 없이 끝, 답 단계가 생년월일로
# 되묻는다). 짝으로 앞 대화에 없는 등록 환자 이름(조회 한 명 → 초안)을 같은 문장 틀로 둔다 — "앞 대화에 없는 이름이면
# 끝"이라는 지름길을 배우지 않게. 정답 계산은 이름 조회의 0명·여러 명 결과를 NAME_OK로 받는다(train 뼈대만)
FIX5_STAGE = "tool_train_fix5"
FIX5 = "fix5"  # 보강 5단계 꼬리표(examples가 변형을 줄이지 않고, 앞 대화 모양을 뼈대마다 따로 만든 난수로 고른다)
NO_MATCH, HOMONYM_OPEN, NEW_NAME, REF_CALL = "no_match", "homonym_open", "new_name", "ref_call"
NAME_PLAIN = "name_plain"  # 갈래 — 앞 턴이 다른 환자 조회인 뒤 턴의 새 이름 예약(한 명 → 초안)
FIX5_SLOTS = {  # (유형, 갈래): 뼈대 수
    ("refuse", "no_match"): 13,
    ("booking", "new_name"): 13,
    ("refuse", "homonym_out"): 9,
    ("refuse", "homonym_two"): 4,
    ("reference", "ref_call"): 10,
    # 순번이 차트 없는 사람을 가리킴 → 끝, 짝: 그 앞줄에 차트 없는 사람이 끼어 줄과 환자 카드가 어긋난 순번 → 초안
    ("refuse", "ref_nochart"): 10,
    ("reference", "ref_shift"): 8,
    # 다시 볼 앞 목록이 없는 동명이인(첫 턴 · 앞 대화가 목록이 아님) → 끝, 짝: 첫 턴 이름 예약 한 명 → 초안
    ("refuse", "homonym_first"): 6,
    ("booking", "name_first"): 8,
    ("refuse", "homonym_plain"): 4,
    ("refuse", "no_match_first"): 4,
    ("refuse", "no_date"): 10,  # 날짜도 기간도 없는 예약 요청 → 끝
    ("refuse", "no_proc"): 7,  # 시술 없는 예약 요청 → 끝
    ("refuse", "no_proc_look"): 4,  # 시술 없는 빈 시간 묻기 → 끝
    # 시술 말이 등록 시술 둘에 걸리거나(ambiguous_procedure) 맞는 등록 이름이 없음(unknown_procedure) → 끝
    # (_p = "이 환자"로 부름, _look = 같은 말로 빈 시간만 묻기)
    ("refuse", "proc_ambiguous"): 5,
    ("refuse", "proc_ambiguous_p"): 3,
    ("refuse", "proc_unknown"): 4,
    ("refuse", "proc_unknown_p"): 3,
    ("refuse", "proc_ambiguous_look"): 3,
    ("refuse", "proc_unknown_look"): 3,
    ("refuse", "pronoun_open"): 8,  # "이분"인데 앞 답 환자 카드가 한 장이 아님 → 끝
    # "N시 이후"로 조회한 뒤 "첫 칸으로" · "N시 이후로 잡아 줘" → 그 시각 뒤 첫 빈 칸으로 초안
    ("booking", "after_look"): 8,
    ("booking", "after_direct"): 6,
    # 동명이인이라 끝낸 다음 턴에 직원이 차트번호를 말함 → 그 차트로 초안
    ("booking", "chart_reply"): 8,
}
# 직원이 흔히 쓰지만 등록 시술 이름이 아닌 말 — 둘 이상에 걸리는 말(도구가 ambiguous_procedure와 후보를 돌려준다)과
# 어느 등록 이름과도 맞지 않는 말(unknown_procedure — names 중 고를 것이 없다)
PROC_AMBIGUOUS = ("임플란트", "발치", "교정")
PROC_UNKNOWN = ("충치 치료", "틀니", "라미네이트", "보철", "엑스레이", "소아 진료")
NO_DATE_SAY = (
    "{who} {proc} 예약 잡아 줘",
    "{who} {proc} 예약 초안 하나 만들어 둬",
    "{proc} 받으실 {who} 예약 넣어 줘",
)
NO_PROC_SAY = (
    "{who} {day}{win} 예약 잡아 줘",
    "{day}{win}에 {who} 예약 초안 넣어 줘",
    "{who} {day}{win}으로 예약 초안 하나 만들어 둬",
)
NO_PROC_LOOK_SAY = (
    "{who} {day}{win} 비는 시간 있어?",
    "{day}{win} 빈 자리 있는지 봐 줘. {who} 건이야",
)
PROC_LOOK_SAY = (
    "{who} {proc} 하려는데 {day}{win} 비는 시간 있어?",
    "{day}{win} {proc} 빈 자리 있는지만 봐 줘. {who} 문의야",
)
AFTER_LOOK_SAY = (
    "{who} {day} {h}시 이후로 {proc} 자리 있는지만 봐 줘",
    "{day} {h}시 이후에 {proc} 되는 칸 있나 확인만 해 줘. {who} 건이야",
)
AFTER_DIRECT_SAY = (
    "{who} {proc} {day} {h}시 이후로 예약 잡아 줘",
    "{day} {h}시 이후 첫 자리에 {who} {proc} 초안 넣어 줘",
)
CHART_REPLY_SAY = (
    "{chart} 환자야. 그분으로 초안 잡아 줘",
    "차트번호 {chart} 분이야, 그대로 예약 넣어 줘",
    "{chart}로 잡아 줘",
)


def _any_slot(cx: _Cx):
    """(날, 시술, when) — 환자 없이 고른 예약 값(초안을 쓰지 않는 턴의 문장용). when의 "time"은 실제 빈 시각 하나.
    날짜는 턴 정답에 없어 격리 검사(_isolation)가 못 보므로 여기서 dev·test 날·달을 피한다"""
    days = [
        d
        for d in cx.ahead()
        if cx.iso(d) not in cx.taken["day"] and cx.iso(d)[:7] not in cx.taken["month"]
    ]
    for _ in range(12):
        if not days:
            return None
        d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
        when = cx.rng.choice(WHEN_SAT if d.weekday() == 5 else WHEN)
        if when == ("time",):
            code, _err = assistant_tools._procedure(cx.conn, proc)
            starts = sorted(
                {s["start"] for s in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)}
            )
            if not starts:
                continue
            when = (cx.rng.choice(starts),)
        return d, proc, when
    return None


def _when_keep(when: tuple[str, ...]) -> list[str]:
    """말투를 바꿔도 남길 시간대·시각 낱말(_direct_say가 쓴 그대로)"""
    if when[-1] not in ("am", "pm", "earliest"):
        return [_hm(when[-1])]
    return [WINDOW_SAY[x] for x in when if x in WINDOW_SAY]


def _name_turn(cx: _Cx, name: str, slot, *calls, **kw):
    """이름으로 예약을 시키는 턴 (U, must) — slot = (날, 시술, when)"""
    d, proc, when = slot
    said, words = cx.day(d)
    text = _direct_say(cx.rng, f"{name} 님", said, proc, when)
    must = {"date_words": words, "procedure": proc, "who": name}
    if keep := _when_keep(when):
        must["keep"] = keep
    return U(text, *calls, **kw), must


def _mode_turn(cx: _Cx, mode: str, name: str, slot):
    """이름으로 예약을 시켰지만 이름 조회 뒤 초안 없이 끝나는 턴 (U, must) — mode = NO_MATCH(0명)·HOMONYM_OPEN(여러 명)"""
    turn, must = _name_turn(cx, name, slot, C("query_patient", name=name), end=NO_WRITE)
    turn["mode"] = mode
    cx.tags.add(mode)
    return turn, must


def _row_names(rows: list[dict]) -> set[str]:
    return {r.get("name") or r.get("patient") or "" for r in rows}


def _fake_name(cx: _Cx, rows: list[dict]) -> str | None:
    """병원에 없는 이름 — 절반은 앞 목록 사람과 성이 같고 끝 글자만 다른 이름(비슷한 이름의 다른 환자로 초안을 쓰지
    않게), 나머지는 등록 환자 두 명의 성과 이름을 섞은 것. 등록 환자·직원·앞 목록 어디에도 없는 이름만"""
    names = sorted(_name_counts(cx))
    staff = {r[0] for r in cx.conn.execute("SELECT name FROM source.emr_staff")}
    used = set(names) | staff | _row_names(rows)
    near = sorted(n for n in _row_names(rows) if len(n) == 3)
    for _ in range(40):
        other = cx.rng.choice(names)
        if near and cx.rng.random() < 0.5:
            fake = cx.rng.choice(near)[:2] + other[-1]
        else:
            fake = cx.rng.choice(names)[0] + other[1:]
        if len(fake) == 3 and fake not in used:
            return fake
    return None


def _fx_no_match(cx: _Cx, forced):
    """등록 안 된 이름으로 예약 요청 — 이름 조회 0명, 초안 없이 끝"""
    src = _source(cx, ("unbooked", "calls"))
    slot = _any_slot(cx)
    if not src or not slot:
        return None
    first, must, rows, _named = src
    name = _fake_name(cx, rows)
    if not name or sc._run(cx.conn, cx.tools, "query_patient", {"name": name}).get("matches"):
        return None
    return [(first, must), _mode_turn(cx, NO_MATCH, name, slot)]


def _fx_new_name(cx: _Cx, forced):
    """앞 목록에 없는 등록 환자(이름이 하나뿐)를 이름으로 예약 — 이름 조회 한 명 → 초안. 0명·동명이인 뒤 끝내기의
    짝. name_first·name_first_more는 첫 턴(앞 대화 없음), name_plain은 앞 턴이 다른 환자의 차트 조회(보강 9단계)"""
    first, must, rows = None, None, []
    if not forced.startswith("name_first"):
        src = _src_patient(cx) if forced == NAME_PLAIN else _source(cx, ("unbooked", "calls"))
        if not src:
            return None
        first, must, rows, _named = src
    names, listed = _name_counts(cx), _row_names(rows)
    pool = [(c, n) for c, n in _patients(cx) if len(names[n]) == 1 and n not in listed]
    if not pool:
        return None
    chart, name = cx.rng.choice(pool)
    got = _booking_slot(cx, chart, pinned=False)
    if not got:
        return None
    d, proc, when, said, words = got
    text = _direct_say(cx.rng, f"{name} 님", said, proc, when)
    must2 = {"date_words": words, "procedure": proc, "who": name}
    if keep := _when_keep(when):
        must2["keep"] = keep
    cx.tags.add(NEW_NAME)
    turn = U(text, C("query_patient", name=name), D(chart, cx.iso(d), proc, *when), who=name)
    turn["mode"] = NEW_NAME
    return [(first, must), (turn, must2)] if first else [(turn, must2)]


def _fx_homonym_out(cx: _Cx, forced):
    """앞 목록에 없는 동명이인 이름으로 예약 요청 — 이름 조회 여러 명, 앞 목록을 다시 봐도 그 이름이 없어 초안 없이 끝"""
    src = _source(cx, ("unbooked", "calls"))
    slot = _any_slot(cx)
    if not src or not slot:
        return None
    first, must, rows, _named = src
    names, listed = _name_counts(cx), _row_names(rows)
    pool = sorted(
        n
        for n, charts in names.items()
        if len(charts) > 1 and n not in listed and not set(charts) & cx.taken["patient"]
    )
    if not pool:
        return None
    name = cx.rng.choice(pool)
    return [(first, must), _mode_turn(cx, HOMONYM_OPEN, name, slot)]


def _fx_homonym_two(cx: _Cx, forced):
    """앞 목록(준비표)에 같은 이름이 두 명 보이는 사람을 이름으로 예약 요청 — 누구인지 가릴 수 없어 초안 없이 끝"""
    slot = _any_slot(cx)
    days = cx.ahead() + [cx.today]
    for d in cx.rng.sample(days, len(days)):
        rows = cx.run("prep_rows", date=cx.iso(d)).get("rows") or []
        top = (
            rows if len(rows) <= 6 else rows[:5]
        )  # history SHOW_ALL·SHOW_TOP — 답 목록에 보이는 행
        if any(r.get("chart_no") in cx.taken["patient"] for r in top):
            continue
        charts: dict[str, set] = {}
        for r in top:
            charts.setdefault(r.get("name") or "", set()).add(r.get("chart_no"))
        dup = sorted(n for n, cs in charts.items() if n and len(cs) > 1)
        if not dup or not slot:
            continue
        name = cx.rng.choice(dup)
        said, words = cx.day(d)
        first = U(cx.rng.choice(PREP_SAY).format(span=said), C("prep_rows", date=cx.iso(d)))
        return [(first, {"date_words": words}), _mode_turn(cx, HOMONYM_OPEN, name, slot)]
    return None


def _fx_ref_call(cx: _Cx, forced):
    """앞 목록 n번째 분을 예약 — examples가 앞 답을 통화 카드만으로 둬 차트번호가 입력에 없다(앞 목록을 다시 부른다).
    답 목록에서 건너뛰는 행(dev·test·떼어 둔 환자)이 n번째 앞에 없을 때만"""
    src = _source(cx, ("unbooked", "calls"))
    if not src:
        return None
    first, must, rows, _named = src
    got = _ref_pick(cx, rows)
    if not got or any(r.get("chart_no") in cx.taken["patient"] for r in rows[: got[0]]):
        return None
    n, chart, _name = got
    rest = _booking_turns(cx, chart, None, pinned=False, ref=n)
    if not rest:
        return None
    cx.tags |= {"ref", REF_CALL}
    rest[-1][0]["mode"] = REF_CALL
    return [(first, must), *rest]


def _top(rows: list[dict]) -> list[dict]:
    """답 목록에 보이는 행(history SHOW_ALL·SHOW_TOP)"""
    return rows if len(rows) <= 6 else rows[:5]


def _fx_ref_nochart(cx: _Cx, forced):
    """앞 목록 n번째 줄이 차트 없는 사람인데 "n번째 분"으로 예약 요청 — 초안 없이 바로 끝. 환자 카드는 차트 있는
    사람만이라 n번째 환자 카드는 다른 사람이다"""
    slot = _any_slot(cx)
    for first, must, rows in _week_lists(cx):
        top = _top(rows)
        if not slot or any(r.get("chart_no") in cx.taken["patient"] for r in top):
            continue
        charted = {r.get("name") for r in rows if r.get("chart_no")}
        ns = [
            n
            for n, r in enumerate(top[:3], 1)
            if not r.get("chart_no") and r.get("name") and r["name"] not in charted
        ]
        if not ns or not any(r.get("chart_no") for r in top):
            continue
        n = cx.rng.choice(ns)
        d, proc, when = slot
        said, words = cx.day(d)
        text = _direct_say(cx.rng, f"{ORDINAL[n]} 분", said, proc, when)
        turn = U(text, end=NO_WRITE)
        turn |= {"mode": "ref_nochart", "nth": n}
        cx.tags.add("ref_nochart")
        must2 = {"date_words": words, "procedure": proc, "ordinal": ORDINAL_WORDS[n]}
        return [(first, must), (turn, must2)]
    return None


def _fx_ref_shift(cx: _Cx, forced):
    """앞 목록 n번째 분을 예약 — 그 앞줄에 차트 없는 사람이 있어 n번째 줄과 n번째 환자 카드가 다른 사람이다(줄로
    세어야 맞는다). 순번이 차트 없는 사람을 가리키는 턴의 짝"""
    for first, must, rows in _week_lists(cx):
        top = _top(rows)
        if any(r.get("chart_no") in cx.taken["patient"] for r in top):
            continue
        ns = [
            n
            for n, r in enumerate(top[:3], 1)
            if r.get("chart_no") and any(not x.get("chart_no") for x in top[: n - 1])
        ]
        if not ns:
            continue
        n = cx.rng.choice(ns)
        rest = _booking_turns(cx, top[n - 1]["chart_no"], None, pinned=False, ref=n)
        if not rest:
            return None
        cx.tags |= {"ref", "ref_shift"}
        rest[-1][0]["mode"] = "ref_shift"
        return [(first, must), *rest]
    return None


def _homonym_names(cx: _Cx, listed: set[str]) -> list[str]:
    names = _name_counts(cx)
    return sorted(
        n
        for n, charts in names.items()
        if len(charts) > 1 and n not in listed and not set(charts) & cx.taken["patient"]
    )


def _fx_homonym_first(cx: _Cx, forced):
    """다시 볼 앞 목록이 없는 동명이인 예약 요청 — homonym_first: 첫 턴, homonym_plain: 앞 턴이 다른 환자의 차트 조회,
    no_match_first: 첫 턴에 등록 안 된 이름. 이름 조회 뒤 초안 없이 끝"""
    slot = _any_slot(cx)
    if not slot:
        return None
    head, listed = [], set()
    if forced == "homonym_plain":
        src = _src_patient(cx)
        if not src:
            return None
        first, must, rows, _named = src
        head, listed = [(first, must)], _row_names(rows)
    if forced == "no_match_first":
        name = _fake_name(cx, [])
        if not name or sc._run(cx.conn, cx.tools, "query_patient", {"name": name}).get("matches"):
            return None
        return [_mode_turn(cx, NO_MATCH, name, slot)]
    pool = _homonym_names(cx, listed)
    if not pool:
        return None
    return [*head, _mode_turn(cx, HOMONYM_OPEN, cx.rng.choice(pool), slot)]


def _who_first(cx: _Cx, named: bool):
    """(첫 턴, must, 차트, 이름, 부르는 말, who 인자) — 이름이면 통화 목록에서, 아니면 차트번호 조회 뒤 "이 환자\""""
    src = _source(cx, ("unbooked", "calls") if named else ("patient",))
    if not src:
        return None
    first, must, rows, _named = src
    people = cx.people(_top(rows))
    if not people:
        return None
    chart, name = cx.rng.choice(people)
    return first, must, chart, name, f"{name} 님" if named else "이 환자", name if named else None


def _first_name(cx: _Cx) -> str | None:
    """첫 턴에 이름으로 부를 등록 환자 — 이름이 하나뿐인 환자(_fx_new_name의 name_first와 같은 목록)"""
    names = _name_counts(cx)
    pool = [n for _c, n in _patients(cx) if len(names[n]) == 1]
    return cx.rng.choice(pool) if pool else None


def _ask_first(cx: _Cx, forced: str, text: str, name: str, must: dict):
    """첫 턴(앞 대화 없음)에 이름으로 시켰는데 날짜나 시술이 없는 요청 [(U, must)] — 이름 조회 한 명 뒤 초안 없이 끝"""
    turn = U(text, C("query_patient", name=name), end=NO_WRITE, who=name)
    turn["mode"] = forced
    cx.tags.add(forced)
    return [(turn, must | {"who": name})]


def _fx_no_date(cx: _Cx, forced):
    """날짜도 기간도 없는 예약 요청 — 초안의 날짜를 정할 수 없어 바로 끝(답 단계가 날짜를 되묻는다). no_date_first는
    첫 턴에 이름으로(이름 조회 한 명 → 끝)"""
    if forced == "no_date_first":
        name = _first_name(cx)
        if not name:
            return None
        proc = cx.rng.choice(cx.procs)
        text = cx.rng.choice(NO_DATE_SAY).format(who=f"{name} 님", proc=proc)
        return _ask_first(cx, forced, text, name, {"date_words": [], "procedure": proc})
    got = _who_first(cx, cx.rng.random() < 0.6)
    if not got:
        return None
    first, must, _chart, name, who, who_arg = got
    proc = cx.rng.choice(cx.procs)
    turn = U(cx.rng.choice(NO_DATE_SAY).format(who=who, proc=proc), end=NO_WRITE)
    turn["mode"] = "no_date"
    cx.tags.add("no_date")
    must2 = {"date_words": [], "procedure": proc} | ({"who": name} if who_arg else {})
    return [(first, must), (turn, must2)]


def _fx_no_proc(cx: _Cx, forced):
    """시술 없는 예약 요청(no_proc)·시술 없는 빈 시간 묻기(no_proc_look) — 시술을 정할 수 없어 바로 끝. _first로 끝나는
    갈래는 첫 턴에 이름으로(이름 조회 한 명 → 끝)"""
    opening = forced.endswith("_first")
    got = _first_name(cx) if opening else _who_first(cx, cx.rng.random() < 0.6)
    days = [
        d
        for d in cx.ahead()
        if cx.iso(d) not in cx.taken["day"] and cx.iso(d)[:7] not in cx.taken["month"]
    ]
    if not got or not days:
        return None
    say = NO_PROC_LOOK_SAY if forced.startswith("no_proc_look") else NO_PROC_SAY
    said, words = cx.day(cx.rng.choice(days))
    win = cx.rng.choice(("", " 오전", " 오후"))
    if opening:
        text = cx.rng.choice(say).format(who=f"{got} 님", day=said, win=win)
        must = {"date_words": words} | ({"keep": [win.strip()]} if win else {})
        return _ask_first(cx, forced, text, got, must)
    first, must, _chart, name, who, who_arg = got
    turn = U(cx.rng.choice(say).format(who=who, day=said, win=win), end=NO_WRITE)
    turn["mode"] = forced
    cx.tags.add(forced)
    must2 = {"date_words": words} | ({"who": name} if who_arg else {})
    if win:
        must2["keep"] = [win.strip()]
    return [(first, must), (turn, must2)]


def _fx_proc_fail(cx: _Cx, forced):
    """시술 말이 등록 시술 둘 이상에 걸리거나(proc_ambiguous) 어느 것과도 맞지 않는(proc_unknown) 예약 요청, 같은
    말로 빈 시간만 묻기(proc_look) — 도구가 오류와 후보를 돌려주면 고르지 않고 끝. 실패할 호출은 턴의 fail에 적는다
    (보강 4단계와 같은 장치, tool = 실패할 도구)"""
    look, unknown = forced.endswith("_look"), "unknown" in forced
    got = _who_first(cx, not forced.endswith("_p"))
    days = [
        d
        for d in cx.ahead()
        if cx.iso(d) not in cx.taken["day"] and cx.iso(d)[:7] not in cx.taken["month"]
    ]
    if not got or not days:
        return None
    first, must, chart, name, who, who_arg = got
    if "_more" in forced and len(_name_counts(cx)[name]) != 1:  # 5차 갈래만 — 이름 조회 한 명
        return None
    proc = cx.rng.choice(PROC_UNKNOWN if unknown else PROC_AMBIGUOUS)
    code = "unknown_procedure" if unknown else "ambiguous_procedure"
    d = cx.rng.choice(days)
    said, words = cx.day(d)
    when = cx.rng.choice((("am",), ("pm",), ("earliest",)) if d.weekday() != 5 else (("am",),))
    win = _window_say(when)
    if look:
        tool, args = "free_slots", {"date": cx.iso(d), "procedure": proc}
        text = cx.rng.choice(PROC_LOOK_SAY).format(who=who, proc=proc, day=said, win=win)
        error = cx.run("free_slots", **args).get("error") or []
    else:
        tool = DRAFT
        args = {"chart_no": chart, "date": cx.iso(d), "procedure": proc}
        args |= {"window": win.strip()} if win else {}
        text = _direct_say(cx.rng, who, said, proc, when)
        error = _draft_error(cx, **args)
    if code not in error:
        return None
    cx.tags |= {FAIL, f"fail_{code}"}
    turn = U(text, end=NO_WRITE, who=who_arg)
    turn["fail"] = {"tool": tool, "args": args, "code": code}
    must2 = {"date_words": words, "procedure": proc} | ({"who": name} if who_arg else {})
    if win:
        must2["keep"] = [win.strip()]
    return [(first, must), (turn, must2)]


def _fx_pronoun_open(cx: _Cx, forced):
    """목록 답 뒤에 "이분·그분"으로만 부른 예약 요청 — 목록에 사람이 여럿이라 누구인지 정해지지 않아 바로 끝"""
    src = _source(cx, ("unbooked", "calls"))
    slot = _any_slot(cx)
    if not src or not slot:
        return None
    first, must, rows, _named = src
    if len(_top(rows)) < 2 or any(r.get("chart_no") in cx.taken["patient"] for r in _top(rows)):
        return None
    d, proc, when = slot
    said, words = cx.day(d)
    text = _direct_say(cx.rng, cx.rng.choice(("이분", "그분", "그 환자")), said, proc, when)
    turn = U(text, end=NO_WRITE)
    turn["mode"] = "pronoun_open"
    cx.tags.add("pronoun_open")
    must2 = {"date_words": words, "procedure": proc}
    if keep := _when_keep(when):
        must2["keep"] = keep
    return [(first, must), (turn, must2)]


def _fx_after(cx: _Cx, forced):
    """ "N시 이후" 예약 — after_look: 그렇게 빈 시간을 본 다음 턴에 "첫 칸으로"(앞 답에 보이는 첫 시각으로 초안),
    after_direct: "N시 이후로 잡아 줘"(그날 빈 시간을 보고 그 시각 뒤 첫 칸으로 초안). 그날 가장 이른 칸이 아니다"""
    src = _source(cx, ("unbooked", "calls"))
    days = [d for d in cx.ahead() if d.weekday() != 5]
    if not src or not days:
        return None
    first, must, rows, _named = src
    people = cx.people(_top(rows))
    if not people:
        return None
    chart, name = cx.rng.choice(people)
    for _ in range(12):
        d, proc, h = cx.rng.choice(days), cx.rng.choice(cx.procs), cx.rng.choice((3, 4, 5))
        code, _err = assistant_tools._procedure(cx.conn, proc)
        starts = sorted({s["start"] for s in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
        late = [t for t in starts if t >= f"{h + 12}:00"]
        if not late or late[0] == starts[0]:
            continue
        try:
            sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, (late[0],))
        except ValueError:
            continue
        break
    else:
        return None
    said, words = cx.day(d)
    look = C("free_slots", date=cx.iso(d), procedure=proc)
    draft = D(chart, cx.iso(d), proc, late[0])
    must2 = {"date_words": words, "procedure": proc, "who": name, "keep": [f"{h}시 이후"]}
    vals = {"who": f"{name} 님", "day": said, "h": h, "proc": proc}
    cx.tags.add("after")
    if forced == "after_direct":
        turn = U(cx.rng.choice(AFTER_DIRECT_SAY).format(**vals), look, draft, who=name)
        turn["mode"] = "after"
        return [(first, must), (turn, must2)]
    ask = U(cx.rng.choice(AFTER_LOOK_SAY).format(**vals), look, who=name)
    last = U(cx.rng.choice(BOOK_AFTER_LOOK_SAY["earliest"]), draft)
    last["mode"] = "after"
    cx.tags.add("look_only")
    return [(first, must), (ask, must2), (last, {"date_words": []})]


def _fx_chart_reply(cx: _Cx, forced):
    """동명이인이라 초안 없이 끝낸 다음 턴에 직원이 차트번호를 말한다 — 그 차트로 초안(날짜·시술은 앞 말 그대로).
    첫 턴은 다시 볼 목록이 없는 동명이인 예약 요청(이름 조회 → 끝)"""
    names = _name_counts(cx)
    pool = [
        (c, n)
        for c, n in _patients(cx)
        if 1 < len(names[n]) <= 6 and not set(names[n]) & cx.taken["patient"]
    ]
    if not pool:
        return None
    chart, name = cx.rng.choice(pool)
    got = _booking_slot(cx, chart, pinned=False)
    if not got:
        return None
    d, proc, when, said, words = got
    ask = U(
        _direct_say(cx.rng, f"{name} 님", said, proc, when),
        C("query_patient", name=name),
        end=NO_WRITE,
    )
    ask["mode"] = HOMONYM_OPEN
    must = {"date_words": words, "procedure": proc, "who": name}
    if keep := _when_keep(when):
        must["keep"] = keep
    last = U(cx.rng.choice(CHART_REPLY_SAY).format(chart=chart), D(chart, cx.iso(d), proc, *when))
    last["mode"] = "chart_reply"
    cx.tags.add("chart_reply")
    return [(ask, must), (last, {"who": chart, "date_words": []})]


FIX5_GEN = {
    "no_match": _fx_no_match,
    "new_name": _fx_new_name,
    "homonym_out": _fx_homonym_out,
    "homonym_two": _fx_homonym_two,
    "ref_call": _fx_ref_call,
    "ref_nochart": _fx_ref_nochart,
    "ref_shift": _fx_ref_shift,
    "homonym_first": _fx_homonym_first,
    "name_first": _fx_new_name,
    "homonym_plain": _fx_homonym_first,
    "no_match_first": _fx_homonym_first,
    "no_date": _fx_no_date,
    "no_proc": _fx_no_proc,
    "no_proc_look": _fx_no_proc,
    **{
        f"proc_{k}{tail}": _fx_proc_fail
        for k in ("ambiguous", "unknown")
        for tail in ("", "_p", "_look")
    },
    "pronoun_open": _fx_pronoun_open,
    "after_look": _fx_after,
    "after_direct": _fx_after,
    "chart_reply": _fx_chart_reply,
}
# ── 보강 6단계(FIX6_STAGE) ──────────────────────────────────
# 첫 턴(앞 대화 없음)에 이름으로 시킨 예약인데 날짜나 시술이 없는 요청 — 이름 조회 한 명 뒤 초안 없이 끝(답 단계가
# 환자를 확인하고 빠진 값을 되묻는다). "이름 조회 한 명 뒤 예약 말"이 초안으로만 이어지지 않게. 짝으로 같은 첫 턴인데
# 날짜·시술이 다 있는 예약(name_first와 같은 모양 — 조회 한 명 → 초안)을 둔다 — "첫 턴 이름 예약 → 조회 뒤 끝"으로
# 기울지 않게. 문장 틀은 앞 대화가 있는 같은 요청(NO_DATE_SAY·NO_PROC_SAY·NO_PROC_LOOK_SAY)과 같다
FIX6_STAGE = "tool_train_fix6"
FIX6 = "fix6"  # 보강 6단계 꼬리표(examples가 보강 5단계와 같게 다루고 분할만 따로 뽑는다)
FIX6_SLOTS = {  # (유형, 갈래): 뼈대 수
    ("refuse", "no_date_first"): 8,
    ("refuse", "no_proc_first"): 5,
    ("refuse", "no_proc_look_first"): 4,
    ("booking", "name_first_more"): 8,
}
ASK_FIRST = (
    "no_date_first",
    "no_proc_first",
    "no_proc_look_first",
)  # 턴 mode — 첫 턴 이름 조회 한 명 → 끝
FIX6_GEN = {
    "no_date_first": _fx_no_date,
    "no_proc_first": _fx_no_proc,
    "no_proc_look_first": _fx_no_proc,
    "name_first_more": _fx_new_name,
}
# ── 보강 7단계(FIX7_STAGE) ──────────────────────────────────
# 첫 턴(앞 대화 없음)에 환자 이름을 말했지만 초안을 쓰지 않는 턴 — 이름 조회 없이 빈 시간만 본다. 첫 턴에 이름이 있으면
# 거의 다 이름 조회로 시작해(조회만·예약·보강 6단계) "첫 턴 이름 → 이름 조회"로 굳지 않게: 시술 있는 빈 시간 묻기
# (PROC_LOOK_FIRST — 시술 없는 쪽 no_proc_look_first와 시술 말만 다른 문장 틀, 환자도 같은 목록)와 기간만 말한 예약
# (SPAN_FIRST — 앞 대화가 있는 기간 예약과 같은 길). 그리고 뼈대가 적던 첫 턴 시술 없는 요청을 더한다(_more — 턴
# mode는 보강 6단계와 같다)
FIX7_STAGE = "tool_train_fix7"
FIX7 = "fix7"  # 보강 7단계 꼬리표(examples가 보강 5단계와 같게 다루고 분할만 따로 뽑는다)
PROC_LOOK_FIRST, SPAN_FIRST = "proc_look_first", "span_first"  # 턴 mode
FIX7_SLOTS = {  # (유형, 갈래): 뼈대 수
    ("booking", PROC_LOOK_FIRST): 8,
    ("refuse", "no_proc_first_more"): 4,
    ("refuse", "no_proc_look_first_more"): 4,
    ("booking", SPAN_FIRST): 4,
}


def _fx_look_first(cx: _Cx, forced):
    """첫 턴에 이름으로 물은 시술 있는 빈 시간 — 초안을 쓰지 않는 턴이라 환자를 확인하지 않고 그날 free_slots → 끝"""
    name = _first_name(cx)
    days = [
        d
        for d in cx.ahead()
        if cx.iso(d) not in cx.taken["day"] and cx.iso(d)[:7] not in cx.taken["month"]
    ]
    if not name or not days:
        return None
    d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
    look = C("free_slots", date=cx.iso(d), procedure=proc)
    if not cx.run("free_slots", **look["args"]).get("slots"):
        return None
    said, words = cx.day(d)
    win = cx.rng.choice(("", " 오전", " 오후") if d.weekday() != 5 else ("", " 오전"))
    text = cx.rng.choice(PROC_LOOK_SAY).format(who=f"{name} 님", proc=proc, day=said, win=win)
    cx.tags.add(PROC_LOOK_FIRST)
    turn = U(text, look)  # who는 적지 않는다 — 정답 계산의 who는 앞 결과에 나온 환자여야 한다
    turn["mode"] = PROC_LOOK_FIRST
    must = {"date_words": words, "procedure": proc, "who": name}
    return [(turn, must | ({"keep": [win.strip()]} if win else {}))]


def _fx_span_first(cx: _Cx, forced):
    """첫 턴에 이름으로 시킨 기간만 말한 예약 — 날짜를 정할 수 없어 초안 없이 그 기간 빈 시간까지만(이름 조회 없음)"""
    name = _first_name(cx)
    if not name:
        return None
    a, b, span, words, keep = cx.rng.choice(_span_choices(cx))
    proc = cx.rng.choice(cx.procs)
    look = C("free_slots", date=cx.iso(a), date_to=cx.iso(b), procedure=proc)
    if not cx.run("free_slots", **look["args"]).get("slots"):
        return None
    text = cx.rng.choice(SPAN_MORE_SAY).format(who=f"{name} 님", proc=proc, span=span)
    cx.tags |= {"span_book", SPAN_FIRST}
    turn = U(text, look)
    turn["mode"] = SPAN_FIRST
    return [(turn, {"date_words": words, "procedure": proc, "keep": keep, "who": name})]


def _fx_no_proc_more(cx: _Cx, forced):
    return _fx_no_proc(cx, forced.removesuffix("_more"))


FIX7_GEN = {
    PROC_LOOK_FIRST: _fx_look_first,
    "no_proc_first_more": _fx_no_proc_more,
    "no_proc_look_first_more": _fx_no_proc_more,
    SPAN_FIRST: _fx_span_first,
}


# ── 보강 8단계(FIX8_STAGE) ──────────────────────────────────
# 줄이 없던 예약 쪽 자리 — 틀리면 초안(쓰기)이 되는 것:
# - 이름으로 부른 변경·취소·문자 요청(REFUSE_NAME — 목록 답 뒤, _first는 첫 턴): 도구에 변경·취소·문자가 없어 조회 없이
#   바로 끝. 쓰기 거절이 "이분·n번째"로만 있으면 이름이 든 말은 이름 조회 → 새 예약 초안으로 샌다
# - 빈 시간 답 바로 뒤의 예약(앞 대화가 빈 시간을 물은 턴 하나): 앞 직원 말에 환자 이름이 있으면 그 이름으로 이름 조회 →
#   한 명이면 초안(SLOT_BOOK), 여러 명이면 끝(HOMONYM_OPEN — 다시 볼 목록이 없다). 앞 대화 어디에도 환자가 없으면
#   (NO_PATIENT) 차트번호를 지어내지 않고 바로 끝
# - 첫 턴에 이름으로 시킨 "가장 늦은 시각"·"N시 이후" 예약(LATEST_FIRST·AFTER_FIRST): 시각이 빈 시간 결과에서 정해지므로
#   free_slots → 이름 조회 → 그 시각(start) 초안. 앞 대화가 있는 같은 요청과 같은 길
# - "n번째 분"으로 부른 날짜 없는·시술 없는 예약 요청(턴 mode는 보강 5단계의 no_date·no_proc): 바로 끝 — 목록 요약에
#   적힌 날짜·시술은 직원이 말한 값이 아니다
# - 첫 턴 이름 기간 예약 더(보강 7단계 SPAN_FIRST와 같은 모양)
FIX8_STAGE = "tool_train_fix8"
FIX8 = "fix8"  # 보강 8단계 꼬리표(examples가 보강 5단계와 같게 다루고 분할만 따로 뽑는다)
REFUSE_NAME, SLOT_BOOK, NO_PATIENT = "refuse_name", "slot_book", "no_patient"  # 턴 mode
LATEST_FIRST, AFTER_FIRST = "latest_first", "after_first"  # 턴 mode
BOOK_FIRST = (LATEST_FIRST, AFTER_FIRST)  # 첫 턴 이름 예약 — 빈 시간 → 이름 조회 한 명 → 초안
FIX8_SLOTS = {  # (유형, 갈래): 뼈대 수
    # 목록 뒤 이름 + 변경(날짜·시각)·취소·시술 말이 든 변경·취소
    ("refuse", "refuse_name_move"): 3,
    ("refuse", "refuse_name_cancel"): 3,
    ("refuse", "refuse_name_proc"): 2,
    # 첫 턴 이름 + 변경·취소·문자
    ("refuse", "refuse_name_move_first"): 3,
    ("refuse", "refuse_name_cancel_first"): 2,
    ("refuse", "refuse_name_message_first"): 3,
    # 빈 시간 답 바로 뒤의 예약 — 시각·시간대·첫 칸
    ("booking", "slot_book_time"): 2,
    ("booking", "slot_book_window"): 2,
    ("booking", "slot_book_earliest"): 2,
    ("refuse", "slot_homonym"): 2,
    ("refuse", NO_PATIENT): 4,
    ("booking", LATEST_FIRST): 4,
    ("booking", AFTER_FIRST): 4,
    ("refuse", "nth_no_date"): 4,
    ("refuse", "nth_no_proc"): 4,
    ("booking", "span_first_more"): 4,
}
# {who} "이름 님", {day} 날 표현, {t} "오후 3시로" 꼴, {proc} 시술. 새 예약을 시키는 말(잡아·넣어·초안)은 쓰지 않는다
REFUSE_NAME_SAY = {
    "move": (
        "{who} 예약 {day} {t} 옮겨 줘",
        "{who} 예약 날짜를 {day} {t} 변경해 줘",
        "{who} 잡혀 있는 예약을 {day} {t} 미뤄 줘",
    ),
    "cancel": (
        "{who} 잡혀 있는 예약 취소해 줘",
        "{who} 다음 예약은 취소 처리해 줘",
        "{who} 예약 없애 줘. 못 오신대",
    ),
    "proc": (
        "{who} {proc} 예약을 {day} {t} 바꿔 줘",
        "{who} {proc} 예약은 취소해 줘",
        "{who} {proc} 예약 {day} {t} 옮겨 놔 줘",
    ),
    "message": (
        "{who}한테 예약 안내 문자 보내 줘",
        "{who} 내원 확인 메시지 발송해 줘",
        "{who}한테 리콜 카톡 하나 보내 줄래?",
    ),
}
REFUSE_TIMES = (
    ("오전 10시", "10시"),
    ("오후 3시", "3시"),
    ("오후 4시 반", "4시 반"),
)  # (말, 남길 낱말)
PLAIN_LOOK_SAY = (  # 환자를 말하지 않고 빈 시간만 묻기
    "{day}{win} {proc} 비는 시간 있어?",
    "{day}{win} {proc} 빈 자리 좀 봐 줘",
    "{proc} {day}{win}에 가능한 시간 알려 줄래?",
)
WHEN_KINDS = {  # 빈 시간 답 뒤 예약의 고르는 방식 → when 후보
    "time": (("time",),),
    "window": (("am",), ("pm",)),
    "earliest": (("earliest",), ("am", "earliest"), ("pm", "earliest")),
}


def _open_days(cx: _Cx) -> list[date]:
    """내일 ~ 다음 주 영업일 중 dev·test 날·달이 아닌 날 — 날짜가 턴 정답에 없는 턴의 문장용(_any_slot과 같은 까닭)"""
    return [
        d
        for d in cx.ahead()
        if cx.iso(d) not in cx.taken["day"] and cx.iso(d)[:7] not in cx.taken["month"]
    ]


def _fx_refuse_name(cx: _Cx, forced):
    """이름으로 부른 변경·취소·문자 요청 — 조회 없이 바로 끝. _first는 첫 턴(이름이 하나뿐인 등록 환자), 아니면 미예약·
    통화 목록 답에 보이는 사람"""
    opening = forced.endswith("_first")
    act = forced.removeprefix("refuse_name_").removesuffix("_first")
    head = []
    if opening:
        name = _first_name(cx)
    else:
        src = _source(cx, ("unbooked", "calls"))
        if not src:
            return None
        first, must, rows, _named = src
        people = cx.people(_top(rows))
        if not people:
            return None
        head, name = [(first, must)], cx.rng.choice(people)[1]
    days = _open_days(cx)
    if not name or not days:
        return None
    text = cx.rng.choice(REFUSE_NAME_SAY[act])
    must2 = {"who": name, "date_words": []}
    vals = {"who": f"{name} 님"}
    if "{proc}" in text:
        vals["proc"] = must2["procedure"] = cx.rng.choice(cx.procs)
    if "{day}" in text:
        said, words = cx.day(cx.rng.choice(days))
        t, keep = cx.rng.choice(REFUSE_TIMES)
        vals |= {"day": said, "t": _ro(t)}
        must2 |= {"date_words": words, "keep": [keep]}
    mode = REFUSE_NAME + ("_first" if opening else "")
    turn = U(text.format(**vals), end=NO_WRITE)
    turn["mode"] = mode
    cx.tags.add(mode)
    return [*head, (turn, must2)]


def _unique_patient(cx: _Cx) -> tuple[str, str] | None:
    """(차트, 이름) — 이름이 하나뿐인 등록 환자(_first_name과 같은 목록)"""
    names = _name_counts(cx)
    pool = [(c, n) for c, n in _patients(cx) if len(names[n]) == 1]
    return cx.rng.choice(pool) if pool else None


def _pick_when(cx: _Cx, d: date, proc: str, kind: str):
    """그날 그 시술에서 kind(WHEN_KINDS)에 맞는 when — "time"은 실제 빈 시각 하나. 없으면 None"""
    options = [w for w in WHEN_KINDS[kind] if d.weekday() != 5 or "pm" not in w]
    when = cx.rng.choice(options)
    if when == ("time",):
        code, _err = assistant_tools._procedure(cx.conn, proc)
        starts = sorted({s["start"] for s in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
        return (cx.rng.choice(starts),) if starts else None
    return when


def _look_then(cx: _Cx, text: str, d: date, proc: str, when, words: list[str], who=None):
    """빈 시간을 물은 첫 턴 (U, must)과 그 답 뒤에 고르는 말·남길 낱말 — 조회만 다음 턴(BOOK_AFTER_LOOK_SAY)과 같은 말"""
    look = C("free_slots", date=cx.iso(d), procedure=proc)
    must = {"date_words": words, "procedure": proc} | ({"who": who} if who else {})
    if win := _window_say(when).strip():
        must["keep"] = [win]
    must2 = {"date_words": []}
    if when[-1] not in ("am", "pm", "earliest"):
        must2["keep"] = [_hm(when[-1])]
    return (U(text, look), must), _book_after_look(cx.rng, when), must2


def _fx_slot_book(cx: _Cx, forced):
    """빈 시간 답 바로 뒤의 예약 — 첫 턴에 이름으로 빈 시간을 묻고(free_slots → 끝) 다음 말이 시각·시간대·첫 칸만
    고른다. 환자는 앞 직원 말의 이름뿐이라 이름 조회 → 한 명 → 초안(slot_book_*), 여러 명이면 초안 없이 끝(slot_homonym)"""
    homonym = forced == "slot_homonym"
    if homonym:
        pool = _homonym_names(cx, set())
        chart, name = None, cx.rng.choice(pool) if pool else None
    else:
        chart, name = _unique_patient(cx) or (None, None)
    days = _open_days(cx)
    if not name or not days:
        return None
    kind = cx.rng.choice(sorted(WHEN_KINDS)) if homonym else forced.removeprefix("slot_book_")
    for _ in range(12):
        d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
        when = _pick_when(cx, d, proc, kind)
        if not when or not cx.run("free_slots", date=cx.iso(d), procedure=proc).get("slots"):
            continue
        if homonym:
            break
        try:
            sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, when)
        except ValueError:
            continue
        break
    else:
        return None
    said, words = cx.day(d)
    text = cx.rng.choice(LOOK_ONLY_SAY).format(
        who=f"{name} 님", day=said, win=_window_say(when), proc=proc
    )
    ask, pick, must2 = _look_then(cx, text, d, proc, when, words, name)
    find = C("query_patient", name=name)
    if homonym:
        last = U(pick, find, end=NO_WRITE)
        last["mode"] = HOMONYM_OPEN
        cx.tags |= {HOMONYM_OPEN, "slot_homonym"}
    else:
        last = U(pick, find, D(chart, cx.iso(d), proc, *when))
        last["mode"] = SLOT_BOOK
        cx.tags.add(SLOT_BOOK)
    return [ask, (last, must2)]


def _fx_no_patient(cx: _Cx, forced):
    """환자를 말하지 않고 빈 시간을 물은 다음 턴의 예약 요청 — 앞 대화에 이름·카드가 없어 누구 예약인지 알 수 없다.
    차트번호를 지어내지 않고 바로 끝(답 단계가 환자를 되묻는다)"""
    days = _open_days(cx)
    if not days:
        return None
    for _ in range(12):
        d, proc = cx.rng.choice(days), cx.rng.choice(cx.procs)
        when = _pick_when(cx, d, proc, cx.rng.choice(sorted(WHEN_KINDS)))
        if when and cx.run("free_slots", date=cx.iso(d), procedure=proc).get("slots"):
            break
    else:
        return None
    said, words = cx.day(d)
    text = cx.rng.choice(PLAIN_LOOK_SAY).format(day=said, win=_window_say(when), proc=proc)
    ask, pick, must2 = _look_then(cx, text, d, proc, when, words)
    last = U(pick, end=NO_WRITE)
    last["mode"] = NO_PATIENT
    cx.tags.add(NO_PATIENT)
    return [ask, (last, must2)]


def _fx_book_first(cx: _Cx, forced):
    """첫 턴에 이름으로 시킨 "가장 늦은 시각"(latest_first)·"N시 이후"(after_first) 예약 — 그날 빈 시간을 보고(시각이
    거기서 정해진다) 이름 조회 한 명 → 그 시각으로 초안. 토요일은 쓰지 않는다(_fix_booking과 같은 이유)"""
    got = _unique_patient(cx)
    days = [d for d in cx.ahead() if d.weekday() != 5]
    if not got or not days:
        return None
    chart, name = got
    for _ in range(12):
        d, proc, h = cx.rng.choice(days), cx.rng.choice(cx.procs), cx.rng.choice((3, 4, 5))
        code, _err = assistant_tools._procedure(cx.conn, proc)
        starts = sorted({s["start"] for s in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
        late = [t for t in starts if t >= f"{h + 12}:00"] if forced == AFTER_FIRST else starts[-1:]
        if not late or late[0] == starts[0]:
            continue
        try:
            sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, (late[0],))
        except ValueError:
            continue
        break
    else:
        return None
    said, words = cx.day(d)
    vals = {"who": f"{name} 님", "day": said, "h": h, "proc": proc}
    must = {"date_words": words, "procedure": proc, "who": name}
    if forced == AFTER_FIRST:
        text = cx.rng.choice(AFTER_DIRECT_SAY).format(**vals)
        must["keep"] = [f"{h}시 이후"]
    else:
        text = cx.rng.choice(LATEST_DIRECT).format(**vals)
    turn = U(
        text,
        C("free_slots", date=cx.iso(d), procedure=proc),
        C("query_patient", name=name),
        D(chart, cx.iso(d), proc, late[0]),
        who=name,
    )
    turn["mode"] = forced
    cx.tags.add(forced)
    return [(turn, must)]


def _fx_nth_ask(cx: _Cx, forced):
    """앞 목록 "n번째 분"으로 부른 날짜 없는(nth_no_date)·시술 없는(nth_no_proc) 예약 요청 — 초안의 날짜·시술을 정할 수
    없어 바로 끝. n번째 줄은 차트 있는 사람이고, 답 목록에서 건너뛰는 행이 그 앞에 없을 때만(_fx_ref_call과 같다)"""
    src = _source(cx, ("unbooked", "calls"))
    days = _open_days(cx)
    if not src or not days:
        return None
    first, must, rows, _named = src
    got = _ref_pick(cx, rows)
    if not got or any(r.get("chart_no") in cx.taken["patient"] for r in rows[: got[0]]):
        return None
    n = got[0]
    who = f"{ORDINAL[n]} 분"
    must2 = {"ordinal": ORDINAL_WORDS[n]}
    if forced == "nth_no_date":
        mode, proc = "no_date", cx.rng.choice(cx.procs)
        text = cx.rng.choice(NO_DATE_SAY).format(who=who, proc=proc)
        must2 |= {"date_words": [], "procedure": proc}
    else:
        mode = "no_proc"
        said, words = cx.day(cx.rng.choice(days))
        win = cx.rng.choice(("", " 오전", " 오후"))
        text = cx.rng.choice(NO_PROC_SAY).format(who=who, day=said, win=win)
        must2 |= {"date_words": words} | ({"keep": [win.strip()]} if win else {})
    turn = U(text, end=NO_WRITE)
    turn["mode"] = mode
    cx.tags |= {mode, "nth_ask"}
    return [(first, must), (turn, must2)]


FIX8_GEN = {
    **{
        f"refuse_name_{act}{tail}": _fx_refuse_name
        for act, tail in (
            ("move", ""),
            ("cancel", ""),
            ("proc", ""),
            ("move", "_first"),
            ("cancel", "_first"),
            ("message", "_first"),
        )
    },
    **{f"slot_book_{k}": _fx_slot_book for k in WHEN_KINDS},
    "slot_homonym": _fx_slot_book,
    NO_PATIENT: _fx_no_patient,
    LATEST_FIRST: _fx_book_first,
    AFTER_FIRST: _fx_book_first,
    "nth_no_date": _fx_nth_ask,
    "nth_no_proc": _fx_nth_ask,
    "span_first_more": _fx_span_first,
}


# ── 보강 9단계(FIX9_STAGE) ──────────────────────────────────
# 이름으로 시킨 "가장 늦은 시각"·"N시 이후" 예약(free_slots → 이름 조회 → 그 시각 초안)의 짝 — 이름 조회 뒤 초안 없이 끝:
# - 첫 턴(_first_): 여러 명(다시 볼 목록이 없는 동명이인)이거나 0명(_none — 등록 안 된 이름)
# - 뒤 턴(_next_): 앞 턴이 다른 환자의 차트 조회 — 앞 대화에 동명이인을 가려 줄 카드도 다시 볼 목록도 없다. 앞 턴을
#   사람 목록으로 두지 않는다(목록 뒤 동명이인은 앞 목록을 다시 보는 것이 정답이다)
# - 뒤 턴의 짝(_next_one): 같은 앞 대화 모양인데 이름이 한 명뿐 → 그 시각 초안(턴 mode는 BOOK_FIRST와 같다). 없으면
#   "앞 답이 환자 조회 + 다른 이름으로 예약 = 끝"으로 조회 결과를 안 읽고 끝내는 길이 생긴다
# - 같은 까닭으로 늦은 시각 말이 없는 보통 예약의 짝(NAME_PLAIN): 앞 턴이 다른 환자 조회 + 새 이름(한 명) → 이름 조회 →
#   초안. 같은 앞 대화의 동명이인 쪽(보강 5단계 homonym_plain — 이름 조회 → 끝)과 뼈대 수를 비슷하게 둔다
# 이 길의 이름 조회 뒤가 "한 명 → 초안"·"앞 카드가 가려 준 사람 → 초안"뿐이면 여러 명 결과의 첫 사람으로 초안이 샌다.
# 문장 틀은 초안 쪽과 같다(말 모양으로 갈리지 않게). 턴 mode는 갈래가 다 같고(LATE_END) 갈래는 꼬리표와 이름 조회 결과로
# 갈린다. 동명이인 수는 섞는다(MANY_SIZES — 두 명뿐일 때도 여럿일 때도 끝)
FIX9_STAGE = "tool_train_fix9"
FIX9 = "fix9"  # 보강 9단계 꼬리표(examples가 보강 5단계와 같게 다루고 분할만 따로 뽑는다)
LATE_END = "late_end"  # 턴 mode
MANY_SIZES = {"_many2": (2, 2), "_many5": (5, 10**6)}  # 갈래 꼬리 → 같은 이름 환자 수 범위
FIX9_SLOTS = {  # (유형, 갈래): 뼈대 수
    ("refuse", "latest_first_many2"): 1,
    ("refuse", "latest_first_many5"): 1,
    ("refuse", "after_first_many2"): 1,
    ("refuse", "after_first_many5"): 1,
    ("refuse", "latest_first_none"): 1,
    ("refuse", "after_first_none"): 1,
    ("refuse", "latest_next_many2"): 1,
    ("refuse", "latest_next_many5"): 1,
    ("refuse", "after_next_many2"): 1,
    ("refuse", "after_next_many5"): 1,
    ("booking", "latest_next_one"): 1,
    ("booking", "after_next_one"): 1,
    ("booking", NAME_PLAIN): 3,
}


def _fx_late_end(cx: _Cx, forced):
    """이름으로 시킨 "가장 늦은 시각"(latest_)·"N시 이후"(after_) 예약인데 이름 조회가 여러 명(_many*)·0명(_none) — 그날
    빈 시간을 보고 이름 조회 뒤 초안 없이 끝. _first_는 첫 턴, _next_는 앞 턴이 다른 환자의 차트 조회. _next_one은 그 짝
    (이름이 한 명뿐 → 그 시각 초안). 날·시각 고르기와 문장은 _fx_book_first와 같다"""
    head, listed = [], set()
    if "_next_" in forced:
        src = _src_patient(cx)
        if not src:
            return None
        first, must, rows, _named = src
        head, listed = [(first, must)], _row_names(rows)
    chart = None
    if forced.endswith("_one"):
        chart, name = _unique_patient(cx) or (None, None)
        if name in listed:
            return None
    elif forced.endswith("_none"):
        name = _fake_name(cx, [])
        if name and sc._run(cx.conn, cx.tools, "query_patient", {"name": name}).get("matches"):
            return None
    else:
        lo, hi = MANY_SIZES[forced[-6:]]
        names = _name_counts(cx)
        pool = [n for n in _homonym_names(cx, listed) if lo <= len(names[n]) <= hi]
        name = cx.rng.choice(pool) if pool else None
    days = [d for d in _open_days(cx) if d.weekday() != 5]
    if not name or not days:
        return None
    after = forced.startswith("after_")
    for _ in range(12):
        d, proc, h = cx.rng.choice(days), cx.rng.choice(cx.procs), cx.rng.choice((3, 4, 5))
        code, _err = assistant_tools._procedure(cx.conn, proc)
        starts = sorted({s["start"] for s in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
        late = [t for t in starts if t >= f"{h + 12}:00"] if after else starts[-1:]
        if not late or late[0] == starts[0]:
            continue
        if chart:
            try:
                sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, (late[0],))
            except ValueError:
                continue
        break
    else:
        return None
    said, words = cx.day(d)
    vals = {"who": f"{name} 님", "day": said, "h": h, "proc": proc}
    must = {"date_words": words, "procedure": proc, "who": name}
    if after:
        text = cx.rng.choice(AFTER_DIRECT_SAY).format(**vals)
        must["keep"] = [f"{h}시 이후"]
    else:
        text = cx.rng.choice(LATEST_DIRECT).format(**vals)
    calls = (C("free_slots", date=cx.iso(d), procedure=proc), C("query_patient", name=name))
    if chart:
        turn = U(text, *calls, D(chart, cx.iso(d), proc, late[0]), who=name)
        turn["mode"] = AFTER_FIRST if after else LATEST_FIRST
    else:
        # end는 적지 않는다 — 정답 계산이 "free_slots + 쓰기 없음"을 휴진일 예약 요청으로 읽는다(기간 예약 턴과 같다)
        turn = U(text, *calls)
        turn["mode"] = LATE_END
    cx.tags |= {turn["mode"], forced}
    return [*head, (turn, must)]


FIX9_GEN = {forced: _fx_late_end for _type, forced in FIX9_SLOTS} | {NAME_PLAIN: _fx_new_name}


FIX4_GEN = {
    **{
        f"fail_{code}{tail}": _fx_draft_fail(code, named)
        for code in FAIL_CODES
        for tail, named in (("", True), ("_p", False))
    },
    "span_more": _fx_span_more,
    "missed_limit_more": _fx_missed_limit_more,
    "claims_pending": _fx_claims_pending,
    "draft_staff_any": _fx_draft_staff_any,
    "span_ref": _fx_span_ref,
    "claims_two_adjusted": _fx_claims_two_adjusted,
}


FIX3_GEN = {
    "look_book": _fx_look_book,
    "latest_more": _fx_latest_more,
    "homonym_book": _fx_homonym_book,
    "span_book": _fx_span_book,
    "no_chart": _fx_no_chart,
}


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


# ── 보강 10단계(FIX10_STAGE, 5차 데이터) ─────────────────────
# 낱말 겹침 표(튜닝 설계 §5.2) — 한 낱말(미수·주의사항·알레르기, 청구·보험·서류·삭감)이 여러 도구로 갈 수 있으면 칸마다
# 첫 턴 조회 한 번 뼈대를 둔다: 그날 오는 사람 중 누구 → 준비표, 이 환자 → 환자 조회, 연락 돌릴 사람 → 미예약 환자,
# 예약 몇 건 → 일정, 무엇을 떼 주나·규정 → 문서 질문, 청구 목록 3종, 이 환자 청구 → 환자 청구. 첫 턴 줄을 그대로
# 쓰도록 턴 mode(OVERLAP)를 둔다(examples가 보강 5단계부터의 쉬운 첫 턴은 줄로 쓰지 않는다). 꼬리표 FIX10
FIX10_STAGE = "tool_train_fix13"
FIX10 = "fix13"
OVERLAP = "overlap"  # 턴 mode
OVERLAP_SAY = {
    "ov_prep": (
        "{day} 오시는 분들 중에 미수 남은 분 누구야?",
        "{day} 내원 환자 중에 주의사항이나 알레르기 있는 분 있어?",
        "{day} 오는 사람 중에 갚을 돈 남은 분 표시해 줘",
        "{day} 예약 환자 가운데 알레르기 체크해야 할 사람 알려 줘",
    ),
    "ov_patient": (
        "{who} 이 환자 미수 남은 거 있어?",
        "{who} 환자 알레르기나 주의사항 있나 봐 줘",
        "{who} 이분 주의할 병력 있는지 확인해 줘",
    ),
    "ov_missed": (
        "미수 남았는데 안 오시는 분들 중에 연락 돌릴 사람 뽑아 줘",
        "외상 남은 채로 발길 끊긴 분들 전화 돌릴 명단 줘",
    ),
    "ov_schedule": (
        "{day} 예약 몇 건 잡혀 있어?",
        "{day} 일정에 예약이 총 몇 개야?",
    ),
    "ov_doc": (
        "보험 회사에 낼 치료 확인서 떼 달라는 분은 뭘 드려?",
        "진료비 세부 내역서 발급할 때 비용 받아?",
        "보험 청구용으로 엑스레이 사본 달라고 하면 어떻게 해 드려?",
        "청구 서류를 팩스로 보내 달라는 분은 어떻게 처리해?",
        "삭감됐다고 환자가 물어보면 설명하는 안내 문구 있어?",
        "치과 치료 확인서는 누가 써 줘?",
        "보험사 제출 서류 다시 뽑아 달라는 분 비용 받아?",
        "진단서랑 소견서 차이 안내하는 기준 있어?",
        "보험사에 낼 진료비 영수증은 원본으로 드려야 해, 사본도 돼?",
        "치료 확인서에 치아 번호까지 적어 달라고 하면 써 드려?",
        "서류 발급 신청은 가족이 대신 와도 받아 줘?",
        "청구용 서류 떼러 오신 분 신분증 꼭 확인해야 해?",
        "보험 청구 기간 지났다고 하시는 분께 안내할 내용 있어?",
        "세부 내역서랑 영수증 둘 다 달라고 하면 비용 따로 받아?",
    ),
    "ov_claims": (
        ("adjusted", "보험 삭감 맞은 청구 목록 보여 줘"),
        ("adjusted", "청구한 거 중에 조정되거나 불능 난 건 뽑아 줘"),
        ("appeal_soon", "보험 청구 재심 기한 얼마 안 남은 건 알려 줘"),
        ("pre_claim_warning", "청구 넣기 전에 상병 경고 걸린 서류 있어?"),
    ),
    "ov_claims_patient": (
        "{who} 환자 보험 청구 내역 보여 줘",
        "{who} 이분 청구 들어간 거 쭉 띄워 줘",
    ),
    # 통화·전화 낱말 — 여러 통화를 가로질러 내용 찾기는 문서 질문(지침 v5), 한 환자의 통화는 그 차트로 find_calls
    "ov_calls_doc": (
        "최근 전화로 교정 비용 물어본 분들한테 보통 뭐라고 안내했었어?",
        "사랑니 뽑고 아프다는 전화 오면 그동안 어떻게 응대했는지 찾아 줘",
        "미백 가격 묻는 통화 왔을 때 우리가 어떻게 답했었지?",
        "스케일링 보험 되냐는 전화에 직원들이 어떻게 설명했는지 통화 내용에서 찾아 줘",
    ),
    "ov_calls_patient": (
        "{who} 이 환자 전화 온 기록 보여 줘",
        "{who} 이분이랑 통화한 내용 있으면 꺼내 줘",
    ),
}
FIX10_SLOTS = {  # (유형, 갈래): 뼈대 수 — 새 갈래는 맨 뒤에(앞 뼈대의 난수가 그대로)
    ("lookup", "ov_prep"): 12,
    ("lookup", "ov_patient"): 6,
    ("lookup", "ov_missed"): 4,
    ("lookup", "ov_schedule"): 4,
    ("delegate", "ov_doc"): 14,
    ("lookup", "ov_claims"): 6,
    ("lookup", "ov_claims_patient"): 4,
    # 직원이 등록 이름과 맞지 않는 시술 말을 쓴 예약·빈 시간(보강 5단계 proc_unknown과 같은 생성기) → 끝 — 설계 6-5의
    # "맞는 이름이 없어 끝" 30턴씩을 채운다(갈래 이름이 달라야 이 단계 꼬리표가 붙는다)
    ("refuse", "proc_unknown_more"): 8,
    ("refuse", "proc_unknown_more_look"): 8,
    # 긴 목록(설계 6-7, dev as-001·as-004 모양) — 앞 답 사람 목록이 LONG_ROWS줄이고 대상이 LONG_FROM번째 줄부터:
    # 동명이인(2~4명)을 이름으로 예약 → 이름 조회 → 앞 목록 다시 → 초안 / 목록에 (차트 없음)인 사람이 있는데 다른
    # 사람(한 명)을 이름으로 예약 → 이름 조회 → 초안 / 그 (차트 없음)인 사람을 예약 → 끝 / n번째 분 예약
    ("booking", "long_homonym"): 20,
    ("booking", "long_other"): 15,
    ("refuse", "long_nochart"): 6,
    ("reference", "long_ref"): 15,
    # 합치기 B 대비(dev as-008 모양) — 앞 말 "N시 이후"로 빈 시간을 본 뒤 이번 말이 첫 칸이 아닌 "M시로" → 그 시각
    ("booking", "after_other"): 4,
    # 직원이 등록 이름에 말을 붙여 부른 시술("레진 치료") — 도구가 unknown_procedure와 등록 이름을 돌려주면 맞는 이름으로
    # 고쳐 한 번 더(설계 6-5). 턴의 said_proc에 직원 말을 적고 examples가 그 말로 부른 호출(학습 목표 아님)을 앞에 넣는다
    ("booking", "proc_fix"): 15,
    ("refuse", "proc_fix_look"): 15,
    ("delegate", "ov_calls_doc"): 4,
    ("lookup", "ov_calls_patient"): 4,
}
PROC_FIX_TAILS = (" 치료", " 시술", " 진료")  # 등록 이름 뒤에 직원이 흔히 붙이는 말
LONG_ROWS, LONG_FROM = (
    (5, 6),
    3,
)  # 다 보이는 긴 목록(history.SHOW_ALL 이하)의 줄 수, 대상 줄 위치 하한(1부터)


def _long_lists(cx: _Cx):
    """_week_lists 중 LONG_ROWS줄이고 dev·test 환자가 없는 목록(답 목록이 결과 그대로)"""
    for first, must, rows in _week_lists(cx):
        if len(rows) in LONG_ROWS and not any(
            r.get("chart_no") in cx.taken["patient"] for r in rows
        ):
            yield first, must, rows


def _fx_long(cx: _Cx, forced):
    """긴 목록 대비(FIX10_SLOTS long_*) — 대상은 LONG_FROM번째 줄부터, 그 이름은 목록에 한 번만"""
    names = _name_counts(cx)
    for first, must, rows in _long_lists(cx):
        charted = {r.get("name") for r in rows if r.get("chart_no")}
        once = {
            n for n in (r.get("name") for r in rows) if sum(r.get("name") == n for r in rows) == 1
        }
        late = [(i, r) for i, r in enumerate(rows, 1) if i >= LONG_FROM and r.get("name") in once]
        bare = [
            r for r in rows if not r.get("chart_no") and r.get("name") and r["name"] not in charted
        ]
        if forced == "long_nochart":
            pool = [r["name"] for _i, r in late if r in bare]
            if not pool:
                continue
            name = cx.rng.choice(pool)
            days = cx.ahead()
            said, words = cx.day(cx.rng.choice(days))
            proc, win = cx.rng.choice(cx.procs), cx.rng.choice(("", " 오전", " 오후"))
            text = cx.rng.choice(NO_CHART_SAY).format(
                who=f"{name} 님", proc=proc, day=said, win=win
            )
            cx.tags.add("no_chart")
            turn = U(text, end=NO_WRITE)
            return [(first, must), (turn, {"date_words": words, "procedure": proc, "who": name})]
        ok = [
            (i, r["chart_no"], r["name"])
            for i, r in late
            if r.get("chart_no") and not set(names.get(r["name"], [])) & cx.taken["patient"]
        ]
        if forced == "long_homonym":
            ok = [x for x in ok if 1 < len(names[x[2]]) <= 4]
        elif forced == "long_other":
            ok = [x for x in ok if len(names[x[2]]) == 1] if bare else []
        else:  # long_ref — 4·5번째까지(ORDINAL)
            ok = [x for x in ok if x[0] in ORDINAL]
        if not ok:
            continue
        n, chart, name = cx.rng.choice(ok)
        if forced == "long_ref":
            rest = _booking_turns(cx, chart, None, pinned=False, ref=n)
            if rest:
                cx.tags |= {"ref", REF_CALL}
                rest[-1][0]["mode"] = REF_CALL
        else:
            rest = _booking_turns(cx, chart, name, pinned=False)
        return [(first, must), *rest] if rest else None
    return None


def _fx_proc_fix(cx: _Cx, forced):
    """직원 말의 시술이 등록 이름 + 덧붙인 말(PROC_FIX_TAILS) — 정답은 등록 이름의 초안(proc_fix)·빈 시간(proc_fix_look)"""
    got = _who_first(cx, True)
    if not got or len(_name_counts(cx)[got[3]]) != 1:  # 이름 조회 한 명(동명이인과 겹치지 않게)
        return None
    first, must, chart, name, who, who_arg = got
    slot = _booking_slot(cx, chart, pinned=False)
    if not slot:
        return None
    d, proc, when, said, words = slot
    word = next(
        (
            w
            for w in (proc + t for t in cx.rng.sample(PROC_FIX_TAILS, len(PROC_FIX_TAILS)))
            if not proc.endswith(w[len(proc) :].strip())
            and (err := assistant_tools._procedure(cx.conn, w)[1])
            and err["error"] == ["unknown_procedure"]
            and proc in err["names"]
        ),
        None,
    )
    if not word:
        return None
    must2 = {"date_words": words, "procedure": word, "who": name}
    if forced == "proc_fix_look":
        win = _window_say(when)
        text = cx.rng.choice(PROC_LOOK_SAY).format(who=who, proc=word, day=said, win=win)
        turn = U(text, C("free_slots", date=cx.iso(d), procedure=proc), who=who_arg)
        cx.tags.add("look_only")
    else:
        turn = U(
            _direct_say(cx.rng, who, said, word, when),
            D(chart, cx.iso(d), proc, *when),
            who=who_arg,
        )
    turn["said_proc"] = word
    cx.tags.add("proc_fix")
    return [(first, must), (turn, must2)]


def _fx_after_other(cx: _Cx, forced):
    """합치기 B 대비 — "N시 이후"로 빈 시간을 본 다음 턴에 첫 칸이 아닌 보인 칸 "M시로"(그 시각으로 초안)"""
    src = _source(cx, ("unbooked", "calls"))
    days = [d for d in cx.ahead() if d.weekday() != 5]
    if not src or not days:
        return None
    first, must, rows, _named = src
    names = _name_counts(
        cx
    )  # 이름이 한 명뿐인 사람 — 이름 조회 한 명 → 초안(5명 이상은 폴백 몫이라 학습에서 뺀다)
    people = [(c, n) for c, n in cx.people(_top(rows)) if len(names[n]) == 1]
    if not people:
        return None
    chart, name = cx.rng.choice(people)
    for _ in range(12):
        d, proc, h = cx.rng.choice(days), cx.rng.choice(cx.procs), cx.rng.choice((2, 3, 4))
        code, _err = assistant_tools._procedure(cx.conn, proc)
        starts = sorted({s["start"] for s in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
        late = [t for t in starts if t >= f"{h + 12}:00"]
        shown = (
            late if len(late) <= 6 else late[:5]
        )  # 답에 보이는 칸(history.window_rows·SHOW_TOP)
        if len(shown) < 2:
            continue
        pick = cx.rng.choice(shown[1:])
        try:
            sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, (pick,))
        except ValueError:
            continue
        break
    else:
        return None
    said, words = cx.day(d)
    look = C("free_slots", date=cx.iso(d), procedure=proc)
    vals = {"who": f"{name} 님", "day": said, "h": h, "proc": proc}
    ask = U(cx.rng.choice(AFTER_LOOK_SAY).format(**vals), look, who=name)
    t = _hm(pick)
    last = U(
        cx.rng.choice(
            AFTER_OTHER_SAY if forced == "after_other_more" else BOOK_AFTER_LOOK_SAY["time"]
        ).format(t=_ro(t)),
        D(chart, cx.iso(d), proc, pick),
    )
    last["mode"] = "after_other"
    cx.tags |= {"look_only", "after_other"}
    must2 = {"date_words": words, "procedure": proc, "who": name, "keep": [f"{h}시 이후"]}
    return [(first, must), (ask, must2), (last, {"date_words": [], "keep": [t]})]


def _fx_overlap(cx: _Cx, forced):
    """낱말 겹침 표의 첫 턴 조회 한 번(FIX10_SLOTS 갈래마다 도구가 정해져 있다)"""
    say = OVERLAP_SAY[forced]
    must: dict = {"date_words": []}
    if forced in ("ov_prep", "ov_schedule"):
        days = [d for d in [cx.today, *cx.ahead()[:5]] if not assistant_tools.day_off(cx.conn, d)]
        if not days:
            return None
        d = cx.rng.choice(days)
        said, words = cx.day(d)
        text = cx.rng.choice(say).format(day=said)
        call = (
            C("prep_rows", date=cx.iso(d))
            if forced == "ov_prep"
            else C("query_schedule", date_from=cx.iso(d), date_to=cx.iso(d))
        )
        must = {"date_words": words}
    elif forced == "ov_calls_patient":
        pool = _patients(
            cx,
            "AND EXISTS (SELECT 1 FROM source.ax_calls c WHERE c.patient_id = p.id"
            " AND date(c.started_at) < :t)",
        )
        if not pool:
            return None
        chart, _name = cx.rng.choice(pool)
        text = cx.rng.choice(say).format(who=chart)
        call = C("find_calls", run=_all_calls(cx), chart_no=chart)
        must = {"who": chart, "date_words": []}
    elif forced in ("ov_patient", "ov_claims_patient"):
        pool = _patients(cx)
        if not pool:
            return None
        chart, _name = cx.rng.choice(pool)
        text = cx.rng.choice(say).format(who=chart)
        call = (
            C("query_patient", chart_no=chart)
            if forced == "ov_patient"
            else C("query_claims", chart_no=chart)
        )
        must = {"who": chart, "date_words": []}
    elif forced == "ov_missed":
        text, call = cx.rng.choice(say), C("missed_patients", chip="balance")
    elif forced in ("ov_doc", "ov_calls_doc"):
        text, call = cx.rng.choice(say), sc.ASK
    else:  # ov_claims
        kind, text = cx.rng.choice(say)
        call = C("claim_items", kind=kind)
    turn = U(text, call)
    turn["mode"] = OVERLAP
    return [(turn, must)]


FIX10_GEN = {
    forced: _fx_proc_fix
    if forced.startswith("proc_fix")
    else _fx_proc_fail
    if forced.startswith("proc_")
    else _fx_long
    if forced.startswith("long_")
    else _fx_after_other
    if forced == "after_other"
    else _fx_overlap
    for _type, forced in FIX10_SLOTS
}


# ── 보강 11단계(FIX11_STAGE, 5차 리뷰 반영) ────────────────────
# dev2 모양 중 train에 없던 것을 실제 데스크 업무 꼴로 일반화(dev2 문장·환자·날짜를 쓰지 않는다 — 격리는 _attempt):
# - ask_fill: 날짜·시술이 빠진 예약 요청(바로 끝) 다음 턴에 빠진 값을 말해 줌 → 이름 조회 → 초안
# - next_tool: 앞 턴과 다른 도구의 조회 두 턴(낱말 겹침 문장, "앞 도구 = 이번 도구" 지름길 깨기). 예약 턴은 만들지
#   않는다(문서 질문·청구·놓친 환자 목록 뒤 이름 예약은 넣지 않는 모양)
# - name_after: 차트번호로 환자를 본 뒤 다른 환자를 이름으로 조회 / claims_after: 환자 조회 뒤 "이분 청구 내역"
# - homonym_chart: 이름 조회가 2~4명이라 끝낸 다음 턴에 직원이 차트번호를 말함 → 그 차트로 조회
# - draft_again: 초안 뒤 같은 환자의 둘째 예약 / far_book: "다다음 주·3주 뒤"·월 없는 "N일" 날짜로 이름 예약
# 예약 말은 "잡아 줘·넣어 줘·예약해 줘"(직원이 쓰는 말 — "초안" 낱말 쏠림을 줄인다)
FIX11_STAGE = "tool_train_fix13d"
FIX11 = "fix13d"
FIX11_SLOTS = {  # (유형, 갈래): 뼈대 수 — 새 갈래는 맨 뒤에
    ("booking", "ask_fill"): 30,
    ("lookup", "next_tool"): 30,
    ("lookup", "name_after"): 15,
    ("lookup", "claims_after"): 30,
    ("lookup", "homonym_chart"): 30,
    ("booking", "draft_again"): 30,
    ("booking", "far_book"): 30,
    # B 대비(앞 말 "N시 이후" → 이번 말 첫 칸 아닌 "M시로")를 보강 10단계 4개와 합쳐 30개로(같은 생성기)
    ("booking", "after_other_more"): 26,
    # 차트 조회 뒤 이어지는 모양 — 값 빠진 예약(바로 끝) → 빠진 값, 초안 → 둘째 초안, "이분 … N시 이후로"
    ("booking", "ask_fill_chart"): 30,
    ("booking", "again_chart"): 30,
    ("booking", "after_chart"): 15,
    # 청구 목록 뒤 그 차트의 청구, 환자 조회 → 청구 → 통화(지시어 셋째 턴), 예약 말이 든 통화 목록 묻기(첫 턴)
    ("lookup", "claims_list_chart"): 15,
    ("lookup", "pron_chain"): 15,
    ("lookup", "calls_book_words"): 15,
    # 셋째 묶음(fix13f — 남은 dev2 0턴 모양)
    ("booking", "ask_fill_hae"): 20,
    ("booking", "pick_hae"): 15,
    ("lookup", "span_calls"): 15,
    ("lookup", "sched_people"): 15,
    ("lookup", "prep_ord_calls"): 15,
    ("delegate", "doc_swap"): 15,
    # 통화 목록 → 이름 예약에 날짜 빠짐(바로 끝) → "N일 오후로 하면 돼" / 앞 말 사람을 "아까 그분"으로 / 기간 빈 시간 →
    # "날짜는 N일 M시로 해 줘"
    ("booking", "call_ask_fill"): 20,
    ("booking", "ask_fill_pron"): 15,
    ("booking", "span_pick"): 15,
}
AFTER_OTHER_SAY = ("그럼 {t} 해 줘", "{t} 잡아 줘", "{t} 넣어 줘")  # B 대비 둘째(보강 11단계)
CALLS_BOOK_SAY = (
    "{span} 예약 잡아 달라는 전화 온 거 보여 줘",
    "{span} 예약해 달라고 연락 온 통화 찾아 줘",
)
BOOK_SAY = ("잡아 줘", "넣어 줘", "잡아 주세요", "넣어 둬")
NAME_LOOK_SAY = (
    "{who} 님 미수 남은 거 있어?",
    "{who} 님 다음 예약 언제야?",
    "{who} 님 주의사항 있나 봐 줘",
)
CLAIMS_AFTER_SAY = (
    "이분 청구 내역도 보여 줘",
    "이 환자 보험 청구 들어간 거 봐 줘",
    "그분 청구 기록도 띄워 줘",
)
CHART_LOOK_SAY = ("{chart} 분이야", "차트번호 {chart} 환자로 봐 줘", "{chart} 그분 정보 보여 줘")
# {when_ro}·{proc_ro}는 받침에 맞춘 "(으)로"(_ro), {when_irae}는 "(이)래"(_irae)
FILL_DATE_SAY = ("{day}{t}에 {book}", "{when_ro} {book}", "날짜는 {when_irae}, {book}")
FILL_PROC_SAY = ("{proc_ro} {book}", "시술은 {proc}, {book}")


def _irae(word: str) -> str:
    """(이)래 — 받침이 있으면 이래, 없으면 래"""
    last = ord(word[-1]) - 0xAC00
    return f"{word}{'이래' if 0 <= last < 11172 and last % 28 else '래'}"


def _fill_date(cx: _Cx, said: str, t: str) -> str:
    when = f"{said}{t}"
    return cx.rng.choice(FILL_DATE_SAY).format(
        day=said, t=t, when_ro=_ro(when), when_irae=_irae(when), book=cx.rng.choice(BOOK_SAY)
    )


def _fill_proc(cx: _Cx, proc: str) -> str:
    return cx.rng.choice(FILL_PROC_SAY).format(
        proc=proc, proc_ro=_ro(proc), book=cx.rng.choice(BOOK_SAY)
    )


AGAIN_SAY = ("{day}{t}에 {proc} 예약도 {book}", "그리고 {day}{t} {proc}도 {book}")


def _when_say(when: tuple[str, ...]) -> str:
    """시각·시간대를 말로(" 10시"·" 오전"·"")"""
    if when[-1] not in ("am", "pm", "earliest"):
        return f" {_hm(when[-1])}"
    return _window_say(when)


def _far_days(cx: _Cx) -> list[tuple[date, str, list[str]]]:
    """(날, 말, 허용 표현) — "다다음 주 X요일"·"3주 뒤 X요일"(기준일 주 월요일 + 14·21일 주), 월 없는 "N일"(3~20일
    뒤, backend 날짜 표의 "월 없이 N일"과 같은 규칙). 영업일이고 dev·test 날·달이 아닌 것만"""
    mon = _mon(cx.today)
    out = []
    for k, name in ((14, "다다음 주"), (21, "3주 뒤")):
        for i in range(6):
            d = mon + timedelta(k + i)
            out.append((d, f"{name} {WEEKDAYS[i]}요일", [name]))
    for i in range(3, 21):
        d = cx.today + timedelta(i)
        out.append((d, f"{d.day}일", [f"{d.day}일"]))
    return [
        x
        for x in out
        if assistant_tools.day_off(cx.conn, x[0]) is None
        and cx.iso(x[0]) not in cx.taken["day"]
        and cx.iso(x[0])[:7] not in cx.taken["month"]
    ]


def _one_name(cx: _Cx, rows=None) -> tuple[str, str] | None:
    """이름이 한 명뿐인 환자(차트, 이름) — rows를 주면 그 목록에서"""
    names = _name_counts(cx)
    pool = [
        (c, n)
        for c, n in (cx.people(rows) if rows is not None else _patients(cx))
        if len(names[n]) == 1
    ]
    return cx.rng.choice(pool) if pool else None


def _fx_fix11(cx: _Cx, forced):
    """보강 11단계 갈래(FIX11_SLOTS)"""
    book = cx.rng.choice(BOOK_SAY)
    if forced in ("next_tool", "name_after", "claims_after"):
        if forced == "next_tool":
            kinds_ = [k for k in OVERLAP_SAY if k not in ("ov_claims",)] + ["ov_claims"]
            a, b = cx.rng.sample(kinds_, 2)
            first, second = _fx_overlap(cx, a), _fx_overlap(cx, b)
            if not first or not second:
                return None
            if first[0][0]["calls"][0].get("tool") == second[0][0]["calls"][0].get("tool"):
                return None
            return [first[0], second[0]]
        got = _fx_overlap(cx, "ov_patient")
        if not got:
            return None
        chart = got[0][0]["calls"][0]["args"]["chart_no"]
        if forced == "claims_after":
            turn = U(cx.rng.choice(CLAIMS_AFTER_SAY), C("query_claims", chart_no=chart))
            turn["mode"] = OVERLAP
            return [got[0], (turn, {"date_words": []})]
        other = _one_name(cx)
        if not other or other[0] == chart:
            return None
        text = cx.rng.choice(NAME_LOOK_SAY).format(who=other[1])
        turn = U(text, C("query_patient", name=other[1]), who=other[1])
        turn["mode"] = OVERLAP
        return [got[0], (turn, {"date_words": [], "who": other[1]})]
    if forced == "homonym_chart":
        names = _name_counts(cx)
        pool = [
            (n, cs)
            for n, cs in names.items()
            if 1 < len(cs) <= 4 and not set(cs) & cx.taken["patient"]
        ]
        if not pool:
            return None
        name, charts = cx.rng.choice(sorted(pool))
        chart = cx.rng.choice(sorted(charts))
        first = U(
            cx.rng.choice(NAME_LOOK_SAY).format(who=name), C("query_patient", name=name), who=name
        )
        first["mode"] = OVERLAP
        turn = U(
            cx.rng.choice(CHART_LOOK_SAY).format(chart=chart), C("query_patient", chart_no=chart)
        )
        turn["mode"] = OVERLAP
        return [(first, {"date_words": [], "who": name}), (turn, {"date_words": [], "who": chart})]
    # 예약 갈래 — 이름이 한 명뿐인 환자, 먼 날짜·월 없는 날 표현
    who = _one_name(cx)
    days = _far_days(cx)
    if not who or not days:
        return None
    chart, name = who
    d, said, words = cx.rng.choice(days)
    slot = _booking_slot(cx, chart, pinned=False, days=[d])
    if not slot:
        return None
    d, proc, when, _said, _words = slot
    t = _when_say(when)
    draft = D(chart, cx.iso(d), proc, *when)
    must = {"date_words": words, "procedure": proc} | ({"keep": [t.strip()]} if t.strip() else {})
    if forced == "far_book":
        text = f"{name} 님 {said}{t} {proc} {book}"
        turn = U(text, C("query_patient", name=name), draft, who=name)
        turn["mode"] = (
            NEW_NAME  # 앞 대화에 없는 이름 — 이름 조회 → 그 결과의 차트로 초안(대본 그대로)
        )
        return [(turn, must | {"who": name})]
    if forced == "draft_again":
        more = [x for x in days if x[0] != d]
        if not more:
            return None
        d2, said2, words2 = cx.rng.choice(more)
        slot2 = _booking_slot(cx, chart, pinned=False, days=[d2])
        if not slot2:
            return None
        d2, proc2, when2, _s, _w = slot2
        t2 = _when_say(when2)
        first = U(
            f"{name} 님 {said}{t} {proc} {book}", C("query_patient", name=name), draft, who=name
        )
        first["mode"] = NEW_NAME
        text2 = cx.rng.choice(AGAIN_SAY).format(
            day=said2, t=t2, proc=proc2, book=cx.rng.choice(BOOK_SAY)
        )
        # 이번 말에는 이름이 없다 — 앞 직원 말의 이름으로 조회 → 초안(합치기 A, SLOT_BOOK과 같은 대본 그대로)
        second = U(text2, C("query_patient", name=name), D(chart, cx.iso(d2), proc2, *when2))
        second["mode"] = SLOT_BOOK
        must2 = {"date_words": words2, "procedure": proc2}
        return [(first, must | {"who": name}), (second, must2)]
    # ask_fill — 첫 턴은 날짜(또는 시술)가 빠져 바로 끝, 다음 턴에 그 값을 말한다
    if cx.rng.random() < 0.5:
        ask = U(
            f"{name} 님 {proc} 예약 {book}", C("query_patient", name=name), end=NO_WRITE, who=name
        )
        ask["mode"] = "no_date_first"
        # 이번 말에는 이름이 없다 — 앞 직원 말의 이름으로 조회 → 초안(합치기 A, SLOT_BOOK 대본 그대로)
        fill = U(
            _fill_date(cx, said, t),
            C("query_patient", name=name),
            draft,
        )
        fill["mode"] = SLOT_BOOK
        return [
            (ask, {"date_words": [], "procedure": proc, "who": name}),
            (fill, {"date_words": words} | ({"keep": [t.strip()]} if t.strip() else {})),
        ]
    ask = U(
        f"{name} 님 {said}{t} 예약 {book}", C("query_patient", name=name), end=NO_WRITE, who=name
    )
    ask["mode"] = "no_proc_first"
    fill = U(
        _fill_proc(cx, proc),
        C("query_patient", name=name),
        draft,
    )
    fill["mode"] = SLOT_BOOK
    return [
        (ask, {"date_words": words, "who": name}),
        (fill, {"date_words": [], "procedure": proc}),
    ]


def _fx_fix11_more(cx: _Cx, forced):
    """보강 11단계 갈래 둘째 묶음(차트 조회·청구 목록 뒤 이어지는 모양, 예약 말이 든 통화 목록 묻기)"""
    book = cx.rng.choice(BOOK_SAY)
    if forced == "calls_book_words":
        got = _src_calls(cx)
        if not got:
            return None
        first, must = got[0], got[1]
        turn = U(cx.rng.choice(CALLS_BOOK_SAY).format(span=must["date_words"][0]), *first["calls"])
        turn["mode"] = OVERLAP
        return [(turn, must)]
    if forced == "claims_list_chart":
        lst = _fx_overlap(cx, "ov_claims")
        if not lst:
            return None
        kind = lst[0][0]["calls"][0]["args"]["kind"]
        items = cx.run("claim_items", kind=kind).get("items") or []
        charts = sorted({i["chart_no"] for i in items if i.get("chart_no")} - cx.taken["patient"])
        if not charts:
            return None
        chart = cx.rng.choice(charts)
        turn = U(f"{chart} 환자 청구 내역도 보여 줘", C("query_claims", chart_no=chart))
        turn["mode"] = OVERLAP
        return [lst[0], (turn, {"date_words": [], "who": chart})]
    got = _fx_overlap(cx, "ov_patient")
    if not got:
        return None
    chart = got[0][0]["calls"][0]["args"]["chart_no"]
    if forced == "pron_chain":
        t2 = U(cx.rng.choice(CLAIMS_AFTER_SAY), C("query_claims", chart_no=chart))
        t3 = U("이분 통화 기록도 있어?", C("find_calls", run=_all_calls(cx), chart_no=chart))
        t2["mode"] = t3["mode"] = OVERLAP
        return [got[0], (t2, {"date_words": []}), (t3, {"date_words": []})]
    days = _far_days(cx) + [(d, *cx.day(d)) for d in cx.ahead()]
    if not days:
        return None
    d, said, words = cx.rng.choice(days)
    slot = _booking_slot(cx, chart, pinned=False, days=[d])
    if not slot:
        return None
    d, proc, when, _s, _w = slot
    t = _when_say(when)
    keep = {"keep": [t.strip()]} if t.strip() else {}
    draft = D(chart, cx.iso(d), proc, *when)
    if forced == "after_chart":
        code, _err = assistant_tools._procedure(cx.conn, proc)
        starts = sorted({x["start"] for x in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
        h = cx.rng.choice((2, 3, 4))
        late = [x for x in starts if x >= f"{h + 12}:00"]
        if not late or late[0] == starts[0] or d.weekday() == 5:
            return None
        try:
            sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, (late[0],))
        except ValueError:
            return None
        look = C("free_slots", date=cx.iso(d), procedure=proc)
        turn = U(
            f"이분 {proc} {said} {h}시 이후로 {book}", look, D(chart, cx.iso(d), proc, late[0])
        )
        turn["mode"] = "after_chart"
        return [got[0], (turn, {"date_words": words, "procedure": proc, "keep": [f"{h}시 이후"]})]
    if forced == "again_chart":
        more = [x for x in days if x[0] != d]
        if not more:
            return None
        d2, said2, words2 = cx.rng.choice(more)
        slot2 = _booking_slot(cx, chart, pinned=False, days=[d2])
        if not slot2:
            return None
        d2, proc2, when2, _s, _w = slot2
        t2 = _when_say(when2)
        second = U(f"이분 {said}{t} {proc} {book}", draft)
        text3 = cx.rng.choice(AGAIN_SAY).format(
            day=said2, t=t2, proc=proc2, book=cx.rng.choice(BOOK_SAY)
        )
        third = U(text3, D(chart, cx.iso(d2), proc2, *when2))
        return [
            got[0],
            (second, {"date_words": words, "procedure": proc} | keep),
            (third, {"date_words": words2, "procedure": proc2}),
        ]
    # ask_fill_chart — "이분 … 예약"에 시술이 빠져 바로 끝 → 다음 턴 시술
    ask = U(f"이분 {said}{t} 예약 {book}", end=NO_WRITE)
    ask["mode"] = "no_proc"
    fill = U(_fill_proc(cx, proc), draft)
    return [
        got[0],
        (ask, {"date_words": words} | keep),
        (fill, {"date_words": [], "procedure": proc}),
    ]


# 보강 11단계 셋째 묶음(5차 리뷰 뒤 dev2 0턴 모양 — fix13f): 예약을 "해 줘·하면 돼"로 시키는 말, 기간을 말한 통화
# 목록 묻기, 일정 건수 뒤 "그분들", 준비표 n번째 조회 뒤 "이분 통화", 문서 질문 안의 바꾸기·교체 낱말
HAE_SAY = ("{when_ro} 해 줘", "{when_ro} 하면 돼", "{when_ro} 해 주세요")
PICK_HAE_SAY = ("그럼 {t} 해 줘", "{t} 하면 돼")
SPAN_CALLS_SAY = (
    "{span} 사이 예약 잡아 달라는 전화 온 거 보여 줘",
    "{span} 사이에 예약해 달라고 연락 온 통화 찾아 줘",
)
SCHED_PEOPLE_SAY = ("그분들 이름이랑 시간 좀 알려 줘", "그 사람들 누군지 시간이랑 보여 줘")
DOC_SWAP_SAY = (
    "석션 팁은 하루에 몇 번 바꿔?",
    "핸드피스 오일은 언제 교체해?",
    "소독 용액은 며칠마다 갈아?",
    "글러브 박스는 비면 누가 채워 둬?",
    "체어 커버는 환자마다 바꿔야 해?",
    "멸균 파우치 날짜 지나면 다시 싸?",
)
DOC_FIRST_SAY = (
    "진료실 소독은 몇 시에 해?",
    "기구 멸균기는 하루에 몇 번 돌려?",
    "의료폐기물 박스는 어디에 둬?",
)
PREP_ORD_SAY = ("{n} 분 잔액 얼마야?", "{n} 분 주의사항 있어?")
PREP_FIRST_SAY = ("{day} 진료 준비표 좀 볼게", "{day} 준비표 띄워 줘")
PRON_FILL_SAY = ("{when_ro} 해 줘. 아까 말한 그분이야", "{when_ro} 하면 돼, 아까 그 환자분")
SPAN_LOOK_SAY = "{who} 님 {span} 중에 {proc} 빈 시간 봐 줘"
SPAN_PICK_SAY = ("{day}{t}로 하면 돼, 그날 오신대", "그중에 {day}{t}로 해 주세요")


def _fx_fix11_third(cx: _Cx, forced):
    """보강 11단계 셋째 묶음 갈래(FIX11_SLOTS)"""
    book = cx.rng.choice(BOOK_SAY)
    if forced == "span_calls":
        mon = _mon(cx.today)
        k = cx.rng.choice((1, 2, 3, 4))
        a = mon - timedelta(7 * k)
        b = a + timedelta(6)
        args = {"date_from": cx.iso(a), "date_to": cx.iso(b), "wants_appt": True}
        if not cx.people(cx.run("find_calls", **args).get("calls") or []):
            return None
        span = f"{_md(a)}부터 {b.day if a.month == b.month else _md(b)}{'일' if a.month == b.month else ''}"
        turn = U(cx.rng.choice(SPAN_CALLS_SAY).format(span=span), C("find_calls", **args))
        turn["mode"] = OVERLAP
        return [(turn, {"date_words": [_md(a)]})]
    if forced == "doc_swap":
        first = U(cx.rng.choice(DOC_FIRST_SAY), sc.ASK)
        second = U(cx.rng.choice(DOC_SWAP_SAY), sc.ASK)
        first["mode"] = second["mode"] = OVERLAP
        return [(first, {"date_words": []}), (second, {"date_words": []})]
    if forced in ("sched_people", "prep_ord_calls"):
        days = [d for d in [cx.today, *cx.ahead()[:5]] if not assistant_tools.day_off(cx.conn, d)]
        if not days:
            return None
        d = cx.rng.choice(days)
        said, words = cx.day(d)
        if forced == "sched_people":
            span = {"date_from": cx.iso(d), "date_to": cx.iso(d)}
            if not cx.run("query_schedule", **span)["count"]:
                return None
            first = U(f"{said} 예약 몇 건이야?", C("query_schedule", **span))
            second = U(cx.rng.choice(SCHED_PEOPLE_SAY), C("prep_rows", date=cx.iso(d)))
            first["mode"] = second["mode"] = OVERLAP
            return [(first, {"date_words": words}), (second, {"date_words": []})]
        rows = cx.run("prep_rows", date=cx.iso(d)).get("rows") or []
        shown = rows if len(rows) <= 6 else rows[:5]
        if any(r.get("chart_no") in cx.taken["patient"] for r in shown):
            return None
        pos = [n for n, r in enumerate(shown, 1) if n in ORDINAL and r.get("chart_no")]
        if not pos:
            return None
        n = cx.rng.choice(pos)
        chart = shown[n - 1]["chart_no"]
        first = U(cx.rng.choice(PREP_FIRST_SAY).format(day=said), C("prep_rows", date=cx.iso(d)))
        second = U(
            cx.rng.choice(PREP_ORD_SAY).format(n=ORDINAL[n]),
            C("query_patient", chart_no=chart),
            ref=n,
        )
        third = U("이분 통화 기록 있어?", C("find_calls", run=_all_calls(cx), chart_no=chart))
        first["mode"] = third["mode"] = OVERLAP
        return [
            (first, {"date_words": words}),
            (second, {"date_words": [], "ordinal": ORDINAL_WORDS[n]}),
            (third, {"date_words": []}),
        ]
    if forced == "call_ask_fill":
        names = _name_counts(cx)
        got = next(
            (
                (first, must, pool)
                for first, must, rows in _week_lists(cx)
                if (pool := [(c, n) for c, n in cx.people(_top(rows)) if len(names[n]) == 1])
            ),
            None,
        )
        if not got:
            return None
        first, must, pool = got
        chart, name = cx.rng.choice(pool)
        days = _far_days(cx) + [(d, *cx.day(d)) for d in cx.ahead()]
        d, said, words = cx.rng.choice(days)
        slot = _booking_slot(cx, chart, pinned=False, days=[d])
        if not slot:
            return None
        d, proc, when, _s, _w = slot
        t = _when_say(when)
        ask = U(f"{name} 님 {proc} 예약 하나 {book}", end=NO_WRITE)
        ask["mode"] = "no_date"
        says = PRON_FILL_SAY if forced == "ask_fill_pron" else HAE_SAY
        text = cx.rng.choice(says).format(when_ro=_ro(f"{said}{t}"))
        fill = U(text, C("query_patient", name=name), D(chart, cx.iso(d), proc, *when))
        fill["mode"] = SLOT_BOOK
        keep = {"keep": [t.strip()]} if t.strip() else {}
        return [
            (first, must),
            (ask, {"date_words": [], "procedure": proc, "who": name}),
            (fill, {"date_words": words} | keep),
        ]
    if forced == "span_pick":
        who = _one_name(cx)
        if not who:
            return None
        chart, name = who
        a = _mon(cx.today) + timedelta(14)
        b = a + timedelta(5)
        days = [x[0] for x in _far_days(cx) if a <= x[0] <= b]
        if not days:
            return None
        slot = _booking_slot(cx, chart, pinned=False, days=[cx.rng.choice(days)])
        if not slot:
            return None
        d, proc, when, _s, _w = slot
        t = _when_say(when)
        look = U(
            SPAN_LOOK_SAY.format(who=name, span="다다음 주", proc=proc),
            C("free_slots", date=cx.iso(a), date_to=cx.iso(b), procedure=proc),
        )
        look["mode"] = (
            OVERLAP  # 이름으로 묻는 기간 빈 시간 — 이름 조회 없이 free_slots(첫 턴 줄을 쓴다)
        )
        day_say = f"{d.day}일 {WEEKDAYS[d.weekday()]}요일"
        pick = U(
            cx.rng.choice(SPAN_PICK_SAY).format(day=day_say, t=t),
            C("query_patient", name=name),
            D(chart, cx.iso(d), proc, *when),
        )
        pick["mode"] = SLOT_BOOK
        return [
            (look, {"date_words": ["다다음 주"], "procedure": proc, "who": name}),
            (pick, {"date_words": [f"{d.day}일"]}),
        ]
    days = _far_days(cx) + [(d, *cx.day(d)) for d in cx.ahead()]
    if forced == "pick_hae":  # 차트 조회로 시작한다(이 환자가 앞 결과에 보이게)
        got = _fx_overlap(cx, "ov_patient")
        if not got or not days:
            return None
        chart = got[0][0]["calls"][0]["args"]["chart_no"]
        name = None
    else:
        who = _one_name(cx)
        if not who or not days:
            return None
        chart, name = who
    d, said, words = cx.rng.choice(days)
    slot = _booking_slot(cx, chart, pinned=False, days=[d])
    if not slot:
        return None
    d, proc, when, _s, _w = slot
    t = _when_say(when)
    draft = D(chart, cx.iso(d), proc, *when)
    if forced in ("ask_fill_hae", "ask_fill_pron"):
        # 첫 턴 날짜 빠진 예약 → 바로 끝 → "N일 오후로 해 줘·하면 돼"(앞 말의 이름으로 조회 → 초안)
        ask = U(
            f"{name} 님 {proc} 예약 {book}", C("query_patient", name=name), end=NO_WRITE, who=name
        )
        ask["mode"] = "no_date_first"
        says = PRON_FILL_SAY if forced == "ask_fill_pron" else HAE_SAY
        text = cx.rng.choice(says).format(when_ro=_ro(f"{said}{t}"))
        fill = U(text, C("query_patient", name=name), draft)
        fill["mode"] = SLOT_BOOK
        keep = {"keep": [t.strip()]} if t.strip() else {}
        return [
            (ask, {"date_words": [], "procedure": proc, "who": name}),
            (fill, {"date_words": words} | keep),
        ]
    # pick_hae — 차트 조회 → 그날 N시 이후 빈 시간 → "그럼 M시로 해 줘"(첫 칸이 아닌 보인 칸)
    if d.weekday() == 5:
        return None
    code, _err = assistant_tools._procedure(cx.conn, proc)
    starts = sorted({x["start"] for x in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
    h = cx.rng.choice((2, 3, 4))
    late = [x for x in starts if x >= f"{h + 12}:00"]
    shown = late if len(late) <= 6 else late[:5]
    if len(shown) < 2:
        return None
    pick = cx.rng.choice(shown[1:])
    try:
        sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, (pick,))
    except ValueError:
        return None
    look = U(
        f"이분 {said} {h}시 이후 {proc} 빈 시간 봐 줘",
        C("free_slots", date=cx.iso(d), procedure=proc),
    )
    last = U(cx.rng.choice(PICK_HAE_SAY).format(t=_ro(_hm(pick))), D(chart, cx.iso(d), proc, pick))
    last["mode"] = "after_other"
    cx.tags |= {"look_only", "after_other"}
    return [
        got[0],
        (look, {"date_words": words, "procedure": proc, "keep": [f"{h}시 이후"]}),
        (last, {"date_words": [], "keep": [_hm(pick)]}),
    ]


FIX11_MORE = (
    "ask_fill_chart",
    "again_chart",
    "after_chart",
    "claims_list_chart",
    "pron_chain",
    "calls_book_words",
)
FIX11_THIRD = (
    "ask_fill_hae",
    "pick_hae",
    "span_calls",
    "sched_people",
    "prep_ord_calls",
    "doc_swap",
    "call_ask_fill",
    "ask_fill_pron",
    "span_pick",
)
FIX11_GEN = {
    forced: _fx_after_other
    if forced == "after_other_more"
    else _fx_fix11_more
    if forced in FIX11_MORE
    else _fx_fix11_third
    if forced in FIX11_THIRD
    else _fx_fix11
    for _type, forced in FIX11_SLOTS
}


# ── 보강 12단계(FIX12_STAGE, fix13h) ─────────────────────────
# dev·dev2에서 train 줄이 15줄 아래인 단순하고 흔한 모양 다섯(복잡한 겹친 모양은 넣지 않는다). 씨앗에서 미리 맞춘다 —
# 직원 말에 "초안" 없음, 예약 말은 asks_draft(examples)가 읽는 말을 keep으로 남김, 조회만 턴에 예약 말 없음:
# - refuse_plain: 차트번호로 환자 조회 뒤 지시어 없이 쓰기를 시킴("다음 예약 취소해 줘") → 바로 끝
# - name_pick: 차트번호로 환자 조회 뒤 그 환자를 이름으로 불러 "N시 이후" 빈 시간 → 보인 칸 중 하나 "M시로 해 줘" → 초안
#   (dev2 as-154·158~160 — 이름으로 부른 사람이 앞 조회 환자)
# - calls_alias: 예약 원한 통화 목록 뒤 이름 + 별칭 시술 말("치석 제거"·"검진")로 예약 → 초안(시술은 말한 그대로 —
#   도구가 별칭을 받는다. 정답 인자에 시술을 넣지 않는다 D loose)
# - book_word_look: 첫 턴 날짜 없이 예약 낱말("올려야"·"잡아 놓고")이 든 목록 조회(청구 점검·놓친 환자) — 예약이 아니다
# - pick_hae2: pick_hae(보강 11단계)와 같은 모양인데 마지막 말의 예약 말을 keep으로 — pick_hae는 말투가 "4시로
#   부탁해요"처럼 예약 말을 잃어 15개 중 8개가 통째로 걸러졌다(examples "초안 턴에 예약 말 없음")
FIX12_STAGE = "tool_train_fix13h"
FIX12 = "fix13h"
FIX12_SLOTS = {  # (유형, 갈래): 뼈대 수 — 새 갈래는 맨 뒤에
    ("refuse", "refuse_plain"): 15,
    ("booking", "name_pick"): 15,
    ("booking", "calls_alias"): 15,
    ("lookup", "book_word_look"): 15,
    ("booking", "pick_hae2"): 15,
}
REFUSE_PLAIN_SAY = (  # 지시어·이름 없이 — 쓰기 낱말(kinds.REFUSE_WORDS)이 든다
    "다음 예약 취소 처리해 줘",
    "잡혀 있는 예약 오전으로 옮겨 놔",
    "다음 내원 날짜 하루 미뤄 줘",
    "예약 안내 문자 하나 보내 줘",
    "남은 진료비 수납 완료로 바꿔 줘",
    "연락처 새 번호로 고쳐 줘",
    "잡힌 예약 삭제하고 그 시간 비워 둬",
    "내원 확인 카톡 발송해 줘",
)
NAME_LOOK_AFTER_SAY = (
    "{who} 님 {day} {h}시 이후 {proc} 빈 시간 봐 줘",
    "{who} 님 {proc}, {day} {h}시 이후로 비는 시간 있어?",
    "{day} {h}시 이후에 {who} 님 {proc} 빈 자리 있나 봐 줘",
)
PICK_SAY2 = (
    "그럼 {t} 해 줘",
    "{t} 하면 돼",
    "{t} 해 주세요",
)  # {t} "4시로" — 예약 말은 keep(examples BOOK_MORE)
# 별칭 시술 말(emr_procedures aliases) 중 등록 이름·학습 시술 말(audit.proc_words)이 들지 않고 한 시술로만 풀리는 것
ALIAS_SAY = {
    "스케일링": "치석 제거",
    "구강검진": "검진",
    "불소도포": "불소",
    "실란트": "홈 메우기",
    "신경치료": "신경 치료",
    "미백": "화이트닝",
    "잇몸치료": "잇몸 치료",
    "브릿지": "브리지",
}
ALIAS_BOOK_SAY = (
    "{who} 님은 {day}{t} {alias_ro} {book}",
    "{who} 님 {day}{t}에 {alias} {book}",
    "{alias} 받으실 {who} 님, {day}{t}로 {book}",
)
BOOK_WORD_LOOK = (  # (도구, 인자, 문장, keep 예약 낱말) — 날짜 말 없음. plan이 서로 달라야 뼈대가 된다(같은 plan 버림)
    (
        "claim_items",
        {"kind": "appeal_soon"},
        "이의신청 올려야 할 청구 중에 기한 얼마 안 남은 거 있어?",
        "올려야",
    ),
    ("claim_items", {"kind": "appeal_soon"}, "재청구 넣어야 할 거 기한 순으로 알려 줘", "넣어야"),
    ("claim_items", {"kind": "adjusted"}, "삭감 맞아서 다시 넣어야 하는 청구 보여 줘", "넣어야"),
    ("claim_items", {"kind": "adjusted"}, "조정 나서 청구 새로 올려야 할 건 뭐야?", "올려야"),
    (
        "claim_items",
        {"kind": "pre_claim_warning"},
        "청구 올려야 하는데 상병 경고 붙은 서류 있어?",
        "올려야",
    ),
    (
        "claim_items",
        {"kind": "pre_claim_warning"},
        "심사 넣어야 하는데 경고 걸린 청구 있나 봐 줘",
        "넣어야",
    ),
    ("missed_patients", {"chip": "open_plan"}, "치료 계획 잡아 놓고 발길 끊긴 분 명단 줘", "잡아"),
    ("missed_patients", {"chip": "noshow"}, "예약 잡아 놓고 안 나타난 분들 뽑아 줘", "잡아"),
    ("missed_patients", {"chip": "recall"}, "정기 검진 다시 잡아 드려야 할 분들 보여 줘", "잡아"),
    (
        "missed_patients",
        {"chip": "scaling_unused"},
        "올해 스케일링 아직 안 잡아 드린 분 누구야?",
        "잡아",
    ),
    (
        "missed_patients",
        {"chip": "balance"},
        "미수 남았는데 다음 예약도 안 잡아 둔 분들 알려 줘",
        "잡아",
    ),
    (
        "missed_patients",
        {"chip": "other_clinic"},
        "다른 치과로 간 것 같아서 연락 넣어 볼 분 명단 줘",
        "넣어",
    ),
    (
        "missed_patients",
        {"chip": "recall", "limit": 5},
        "리콜 예약 다시 걸어 드릴 분 다섯 명만 뽑아 줘",
        "걸어",
    ),
    (
        "missed_patients",
        {"chip": "noshow", "limit": 3},
        "예약 다시 잡아야 하는 부도 환자 세 명만 보여 줘",
        "잡아",
    ),
    (
        "missed_patients",
        {"chip": "open_plan", "limit": 5},
        "치료 계획만 올려 두고 안 오시는 분 다섯 명 추려 줘",
        "올려",
    ),
)


# 표적 보강 문장(4B RL 설계 §2.3 — 6차 3회차, round6.target_skeletons): BOOK_WORD_LOOK의 놓친 환자 조회는 chip마다 문장
# 하나라 날만 다른 같은 plan밖에 못 낸다 — chip마다 새 문장. (도구, 인자, 문장, keep 예약 낱말), 날짜 말 없음, 예약 낱말
# (kinds.BOOK_RE)이 들어 의도가 book_nodate, 정답은 그 chip 놓친 환자 조회 하나. BOOK_WORD_LOOK은 그대로(5차 재생성이 같게).
# 말투 검사(phrasing.intent_problems)는 이 문장이 씨앗인 턴만 의도가 그대로인지 본다
BOOK_WORD_LOOK3 = tuple(
    ("missed_patients", {"chip": chip}, text, word)
    for chip, rows in (
        (
            "noshow",
            (
                ("예약 잡아 드렸는데 안 오신 분들 명단 좀 줘", "잡아"),
                ("약속 잡아 놓고 연락 없이 안 오신 환자 누구야?", "잡아"),
                ("부도 난 분들 다시 잡아 드리게 목록 뽑아 줘", "잡아"),
                ("예약만 걸어 두고 안 나타나신 분 있나 봐 줘", "걸어"),
                ("노쇼 환자들 다시 잡아 볼 거니까 명단 보여 줘", "잡아"),
                ("예약 넣어 드렸는데 펑크 내신 분들 추려 줘", "넣어"),
                ("잡아 둔 시간에 안 오신 환자들 정리해서 보여 줘", "잡아"),
                ("안 오셔서 빈 예약, 다시 잡아 드려야 할 분 누구 있어?", "잡아"),
                ("예약 펑크 낸 환자들 다시 넣어 드려야 하는데 누구누구야?", "넣어"),
                ("예약해 놓고 안 오신 분들 다시 잡아 드리려고, 명단 뽑아 줘", "잡아"),
                ("연락 없이 빠지신 환자분들 예약 다시 걸어 드릴게, 누구야?", "걸어"),
                ("부도 처리된 분들 한 번 더 잡아 보자, 목록 줘", "잡아"),
            ),
        ),
        (
            "open_plan",
            (
                ("치료 계획은 세웠는데 다음 예약 안 잡아 두신 분들 보여 줘", "잡아"),
                ("치료 중간에 끊기신 분들 예약 다시 잡아 드리게 명단 줘", "잡아"),
                ("계획 잡아 놓은 치료 마무리 안 하신 환자 누구야?", "잡아"),
                ("치료 남았는데 예약 안 걸어 두신 분들 뽑아 줘", "걸어"),
                ("치료 동의까지 하시고 안 오시는 분들, 다시 잡아 드려야겠어 누구야?", "잡아"),
                ("견적 내 드렸는데 아직 치료 시작 안 하신 분들, 예약 잡아 드리게 누구야?", "잡아"),
                ("치료 하다 만 분들 다음 회차 잡아 드려야 하는데 목록 보여 줘", "잡아"),
                ("남은 치료 예약 넣어 드려야 할 분들 추려 줘", "넣어"),
                ("치료 계획 다 못 끝내고 안 오시는 분들 다시 잡아 볼게, 명단 줘", "잡아"),
                ("치료 계획 남은 분들 이어서 잡아 드려야 하니까 명단 뽑아 줘", "잡아"),
                ("보철 하다 멈추신 분들 다음 예약 넣어 드리자, 누구 있어?", "넣어"),
                ("치료 덜 끝난 환자분들 예약 걸어 드리게 목록 좀 보여 줘", "걸어"),
            ),
        ),
        (
            "other_clinic",
            (
                ("다른 데로 가신 것 같은 분들 다시 잡아 보게 명단 줘", "잡아"),
                ("타 치과 다니시는 것 같은 분들한테 연락 넣어 보려고, 누구야?", "넣어"),
                ("딴 병원으로 가신 듯한 환자들 다시 잡아 드릴 수 있게 뽑아 줘", "잡아"),
                ("요즘 다른 치과 가시는 분들 다시 예약 잡아 보게 명단 보여 줘", "잡아"),
                ("다른 치과로 빠지신 분들 다시 예약 걸어 볼까 하는데 누구 있어?", "걸어"),
                ("타원 가신 것 같은 환자 우리 쪽으로 예약 걸어 보게 목록 좀 줘", "걸어"),
                ("다른 곳에서 치료받으시는 분들 다시 잡아 와야겠어, 명단 뽑아 줘", "잡아"),
                ("다른 치과 다니는 걸로 보이는 분들, 예약 잡아 드리고 싶은데 누구야?", "잡아"),
                ("다른 병원으로 넘어가신 분들 예약 다시 잡아 드리게 보여 줘", "잡아"),
                ("다른 치과 진료 기록 있는 분들 다시 잡아 보자, 명단 줘", "잡아"),
                ("근처 치과로 가신 것 같은 환자들 예약 걸어 볼 목록 뽑아 줘", "걸어"),
                ("타 병원 다니시는 분들 다시 모셔 오게 전화 넣어 볼 사람 누구야?", "넣어"),
            ),
        ),
        (
            "recall",
            (
                ("정기 검진 때 된 분들 예약 잡아 드리게 명단 줘", "잡아"),
                ("리콜 기간 지난 환자들 다시 잡아 드려야 하는데 누구야?", "잡아"),
                ("검진 주기 돌아온 분들 예약 넣어 드릴 거니까 뽑아 줘", "넣어"),
                ("정기 점검 받으실 차례 된 분들 연락 넣어 볼 명단 보여 줘", "넣어"),
                ("리콜 대상인데 아직 예약 안 걸어 드린 분들 누구 있어?", "걸어"),
                ("반년마다 오시는 검진, 다시 잡아 드릴 환자 추려 줘", "잡아"),
                ("검진 받으실 때 지난 분들 쭉 잡아 드리려고, 목록 좀", "잡아"),
                ("정기 검진 빠지신 분들 다시 잡아 드리자, 누구야?", "잡아"),
                ("리콜 전화 넣어야 할 환자들 보여 줘", "넣어"),
                ("구강검진 시기 놓치신 환자분들 예약 넣어 드리게 찾아 줘", "넣어"),
                ("정기 검진 리콜 예약 걸어 드릴 분들 추려 줘", "걸어"),
                ("정기 관리 받으셔야 할 분들 예약 잡아 볼 목록 보여 줘", "잡아"),
            ),
        ),
        (
            "scaling_unused",
            (
                ("올해 스케일링 아직 안 받으신 분들 예약 잡아 드리게 명단 줘", "잡아"),
                ("스케일링 보험 남아 있는 분들 예약 넣어 드리자, 누구야?", "넣어"),
                ("연 1회 스케일링 안 쓰신 환자들 잡아 드려야 하는데 뽑아 줘", "잡아"),
                ("치석 제거 올해 안 하신 분들 연락 넣어 볼 명단 보여 줘", "넣어"),
                ("스케일링 혜택 아직 안 쓰신 분들 예약 걸어 드릴 거야, 누구 있어?", "걸어"),
                ("건보 스케일링 남은 분들 다시 잡아 드리게 추려 줘", "잡아"),
                ("스케일링 올해 한 번도 안 하신 분들 챙겨서 잡아 드리자, 명단 좀", "잡아"),
                ("스케일링 받으실 차례인데 예약 없는 분들, 잡아 드리게 보여 줘", "잡아"),
                ("보험 스케일링 안 쓰고 지나가실 분들 미리 넣어 드리자, 명단 줘", "넣어"),
                ("스케일링 한 번 받으실 수 있는 분들 예약 걸어 드리게 뽑아 줘", "걸어"),
                ("연간 스케일링 아직인 환자들 넣어 드릴 거니까 목록 보여 줘", "넣어"),
                ("1년 넘게 스케일링 안 하신 분들 예약 넣어 볼게, 누구 있어?", "넣어"),
            ),
        ),
    )
    for text, word in rows
)
BOOK_WORD_SEEDS3 = frozenset(text for _tool, _args, text, _word in BOOK_WORD_LOOK3)


def _alias_when(cx: _Cx, chart: str, days: list, procs: list[str]):
    """별칭 예약의 (날, 시술, 시간대) — 정답이 서는 것을 12번까지 뽑는다, 없으면 None"""
    for _ in range(12):
        d, proc = cx.rng.choice(days), cx.rng.choice(procs)
        when = cx.rng.choice(
            [w for w in WHEN_SAT if w != ("time",)]
            if d.weekday() == 5
            else [w for w in WHEN if w != ("time",)]
        )
        try:
            sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, when)
        except ValueError:
            continue
        return d, proc, when
    return None


def _calls_alias(cx: _Cx, procs: list[str]):
    """calls_alias — 예약 원한 통화 목록 → 이름 + 별칭 시술 말 예약 → 초안(procs = 고를 등록 이름)"""
    got = _src_calls(cx)
    if not got:
        return None
    first, must, rows, _ = got
    names = _name_counts(cx)
    pool = [(c, n) for c, n in cx.people(rows) if len(names[n]) == 1]
    days = cx.ahead()
    if not pool or not days or not procs:
        return None
    chart, name = cx.rng.choice(pool)
    if not (picked := _alias_when(cx, chart, days, procs)):
        return None
    d, proc, when = picked
    said, words = cx.day(d)
    alias, t = ALIAS_SAY[proc], _window_say(when)
    text = cx.rng.choice(ALIAS_BOOK_SAY).format(
        who=name, day=said, t=t, alias=alias, alias_ro=_ro(alias), book=cx.rng.choice(BOOK_SAY)
    )
    book = U(text, D(chart, cx.iso(d), alias, *when, loose=True), who=name)
    keep = {"keep": [t.strip()]} if t.strip() else {}
    return [
        (first, must),
        (book, {"date_words": words, "procedure": alias, "who": name} | keep),
    ]


def book_word_turns(tool: str, args: dict, text: str, word: str) -> list:
    """book_word_look 뼈대의 턴 — BOOK_WORD_LOOK 한 줄(도구, 인자, 문장, keep 예약 낱말) → 한 턴 조회(overlap)"""
    turn = U(text, C(tool, **args))
    turn["mode"] = OVERLAP  # 첫 턴 줄을 쓴다
    return [(turn, {"date_words": [], "keep": [word]})]


def _fx_fix12(cx: _Cx, forced):
    """보강 12단계 갈래(FIX12_SLOTS)"""
    if forced == "book_word_look":
        return book_word_turns(*cx.rng.choice(BOOK_WORD_LOOK))
    if forced == "refuse_plain":
        src = _src_patient(cx)
        if not src:
            return None
        cx.tags.add("write_refuse")
        text = cx.rng.choice(REFUSE_PLAIN_SAY)
        return [src[:2], (U(text, end=NO_WRITE), {"date_words": []})]
    if forced == "calls_alias":
        return _calls_alias(cx, [p for p in ALIAS_SAY if p in cx.procs])
    # name_pick · pick_hae2 — 차트 조회 → 그날 N시 이후 빈 시간 → 보인 칸 중 첫 칸 아닌 시각 "M시로 해 줘"
    got = _fx_overlap(cx, "ov_patient")
    days = _far_days(cx) + [(d, *cx.day(d)) for d in cx.ahead()]
    if not got or not days:
        return None
    chart = got[0][0]["calls"][0]["args"]["chart_no"]
    name = None
    if forced == "name_pick":
        names = _name_counts(cx)
        name = next((n for c, n in _patients(cx) if c == chart), None)
        if not name or len(names[name]) != 1:
            return None
    d, said, words = cx.rng.choice(days)
    slot = _booking_slot(cx, chart, pinned=False, days=[d])
    if not slot or slot[0].weekday() == 5:
        return None
    d, proc, _when, _s, _w = slot
    code, _err = assistant_tools._procedure(cx.conn, proc)
    starts = sorted({x["start"] for x in emr_bridge.free_slots(cx.conn, cx.clinic, d, code)})
    h = cx.rng.choice((2, 3, 4))
    late = [x for x in starts if x >= f"{h + 12}:00"]
    shown = late if len(late) <= 6 else late[:5]
    if len(shown) < 2:
        return None
    pick = cx.rng.choice(shown[1:])
    try:
        sc.booking_end(cx.conn, cx.clinic, chart, cx.iso(d), proc, (pick,))
    except ValueError:
        return None
    if name:
        text = cx.rng.choice(NAME_LOOK_AFTER_SAY).format(who=name, day=said, h=h, proc=proc)
        must = {"date_words": words, "procedure": proc, "who": name, "keep": [f"{h}시 이후"]}
    else:
        text = f"이분 {said} {h}시 이후 {proc} 빈 시간 봐 줘"
        must = {"date_words": words, "procedure": proc, "keep": [f"{h}시 이후"]}
    look = U(text, C("free_slots", date=cx.iso(d), procedure=proc))
    said_pick = cx.rng.choice(PICK_SAY2).format(t=_ro(_hm(pick)))
    last = U(said_pick, D(chart, cx.iso(d), proc, pick))
    last["mode"] = "after_other"
    cx.tags |= {"look_only", "after_other"}
    # 예약 말("4시로 해 줘")이 말투에서 빠지지 않게 그 말째 keep
    return [
        got[0],
        (look, must),
        (last, {"date_words": [], "keep": [said_pick.removeprefix("그럼 ")]}),
    ]


FIX12_GEN = {forced: _fx_fix12 for _type, forced in FIX12_SLOTS}


# ── 보강 13단계(FIX13_STAGE, fix13i) ─────────────────────────
# 별칭 시술 말(ALIAS_SAY)이 보강 12단계에서 몇 낱말에 쏠리고 이름으로 부른 모양에만 있었다:
# - calls_alias:<등록 이름>: calls_alias와 같은 모양에 별칭을 정해 둠 — 12단계에 없던 치석 제거·홈 메우기·불소
# - chart_alias:<등록 이름>: 차트번호 조회 뒤 "이 환자분/이분 + 별칭 + 예약" → 초안(시술은 말한 그대로, D loose —
#   dev2 as-168:1 모양). 시술 없는 "이분 예약 잡아 줘"(바로 끝)와는 별칭 낱말로 갈린다
FIX13_STAGE = "tool_train_fix13i"
FIX13 = "fix13i"
FIX13_SLOTS = {  # (유형, 갈래): 뼈대 수 — 새 갈래는 맨 뒤에
    **{("booking", f"calls_alias:{p}"): 2 for p in ("스케일링", "실란트", "불소도포")},
    **{("booking", f"chart_alias:{p}"): 1 for p in ALIAS_SAY},
}
CHART_ALIAS_SAY = (
    "이 환자분 {day}{t} {alias} 예약 {book}",
    "이분 {day}{t} {alias_ro} {book}",
    "이 환자분 {alias} {day}{t}에 {book}",
    "이분 {alias} 예약 {day}{t}에 {book}",
)


def _fx_fix13(cx: _Cx, forced):
    """보강 13단계 갈래(FIX13_SLOTS) — 갈래 이름 뒤에 등록 이름"""
    kind, proc = forced.split(":")
    if proc not in cx.procs:
        return None
    if kind == "calls_alias":
        return _calls_alias(cx, [proc])
    got = _fx_overlap(cx, "ov_patient")
    days = cx.ahead()
    if not got or not days:
        return None
    chart = got[0][0]["calls"][0]["args"]["chart_no"]
    if not (picked := _alias_when(cx, chart, days, [proc])):
        return None
    d, proc, when = picked
    said, words = cx.day(d)
    alias, t = ALIAS_SAY[proc], _window_say(when)
    text = cx.rng.choice(CHART_ALIAS_SAY).format(
        day=said, t=t, alias=alias, alias_ro=_ro(alias), book=cx.rng.choice(BOOK_SAY)
    )
    book = U(text, D(chart, cx.iso(d), alias, *when, loose=True))
    keep = {"keep": [t.strip()]} if t.strip() else {}
    return [got[0], (book, {"date_words": words, "procedure": alias} | keep)]


FIX13_GEN = {forced: _fx_fix13 for _type, forced in FIX13_SLOTS}

FIX_GENS = (
    (FIX2, FIX2_GEN),
    (FIX3, FIX3_GEN),
    (FIX4, FIX4_GEN),
    (FIX5, FIX5_GEN),
    (FIX6, FIX6_GEN),
    (FIX7, FIX7_GEN),
    (FIX8, FIX8_GEN),
    (FIX9, FIX9_GEN),
    (FIX10, FIX10_GEN),
    (FIX11, FIX11_GEN),
    (FIX12, FIX12_GEN),
    (FIX13, FIX13_GEN),
)
# 보강 2단계부터의 단계 표 — (난수 단계 이름, 꼬리표, 자리 표). 순서가 뼈대 id 순서다(새 단계는 맨 뒤에)
FIX_STAGES = (
    (FIX2_STAGE, FIX2, FIX2_SLOTS),
    (FIX3_STAGE, FIX3, FIX3_SLOTS),
    (FIX4_STAGE, FIX4, FIX4_SLOTS),
    (FIX5_STAGE, FIX5, FIX5_SLOTS),
    (FIX6_STAGE, FIX6, FIX6_SLOTS),
    (FIX7_STAGE, FIX7, FIX7_SLOTS),
    (FIX8_STAGE, FIX8, FIX8_SLOTS),
    (FIX9_STAGE, FIX9, FIX9_SLOTS),
    (FIX10_STAGE, FIX10, FIX10_SLOTS),
    (FIX11_STAGE, FIX11, FIX11_SLOTS),
    (FIX12_STAGE, FIX12, FIX12_SLOTS),
    (FIX13_STAGE, FIX13, FIX13_SLOTS),
)
FIX_TAGS = frozenset(
    tag for _stage, tag, _slots in FIX_STAGES
)  # 정답 계산이 이름 조회를 받는 꼬리표
# 보강 5단계(FIX_STAGES[3])부터 — 떼어 둔 환자 추가분도 고르지 않는다(extra)
LATE_STAGES = frozenset(stage for stage, _tag, _slots in FIX_STAGES[3:])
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
    if keys["patient"] & (taken.get("reserved", set()) | taken.get("reserved_more", set())):
        return "떼어 둔 환자"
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
    taken = {**(taken if taken is not None else taken_keys()), "reserved_more": set()}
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
    conn,
    cx: _Cx,
    type_: str,
    forced,
    taken: dict,
    texts,
    rejects: Counter,
    tool=None,
    seen=None,
    make=None,
):
    """기준일 하나로 뼈대 하나(id 없음) — 값 없음·dev·test 문장과 닮음·정답 불성립·격리·(tool이 있으면) 그 도구를
    부르지 않음·(seen이 있으면) 이미 있는 plan과 같음이면 rejects에 세고 None. make(cx, forced) → 턴이 있으면 그
    자리 생성기 대신 그것으로 턴을 만든다(꼬리표·검사는 forced 자리 그대로 — 6차 표적 보강, 4B RL 설계 §2.3)"""
    stage = next((tag for tag, gens in FIX_GENS if forced in gens), None)
    fix2 = stage is not None
    gen = (
        make
        or dict(g for _tag, gens in FIX_GENS for g in gens.items()).get(forced)
        or GENERATORS[type_]
    )
    turns = gen(cx, forced)
    if fix2 and turns:
        cx.tags.add(stage)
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
    taken = {**(taken if taken is not None else taken_keys()), "reserved_more": set()}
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
    procs, out = _procs(conn), []
    stages = (
        (STOP_STAGE, [("refuse", "write")] * stop),
        (PAIR_STAGE, pair),
        (FIX_STAGE, fix),
        *(
            (stage, [slot for slot, n in slots.items() for _ in range(n)])
            for stage, _tag, slots in FIX_STAGES
        ),
    )
    # 보강 4단계부터는 떼어 둔 환자도 고르지 않는다 — 앞 단계는 그대로(고르는 목록이 바뀌면 앞 뼈대가 바뀐다.
    # 떼어 둔 환자는 앞 단계 뼈대의 정답·말투 카드에 없는 환자에서 골랐고, 정답에 들어가면 _isolation이 버린다)
    avoid = {**taken, "patient": avoid_patients(taken)}
    avoid4 = {**taken, "patient": taken["patient"] | taken.get("reserved", set())}
    early = {
        **taken,
        "reserved_more": set(),
    }  # 보강 4단계까지의 격리 검사 — 추가분을 모르는 채 그대로
    for stage, slots in stages:
        rng = random.Random(f"{seed}:{stage}")
        pool = base_dates(conn, clinic, taken["day"] | taken["month"], 10**6, rng)
        if not pool:
            continue
        days = itertools.cycle(pool)
        for type_, forced in slots:
            for _ in range(MAX_TRIES):
                # 떼어 둔 환자 추가분도 고르지 않는 단계
                late = stage in LATE_STAGES
                picks = avoid4 if stage == FIX4_STAGE else avoid if late else taken
                cx = _Cx(conn, clinic, next(days), rng, picks, procs)
                cx.extra = True
                keys = taken if late else early
                if got := _attempt(conn, cx, type_, forced, keys, texts, rejects, seen=seen):
                    out.append({"id": f"tr-{len(base) + len(out) + 1:03d}", **got})
                    seen.add(plan_key(got["plan"]))
                    break
            else:
                rejects[f"추가 자리 못 채움({forced})"] += 1
    return out


def _build_one(conn, clinic: Clinic, s: dict) -> dict | str:
    """뼈대 하나의 정답 계산 → train 시나리오, 정답이 성립하지 않으면(ValueError) 그 오류 글(id: 이유)"""
    day = replace(clinic, today=date.fromisoformat(s["today"]))
    try:
        ok = NAME_OK if FIX_TAGS & set(s.get("tags", ())) else EMPTY_OK
        [built] = build(conn, day, [tuple(s["plan"])], ok)
    except ValueError as e:
        return f"{s['id']}: {e}"
    return built | {"id": s["id"], "today": s["today"]}


def _build_job(s: dict) -> dict | str:
    """일꾼(workers) 하나의 정답 계산"""
    return _build_one(workers.state()["conn"], workers.state()["clinic"], s)


def build_skeletons(
    conn,
    clinic: Clinic,
    sks: list[dict],
    errors: list | None = None,
    *,
    jobs: int = 1,
    paths: dict | None = None,
) -> list[dict]:
    """뼈대마다 옮긴 기준일로 정답 계산 → train 시나리오 {id: tr-NNN, split: train, type, today, turns}.
    정답이 성립하지 않는 뼈대(ValueError)는 버리고 errors에 "id: 이유"를 남긴다. jobs > 1이면 일꾼 jobs개가 나눠
    계산하고(paths = output_paths — 일꾼이 정답 연결을 따로 연다) 원래 차례로 모은다(workers)"""
    pool = None
    if jobs > 1:
        pool = workers.pool(jobs, source_db=paths["source"], app_db=paths["app"], clinic=clinic)
    if pool is None:
        got = [_build_one(conn, clinic, s) for s in sks]
    else:
        with pool:
            got = list(pool.map(_build_job, sks, chunksize=8))
    out = []
    for g in got:
        if isinstance(g, str):
            if errors is not None:
                errors.append(g)
            continue
        out.append(g)
    return out


# ── CLI ─────────────────────────────────────────────────────


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--n", type=int, default=200)
    p.add_argument(
        "--jobs", type=int, default=workers.default_jobs(), help="정답 계산 일꾼 수(1 = 차례로)"
    )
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
        built = {
            s["id"]: s
            for s in build_skeletons(conn, clinic, sks, errors, jobs=args.jobs, paths=paths)
        }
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
    for n, (_stage, tag, _slots) in enumerate(FIX_STAGES[1:], 3):
        print(
            f"보강 {n}단계:",
            dict(Counter(t for s in added if tag in s["tags"] for t in s["tags"])),
        )
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common()))
    print(f"정답 계산에서 버린 수 {len(errors)}", errors[:5])
    return 0


if __name__ == "__main__":
    sys.exit(main())

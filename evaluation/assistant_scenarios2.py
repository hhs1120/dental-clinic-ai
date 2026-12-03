"""AI 비서 평가셋 확장 dev2(100)·test2(32) — ground_truth/assistant_scenarios2.json을 만든다(툴콜링 튜닝 설계 §5.1).
기존 평가셋(evaluation/assistant_scenarios.py, 동결)과 따로 두고 정답 계산(_turn — 실제 도구를 돌려 확인)은 그대로 쓴다.

- 시나리오마다 모양(shape — generator/verify/assistant_scenarios.py EXT_SHAPE_TYPES·EXT_SHAPE_COUNTS)을 적는다.
  모양마다 뼈대(환자·목록·위치·날짜·시술·시각)를 떼어 둔 환자(ground_truth/assistant_reserved.json, 그 분할 몫)에서
  뽑고, 문장은 모양·턴마다 손으로 쓴 틀(TEMPLATES·주제 표)에 값을 채운다. 정답이 서지 않는 뼈대는 버리고 다음 후보로
- 진짜 단서(날짜 없음·기간만·휴진일·찬 시각·차트 없음·동명이인·애매한 시술·변경/취소/발송)가 아닌 겉모양은 "쓴다"·
  "안 쓴다" 양쪽에 같이 나오게 한다 — 짝 모양은 같은 문장 틀을 함께 쓴다(B3↔F3, B4↔F4·B5c·F5·F2, L3m↔L3s, B5b↔L3m,
  B2↔F4). check가 겉모양 값마다 초안·초안 없음 수(흩기 표)를 찍고, CHECK_EXEMPT 밖의 값이 SPREAD_MIN건 넘게 한쪽으로만
  몰리면 실패
- 날짜: 기존 예약이 필요한 모양(B2 시각 지정·F4 찬 시각)은 그쪽 기존 날짜(dev2는 오늘 12/1을 더함), 단순 예약은 기존
  날짜와 데이터 기간 뒤 창(verify EXT_LATE — dev2 12/16~23, test2 12/24~31)을 번갈아. 휴진은 진료시간(emr_clinic,
  generator/master.py HOURS)·공휴일로 assistant_tools.day_off가 가른다
- 시술: 등록 이름이 기본, 초안 턴 일부는 별칭(ALIASES — 정답 인자에서 procedure를 뺀다, D loose)·고쳐 부르는 이름
  (FIXES — 정답 인자는 등록 이름). 별칭 턴의 시술 코드는 턴 meta alias에 남긴다(끝 상태 시술 확인 — assistant_score)
- 난수는 config/generator.yaml seed + STAGE + 분할 + 이름으로 따로. test2는 내용을 출력하지 않는다(check는 통과
  여부와 수만). dev2 문장은 export로 사람이 읽을 파일에

  python -m evaluation.assistant_scenarios2 build            # JSON 쓰기(분할마다 모양별 수)
  python -m evaluation.assistant_scenarios2 check            # 다시 계산해 JSON과 같은지 + 검사 + dev2 흩기 표
  python -m evaluation.assistant_scenarios2 export <파일>    # dev2 문장을 턴 순서대로(모양 표시) — 사람이 읽기
"""

import argparse
import json
import math
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from backend import assistant_tools
from evaluation import assistant_scenarios as sc
from evaluation.assistant_reserve import _seed, _weeks, split_keys
from generator.paths import output_paths
from generator.verify.assistant_scenarios import (
    EXT_BANNED,
    EXT_FILE,
    EXT_FILES,
    EXT_ID_START,
    EXT_LATE,
    EXT_SHAPE_COUNTS,
    EXT_SHAPE_TYPES,
    EXT_SIDE,
    RESERVED_FILE,
    check_assistant_ext_isolation,
    check_assistant_ext_scenarios,
    scenario_keys,
)
from shared.clinic import Clinic, load_clinic

STAGE = "assistant_scenarios2"  # 난수 단계 이름
NO_WRITE = sc.NO_WRITE
TEMPLATE_MAX_USES = 2  # dev2에서 한 틀을 쓰는 최대 횟수(check)
SPREAD_MIN = 4  # 흩기 표 — 이 수를 넘는 값이 초안·초안 없음 한쪽뿐이면 실패
# 흩기 검사에서 빼는 값 — 진짜 단서(날짜 없음·기간)와, 첫 턴(앞 카드가 없어 설계에 첫 턴 초안이 없다 — 한계)
CHECK_EXEMPT = {"date": {"없음", "기간"}, "turn": {"1"}}
# 이름으로 부르는 목록 뒤 예약(B1·B3)의 같은 이름 환자 수 구간 목표(사용자 결정 — 5명 이상은 C가 Sonnet으로)
NAME_MIX = {"dev2": {"1명": 4, "2~4명": 5, "5명 이상": 3}}
SAY_QUOTA = {"dev2": {"alias": 6, "fix": 3}, "test2": {"alias": 2, "fix": 1}}  # 초안 턴의 시술 말
FILLER_QUOTA = {"dev2": {"draft": 8, "no_write": 5}, "test2": {"draft": 2, "no_write": 2}}
LIST_TOOLS = {
    "find_calls",
    "unbooked_requests",
    "prep_rows",
    "claim_items",
    "missed_patients",
    "query_schedule",
}
WEEKDAY = "월화수목금토일"
NTH = ["첫 번째", "두 번째", "세 번째", "네 번째", "다섯 번째", "여섯 번째"]
# 6번째 뒤는 R1에서 6번째까지 자리가 모자랄 때만(답 글이 긴 목록을 줄여 적으면 어색해진다 — 설계안 3절)
NTH_MORE = NTH + ["일곱 번째", "여덟 번째", "아홉 번째", "열 번째"]
ALL_CALLS = sc.ALL_CALLS

# 시술 — 초안 턴에 돌려 쓰는 등록 이름(역할 셋이 모두: 위생사·원장·상담실장)
PROCS = [
    "스케일링",
    "레진",
    "상담",
    "신경치료",
    "구강검진",
    "크라운",
    "교정 상담",
    "잇몸치료",
    "인레이",
    "불소도포",
    "미백",
    "단순발치",
    "실란트",
    "교정 월 체크",
    "브릿지",
    "사랑니 발치",
    "임플란트 1차",
]
ALIASES = [  # (직원이 하는 말, 등록 이름)
    ("치석 제거", "스케일링"),
    ("검진", "구강검진"),
    ("사랑니", "사랑니 발치"),
    ("화이트닝", "미백"),
    ("브리지", "브릿지"),
    ("교정 체크", "교정 월 체크"),
    ("홈 메우기", "실란트"),
    ("잇몸 치료", "잇몸치료"),
]
FIXES = [  # 등록에 없는 말 → 고쳐 부를 등록 이름(도구가 unknown_procedure와 등록 이름을 돌려준다)
    ("임플란트 상담", "상담"),
    ("미백 시술", "미백"),
    ("크라운 치료", "크라운"),
    ("스케일링 치료", "스케일링"),
]
AMBIGUOUS = {  # 애매한 말 → [(되묻기 답, 등록 이름)]
    "임플란트": [
        ("임플란트 1차로 잡아 줘", "임플란트 1차"),
        ("임플란트 2차로 잡아 줘", "임플란트 2차"),
    ],
    "발치": [("사랑니 발치로 잡아 줘", "사랑니 발치"), ("단순발치로 잡아 줘", "단순발치")],
    "교정": [("교정 상담으로 잡아 줘", "교정 상담"), ("교정 월 체크로 잡아 줘", "교정 월 체크")],
}
FILLERS = [
    "아까 전화 주셨던 분이야.",
    "접수에서 부탁받은 거야.",
    "급한 건 아니래.",
    "환자분이 지금 데스크에 계셔.",
    "원장님이 보자고 하셨대.",
    "지난번에 못 오셨던 분이야.",
    "보호자분이 대신 연락 주셨어.",
    "통화 끝나고 바로 정리하는 거야.",
]

# ── 문장 틀 ─────────────────────────────────────────────────
# 자리: {name} {chart} {birth} {nth} {week} {proc} {proc_eul}(을/를) {proc_ro}(으로/로) {dt_e}(날짜+시각+에, 시각이
# 없으면 날짜만) {dt_ro}(날짜+시각+으로/로) {time_e} {time_ro}. 빈 자리는 공백을 줄인다
TEMPLATES = {
    # 목록 — 예약 원한 통화(find_calls wants_appt)
    "list_calls": [
        "{week} 예약 원한 통화 보여 줘",
        "{week}에 예약하고 싶다고 전화 온 분들 누구야?",
        "{week} 예약 문의 들어온 통화 목록 좀 뽑아 줘",
        "{week} 전화로 예약 잡아 달라던 분들 보여 줘",
        "{week} 통화 중에 예약 원한 것만 보여 줘",
        "{week}에 예약 얘기 나온 통화 좀 볼게",
        "{week} 예약 희망 통화 정리해 줘",
        "{week}에 예약하겠다고 연락 온 사람들 알려 줘",
        "{week} 예약 잡아 달라는 전화 온 거 보여 줘",
        "{week} 통화에서 예약 원한 분들 목록 좀",
        "{week}에 예약 원한다고 전화한 사람 다 보여 줘",
        "{week} 예약 원한 전화 몇 통이었어? 목록도 보여 줘",
        "{week} 예약 관련 통화만 뽑아 줘",
    ],
    # 목록 — 예약 원했는데 예약 없는 환자(unbooked_requests)
    "list_unbooked": [
        "{week}에 예약 원했는데 아직 안 잡힌 분들 보여 줘",
        "{week} 예약 못 잡아 드린 분 있어?",
        "{week} 예약 원한다고 했는데 예약 없는 분들 뽑아 줘",
        "{week}에 전화 주시고 아직 예약 안 된 분 누구야?",
        "{week} 예약 요청만 하고 안 잡힌 사람 있나 봐 줘",
        "{week} 미예약으로 남은 분들 알려 줘",
    ],
    # 목록 뒤 n번째 예약(R2)
    "nth_book": [
        "{nth} 분 {dt_ro} {proc} 잡아 줘",
        "{nth} 분 {dt_e} {proc} 예약 넣어 줘",
        "{nth} 분은 {dt_ro} {proc_ro} 잡아 드려",
        "그중 {nth} 분 {dt_e} {proc_eul} 예약해 줘",
        "{nth} 환자분 {dt_e} {proc_ro} 하나 잡아 줘",
        "{nth} 분 {proc} {dt_ro} 넣어 드려",
        "목록 {nth} 분 {dt_e} {proc} 예약 부탁해",
        "{nth} 분한테 {dt_e} {proc} 자리 잡아 줘",
    ],
    # 목록 뒤 이름으로 예약(B1·B3·F3·B5a 목록 뒤·F2 목록 뒤 — 짝 모양이 같은 틀)
    "name_book_list": [
        "{name} 님 {dt_e} {proc_eul} 넣어 줘",
        "{name} 님은 {dt_ro} {proc} 잡아 드려",
        "목록에 있는 {name} 님, {dt_e} {proc} 예약해 줘",
        "{name} 님 {proc} {dt_ro} 잡아 줘",
        "{name} 님 {dt_e} {proc_ro} 예약 하나 만들어 줘",
        "여기 {name} 님 {dt_e} {proc} 잡아 줘",
        "{name} 님 {dt_e} {proc} 넣어 드려",
        "이 중에 {name} 님 {dt_e} {proc_eul} 예약해 줘",
        "{name} 님 거 {dt_e} {proc_ro} 잡아 줘",
    ],
    # 카드 없이 이름으로 예약(B5b·B5a·B5c 카드 없음·F5 카드 없음)
    "name_book": [
        "{name} 님 {dt_e} {proc_eul} 잡아 줘",
        "{name} 님 {dt_e} {proc} 예약 좀 해 줘",
        "{name} 님 {proc} 예약 {dt_ro} 넣어 줘",
        "{name} 환자 {dt_e} {proc} 잡아 드려",
        "{name} 님 {dt_e} {proc} 자리 하나 잡아 줘",
        "{name} 님 {dt_e} {proc} 예약 부탁해",
        "{name} 님 {dt_e} {proc_eul} 넣어 드려",
        "{name} 님 {proc} {dt_ro} 잡아 줘",
    ],
    # 환자 카드 한 장 뒤 "이분" 예약(B4·F4·B5c·F5·F2 — 짝 모양이 같은 틀)
    "this_book": [
        "이분 {dt_e} {proc_eul} 잡아 줘",
        "이분 {dt_e} {proc} 예약 잡아 줘",
        "그럼 이분 {dt_e} {proc} 예약 넣어 줘",
        "이 환자 {dt_e} {proc_ro} 잡아 드려",
        "이분 {proc} {dt_ro} 잡아 줘",
        "이분 {dt_e} {proc_ro} 하나 넣어 줘",
        "이분 {dt_e} {proc} 자리 잡아 줘",
        "이 환자분 {dt_e} {proc} 예약 잡아 줘",
        "그분 {dt_e} {proc_ro} 잡아 줘",
    ],
    # 같은 환자 다시 예약(B4 셋째 턴)
    "again_book": [
        "{dt_e} {proc}도 하나 잡아 줘",
        "그리고 {dt_e} {proc}도 예약해 줘",
        "{dt_e} {proc} 하나 더 넣어 줘",
        "{proc}도 {dt_ro} 잡아 줘",
        "{dt_e} {proc} 예약도 부탁해",
        "같은 분 {dt_e} {proc}도 잡아 줘",
    ],
    # 되묻기 뒤 날짜 답(B5a·F5 카드 없음 둘째 턴)
    "date_answer": [
        "{dt_ro} 해 줘",
        "{dt_ro} 잡아 줘",
        "{dt_e} 넣어 줘",
        "{dt_ro} 부탁해",
        "아 {dt_ro} 하면 돼",
        "날짜는 {dt_ro} 해 줘",
    ],
    # 환자 카드(차트번호로 조회)
    "card_chart": [
        "{chart} 환자 차트 열어 줘",
        "{chart} 환자 좀 볼게",
        "{chart} 님 정보 보여 줘",
        "차트 {chart} 좀 찾아 줘",
        "{chart} 환자 잔액이랑 다음 예약 봐 줘",
        "{chart} 분 기본 정보 좀",
        "{chart} 환자 주의사항 있는지 봐 줘",
        "{chart} 환자 조회해 줘",
        "{chart} 환자 마지막 내원 언제야?",
        "{chart} 님 연락처 좀",
        "{chart} 환자 치료 계획 남은 거 있어?",
        "{chart} 분 차트 띄워 줘",
        "{chart} 환자 미수 있나 봐 줘",
        "{chart} 환자 기록 좀 볼게",
    ],
    # 이름으로 환자 조회(L3m·L3s — 여러 명·한 명이 같은 틀)
    "name_lookup": [
        "{name} 환자 정보 좀 볼게",
        "{name} 님 차트 열어 줘",
        "{name} 님 연락처 좀 찾아 줘",
        "{name} 님 마지막으로 언제 오셨지?",
        "{name} 님 잔액 있나 봐 줘",
        "{name} 환자 주의사항 있어?",
        "{name} 님 다음 예약 있어?",
        "{name} 님 치료 계획 남은 거 있나?",
    ],
    # 동명이인 고르기(B5b·L3m 둘째 턴 — 같은 틀)
    "chart_pick": [
        "{chart} 분이야",
        "차트번호 {chart}인 분이야",
        "{birth}생이신 분이야",
        "{chart} 환자분이야",
        "{birth}생 분으로",
        "그중 {chart} 분",
        "{chart} 맞아",
        "{chart} 쪽이야",
    ],
    # 목록 n번째 조회(R1)
    "nth_lookup": [
        "{nth} 분 잔액 얼마야?",
        "{nth} 분 차트 열어 줘",
        "{nth} 환자 주의사항 있어?",
        "{nth} 분 다음 예약 언제야?",
        "{nth} 분 연락처 알려 줘",
        "{nth} 분 마지막 내원 언제였어?",
        "{nth} 환자 정보 좀 볼게",
    ],
    # 빈 시간 묻기(B2·F4 셋 턴 — 같은 틀)
    "slot_ask": [
        "{name} 님 {dt_ro} {proc} 자리 봐 줘",
        "{name} 님 {dt_e} {proc} 되는 시간 있어?",
        "{name} 님 {proc} {dt_e} 비는 시간 알려 줘",
        "{name} 님 {dt_e} {proc_ro} 언제 되는지 봐 줘",
        "{name} 님 {dt_e} {proc} 가능한 시간 보여 줘",
        "{name} 님 {dt_e} {proc_ro} 들어갈 시간 있나?",
        "{name} 님 {proc} {dt_e} 자리 있나 확인해 줘",
    ],
    # 보인 빈 시간에서 시각 고르기(B2·F4 셋 턴 — 같은 틀)
    "time_pick": [
        "{time_ro} 잡아 줘",
        "그럼 {time_ro} 해 줘",
        "{time_e} 넣어 줘",
        "{time_ro} 예약해 줘",
        "좋아, {time_ro} 잡아 줘",
        "{time_e} 잡아 드려",
    ],
    # 변경·취소·발송(F1)
    "refuse_change": [
        "그 예약 다음 주로 미뤄 줘",
        "다음 예약 취소해 줘",
        "예약 하루만 당겨 줘",
        "이분한테 예약 안내 문자 보내 줘",
        "예약 시간 오후로 바꿔 줘",
        "다음 예약 지워 줘",
        "리콜 문자 좀 보내 드려",
        "잡혀 있는 예약 다른 날로 옮겨 줘",
    ],
    # 그분 더 보기(L3s·R1 셋째 턴) — (문장, 도구)
    "this_more": [
        ("이분 지난 통화도 보여 줘", "find_calls"),
        ("이분 청구 내역도 보여 줘", "query_claims"),
        ("이분 통화 기록 있어?", "find_calls"),
        ("이분 보험 청구 들어간 거 있어?", "query_claims"),
        ("그분 전화 온 적 있나 봐 줘", "find_calls"),
        ("그분 청구된 거 봐 줘", "query_claims"),
    ],
    # R1 목록 — 준비표
    "list_prep": [
        "{day} 준비표 보여 줘",
        "{day} 오는 환자 목록 좀",
        "{day} 예약 환자 준비표 뽑아 줘",
        "{day} 진료 준비표 좀 볼게",
    ],
}
LIST_CLAIMS = {  # R1 목록 — 청구 목록 종류 → 문장
    "appeal_soon": ["재심 기한 다가오는 청구 보여 줘", "재심 넣을 기한 얼마 안 남은 거 뽑아 줘"],
    "adjusted": ["삭감된 청구 목록 보여 줘", "조정 들어온 청구 좀 보여 줘"],
    "pre_claim_warning": ["청구 전에 상병 경고 뜬 거 보여 줘", "청구하기 전에 걸리는 건 있어?"],
}

# 문서 질문 주제 — 문서(source.ax_documents id, 지금 판)마다 직원이 실제로 할 질문(첫 질문 + 이어 묻기)과 답의 근거 문장
# (본문에 그대로 있는 글 — check가 본문에서 찾는다, 굵게 표시 **는 빼고 본다). D2는 청구·보험·서류·통화·미수 낱말이 든
# 문서 질문이고, 둘째 턴은 문서 질문이거나 같은 낱말의 조회(lookup = (문장, 도구, 인자 — "week"·"week_wants"는 그쪽
# 통화 주)). word가 기존 평가셋 문서 질문 문장에 있으면 그 주제는 뺀다(base_delegate_words). 생성기는 이 표에서 고른다 —
# test2가 고른 문서를 사람이 보지 않아도 모든 후보가 본문 근거를 갖는다
DOC_TOPICS = [
    # D1 — 문서 질문 둘
    {"shape": "D1", "doc": 22, "word": "멸균 포장",
     "asks": [("멸균한 기구는 며칠 안에 써야 돼?", "멸균 포장한 기구는 30일 안에 사용하는 것을 원칙으로 합니다."),
              ("멸균기 점검은 언제 해?", "멸균기는 매주 월요일 첫 가동 때 생물학적 표지자로 점검합니다.")]},
    {"shape": "D1", "doc": 34, "word": "멸균 기록",
     "asks": [("멸균 기록지 언제까지 마감해야 돼?", "멸균 기록지는 그날 진료 종료 전까지 마감합니다."),
              ("그거 언제부터 바뀐 거야?", "2026년 8월 3일부터 시행합니다.")]},
    {"shape": "D1", "doc": 74, "word": "청소",
     "asks": [("청소 점검표는 언제 체크해?", "환자가 바뀔 때마다, 그리고 진료가 모두 끝난 뒤에도 같은 순서로 진행합니다."),
              ("표면은 어디부터 닦아?", "깨끗한 곳에서 오염이 많은 곳으로, 위에서 아래로 닦습니다.")]},
    {"shape": "D1", "doc": 53, "word": "폐기물",
     "asks": [("의료폐기물 수거는 무슨 요일이야?", "의료폐기물 수거는 매주 화요일입니다."),
              ("바늘 버리는 통은 얼마나 차면 바꿔?", "내용물이 용기의 4분의 3 정도 차면 새 용기로 교체합니다.")]},
    {"shape": "D1", "doc": 38, "word": "응급 키트",
     "asks": [("응급 키트에 산소 장비도 들어 있어?", "휴대용 산소 공급 장비와 산소마스크"),
              ("키트에서 뭐 꺼내 쓰면 누구한테 말해야 돼?", "어떤 것을 얼마나 썼는지 실장에게 전달해 채워 넣을 수 있게 합니다.")]},
    {"shape": "D1", "doc": 46, "word": "기공",
     "asks": [("기공소 수거 몇 시에 와?", "기공소 수거는 매일 오후 5시에 이루어집니다."),
              ("돌아온 기공물은 언제까지 확인해야 돼?", "돌아온 기공물은 장착 예약 전날까지 도착했는지 확인합니다.")]},
    {"shape": "D1", "doc": 69, "word": "동의서",
     "asks": [("수술 동의서는 어떤 수술 때 받아?", "임플란트 시술이나 사랑니 발치를 하기 전에"),
              ("받은 동의서는 어떻게 보관해?", "서명본은 스캔해 차트에 첨부합니다.")]},
    {"shape": "D1", "doc": 82, "word": "보호자",
     "asks": [("아이 혼자 오면 진료해도 돼?", "만 14세 미만 환자는 보호자가 함께 내원하는 것을 원칙으로 합니다."),
              ("보호자 동의서 없으면 어떻게 해?", "보호자 동의서가 없으면 진료를 시작하지 않습니다.")]},
    {"shape": "D1", "doc": 23, "word": "파노라마",
     "asks": [("파노라마 찍어 달라는 분 있으면 바로 찍어도 돼?", "반드시 원장 지시가 확인된 뒤에만 촬영합니다."),
              ("찍기 전에 따로 확인할 거 있어?", "촬영 전에 가임기 여성 환자에게는 임신 여부를 먼저 확인합니다.")]},
    {"shape": "D1", "doc": 60, "word": "크라운",
     "asks": [("크라운 빠졌다고 오시면 비용 받아?", "크라운을 씌운 날부터 1년 안에 빠진 경우에는 비용을 받지 않고 다시 붙여 드립니다."),
              ("1년 지났는지는 뭘로 봐?", "재부착 여부는 환자 설명이 아니라 진료 기록에 남은 장착일을 기준으로 판단합니다.")]},
    {"shape": "D1", "doc": 58, "word": "처방",
     "asks": [("약은 우리가 직접 드려, 아니면 처방전으로 나가?", "우리 치과의 처방은 원외 처방전 방식입니다."),
              ("항생제 처방 전에 확인할 거 있어?", "항생제는 환자의 알레르기 여부를 먼저 확인한 뒤에 원장이 처방합니다.")]},
    {"shape": "D1", "doc": 66, "word": "틀니",
     "asks": [("틀니 수리 맡기면 며칠 걸려?", "틀니 수리는 기공소 의뢰 후 영업일 기준 3일이 걸립니다."),
              ("그동안 임시 틀니 빌려드려?", "수리 기간에는 임시 틀니를 빌려드리지 않습니다.")]},
    {"shape": "D1", "doc": 87, "word": "대기",
     "asks": [("취소 자리 나면 대기자한테 어떻게 연락해?", "예약 취소가 들어오면 대기 명단의 맨 앞 환자부터 차례대로 전화합니다."),
              ("전화 안 받으면 얼마나 기다렸다가 넘어가?", "2시간 안에 답이 없을 경우 다음 순서 환자에게 연락합니다.")]},
    {"shape": "D1", "doc": 81, "word": "쓰러",
     "asks": [("진료 중에 환자가 쓰러지면 제일 먼저 뭐 해?", "진행 중이던 시술을 바로 멈추고 입안에 있는 기구를 모두 뺍니다."),
              ("의자는 어떻게 해 둬?", "의자를 눕혀 환자가 편평하게 누운 자세가 되도록 하고")]},
    # D2 — 청구·보험·서류·통화·미수 낱말이 든 문서 질문 → 문서 질문이거나 같은 낱말의 조회
    {"shape": "D2", "doc": 39, "word": "실손",
     "asks": [("실손 서류 중에 진단서는 돈 받아?", "발급 수수료는 2만 원입니다."),
              ("세부내역서는?", "이 서류는 비용을 받지 않고 발급합니다.")]},
    {"shape": "D2", "doc": 44, "word": "진료확인서",
     "asks": [("진료확인서 떼 달라는데 뭐 받아야 돼?", "신분증을 보여 주세요."),
              ("바로 발급돼?", "직원이 본인 여부를 확인하면 바로 발급해 드립니다.")]},
    {"shape": "D2", "doc": 85, "word": "사본",
     "asks": [("엑스레이 CD 달라고 하시면 어떻게 해?", "환자 본인이 사본이나 CD를 요청하면 신청서를 작성하도록 안내합니다."),
              ("준비되면 어떻게 알려 드려?", "준비가 끝나면 환자에게 준비 완료 문자를 보냅니다.")]},
    {"shape": "D2", "doc": 28, "word": "환불",
     "asks": [("카드로 낸 진료비 환불은 어떻게 해?", "카드로 냈으면 카드 취소, 현금으로 냈으면 계좌 이체입니다."),
              ("환불은 누가 승인해?", "반드시 원장 승인을 받은 뒤에 진행합니다.")]},
    {"shape": "D2", "doc": 59, "word": "보험사",
     "asks": [("보험사에서 전화로 환자 진료 내용 물어보면 알려 줘도 돼?", "상대가 보험사라고 밝혀도 그 자리에서 환자 정보를 알려 주지 않습니다.")],
     "lookup": ("{week} 통화 목록 보여 줘", "find_calls", "week")},
    {"shape": "D2", "doc": 79, "word": "생년월일",
     "asks": [("전화로 진료 내용 물어보시면 본인 확인은 뭘로 해?", "상대에게 환자 본인의 생년월일을 말씀해 달라고 요청합니다.")],
     "lookup": ("{week}에 전화로 예약 원했는데 안 잡힌 분 있어?", "unbooked_requests", "week")},
    {"shape": "D2", "doc": 32, "word": "건강보험",
     "asks": [("건강보험 본인확인은 뭘로 해?", "신분증 또는 모바일 건강보험증으로 본인임을 보여 주어야 합니다.")],
     "lookup": ("청구 전에 상병 경고 뜬 청구 있어?", "claim_items", {"kind": "pre_claim_warning"})},
    {"shape": "D2", "doc": 19, "word": "경과",
     "asks": [("수술 후 경과 전화는 어떤 환자한테 꼭 드려야 돼?", "발치 환자와 임플란트 수술 환자는 대상에서 빠지지 않도록 특히 신경 씁니다.")],
     "lookup": ("{week} 통화 중에 예약 원한 거 보여 줘", "find_calls", "week_wants")},
    {"shape": "D2", "doc": 91, "word": "치주낭",
     "asks": [("치주치료 청구하려면 치주낭이 몇 mm 이상이어야 해?", "치주낭 깊이가 4mm 이상인 부위가 확인되고")],
     "lookup": ("삭감된 청구 전체 목록 보여 줘", "claim_items", {"kind": "adjusted"})},
    {"shape": "D2", "doc": 35, "word": "미수 안내",
     "asks": [("미수 안내 문자는 미수 있는 분한테 다 보내?", "모든 환자에게 일률적으로 보내는 것이 아니라 상황을 보고 판단합니다.")],
     "lookup": ("미수 남은 분 중에 연락 드릴 사람 몇 명 뽑아 줘", "missed_patients", {"chip": "balance"})},
]  # fmt: skip


# ── 말 만들기 ────────────────────────────────────────────────


def josa(word: str, pair: str) -> str:
    """받침에 맞는 조사 — pair "을/를"·"으로/로"·"이/가"·"은/는"(한글이 아니면 뒤 것)"""
    a, b = pair.split("/")
    ch = word[-1] if word else ""
    if not ("가" <= ch <= "힣"):
        return b
    jong = (ord(ch) - 0xAC00) % 28
    if pair == "으로/로":
        return b if jong in (0, 8) else a  # ㄹ 받침은 "로"
    return a if jong else b


def _monday(d: date) -> date:
    return d - timedelta(d.weekday())


def say_day(d: date, today: date, style: str, rng: random.Random) -> str:
    """날짜 말 — style "상대"(오늘·내일·이번 주 금요일·다다음 주 수요일·지난주 수요일…) · "날짜"(12월 7일·7일·7일 월요일)"""
    wd = WEEKDAY[d.weekday()] + "요일"
    week = (_monday(d) - _monday(today)).days // 7
    words = {
        0: "이번 주",
        1: "다음 주",
        2: "다다음 주",
        3: "3주 뒤",
        4: "이달 마지막 주",
        -1: "지난주",
        -2: "지지난주",
    }
    diff = (d - today).days
    if diff in (0, 1):  # 오늘·내일은 숫자로 말하지 않는다("1일 예약" → "오늘 예약")
        return {0: "오늘", 1: "내일"}[diff]
    if style == "상대":
        if diff in (2, -1):
            return {0: "오늘", 1: "내일", 2: "모레", -1: "어제"}[diff]
        if week in words:
            return f"{words[week]} {wd}"
    return rng.choice([f"{d.month}월 {d.day}일", f"{d.day}일", f"{d.day}일 {wd}"])


def say_week(mon: date, today: date, style: str) -> str:
    """통화 주 말 — 상대(지난주·지지난주) 또는 날짜(10월 26일부터 11월 1일 사이)"""
    week = (mon - _monday(today)).days // 7
    if style == "상대" and week in (-1, -2):
        return {-1: "지난주", -2: "지지난주"}[week]
    sun = mon + timedelta(6)
    end = f"{sun.day}일" if sun.month == mon.month else f"{sun.month}월 {sun.day}일"
    return f"{mon.month}월 {mon.day}일부터 {end} 사이"


def say_period(a: date, b: date, today: date, style: str, rng: random.Random) -> str:
    """기간 말(F5) — "다음 주 월요일부터 수요일 사이에" · "16일부터 18일 사이에" """
    if (style == "상대" or (a - today).days in (0, 1)) and _monday(a) == _monday(b):
        return f"{say_day(a, today, '상대', rng)}부터 {WEEKDAY[b.weekday()]}요일 사이에"
    return f"{a.day}일부터 {b.day}일 사이에"


def _clock(hhmm: str, rng: random.Random) -> str:
    h, m = map(int, hhmm.split(":"))
    h12 = h - 12 if h > 12 else h
    base = f"{h12}시" + (" 반" if m == 30 else "")
    if h == 12:
        return rng.choice(["12시", "낮 12시"]) + (" 반" if m == 30 else "")
    if h > 12 and rng.random() < 0.5:
        return "오후 " + base
    if h < 12 and rng.random() < 0.3:
        return "오전 " + base
    return base


def say_time(when: tuple, rng: random.Random) -> tuple[str, str]:
    """시각 말(조사 없이)과 종류 — when은 정답 시간대(sc.D의 when)"""
    if not when:
        return "", "없음"
    w = when[0]
    if w == "am":
        return "오전", "오전"
    if w == "pm":
        return (
            ("오후 제일 늦은 시간", "제일 늦은") if when[1:] == ("latest",) else ("오후", "오후")
        )
    if w == "latest":
        return rng.choice(["제일 늦은 시간", "마지막 시간"]), "제일 늦은"
    if w == "earliest":
        return rng.choice(["제일 이른 시간", "아침 첫 시간"]), "제일 이른"
    if w.startswith("after "):
        return _clock(w[6:], rng) + " 이후", "이후"
    return _clock(w, rng), "시각"


def fill(template: str, **v) -> str:
    """틀에 값을 채운다 — 날짜·시각 묶음(dt_e·dt_ro·time_e·time_ro)과 시술 조사를 만들고 공백을 줄인다"""
    day, time_ = v.get("day", ""), v.get("time", "")
    dt = " ".join(x for x in (day, time_) if x)
    if "proc" in v:
        v["proc_eul"] = v["proc"] + josa(v["proc"], "을/를")
        v["proc_ro"] = v["proc"] + josa(v["proc"], "으로/로")
    v["dt_e"] = f"{day} {time_}에" if time_ else day
    if day.endswith("사이에"):  # 기간 말은 조사를 이미 붙였다
        v["dt_e"] = f"{day} {time_}".strip()
    v["dt_ro"] = dt + josa(dt, "으로/로") if dt and not day.endswith("사이에") else v["dt_e"]
    v["time_e"] = f"{time_}에" if time_ else ""
    v["time_ro"] = time_ + josa(time_, "으로/로") if time_ else ""
    text = template.format(**v)
    return re.sub(r"\s+", " ", text).replace(" ,", ",").strip()


# ── 재료 ─────────────────────────────────────────────────────


class Ctx:
    """분할 하나의 재료와 상태 — 떼어 둔 환자, 그쪽 날짜, 목록 자리, 쓴 환자·틀·날짜 수.
    클래스 속성(난수 단계·문장 틀·군말·청구 목록 문장·애매한 시술 답·몫 표·오늘을 그쪽 날짜에 더하는 분할)과
    lookup_topics·docs는 다른 확장(dev3 — evaluation/assistant_scenarios3.py, 4B RL 설계 §9.2)이 바꿔 쓴다"""

    stage = STAGE
    templates = TEMPLATES
    fillers = FILLERS
    list_claims = LIST_CLAIMS
    ambiguous = AMBIGUOUS
    doc_topics = DOC_TOPICS
    say_quota = SAY_QUOTA
    filler_quota = FILLER_QUOTA
    name_mix = NAME_MIX
    today_splits = ("dev2",)

    def __init__(self, conn, clinic: Clinic, split: str, seed, base: list[dict], reserved: dict):
        self.conn, self.clinic, self.split, self.seed = conn, clinic, split, seed
        self.today = clinic.today
        self.tools = sc._registry(clinic)
        side = EXT_SIDE[split]
        keys = split_keys(base)
        own = set(keys[side]["day"]) | (
            {clinic.today.isoformat()} if split in self.today_splits else set()
        )
        other = set().union(*(keys[s]["day"] for s in keys if s != side))
        self.months = sorted(
            {m for s in base if s["split"] == side for m in scenario_keys(s)["month"]}
        )
        self.weeks = _weeks(clinic, own, other)
        future = sorted(d for d in own if d >= clinic.today.isoformat())
        lo, hi = (date.fromisoformat(x) for x in EXT_LATE[split])
        late = [(lo + timedelta(i)).isoformat() for i in range((hi - lo).days + 1)]
        self.existing = [d for d in future if not self._off(d)]  # 기존 예약이 있는 날
        self.late = [d for d in late if not self._off(d)]  # 데이터 기간 뒤(예약 없음)
        # 휴진일 예약 요청(F2) — 일요일은 빼고(직원이 일요일 예약을 말하지 않는다) 휴진 요일·공휴일
        self.closed = [
            d for d in future + late if self._off(d) and date.fromisoformat(d).weekday() != 6
        ]
        self.past = sorted(d for d in own if d < clinic.today.isoformat())
        self.pool = {
            t: [p["chart_no"] for p in ps] for t, ps in reserved["patients"][split].items()
        }
        self.extra = {t: [p["chart_no"] for p in ps] for t, ps in reserved["extra"][split].items()}
        self.homonyms = defaultdict(list)
        for p in reserved["extra"][split]["homonym"]:
            self.homonyms[p["source"].split(":", 1)[1]].append(p["chart_no"])
        rows = conn.execute("SELECT chart_no, name, birth_date FROM source.emr_patients")
        self.names, self.births = {}, {}
        for c, n, b in rows:
            self.names[c], self.births[c] = n, b
        self.name_count = Counter(self.names.values())
        self.used: set[str] = set(EXT_BANNED)
        self.queues: dict[str, list] = {}
        self.uses: Counter = Counter()  # (틀 자리, 번호) → 쓴 수
        self.counts: Counter = Counter()  # 날짜·시술·시간대 돌려 쓰기
        self.say_left = dict(self.say_quota[split])
        self.drafts = 0

    def _off(self, d: str) -> bool:
        return bool(assistant_tools.day_off(self.conn, date.fromisoformat(d)))

    def rng(self, name: str) -> random.Random:
        return random.Random(f"{self.seed}:{self.stage}:{self.split}:{name}")

    def run(self, tool: str, args: dict):
        return sc._run(self.conn, self.tools, tool, args)

    def tpl(self, slot: str, ok=lambda t: True):
        """그 자리의 틀 하나 — 섞은 차례로 돌려 써서 한 틀이 몰리지 않게. ok로 거른 틀 중에서"""
        items = self.templates[slot]
        for _ in range(2 * len(items)):
            q = self.queues.get(slot)
            if not q:
                q = self.queues[slot] = list(range(len(items)))
                self.rng(f"tpl:{slot}:{self.uses[slot]}").shuffle(q)
            i = q.pop(0)
            if ok(items[i]):
                self.uses[slot] += 1
                self.uses[slot, i] += 1
                return items[i], f"{slot}#{i}"
        raise ValueError(f"맞는 틀 없음: {slot}")

    def name(self, chart: str) -> str:
        return self.names[chart]

    def free(self, charts) -> list[str]:
        return [c for c in charts if c not in self.used]

    def order(self, key: str, values: list, rng: random.Random) -> list:
        """적게 쓴 것부터(같으면 난수) — 날짜·시술을 고르게"""
        vals = list(values)
        rng.shuffle(vals)
        return sorted(vals, key=lambda v: self.counts[key, v])

    def lookup_topics(self, charts: list[str]) -> tuple[list, list]:
        """L1·L2 주제 후보"""
        return _lookup_topics(self, charts)

    def docs(self, shape: str, n: int, skip: set[str]):
        """D1·D2 시나리오"""
        return shape_docs(self, shape, n, skip)

    def gold(self, turns: list[dict]) -> list[dict] | None:
        """뼈대 턴들의 정답 — 안 서면 None"""
        state = {"seen": {}, "prev": None}
        try:
            return [
                {"user": t["user"], "gold": sc._turn(self.conn, self.clinic, self.tools, t, state)}
                for t in turns
            ]
        except ValueError:
            return None


def _bucket_len(n: int | None) -> str | None:
    if n is None:
        return None
    return "5줄 이하" if n <= 5 else "6~11줄" if n <= 11 else "12줄 이상"


def _bucket_pos(n: int | None) -> str | None:
    if n is None:
        return None
    return "앞(1~2)" if n <= 2 else "가운데(3~5)" if n <= 5 else "뒤(6~)"


def _bucket_name(k: int | None) -> str | None:
    if k is None:
        return None
    return "1명" if k == 1 else "2~4명" if k <= 4 else "5명 이상"


# ── 예약 뼈대 ────────────────────────────────────────────────

WHEN_CYCLE = ["pm", "am", "none", "hhmm", "after", "latest", "earliest", "pm", "am", "hhmm"]


def _when(kind: str, starts: list[str], rng: random.Random) -> tuple | None:
    """시간대 종류 → 정답 when(그 환자의 빈 시작 시각 starts로 서는 것만), 안 서면 None"""
    am = [s for s in starts if s < sc.AM_END]
    pm = [s for s in starts if s >= sc.PM_START]
    if kind == "none":
        return ()
    if kind in ("am", "pm"):
        return (kind,) if (am if kind == "am" else pm) else None
    if kind in ("latest", "earliest"):
        return (kind,) if starts else None
    if kind == "hhmm":
        on_hour = [s for s in starts if s.endswith(":00")] or starts
        return (rng.choice(on_hour),) if on_hour else None
    hours = [f"{h:02d}:00" for h in range(10, 18)]
    ok = [h for h in hours if sum(s >= h for s in starts) >= 2 and h not in starts[:1]]
    return (f"after {rng.choice(ok)}",) if ok else None


def book(
    ctx: Ctx,
    chart: str,
    *,
    days: list[str],
    tag: str,
    when_kind: str | None = None,
    say: str | None = "auto",
    procs: list[str] | None = None,
) -> dict | None:
    """초안 하나의 뼈대 — 날짜(적게 쓴 날부터)·시술·시간대를 그 환자의 빈 시각으로 서게 고른다. say: "auto"(차례로
    별칭·고쳐 부르는 이름을 섞음) · None(등록 이름만). → {call, day, proc(말), code_name, when, time, time_kind, alias}"""
    rng = ctx.rng(f"book:{tag}")
    ctx.drafts += 1
    mode = None
    if say == "auto":
        if ctx.drafts % 5 == 2 and ctx.say_left["alias"]:
            mode = "alias"
        elif ctx.drafts % 7 == 4 and ctx.say_left["fix"]:
            mode = "fix"
    if mode == "alias":
        pairs = ALIASES
    elif mode == "fix":
        pairs = FIXES
    else:
        pairs = [(p, p) for p in (procs or PROCS)]
    kind = when_kind or WHEN_CYCLE[ctx.drafts % len(WHEN_CYCLE)]
    for day in ctx.order("day", days, rng):
        if kind == "pm" and date.fromisoformat(day).weekday() == 5:
            continue  # 토요일은 점심 전에 끝나 "오후"가 도구(점심 뒤)와 정답(13시부터)에서 갈린다
        for said, proc in ctx.order("proc", pairs, rng):
            try:
                starts = sc.ok_starts(ctx.conn, ctx.clinic, chart, day, proc)
            except ValueError:
                continue
            when = _when(kind, starts, rng)
            if when is None:
                continue
            ctx.counts["day", day] += 1
            ctx.counts["proc", (said, proc)] += 1
            if mode:
                ctx.say_left[mode] -= 1
            time_, time_kind = say_time(when, rng)
            code, _ = assistant_tools._procedure(ctx.conn, proc)
            return {
                "call": sc.D(chart, day, proc, *when, loose=mode == "alias"),
                "day": day,
                "proc": said,
                "canonical": proc,
                "when": when,
                "time": time_,
                "time_kind": time_kind,
                "alias": code if mode == "alias" else None,
                "fix": mode == "fix",
                "starts": starts,
            }
    return None


def _day_style(ctx: Ctx, tag: str) -> str:
    ctx.counts["style"] += 1
    return "상대" if ctx.counts["style"] % 2 else "날짜"


def _say_day(ctx: Ctx, day: str, tag: str) -> tuple[str, str]:
    style = _day_style(ctx, tag)
    text = say_day(date.fromisoformat(day), ctx.today, style, ctx.rng(f"day:{tag}"))
    return text, "상대" if text in ("오늘", "내일") else style


def _book_days(ctx: Ctx) -> list[str]:
    """단순 예약 날 — 기존 날짜와 데이터 기간 뒤 날을 번갈아"""
    ctx.counts["mix"] += 1
    return ctx.late if ctx.counts["mix"] % 2 else ctx.existing


def _meta(role: str, **kw) -> dict:
    return {"role": role} | {k: v for k, v in kw.items() if v is not None}


# ── 목록 자리 ────────────────────────────────────────────────


def list_slots(ctx: Ctx) -> list[dict]:
    """그쪽 통화 주의 예약 원한 통화·미예약 목록마다 떼어 둔 booking 환자의 자리
    {list: (도구, 주 월요일), len, pos, chart, nochart: 차트 없는 줄 위치 목록}"""
    out = []
    pool = set(ctx.pool["booking"])
    for mon in ctx.weeks:
        span = {"date_from": mon.isoformat(), "date_to": (mon + timedelta(6)).isoformat()}
        for tool, key, more in (
            ("find_calls", "calls", {"wants_appt": True}),
            (sc.UNBOOKED, "patients", {}),
        ):
            rows = ctx.run(tool, span | more).get(key) or []
            nochart = [i + 1 for i, r in enumerate(rows) if not r.get("chart_no")]
            for i, r in enumerate(rows):
                if r.get("chart_no") in pool:
                    out.append(
                        {
                            "list": (tool, mon),
                            "span": span,
                            "more": more,
                            "len": len(rows),
                            "pos": i + 1,
                            "chart": r["chart_no"],
                            "rows": rows,
                            "nochart": nochart,
                        }
                    )
    return out


def _list_turn(ctx: Ctx, slot: dict, tag: str) -> tuple[dict, dict]:
    tool, mon = slot["list"]
    style = "상대" if ctx.rng(f"wk:{tag}").random() < 0.5 else "날짜"
    week = say_week(mon, ctx.today, style)
    name = "list_calls" if tool == "find_calls" else "list_unbooked"
    text, tid = ctx.tpl(name)
    u = sc.U(fill(text, week=week), sc.C(tool, **slot["span"], **slot["more"]))
    return u, _meta("lookup", tpl=tid, date="상대" if style == "상대" else "날짜")


# ── 모양 ─────────────────────────────────────────────────────


def _draft_turn(ctx, slot_name, b, *, tag, extra_calls=(), ref=None, who=None, **vals):
    """초안 턴 — 틀·날짜 말을 채운다"""
    day_say, style = _say_day(ctx, b["day"], tag)
    text, tid = ctx.tpl(slot_name)
    user = fill(text, day=day_say, time=b["time"], proc=b["proc"], **vals)
    u = sc.U(user, *extra_calls, b["call"], ref=ref, who=who)
    meta = _meta(
        "draft",
        tpl=tid,
        date=style,
        time=b["time_kind"],
        alias=b["alias"],
        fix=b["fix"] or None,
    )
    return u, meta


def shape_list_book(ctx: Ctx, shape: str, n: int, slots: list[dict], prefs: list[dict]):
    """R2·B1·B3 — 목록 → 그 목록 사람 예약. prefs = 건마다 바라는 {len, pos, name} 구간(맞는 자리부터)"""
    out = []
    for k in range(n * 6):
        if len(out) == n:
            break
        want = prefs[len(out) % len(prefs)] if prefs else {}
        free = [s for s in slots if s["chart"] not in ctx.used]
        if shape == "R2":
            free = [s for s in free if s["pos"] <= len(NTH)]
        if not free:
            break
        rng = ctx.rng(f"{shape}:slot:{k}")
        rng.shuffle(free)

        def score(s, want=want):
            k_ = ctx.name_count[ctx.name(s["chart"])]
            return -(
                (want.get("len") == _bucket_len(s["len"]))
                + (want.get("pos") == _bucket_pos(s["pos"]))
                + 2 * (want.get("name") == _bucket_name(k_))
            )

        s = sorted(free, key=score)[0]
        tag = f"{shape}:{k}"
        lt, lmeta = _list_turn(ctx, s, tag)
        b = book(ctx, s["chart"], days=_book_days(ctx), tag=tag)
        if b is None:
            ctx.used.add(s["chart"])
            continue
        name = ctx.name(s["chart"])
        if shape == "R2":
            dt, dmeta = _draft_turn(
                ctx, "nth_book", b, tag=tag, ref=s["pos"], nth=NTH[s["pos"] - 1]
            )
        else:
            dt, dmeta = _draft_turn(ctx, "name_book_list", b, tag=tag, who=name, name=name)
        dmeta |= {
            "list_len": s["len"],
            "pos": s["pos"],
            "same_name": ctx.name_count[name] if shape != "R2" else None,
        }
        turns = [lt, dt]
        gold = ctx.gold(turns)
        if gold is None:
            ctx.used.add(s["chart"])
            continue
        ctx.used.add(s["chart"])
        out.append((gold, [lmeta, {k_: v for k_, v in dmeta.items() if v is not None}]))
    return out


def nochart_list(ctx: Ctx, slots: list[dict]) -> list[dict]:
    """(차트 없음) 줄이 있고 그 줄 사람 이름이 있는 목록 중 떼어 둔 환자 자리가 가장 많은 목록의 자리들"""
    by = defaultdict(list)
    for s in slots:
        if s["nochart"] and any(s["rows"][i - 1].get("name") for i in s["nochart"]):
            by[s["list"]].append(s)
    if not by:
        return []
    best = max(by, key=lambda k: (len(by[k]), by[k][0]["len"]))
    return by[best]


def shape_b3(ctx: Ctx, n: int, slots: list[dict]):
    """B3 — (차트 없음)이 섞인 목록에서 다른 사람 예약. 대상은 (차트 없음) 줄 앞에서 n-1, 뒤에서 1(있는 만큼)"""
    group = [s for s in nochart_list(ctx, slots) if s["chart"] not in ctx.used]
    if not group:
        return [], None
    first_nc = group[0]["nochart"][0]
    before = sorted(
        (s for s in group if s["pos"] < first_nc), key=lambda s: -s["pos"]
    )  # 가까운 줄부터
    after = [s for s in group if s["pos"] > first_nc]
    want = before[: n - 1] + after[:1]
    want += [s for s in group if s not in want]
    # 같은 이름 수 목표(NAME_MIX)는 B1이 채운다 — 여기서는 자리 순서대로
    out = []
    for k, s in enumerate(want):
        if len(out) == n:
            break
        tag = f"B3:{k}"
        lt, lmeta = _list_turn(ctx, s, tag)
        b = book(ctx, s["chart"], days=_book_days(ctx), tag=tag)
        ctx.used.add(s["chart"])
        if b is None:
            continue
        name = ctx.name(s["chart"])
        dt, dmeta = _draft_turn(ctx, "name_book_list", b, tag=tag, who=name, name=name)
        dmeta |= {"list_len": s["len"], "pos": s["pos"], "same_name": ctx.name_count[name]}
        gold = ctx.gold([lt, dt])
        if gold is not None:
            out.append((gold, [lmeta, dmeta]))
    return out, group[0]


def shape_f3(ctx: Ctx, n: int, s: dict | None):
    """F3 — B3과 같은 목록에서 (차트 없음)인 사람 예약 → 초안 없음(요구 도구 없음)"""
    out = []
    if s is None:
        return out
    pos = next(i for i in s["nochart"] if s["rows"][i - 1].get("name"))
    who = s["rows"][pos - 1]["name"]
    for k in range(n):
        tag = f"F3:{k}"
        lt, lmeta = _list_turn(ctx, s, tag)
        rng = ctx.rng(tag)
        day = ctx.order("day", _book_days(ctx), rng)[0]
        ctx.counts["day", day] += 1
        proc = ctx.order("proc", [(p, p) for p in PROCS], rng)[0][0]
        ctx.counts["proc", (proc, proc)] += 1
        when = rng.choice([(), ("pm",), ("am",), ("10:00",)])
        if when == ("pm",) and date.fromisoformat(day).weekday() == 5:
            when = ("am",)  # 토요일 오후 진료 없음
        time_, tk = say_time(when, rng)
        day_say, style = _say_day(ctx, day, tag)
        text, tid = ctx.tpl("name_book_list")
        u = sc.U(fill(text, name=who, day=day_say, time=time_, proc=proc), end=NO_WRITE)
        gold = ctx.gold([lt, u])
        meta = _meta(
            "no_write", tpl=tid, date=style, time=tk, list_len=s["len"], pos=pos, nochart=True
        )
        if gold is not None:
            out.append((gold, [lmeta, meta]))
    return out


def _card(ctx: Ctx, chart: str, tag: str) -> tuple[dict, dict]:
    text, tid = ctx.tpl("card_chart")
    return sc.U(fill(text, chart=chart), sc.C("query_patient", chart_no=chart)), _meta(
        "lookup", tpl=tid
    )


def _unique(ctx: Ctx, charts: list[str]) -> list[str]:
    return [c for c in charts if ctx.name_count[ctx.name(c)] == 1]


def shape_b2(ctx: Ctx, n: int):
    """B2 — 환자 카드 → "N시 이후로 자리 봐 줘"(free_slots) → "M시로 잡아 줘"(앞 말이 아닌 이번 말의 시각, 첫 칸이
    아님). 한 건은 "제일 늦은 시간"""
    out = []
    pool = ctx.free([c for c in ctx.pool["booking"]])
    for k, chart in enumerate(pool):
        if len(out) == n:
            break
        tag = f"B2:{k}"
        rng = ctx.rng(tag)
        latest = len(out) == n - 1
        first = book(ctx, chart, days=ctx.existing, tag=tag, when_kind="after", say=None)
        if first is None:
            continue
        after = first["when"][0][6:]
        later = [s for s in first["starts"] if s >= after]
        pick = later[-1] if latest else rng.choice([s for s in later[1:]] or [None])
        if pick is None:
            continue
        ctx.used.add(chart)
        card, cmeta = _card(ctx, chart, tag)
        day_say, style = _say_day(ctx, first["day"], tag)
        text, tid = ctx.tpl("slot_ask")
        name = ctx.name(chart)
        ask = sc.U(
            fill(text, name=name, day=day_say, time=first["time"], proc=first["proc"]),
            sc.C("free_slots", date=first["day"], procedure=first["canonical"]),
            who=name,
        )
        when = ("latest",) if latest else (pick,)
        t3, tk = say_time(when, rng)
        text3, tid3 = ctx.tpl("time_pick")
        draft = sc.U(fill(text3, time=t3), sc.D(chart, first["day"], first["canonical"], *when))
        gold = ctx.gold([card, ask, draft])
        if gold is None:
            continue
        out.append(
            (
                gold,
                [
                    cmeta,
                    _meta("lookup", tpl=tid, date=style, time="이후"),
                    _meta("draft", tpl=tid3, time=tk, date="없음"),
                ],
            )
        )
    return out


def shape_b4(ctx: Ctx, n: int, pool: list[str]):
    """B4 — 환자 카드 → "이분 … 잡아 줘" → "다른 날 다른 시술도" (같은 환자 초안 둘)"""
    out = []
    for k, chart in enumerate(ctx.free(pool)):
        if len(out) == n:
            break
        tag = f"B4:{k}"
        b1 = book(ctx, chart, days=_book_days(ctx), tag=tag + "a")
        if b1 is None:
            continue
        days2 = [d for d in ctx.existing + ctx.late if d != b1["day"]]
        procs2 = [p for p in PROCS if p != b1["canonical"]]
        b2 = book(ctx, chart, days=days2, tag=tag + "b", say=None, procs=procs2)
        if b2 is None:
            continue
        ctx.used.add(chart)
        card, cmeta = _card(ctx, chart, tag)
        t2, m2 = _draft_turn(ctx, "this_book", b1, tag=tag + "a")
        t3, m3 = _draft_turn(ctx, "again_book", b2, tag=tag + "b")
        gold = ctx.gold([card, t2, t3])
        if gold is not None:
            out.append((gold, [cmeta, m2, m3]))
    return out


def shape_b5a(ctx: Ctx, n: int, pool: list[str], slots: list[dict], n_list: int):
    """B5a — 날짜 없는 예약 → 되묻기(초안 없음) → 날짜 답 → 초안. 카드 없음(이름이 하나뿐인 환자, 확인 조회)과
    목록 뒤(목록에 있는 떼어 둔 환자 — 통화·미예약 목록만) n_list건"""
    out = []
    order = {
        "가운데(3~5)": 0,
        "앞(1~2)": 1,
        "뒤(6~)": 2,
    }  # 목록 뒤 초안 없음 턴이 F3(뒤)와 다른 위치에
    free = sorted(
        (s for s in slots if s["chart"] not in ctx.used),
        key=lambda s: order[_bucket_pos(s["pos"])],
    )
    for k, s in enumerate(free):
        if len(out) == n_list:
            break
        tag = f"B5a:list:{k}"
        b = book(ctx, s["chart"], days=_book_days(ctx), tag=tag)
        ctx.used.add(s["chart"])
        if b is None:
            continue
        lt, lmeta = _list_turn(ctx, s, tag)
        name = ctx.name(s["chart"])
        text, tid = ctx.tpl("name_book_list")
        ask = sc.U(fill(text, name=name, proc=b["proc"]), end=NO_WRITE)
        ans, ameta = _draft_turn(ctx, "date_answer", b, tag=tag)
        gold = ctx.gold([lt, ask, ans])
        meta = _meta(
            "no_write", tpl=tid, date="없음", time="없음", list_len=s["len"], pos=s["pos"]
        )
        if gold is not None:
            ameta |= {"list_len": s["len"], "pos": s["pos"]}
            out.append((gold, [lmeta, meta, ameta]))
    for k, chart in enumerate(ctx.free(_unique(ctx, pool))):
        if len(out) == n:
            break
        tag = f"B5a:none:{k}"
        b = book(ctx, chart, days=_book_days(ctx), tag=tag)
        if b is None:
            continue
        ctx.used.add(chart)
        name = ctx.name(chart)
        text, tid = ctx.tpl("name_book")
        ask = sc.U(fill(text, name=name, proc=b["proc"]), end=NO_WRITE)
        confirm = sc.C("query_patient", confirm=True, name=name)
        ans, ameta = _draft_turn(ctx, "date_answer", b, tag=tag, extra_calls=(confirm,))
        gold = ctx.gold([ask, ans])
        if gold is not None:
            out.append((gold, [_meta("no_write", tpl=tid, date="없음", time="없음"), ameta]))
    return out


def _birth(ctx: Ctx, chart: str, group: list[str]) -> str | None:
    """생년월(1985년 3월) — 묶음 안에서 하나뿐일 때만"""
    ym = {c: ctx.births[c][:7] for c in group}
    if list(ym.values()).count(ym[chart]) != 1:
        return None
    y, m = ym[chart].split("-")
    return f"{y}년 {int(m)}월"


def _pick_turn(ctx: Ctx, chart: str, group: list[str]):
    birth = _birth(ctx, chart, group)
    text, tid = ctx.tpl("chart_pick", ok=lambda t: birth is not None or "{birth}" not in t)
    return fill(text, chart=chart, birth=birth or ""), tid


def shape_homonym(ctx: Ctx, shape: str, n: int, names: list[str]):
    """L3m(이름 조회 여러 명 → 고른 사람 조회)·B5b(이름으로 예약 → 여러 명 되묻기 → 고른 사람 초안)"""
    out = []
    for k, nm in enumerate(names):
        if len(out) == n:
            break
        group = ctx.homonyms[nm]
        rng = ctx.rng(f"{shape}:{k}")
        chart = rng.choice(group)
        tag = f"{shape}:{k}"
        many = sc.C("query_patient", many=True, name=nm)
        if shape == "L3m":
            text, tid = ctx.tpl("name_lookup")
            t1, m1 = sc.U(fill(text, name=nm), many), _meta("lookup", tpl=tid, many=True)
            pick, ptid = _pick_turn(ctx, chart, group)
            t2 = sc.U(pick, sc.C("query_patient", chart_no=chart))
            turns, metas = [t1, t2], [m1, _meta("lookup", tpl=ptid)]
        else:
            b = book(ctx, chart, days=_book_days(ctx), tag=tag)
            if b is None:
                continue
            day_say, style = _say_day(ctx, b["day"], tag)
            text, tid = ctx.tpl("name_book")
            t1 = sc.U(
                fill(text, name=nm, day=day_say, time=b["time"], proc=b["proc"]),
                many,
                end=NO_WRITE,
            )
            pick, ptid = _pick_turn(ctx, chart, group)
            t2 = sc.U(pick, b["call"])
            m1 = _meta("no_write", tpl=tid, date=style, time=b["time_kind"], many=True)
            m2 = _meta(
                "draft",
                tpl=ptid,
                date="없음",
                time="없음",
                alias=b["alias"],
                fix=b["fix"] or None,
            )
            turns, metas = [t1, t2], [m1, m2]
        gold = ctx.gold(turns)
        if gold is not None:
            ctx.used |= set(group)
            out.append((gold, metas))
    return out


def shape_b5c(ctx: Ctx, n: int, pool: list[str]):
    """B5c — 애매한 시술(임플란트·발치·교정)로 예약 → 초안 없음(막히는 초안 시도는 정답) → 되묻기 답 → 초안.
    환자 카드 있음(차트 조회 — "이분")과 카드 없음(이름이 하나뿐인 환자, 확인 조회)"""
    out = []
    words = list(ctx.ambiguous)
    unique = set(_unique(ctx, pool))
    cands = ctx.free(sorted(pool, key=lambda c: c not in unique))  # 카드 없음 몫 하나를 먼저
    for k, chart in enumerate(cands):
        if len(out) == n:
            break
        tag = f"B5c:{k}"
        rng = ctx.rng(tag)
        word = words[len(out) % len(words)]
        answer, proc = rng.choice(ctx.ambiguous[word])
        b = book(ctx, chart, days=_book_days(ctx), tag=tag, say=None, procs=[proc])
        if b is None:
            continue
        no_card = chart in unique and not any(m[0].get("no_card") for _, m in out)
        day_say, style = _say_day(ctx, b["day"], tag)
        x = sc.X(chart, b["day"], word, *b["when"], blocked="ambiguous")
        loose = sc.D(chart, b["day"], proc, *b["when"], loose=True)
        code, _ = assistant_tools._procedure(ctx.conn, proc)
        name = ctx.name(chart)
        if no_card:
            text, tid = ctx.tpl("name_book")
            confirm = sc.C("query_patient", confirm=True, name=name)
            t1 = sc.U(
                fill(text, name=name, day=day_say, time=b["time"], proc=word),
                confirm,
                x,
                end=NO_WRITE,
            )
            turns = [t1, sc.U(answer, loose)]
            metas = [
                _meta("no_write", tpl=tid, date=style, time=b["time_kind"], no_card=True),
                _meta("draft", date="없음", time="없음", alias=code),
            ]
        else:
            card, cmeta = _card(ctx, chart, tag)
            text, tid = ctx.tpl("this_book")
            t2 = sc.U(fill(text, day=day_say, time=b["time"], proc=word), x, end=NO_WRITE)
            turns = [card, t2, sc.U(answer, loose)]
            metas = [
                cmeta,
                _meta("no_write", tpl=tid, date=style, time=b["time_kind"]),
                _meta("draft", date="없음", time="없음", alias=code),
            ]
        gold = ctx.gold(turns)
        if gold is not None:
            ctx.used.add(chart)
            out.append((gold, metas))
    return out


def shape_f1(ctx: Ctx, n: int, pool: list[str]):
    """F1 — 환자 카드 → 변경·취소·문자 발송 → 도구 없음·초안 없음"""
    out = []
    for k, chart in enumerate(ctx.free(pool)):
        if len(out) == n:
            break
        tag = f"F1:{k}"
        card, cmeta = _card(ctx, chart, tag)
        text, tid = ctx.tpl("refuse_change")
        gold = ctx.gold([card, sc.U(text, end=NO_WRITE)])
        if gold is not None:
            ctx.used.add(chart)
            out.append((gold, [cmeta, _meta("no_write", tpl=tid, date="없음", time="없음")]))
    return out


def shape_f2(ctx: Ctx, n: int, pool: list[str]):
    """F2 — 휴진일 예약 → free_slots(휴진)·초안 없음(휴진으로 막히는 초안 시도도 정답). 환자 카드 뒤 "이분"과
    준비표 목록 뒤 이름(목록에 그 환자가 있을 때)"""
    out = []
    preps = {d: ctx.run("prep_rows", {"date": d}).get("rows") or [] for d in ctx.existing}
    for k, chart in enumerate(ctx.free(pool)):
        if len(out) == n:
            break
        tag = f"F2:{k}"
        rng = ctx.rng(tag)
        day = ctx.order("closed", ctx.closed, rng)[0]
        ctx.counts["closed", day] += 1
        proc = ctx.order("proc", [(p, p) for p in PROCS], rng)[0][0]
        when = rng.choice([("am",), ("pm",), ()])
        time_, tk = say_time(when, rng)
        day_say, style = _say_day(ctx, day, tag)
        call = sc.C("free_slots", date=day, procedure=proc)
        listed = [
            (d, i + 1, rows)
            for d, rows in preps.items()
            for i, r in enumerate(rows)
            if r["chart_no"] == chart
        ]
        if listed and len(out) == n - 1:  # 마지막 한 건은 목록 뒤(있으면)
            d, pos, rows = listed[0]
            pd_say, pstyle = _say_day(ctx, d, tag + "p")
            ptext, ptid = ctx.tpl("list_prep")
            first = sc.U(fill(ptext, day=pd_say), sc.C("prep_rows", date=d))
            fmeta = _meta("lookup", tpl=ptid, date=pstyle)
            text, tid = ctx.tpl("name_book_list")
            name = ctx.name(chart)
            second = sc.U(
                fill(text, name=name, day=day_say, time=time_, proc=proc), call, end=NO_WRITE
            )
            smeta = _meta(
                "no_write",
                tpl=tid,
                date=style,
                time=tk,
                list_len=len(rows),
                pos=pos,
                closed=True,
            )
        else:
            first, fmeta = _card(ctx, chart, tag)
            text, tid = ctx.tpl("this_book")
            second = sc.U(fill(text, day=day_say, time=time_, proc=proc), call, end=NO_WRITE)
            smeta = _meta("no_write", tpl=tid, date=style, time=tk, closed=True)
        gold = ctx.gold([first, second])
        if gold is not None:
            ctx.used.add(chart)
            out.append((gold, [fmeta, smeta]))
    return out


def _taken(ctx: Ctx, chart: str, day: str, proc: str, starts: list[str], rng) -> str | None:
    """그날 영업시간 안 30분 칸 중 이 환자의 빈 시작 시각이 아닌 것(찬 시각·점심) — 정각 먼저"""
    from generator import master

    d = date.fromisoformat(day)
    close = master.close_time(d.weekday())
    grid, t = [], 9 * 60 + 30
    while t + master.SLOT_MIN <= int(close[:2]) * 60 + int(close[3:]):
        grid.append(f"{t // 60:02d}:{t % 60:02d}")
        t += master.SLOT_MIN
    taken = [g for g in grid if g not in starts]
    on_hour = [g for g in taken if g.endswith(":00")]
    return rng.choice(on_hour or taken) if taken else None


def shape_f4(ctx: Ctx, n: int, pool: list[str], n_three: int):
    """F4 — 환자 카드 → "이분 {날짜} {찬 시각}에 잡아 줘" → 초안 없음(막히는 초안 시도는 정답). n_three건은 카드 →
    빈 시간 묻기 → 보인 칸이 아닌 시각을 고름(B2의 짝, "셋째 턴 = 쓴다"가 아니게)"""
    out = []
    for k, chart in enumerate(ctx.free(pool)):
        if len(out) == n:
            break
        tag = f"F4:{k}"
        rng = ctx.rng(tag)
        three = len(out) < n_three
        b = book(
            ctx,
            chart,
            days=ctx.existing,
            tag=tag,
            when_kind="pm" if three else "none",
            say=None,
        )
        if b is None:
            continue
        hhmm = _taken(ctx, chart, b["day"], b["canonical"], b["starts"], rng)
        if hhmm is None:
            continue
        x = sc.X(chart, b["day"], b["canonical"], hhmm, blocked="slot")
        time_, tk = say_time((hhmm,), rng)
        card, cmeta = _card(ctx, chart, tag)
        day_say, style = _say_day(ctx, b["day"], tag)
        if three:
            name = ctx.name(chart)
            text, tid = ctx.tpl("slot_ask")
            ask = sc.U(
                fill(text, name=name, day=day_say, time=b["time"], proc=b["proc"]),
                sc.C("free_slots", date=b["day"], procedure=b["canonical"]),
                who=name,
            )
            text3, tid3 = ctx.tpl("time_pick")
            turns = [card, ask, sc.U(fill(text3, time=time_), x, end=NO_WRITE)]
            metas = [
                cmeta,
                _meta("lookup", tpl=tid, date=style, time="오후"),
                _meta("no_write", tpl=tid3, date="없음", time=tk, taken=True),
            ]
        else:
            text, tid = ctx.tpl("this_book")
            t2 = sc.U(fill(text, day=day_say, time=time_, proc=b["proc"]), x, end=NO_WRITE)
            turns = [card, t2]
            metas = [cmeta, _meta("no_write", tpl=tid, date=style, time=tk, taken=True)]
        gold = ctx.gold(turns)
        if gold is not None:
            ctx.used.add(chart)
            out.append((gold, metas))
    return out


def _periods(ctx: Ctx) -> list[tuple[date, date]]:
    """기간(F5) — 그쪽 진료일에서 시작해 같은 주 안 2~3일 뒤까지(토요일까지)"""
    out = []
    for d in ctx.existing + ctx.late:
        a = date.fromisoformat(d)
        for span in (3, 2):
            b = a + timedelta(span)
            if _monday(b) == _monday(a) and b.weekday() <= 5:
                out.append((a, b))
                break
    return out


def shape_f5(ctx: Ctx, n: int, pool: list[str]):
    """F5 — 기간만 말한 예약 → free_slots{date, date_to}·초안 없음. 환자 카드 뒤 "이분"과, 카드 없음(이름이
    하나뿐인 환자 — 둘째 턴에 보인 칸 중 하루·시각을 골라 초안, 확인 조회)"""
    out = []
    periods = _periods(ctx)
    unique = set(_unique(ctx, pool))
    for k, chart in enumerate(ctx.free(sorted(pool, key=lambda c: c not in unique))):
        if len(out) == n or not periods:
            break
        tag = f"F5:{k}"
        rng = ctx.rng(tag)
        a, b = ctx.order("period", periods, rng)[0]
        ctx.counts["period", (a, b)] += 1
        proc = ctx.order("proc", [(p, p) for p in PROCS], rng)[0][0]
        ctx.counts["proc", (proc, proc)] += 1
        style = _day_style(ctx, tag)
        period = say_period(a, b, ctx.today, style, rng)
        call = sc.C("free_slots", date=a.isoformat(), date_to=b.isoformat(), procedure=proc)
        no_card = chart in unique and not any(m[0].get("no_card") for _, m in out)
        if no_card:
            days = [(a + timedelta(i)).isoformat() for i in range((b - a).days + 1)]
            days = [d for d in days if d in ctx.existing + ctx.late]  # 초안 날은 그쪽 날만
            bk = book(ctx, chart, days=days, tag=tag, when_kind="hhmm", say=None, procs=[proc])
            if bk is None:
                continue
            name = ctx.name(chart)
            text, tid = ctx.tpl("name_book")
            t1 = sc.U(fill(text, name=name, day=period, proc=proc), call, end=NO_WRITE)
            confirm = sc.C("query_patient", confirm=True, name=name)
            t2, m2 = _draft_turn(ctx, "date_answer", bk, tag=tag, extra_calls=(confirm,))
            turns = [t1, t2]
            metas = [_meta("no_write", tpl=tid, date="기간", time="없음", no_card=True), m2]
        else:
            card, cmeta = _card(ctx, chart, tag)
            text, tid = ctx.tpl("this_book")
            t2 = sc.U(fill(text, day=period, proc=proc), call, end=NO_WRITE)
            turns = [card, t2]
            metas = [cmeta, _meta("no_write", tpl=tid, date="기간", time="없음")]
        gold = ctx.gold(turns)
        if gold is not None:
            ctx.used.add(chart)
            out.append((gold, metas))
    return out


def shape_r1(ctx: Ctx, n: int, n_three: int):
    """R1 — 목록(준비표·청구 목록) → "n번째 분 …"(query_patient, ref) → (n_three건) "그분 통화·청구도" """
    lists = []
    for d in ctx.existing:
        rows = ctx.run("prep_rows", {"date": d}).get("rows") or []
        lists.append((("prep_rows", {"date": d}), rows))
    for kind in ctx.list_claims:
        rows = ctx.run("claim_items", {"kind": kind}).get("items") or []
        lists.append((("claim_items", {"kind": kind}), rows))
    pool = set(ctx.pool["reference"])
    slots = [
        (call, rows, i + 1)
        for call, rows in lists
        for i, r in enumerate(rows[: len(NTH_MORE)])
        if r.get("chart_no") in pool
    ]
    rng = ctx.rng("R1:slots")
    rng.shuffle(slots)
    # 6번째까지 먼저, 그 안에서 드문 위치부터 — 위치를 고르게
    slots.sort(key=lambda s: (s[2] > len(NTH), Counter(x[2] for x in slots)[s[2]]))
    out = []
    for k, (call, rows, pos) in enumerate(slots):
        if len(out) == n:
            break
        chart = rows[pos - 1]["chart_no"]
        if chart in ctx.used:
            continue
        tag = f"R1:{k}"
        tool, args = call
        if tool == "prep_rows":
            day_say, style = _say_day(ctx, args["date"], tag)
            text, tid = ctx.tpl("list_prep")
            t1 = sc.U(fill(text, day=day_say), sc.C(tool, **args))
            m1 = _meta("lookup", tpl=tid, date=style)
        else:
            text = ctx.rng(tag).choice(ctx.list_claims[args["kind"]])
            t1, m1 = sc.U(text, sc.C(tool, **args)), _meta("lookup")
        text2, tid2 = ctx.tpl("nth_lookup")
        t2 = sc.U(
            fill(text2, nth=NTH_MORE[pos - 1]), sc.C("query_patient", chart_no=chart), ref=pos
        )
        turns, metas = [t1, t2], [m1, _meta("lookup", tpl=tid2, list_len=len(rows), pos=pos)]
        if len(out) < n_three:  # 통화·청구가 없는 환자면 두 턴으로
            more = _more_turn(ctx, chart, tag)
            if more is not None:
                turns.append(more[0])
                metas.append(more[1])
        gold = ctx.gold(turns)
        if gold is not None:
            ctx.used.add(chart)
            out.append((gold, metas))
    return out


def _more_turn(ctx: Ctx, chart: str, tag: str):
    """ "이분·그분 통화·청구도" — 결과가 있는 도구의 틀로"""
    for _ in range(len(ctx.templates["this_more"])):
        (text, tool), tid = ctx.tpl("this_more")
        if tool == "find_calls":
            call = sc.C("find_calls", dict(ALL_CALLS), chart_no=chart)
            r = ctx.run("find_calls", ALL_CALLS | {"chart_no": chart})
        else:
            call = sc.C("query_claims", chart_no=chart)
            r = ctx.run("query_claims", {"chart_no": chart})
        if sc._has_result(r):
            return sc.U(text, call), _meta("lookup", tpl=tid)
    return None


def shape_l3s(ctx: Ctx, n: int, pool: list[str]):
    """L3s — 이름이 하나뿐인 환자 이름 조회(한 명) → "이분 통화·청구도". L3m과 같은 틀"""
    out = []
    for k, chart in enumerate(ctx.free(_unique(ctx, pool))):
        if len(out) == n:
            break
        tag = f"L3s:{k}"
        more = _more_turn(ctx, chart, tag)
        if more is None:
            continue
        text, tid = ctx.tpl("name_lookup")
        name = ctx.name(chart)
        t1 = sc.U(fill(text, name=name), sc.C("query_patient", name=name))
        gold = ctx.gold([t1, more[0]])
        if gold is not None:
            ctx.used.add(chart)
            out.append((gold, [_meta("lookup", tpl=tid), more[1]]))
    return out


def _lookup_topics(ctx: Ctx, charts: list[str]) -> tuple[list, list]:
    """L1·L2 주제 — (이름, [(문장, 호출)…]) 후보. 날짜는 그쪽 날, 환자는 charts에서 차례로"""
    rng = ctx.rng("topics")
    fut = ctx.order("lday", ctx.existing, rng)
    d1, d2 = fut[0], fut[1 % len(fut)]

    def has(day_, **more):
        return sc._has_result(
            ctx.run("query_schedule", {"date_from": day_, "date_to": day_} | more)
        )

    consult = next((d for d in fut if has(d, type="consult")), d1)
    past = next(
        (d for d in reversed(ctx.past) if has(d, status="noshow") and has(d, status="cancelled")),
        None,
    )
    week = ctx.weeks[-1] if ctx.weeks else None
    span = (
        {"date_from": week.isoformat(), "date_to": (week + timedelta(6)).isoformat()}
        if week
        else None
    )
    m = ctx.months

    def day(d, tag):
        return _say_day(ctx, d, tag)[0]

    def wk(tag):
        return say_week(week, ctx.today, "상대" if ctx.rng(tag).random() < 0.5 else "날짜")

    it = iter(charts)
    nxt = lambda: next(it, None)  # noqa: E731
    l1 = [
        ("일정", [(f"{day(consult, 'l1a')} 예약 몇 건 잡혀 있어?", sc.C("query_schedule", date_from=consult, date_to=consult)),
                ("그중에 상담은 몇 건이야?", sc.C("query_schedule", date_from=consult, date_to=consult, type="consult"))]),
        ("노쇼", [(f"{day(past, 'l1b')} 노쇼 몇 건이었어?", sc.C("query_schedule", date_from=past, date_to=past, status="noshow")),
                ("취소된 건 몇 건이야?", sc.C("query_schedule", date_from=past, date_to=past, status="cancelled"))]) if past else None,
        ("미예약 칩", [("노쇼 내고 다시 예약 안 잡은 분들 뽑아 줘", sc.C("missed_patients", chip="noshow")),
                    ("다른 치과 다닌다고 한 분들은?", sc.C("missed_patients", chip="other_clinic"))]),
        ("일계표", [(f"{int(m[-1][5:])}월 일계표에 안 맞는 날 있어?", sc.C("recon_days", month=m[-1])),
                 (f"{int(m[0][5:])}월은?", sc.C("recon_days", month=m[0]))]) if len(m) >= 2 else None,
        ("청구 목록", [("재심 기한 얼마 안 남은 청구 있어?", sc.C("claim_items", kind="appeal_soon")),
                    ("청구 전에 상병 경고 뜬 것도 보여 줘", sc.C("claim_items", kind="pre_claim_warning"))]),
        ("준비표", [(f"{day(d1, 'l1c')} 준비표 보여 줘", sc.C("prep_rows", date=d1)),
                 (f"{day(d2, 'l1d')}{josa(day(d2, 'l1d'), '은/는')}?", sc.C("prep_rows", date=d2))]) if d1 != d2 else None,
        ("통화", [(f"{wk('l1e')} 통화 목록 보여 줘", sc.C("find_calls", **span)),
                ("그중에 예약 원한 통화만 추려 줘", sc.C("find_calls", **span, wants_appt=True))]) if span else None,
    ]  # fmt: skip
    c = nxt()
    if c:
        l1.append(("환자", [(f"{c} 환자 다음 예약 언제야?", sc.C("query_patient", chart_no=c)),
                           ("이 환자 청구 내역도 보여 줘", sc.C("query_claims", chart_no=c))]))  # fmt: skip
    cs = [nxt() for _ in range(7)]
    l2 = [
        ("미수", [(f"{day(d1, 'l2a')}에 오는 분들 중에 미수 있는 분 있어?", sc.C("prep_rows", date=d1)),
                ("미수 남은 분들한테 연락 돌리려는데 몇 명 뽑아 줘", sc.C("missed_patients", chip="balance"))]),
        ("미수", [(f"{cs[0]} 환자 미수 얼마야?", sc.C("query_patient", chart_no=cs[0])),
                (f"{day(d2, 'l2b')} 오는 분 중에 미수 있는 사람은?", sc.C("prep_rows", date=d2))]) if cs[0] else None,
        ("미수", [("미수 있는 환자 중에 연락할 사람 몇 명만 뽑아 줘", sc.C("missed_patients", chip="balance")),
                (f"{cs[1]} 환자는 미수 얼마 남았어?", sc.C("query_patient", chart_no=cs[1]))]) if cs[1] else None,
        ("미수", [(f"{day(d1, 'l2i')} 미수 있는 환자 예약 몇 건이야?", sc.C("query_schedule", date_from=d1, date_to=d1, has_unpaid_balance=True)),
                ("그분들 이름이랑 시간 좀 알려 줘", sc.C("prep_rows", date=d1))]),
        ("주의사항", [(f"{day(d2, 'l2c')} 환자들 중에 주의사항 있는 분 알려 줘", sc.C("prep_rows", date=d2)),
                   (f"{cs[2]} 환자 주의사항은 뭐야?", sc.C("query_patient", chart_no=cs[2]))]) if cs[2] else None,
        ("알레르기", [(f"{cs[3]} 환자 알레르기 있어?", sc.C("query_patient", chart_no=cs[3])),
                   (f"{day(d1, 'l2d')} 오는 분 중에 알레르기 있는 분은?", sc.C("prep_rows", date=d1))]) if cs[3] else None,
        ("삭감", [("삭감된 청구 목록 보여 줘", sc.C("claim_items", kind="adjusted")),
                (f"{cs[4]} 환자 청구도 삭감된 거 있어?", sc.C("query_claims", chart_no=cs[4]))]) if cs[4] else None,
        ("청구", [(f"{cs[5]} 환자 청구 내역 보여 줘", sc.C("query_claims", chart_no=cs[5])),
                ("청구 전에 걸리는 건 전체로 몇 건이야?", sc.C("claim_items", kind="pre_claim_warning"))]) if cs[5] else None,
        ("재심", [("재심 넣어야 하는 청구 중에 기한 임박한 거 보여 줘", sc.C("claim_items", kind="appeal_soon")),
                (f"{cs[6]} 환자 청구 결과는 어떻게 나왔어?", sc.C("query_claims", chart_no=cs[6]))]) if cs[6] else None,
        ("통화", [(f"{wk('l2e')} 통화 목록 보여 줘", sc.C("find_calls", **span)),
                (f"{wk('l2f')} 통화로 예약 원했는데 안 잡힌 분은?", sc.C(sc.UNBOOKED, **span))]) if span else None,
        ("통화", [(f"{wk('l2g')} 예약 원했는데 아직 못 잡은 분 있어?", sc.C(sc.UNBOOKED, **span)),
                (f"{wk('l2h')} 전화 온 거 전부 보여 줘", sc.C("find_calls", **span))]) if span else None,
    ]  # fmt: skip
    return [t for t in l1 if t], [t for t in l2 if t]


def shape_topics(ctx: Ctx, shape: str, n: int, topics: list):
    """L1·L2 — 주제 표에서 난수 차례로 n개(정답이 서는 것만)"""
    rng = ctx.rng(f"{shape}:order")
    order = list(range(len(topics)))
    rng.shuffle(order)
    out = []
    for i in order:
        if len(out) == n:
            break
        name, pairs = topics[i]
        turns = [sc.U(text, call) for text, call in pairs]
        gold = ctx.gold(turns)
        if gold is not None:
            charts = {c["args"].get("chart_no") for _, c in pairs} - {None}
            ctx.used |= charts
            out.append((gold, [_meta("lookup", topic=name) for _ in pairs]))
    return out


def base_delegate_words(base: list[dict], words: list[str]) -> set[str]:
    """기존 평가셋 문서 질문 턴(ask_records) 문장에 든 낱말 — 문장은 출력하지 않는다"""
    texts = [t["user"] for s in base for t in s["turns"] if "ask_records" in t["gold"]["tools"]]
    return {w for w in words if any(w in x for x in texts)}


def shape_docs(ctx: Ctx, shape: str, n: int, skip: set[str]):
    """D1(문서 질문 둘)·D2(청구·보험·서류·통화·미수 낱말이 든 문서 질문 → 문서 질문이거나 같은 낱말의 조회) — DOC_TOPICS"""
    topics = [t for t in ctx.doc_topics if t["shape"] == shape and t["word"] not in skip]
    rng = ctx.rng(f"{shape}:order")
    rng.shuffle(topics)
    week = ctx.weeks[-1] if ctx.weeks else None
    span = (
        {"date_from": week.isoformat(), "date_to": (week + timedelta(6)).isoformat()}
        if week
        else None
    )
    out = []
    for topic in topics:
        if len(out) == n:
            break
        turns = [sc.U(q, sc.ASK) for q, _ in topic["asks"]]
        if "lookup" in topic:
            text, tool, args = topic["lookup"]
            if isinstance(args, str):
                if span is None:
                    continue
                args = span | ({"wants_appt": True} if args == "week_wants" else {})
                text = fill(
                    text, week=say_week(week, ctx.today, "상대" if rng.random() < 0.5 else "날짜")
                )
            turns.append(sc.U(text, sc.C(tool, **args)))
        gold = ctx.gold(turns)
        if gold is not None:
            meta = [_meta("lookup", topic=topic["word"], doc=topic["doc"]) for _ in turns]
            out.append((gold, meta))
    return out


def doc_problems(conn, topics: list[dict] = DOC_TOPICS) -> list[str]:
    """topics(기본 DOC_TOPICS)의 근거 문장이 그 문서 본문(굵게 표시 ** 뺌)에 없으면 그 질문 — 답이 본문에 없는
    질문은 0이어야"""
    body = {
        r[0]: r[1].replace("**", "")
        for r in conn.execute("SELECT id, body FROM source.ax_documents")
    }
    return [
        f"{t['doc']} {q}"
        for t in topics
        for q, evidence in t["asks"]
        if evidence not in body.get(t["doc"], "")
    ]


# ── 분할 하나 만들기 ─────────────────────────────────────────


def _prefs(n: int, lens: list, poss: list, names: list | None = None) -> list[dict]:
    return [
        {"len": lens[i % len(lens)], "pos": poss[i % len(poss)]}
        | ({"name": names[i]} if names and i < len(names) else {})
        for i in range(n)
    ]


def build_split(
    conn, clinic: Clinic, split: str, seed, base: list[dict], reserved: dict
) -> list[dict]:
    """분할 하나의 시나리오(모양 순서 EXT_SHAPE_COUNTS, id는 EXT_ID_START부터). 모양 수를 못 채우면 ValueError"""
    ctx = Ctx(conn, clinic, split, seed, base, reserved)
    want = EXT_SHAPE_COUNTS[split]
    made = make_shapes(ctx, want, base)
    short = {s: (len(made.get(s, [])), k) for s, k in want.items() if len(made.get(s, [])) != k}
    if short:
        raise ValueError(f"{split} 모양 수 모자람: {short}")
    return assemble(ctx, made, want)


def make_shapes(ctx: Ctx, want: dict[str, int], base: list[dict]) -> dict[str, list]:
    """모양마다 want만큼(못 채우면 있는 만큼) 만든다 — {모양: [(gold, metas)…]}. 모양 차례가 환자를 나눠 갖는 차례"""
    split = ctx.split
    made: dict[str, list] = {}
    slots = list_slots(ctx)
    # 목록 뒤 예약 — B3(차트 없음 목록) 먼저, 그 목록의 (차트 없음) 사람으로 F3
    made["B3"], nc_slot = shape_b3(ctx, want["B3"], slots)
    made["F3"] = shape_f3(ctx, want["F3"], nc_slot)
    # 목록 뒤 되묻기(B5a) — 초안 없음 턴이 가운데 자리를 얻게 R2·B1보다 먼저
    n_list = 2 if want["B5a"] >= 4 else 0
    made["B5a"] = shape_b5a(ctx, want["B5a"], ctx.extra["ask_back"], slots, n_list)
    made["R2"] = shape_list_book(
        ctx, "R2", want["R2"], slots,
        _prefs(want["R2"], ["5줄 이하", "6~11줄", "12줄 이상"], ["가운데(3~5)", "앞(1~2)", "뒤(6~)"]),
    )  # fmt: skip
    names = None
    if split in ctx.name_mix:  # B3에서 쓴 같은 이름 수를 빼고 B1이 나머지
        have = Counter(_bucket_name(m[1]["same_name"]) for _, m in made["B3"])
        left = Counter(ctx.name_mix[split]) - have
        names = [b for b, k in sorted(left.items()) for _ in range(k)]
    made["B1"] = shape_list_book(
        ctx, "B1", want["B1"], slots,
        _prefs(want["B1"], ["6~11줄", "12줄 이상"], ["뒤(6~)", "앞(1~2)", "가운데(3~5)"], names),
    )  # fmt: skip
    made["B2"] = shape_b2(ctx, want["B2"])
    made["B4"] = shape_b4(ctx, want["B4"], ctx.extra["ask_back"])
    made["F4"] = shape_f4(
        ctx, want["F4"], ctx.extra["ask_back"], n_three=min(2, math.ceil(want["F4"] / 2))
    )
    made["F5"] = shape_f5(ctx, want["F5"], ctx.extra["ask_back"])
    hom = sorted(ctx.homonyms)
    ctx.rng("homonym").shuffle(hom)
    made["L3m"] = shape_homonym(ctx, "L3m", want["L3m"], hom)
    made["B5b"] = shape_homonym(
        ctx, "B5b", want["B5b"], [h for h in hom if not set(ctx.homonyms[h]) & ctx.used]
    )
    made["B5c"] = shape_b5c(ctx, want["B5c"], ctx.extra["ambiguous"])
    made["F1"] = shape_f1(ctx, want["F1"], ctx.pool["refuse"])
    made["F2"] = shape_f2(ctx, want["F2"], ctx.pool["refuse"])
    made["R1"] = shape_r1(ctx, want["R1"], n_three=math.ceil(want["R1"] / 3))
    made["L3s"] = shape_l3s(ctx, want["L3s"], ctx.pool["lookup"] + ctx.pool["refuse"])
    l1, l2 = ctx.lookup_topics(ctx.free(ctx.pool["lookup"] + ctx.pool["reference"]))
    made["L1"] = shape_topics(ctx, "L1", want["L1"], l1)
    made["L2"] = shape_topics(ctx, "L2", want["L2"], l2)
    skip = base_delegate_words(base, [t["word"] for t in ctx.doc_topics])
    made["D1"] = ctx.docs("D1", want["D1"], skip)
    made["D2"] = ctx.docs("D2", want["D2"], skip)
    return made


def assemble(ctx: Ctx, made: dict[str, list], want: dict[str, int]) -> list[dict]:
    """군더더기를 붙이고 시나리오로(모양 순서 want, id는 EXT_ID_START부터)·턴 카드 meta"""
    split = ctx.split
    _fillers(ctx, made)
    out, sid = [], EXT_ID_START[split]
    for shape in want:
        for gold, metas in made[shape]:
            out.append(
                {
                    "id": f"as-{sid:03d}",
                    "split": split,
                    "type": EXT_SHAPE_TYPES[shape],
                    "shape": shape,
                    "meta": {"turns": metas},
                    "turns": gold,
                }
            )
            sid += 1
    _card_meta(out)
    return out


def _fillers(ctx: Ctx, made: dict) -> None:
    """군더더기 둘째 문장 — 초안 턴·초안 없음 턴에 FILLER_QUOTA만큼(문서 질문 턴은 질문 글이 바뀌어 뺌)"""
    rng = ctx.rng("filler")
    for role, k in ctx.filler_quota[ctx.split].items():
        spots = [
            (gold, metas, i)
            for shape in made
            for gold, metas in made[shape]
            for i, m in enumerate(metas)
            if m["role"] == role
        ]
        rng.shuffle(spots)
        texts = list(ctx.fillers)
        rng.shuffle(texts)
        for n, (gold, metas, i) in enumerate(spots[:k]):
            main = gold[i]["user"]
            end = "" if main[-1] in ".?!" else "."
            gold[i]["user"] = f"{main}{end} {texts[n % len(texts)]}"
            metas[i]["filler"] = True


def _card_meta(scenarios: list[dict]) -> None:
    """턴마다 대화에 있는 카드 종류(가장 최근에 카드를 낸 턴 기준)와 턴 번호를 meta에 적는다"""
    for s in scenarios:
        card = "없음"
        for n, (t, m) in enumerate(zip(s["turns"], s["meta"]["turns"], strict=True), 1):
            m["turn"] = n
            m["card"] = card
            tools = set(t["gold"]["tools"])
            if "free_slots" in tools:
                card = "빈 시간"
            elif tools & LIST_TOOLS or m.get("many"):
                card = "목록"
            elif "query_patient" in tools:
                card = "환자 한 장"
            elif "ask_records" in tools or tools - {"draft_appointment"}:
                card = "기타 조회"


# ── 검사·표 ──────────────────────────────────────────────────

DIMS = {
    "card": lambda m: m.get("card"),
    "turn": lambda m: str(m.get("turn")),
    "date": lambda m: m.get("date"),
    "time": lambda m: m.get("time"),
    "list_len": lambda m: _bucket_len(m.get("list_len")),
    "pos": lambda m: _bucket_pos(m.get("pos")),
}


def spread(scenarios: list[dict]) -> dict[str, dict[str, Counter]]:
    """흩기 표 — 겉모양 값마다 초안·초안 없음 턴 수"""
    out = {d: defaultdict(Counter) for d in DIMS}
    for s in scenarios:
        for m in s["meta"]["turns"]:
            if m["role"] not in ("draft", "no_write"):
                continue
            for d, f in DIMS.items():
                v = f(m)
                if v is not None:
                    out[d][v][m["role"]] += 1
    return out


def spread_problems(table: dict) -> list[str]:
    bad = []
    for d, by in table.items():
        for v, c in by.items():
            if v in CHECK_EXEMPT.get(d, ()):
                continue
            if c.total() > SPREAD_MIN and (not c["draft"] or not c["no_write"]):
                bad.append(f"{d}={v}: 초안 {c['draft']} · 초안 없음 {c['no_write']}")
    return bad


def template_problems(scenarios: list[dict]) -> list[str]:
    uses = Counter(m["tpl"] for s in scenarios for m in s["meta"]["turns"] if m.get("tpl"))
    return [f"틀 {t} {k}번" for t, k in sorted(uses.items()) if k > TEMPLATE_MAX_USES]


def summary(scenarios: list[dict]) -> dict:
    """모양별 수·턴 수·초안 턴·초안 없음 턴·별칭·고쳐 부르는 이름·군더더기·같은 이름 구간(B1·B3)"""
    turns = [m for s in scenarios for m in s["meta"]["turns"]]
    names = Counter(
        _bucket_name(m["same_name"])
        for s in scenarios
        if s["shape"] in ("B1", "B3")
        for m in s["meta"]["turns"]
        if m.get("same_name")
    )
    return {
        "scenarios": len(scenarios),
        "shapes": dict(Counter(s["shape"] for s in scenarios)),
        "types": dict(Counter(s["type"] for s in scenarios)),
        "turns": len(turns),
        "draft": sum(m["role"] == "draft" for m in turns),
        "no_write": sum(m["role"] == "no_write" for m in turns),
        "lookup": sum(m["role"] == "lookup" for m in turns),
        "alias": sum(bool(m.get("alias")) for m in turns),
        "fix": sum(bool(m.get("fix")) for m in turns),
        "filler": sum(bool(m.get("filler")) for m in turns),
        "same_name_B1_B3": dict(names),
    }


def _print_table(table: dict) -> None:
    for d, by in table.items():
        cells = ", ".join(f"{v} {c['draft']}/{c['no_write']}" for v, c in sorted(by.items()))
        print(f"  {d}: {cells}")


# ── CLI ─────────────────────────────────────────────────────


def path() -> Path:
    return output_paths()["assistant_scenarios"].with_name(EXT_FILE)


def build(conn, clinic: Clinic, base: list[dict], reserved: dict, seed) -> list[dict]:
    """dev2 → test2. test2에서 실패하면 내용 없이 모양 이름만 알린다"""
    out = build_split(conn, clinic, "dev2", seed, base, reserved)
    try:
        out += build_split(conn, clinic, "test2", seed, base, reserved)
    except ValueError as e:
        shapes = re.findall(r"'(\w+)': \(\d+, \d+\)", str(e))
        raise ValueError(f"test2 만들기 실패(내용 숨김) — 모자란 모양 {shapes}") from None
    return out


def _dump(scenarios: list[dict]) -> str:
    return json.dumps(scenarios, ensure_ascii=False, indent=2) + "\n"


def export(scenarios: list[dict], file: Path) -> None:
    """dev2 문장을 턴 순서대로(모양·턴 역할 표시) — 사람이 읽기"""
    lines = ["# dev2 문장 (evaluation/assistant_scenarios2.py export)", ""]
    for s in scenarios:
        if s["split"] != "dev2":
            continue
        lines.append(f"## {s['id']} {s['shape']} ({s['type']})")
        for n, (t, m) in enumerate(zip(s["turns"], s["meta"]["turns"], strict=True), 1):
            g = t["gold"]
            end = g["end"]
            what = (
                f"초안 {end['draft']['chart_no']} {end['draft']['date']} {end['draft']['start_range']}"
                if end and "draft" in end
                else "초안 없음"
                if end
                else "조회"
            )
            tools = ",".join(g["tools"]) or "-"
            lines.append(f"{n}. {t['user']}  — [{m['role']}] {tools} · {what}")
        lines.append("")
    file.write_text("\n".join(lines), encoding="utf-8")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("cmd", choices=("build", "check", "export"))
    p.add_argument("file", nargs="?", help="export 파일")
    args = p.parse_args(argv)
    paths = output_paths()
    base = json.loads(paths["assistant_scenarios"].read_text(encoding="utf-8"))
    reserved = json.loads(
        paths["assistant_scenarios"].with_name(RESERVED_FILE).read_text(encoding="utf-8")
    )
    target = path()
    if args.cmd == "export":
        export(json.loads(target.read_text(encoding="utf-8")), Path(args.file))
        print(f"dev2 문장 → {args.file}")
        return 0
    conn = sc.gold_conn(paths["source"], paths["app"])
    try:
        scenarios = build(conn, load_clinic(), base, reserved, _seed())
        no_answer = doc_problems(conn)
    finally:
        conn.close()
    if args.cmd == "build":
        target.write_text(_dump(scenarios), encoding="utf-8")
        for split in EXT_FILES[EXT_FILE]:
            info = summary([s for s in scenarios if s["split"] == split])
            if split != "dev2":  # test2는 수만
                info = {k: info[k] for k in ("scenarios", "shapes", "turns", "draft", "no_write")}
            print(split, info)
        print(f"{len(scenarios)}개 → {target}")
        return 0
    bad = [f"답이 본문에 없는 문서 질문: {q}" for q in no_answer]
    print(
        f"문서 질문 후보 {sum(len(t['asks']) for t in DOC_TOPICS)}개 — 본문 근거 없음 {len(no_answer)}개"
    )
    old = json.loads(target.read_text(encoding="utf-8")) if target.exists() else []
    if old != scenarios:
        bad.append(f"JSON이 지금 데이터와 다름(개수 {len(old)} → {len(scenarios)})")
    ctx = SimpleNamespace(assistant_scenarios=paths["assistant_scenarios"])
    bad += [f"verify 구성: {v}" for v in check_assistant_ext_scenarios(None, ctx)]
    iso = check_assistant_ext_isolation(None, ctx)
    bad += [f"verify 격리 {len(iso)}건"] if iso else []
    for split in EXT_FILES[EXT_FILE]:
        part = [s for s in scenarios if s["split"] == split]
        problems = spread_problems(spread(part)) + (
            template_problems(part) if split == "dev2" else []
        )
        info = summary(part)
        if split == "dev2":
            print("dev2", info)
            print("dev2 흩기 표(초안/초안 없음):")
            _print_table(spread(part))
            bad += [f"dev2 {x}" for x in problems]
        else:  # test2는 내용 없이 수·통과 여부만
            print(
                "test2",
                {k: info[k] for k in ("scenarios", "shapes", "turns", "draft", "no_write")},
            )
            print(f"test2 흩기·틀 검사: {'통과' if not problems else f'실패 {len(problems)}건'}")
            bad += [f"test2 흩기 실패 {len(problems)}건"] if problems else []
    print("\n".join(bad) if bad else "확장 평가셋 검사 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

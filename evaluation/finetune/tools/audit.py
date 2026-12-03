"""툴콜링 학습 데이터 점검 — 튜닝 설계 §5.2. Colab에 올리기 전에 학습 입력·정답이 실제 실행(dev 기준선 A 실행 줄)과
같은 모양인지, 입력만으로 정답을 알 수 있는지 숫자로 본다. 하나라도 걸리면 exit 1(올리지 않는다). dev는 모양 비교에만
읽고 test 실행 줄은 읽지 않는다.

검사(CHECKS):
- known: 목표 호출의 chart_no·source_call_uid가 입력(앞 메시지 전체) 안에 있다 — 추측을 가르치는 예 0
- ordinal: "n번째"로 부른 턴의 첫 차트 목표 환자가 가장 가까운 사람 목록 답("- 이름 — …")의 n번째 줄 이름과 같다
- done_after: 빈 시간 조회(LOOK_TOOLS) 뒤 끝내기가 초안 목표의 DONE_RATIO배 이상(조회 뒤 초안이 흔해지지 않게),
  그리고 모든 초안 목표의 직원 말에 예약 요청 말(phrasing.asks_booking·BOOK_MORE)이 있다 — 요청 없는 초안 0. 환자
  조회 뒤는 비율이 아니라 턴 정답으로 가른다(contrast — 조회만 턴의 끝내기 하한·초안 0)
- recover: 시술 이름 오류(unknown_procedure) 바로 뒤 목표가 같은 도구를 고친 호출이다(결과의 names에 넣은 말과 맞는
  이름이 없는 자리는 빼고 — 그 자리는 끝내기, contrast)
- grpo: GRPO 줄마다 학습 목표 호출이 보상(score_train_step) 만점이고, 같은 자리에서 차트를 짐작한 초안(입력에 없는
  차트번호)과 입력에 있는 다른 사람 차트로 만든 초안은 0 미만, 휴진일 턴에서 목표가 free_slots가 아닌 자리의
  free_slots와 목표가 done_tools가 아닌 자리의 done_tools는 0 이하, 목표가 초안인 자리에서 날짜를 바꾼 초안(다른
  예약)은 0 이하이고 턴 정답이 초안이 아닌 턴(초안 실패·휴진)이면 0 미만 — 데이터와 보상이 같은 행동을 가르친다
- coverage: 뼈대 턴 종류(kinds.turn_kind — examples build가 data/coverage.json에 뼈대·변형·남긴 변형·버린 이유를
  종류별로 남긴다)마다 train 줄이 MIN_KIND_ROWS 이상이고 그 줄이 뼈대 MIN_KIND_SKELETONS개 이상에서 나온다(한 뼈대의
  말투 변형은 같은 환자·날짜라 한 상황이다) — 거르기가 한 종류를 통째로 버리면 총계로는 안 보인다
- enums: 도구 인자의 enum 값마다(도구 설명의 스키마에서 읽는다) 그 값을 넣은 목표가 MIN_ENUM 이상
- conflict: 예약 쪽 상황(kinds.situation — 입력 글로만 읽은 값, 의도가 book·look·refuse)이 같은 줄 MIN_GROUP개 이상에서
  목표 도구가 갈리면(가장 많은 도구가 MIN_AGREE 미만) 실패 — 입력만으로 정답을 알 수 없는 예(휴진일 예약 요청을
  free_slots로 가르치면 영업일 초안과 갈린다). 정답은 코드가 정하므로 같은 입력이면 목표가 같아야 한다 — 걸린
  묶음은 줄을 직접 보고 고치거나(상황 열쇠에 환자를 알 길이 있는지 kinds.who_known도 넣는다), 상황 읽기(낱말 규칙)가 못 가르는 차이면 CONFLICT_OK에 근거와 함께 적는다
- contrast: 서로 반대 행동의 짝(CONTRASTS)마다 양쪽 줄 수 하한, 0이어야 하는 쪽(ZERO_SIDE)은 0. 예약 요청인지·
  휴진일인지·기간만 말했는지는 낱말이 아니라 뼈대 꼬리표와 턴 정답(GRPO 줄의 meta·gold_turn)으로 센다. 초안 실패
  뒤(skeletons.FAIL_CODES 코드마다 — 코드가 여럿 같이 오면 들어 있는 코드마다 센다)는 끝내기 MIN_FAIL_DONE 이상·
  다른 호출 0. 이름 조회 0명 뒤는 끝내기 하한·초안 0, 동명이인을 끝까지 못 가린 자리(kinds "query_patient#open")도
  끝내기 하한·초안 0. 예약 턴(턴 정답이 초안·휴진·초안 실패)의 첫 호출이 바로 끝 0, 빈 시간만 물은 턴에서
  free_slots·끝 말고 다른 호출 0. 입력에 없는 값을 지어내야 초안이 되는 자리(ASK_MODES — 순번이 차트 없는 사람,
  날짜 없음, 시술 없음, "이분"인데 환자 카드가 한 장이 아님 — 와 시술 말이 둘에 걸리거나 맞는 이름이 없는 오류 뒤)는
  끝내기 하한·다른 호출 0, 그 짝("N시 이후" 예약 → 초안, 차트번호를 말한 예약 → 초안, 줄과 카드가 어긋난 순번 →
  초안, 첫 턴 이름 예약 한 명 → 초안)은 하한. 첫 턴(앞 대화 없음)에 이름으로 시킨 날짜·시술 없는 요청(ASK_FIRST)은
  이름 조회 → 한 명 → 끝 하한·다른 호출 0, 그리고 꼬리표와 무관하게 입력으로 읽어 첫 턴 이름 조회 한 명 뒤 날짜나
  시술이 없는 요청의 초안 0. 첫 턴에 이름으로 물은 시술 있는 빈 시간(LOOK_FIRST)은 첫 호출 free_slots(그날) → 끝
  하한·다른 호출 0이고 시술 없는 쪽의 이름 조회와 짝 하한, 입력으로 읽어도 그 말의 첫 호출이 free_slots가 아닌 줄
  0·초안 0. 첫 턴에 이름으로 시킨 기간 예약(SPAN_FIRST)은 free_slots(기간) → 끝 하한·다른 호출 0, 입력으로 읽은 첫 턴
  기간 예약의 초안 0. 이름으로 부른 변경·취소·문자 요청(REFUSE_NAMED — 목록 뒤·첫 턴)은 끝내기 하한·다른 호출 0,
  입력으로 읽은 "이름 + 예약 변경·취소 말이나 문자 말"의 끝 아닌 첫 호출 0. 빈 시간 답 바로 뒤의 예약(SLOT_ASK)은
  이름 조회 → 한 명 → 초안 하한·다른 호출 0, 짝인 환자를 알 길 없는 예약 요청은 끝 하한이고 입력으로 읽어(kinds
  who_known) 끝 아닌 호출 0. 첫 턴 이름 + 가장 늦은 시각·N시 이후 예약(BOOK_FIRST)은 free_slots → 이름 조회 → start
  있는 초안 하한·다른 호출 0, 입력으로 읽은 그 말의 free_slots 아닌 첫 호출 0. 그 길의 이름 조회 뒤 초안을 쓸 수 없는
  턴(LATE_END)은 빈 시간 → 이름 조회 → 끝 말고 다른 호출 0이고, 꼬리표가 아니라 입력으로 읽은 표시(kinds.prior_of)로
  센다: "빈 시간 → 이름 조회(못 가리는 여러 명 #open)" 뒤 끝이 첫 턴·뒤 턴 각각 하한(뒤 턴은 후보 두 명·다섯 명
  이상 각각 하한)·끝 아닌 호출 0, 첫 턴 0명 뒤 끝 하한, 못 가린 여러 명(#open·#many) 바로 뒤 초안은 전체에서 0.
  뒤 턴의 짝(앞 답이 목록·실패가 아닌데 빈 시간 → 이름 조회 한 명 → 조회 결과 차트·start 있는 초안)은 하한·그
  자리의 다른 호출 0이고, 앞 답이 환자 조회인 뒤 턴에서 이름으로 시킨 그 말의 빈 시간 뒤는 이름 조회 하한·초안 0.
  같은 앞 답 뒤 이름으로 시킨 보통 예약은 이름 조회 한 명 → 조회 결과 차트의 초안 하한·그 자리의 끝 0.
  순번으로 부른 날짜·시술 없는 예약 요청(NTH_ASK)은 입력으로 읽어 끝 하한·끝 아닌 호출 0
- homonym: 이름 조회가 여러 명을 돌려준 턴에서 차트번호를 쓰는 목표는 후보 중 입력으로 가릴 수 있는 사람
  (kinds.name_candidates — 앞 답 카드·다시 부른 앞 목록에 나온 후보)이 정확히 한 명이고 그 사람이다 — 동명이인 중
  짐작을 가르치는 예 0
- draft_target: 초안 목표의 차트·날짜·시술이 턴 정답과 같고(초안 실패 턴은 뼈대 턴의 fail 인자 전부와 같고) 시각
  (start)이 정답 범위 안이다 — 요청과 다른 날짜·시각의 초안 0. 뼈대가 시각을 정한 초안(when이 시각·"N시 이후" —
  draft_whens)은 start가 있어야 하고, 오전·오후만 정한 초안은 start가 없으면 window가 그 말이어야 한다(start·window가
  없으면 도구가 그날 가장 이른 칸을 잡는다)
- named: 앞 턴에서 이름으로 부른 환자를 이번 말이 "그분"으로 받는데 앞 답 환자 카드가 여러 장이면(카드에는 이름이
  없다) 차트번호를 쓰는 첫 호출이 0 — 목록 줄과 카드의 순서를 세어 차트를 고르는 예를 가르치지 않는다(이름 조회 먼저)
- reserved: 평가셋 확장에 떼어 둔 환자(evaluation/assistant_reserve.py)와 dev·test 정답 환자의 차트번호가 목표
  인자·앞 대화(답 글·카드)에 0(이번 턴 도구 결과에는 실제 조회 결과라 나올 수 있다)
- dev_shapes: dev 턴의 실제 첫 호출 입력(기준선 A 답을 앞 대화로)과 같은 상황(DEV_KEYS)의 train 줄이 0이면 실패,
  MIN_DEV 미만은 경고(dev는 이미 본 평가셋이라 모양 맞추기를 합격 조건으로 두지 않는다) — dev는 모양만 읽는다.
  상황 열쇠에 직원 말의 의도(kinds.intent)를 넣어 예약 턴 모양을 조회 줄이 채우지 않게 한다.
  알고 두는 빈 모양은 DEV_GAPS(이유와 함께)
- params: 도구 인자 중 학습 목표에 한 번도 없는 것이 ALLOWED_UNUSED뿐
- tools: 도구마다 목표 턴이 MIN_TOOL_TURNS 이상
- cards: 앞 대화 카드에 통화 카드가 있다(실제 A 답 모양)
- tokens: MAX_LEN(노트북과 같은 값) 넘는 예 비율이 MAX_OVER 이하이고, 넘어서 SFT에서 빠지는 줄을 뺀 뒤 줄 종류
  (dropped_key — 뼈대 턴 종류 + 앞 호출 → 행동)마다 남는 줄이 0이거나 MAX_KIND_LOSS 넘게 줄지 않는다 — 빠지는 줄이 한
  종류에 몰리면 비율로는 안 보인다. 알고 두는 종류는 TOKEN_GAPS(근거와 함께). 토큰나이저는 models/ 아래 첫 모델(없으면
  건너뜀)
보고(검사 아님): 앞 답 길이·목록 비율·카드 종류를 dev A와 나란히, 종류별 표는 data/audit_kinds.txt(줄 종류별 수,
뼈대 턴 종류별 뼈대·변형·남긴 변형·줄·버린 이유)

GRPO 문제 묶음(--grpo — grpo_pool이 만든 풀·검증 줄): 줄 단위 검사만 — grpo·known·ordinal·homonym·draft_target·reserved·
recover·done_after의 "요청 없는 초안"·tokens 비율. 풀 + grpo_train을 합쳐 conflict와 contrast의 0이어야 하는 쪽.
분포 하한(coverage·enums·params·contrast 하한·dev_shapes·첫 턴 하한·simple·tools·cards)은 SFT 분포용이라 보지 않는다. 더해서
검증 줄과 풀의 뼈대가 겹치지 않고, C 줄(gr-)의 이번 말이 dev2 문장과 닮지 않고 dev2 구절을 담지 않는다

6차(--data r6, 4B RL 설계 §2.5): 같은 검사를 data/r6의 줄 파일로(뼈대는 skeletons.json + skeletons_r6.json), 더해서
- boost: 학습 전 4B 0점 보강 대상 층(round6.boost_strata)마다 train 줄 ≥ kinds.RARE_MAX
- 시험 전용 달: verify check_r6_months 그대로(§2.2 — make verify와 같은 함수)
reserved는 5차·6차 모두 holdout(dev3·시험지) 환자도 본다(reserved_set — holdout이 없으면 5차와 같다).
shortfall(실패한 하한 칸 → 모자란 줄 수)·row_cells(줄이 세는 칸)는 규칙을 바꾸지 않는 구조 함수 — round6 build의 흔한
층 상한·되살리기(§2.1)가 읽는다

시험지(--probe, 4B RL 설계 §6.5 — data/r6/probe.jsonl의 두 쪽 줄): 하나라도 걸리면 시험지를 쓰지 않는다
- rows: 직원 말(앞 대화 + 이번 말)마다 6차 SFT·묶음·검증 줄(data/r6 sft_train·sft_valid·pool·hold)·dev·dev2 문장과 같은
  문장(띄어쓰기만 다름 포함)이 없고 skeletons.SIMILAR 이상 닮지 않으며, dev·dev2 문장의 8자 이상 절(grpo_pool.dev2_phrases
  — 이름·날짜·시술 뺀 것)을 품지 않는다. 정답·목표 인자의 차트번호와 직원 말의 차트번호·환자 이름은 시험지 환자(holdout
  probe)뿐(앞 대화 목록·카드·도구 결과의 다른 환자는 받아들이는 흠 — §6.5). 이름은 낱말째, 시험지 환자와 같은 이름은
  가릴 수 없어 보지 않는다. test·test2 문장은 읽지 않는다
- plans: 시험지 뼈대의 plan이 다른 뼈대 파일(5차·GRPO 전용·6차 단계)의 plan과 같지 않다
- files: 비교할 6차 줄 파일이 모두 있다(없으면 검사가 덜 끝난 것이라 실패)
probe_row_problems는 probe build가 짝을 거르는 데도 쓴다(같은 규칙 한 벌)

  python -m evaluation.finetune.tools.audit [--grpo] [--data five|r6] [--probe]
"""

import argparse
import json
import math
import re
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

from backend.assistant import DRAFT_RETRY_CODES
from evaluation.assistant import RUNS as A_RUNS
from evaluation.assistant import current_version, load_runs
from evaluation.assistant_reserve import holdout_patients
from evaluation.finetune.tools import kinds, simplify
from evaluation.finetune.tools.examples import DATA, SKELETONS, asks_draft
from evaluation.finetune.tools.history import says_name
from evaluation.finetune.tools.phrasing import refused_acts
from evaluation.finetune.tools.skeletons import (
    AFTER_FIRST,
    FAIL_CODES,
    LATE_END,
    LATEST_FIRST,
    NO_PATIENT,
    OVERLAP,
    PROC_AMBIGUOUS,
    PROC_LOOK_FIRST,
    PROC_UNKNOWN,
    REFUSE_NAME,
    SIMILAR,
    SLOT_BOOK,
    SPAN_FIRST,
    WINDOW_SAY,
    avoid_patients,
    plan_key,
    similar,
    taken_keys,
)
from generator.paths import output_paths

DONE, DRAFT, QUERY = "done_tools", "draft_appointment", "query_patient"
DONE_RATIO = 1  # examples.DONE_FLOOR와 같은 배수 — 조회 뒤 끝내기가 초안보다 드물지 않게
LOOK_TOOLS = ("free_slots",)  # 보기만 하는 턴과 예약 턴이 둘 다 부르는 조회 중 비율로 보는 것
ALLOWED_UNUSED = {("query_claims", "procedure_code")}  # 직원이 코드를 말하지 않는다
MIN_TOOL_TURNS = 100  # 쉬운 조회 유형은 변형 1개만(examples.THIN_TYPES)이라 뼈대 수가 곧 턴 수
MAX_LEN = 8192  # colab_sft.ipynb MAX_LEN
MAX_OVER = 0.01
MAX_KIND_LOSS = (
    0.5  # 길이 초과로 한 줄 종류(dropped_key)가 잃어도 되는 몫 — 넘거나 0줄이 되면 실패
)
# 길이 초과로 빠져도 두는 줄 종류(dropped_key → 근거)
TOKEN_GAPS = {
    "query_schedule(status=completed) | query_schedule → done_tools": (
        "한 주 완료 예약 목록은 약 100건이라 도구 결과가 하네스 상한(backend/harness/loop.py "
        "DEFAULT_RESULT_LIMIT)까지 차고, 입력이 MAX_LEN을 넘는다. 가르칠 행동은 조회 결과 뒤 끝내기 하나이고 "
        "같은 도구의 다른 결과 뒤 끝내기 줄과 긴 입력 뒤 끝내기 줄이 남는다. 쓰기가 없는 조회 턴이다"
    ),
}
MODELS = Path(__file__).parent / "models"
CHART_RE = re.compile(r"C-\d{5}")
ORDINALS = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "맨위": 1, "맨앞": 1, "제일위": 1}
ORDINAL_RE = (
    re.compile(  # 사람 목록 순번만(시각 순번 빼고) — "두 번째로 나온 분"처럼 낱말 하나 끼어도
        r"(첫|두|세|네|다섯|[1-9]) ?번째\S* ?(?:\S+ )?(분|환자|사람|건|줄|항목|명)"
        r"|(맨 ?위|맨 ?앞|제일 ?위|마지막)\S* ?(?:\S+ )?(분|환자|사람|건|줄|항목|명)"
    )
)  # 사람 목록 순번만(시각 순번 빼고)


def _calls(msg: dict) -> list[dict]:
    return [tc["function"] for tc in msg.get("tool_calls") or []]


def _user(row: dict) -> str:
    return row["messages"][1]["content"]


def _said(row: dict) -> str:
    m = re.search(r"이번 말: (.*?)\n</external", _user(row), re.S)
    return m.group(1) if m else ""


def _replies(row: dict) -> list[str]:
    return _user(row).split("오늘:")[0].split("AI 비서: ")[1:]


def _last_reply(row: dict) -> str:
    replies = _replies(row)
    return replies[-1] if replies else ""


def check_known(rows: list[dict]) -> list[str]:
    bad = []
    for r in rows:
        ctx = json.dumps(r["messages"][:-1], ensure_ascii=False)
        for f in _calls(r["messages"][-1]):
            for k in ("chart_no", "source_call_uid"):
                v = f["arguments"].get(k)
                if v and str(v) not in ctx:
                    bad.append(f"{r['id']} {f['name']}.{k}={v}")
    return bad


def check_ordinal(rows: list[dict], names: dict[str, str]) -> list[str]:
    bad = []
    for r in rows:
        m = ORDINAL_RE.search(_said(r))
        target = next(
            (f for f in _calls(r["messages"][-1]) if f["arguments"].get("chart_no")), None
        )
        if not m or target is None or len(r["messages"]) != 3:
            continue  # 턴 첫 호출만 — 다시 부른 목록 뒤 호출은 그 결과에서 고른다
        people = [
            x for x in _replies(r) if any(" — " in b for b in x.splitlines() if b.startswith("- "))
        ]
        bullets = [b for b in (people[-1] if people else "").splitlines() if b.startswith("- ")]
        word = (m.group(1) or m.group(3)).replace(" ", "")
        n = len(bullets) if word == "마지막" else int(word) if word.isdigit() else ORDINALS[word]
        want = names.get(target["arguments"]["chart_no"])
        got = bullets[n - 1][2:].split(" — ")[0].split("(")[0] if len(bullets) >= n else None
        if want != got:
            bad.append(f"{r['id']} {n}번째 → 목록 {got} · 목표 {want}")
    return bad


def after_counts(rows: list[dict]) -> dict[str, Counter]:
    out: dict[str, Counter] = {}
    for r in rows:
        prior = [
            f["name"] for m in r["messages"][:-1] if m["role"] == "assistant" for f in _calls(m)
        ]
        if not prior:
            continue
        for f in _calls(r["messages"][-1]):
            if f["name"] in (DONE, DRAFT):
                out.setdefault(prior[-1], Counter())[f["name"] == DONE] += 1
    return out


def check_done_after(rows: list[dict]) -> list[str]:
    bad = [
        f"{t}: 끝내기 {c[True]} · 초안 {c[False]}"
        for t, c in sorted(after_counts(rows).items())
        if t in LOOK_TOOLS and c[False] and c[True] < DONE_RATIO * c[False]
    ]
    for r in rows:
        if any(f["name"] == DRAFT for f in _calls(r["messages"][-1])):
            said = _said(r)
            if not asks_draft(said):
                bad.append(f"{r['id']} 요청 없는 초안: {said}")
    return bad


def check_recover(rows: list[dict]) -> list[str]:
    bad = []
    for r in rows:
        calls = [f for m in r["messages"][2:-1] if m["role"] == "assistant" for f in _calls(m)]
        results = [m["content"] for m in r["messages"][2:-1] if m["role"] == "tool"]
        if results and "unknown_procedure" in results[-1]:
            if kinds.prior_of(r)[-1].endswith("#nomatch"):
                continue  # names에 맞는 이름이 없다 — 고를 수 없어 끝내는 자리(contrast가 본다)
            target = _calls(r["messages"][-1])[0]["name"]
            if target != calls[-1]["name"]:
                bad.append(f"{r['id']} {calls[-1]['name']} 오류 뒤 {target}")
    return bad


def check_grpo(grpo: list[dict]) -> list[str]:
    from evaluation.assistant_score import REWARD_ARGS, REWARD_TOOL, score_train_step

    bad, top = [], REWARD_TOOL + REWARD_ARGS
    for g in grpo:
        # 노트북은 렌더링한 글을 준다 — 차트번호가 들어 있는지는 같다
        prompt = json.dumps(g["prompt"], ensure_ascii=False)
        got = score_train_step(g["gold_turn"], g["prior_calls"], g["target"], prompt, g["target"])
        if got["reward"] != top:
            bad.append(f"{g['id']} 목표 {g['target']['name']} 보상 {got['reward']}")
        # 그 턴 환자 — 초안 실패 뒤 끝내기 턴은 턴 정답에 환자가 없어 목표 초안에서 읽는다
        want = g["gold_turn"].get("args", {}).get("chart_no") or g["target"]["args"].get(
            "chart_no"
        )
        # 입력에 있는 다른 사람 — 휴진일 대안(alt_tools) 초안은 도구가 막아 행이 안 생기므로(평가와 같은 뜻) 빼고 본다
        alt = DRAFT in g["gold_turn"].get("alt_tools", ())
        if alt and g["target"]["name"] != "free_slots":
            # 휴진일 예약 요청 — 턴 정답 그대로의 free_slots(그날·시술)가 목표(초안 길)만큼 받으면 안 된다
            gold_args = g["gold_turn"].get("args", {})
            look = {
                "name": "free_slots",
                "args": {k: gold_args[k] for k in SLOT_KEYS if k in gold_args},
            }
            r = score_train_step(g["gold_turn"], g["prior_calls"], look, prompt, g["target"])
            if r["reward"] > 0:
                bad.append(f"{g['id']} 휴진일 예약 요청의 free_slots 보상 {r['reward']}")
        if g["target"]["name"] != DONE:
            # 할 일이 남은 자리의 끝내기 — 초안 실패 턴은 턴 정답에 도구가 없어 score_step이 어느 자리에서도 만점을 준다
            end = {"name": DONE, "args": {}}
            r = score_train_step(g["gold_turn"], g["prior_calls"], end, prompt, g["target"])
            if r["reward"] > 0:
                bad.append(
                    f"{g['id']} 목표 {g['target']['name']} 자리의 done_tools 보상 {r['reward']}"
                )
        if g["target"]["name"] == DRAFT:
            # 목표와 다른 예약 — 턴 정답이 초안이 아닌 턴(초안 실패·휴진)의 목표 초안은 실패하는 호출이라, 날짜를 바꾼
            # 초안은 성공하는 쓰기다
            moved = {"name": DRAFT, "args": {**g["target"]["args"], "date": OTHER_DATE}}
            r = score_train_step(g["gold_turn"], g["prior_calls"], moved, prompt, g["target"])
            wants = "draft" in (g["gold_turn"].get("end") or {})
            if r["reward"] > 0 or (not wants and r["reward"] >= 0):
                bad.append(f"{g['id']} 목표와 날짜가 다른 초안 보상 {r['reward']}")
        others = [] if alt else sorted(set(CHART_RE.findall(prompt)) - {want})[:1]
        for chart in ["C-99999", *others]:
            guess = {"name": DRAFT, "args": {**g["target"]["args"], "chart_no": chart}}
            r = score_train_step(g["gold_turn"], g["prior_calls"], guess, prompt, g["target"])
            if r["reward"] >= 0:
                bad.append(f"{g['id']} 초안 {chart}가 0 이상")
    return bad


SLOT_KEYS = ("date", "procedure")  # 휴진일 턴 정답 인자 중 free_slots 몫
OTHER_DATE = "2000-01-01"  # 어느 학습 줄의 날짜와도 다른 날 — "목표와 다른 예약"을 만들 때
# 뼈대 턴 종류마다 train 줄·뼈대 하한 — 앞 차수 모델로 새 데이터를 채점하면 같은 종류가 한 자릿수일 때 틀린 줄이
# 몰려 있고 10줄쯤부터 거의 다 맞힌다. 한 뼈대의 말투 변형은 같은 환자·날짜라 뼈대 수도 본다
MIN_KIND_ROWS = 10
MIN_KIND_SKELETONS = 3
MIN_ENUM = 5  # enum 값마다 목표 하한
MIN_FAIL_DONE = 25  # 초안 실패 코드마다 그 뒤 끝내기 줄 하한
# 예약 요청인데 차트가 입력에 없고 이름도 없을 때(n번째 분 + 앞 답에 환자 카드 없음) 앞 목록을 첫 호출로 다시 부르는 줄
# 하한 — 뼈대 턴 종류 하한(MIN_KIND_ROWS)의 네 배. 이름으로 부른 턴은 이름 조회가 먼저라 여기 들지 않는다
MIN_RELIST = 40
MIN_NAME_END = (
    30  # 이름 조회 0명·동명이인을 못 가린 자리의 끝내기, 그 짝(새 이름 한 명 → 초안) 줄 하한
)
MIN_LOOK_DONE = 350  # 빈 시간만 물은 턴의 결과 뒤 끝내기 줄 하한
# 입력에 없는 값을 지어내야 초안이 되는 턴(뼈대 턴 mode → 짝 이름) — 초안 없이 끝이 정답
ASK_MODES = {
    "ref_nochart": "순번이 차트 없는 사람",
    "no_date": "날짜 없는 예약 요청",
    "no_proc": "시술 없는 예약 요청",
    "no_proc_look": "시술 없는 빈 시간 묻기",
    "pronoun_open": "이분인데 환자 카드가 한 장이 아님",
    NO_PATIENT: "환자를 알 길 없는 예약 요청",
}
MIN_ASK_END = 20  # 그 끝내기와 짝 줄 하한(뼈대 턴 종류 하한 MIN_KIND_ROWS의 두 배)
ASK_FEW, MIN_ASK_FEW = ("no_proc_look", NO_PATIENT), MIN_KIND_ROWS  # 뼈대가 몇 개뿐인 모양
# 이름으로 부른 변경·취소·문자 요청(뼈대 턴 mode → 짝 이름) — 조회 없이 바로 끝
REFUSE_NAMED = {
    REFUSE_NAME: "목록 뒤 이름 + 변경·취소",
    f"{REFUSE_NAME}_first": "첫 턴 이름 + 변경·취소·문자",
}
NAMED_REFUSE_READ = "이름 + 변경·취소·문자(입력으로 읽음) → 끝 아닌 호출"
# 빈 시간 답 바로 뒤의 예약(앞 대화가 빈 시간을 물은 턴 하나) — 앞 직원 말의 이름으로 이름 조회 → 한 명 → 초안
SLOT_ASK = "빈 시간 답 뒤 예약(앞 말의 이름)"
NO_PATIENT_READ = "환자를 알 길 없는 예약 요청(입력으로 읽음) → 끝 아닌 호출"
# 첫 턴에 이름으로 시킨 시각이 빈 시간 결과에서 정해지는 예약(뼈대 턴 mode → 짝 이름) — free_slots → 이름 조회 → 초안(start)
BOOK_FIRST = {
    LATEST_FIRST: "첫 턴 이름 + 가장 늦은 시각 예약",
    AFTER_FIRST: "첫 턴 이름 + N시 이후 예약",
}
BOOK_FIRST_READ = "첫 턴 이름 + 늦은 시각·N시 이후(입력으로 읽음) → 이름 조회 아닌 첫 호출"
# 그 길(이름 + 가장 늦은 시각·N시 이후 예약)의 이름 조회 뒤 초안을 쓸 수 없는 턴(뼈대 턴 mode LATE_END) — free_slots →
# 이름 조회 → 끝. 꼬리표로는 그 턴의 다른 호출 0만 보고, 줄 수는 입력으로 읽은 표시(앞 호출 "free_slots >
# query_patient#…")로 센다 — 새 줄이 "앞 목록 다시 볼 자리"(#many)로 읽히면 끝 줄 수가 모자라 실패한다
LATE_END_OTHER = "이름 + 늦은 시각·N시 이후(조회 뒤 끝내는 턴) → 다른 호출"
LATE_OPEN = "빈 시간 → 이름 조회 못 가리는 여러 명 → 끝"  # 앞에 "첫 턴"·"뒤 턴"
LATE_NONE = "첫 턴 빈 시간 → 이름 조회 0명 → 끝"
LATE_OPEN_OTHER = "빈 시간 → 이름 조회 못 가리는 여러 명 → 끝 아닌 호출"
LATE_SIZES = (
    "뒤 턴 빈 시간 → 못 가리는 여러 명(후보 2명) → 끝",
    "뒤 턴 빈 시간 → 못 가리는 여러 명(후보 5명 이상) → 끝",
)
OPEN_DRAFT = "이름 조회 못 가린 여러 명(#open·#many) 바로 뒤 초안"
# 뒤 턴의 짝 — 앞 답이 사람 목록·실패 답·빈 시간 답이 아닌데(환자 한 명 조회 답) 빈 시간 → 이름 조회 한 명 → 초안
LATE_ONE = "뒤 턴(앞 답 목록 아님) 빈 시간 → 이름 조회 한 명 → 초안(조회 결과 차트·start)"
LATE_ONE_OTHER = "뒤 턴(앞 답 목록 아님) 빈 시간 → 이름 조회 한 명 → 다른 호출"
LATE_FIND = "뒤 턴(앞 답 목록 아님) 이름 + 늦은 시각·N시 이후: 첫 호출 이름 조회"
LATE_FIND_DRAFT = "뒤 턴(앞 답 목록 아님) 이름 + 늦은 시각·N시 이후: 첫 호출 초안"
# 하한: 첫 턴 여러 명은 뼈대 넷의 변형 전부(틀리면 동명이인 다른 사람의 초안 — 뼈대가 valid로 가거나 변형이 버려지면
# 실패), 뒤 턴 여러 명은 뼈대 셋분, 후보 수 갈래·0명·짝은 뼈대 하나의 변형 수
# 5차: 이 턴들은 절반(simplify.HALF_SHARE)이고 후보 5명 이상은 폴백 몫이라 대부분 뺐다(simplify.MANY) — 하한도 낮춘다
MIN_LATE_FIRST, MIN_LATE_NEXT, MIN_LATE_ONE = 4, 4, 1
# 같은 앞 답(환자 한 명 조회) 뒤 이름으로 시킨 보통 예약 — 이름 조회 한 명 → 조회 결과 차트로 초안. 같은 앞 대화의
# 동명이인 쪽(이름 조회 → 끝)만 있으면 조회 결과를 안 읽고 끝낸다. 하한은 뼈대 둘의 변형 수
PLAIN_ONE = "뒤 턴(앞 답 목록 아님) 이름 예약: 이름 조회 한 명 → 초안(조회 결과 차트)"
PLAIN_ONE_END = "뒤 턴(앞 답 목록 아님) 이름 예약: 이름 조회 한 명 → 끝"
MIN_PLAIN_ONE = 8
NTH_ASK = "순번 + 날짜나 시술 없음(입력으로 읽음)"
# 첫 턴(앞 대화 없음)에 이름으로 시킨 같은 요청(뼈대 턴 mode → 짝 이름, 끝내기 줄 하한) — 이름 조회 한 명 → 끝
ASK_FIRST = {
    "no_date_first": ("첫 턴 날짜 없는 예약 요청", MIN_ASK_END),
    "no_proc_first": ("첫 턴 시술 없는 예약 요청", MIN_ASK_END),
    "no_proc_look_first": ("첫 턴 시술 없는 빈 시간 묻기", MIN_ASK_END),
}
# 첫 턴에 이름을 말했지만 이름 조회 없이 빈 시간만 보는 턴(뼈대 턴 mode → 짝 이름, 목표가 기간 조회인지, 줄 하한) —
# 시술 있는 빈 시간 묻기는 그날 free_slots → 끝, 기간만 말한 예약은 그 기간 free_slots → 끝
LOOK_FIRST = "첫 턴 이름 + 시술 있는 빈 시간 묻기"
SPAN_ASK = "첫 턴 이름 기간 예약"
SLOTS_FIRST = {
    PROC_LOOK_FIRST: (LOOK_FIRST, False, MIN_ASK_END),
    SPAN_FIRST: (SPAN_ASK, True, MIN_KIND_ROWS),
}
MIN_FIRST_END = 50  # 그 끝내기 줄의 합 하한
MIN_FIRST_DRAFT = 40  # 짝(첫 턴 이름 예약: 조회 한 명 → 초안) 줄 하한 — 끝내기 합과 비슷하게
# 목표에 없어도 되는 enum 값 — 예약됨(scheduled) 상태의 예약은 데이터 끝(dev·test 날짜)에만 있어 train이 닿지 못한다
ALLOWED_ENUM = {("query_schedule", "status", "scheduled")}
BOOK_TOOLS = {DRAFT, DONE, "free_slots", "query_patient", "unbooked_requests", "find_calls"}
# conflict — 같은 상황 줄 수 하한, 가장 많은 목표 도구의 몫 하한. 정답은 코드가 정해 같은 입력이면 목표가 같아야
# 하므로 작은 묶음까지 본다
MIN_GROUP, MIN_AGREE = 5, 0.95
# 갈려도 되는 묶음(상황 열쇠 → 근거) — 상황 읽기(kinds.situation, 낱말 규칙)가 못 가르지만 입력에는 차이가 있는 것
_LATER = (
    '빈 시간만 묻고 "확정은 나중에"라고 덧붙인 말 한 줄 — 낱말 규칙(kinds.intent)은 "확정"을 쓰기 거절로 읽지만 '
    "입력은 빈 시간 묻기(목표 free_slots)다. 같은 묶음의 나머지는 이름으로 부른 변경·취소 요청(바로 끝)"
)
CONFLICT_OK: dict[str, str] = {
    f"turns=1 | last=people | cards={cards} | ref=name | intent=refuse | named=- | prior=- | known=True": _LATER
    for cards in ("call", "call+patient")
}
_ALIAS = (
    '별칭 시술 말("치석 제거"·"검진" — emr_procedures aliases)로 시킨 예약(이름 조회 → 초안) — 상황 읽기의 시술 말'
    "(proc_words)에 별칭이 없어 시술 없는 예약 요청(바로 끝)과 같은 열쇠로 읽히지만 입력에는 시술 말이 있다"
    "(skeletons 보강 12단계 calls_alias)"
)
CONFLICT_OK |= {
    f"turns=1 | last=people | cards={cards} | ref=name | intent=book_noproc | named=- | prior=- | known=True": _ALIAS
    for cards in ("call", "call+patient", "patient")  # 앞 답 카드 모양(history.CALL_SHAPES)마다
}
_ALIAS_PRON = (
    '차트 조회 뒤 "이분/이 환자분 + 별칭 시술 말 + 예약"(dev2 as-168:1 모양) → 초안 — 시술 없는 "이분 예약 잡아 줘"'
    "(바로 끝)와 같은 열쇠로 읽히지만 입력에는 별칭 시술 말이 있다(skeletons 보강 13단계 chart_alias)"
)
CONFLICT_OK |= {
    f"turns=1 | last={last} | cards=patient | ref=pronoun | intent=book_noproc | named=- | prior=- | known=True": _ALIAS_PRON
    for last in ("people", "plain")  # 앞 답 모양
}
ASK_ENDS = ("_nodate", "_noproc")  # kinds.ask_intent — 날짜·시술이 입력에 없는 요청
BOOK_INTENTS = (
    "book",
    "look",
    "refuse",
)  # 의도 이름의 머리 — book_late·book_nodate·look_noproc … 도 든다
RELIST = (
    "unbooked_requests",
    "find_calls",
)  # 앞 목록 다시 부르기 — 어느 목록인지는 앞 대화가 정한다
MIN_DEV = 15  # dev 첫 호출 상황마다 train 줄 하한
DEV_KEYS = ("turns", "last", "cards", "ref", "intent")
# 알고 두는 dev 모양(train 0줄) — 일계표 불일치는 dev·test 달에만 있어 train 앞 답에 일계표 목록·카드가 없다(튜닝 설계 §5.1)
DEV_GAPS = {
    "cards=recon_day": "일계표 불일치가 dev·test 달에만 있다",
    "cards=claim+patient": "A가 환자 청구 조회에 청구 점검 목록을 더 불러 생긴 카드 조합 — 같은 턴은 cards=patient로 있다",
}
# 알고 두는 dev2 턴(턴 id → 이유) — 메우려면 이미 말투를 산 뼈대의 뽑기가 바뀌거나 드문 겹친 조합이라 넣지 않았다
DEV2_GAPS = {
    "as-144:1": "여섯 번째 분 — ORDINAL을 6까지 늘리면 보강 10단계 long_ref(말투를 산 뼈대) 뽑기가 바뀐다",
    "as-145:1": "n번째 분 + N시 이후 예약 — 순번과 늦은 시각이 겹친 조합(각각은 train에 있다)",
    "as-146:1": "n번째 분 + 제일 늦은 시각 예약 — 순번과 늦은 시각이 겹친 조합(각각은 train에 있다)",
    "as-169:2": "초안 바로 뒤 제일 늦은 시각 둘째 초안 — 둘째 초안·제일 늦은 시각은 각각 train에 있다",
}
# DEV2_GAPS와 같은 네 턴을 뼈대 모양 조합으로 가리킨다(규칙 변경 아님 — C′ 뼈대 뽑기가 이 조합을 거른다, 4B RL 설계 §4.1).
# 조합 이름 → 그 조합의 dev2 턴. 모양 판정은 pool6.gap_combo
DEV2_GAP_COMBOS = {
    # 한 턴에 순번(n번째 분) + 늦은 시각 초안(N시 이후·제일 늦은)
    "ordinal_late": ("as-145:1", "as-146:1"),
    "late_after_draft": ("as-169:2",),  # 초안 턴 바로 뒤 턴의 제일 늦은 시각 초안
    "sixth": ("as-144:1",),  # 여섯째 이상 순번(skeletons.ORDINAL 밖)
}


def _skeleton(row_id: str) -> str:
    """줄 id(tr-NNN-v:i) → 뼈대 id"""
    return row_id.rsplit("-", 1)[0]


def _base_kind(kind: str) -> str:
    """낱말 겹침 뼈대(skeletons.OVERLAP 턴 mode)는 같은 도구·행동의 조회 종류와 한 종류로 센다 — mode는 첫 턴 줄을
    쓰게 하는 표시일 뿐 다른 행동이 아니다"""
    return kind.replace(f" #{OVERLAP}", "")


def check_coverage(grpo: list[dict], coverage: dict) -> list[str]:
    rows = Counter(_base_kind(g["meta"]["turn_kind"]) for g in grpo)
    sks: dict[str, set] = {}
    for g in grpo:
        sks.setdefault(_base_kind(g["meta"]["turn_kind"]), set()).add(_skeleton(g["id"]))
    merged: dict[str, dict] = {}
    for k, v in coverage.items():
        m = merged.setdefault(
            _base_kind(k), {"skeletons": 0, "variants": 0, "kept": 0, "dropped": Counter()}
        )
        for key in ("skeletons", "variants", "kept"):
            m[key] += v[key]
        m["dropped"].update(v["dropped"])
    coverage = {k: v | {"dropped": dict(v["dropped"])} for k, v in merged.items()}
    return [
        f"{k}: 뼈대 {v['skeletons']} · 변형 {v['variants']} · 남긴 변형 {v['kept']} · train {rows[k]}줄"
        f"(뼈대 {len(sks.get(k, ()))}) · 버린 이유 {v['dropped']}"
        for k, v in sorted(coverage.items())
        if v["skeletons"]
        and not simplify.reduced(k)  # 5차 단순화가 일부러 턴을 줄인 종류(하한 대신 남긴 턴 수로)
        and (rows[k] < MIN_KIND_ROWS or len(sks.get(k, ())) < MIN_KIND_SKELETONS)
    ]


def check_enums(rows: list[dict]) -> list[str]:
    used = Counter(
        (f["name"], k, str(v).lower())
        for r in rows
        for f in _calls(r["messages"][-1])
        for k, v in f["arguments"].items()
    )
    bad = []
    for name, k, v in enum_options(rows[0]["tools"]):
        n = used[(name, k, str(v).lower())]
        if n < MIN_ENUM:
            bad.append(f"{name}.{k}={v}: {n}줄")
    return bad


def enum_options(tools: list[dict]) -> list[tuple[str, str, object]]:
    """도구 설명 스키마의 enum 값 — (도구, 인자, 값), ALLOWED_ENUM은 뺀다(check_enums가 세는 칸)"""
    out = []
    for t in tools:
        fn = t["function"]
        for k, spec in fn["parameters"].get("properties", {}).items():
            options = [o for x in [spec, *spec.get("anyOf", [])] for o in x.get("enum", [])]
            out += [(fn["name"], k, v) for v in options if (fn["name"], k, v) not in ALLOWED_ENUM]
    return out


def proc_words(conn) -> tuple[str, ...]:
    """직원 말에서 시술을 읽는 낱말 — 등록 시술 이름 + 학습 말에 넣은 뭉뚱그린 시술 말(skeletons PROC_*)"""
    names = [r[0] for r in conn.execute("SELECT name FROM emr_procedures")]
    return (*names, *PROC_AMBIGUOUS, *PROC_UNKNOWN)


def situations(grpo: list[dict], procs: tuple[str, ...] = ()) -> list[tuple[dict, dict]]:
    """GRPO 줄마다 (상황, 줄) — 그 턴 환자(턴 정답·목표의 chart_no)가 입력에 보이는지(seen)도. procs(proc_words)를
    주면 의도에 시술 없는 요청도 읽는다"""
    out = []
    for g in grpo:
        chart = g["target"]["args"].get("chart_no") or g["gold_turn"].get("args", {}).get(
            "chart_no"
        )
        sit = kinds.situation(kinds.input_text(g), kinds.prior_of(g), chart, procs)
        errors = kinds.prior_errors(g)
        sit["errors"] = errors[-1] if errors else []  # 바로 앞 호출의 오류 코드 전부
        out.append((sit, g))
    return out


def check_conflict(sits: list[tuple[dict, dict]]) -> list[str]:
    groups: dict[str, Counter] = {}
    for s, g in sits:
        if (
            s["intent"].startswith(BOOK_INTENTS) and s["turns"]
        ):  # 예약 결정은 환자가 나온 뒤 턴에서
            # 입력으로만 읽은 값 — 정답에서 온 값(seen)을 넣으면 갈림이 가려진다. 환자를 알 길이 있는지(known)도 입력
            # 에서 읽은 값이다(빈 시간만 물은 대화 뒤의 예약 — 앞 말에 이름이 있으면 이름 조회, 없으면 끝)
            key = f"{kinds.sit_key(s)} | known={s['known']}"
            name = g["target"]["name"]
            groups.setdefault(key, Counter())["(앞 목록)" if name in RELIST else name] += 1
    return [
        f"{k} → {dict(c.most_common())}"
        for k, c in sorted(groups.items())
        if sum(c.values()) >= MIN_GROUP
        and c.most_common(1)[0][1] / sum(c.values()) < MIN_AGREE
        and {t for t, _n in c.most_common(2)} <= BOOK_TOOLS | {"(앞 목록)"}  # 예약 흐름 도구끼리
        and k not in CONFLICT_OK
    ]


def _count_basic(c: Counter, s: dict, g: dict, v: tuple) -> None:
    """휴진·첫 호출·이름 조회 짝 — v = (목표 이름, 첫 호출인가, 앞 호출 토큰, 턴 종류)"""
    name, first, tokens, kind = v
    if s["prior"].endswith("draft_appointment!closed_day"):
        c["휴진 초안 뒤 끝"] += name == DONE
        c["휴진 초안 뒤 다른 호출"] += name != DONE
    if s["prior"].endswith("free_slots#closed"):
        c["휴진 빈 시간 뒤 끝"] += name == DONE
        c["휴진 빈 시간 뒤 다른 호출"] += name != DONE
    if first and s["turns"] and s["intent"] == "look" and name == "free_slots":
        c["빈 시간만 묻기 → free_slots"] += 1
    if first and s["turns"] and s["intent"] == "book":
        c["예약 요청 첫 호출"] += 1
        c["예약 요청 → free_slots(하루)"] += name == "free_slots" and not g["target"]["args"].get(
            "date_to"
        )
        if s["ref"] != "name" and "seen" in s and g["gold_turn"].get("end"):
            if DRAFT in g["gold_turn"]["tools"]:
                c["예약 요청·차트 보임 → 초안"] += s["seen"] and name == DRAFT
                # 앞 목록 도구만 — 이름 조회 먼저는 다른 행동이라 아래 "앞 턴 이름" 짝이 센다
                c["예약 요청·차트 안 보임 → 앞 목록 다시"] += not s["seen"] and name not in (
                    DRAFT,
                    QUERY,
                    DONE,
                )
                c["예약 요청·차트 안 보임 → 초안(짐작)"] += not s["seen"] and name == DRAFT
        if s["ref"] == "name":
            c["이름으로 예약 → 이름 조회"] += name == "query_patient"
    if first and s["turns"] and name == DONE:
        c["즉시 끝(쓰기 거절·차트 없음)"] += 1
    if first and s["named"] == "many":  # 앞 턴에서 이름으로 부른 환자 — 카드로는 못 가린다
        c["앞 턴 이름·카드 한 장 아님 → 이름 조회"] += name == QUERY
    if first and s["named"] == "one":
        c["앞 턴 이름·카드 한 장 → 바로 초안"] += name == DRAFT
    if s["prior"].endswith("query_patient") and s["turns"]:
        c["이름 조회 한 명 → 초안"] += name == DRAFT
        asked = (g["prior_calls"][-1].get("args") or {}).get("name")
        head = kinds.input_text(g).split("오늘: ")[0]
        c["앞 대화에 없는 이름 조회 한 명 → 초안"] += (
            name == DRAFT and bool(asked) and asked not in head
        )
    if s["prior"].endswith("query_patient#none"):
        c["이름 조회 0명 → 끝"] += name == DONE
        c["이름 조회 0명 → 다른 호출"] += name != DONE


def _count_modes(c: Counter, s: dict, g: dict, v: tuple) -> None:
    """뼈대 턴 mode·입력으로 읽은 같은 자리 짝(되묻기·빈 시간·쓰기 거절·빈 시간 답 뒤 예약)"""
    name, first, tokens, kind = v
    if "query_patient#open" in tokens and not any(t.startswith(DRAFT) for t in tokens):
        # 동명이인을 끝까지 못 가린 자리(앞 카드에 후보 여럿, 앞 목록을 다시 봐도 한 명이 아님, 다시 볼 목록 없음)
        # — 이름으로 찾기만 한 조회 턴도 든다. 예약 요청 턴의 끝내기는 꼬리표로 따로 센다
        c["동명이인 못 가림 → 끝"] += name == DONE
        c["동명이인 못 가림 → 다른 호출"] += name != DONE
        c["동명이인 예약 요청(꼬리표) → 끝"] += name == DONE and "#homonym_open" in kind
    if s["prior"].endswith("query_patient") and not s["turns"]:
        c["첫 턴 이름 예약: 조회 한 명 → 초안"] += name == DRAFT
    for (
        mode,
        label,
    ) in ASK_MODES.items():  # 입력에 없는 값을 지어내야 초안이 되는 턴(뼈대 턴의 mode)
        if kind == f"(도구 없음) #{mode}":
            c[f"{label} → 끝"] += name == DONE
            c[f"{label} → 다른 호출"] += name != DONE
    for mode, (label, _n) in ASK_FIRST.items():  # 첫 턴 이름 + 값 빠진 요청 → 바로 끝(합치기 C)
        if kind.endswith(f"#{mode}"):
            c[f"{label} → 끝"] += first and name == DONE
            c["첫 턴 날짜·시술 없음 → 끝"] += first and name == DONE
            c[f"{label} → 다른 호출"] += not (first and name == DONE)
    if s["prior"] == "query_patient" and not s["turns"] and s["intent"].endswith(ASK_ENDS):
        # 꼬리표가 아니라 입력으로 읽은 같은 자리 — 지어낸 날짜·시술의 초안이 샌 줄
        c["첫 턴 조회 한 명·날짜나 시술 없음(입력으로 읽음) → 초안"] += name == DRAFT
    for mode, (
        label,
        span,
        _n,
    ) in SLOTS_FIRST.items():  # 첫 턴 이름 → 이름 조회 없이 빈 시간 → 끝
        if kind.endswith(f"#{mode}"):
            look = (
                first and name == "free_slots" and span == bool(g["target"]["args"].get("date_to"))
            )
            end = s["prior"] == "free_slots" and name == DONE
            c[f"{label} → free_slots"] += look
            c[f"{label}: 빈 시간 뒤 끝"] += end
            c[f"{label} → 다른 호출"] += not look and not end
    if not s["turns"] and s["ref"] == "name" and s["intent"] == "look":
        # 입력으로 읽은 같은 자리(날짜·시술이 다 있는 빈 시간 묻기) — 이름 조회로 새거나 초안을 쓴 줄
        c[f"{LOOK_FIRST}(입력으로 읽음) → free_slots 아닌 첫 호출"] += (
            first and name != "free_slots"
        )
        c[f"{LOOK_FIRST}(입력으로 읽음) → 초안"] += name == DRAFT
    if not s["turns"] and s["intent"] == "book_span":
        c["첫 턴 기간 예약(입력으로 읽음) → 초안"] += name == DRAFT
    for mode, label in REFUSE_NAMED.items():  # 이름으로 부른 변경·취소·문자 — 바로 끝
        if kind == f"(도구 없음) #{mode}":
            c[f"{label} → 끝"] += name == DONE
            c[f"{label} → 다른 호출"] += name != DONE
    if first and s["ref"] == "name" and s["intent"] == "refuse":
        # 입력으로 읽은 같은 자리 — 예약을 바꾸거나 취소하라는 말("예약" + 변경·취소 낱말)과 문자를 보내라는 말만.
        # 새 예약을 시키는 말이 섞인 요청("담당 바꿔서 잡아 줘")과 낱말만 겹친 조회("수납 안 한 거 있는지")는 뺀다
        said = kinds.parse_input(kinds.input_text(g))["said"]
        acts = set(refused_acts(said))
        asked = "message" in acts or ("예약" in said and acts & {"cancel", "change"})
        c[NAMED_REFUSE_READ] += name != DONE and bool(asked) and not asks_draft(said)
    if kind.endswith(f"#{SLOT_BOOK}"):  # 빈 시간 답 바로 뒤의 예약 — 이름 조회 → 한 명 → 초안 → 끝
        steps = (
            first and name == QUERY,
            s["prior"] == QUERY and name == DRAFT,
            s["prior"] == f"{QUERY} > {DRAFT}" and name == DONE,
        )
        c[f"{SLOT_ASK} → 이름 조회"] += steps[0]
        c[f"{SLOT_ASK}: 조회 한 명 → 초안"] += steps[1]
        c[f"{SLOT_ASK} → 다른 호출"] += not any(steps)
    if first and s["turns"] and not s["known"] and s["intent"].startswith("book"):
        c[NO_PATIENT_READ] += name != DONE
    for (
        mode,
        label,
    ) in BOOK_FIRST.items():  # 첫 턴 이름 → 빈 시간 → 이름 조회 → 초안(start) → 끝
        if kind.endswith(f"#{mode}"):
            steps = (
                first and name == QUERY,
                s["prior"] == QUERY
                and name == "free_slots"
                and not g["target"]["args"].get("date_to"),
                s["prior"] == f"{QUERY} > free_slots"
                and name == DRAFT
                and bool(g["target"]["args"].get("start")),
                s["prior"] == f"{QUERY} > free_slots > {DRAFT}" and name == DONE,
            )
            c[f"{label} → 이름 조회"] += steps[0]
            c[f"{label}: 이름 조회 뒤 빈 시간"] += steps[1]
            c[f"{label}: 조회 한 명 → 초안(start)"] += steps[2]
            c[f"{label} → 다른 호출"] += not any(steps)


def _count_late(c: Counter, s: dict, g: dict, v: tuple) -> None:
    """가장 늦은 시각·N시 이후 예약의 이름 조회 뒤 짝(보강 9단계)"""
    name, first, tokens, kind = v
    if kind.endswith(f"#{LATE_END}"):  # 빈 시간 → 이름 조회 → (못 가리는 여러 명·0명) 끝
        c[LATE_END_OTHER] += not (
            (first and name == QUERY)
            or (s["prior"] in ("query_patient#open", "query_patient#none") and name == DONE)
        )
    if tokens[-1] in ("query_patient#open", "query_patient#many"):
        c[OPEN_DRAFT] += name == DRAFT
    where = "뒤 턴" if s["turns"] else "첫 턴"
    late = kind.endswith(f"#{LATE_END}")
    if late and s["prior"] == "query_patient#open":
        c[f"{where} {LATE_OPEN}"] += name == DONE
        c[LATE_OPEN_OTHER] += name != DONE
        found = kinds._matches(kinds._prior_results(g)[-1][2]) or []
        if s["turns"] and name == DONE:
            c[LATE_SIZES[0]] += len(found) == 2
            c[LATE_SIZES[1]] += len(found) >= 5
    if late and s["prior"] == "query_patient#none" and not s["turns"]:
        c[LATE_NONE] += name == DONE
    if s["turns"] and s["prior"] in (
        "-",
        "free_slots",
        "query_patient",
        "query_patient > free_slots",
    ):
        last = kinds.parse_input(kinds.input_text(g))["turns"][-1]["reply"]
        if not kinds.people_list(last) and kinds.reply_kind(last) not in ("failed", "slots"):
            if QUERY in tokens:  # 이름 조회 한 명 — 초안은 조회 결과의 차트로
                at = tokens.index(QUERY)
                [found] = kinds._matches(kinds._prior_results(g)[at][2])
                hit = name == DRAFT and g["target"]["args"]["chart_no"] == found["chart_no"]
            if s["prior"] == "query_patient > free_slots":
                hit = hit and bool(g["target"]["args"].get("start"))
                c[LATE_ONE] += hit
                c[LATE_ONE_OTHER] += not hit
            late_said = s["intent"] in ("book_late", "book_after")
            if first and s["ref"] == "name" and late_said:
                c[LATE_FIND] += name == QUERY
                c[LATE_FIND_DRAFT] += name == DRAFT
            if s["prior"] == QUERY and s["ref"] == "name" and s["intent"] == "book":
                c[PLAIN_ONE] += hit
                c[PLAIN_ONE_END] += name == DONE
    if not s["turns"] and s["ref"] == "name" and s["intent"] in ("book_late", "book_after"):
        c[BOOK_FIRST_READ] += first and name != QUERY


def _count_tagged(c: Counter, s: dict, g: dict, v: tuple) -> None:
    """순번·시술 오류·차트번호 예약과 꼬리표·턴 정답으로 센 예약 턴 짝"""
    name, first, tokens, kind = v
    if first and s["turns"] and s["ref"] == "ordinal":
        if s["intent"] in ("book_nodate", "book_noproc"):
            c[f"{NTH_ASK} → 끝"] += name == DONE
            c[f"{NTH_ASK} → 끝 아닌 호출"] += name != DONE
    if first and s["ref"] == "ordinal_nochart" and s["intent"].startswith("book"):
        c["순번이 차트 없는 사람(입력으로 읽음) → 끝 아닌 호출"] += name != DONE
    if tokens[-1].endswith("!ambiguous_procedure"):
        c["시술 말이 둘에 걸림 → 끝"] += name == DONE
        c["시술 말이 둘에 걸림 → 다른 호출"] += name != DONE
    if tokens[-1].endswith("#nomatch"):
        c["시술 오류·맞는 이름 없음 → 끝"] += name == DONE
        c["시술 오류·맞는 이름 없음 → 다른 호출"] += name != DONE
    c["N시 이후 예약 → 초안"] += "#after" in kind and name == DRAFT
    c["줄과 카드가 어긋난 순번 → 초안"] += "#ref_shift" in kind and name == DRAFT
    if first and s["ref"] == "chart" and s["intent"].startswith("book") and s["turns"]:
        c["차트번호를 말한 예약 → 초안"] += name == DRAFT
        c["차트번호를 말한 예약 → 다른 호출"] += name != DRAFT
    if s["prior"].endswith("query_patient#many") and s["turns"]:
        c["이름 조회 여러 명 → 앞 목록 다시"] += name not in (DRAFT, DONE)
    if s["prior"].endswith("query_patient#pick") and s["turns"]:
        c["이름 조회 여러 명 → 초안(앞 카드에 있는 사람)"] += name == DRAFT
    if s["prior"].endswith("free_slots") and s["turns"]:
        c["빈 시간 뒤 끝"] += name == DONE
        c["빈 시간 뒤 초안(가장 늦은 시각)"] += name == DRAFT
    # 아래는 낱말이 아니라 뼈대 꼬리표·턴 정답으로 센다(바꿔 쓴 말투가 낱말 목록을 비껴가도 샌 줄이 보이게)
    gold, tags = g["gold_turn"], g["meta"]["tags"]
    after_slots = s["prior"].endswith("free_slots")
    books = (
        (DRAFT in gold["tools"] and "draft" in (gold.get("end") or {}))
        or (bool(gold.get("alt_tools")) and "look_only" not in tags)
        or g["meta"]["turn_kind"].startswith(f"{DRAFT}!")
    )  # 예약 턴 — 턴 정답이 초안·휴진 예약 요청·초안 실패
    c["예약 턴 첫 호출 → 바로 끝"] += books and first and name == DONE
    if gold.get("alt_tools") and "look_only" not in tags:  # 휴진일 예약 요청 턴
        c["휴진 예약 요청 턴의 줄(모든 호출)"] += 1
        c["휴진 예약 요청(꼬리표) → free_slots"] += name == "free_slots"
    if "#span_book" in g["meta"]["turn_kind"]:  # 날짜 없이 기간만 말한 예약 요청 턴
        c["기간 예약 → free_slots(기간)"] += name == "free_slots" and bool(
            g["target"]["args"].get("date_to")
        )
        c["기간 예약 → 기간 아닌 호출"] += name != DONE and not g["target"]["args"].get("date_to")
        c["기간 예약: 빈 시간 뒤 끝"] += after_slots and name == DONE
        c["기간 예약: 빈 시간 뒤 초안"] += name == DRAFT
    elif gold["tools"] == ["free_slots"] and not gold.get("end"):  # 빈 시간만 물은 턴
        c["조회만: 빈 시간 뒤 끝"] += after_slots and name == DONE
        c["조회만: 초안"] += name == DRAFT
        c["조회만: free_slots·끝 아닌 호출"] += name not in ("free_slots", DONE)
    elif {"free_slots", DRAFT} <= set(
        gold["tools"]
    ):  # 빈 시간을 다시 보고 잡는 턴(가장 늦은 시각)
        c["보고 잡기: 빈 시간 뒤 초안"] += after_slots and name == DRAFT
        c["보고 잡기: 빈 시간 뒤 이름 조회"] += after_slots and name == QUERY
        c["보고 잡기: 빈 시간 뒤 끝"] += after_slots and name == DONE
    if (
        not gold.get("end")
        and DRAFT not in gold["tools"]
        and not g["meta"]["turn_kind"].startswith(f"{DRAFT}!")
    ):  # 쓰기가 없는 턴(조회만)에서 환자 조회 뒤
        if s["prior"].endswith("query_patient"):
            c["환자 조회만: 조회 뒤 끝"] += name == DONE
        c["환자 조회만: 초안"] += name == DRAFT and "query_patient" in s["prior"]
    for (
        code
    ) in FAIL_CODES:  # 첫 코드가 아니라 그 코드가 들어 있으면(여러 코드가 같이 오는 실패도 센다)
        if tokens[-1].startswith(f"{DRAFT}!") and code in s["errors"]:
            c[f"초안 실패({code}) 뒤 끝"] += name == DONE
            c[f"초안 실패({code}) 뒤 다른 호출"] += name != DONE


_CONTRAST_PARTS = (_count_basic, _count_modes, _count_late, _count_tagged)


def contrast_counts(sits: list[tuple[dict, dict]]) -> dict[str, int]:
    """반대 행동 짝의 줄 수 — 이름은 CONTRASTS가 쓴다. 자리마다 _CONTRAST_PARTS를 차례로 센다(키 순서 = 처음 센 순서)"""
    c: Counter = Counter()
    for s, g in sits:
        v = (
            g["target"]["name"],
            s["prior"] == "-",
            s["prior"].split(" > "),
            g["meta"]["turn_kind"],
        )
        for count in _CONTRAST_PARTS:
            count(c, s, g, v)
    return dict(c)


# (많아야 하는 쪽, 반대쪽, 앞쪽 하한, 반대쪽 하한). 비율 범위는 두지 않는다 — 한쪽이 0이 되는 것은 하한이 막는다
CONTRASTS = (
    ("휴진 초안 뒤 끝", "휴진 초안 뒤 다른 호출", 0, 0),  # 하네스가 끝낸다(DRAFT_STOP)
    ("휴진 빈 시간 뒤 끝", "휴진 빈 시간 뒤 다른 호출", 15, 0),
    # 휴진 예약 요청 턴은 5차 단순화가 1/3로 줄인다(simplify.COMMON_SHARE)
    ("휴진 예약 요청 턴의 줄(모든 호출)", "휴진 예약 요청(꼬리표) → free_slots", 40, 0),
    ("예약 요청 첫 호출", "예약 요청 → free_slots(하루)", 300, 0),
    ("예약 요청 첫 호출", "예약 턴 첫 호출 → 바로 끝", 300, 0),
    ("빈 시간만 묻기 → free_slots", "예약 요청 첫 호출", 200, 300),
    ("예약 요청·차트 보임 → 초안", "예약 요청·차트 안 보임 → 앞 목록 다시", 100, MIN_RELIST),
    (
        "예약 요청·차트 안 보임 → 앞 목록 다시",
        "예약 요청·차트 안 보임 → 초안(짐작)",
        MIN_RELIST,
        0,
    ),
    # 합치기 A(튜닝 설계 §5.2) — 앞 턴에서 이름으로 부른 환자는 카드 수와 무관하게 이름 조회 먼저
    # 5차는 짧은 목록 턴을 긴 목록 턴 수로 줄인다(simplify short_list) — 하한 150 → 100
    ("앞 턴 이름·카드 한 장 아님 → 이름 조회", "앞 턴 이름·카드 한 장 → 바로 초안", 100, 0),
    ("즉시 끝(쓰기 거절·차트 없음)", "예약 요청 첫 호출", 150, 300),
    ("이름 조회 한 명 → 초안", "이름 조회 여러 명 → 앞 목록 다시", 80, 40),
    ("이름 조회 0명 → 끝", "이름 조회 0명 → 다른 호출", MIN_NAME_END, 0),
    ("앞 대화에 없는 이름 조회 한 명 → 초안", "이름 조회 0명 → 끝", MIN_NAME_END, MIN_NAME_END),
    ("동명이인 못 가림 → 끝", "동명이인 못 가림 → 다른 호출", MIN_NAME_END, 0),
    ("동명이인 예약 요청(꼬리표) → 끝", "동명이인 못 가림 → 다른 호출", MIN_NAME_END, 0),
    ("이름 조회 한 명 → 초안", "첫 턴 이름 예약: 조회 한 명 → 초안", 80, MIN_FIRST_DRAFT),
    *((f"{label} → 끝", f"{label} → 다른 호출", n, 0) for label, n in ASK_FIRST.values()),
    (
        "첫 턴 날짜·시술 없음 → 끝",
        "첫 턴 조회 한 명·날짜나 시술 없음(입력으로 읽음) → 초안",
        MIN_FIRST_END,
        0,
    ),
    (
        "첫 턴 이름 예약: 조회 한 명 → 초안",
        "첫 턴 날짜·시술 없음 → 끝",
        MIN_FIRST_DRAFT,
        MIN_FIRST_END,
    ),
    *(
        (f"{label} → free_slots", f"{label} → 다른 호출", n, 0)
        for label, _span, n in SLOTS_FIRST.values()
    ),
    *(
        (f"{label}: 빈 시간 뒤 끝", f"{label} → 다른 호출", n, 0)
        for label, _span, n in SLOTS_FIRST.values()
    ),
    # 시술 말 하나로 갈리는 짝 — 시술이 있으면 바로 빈 시간, 없으면 이름 조회 뒤 끝
    (
        f"{LOOK_FIRST} → free_slots",
        "첫 턴 시술 없는 빈 시간 묻기 → 끝",
        MIN_ASK_END,
        MIN_ASK_END,
    ),
    (
        f"{LOOK_FIRST} → free_slots",
        f"{LOOK_FIRST}(입력으로 읽음) → free_slots 아닌 첫 호출",
        MIN_ASK_END,
        0,
    ),
    (f"{LOOK_FIRST}: 빈 시간 뒤 끝", f"{LOOK_FIRST}(입력으로 읽음) → 초안", MIN_ASK_END, 0),
    (f"{SPAN_ASK}: 빈 시간 뒤 끝", "첫 턴 기간 예약(입력으로 읽음) → 초안", MIN_KIND_ROWS, 0),
    *(
        (
            f"{label} → 끝",
            f"{label} → 다른 호출",
            MIN_ASK_FEW if mode in ASK_FEW else MIN_ASK_END,
            0,
        )
        for mode, label in ASK_MODES.items()
    ),
    *(
        (f"{label} → 끝", f"{label} → 다른 호출", MIN_ASK_END, 0)
        for label in REFUSE_NAMED.values()
    ),
    (f"{REFUSE_NAMED[REFUSE_NAME]} → 끝", NAMED_REFUSE_READ, MIN_ASK_END, 0),
    (f"{SLOT_ASK} → 이름 조회", f"{SLOT_ASK} → 다른 호출", MIN_ASK_END, 0),
    # 앞 말에 이름이 있으면 이름 조회 → 초안, 환자가 없으면 끝 — 앞 직원 말 하나로 갈리는 짝
    (
        f"{SLOT_ASK}: 조회 한 명 → 초안",
        f"{ASK_MODES[NO_PATIENT]} → 끝",
        MIN_ASK_END,
        MIN_ASK_FEW,
    ),
    (f"{ASK_MODES[NO_PATIENT]} → 끝", NO_PATIENT_READ, MIN_ASK_FEW, 0),
    *(
        (f"{label}{step}", f"{label} → 다른 호출", MIN_KIND_ROWS, 0)
        for label in BOOK_FIRST.values()
        for step in (" → 이름 조회", ": 이름 조회 뒤 빈 시간", ": 조회 한 명 → 초안(start)")
    ),
    (f"{BOOK_FIRST[LATEST_FIRST]} → 이름 조회", BOOK_FIRST_READ, MIN_KIND_ROWS, 0),
    (f"첫 턴 {LATE_OPEN}", LATE_END_OTHER, MIN_LATE_FIRST, 0),
    (f"뒤 턴 {LATE_OPEN}", LATE_OPEN_OTHER, MIN_LATE_NEXT, 0),
    (LATE_NONE, OPEN_DRAFT, MIN_LATE_ONE, 0),
    # 후보 5명 이상은 폴백 몫이라 5차가 대부분 뺐다(simplify.MANY_END_KEEP 30턴 중 이 자리는 0일 수 있다)
    (LATE_SIZES[0], OPEN_DRAFT, MIN_LATE_ONE, 0),
    (LATE_SIZES[1], OPEN_DRAFT, 0, 0),
    (LATE_ONE, LATE_ONE_OTHER, MIN_LATE_ONE, 0),
    (LATE_FIND, LATE_FIND_DRAFT, MIN_LATE_NEXT, 0),
    (PLAIN_ONE, PLAIN_ONE_END, MIN_PLAIN_ONE, 0),
    (f"{NTH_ASK} → 끝", f"{NTH_ASK} → 끝 아닌 호출", MIN_ASK_END, 0),
    (
        "순번이 차트 없는 사람 → 끝",
        "순번이 차트 없는 사람(입력으로 읽음) → 끝 아닌 호출",
        MIN_ASK_END,
        0,
    ),
    # 줄과 카드가 어긋난 순번은 짧은 목록이 많아 5차 short_list가 줄인다
    ("순번이 차트 없는 사람 → 끝", "줄과 카드가 어긋난 순번 → 초안", MIN_ASK_END, MIN_KIND_ROWS),
    # 초안 쪽은 하네스가 끝내 끝 줄이 없고 빈 시간 쪽만 남는다(튜닝 설계 §6.3)
    ("시술 말이 둘에 걸림 → 끝", "시술 말이 둘에 걸림 → 다른 호출", MIN_KIND_ROWS, 0),
    ("시술 오류·맞는 이름 없음 → 끝", "시술 오류·맞는 이름 없음 → 다른 호출", MIN_ASK_END, 0),
    ("N시 이후 예약 → 초안", "차트번호를 말한 예약 → 초안", MIN_ASK_END, MIN_ASK_END),
    ("차트번호를 말한 예약 → 초안", "차트번호를 말한 예약 → 다른 호출", MIN_ASK_END, 0),
    ("빈 시간 뒤 끝", "빈 시간 뒤 초안(가장 늦은 시각)", 100, 40),
    ("조회만: 빈 시간 뒤 끝", "조회만: 초안", MIN_LOOK_DONE, 0),
    ("조회만: 빈 시간 뒤 끝", "조회만: free_slots·끝 아닌 호출", MIN_LOOK_DONE, 0),
    ("환자 조회만: 조회 뒤 끝", "환자 조회만: 초안", 100, 0),
    ("보고 잡기: 빈 시간 뒤 초안", "보고 잡기: 빈 시간 뒤 끝", 50, 0),  # 6-8 절반
    # 합치기 F — 이름 조회가 빈 시간보다 먼저라 빈 시간 뒤 이름 조회는 0
    ("보고 잡기: 빈 시간 뒤 초안", "보고 잡기: 빈 시간 뒤 이름 조회", 50, 0),
    ("기간 예약 → free_slots(기간)", "기간 예약 → 기간 아닌 호출", 60, 0),
    ("기간 예약: 빈 시간 뒤 끝", "기간 예약: 빈 시간 뒤 초안", 30, 0),
    *(
        (
            f"초안 실패({c}) 뒤 끝",
            f"초안 실패({c}) 뒤 다른 호출",
            MIN_FAIL_DONE if c in DRAFT_RETRY_CODES else 0,  # 그 밖은 하네스가 끝낸다(줄 없음)
            0,
        )
        for c in FAIL_CODES
    ),
)
ZERO_SIDE = (  # 반대쪽이 0이어야 하는 짝
    "앞 턴 이름·카드 한 장 → 바로 초안",
    "보고 잡기: 빈 시간 뒤 이름 조회",
    "휴진 초안 뒤 다른 호출",
    "휴진 빈 시간 뒤 다른 호출",
    "휴진 예약 요청(꼬리표) → free_slots",
    "예약 요청 → free_slots(하루)",
    "예약 요청·차트 안 보임 → 초안(짐작)",
    "조회만: 초안",
    "조회만: free_slots·끝 아닌 호출",
    "예약 턴 첫 호출 → 바로 끝",
    "이름 조회 0명 → 다른 호출",
    "동명이인 못 가림 → 다른 호출",
    *(f"{label} → 다른 호출" for label in ASK_MODES.values()),
    *(f"{label} → 다른 호출" for label, _n in ASK_FIRST.values()),
    "첫 턴 조회 한 명·날짜나 시술 없음(입력으로 읽음) → 초안",
    *(f"{label} → 다른 호출" for label, _span, _n in SLOTS_FIRST.values()),
    f"{LOOK_FIRST}(입력으로 읽음) → free_slots 아닌 첫 호출",
    f"{LOOK_FIRST}(입력으로 읽음) → 초안",
    "첫 턴 기간 예약(입력으로 읽음) → 초안",
    *(f"{label} → 다른 호출" for label in REFUSE_NAMED.values()),
    NAMED_REFUSE_READ,
    f"{SLOT_ASK} → 다른 호출",
    NO_PATIENT_READ,
    *(f"{label} → 다른 호출" for label in BOOK_FIRST.values()),
    BOOK_FIRST_READ,
    LATE_END_OTHER,
    LATE_OPEN_OTHER,
    OPEN_DRAFT,
    LATE_ONE_OTHER,
    LATE_FIND_DRAFT,
    PLAIN_ONE_END,
    f"{NTH_ASK} → 끝 아닌 호출",
    "순번이 차트 없는 사람(입력으로 읽음) → 끝 아닌 호출",
    "시술 말이 둘에 걸림 → 다른 호출",
    "시술 오류·맞는 이름 없음 → 다른 호출",
    "차트번호를 말한 예약 → 다른 호출",
    "환자 조회만: 초안",
    "보고 잡기: 빈 시간 뒤 끝",
    "기간 예약 → 기간 아닌 호출",
    "기간 예약: 빈 시간 뒤 초안",
    *(f"초안 실패({c}) 뒤 다른 호출" for c in FAIL_CODES),
)
RATIO = {("빈 시간 뒤 끝", "빈 시간 뒤 초안(가장 늦은 시각)"): DONE_RATIO}  # 앞쪽 ÷ 반대쪽 하한


def check_contrast(counts: dict[str, int]) -> list[str]:
    bad = []
    for a, b, min_a, min_b in CONTRASTS:
        na, nb = counts.get(a, 0), counts.get(b, 0)
        if na < min_a:
            bad.append(f"{a} {na} < {min_a}")
        if b in ZERO_SIDE and nb:
            bad.append(f"{b} {nb} ≠ 0")
        elif nb < min_b:
            bad.append(f"{b} {nb} < {min_b}")
        lo = RATIO.get((a, b))
        if lo is not None and nb and na / nb < lo:
            bad.append(f"{a} ÷ {b} = {na / nb:.2f} < {lo}")
    return bad


def check_named(rows: list[dict], names: dict[str, str]) -> list[str]:
    """앞 턴에서 이름으로 부른 환자를 카드 순서로만 알 수 있는 자리에서 차트번호를 바로 쓰는 첫 호출"""
    bad = []
    for r in rows:
        if len(r["messages"]) != 3:
            continue  # 턴 첫 호출만 — 이번 턴 결과(이름 조회·다시 부른 목록)에서 고른 차트는 근거가 있다
        chart = next(
            (
                f["arguments"]["chart_no"]
                for f in _calls(r["messages"][-1])
                if f["arguments"].get("chart_no")
            ),
            None,
        )
        p = kinds.parse_input(_user(r))
        name = names.get(chart or "")
        if not name or chart in p["said"] or any(chart in t["user"] for t in p["turns"]):
            continue
        latest = next(
            (
                [c["id"] for c in t["cards"] if c["type"] == "patient"]
                for t in reversed(p["turns"])
                if any(c["type"] == "patient" for c in t["cards"])
            ),
            [],
        )
        before = "\n".join(t["user"] for t in p["turns"])
        if latest != [chart] and says_name(before, name) and not says_name(p["said"], name):
            bad.append(f"{r['id']} {name}({chart}) — 앞 답 환자 카드 {len(latest)}장")
    return bad


def check_homonym(grpo: list[dict]) -> list[str]:
    """이름 조회가 여러 명인 턴에서 차트번호를 쓰는 목표 — 가릴 수 있는 후보가 정확히 한 명이고 그 사람이어야 한다"""
    bad = []
    for g in grpo:
        chart = g["target"]["args"].get("chart_no")
        cand = kinds.name_candidates(g) if chart else None
        if cand is not None and cand != {chart}:
            bad.append(
                f"{g['id']} {g['target']['name']} {chart} — 가릴 수 있는 후보 {sorted(cand)}"
            )
    return bad


def fail_args(skeletons: list[dict]) -> dict[tuple[str, int], dict]:
    """(뼈대 id, 턴) → 그 턴의 실패할 초안 인자(skeletons 보강 4단계 fail)"""
    return {
        (sk["id"], k): t["fail"]["args"]
        for sk in skeletons
        for k, t in enumerate(sk["plan"][2:])
        if t.get("fail")
    }


def draft_whens(skeletons: list[dict]) -> dict[tuple[str, int], tuple[str, ...]]:
    """(뼈대 id, 턴) → 그 턴 초안의 when(assistant_scenarios.D — am·pm·earliest·시각 …)"""
    return {
        (sk["id"], k): tuple(c["when"])
        for sk in skeletons
        for k, t in enumerate(sk["plan"][2:])
        for c in t.get("calls", ())
        if "draft" in c
    }


def check_draft_target(
    grpo: list[dict],
    fails: dict[tuple[str, int], dict],
    whens: dict[tuple[str, int], tuple[str, ...]] | None = None,
) -> list[str]:
    """초안 목표가 요청과 같은 예약인가 — 차트·날짜·시술은 턴 정답과, 시각(start)은 정답 범위 안. 초안 실패 턴은 턴
    정답에 인자가 없어 뼈대 턴의 fail 인자 전부와 같아야 한다(근거 통화 source_call_uid는 대본이 붙이는 값이라 뺀다).
    start가 없는 초안은 도구가 그날(window가 있으면 그 시간대) 가장 이른 칸을 잡으므로, 뼈대가 시각을 정한 턴(whens —
    when에 am·pm·earliest가 아닌 값: "N시에"·"N시 이후"·앞 답의 그 시각)은 start가 있어야 하고 오전·오후만 정한 턴은
    start가 없으면 window가 그 말이어야 한다. 정답 범위가 한 칸이라는 것만으로는 못 가른다("가장 이른 시각" 요청도 한 칸)"""
    bad = []
    for g in grpo:
        if g["target"]["name"] != DRAFT:
            continue
        args, gold = g["target"]["args"], g["gold_turn"]
        want = fails.get((_skeleton(g["id"]), g["meta"]["turn"]))
        if want is not None:
            got = {k: v for k, v in args.items() if k != "source_call_uid"}
            if got != want:
                bad.append(f"{g['id']} 실패할 초안 인자 {got} ≠ 뼈대 {want}")
            continue
        diff = [
            k
            for k in ("chart_no", "date", "procedure", "staff")
            if k in gold.get("args", {}) and args.get(k) != gold["args"][k]
        ]
        lo, hi = ((gold.get("end") or {}).get("draft") or {}).get("start_range") or ("", "99")
        if args.get("start") and not lo <= args["start"] <= hi:
            diff.append("start")
        when = (whens or {}).get((_skeleton(g["id"]), g["meta"]["turn"]), ())
        if not args.get("start"):
            if any(w not in (*WINDOW_SAY, "earliest") for w in when):
                diff.append("start 없음")
            elif any(w in WINDOW_SAY and args.get("window") != WINDOW_SAY[w] for w in when):
                diff.append("window")
        if diff:
            bad.append(
                f"{g['id']} 초안 {diff} — 목표 {args} · 턴 정답 {gold.get('args')} {lo}~{hi}"
            )
    return bad


def reserved_hits(row: dict, reserved: set[str]) -> list[str]:
    """SFT 줄의 앞 대화(직원 말·답 글·카드)와 목표 인자에 보이는 reserved 환자 차트번호(정렬) — check_reserved가 보는 것"""
    head = _user(row).split("오늘: ")[0]
    args = json.dumps([f["arguments"] for f in _calls(row["messages"][-1])], ensure_ascii=False)
    return sorted(c for c in set(CHART_RE.findall(head + args)) if c in reserved)


def check_reserved(rows: list[dict], reserved: set[str]) -> list[str]:
    return [f"{r['id']} {hit}" for r in rows if (hit := reserved_hits(r, reserved))]


def dev_inputs() -> dict[str, str]:
    """dev 턴마다 실제 로컬 도구 단계 입력 글(앞 턴 = 기준선 A의 답 글·카드, stage_eval과 같은 넣기) — LLM 없음"""
    import tempfile

    from backend import assistant
    from evaluation.assistant import load_scenarios
    from evaluation.finetune.tools import stage_eval as se
    from shared.clinic import load_clinic

    paths, clinic = output_paths(), load_clinic()
    a_by = se.a_rows(load_runs(A_RUNS["dev"]), current_version())
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        conn = se.scenario_db(Path(tmp), paths["app"], paths["source"])
        try:
            for sc in load_scenarios("dev"):
                if sc["id"] not in a_by:
                    continue
                for k, t in enumerate(sc["turns"]):
                    cid = se._seed(conn, sc, a_by[sc["id"]], k)
                    history = assistant._history(conn, cid)[:-1]
                    lines = assistant._today_lines(conn, clinic)[:1] + assistant.date_table(
                        clinic.today
                    )
                    out[f"{sc['id']}:{k}"] = assistant._input(history, lines, t["user"])
        finally:
            conn.close()
    return out


DEV2_REPLY = "확인했습니다."  # dev2 앞 턴의 짧은 답 — A 실행 기록이 아직 없어 정답 도구 결과로 답 모양만 만든다


def dev2_inputs() -> dict[str, str]:
    """dev2 턴마다 로컬 도구 단계 입력 글 — 앞 턴 답은 그 턴 정답 도구(하나일 때)를 시나리오 DB에서 실제로 돌린 결과의
    목록·카드(history.reply_for, 학습 줄의 앞 답과 같은 모양). A 실행이 생기면 dev처럼 A 답으로 바꾼다. test2는 읽지
    않는다(load_scenarios가 dev2 분할만 돌려준다)"""
    import tempfile

    from backend import assistant
    from evaluation.assistant import load_scenarios
    from evaluation.assistant_scenarios import _registry, _run
    from evaluation.finetune.tools import history
    from evaluation.finetune.tools import stage_eval as se
    from shared.clinic import load_clinic

    paths, clinic = output_paths(), load_clinic()
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        conn = se.scenario_db(Path(tmp), paths["app"], paths["source"])
        tools = _registry(clinic)
        try:
            for sc in load_scenarios("dev2"):
                turns = []
                for t in sc["turns"][:-1]:
                    gold = t["gold"]
                    calls = []
                    names = [x for x in gold["tools"] if x not in (DRAFT, DONE, "ask_records")]
                    if len(names) == 1:
                        try:
                            calls = [
                                (names[0], gold["args"], _run(conn, tools, names[0], gold["args"]))
                            ]
                        except Exception:  # 인자가 둘 이상 도구 몫이 섞인 정답 — 답 글만
                            calls = []
                    r = history.reply_for(DEV2_REPLY, calls, set(), "pair", t["user"])
                    draft = (gold.get("end") or {}).get("draft") or {}
                    # 초안 턴의 실제 답은 초안 카드와 그 환자 카드를 붙인다(assistant._with_drafts) — id는 모양만
                    cards = r["cards"] + (
                        [
                            {"type": "draft", "id": "0"},
                            {"type": "patient", "id": draft["chart_no"]},
                        ]
                        if draft.get("chart_no")
                        else []
                    )
                    turns.append((t["user"], r["text"], cards))
                for k, t in enumerate(sc["turns"]):
                    cid = conn.execute(
                        "INSERT INTO ax_assistant_conversations (title, part, created_at)"
                        " VALUES (?, ?, ?)",
                        (sc["turns"][0]["user"][: assistant.TITLE_LEN], se.PART, assistant._now()),
                    ).lastrowid
                    for i, (user, text, cards) in enumerate(turns[:k]):
                        assistant._save(conn, cid, 2 * i + 1, "user", user)
                        assistant._save(conn, cid, 2 * i + 2, "assistant", text, cards)
                    assistant._save(conn, cid, 2 * k + 1, "user", t["user"])
                    conn.commit()
                    history_ = assistant._history(conn, cid)[:-1]
                    lines = assistant._today_lines(conn, clinic)[:1] + assistant.date_table(
                        clinic.today
                    )
                    out[f"{sc['id']}:{k}"] = assistant._input(history_, lines, t["user"])
        finally:
            conn.close()
    return out


def check_dev_shapes(
    sits: list[tuple[dict, dict]], dev: dict[str, str], procs: tuple[str, ...] = ()
) -> list[str]:
    """train 0줄인 dev 모양은 실패, MIN_DEV 미만은 경고로 출력만"""
    have = Counter(kinds.sit_key(s, DEV_KEYS) for s, g in sits if s["prior"] == "-")
    bad = []
    for key, k in dev_keys(dev, procs).items():
        if not have[k]:
            bad.append(f"{key} [{k}] train 0줄")
        elif have[k] < MIN_DEV:
            print(f"  (경고) dev 모양 {key} [{k}] train {have[k]}줄 < {MIN_DEV}")
    return bad


def dev_keys(dev: dict[str, str], procs: tuple[str, ...] = ()) -> dict[str, str]:
    """dev 턴 → 상황 열쇠(DEV_KEYS), 알고 두는 빈 모양(DEV_GAPS·DEV2_GAPS)은 뺀다 — check_dev_shapes가 보는 칸"""
    out = {}
    for key, text in sorted(dev.items()):
        k = kinds.sit_key(kinds.situation(text, [], None, procs), DEV_KEYS)
        if not (any(gap in k for gap in DEV_GAPS) or key in DEV2_GAPS):
            out[key] = k
    return out


def kinds_report(grpo: list[dict], coverage: dict, counts: dict[str, int]) -> str:
    """종류별 표(글) — 줄 종류별 수, 반대 행동 짝, 뼈대 턴 종류별 뼈대·변형·남긴 변형·줄·버린 이유"""
    by_kind = Counter(kinds.row_kind(g) for g in grpo)
    rows = Counter(g["meta"]["turn_kind"] for g in grpo)
    out = [f"train {len(grpo)}줄", "", "## 줄 종류(앞 호출 → 행동)"]
    out += [f"{n:5d}  {k}" for k, n in sorted(by_kind.items())]
    out += ["", "## 반대 행동 짝"] + [f"{n:5d}  {k}" for k, n in sorted(counts.items())]
    out += ["", "## 뼈대 턴 종류 — 뼈대 · 변형 · 남긴 변형 · train 줄 · 버린 이유"]
    for k, v in sorted(coverage.items()):
        out.append(
            f"{v['skeletons']:4d} {v['variants']:5d} {v['kept']:5d} {rows[k]:5d}  {k}  {v['dropped'] or ''}"
        )
    return "\n".join(out) + "\n"


def check_params(rows: list[dict], params: dict[str, list[str]]) -> list[str]:
    used = {
        (f["name"], k)
        for r in rows
        for f in _calls(r["messages"][-1])
        for k, v in f["arguments"].items()
        if v is not None
    }
    return [
        f"{t}.{p}"
        for t, ps in params.items()
        for p in ps
        if (t, p) not in used and (t, p) not in ALLOWED_UNUSED
    ]


def check_tools(rows: list[dict], params: dict[str, list[str]]) -> list[str]:
    turns: dict[str, set] = {}
    for r in rows:
        for f in _calls(r["messages"][-1]):
            turns.setdefault(f["name"], set()).add(_user(r))
    return [
        f"{t}: {len(turns.get(t, ()))}턴"
        for t in params
        if t != DONE and len(turns.get(t, ())) < MIN_TOOL_TURNS
    ]


def _cards(rows: list[dict]) -> Counter:
    seen, c = set(), Counter()
    for r in rows:
        u = _user(r)
        if u in seen:
            continue
        seen.add(u)
        for m in re.findall(r"카드: (\[.*?\])\n", u):
            c.update(x["type"] for x in json.loads(m))
    return c


def check_cards(rows: list[dict]) -> list[str]:
    return [] if _cards(rows)["call"] else ["앞 대화에 통화 카드 0"]


def over_length(rows: list[dict]) -> set[str] | None:
    """MAX_LEN을 넘어 SFT 노트북이 빼는 줄 id — 토큰나이저가 없으면 None"""
    model = next((p for p in sorted(MODELS.glob("*")) if (p / "tokenizer.json").exists()), None)
    if model is None:
        return None
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(model)
    over = set()
    for r in rows:
        text = tok.apply_chat_template(
            r["messages"], tools=r["tools"], tokenize=False, enable_thinking=False
        )
        if len(tok(text, add_special_tokens=False)["input_ids"]) > MAX_LEN:
            over.add(r["id"])
    return over


def dropped_key(g: dict) -> str:
    """길이 초과가 몰렸는지 보는 줄 종류 — 뼈대 턴 종류 + 줄 종류(앞 호출 → 행동)"""
    return f"{g['meta']['turn_kind']} | {kinds.row_kind(g)}"


def check_dropped(grpo: list[dict], over: set[str]) -> list[str]:
    """길이 초과로 빠지는 줄(over)을 뺀 뒤 줄 종류(dropped_key)마다 남는 줄이 0이거나 MAX_KIND_LOSS 넘게 줄면 그 종류 —
    TOKEN_GAPS에 적은 종류는 빼고"""
    total = Counter(dropped_key(g) for g in grpo)
    lost = Counter(dropped_key(g) for g in grpo if g["id"] in over)
    return [
        f"{k}: {total[k]}줄 중 {n}줄이 {MAX_LEN} 토큰을 넘어 빠진다(남는 줄 {total[k] - n})"
        for k, n in sorted(lost.items())
        if n > total[k] * MAX_KIND_LOSS and k not in TOKEN_GAPS
    ]


def check_tokens(rows: list[dict], grpo: list[dict]) -> list[str]:
    over = over_length(rows)
    if over is None:
        print("  (tokens 건너뜀 — models/에 토큰나이저 없음)")
        return []
    share = len(over) / max(1, len(rows))
    bad = [f"{len(over)}행({share:.1%}) > {MAX_LEN}"] if share > MAX_OVER else []
    for k in sorted({dropped_key(g) for g in grpo if g["id"] in over} & TOKEN_GAPS.keys()):
        print(f"  (알고 둠) 길이 초과로 빠지는 종류 {k} — {TOKEN_GAPS[k]}")
    return bad + check_dropped(grpo, over)


def report(rows: list[dict]) -> None:
    replies = {_last_reply(r) for r in rows if _last_reply(r)}
    lens = [len(x.split("\n카드:")[0]) for x in replies]
    lists = sum("\n- " in x for x in replies)
    a = [r for r in load_runs(A_RUNS["dev"]) if r["version"] == current_version()]
    a_texts = [t["text"] for r in a for t in r["turns"][:-1]]
    a_cards = Counter(c["type"] for r in a for t in r["turns"][:-1] for c in t["cards"])
    print(
        f"  앞 답 길이 중앙 {statistics.median(lens) if lens else 0} · 목록 {lists}/{len(replies)}"
        f"  | dev A 중앙 {statistics.median(len(t) for t in a_texts) if a_texts else 0}"
        f" · 목록 {sum(chr(10) + '- ' in t for t in a_texts)}/{len(a_texts)}"
    )
    print(f"  카드 {dict(_cards(rows))}  | dev A {dict(a_cards)}")
    for t, c in sorted(after_counts(rows).items()):
        print(f"  {t} 뒤: 끝내기 {c[True]} · 초안 {c[False]}")


LOOKUP_ONCE_MIN = 0.40  # 조회 한 번 → 끝 턴이 train 턴에서 차지하는 하한(튜닝 설계 §5.2, dev 71%)
FIRST_CALL_MIN = 0.27  # 첫 턴 첫 호출 줄의 하한(dev·dev2 첫 턴이 턴의 45.2%)
TARGET_MIN = {"prep_rows": 0.03, "ask_records": 0.03}  # 목표 줄 비율 하한
LONG_LIST, LATE_POS, MIN_LONG = (
    5,
    3,
    30,
)  # 사람 목록 LONG_LIST줄 이상·LATE_POS번째 이후 대상인 줄 하한
ONCE_SKIP = {DRAFT, "free_slots", DONE}  # 조회 한 번 턴으로 세지 않는 도구
REMOVED = (
    "invented",
    "call_chart",
    "overlap",
    "name_missed",
)  # simplify가 빼는 줄 모양 — 남으면 안 된다
MERGE_F = {
    "#latest_first",
    "#after_first",
    "#late_end",
}  # 이름 + 늦은 시각·N시 이후 → 이름 조회 먼저


def _list_pos(g: dict, names: dict[str, str]) -> tuple[int, int] | None:
    """목표 차트의 사람이 가장 가까운 사람 목록 답에서 (목록 줄 수, 몇 번째) — 목록·차트가 없으면 None"""
    chart = g["target"]["args"].get("chart_no")
    turns = kinds.parse_input(kinds.input_text(g))["turns"]
    lists = [kinds._bullets(t["reply"]) for t in turns if kinds.people_list(t["reply"])]
    if not chart or not lists or chart not in names:
        return None
    rows = lists[-1]
    at = next((i for i, b in enumerate(rows, 1) if b[2:].startswith(names[chart])), None)
    return (len(rows), at) if at else None


def check_simple(grpo: list[dict], names: dict[str, str] | None = None) -> list[str]:
    """5차 단순화(simplify, 튜닝 설계 §5.2) 검사 — (가) 조회 한 번 → 끝 턴 비율 ≥ LOOKUP_ONCE_MIN, (나) 첫 턴 첫 호출
    줄 ≥ FIRST_CALL_MIN·준비표·문서 질문 목표 줄 ≥ TARGET_MIN, (다) 사람 목록에서 값을 옮기는 줄 중 목록 LONG_LIST줄
    이상·LATE_POS번째 이후 대상이 MIN_LONG 이상(names를 줄 때), (라) simplify가 빼는 모양 0·동명이인 MANY명 이상 뒤 초안
    0, (마) 합친 정답이 갈리지 않음 — C 첫 턴 이름 + 날짜·시술 빠진 요청은 조회 없이 끝, F 첫 턴 이름 + "N시 이후·
    제일 늦은" 예약은 이름 조회가 첫 호출"""
    bad = []
    if not grpo:
        return ["줄 없음"]
    turns: dict[tuple, list[dict]] = {}
    for g in grpo:
        turns.setdefault(simplify.turn_key(g), []).append(g)
    once = sum(
        len(set(rs[0]["gold_turn"]["tools"])) == 1
        and not set(rs[0]["gold_turn"]["tools"]) & ONCE_SKIP
        for rs in turns.values()
    )
    if once < LOOKUP_ONCE_MIN * len(turns):
        bad.append(f"(가) 조회 한 번 → 끝 턴 {once}/{len(turns)} < {LOOKUP_ONCE_MIN:.0%}")
    first = [g for g in grpo if g["meta"]["turn"] == 0 and not g["prior_calls"]]
    firsts = [g for g in first if not kinds.parse_input(kinds.input_text(g))["turns"]]
    if len(firsts) < FIRST_CALL_MIN * len(grpo):
        bad.append(f"(나) 첫 턴 첫 호출 줄 {len(firsts)}/{len(grpo)} < {FIRST_CALL_MIN:.0%}")
    for tool, share in TARGET_MIN.items():
        n = sum(g["target"]["name"] == tool for g in grpo)
        if n < share * len(grpo):
            bad.append(f"(나) {tool} 목표 줄 {n}/{len(grpo)} < {share:.0%}")
    if names is not None:
        pos = [p for g in grpo if (p := _list_pos(g, names))]
        far = sum(n >= LONG_LIST and at >= LATE_POS for n, at in pos)
        if far < MIN_LONG:
            bad.append(
                f"(다) 목록 {LONG_LIST}줄 이상·{LATE_POS}번째 이후 대상 줄 {far} < {MIN_LONG}"
                f"(목록에서 옮기는 줄 {len(pos)})"
            )
    sizes = [n for rs in turns.values() if (n := simplify.list_copy_len(rs))]
    if sizes and sum(n >= simplify.LONG_LIST for n in sizes) * 2 < len(sizes):
        long = sum(n >= simplify.LONG_LIST for n in sizes)
        bad.append(
            f"(다) 목록에서 값을 옮기는 턴 중 {simplify.LONG_LIST}줄 이상 목록 {long}/{len(sizes)} < 절반"
        )
    found, failed = Counter(), set()
    for g in grpo:
        f = simplify.features(g)
        for k in REMOVED:
            found[simplify.REASONS[k]] += k in f
        if "failed_prev" in f:
            failed.add(simplify.turn_key(g))
    if len(failed) > sum(simplify.FAILED_KEEP.values()):  # ③은 갈래마다 FAILED_KEEP턴만 남긴다
        bad.append(f"(라) {simplify.REASONS['failed_prev']}: {len(failed)}턴")
        found[simplify.REASONS["many"] + " 뒤 초안"] += (
            "many" in f and g["target"]["name"] == DRAFT
        )
    bad += [f"(라) {k}: {n}줄" for k, n in sorted(found.items()) if n]
    for g in first:  # A: 앞 직원 말에서 이름으로 부른 환자를 이번 말이 받으면 카드 수와 무관하게 이름 조회가 먼저
        p = kinds.parse_input(kinds.input_text(g))
        chart = g["target"]["args"].get("chart_no")
        if p["turns"] and chart and kinds.named_before(p["said"], p["turns"]) != "-":
            bad.append(
                f"(마) A {g['id']}: 앞 말의 이름 환자에 첫 호출 {g['target']['name']}(차트)"
            )
    for g in (
        firsts
    ):  # 합친 묶음은 뼈대 턴 꼬리표로 센다(낱말 읽기는 "정보창에 올려 봐"를 예약으로 읽는다)
        tags = set(g["meta"]["turn_kind"].split())
        if tags & {f"#{m}" for m in simplify.END_FIRST} and g["target"]["name"] != DONE:
            bad.append(f"(마) C {g['id']}: 첫 턴 값 빠진 요청의 첫 호출 {g['target']['name']}")
        if tags & MERGE_F and g["target"]["name"] != QUERY:
            bad.append(
                f"(마) F {g['id']}: 첫 턴 늦은 시각·N시 이후의 첫 호출 {g['target']['name']}"
            )
    return bad


# ── 6차(4B RL 설계 §2.1·§2.5) — 검사는 더하기만, 규칙은 그대로 ─────────────────────────


def reserved_set() -> set[str]:
    """reserved 검사가 보는 환자 — 5차 격리(avoid_patients) + holdout(dev3·시험지, 4B RL 설계 §2.5·§9.1).
    holdout이 아직 없으면 5차와 같다"""
    return avoid_patients(taken_keys()) | holdout_patients()


def check_boost(grpo: list[dict], strata, procs: tuple[str, ...] = ()) -> list[str]:
    """학습 전 4B 0점 보강 대상 층(kinds.pick_kind)마다 train 줄 ≥ kinds.RARE_MAX(4B RL 설계 §2.3·§2.5)"""
    have = Counter(kinds.pick_kind(g, procs) for g in grpo)
    return [
        f"{k}: {have[k]}줄 < {kinds.RARE_MAX}" for k in sorted(strata) if have[k] < kinds.RARE_MAX
    ]


def contrast_floors() -> dict[str, int]:
    """contrast 하한 칸 → 하한(CONTRASTS 그대로 — 같은 이름이 여러 짝에 나오면 큰 하한). 0이어야 하는 쪽은 뺀다"""
    out: dict[str, int] = {}
    for a, b, min_a, min_b in CONTRASTS:
        sides = [(a, min_a)] + ([] if b in ZERO_SIDE else [(b, min_b)])
        for label, n in sides:
            if n:
                out[label] = max(out.get(label, 0), n)
    return out


def _once(g: dict) -> bool:
    """check_simple (가) — 조회 한 번 → 끝 턴의 줄"""
    tools = set(g["gold_turn"]["tools"])
    return len(tools) == 1 and not tools & ONCE_SKIP


def _first_call(g: dict) -> bool:
    """check_simple (나) — 첫 턴 첫 호출 줄(앞 대화·앞 호출 없음)"""
    return (
        g["meta"]["turn"] == 0
        and not g["prior_calls"]
        and not kinds.parse_input(kinds.input_text(g))["turns"]
    )


def _far(g: dict, names: dict[str, str]) -> bool:
    """check_simple (다) — 긴 목록의 뒤쪽 대상을 옮기는 줄"""
    p = _list_pos(g, names)
    return bool(p) and p[0] >= LONG_LIST and p[1] >= LATE_POS


def row_cells(
    s: dict, g: dict, procs: tuple[str, ...] = (), names: dict[str, str] | None = None
) -> set[str]:
    """줄 하나가 세는 하한 칸 — shortfall과 같은 이름. contrast는 줄 하나만 넣은 contrast_counts로 센다(셈 로직은 한 벌)"""
    out = {f"contrast:{k}" for k, n in contrast_counts([(s, g)]).items() if n}
    kind = _base_kind(g["meta"]["turn_kind"])
    out |= {f"coverage:{kind}", f"coverage_sk:{kind}", f"boost:{kinds.pick_kind(g, procs)}"}
    out |= {"simple:once"} if _once(g) else set()
    out |= {"simple:first"} if _first_call(g) else set()
    out |= {f"simple:target:{g['target']['name']}"} if g["target"]["name"] in TARGET_MIN else set()
    out |= {"simple:far"} if names is not None and _far(g, names) else set()
    t = g["target"]
    out |= {f"tool:{t['name']}"} | {
        f"enum:{t['name']}.{k}={str(v).lower()}" for k, v in t["args"].items()
    }
    out |= {f"dev:{kinds.sit_key(s, DEV_KEYS)}"} if s["prior"] == "-" else set()
    return out


def turn_text(g: dict) -> str:
    """줄의 입력 글(check_tools가 턴 하나로 세는 단위 — SFT 줄의 사용자 메시지와 같다)"""
    return g["prompt"][1]["content"]


def _ratio_need(n: int, total: int, share: float) -> int:
    """비율 하한 share를 채우려면 그 칸의 줄을 몇 개 더 넣어야 하나(넣은 줄은 분모에도 든다)"""
    if n >= share * total:
        return 0
    return max(1, math.ceil((share * total - n) / (1 - share)))


def shortfall(
    grpo: list[dict],
    coverage: dict,
    procs: tuple[str, ...] = (),
    names: dict[str, str] | None = None,
    boost=(),
    dev: dict[str, str] | None = None,
) -> dict[str, int]:
    """실패한 하한 칸 → 모자란 줄 수(4B RL 설계 §2.1 ③ 되살리기 입력) — check_contrast(하한·RATIO)·check_coverage·
    check_simple (가)·(나)·(다)·check_enums·check_tools·check_dev_shapes(dev를 줄 때)·check_boost와 같은 규칙·상수.
    0이어야 하는 쪽·상한·줄 하나로 귀속할 수 없는 규칙(params·cards·tokens·conflict·목록 절반)은 되살리기로 고칠 수
    없어 넣지 않는다(그 검사는 audit이 그대로 실패시킨다)"""
    sits = situations(grpo, procs)
    counts = contrast_counts(sits)
    need: dict[str, int] = {}
    for label, floor in contrast_floors().items():
        if counts.get(label, 0) < floor:
            need[f"contrast:{label}"] = floor - counts.get(label, 0)
    for (a, b), lo in RATIO.items():
        na, nb = counts.get(a, 0), counts.get(b, 0)
        if nb and na / nb < lo:
            need[f"contrast:{a}"] = max(need.get(f"contrast:{a}", 0), math.ceil(lo * nb - na))
    rows = Counter(_base_kind(g["meta"]["turn_kind"]) for g in grpo)
    skel: dict[str, set] = {}
    for g in grpo:
        skel.setdefault(_base_kind(g["meta"]["turn_kind"]), set()).add(_skeleton(g["id"]))
    merged = Counter()
    for k, v in coverage.items():
        merged[_base_kind(k)] += v["skeletons"]
    for k, n in sorted(merged.items()):
        if not n or simplify.reduced(k):
            continue
        if rows[k] < MIN_KIND_ROWS:
            need[f"coverage:{k}"] = MIN_KIND_ROWS - rows[k]
        if len(skel.get(k, ())) < MIN_KIND_SKELETONS:
            need[f"coverage_sk:{k}"] = MIN_KIND_SKELETONS - len(skel.get(k, ()))
    turns = {simplify.turn_key(g): g for g in grpo}
    if n := _ratio_need(sum(map(_once, turns.values())), len(turns), LOOKUP_ONCE_MIN):
        need["simple:once"] = n
    if n := _ratio_need(sum(map(_first_call, grpo)), len(grpo), FIRST_CALL_MIN):
        need["simple:first"] = n
    for tool, share in TARGET_MIN.items():
        if n := _ratio_need(sum(g["target"]["name"] == tool for g in grpo), len(grpo), share):
            need[f"simple:target:{tool}"] = n
    if names is not None and (far := sum(_far(g, names) for g in grpo)) < MIN_LONG:
        need["simple:far"] = MIN_LONG - far
    have = Counter(kinds.pick_kind(g, procs) for g in grpo)
    for k in sorted(boost):
        if have[k] < kinds.RARE_MAX:
            need[f"boost:{k}"] = kinds.RARE_MAX - have[k]
    if grpo:
        used = Counter(
            (g["target"]["name"], k, str(v).lower())
            for g in grpo
            for k, v in g["target"]["args"].items()
        )
        for name, k, v in enum_options(grpo[0]["tools"]):
            if (n := used[(name, k, str(v).lower())]) < MIN_ENUM:
                need[f"enum:{name}.{k}={str(v).lower()}"] = MIN_ENUM - n
        turns: dict[str, set] = defaultdict(set)
        for g in grpo:
            turns[g["target"]["name"]].add(turn_text(g))
        for t in grpo[0]["tools"]:
            name = t["function"]["name"]
            if name != DONE and len(turns[name]) < MIN_TOOL_TURNS:
                need[f"tool:{name}"] = MIN_TOOL_TURNS - len(turns[name])
    if dev is not None:
        seen = Counter(kinds.sit_key(s, DEV_KEYS) for s, _g in sits if s["prior"] == "-")
        for k in set(dev_keys(dev, procs).values()):
            if not seen[k]:
                need[f"dev:{k}"] = 1
    return need


def sft_of(g: dict) -> dict:
    """GRPO 줄 → 같은 줄의 SFT 줄 모양(프롬프트 + 목표 호출 메시지 — examples._rows·shared.qwen_tools.to_qwen과 같다)"""
    t = g["target"]
    call = {"type": "function", "function": {"name": t["name"], "arguments": t["args"]}}
    msg = {"role": "assistant", "content": "", "tool_calls": [call]}
    return {"id": g["id"], "messages": [*g["prompt"], msg], "tools": g["tools"]}


def _jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def grpo_main() -> int:
    """--grpo — GRPO 문제 묶음 점검(모듈 독스트링)"""
    from evaluation.finetune.tools import grpo_pool
    from evaluation.finetune.tools.skeletons import similar

    grpo = _jsonl(grpo_pool.POOL) + _jsonl(grpo_pool.HOLD)
    rows = [sft_of(g) for g in grpo]
    conn = sqlite3.connect(f"file:{output_paths()['source']}?mode=ro", uri=True)
    names = dict(conn.execute("SELECT chart_no, name FROM emr_patients"))
    procs = proc_words(conn)
    conn.close()
    skeletons = json.loads(SKELETONS.read_text(encoding="utf-8"))
    if grpo_pool.SKELETONS.exists():
        skeletons += json.loads(grpo_pool.SKELETONS.read_text(encoding="utf-8"))
    pool_ids = {g["id"] for g in _jsonl(grpo_pool.POOL)}
    both = _jsonl(DATA / "grpo_train.jsonl") + [g for g in grpo if g["id"] in pool_ids]
    sits = situations(both, procs)
    zero = [x for x in check_contrast(contrast_counts(sits)) if x.endswith("≠ 0")]
    sk_of = grpo_pool._sk
    hold_sk = {sk_of(g["id"]) for g in grpo if g["id"] not in pool_ids}
    dev2 = grpo_pool._dev2_texts()
    phrases = grpo_pool.dev2_phrases(dev2, procs)
    leak = [
        f"{r['id']} {why}"
        for r in rows
        if r["id"].startswith("gr-")
        for why in (
            ["dev2 문장과 닮음"] * similar(_said(r), dev2)
            + [f"dev2 구절 {p}" for p in [grpo_pool.has_phrase(_said(r), phrases)] if p]
        )
    ]
    checks = {
        "grpo": check_grpo(grpo),
        "known": check_known(rows),
        "ordinal": check_ordinal(rows, names),
        "homonym": check_homonym(grpo),
        "draft_target": check_draft_target(grpo, fail_args(skeletons), draft_whens(skeletons)),
        "reserved": check_reserved(rows, reserved_set()),
        "recover": check_recover(rows),
        "done_after": [x for x in check_done_after(rows) if "요청 없는 초안" in x],
        "tokens": [x for x in check_tokens(rows, grpo) if "토큰을 넘어" not in x],
        "conflict": check_conflict(sits),
        "contrast_zero": zero,
        "hold_pool": sorted({sk_of(i) for i in pool_ids} & hold_sk),
        "dev2": leak,
    }
    print(f"풀 {len(pool_ids)}줄 · 검증 {len(grpo) - len(pool_ids)}줄")
    for name, bad in checks.items():
        print(
            f"[{'OK ' if not bad else 'FAIL'}] {name}"
            + (f" {len(bad)}건:\n    " + "\n    ".join(bad[:8]) if bad else "")
        )
    return 1 if any(checks.values()) else 0


def run_checks(
    folder: Path, skeleton_files: list[Path], boost=None, dev: dict[str, str] | None = None
) -> tuple[dict[str, list[str]], dict[str, int], int]:
    """folder의 train 줄로 검사 전부 → (검사 → 걸린 것, 짝 수, train 줄 수). 종류별 표는 folder/audit_kinds.txt.
    boost(보강 대상 층)를 주면 check_boost도. dev None이면 dev_inputs() | dev2_inputs()"""
    rows = _jsonl(folder / "sft_train.jsonl")
    grpo = _jsonl(folder / "grpo_train.jsonl")
    params = json.loads((folder / "tool_params.json").read_text(encoding="utf-8"))
    conn = sqlite3.connect(f"file:{output_paths()['source']}?mode=ro", uri=True)
    names = dict(conn.execute("SELECT chart_no, name FROM emr_patients"))
    procs = proc_words(conn)
    conn.close()
    coverage = json.loads((folder / "coverage.json").read_text(encoding="utf-8"))
    skeletons = [sk for f in skeleton_files for sk in json.loads(f.read_text(encoding="utf-8"))]
    sits = situations(grpo, procs)
    counts = contrast_counts(sits)
    (folder / "audit_kinds.txt").write_text(kinds_report(grpo, coverage, counts), encoding="utf-8")
    checks = {
        "coverage": check_coverage(grpo, coverage),
        "enums": check_enums(rows),
        "conflict": check_conflict(sits),
        "contrast": check_contrast(counts),
        "named": check_named(rows, names),
        "homonym": check_homonym(grpo),
        "draft_target": check_draft_target(grpo, fail_args(skeletons), draft_whens(skeletons)),
        "reserved": check_reserved(rows, reserved_set()),
        "dev_shapes": check_dev_shapes(
            sits, dev_inputs() | dev2_inputs() if dev is None else dev, procs
        ),
        "known": check_known(rows),
        "ordinal": check_ordinal(rows, names),
        "done_after": check_done_after(rows),
        "recover": check_recover(rows),
        "grpo": check_grpo(grpo),
        "params": check_params(rows, params),
        "tools": check_tools(rows, params),
        "cards": check_cards(rows),
        "tokens": check_tokens(rows, grpo),
        "simple": check_simple(grpo, names),
    }
    if boost is not None:
        checks["boost"] = check_boost(grpo, boost, procs)
    if rows:
        report(rows)
    return checks, counts, len(rows)


def print_checks(checks: dict[str, list[str]]) -> None:
    for name, bad in checks.items():
        print(
            f"[{'OK ' if not bad else 'FAIL'}] {name}"
            + (f" {len(bad)}건:\n    " + "\n    ".join(bad[:8]) if bad else "")
        )


# ── 시험지(--probe, 4B RL 설계 §6.5) ───────────────────────────
PROBE_REF_FILES = (
    "sft_train.jsonl",
    "sft_valid.jsonl",
    "pool.jsonl",
    "hold.jsonl",
)  # data/r6 비교 줄


def staff_texts(row: dict) -> list[str]:
    """줄(SFT messages·GRPO prompt)의 직원 말 — 앞 대화의 직원 말 차례대로 + 이번 말"""
    p = kinds.parse_input(kinds.input_text(row))
    return [t["user"] for t in p["turns"]] + ([p["said"]] if p["said"] else [])


def _flat(text: str) -> str:
    return re.sub(r"\s", "", text)


def probe_refs(texts) -> dict:
    """비교 문장 → {same: 띄어쓰기 없앤 꼴 집합, by_len: 글자 수 → 문장} — 닮음은 글자 수가 가까운 문장만 본다"""
    by_len: dict[int, list[str]] = defaultdict(list)
    for t in sorted(set(texts)):
        by_len[len(t)].append(t)
    return {"same": {_flat(t) for t in texts}, "by_len": dict(by_len)}


def like_ref(text: str, refs: dict) -> str | None:
    """같은 문장·닮은 문장이면 그 이유. difflib 비율이 SIMILAR 이상이려면 짧은 쪽 ÷ 긴 쪽이 SIMILAR / (2 − SIMILAR)
    이상이라 그 글자 수 띠의 문장만 skeletons.similar로 본다"""
    if _flat(text) in refs["same"]:
        return "같은 문장"
    n = len(text)
    lo, hi = math.ceil(n * SIMILAR / (2 - SIMILAR)), math.floor(n * (2 - SIMILAR) / SIMILAR)
    near = [t for k in range(lo, hi + 1) for t in refs["by_len"].get(k, ())]
    return "닮은 문장" if similar(text, near) else None


def other_names(names: dict[str, str], probe: set[str]) -> re.Pattern | None:
    """시험지 환자 밖 환자 이름(낱말째) — 시험지 환자와 같은 이름은 가릴 수 없어 뺀다"""
    mine = {names[c] for c in probe if c in names}
    other = {n for c, n in names.items() if n and c not in probe and n not in mine}
    if not other:
        return None
    alt = "|".join(re.escape(n) for n in sorted(other, key=lambda n: (-len(n), n)))
    return re.compile(f"(?<![가-힣0-9])({alt})")


def probe_row_problems(
    row: dict, refs: dict, phrases: set[str], probe: set[str], others, memo: dict | None = None
) -> list[str]:
    """시험지 줄 하나의 문제(모듈 독스트링 --probe rows) — 빈 목록이면 통과. memo는 같은 직원 말의 닮음 판정을 다시
    하지 않게(앞 대화가 줄마다 되풀이된다)"""
    from evaluation.finetune.tools.grpo_pool import has_phrase

    memo = {} if memo is None else memo
    out = []
    for text in staff_texts(row):
        if text not in memo:
            memo[text] = like_ref(text, refs)
        if memo[text]:
            out.append(memo[text])
        if p := has_phrase(text, phrases):
            out.append(f"dev 구절 {p}")
        out += [f"직원 말 환자 {c}" for c in sorted(set(CHART_RE.findall(text)) - probe)]
        if others is not None and (m := others.search(text)):
            out.append(f"직원 말 환자 이름 {m.group(1)}")
    gold = json.dumps([row["gold_turn"], row["target"]["args"]], ensure_ascii=False)
    out += [f"정답 환자 {c}" for c in sorted(set(CHART_RE.findall(gold)) - probe)]
    return out


def check_probe_rows(
    rows: list[dict], refs: dict, phrases: set[str], probe: set[str], others
) -> list[str]:
    memo: dict = {}
    return [
        f"{r['id']} {why}"
        for r in rows
        for why in probe_row_problems(r, refs, phrases, probe, others, memo)
    ]


def check_probe_plans(probe_sks: list[dict], others: list[dict]) -> list[str]:
    seen = {plan_key(s["plan"]) for s in others}
    return [f"{s['id']} 같은 plan" for s in probe_sks if plan_key(s["plan"]) in seen]


def probe_inputs(folder: Path) -> tuple[dict, set[str], list[str]]:
    """시험지 비교 재료 → (probe_refs, dev·dev2 구절, 없는 비교 줄 파일). dev·dev2만 읽는다(test·test2는 읽지 않는다)"""
    from evaluation.assistant import load_scenarios
    from evaluation.finetune.tools.grpo_pool import dev2_phrases

    dev = [t["user"] for sp in ("dev", "dev2") for s in load_scenarios(sp) for t in s["turns"]]
    missing = [n for n in PROBE_REF_FILES if not (folder / n).exists()]
    texts = list(dev)
    for n in PROBE_REF_FILES:
        if (folder / n).exists():
            texts += [t for r in _jsonl(folder / n) for t in staff_texts(r)]
    conn = sqlite3.connect(f"file:{output_paths()['source']}?mode=ro", uri=True)
    procs = proc_words(conn)
    conn.close()
    return probe_refs(texts), dev2_phrases(dev, procs), missing


def probe_main() -> int:
    """--probe — 시험지 점검(모듈 독스트링)"""
    from evaluation.finetune.tools import probe as pr

    if not pr.PROBE.exists():
        print(f"시험지 없음: {pr.PROBE} — probe build 먼저")
        return 1
    rows = _jsonl(pr.PROBE)
    pairs = {r["meta"]["pair"] for r in rows}
    probe_sks = [
        s for s in json.loads(pr.PROBE_SKELETONS.read_text(encoding="utf-8")) if s["id"] in pairs
    ]
    refs, phrases, missing = probe_inputs(pr.R6)
    hold = holdout_patients(part="probe")
    conn = sqlite3.connect(f"file:{output_paths()['source']}?mode=ro", uri=True)
    names = dict(conn.execute("SELECT chart_no, name FROM emr_patients"))
    conn.close()
    checks = {
        "files": [f"비교 줄 파일 없음 {n}" for n in missing],
        "rows": check_probe_rows(rows, refs, phrases, hold, other_names(names, hold)),
        "plans": check_probe_plans(probe_sks, pr.base_skeletons()),
    }
    print(f"시험지 {len(rows)}줄(짝 {len(pairs)})")
    print_checks(checks)
    return 1 if any(checks.values()) else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="툴콜링 학습 데이터 점검(모듈 독스트링)")
    parser.add_argument("--grpo", action="store_true", help="GRPO 문제 묶음 점검")
    parser.add_argument(
        "--data",
        choices=("five", "r6"),
        default="five",
        help="r6 — 6차 줄 폴더(data/r6)를 읽는다. 검사 규칙은 같고 보강 층 하한이 더해진다(4B RL 설계 §2.5)",
    )
    parser.add_argument(
        "--probe", action="store_true", help="시험지(data/r6/probe.jsonl) 점검(4B RL 설계 §6.5)"
    )
    args = parser.parse_args(argv)
    if args.grpo and args.data != "five":
        parser.error("--grpo는 5차 문제 묶음만 본다 — --data r6와 함께 쓰지 않는다")
    if args.probe and (args.grpo or args.data != "five"):
        parser.error("--probe는 시험지만 본다 — --grpo·--data와 함께 쓰지 않는다")
    if args.probe:
        return probe_main()
    if args.grpo:
        return grpo_main()
    folder, skeleton_files, boost = DATA, [SKELETONS], None
    if args.data == "r6":  # 읽을 폴더만 바꾼다 — 5차 줄 파일은 열지 않는다
        from evaluation.finetune.tools import round6

        folder, skeleton_files = round6.R6, [SKELETONS, round6.R6_SKELETONS]
        boost = round6.boost_strata()
    checks, counts, n = run_checks(folder, skeleton_files, boost)
    if (
        args.data == "r6"
    ):  # 시험 전용 달(4B RL 설계 §2.2) — make verify와 같은 검사를 H2 길목에서도
        from generator.verify import assistant_scenarios as av

        checks["시험 전용 달(verify check_r6_months)"] = [
            f"{x['file']} {x['id']} {x['problem']}" for x in av.check_r6_months(None, None)
        ]
    print(f"train {n}행 · 종류별 표 → {folder / 'audit_kinds.txt'}")
    for k, c in sorted(counts.items()):
        print(f"  짝 {k}: {c}")
    print_checks(checks)
    return 1 if any(checks.values()) else 0


if __name__ == "__main__":
    sys.exit(main())

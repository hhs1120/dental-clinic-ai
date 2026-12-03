"""툴콜링 학습 예 만들기 — 튜닝 설계 §5.2·§6.2. 뼈대(skeletons.py)의 말투 변형(phrasing.py 캐시)마다 실제 AI 비서 턴을
대본 게이트웨이로 다시 돌려(2차 잡기, capture.py) 도구 단계 호출마다 받은 입력을 shared/qwen_tools.to_qwen으로 Qwen 채팅
형식에 옮긴다 — 게이트웨이 mlx 갈래와 같은 함수라 학습 입력과 추론 입력이 같다.

- 2차 잡기: 사용자 글은 변형 문장(ask_records의 question도), 답 단계는 실제 답 모양(history.reply_for — 변형의 짧은
  답 + 결과 목록, 도구별 카드) — assistant._reply가 결과 안 대상만 남겨 다음 턴 앞 대화에 들어간다. 대본은 그 앞 대화로
  정답을 알 수 있게 바꾼다(history.rewrite — 이름 조회·앞 목록 다시 부르기, 알 수 없으면 변형을 버리고 센다). 답
  검사(assistant._check)에 걸려 FAILED_TEXT가 된 턴(상태 ok 아님)이 있는 변형은 버리고 센다 — 일부러 실패로 둔 앞 턴은 뺀다
- 쉬운 유형(THIN_TYPES)의 기존 뼈대는 첫 변형만 쓴다. 쉬운 첫 턴 줄(호출 하나 + 끝)은 행동마다 OPEN_KEEP 시나리오만
  남긴다(thin_open — 뒤 턴의 앞 대화로는 그대로 남는다). 미예약 목록 첫 턴은 OPEN_KEEP_BY만큼, 그중 OPEN_REL_SHARE는
  "지난주" 같은 상대 기간 표현으로
- 휴진일 예약 요청 턴(뼈대 꼬리표 closed_day이고 조회만 look_only가 아님)은 대본을 초안 길로 바꾼다
  (history.closed_booking — 입력만으로는 휴진을 알 수 없어 영업일과 같은 길, 초안이 closed_day로 막힌 뒤 끝). 어느
  길인지는 낱말이 아니라 꼬리표가 정하고, 바꿔 쓴 말에 예약 요청 말이 없는 변형은 버린다(옛 길 free_slots로 남기지 않는다)
- 초안 실패 뒤 끝내기 턴(뼈대 턴의 fail — skeletons 보강 4단계)은 대본을 초안(실패가 정답: fails 그 코드) → 끝으로
  바꾼다. 휴진일과 같은 장치라 실제 도구가 그 코드로 실패하지 않으면 변형을 버린다. 그 턴의 답은 FAIL_REPLY
- 버린 변형은 이유별(dropped)과 뼈대 턴 종류별(coverage — kinds.turn_kind마다 뼈대·변형·남긴 변형·줄·버린 이유)로 센다.
  coverage는 data/coverage.json에 쓰고 audit가 0줄 종류를 잡는다. GRPO 줄에는 meta(유형·꼬리표·턴·턴 종류)를 붙인다
- 회복 예(§5.2): 예약·빈 시간 호출이 있는 뼈대의 RECOVER_SHARE(뼈대 id로 정함)는 첫 그 호출 앞에 시술 이름만 틀린
  호출(wrong_name — 다른 시술 첫 낱말을 붙인 등록 안 된 이름)을 넣는다. 틀린 호출 예(train False)는 SFT·GRPO 목표에서 빼고,
  다음 예의 prior_calls에 실패한 호출로 남는다
- 의도 검사(phrasing.intent_problems — 조회만 턴의 예약 요청 말, 쓰기 거절 턴의 빠진 요청)에 걸린 변형은 잡기 전에
  버리고 센다 — 그 검사 전에 들여온 캐시 줄도 잘못 붙은 정답이 학습 파일에 들어가지 않게
- 대본의 학습 목표 호출이 실제 도구에서 실패한 변형(정답 계산과 도구가 어긋난 뼈대)도 버리고 센다
- done_tools 줄이기(§5.2): 결과 뒤 끝(이번 턴 앞 호출이 모두 성공한 뒤의 done_tools) 줄은 train DONE_KEEP개만 남긴다
  — 앞 성공 호출 도구별로 고르게(그 도구 뒤 다른 목표의 DONE_FLOOR배는 남긴다), valid는 같은 비율. 즉시 끝(앞 호출
  없음)·회복 예(실패한 호출 뒤)·도구 호출 줄·기간만 말한 예약 턴(꼬리표 span_book — 빈 시간을 본 뒤 초안을 쓰지 않고
  끝내는 자리)·휴진일 빈 시간만 물은 턴(꼬리표 closed_day + look_only)의 끝 줄은 다 남긴다
- 보강 5단계 뼈대(꼬리표 FIX5 — 이름 조회 0명 뒤 끝, 동명이인을 못 가린 뒤 끝, 새 이름 한 명 → 초안, n번째 + 통화
  카드만): 앞 뼈대의 줄이 그대로 남게 따로 다룬다 — 앞 대화 모양은 뼈대마다 따로 만든 난수(NEW_HISTORY_STAGE), 분할은
  새 뼈대끼리(NEW_VALID_STAGE), 줄이기 뽑기(thin_open·thin_done)에는 넣지 않는다. 첫 턴이 쉬운 첫 턴(호출 하나 + 끝)이면
  그 줄은 쓰지 않고(뒤 턴의 앞 대화로만 남는다) 나머지 줄은 다 남긴다. 동명이인을 못 가리는 턴의 대본은
  history.homonym_end(이름 조회 → [앞 목록 다시] → 끝), 0명 턴은 이름 조회 → 끝 그대로
- 보강 6단계 뼈대(꼬리표 FIX6 — 첫 턴 이름 예약인데 날짜·시술 없음: 이름 조회 한 명 → 끝, 그 짝): 보강 5단계와 같게
  다루고 분할만 따로 뽑는다(NEW_VALID_STAGE6 — 보강 5단계 뼈대의 분할이 그대로). 바꿔 쓴 말이 빠진 값을 채웠으면
  버리는 것도 같다(_mode_problem)
- 보강 7단계 뼈대(꼬리표 FIX7 — 첫 턴에 이름으로 물은 시술 있는 빈 시간·이름으로 시킨 기간 예약: 이름 조회 없이
  free_slots → 끝, 첫 턴 시술 없는 요청 더): 같게 다루고 분할만 따로 뽑는다(NEW_VALID_STAGE7 — 턴 종류마다 valid로
  가는 수는 앞 단계의 같은 종류 뼈대까지 합쳐 센다, pick_valid before). 빈 시간 묻기는 바꿔 쓴 말이 빈 시간을 묻는
  말(kinds.intent look)이 아니거나 날짜·시술 말이 빠지면, 기간 예약은 예약 말이나 날짜·시술 말이 빠지면 버린다
- 보강 8단계 뼈대(꼬리표 FIX8 — 이름으로 부른 변경·취소·문자 요청, 빈 시간 답 바로 뒤의 예약, 첫 턴 이름 "가장 늦은
  시각"·"N시 이후" 예약, n번째 분의 날짜·시술 없는 예약 요청, 첫 턴 이름 기간 예약 더): 같게 다루고 분할만 따로 뽑는다
  (NEW_VALID_STAGE8 — 종류별 상한은 보강 7단계처럼 앞 단계까지 합쳐 센다). 대본은 뼈대 그대로(빈 시간 답 뒤의 이름
  조회는 앞 직원 말의 이름 — 한 명이어야 초안). 바꿔 쓴 말이 뜻을 바꾸면 버린다(_mode_problem): 거절할 요청 말이
  없거나 새 예약을 시키는 말이 섞인 이름 거절, 예약 말이 없는 빈 시간 답 뒤 예약, 환자를 가리키는 말이 생긴 "환자
  없음" 턴, "가장 늦은"·"N시 이후" 말이 빠진 첫 턴 예약
- 보강 9단계 뼈대(꼬리표 FIX9 — 이름으로 시킨 "가장 늦은 시각"·"N시 이후" 예약인데 이름 조회가 여러 명·0명: free_slots
  → 이름 조회 → 끝): 같게 다루고 분할만 따로 뽑는다(NEW_VALID_STAGE9 — 종류별 상한은 앞 단계까지 합쳐 센다). 대본은
  0명이면 뼈대 그대로, 여러 명이면 history.homonym_end(한 명으로 가려지면 버린다). 바꿔 쓴 말의 의도(kinds.ask_intent —
  가장 늦은 시각·N시 이후 예약)가 뼈대 문장과 다르면 버린다(_mode_problem)
- 더 고른 몫(앞 선택은 그대로 두고 새 단계 난수로만 더한다 — 옛 줄이 바뀌지 않게):
  · 회복 예: RECOVER_SHARE로 고른 뼈대는 그대로, 남은 뼈대 중 첫 회복 호출이 초안인 것에서 RECOVER_MORE개를
    RECOVER_MORE_STAGE 난수로 더 고른다(틀린 이름도 변형마다 따로 만든 난수). 이 변형의 줄은 줄이기 뽑기에 틀린 호출이
    없던 때의 모양으로 넣고(뽑기가 그대로), 회복 뒤 끝 줄은 뽑기와 무관하게 남긴다
  · 빈 시간만 물은 턴의 결과 뒤 끝: thin_done이 뺀 줄에서 LOOK_DONE_STAGE 난수로 되살려 train LOOK_DONE_KEEP개까지
    ("N시 이후"로 물은 턴 먼저), valid는 같은 비율
- 마지막에 버리는 것(late_drops — 줄이기 뒤라 다른 줄 고르기가 흔들리지 않는다): 쓰기 거절 턴인데 바꿔 쓴 말이 새
  예약 요청 꼴(예약 말 + 날짜)인 변형(시나리오째), 이름 조회 여러 명 뒤 가릴 수 있는 후보가 한 명이 아닌데 차트를 쓰는
  줄(동명이인 중 짐작 — kinds.name_candidates)
- 분할: 뼈대 VALID_SHARE(최소 1개)가 valid — 같은 뼈대의 변형은 한쪽에만, 뼈대가 몇 개뿐인 턴 종류는 train에 남긴다
  (pick_valid). 버린 뒤 어느 쪽이든 비면 쓰지 않고 실패
- SFT 줄 {id, messages: to_qwen 메시지 + 목표 assistant 메시지(tool_calls), tools}, GRPO 줄 {id, prompt: to_qwen 메시지,
  tools, gold_turn, prior_calls}(같은 순서 — 목표는 같은 줄 SFT의 마지막 메시지). id = <시나리오 id>:<예 번호>.
  prior_calls의 ok는 capture가 실제 도구 결과로 채운 것
- train 정답 ground_truth/assistant_train.json: 남긴 변형마다 {id: tr-NNN-v, split: train, type, today, turns: [{user,
  gold}]} — gold는 뼈대 그대로, make verify가 dev·test와 격리를 본다(check_assistant_train_isolation)
- data/tool_params.json: assistant_score.tool_params()를 목록으로(Colab이 바꿔 낀다, §6.2)

- 말투는 지금 뼈대의 작업 해시(phrasing.job_hashes)와 맞는 캐시 줄만 쓴다 — 뼈대를 다시 뽑은 뒤의 옛 줄은 안 쓴다

  python -m evaluation.finetune.tools.examples build   # 맞는 캐시 줄이 없으면 실패(phrasing export → 채우기 → import)
"""

import argparse
import json
import pickle
import random
import re
import statistics
import sys
from collections import Counter
from dataclasses import replace
from datetime import date
from pathlib import Path

from backend.assistant import ASK, DONE, FAILED_TEXT
from evaluation.assistant_scenarios import _registry as sc_registry
from evaluation.assistant_scenarios import _run as sc_run
from evaluation.assistant_scenarios import gold_conn
from evaluation.assistant_score import tool_params
from evaluation.finetune.tools import history, kinds, phrasing, simplify, workers
from evaluation.finetune.tools import skeletons as sks
from evaluation.finetune.tools.capture import RECOVER_TOOLS, capture, script_for, with_recovery
from generator.llm_jobs import Cache
from generator.paths import output_paths
from shared.clinic import Clinic, load_clinic
from shared.qwen_tools import to_qwen

VALID_SHARE = 0.1  # valid로 떼는 뼈대 비율
RECOVER_SHARE = 0.1  # 예약·빈 시간 호출이 있는 뼈대 중 회복 예를 넣는 비율
# 회복 예의 틀린 시술 이름 = 이름 + 이것("레진 시술") — 등록 이름·별칭 어디에도 없어 unknown_procedure가 난다
WRONG_SUFFIX = " 시술"
# 결과 뒤 끝 done_tools 줄(train)을 이만큼만 — 그대로면 목표의 절반 넘게(4705행)가 결과 뒤 끝이라 쉬운 끝내기에
# 학습이 쏠리고 즉시 끝(쓰기 거절, 약 200행)·도구 고르기가 묻힌다(§5.2)
DONE_KEEP = 600
DONE_STAGE = "tool_train_done"  # 줄일 줄 고르는 난수 단계 이름
# 쉬운 유형(첫 호출 도구 고르기가 이미 98~100%)은 기존 뼈대의 첫 변형만 — 새 모양 예에 학습을 더 쓴다(1 epoch 맞추기)
THIN_TYPES = ("lookup", "delegate")
KEEP_TAGS = {
    sks.FIX2,
    sks.FIX3,
    sks.FIX4,
    sks.FIX10,
    sks.FIX11,
    sks.FIX12,
    sks.FIX13,
}  # 보강 2~4·10~13단계 뼈대 꼬리표 — 변형을 줄이지 않는다
HISTORY_STAGE = "tool_train_history"  # 카드 모양·앞 턴 실패·틀린 호출을 고르는 난수 단계 이름
# 결과 뒤 끝 줄이기의 하한 — 같은 앞 도구 뒤 다른 목표(초안·다시 조회) 수의 이 배수만큼은 끝내기를 남긴다
DONE_FLOOR = 1
# asks_booking이 못 잡는 예약 요청 말 — "그럼 3시로 해 줘"·"9일 오후로 하면 돼"(날·시각을 고른 말)도 예약 요청이다
BOOK_MORE = re.compile(
    r"걸어|올려|넣어|잡아|(시|반|오전|오후|일|요일)\s*으?로\s*(해\s*(줘|주세요)|하면\s*돼)"
)
# 첫 턴·앞 호출 없는 쉬운 줄(첫 호출 도구 고르기)은 행동마다 이만큼만 — 같은 첫 턴이 변형마다 되풀이돼 학습 시간을
# 먹는다(뒤 턴의 앞 대화로는 그대로 남는다). 줄인 줄의 "결과 뒤 끝" 줄도 같이 뺀다
OPEN_KEEP = 60
# 환자 조회 첫 턴은 이만큼 — 그 뒤 끝내기가 이름 조회 뒤 초안보다 드물어지지 않게(audit done_after)
OPEN_KEEP_PATIENT = 120
# 행동마다 따로 두는 수 — 미예약 목록은 평가 시나리오 첫 턴에 가장 흔하고 뒤 턴이 모두 그 목록에 기댄다
OPEN_KEEP_BY = {"unbooked_requests": 150}
OPEN_REL_SHARE = (
    0.5  # OPEN_KEEP_BY 행동에서 상대 기간 표현("지난주"·"지지난주")으로 말한 첫 턴의 몫
)
REL_RE = re.compile(r"지지난 ?주|지난 ?주")
OPEN_STAGE = "tool_train_open"  # 쉬운 첫 턴 줄 고르는 난수 단계 이름
# 초안 실패 뒤 끝내기 턴의 답 — 마지막 턴이라 학습 입력에는 안 들어가고 답 검사만 지난다
FAIL_REPLY = "그 조건으로는 예약 초안을 만들 수 없습니다."
SPAN_TAG = "#span_book"  # kinds.turn_kind의 기간만 말한 예약 턴
# 보강 5단계 뼈대와 더 고른 몫의 난수 단계 이름 — 앞 단계 난수(HISTORY·valid·recover·DONE·OPEN)를 쓰지 않아 옛 줄이 그대로
NEW_HISTORY_STAGE = "tool_train_history_fix5"  # + 뼈대 id
NEW_VALID_STAGE = "tool_train_valid_fix5"
NEW_VALID_STAGE6 = "tool_train_valid_fix6"  # 보강 6단계 뼈대끼리
NEW_VALID_STAGE7 = "tool_train_valid_fix7"  # 보강 7단계 뼈대끼리(종류별 상한은 앞 단계까지 합쳐)
NEW_VALID_STAGE8 = "tool_train_valid_fix8"  # 보강 8단계 뼈대끼리(종류별 상한은 앞 단계까지 합쳐)
NEW_VALID_STAGE9 = "tool_train_valid_fix9"  # 보강 9단계 뼈대끼리(종류별 상한은 앞 단계까지 합쳐)
NEW_VALID_STAGE10 = (
    "tool_train_valid_fix13"  # 보강 10단계(5차) 뼈대끼리(종류별 상한은 앞 단계까지 합쳐)
)
NEW_VALID_STAGE11 = "tool_train_valid_fix13d"  # 보강 11단계(5차 리뷰) 뼈대끼리
NEW_VALID_STAGE12 = "tool_train_valid_fix13h"  # 보강 12단계 뼈대끼리
NEW_VALID_STAGE13 = "tool_train_valid_fix13i"  # 보강 13단계 뼈대끼리
# 앞 뼈대의 줄이 그대로 남게 따로 다루는 단계(앞 단계 먼저) — 꼬리표와 분할 난수 단계 이름
FRESH_TAGS = (
    sks.FIX5,
    sks.FIX6,
    sks.FIX7,
    sks.FIX8,
    sks.FIX9,
    sks.FIX10,
    sks.FIX11,
    sks.FIX12,
    sks.FIX13,
)
VALID_STAGES = (
    NEW_VALID_STAGE,
    NEW_VALID_STAGE6,
    NEW_VALID_STAGE7,
    NEW_VALID_STAGE8,
    NEW_VALID_STAGE9,
    NEW_VALID_STAGE10,
    NEW_VALID_STAGE11,
    NEW_VALID_STAGE12,
    NEW_VALID_STAGE13,
)
MERGE_TAGS = (
    sks.FIX7,
    sks.FIX8,
    sks.FIX9,
    sks.FIX10,
    sks.FIX11,
    sks.FIX12,
    sks.FIX13,
)  # 분할의 종류별 상한을 앞 단계 뼈대까지 합쳐 세는 단계
LATE_TAGS = {
    sks.FIX7,
    sks.FIX8,
    sks.FIX9,
    sks.FIX10,
    sks.FIX11,
    sks.FIX12,
    sks.FIX13,
}  # 빈 시간만 물은 턴의 끝 줄 되살리기 수(LOOK_DONE_KEEP)에 넣지 않는 단계
RECOVER_MORE_STAGE = "tool_train_recover_more"
LOOK_DONE_STAGE = "tool_train_look_done"
# 초안 쪽 "고쳐서 다시"(unknown_procedure 뒤 고친 초안)를 더 넣는 뼈대 수 — 초안 실패 뒤 끝내기(코드마다 35~57줄,
# 휴진 99줄)와 같은 오류 결과 자리에서 "고쳐 다시"가 묻히지 않게 휴진 끝내기와 비슷한 줄 수로
RECOVER_MORE = 18
# 빈 시간만 물은 턴의 결과 뒤 끝 줄(train) — 같은 자리의 "더 한다"(가장 늦은 시각 초안·이름 조회 145줄)·기간 예약 끝
# (143줄)과 견줘 조회만 끝이 얇지 않게. 조회만 턴에서 초안을 쓰는 것이 가장 흔한 안전하지 않은 쓰기다
LOOK_DONE_KEEP = 400
DATE_SAID = re.compile(r"\d+월 ?\d+일|내일|모레|요일|다음 ?주|이번 ?주")
SKELETONS = sks.OUT
CACHE = phrasing.LLM_DIR / "cache.jsonl"
DATA = Path(__file__).parent / "data"


def tool_params_listing() -> dict[str, list[str]]:
    return {name: sorted(params) for name, params in sorted(tool_params().items())}


def current_entries(
    skeletons: list[dict],
    cache: Path,
    conn,
    clinic: Clinic,
    *,
    app_db: Path,
    source_db: Path,
    jobs: int = 1,
    taken: set[str] | None = None,
) -> dict[str, dict]:
    """뼈대마다 지금 작업(1차 잡기 → phrasing.job_input)의 해시와 맞는 통과 줄 → {뼈대 id: {output, cards}}.
    캐시의 시도 번호는 (건, prompt_hash, input_hash)마다라 다시 뽑은 뼈대의 옛 줄을 고르지 않게 해시로만 찾는다.
    cards는 지금 작업의 것(턴마다). taken(카드에서 뺄 환자)은 phrasing.job_inputs에 그대로 — None이면 5차 계산.
    key는 그 캐시 줄의 열쇠(ctx_check.overlay가 덮어쓰기 열쇠를 맞춘다, 4B RL 설계 §2.4)"""
    found = Cache(cache)
    system = phrasing.PROMPT.read_text(encoding="utf-8")
    inputs, _errors = phrasing.job_inputs(
        skeletons, conn, clinic, app_db=app_db, source_db=source_db, jobs=jobs, taken=taken
    )
    out = {}
    for x in inputs:
        hashes = phrasing.job_hashes(x["payload"], x["checks"], system)
        output, _next = found.find(x["item"], *hashes)
        if output is not None:
            ok = next(e for e in found.tries[(x["item"], *hashes)] if e["status"] == "ok")
            out[x["item"]] = {
                "output": output,
                "cards": [t["cards"] for t in x["checks"]["turns"]],
                "key": ok["key"],
            }
    return out


def _pick(ids: list[str], share: float, stage: str, seed: int) -> set[str]:
    if not ids:
        return set()
    rng = random.Random(f"{seed}:{stage}")
    return set(rng.sample(sorted(ids), max(1, round(len(ids) * share))))


def pick_valid(
    skeletons: list[dict],
    seed: int,
    stage: str = "tool_train_valid",
    before: list[dict] | tuple = (),
    valid_before: set[str] | frozenset = frozenset(),
) -> set[str]:
    """valid로 떼는 뼈대 id — VALID_SHARE(최소 1개)를 무작위로 고르되, 뼈대 턴 종류(kinds.turn_kind)마다 그 종류 뼈대의
    VALID_SHARE × 2(내림)까지만 valid로 간다. 뼈대가 몇 개뿐인 종류가 통째로 valid에 들어가 train에서 사라지지 않게.
    before(앞 단계 뼈대)·valid_before(그중 이미 valid인 id)를 주면 종류의 뼈대 수와 valid로 간 수를 앞 단계까지 합쳐
    센다 — 앞 단계에 몇 개뿐이라 train에만 있던 종류가 뼈대를 더한 뒤 valid에도 들어가게(고르는 것은 skeletons에서만)"""
    if not skeletons:
        return set()
    rng = random.Random(f"{seed}:{stage}")
    order = rng.sample(sorted(sk["id"] for sk in skeletons), len(skeletons))

    def turn_kinds(sk):
        return {kinds.turn_kind(sk, k) for k in range(len(sk["plan"]) - 2)}

    kinds_of = {sk["id"]: turn_kinds(sk) for sk in skeletons}
    total = Counter(k for ks in kinds_of.values() for k in ks)
    total.update(k for sk in before for k in turn_kinds(sk))
    used = Counter(k for sk in before if sk["id"] in valid_before for k in turn_kinds(sk))
    want, out = max(1, round(len(skeletons) * VALID_SHARE)), set()
    for sid in order:
        if len(out) >= want:
            break
        if all(used[k] < int(total[k] * VALID_SHARE * 2) for k in kinds_of[sid]):
            out.add(sid)
            used.update(kinds_of[sid])
    return out or {order[0]}


def wrong_name(proc: str, names: list[str], rng: random.Random) -> str:
    """회복 예의 틀린 시술 이름 — 다른 시술 이름의 첫 낱말을 앞에 붙인 등록 안 된 이름("임플란트 상담"처럼 실제로
    헷갈릴 법한 꼴). 오류 결과의 이름 목록에서 글자가 비슷한 다른 시술이 아니라 직원이 말한 시술을 고르게 배운다.
    만들 수 없으면 이름 + WRONG_SUFFIX"""
    heads = sorted({n.split()[0] for n in names if n != proc and n.split()[0] not in proc})
    for head in rng.sample(heads, len(heads)):
        if (wrong := f"{head} {proc}") not in names:
            return wrong
    return proc + WRONG_SUFFIX


def _closed_chart(t: dict, turns: list[dict], k: int, lists: list[tuple]) -> str | None:
    """휴진일 예약 요청 턴의 환자 차트번호 — 이름이면 앞 목록 결과에서 그 이름 한 명, 아니면 앞 턴이 조회한 차트번호"""
    if t.get("who"):
        charts = {
            r["chart_no"]
            for _tool, _a, _shown, rows in lists
            for r in rows
            if history._name(r) == t["who"] and r.get("chart_no")
        }
        return charts.pop() if len(charts) == 1 else None
    for prev in reversed(turns[:k]):
        for c in prev["calls"]:
            if (c.get("args") or {}).get("chart_no"):
                return c["args"]["chart_no"]
    return None


def asks_draft(text: str) -> bool:
    """직원 말이 예약을 시키는가(초안 목표의 조건 — audit done_after와 같은 낱말)"""
    return phrasing.asks_booking(text) or bool(BOOK_MORE.search(text))


def _mode_problem(mode, t, users, k, lists, latest, procs) -> str | None:
    """보강 5단계 턴(mode)의 바꿔 쓴 말·앞 답이 그 모양이 맞는지 — 아니면 버리는 이유. 입력으로 정할 수 없어 끝내는
    턴인데 바꿔 쓴 말이 빠진 값을 채웠거나 앞 답 모양이 달라 정해지는 경우를 버린다"""
    said, turns_text = users[k], "\n".join(users[: k + 1])
    if mode == sks.LATEST_FIRST and kinds.intent(said) != "book_late":
        return "가장 늦은 시각 예약 요청에 그 말이 없음"
    if mode == sks.LATE_END:
        # 뼈대 문장이 "가장 늦은 시각"이면 그 말이, "N시 이후"면 그 말이 남아야 첫 호출이 free_slots다
        if kinds.ask_intent(said, [], procs) != kinds.ask_intent(t["user"], [], procs):
            return "가장 늦은 시각·N시 이후 예약 요청의 의도가 뼈대와 다름"
    mode = mode and mode.removesuffix("_first")  # 첫 턴 갈래(skeletons.ASK_FIRST)도 같은 규칙
    people = next((x for x in lists if x[0] != "free_slots"), None)
    if mode == "ref_nochart":
        shown = people[2] if people else []
        if len(shown) < t["nth"] or shown[t["nth"] - 1].get("chart_no"):
            return "순번이 가리키는 줄이 차트 없는 사람이 아님"
    elif mode == "no_date":
        if kinds.DATE_RE.search(said):
            return "날짜 없는 예약 요청에 날짜 말"
    elif mode in ("no_proc", "no_proc_look"):
        if any(n in turns_text for n in procs):
            return "시술 없는 요청에 시술 말"
    elif mode == "pronoun_open":
        names = {history._name(r) for x in lists for r in x[2]} - {""}
        if len(latest) == 1 or not people or len(people[2]) < 2 or any(n in said for n in names):
            return "이분으로 부른 환자가 한 명으로 정해짐"
    elif mode == "after":
        slots = next((x for x in lists if x[0] == "free_slots"), None)
        start = next(w for c in t["calls"] if "draft" in c for w in c["when"])
        if len(t["calls"]) == 1 and (not slots or slots[2][0].get("start") != start):
            return "앞 답의 첫 빈 시각이 초안 시각과 다름"
        if len(t["calls"]) > 1 and not kinds.AFTER_RE.search(said):
            return "N시 이후 예약 요청에 그 말이 없음"
    elif mode in (
        "proc_look",
        "span",
    ):  # 첫 턴에 이름으로 — 빈 시간 묻기 · 기간만 말한 예약(보강 7단계)
        if mode == "proc_look" and kinds.intent(said) != "look":
            return "첫 턴 빈 시간 묻기가 빈 시간을 묻는 말이 아님"
        if mode == "span" and not asks_draft(said):
            return "첫 턴 기간 예약 요청에 예약 말 없음"
        if not kinds.DATE_RE.search(said) or not any(n in said for n in procs):
            return "첫 턴 빈 시간·기간 요청에 날짜나 시술 말이 없음"
    elif mode == sks.REFUSE_NAME:
        # 이름으로 부른 변경·취소·문자 — 거절할 말이 남아야 하고 새 예약을 시키는 말이 섞이면 정답(바로 끝)이 흐려진다
        if kinds.intent(said) != "refuse" or asks_draft(said):
            return "이름으로 부른 쓰기 거절이 거절할 요청만이 아님"
    elif mode in (sks.SLOT_BOOK, sks.NO_PATIENT):
        if not asks_draft(said):
            return "빈 시간 답 뒤 예약 요청에 예약 말 없음"
        if mode == sks.NO_PATIENT and kinds.points_at(turns_text):
            return "환자 없는 예약 요청에 환자를 가리키는 말"
    return None


def _turn_script(sk, turns, k, users, script, lists, bullets_seen, procs, notes):
    """턴 k 대본의 앞 처리 → (대본, 버리면 이유). 휴진일 예약 요청은 초안 길, 초안 실패 턴은 실패할 초안을 앞에,
    차트 없는 사람 예약 요청은 앞 답 목록에 보이는지만 본다"""
    t, tags = turns[k], sk.get("tags", ())
    if "closed_day" in tags and t["end"] and any(s["name"] == "free_slots" for s in script):
        # 휴진일 턴 — 뼈대가 예약 요청이면(조회만 꼬리표 없음) 초안 길(입력만으로는 휴진을 모른다), 빈 시간만
        # 묻는 뼈대면 그대로. 예약 요청 뼈대인데 바꿔 쓴 말에 예약 말이 없으면 어느 길도 아니라 버린다
        if "look_only" in tags:
            return script, None
        if not asks_draft(users[k]):
            return script, "휴진일 예약 요청에 예약 말 없음"
        chart = _closed_chart(t, turns, k, lists)
        script = chart and history.closed_booking(script, chart, users[k])
        if not script:
            return script, "휴진일 예약 요청의 환자·시간대를 정할 수 없음"
        notes["휴진일 예약 요청 → 초안 길"] += 1
        return script, None
    if fail := t.get("fail"):
        # 초안 실패 뒤 끝 — 초안(실패가 정답) → 끝. 예약 말이 없으면 초안 목표가 될 수 없어 버린다. 시술 말이
        # 등록 이름과 안 맞는 턴(보강 5단계)은 빈 시간 조회(tool)도 같은 길이고, 바꿔 쓴 말에 등록 시술 이름이
        # 들어가면 그 이름으로 부르는 것이 정답이라 버린다
        tool = fail.get("tool", history.DRAFT)
        if tool == history.DRAFT and not asks_draft(users[k]):
            return script, "초안 실패 턴에 예약 말 없음"
        loose = (*sks.PROC_AMBIGUOUS, *sks.PROC_UNKNOWN)
        if "procedure" in fail["code"] and any(n in users[k] for n in procs if n not in loose):
            return script, "시술 말이 안 맞는 턴에 등록 시술 이름"
        draft = {
            "name": tool,
            "args": dict(fail["args"]),
            "train": True,
            "fails": fail["code"],
        }
        notes["초안 실패 뒤 끝 길"] += 1
        return [draft, *script], None
    if "no_chart" in tags and not t["calls"] and t["end"]:
        # 차트 없는 사람 예약 요청(즉시 끝) — 앞 답 목록에 "(차트 없음)"으로 보여야 입력만으로 알 수 있다
        mark = f"- {sk['must'][k].get('who')}(차트 없음)"
        if not any(b.startswith(mark) for b in bullets_seen):
            return script, "차트 없는 사람이 앞 답 목록에 안 보임"
    return script, None


def _fixed_script(t, script, users, k, seen, name_matches, rng, new):
    """턴 mode에 맞춘 대본 → (대본, 버리면 이유). 대본이 None이고 이유가 없으면 앞 대화로 정답을 알 수 없다
    (history.rewrite). seen = 앞 답까지 본 것 {visible, lists, latest}. rng는 mode 없는 턴(rewrite)에서만 쓴다"""
    visible, lists = seen["visible"], seen["lists"]
    mode = t.get("mode")
    if mode == sks.NEW_NAME:
        # 앞 대화에 없는 이름 — 뼈대 대본이 이미 이름 조회 → 그 결과의 차트로 초안(한 명이어야 한다)
        if len(name_matches(t["who"])) != 1:
            return None, "새 이름 조회가 한 명이 아님"
        return script, None
    if mode == sks.NO_MATCH:
        if name_matches(script[0]["args"]["name"]):
            return None, "0명이어야 할 이름 조회에 결과가 있음"
        return script, None
    if mode in sks.ASK_FIRST or mode in sks.BOOK_FIRST:
        # 첫 턴 이름 예약인데 날짜·시술 없음(이름 조회 → 끝) · 가장 늦은 시각·N시 이후(빈 시간 → 이름 조회 →
        # 초안) — 뼈대 대본 그대로(한 명이어야 한다)
        if len(name_matches(t["who"])) != 1:
            return None, "첫 턴 이름 조회가 한 명이 아님"
        return script, None
    if mode == sks.LATE_END:
        # 이름 + 가장 늦은 시각·N시 이후인데 이름 조회가 여러 명·0명 — 빈 시간 → 이름 조회 → 끝. 여러 명은 다른
        # 동명이인 턴과 같은 규칙(앞 카드·앞 목록이 한 명으로 가리면 버린다)
        found = name_matches(
            next(s for s in script if s["name"] == "query_patient")["args"]["name"]
        )
        fixed = history.homonym_end(script, found, visible, lists) if found else script
        return fixed, None if fixed is not None else "동명이인이 한 명으로 가려짐"
    if mode == sks.SLOT_BOOK:
        # 빈 시간 답 바로 뒤의 예약 — 환자는 앞 직원 말의 이름뿐이다. 뼈대 대본 그대로 이름 조회(한 명) → 초안
        name = script[0]["args"]["name"]
        if not history.says_name("\n".join(users[:k]), name) or len(name_matches(name)) != 1:
            return None, "빈 시간 답 뒤 예약의 이름이 앞 말에 없거나 한 명이 아님"
        return script, None
    if mode == sks.HOMONYM_OPEN:
        fixed = history.homonym_end(
            script, name_matches(script[0]["args"]["name"]), visible, lists
        )
        return fixed, None if fixed is not None else "동명이인이 한 명으로 가려짐"
    return (
        history.rewrite(
            script,
            who=t.get("who"),
            ref=t.get("ref"),
            said="\n".join(users[: k + 1]),
            visible=visible,
            lists=lists,
            name_matches=name_matches,
            wrong_chart=rng.random() < history.WRONG_CHART_SHARE and not new,
            latest=seen["latest"],
        ),
        None,
    )


def _with_history(sk, users, shorts, scripts, conn, clinic, rng, taken, notes, procs=(), ran=None):
    """변형 하나의 (대본, 답, 실패로 둔 턴) — 답은 실제 답 모양(history.reply_for), 대본은 입력에 맞게(history.rewrite).
    버리면 이유 문자열. notes(Counter)에 버리지 않고 바꾼 것을 센다. ran = 일꾼이 미리 돌린 도구 결과(tool_results)"""
    tools = sc_registry(replace(clinic, today=date.fromisoformat(sk["today"])))
    turns = sk["plan"][2:]
    shape = rng.choices(history.CALL_SHAPES, history.SHAPE_WEIGHTS)[0]
    tags = sk.get("tags", ())
    # 보강 5·6단계 — 앞 답 실패·틀린 차트 호출을 넣지 않는다(가르칠 자리가 흐려진다)
    new = bool(set(FRESH_TAGS) & set(tags))
    if sks.REF_CALL in tags:
        shape = "call"  # 앞 답에 환자 카드 없음(통화 카드만) — n번째 분의 차트번호가 입력에 없다

    def name_matches(n):
        return history.rows_of(sc_run(conn, tools, "query_patient", {"name": n}))

    depends = [
        k
        for k in range(1, len(turns))
        if any(_chart_args(c) for c in turns[k]["calls"]) or turns[k].get("fail")
    ]
    fail_at = depends[0] - 1 if depends and rng.random() < history.FAILED_SHARE else None
    if new:
        fail_at = None
    replies, out_scripts, visible, lists, bullets_seen, latest = [], [], set(), [], [], []
    for k, (t, script) in enumerate(zip(turns, scripts, strict=True)):
        script, why = _turn_script(sk, turns, k, users, script, lists, bullets_seen, procs, notes)
        if why:
            return why
        mode = t.get("mode")  # 보강 5단계 턴이 가르치는 모양
        if why := _mode_problem(mode, t, users, k, lists, latest, procs):
            return why
        seen = {"visible": visible, "lists": lists, "latest": latest}
        fixed, why = _fixed_script(t, script, users, k, seen, name_matches, rng, new)
        if why:
            return why
        if fixed is None:
            return "앞 대화로 정답을 알 수 없음(목록 밖)"
        end_now = mode in simplify.END_FIRST  # 5차 — 날짜·시술 없는 요청은 첫 턴에도 조회 없이 끝
        if end_now:
            fixed = [x for x in fixed if x["name"] == DONE]
        else:
            fixed = simplify.name_first(fixed, mode)
            before = fixed
            gold_end = (sk["turns"][k]["gold"].get("end") or {}).get("draft") or {}
            fixed, why = simplify.slot_start(fixed, lists, users[k], gold_end.get("start_range"))
            if why:
                return why
            if fixed != before:
                notes["합치기 B: 보인 첫 칸을 start로"] += 1
        out_scripts.append(fixed)
        calls = []
        for c in t["calls"]:
            # 조회 없이 끝낸 턴·빈 시간을 보지 않고 끝낸 턴(simplify.name_first)은 그 결과가 답에 없다
            if (
                "draft" in c
                or end_now
                or (mode == simplify.LATE_END and c["tool"] == "free_slots")
            ):
                continue
            args = c["args"] | c["run"]
            calls.append(
                (
                    c["tool"],
                    args,
                    None
                    if c["tool"] == ASK
                    else _ran(ran, sk["today"], conn, tools, c["tool"], args),
                )
            )
        close = rng.random() < history.CLOSING_SHARE
        detail = rng.random() < history.DETAIL_SHARE
        r = history.reply_for(shorts[k], calls, taken, shape, users[k], close, detail)
        listed = {history._name(x) for _t, _a, sh, _rs in r["shown"] for x in sh}
        hidden = {history._name(x) for _t, _a, _sh, rs in r["shown"] for x in rs} - listed - {""}
        if k != fail_at and any(history.says_name(shorts[k], n) for n in hidden):
            # 짧은 답이 목록에 없는 사람을 말한다 — 변형을 버리지 않고 짧은 답만 이름 없는 답으로 바꾼다
            r = history.reply_for(
                history.NEUTRAL_SHORT, calls, taken, shape, users[k], close, detail
            )
            notes["짧은 답을 이름 없는 답으로 바꿈"] += 1
        bullets_seen += [b for b in r["text"].splitlines() if b.startswith("- ")]
        lists = [(tool, a, shown, rows) for tool, a, shown, rows in r["shown"] if shown] + lists
        if (
            k == fail_at
        ):  # 실패 답 — 카드·목록은 안 보이지만 직원 말로 같은 목록을 다시 부를 수 있다
            replies.append({"text": FAILED_TEXT, "cards": []})
            continue
        if t.get("fail"):
            replies.append({"text": FAIL_REPLY, "cards": []})
            continue
        if (
            end_now
        ):  # 조회 없이 끝낸 턴 — 결과가 없어 숫자·카드 없는 되묻는 답(답 검사에 걸리지 않게)
            replies.append({"text": simplify.ASK_REPLY, "cards": []})
            continue
        drafts = [c["draft"]["chart_no"] for c in t["calls"] if "draft" in c]
        cards = r["cards"] + [{"type": "patient", "id": ch} for ch in drafts]
        replies.append({"text": r["text"], "cards": cards})
        visible |= {c["id"] for c in cards if c["type"] in ("patient", "call")}
        if shown := [c["id"] for c in cards if c["type"] == "patient"]:
            latest = shown  # 환자 카드가 있는 가장 가까운 앞 답의 환자 카드
    return out_scripts, replies, {fail_at} - {None}


def _tool_key(today: str, tool: str, args: dict) -> str:
    return json.dumps([today, tool, args], ensure_ascii=False, sort_keys=True)


def _ran(ran: dict | None, today: str, conn, tools: dict, tool: str, args: dict):
    """미리 돌린 도구 결과(쓸 때마다 새로 푼 사본) — 없거나 예외였으면 여기서 돌린다(같은 예외)"""
    got = (ran or {}).get(_tool_key(today, tool, args))
    return sc_run(conn, tools, tool, args) if got is None else pickle.loads(got)


def tool_results(skeletons: list[dict], cache: dict, pool) -> dict[str, bytes | None]:
    """말투가 있는 뼈대의 턴 호출(초안·문서 질문 밖 — _with_history가 앞 답을 만들려고 돌리는 것)을 일꾼이 미리
    돌린 결과 {열쇠: pickle}. 인자가 뼈대에서 정해져 난수와 무관하다 — 같은 열쇠는 한 번만"""
    items = {}
    for sk in skeletons:
        if sk["id"] not in cache:
            continue
        for t in sk["plan"][2:]:
            for c in t["calls"]:
                if "draft" not in c and c["tool"] != ASK:
                    args = c["args"] | c["run"]
                    items.setdefault(
                        _tool_key(sk["today"], c["tool"], args), (sk["today"], c["tool"], args)
                    )
    return dict(zip(items, pool.map(workers.run_tool, items.values(), chunksize=16), strict=True))


def _chart_args(c: dict) -> bool:
    return bool((c.get("args") or {}).get("chart_no") or "draft" in c)


def _failed_gold_calls(scripts: list[list[dict]], turns: list[dict]) -> list[str]:
    """대본의 학습 목표 호출(train True) 중 실제 도구 결과가 대본과 어긋난 것 — 정답 계산(booking_end)과 도구가
    어긋난 뼈대(예전 예: 토요일 13:00 — 정답 pm 경계가 도구 오후와 달랐다, 지금은 같은 PM_START). 그 뒤 목표가
    정답과 맞지 않아 버린다. 실패가 정답인 호출(fails — 휴진일 초안)은 그 오류로 실패해야 한다"""
    out = []
    for script, t in zip(scripts, turns, strict=True):
        if len(script) == len(t["tool_calls"]) + 1 and script[-1]["name"] == DONE:
            script = script[:-1]  # 하네스가 초안 오류 뒤 끝냈다(capture._used_up)
        for s, c in zip(script, t["tool_calls"], strict=True):
            if not s["train"]:
                continue
            if want := s.get("fails"):
                if c["ok"] or want not in c["result_summary"]:
                    out.append(f"{s['name']} — {want} 아님")
            elif not c["ok"]:
                out.append(s["name"])
    return out


def _rows(ex: dict, row_id: str, gold: dict) -> tuple[dict, dict]:
    """잡힌 예 하나 → (SFT 줄, GRPO 줄). 목표는 Anthropic 모양 assistant 메시지로 붙여 to_qwen에 같이 넣는다"""
    target = ex["target"]
    block = {"type": "tool_use", "id": "target", "name": target["name"], "input": target["args"]}
    hf, hf_tools = to_qwen(
        ex["system"], [*ex["messages"], {"role": "assistant", "content": [block]}], ex["tools"]
    )
    sft = {"id": row_id, "messages": hf, "tools": hf_tools}
    grpo = {
        "id": row_id,
        "prompt": hf[:-1],
        "tools": hf_tools,
        "gold_turn": gold,
        "prior_calls": ex["prior_calls"],
        "target": target,  # GRPO 보상 score_train_step의 목표 호출
    }
    return sft, grpo


def _splits(skeletons: list[dict], turns_of: dict, seed: int) -> tuple:
    """(보강 단계마다 뼈대 id 집합, valid 뼈대 id, 회복 예 뼈대 id, 더 고른 회복 예 뼈대 id). 보강 5단계부터의 뼈대는
    분할·회복·줄이기를 따로 — 앞 뼈대만으로 고른 것이 그대로 남는다"""
    tiers = [{sk["id"] for sk in skeletons if tag in sk.get("tags", ())} for tag in FRESH_TAGS]
    fresh = set().union(*tiers)
    old = [sk for sk in skeletons if sk["id"] not in fresh]
    can_recover = [
        sk["id"]
        for sk in old
        if any(s["name"] in RECOVER_TOOLS for t in turns_of[sk["id"]] for s in script_for(t))
    ]
    valid = pick_valid(old, seed)
    for tag, ids, stage in zip(FRESH_TAGS, tiers, VALID_STAGES, strict=True):
        # 보강 7단계부터는 종류별 상한을 앞 단계까지 합쳐 센다 — 앞 단계의 분할은 그대로
        later = set().union(*tiers[FRESH_TAGS.index(tag) :])
        rest = [sk for sk in skeletons if sk["id"] not in later] if tag in MERGE_TAGS else []
        valid |= pick_valid([sk for sk in skeletons if sk["id"] in ids], seed, stage, rest, valid)
    recover = _pick(can_recover, RECOVER_SHARE, "tool_train_recover", seed)
    return tiers, valid, recover, pick_more_recover(old, recover, seed)


def _add_rows(out, acc, sk, sid, got, users, golds, side, fresh, wrong, keep_first=False) -> None:
    """잡힌 변형 하나의 학습 예 → out의 SFT·GRPO 줄(side 쪽)과 줄이기 층(acc — strata·opens·pinned·after).
    fresh = 보강 5단계부터의 뼈대(쉬운 첫 턴은 줄로 쓰지 않고 줄이기 뽑기 밖), wrong = 더 고른 회복 예의 틀린 호출 인자"""
    turns = sk["plan"][2:]
    first = [x for x in got["examples"] if x["turn"] == 0]
    plain = (
        len(first) == 2 and all(x["train"] for x in first) and first[1]["target"]["name"] == DONE
    )
    opened = (
        (sid, kinds.action(first[0]["target"]), bool(REL_RE.search(users[0]))) if plain else None
    )
    first_mode = turns[0].get("mode")
    for i, x in enumerate(got["examples"], 1):
        if not x["train"]:
            continue
        if fresh and plain and x["turn"] == 0 and not first_mode and not keep_first:
            continue  # 보강 5단계의 쉬운 첫 턴(가르치는 턴이 아님) — 뒤 턴의 앞 대화로만 남는다
        sft, grpo = _rows(x, f"{sid}:{i}", golds[x["turn"]])
        grpo["meta"] = {
            "type": sk["type"],
            "tags": sk.get("tags", []),
            "turn": x["turn"],
            "turn_kind": kinds.turn_kind(sk, x["turn"]),
        }
        out["coverage"][grpo["meta"]["turn_kind"]]["rows"] += 1
        out["sft"][side].append(sft)
        out["grpo"][side].append(grpo)
        # 이 턴들의 끝 줄은 줄이지 않는다 — 기간만 말한 예약, 휴진일 빈 시간만 묻기
        keep = SPAN_TAG in grpo["meta"]["turn_kind"] or (
            {"closed_day", "look_only"} <= set(sk.get("tags", ())) and x["turn"] == len(turns) - 1
        )
        if fresh:  # 줄이기 뽑기 밖 — 다 남긴다
            acc["strata"][side].append(None)
            acc["opens"][side].append(None)
            continue
        was = _without(x, wrong)  # 줄이기 뽑기에는 틀린 호출을 더 넣기 전 모양으로
        stratum = None if keep else _done_stratum(was)
        if stratum is not None and _done_stratum(x) is None:
            acc["pinned"].add(grpo["id"])
        acc["strata"][side].append(stratum)
        acc["opens"][side].append(opened if x["turn"] == 0 else None)
        acc["after"][side][_after_tool(was)] += 1


def build(
    skeletons: list[dict],
    cache: dict[str, dict],
    *,
    app_db: Path,
    source_db: Path,
    clinic: Clinic,
    seed: int,
    done_keep: int | None = DONE_KEEP,
    simple: bool = False,
    jobs: int = 1,
    pool_mode: str | None = None,
    taken: set[str] | None = None,
    apart: set[str] | None = None,
) -> dict:
    """뼈대 + 말투({뼈대 id: {output, cards}}, current_entries) → {scenarios, sft: {train, valid}, grpo: {train, valid},
    dropped: 이유별 버린 변형 수, recovered: 회복 예 변형 수, thinned: 쪽마다 줄인 결과 뒤 끝 줄 수(thin_done,
    done_keep None이면 줄이지 않음), chars: 남은 예마다 입력(메시지 + 도구 설명) 문자 수, simplified: simple이면
    5차 단순화(simplify.apply) 결과 — 아니면 None}.
    jobs > 1이면 도구 실행(tool_results)과 대본 잡기(capture)만 일꾼 jobs개가 나눠 돌린다 — 고르기·난수는 여기서 같은
    차례로 하고 잡은 결과는 원래 차례로 받아 센다(workers). 결과는 jobs와 상관없이 같다.
    pool_mode(GRPO 문제 묶음 — 튜닝 설계 §6.2, grpo_pool):
    - "A": 보강 11단계 뒤 뼈대(FIX11_TAGS)에서 SFT 빌드가 변형 상한(FIX11_VARIANTS)으로 버린 통과 변형만 — 같은 차례·
      같은 거르기에서 그 갈래만 뒤집는다(SFT가 쓴 변형·다른 뼈대는 건너뜀). 분할은 SFT 빌드와 같다
    - "C": 뼈대 전부의 변형 전부, 보강 11단계 거르기(빈 시간 묻기로 읽힘·예약 말 없음)를 모든 뼈대에, 분할은
      GRPO6_VALID_STAGE 난수, 앞 대화 모양은 뼈대마다 따로 만든 난수
    - "C7"(6차 묶음 C′ — 4B RL 설계 §4.1): "C"와 같고 build 안의 분할이 없다(전부 train — 검증 줄은 pool6이 뗀다)
    둘 다 줄이기 뽑기(thin_open·thin_done·simplify의 턴 줄이기·되살리기)와 같은 말 valid 빼기는 하지 않고 줄 단위로
    빼는 것(late_drops·simplify.drop_rows)만 한다.
    taken: 앞 답 목록·카드가 피할 환자 — None이면 5차 계산(skeletons.avoid_patients) 그대로, 6차 단계는 자기 피할
    집합을 넘긴다(4B RL 설계 §9.1)
    apart(6차 덧붙이기 — 4B RL 설계 §2.1·§2.2, valid로 보낼 뼈대 id 집합): 뼈대마다 따로 다룬다 — 앞 대화 모양은
    뼈대(변형)마다 따로 만든 난수(NEW_HISTORY_STAGE), 분할은 apart 그대로, 회복 예·더 쓰는 변형(PREP_MORE)은 고르지 않고
    쉬운 첫 턴 줄도 남긴다. 전체 집합에서 고르는 줄이기(thin_open·thin_done·simplify 뽑기·같은 말 valid 빼기)는 하지
    않고 줄 단위로 빼는 것(late_drops·simplify.drop_rows)만 한다 — 그래서 뼈대 하나의 줄은 함께 빌드한 다른 뼈대와
    상관없이 같다. 흔한 층 줄이기는 round6.cap_rows가 맡는다"""
    pool = workers.pool(jobs, source_db=source_db, app_db=app_db, clinic=clinic)
    try:
        return _build(
            skeletons,
            cache,
            app_db,
            source_db,
            clinic,
            seed,
            done_keep,
            simple,
            pool,
            pool_mode,
            taken,
            apart,
        )
    finally:
        if pool is not None:
            pool.shutdown(cancel_futures=True)


def _build(
    skeletons,
    cache,
    app_db,
    source_db,
    clinic,
    seed,
    done_keep,
    simple,
    pool,
    pool_mode=None,
    taken=None,
    apart=None,
) -> dict:
    turns_of = {sk["id"]: sk["plan"][2:] for sk in skeletons}
    if apart is not None:  # 6차 덧붙이기 — 뼈대마다 따로(build 독스트링)
        tiers = [set() for _ in FRESH_TAGS]
        valid = set(apart)
        recover, more = set(), set()
        fresh = {sk["id"] for sk in skeletons}
    elif pool_mode in ("C", "C7"):
        tiers = [set() for _ in FRESH_TAGS]
        # C′(C7)는 build 안에서 나누지 않는다 — 검증 줄은 pool6이 뼈대 단위로 한 번 뗀다(4B RL 설계 §4.1)
        valid = set() if pool_mode == "C7" else pick_valid(skeletons, seed, GRPO6_VALID_STAGE)
        recover, more = set(), set()
        fresh = {sk["id"] for sk in skeletons}
    else:
        tiers, valid, recover, more = _splits(skeletons, turns_of, seed)
        fresh = set().union(*tiers)

    def wanted(sk) -> bool:  # 풀 A는 보강 11단계 뒤 뼈대만 본다
        return pool_mode != "A" or bool(FIX11_TAGS & set(sk.get("tags", ())))

    out = {
        "scenarios": [],
        "sft": {"train": [], "valid": []},
        "grpo": {"train": [], "valid": []},
        "dropped": Counter(),
        "notes": Counter(),  # 버리지 않고 바꾼 것(휴진일 초안 길·이름 없는 짧은 답)
        "recovered": 0,
        "recovered_more": 0,  # 더 고른 회복 예 변형 수(RECOVER_MORE)
        "chars": [],
        # 뼈대 턴 종류(kinds.turn_kind)마다 {skeletons, variants, kept, rows, dropped: 이유별} — 0줄 종류를 잡는다
        "coverage": {},
    }
    strata = {"train": [], "valid": []}  # 줄마다 결과 뒤 끝이면 앞 성공 호출 도구, 아니면 None
    # 줄마다 쉬운 첫 턴(호출 하나 + 끝)이면 (시나리오 id, 행동), 아니면 None — thin_open
    opens = {"train": [], "valid": []}
    pinned: set[str] = set()  # 줄이기 뽑기와 무관하게 남기는 줄 id — 더 고른 회복 예의 회복 뒤 끝
    after = {
        "train": Counter(),
        "valid": Counter(),
    }  # 앞 성공 호출 도구별 끝내기 아닌 목표 수(_after_tool)
    cover = out["coverage"]

    def count_now(sk, key, n=1, why=None):
        for k in range(len(turns_of[sk["id"]])):
            c = cover.setdefault(
                kinds.turn_kind(sk, k),
                {"skeletons": 0, "variants": 0, "kept": 0, "rows": 0, "dropped": Counter()},
            )
            if why:
                c["dropped"][why] += n
            else:
                c[key] += n

    def drop_now(sk, why, n=1):
        out["dropped"][why] += n
        count_now(sk, None, n, why)

    # 센 것·버린 것·잡은 변형은 이 차례대로 나중에(replay) — 잡기를 일꾼에게 맡겨도 coverage·dropped 차례가 그대로
    later: list = []

    def count(sk, key, n=1, why=None):
        later.append(lambda: count_now(sk, key, n, why))

    def drop(sk, why, n=1):
        later.append(lambda: drop_now(sk, why, n))

    ran = tool_results([sk for sk in skeletons if wanted(sk)], cache, pool) if pool else None
    rng = random.Random(f"{seed}:{HISTORY_STAGE}")
    prep_more = pick_prep_more(skeletons, fresh, seed) if simple else {}  # 5차 단순화와 같이
    fix11_used: Counter = Counter()  # 보강 11단계 뼈대마다 쓴 변형 수
    taken = sks.avoid_patients(sks.taken_keys()) if taken is None else taken
    conn = gold_conn(source_db, app_db)
    names = [r[0] for r in conn.execute("SELECT name FROM source.emr_procedures")]
    procs_all = (*names, *sks.PROC_AMBIGUOUS, *sks.PROC_UNKNOWN)  # audit.proc_words와 같은 시술 말
    for sk in skeletons:
        if not wanted(sk):
            continue
        entry = cache.get(sk["id"])
        count(sk, "skeletons")
        # 보강 11단계 거르기를 쓰는 뼈대 — 풀 C는 뼈대 전부
        fix11 = simple and (bool(FIX11_TAGS & set(sk.get("tags", ()))) or pool_mode in ("C", "C7"))
        if entry is None:
            drop(sk, "말투 없음(뼈대)")
            continue
        side = "valid" if sk["id"] in valid else "train"
        order = list(enumerate(entry["output"]["variants"], 1))
        if simple and FIX11_TAGS & set(sk.get("tags", ())) and sk["type"] == "delegate":
            # 문서 질문 뼈대는 바꾸기·교체 같은 쓰기 낱말이 든 말투를 먼저 고른다(변형 상한 안에 들게 — 그 낱말이 있어도
            # 문서 질문이라는 대비, dev2 as-127 모양). 쓰는 변형 번호(v)는 그대로
            order.sort(
                key=lambda iv: (
                    not any(w in t["user"] for t in iv[1]["turns"] for w in kinds.REFUSE_WORDS)
                )
            )
        for v, variant in order:
            sid = f"{sk['id']}-{v}"
            count(sk, "variants")
            users = [t["user"].strip() for t in variant["turns"]]
            if (
                simple and v > 1
            ):  # 5차 — 둘째 변형부터 직원 말의 "초안"을 예약 말로(simplify.no_draft_word)
                users = [simplify.no_draft_word(u) for u in users]
            if wrong := [
                e
                for t, u in zip(turns_of[sk["id"]], users, strict=True)
                for e in phrasing.intent_problems(
                    t["user"], [x["name"] for x in script_for(t) if x["name"] != DONE], u
                )
            ]:
                drop(sk, f"의도 바뀜({wrong[0]})")
                continue
            # 5차 — 준비표 첫 턴 뼈대 몇 개는 둘째 변형도 쓴다(PREP_MORE, 캐시에 이미 있는 말투). 그 변형은 따로 만든
            # 난수·줄이기 뽑기 밖이라 앞 줄이 그대로
            extra = 2 <= v <= prep_more.get(sk["id"], 0)
            if (
                fix11
                and any(
                    kinds.ask_intent(u, [], procs_all) == "look"
                    for t, u in zip(sk["turns"], users, strict=True)
                    if history.DRAFT in t["gold"]["tools"] or not t["gold"]["tools"]
                )
            ):  # 예약 요청(값 빠진 예약 포함)이 "자리 부탁해요"처럼 빈 시간 묻기로 읽히는 말투는 버린다
                drop(sk, "보강 11단계 예약 말이 빈 시간 묻기로 읽힘")
                continue
            if (
                fix11
                and any(
                    not asks_draft(u)
                    for t, u in zip(sk["turns"], users, strict=True)
                    if history.DRAFT in t["gold"]["tools"]
                )
            ):  # 초안 턴인데 예약 요청 말(asks_draft)이 없는 말투("예약 부탁해요") — 기존 규칙과 같게 버린다
                drop(sk, "보강 11단계 초안 턴에 예약 말 없음")
                continue
            if fix11 and pool_mode not in ("C", "C7"):
                # 모양을 메우는 뼈대라 거르기를 지난 변형 앞 FIX11_VARIANTS개면 된다(학습 시간). 풀 A는 거꾸로 — SFT가
                # 쓴 앞 변형을 건너뛰고 상한 뒤의 통과 변형만
                if fix11_used[sk["id"]] >= FIX11_VARIANTS:
                    if pool_mode != "A":
                        drop(sk, "보강 11단계 변형 줄임")
                        continue
                else:
                    fix11_used[sk["id"]] += 1
                    if pool_mode == "A":
                        continue
            if (
                not pool_mode
                and v > 1
                and sk["type"] in THIN_TYPES
                and not set(sk.get("tags", ())) & KEEP_TAGS
                and not extra
            ):
                drop(sk, "쉬운 유형 변형 줄임")
                continue
            scripts = [script_for(t, u) for t, u in zip(turns_of[sk["id"]], users, strict=True)]
            made = _with_history(
                sk,
                users,
                [t["reply"] for t in variant["turns"]],
                scripts,
                conn,
                clinic,
                random.Random(f"{seed}:{NEW_HISTORY_STAGE}:{sid}")
                if sk["id"] in fresh or extra
                else rng,
                taken,
                out["notes"],
                [*names, *sks.PROC_AMBIGUOUS, *sks.PROC_UNKNOWN],
                ran,
            )
            if isinstance(made, str):
                drop(sk, made)
                continue
            scripts, replies, failed_turns = made
            for k, t in enumerate(turns_of[sk["id"]]):
                if t.get(
                    "said_proc"
                ):  # 직원이 등록 이름과 다르게 말한 시술 — 그 말로 부른 호출(목표 아님) 뒤 고침
                    scripts[k] = with_recovery(scripts[k], t["said_proc"])
            # 회복 예는 대본을 입력에 맞춘 뒤에 — 틀린 호출 바로 다음이 고친 같은 호출이게
            wrong = None  # 더 고른 회복 예의 틀린 호출 인자
            if sk["id"] in recover or sk["id"] in more:
                n, proc = next(
                    (i, x["args"]["procedure"])
                    for i, s in enumerate(scripts)
                    for x in s
                    if x["name"] in RECOVER_TOOLS and x["train"]
                )
                # 더 고른 뼈대의 틀린 이름은 변형마다 따로 만든 난수로 — 공용 줄기(rng)를 쓰면 뒤 뼈대가 다시 뽑힌다
                own = random.Random(f"{seed}:{RECOVER_MORE_STAGE}:{sid}")
                scripts[n] = with_recovery(
                    scripts[n], wrong_name(proc, names, own if sk["id"] in more else rng)
                )
                if sk["id"] in more:
                    wrong = next(x["args"] for x in scripts[n] if not x["train"])
            sc = {"id": sid, "today": sk["today"], "turns": [{"user": u} for u in users]}
            job = (sc, scripts, replies)
            ticket = pool.submit(workers.capture_job, job) if pool is not None else job
            later.append((ticket, sk, sid, side, users, scripts, failed_turns, wrong, extra))
    conn.close()

    def finish(got, sk, sid, side, users, scripts, failed_turns, wrong, extra):
        """잡은 변형 하나 → 검사·줄"""
        drop, count = drop_now, count_now
        if got is None:
            drop(sk, "잡기 실패(턴 예외)")
            return
        bad = [
            t["status"]
            for k, t in enumerate(got["turns"])
            if t["status"] != "ok" or (t["text"] == FAILED_TEXT and k not in failed_turns)
        ]
        if bad:
            drop(sk, f"답 검사 실패({bad[0]})")
            return
        if failed := _failed_gold_calls(scripts, got["turns"]):
            drop(sk, f"정답 호출 실패({failed[0]})")
            return
        # 거르기는 잡은 뒤에 — 공용 난수(rng) 소비가 그대로여서 뒤 뼈대가 다시 뽑히지 않는다
        if why := late_problem(sk, users, failed_turns):
            drop(sk, why)
            return
        golds = [
            simplify.gold_for(t["gold"], p.get("mode"))
            for t, p in zip(sk["turns"], turns_of[sk["id"]], strict=True)
        ]
        out["scenarios"].append(
            {
                "id": sid,
                "split": "train",
                "type": sk["type"],
                "today": sk["today"],
                "turns": [{"user": u, "gold": g} for u, g in zip(users, golds, strict=True)],
            }
        )
        out["recovered"] += sk["id"] in recover
        out["recovered_more"] += sk["id"] in more
        count(sk, "kept")
        acc = {"strata": strata, "opens": opens, "pinned": pinned, "after": after}
        _add_rows(
            out,
            acc,
            sk,
            sid,
            got,
            users,
            golds,
            side,
            sk["id"] in fresh or extra,
            wrong,
            # 풀 C의 한 턴짜리 뼈대(문서 질문)는 첫 턴이 가르치는 턴이다 — 쉬운 첫 턴이어도 남긴다. 6차
            # 덧붙이기는 쉬운 첫 턴도 남긴다(흔한 층은 round6.cap_rows가 줄인다)
            extra
            or apart is not None
            or (pool_mode in ("C", "C7") and len(turns_of[sk["id"]]) == 1),
        )

    for item in later:
        if callable(item):
            item()
            continue
        ticket, *rest = item
        if pool is not None:
            got = ticket.result()
        else:
            try:
                got = capture(
                    *ticket[:2],
                    app_db=app_db,
                    source_db=source_db,
                    clinic=clinic,
                    replies=ticket[2],
                )
            except RuntimeError:
                got = None
        finish(got, *rest)
    if pool_mode or apart is not None:  # 줄이기 뽑기 없이 줄 단위로 빼는 것만
        out["late"] = late_drops(out)
        out["simplified"] = {"dropped": simplify.drop_rows(out)}
        return out
    out["opened"] = thin_open(out, strata, opens, seed)
    out["look_back"] = {}
    out["thinned"] = thin_done(out, strata, done_keep, seed, after, pinned, out["look_back"])
    out["shared"] = drop_shared_valid(out, *tiers)
    out["late"] = late_drops(out)
    # 5차 단순화(simplify) — 앞 단계 뽑기는 그대로. CLI(main)가 켠다(simple=True)
    out["simplified"] = simplify.apply(out, seed) if simple else None
    out["chars"] = [
        len(json.dumps([g["prompt"], g["tools"]], ensure_ascii=False))
        for side in ("train", "valid")
        for g in out["grpo"][side]
    ]
    return out


def late_problem(sk: dict, users: list[str], failed_turns: set[int]) -> str | None:
    """잡은 변형을 버릴 이유 또는 None
    - 같은 치아 조회(query_charts same_tooth) 턴인데 직원 말에 "치아"가 없다 — 인자를 말에서 알 수 없다
    - 가장 가까운 빈 시간 턴의 답이 실패(FAILED_TEXT)인데 "맨 앞 칸"으로 고른다 — 그 칸 시각이 앞 답에 없다"""
    for k, t in enumerate(sk["turns"]):
        if (t["gold"].get("args") or {}).get("same_tooth") and "치아" not in users[k]:
            return "같은 치아 조회인데 말에 치아 없음"
        if not simplify.FIRST_SLOT_RE.search(users[k]):
            continue
        slots = [j for j in range(k) if "free_slots" in sk["turns"][j]["gold"]["tools"]]
        if slots and slots[-1] in failed_turns:
            return "실패한 빈 시간 답 뒤 맨 앞 칸"
    return None


PREP_MORE = {
    "prep_rows": 90,
    "ask_records": 45,
}  # 둘째 변형도 쓰는 첫 턴 뼈대 수(5차 — 준비표·문서 질문 목표 줄 하한)
PREP_STAGE = "tool_train_fix13_prep"
PREP_MORE_V = {"prep_rows": 3}  # 준비표 뼈대는 셋째 변형까지(그 밖은 둘째까지)
FIX11_TAGS = {
    sks.FIX11,
    sks.FIX12,
    sks.FIX13,
}  # 보강 11단계와 같은 거르기·변형 상한을 쓰는 단계(보강 12단계는 같은 방식)
GRPO6_VALID_STAGE = "tool_train_valid_grpo6"  # GRPO 전용 뼈대(풀 C)끼리 분할
FIX11_VARIANTS = (
    2  # 보강 11단계 뼈대에서 쓰는 말투 변형 수(5차 리뷰 반영분 — 줄 수·학습 시간을 맞춘다)
)


def pick_prep_more(skeletons: list[dict], fresh: set[str], seed: int) -> dict[str, int]:
    """더 쓸 쉬운 첫 턴 뼈대 → 쓸 변형 번호의 끝 — 앞 단계 쉬운 유형 뼈대 중 첫 턴이 PREP_MORE의 도구 하나인 것에서
    도구마다 PREP_STAGE 난수로. 준비표는 뼈대가 적어 셋째 변형까지(PREP_MORE_V)"""
    out = {}
    for tool, n in PREP_MORE.items():
        pool = [
            sk["id"]
            for sk in skeletons
            if sk["type"] in THIN_TYPES
            and sk["id"] not in fresh
            and not set(sk.get("tags", ())) & KEEP_TAGS
            and [c.get("tool") for c in sk["plan"][2]["calls"]] == [tool]
        ]
        rng = random.Random(f"{seed}:{PREP_STAGE}:{tool}")
        out |= {i: PREP_MORE_V.get(tool, 2) for i in rng.sample(pool, min(n, len(pool)))}
    return out


def pick_more_recover(old: list[dict], recover: set[str], seed: int) -> set[str]:
    """회복 예를 더 넣는 뼈대 id — RECOVER_SHARE로 고른 것(recover)은 그대로 두고, 남은 뼈대 중 첫 회복 호출(시술 이름을
    받는 첫 호출)이 초안인 것에서 RECOVER_MORE개를 RECOVER_MORE_STAGE 난수로. 휴진일·초안 실패 뼈대는 뺀다(그 초안은
    실패가 정답이라 고쳐 다시 부르는 자리가 아니다)"""
    cands = []
    for sk in old:
        calls = [s for t in sk["plan"][2:] for s in script_for(t) if s["name"] in RECOVER_TOOLS]
        if (
            sk["id"] not in recover
            and calls
            and calls[0]["name"] == history.DRAFT
            and "closed_day" not in sk.get("tags", ())
            and not any(t.get("fail") for t in sk["plan"][2:])
        ):
            cands.append(sk["id"])
    rng = random.Random(f"{seed}:{RECOVER_MORE_STAGE}")
    return set(rng.sample(sorted(cands), min(RECOVER_MORE, len(cands))))


def _without(ex: dict, wrong: dict | None) -> dict:
    """잡힌 예에서 더 넣은 틀린 호출(인자 wrong, 실패)을 앞 호출에서 뺀 모양 — 넣기 전의 줄이기 층을 읽는 데만 쓴다"""
    if wrong is None:
        return ex
    prior = [p for p in ex["prior_calls"] if p["ok"] or p["args"] != wrong]
    return {**ex, "prior_calls": prior}


def _look_done(g: dict) -> bool:
    """빈 시간만 물은 턴(턴 정답이 free_slots뿐, 쓰기·끝 상태 없음, 기간 예약 아님)의 결과 뒤 끝 줄 — audit "조회만: 빈
    시간 뒤 끝"과 같은 조건"""
    gold, prior = g["gold_turn"], g["prior_calls"]
    return (
        g["target"]["name"] == DONE
        and gold["tools"] == ["free_slots"]
        and not gold.get("end")
        and SPAN_TAG not in g["meta"]["turn_kind"]
        and bool(prior)
        and prior[-1]["name"] == "free_slots"
        and prior[-1]["ok"]
    )


def look_back(out: dict, side: str, kept: list[int], cut: list[int], seed: int, share) -> set:
    """thin_done이 뺀 줄(cut) 중 빈 시간만 물은 턴의 끝 줄을 되살린다 → 되살릴 줄 번호. train은 남은 것(kept)과 합쳐
    LOOK_DONE_KEEP개까지(보강 7단계부터의 줄은 그 수에 넣지 않는다) — "N시 이후"로 물은 턴(history.AFTER_RE)을 먼저 다 넣고
    나머지는 LOOK_DONE_STAGE 난수로.
    valid는 train이 되살린 비율(share["v"])만큼"""
    rows = out["grpo"][side]
    pool = [i for i in cut if _look_done(rows[i])]
    if side == "train":
        # 보강 7단계의 첫 턴 빈 시간 묻기 끝 줄은 세지 않는다 — 세면 되살리는 옛 줄 수가 줄어 옛 줄이 바뀐다
        have = sum(
            _look_done(rows[i]) and not LATE_TAGS & set(rows[i]["meta"]["tags"]) for i in kept
        )
        want = max(0, LOOK_DONE_KEEP - have)
        want = min(want, len(pool))
        share["v"] = want / len(pool) if pool else 0.0
    else:
        want = round(len(pool) * share.get("v", 0.0))
    first = [i for i in pool if history.AFTER_RE.search(_said(out["sft"][side][i]))][:want]
    rest = [i for i in pool if i not in set(first)]
    rng = random.Random(f"{seed}:{LOOK_DONE_STAGE}:{side}")
    return set(first) | set(rng.sample(rest, want - len(first)))


def late_drops(out: dict) -> dict[str, list[str]]:
    """다 만든 뒤 버리는 것 → {이유: 버린 id} — 줄이기·분할 뒤라 다른 줄은 그대로다.
    - 쓰기 거절 턴(턴 정답이 도구 없음 + 쓰기 없음, 차트 없는 사람·초안 실패 턴 아님)인데 바꿔 쓴 말이 새 예약 요청 꼴
      (kinds.intent가 예약 + 날짜 낱말): 시술 이름이 없어 초안으로 고칠 수도 없다 — 그 변형(시나리오)을 통째로
    - 이름 조회가 여러 명인 턴에서 가릴 수 있는 후보(kinds.name_candidates)가 한 명이 아닌데 차트번호를 쓰는 줄:
      동명이인 중 짐작 — 그 줄만"""
    gone, rows_gone = set(), set()
    for side in ("train", "valid"):
        for g, r in zip(out["grpo"][side], out["sft"][side], strict=True):
            said, kind = _said(r), g["meta"]["turn_kind"]
            if kind == "(도구 없음) #refuse" and not g["prior_calls"]:
                if kinds.intent(said).startswith("book") and DATE_SAID.search(said):
                    gone.add(g["id"].split(":")[0])
            chart = g["target"]["args"].get("chart_no")
            cand = kinds.name_candidates(g) if chart else None
            if cand is not None and cand != {chart}:
                rows_gone.add(g["id"])
    for side in ("train", "valid"):
        stay = [
            i
            for i, g in enumerate(out["grpo"][side])
            if g["id"].split(":")[0] not in gone and g["id"] not in rows_gone
        ]
        for kind in ("sft", "grpo"):
            out[kind][side] = [out[kind][side][i] for i in stay]
    out["scenarios"] = [x for x in out["scenarios"] if x["id"] not in gone]
    return {
        "쓰기 거절 턴의 말이 새 예약 요청 꼴(변형)": sorted(gone),
        "동명이인 중 짐작 초안(줄)": sorted(rows_gone),
    }


def _done_stratum(ex: dict) -> str | None:
    """결과 뒤 끝(목표 done_tools, 앞 호출이 있고 모두 성공) 예면 이번 턴 마지막 성공 호출 도구, 아니면 None —
    즉시 끝(앞 호출 없음)·회복 예(실패한 호출 뒤)는 줄이지 않는다"""
    prior = ex["prior_calls"]
    if ex["target"]["name"] != DONE or not prior or not all(p["ok"] for p in prior):
        return None
    return prior[-1]["name"]


def _even(sizes: dict[str, int], total: int) -> dict[str, int]:
    """층마다 고르게 total개 — 적은 층은 다 넣고 남은 몫을 나머지 층에 나눈다(이름순으로 하나씩 더)"""
    out, left = {}, total
    order = sorted(sizes, key=lambda k: (sizes[k], k))
    for i, k in enumerate(order):
        out[k] = min(sizes[k], left // (len(order) - i))
        left -= out[k]
    for k in sorted(k for k in order if out[k] < sizes[k])[:left]:
        out[k] += 1
    return out


def _said(row: dict) -> str:
    text = row["messages"][1]["content"]
    return text.split("이번 말: ", 1)[-1]


def drop_shared_valid(out: dict, *tiers: set[str]) -> int:
    """valid 중 이번 말이 train에도 있는 줄을 뺀다(균형 전용 고정 문장 — valid 손실이 낙관적이 되지 않게) → 뺀 수.
    valid 줄은 제 단계까지의 train 말과만 견준다(tiers = 따로 다루는 단계의 뼈대 id, 앞 단계 먼저 — 보강 5단계,
    6단계. 뒤 단계 뼈대가 들어와도 앞 valid 줄이 그대로). 앞 뼈대는 앞 뼈대끼리, 마지막 단계는 train 전체와"""

    def rank(r):
        sid = r["id"].rsplit("-", 1)[0]
        return next((n for n, ids in enumerate(tiers, 1) if sid in ids), 0)

    seen = [{_said(r) for r in out["sft"]["train"] if rank(r) <= n} for n in range(len(tiers) + 1)]
    keep = [i for i, r in enumerate(out["sft"]["valid"]) if _said(r) not in seen[rank(r)]]
    n = len(out["sft"]["valid"]) - len(keep)
    for kind in ("sft", "grpo"):
        out[kind]["valid"] = [out[kind]["valid"][i] for i in keep]
    return n


def _after_tool(ex: dict) -> str | None:
    """끝내기 아닌 목표가 앞 호출이 모두 성공한 뒤에 오면 마지막 성공 호출 도구 — 끝내기 줄이기 하한(DONE_FLOOR)에 센다"""
    prior = ex["prior_calls"]
    if ex["target"]["name"] == DONE or not prior or not all(p["ok"] for p in prior):
        return None
    return prior[-1]["name"]


def thin_open(
    out: dict,
    strata: dict,
    opens: dict,
    seed: int,
    keep: int = OPEN_KEEP,
    keep_patient: int = OPEN_KEEP_PATIENT,
    keep_by: dict[str, int] | None = None,
) -> dict:
    """쉬운 첫 턴(호출 하나 + 끝) 줄을 행동(kinds.action)마다 train keep개(환자 조회는 keep_patient개, keep_by에 있는
    행동은 그 수 — 그중 OPEN_REL_SHARE는 상대 기간 표현으로 말한 첫 턴에서 먼저) 시나리오만 남긴다(SFT·GRPO 같은 줄,
    그 턴의 호출 줄과 끝 줄을 함께) — OPEN_STAGE 난수. valid는 train과 같은 비율. strata도 같은 줄만 남긴다 →
    쪽마다 줄인 줄 수. opens = 줄마다 (시나리오 id, 행동, 상대 표현인지) 또는 None"""
    keep_by = OPEN_KEEP_BY if keep_by is None else keep_by
    cut, share = {}, {}
    for side in ("train", "valid"):
        rng = random.Random(f"{seed}:{OPEN_STAGE}:{side}")
        groups: dict[str, list[str]] = {}
        rel = set()  # 첫 턴을 상대 기간 표현으로 말한 시나리오
        for o in opens[side]:
            if o and o[0] not in groups.setdefault(o[1], []):
                groups[o[1]].append(o[0])
                if len(o) > 2 and o[2]:
                    rel.add(o[0])
        gone = set()
        for act in sorted(groups):
            ids = groups[act]
            if side == "train":
                each = keep_patient if act.startswith("query_patient") else keep
                want = min(len(ids), keep_by.get(act, each))
                share[act] = want / len(ids)
            else:
                want = round(len(ids) * share.get(act, 1.0))
            if act in keep_by:  # 상대 기간 표현 몫을 먼저 채우고 나머지에서 더 뽑는다
                first = [i for i in ids if i in rel]
                kept = set(rng.sample(first, min(len(first), round(want * OPEN_REL_SHARE))))
                rest = [i for i in ids if i not in kept]
                kept |= set(rng.sample(rest, want - len(kept)))
            else:
                kept = set(rng.sample(ids, want))
            gone |= set(ids) - kept
        stay = [i for i, o in enumerate(opens[side]) if not (o and o[0] in gone)]
        # 뺀 줄은 out["open_cut"]에 남긴다 — 5차 단순화 단계(simplify.restore_open)가 새 난수로 되살린다
        out.setdefault("open_cut", {})[side] = [
            (out["sft"][side][i], out["grpo"][side][i], o)
            for i, o in enumerate(opens[side])
            if o and o[0] in gone
        ]
        for kind in ("sft", "grpo"):
            out[kind][side] = [out[kind][side][i] for i in stay]
        cut[side] = len(opens[side]) - len(stay)
        strata[side][:] = [strata[side][i] for i in stay]
        opens[side][:] = [opens[side][i] for i in stay]
    return cut


def thin_done(
    out: dict,
    strata: dict,
    keep: int | None,
    seed: int,
    after: dict | None = None,
    pinned: set[str] = frozenset(),
    back: dict | None = None,
) -> dict[str, int]:
    """결과 뒤 끝 줄(strata가 도구 이름인 줄)을 train keep개로 줄인다(§5.2, SFT·GRPO 같은 줄) — 층(앞 성공 호출
    도구)마다 고르게(_even), 층 안은 DONE_STAGE 난수로 고른다. valid는 train과 같은 비율(반올림)로 같은 방식.
    train이 keep 이하이거나 keep None이면 그대로 → 쪽마다 줄인 수. pinned(줄 id)는 뽑기에는 그대로 들어가되 뽑히지
    않아도 남긴다. back(dict)을 주면 뺀 줄 중 빈 시간만 물은 턴의 끝 줄을 look_back으로 되살리고 쪽마다 그 수를 적는다
    — 둘 다 층 뽑기(DONE_STAGE 난수)를 건드리지 않는다"""
    n_train = sum(k is not None for k in strata["train"])
    if keep is None or n_train <= keep:
        return {"train": 0, "valid": 0}
    rng = random.Random(f"{seed}:{DONE_STAGE}")
    cut = {}
    for side in ("train", "valid"):
        groups: dict[str, list[int]] = {}
        for i, k in enumerate(strata[side]):
            if k is not None:
                groups.setdefault(k, []).append(i)
        n = sum(map(len, groups.values()))
        want = keep if side == "train" else round(n * keep / n_train)
        quota = _even({k: len(v) for k, v in groups.items()}, want)
        for (
            k,
            v,
        ) in (
            groups.items()
        ):  # 같은 앞 도구 뒤 다른 목표보다 끝내기가 드물면 "결과 보면 더 한다"를 배운다
            quota[k] = max(
                quota[k], min(len(v), DONE_FLOOR * (after or {}).get(side, {}).get(k, 0))
            )
        chosen = {i for k in sorted(groups) for i in rng.sample(groups[k], quota[k])}
        ids = [g["id"] for g in out["grpo"][side]]
        kept = [
            i for i, k in enumerate(strata[side]) if k is None or i in chosen or ids[i] in pinned
        ]
        if back is not None:
            cut_rows = [i for i in range(len(ids)) if i not in set(kept)]
            again = look_back(out, side, kept, cut_rows, seed, back.setdefault("share", {}))
            back[side] = len(again)
            kept = sorted(set(kept) | again)
        stay = kept
        for kind in ("sft", "grpo"):
            out[kind][side] = [out[kind][side][i] for i in stay]
        cut[side] = len(strata[side]) - len(stay)
    return cut


# ── CLI ─────────────────────────────────────────────────────


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def write(out: dict, data: Path, train_json: Path) -> None:
    data.mkdir(parents=True, exist_ok=True)
    for kind in ("sft", "grpo"):
        for side in ("train", "valid"):
            _write_jsonl(data / f"{kind}_{side}.jsonl", out[kind][side])
    (data / "tool_params.json").write_text(
        json.dumps(tool_params_listing(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    train_json.write_text(
        json.dumps(out["scenarios"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def empty_sides(out: dict) -> list[str]:
    """버린 뒤 빈 쪽 — ["sft valid", …]. 하나라도 있으면 쓰지 않는다(빈 valid면 노트북 확인·convert 맞춰 보기가 0건)"""
    return [f"{k} {s}" for s in ("train", "valid") for k in ("sft", "grpo") if not out[k][s]]


def _spread(xs: list[int]) -> str:
    if not xs:
        return "없음"
    q = statistics.quantiles(xs, n=10) if len(xs) > 1 else xs * 9
    return f"최소 {min(xs)} · 중앙 {int(statistics.median(xs))} · 90% {int(q[8])} · 최대 {max(xs)}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="말투 캐시 → SFT·GRPO 파일과 train 정답")
    b.add_argument(
        "--jobs",
        type=int,
        default=workers.default_jobs(),
        help="도구 실행·잡기 일꾼 수(1 = 차례로)",
    )
    args = parser.parse_args(argv)
    if not SKELETONS.exists():
        print(f"뼈대 파일 없음: {SKELETONS} — python -m evaluation.finetune.tools.skeletons 먼저")
        return 1
    skeletons = json.loads(SKELETONS.read_text(encoding="utf-8"))
    if not CACHE.exists() or not any(e["status"] == "ok" for e in phrasing.read_jsonl(CACHE)):
        print(f"말투 캐시에 통과한 줄이 없음: {CACHE} — phrasing export → 채우기 → import 먼저")
        return 1
    p, clinic = output_paths(), load_clinic()
    kw = {"app_db": p["app"], "source_db": p["source"], "clinic": clinic}
    conn = gold_conn(p["source"], p["app"])
    try:
        cache = current_entries(skeletons, CACHE, conn, **kw, jobs=args.jobs)
    finally:
        conn.close()
    if not cache:
        print("지금 뼈대와 맞는 말투 캐시 줄이 없음 — 뼈대를 다시 뽑았으면 phrasing export부터")
        return 1
    out = build(skeletons, cache, seed=sks._seed(), simple=True, jobs=args.jobs, **kw)
    if empty := empty_sides(out):
        print(
            f"버린 뒤 빈 쪽 {', '.join(empty)} — 쓰지 않음. 버린 수:",
            dict(out["dropped"].most_common()),
        )
        return 1
    train_json = p["assistant_scenarios"].with_name("assistant_train.json")
    write(out, DATA, train_json)
    n = {k: {s: len(out[k][s]) for s in ("train", "valid")} for k in ("sft", "grpo")}
    used = len({s["id"].rsplit("-", 1)[0] for s in out["scenarios"]})
    print(
        f"뼈대 {len(skeletons)}개(캐시 {len(cache)}, 쓴 것 {used}) → 시나리오(변형) {len(out['scenarios'])}개"
    )
    print(
        f"예: SFT {n['sft']} · GRPO {n['grpo']} · 회복 예 변형 {out['recovered']}"
        f" + 더 고른 {out['recovered_more']}"
    )
    print(
        f"줄인 쉬운 첫 턴 줄(행동마다 train {OPEN_KEEP} 시나리오만, {OPEN_KEEP_BY}): {out['opened']}"
    )
    print(f"줄인 결과 뒤 끝 done_tools 줄(train {DONE_KEEP}개만 남김): {out['thinned']}")
    back = {k: v for k, v in out["look_back"].items() if k != "share"}
    print(f"그중 되살린 빈 시간만 물은 턴의 끝 줄(train {LOOK_DONE_KEEP}개까지): {back}")
    print("마지막에 버린 것:", out["late"])
    simple = out["simplified"]
    print(
        "5차 단순화(simplify): 뺀 줄",
        {k: len(v) for k, v in simple["dropped"].items()},
        "· 되살린 쉬운 첫 턴 줄",
        {k: v for k, v in simple["restored"].items() if k != "shared_valid"},
        "· 그 때문에 뺀 valid",
        len(simple["restored"]["shared_valid"]),
    )
    print("버리지 않고 바꾼 변형:", dict(out["notes"].most_common()))
    print(f"train과 같은 말이라 뺀 valid 줄: {out['shared']}")
    print(f"버린 수 {sum(out['dropped'].values())}:", dict(out["dropped"].most_common()))
    print("입력 길이(문자, 메시지 + 도구 설명):", _spread(out["chars"]))
    (DATA / "coverage.json").write_text(
        json.dumps(
            {k: v | {"dropped": dict(v["dropped"])} for k, v in sorted(out["coverage"].items())},
            ensure_ascii=False,
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    lost = [k for k, v in sorted(out["coverage"].items()) if v["skeletons"] and not v["rows"]]
    print(f"뼈대 턴 종류 {len(out['coverage'])}개 · 줄이 0인 종류 {len(lost)}: {lost}")
    print(f"→ {train_json} · {DATA}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

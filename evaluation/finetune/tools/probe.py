"""처음 보는 말투 시험지(probe) 뼈대 — 갈래·몫·크기 규칙(4B RL 설계 §6.2·§6.4·§6.5).

시험지 문항 하나 = 뼈대 하나에서 고른 줄 하나. 새 생성기를 짓지 않고 skeletons.py의 기존 자리(보강 2단계 앞 갈래
round6._early_slots)를 시험 단계 난수(PROBE_STAGE)로 돌려 뽑는다.

- 갈래(family): 5차 층(kinds.pick_kind)을 앞 호출 → 행동으로 F1~F8에 묶는다(§6.4 표). 5차 grpo_train 13,969줄을 같은
  규칙으로 묶으면 표(줄·층)와 같다(로컬 확인 — 시술 말 목록을 넣은 pick_kind로 294층)
- 몫: 1,200 = FAMILY_QUOTA_1200, 그 밖은 같은 비율을 최대 나머지(assistant_reserve.largest_remainder)로. 뼈대는
  목표(PROBE_TARGET) 몫의 PROBE_OVER배를 뽑아 두고 말투·검사 뒤 갈래 몫 차례로 자른다
- 크기 규칙(size_rule): 뼈대만으로 센 갈래별 채움 수로 말투 작업 전에 정한다
- 줄: 뼈대의 대본(capture.script_for)에서 호출마다 한 줄 — 어느 줄을 쓸지는 아직 몫이 남은 갈래의 줄에서 단계 이름
  난수로. 갈래는 뼈대 계획만으로 읽은 어림이다(이름 조회가 앞에 붙는 길·동명이인 목록 다시 보기는 결과를 봐야 확정 —
  줄을 빌드한 뒤 family(pick_kind)로 다시 센다)
- 환자: 시험지 환자(holdout probe)만, 날짜: 기준일 창·정답 날·달 모두 시험 전용 달(PROBE_MONTHS) 안(§6.5)

시험지 줄(build, §6.1·§6.2·§6.3):
- 말투: 뼈대마다 익숙한 쪽 작업(llm/probe/familiar — 학습 말투 지시 tool_train_phrasing.md, Claude Code 보조 에이전트)과
  처음 보는 쪽 작업(llm/probe/unseen — PROBE_PROMPT, 직원 말만 users_only, Gemini 구독 CLI) 하나씩, 변형 PROBE_VARIANTS.
  카드에서 뺄 환자는 6차 피할 집합에서 시험지 환자를 뺀 것(probe_avoid). 두 쪽 모두 통과 변형의 첫째를 쓰고(캐시에는
  통과 변형만 있다), 한쪽이라도 없으면 짝째 버린다
- 짝(pair_rows): 익숙한 쪽을 학습 줄과 같은 길(examples.build — apart, 나누기·줄이기 없음)로 빌드하고 뼈대마다 줄 하나를
  고른다(뼈대의 갈래·턴이 맞는 줄 먼저, 단계 이름 난수 PROBE_BUILD_STAGE. 앞 호출에 ask_records가 있는 줄은 그 질문
  인자가 익숙한 말이라 고르지 않는다). 처음 보는 쪽 줄은 그 줄의 prompt에서 직원 말만 바꾼 것(swap_users — 앞 답·카드·
  도구 결과·정답·목표 공유). 입력만 보는 검사: 처음 보는 말 + 익숙한 답으로 같은 길을 다시 빌드해 같은 줄이 나오고(앞
  대화·대본·정답이 같음 — 보강 단계의 _mode_problem·의도 검사가 이 빌드 안에서 돈다) 상황 열쇠(kinds.SIT_KEYS)가 같아야
  한다. 걸리면 짝째 뺀다. audit --probe의 줄 검사(audit.probe_row_problems)에 한쪽이라도 걸린 짝도 뺀다
- 줄 = GRPO 줄 모양 + meta {pair(뼈대 id), side, family(고른 줄의 pick_kind 갈래), kind(그 층), cluster(cluster_of),
  must(그 턴까지 must 값)}, id <뼈대 id>-f|u:<예 번호>
- 블라인드 검사(§2.4·§6.2): build가 남긴 후보 짝(PROBE_PAIRS)을 check-export가 ctx_check.export(PROBE_SET, blind)로 낸다 —
  6차 SFT·C′를 검사한 에이전트와 다른 에이전트가 두 쪽을 섞어 쪽 표시 없이 읽고, 결과는 ctx_check import probe. 한쪽이라도
  걸리면 짝째 빼고 다시 채우지 않는다(1.3배 여유로 채운다). check-export는 짝마다 보인 글의 해시와 낸 때 회차를 남기고(그 뒤
  회차 판정만 받는다), 다시 build한 글이 판정받은 글과 다르면 그 짝은 판정을 쓰지 않고 뺀다
- 크기·자르기: 크기 규칙·갈래 몫은 말투 작업 전 뼈대 채움 수로만(size_plan — §6.2), 자르기는 검사를 지나 남은 짝의
  빌드한 줄 갈래로 갈래 몫 차례(trim — 갈래 안 표본 층 돌기, PROBE_TRIM_STAGE) → PROBE. build는 시험지·비교 줄 파일(SEAL_REF_FILES)의
  sha256을 PROBE_RECORD_NAME에 남기고, seal은 그 기록과 지금 파일이 모두 같고 audit --probe가 통과할 때만 PROBE_SEAL_NAME을
  쓴다(6차 SFT·묶음 글 확정 뒤에만 — 비교 글이 바뀌면 다시 build)
- 조작 확인(manip_check, §6.3): 낯섦 = 직원 말에서 그 줄의 must 값을 낱말째 뺀 낱말 두 개 묶음 중 비교 글에 없는 비율. 처음 보는 쪽 −
  익숙한 쪽 중앙값이 6차 SFT 기준 MANIP_SFT_MIN·묶음(C·C′) 기준 MANIP_POOL_MIN 이상이어야 ok

처음 보는 쪽 Gemini CLI 경로(사람): `split unseen`이 낸 조각(llm/probe/unseen/jobs/chunks/phrasing-NNN.jsonl)마다 사람이
정한 한 모델 등급으로 줄마다 `system` 지시대로 `user` 입력의 출력(`schema` — 직원 말만)을 써서
llm/probe/unseen/results/<조각 이름>.gemini.jsonl에 `{"key", "output", "source": "gemini-cli:<등급>"}`로 둔다. 등급은
처음 보는 쪽 전체가 하나 — import가 결과·캐시에 등급이 둘 이상이거나 source가 그 꼴이 아니면 들여오지 않고 멈춘다(§6.1).
`check unseen FILE`로 들여오기 전에 검사한다

  python -m evaluation.finetune.tools.probe skeletons                 # → data/r6/skeletons_probe.json
  python -m evaluation.finetune.tools.probe export familiar|unseen    # 말투 작업(과금 없음)
  python -m evaluation.finetune.tools.probe split familiar|unseen     # 조각
  python -m evaluation.finetune.tools.probe check familiar|unseen FILE
  python -m evaluation.finetune.tools.probe import familiar|unseen
  python -m evaluation.finetune.tools.probe build                     # 후보 짝 → (판정 뒤) data/r6/probe.jsonl
  python -m evaluation.finetune.tools.probe check-export              # 블라인드 검사 조각
  python -m evaluation.finetune.tools.probe manip                     # 조작 확인(낯섦)
  python -m evaluation.finetune.tools.probe seal                      # data/r6/probe.sha256
"""

import argparse
import copy
import hashlib
import itertools
import json
import math
import random
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from backend import assistant_tools
from backend.assistant import ASK
from evaluation.assistant_reserve import _seed, holdout_patients, largest_remainder
from evaluation.finetune.tools import audit, capture, examples, grpo_pool, kinds, phrasing, workers
from evaluation.finetune.tools import ctx_check as cc
from evaluation.finetune.tools import round6 as r6
from evaluation.finetune.tools import skeletons as sks
from generator import llm_jobs
from generator.llm_jobs import Cache
from generator.master import PROCEDURES
from generator.paths import ROOT
from generator.verify.assistant_scenarios import (
    PROBE_MONTHS,
    PROBE_SKELETONS_FILE,
    scenario_keys,
    window_days,
)
from shared.clinic import load_clinic

PROBE_SKELETONS = PROBE_SKELETONS_FILE  # data/r6/skeletons_probe.json — 정답 포함, 커밋 안 함(verify가 같은 파일을 읽는다)
PROBE_PROMPT = (
    ROOT / "prompts" / "tool_probe_phrasing.md"
)  # 처음 보는 쪽 말투 지시(§6.3) — 작업은 users_only
PROBE_VARIANTS = 2  # 뼈대 하나에 바꿔 쓰는 변형 수 — 통과 변형의 첫째를 쓴다(학습 말투 phrasing.VARIANTS와 따로, §6.2)
PROBE_STAGE = "tool_probe_skeletons"  # 시험지 뼈대 난수 단계(§6.2)
PROBE_TARGET = 1500  # 처음 보는 말투 쪽 목표 문항 수(§6.4 크기 규칙)
PROBE_FLOOR = 1200  # 목표를 못 채울 때의 크기 — 이 아래로는 내리지 않는다
PROBE_OVER = 1.3  # 뼈대는 갈래 몫의 이 배수를 뽑는다(말투·검사에서 짝째 빠지는 몫)
PROBE_ROUNDS = 12  # 자리 전체를 도는 횟수 상한 — 한 바퀴에 하나도 못 더하면 그 전에 멈춘다
FAMILY_QUOTA_1200 = {  # 1,200 기준 갈래 몫(§6.4 표) — 5차 줄·층은 표의 잰 값
    "F1": 216,  # 조회 첫 호출(목록·환자·문서·청구)
    "F2": 120,  # 이름 조회
    "F3": 264,  # 초안(시각·시간대·담당·근거 통화)
    "F4": 144,  # 빈 시간
    "F5": 192,  # 결과 뒤 끝
    "F6": 144,  # 바로 끝(거절·값 빠짐·차트 없음)
    "F7": 48,  # 앞 목록 다시(동명이인)
    "F8": 72,  # 회복(오류 뒤 고친 호출)
}
SHARE_FAMILIES = ("F1", "F5")  # 몫을 못 채운 갈래의 나머지를 나눠 받는 갈래(§6.4)
R6 = r6.R6
PROBE = R6 / "probe.jsonl"  # 시험지 줄(두 쪽, 정답 포함 — 커밋 안 함)
PROBE_PAIRS = R6 / "probe_pairs.jsonl"  # 블라인드 검사 전 후보 짝(자르기 전)
PROBE_RECORD_NAME = "probe_build.json"  # build가 남기는 sha256 기록(시험지·6차 SFT)
PROBE_SEAL_NAME = "probe.sha256"
PROBE_SET = "probe"  # 문맥 검사(ctx_check) 세트 이름 — blind
PROBE_ROOT = phrasing.LLM_DIR / "probe"  # 시험지 말투 작업·캐시(gitignore — 시험지 말이 들어 있다)
SIDES = ("familiar", "unseen")
SIDE_ROOT = {side: PROBE_ROOT / side for side in SIDES}
SIDE_PROMPT = {"familiar": phrasing.PROMPT, "unseen": PROBE_PROMPT}
GEMINI_SOURCE = "gemini-cli:"  # 처음 보는 쪽 결과 줄 source 앞부분 — 뒤가 모델 등급(§6.1)
PROBE_BUILD_STAGE = "tool_probe_build"  # 뼈대마다 시험 줄 고르는 난수 단계(§6.2)
PROBE_TRIM_STAGE = "tool_probe_trim"  # 갈래 몫으로 자르는 난수 단계(§6.2)
MANIP_SFT_MIN = 0.10  # 조작 확인 ① 6차 SFT 직원 말 기준 낯섦 중앙값 차 하한(§6.3)
MANIP_POOL_MIN = 0.05  # 조작 확인 ② 문제 묶음(C·C′) 직원 말 기준 하한(§6.3)
# 봉인이 build 때와 같기를 보는 비교 줄 파일(data/r6) — audit --probe가 문장을 견주는 6차 SFT·검증 줄·묶음(pool.jsonl =
# pool6.POOL6, 조작 확인 ②의 비교 글)
SEAL_REF_FILES = audit.PROBE_REF_FILES


# ── 갈래·몫·크기 ────────────────────────────────────────────


def family(kind: str) -> str:
    """표본 층 이름(kinds.pick_kind) → 갈래 F1~F8(§6.4 묶음 규칙). 오류 코드(!)가 앞 호출에 있으면 회복 F8, 이름 조회가
    여러 명(#many)이면 F7, 끝내는 행동이면 앞 호출이 없을 때 F6·있으면 F5(0명 조회 #none 뒤 끝도 F5), 초안 F3, 빈 시간 F4,
    앞 호출 없는 이름 조회 F2, 나머지 조회 호출은 F1"""
    prior, rest = kind.split(" → ", 1)
    act = rest.split(" [")[0]
    if "!" in kind:
        return "F8"
    if "#many" in prior:
        return "F7"
    if act.startswith(kinds.DONE):
        return "F6" if prior == "-" else "F5"
    if act.startswith(kinds.DRAFT):
        return "F3"
    if act.startswith("free_slots"):
        return "F4"
    if prior == "-" and act.startswith("query_patient(name"):
        return "F2"
    return "F1"


def quotas(n: int) -> dict[str, int]:
    """갈래 몫 합 n — 1,200이면 FAMILY_QUOTA_1200 그대로, 그 밖은 같은 비율을 최대 나머지로"""
    if n == PROBE_FLOOR:
        return dict(FAMILY_QUOTA_1200)
    return largest_remainder({f: q * n / PROBE_FLOOR for f, q in FAMILY_QUOTA_1200.items()}, n)


def need(target: int = PROBE_TARGET) -> dict[str, int]:
    """뽑을 뼈대 수 — 목표 몫의 PROBE_OVER배(올림, §6.2)"""
    return {f: math.ceil(round(q * PROBE_OVER, 6)) for f, q in quotas(target).items()}


def size_rule(fill: dict[str, int]) -> int:
    """처음 보는 말투 쪽 문항 수(§6.4) — 뼈대 채움 수(갈래 → 수, 몫과 견준다. 1.3배 몫이 아니다)가 1,500 몫을 다 채우면
    1,500, 아니면 1,200 몫(못 채운 갈래의 모자란 수는 F1·F5가 채움이 몫을 넘는 만큼 받는다) — 받을 여유가 없으면 모자란
    만큼 줄어 채운 수가 된다. 1,200 아래로 내려가도 규칙은 그대로(그 수로 두고 검정력을 다시 계산해 적는다). 규칙은
    plan_quotas 한 벌 — 그 갈래별 몫의 합"""
    return sum(plan_quotas(fill).values())


# ── 뼈대의 줄 ───────────────────────────────────────────────


def _script(t: dict, rejects: Counter | None = None) -> list[dict]:
    """뼈대 턴 → 대본 [{name, args, train, fails?}] — capture.script_for에 초안 실패 턴의 실패할 초안(examples._turn_script)·
    시술 말 회복 호출(said_proc)·이름으로 부르는 환자의 이름 조회(앞에)를 더한 어림"""
    script = capture.script_for(t)
    if fail := t.get("fail"):
        first = {"name": fail.get("tool", kinds.DRAFT), "args": dict(fail["args"]), "train": True}
        script = [{**first, "fails": fail["code"]}, *script]
    if t.get("said_proc"):
        try:
            script = capture.with_recovery(script, t["said_proc"])
        except ValueError:
            if rejects is not None:
                rejects["회복 호출 자리 없음(said_proc)"] += 1
    who = t.get("who")
    if (
        who
        and not kinds.CHART_RE.match(who)
        and not t.get("ref")
        and any(s["name"] == kinds.DRAFT for s in script)
        and not any(s["name"] == "query_patient" for s in script)
    ):
        script = [{"name": "query_patient", "args": {"name": who}, "train": True}, *script]
    return script


def lines(sk: dict, rejects: Counter | None = None) -> list[dict]:
    """뼈대에서 시험 문항이 될 수 있는 줄 — {turn, call, kind, family}. 줄 하나 = 대본의 호출 하나(턴 끝 done_tools 포함),
    종류(kind)는 앞 호출 → 행동(kinds.row_kind와 같은 모양, 꼬리표 없음)이고 갈래는 family(kind)"""
    out = []
    for k, t in enumerate(sk["plan"][2:]):
        prior: list[str] = []
        for j, s in enumerate(_script(t, rejects)):
            if s["train"]:
                kind = f"{' > '.join(prior) or '-'} → {kinds.action(s)}"
                out.append({"turn": k, "call": j, "kind": kind, "family": family(kind)})
            name = s["name"]
            if s.get("fails"):
                name += f"!{s['fails']}"  # 실패한 호출은 코드가 무엇이든 앞 호출에 !코드(kinds.prior_of)
            elif not s["train"]:
                name += "!unknown_procedure"  # 회복 예의 틀린 호출 — 같은 오류가 앞에 보인다
            elif name == "query_patient" and t.get("mode") == sks.HOMONYM_OPEN:
                name += "#many"  # 동명이인 목록 다시 보기(결과를 봐야 확정 — 어림)
            prior.append(name)
    return out


def recovery_misses(skels: list[dict]) -> int:
    """회복 호출 자리가 없는 시술 말(said_proc) 턴을 가진 뼈대 수 — 남긴 뼈대 기준(뽑다 버린 시도는 세지 않는다)"""
    n = 0
    for sk in skels:
        c: Counter = Counter()
        lines(sk, c)
        n += c["회복 호출 자리 없음(said_proc)"] > 0
    return n


# ── 뽑기 ────────────────────────────────────────────────────


def _probe_days(conn, clinic, months: tuple[str, ...], rng) -> list[date]:
    """기준일 후보 — 영업 평일이고 기준일 창(지지난주 월요일 ~ 다음 주 일요일)이 months 안에 다 드는 날(§6.2)"""
    out, d = [], clinic.range_start + timedelta(sks.BASE_MARGIN_DAYS)
    while d < clinic.today:
        if (
            d.weekday() < 5
            and assistant_tools.day_off(conn, d) is None
            and {x.isoformat()[:7] for x in window_days(d)} <= set(months)
        ):
            out.append(d)
        d += timedelta(1)
    rng.shuffle(out)
    return out


def _avoid_months(clinic, months: tuple[str, ...]) -> set[str]:
    """시험 전용 달을 뺀 앞뒤 달 — 이것을 피하면 정답 날·달 인자가 시험 전용 달 안에 든다"""
    out = set()
    for y in range(clinic.range_start.year - 1, clinic.today.year + 2):
        out |= {f"{y}-{m:02d}" for m in range(1, 13)}
    return out - set(months)


def inside_months(sk: dict, months: tuple[str, ...] = PROBE_MONTHS) -> bool:
    """정답 날·달 인자와 기준일 창이 모두 months 안인가(§6.2) — 정답(turns)이 있는 뼈대"""
    keys = scenario_keys(sk)
    touched = {d[:7] for d in keys["day"]} | keys["month"]
    touched |= {d.isoformat()[:7] for d in window_days(date.fromisoformat(sk["today"]))}
    return touched <= set(months)


def _read(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def base_skeletons() -> list[dict]:
    """이미 있는 plan(같은 뼈대 거르기) — 5차 뼈대·GRPO 전용 뼈대·6차 단계 뼈대(시험지 자신은 뺀다)"""
    paths = [sks.OUT, sks.OUT.with_name("skeletons_grpo.json")]
    paths += sorted(p for p in r6.R6.glob("*skeletons*.json") if p != PROBE_SKELETONS)
    return [s for p in paths for s in _read(p)]


def make_skeletons(
    conn,
    clinic,
    taken: dict,
    seed,
    *,
    probe: set[str] | None = None,
    months: tuple[str, ...] = PROBE_MONTHS,
    texts: list[str] | None = None,
    base: list[dict] | None = None,
    target: int = PROBE_TARGET,
    rejects: Counter | None = None,
) -> list[dict]:
    """시험지 뼈대(id pb-NNN) — 갈래마다 need(target)개까지, 뼈대 하나에 줄 하나(line {turn, call}, family).
    정답 환자는 probe(None이면 holdout의 시험지 환자)만 — 5차 단계와 거꾸로 probe 밖 환자를 모두 피한다. 기준일 창·정답
    날·달은 months 안(밖의 달을 모두 피한다), 씨앗 문장은 dev·test 문장(texts)과 닮지 않고 plan이 base와 다르다. 자리는
    round6._early_slots를 돌며 PROBE_STAGE 난수로 뽑고, 갈래 몫이 찬 뼈대는 버리며 몫이 남은 갈래 중 남은 비율이 가장
    큰 갈래의 줄을 고른다. 한 바퀴에 하나도 못 더하면 있는 만큼으로 멈춘다(크기 규칙이 채움 수로 정한다)"""
    probe = holdout_patients(part="probe") if probe is None else probe
    if not probe:
        raise ValueError("시험지 환자가 없다 — 사람 단계 H1(holdout)을 먼저(4B RL 설계 §6.5·§9.1)")
    texts = sks.dev_test_texts() if texts is None else texts
    base = base_skeletons() if base is None else base
    rejects = Counter() if rejects is None else rejects
    rng = random.Random(f"{seed}:{PROBE_STAGE}")
    everyone = {c for (c,) in conn.execute("SELECT chart_no FROM source.emr_patients")}
    keys = {  # 격리 키 — 시험지 환자 밖·시험 전용 달 밖은 모두 피한다
        "patient": (everyone | taken["patient"]) - set(probe),
        "day": set(taken["day"]),
        "month": set(taken["month"]) - set(months) | _avoid_months(clinic, months),
        "reserved": set(),
        "reserved_more": set(),
    }
    pool = _probe_days(conn, clinic, months, rng)
    if not pool:
        return []
    days, procs, slots = itertools.cycle(pool), sks._procs(conn), r6._early_slots()
    seen = {sks.plan_key(s["plan"]) for s in base}
    left, total = need(target), need(target)
    out: list[dict] = []
    for _ in range(PROBE_ROUNDS):
        before = len(out)
        for type_, forced in slots:
            if not any(left.values()):
                break
            for _try in range(r6.SLOT_TRIES):
                cx = sks._Cx(conn, clinic, next(days), rng, keys, procs)
                cx.more = cx.extra = True
                got = sks._attempt(conn, cx, type_, forced, keys, texts, rejects, seen=seen)
                if not got:
                    continue
                by_family: dict[str, list[dict]] = {}
                for x in lines(got):
                    if left[x["family"]] > 0:
                        by_family.setdefault(x["family"], []).append(x)
                if not by_family:
                    rejects["몫 찬 갈래"] += 1
                    continue
                best = max(by_family, key=lambda f: (left[f] / total[f], -int(f[1:])))
                pick = rng.choice(by_family[best])
                left[best] -= 1
                seen.add(sks.plan_key(got["plan"]))
                out.append(
                    {
                        "id": f"pb-{len(out) + 1:03d}",
                        "stage": PROBE_STAGE,
                        "family": best,
                        "line": {"turn": pick["turn"], "call": pick["call"]},
                        **got,
                    }
                )
                break
        if not any(left.values()) or len(out) == before:
            break
    return out


# ── 말투 작업(두 쪽) ────────────────────────────────────────


def probe_avoid(hold: set[str]) -> set[str]:
    """시험지 줄의 카드·앞 답 목록이 피할 환자 — 6차 피할 집합(dev·test·떼어 둔·holdout)에서 시험지 환자만 뺀다(§6.5)"""
    return sks.avoid_patients(r6.stage_avoid(sks.taken_keys())) - set(hold)


def side_input(sk: dict, x: dict, side: str) -> dict:
    """phrasing.job_inputs의 입력 하나 → 시험지 쪽 작업 입력 — 변형 PROBE_VARIANTS, 처음 보는 쪽은 직원 말만(users_only
    — 최소 통과 변형 1), 익숙한 쪽은 min_variants 1(§6.2 — 두 쪽 모두 통과 변형의 첫째를 쓴다)"""
    facts = [
        {"result_brief": t["result_brief"], "cards": t["cards"]} for t in x["checks"]["turns"]
    ]
    if side == "unseen":
        payload, checks = phrasing.job_input(sk, facts, PROBE_VARIANTS, users_only=True)
    else:
        payload, checks = phrasing.job_input(sk, facts, PROBE_VARIANTS, min_variants=1)
    return {"item": x["item"], "payload": payload, "checks": checks}


def side_entries(inputs: list[dict], side: str, root: Path | None = None) -> dict[str, dict]:
    """작업 입력 → 해시가 맞는 통과 캐시 줄 {뼈대 id: {output, cards}}(examples.current_entries와 같은 찾기)"""
    found = Cache((root or SIDE_ROOT[side]) / "cache.jsonl")
    system = SIDE_PROMPT[side].read_text(encoding="utf-8")
    out = {}
    for x in inputs:
        output, _next = found.find(
            x["item"], *phrasing.job_hashes(x["payload"], x["checks"], system)
        )
        if output is not None:
            out[x["item"]] = {
                "output": output,
                "cards": [t["cards"] for t in x["checks"]["turns"]],
            }
    return out


def first_variant(entry: dict | None) -> dict | None:
    """통과 변형의 첫째(캐시에는 통과 변형만 남는다 — phrasing.passing), 없으면 None(§6.2)"""
    variants = ((entry or {}).get("output") or {}).get("variants") or []
    return variants[0] if variants else None


def source_problem(sources: list) -> str | None:
    """처음 보는 쪽 결과·캐시 줄의 source가 모두 'gemini-cli:<등급>'이고 등급이 하나인지(§6.1 — 섞지 않는다)"""
    tiers = set()
    for src in sources:
        if not isinstance(src, str) or not src.startswith(GEMINI_SOURCE) or src == GEMINI_SOURCE:
            return f"source가 '{GEMINI_SOURCE}<등급>' 꼴이 아님: {src!r}"
        tiers.add(src[len(GEMINI_SOURCE) :])
    if len(tiers) > 1:
        return f"모델 등급이 섞임 {sorted(tiers)} — 처음 보는 쪽 전체를 한 등급으로 채운다"
    return None


def _sources_of(path: Path) -> list:
    """결과·캐시 파일 줄의 source(형식이 깨진 줄은 건너뛴다 — import가 bad로 센다)"""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line).get("source"))
        except (json.JSONDecodeError, AttributeError):
            continue
    return out


def _sources(root: Path) -> list:
    """결과 파일 전부와 캐시의 source"""
    files = sorted((root / "results").glob("*.jsonl")) if (root / "results").exists() else []
    files += [root / "cache.jsonl"] if (root / "cache.jsonl").exists() else []
    return [src for f in files for src in _sources_of(f)]


def import_side(side: str, root: Path | None = None) -> int:
    """결과 → 캐시(phrasing.import_results 그대로). 처음 보는 쪽은 먼저 source 등급을 보고 섞였으면 멈춘다"""
    root = root or SIDE_ROOT[side]
    if side == "unseen" and (why := source_problem(_sources(root))):
        print(f"들여오지 않음 — {why}")
        return 1
    report = phrasing.import_results(root, sks.dev_test_texts())
    print(", ".join(f"{k} {v}" for k, v in report.items()))
    return 0


# ── 짝 ──────────────────────────────────────────────────────


def cluster_of(sk: dict) -> str:
    """환자 묶음 id(§7.2) — 정답 환자 chart_no(여럿이면 정렬해 +로 잇는다), 없으면 "sk:" + 뼈대 id"""
    patients = sorted(scenario_keys(sk)["patient"])
    return "+".join(patients) if patients else "sk:" + sk["id"]


def _must_words(sk: dict, turn: int) -> list[str]:
    """그 턴까지 must 값(이름·날짜 표현·시술·순번·keep) — 낯섦에서 뺀다"""
    out = set()
    for m in sk["must"][: turn + 1]:
        out |= {m[k] for k in ("who", "procedure") if m.get(k)}
        out |= {w for k in ("date_words", "ordinal", "keep") for w in m.get(k) or ()}
    return sorted(out)


def swap_users(row: dict, old: list[str], new: list[str]) -> dict:
    """줄의 prompt에서 직원 말만 바꾼 사본 — 앞 대화의 "직원: " 줄을 차례로, 끝의 "이번 말: "을. old·new는 턴마다의
    직원 말(그 줄의 턴까지 쓴다). 자리를 못 찾으면 ValueError"""
    turn = row["meta"]["turn"]
    old, new = old[: turn + 1], new[: turn + 1]
    out = copy.deepcopy(row)
    for m in out["prompt"]:
        if m["role"] != "user" or cc.NOW_MARK not in m["content"]:
            continue
        head, mark, tail = m["content"].rpartition(cc.NOW_MARK)
        if not tail.startswith(old[-1]):
            raise ValueError("이번 말 자리 없음")
        parts, pos = [], 0
        for o, n in zip(old[:-1], new[:-1], strict=True):
            key = f"\n직원: {o}\n"
            i = head.find(key, pos)
            if i < 0:
                raise ValueError("앞 대화 직원 말 자리 없음")
            parts.append(head[pos:i] + f"\n직원: {n}\n")
            pos = i + len(key)
        m["content"] = "".join(parts) + head[pos:] + mark + new[-1] + tail[len(old[-1]) :]
    return out


def _call(c: dict) -> tuple:
    """호출 비교 꼴 — ask_records의 question(채점 밖, 그 턴 직원 말)은 뺀다"""
    args = {k: v for k, v in c["args"].items() if not (c["name"] == ASK and k == "question")}
    return c["name"], json.dumps(args, ensure_ascii=False, sort_keys=True)


def _sit(row: dict, procs) -> str:
    return kinds.sit_key(kinds.situation(kinds.input_text(row), kinds.prior_of(row), None, procs))


def _twin_problem(row: dict, swapped: dict, twin: dict | None, procs) -> str | None:
    """처음 보는 쪽 입력 검사 — 다시 빌드한 줄(twin)이 바꾼 줄과 같은 앞 대화·대본·정답이고 상황 열쇠가 같은지"""
    if twin is None:
        return "처음 보는 쪽 입력 검사(다시 빌드에서 빠짐)"
    if kinds.input_text(twin) != kinds.input_text(swapped):
        return "처음 보는 쪽 입력 검사(앞 대화가 달라짐)"
    same = (
        _call(twin["target"]) == _call(row["target"])
        and twin["gold_turn"] == row["gold_turn"]
        and [_call(c) for c in twin["prior_calls"]] == [_call(c) for c in row["prior_calls"]]
    )
    if not same:
        return "처음 보는 쪽 입력 검사(대본·정답이 달라짐)"
    if _sit(swapped, procs) != _sit(row, procs):
        return "처음 보는 쪽 상황 열쇠가 다름"
    return None


def _choose(sk: dict, rows: list[dict], seed, procs) -> dict | None:
    """뼈대의 줄 중 시험 줄 하나 — 갈래·턴이 뼈대의 고른 줄(line)과 맞는 것 먼저, 그다음 갈래만, 그다음 아무 줄.
    앞 호출에 ask_records가 있는 줄은 빼고, 고르기는 뼈대마다 따로 만든 난수"""
    cands = [r for r in rows if not any(c["name"] == ASK for c in r["prior_calls"])]
    if not cands:
        return None
    fam = {r["id"]: family(kinds.pick_kind(r, procs)) for r in cands}
    turn = (sk.get("line") or {}).get("turn")
    tiers = (
        [r for r in cands if fam[r["id"]] == sk.get("family") and r["meta"]["turn"] == turn],
        [r for r in cands if fam[r["id"]] == sk.get("family")],
        cands,
    )
    pool = next(t for t in tiers if t)
    return random.Random(f"{seed}:{PROBE_BUILD_STAGE}:{sk['id']}").choice(pool)


def pair_rows(
    skeletons: list[dict], familiar: dict, unseen: dict, *, seed, procs, taken, **kw
) -> tuple[list[list[dict]], Counter]:
    """뼈대 + 두 쪽 말투({뼈대 id: {output, cards}}) → ([[익숙한 줄, 처음 보는 줄]], 이유별 뺀 짝 수)(모듈 독스트링 짝).
    kw는 examples.build에 그대로(app_db·source_db·clinic·jobs)"""
    drops: Counter = Counter()
    ready, fam_cache, uns_cache, said = [], {}, {}, {}
    for sk in skeletons:
        f, u = first_variant(familiar.get(sk["id"])), first_variant(unseen.get(sk["id"]))
        if f is None or u is None:
            drops["익숙한 쪽 통과 변형 없음" if f is None else "처음 보는 쪽 통과 변형 없음"] += 1
            continue
        fu = [t["user"].strip() for t in f["turns"]]
        uu = [t["user"].strip() for t in u["turns"]]
        if len(uu) != len(fu) or any("\n" in x for x in uu):
            drops["처음 보는 쪽 말 모양"] += 1
            continue
        cards = familiar[sk["id"]]["cards"]
        fam_cache[sk["id"]] = {"output": {"variants": [f]}, "cards": cards}
        turns = [{"user": x, "reply": t["reply"]} for x, t in zip(uu, f["turns"], strict=True)]
        uns_cache[sk["id"]] = {"output": {"variants": [{"turns": turns}]}, "cards": cards}
        said[sk["id"]] = (fu, uu)
        ready.append(sk)
    if not ready:
        return [], drops
    common = {"seed": seed, "simple": True, "apart": set(), "taken": taken, **kw}
    fam_out = examples.build(ready, fam_cache, **common)
    uns_out = examples.build(ready, uns_cache, **common)
    fam_rows: dict[str, list[dict]] = defaultdict(list)
    for g in fam_out["grpo"]["train"]:
        fam_rows[g["id"].split(":")[0].rsplit("-", 1)[0]].append(g)
    twins = {g["id"]: g for g in uns_out["grpo"]["train"]}
    pairs = []
    for sk in ready:
        if not fam_rows.get(sk["id"]):
            drops["익숙한 쪽 빌드에서 빠짐"] += 1
            continue
        row = _choose(sk, fam_rows[sk["id"]], seed, procs)
        if row is None:
            drops["고를 줄 없음(앞 호출 ask_records)"] += 1
            continue
        try:
            swapped = swap_users(row, *said[sk["id"]])
        except ValueError as e:
            drops[f"처음 보는 쪽 {e}"] += 1
            continue
        if why := _twin_problem(row, swapped, twins.get(row["id"]), procs):
            drops[why] += 1
            continue
        kind = kinds.pick_kind(row, procs)
        meta = {
            "pair": sk["id"],
            "family": family(kind),
            "kind": kind,
            "cluster": cluster_of(sk),
            "must": _must_words(sk, row["meta"]["turn"]),
        }
        n = row["id"].rsplit(":", 1)[1]
        pairs.append(
            [
                {
                    **r,
                    "id": f"{sk['id']}-{side[0]}:{n}",
                    "meta": {**r["meta"], **meta, "side": side},
                }
                for r, side in ((row, "familiar"), (swapped, "unseen"))
            ]
        )
    return pairs, drops


# ── 블라인드 검사·크기·자르기 ───────────────────────────────


def ctx_rows(pairs: list[list[dict]]) -> list[dict]:
    """ctx_check가 읽는 꼴 — 짝 열쇠 pair·쪽 side를 줄 밖으로"""
    return [{**r, "pair": r["meta"]["pair"], "side": r["meta"]["side"]} for p in pairs for r in p]


def pair_hash(pair: list[dict]) -> str:
    """짝이 검사에서 보인 글(ctx_check.dialogs의 두 쪽 turns·gold)의 sha256 — 도구 결과의 실행 시각처럼 검사에 보이지
    않는 것은 들지 않는다"""
    shown = [[d["turns"], d["gold"]] for d in cc.dialogs(ctx_rows([pair]))]
    return hashlib.sha256(
        json.dumps(shown, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def judged_path(private: Path) -> Path:
    """check-export가 낸 짝마다 {hash: 보인 글의 sha256, round: 낸 때 판정 기록의 마지막 회차}(시험지 말 대신 해시만,
    data/r6)"""
    return private / f"{PROBE_SET}.judged.json"


def check_export(pairs: list[list[dict]], root: Path, private: Path, seed) -> list[Path]:
    """블라인드 검사 조각(ctx_check.export blind — 두 쪽 섞음, 쪽·짝 표시 없음, 지도는 private에만). 낸 짝의 보인 글
    해시와 낸 때의 마지막 판정 회차를 judged_path에 더한다(다시 낸 짝은 새 해시·회차로 — 옛 회차 판정은 쓰지 않는다)"""
    paths = cc.export(PROBE_SET, ctx_rows(pairs), root, seed, blind=True, private=private)
    path = judged_path(private)
    judged = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    last = max(cc.last_round(root, PROBE_SET, private).values(), default=0)
    judged |= {p[0]["meta"]["pair"]: {"hash": pair_hash(p), "round": last} for p in pairs}
    path.write_text(json.dumps(judged, ensure_ascii=False, indent=1), encoding="utf-8")
    return paths


def after_check(
    pairs: list[list[dict]], root: Path = r6.LLM_ROOT, private: Path = R6
) -> tuple[list[list[dict]], list[str], list[str]]:
    """(남는 짝, 판정이 없는 짝 id, 판정받은 글과 지금 글이 달라 뺀 짝 id). 남는 짝 = 마지막으로 낸 뒤 회차의 판정이
    있고 판정받은 글 그대로이며 한쪽도 걸리지 않은 짝(걸린 짝은 짝째 — ctx_check.dropped, 다시 채우지 않음)"""
    seen, gone = cc.last_round(root, PROBE_SET, private), cc.dropped(root, PROBE_SET, private)
    path = judged_path(private)
    judged = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    kept, missing, changed = [], [], []
    for p in pairs:
        pid = p[0]["meta"]["pair"]
        mark = judged.get(pid)
        if (
            not isinstance(mark, dict) or seen.get(pid, 0) <= mark["round"]
        ):  # 옛 모양(해시 글)은 판정 없음
            missing.append(pid)
        elif judged[pid]["hash"] != pair_hash(p):
            changed.append(pid)
        elif pid not in gone:
            kept.append(p)
    return kept, sorted(missing), sorted(changed)


def plan_quotas(fill: dict[str, int]) -> dict[str, int]:
    """크기 규칙(size_rule)의 갈래별 몫 — 합이 size_rule(fill). 1,500을 다 채우면 그 몫, 아니면 1,200 몫에서 갈래마다 채운
    만큼, 모자란 수는 F1·F5가 1,200 몫 비율(최대 나머지)로 나눠 받고 한쪽이 여유가 없으면 다른 쪽이 받는다(§6.4)"""
    full = quotas(PROBE_TARGET)
    if all(fill.get(f, 0) >= q for f, q in full.items()):
        return full
    base = quotas(PROBE_FLOOR)
    out = {f: min(q, fill.get(f, 0)) for f, q in base.items()}
    short = sum(base[f] - out[f] for f in base)
    room = {f: max(0, fill.get(f, 0) - out[f]) for f in SHARE_FAMILIES}
    share = sum(base[f] for f in SHARE_FAMILIES)
    want = largest_remainder({f: base[f] * short / share for f in SHARE_FAMILIES}, short)
    give = {f: min(want[f], room[f]) for f in SHARE_FAMILIES}
    left = short - sum(give.values())
    for f in SHARE_FAMILIES:
        more = min(left, room[f] - give[f])
        give[f] += more
        left -= more
    return {f: q + give.get(f, 0) for f, q in out.items()}


def skeleton_fill(skeletons: list[dict]) -> dict[str, int]:
    """뽑은 뼈대의 갈래별 채움 수(뼈대의 고른 줄 갈래 — lines() 어림, 말투 작업 전)"""
    fill = Counter(s["family"] for s in skeletons)
    return {f: fill[f] for f in FAMILY_QUOTA_1200}


def size_plan(skeletons: list[dict]) -> tuple[int, dict[str, int]]:
    """크기 규칙(§6.2·§6.4) — 말투 작업 전 뼈대 채움 수로만 정한 (문항 수, 갈래별 몫). 빌드한 줄은 보지 않는다"""
    fill = skeleton_fill(skeletons)
    return size_rule(fill), plan_quotas(fill)


def finish(
    skeletons: list[dict], kept: list[list[dict]], seed
) -> tuple[int, dict[str, int], list[list[dict]]]:
    """(크기, 몫, 자른 짝) — 크기·몫은 뼈대 채움 수(size_plan), 자르기는 검사를 지나 남은 짝의 빌드한 줄 갈래로(trim).
    줄 갈래가 몫에 못 미치면 그 갈래는 있는 만큼"""
    size, q = size_plan(skeletons)
    return size, q, trim(kept, q, seed)


def trim(pairs: list[list[dict]], quotas: dict[str, int], seed) -> list[list[dict]]:
    """갈래 몫(FAMILY_QUOTA_1200 차례)만큼 남긴다 — 갈래 안에서는 표본 층(meta kind)을 돌아가며 하나씩(층 차례와 층 안
    차례는 PROBE_TRIM_STAGE 난수), 다 쓴 층은 건너뛴다. 몫 없는 갈래는 0. 결과는 짝 id 차례"""
    rng = random.Random(f"{seed}:{PROBE_TRIM_STAGE}")
    by: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for p in sorted(pairs, key=lambda p: p[0]["meta"]["pair"]):
        by[p[0]["meta"]["family"]][p[0]["meta"]["kind"]].append(p)
    out = []
    for f in FAMILY_QUOTA_1200:
        strata = sorted(by[f])
        rng.shuffle(strata)
        for k in strata:
            rng.shuffle(by[f][k])
        want, got = quotas.get(f, 0), []
        while len(got) < want and any(by[f][k] for k in strata):
            for k in strata:
                if len(got) < want and by[f][k]:
                    got.append(by[f][k].pop())
        out += got
    return sorted(out, key=lambda p: p[0]["meta"]["pair"])


# ── 낯섦·조작 확인(§6.3) ─────────────────────────────────────


def _must_re(words) -> re.Pattern | None:
    """must 값을 낱말째 찾는 정규식 — 앞에 한글·숫자가 붙지 않고, 숫자로 끝나면 뒤에도 숫자가 붙지 않는다(phrasing.said와
    같은 경계 — "2"가 "12월"의 2를 지우지 않는다). 뒤에 붙는 조사는 된다. 긴 것부터"""
    words = sorted({w for w in words if w}, key=lambda w: (-len(w), w))
    if not words:
        return None
    alt = "|".join(re.escape(w) + (r"(?!\d)" if w[-1].isdigit() else "") for w in words)
    return re.compile(f"(?<![가-힣0-9])(?:{alt})")


def _grams(text: str, drop: re.Pattern | None) -> tuple[list[tuple], list[str]]:
    """must 값을 지운 글의 (낱말 두 개 묶음, 낱말) — 묶음은 줄(턴)을 넘지 않는다"""
    if drop is not None:
        text = drop.sub(" ", text)
    lines = [line.split() for line in text.splitlines()]
    return [tuple(ws[i : i + 2]) for ws in lines for i in range(len(ws) - 1)], [
        w for ws in lines for w in ws
    ]


def novelty(texts: list[str], ref: list[str], must: list[list[str]]) -> list[float]:
    """글마다 낯섦 — 낱말 두 개 묶음 중 비교 글(ref)에 한 번도 없는 비율. 글은 그 글의 must 값(must[i])만 낱말째
    지우고, 비교 글은 모든 must 값을 지운다 — 이름·날짜·시술이 달라 낯설게 세지 않게. 지운 뒤 묶음이 없고 낱말만 하나면
    비교 글의 낱말과 견주고(묶음과 견주어 늘 1이 되지 않게), 낱말도 없으면 0"""
    union = _must_re(w for ws in must for w in ws)
    pairs, words = set(), set()
    for t in ref:
        ps, ws = _grams(t, union)
        pairs.update(ps)
        words.update(ws)
    out = []
    for t, own in zip(texts, must, strict=True):
        ps, ws = _grams(t, _must_re(own))
        if ps:
            out.append(sum(p not in pairs for p in ps) / len(ps))
        else:
            out.append(sum(w not in words for w in ws) / len(ws) if ws else 0.0)
    return out


def manip_check(rows: list[dict], sft_texts: list[str], pool_texts: list[str]) -> dict:
    """조작 확인(§6.3) — {sft: 6차 SFT 기준 처음 보는 쪽 − 익숙한 쪽 낯섦 중앙값, pool: 묶음 기준 같은 차, pool_self:
    묶음 직원 말 자체의 6차 SFT 대비 낯섦 중앙값(보고용, 판정 아님), ok: 두 차가 각 하한 이상}"""
    texts = ["\n".join(audit.staff_texts(r)) for r in rows]
    must = [r["meta"]["must"] for r in rows]
    sides = [r["meta"]["side"] for r in rows]

    def gap(ref: list[str]) -> float:
        nv = novelty(texts, ref, must)
        med = {
            s: statistics.median([n for n, x in zip(nv, sides, strict=True) if x == s])
            for s in SIDES
        }
        return med["unseen"] - med["familiar"]

    union = sorted({w for m in must for w in m})
    self_ = novelty(pool_texts, sft_texts, [union] * len(pool_texts)) if pool_texts else []
    sft, pool = gap(sft_texts), gap(pool_texts)
    return {
        "sft": sft,
        "pool": pool,
        "pool_self": statistics.median(self_) if self_ else None,
        "ok": sft >= MANIP_SFT_MIN and pool >= MANIP_POOL_MIN,
    }


def _texts(path: Path) -> list[str]:
    """줄 파일의 서로 다른 직원 말"""
    if not path.exists():
        return []
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return sorted({t for r in rows for t in audit.staff_texts(r)})


# ── 기록·봉인 ──────────────────────────────────────────────


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_record(folder: Path = R6) -> None:
    """build 기록 — 시험지와 그때의 비교 줄 파일(SEAL_REF_FILES — 6차 SFT·검증 줄·묶음, 없으면 None) sha256"""
    refs = {n: _sha(folder / n) if (folder / n).exists() else None for n in SEAL_REF_FILES}
    rec = {"probe": _sha(folder / PROBE.name), "refs": refs}
    (folder / PROBE_RECORD_NAME).write_text(json.dumps(rec) + "\n", encoding="utf-8")


def _stale_refs(folder: Path, rec: dict) -> list[str]:
    """build 기록과 sha256이 다르거나 없는 비교 줄 파일(SEAL_REF_FILES)"""
    return [
        n
        for n in SEAL_REF_FILES
        if (want := rec["refs"].get(n)) is None
        or not (folder / n).exists()
        or _sha(folder / n) != want
    ]


RESEAL = "audit --probe → probe build → probe manip → probe seal 다시"  # 봉인 뒤 비교 글이 바뀌면 도는 차례


def seal_problem(folder: Path = R6) -> str | None:
    """고르기(grpo_pick --data r6) 앞 확인 — 봉인(probe.sha256)이 build 기록의 시험지와 같고 비교 줄 파일(6차 SFT·
    묶음·검증 줄)·시험지가 기록 그대로면 None. C′를 늘려(§3.2) pool·hold가 바뀌었거나 봉인이 없으면 다시 돌 차례를 낸다 —
    시험지 ↔ 새 C′ 문장 격리와 낯섦 ②를 새 묶음으로 다시 본다(§6.3·§6.5)"""
    path, sealed = folder / PROBE_RECORD_NAME, folder / PROBE_SEAL_NAME
    if not path.exists() or not sealed.exists():
        return f"시험지 봉인 없음 — {RESEAL}"
    rec = json.loads(path.read_text(encoding="utf-8"))
    if sealed.read_text(encoding="utf-8").split()[0] != rec["probe"]:
        return f"봉인이 build 기록의 시험지와 다르다 — {RESEAL}"
    probe = folder / PROBE.name
    if not probe.exists() or _sha(probe) != rec["probe"]:
        return f"봉인 뒤 시험지(probe.jsonl)가 바뀜 — {RESEAL}"
    if stale := _stale_refs(folder, rec):
        return f"봉인 뒤 비교 줄 파일이 바뀜 {stale} — {RESEAL}"
    return None


def seal(folder: Path = R6, audit_ok=None) -> str:
    """시험지 봉인 — build 기록과 지금 비교 줄 파일 전부·시험지 sha256이 같고 audit --probe가 통과할 때만(§6.5 — 실패면
    시험지를 쓰지 않는다) probe.sha256을 쓰고 시험지 sha256을 돌려준다. 아니면 ValueError(6차 SFT·묶음 글 확정 뒤 build를
    다시 — 낯섦·문장 비교 글이 바뀌었다). audit_ok None이면 audit.probe_main()을 돌린다"""
    path = folder / PROBE_RECORD_NAME
    if not path.exists():
        raise ValueError("probe build 기록 없음 — build 먼저")
    rec = json.loads(path.read_text(encoding="utf-8"))
    if stale := _stale_refs(folder, rec):
        raise ValueError(
            f"비교 줄 파일 {stale[0]}이 build 때와 다르거나 없다 — 6차 SFT·묶음 확정 뒤 probe build 다시"
        )
    probe = folder / PROBE.name
    if not probe.exists() or _sha(probe) != rec["probe"]:
        raise ValueError("시험지(probe.jsonl)가 build 뒤 바뀌었다 — probe build 다시")
    if not (audit_ok or (lambda: audit.probe_main() == 0))():
        raise ValueError("audit --probe 실패 — 시험지를 쓰지 않는다(4B RL 설계 §6.5)")
    (folder / PROBE_SEAL_NAME).write_text(f"{rec['probe']}  {PROBE.name}\n", encoding="utf-8")
    return rec["probe"]


# ── CLI ─────────────────────────────────────────────────────


def skeletons_cmd(jobs: int = 1) -> int:
    from generator.paths import output_paths

    hold = holdout_patients(part="probe")
    if not hold:
        print(
            "시험지 환자가 없습니다 — 먼저 사람 단계 H1(assistant_reserve holdout)을 하세요(4B RL 설계 §6.5)"
        )
        return 2
    paths, clinic = output_paths(), load_clinic()
    conn = sks.gold_conn(paths["source"], paths["app"])
    rejects, errors = Counter(), []
    try:
        rows = make_skeletons(conn, clinic, sks.taken_keys(), _seed(), probe=hold, rejects=rejects)
        built = {
            s["id"]: s
            for s in sks.build_skeletons(conn, clinic, rows, errors, jobs=jobs, paths=paths)
        }
    finally:
        conn.close()
    new = [
        s | {"split": "probe", "turns": built[s["id"]]["turns"]} for s in rows if s["id"] in built
    ]
    keep = [s for s in new if inside_months(s) and not scenario_keys(s)["patient"] - hold]
    out_of = len(new) - len(keep)
    r6.write_skeletons(keep, PROBE_SKELETONS)
    fill = Counter(s["family"] for s in keep)
    print(
        f"시험지 뼈대 {len(keep)}개(뽑은 수 {len(rows)}, 정답 계산 탈락 {len(errors)}, 달·환자 밖 {out_of}) → {PROBE_SKELETONS}"
    )
    print(f"회복 호출 자리 없음(said_proc) 뼈대 {recovery_misses(keep)}")
    print("갈래별 채움:", {f: fill[f] for f in FAMILY_QUOTA_1200}, "· 목표 뼈대:", need())
    print(f"크기 규칙 → 처음 보는 말투 {size_rule(fill)}문항")
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common(12)))
    return 0


def _write_pairs(path: Path, pairs: list[list[dict]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for p in pairs for r in p),
        encoding="utf-8",
    )


def _read_pairs(path: Path) -> list[list[dict]]:
    by: dict[str, list[dict]] = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            by[r["meta"]["pair"]].append(r)
    return [by[k] for k in sorted(by)]


def _base_inputs(jobs: int) -> tuple[list[dict], dict[str, dict], set[str]]:
    """시험지 뼈대 → (1차 잡기 입력, 뼈대 id → 뼈대, 시험지 환자)"""
    from generator.paths import output_paths

    hold = holdout_patients(part="probe")
    skels = _read(PROBE_SKELETONS)
    p, clinic = output_paths(), load_clinic()
    conn = phrasing.gold_conn(p["source"], p["app"])
    try:
        inputs, errors = phrasing.job_inputs(
            skels,
            conn,
            clinic,
            app_db=p["app"],
            source_db=p["source"],
            jobs=jobs,
            taken=probe_avoid(hold),
        )
    finally:
        conn.close()
    if errors:
        print(f"1차 잡기 실패 {len(errors)}: {errors[:3]}")
    return inputs, {s["id"]: s for s in skels}, hold


def _ready() -> str | None:
    if not holdout_patients(part="probe"):
        return "시험지 환자가 없습니다 — 먼저 사람 단계 H1(assistant_reserve holdout)을 하세요(4B RL 설계 §6.5)"
    if not PROBE_SKELETONS.exists():
        return f"시험지 뼈대 없음: {PROBE_SKELETONS} — probe skeletons 먼저"
    return None


def export_cmd(side: str, jobs: int) -> int:
    inputs, by_id, _hold = _base_inputs(jobs)
    mine = [side_input(by_id[x["item"]], x, side) for x in inputs]
    r = phrasing.export(mine, SIDE_ROOT[side], SIDE_PROMPT[side].read_text(encoding="utf-8"))
    print(f"{side} 작업 {r['jobs']}건(캐시 {r['cached']}, 시도 다 씀 {len(r['exhausted'])})")
    return 1 if r["exhausted"] else 0


def build_cmd(jobs: int) -> int:
    """후보 짝 → PROBE_PAIRS, 블라인드 판정이 모두 있으면 → 자르기 → PROBE·기록(모듈 독스트링)"""
    from generator.paths import output_paths

    inputs, by_id, hold = _base_inputs(jobs)
    entries = {
        side: side_entries([side_input(by_id[x["item"]], x, side) for x in inputs], side)
        for side in SIDES
    }
    paths, clinic, seed = output_paths(), load_clinic(), _seed()
    conn = sks.gold_conn(paths["source"], paths["app"])
    try:
        procs = audit.proc_words(conn)
        names = {r[0]: r[1] for r in conn.execute("SELECT chart_no, name FROM emr_patients")}
    finally:
        conn.close()
    kw = {"app_db": paths["app"], "source_db": paths["source"], "clinic": clinic, "jobs": jobs}
    skels = [by_id[x["item"]] for x in inputs]
    pairs, drops = pair_rows(
        skels,
        entries["familiar"],
        entries["unseen"],
        seed=seed,
        procs=procs,
        taken=probe_avoid(hold),
        **kw,
    )
    refs, phrases, missing = audit.probe_inputs(R6)
    others, memo, clean = audit.other_names(names, hold), {}, []
    for p in pairs:
        if any(audit.probe_row_problems(r, refs, phrases, hold, others, memo) for r in p):
            drops["audit --probe 줄 검사"] += 1
        else:
            clean.append(p)
    _write_pairs(PROBE_PAIRS, clean)
    print(f"후보 짝 {len(clean)}(뼈대 {len(by_id)}) → {PROBE_PAIRS}")
    print("뺀 짝:", dict(drops.most_common()))
    if missing:
        print(f"비교 줄 파일 없음 {missing} — 6차 SFT·묶음을 만든 뒤 build 다시(seal이 막는다)")
    kept, waiting, changed = after_check(clean)
    if changed:
        print(f"판정받은 글과 지금 글이 달라 뺀 짝 {len(changed)}: {changed[:5]}")
    if len(waiting) == len(clean):
        print(
            "다음: probe check-export → 블라인드 검사(다른 에이전트) → ctx_check import probe → probe build"
        )
        return 0
    if waiting:
        print(f"블라인드 판정 없는 짝 {len(waiting)}: {waiting[:5]} — probe check-export 다시")
        return 1
    size, q, final = finish(list(by_id.values()), kept, seed)
    fill = Counter(p[0]["meta"]["family"] for p in kept)
    _write_pairs(PROBE, final)
    write_record(R6)
    print(f"블라인드 검사 뒤 짝 {len(kept)} → 크기 규칙 {size}문항 → {PROBE}({len(final) * 2}줄)")
    for f in FAMILY_QUOTA_1200:
        print(
            f"  {f}: 남은 줄 {fill[f]} · 몫 {q[f]}{'  ← 몫 미달(있는 만큼)' if fill[f] < q[f] else ''}"
        )
    if (R6 / "sft_train.jsonl").exists() and pool6_rows().exists():
        print(
            "조작 확인:",
            manip_check(
                [r for p in final for r in p], _texts(R6 / "sft_train.jsonl"), _texts(pool6_rows())
            ),
        )
    print("다음: audit --probe → (6차 SFT 확정 뒤) probe seal")
    return 0


def pool6_rows() -> Path:
    """문제 묶음 줄(C′ + C, 늘렸으면 늘린 것까지 — pool6.POOL6)"""
    from evaluation.finetune.tools import pool6

    return pool6.POOL6


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("skeletons")
    sp.add_argument("--jobs", type=int, default=1)
    sp = sub.add_parser("build")
    sp.add_argument("--jobs", type=int, default=workers.default_jobs())
    sp = sub.add_parser("export")
    sp.add_argument("side", choices=SIDES)
    sp.add_argument("--jobs", type=int, default=workers.default_jobs())
    sp = sub.add_parser("split")
    sp.add_argument("side", choices=SIDES)
    sp.add_argument("--size", type=int, default=phrasing.CHUNK_SIZE)
    sp = sub.add_parser("check")
    sp.add_argument("side", choices=SIDES)
    sp.add_argument("file", type=Path)
    sp = sub.add_parser("import")
    sp.add_argument("side", choices=SIDES)
    for name in ("check-export", "manip", "seal"):
        sub.add_parser(name)
    args = parser.parse_args(argv)
    if args.cmd == "skeletons":
        return skeletons_cmd(args.jobs)
    if args.cmd == "split":
        for chunk in llm_jobs.split_jobs(phrasing.paths(SIDE_ROOT[args.side]), args.size):
            print(chunk.relative_to(ROOT))
        return 0
    if args.cmd == "check":
        bad = phrasing.check(SIDE_ROOT[args.side], args.file, sks.dev_test_texts())
        for key, errors in bad.items():
            print(f"{key}: {'; '.join(errors)}")
        if args.side == "unseen" and (why := source_problem(_sources_of(args.file))):
            print(why)
            return 1
        print(f"실패 {len(bad)}건" if bad else "전부 통과")
        return 1 if bad else 0
    if args.cmd == "import":
        return import_side(args.side)
    if args.cmd == "seal":
        try:
            print(f"봉인 {seal()} → {R6 / PROBE_SEAL_NAME}")
        except ValueError as e:
            print(e)
            return 1
        return 0
    if args.cmd == "manip":
        if not PROBE.exists():
            print(f"시험지 없음: {PROBE} — probe build 먼저")
            return 1
        rows = [json.loads(x) for x in PROBE.read_text(encoding="utf-8").splitlines() if x.strip()]
        got = manip_check(rows, _texts(R6 / "sft_train.jsonl"), _texts(pool6_rows()))
        print(got)
        if not got["ok"]:
            print("조작 확인 미달 — 시험지를 '말투가 다른 시험'으로 이름을 낮춰 보고한다(§6.3)")
        return 0 if got["ok"] else 1
    if why := _ready():
        print(why)
        return 2
    if args.cmd == "export":
        return export_cmd(args.side, args.jobs)
    if args.cmd == "check-export":
        if not PROBE_PAIRS.exists():
            print(f"후보 짝 없음: {PROBE_PAIRS} — probe build 먼저")
            return 1
        for p in check_export(_read_pairs(PROBE_PAIRS), r6.LLM_ROOT, R6, _seed()):
            print(p)
        return 0
    return build_cmd(args.jobs)


def prompt_dev_phrases(prompt: str, texts: list[str]) -> list[str]:
    """지시 글에 그대로 들어 있는 texts(dev·dev2 직원 말)의 절 — 이름·날짜·시술을 뺀 8자 이상 조각(grpo_pool.dev2_phrases
    방식, 공백 없앤 꼴). 빈 목록이면 지시에 dev 문장의 절이 없다(§6.3)"""
    procs = (*(p["name"] for p in PROCEDURES), *sks.PROC_AMBIGUOUS, *sks.PROC_UNKNOWN)
    phrases = grpo_pool.dev2_phrases(texts, procs)
    flat = "".join(prompt.split())
    return sorted(p for p in phrases if p in flat)


if __name__ == "__main__":
    sys.exit(main())

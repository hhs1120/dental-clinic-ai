"""6차 SFT 뼈대 — 시험 전용 달 닿음·학습 전 4B 0점 층·보강 대상과 다시 채움·보강 뼈대(4B RL 설계 §2.2·§2.3).

달 닿음 판정은 generator/verify/assistant_scenarios.py의 `touches_probe_months` 하나를 부른다.
5차 산출물(skeletons.json·llm/cache.jsonl·줄 파일)은 읽기만 하고 고치지 않는다 — 6차 뼈대는 data/r6/에 따로.

- 다시 채움(§2.2): 시험 전용 달에 닿는 5차 뼈대마다 같은 갈래(branch — 유형 + 정렬한 꼬리표)를 그 달 밖 기준일로
  SFT6_REFILL_STAGE 난수로 하나씩. 갈래를 낸 생성기 자리(유형, 정해 둔 갈래)는 뼈대에 남아 있지 않아 꼬리표로 후보
  자리를 좁혀(branch_slots) 뽑고 갈래가 같은 것만 남긴다. 다시 뽑기에 실패한 자리는 수만 센다
- 보강(§2.3): 보강 대상 층마다 그 층의 5차 줄을 낸 (갈래, 뼈대 턴 종류)(fix_sources)에서 SFT6_FIX_STAGE 난수로 뼈대를
  덧붙인다 — 갈래가 같고 그 턴 종류(kinds.turn_kind)를 가진 것만 남기고, 뼈대 하나가 그 층에 내던 줄 수만큼 센다.
  재생성은 FIX_ROUNDS번까지(넘으면 멈추고 사람에게)
- 피할 환자(§9.1): 6차 단계는 stage_avoid(5차 격리 키 + holdout 환자)를 쓴다. 5차 단계의 피할 집합은 그대로
- id r6-NNN(다시 채움 먼저, 보강이 잇는다), 출처 칸 refill(5차 뼈대 id)·fix(층)·slot(생성기 자리)
- 6차 SFT 줄(build, §2.1·§2.4): 5차 줄은 5차 빌드 결과 파일에서 줄을 걸러 가져온다(글자 그대로 — 시험 전용 달에 닿는
  뼈대와 문맥 검사에 걸린 변형의 줄만 뺀다). r6 뼈대와 다시 채운 5차 변형은 examples.build(apart — 뼈대마다 따로
  만든 난수, 전체 집합 줄이기 없음)로 따로 빌드해 붙인다(r6는 stage_avoid, 5차 변형은 5차 피할 집합 그대로). 말투는
  r6 캐시(llm/r6/cache.jsonl)·5차 캐시(읽기만)에 ctx_check 덮어쓰기 캐시를 얹는다. 그 뒤 train에 흔한 층 상한
  SFT6_CAP(audit_kept → cap_rows), audit 하한 칸이 모자라면(audit.shortfall) 한 번 되살린다(restore). 그래도
  모자라면 파일은 쓰고 실패(exit 1)로 알린다 — 올리기 전 관문은 `audit --data r6`

  python -m evaluation.finetune.tools.round6 skeletons [--round 1|2]   # data/r6/skeletons_r6.json + 수
  python -m evaluation.finetune.tools.round6 skeletons --round 3 --targeted  # 표적 보강(사람이 허락한 3회차)
  python -m evaluation.finetune.tools.round6 export|split|import       # r6 뼈대 말투(phrasing과 같은 흐름, llm/r6/)
  python -m evaluation.finetune.tools.round6 build [--jobs N]          # data/r6/{sft,grpo}_{train,valid}.jsonl·coverage.json
  python -m evaluation.finetune.tools.round6 refill export|split|import # 문맥 검사에 걸린 변형 다시 채우기(llm/r6/refill/)
"""

import argparse
import itertools
import json
import math
import random
import sys
from collections import Counter, defaultdict
from functools import partial
from pathlib import Path

from evaluation.assistant_reserve import _seed, holdout_patients
from evaluation.finetune.tools import audit, examples, kinds, phrasing, simplify, workers
from evaluation.finetune.tools import skeletons as sks
from evaluation.finetune.tools.grpo_pick import TOP, signal
from generator.paths import ROOT, output_paths
from generator.verify.assistant_scenarios import PROBE_MONTHS, R6_DIR, touches_probe_months
from shared.clinic import load_clinic

__all__ = [
    "PROBE_MONTHS",
    "R6",
    "R6_SKELETONS",
    "branch",
    "branch_slots",
    "dev_kinds",
    "fix_skeletons",
    "fix_sources",
    "fix_targets",
    "refill_skeletons",
    "stage_avoid",
    "target_skeletons",
    "touches",
    "zero_kinds",
]

R6 = R6_DIR  # data/r6 — 커밋 안 함(verify check_r6_months가 같은 폴더를 읽는다)
R6_SKELETONS = R6 / "skeletons_r6.json"
# 보강 대상 층 → 채울 줄 수(skeletons가 쓰고 audit --data r6이 읽는다, §2.5)
BOOST_FILE = R6 / "boost.json"
LLM_ROOT = phrasing.LLM_DIR / "r6"  # r6 뼈대 말투 작업·캐시 — 5차 llm/cache.jsonl은 읽지 않는다
POOL_4B = Path(__file__).parent / "out" / "pick_pool_4b-base.jsonl"  # 학습 전 4B 결과(§2.3)
GRPO_TRAIN = Path(__file__).parent / "data" / "grpo_train.jsonl"  # 5차 줄(층·갈래를 읽는다)
SFT6_REFILL_STAGE = "tool_train_sft6_refill"  # 다시 채움 난수 단계(§2.2)
SFT6_FIX_STAGE = "tool_train_sft6_fix"  # 보강 난수 단계(§2.3) — 둘째 재생성은 뒤에 ":2"
FIX_ROUNDS = 2  # 보강 뼈대 재생성 상한(§2.3 — 넘으면 사람에게)
BOOST_ROW_CAP = 1131  # 보강 줄 합 상한(§2.3 — 85층을 다 채울 때)
SFT6_CAP = 300  # 흔한 층(kinds.pick_kind)마다 train 줄 상한(§2.1)
SFT6_CAP_STAGE = "tool_train_sft6_cap"  # 상한 안에서 남길 줄 고르는 난수 단계(§2.1 ②)
SFT6_VALID_STAGE = (
    "tool_train_valid_sft6"  # r6 뼈대끼리 분할(종류별 상한은 남은 5차 뼈대까지 합쳐 센다)
)
SFT6_SET = "sft6"  # 문맥 검사(ctx_check) 세트 이름(§2.4)
REFILL_ROOT = LLM_ROOT / "refill"  # 문맥 검사로 다시 채우는 말투 작업·캐시(§2.4)
CTX_ROWS = R6 / "ctx_sft6.jsonl"  # 문맥 검사(§2.4)에 넘기는 train + valid GRPO 줄
ROW_FILES = tuple(f"{k}_{s}.jsonl" for k in ("sft", "grpo") for s in ("train", "valid"))
# 뼈대 자리 하나에 MAX_TRIES의 이 배수까지 — 갈래·턴 종류가 맞는 것만 남겨 더 버린다
SLOT_TRIES = 4
# 표적 보강(§2.3 — 3회차, 사람이 허락한 층만): 일반 뽑기로 못 채운 첫 턴 예약 낱말 놓친 환자 조회 층. 5차
# book_word_look 갈래(skeletons.BOOK_WORD_LOOK)는 chip마다 문장 하나라 날만 다른 같은 plan밖에 못 낸다 — 이 표의 새 문장으로
# 같은 갈래·턴 종류의 한 턴 뼈대를 직접 만든다. 5차 표는 그대로(5차 재생성이 같게)
TARGET_ROUND = 3
SFT6_TARGET_STAGE = "tool_train_sft6_fix_targeted"
TARGET_SLOT = ("lookup", "book_word_look")
# (도구, 인자, 문장, keep 예약 낱말) — 날짜 말 없음, 예약 낱말(kinds.BOOK_RE)이 들어 의도가 book_nodate, 정답은 그 chip
# 놓친 환자 조회 하나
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
            ),
        ),
        (
            "open_plan",
            (
                ("치료 계획은 세웠는데 다음 예약 안 잡아 두신 분들 보여 줘", "잡아"),
                ("치료 중간에 끊기신 분들 예약 다시 잡아 드리게 명단 줘", "잡아"),
                ("계획 잡아 놓은 치료 마무리 안 하신 환자 누구야?", "잡아"),
                ("치료 남았는데 예약 안 걸어 두신 분들 뽑아 줘", "걸어"),
                ("진행하던 치료 두고 발길 끊으신 분들 다시 잡아 드려야겠어, 누구야?", "잡아"),
                ("견적까지 올려 드렸는데 치료 시작 안 하신 분들 누구야?", "올려"),
                ("치료 하다 만 분들 다음 회차 잡아 드려야 하는데 목록 보여 줘", "잡아"),
                ("남은 치료 예약 넣어 드려야 할 분들 추려 줘", "넣어"),
                ("치료 계획 다 못 끝내고 안 오시는 분들 다시 잡아 볼게, 명단 줘", "잡아"),
            ),
        ),
        (
            "other_clinic",
            (
                ("다른 데로 가신 것 같은 분들 다시 잡아 보게 명단 줘", "잡아"),
                ("타 치과 다니시는 것 같은 분들한테 연락 넣어 보려고, 누구야?", "넣어"),
                ("딴 병원으로 가신 듯한 환자들 다시 잡아 드릴 수 있게 뽑아 줘", "잡아"),
                ("요즘 다른 치과 가시는 분들 전화 넣어 볼 명단 보여 줘", "넣어"),
                ("다른 치과로 빠지신 분들 다시 예약 걸어 볼까 하는데 누구 있어?", "걸어"),
                ("타원 가신 것 같은 환자 연락 넣어야 하니까 목록 좀 줘", "넣어"),
                ("다른 곳에서 치료받으시는 분들 다시 잡아 와야겠어, 명단 뽑아 줘", "잡아"),
                ("우리 말고 다른 치과 다니는 걸로 보이는 분들 전화 넣어 볼게, 누구야?", "넣어"),
                ("다른 병원으로 넘어가신 분들 예약 다시 잡아 드리게 보여 줘", "잡아"),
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
                ("반년 검진 다시 잡아 드려야 할 환자 추려 줘", "잡아"),
                ("정기 체크 시기 된 분들 예약 잡아 드리게 목록 좀", "잡아"),
                ("꾸준히 오셔야 하는데 끊기신 분들 다시 잡아 드리자, 누구야?", "잡아"),
                ("리콜 전화 넣어야 할 환자들 보여 줘", "넣어"),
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
                ("올해 스케일링 안 오신 분들 예약 잡아 볼 명단 좀", "잡아"),
                ("스케일링 받으실 차례인데 예약 없는 분들, 잡아 드리게 보여 줘", "잡아"),
                ("보험 스케일링 안 쓰고 지나가실 분들 미리 넣어 드리자, 명단 줘", "넣어"),
            ),
        ),
    )
    for text, word in rows
)


def touches(sk: dict, months: tuple[str, ...] = PROBE_MONTHS) -> bool:
    """뼈대가 시험 전용 달에 닿는가 — 판정은 verify의 touches_probe_months 한 벌(§2.2)"""
    return touches_probe_months(sk, months)


def zero_kinds(pred_path: Path) -> set[str]:
    """학습 전 4B 0점 층(§2.3) — 층의 모든 줄이 GRPO 신호 zero·flat이고 탐욕도 만점(TOP) 미만.
    탐욕만 맞힌 줄이 하나라도 있으면 0점 층이 아니다(저장된 4B 파일에서 130층)"""
    by: dict[str, list[dict]] = defaultdict(list)
    for line in pred_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            p = json.loads(line)
            by[p["kind"]].append(p)
    return {
        k
        for k, ps in by.items()
        if all(signal(p) in ("zero", "flat") and p["reward"] < TOP for p in ps)
    }


def dev_kinds(rows: list[dict], dev: dict[str, str], procs: tuple[str, ...] = ()) -> set[str]:
    """dev·dev2 첫 호출 입력(audit.dev_inputs()|dev2_inputs())과 같은 상황(audit.DEV_KEYS)을 내는
    5차 줄의 층(kinds.pick_kind) 집합 — audit.check_dev_shapes와 같은 비교, DEV2_GAPS 턴은 뺀다(§2.3). DEV_GAPS 모양
    (일계표 카드 등 — train 0줄)은 건너뛰지 않는다: 같은 상황을 내는 5차 줄이 없어 층이 생기지 않는다"""
    keys = {
        kinds.sit_key(kinds.situation(text, [], None, procs), audit.DEV_KEYS)
        for turn, text in dev.items()
        if turn not in audit.DEV2_GAPS
    }
    return {
        kinds.pick_kind(g, procs)
        for s, g in audit.situations(rows, procs)
        if s["prior"] == "-" and kinds.sit_key(s, audit.DEV_KEYS) in keys
    }


def fix_targets(
    zero: set[str], rows_by_kind: dict[str, int], dev_keys: set[str], gaps: set[str]
) -> dict[str, int]:
    """보강 대상 — 0점이면서 dev에 나오고(dev_keys) 알고 둔 빈틈(gaps)이 아니며 줄이 RARE_MAX 미만인
    층 → RARE_MAX까지 채울 줄 수(§2.3)"""
    return {
        k: kinds.RARE_MAX - rows_by_kind.get(k, 0)
        for k in sorted((zero & dev_keys) - gaps)
        if rows_by_kind.get(k, 0) < kinds.RARE_MAX
    }


# ── 6차 뼈대(§2.2·§2.3) ──────────────────────────────────────


def stage_avoid(taken: dict, holdout: set[str] | None = None) -> dict:
    """6차 단계의 격리 키 — taken_keys() 모양 그대로 patient에 holdout 환자를 더한다(§9.1). _Cx·_attempt·_isolation이
    받는 형. holdout None이면 assistant_reserve.holdout_patients()"""
    holdout = holdout_patients() if holdout is None else holdout
    return {**taken, "patient": taken["patient"] | holdout}


def branch(sk: dict) -> tuple[str, tuple[str, ...]]:
    """같은 갈래의 열쇠 — (유형, 정렬한 꼬리표). 꼬리표 없는 뼈대는 (유형, ())"""
    return sk["type"], tuple(sorted(sk.get("tags") or ()))


def _early_slots() -> list[tuple[str, str | None]]:
    """보강 2단계 앞(기본·균형·쓰기 거절·조회만 짝·보강) 뼈대를 낸 (유형, 갈래) 자리 — skeletons._slots·BALANCE·extra"""
    out = [(t, None) for t in sks.TYPES]
    out += [("refuse", "closed"), ("refuse", "write"), ("lookup", "claims_status")]
    out += [("booking", "pinned"), ("booking", "pair"), ("refuse", "closed_look")]
    out += [s for slots in sks.BALANCE.values() for s in slots]
    out += [("reference" if k == "ref_more" else "booking", k) for k in sks.FIX_SLOTS]
    return list(dict.fromkeys(out))


def branch_slots(type_: str, tags) -> list[tuple[str, str | None]]:
    """갈래(유형, 꼬리표)를 낼 수 있는 생성기 자리 — 보강 단계 꼬리표(FIX_TAGS)가 있으면 그 단계 자리 표의 같은 유형,
    없으면 보강 2단계 앞 자리의 같은 유형. 갈래 이름이 꼬리표에 든 자리(또는 꼬리표 + "_"로 시작)를 앞에"""
    tags = set(tags)
    stage = next((t for t in sorted(tags) if t in sks.FIX_TAGS), None)
    if stage is not None:
        found = [s for st, tag, slots in sks.FIX_STAGES if tag == stage for s in slots]
    else:
        found = _early_slots()
    cands = [s for s in found if s[0] == type_]

    def hinted(s) -> bool:
        return bool(s[1]) and (s[1] in tags or any(s[1].startswith(f"{t}_") for t in tags))

    return [s for s in cands if hinted(s)] + [s for s in cands if not hinted(s)]


class _Draw:
    """6차 단계 하나의 뽑기 재료 — 난수·기준일(시험 전용 달 밖)·격리 키·이미 있는 plan"""

    def __init__(self, conn, clinic, taken, seed, stage, months, texts, rejects, base):
        self.conn, self.clinic, self.texts, self.rejects = conn, clinic, texts, rejects
        self.rng = random.Random(f"{seed}:{stage}")
        # 격리 — 5차 키 + holdout 환자 + 시험 전용 달(기준일 창·정답 날·달 인자 모두 _isolation·base_dates가 본다)
        self.keys = {**taken, "month": set(taken["month"]) | set(months)}
        # 고르기 — 떼어 둔 환자(추가분 포함)도 고르지 않는다(보강 5단계부터와 같다)
        self.picks = {**self.keys, "patient": sks.avoid_patients(self.keys)}
        pool = sks.base_dates(conn, clinic, self.keys["day"] | self.keys["month"], 10**6, self.rng)
        self.days = itertools.cycle(pool) if pool else None
        self.procs = sks._procs(conn)
        self.seen = {sks.plan_key(s["plan"]) for s in base}

    def one(self, want, slots, ok=lambda got: True):
        """갈래 want(branch)인 뼈대 하나(id 없음) + 자리 — slots를 돌아가며 MAX_TRIES × SLOT_TRIES번까지, 없으면 None"""
        if self.days is None or not slots:
            return None
        for n in range(sks.MAX_TRIES * SLOT_TRIES):
            type_, forced = slots[n % len(slots)]
            cx = sks._Cx(self.conn, self.clinic, next(self.days), self.rng, self.picks, self.procs)
            cx.more = cx.extra = True
            got = sks._attempt(
                self.conn, cx, type_, forced, self.keys, self.texts, self.rejects, seen=self.seen
            )
            if not got:
                continue
            if branch(got) != want:
                self.rejects["다른 갈래"] += 1
                continue
            if not ok(got):
                self.rejects["다른 턴 종류"] += 1
                continue
            self.seen.add(sks.plan_key(got["plan"]))
            return got, forced
        return None


def _next_id(base) -> int:
    return 1 + sum(str(s["id"]).startswith("r6-") for s in base)


def refill_skeletons(
    old: list[dict],
    conn,
    clinic,
    taken: dict,
    seed: int,
    *,
    months: tuple[str, ...] = PROBE_MONTHS,
    texts: list[str] | None = None,
    rejects: Counter | None = None,
) -> list[dict]:
    """old(5차 뼈대) 중 시험 전용 달(months)에 닿는 것마다 같은 갈래 뼈대 하나(§2.2) — taken은 stage_avoid 키. 기준일·
    정답이 그 달 밖이고 old와 plan이 같지 않다. 못 뽑은 자리는 rejects["다시 채움 못 함"]에 센다. id r6-NNN"""
    texts = texts if texts is not None else sks.dev_test_texts()
    rejects = rejects if rejects is not None else Counter()
    draw = _Draw(conn, clinic, taken, seed, SFT6_REFILL_STAGE, months, texts, rejects, old)
    out = []
    for sk in old:
        if not touches(sk, months):
            continue
        got = draw.one(branch(sk), branch_slots(*branch(sk)))
        if got is None:
            rejects["다시 채움 못 함"] += 1
            continue
        got, forced = got
        out.append({"id": f"r6-{len(out) + 1:03d}", "refill": sk["id"], "slot": forced, **got})
    return out


def fix_sources(rows: list[dict], strata: set[str], procs: tuple[str, ...] = ()) -> dict:
    """보강 대상 층마다 그 층의 5차 줄(GRPO 줄 — meta)을 낸 (갈래, 뼈대 턴 종류) → {rows, skeletons}, 줄 많은 차례
    (§2.3 "그 층을 낸 갈래")"""
    by: dict[str, dict] = defaultdict(dict)
    for g in rows:
        k = kinds.pick_kind(g, procs)
        if k not in strata:
            continue
        key = (branch(g["meta"]), g["meta"]["turn_kind"])
        c = by[k].setdefault(key, {"rows": 0, "skeletons": set()})
        c["rows"] += 1
        c["skeletons"].add(audit._skeleton(g["id"]))
    return {
        k: [
            {"branch": b, "turn_kind": t, "rows": c["rows"], "skeletons": len(c["skeletons"])}
            for (b, t), c in sorted(v.items(), key=lambda kv: (-kv[1]["rows"], str(kv[0])))
        ]
        for k, v in sorted(by.items())
    }


def fix_skeletons(
    targets: dict[str, int],
    conn,
    clinic,
    taken: dict,
    seed: int,
    *,
    sources: dict,
    base: list[dict] = (),
    round_: int = 1,
    months: tuple[str, ...] = PROBE_MONTHS,
    texts: list[str] | None = None,
    rejects: Counter | None = None,
) -> list[dict]:
    """보강 뼈대(§2.3) — 층마다 targets 줄 수에 닿을 때까지 그 층의 출처(fix_sources) 차례로 같은 갈래이고 그 뼈대 턴
    종류를 가진 뼈대를 덧붙인다. 뼈대 하나는 출처 뼈대 하나가 그 층에 낸 평균 줄 수만큼 센다. 출처 하나가 막히면
    다음 출처로, 다 막히면 그 층의 모자란 줄 수를 rejects["보강 모자람(줄)"]에 센다. base(5차 + 다시 채움)와 plan이
    같지 않고 id는 base의 r6- 뒤를 잇는다. round_가 FIX_ROUNDS를 넘으면 멈춘다(사람에게)"""
    if not 1 <= round_ <= FIX_ROUNDS:
        raise ValueError(
            f"보강 뼈대 재생성은 {FIX_ROUNDS}번까지 — 더는 사람이 정한다(4B RL 설계 §2.3)"
        )
    texts = texts if texts is not None else sks.dev_test_texts()
    rejects = rejects if rejects is not None else Counter()
    stage = SFT6_FIX_STAGE if round_ == 1 else f"{SFT6_FIX_STAGE}:{round_}"
    draw = _Draw(conn, clinic, taken, seed, stage, months, texts, rejects, base)
    start, out = _next_id(base), []
    for kind, need in sorted(targets.items()):
        got_rows = 0.0
        for src in sources.get(kind, ()):
            rate = src["rows"] / max(src["skeletons"], 1)
            want, turn_kind = (src["branch"][0], tuple(src["branch"][1])), src["turn_kind"]
            slots = branch_slots(*want)

            def ok(got, turn_kind=turn_kind):
                return any(
                    kinds.turn_kind(got, k) == turn_kind for k in range(len(got["plan"]) - 2)
                )

            while got_rows < need:
                got = draw.one(want, slots, ok)
                if got is None:
                    break
                got, forced = got
                n = start + len(out)
                out.append(
                    {"id": f"r6-{n:03d}", "fix": kind, "fix_rows": rate, "slot": forced, **got}
                )
                got_rows += rate
            if got_rows >= need:
                break
        if got_rows < need:
            rejects["보강 모자람(줄)"] += math.ceil(need - got_rows)
    return out


def target_skeletons(
    targets: dict[str, int],
    conn,
    clinic,
    taken: dict,
    seed: int,
    *,
    sources: dict,
    base: list[dict] = (),
    months: tuple[str, ...] = PROBE_MONTHS,
    texts: list[str] | None = None,
    rejects: Counter | None = None,
) -> list[dict]:
    """표적 보강 뼈대(§2.3 — 3회차, TARGET_ROUND) — 층마다 targets 줄 수에 닿을 때까지 그 층 출처 중 TARGET_SLOT 갈래이고
    턴 종류가 같은 BOOK_WORD_LOOK3 문장을 차례로 한 턴 뼈대로(skeletons._attempt — 꼬리표·dev·test 닮음·정답·격리·같은
    plan 검사 그대로, 기준일만 SFT6_TARGET_STAGE 난수). 문장 하나는 뼈대 하나 — 기준일 MAX_TRIES개에 못 서면 다음 문장.
    셈·칸(fix·fix_rows·slot)·id 잇기·모자람 세기는 fix_skeletons와 같다"""
    texts = texts if texts is not None else sks.dev_test_texts()
    rejects = rejects if rejects is not None else Counter()
    draw = _Draw(conn, clinic, taken, seed, SFT6_TARGET_STAGE, months, texts, rejects, base)
    want_branch = (TARGET_SLOT[0], (sks.FIX12,))
    start, out = _next_id(base), []
    for kind, need in sorted(targets.items()):
        got_rows = 0.0
        for src in sources.get(kind, ()):
            if (src["branch"][0], tuple(src["branch"][1])) != want_branch or draw.days is None:
                continue
            rate = src["rows"] / max(src["skeletons"], 1)
            for entry in BOOK_WORD_LOOK3:
                if got_rows >= need:
                    break
                plan = sks.S(
                    "train", TARGET_SLOT[0], *(t for t, _m in sks.book_word_turns(*entry))
                )
                probe = {"tags": [sks.FIX12], "plan": plan}
                if kinds.turn_kind(probe, 0) != src["turn_kind"]:
                    continue
                for _ in range(sks.MAX_TRIES):
                    cx = sks._Cx(conn, clinic, next(draw.days), draw.rng, draw.picks, draw.procs)
                    cx.more = cx.extra = True
                    got = sks._attempt(
                        conn,
                        cx,
                        *TARGET_SLOT,
                        draw.keys,
                        texts,
                        rejects,
                        seen=draw.seen,
                        make=lambda _cx, _f, entry=entry: sks.book_word_turns(*entry),
                    )
                    if got or sks.plan_key(plan) in draw.seen:
                        break
                if not got:
                    rejects["표적 문장 못 씀"] += 1
                    continue
                draw.seen.add(sks.plan_key(got["plan"]))
                n = start + len(out)
                out.append(
                    {"id": f"r6-{n:03d}", "fix": kind, "fix_rows": rate, "slot": TARGET_SLOT[1]}
                    | got
                )
                got_rows += rate
            if got_rows >= need:
                break
        if got_rows < need:
            rejects["보강 모자람(줄)"] += math.ceil(need - got_rows)
    return out


def check_cap(targets: dict[str, int]) -> None:
    """보강 줄 합이 BOOST_ROW_CAP을 넘으면 멈춘다(§2.3)"""
    if sum(targets.values()) > BOOST_ROW_CAP:
        total = sum(targets.values())
        raise ValueError(f"보강 줄 합 {total} > 상한 {BOOST_ROW_CAP}(4B RL 설계 §2.3)")


def topup_targets(
    targets: dict[str, int], existing: list[dict], built: Counter | None = None
) -> dict[str, int]:
    """재생성(2회차) 몫 — 다 찬 층은 뺀다(§2.3 — 앞 회차 보강 뼈대·다시 채움은 그대로 두고 모자란 만큼만 덧붙인다).
    built(6차 빌드가 실제로 낸 train 줄 수, 층마다)가 있으면 RARE_MAX − 그 수(문맥 검사로 뺀 변형·빌드에서 버린 변형까지
    반영), 빌드 전에는 targets에서 이미 있는 보강 뼈대가 센 줄(fix_rows 어림)을 뺀 수(올림)"""
    if built is not None:
        return {k: kinds.RARE_MAX - built[k] for k in sorted(targets) if built[k] < kinds.RARE_MAX}
    got = Counter()
    for s in existing:
        if "fix" in s:
            got[s["fix"]] += s.get("fix_rows", 0)
    return {k: math.ceil(n - got[k]) for k, n in sorted(targets.items()) if n - got[k] > 0}


def topup_problem(path: Path, train: Path) -> str | None:
    """재생성(2회차부터)을 멈출 까닭 — 앞 회차 뼈대 파일이 없거나, 빌드 전인데 보강 뼈대에 fix_rows가 없음(낡은 파일 —
    topup_targets가 이미 있는 보강을 세지 못해 두 번 보강한다, §2.3)"""
    if not path.exists():
        return f"{path} 없음 — 먼저 `round6 skeletons --round 1`"
    if not train.exists() and any(
        "fix" in s and "fix_rows" not in s for s in json.loads(path.read_text(encoding="utf-8"))
    ):
        return (
            f"{path}의 보강 뼈대에 fix_rows 없음(낡은 파일) — 두 번 보강하지 않게 멈춤:"
            " `round6 skeletons --round 1`로 다시 만들거나 round6 build 뒤 재생성"
        )
    return None


def holdout_missing() -> str | None:
    """holdout 환자가 없으면 멈출 까닭(§9.1 — 6차 다시 채움·보강·말투는 dev3·시험지 환자를 피해야 한다)"""
    if holdout_patients():
        return None
    return (
        "holdout 환자가 없습니다 — 먼저 `python -m evaluation.assistant_reserve holdout`으로"
        " dev3·시험지 환자를 떼어 두세요(4B RL 설계 §9.1)"
    )


def boost_strata() -> set[str]:
    """보강 대상 층(§2.3) — BOOST_FILE(skeletons가 쓴 대상)과 r6 뼈대의 fix 칸을 합친다. 둘 다 없으면 빈 집합"""
    out = set()
    if BOOST_FILE.exists():
        out |= set(json.loads(BOOST_FILE.read_text(encoding="utf-8")))
    if R6_SKELETONS.exists():
        out |= {
            s["fix"] for s in json.loads(R6_SKELETONS.read_text(encoding="utf-8")) if "fix" in s
        }
    return out


# ── 6차 SFT 줄(§2.1·§2.4) ───────────────────────────────────


def audit_kept(rows: list[dict], procs: tuple[str, ...] = ()) -> set[str]:
    """상한이 먼저 남길 줄 id(§2.1 ①) — 하한이 있는 칸마다 하한만큼 id 차례로: contrast 칸은 줄 하나씩
    audit.contrast_counts([(상황, 줄)])로 귀속(셈 로직은 audit 한 벌), coverage는 뼈대 턴 종류마다 뼈대
    MIN_KIND_SKELETONS개에서 한 줄씩 + MIN_KIND_ROWS까지. 비율 검사(simple)는 되살리기(restore)가 맡는다"""
    floors = audit.contrast_floors()
    cells: dict[str, list[str]] = defaultdict(list)
    for s, g in audit.situations(rows, procs):
        for label, n in audit.contrast_counts([(s, g)]).items():
            if n and label in floors:
                cells[label].append(g["id"])
    keep = {i for label, n in floors.items() for i in sorted(cells[label])[:n]}
    by_kind: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for g in rows:
        by_kind[audit._base_kind(g["meta"]["turn_kind"])][audit._skeleton(g["id"])].append(g["id"])
    for per in by_kind.values():
        order = sorted(per)
        chosen = [min(per[sk]) for sk in order[: audit.MIN_KIND_SKELETONS]]
        rest = sorted(i for sk in order for i in per[sk] if i not in chosen)
        keep |= set(chosen) | set(rest[: max(0, audit.MIN_KIND_ROWS - len(chosen))])
    return keep


def cap_rows(
    rows: list[dict],
    procs: tuple[str, ...],
    keep: set[str],
    seed: int,
    cap: int = SFT6_CAP,
) -> tuple[list[dict], list[dict]]:
    """흔한 층 상한(§2.1) → (남긴 줄, 뺀 줄), 둘 다 rows 차례. 층(kinds.pick_kind)이 cap을 넘으면 keep 줄을 모두 남기고
    남은 자리(cap − keep 수, 0 이상)를 층 안 뼈대에 고르게 — 뼈대마다 이미 남긴 줄 수가 적은 뼈대부터 한 줄씩(줄 많은
    뼈대의 변형부터 줄어든다), 뼈대 차례와 뼈대 안 줄 차례는 SFT6_CAP_STAGE + 층 난수. keep이 cap보다 많으면 keep만"""
    strata: dict[str, list[int]] = defaultdict(list)
    for i, g in enumerate(rows):
        strata[kinds.pick_kind(g, procs)].append(i)
    gone: set[int] = set()
    for k in sorted(strata):
        idx = strata[k]
        if len(idx) <= cap:
            continue
        fixed = [i for i in idx if rows[i]["id"] in keep]
        by_sk: dict[str, list[int]] = defaultdict(list)
        for i in idx:
            if rows[i]["id"] not in keep:
                by_sk[audit._skeleton(rows[i]["id"])].append(i)
        used = Counter(audit._skeleton(rows[i]["id"]) for i in fixed)
        rng = random.Random(f"{seed}:{SFT6_CAP_STAGE}:{k}")
        order = sorted(by_sk)
        rng.shuffle(order)
        ranked = []
        for pos, sk in enumerate(order):
            mine = by_sk[sk][:]
            rng.shuffle(mine)
            ranked += [(used[sk] + j, pos, i) for j, i in enumerate(mine)]
        room = max(0, cap - len(fixed))
        chosen = {i for *_, i in sorted(ranked)[:room]}
        gone |= {i for _r, _p, i in ranked} - chosen
    kept = [g for i, g in enumerate(rows) if i not in gone]
    return kept, [g for i, g in enumerate(rows) if i in gone]


def restore(
    kept: list[dict],
    dropped: list[dict],
    failures: dict[str, int],
    procs: tuple[str, ...] = (),
    names: dict[str, str] | None = None,
) -> list[dict]:
    """상한으로 뺀 줄 중 실패한 칸(audit.shortfall — 칸 → 모자란 수)이 세는 줄을 모자란 만큼 되살린다(§2.1 ③, 그 층의
    상한을 넘어도 된다) → 되살린 줄(dropped 차례). 칸마다 id 차례로 고르고, 뼈대 수 칸(coverage_sk)은 남긴 줄에 없는
    뼈대에서 한 줄씩, 턴 비율 칸(simple:once)은 남긴 줄에 없는 턴에서, 도구 턴 칸(tool:)은 남긴 줄에 없는 입력 글에서
    한 줄씩. 손으로 고르지 않는다"""
    cells = {
        g["id"]: audit.row_cells(s, g, procs, names) for s, g in audit.situations(dropped, procs)
    }
    have_sk: dict[str, set] = defaultdict(set)
    for g in kept:
        have_sk[audit._base_kind(g["meta"]["turn_kind"])].add(audit._skeleton(g["id"]))
    have_turns = {simplify.turn_key(g) for g in kept}
    have_text = {(g["target"]["name"], audit.turn_text(g)) for g in kept}
    back: set[str] = set()
    for cell, need in sorted(failures.items()):
        got, seen = 0, set()
        for g in sorted(dropped, key=lambda g: g["id"]):
            if got >= need:
                break
            if cell not in cells[g["id"]] or g["id"] in back:
                continue
            if cell.startswith("coverage_sk:"):
                unit = audit._skeleton(g["id"])
                if unit in have_sk[cell.split(":", 1)[1]] or unit in seen:
                    continue
            elif cell == "simple:once":
                unit = simplify.turn_key(g)
                if unit in have_turns or unit in seen:
                    continue
            elif cell.startswith("tool:"):  # check_tools는 도구마다 서로 다른 턴(입력 글)을 센다
                unit = (g["target"]["name"], audit.turn_text(g))
                if unit in have_text or unit in seen:
                    continue
            else:
                unit = g["id"]
            seen.add(unit)
            back.add(g["id"])
            got += 1
    return [g for g in dropped if g["id"] in back]


def five_lines(path: Path, drop_skeletons: set[str], drop_variants: set[str]) -> list[str]:
    """5차 줄 파일 → 남길 줄(글자 그대로, 줄 끝 포함) — 시험 전용 달에 닿는 뼈대와 문맥 검사에 걸린 변형의 줄만 뺀다
    (§2.1·§2.2·§2.4, 바탕은 5차 빌드 결과)"""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        if not line.strip():
            continue
        rid = json.loads(line)["id"]
        if audit._skeleton(rid) in drop_skeletons or rid.rsplit(":", 1)[0] in drop_variants:
            continue
        out.append(line)
    return out


def refilled(base: dict, over: dict) -> set[str]:
    """덮어쓰기 캐시를 얹은 말투(over)가 base와 다른 변형 열쇠(뼈대 id-변형 번호) — ctx_check로 다시 채운 변형"""
    out = set()
    for item, entry in over.items():
        if entry is base.get(item):
            continue
        old = base[item]["output"]["variants"]
        for v, x in enumerate(entry["output"]["variants"], 1):
            if x != old[v - 1]:
                out.add(f"{item}-{v}")
    return out


def coverage_of(old_skeletons: list[dict], five_grpo: list[dict], *outs: dict) -> dict:
    """6차 줄의 뼈대 턴 종류 표(audit check_coverage가 읽는 모양) — 남은 5차 뼈대는 턴 종류마다 뼈대 수, 변형·남긴
    변형은 남은 5차 줄의 서로 다른 변형 수(버린 이유는 5차 빌드에만 있어 비운다), r6 빌드 결과(outs)의 coverage를 더한다"""
    cov: dict[str, dict] = {}

    def slot(k):
        return cov.setdefault(
            k, {"skeletons": 0, "variants": 0, "kept": 0, "rows": 0, "dropped": Counter()}
        )

    for sk in old_skeletons:
        for k in {kinds.turn_kind(sk, t) for t in range(len(sk["plan"]) - 2)}:
            slot(k)["skeletons"] += 1
    variants: dict[str, set] = defaultdict(set)
    for g in five_grpo:
        variants[g["meta"]["turn_kind"]].add(g["id"].split(":")[0])
        slot(g["meta"]["turn_kind"])["rows"] += 1
    for k, vs in variants.items():
        slot(k)["variants"] += len(vs)
        slot(k)["kept"] += len(vs)
    for out in outs:
        for k, v in out["coverage"].items():
            c = slot(k)
            for key in ("skeletons", "variants", "kept", "rows"):
                c[key] += v[key]
            c["dropped"].update(v["dropped"])
    return {k: v | {"dropped": dict(v["dropped"])} for k, v in sorted(cov.items())}


def assemble(
    five: dict[str, list[str]],
    new: dict,
    *,
    seed: int,
    coverage: dict,
    procs: tuple[str, ...] = (),
    names: dict[str, str] | None = None,
    boost=(),
    cap: int = SFT6_CAP,
    holdout=frozenset(),
    dev: dict[str, str] | None = None,
) -> dict:
    """5차 남은 줄(파일 이름 → 글자 그대로 줄) + 새 줄(new — {sft|grpo: {train|valid: [줄]}}) → 6차 줄 파일.
    새 valid 줄 중 이번 말이 train에도 있는 것은 뺀다(examples.drop_shared_valid와 같은 규칙, 5차 valid 줄은 그대로).
    train에 상한(audit_kept → cap_rows) → 하한 칸이 모자라면(audit.shortfall) 한 번 되살린다(restore) →
    holdout 환자(dev3·시험지)가 앞 대화·목표 인자에 보이는 줄은 어느 쪽이든 뺀다(audit.check_reserved와 같은 읽기, §2.5).
    {files: {파일 이름: 줄 목록(글)}, ctx(문맥 검사 입력 — 상한 전 train + valid GRPO 줄 글), capped, restored,
    need(되살린 뒤에도 모자란 칸)}"""
    holdout = set(holdout)
    sft_rows = [json.loads(x) for n in ("sft_train.jsonl", "sft_valid.jsonl") for x in five[n]]
    sft_rows += new["sft"]["train"] + new["sft"]["valid"]
    leak = {r["id"] for r in sft_rows if audit.reserved_hits(r, holdout)}
    if leak:
        five = {
            n: [x for x in lines if json.loads(x)["id"] not in leak] for n, lines in five.items()
        }
        new = {k: {s: [r for r in new[k][s] if r["id"] not in leak] for s in new[k]} for k in new}
    parsed = {name: [json.loads(x) for x in lines] for name, lines in five.items()}
    train_said = {examples._said(r) for r in parsed["sft_train.jsonl"] + new["sft"]["train"]}
    stay = [i for i, r in enumerate(new["sft"]["valid"]) if examples._said(r) not in train_said]
    new_valid = {k: [new[k]["valid"][i] for i in stay] for k in ("sft", "grpo")}
    grpo = parsed["grpo_train.jsonl"] + new["grpo"]["train"]
    kept, dropped = cap_rows(grpo, procs, audit_kept(grpo, procs), seed, cap)
    need = audit.shortfall(kept, coverage, procs, names, boost, dev)
    back = restore(kept, dropped, need, procs, names) if need else []
    final = {g["id"] for g in kept} | {g["id"] for g in back}
    if back:
        rows = [g for g in grpo if g["id"] in final]
        need = audit.shortfall(rows, coverage, procs, names, boost, dev)

    def text(rows):
        return [json.dumps(r, ensure_ascii=False) + "\n" for r in rows]

    files = {}
    for k in ("sft", "grpo"):
        name = f"{k}_train.jsonl"
        lines = [x for x, r in zip(five[name], parsed[name], strict=True) if r["id"] in final]
        files[name] = lines + text([r for r in new[k]["train"] if r["id"] in final])
        files[f"{k}_valid.jsonl"] = five[f"{k}_valid.jsonl"] + text(new_valid[k])
    ctx = five["grpo_train.jsonl"] + text(new["grpo"]["train"]) + files["grpo_valid.jsonl"]
    return {
        "files": files,
        "ctx": ctx,
        "holdout_rows": len(leak),
        "capped": len(dropped) - len(back),
        "restored": len(back),
        "dropped_valid": len(new["sft"]["valid"]) - len(stay),
        "need": need,
    }


def write_skeletons(rows: list[dict], path: Path = R6_SKELETONS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ── CLI ─────────────────────────────────────────────────────


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def skeletons_cmd(round_: int, jobs: int, targeted: bool = False) -> int:
    """5차 뼈대·줄·학습 전 4B 결과(읽기만) → 다시 채움 + 보강 뼈대 → R6_SKELETONS. 수만 찍는다. holdout이 없으면
    멈춘다. 2회차부터는 R6_SKELETONS의 뼈대를 그대로 두고 모자란 줄만큼 보강 뼈대를 덧붙인다(id는 이어서). 3회차
    (TARGET_ROUND)는 targeted로만 — 표적 보강(target_skeletons)이 모자란 층만 덧붙인다(§2.3)"""
    if (round_ == TARGET_ROUND) != targeted:
        print(
            f"--targeted는 {TARGET_ROUND}회차에만, {TARGET_ROUND}회차는 --targeted로만(4B RL 설계 §2.3)"
        )
        return 2
    if why := holdout_missing():
        print(why)
        return 2
    if round_ > 1 and (why := topup_problem(R6_SKELETONS, R6 / "grpo_train.jsonl")):
        print(why)
        return 2
    paths, clinic = output_paths(), load_clinic()
    old = json.loads(sks.OUT.read_text(encoding="utf-8"))
    touched = {s["id"] for s in old if touches(s)}
    rows = _read_jsonl(GRPO_TRAIN)
    conn = sks.gold_conn(paths["source"], paths["app"])
    rejects, errors = Counter(), []
    try:
        procs = audit.proc_words(conn)
        kept = [g for g in rows if audit._skeleton(g["id"]) not in touched]
        by_kind = Counter(kinds.pick_kind(g, procs) for g in kept)
        dev = audit.dev_inputs() | audit.dev2_inputs()
        targets = fix_targets(zero_kinds(POOL_4B), by_kind, dev_kinds(kept, dev, procs), set())
        check_cap(targets)
        taken = stage_avoid(sks.taken_keys())
        seed = _seed()
        if round_ == 1:
            prev, want = [], targets
            refill = refill_skeletons(old, conn, clinic, taken, seed, rejects=rejects)
        else:
            prev = json.loads(R6_SKELETONS.read_text(encoding="utf-8"))
            built = None
            if (R6 / "grpo_train.jsonl").exists():  # 빌드한 뒤면 실제 train 줄로 센다
                built = Counter(
                    kinds.pick_kind(g, procs) for g in _read_jsonl(R6 / "grpo_train.jsonl")
                )
            refill, want = [], topup_targets(targets, prev, built)
        sources = fix_sources(kept, set(want), procs)
        make = target_skeletons if targeted else partial(fix_skeletons, round_=round_)
        fix = make(
            want,
            conn,
            clinic,
            taken,
            seed,
            sources=sources,
            base=old + prev + refill,
            rejects=rejects,
        )
        new = refill + fix
        built = {
            s["id"]: s
            for s in sks.build_skeletons(conn, clinic, new, errors, jobs=jobs, paths=paths)
        }
    finally:
        conn.close()
    out = [
        s | {"split": "train", "turns": built[s["id"]]["turns"]} for s in new if s["id"] in built
    ]
    leaked = [s["id"] for s in out if touches(s)]
    out = prev + [s for s in out if s["id"] not in leaked]
    write_skeletons(out)
    BOOST_FILE.write_text(
        json.dumps(targets, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(f"r6 뼈대 {len(out)}개 → {R6_SKELETONS}")
    print(
        f"다시 채움 {sum('refill' in s for s in out)}/{len(touched)}"
        f"(못 뽑음 {rejects['다시 채움 못 함']})"
    )
    print(
        f"보강 {sum('fix' in s for s in out)}개 · 층 {len(targets)}(줄 {sum(targets.values())})"
        f" · 이번 몫 {sum(want.values())}줄 · 모자람 {rejects['보강 모자람(줄)']}줄"
        + (f" · 표적 {round_}회차" if targeted else f" · 재생성 {round_}/{FIX_ROUNDS}")
    )
    if targeted:
        made = Counter()
        for s in out:
            if "fix" in s:
                made[s["fix"]] += s["fix_rows"]
        for k, n in want.items():
            print(f"  {k}: 보강 줄 {made[k]:g}/{targets[k]}(이번 몫 {n})")
    print(f"정답 계산에서 버린 수 {len(errors)} · 시험 달 닿아 버린 수 {len(leaked)}")
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common(12)))
    return 0


def r6_valid(
    new_sks: list[dict], seed: int, kept_old: list[dict], five_valid: set[str]
) -> set[str]:
    """r6 뼈대 중 valid로 보낼 id — 다시 채움 뼈대만 SFT6_VALID_STAGE로 고른다(종류별 상한은 남은 5차 뼈대까지 합쳐).
    보강 뼈대(fix)는 모두 train — 보강 층 하한(check_boost)은 train 줄로 센다(§2.3·§2.5)"""
    refill = [sk for sk in new_sks if "fix" not in sk]
    return (
        examples.pick_valid(refill, seed, SFT6_VALID_STAGE, kept_old, five_valid)
        if refill
        else set()
    )


def unchecked(rows: list[dict], seen: set[str], stale=frozenset()) -> list[str]:
    """판정 기록이 있는 세트에서 새 말이 판정을 받지 않은 변형 열쇠(id 차례) — 판정이 없는 변형과, 다시 채웠는데 가장
    최근 판정이 아직 다시 채우기 전의 걸림인 변형(stale)(§2.4 — 다시 채운 말도 같은 검사를 다시). 판정이 하나도
    없으면(첫 빌드) 빈 목록"""
    if not seen:
        return []
    keys = {g["id"].rsplit(":", 1)[0] for g in rows}
    return sorted((keys - seen) | (keys & set(stale)))


def ctx_problem(rows: list[dict], seen: set[str], stale=frozenset()) -> str | None:
    """올리기 전 문맥 검사 관문(§2.4 — 사람 순서 H2를 코드가 지킨다) — 판정이 하나도 없으면(첫 빌드) 아직 검사 전,
    판정을 받지 않은 변형(unchecked)이 있으면 그 목록. 통과면 None"""
    if not seen:
        return "문맥 검사 판정 없음(첫 빌드) — 아직 검사 전이라 올리지 않는다"
    if miss := unchecked(rows, seen, stale):
        return f"문맥 검사 판정이 없는 변형 {len(miss)}: {miss[:5]} — ctx_check export 다시"
    return None


def apply_refill(
    keys: set[str], base: dict, fresh: dict, check_cache: Path
) -> tuple[int, list[str]]:
    """다시 채울 변형(keys — 뼈대 id-변형 번호)마다 새로 낸 말투(fresh — 같은 뼈대의 다시 채움 작업 출력)의 같은 번호
    변형을 덮어쓰기 캐시에 쓴다(ctx_check.add_refill, 키는 base 캐시 줄 열쇠) → (쓴 수, 못 쓴 열쇠). 5차 캐시는 읽기만"""
    from evaluation.finetune.tools import ctx_check as cc

    done, missing = 0, []
    for key in sorted(keys):
        item, v = cc.split_key(key)
        variants = (fresh.get(item) or {}).get("output", {}).get("variants", [])
        if item not in base or len(variants) < v:
            missing.append(key)
            continue
        cc.add_refill(check_cache, base, item, v, variants[v - 1]["turns"])
        done += 1
    return done, missing


def _entries(items: set[str], cache: Path, jobs: int) -> dict:
    """5차 뼈대(tr-)는 5차 피할 집합, r6 뼈대는 stage_avoid로 current_entries — 다시 채움 작업과 덮어쓰기 열쇠가 같은 입력"""
    paths, clinic = output_paths(), load_clinic()
    kw = {"app_db": paths["app"], "source_db": paths["source"], "clinic": clinic}
    old = [sk for sk in json.loads(sks.OUT.read_text(encoding="utf-8")) if sk["id"] in items]
    new = [sk for sk in json.loads(R6_SKELETONS.read_text(encoding="utf-8")) if sk["id"] in items]
    avoid = sks.avoid_patients(stage_avoid(sks.taken_keys()))
    conn = sks.gold_conn(paths["source"], paths["app"])
    try:
        out = examples.current_entries(old, cache, conn, **kw, jobs=jobs) if old else {}
        if new:
            out |= examples.current_entries(new, cache, conn, **kw, jobs=jobs, taken=avoid)
    finally:
        conn.close()
    return out


def _refill_inputs(items: set[str], jobs: int) -> list[dict]:
    """다시 채울 뼈대의 말투 작업 입력 — 5차 뼈대는 5차 피할 집합, r6 뼈대는 stage_avoid(말투 작업과 같은 경로·검사)"""
    p, clinic = output_paths(), load_clinic()
    old = [sk for sk in json.loads(sks.OUT.read_text(encoding="utf-8")) if sk["id"] in items]
    new = [sk for sk in json.loads(R6_SKELETONS.read_text(encoding="utf-8")) if sk["id"] in items]
    avoid = sks.avoid_patients(stage_avoid(sks.taken_keys()))
    conn = phrasing.gold_conn(p["source"], p["app"])
    kw = {"app_db": p["app"], "source_db": p["source"], "jobs": jobs}
    try:
        a, e1 = phrasing.job_inputs(old, conn, clinic, **kw) if old else ([], [])
        b, e2 = phrasing.job_inputs(new, conn, clinic, **kw, taken=avoid) if new else ([], [])
    finally:
        conn.close()
    if e1 or e2:
        print(f"1차 잡기 실패 {len(e1) + len(e2)}: {(e1 + e2)[:3]}")
    return a + b


def refill_cmd(action: str, jobs: int, size: int) -> int:
    """문맥 검사에 처음 걸린 변형 다시 채우기(§2.4) — export: 그 뼈대의 말투 작업을 REFILL_ROOT에(말투 작업과 같은
    경로·검사, 캐시도 따로), split: 조각, import: 결과를 검사해 들이고 걸린 변형 번호의 새 말을 덮어쓰기 캐시에. 다시
    채운 뒤 또 걸리면 그 변형만 뺀다(ctx_check.dropped)"""
    from evaluation.finetune.tools import ctx_check as cc

    if why := holdout_missing():
        print(why)
        return 2
    keys = cc.to_refill(LLM_ROOT, SFT6_SET)
    items = {cc.split_key(k)[0] for k in keys}
    if action == "export":
        r = phrasing.export(_refill_inputs(items, jobs), REFILL_ROOT)
        print(
            f"다시 채울 변형 {len(keys)}(뼈대 {len(items)}) → 작업 {r['jobs']}건(캐시 {r['cached']})"
        )
        return 1 if r["exhausted"] else 0
    if action == "split":
        from generator import llm_jobs

        for chunk in llm_jobs.split_jobs(phrasing.paths(REFILL_ROOT), size):
            print(chunk.relative_to(ROOT))
        return 0
    report = phrasing.import_results(REFILL_ROOT, sks.dev_test_texts())
    print(", ".join(f"{k} {v}" for k, v in report.items()))
    base = _entries({i for i in items if not i.startswith("r6-")}, examples.CACHE, jobs)
    base |= _entries({i for i in items if i.startswith("r6-")}, LLM_ROOT / "cache.jsonl", jobs)
    fresh = _entries(items, REFILL_ROOT / "cache.jsonl", jobs)
    done, missing = apply_refill(keys, base, fresh, cc.CHECK_CACHE)
    print(f"덮어쓰기 캐시에 {done}변형 · 새 말 없음 {len(missing)}: {missing[:5]}")
    return 1 if missing else 0


def build_cmd(jobs: int) -> int:
    """6차 SFT 줄(모듈 독스트링) → R6/{sft,grpo}_{train,valid}.jsonl·coverage.json·tool_params.json·ctx_sft6.jsonl.
    5차 산출물은 읽기만 한다. holdout이 없거나 r6 뼈대가 없으면 멈춘다. 문맥 검사 판정이 아직 없어도 돌아 파일을 쓰지만
    (첫 빌드 — 검사 입력 CTX_ROWS가 필요하다) exit 1. 파일을 쓴 뒤 audit 검사 전부(--data r6과 같은 것)와 문맥 검사
    관문(ctx_problem — train·valid)을 돌려 하나라도 걸리면 exit 1"""
    from evaluation.finetune.tools import ctx_check as cc

    if why := holdout_missing():
        print(why)
        return 2
    if not R6_SKELETONS.exists():
        print(f"r6 뼈대 없음: {R6_SKELETONS} — round6 skeletons·export·import 먼저")
        return 1
    paths, clinic = output_paths(), load_clinic()
    kw = {"app_db": paths["app"], "source_db": paths["source"], "clinic": clinic}
    old = json.loads(sks.OUT.read_text(encoding="utf-8"))
    new_sks = json.loads(R6_SKELETONS.read_text(encoding="utf-8"))
    touched = {sk["id"] for sk in old if touches(sk)}
    flagged = cc.flagged(LLM_ROOT, SFT6_SET)  # 한 번이라도 걸린 변형
    gone = cc.dropped(LLM_ROOT, SFT6_SET)  # 다시 채운 뒤 또 걸린 변형 — 뺀다
    five = {n: five_lines(examples.DATA / n, touched, flagged) for n in ROW_FILES}
    five_ids = {
        json.loads(x)["id"]
        for n in ("grpo_train.jsonl", "grpo_valid.jsonl")
        for x in (examples.DATA / n).read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    five_valid = {
        audit._skeleton(json.loads(x)["id"])
        for x in (examples.DATA / "grpo_valid.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    kept_old = [sk for sk in old if sk["id"] not in touched]
    seed = _seed()
    dev = audit.dev_inputs() | audit.dev2_inputs()
    conn = sks.gold_conn(paths["source"], paths["app"])
    try:
        procs = audit.proc_words(conn)
        names = {r[0]: r[1] for r in conn.execute("SELECT chart_no, name FROM emr_patients")}
        avoid = sks.avoid_patients(stage_avoid(sks.taken_keys()))  # 6차 단계 피할 환자(§9.1)
        base = examples.current_entries(
            new_sks, LLM_ROOT / "cache.jsonl", conn, **kw, jobs=jobs, taken=avoid
        )
        over = cc.overlay(base, cc.CHECK_CACHE)
        r6_again = refilled(base, over)
        valid = r6_valid(new_sks, seed, kept_old, five_valid)
        out_r6 = examples.build(
            new_sks, over, seed=seed, simple=True, jobs=jobs, taken=avoid, apart=valid, **kw
        )
        # 다시 채운 5차 변형 — 5차 피할 집합 그대로, 5차에 있던 줄 자리만(5차 줄이기 결정을 따른다)
        hit = {k.rsplit("-", 1)[0] for k in flagged}
        redo = [sk for sk in kept_old if sk["id"] in hit]
        out_5, again = {k: {"train": [], "valid": []} for k in ("sft", "grpo")}, set()
        if redo:
            base5 = examples.current_entries(redo, examples.CACHE, conn, **kw, jobs=jobs)
            over5 = cc.overlay(base5, cc.CHECK_CACHE)
            again = (refilled(base5, over5) & flagged) - gone
            out_5 = examples.build(
                redo, over5, seed=seed, simple=True, jobs=jobs, apart=five_valid, **kw
            )
    finally:
        conn.close()
    waiting = (
        flagged - r6_again - again - gone
    )  # 걸렸는데 아직 다시 채우지 않음 — 이번 빌드에서 뺀다

    def keep(rid: str, five_side: bool) -> bool:
        key = rid.rsplit(":", 1)[0]
        if five_side:
            return key in again and rid in five_ids
        return key not in gone and key not in waiting

    new = {k: {s: [] for s in ("train", "valid")} for k in ("sft", "grpo")}
    for out, five_side in ((out_5, True), (out_r6, False)):
        for s in ("train", "valid"):
            ids = [g["id"] for g in out["grpo"][s]]
            for k in ("sft", "grpo"):
                new[k][s] += [r for r, i in zip(out[k][s], ids, strict=True) if keep(i, five_side)]
    five_grpo = [json.loads(x) for n in ("grpo_train.jsonl", "grpo_valid.jsonl") for x in five[n]]
    coverage = coverage_of(kept_old, five_grpo, out_r6)
    got = assemble(
        five,
        new,
        seed=seed,
        coverage=coverage,
        procs=procs,
        names=names,
        boost=boost_strata(),
        holdout=holdout_patients(),
        dev=dev,
    )
    R6.mkdir(parents=True, exist_ok=True)
    for name, lines in got["files"].items():
        (R6 / name).write_text("".join(lines), encoding="utf-8")
    CTX_ROWS.write_text("".join(got["ctx"]), encoding="utf-8")  # 상한 전 후보 — 빌드마다 같은 묶음
    (R6 / "coverage.json").write_text(
        json.dumps(coverage, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (R6 / "tool_params.json").write_text(
        json.dumps(examples.tool_params_listing(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    n = {name: len(lines) for name, lines in got["files"].items()}
    print(f"6차 줄 → {R6}: {n}")
    print(
        f"5차 남은 줄 {len(five['grpo_train.jsonl'])}+{len(five['grpo_valid.jsonl'])}"
        f"(닿는 뼈대 {len(touched)} · 걸린 변형 {len(flagged)} · 뺀 변형 {len(gone)}"
        f" · 다시 채우기 기다림 {len(waiting)}) · 다시 채운 5차 변형 {len(again)}"
        f" · r6 뼈대 {len(new_sks)}(valid {len(valid)}, 버린 변형 {sum(out_r6['dropped'].values())})"
    )
    print(
        f"흔한 층 상한 {SFT6_CAP}: 뺀 줄 {got['capped']} · 되살린 줄 {got['restored']}"
        f" · train과 같은 말이라 뺀 새 valid {got['dropped_valid']} · holdout 환자 줄 {got['holdout_rows']}"
    )
    fail = 0
    if got["need"]:
        print("되살린 뒤에도 모자란 하한 칸:", dict(sorted(got["need"].items())[:12]))
        fail = 1
    rows = [
        json.loads(x) for n in ("grpo_train.jsonl", "grpo_valid.jsonl") for x in got["files"][n]
    ]
    stale = (r6_again | again) & cc.latest_flagged(LLM_ROOT, SFT6_SET)
    if why := ctx_problem(rows, cc.checked(LLM_ROOT, SFT6_SET), stale):
        print(why)
        fail = 1
    checks, _counts, _n = audit.run_checks(R6, [sks.OUT, R6_SKELETONS], boost_strata(), dev)
    audit.print_checks(checks)
    if any(checks.values()) or fail:
        print("audit 실패 — 올리지 않는다(같은 갈래에서 뼈대를 다시 뽑거나 사람이 정한다)")
        print(
            f"다음: ctx_check export {SFT6_SET} {CTX_ROWS} → 판정 → round6 refill → build → audit"
            " --data r6"
        )
        return 1
    print("다음: audit --data r6")
    return 0


def _inputs(jobs: int) -> list[dict]:
    """r6 뼈대 → 1차 잡기 — 카드는 6차 피할 집합(stage_avoid)으로 거른다"""
    p = output_paths()
    rows = json.loads(R6_SKELETONS.read_text(encoding="utf-8"))
    clinic, conn = load_clinic(), phrasing.gold_conn(p["source"], p["app"])
    avoid = sks.avoid_patients(stage_avoid(sks.taken_keys()))
    try:
        inputs, errors = phrasing.job_inputs(
            rows, conn, clinic, app_db=p["app"], source_db=p["source"], jobs=jobs, taken=avoid
        )
    finally:
        conn.close()
    if errors:
        print(f"1차 잡기 실패 {len(errors)}: {errors[:3]}")
    return inputs


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("skeletons", "export"):
        sp = sub.add_parser(name)
        sp.add_argument("--jobs", type=int, default=workers.default_jobs())
        if name == "skeletons":
            sp.add_argument(
                "--round",
                type=int,
                default=1,
                help=f"보강 재생성 차례(≤{FIX_ROUNDS}, {TARGET_ROUND}은 --targeted)",
            )
            sp.add_argument(
                "--targeted", action="store_true", help="표적 보강(BOOK_WORD_LOOK3, 3회차)"
            )
    sp = sub.add_parser("build")
    sp.add_argument("--jobs", type=int, default=workers.default_jobs())
    sp = sub.add_parser("refill", help="문맥 검사에 걸린 변형 다시 채우기(§2.4)")
    sp.add_argument("action", choices=("export", "split", "import"))
    sp.add_argument("--jobs", type=int, default=workers.default_jobs())
    sp.add_argument("--size", type=int, default=phrasing.CHUNK_SIZE)
    sp = sub.add_parser("split")
    sp.add_argument("--size", type=int, default=phrasing.CHUNK_SIZE)
    sub.add_parser("import")
    args = parser.parse_args(argv)
    if args.cmd == "skeletons":
        return skeletons_cmd(args.round, args.jobs, args.targeted)
    if args.cmd == "build":
        return build_cmd(args.jobs)
    if args.cmd == "refill":
        return refill_cmd(args.action, args.jobs, args.size)
    if args.cmd == "export":
        if why := holdout_missing():
            print(why)
            return 2
        r = phrasing.export(_inputs(args.jobs), LLM_ROOT)
        print(f"작업 {r['jobs']}건(캐시 {r['cached']}, 시도 다 씀 {len(r['exhausted'])})")
        return 1 if r["exhausted"] else 0
    if args.cmd == "split":
        from generator import llm_jobs

        for chunk in llm_jobs.split_jobs(phrasing.paths(LLM_ROOT), args.size):
            print(chunk.relative_to(ROOT))
        return 0
    report = phrasing.import_results(LLM_ROOT, sks.dev_test_texts())
    print(", ".join(f"{k} {v}" for k, v in report.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

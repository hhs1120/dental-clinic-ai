"""6차 GRPO 문제 묶음 — C′ 뼈대·묶음·검증 줄·문제 늘리기 식(4B RL 설계 §3.2·§4.1).

출발점(6차 SFT 모델)이 못 본 뼈대·말투만으로 묶음을 짓는다 — 학습 줄·A는 넣지 않는다.

- C′(id gq-NNN): 행동 표의 갈래(5차 뼈대 skeletons.json의 (유형, 정렬한 꼬리표) — round6.branch)를 뼈대 턴 종류
  (kinds.turn_kind)마다 돌아가며 새 단계 난수(GRPO7_STAGE)로 C7_SKELETONS개 뽑는다. 턴 종류마다 그 종류를 낸 갈래를
  돌아가며 쓰고, 뽑은 뼈대는 그 갈래이고 그 턴 종류를 가져야 한다(round6._Draw). audit.DEV2_GAP_COMBOS 조합
  (gap_combo)은 뽑지 않는다. 환자는 dev·test 정답·떼어 둔 환자·holdout(round6.stage_avoid)을 피하고, 날짜는 시험 전용
  달 밖, 씨앗 문장은 dev·test·dev2와 닮지 않고 dev2 구절을 담지 않는다(grpo_pool과 같은 거르기)
- C′ 말투: 지시 = grpo_pool.system_prompt()(기본 + GRPO 덧붙임 — 기존 C와 같은 길), 변형 phrasing.VARIANTS, 폴더
  llm/pool6/, 검사 = grpo_pool의 C 검사(시각 읽기·dev2 닮음·dev2 구절) 그대로
- C: 기존 GRPO 전용 뼈대 줄(data/grpo6_pool.jsonl의 gr- 줄) 중 시험 전용 달에 닿지 않고(round6.touches) holdout 환자가
  보이지 않는 것. grpo6_* 파일·5차 산출물은 읽기만 한다(build가 앞뒤 sha256을 견준다)
- 줄: examples.build pool_mode "C7"(C와 같은 거르기, build 안의 분할·줄이기 없음) → grpo_pool.drop_ambiguous → 문맥 검사
  (§2.4, ctx_check 세트 C7_SET)에 걸린 변형·holdout 환자 줄을 뺀다. 걸린 변형은 다시 채우지 않고 뺀다
- 검증 줄(HOLD6): 첫 묶음(C′ GRPO7_STAGE 뼈대 + C)의 뼈대 HOLD_SHARE를 출처마다 뼈대 단위로 떼어(단계 이름 난수) 그
  뼈대 줄에서 표본 층을 돌아가며 HOLD_N(모자라면 있는 만큼). 검증 줄 뼈대의 줄은 묶음·고르기 목록 어디에도 없다.
  늘린 뼈대(GRPO7_MORE_STAGE)는 검증 줄에 들지 않아 검증 줄은 첫 묶음에서 정한 그대로다
- 묶음(POOL6) = 검증 줄 뼈대를 뺀 C′ + C 줄 전부, 고르기 목록(PICK6) = 같은 줄을 표본 층 돌기 차례로(관문 채점 —
  grpo_pick pick --pool이 앞에서부터 읽는다)
- 문제 늘리기(§3.2): 관문 미달이면 more_skeletons(고를 줄, 채점한 줄)개를 GRPO7_MORE_STAGE로 한 번만 덧붙인다(id 이어서)

  python -m evaluation.finetune.tools.pool6 skeletons                        # C′ 뼈대 → data/r6/skeletons_c7.json
  python -m evaluation.finetune.tools.pool6 skeletons --more <고를 줄> <채점한 줄>   # 늘리기(한 번)
  python -m evaluation.finetune.tools.pool6 export|split|check FILE|import  # C′ 말투(phrasing과 같은 흐름, llm/pool6/)
  python -m evaluation.finetune.tools.pool6 build                            # data/r6/{pool,hold,picklist}.jsonl
  python -m evaluation.finetune.tools.pool6 ctl                              # 대조군 K 학습 파일(고른 줄 그대로 SFT, 4B RL 설계 §5.1)
"""

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from pathlib import Path

from evaluation.assistant_reserve import _seed, holdout_patients
from evaluation.finetune.tools import (
    audit,
    examples,
    grpo_pick,
    grpo_pool,
    kinds,
    phrasing,
    workers,
)
from evaluation.finetune.tools import round6 as r6
from evaluation.finetune.tools import skeletons as sks
from generator.paths import ROOT, output_paths
from generator.verify.assistant_scenarios import PROBE_MONTHS
from shared.clinic import load_clinic

GRPO7_STAGE = "tool_train_grpo7"  # C′ 뼈대 난수 단계(§4.1)
GRPO7_MORE_STAGE = "tool_train_grpo7_more"  # 문제 늘리기 뼈대 난수 단계(§3.2)
C7_PREFIX = "gq-"
C7_SKELETONS = 600  # C′ 뼈대 수(§4.1)
LINES_PER_SKELETON = 10.8  # 뼈대당 줄 수(기존 C 1,811줄/168뼈대 — §3.2)
MORE_MARGIN = 1.25  # 늘리기 여유(§3.2)
MORE_MAX = 600  # 늘릴 뼈대 상한(§3.2)
HOLD_SHARE = 0.1  # 검증 줄로 떼는 뼈대 몫(출처마다, §4.1)
HOLD_N = {"C7": 450, "C": 150}  # 검증 줄 수(출처마다, §4.1)
POOL_MODE = "C7"  # examples.build 모드 — 분할·줄이기 없음
C7_SET = "c7"  # 문맥 검사(ctx_check) 세트 이름(§2.4)
R6 = r6.R6
C7_SKELETONS_FILE = R6 / "skeletons_c7.json"
POOL6 = R6 / "pool.jsonl"
HOLD6 = R6 / "hold.jsonl"
PICK6 = R6 / "picklist.jsonl"
CTX_ROWS = R6 / "ctx_c7.jsonl"  # 문맥 검사에 넘기는 C′ 줄(빌드한 전부)
LLM_ROOT = phrasing.LLM_DIR / "pool6"  # C′ 말투 작업·캐시
PROTECTED = (  # 읽기만 — 5차 산출물과 기존 GRPO 묶음(grpo6_*)
    *grpo_pool.PROTECTED,
    grpo_pool.POOL,
    grpo_pool.HOLD,
    grpo_pool.PICKLIST,
    grpo_pool.COVERAGE,
    grpo_pool.SKELETONS,
    grpo_pool.LLM_ROOT / "cache.jsonl",
)


# ── 문제 늘리기 식(§3.2) ─────────────────────────────────────


def more_skeletons(selectable: int, scored: int) -> int:
    """늘릴 C′ 뼈대 수 — min(MORE_MAX, ⌈(GATE_PICK − 고를 줄) ÷ q ÷ LINES_PER_SKELETON × MORE_MARGIN⌉), q = 고를 줄 ÷
    채점한 줄. q가 0이면 MORE_MAX, 이미 GATE_PICK 이상이면 0"""
    if selectable >= grpo_pick.GATE_PICK:
        return 0
    if selectable <= 0 or scored <= 0:
        return MORE_MAX
    q = selectable / scored
    need = (grpo_pick.GATE_PICK - selectable) / q / LINES_PER_SKELETON * MORE_MARGIN
    return min(MORE_MAX, math.ceil(need))


# ── C′ 뼈대(§4.1) ───────────────────────────────────────────


def _has_draft(t: dict) -> bool:
    return any("draft" in c for c in t["calls"])


def gap_combo(sk: dict) -> str | None:
    """뼈대가 audit.DEV2_GAP_COMBOS 조합이면 그 이름 — 순번이 ORDINAL 밖(sixth), 한 턴에 순번 + 늦은 시각 초안(N시
    이후·제일 늦은 — ordinal_late), 초안 턴 바로 뒤 턴의 제일 늦은 시각 초안(late_after_draft). 늦은 시각은 그 턴
    씨앗 말을 kinds.LATE_RE·AFTER_RE로 읽는다"""
    turns = sk["plan"][2:]
    for i, t in enumerate(turns):
        ref = t.get("ref") or 0
        if ref > len(sks.ORDINAL):
            return "sixth"
        said = t["user"]
        late = _has_draft(t) and bool(kinds.LATE_RE.search(said))
        if ref and (late or (_has_draft(t) and kinds.AFTER_RE.search(said))):
            return "ordinal_late"
        if i and late and _has_draft(turns[i - 1]):
            return "late_after_draft"
    return None


def c7_targets(base: list[dict]) -> dict[str, list[tuple]]:
    """행동 표의 갈래 — 뼈대 턴 종류 → 그 종류를 낸 갈래(round6.branch) 목록(정렬). gap_combo 뼈대는 세지 않는다"""
    by: dict[str, set] = {}
    for sk in base:
        if gap_combo(sk):
            continue
        for k in range(len(sk["plan"]) - 2):
            by.setdefault(kinds.turn_kind(sk, k), set()).add(r6.branch(sk))
    return {k: sorted(v) for k, v in sorted(by.items())}


def make_c7(
    n: int,
    stage: str,
    conn,
    clinic,
    taken: dict,
    seed,
    start: int = 1,
    *,
    base: list[dict] | None = None,
    prior: list[dict] | tuple = (),
    months: tuple[str, ...] = PROBE_MONTHS,
    texts: list[str] | None = None,
    phrases: set[str] | frozenset = frozenset(),
    rejects: Counter | None = None,
) -> list[dict]:
    """C′ 뼈대 n개(id gq-NNN, start부터) — 턴 종류(c7_targets, 정렬)를 돌아가며 그 종류의 갈래를 차례로 하나씩 뽑는다.
    뽑은 뼈대는 그 갈래이고 그 턴 종류를 가지며 gap_combo가 아니고 씨앗에 dev2 구절(phrases)이 없다. 한 갈래가 막히면
    그 종류에서 빼고, 갈래가 다 막힌 종류는 돌기에서 뺀다. taken은 round6.stage_avoid 키, base는 행동 표(None이면
    5차 skeletons.json), prior(기존 C·앞 C′)와 base는 plan이 같은 뼈대를 막는다. 난수는 stage 하나"""
    base = json.loads(sks.OUT.read_text(encoding="utf-8")) if base is None else base
    texts = sks.dev_test_texts() if texts is None else texts
    rejects = Counter() if rejects is None else rejects
    draw = r6._Draw(conn, clinic, taken, seed, stage, months, texts, rejects, [*base, *prior])
    live = c7_targets(base)
    turn: Counter = Counter()
    out: list[dict] = []
    while len(out) < n and live:
        for kind in list(live):
            if len(out) >= n:
                break
            branches = live[kind]
            want = branches[turn[kind] % len(branches)]

            def ok(got, kind=kind) -> bool:
                if not any(kinds.turn_kind(got, k) == kind for k in range(len(got["plan"]) - 2)):
                    return False
                if gap_combo(got):
                    rejects["C′ DEV2_GAPS 조합"] += 1
                    return False
                if phrases and any(grpo_pool.has_phrase(s, phrases) for s in got["seeds"]):
                    rejects["dev2 구절"] += 1
                    return False
                return True

            got = draw.one(want, r6.branch_slots(*want), ok)
            if got is None:
                branches.remove(want)
                if not branches:
                    del live[kind]
                continue
            turn[kind] += 1
            got, forced = got
            sid = f"{C7_PREFIX}{start + len(out):03d}"
            out.append({"id": sid, "stage": stage, "target": kind, "slot": forced, **got})
    return out


# ── 묶음·검증 줄(§4.1) ──────────────────────────────────────


def _sk(row_id: str) -> str:
    return row_id.split(":")[0].rsplit("-", 1)[0]


def _variant(row_id: str) -> str:
    return row_id.rsplit(":", 1)[0]


def _holdout_hit(row: dict, holdout) -> bool:
    return bool(holdout) and bool(audit.reserved_hits(audit.sft_of(row), set(holdout)))


def c7_rows(rows: list[dict], holdout=frozenset()) -> list[dict]:
    """C′ 줄(gq-)만, holdout 환자가 앞 대화·목표 인자에 보이는 줄은 뺀다(audit.check_reserved와 같은 읽기)"""
    return [r for r in rows if r["id"].startswith(C7_PREFIX) and not _holdout_hit(r, holdout)]


def c_rows(rows: list[dict], c_skeletons: list[dict], holdout=frozenset(), touches=r6.touches):
    """기존 C 줄 — grpo6_pool 줄 중 gr- 줄, 뼈대가 시험 전용 달에 닿지 않고 holdout 환자가 보이지 않는 것"""
    near = {s["id"] for s in c_skeletons if touches(s)}
    return [
        r
        for r in rows
        if r["id"].startswith("gr-") and _sk(r["id"]) not in near and not _holdout_hit(r, holdout)
    ]


def build_pool(
    c7: list[dict], c: list[dict], *, first: set[str], seed, procs: tuple[str, ...] = ()
) -> dict:
    """C′ 줄 + C 줄 → {pool, hold, pick, hold_skeletons}. 검증 줄 뼈대는 출처마다 첫 묶음(C′는 first에 든 뼈대) 뼈대의
    HOLD_SHARE를 단계 이름 난수로, 검증 줄은 그 뼈대 줄에서 표본 층 돌기로 HOLD_N(모자라면 있는 만큼). 묶음 = 검증 줄
    뼈대를 뺀 줄 전부(C′ 다음 C), 고르기 목록 = 같은 줄의 표본 층 돌기 차례"""
    hold, held = [], set()
    for src, rows in (("C7", [r for r in c7 if _sk(r["id"]) in first]), ("C", c)):
        # C′ 모집단은 첫 묶음 뼈대 id 그대로 — 빌드 사이에 줄을 다 잃은 뼈대가 있어도 검증 뼈대가 흔들리지 않게
        ids = sorted(first) if src == "C7" else sorted({_sk(r["id"]) for r in rows})
        picked = examples._pick(ids, HOLD_SHARE, f"{GRPO7_STAGE}:hold:{src}", seed)
        held |= picked
        cand = [r for r in rows if _sk(r["id"]) in picked]
        hold += grpo_pick.sample(cand, HOLD_N[src], f"{seed}:{GRPO7_STAGE}:hold:{src}", procs)
    pool = [r for r in c7 + c if _sk(r["id"]) not in held]
    pick = grpo_pick.sample(pool, len(pool), f"{seed}:{GRPO7_STAGE}:pick", procs)
    return {"pool": pool, "hold": hold, "pick": pick, "hold_skeletons": sorted(held)}


def ctl_rows(picked: list[dict]) -> list[dict]:
    """고른 GRPO 줄 → 대조군 K의 SFT 줄(같은 id·차례, audit.sft_of) — 변환 못 하면 그대로 실패한다"""
    return [audit.sft_of(g) for g in picked]


def ctl_cmd(name: str) -> int:
    """grpo_train_hard_<name>.jsonl → ctl_train_<name>.jsonl (줄 수가 같아야 한다)"""
    src = grpo_pick.hard_path(name, R6)
    picked = [json.loads(x) for x in src.read_text(encoding="utf-8").splitlines() if x.strip()]
    rows = ctl_rows(picked)
    if [r["id"] for r in rows] != [g["id"] for g in picked]:
        raise ValueError("대조군 줄의 id·차례가 고른 파일과 다르다")
    out = R6 / f"ctl_train_{name}.jsonl"
    out.write_text(_jsonl(rows), encoding="utf-8")
    print(f"대조군 {len(rows)}줄 → {out}")
    return 0


def _sha(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def shas() -> dict[str, str | None]:
    return {str(p): _sha(p) for p in PROTECTED}


def changed(before: dict[str, str | None]) -> list[str]:
    """읽기만 하는 파일 중 before와 sha256이 달라진 것"""
    return [str(p) for p in PROTECTED if _sha(p) != before.get(str(p))]


def _jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def write_pool(got: dict, ctx: list[dict]) -> None:
    """묶음·검증 줄·고르기 목록과 문맥 검사 입력(ctx — 빌드한 C′ 줄 전부)을 data/r6에"""
    POOL6.parent.mkdir(parents=True, exist_ok=True)
    for path, rows in ((POOL6, got["pool"]), (HOLD6, got["hold"]), (PICK6, got["pick"])):
        path.write_text(_jsonl(rows), encoding="utf-8")
    CTX_ROWS.write_text(_jsonl(ctx), encoding="utf-8")


# ── CLI ─────────────────────────────────────────────────────


def _read_skeletons(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _avoid() -> set[str]:
    """6차 단계 피할 환자(§9.1) — 카드·앞 답 목록(phrasing·examples taken)"""
    return sks.avoid_patients(r6.stage_avoid(sks.taken_keys()))


def expanded() -> bool:
    """C′를 늘렸는가 — 뼈대 파일에 늘린 단계(GRPO7_MORE_STAGE) 뼈대가 있다(관문 기준을 고른다, §3.2)"""
    return any(s["stage"] == GRPO7_MORE_STAGE for s in _read_skeletons(C7_SKELETONS_FILE))


def pool_stale() -> str | None:
    """늘렸는데(expanded) 고르기 목록(PICK6)에 늘린 단계 뼈대의 줄이 하나도 없으면 — 늘린 뒤 묶음을 다시 빌드하지
    않았다(§3.2). 관문·고르기가 옛 목록으로 돌지 않게 멈춘다"""
    more = {s["id"] for s in _read_skeletons(C7_SKELETONS_FILE) if s["stage"] == GRPO7_MORE_STAGE}
    if not more or any(_sk(r["id"]) in more for r in grpo_pick._read(PICK6)):
        return None
    return f"C′를 늘렸는데 {PICK6.name}에 늘린 뼈대 줄이 없다 — pool6 build를 먼저"


def skeletons_cmd(more: list[int] | None, jobs: int) -> int:
    """C′ 뼈대 → C7_SKELETONS_FILE. more(고를 줄, 채점한 줄)면 늘리기 — 한 번만, id를 이어서 덧붙인다"""
    if why := r6.holdout_missing():
        print(why)
        return 2
    have = _read_skeletons(C7_SKELETONS_FILE)
    if more is None:
        if have:
            print(f"이미 있음: {C7_SKELETONS_FILE} — 늘리기는 --more")
            return 1
        n, stage, start = C7_SKELETONS, GRPO7_STAGE, 1
    else:
        if not have:
            print("C′ 첫 묶음이 먼저(pool6 skeletons)")
            return 1
        if any(s["stage"] == GRPO7_MORE_STAGE for s in have):
            print("늘리기는 한 번뿐이다(4B RL 설계 §3.2)")
            return 1
        n, stage = more_skeletons(*more), GRPO7_MORE_STAGE
        start = 1 + max(int(s["id"].removeprefix(C7_PREFIX)) for s in have)
        print(f"늘릴 뼈대 {n}(고를 줄 {more[0]} · 채점한 줄 {more[1]})")
        if n == 0:
            return 0
    paths, clinic = output_paths(), load_clinic()
    dev2 = grpo_pool._dev2_texts()
    prior = have + _read_skeletons(grpo_pool.SKELETONS)
    conn = sks.gold_conn(paths["source"], paths["app"])
    rejects, errors = Counter(), []
    try:
        procs = audit.proc_words(conn)
        rows = make_c7(
            n,
            stage,
            conn,
            clinic,
            r6.stage_avoid(sks.taken_keys()),
            _seed(),
            start,
            prior=prior,
            texts=sks.dev_test_texts() + dev2,
            phrases=grpo_pool.dev2_phrases(dev2, procs),
            rejects=rejects,
        )
        built = {
            s["id"]: s
            for s in sks.build_skeletons(conn, clinic, rows, errors, jobs=jobs, paths=paths)
        }
    finally:
        conn.close()
    new = [
        s | {"split": "train", "turns": built[s["id"]]["turns"]} for s in rows if s["id"] in built
    ]
    leaked = [s["id"] for s in new if r6.touches(s)]
    new = [s for s in new if s["id"] not in leaked]
    r6.write_skeletons(have + new, C7_SKELETONS_FILE)
    print(f"C′ 뼈대 {len(new)}개(목표 {n}, 단계 {stage}) → {C7_SKELETONS_FILE}")
    print(
        f"턴 종류 {len({s['target'] for s in new})}가지 · 갈래 {len({r6.branch(s) for s in new})}가지"
    )
    print(f"정답 계산에서 버린 수 {len(errors)} · 시험 달 닿아 버린 수 {len(leaked)}")
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common(12)))
    return 0


def _inputs(rows: list[dict], conn, kw: dict, jobs: int) -> list[dict]:
    inputs, errors = phrasing.job_inputs(
        rows,
        conn,
        kw["clinic"],
        app_db=kw["app_db"],
        source_db=kw["source_db"],
        jobs=jobs,
        taken=_avoid(),
    )
    if errors:
        print(f"1차 잡기 실패 {len(errors)}: {errors[:3]}")
    return inputs


def _entries(rows: list[dict], conn, kw: dict, jobs: int) -> dict:
    """grpo_pool._current와 같은 규칙 — C′ 지시·6차 피할 환자로 해시를 맞춘 통과 말투 {뼈대 id: {output, cards}}"""
    from generator.llm_jobs import Cache

    found, system = Cache(LLM_ROOT / "cache.jsonl"), grpo_pool.system_prompt()
    out = {}
    for x in _inputs(rows, conn, kw, jobs):
        output, _next = found.find(
            x["item"], *phrasing.job_hashes(x["payload"], x["checks"], system)
        )
        if output is not None:
            out[x["item"]] = {
                "output": output,
                "cards": [t["cards"] for t in x["checks"]["turns"]],
            }
    return out


def _kw() -> dict:
    p = output_paths()
    return {"app_db": p["app"], "source_db": p["source"], "clinic": load_clinic()}


def build_cmd(jobs: int) -> int:
    """C′ 줄 + C 줄 → POOL6·HOLD6·PICK6·CTX_ROWS. 읽기만 하는 파일(PROTECTED)이 바뀌거나, 늘린 뒤 검증 줄이 첫 묶음과
    달라지거나, 문맥 검사 판정이 없거나(첫 빌드 — 파일은 쓴다) 판정 없는 C′ 변형이 있으면 exit 1(r6.ctx_problem)"""
    from evaluation.finetune.tools import ctx_check as cc

    if why := r6.holdout_missing():
        print(why)
        return 2
    skels = _read_skeletons(C7_SKELETONS_FILE)
    if not skels:
        print(f"C′ 뼈대 없음: {C7_SKELETONS_FILE} — pool6 skeletons·export·import 먼저")
        return 1
    before = shas()
    kw, seed, procs = _kw(), _seed(), grpo_pool._procs()
    conn = phrasing.gold_conn(kw["source_db"], kw["app_db"])
    try:
        cache = _entries(skels, conn, kw, jobs)
    finally:
        conn.close()
    out = examples.build(
        skels, cache, seed=seed, simple=True, jobs=jobs, pool_mode=POOL_MODE, taken=_avoid(), **kw
    )
    ambiguous = grpo_pool.drop_ambiguous(out)
    built = out["grpo"]["train"]
    gone = cc.flagged(r6.LLM_ROOT, C7_SET)  # 문맥 검사에 걸린 변형 — 뺀다
    holdout = holdout_patients()
    c7 = c7_rows([g for g in built if _variant(g["id"]) not in gone], holdout)
    c = c_rows(grpo_pick._read(grpo_pool.POOL), _read_skeletons(grpo_pool.SKELETONS), holdout)
    first = {s["id"] for s in skels if s["stage"] == GRPO7_STAGE}
    got = build_pool(c7, c, first=first, seed=seed, procs=procs)
    if any(s["stage"] == GRPO7_MORE_STAGE for s in skels) and HOLD6.exists():
        if [r["id"] for r in grpo_pick._read(HOLD6)] != [r["id"] for r in got["hold"]]:
            print("늘린 뒤 검증 줄이 첫 묶음과 다름 — 쓰지 않음(4B RL 설계 §3.2)")
            return 1
    write_pool(got, ctx=built)
    src = Counter(grpo_pick.source_of(r["id"], set()) for r in got["hold"])
    print(
        f"C′ 뼈대 {len(skels)} · 줄 {len(built)}(문맥 검사로 뺀 변형 {len(gone)} · 쓰기 요청으로 읽혀 뺀"
        f" {len(ambiguous)}) · C 줄 {len(c)}"
    )
    print(
        f"검증 줄 {len(got['hold'])} {dict(src)}(뼈대 {len(got['hold_skeletons'])}) · 묶음"
        f" {len(got['pool'])} · 고르기 목록 {len(got['pick'])} → {R6}"
    )
    print(f"버린 변형 {sum(out['dropped'].values())}:", dict(out["dropped"].most_common(8)))
    fail = 0
    # C′는 다시 채우지 않는다 — stale 없음. 판정이 없으면(첫 빌드) 파일은 쓰지만 올리기 전이라 exit 1
    if why := r6.ctx_problem(built, cc.checked(r6.LLM_ROOT, C7_SET)):
        print(why)
        print(
            f"다음: ctx_check export {C7_SET} {CTX_ROWS} → 판정 → ctx_check import → pool6 build"
        )
        fail = 1
    if bad := changed(before):
        print("바뀌면 안 되는 파일이 바뀜:", bad)
        fail = 1
    return fail


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("skeletons", "export", "build"):
        sp = sub.add_parser(name)
        sp.add_argument("--jobs", type=int, default=workers.default_jobs())
        if name == "skeletons":
            sp.add_argument(
                "--more",
                nargs=2,
                type=int,
                metavar=("SELECTABLE", "SCORED"),
                help="문제 늘리기 — 관문의 고를 줄·채점한 줄(§3.2)",
            )
    sp = sub.add_parser("split")
    sp.add_argument("--size", type=int, default=phrasing.CHUNK_SIZE)
    sp = sub.add_parser("check")
    sp.add_argument("file", type=Path)
    sub.add_parser("import")
    sp = sub.add_parser("ctl")
    sp.add_argument("name", nargs="?", default="4b-sft6")
    args = parser.parse_args(argv)
    if args.cmd == "skeletons":
        return skeletons_cmd(args.more, args.jobs)
    if args.cmd == "build":
        return build_cmd(args.jobs)
    if args.cmd == "ctl":
        return ctl_cmd(args.name)
    if args.cmd == "export":
        if why := r6.holdout_missing():
            print(why)
            return 2
        kw = _kw()
        conn = phrasing.gold_conn(kw["source_db"], kw["app_db"])
        try:
            inputs = _inputs(_read_skeletons(C7_SKELETONS_FILE), conn, kw, args.jobs)
        finally:
            conn.close()
        r = phrasing.export(inputs, LLM_ROOT, grpo_pool.system_prompt())
        print(f"작업 {r['jobs']}건(캐시 {r['cached']}, 시도 다 씀 {len(r['exhausted'])})")
        return 1 if r["exhausted"] else 0
    if args.cmd == "split":
        from generator import llm_jobs

        for chunk in llm_jobs.split_jobs(phrasing.paths(LLM_ROOT), args.size):
            print(chunk.relative_to(ROOT))
        return 0
    texts, extra = grpo_pool._texts_and_extra()
    if args.cmd == "check":
        bad = phrasing.check(LLM_ROOT, args.file, texts, extra)
        for key, errors in bad.items():
            print(f"{key}: {'; '.join(errors)}")
        print(f"실패 {len(bad)}건" if bad else "전부 통과")
        return 1 if bad else 0
    print(f"버린 표현 {grpo_pool.log_rejected(LLM_ROOT, extra)}줄 → {LLM_ROOT / 'rejected.jsonl'}")
    report = phrasing.import_results(LLM_ROOT, texts, extra)
    print(", ".join(f"{k} {v}" for k, v in report.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

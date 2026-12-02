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

  python -m evaluation.finetune.tools.round6 skeletons [--round 1|2]   # data/r6/skeletons_r6.json + 수
  python -m evaluation.finetune.tools.round6 export|split|import       # r6 뼈대 말투(phrasing과 같은 흐름, llm/r6/)
"""

import argparse
import itertools
import json
import math
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

from evaluation.assistant_reserve import _seed, holdout_patients
from evaluation.finetune.tools import audit, kinds, phrasing, workers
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
    "touches",
    "zero_kinds",
]

R6 = R6_DIR  # data/r6 — 커밋 안 함(verify check_r6_months가 같은 폴더를 읽는다)
R6_SKELETONS = R6 / "skeletons_r6.json"
LLM_ROOT = phrasing.LLM_DIR / "r6"  # r6 뼈대 말투 작업·캐시 — 5차 llm/cache.jsonl은 읽지 않는다
POOL_4B = Path(__file__).parent / "out" / "pick_pool_4b-base.jsonl"  # 학습 전 4B 결과(§2.3)
GRPO_TRAIN = Path(__file__).parent / "data" / "grpo_train.jsonl"  # 5차 줄(층·갈래를 읽는다)
SFT6_REFILL_STAGE = "tool_train_sft6_refill"  # 다시 채움 난수 단계(§2.2)
SFT6_FIX_STAGE = "tool_train_sft6_fix"  # 보강 난수 단계(§2.3) — 둘째 재생성은 뒤에 ":2"
FIX_ROUNDS = 2  # 보강 뼈대 재생성 상한(§2.3 — 넘으면 사람에게)
BOOST_ROW_CAP = 1131  # 보강 줄 합 상한(§2.3 — 85층을 다 채울 때)
SLOT_TRIES = (
    4  # 뼈대 자리 하나에 MAX_TRIES의 이 배수까지 — 갈래·턴 종류가 맞는 것만 남겨 더 버린다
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
    5차 줄의 층(kinds.pick_kind) 집합 — audit.check_dev_shapes와 같은 비교, DEV2_GAPS 턴은 뺀다(§2.3)"""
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
        for k in sorted(zero & dev_keys - gaps)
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


def check_cap(targets: dict[str, int]) -> None:
    """보강 줄 합이 BOOST_ROW_CAP을 넘으면 멈춘다(§2.3)"""
    if sum(targets.values()) > BOOST_ROW_CAP:
        total = sum(targets.values())
        raise ValueError(f"보강 줄 합 {total} > 상한 {BOOST_ROW_CAP}(4B RL 설계 §2.3)")


def topup_targets(targets: dict[str, int], existing: list[dict]) -> dict[str, int]:
    """재생성(2회차) 몫 — 층마다 targets에서 이미 있는 보강 뼈대가 센 줄(fix_rows)을 뺀 모자란 줄(올림), 다 찬 층은
    뺀다(§2.3 — 앞 회차 보강 뼈대·다시 채움은 그대로 두고 모자란 만큼만 덧붙인다)"""
    got = Counter()
    for s in existing:
        if "fix" in s:
            got[s["fix"]] += s.get("fix_rows", 0)
    return {k: math.ceil(n - got[k]) for k, n in sorted(targets.items()) if n - got[k] > 0}


def holdout_missing() -> str | None:
    """holdout 환자가 없으면 멈출 까닭(§9.1 — 6차 다시 채움·보강·말투는 dev3·시험지 환자를 피해야 한다)"""
    if holdout_patients():
        return None
    return (
        "holdout 환자가 없습니다 — 먼저 `python -m evaluation.assistant_reserve holdout`으로"
        " dev3·시험지 환자를 떼어 두세요(4B RL 설계 §9.1)"
    )


def write_skeletons(rows: list[dict], path: Path = R6_SKELETONS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ── CLI ─────────────────────────────────────────────────────


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def skeletons_cmd(round_: int, jobs: int) -> int:
    """5차 뼈대·줄·학습 전 4B 결과(읽기만) → 다시 채움 + 보강 뼈대 → R6_SKELETONS. 수만 찍는다. holdout이 없으면
    멈춘다. 2회차부터는 R6_SKELETONS의 뼈대를 그대로 두고 모자란 줄만큼 보강 뼈대를 덧붙인다(id는 이어서)"""
    if why := holdout_missing():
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
            refill, want = [], topup_targets(targets, prev)
        sources = fix_sources(kept, set(want), procs)
        fix = fix_skeletons(
            want,
            conn,
            clinic,
            taken,
            seed,
            sources=sources,
            base=old + prev + refill,
            round_=round_,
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
    print(f"r6 뼈대 {len(out)}개 → {R6_SKELETONS}")
    print(
        f"다시 채움 {sum('refill' in s for s in out)}/{len(touched)}"
        f"(못 뽑음 {rejects['다시 채움 못 함']})"
    )
    print(
        f"보강 {sum('fix' in s for s in out)}개 · 층 {len(targets)}(줄 {sum(targets.values())})"
        f" · 이번 몫 {sum(want.values())}줄 · 모자람 {rejects['보강 모자람(줄)']}줄"
        f" · 재생성 {round_}/{FIX_ROUNDS}"
    )
    print(f"정답 계산에서 버린 수 {len(errors)} · 시험 달 닿아 버린 수 {len(leaked)}")
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common(12)))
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
                "--round", type=int, default=1, help=f"보강 재생성 차례(≤{FIX_ROUNDS})"
            )
    sp = sub.add_parser("split")
    sp.add_argument("--size", type=int, default=phrasing.CHUNK_SIZE)
    sub.add_parser("import")
    args = parser.parse_args(argv)
    if args.cmd == "skeletons":
        return skeletons_cmd(args.round, args.jobs)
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

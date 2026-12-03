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

  python -m evaluation.finetune.tools.probe skeletons   # → data/r6/skeletons_probe.json
"""

import argparse
import itertools
import json
import math
import random
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from backend import assistant_tools
from evaluation.assistant_reserve import _seed, holdout_patients, largest_remainder
from evaluation.finetune.tools import capture, grpo_pool, kinds
from evaluation.finetune.tools import round6 as r6
from evaluation.finetune.tools import skeletons as sks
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
    1,500, 아니면 1,200 몫(못 채운 갈래의 모자란 수는 F1·F5가 채움이 몫을 넘는 만큼 합쳐 받는다 — 한쪽이 못 받으면 다른
    쪽이 받는다) — 받을 여유가 없으면 모자란 만큼 줄어 채운 수가 된다. 1,200 아래로 내려가도 규칙은 그대로(그 수로 두고 검정력을 다시 계산해 적는다)"""
    full = quotas(PROBE_TARGET)
    if all(fill.get(f, 0) >= q for f, q in full.items()):
        return PROBE_TARGET
    base = quotas(PROBE_FLOOR)
    short = sum(max(0, q - fill.get(f, 0)) for f, q in base.items())
    room = sum(
        max(0, fill.get(f, 0) - base[f]) for f in SHARE_FAMILIES
    )  # F1·F5가 합쳐 받을 수 있는 수
    return sum(min(q, fill.get(f, 0)) for f, q in base.items()) + min(short, room)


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
                for x in lines(got, rejects):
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
    inside = keep
    r6.write_skeletons(inside, PROBE_SKELETONS)
    fill = Counter(s["family"] for s in inside)
    print(
        f"시험지 뼈대 {len(inside)}개(뽑은 수 {len(rows)}, 정답 계산 탈락 {len(errors)}, 달·환자 밖 {out_of}) → {PROBE_SKELETONS}"
    )
    print("갈래별 채움:", {f: fill[f] for f in FAMILY_QUOTA_1200}, "· 목표 뼈대:", need())
    print(f"크기 규칙 → 처음 보는 말투 {size_rule(fill)}문항")
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common(12)))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("skeletons")
    sp.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args(argv)
    return skeletons_cmd(args.jobs)


if __name__ == "__main__":
    sys.exit(main())


def prompt_dev_phrases(prompt: str, texts: list[str]) -> list[str]:
    """지시 글에 그대로 들어 있는 texts(dev·dev2 직원 말)의 절 — 이름·날짜·시술을 뺀 8자 이상 조각(grpo_pool.dev2_phrases
    방식, 공백 없앤 꼴). 빈 목록이면 지시에 dev 문장의 절이 없다(§6.3)"""
    procs = (*(p["name"] for p in PROCEDURES), *sks.PROC_AMBIGUOUS, *sks.PROC_UNKNOWN)
    phrases = grpo_pool.dev2_phrases(texts, procs)
    flat = "".join(prompt.split())
    return sorted(p for p in phrases if p in flat)

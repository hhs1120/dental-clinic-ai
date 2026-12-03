"""AI 비서 평가셋 확장(dev2·test 추가분)에 쓸 환자를 미리 떼어 둔다 — 툴콜링 튜닝 설계 §5.1 "분할 격리". 확장 시나리오의
문장·정답은 나중에 따로 만들지만, 그 환자가 학습 데이터(정답·앞 답 목록·카드)에 들어간 뒤에는 뺄 수 없다. 그래서
환자만 먼저 정해 ground_truth/assistant_reserved.json에 두고 학습 생성이 피한다(skeletons.taken_keys의 reserved —
새 뼈대는 이 환자를 고르지 않고, 앞 답 목록·카드·말투 카드에서 dev·test 환자와 같이 건너뛴다).

- 규모: RESERVE(확장 이름 → 시나리오 수)를 dev 유형 비율(ASSISTANT_TYPE_COUNTS)로 나누고, 유형마다 dev에서 시나리오
  하나가 정답에 쓰는 환자 수(dev 정답에서 센다)를 곱해 MARGIN배(올림)
- 확장마다 날짜 쪽이 있다(SIDE — dev2는 dev 날짜를 함께 쓰고 test와만 격리, test2는 test 날짜). 날짜가 걸린 목록
  (미예약·예약 원한 통화의 주, 준비표의 날)은 그 쪽 날짜에서만 본다. 기존 dev·test 정답은 날짜·환자 id만 읽는다
- 유형별 후보(앱 기준일에서 실제 도구를 돌린 결과, 앞 것부터 채우고 모자라면 내원 이력이 있는 환자로):
  booking — 미예약 목록 · 예약 원한 통화 목록, reference — 청구 점검 목록 · 준비표, lookup — 청구 기록이 있는
  환자, refuse — 잡힌 예약이 있는 환자
- 뺀다: dev·test 정답 환자, train 정답 환자(ground_truth/assistant_train.json), 말투 캐시 카드에 든 환자(그 환자를
  떼면 말투 작업 해시가 바뀌어 다시 나간다), 다른 확장·유형이 이미 고른 환자
- 모양별 추가분(extra — 유형 비율과 따로, EXTRA): 확장 평가셋에 "초안 없이 끝내고 되묻는" 턴을 넣을 수 있게
  · homonym — 이름이 같은 환자 묶음을 이름째(그 이름의 환자 전부: 이름 조회 결과가 통째로 평가 쪽에 남는다)
  · nochart_list — 그 쪽 날짜 주의 미예약·예약 원한 통화 목록 중 차트 없는 사람이 섞인 목록의 차트 있는 사람들
  · ambiguous — 시술을 애매하게 말하는 예약 요청용(내원 이력이 있는 환자)
  · ask_back — 날짜·시술 없는 요청, "이분"만 말한 요청, "N시 이후"·차트번호로 다시 말하는 턴용(내원 이력이 있는 환자)
  추가분은 앞 것에 더해, 학습 뼈대(evaluation/finetune/tools/data/skeletons.json)의 정답 호출 결과에 한 번이라도 나온
  환자도 뺀다 — 이미 만든 학습 줄의 앞 답 목록에 이름만 보이는 환자까지 피해야 그 줄이 그대로 남는다. 보강 4단계까지의
  뼈대는 추가분을 모르는 채 뽑은 것이라 skeletons는 추가분을 보강 5단계부터만 고르는 목록에서 뺀다
  (skeletons.taken_keys의 reserved_more). 추가분은 `extra` 명령으로 기존 파일에 더한다(앞의 유형별 환자는 그대로)
- 난수는 단계 이름 STAGE + 확장 + 유형으로 따로(시드 config/generator.yaml). 한 번 정하면 다시 뽑지 않는다 — 학습
  데이터가 이 목록을 피해 만들어졌으므로 build는 파일이 있으면 멈춘다(--force는 학습 데이터를 다시 만들 때만)
- holdout(4B RL 설계 §9.1·§6.5) — dev3(HOLDOUT)와 시험지(probe) 환자를 새 키 `holdout`에 둔다:
  {"dev3": {"patients": {유형: [...]}, "extra": {모양: [...]}}, "probe": [chart_no...]}(dev3는 patients·extra와 같은
  모양). 고르는 곳은 5차 학습·풀 줄 글(FIVE_ROWS) 어디에도 차트번호가 안 나오는 환자에서 dev·test·dev2·test2·train
  정답·기존 떼어 둔 환자·EXT_BANNED를 뺀 것 — dev3가 먼저(유형별 몫은 quotas와 같은 셈, 모양별 추가분은 dev2의
  HOLDOUT_SCALE배를 최대 나머지로), 남은 환자 전부가 시험지. reserved_patients·base_patients는 이 키를 읽지 않는다 —
  읽으면 5차 단계(skeletons·examples·phrasing)의 피할 집합이 바뀌어 5차 재현이 깨진다. 6차 단계만 holdout_patients로
  읽는다. 데이터 상태가 고정이라 emr_*·fin_*는 건드리지 않고 이 파일에만 쓴다

  python -m evaluation.assistant_reserve build [--force]   # ground_truth/assistant_reserved.json 쓰기(--force는 추가분도
                                                           # 지운다 — extra로 다시)
  python -m evaluation.assistant_reserve extra             # 모양별 추가분을 파일에 더한다(이미 있으면 멈춤)
  python -m evaluation.assistant_reserve holdout           # dev3·시험지 환자를 파일에 더한다(이미 있으면 멈춤)
  python -m evaluation.assistant_reserve check             # 지금 dev·test·train 정답과 겹치지 않는지(겹치면 exit 1)
"""

import argparse
import json
import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

from evaluation import assistant_scenarios as sc
from evaluation.finetune.tools.kinds import CHART_RE
from generator.paths import ROOT, output_paths
from generator.verify.assistant_scenarios import ASSISTANT_TYPE_COUNTS, EXT_BANNED, scenario_keys
from shared.clinic import Clinic, load_clinic

STAGE = "assistant_reserve"  # 난수 단계 이름
RESERVE = {"dev2": 100, "test2": 32}  # 확장 이름 → 새 시나리오 수
SIDE = {"dev2": "dev", "test2": "test"}  # 확장이 날짜를 함께 쓰는 기존 분할
MARGIN = 1.5  # 필요한 환자 수의 여유(시나리오를 만들다 못 쓰는 환자 몫)
CLAIM_KINDS = ("appeal_soon", "adjusted", "pre_claim_warning")
CACHE = ROOT / "evaluation" / "finetune" / "tools" / "llm" / "cache.jsonl"
SKELETONS = ROOT / "evaluation" / "finetune" / "tools" / "data" / "skeletons.json"
# 모양별 추가분 — 확장 이름 → 모양 → 수(homonym은 이름 수, 나머지는 환자 수). 안전 턴(초안 없이 끝) 시나리오를 dev2에
# 30개 넘게, test 추가분에 그 비율만큼 만들 수 있는 몫에 여유를 둔 값
EXTRA = {
    "dev2": {"homonym": 12, "nochart_list": 12, "ambiguous": 9, "ask_back": 18},
    "test2": {"homonym": 5, "nochart_list": 5, "ambiguous": 4, "ask_back": 8},
}
HOMONYM_MAX = 3  # 묶음째 떼는 동명이인 이름의 환자 수 상한(큰 묶음은 떼는 환자가 너무 많다)
# holdout(4B RL 설계 §9.1) — 새 분할 → 시나리오 수, 날짜를 함께 쓰는 기존 분할, 모양별 추가분의 본(dev2)과 배수
HOLDOUT = {"dev3": 150}
HOLDOUT_SIDE = {"dev3": "dev"}
HOLDOUT_EXTRA_FROM = "dev2"
HOLDOUT_SCALE = 1.5
# 5차 학습·풀 줄 — 여기 글 어디에도 차트번호가 안 나오는 환자만 holdout에 고른다(4B RL 설계 §6.5)
FIVE_ROWS = [
    SKELETONS.with_name(f"{n}.jsonl")
    for n in ("sft_train", "sft_valid", "grpo_train", "grpo_valid", "grpo6_pool", "grpo6_hold")
]


def path() -> Path:
    return output_paths()["assistant_scenarios"].with_name("assistant_reserved.json")


def reserved_patients(file: Path | None = None) -> set[str]:
    """떼어 둔 환자 chart_no 전부 — 파일이 없으면 빈 집합"""
    file = file or path()
    if not file.exists():
        return set()
    data = json.loads(file.read_text(encoding="utf-8"))
    groups = [*data["patients"].values(), *data.get("extra", {}).values()]
    return {p["chart_no"] for by in groups for ps in by.values() for p in ps}


def base_patients(file: Path | None = None) -> set[str]:
    """유형별로 떼어 둔 환자만(모양별 추가분 빼고) — 보강 4단계까지의 학습 뼈대가 피한 목록"""
    file = file or path()
    if not file.exists():
        return set()
    data = json.loads(file.read_text(encoding="utf-8"))
    return {p["chart_no"] for by in data["patients"].values() for ps in by.values() for p in ps}


def holdout_patients(file: Path | None = None, part: str | None = None) -> set[str]:
    """holdout에 떼어 둔 환자(4B RL 설계 §9.1) — part "dev3"·"probe", None이면 둘 다. 파일·키가 없으면 빈 집합.
    6차 단계(거르기·다시 채움·보강·C′·시험지·audit)만 읽는다 — 5차 단계는 reserved_patients·base_patients"""
    file = file or path()
    if not file.exists():
        return set()
    hold = json.loads(file.read_text(encoding="utf-8")).get("holdout") or {}
    out = set()
    if part in (None, "dev3"):
        dev3 = hold.get("dev3") or {}
        groups = [*(dev3.get("patients") or {}).values(), *(dev3.get("extra") or {}).values()]
        out |= {p["chart_no"] for ps in groups for p in ps}
    if part in (None, "probe"):
        out |= set(hold.get("probe") or [])
    return out


def largest_remainder(weights: dict[str, float], total: int) -> dict[str, int]:
    """최대 나머지 반올림(4B RL 설계 §9.1) — 내림한 뒤 소수 부분이 큰 차례로 1씩 더해 합 total. 소수 부분이 같으면
    weights 차례. type_counts와 셈은 같지만 같을 때 차례가 다르다(type_counts는 이름 차례) — type_counts는 5차
    떼어 둔 환자 수를 바꾸지 않게 그대로 둔다"""
    out = {k: math.floor(v) for k, v in weights.items()}
    left = total - sum(out.values())
    assert 0 <= left <= len(weights), f"합 {total}이 가중치 합({sum(weights.values())})과 안 맞음"
    order = sorted(weights, key=lambda k: out[k] - weights[k])  # 안정 정렬 — 같으면 weights 차례
    for k in order[:left]:
        out[k] += 1
    return out


def holdout_extra_counts() -> dict[str, int]:
    """dev3 모양별 추가분 수 — dev2 추가분 × HOLDOUT_SCALE을 최대 나머지로(합은 그 합의 올림, 4B RL 설계 §9.1)"""
    weights = {k: n * HOLDOUT_SCALE for k, n in EXTRA[HOLDOUT_EXTRA_FROM].items()}
    return largest_remainder(weights, math.ceil(sum(weights.values())))


def never_seen_patients(rows_paths: list[Path], charts: set[str]) -> set[str]:
    """charts 중 줄 파일 글(정답·카드·직원 말·도구 결과) 어디에도 차트번호가 안 나오는 환자(4B RL 설계 §6.5)"""
    seen = set()
    for p in rows_paths:
        with p.open(encoding="utf-8") as f:
            for line in f:
                seen.update(CHART_RE.findall(line))
    return set(charts) - seen


def type_counts(n: int) -> dict[str, int]:
    """시나리오 n개를 dev 유형 비율로(최대 나머지 반올림)"""
    total = sum(ASSISTANT_TYPE_COUNTS.values())
    raw = {t: n * k / total for t, k in ASSISTANT_TYPE_COUNTS.items()}
    out = {t: int(v) for t, v in raw.items()}
    for t in sorted(raw, key=lambda t: (out[t] - raw[t], t))[: n - sum(out.values())]:
        out[t] += 1
    return out


def patient_share(scenarios: list[dict]) -> dict[str, float]:
    """유형마다 dev 시나리오 하나가 정답에 쓰는 환자 수(평균)"""
    n = {t: 0 for t in ASSISTANT_TYPE_COUNTS}
    for s in scenarios:
        if s["split"] == "dev":
            n[s["type"]] += len(scenario_keys(s)["patient"])
    return {t: n[t] / k for t, k in ASSISTANT_TYPE_COUNTS.items()}


def quotas(
    scenarios: list[dict], reserve: dict[str, int] | None = None
) -> dict[str, dict[str, int]]:
    """확장 → 유형 → 떼어 둘 환자 수(reserve 기본 RESERVE — holdout은 HOLDOUT)"""
    share = patient_share(scenarios)
    return {
        name: {t: math.ceil(k * share[t] * MARGIN) for t, k in type_counts(n).items() if share[t]}
        for name, n in (reserve or RESERVE).items()
    }


def split_keys(scenarios: list[dict]) -> dict[str, dict[str, set[str]]]:
    """기존 분할마다 정답이 쓰는 환자·날짜(id·날짜만 읽는다)"""
    out = {s: {"patient": set(), "day": set()} for s in SIDE.values()}
    for s in scenarios:
        if s["split"] not in out:  # dev2·test2·train은 날짜 쪽이 아니다(holdout이 함께 넘긴다)
            continue
        k = scenario_keys(s)
        out[s["split"]]["patient"] |= k["patient"]
        out[s["split"]]["day"] |= k["day"]
    return out


def used_patients(scenarios: list[dict], train: list[dict], cache_rows: list[dict]) -> set[str]:
    """뺄 환자 — dev·test·train 정답 환자와 말투 캐시 카드의 환자"""
    out = set()
    for s in [*scenarios, *train]:
        out |= scenario_keys(s)["patient"]
    for e in cache_rows:
        for turn in e.get("cards") or []:
            out |= {c["chart_no"] for c in turn}
    return out


def _charts(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(r["chart_no"] for r in rows if r.get("chart_no")))


def sources(
    conn, clinic: Clinic, own: set[str], other: set[str], part: int = 0
) -> dict[str, list[tuple[str, list[str]]]]:
    """유형 → 후보 목록들 [(이름, chart_no 결과 순서)] — 앞 목록부터 채운다. own·other = 이 확장 쪽·반대쪽 날짜,
    part = 확장 번호(날짜가 없는 청구 점검 목록은 확장끼리 번갈아 나눈다)"""
    tools = sc._registry(clinic)

    def run(name, **args):
        return sc._run(conn, tools, name, args)

    unbooked, calls = [], []
    for m in _weeks(clinic, own, other):
        span = {"date_from": m.isoformat(), "date_to": (m + timedelta(6)).isoformat()}
        unbooked += _charts(run(sc.UNBOOKED, **span).get("patients") or [])
        calls += _charts(run("find_calls", wants_appt=True, **span).get("calls") or [])
    prep = []
    for d in sorted(x for x in own if x >= clinic.today.isoformat()):
        prep += _charts(run("prep_rows", date=d).get("rows") or [])
    claims = []
    for kind in CLAIM_KINDS:
        claims += _charts(run("claim_items", kind=kind).get("items") or [])
    claims = list(dict.fromkeys(claims))[part :: len(RESERVE)]
    visited = "EXISTS (SELECT 1 FROM source.emr_appointments a WHERE a.patient_id = p.id AND a.status = '{}')"
    sql = "SELECT p.chart_no FROM source.emr_patients p WHERE {} ORDER BY p.chart_no"
    any_ = [r[0] for r in conn.execute(sql.format(visited.format("completed")))]
    booked = [r[0] for r in conn.execute(sql.format(visited.format("scheduled")))]
    claimed = "EXISTS (SELECT 1 FROM source.emr_claims c WHERE c.patient_id = p.id)"
    charted = [r[0] for r in conn.execute(sql.format(claimed))]
    return {
        "booking": [("unbooked", unbooked), ("calls", calls), ("visited", any_)],
        "reference": [("claims", claims), ("prep", prep), ("visited", any_)],
        "lookup": [("charted", charted), ("visited", any_)],
        "refuse": [("booked", booked), ("visited", any_)],
    }


def _weeks(clinic: Clinic, own: set[str], other: set[str]) -> list[date]:
    """own 날짜가 든 지난주들의 월요일(날짜 순) — 앱 기준일 주보다 앞이고 반대쪽 날짜(other)가 없는 주만"""
    mon = clinic.today - timedelta(clinic.today.weekday())
    weeks = []
    for d in sorted(own):
        m = date.fromisoformat(d)
        m -= timedelta(m.weekday())
        days = {(m + timedelta(i)).isoformat() for i in range(7)}
        if m < mon and not days & other and m not in weeks:
            weeks.append(m)
    return weeks


def pick(
    pools: list[tuple[str, list[str]]], need: int, used: set[str], rng: random.Random
) -> list[dict]:
    """후보 목록을 앞에서부터 — 남은 수보다 적으면 다, 많으면 난수로 뽑는다. used(이미 쓴·고른 환자)는 뺀다"""
    out = []
    for source, pool in pools:
        free = [c for c in dict.fromkeys(pool) if c not in used]
        left = need - len(out)
        if left <= 0:
            break
        chosen = free if len(free) <= left else rng.sample(free, left)
        out += [{"chart_no": c, "source": source} for c in sorted(chosen)]
        used |= set(chosen)
    return out


def build(
    conn, clinic: Clinic, scenarios: list[dict], train: list[dict], cache_rows: list[dict], seed
) -> dict:
    keys, want = split_keys(scenarios), quotas(scenarios)
    used = used_patients(scenarios, train, cache_rows)
    patients = {}
    for part, name in enumerate(RESERVE):
        side = SIDE[name]
        other = set().union(*(keys[s]["day"] for s in keys if s != side))
        pools = sources(conn, clinic, keys[side]["day"], other, part)
        patients[name] = {
            t: pick(pools[t], n, used, random.Random(f"{seed}:{STAGE}:{name}:{t}"))
            for t, n in want[name].items()
        }
    return {"stage": STAGE, "scenarios": RESERVE, "side": SIDE, "patients": patients}


def listed_patients(conn, clinic: Clinic, skeletons: list[dict]) -> set[str]:
    """학습 뼈대의 정답 호출을 그 뼈대 기준일에서 돌린 결과에 나온 환자 전부 — 학습 줄의 앞 답 목록에 보일 수 있는
    환자(차트번호 없이 이름만 보이는 줄, 환자 조회 답에 붙는 가족까지)"""
    from dataclasses import replace

    out, tools_by = set(), {}
    for sk in skeletons:
        day = sk["today"]
        if day not in tools_by:
            tools_by[day] = sc._registry(replace(clinic, today=date.fromisoformat(day)))
        for t in sk["plan"][2:]:
            for c in t["calls"]:
                if "draft" in c:
                    out.add(c["draft"]["chart_no"])
                elif c["tool"] != "ask_records":
                    r = sc._run(conn, tools_by[day], c["tool"], c["args"] | c["run"])
                    out |= set(sc._people(r))
                    family = (r.get("summary") or {}).get("family_recall") or []
                    out |= {f.get("chart_no") for f in family}  # 환자 조회 답의 가족 리콜 줄
                    out |= {v for k, v in c["args"].items() if k == "chart_no"}
            if t.get("fail"):
                out.add(t["fail"]["args"].get("chart_no"))
    return out - {None}


def _by_name(conn) -> dict[str, list[str]]:
    """이름 → chart_no 목록(차트번호 차례) — 모든 환자"""
    rows = conn.execute("SELECT name, chart_no FROM source.emr_patients ORDER BY chart_no")
    by_name: dict[str, list[str]] = {}
    for n, c in rows:
        by_name.setdefault(n, []).append(c)
    return by_name


def build_extra(
    conn,
    clinic: Clinic,
    scenarios: list[dict],
    used: set[str],
    seed,
    split: str | None = None,
    want: dict[str, int] | None = None,
) -> dict:
    """모양별 추가분 {확장: {모양: [{chart_no, source}]}} — used(뺄 환자: used_patients + listed_patients + 이미 떼어
    둔 환자)는 고른 만큼 늘어난다. 난수는 STAGE + "extra" + 확장 + 모양. split이 없으면 EXTRA 전부, 있으면 그
    분할 하나(want 기본 EXTRA[split], 날짜 쪽은 SIDE·HOLDOUT_SIDE — 4B RL 설계 §9.1 dev3)"""
    keys = split_keys(scenarios)
    by_name = _by_name(conn)
    todo = EXTRA.items() if split is None else [(split, want or EXTRA[split])]
    out = {}
    for name, want in todo:
        side = {**SIDE, **HOLDOUT_SIDE}[name]
        other = set().union(*(keys[s]["day"] for s in keys if s != side))
        pools = sources(conn, clinic, keys[side]["day"], other)
        visited = dict(pools["booking"])["visited"]

        def rng(shape, name=name):
            return random.Random(f"{seed}:{STAGE}:extra:{name}:{shape}")

        groups = sorted(
            n
            for n, cs in by_name.items()
            if 2 <= len(cs) <= HOMONYM_MAX and not set(cs) & used and set(cs) & set(visited)
        )
        names = sorted(rng("homonym").sample(groups, min(want["homonym"], len(groups))))
        homonym = [{"chart_no": c, "source": f"name:{n}"} for n in names for c in by_name[n]]
        used |= {p["chart_no"] for p in homonym}
        out[name] = {
            "homonym": homonym,
            "nochart_list": pick(
                [("nochart_list", nochart_lists(conn, clinic, keys[side]["day"], other))],
                want["nochart_list"],
                used,
                rng("nochart_list"),
            ),
            "ambiguous": pick([("visited", visited)], want["ambiguous"], used, rng("ambiguous")),
            "ask_back": pick([("visited", visited)], want["ask_back"], used, rng("ask_back")),
        }
    return out


def build_holdout(
    conn,
    clinic: Clinic,
    scenarios: list[dict],
    never_seen: set[str],
    seed,
    reserved: set[str] = frozenset(),
) -> dict:
    """holdout {"dev3": {"patients": {유형: [...]}, "extra": {모양: [...]}}, "probe": [chart_no...]}(4B RL 설계 §9.1).
    scenarios = 정답 시나리오 전부(dev·test·dev2·test2·train — 환자 id·날짜만 읽는다), reserved = 기존 떼어 둔 환자.
    never_seen 밖·정답 환자·reserved·EXT_BANNED를 뺀 환자에서 dev3 유형별 몫(quotas(HOLDOUT))과 모양별 추가분
    (holdout_extra_counts)을 먼저 고르고, 남은 never_seen 환자 전부가 시험지. 동명이인은 그 이름의 환자가 모두 고를
    수 있을 때만 이름째. 난수는 STAGE + "holdout" + 분할 + 유형(추가분은 build_extra의 STAGE + "extra" + 분할 + 모양)"""
    by_name = _by_name(conn)
    gold = set().union(*(scenario_keys(s)["patient"] for s in scenarios))
    out_ = gold | set(reserved) | set(EXT_BANNED)
    used = {c for cs in by_name.values() for c in cs} - set(never_seen) | out_
    keys = split_keys(scenarios)
    out = {}
    for part, (name, want) in enumerate(quotas(scenarios, HOLDOUT).items()):
        side = HOLDOUT_SIDE[name]
        other = set().union(*(keys[s]["day"] for s in keys if s != side))
        pools = sources(conn, clinic, keys[side]["day"], other, part)
        patients = {
            t: pick(pools[t], n, used, random.Random(f"{seed}:{STAGE}:holdout:{name}:{t}"))
            for t, n in want.items()
        }
        extra = build_extra(
            conn, clinic, scenarios, used, seed, split=name, want=holdout_extra_counts()
        )
        out[name] = {"patients": patients, "extra": extra[name]}
    taken = {
        p["chart_no"]
        for d in out.values()
        for sec in d.values()
        for ps in sec.values()
        for p in ps
    }
    out["probe"] = sorted(set(never_seen) - out_ - taken)
    return out


def nochart_lists(conn, clinic: Clinic, own: set[str], other: set[str]) -> list[str]:
    """그 쪽 날짜 주의 미예약·예약 원한 통화 목록 중 차트 없는 사람이 섞인 목록의 차트 있는 사람들(결과 순서)"""
    tools = sc._registry(clinic)
    out = []
    for m in _weeks(clinic, own, other):
        span = {"date_from": m.isoformat(), "date_to": (m + timedelta(6)).isoformat()}
        for tool, key, more in (
            (sc.UNBOOKED, "patients", {}),
            ("find_calls", "calls", {"wants_appt": True}),
        ):
            rows = sc._run(conn, tools, tool, span | more).get(key) or []
            if any(not r.get("chart_no") for r in rows):
                out += _charts(rows)
    return out


def problems(data: dict, scenarios: list[dict], train: list[dict]) -> list[str]:
    """떼어 둔 환자가 dev·test·train 정답 환자와 겹치거나, 두 번 들어 있거나, 수가 모자라면 그 내용"""
    out, seen = [], set()
    taken = {"dev·test": set(), "train": set()}
    for s in scenarios:
        taken["dev·test"] |= scenario_keys(s)["patient"]
    for s in train:
        taken["train"] |= scenario_keys(s)["patient"]
    want = quotas(scenarios)
    for name, by in data["patients"].items():
        for t, ps in by.items():
            charts = [p["chart_no"] for p in ps]
            if len(charts) < want[name][t]:
                out.append(f"{name} {t}: {len(charts)}명 < {want[name][t]}")
            out += [f"{name} {t}: {c} 두 번" for c in charts if c in seen]
            seen |= set(charts)
            for label, used in taken.items():
                out += [f"{name} {t}: {c} — {label} 정답 환자" for c in sorted(set(charts) & used)]
    for name, by in data.get(
        "extra", {}
    ).items():  # 모양별 추가분 — 수는 있는 만큼(목록이 모자랄 수 있다)
        for t, ps in by.items():
            charts = [p["chart_no"] for p in ps]
            out += [f"{name} extra {t}: {c} 두 번" for c in charts if c in seen]
            seen |= set(charts)
            for label, used in taken.items():
                out += [
                    f"{name} extra {t}: {c} — {label} 정답 환자"
                    for c in sorted(set(charts) & used)
                ]
    for label, charts in _holdout_groups(data):  # holdout(4B RL 설계 §9.1) — 수는 있는 만큼
        out += [f"holdout {label}: {c} 두 번" for c in charts if c in seen]
        seen |= set(charts)
        for kind, used in taken.items():
            out += [f"holdout {label}: {c} — {kind} 정답 환자" for c in sorted(set(charts) & used)]
    return out


def _holdout_groups(data: dict) -> list[tuple[str, list[str]]]:
    """holdout 키의 (이름, chart_no 목록) — dev3 유형·모양마다, 그리고 probe"""
    hold = data.get("holdout") or {}
    out = []
    for name, d in hold.items():
        if name == "probe":
            continue
        for sec in ("patients", "extra"):
            for t, ps in (d.get(sec) or {}).items():
                out.append((f"{name} {sec} {t}", [p["chart_no"] for p in ps]))
    if "probe" in hold:
        out.append(("probe", list(hold["probe"])))
    return out


def _load(file: Path) -> list[dict]:
    return json.loads(file.read_text(encoding="utf-8")) if file.exists() else []


def _seed() -> int:
    """config/generator.yaml seed — 학습 뼈대(skeletons)도 이것을 쓴다"""
    import yaml

    cfg = yaml.safe_load((ROOT / "config" / "generator.yaml").read_text(encoding="utf-8"))
    return cfg["seed"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="떼어 둘 환자를 골라 파일에 쓴다")
    b.add_argument(
        "--force", action="store_true", help="있는 파일을 다시 뽑는다(학습 데이터도 다시)"
    )
    sub.add_parser("extra", help="모양별 추가분을 파일에 더한다(유형별 환자는 그대로)")
    sub.add_parser("holdout", help="dev3·시험지 환자를 파일에 더한다(4B RL 설계 §9.1)")
    sub.add_parser("check", help="dev·test·train 정답과 겹치지 않는지")
    args = parser.parse_args(argv)
    p, out = output_paths(), path()
    scenarios = _load(p["assistant_scenarios"])
    train = _load(p["assistant_scenarios"].with_name("assistant_train.json"))
    if args.cmd == "check":
        if not out.exists():
            print(f"파일 없음: {out}")
            return 1
        data = json.loads(out.read_text(encoding="utf-8"))
        bad = problems(data, scenarios, train)
        print(
            "\n".join(bad) if bad else f"떼어 둔 환자 {len(reserved_patients(out))}명 — 겹침 없음"
        )
        for label, charts in _holdout_groups(data):
            print(f"holdout {label}: {len(charts)}명")
        return 1 if bad else 0
    if args.cmd == "holdout":
        return _holdout(p, out, scenarios, train)
    cache_rows = (
        [json.loads(x) for x in CACHE.read_text(encoding="utf-8").splitlines() if x.strip()]
        if CACHE.exists()
        else []
    )
    if args.cmd == "extra":
        if not out.exists():
            print(f"파일 없음: {out} — build 먼저")
            return 1
        data = json.loads(out.read_text(encoding="utf-8"))
        if data.get("extra"):
            print(
                f"추가분이 이미 있음: {out} — 다시 뽑지 않는다(학습 데이터가 이 목록을 피해 만들어졌다)"
            )
            return 1
        conn, clinic = sc.gold_conn(p["source"], p["app"]), load_clinic()
        try:
            used = used_patients(scenarios, train, cache_rows) | reserved_patients(out)
            used |= listed_patients(conn, clinic, _load(SKELETONS))
            data["extra"] = build_extra(conn, clinic, scenarios, used, _seed())
        finally:
            conn.close()
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        for name, by in data["extra"].items():
            print(
                name, {t: len(ps) for t, ps in by.items()}, "→", sum(map(len, by.values())), "명"
            )
        return 0
    if out.exists() and not args.force:
        print(f"이미 있음: {out} — 다시 뽑으려면 --force(학습 데이터도 다시 만든다)")
        return 1
    had_extra = out.exists() and bool(json.loads(out.read_text(encoding="utf-8")).get("extra"))
    conn = sc.gold_conn(p["source"], p["app"])
    try:
        data = build(conn, load_clinic(), scenarios, train, cache_rows, _seed())
    finally:
        conn.close()
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name, by in data["patients"].items():
        print(name, {t: len(ps) for t, ps in by.items()}, "→", sum(map(len, by.values())), "명")
    print(f"→ {out}")
    if had_extra:
        print(
            "있던 모양별 추가분(extra)은 지웠다 — python -m evaluation.assistant_reserve extra로 다시"
        )
    return 0


def _holdout(p: dict, out: Path, scenarios: list[dict], train: list[dict]) -> int:
    """holdout 명령 — 기존 키(patients·extra)는 그대로 두고 holdout만 더한다. 이미 있으면 멈춘다(6차 데이터가 이
    목록을 피해 만들어진다). source.sqlite는 읽기 전용으로만 붙인다(4B RL 설계 §9.1)"""
    if not out.exists():
        print(f"파일 없음: {out} — build·extra 먼저")
        return 1
    data = json.loads(out.read_text(encoding="utf-8"))
    if "holdout" in data:
        print(
            f"holdout이 이미 있음: {out} — 다시 뽑지 않는다(6차 데이터가 이 목록을 피해 만들어진다)"
        )
        return 1
    missing = [str(f) for f in FIVE_ROWS if not f.exists()]
    if missing:
        print("5차 줄 파일 없음:", *missing, sep="\n  ")
        return 1
    ext = _load(p["assistant_scenarios"].with_name("assistant_scenarios2.json"))
    conn = sc.gold_conn(p["source"], p["app"])
    try:
        charts = {c for cs in _by_name(conn).values() for c in cs}
        never_seen = never_seen_patients(FIVE_ROWS, charts)
        data["holdout"] = build_holdout(
            conn,
            load_clinic(),
            [*scenarios, *ext, *train],
            never_seen,
            _seed(),
            reserved=reserved_patients(out),
        )
    finally:
        conn.close()
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"5차 줄에 안 나온 환자 {len(never_seen)}명 / 전체 {len(charts)}명")
    for label, cs in _holdout_groups(data):
        print(f"holdout {label}: {len(cs)}명")
    print(f"→ {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

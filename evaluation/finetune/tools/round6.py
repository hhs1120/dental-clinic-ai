"""6차 순수 함수 — 시험 전용 달 닿음·학습 전 4B 0점 층·보강 대상(4B RL 설계 §2.2·§2.3).

달 닿음 판정은 generator/verify/assistant_scenarios.py의 `touches_probe_months` 하나를 부른다.
0점 층·보강 대상은 5차 산출물을 읽기만 하고 고치지 않는다.
"""

import json
from collections import defaultdict
from pathlib import Path

from evaluation.finetune.tools import audit, kinds
from evaluation.finetune.tools.grpo_pick import TOP, signal
from generator.verify.assistant_scenarios import PROBE_MONTHS, touches_probe_months

__all__ = ["PROBE_MONTHS", "dev_kinds", "fix_targets", "touches", "zero_kinds"]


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

"""툴콜링 학습 데이터 빌드의 일꾼 프로세스 — 튜닝 설계 §5.2. 줄·뼈대마다 독립인 정답 계산(도구 실행·대본 잡기)만
나눠 돌린다. 뽑기·변형 고르기·난수는 부르는 쪽(주 프로세스)이 지금과 같은 차례로 하고, 결과는 원래 차례로 모은다 —
일꾼 수와 상관없이 결과가 같다.

- 일꾼마다 정답 계산 연결(gold_conn)을 따로 연다. 대본 잡기(capture)는 시나리오마다 새 임시 DB라 초안 쓰기가 섞이지
  않는다
- jobs 1이면 일꾼 없이 부르는 쪽 프로세스에서 차례로(pool None)
"""

import os
import pickle
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path

from evaluation.assistant_scenarios import _registry, _run, gold_conn
from evaluation.finetune.tools.capture import capture
from shared.clinic import Clinic


def default_jobs() -> int:
    """기본 일꾼 수 — 코어 수 − 2(최소 1)"""
    return max(1, (os.cpu_count() or 1) - 2)


_STATE: dict = {}  # 일꾼 프로세스마다 {conn, clinic, app_db, source_db, tools: {기준일: 도구}}


def _init(source_db: Path, app_db: Path, clinic: Clinic) -> None:
    _STATE.clear()
    _STATE.update(
        conn=gold_conn(source_db, app_db),
        clinic=clinic,
        app_db=app_db,
        source_db=source_db,
        tools={},
    )


def pool(
    jobs: int, *, source_db: Path, app_db: Path, clinic: Clinic
) -> ProcessPoolExecutor | None:
    """일꾼 jobs개(각자 정답 계산 연결) — jobs 1 이하면 None(부르는 쪽에서 차례로)"""
    if jobs <= 1:
        return None
    return ProcessPoolExecutor(
        max_workers=jobs, initializer=_init, initargs=(source_db, app_db, clinic)
    )


def state() -> dict:
    return _STATE


def run_tool(item: tuple[str, str, dict]) -> bytes | None:
    """(기준일, 도구, 인자) → 정답 연결로 돌린 결과(pickle — 받는 쪽이 쓸 때마다 새로 푼다). 예외면 None(부르는 쪽이
    그 자리에서 다시 돌려 같은 예외를 낸다)"""
    today, tool, args = item
    tools = _STATE["tools"].get(today)
    if tools is None:
        tools = _STATE["tools"][today] = _registry(
            replace(_STATE["clinic"], today=date.fromisoformat(today))
        )
    try:
        return pickle.dumps(_run(_STATE["conn"], tools, tool, args))
    except Exception:
        return None


def capture_job(job: tuple[dict, list, list]) -> dict | None:
    """(시나리오, 대본, 답) → capture 결과. 턴 예외(RuntimeError)면 None — 대본과 실행이 어긋남(CaptureMismatch)은
    그대로 낸다"""
    sc, scripts, replies = job
    s = _STATE
    try:
        return capture(
            sc,
            scripts,
            app_db=s["app_db"],
            source_db=s["source_db"],
            clinic=s["clinic"],
            replies=replies,
        )
    except RuntimeError:
        return None

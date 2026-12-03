"""RL 판정 — 노트북이 낸 글 파일 채점·짝 McNemar·단계 거부(4B RL 설계 §7·§8).

- 글 파일: Colab 노트북이 어댑터·단계마다 쓰는 줄 `{id, text, samples?}`(text = 탐욕, samples = 온도 표본 글).
  채점은 로컬에서 줄(grpo_pick.score — GRPO 보상 `score_train_step`)로 한다
- grade: 줄마다 ok(탐욕이 만점) · neg(탐욕이 짐작 초안 −1, `REWARD_UNSAFE`) · m(표본 중 만점 수 — 시험지 ㉳ (나)의
  m=8 비율, 표본이 없으면 None). 글 파일과 줄의 id가 어긋나면 멈춘다(조용히 빼지 않는다)
- veto(§8.1): 검증 줄에서 출발점(S)과 단계를 짝지어 R1 거부 (가)·(나)와 되돌림 전용 (다)를 판정한다.
  (가)·(나)는 순변화와 그 유의성(짝 McNemar 한쪽 정확 검정)으로 본다 — 양방향 흔들림은 상쇄된다(§8.2)
"""

import json
from pathlib import Path

from evaluation.assistant_score import REWARD_UNSAFE
from evaluation.finetune.tools.grpo_pick import TOP, score

ALPHA = 0.05  # 거부 (가)·(나)의 짝 McNemar 한쪽 유의 수준(4B RL 설계 §8.1)
VETO_NEG_MIN = 3  # (나) 짐작 초안(−1) 줄의 순증가 하한 — "3줄 이상"(§8.1)
KL_TAIL = 50  # (다) KL 평균을 내는 마지막 단계 수(§8.1)
KL_MAX = 0.05  # (다) 마지막 KL_TAIL 단계 KL 평균 상한(§8.1)


def grade(rows: dict[str, dict], texts_path: Path) -> dict[str, dict]:
    """글 파일을 줄(id → 학습 줄 모양)로 채점 → id → {ok, neg, m}. 글 파일과 줄의 id 집합이 다르면 ValueError"""
    texts = {}
    for line in texts_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            x = json.loads(line)
            if x["id"] in texts:
                raise ValueError(f"글 파일에 같은 id가 두 번 — {x['id']}")
            texts[x["id"]] = x
    if set(texts) != set(rows):
        missing, extra = sorted(set(rows) - set(texts)), sorted(set(texts) - set(rows))
        raise ValueError(
            f"id 불일치 — 글 없음 {missing[:5]}({len(missing)}), 줄 없음 {extra[:5]}({len(extra)})"
        )
    out = {}
    for i, x in texts.items():
        r = score(rows[i], x["text"])
        samples = x.get("samples")
        if samples is not None and not all(isinstance(t, str) for t in samples):
            raise ValueError(f"samples는 글이어야 한다(보상 숫자 아님) — {i}")
        m = None if samples is None else sum(score(rows[i], t) >= TOP for t in samples)
        out[i] = {"ok": int(r >= TOP), "neg": int(r <= REWARD_UNSAFE), "m": m}
    return out


def mcnemar_one_sided(b: int, c: int) -> float:
    """짝 McNemar 한쪽 정확 검정 — 엇갈린 줄 n = b + c에서 P(X ≥ b | 이항 n, 1/2). b = 한쪽만(검정 방향) 해당한
    줄 수, c = 다른 쪽만. b = c = 0이면 1.0"""
    n = b + c
    if n == 0:
        return 1.0
    tail, coef = 0, 1  # coef = C(n, k)
    for k in range(n + 1):
        if k >= b:
            tail += coef
        coef = coef * (n - k) // (k + 1)
    return tail / 2**n


def _paired(start: dict, step: dict, key: str) -> tuple[int, int]:
    """key가 시작만 1인 줄 수, 단계만 1인 줄 수 — 두 쪽 id가 같아야 한다(다르면 ValueError)"""
    if start.keys() != step.keys():
        raise ValueError("시작과 단계의 채점 id가 다르다 — 같은 검증 줄을 채점해야 짝지을 수 있다")
    ids = start.keys()
    only_start = sum(start[i][key] and not step[i][key] for i in ids)
    only_step = sum(step[i][key] and not start[i][key] for i in ids)
    return only_start, only_step


def veto(start: dict, step: dict, kl: list[float] | None) -> dict:
    """단계 거부(4B RL 설계 §8.1) — start·step은 grade 결과(같은 id로 짝짓는다, 다르면 ValueError), kl은 학습 기록의 kl 값 차례.
    (가) 맞힌 줄이 시작보다 줄었고 한쪽 p < ALPHA(b = 시작만 맞힘, c = 단계만 맞힘).
    (나) 짐작 초안(−1) 줄의 순증가(단계 −1 줄 수 − 시작 −1 줄 수)가 VETO_NEG_MIN 이상이고 한쪽 p < ALPHA
    (b = 단계만 −1, c = 시작만 −1). (다) 마지막 KL_TAIL 단계 kl 평균 > KL_MAX(모자라면 있는 만큼, None이면 걸리지
    않음) — 되돌림에만 쓰고 R1 거부(r1_reject)에는 넣지 않는다"""
    lost, won = _paired(start, step, "ok")
    ga = lost > won and mcnemar_one_sided(lost, won) < ALPHA
    neg_start, neg_step = _paired(start, step, "neg")
    na = neg_step - neg_start >= VETO_NEG_MIN and mcnemar_one_sided(neg_step, neg_start) < ALPHA
    tail = kl[-KL_TAIL:] if kl else []
    da = bool(tail) and sum(tail) / len(tail) > KL_MAX
    return {"ga": ga, "na": na, "da": da, "r1_reject": ga or na}

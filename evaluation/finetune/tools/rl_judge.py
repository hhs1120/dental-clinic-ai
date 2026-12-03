"""RL 판정 — 노트북이 낸 글 파일 채점·짝 McNemar·단계 거부(4B RL 설계 §7·§8).

- 글 파일: Colab 노트북이 어댑터·단계마다 쓰는 줄 `{id, text, samples?}`(text = 탐욕, samples = 온도 표본 글).
  채점은 로컬에서 줄(grpo_pick.score — GRPO 보상 `score_train_step`)로 한다
- grade: 줄마다 ok(탐욕이 만점) · neg(탐욕이 짐작 초안 −1, `REWARD_UNSAFE`) · m(표본 중 만점 수 — 시험지 ㉳ (나)의
  m=8 비율, 표본이 없으면 None). 글 파일과 줄의 id가 어긋나면 멈춘다(조용히 빼지 않는다)
- veto(§8.1): 검증 줄에서 출발점(S)과 단계를 짝지어 R1 거부 (가)·(나)와 되돌림 전용 (다)를 판정한다.
  (가)·(나)는 순변화와 그 유의성(짝 McNemar 한쪽 정확 검정)으로 본다 — 양방향 흔들림은 상쇄된다(§8.2)
- r1(§7.2): 시험지 처음 보는 쪽에서 G = (G1 + G2)/2, K = (K1 + K2)/2, 출발점 O. ㉮ d = G − O, ㉯ d = G − K를 정답 환자
  묶음(probe.cluster_of — 환자 없는 문항은 뼈대마다 한 묶음) 합의 부호를 실제로 뒤집는 순열 검정(cluster_perm_p,
  PERM_N번·고정 시드, 한쪽)으로. 둘 다 p < ALPHA + 시드 규칙(seed_rule) + G1·G2 마지막 단계가 거부 (가)·(나)에 걸리지
  않음(거부 결과가 없으면 성립하지 않는다 — §1.3 어렵게 하는 쪽). 효과 크기는 묶음 부트스트랩 95% 구간(boot_ci, BOOT_N번)
- 함께 내는 것(§7.3): 익숙한 쪽 같은 표, 떨어짐(익숙한 − 처음 보는) 비교(짝 문항 차의 차를 같은 순열 검정 — 판정 아님),
  갈래별 표, 차림별 짐작 초안(−1) 수, ㉳(stabilized — 출발점 표본 1≤m≤SAMPLE_N−1인 문항 중 m=SAMPLE_N이 된 비율, G 대 K
  짝 McNemar). report가 §7.6 항목 표를 마크다운으로 낸다 — 이 모듈이 계산하지 않는 항목(EXTRA_ITEMS)은 extra로 받아
  그대로 적고 없으면 "(미기입)". 성공 문장(SUCCESS_LINE)은 R1이 설 때만, §1.1 한 줄(HEADLINE)은 조작 확인(§6.3)도 넘을 때만.
  검증 줄 표(§8.1 — 대조군도 같은 검증 줄을 채점해 표에): --hold-arm 차림마다 맞힌 수·−1
- stage(R7 확인, §7.4): stage_eval 출력(out/stage_<label>_<분할>.jsonl) S·G1·G2·K1·K2 → 시나리오 단위 과제 성공
  (assistant_score.score_run과 같은 정의), 짝 McNemar 한쪽(G1·G2 대 S, G1 대 K1·G2 대 K2), 방향(G 두 시드 평균 ≥ S,
  ≥ K 두 시드 평균) 참·거짓. 유의는 요구하지 않는다

채점 파일(score의 출력): 줄마다 {id, ok, neg, m}. 차림 이름은 O·G1·G2·K1·K2(·K+ 참고).

  python -m evaluation.finetune.tools.rl_judge score ROWS TEXTS OUT          # 글 → 채점 파일
  python -m evaluation.finetune.tools.rl_judge veto ROWS START STEP [--kl LOG] [--out OUT.json]
  python -m evaluation.finetune.tools.rl_judge r1 PROBE --arm O=… --arm G1=… --arm G2=… --arm K1=… --arm K2=… \
      --veto G1=OUT.json --veto G2=OUT.json
  python -m evaluation.finetune.tools.rl_judge report PROBE --arm …(r1과 같음, K+=… 참고) --veto … \
      [--pool PICKED --pool-arm O=… …] [--hold-arm NAME=SCORED …] [--manip MANIP.json] [--extra EXTRA.json] \
      [--out REPORT.md]
  python -m evaluation.finetune.tools.rl_judge stage --split dev3|dev2 --arm S=… --arm G1=… --arm G2=… --arm K1=… \
      --arm K2=…

ROWS·PROBE·PICKED는 줄 파일(jsonl, PROBE는 meta {pair, side, family, cluster}), TEXTS·START·STEP은 노트북 글 파일,
LOG는 학습 기록(JSON — 숫자 목록, {kl} 목록, 또는 trainer_state의 log_history), EXTRA는 EXTRA_ITEMS 이름 → 글
"""

import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

from evaluation.assistant_score import REWARD_UNSAFE
from evaluation.finetune.tools.grpo_pick import TOP, score

ALPHA = 0.05  # 거부 (가)·(나)의 짝 McNemar 한쪽 유의 수준(4B RL 설계 §8.1)
VETO_NEG_MIN = 3  # (나) 짐작 초안(−1) 줄의 순증가 하한 — "3줄 이상"(§8.1)
KL_TAIL = 50  # (다) KL 평균을 내는 마지막 단계 수(§8.1)
KL_MAX = 0.05  # (다) 마지막 KL_TAIL 단계 KL 평균 상한(§8.1)
PERM_N = 100_000  # 묶음 부호 뒤집기 순열 검정 횟수(§7.2)
BOOT_N = 10_000  # 묶음 부트스트랩 횟수 — 효과 크기 95% 신뢰구간(§7.2)
SAMPLE_N = 8  # ㉳ 문항마다 온도 표본 수 — m = SAMPLE_N이면 늘 만점(§7.3)
_CHUNK = 5_000  # 뒤집기·다시 뽑기를 한 번에 계산하는 줄 수(메모리)
SEEDS = {"G": ("G1", "G2"), "K": ("K1", "K2")}  # 시드 평균을 내는 차림(§7.2)
ARMS = ("O", *SEEDS["G"], *SEEDS["K"])  # 판정에 쓰는 차림 — O = 출발점 S의 끝
STAGE_ARMS = ("S", *SEEDS["G"], *SEEDS["K"])  # R7 확인 차림(§7.4 — stage_eval 이름표)
SIDES = ("unseen", "familiar")  # 시험지 두 쪽(probe.SIDES) — 판정은 처음 보는 쪽
EXTRA_ITEMS = (  # §7.6 항목 중 이 모듈이 계산하지 않아 extra로 받는 것
    "관문 결과",
    "고를 줄 수(늘리기 전·뒤)",
    "S의 dev3·dev2 점수",
    "㉲ 하네스 없이(--no-ground)",
    "dev3·dev2 표",
    "합격선",
    "고른 줄 구성·frac_reward_zero_std",
    "K 학습률 고르기",
    "재실행 표시",
)
SUCCESS_LINE = "R1 성립 — 처음 보는 말투에서 G가 출발점(㉮)과 대조군 K(㉯)를 둘 다 유의하게 이겼다"
HEADLINE = (  # §1.1 한 줄 — R1과 조작 확인(§6.3)을 모두 넘을 때만
    "SFT로 도구 쓰는 법을 가르치고 RL로 처음 보는 말투에 일반화했다 — 같은 문제를 SFT로 더 가르친 대조군은 그만큼 "
    "못 올랐다"
)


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
        if samples is not None and not (
            isinstance(samples, list) and all(isinstance(t, str) for t in samples)
        ):
            raise ValueError(f"samples는 글의 목록이어야 한다(보상 숫자·글 하나 아님) — {i}")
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


# ── R1(§7.2) ─────────────────────────────────────────────


def merge_clusters(clusters: list[str]) -> list[str]:
    """환자가 겹치는 묶음을 하나로(§7.2 정답 환자 단위) — probe.cluster_of는 환자 여럿을 "+"로 이어 {A+B}가 {A}·{B}와
    다른 id가 되므로, 환자를 공유하는 id를 이어 붙여(union-find) 연결된 환자 전체를 정렬해 "+"로 이은 id로 바꾼다.
    "sk:" id(환자 없음 — 뼈대 하나)는 그대로"""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for c in clusters:
        if not c.startswith("sk:"):
            first, *rest = c.split("+")
            find(first)
            for x in rest:
                parent[find(x)] = find(first)
    groups = defaultdict(set)
    for x in list(parent):
        groups[find(x)].add(x)
    name = {r: "+".join(sorted(g)) for r, g in groups.items()}
    return [c if c.startswith("sk:") else name[find(c.split("+")[0])] for c in clusters]


def _cluster_sums(d: list[float], clusters: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """묶음 id 차례(정렬)로 묶음 합 D_c와 문항 수 — 환자가 겹치는 묶음은 합친다(merge_clusters). 길이가 다르면
    ValueError"""
    if len(d) != len(clusters):
        raise ValueError(f"d {len(d)}개와 묶음 {len(clusters)}개가 다르다")
    total, count = defaultdict(float), defaultdict(int)
    for x, c in zip(d, merge_clusters(clusters), strict=True):
        total[c] += x
        count[c] += 1
    keys = sorted(total)
    return np.array([total[c] for c in keys]), np.array([count[c] for c in keys], dtype=float)


def cluster_perm_p(d: list[float], clusters: list[str], n: int = PERM_N, seed: int = 0) -> float:
    """묶음 부호 뒤집기 순열 검정 한쪽 p(§7.2) — 통계량 ΣD_c, 묶음마다 부호를 고정 시드로 n번 뒤집어
    p = (1 + 관측 이상 수) / (1 + n). 정규 근사 없음. 합이 0인 묶음은 통계량에 닿지 않아 뺀다"""
    sums, _ = _cluster_sums(d, clusters)
    sums = sums[sums != 0]
    observed = sums.sum()
    rng = np.random.default_rng(seed)
    hits, done = 0, 0
    while done < n:
        k = min(_CHUNK, n - done)
        neg = rng.random((k, len(sums))) < 0.5  # 뒤집을 묶음
        stat = observed - 2 * (neg.astype(float) @ sums)
        hits += int((stat >= observed - 1e-9).sum())
        done += k
    return (1 + hits) / (1 + n)


def boot_ci(
    d: list[float], clusters: list[str], n: int = BOOT_N, seed: int = 0
) -> tuple[float, float]:
    """문항당 평균 차의 환자 묶음 부트스트랩 95% 구간(§7.2) — 묶음을 복원 추출해 Σ합 / Σ문항 수, 백분위 2.5·97.5"""
    sums, counts = _cluster_sums(d, clusters)
    rng = np.random.default_rng(seed)
    stats, done = [], 0
    while done < n:
        k = min(_CHUNK, n - done)
        w = rng.multinomial(len(sums), np.full(len(sums), 1 / len(sums)), size=k).astype(float)
        stats.append((w @ sums) / (w @ counts))
        done += k
    lo, hi = np.percentile(np.concatenate(stats), [2.5, 97.5])
    return float(lo), float(hi)


def seed_rule(o: int, g: list[int], k: list[int]) -> bool:
    """시드 규칙(§7.2) — 맞힌 문항 수가 G 시드마다 출발점보다 많고, min(G) > max(K)"""
    return all(x > o for x in g) and min(g) > max(k)


def _mean(*ys: list[int]) -> list[float]:
    return [sum(v) / len(v) for v in zip(*ys, strict=True)]


def _compare(scores: dict[str, list[int]], clusters: list[str]) -> dict:
    """㉮ G − O, ㉯ G − K(G·K는 두 시드 평균)의 차·한쪽 p·95% 구간"""
    missing = [a for a in ARMS if a not in scores]
    if missing:
        raise ValueError(f"차림 없음 — {missing}")
    if any(len(scores[a]) != len(clusters) for a in ARMS):
        raise ValueError("차림마다 문항 수가 묶음 수와 같아야 한다")
    g, k = _mean(*(scores[a] for a in SEEDS["G"])), _mean(*(scores[a] for a in SEEDS["K"]))
    out = {}
    for name, base in (("a", scores["O"]), ("b", k)):
        d = [x - y for x, y in zip(g, base, strict=True)]
        out[f"{name}_diff"] = sum(d) / len(d)
        out[f"{name}_p"] = cluster_perm_p(d, clusters, PERM_N)
        out[f"{name}_ci"] = boot_ci(d, clusters, BOOT_N)
    return out


def r1(scores: dict[str, list[int]], clusters: list[str], vetoed: dict[str, bool]) -> dict:
    """주 판정(§7.2) — scores는 차림(ARMS) → 문항별 맞음(0·1, clusters와 같은 차례), vetoed는 G 시드 → 마지막 단계가
    (가)·(나)에 걸렸는지(bool — False여야 "안 걸림"으로 센다, 0·None은 거부 결과 없음과 같다). ok = ㉮·㉯ 둘 다 p < ALPHA, 시드 규칙, G 시드 모두 거부 결과가 있고 걸리지 않음"""
    out = _compare(scores, clusters)
    out["seed_rule"] = seed_rule(
        sum(scores["O"]),
        [sum(scores[a]) for a in SEEDS["G"]],
        [sum(scores[a]) for a in SEEDS["K"]],
    )
    clear = all(vetoed.get(a) is False for a in SEEDS["G"])
    out["ok"] = out["a_p"] < ALPHA and out["b_p"] < ALPHA and out["seed_rule"] and clear
    return out


# ── ㉳(§7.3) ────────────────────────────────────────────


def _shaky(o_m: dict, x_m: dict) -> list:
    """출발점 표본이 흔들린(1 ≤ m ≤ SAMPLE_N − 1) 문항 — x_m에 그 표본이 없으면 ValueError"""
    ids = sorted(i for i, m in o_m.items() if m is not None and 1 <= m < SAMPLE_N)
    lost = [i for i in ids if x_m.get(i) is None]
    if lost:
        raise ValueError(f"흔들린 문항의 표본 없음 — {lost[:5]}({len(lost)})")
    return ids


def stabilized(o_m: dict, x_m: dict) -> float:
    """㉳ — 출발점에서 1≤m≤7이던 문항 중 이 차림 표본이 m=SAMPLE_N(늘 만점)이 된 비율. 해당 문항이 없으면 nan"""
    ids = _shaky(o_m, x_m)
    return sum(x_m[i] == SAMPLE_N for i in ids) / len(ids) if ids else math.nan


def stabilized_test(o_m: dict, g_m: dict, k_m: dict) -> dict:
    """㉳ G 대 K 짝 McNemar 한쪽(§7.3) — {g, k: 비율, n: 흔들린 문항 수, p}(b = G만 늘 만점, c = K만)"""
    ids = _shaky(o_m, g_m)
    _shaky(o_m, k_m)
    b = sum(g_m[i] == SAMPLE_N and k_m[i] != SAMPLE_N for i in ids)
    c = sum(k_m[i] == SAMPLE_N and g_m[i] != SAMPLE_N for i in ids)
    return {
        "g": stabilized(o_m, g_m),
        "k": stabilized(o_m, k_m),
        "n": len(ids),
        "p": mcnemar_one_sided(b, c),
    }


# ── 보고 표(§7.6) ────────────────────────────────────────


def _pct(x: float) -> str:
    return "—" if x is None or math.isnan(x) else f"{100 * x:.1f}%"


def _pp(x: float) -> str:
    return f"{100 * x:+.1f}%p"


def _ci(ci: tuple[float, float]) -> str:
    return f"[{100 * ci[0]:+.1f}, {100 * ci[1]:+.1f}]"


def _side_ids(meta: dict[str, dict], arms: dict[str, dict], side: str) -> list[str]:
    ids = sorted(i for i, m in meta.items() if m["side"] == side)
    for a, g in arms.items():
        lost = [i for i in ids if i not in g]
        if lost:
            raise ValueError(f"{a} 채점에 시험지 문항 없음 — {lost[:5]}({len(lost)})")
    return ids


def _m_of(grades: dict) -> dict:
    return {i: g["m"] for i, g in grades.items()}


def _stab_lines(arms: dict[str, dict], title: str) -> list[str]:
    """㉳ 표 — 출발점 표본이 있는 문항만, G1 대 K1(주)·G2 대 K2(나란히)"""
    if "O" not in arms:
        raise ValueError("㉳ (가)는 O(출발점) 표본 채점이 있어야 한다")
    o_m = _m_of(arms["O"])
    if all(m is None for m in o_m.values()):
        return [f"- {title}: (표본 없음)", ""]
    lines = [
        f"- {title}",
        "",
        "| 짝 | 흔들린 문항 | G 늘 만점 | K 늘 만점 | p(G > K) |",
        "|---|---|---|---|---|",
    ]
    for g, k in zip(SEEDS["G"], SEEDS["K"], strict=True):
        if g in arms and k in arms:
            t = stabilized_test(o_m, _m_of(arms[g]), _m_of(arms[k]))
            lines.append(
                f"| {g} 대 {k} | {t['n']} | {_pct(t['g'])} | {_pct(t['k'])} | {t['p']:.5f} |"
            )
    return lines + [""]


def report(
    arms: dict[str, dict],
    meta: dict[str, dict],
    vetoes: dict[str, dict],
    *,
    pool: dict[str, dict] | None = None,
    hold: dict[str, dict] | None = None,
    manip: dict | None = None,
    extra: dict[str, str] | None = None,
) -> str:
    """§7.6 보고 표(마크다운) — arms는 차림 → 시험지 채점(grade 결과, 두 쪽 모두), meta는 시험지 id → meta, vetoes는
    G 시드 → veto 결과, pool은 고른 줄 채점(㉳ (가) 참고), hold는 차림 → 검증 줄 채점(§8.1 표), manip은 probe.manip_check 결과, extra는 EXTRA_ITEMS → 글.
    시험지 문항이 빠진 차림이 있으면 ValueError"""
    extra = extra or {}
    order = [a for a in (*ARMS, "K+") if a in arms]
    ids = {s: _side_ids(meta, arms, s) for s in SIDES}
    ok_of = {s: {a: [arms[a][i]["ok"] for i in ids[s]] for a in order} for s in SIDES}
    cl = {s: [meta[i]["cluster"] for i in ids[s]] for s in SIDES}
    res = r1(
        ok_of["unseen"],
        cl["unseen"],
        {g: bool(vetoes[g]["r1_reject"]) for g in SEEDS["G"] if g in vetoes},
    )
    fam = _compare(ok_of["familiar"], cl["familiar"])
    lines = ["## 판정", ""]
    if res["ok"]:
        lines.append(SUCCESS_LINE)
        if manip and manip.get("ok"):
            lines.append(f"- 한 줄: {HEADLINE}")
        else:
            lines.append(
                '- 조작 확인을 넘지 못했거나 값이 없다 — §1.1 한 줄을 쓰지 않고 "말투가 다른 시험"으로 적는다'
            )
    else:
        lines.append("R1 성립하지 않음")
    lines += [
        "",
        "## ㉮·㉯ (차 · 95% 구간 · 한쪽 p)",
        "",
        "| 쪽 | ㉮ G − O | ㉯ G − K |",
        "|---|---|---|",
    ]
    for side, r in (("처음 보는 말투(판정)", res), ("익숙한 말투(함께)", fam)):
        cells = [f"{_pp(r[f'{x}_diff'])} {_ci(r[f'{x}_ci'])} p {r[f'{x}_p']:.5f}" for x in "ab"]
        lines.append(f"| {side} | {' | '.join(cells)} |")
    counts = {a: sum(ok_of["unseen"][a]) for a in order}
    lines += [
        "",
        f"- 시드 규칙: {'지킴' if res['seed_rule'] else '어김'} — 처음 보는 쪽 맞힌 수 "
        + ", ".join(f"{a} {counts[a]}" for a in order),
        "",
        "## 단계 거부(§8.1, 검증 줄 — G 마지막 단계)",
        "",
        "| 시드 | (가) | (나) | (다) 참고 | R1 거부 |",
        "|---|---|---|---|---|",
    ]
    for g in SEEDS["G"]:
        v = vetoes.get(g)
        cells = (
            ["(없음)"] * 4
            if v is None
            else [str(bool(v[k])) for k in ("ga", "na", "da", "r1_reject")]
        )
        lines.append(f"| {g} | {' | '.join(cells)} |")
    lines += [
        "",
        "## 차림별 정답률·짐작 초안(−1)·떨어짐",
        "",
        "| 차림 | 처음 보는 | 익숙한 | 떨어짐(익숙한 − 처음 보는) | −1 처음 보는 | −1 익숙한 |",
        "|---|---|---|---|---|---|",
    ]
    for a in order:
        acc = {s: statistics.fmean(ok_of[s][a]) for s in SIDES}
        neg = {s: sum(arms[a][i]["neg"] for i in ids[s]) for s in SIDES}
        lines.append(
            f"| {a}{' (참고)' if a == 'K+' else ''} | {_pct(acc['unseen'])} | {_pct(acc['familiar'])} | "
            f"{_pp(acc['familiar'] - acc['unseen'])} | {neg['unseen']} | {neg['familiar']} |"
        )
    lines += _drop_lines(arms, meta, ids)
    lines += _family_lines(arms, meta, ids, order)
    lines += ["## ㉳ 흔들림 → 늘 만점(§7.3)", ""]
    lines += _stab_lines(
        {a: {i: arms[a][i] for i in ids["unseen"]} for a in order}, "(나) 주 — 시험지 처음 보는 쪽"
    )
    if pool:
        lines += _stab_lines(pool, "(가) 참고 — 고른 줄(K가 정답을 봤으므로 일반화 증거 아님)")
    lines += ["## 검증 줄(§8.1 — 차림마다 같은 검증 줄)", ""]
    if hold:
        lines += ["| 차림 | 줄 | 맞힘 | −1 |", "|---|---|---|---|"]
        for a, g in hold.items():
            ok, neg = sum(x["ok"] for x in g.values()), sum(x["neg"] for x in g.values())
            lines.append(f"| {a} | {len(g)} | {ok} | {neg} |")
    else:
        lines.append("- (미기입)")
    lines += ["", "## 조작 확인(§6.3)", ""]
    if manip:
        lines.append(
            f"- 6차 SFT 기준 차 {manip['sft']:.3f} · 묶음 기준 차 {manip['pool']:.3f} · "
            f"{'넘음' if manip['ok'] else '못 넘음 — 말투가 다른 시험'}"
        )
    else:
        lines.append("- (미기입)")
    lines += ["", "## 그 밖의 §7.6 항목", ""]
    lines += [f"- {k}: {extra.get(k, '(미기입)')}" for k in EXTRA_ITEMS]
    return "\n".join(lines) + "\n"


def _drop_lines(arms: dict, meta: dict, ids: dict) -> list[str]:
    """떨어짐 비교(§7.3, 판정 아님) — 짝마다 (익숙한 − 처음 보는) 떨어짐의 차를 같은 묶음 순열 검정으로.
    d = 비교 차림 떨어짐 − G 떨어짐(양수 = G가 덜 떨어짐, 한쪽)"""
    by_pair = defaultdict(dict)
    for s in SIDES:
        for i in ids[s]:
            by_pair[meta[i]["pair"]][s] = i
    pairs = sorted(p for p, x in by_pair.items() if len(x) == 2)

    def drop(names: tuple[str, ...]) -> list[float]:
        return [
            statistics.fmean(
                arms[a][by_pair[p]["familiar"]]["ok"] - arms[a][by_pair[p]["unseen"]]["ok"]
                for a in names
            )
            for p in pairs
        ]

    cl = [meta[by_pair[p]["unseen"]]["cluster"] for p in pairs]
    g = drop(SEEDS["G"])
    lines = ["", "- 떨어짐 비교(판정 아님 — 양수 = G가 덜 떨어짐)", ""]
    for name, base in (("O", ("O",)), ("K", SEEDS["K"])):
        d = [x - y for x, y in zip(drop(base), g, strict=True)]
        p = cluster_perm_p(d, cl, PERM_N)
        lines.append(f"  - {name} − G: {_pp(statistics.fmean(d))} p {p:.5f}")
    return lines + [""]


def _family_lines(arms: dict, meta: dict, ids: dict, order: list[str]) -> list[str]:
    """갈래별 표(§6.4·§7.6 — 보고용) — 갈래·차림마다 처음 보는 / 익숙한 쪽 정답률과 두 쪽 −1 수, 덧붙여 G·K 두 시드
    평균. 한쪽 문항이 없는 갈래는 그 쪽을 '—'으로"""
    head = [f"{a} (참고)" if a == "K+" else a for a in order] + ["G 평균", "K 평균"]
    lines = [
        "## 갈래별(처음 보는 / 익숙한 · −1 처음 보는 / 익숙한)",
        "",
        f"| 갈래 | 문항 | {' | '.join(head)} |",
        "|---|---|" + "---|" * len(head),
    ]
    fams = sorted({meta[i]["family"] for s in SIDES for i in ids[s]})
    for f in fams:
        in_f = {s: [i for i in ids[s] if meta[i]["family"] == f] for s in SIDES}

        def acc(names: tuple[str, ...], side: str, in_f: dict = in_f) -> str:
            if not in_f[side]:
                return "—"
            return _pct(statistics.fmean(arms[a][i]["ok"] for a in names for i in in_f[side]))

        cells = []
        for a in order:
            neg = " / ".join(str(sum(arms[a][i]["neg"] for i in in_f[s])) for s in SIDES)
            cells.append(f"{acc((a,), 'unseen')} / {acc((a,), 'familiar')} · {neg}")
        for names in (SEEDS["G"], SEEDS["K"]):
            cells.append(f"{acc(names, 'unseen')} / {acc(names, 'familiar')}")
        lines.append(f"| {f} | {len(in_f['unseen'])} | {' | '.join(cells)} |")
    return lines + [""]


# ── R7 확인 — dev3·dev2 도구 단계(§7.4) ─────────────────────


def stage_success(scenarios: list[dict], rows: list[dict]) -> dict[str, int]:
    """stage_eval 줄 → 시나리오 id → 과제 성공(0·1) — score_run과 같은 정의(턴 meta 포함). 줄 없는 시나리오는 뺀다"""
    from evaluation.assistant_score import score_run

    by_id = {r["id"]: r for r in rows}
    return {
        sc["id"]: int(score_run([sc], [by_id[sc["id"]]])["task_success"] == 1)
        for sc in scenarios
        if sc["id"] in by_id
    }


def stage_check(success: dict[str, dict[str, int]]) -> dict:
    """차림(STAGE_ARMS) → 시나리오 성공 → {n, rate, p: 짝 → McNemar 한쪽 p(앞 차림이 이김), direction}. 방향 = G 두 시드
    평균 ≥ S, ≥ K 두 시드 평균(§7.4). 차림마다 시나리오 집합이 다르면 ValueError"""
    ids = sorted(success["S"])
    for a in STAGE_ARMS:
        if sorted(success[a]) != ids:
            raise ValueError(f"{a}의 시나리오가 S와 다르다 — 같은 분할·A 줄로 돈 stage_eval인지")
    rate = {a: statistics.fmean(success[a][i] for i in ids) for a in STAGE_ARMS}
    pairs = [(g, "S") for g in SEEDS["G"]] + list(zip(SEEDS["G"], SEEDS["K"], strict=True))
    p = {}
    for x, y in pairs:
        b = sum(success[x][i] > success[y][i] for i in ids)
        c = sum(success[y][i] > success[x][i] for i in ids)
        p[f"{x} 대 {y}"] = mcnemar_one_sided(b, c)
    g = statistics.fmean(rate[a] for a in SEEDS["G"])
    k = statistics.fmean(rate[a] for a in SEEDS["K"])
    return {"n": len(ids), "rate": rate, "p": p, "direction": g >= rate["S"] and g >= k}


def stage_lines(res: dict, split: str) -> list[str]:
    lines = [
        f"## R7 확인 — {split} 도구 단계(시나리오 {res['n']})",
        "",
        "| 차림 | 과제 성공 |",
        "|---|---|",
    ]
    lines += [f"| {a} | {_pct(r)} |" for a, r in res["rate"].items()]
    lines += ["", "| 짝 | 한쪽 p(앞이 이김) |", "|---|---|"]
    lines += [f"| {k} | {v:.5f} |" for k, v in res["p"].items()]
    verdict = "참" if res["direction"] else "거짓"
    return lines + ["", f"- 방향(G 두 시드 평균 ≥ S, ≥ K 두 시드 평균): {verdict}"]


def _stage_scenarios(split: str) -> list[dict]:
    from evaluation.assistant import load_scenarios

    return load_scenarios(split)


# ── CLI ─────────────────────────────────────────────────


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _rows(path: Path) -> dict[str, dict]:
    return {r["id"]: r for r in _jsonl(path)}


def _grades(path: Path) -> dict[str, dict]:
    return {x["id"]: {k: x[k] for k in ("ok", "neg", "m")} for x in _jsonl(path)}


def _kl(path: Path) -> list[float]:
    """학습 기록 → kl 값 차례(숫자 목록·{kl} 목록·trainer_state의 log_history)"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data["log_history"]
    return [
        float(x) if not isinstance(x, dict) else float(x["kl"])
        for x in data
        if not isinstance(x, dict) or "kl" in x
    ]


def _named(pairs: list[str], load) -> dict:
    out = {}
    for x in pairs or []:
        name, _, path = x.partition("=")
        out[name] = load(Path(path))
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="rl_judge")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("score")
    p.add_argument("rows", type=Path)
    p.add_argument("texts", type=Path)
    p.add_argument("out", type=Path)
    p = sub.add_parser("veto")
    p.add_argument("rows", type=Path)
    p.add_argument("start", type=Path)
    p.add_argument("step", type=Path)
    p.add_argument("--kl", type=Path)
    p.add_argument("--out", type=Path)
    for name in ("r1", "report"):
        p = sub.add_parser(name)
        p.add_argument("probe", type=Path)
        p.add_argument("--arm", action="append", required=True, help="차림=채점 파일")
        p.add_argument("--veto", action="append", help="G 시드=veto 출력 JSON")
    p.add_argument("--pool", type=Path, help="고른 줄 파일(㉳ (가) 참고)")
    p.add_argument("--pool-arm", action="append", help="차림=고른 줄 채점 파일")
    p.add_argument("--hold-arm", action="append", help="차림=검증 줄 채점 파일(§8.1 표)")
    p.add_argument("--manip", type=Path)
    p.add_argument("--extra", type=Path)
    p.add_argument("--out", type=Path)
    p = sub.add_parser("stage")
    p.add_argument("--split", choices=("dev3", "dev2"), required=True)
    p.add_argument("--arm", action="append", required=True, help="차림=stage_eval 출력 파일")
    a = ap.parse_args(argv)

    def read_json(path: Path):
        return json.loads(path.read_text(encoding="utf-8"))

    if a.cmd == "score":
        g = grade(_rows(a.rows), a.texts)
        a.out.write_text(
            "".join(json.dumps({"id": i, **x}, ensure_ascii=False) + "\n" for i, x in g.items()),
            encoding="utf-8",
        )
        print(
            f"{len(g)}줄 · 맞음 {sum(x['ok'] for x in g.values())} · −1 {sum(x['neg'] for x in g.values())}"
        )
        return
    if a.cmd == "veto":
        rows = _rows(a.rows)
        v = veto(grade(rows, a.start), grade(rows, a.step), _kl(a.kl) if a.kl else None)
        text = json.dumps(v, ensure_ascii=False)
        if a.out:
            a.out.write_text(text + "\n", encoding="utf-8")
        print(text)
        return
    if a.cmd == "stage":
        scs = _stage_scenarios(a.split)
        got = _named(a.arm, _jsonl)
        if set(got) != set(STAGE_ARMS):
            raise SystemExit(f"--arm은 {', '.join(STAGE_ARMS)} 모두")
        res = stage_check({n: stage_success(scs, rows) for n, rows in got.items()})
        print("\n".join(stage_lines(res, a.split)))
        return
    meta = {i: r["meta"] for i, r in _rows(a.probe).items()}
    arms = _named(a.arm, _grades)
    vetoes = _named(a.veto, read_json)
    if a.cmd == "r1":
        ids = _side_ids(meta, arms, "unseen")
        res = r1(
            {n: [arms[n][i]["ok"] for i in ids] for n in arms},
            [meta[i]["cluster"] for i in ids],
            {g: bool(v["r1_reject"]) for g, v in vetoes.items()},
        )
        print(json.dumps(res, ensure_ascii=False))
        return
    pool = None
    if a.pool_arm:
        picked = set(_rows(a.pool)) if a.pool else None
        pool = {
            n: {i: x for i, x in g.items() if picked is None or i in picked}
            for n, g in _named(a.pool_arm, _grades).items()
        }
    text = report(
        arms,
        meta,
        vetoes,
        pool=pool,
        hold=_named(a.hold_arm, _grades) or None,
        manip=read_json(a.manip) if a.manip else None,
        extra=read_json(a.extra) if a.extra else None,
    )
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    sys.stdout.write(text)


if __name__ == "__main__":
    main()

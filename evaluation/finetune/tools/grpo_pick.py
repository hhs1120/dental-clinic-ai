"""GRPO 프롬프트 고르기 — 튜닝 설계 §6.2. SFT 모델이 늘 맞히는 줄은 GRPO 그룹 안 보상 차이가 없어 배울 게 없으므로,
같은 grpo_train.jsonl에서 SFT 모델(MLX로 바꾼 models/<name>)이 틀리는 줄 위주로 data/grpo_train_hard.jsonl을 만든다 —
데이터는 다시 만들지 않는다(같은 줄 모양, Colab GRPO 노트북이 이 파일을 읽는다).

- 표본: train 줄 중 SAMPLE건(GRPO_PICK_STAGE 난수, 줄 id로 정렬 뒤) — 다 돌리면 수 시간이라 표본만. 신호가 없는 줄은 뺀다:
  이름 조회가 목표인데 턴 정답 초안의 환자 카드가 이미 입력에 있는 자리(바로 초안도 만점 — no_signal)
- 예측: 게이트웨이 로컬 갈래 생성(shared.llm._mlx_generate — 같은 채팅 템플릿·생각 끔·탐욕 디코딩)의 첫 호출을
  `score_train_step`으로 채점해 out/grpo_pick_<name>.jsonl에 한 줄씩(이어 돎 — 끊겨도 남은 줄만)
- 고르기: 만점이 아닌 줄 전부 + 나머지에서 RANDOM_SHARE만큼 무작위(쉬운 경우가 밀리지 않게, KL 없는 GRPO라)

  uv run --group finetune python -m evaluation.finetune.tools.grpo_pick <name> [--n 1500]
"""

import argparse
import json
import random
import sys
from pathlib import Path

from evaluation.assistant_score import REWARD_ARGS, REWARD_TOOL, score_train_step
from evaluation.finetune.tools.convert import MODELS, first_call
from evaluation.finetune.tools.examples import DATA

HERE = Path(__file__).resolve().parent
TRAIN = DATA / "grpo_train.jsonl"
OUT = DATA / "grpo_train_hard.jsonl"
SAMPLE = 1500  # 표본 줄 수(로컬 2B 한 줄 약 7초 — 약 3시간)
RANDOM_SHARE = 0.25  # 고른 파일 중 맞힌 줄의 몫
GRPO_PICK_STAGE = "tool_train_grpo_pick"
TOP = REWARD_TOOL + REWARD_ARGS


def _prompt_text(row: dict) -> str:
    return json.dumps(row["prompt"], ensure_ascii=False)


def no_signal(row: dict) -> bool:
    """이름 조회가 목표인데 턴 정답 초안 환자가 입력에 이미 보이는 줄 — 바로 초안도 만점이라 보상 차이가 없다"""
    gold, target = row["gold_turn"], row["target"]
    chart = gold.get("args", {}).get("chart_no")
    return (
        target["name"] == "query_patient"
        and "draft_appointment" in gold.get("tools", ())
        and bool(chart)
        and chart in _prompt_text(row)
    )


def sample(rows: list[dict], n: int, seed: int) -> list[dict]:
    pool = sorted((r for r in rows if not no_signal(r)), key=lambda r: r["id"])
    return random.Random(f"{seed}:{GRPO_PICK_STAGE}").sample(pool, min(n, len(pool)))


def score(row: dict, text: str) -> dict:
    call = first_call(text)
    s = score_train_step(
        row["gold_turn"], row["prior_calls"], call, _prompt_text(row), row["target"]
    )
    return {"id": row["id"], "text": text, "call": call, "reward": s["reward"]}


def pick(
    rows: list[dict], preds: dict[str, dict], seed: int, share: float = RANDOM_SHARE
) -> list[dict]:
    """만점 아닌 줄 전부 + 맞힌 줄에서 share 몫만큼(고른 파일 기준) — 원래 순서"""
    done = [r for r in rows if r["id"] in preds]
    hard = [r for r in done if preds[r["id"]]["reward"] < TOP]
    easy = [r for r in done if preds[r["id"]]["reward"] >= TOP]
    k = min(len(easy), round(len(hard) * share / (1 - share))) if hard else 0
    keep = {r["id"] for r in hard} | {
        r["id"] for r in random.Random(f"{seed}:{GRPO_PICK_STAGE}:easy").sample(easy, k)
    }
    return [r for r in rows if r["id"] in keep]


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("name", help="models/ 아래 SFT 모델 이름(convert로 만든 것)")
    parser.add_argument("--n", type=int, default=SAMPLE)
    args = parser.parse_args(argv)
    model = MODELS / args.name
    if not (model / "config.json").exists():
        print(f"{model} 없음 — convert 먼저")
        return 1
    from evaluation.finetune.tools.skeletons import _seed
    from shared.llm import _mlx_generate

    seed = _seed()
    rows = sample(_read(TRAIN), args.n, seed)
    pred_path = HERE / "out" / f"grpo_pick_{args.name}.jsonl"
    preds = {p["id"]: p for p in _read(pred_path)}
    todo = [r for r in rows if r["id"] not in preds]
    print(f"표본 {len(rows)}줄(신호 없는 줄 뺌) · 이미 {len(preds)} · 이번 {len(todo)}")
    cfg = {"base": str(model)}
    with open(pred_path, "a", encoding="utf-8") as f:
        for i, row in enumerate(todo, 1):
            text = _mlx_generate(args.name, cfg, row["prompt"], tools=row["tools"]).text
            p = score(row, text)
            preds[row["id"]] = p
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
            f.flush()
            if i % 50 == 0:
                print(f"  {i}/{len(todo)}")
    chosen = pick(rows, preds, seed)
    hard = sum(preds[r["id"]]["reward"] < TOP for r in chosen)
    OUT.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in chosen), encoding="utf-8"
    )
    print(f"틀린 줄 {hard} + 맞힌 줄 {len(chosen) - hard} → {OUT} ({len(chosen)}줄)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

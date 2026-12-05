"""툴콜링 학습 모델 → MLX 변환 — 튜닝 설계 §6.2(Qwen 판정기 설계 "4B 비교"와 같은 경로). Colab 노트북
(colab_sft.ipynb·colab_grpo.ipynb) 마지막 칸이 PEFT 어댑터를 bf16 기본 모델에 합쳐 저장한 HF 폴더(merged/)를
`mlx_lm convert`(bf16)로 models/<name>/에 바꾼다 — 게이트웨이 설정은 `base: evaluation/finetune/tools/models/<name>`만
있는 모델 줄(어댑터 없음). 합치기는 Colab에서 해 로컬에 peft·torch가 필요 없다(그래서 인자가 어댑터가 아니라 합친 폴더).

- 글 전용 클래스(Qwen3_5ForCausalLM)로 저장한 config는 model_type이 qwen3_5_text라 mlx-lm이 모른다 — 변환 전에
  MODEL_TYPES로 바꾼다(mlx-lm qwen3_5는 text_config가 없으면 평평한 config를 글 config로 읽는다)
- 변환 뒤 valid 앞 N건(grpo_valid.jsonl 순서, 노트북 예측이 있는 것)을 게이트웨이 로컬 갈래 생성(shared.llm._mlx_generate —
  같은 채팅 템플릿·생각 끔·탐욕 디코딩, 출력 상한은 노트북 MAX_NEW_TOKENS와 같은 LOCAL_MAX_TOKENS)으로 다시 내 노트북
  예측(valid_pred.jsonl, 기본은 merged/ 옆)과 글·첫 호출이 같은지 출력한다. GPU(fp16·4비트)와 MLX(bf16)의 수치 차이로
  글이 갈릴 수 있어 첫 호출을 따로 본다. 맞춰 볼 줄이 0건이면 변환하지 않고 실패. 첫 호출이 하나라도 다르면 exit 1 —
  변환한 models/<name>은 남는다(맞춰 보기만 다시 하려면 --compare-only: 변환을 건너뛰고 있는 models/<name>으로)
- mlx_lm은 import하지 않고 하위 프로세스로 부른다(mlx_lm import는 게이트웨이 mlx 갈래 안에서만)

  uv run --group finetune python -m evaluation.finetune.tools.convert <merged_dir> <name> [--pred <jsonl>] [--n 5]
      [--compare-only]
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from shared.qwen_tools import parse_tool_calls

HERE = Path(__file__).resolve().parent
MODELS = HERE / "models"
VALID = HERE / "data" / "grpo_valid.jsonl"
N_DEFAULT = 5
MODEL_TYPES = {"qwen3_5_text": "qwen3_5"}  # HF 글 전용 model_type → mlx-lm 모델 모듈 이름


def command(merged, out) -> list[str]:
    return [
        sys.executable,
        *("-m", "mlx_lm", "convert", "--hf-path", str(merged), "--mlx-path", str(out)),
        *("--dtype", "bfloat16"),
    ]


def _fix_model_type(merged: Path) -> None:
    path = merged / "config.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if cfg.get("model_type") in MODEL_TYPES:
        old = cfg["model_type"]
        cfg["model_type"] = MODEL_TYPES[old]
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"config model_type {old} → {cfg['model_type']} ({path})")


def convert(merged: Path, name: str, *, models: Path = MODELS, run=subprocess.run) -> Path:
    """합친 HF 폴더 → models/<name>/(MLX bf16). 이미 있으면 거부(mlx-lm도 덮어쓰지 않는다)"""
    merged, out = Path(merged), Path(models) / name
    if not (merged / "config.json").exists():
        raise FileNotFoundError(
            f"{merged}/config.json 없음 — 노트북 마지막 칸의 merged/ 폴더를 준다"
        )
    if out.exists():
        raise FileExistsError(
            f"{out} 이미 있음 — 지우거나 다른 이름으로(맞춰 보기만 다시 하려면 --compare-only)"
        )
    _fix_model_type(merged)
    out.parent.mkdir(parents=True, exist_ok=True)
    run(command(merged, out), check=True)
    return out


def default_pred(merged: Path) -> Path:
    """노트북은 <실행 이름>/merged/ 옆에 valid_pred.jsonl을 둔다"""
    return Path(merged).parent / "valid_pred.jsonl"


def first_call(text: str) -> dict | None:
    """모델 출력의 첫 도구 호출 {name, args} — 파싱 실패·호출 없음은 None(노트북 보상과 같은 규칙)"""
    parsed = parse_tool_calls(text)
    if parsed is None or not parsed[1]:
        return None
    c = parsed[1][0]
    return {"name": c["name"], "args": c["input"]}


def pick(rows: list[dict], preds: dict, n: int) -> list[dict]:
    return [r for r in rows if r["id"] in preds][:n]


def compare(
    rows: list[dict], preds: dict[str, dict], generate: Callable[[dict], str]
) -> list[dict]:
    """줄마다 {id, same_text, same_call, local, notebook} — 글은 앞뒤 공백을 빼고 본다"""
    out = []
    for row in rows:
        local, ref = generate(row), preds[row["id"]]["text"]
        out.append(
            {
                "id": row["id"],
                "same_text": local.strip() == ref.strip(),
                "same_call": first_call(local) == first_call(ref),
                "local": local,
                "notebook": ref,
            }
        )
    return out


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "merged", type=Path, help="노트북이 합쳐 저장한 HF 모델 폴더(<실행 이름>/merged)"
    )
    parser.add_argument("name", help="models/ 아래 이름 — 예: 2b-sft, 2b-grpo, 4b-sft")
    parser.add_argument(
        "--pred", type=Path, help="노트북 valid 예측(기본: merged 옆 valid_pred.jsonl)"
    )
    parser.add_argument("--n", type=int, default=N_DEFAULT)
    parser.add_argument(
        "--compare-only",
        action="store_true",
        help="변환을 건너뛰고 이미 있는 models/<name>으로 맞춰 보기만",
    )
    args = parser.parse_args(argv)
    pred = args.pred or default_pred(args.merged)
    if not pred.exists():
        print(f"노트북 예측 없음: {pred} — 실행 폴더째 내려받거나 --pred로")
        return 1
    if not VALID.exists():
        print(
            f"{VALID} 없음 — python -m evaluation.finetune.tools.examples build 먼저(노트북에 올린 것과 같은 파일)"
        )
        return 1
    preds = {p["id"]: p for p in _read_jsonl(pred)}
    rows = pick(_read_jsonl(VALID), preds, args.n)
    if not rows:  # 맞춰 볼 줄이 없으면 변환을 확인할 수 없다 — 통과로 치지 않는다
        print(f"맞춰 볼 줄 0건 — {pred}의 id가 {VALID}에 없다(노트북에 올린 것과 같은 valid인지)")
        return 1
    if args.compare_only:
        out = MODELS / args.name
        if not (out / "config.json").exists():
            print(f"{out} 없음 — --compare-only는 이미 변환한 모델로만")
            return 1
    else:
        try:
            out = convert(args.merged, args.name)
        except (FileNotFoundError, FileExistsError) as e:
            print(e)
            return 1
        print(f"→ {out}")
    return report(compare(rows, preds, local_generate(args.name, out)))


def local_generate(name: str, out: Path) -> Callable[[dict], str]:
    """줄 → MLX 출력 글(게이트웨이 로컬 갈래 생성, 출력 상한은 노트북과 같은 LOCAL_MAX_TOKENS)"""
    from shared.llm import LOCAL_MAX_TOKENS, _mlx_generate

    cfg = {"base": str(out)}
    return lambda r: (
        _mlx_generate(name, cfg, r["prompt"], tools=r["tools"], max_tokens=LOCAL_MAX_TOKENS).text
    )


def report(diffs: list[dict]) -> int:
    """줄마다 같음·다름을 찍고 첫 호출이 모두 같으면 0, 아니면 1"""
    for d in diffs:
        print(
            f"{d['id']}: 글 {'같음' if d['same_text'] else '다름'} · 첫 호출 {'같음' if d['same_call'] else '다름'}"
        )
        if not d["same_text"]:
            print("  로컬  ", json.dumps(d["local"], ensure_ascii=False))
            print("  노트북", json.dumps(d["notebook"], ensure_ascii=False))
    same = sum(d["same_call"] for d in diffs)
    print(f"{len(diffs)}건 중 첫 호출 같음 {same}, 글 같음 {sum(d['same_text'] for d in diffs)}")
    return 0 if same == len(diffs) else 1


if __name__ == "__main__":
    sys.exit(main())

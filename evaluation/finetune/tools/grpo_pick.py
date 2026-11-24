"""학습 전 확인과 GRPO 프롬프트 고르기 — 튜닝 설계 §5.3·§6.2. 학습 줄(grpo_train.jsonl)을 표본 층(kinds.pick_kind — 앞
호출 → 행동 + 입력으로 읽은 첫 턴·직원 말의 의도)별로 고르게 뽑아 MLX 모델(models/<name>)에 넣고, 첫 호출을 GRPO
보상(`score_train_step`)으로 채점한다.

- check(학습 전 확인, 로컬 무료): 앞 차수 모델로 새 학습 데이터를 종류별로 채점한다 — 탐욕 디코딩 한 번. 이미 다 맞히는
  종류는 새 데이터가 가르칠 것이 없고, 틀리는 종류가 이번 SFT가 가르칠 것이다. 표를 out/check_<name>.txt에
- pick(GRPO 프롬프트 고르기): SFT 모델로 줄마다 탐욕 한 번 + 온도 GRPO_TEMP 표본 K번(GRPO 그룹과 같은 조건). GRPO는
  그룹 안 보상 차이로만 배운다 —
  · 표본 보상이 모두 같은 줄은 신호가 없다(늘 맞히거나, 늘 같은 모양으로 틀린다) → 빼고, 늘 맞히는 줄만 EASY_SHARE만큼
    섞는다(KL 없는 GRPO가 쉬운 경우를 잊지 않게)
  · 표본 K번에 만점이 한 번도 없는 줄(zero)은 GRPO가 정답을 찾지 못한다(맞힐 확률이 0에 가까우면 올릴 신호가 없다).
    종류별 zero 비율이 ZERO_WARN을 넘으면 그 종류는 GRPO가 아니라 SFT 데이터로 고쳐야 한다 — 표에 표시한다
  · 고른 줄 = 표본 보상이 갈리는 줄 전부 + 늘 맞히는 줄 일부 → data/grpo_train_hard_<모델 이름>.jsonl(같은 줄 모양).
    고른 줄은 그 SFT 모델이 틀리는 줄이라 모델(2B·4B)·학습 데이터 차수마다 따로다 — 모델 이름은 노트북 SFT 실행
    이름(<크기>-sft<차수>, 예 2b-sft4)과 같게 지어야 GRPO 노트북이 제 파일만 읽는다(다른 모델·옛 데이터로 고른 파일을
    쓰지 않게, 노트북은 고른 줄이 지금 grpo_train과 같은지도 본다)
- 표본: 종류마다 한 줄씩 돌아가며(GRPO_PICK_STAGE 난수, 줄 id 정렬 뒤) 전체 --n줄. 이름 조회가 목표인데 턴 정답 초안의
  환자 카드가 이미 입력에 있는 줄도 넣는다(바로 쓴 초안은 0 이하 — `score_train_step`)
- 생성은 게이트웨이 로컬 갈래와 같은 모델·채팅 템플릿·생각 끔. 프롬프트(약 5천 토큰)를 한 번만 넣고 그 상태를 복사해
  탐욕·표본을 낸다(같은 프롬프트를 K+1번 다시 읽지 않는다). 온도 표본의 난수는 줄마다 seed·줄 id로 정해(mx.random.seed)
  다시 돌려도 같다. 예측은 out/pick_<name>.jsonl에 한 줄씩(이어 돎 — 예측 줄의 줄 해시(row_hash)가 지금 학습 줄과 다르거나
  없으면 다시 낸다: 데이터를 다시 만들면 옛 예측을 쓰지 않게)
- K·GRPO_TEMP·출력 상한(LOCAL_MAX_TOKENS)은 GRPO 노트북 NUM_GEN·TEMPERATURE·MAX_NEW_TOKENS와 같아야 한다(테스트가 비교)

  uv run --group finetune python -m evaluation.finetune.tools.grpo_pick check <앞 차수 모델> [--n 400]
  uv run --group finetune python -m evaluation.finetune.tools.grpo_pick pick <SFT 모델> [--n 600] [--k 4]
"""

import argparse
import copy
import hashlib
import json
import random
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from evaluation.assistant_score import REWARD_ARGS, REWARD_TOOL, score_train_step
from evaluation.finetune.tools import kinds
from evaluation.finetune.tools.convert import MODELS, first_call
from evaluation.finetune.tools.examples import DATA
from generator.paths import output_paths

HERE = Path(__file__).resolve().parent
TRAIN = DATA / "grpo_train.jsonl"


def hard_path(name: str) -> Path:
    """고른 줄 파일 — 모델 이름(SFT 실행 이름)마다 따로"""
    return DATA / f"grpo_train_hard_{name}.jsonl"


SAMPLE = {"check": 400, "pick": 600}  # 표본 줄 수(로컬 2B 한 줄 약 5초 + 표본 하나에 약 2초)
K = 4  # 줄마다 온도 표본 수 — 노트북 NUM_GEN과 같게
GRPO_TEMP = 1.0  # 노트북 TEMPERATURE와 같게
EASY_SHARE = 0.25  # 고른 파일 중 늘 맞히는 줄의 몫
ZERO_WARN = 0.5  # 종류의 zero 줄 비율이 이 이상이면 GRPO로 못 고친다고 표시
GRPO_PICK_STAGE = "tool_train_grpo_pick"
TOP = REWARD_TOOL + REWARD_ARGS


def _prompt_text(row: dict) -> str:
    return json.dumps(row["prompt"], ensure_ascii=False)


def sample(rows: list[dict], n: int, seed: int, procs: tuple[str, ...] = ()) -> list[dict]:
    """종류(kinds.pick_kind, procs = 시술 말 목록)마다 한 줄씩 돌아가며 n줄 — 드문 종류는 다 들어가고 남은 몫은 흔한
    종류에서 더 뽑는다"""
    rng = random.Random(f"{seed}:{GRPO_PICK_STAGE}")
    groups: dict[str, list[dict]] = {}
    for r in sorted(rows, key=lambda r: r["id"]):
        groups.setdefault(kinds.pick_kind(r, procs), []).append(r)
    for k in sorted(groups):
        rng.shuffle(groups[k])
    out, depth = [], 0
    while len(out) < n and any(len(g) > depth for g in groups.values()):
        out += [groups[k][depth] for k in sorted(groups) if len(groups[k]) > depth]
        depth += 1
    return out[:n]


def row_hash(row: dict) -> str:
    """학습 줄 내용의 지문(sha256 앞 16자) — 이어 돌기가 같은 id의 다른 내용(다시 만든 데이터)을 가린다"""
    raw = json.dumps(row, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def row_seed(seed: int, row_id: str) -> int:
    """줄 하나의 온도 표본 난수 시드 — seed·GRPO_PICK_STAGE·줄 id에서(이어 돌아도 같은 표본)"""
    raw = f"{seed}:{GRPO_PICK_STAGE}:{row_id}".encode()
    return int.from_bytes(hashlib.sha256(raw).digest()[:4], "big")


def score(row: dict, text: str) -> float:
    return score_train_step(
        row["gold_turn"], row["prior_calls"], first_call(text), _prompt_text(row), row["target"]
    )["reward"]


def predict(row: dict, texts: list[str], procs: tuple[str, ...] = ()) -> dict:
    """줄 하나의 예측 줄 — texts[0]은 탐욕, 나머지는 온도 표본"""
    rewards = [score(row, t) for t in texts]
    return {
        "id": row["id"],
        "row_hash": row_hash(row),
        "kind": kinds.pick_kind(row, procs),
        "text": texts[0],
        "reward": rewards[0],
        "samples": rewards[1:],
    }


def signal(p: dict) -> str:
    """예측 줄의 GRPO 신호 — easy(표본 모두 만점) · mixed(표본 보상이 갈림) · zero(만점 없음, 보상은 갈림) ·
    flat(만점 없고 보상도 모두 같음). 표본이 없으면(check) 탐욕 결과로 easy·flat"""
    xs = p["samples"] or [p["reward"]]
    if all(x >= TOP for x in xs):
        return "easy"
    if len(set(xs)) == 1:
        return "flat"
    return "mixed" if any(x >= TOP for x in xs) else "zero"


def pick(
    rows: list[dict], preds: dict[str, dict], seed: int, share: float = EASY_SHARE
) -> list[dict]:
    """표본 보상이 갈리는 줄(mixed·zero) 전부 + 늘 맞히는 줄에서 share 몫만큼(고른 파일 기준) — 원래 순서. 보상이 모두
    같은 줄(flat)은 그룹 안 차이가 없어 뺀다"""
    done = [r for r in rows if r["id"] in preds]
    hard = [r for r in done if signal(preds[r["id"]]) in ("mixed", "zero")]
    easy = [r for r in done if signal(preds[r["id"]]) == "easy"]
    k = min(len(easy), round(len(hard) * share / (1 - share))) if hard else 0
    keep = {r["id"] for r in hard} | {
        r["id"] for r in random.Random(f"{seed}:{GRPO_PICK_STAGE}:easy").sample(easy, k)
    }
    return [r for r in rows if r["id"] in keep]


def table(preds: list[dict]) -> list[str]:
    """종류별 표 — 줄 수 · 탐욕 만점 비율 · 신호(easy·mixed·zero·flat). 만점 없는 줄(zero·flat)이 ZERO_WARN 이상인
    종류는 "← SFT로" 표시"""
    by: dict[str, list[dict]] = {}
    for p in preds:
        by.setdefault(p["kind"], []).append(p)
    out = ["  줄  탐욕만점  easy mixed  zero  flat  종류"]
    for k, ps in sorted(
        by.items(), key=lambda x: (sum(p["reward"] >= TOP for p in x[1]) / len(x[1]), x[0])
    ):
        sig = Counter(signal(p) for p in ps)
        top = sum(p["reward"] >= TOP for p in ps) / len(ps)
        stuck = (sig["zero"] + sig["flat"]) / len(ps) >= ZERO_WARN
        out.append(
            f"{len(ps):4d}   {top:5.0%}   {sig['easy']:4d} {sig['mixed']:5d} {sig['zero']:5d} {sig['flat']:5d}"
            f"  {k}{'  ← SFT로' if stuck else ''}"
        )
    n = len(preds)
    out.append(f"전체 {n}줄 · 탐욕 만점 {sum(p['reward'] >= TOP for p in preds) / max(1, n):.0%}")
    return out


def make_generate(name: str, k: int, seed: int):
    """줄 → [탐욕 글, 표본 글 k개] — 프롬프트 상태를 한 번 만들고 복사해 쓴다(shared.llm 로컬 갈래와 같은 모델·템플릿).
    표본 난수는 줄마다 row_seed로"""
    import mlx.core as mx
    import mlx_lm
    from mlx_lm.models.cache import make_prompt_cache
    from mlx_lm.sample_utils import make_sampler

    import shared.llm as llm

    cfg = {"base": str(MODELS / name)}
    samplers = [make_sampler(temp=0.0)] + [make_sampler(temp=GRPO_TEMP)] * k

    def generate(row: dict) -> list[str]:
        with llm._LOCAL_LOCK:
            model, tok, _label = llm._local_model(name, cfg)
            ids = tok.encode(llm._chat_prompt(tok, row["prompt"], row["tools"]))
            mx.random.seed(row_seed(seed, row["id"]))
            cache = make_prompt_cache(model)
            model(mx.array(ids[:-1])[None], cache=cache)
            mx.eval([c.state for c in cache])
            return [
                mlx_lm.generate(
                    model,
                    tok,
                    prompt=ids[-1:],
                    max_tokens=llm.LOCAL_MAX_TOKENS,
                    prompt_cache=copy.deepcopy(cache),
                    sampler=s,
                )
                for s in samplers
            ]

    return generate


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def run(
    rows: list[dict], pred_path: Path, generate, k: int, procs: tuple[str, ...] = ()
) -> dict[str, dict]:
    """표본 줄마다 예측을 pred_path에 이어 쓴다 → {id: 예측 줄}. 표본 수가 k보다 적거나 줄 해시가 지금 줄과 다른(없는)
    옛 줄은 다시 낸다(같은 id는 나중 줄)"""
    want = {r["id"]: row_hash(r) for r in rows}
    preds = {
        p["id"]: p
        for p in _read(pred_path)
        if len(p["samples"]) >= k and p.get("row_hash") == want.get(p["id"])
    }
    todo = [r for r in rows if r["id"] not in preds]
    print(f"표본 {len(rows)}줄 · 이미 {len(rows) - len(todo)} · 이번 {len(todo)}")
    pred_path.parent.mkdir(parents=True, exist_ok=True)
    with open(pred_path, "a", encoding="utf-8") as f:
        for i, row in enumerate(todo, 1):
            p = predict(row, generate(row), procs)
            preds[row["id"]] = p
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
            f.flush()
            if i % 50 == 0:
                print(f"  {i}/{len(todo)}", flush=True)
    return preds


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("cmd", choices=("check", "pick"))
    parser.add_argument("name", help="models/ 아래 모델 이름(convert로 만든 것)")
    parser.add_argument("--n", type=int)
    parser.add_argument("--k", type=int, default=K, help="pick의 줄마다 온도 표본 수")
    args = parser.parse_args(argv)
    if not (MODELS / args.name / "config.json").exists():
        print(f"{MODELS / args.name} 없음 — convert 먼저")
        return 1
    from evaluation.finetune.tools.audit import proc_words
    from evaluation.finetune.tools.skeletons import _seed

    conn = sqlite3.connect(f"file:{output_paths()['source']}?mode=ro", uri=True)
    procs = proc_words(conn)
    conn.close()
    seed, k = _seed(), args.k if args.cmd == "pick" else 0
    rows = sample(_read(TRAIN), args.n or SAMPLE[args.cmd], seed, procs)
    preds = run(
        rows,
        HERE / "out" / f"{args.cmd}_{args.name}.jsonl",
        make_generate(args.name, k, seed),
        k,
        procs,
    )
    lines = table([preds[r["id"]] for r in rows])
    if args.cmd == "check":  # 표본이 없다 — 표시는 "앞 차수 모델이 틀리는 종류"라는 뜻
        lines = [x.replace("← SFT로", "← 이번 SFT가 가르칠 것") for x in lines]
    if args.cmd == "pick":
        chosen = pick(rows, preds, seed)
        sig = Counter(signal(preds[r["id"]]) for r in chosen)
        out = hard_path(args.name)
        out.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in chosen), encoding="utf-8"
        )
        lines.append(f"고른 줄 {len(chosen)}: {dict(sig)} → {out}")
    report = HERE / "out" / f"{args.cmd}_{args.name}.txt"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"→ {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

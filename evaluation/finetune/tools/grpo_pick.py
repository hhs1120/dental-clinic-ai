"""학습 전 확인과 GRPO 프롬프트 고르기 — 튜닝 설계 §5.3·§6.2. 학습 줄(grpo_train.jsonl)을 표본 층(kinds.pick_kind — 앞
호출 → 행동 + 입력으로 읽은 첫 턴·직원 말의 의도)별로 고르게 뽑아 MLX 모델(models/<name>)에 넣고, 첫 호출을 GRPO
보상(`score_train_step`)으로 채점한다.

- check(학습 전 확인, 로컬 무료): 앞 차수 모델로 새 학습 데이터를 종류별로 채점한다 — 탐욕 디코딩 한 번. 이미 다 맞히는
  종류는 새 데이터가 가르칠 것이 없고, 틀리는 종류가 이번 SFT가 가르칠 것이다. 표를 out/check_<name>.txt에
- pick(GRPO 프롬프트 고르기): SFT 모델로 줄마다 탐욕 한 번 + 온도 GRPO_TEMP 표본 K번(GRPO 그룹과 같은 조건). GRPO는
  그룹 안 보상 차이로만 배운다 —
  · 표본 보상이 모두 같은 줄은 신호가 없다(늘 맞히거나, 늘 같은 모양으로 틀린다) → 빼고, 늘 맞히는 줄만 EASY_SHARE만큼
    섞는다(약한 KL만으로는 쉬운 경우를 잊을 수 있어서)
  · 표본 K번에 만점이 한 번도 없는 줄(zero)은 GRPO가 정답을 찾지 못한다(맞힐 확률이 0에 가까우면 올릴 신호가 없다).
    종류별 zero 비율이 ZERO_WARN을 넘으면 그 종류는 GRPO가 아니라 SFT 데이터로 고쳐야 한다 — 표에 표시한다
  · 만점이 한 번도 없는 줄(zero·flat)은 out/<stem>_zero.jsonl에 목록만 남긴다(SFT로 고칠 근거)
  · 고른 줄 = 표본 보상이 갈리는 줄(mixed, 많으면 종류마다 돌아가며) + 늘 맞히는 줄 EASY_SHARE(종류마다 돌아가며),
    합 MAX_PICK 이하. 차례 = 종류 돌기로 앞 HEAD줄(노트북 첫 MAX_STEPS — 모든 종류가 든다)과 나머지를 정하고 덩어리
    안은 고정 난수로 섞는다(노트북은 섞지 않고 이 차례로 돈다)
    → data/grpo_train_hard_<모델 이름>.jsonl(같은 줄 모양).
    고른 줄은 그 SFT 모델이 틀리는 줄이라 모델(2B·4B)·학습 데이터 차수마다 따로다 — 모델 이름은 노트북 SFT 실행
    이름(<크기>-sft<차수>, 예 2b-sft4)과 같게 지어야 GRPO 노트북이 제 파일만 읽는다(다른 모델·옛 데이터로 고른 파일을
    쓰지 않게, 노트북은 고른 줄이 지금 grpo_train과 같은지도 본다)
- 표본: 종류마다 한 줄씩 돌아가며(GRPO_PICK_STAGE 난수, 줄 id 정렬 뒤) 전체 --n줄. 이름 조회가 목표인데 턴 정답 초안의
  환자 카드가 이미 입력에 있는 줄도 넣는다(바로 쓴 초안은 0 이하 — `score_train_step`)
- 생성은 게이트웨이 로컬 갈래와 같은 모델·채팅 템플릿·생각 끔. 프롬프트(약 5천 토큰)를 한 번만 넣고 그 상태를 복사해
  탐욕·표본을 낸다(같은 프롬프트를 K+1번 다시 읽지 않는다). 앞부분(시스템 메시지 + 도구 설명 — 기준일이 같은 줄끼리
  같다)의 상태는 한 번 만들어 이어지는 줄이 다시 쓰고(그래서 줄을 앞부분 차례로 돈다), 온도 표본 K개는 한 묶음으로
  같이 낸다(batch_samples). 탐욕은 mlx_lm.generate 그대로. 온도 표본의 난수는 줄마다 seed·줄 id로 정해(mx.random.seed)
  다시 돌려도 같다. 예측은 out/pick_<name>.jsonl에 한 줄씩(이어 돎 — 예측 줄의 줄 해시(row_hash)가 지금 학습 줄과 다르거나
  없으면 다시 낸다: 데이터를 다시 만들면 옛 예측을 쓰지 않게)
- K·GRPO_TEMP·출력 상한(LOCAL_MAX_TOKENS)은 GRPO 노트북 NUM_GEN·TEMPERATURE·MAX_NEW_TOKENS와 같아야 한다(테스트가 비교)

  uv run --group finetune python -m evaluation.finetune.tools.grpo_pick check <앞 차수 모델> [--n 400]
  uv run --group finetune python -m evaluation.finetune.tools.grpo_pick pick <SFT 모델> [--n 600] [--k 8] [--pool]
      # --pool: 학습 줄 표본 대신 GRPO 문제 묶음의 뽑은 목록(grpo_pool build — data/grpo6_picklist.jsonl)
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
PICKLIST = DATA / "grpo6_picklist.jsonl"  # grpo_pool build가 쓰는 GRPO 문제 묶음의 뽑은 목록


def hard_path(name: str) -> Path:
    """고른 줄 파일 — 모델 이름(SFT 실행 이름)마다 따로"""
    return DATA / f"grpo_train_hard_{name}.jsonl"


SAMPLE = {"check": 400, "pick": 600}  # 표본 줄 수(로컬 2B 한 줄 약 5초 + 표본 하나에 약 2초)
K = 8  # 줄마다 온도 표본 수 — 노트북 NUM_GEN과 같게
GRPO_TEMP = 1.0  # 노트북 TEMPERATURE와 같게
EASY_SHARE = 0.25  # 고른 파일 중 늘 맞히는 줄의 몫
MAX_PICK = 800  # 고른 줄 상한(쉬운 줄 포함) — 노트북 MAX_STEPS 600으로 시작해 800까지 같은 데이터로 이어 간다
HEAD = 600  # 고른 파일의 앞 덩어리 — 노트북 첫 MAX_STEPS. 종류마다 돌아가며 정해 이 안에 모든 종류가 든다
ZERO_WARN = 0.5  # 종류의 zero 줄 비율이 이 이상이면 GRPO로 못 고친다고 표시
GRPO_PICK_STAGE = "tool_train_grpo_pick"
TOP = REWARD_TOOL + REWARD_ARGS
GATE_PICK = 600  # 관문 — 고를 줄이 이 이상이면 통과, 미달이면 C′를 한 번 늘린다(4B RL 설계 §3.2)


def _prompt_text(row: dict) -> str:
    return json.dumps(row["prompt"], ensure_ascii=False)


def sample(rows: list[dict], n: int, seed, procs: tuple[str, ...] = ()) -> list[dict]:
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
    rows: list[dict],
    preds: dict[str, dict],
    seed: int,
    share: float = EASY_SHARE,
    procs: tuple[str, ...] = (),
    cap: int = MAX_PICK,
) -> list[dict]:
    """표본 보상이 갈리고 만점이 있는 줄(mixed) + 늘 맞히는 줄에서 share 몫(고른 파일 기준)을 합 cap 이하로 → 종류마다
    한 줄씩 돌아가는 차례(sample)로 앞 HEAD줄(모든 종류가 든다)과 나머지를 정하고 덩어리 안은 고정 난수로 섞은 차례. mixed가 cap × (1 − share)보다 많거나 쉬운 줄을 덜 넣을 때는
    종류마다 돌아가며 고른다. 보상이 모두 같은 줄(flat)과 만점이 한 번도 없는 줄(zero — GRPO가 정답을 못 찾는다)은 뺀다"""
    done = [r for r in rows if r["id"] in preds]
    hard = [r for r in done if signal(preds[r["id"]]) == "mixed"]
    easy = [r for r in done if signal(preds[r["id"]]) == "easy"]
    hard = sample(hard, min(len(hard), round(cap * (1 - share))), seed, procs)
    k = min(len(easy), round(len(hard) * share / (1 - share))) if hard else 0
    easy = sample(easy, k, f"{seed}:easy", procs)
    order = sample(hard + easy, len(hard) + len(easy), f"{seed}:order", procs)
    # 종류 돌기 차례는 같은 깊이에서 도구별로 뭉친다 — 앞 HEAD줄·나머지 덩어리를 정한 뒤 덩어리 안에서 섞는다
    rng = random.Random(f"{seed}:{GRPO_PICK_STAGE}:shuffle")
    head, tail = order[:HEAD], order[HEAD:]
    rng.shuffle(head)
    rng.shuffle(tail)
    return head + tail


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


def prefix_key(row: dict) -> str:
    """줄의 앞부분(시스템 메시지 + 도구 설명) 열쇠 — 같은 열쇠의 줄은 렌더링한 프롬프트 앞부분이 같다"""
    raw = json.dumps([row["prompt"][:1], row["tools"]], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _repeat_cache(cache: list, k: int) -> list:
    """프롬프트 상태(묶음 1)를 k개 묶음으로 — KVCache(전체 어텐션)·ArraysCache(선형 어텐션·합성곱 상태)"""
    import mlx.core as mx
    from mlx_lm.models.cache import ArraysCache, KVCache

    out = []
    for c in cache:
        if isinstance(c, KVCache):
            n = KVCache()
            n.keys, n.values = mx.repeat(c.keys, k, axis=0), mx.repeat(c.values, k, axis=0)
            n.offset = c.offset
        elif isinstance(c, ArraysCache):
            n = ArraysCache(len(c.cache))
            n.cache = [None if x is None else mx.repeat(x, k, axis=0) for x in c.cache]
        else:
            raise TypeError(f"묶음으로 늘릴 수 없는 캐시 {type(c).__name__}")
        out.append(n)
    return out


def batch_samples(model, tok, cache: list, last: int, k: int, max_tokens: int) -> list[str]:
    """프롬프트 상태(cache — 마지막 토큰 last 앞까지)에서 온도 GRPO_TEMP 표본 k개를 한 묶음으로 — mlx_lm.generate의
    make_sampler(temp)와 같은 분포(로그 확률 / 온도에서 범주 표본), 끝 토큰(eos)에서 그 표본만 멈춘다(끝 토큰은 글에
    넣지 않는다), 출력 상한 max_tokens"""
    import mlx.core as mx

    batch = _repeat_cache(cache, k)
    eos = set(tok.eos_token_ids)
    y = mx.array([[last]] * k)
    out: list[list[int]] = [[] for _ in range(k)]
    done = [False] * k
    for _ in range(max_tokens):
        logits = model(y, cache=batch)[:, -1, :]
        logprobs = logits - mx.logsumexp(logits, axis=-1, keepdims=True)
        nxt = mx.random.categorical(logprobs * (1 / GRPO_TEMP))
        mx.eval(nxt)
        for i, t in enumerate(nxt.tolist()):
            if done[i]:
                continue
            if t in eos:
                done[i] = True
            else:
                out[i].append(t)
        if all(done):
            break
        y = nxt[:, None]
    return [tok.decode(x) for x in out]


def make_generate(name: str, k: int, seed: int):
    """줄 → [탐욕 글, 표본 글 k개] — shared.llm 로컬 갈래와 같은 모델·템플릿. 앞부분(prefix_key가 같은 줄의 시스템
    메시지 + 도구 설명) 상태는 한 번 만들어 다시 쓰고, 줄마다 나머지를 읽은 상태를 복사해 탐욕(mlx_lm.generate)과 표본
    묶음(batch_samples)을 낸다. 표본 난수는 줄마다 row_seed로"""
    import mlx.core as mx
    import mlx_lm
    from mlx_lm.models.cache import make_prompt_cache
    from mlx_lm.sample_utils import make_sampler

    import shared.llm as llm

    cfg = {"base": str(MODELS / name)}
    greedy = make_sampler(temp=0.0)
    head = {"ids": None, "cache": None}

    def _head_ids(tok, row: dict) -> list[int]:
        # 템플릿은 사용자 메시지가 있어야 렌더링한다 — 빈 사용자 메시지를 붙여 그 앞까지만
        msgs = [*row["prompt"][:1], {"role": "user", "content": ""}]
        text = llm._chat_prompt(tok, msgs, row["tools"])
        return tok.encode(text[: text.rindex("<|im_start|>user")])

    def generate(row: dict) -> list[str]:
        with llm._LOCAL_LOCK:
            model, tok, _label = llm._local_model(name, cfg)
            ids = tok.encode(llm._chat_prompt(tok, row["prompt"], row["tools"]))
            pre = _head_ids(tok, row)
            if ids[: len(pre)] != pre or len(pre) >= len(ids) - 1:
                pre = []  # 앞부분이 토큰째 같지 않으면 나눠 읽지 않는다
            if head["ids"] != pre:
                c = make_prompt_cache(model)
                if pre:
                    model(mx.array(pre)[None], cache=c)
                    mx.eval([x.state for x in c])
                head.update(ids=pre, cache=c)
            cache = copy.deepcopy(head["cache"])
            model(mx.array(ids[len(pre) : -1])[None], cache=cache)
            mx.eval([c.state for c in cache])
            mx.random.seed(row_seed(seed, row["id"]))
            text = mlx_lm.generate(
                model,
                tok,
                prompt=ids[-1:],
                max_tokens=llm.LOCAL_MAX_TOKENS,
                prompt_cache=copy.deepcopy(cache),
                sampler=greedy,
            )
            if not k:
                return [text]
            return [text, *batch_samples(model, tok, cache, ids[-1], k, llm.LOCAL_MAX_TOKENS)]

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
    # 앞부분이 같은 줄을 이어서 — make_generate가 앞부분 상태를 다시 쓴다(결과는 차례와 무관)
    todo = sorted((r for r in rows if r["id"] not in preds), key=prefix_key)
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


def source_of(row_id: str, pool_ids: set[str]) -> str:
    """줄의 출처 — C′(6차 묶음 새 뼈대 gq-, 4B RL 설계 §4.1) · C(GRPO 전용 뼈대 gr-) · A(문제 묶음 풀의 SFT에 쓰지 않은
    말투) · 학습 줄"""
    if row_id.startswith("gq-"):
        return "C′"
    if row_id.startswith("gr-"):
        return "C"
    return "A" if row_id in pool_ids else "학습 줄"


def source_table(rows: list[dict], preds: dict[str, dict], chosen: list[dict]) -> list[str]:
    """출처별 줄 수 · 탐욕 만점 비율 · 신호 · 고른 줄"""
    pool = DATA / "grpo6_pool.jsonl"
    ids = {r["id"] for r in _read(pool)}
    picked = {r["id"] for r in chosen}
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(source_of(r["id"], ids), []).append(preds[r["id"]])
    out = ["출처      줄  탐욕만점  easy mixed  zero  flat  고른 줄"]
    for src, ps in sorted(by.items()):
        sig = Counter(signal(p) for p in ps)
        top = sum(p["reward"] >= TOP for p in ps) / len(ps)
        out.append(
            f"{src:6s} {len(ps):5d}   {top:5.0%}   {sig['easy']:4d} {sig['mixed']:5d} {sig['zero']:5d}"
            f" {sig['flat']:5d}  {sum(p['id'] in picked for p in ps):5d}"
        )
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("cmd", choices=("check", "pick"))
    parser.add_argument("name", help="models/ 아래 모델 이름(convert로 만든 것)")
    parser.add_argument("--n", type=int)
    parser.add_argument("--k", type=int, default=K, help="pick의 줄마다 온도 표본 수")
    parser.add_argument(
        "--pool", action="store_true", help="pick — GRPO 문제 묶음의 뽑은 목록(PICKLIST)에서"
    )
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
    if args.pool:
        if args.cmd != "pick" or not PICKLIST.exists():
            print(f"--pool은 pick만, {PICKLIST} 필요 — grpo_pool build 먼저")
            return 1
        rows = _read(PICKLIST)[: args.n]
    else:
        rows = sample(_read(TRAIN), args.n or SAMPLE[args.cmd], seed, procs)
    stem = f"{args.cmd}{'_pool' if args.pool else ''}_{args.name}"
    preds = run(
        rows,
        HERE / "out" / f"{stem}.jsonl",
        make_generate(args.name, k, seed),
        k,
        procs,
    )
    lines = table([preds[r["id"]] for r in rows])
    if args.cmd == "check":  # 표본이 없다 — 표시는 "앞 차수 모델이 틀리는 종류"라는 뜻
        lines = [x.replace("← SFT로", "← 이번 SFT가 가르칠 것") for x in lines]
    if args.cmd == "pick":
        chosen = pick(rows, preds, seed, procs=procs)
        sig = Counter(signal(preds[r["id"]]) for r in chosen)
        # 만점이 한 번도 없는 줄 — zero(보상은 갈림)·flat(모두 같은 틀린 보상). easy는 flat이 아니다
        zero = [preds[r["id"]] for r in rows if signal(preds[r["id"]]) in ("zero", "flat")]
        (HERE / "out" / f"{stem}_zero.jsonl").write_text(
            "".join(
                json.dumps(
                    {"id": p["id"], "kind": p["kind"], "signal": signal(p)}, ensure_ascii=False
                )
                + "\n"
                for p in zero
            ),
            encoding="utf-8",
        )
        if args.pool:
            lines += source_table(rows, preds, chosen)
        lines.append(f"만점 없는 줄(zero·flat) {len(zero)}(고르지 않음) → out/{stem}_zero.jsonl")
        out = hard_path(args.name)
        out.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in chosen), encoding="utf-8"
        )
        lines.append(f"고른 줄 {len(chosen)}: {dict(sig)} → {out}")
    report = HERE / "out" / f"{stem}.txt"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"→ {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

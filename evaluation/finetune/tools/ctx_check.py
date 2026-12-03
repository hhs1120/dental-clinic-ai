"""문맥·자연스러움 검사 — 학습 줄의 서로 다른 대화를 Claude Code 보조 에이전트가 읽고 통과·걸림을 표시한다
(4B RL 설계 §2.4). 시험지는 다른 에이전트가 두 쪽(익숙한·처음 보는)을 섞어 쪽 표시 없이 읽는다(§6.2·§6.4).

- 입력: 이미 빌드된 줄 파일(jsonl, grpo 줄 모양 — `prompt`의 앞 대화·이번 말, `gold_turn`, `meta.turn`). 줄이 아니라
  대화(변형 = 뼈대 id + 변형 번호, `variant_key`) 하나가 검사 단위다. 시험지 줄은 짝 열쇠 `pair`·쪽 `side`를 더 가진다
- 걸림 기준은 criteria(blind) 그대로(시험지만 BLIND_CRITERIA 덧붙임). 걸린 대화는 같은 뼈대로 말만 다시 채워(말투 작업과 같은 경로) 6차 전용 덮어쓰기 캐시
  CHECK_CACHE에 쓴다 — 키에 SFT6_CHECK_STAGE. 5차 llm/cache.jsonl은 읽기만(overlay는 사본을 돌려준다). 다시 채운 뒤에도
  걸리면 그 변형만 뺀다(dropped). 시험지(blind)는 다시 채우지 않고 한쪽이라도 걸리면 짝째 뺀다
- 폴더: 조각 `<root>/jobs/ctx/ctx-<세트>-NNN.jsonl`, 결과 `<root>/results/ctx/ctx-<세트>-NNN.claude-code.jsonl`(둘 다
  gitignore — 말투 작업 조각과 섞이지 않게 하위 폴더), 판정 기록 `<root>/check_log.jsonl`(커밋)
  시험지(blind) 세트의 짝 지도 `data/r6/<세트>.blind_map.json`·판정 기록 `data/r6/check_log_blind.jsonl` — 시험지 말이
  인용되므로 커밋 안 되는 data/r6(에이전트가 읽는 폴더 밖)

  python -m evaluation.finetune.tools.ctx_check export <세트> <줄 파일> [--blind] [--seed N]   # 조각(과금 없음)
  python -m evaluation.finetune.tools.ctx_check import <세트>                                  # 결과 → 판정 기록

Claude Code 경로: export가 낸 조각마다 보조 에이전트(general-purpose, 모델 sonnet) 하나에 아래 지시를 그대로 맡기고,
모두 끝나면 import. 시험지 조각은 6차 SFT·C′를 검사한 에이전트와 다른 에이전트에 맡긴다. 에이전트에는 이 지시와 조각만
준다(dev2·dev3·시험지·평가 결과는 주지 않는다). 결과 파일을 손으로 고치지 않는다.

> `<조각>`은 JSONL이고 한 줄이 대화 하나다 — `id`, `turns`(`user` 직원 말, `reply` 비서 답, 마지막 답은 빈칸일 수
> 있다), `gold`(턴마다 그 말이 가르칠 도구 호출 `tools`·`args` — 뼈대의 정답). 아래 기준으로 대화마다 통과 또는 걸림을
> 정한다. 맞춤법·말투 취향은 걸지 않는다.
> 기준: (이 모듈의 criteria(blind) 글을 그대로 붙여 준다 — export가 찍는다. 시험지 조각만 "낯선 표현 자체는 걸지
> 않는다"가 붙는다)
> 1. 대화마다 직접 읽고 판단한다(코드나 규칙으로 찍어내지 않는다).
> 2. `evaluation/finetune/tools/llm/r6/results/ctx/<조각 파일 이름에서 .jsonl을 뺀 것>.claude-code.jsonl`에 대화마다 한 줄
>    `{"id": <대화 id>, "verdict": "pass" | "flag", "reason": <걸림이면 어느 기준(①~④)과 이유 한 문장, 통과면 빈 문자열>}`
>    (조각의 대화 전부, 순서대로).
> 3. 결과 파일 경로, 대화 수, 걸림 수만 짧게 보고한다. 다른 파일은 건드리지 않는다.
"""

import argparse
import copy
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

from evaluation.assistant_reserve import _seed
from evaluation.finetune.tools import phrasing
from evaluation.finetune.tools import round6 as r6
from generator.llm_jobs import _hash

CRITERIA = (
    '걸림 기준(고정) — ① 실제 데스크 직원이 쓰지 않을 말(예: 직원이 "초안"이라고 부름, "예약으로 예약해"). '
    "② 앞 대화와 이어지지 않거나 뜻이 정해지지 않는 말. "
    "③ 뼈대가 가르치려는 상황(날짜 없음·시술 없음 등)을 말이 드러내지 못하거나 정답(gold)과 어긋남. "
    "④ 말이 뼈대에 없는 조건을 덧붙인 경우만(뼈대에 없는 날짜·시각·사람·요구가 끼어듦). "
    "뼈대 조합 자체의 현실성은 걸지 않는다. 맞춤법·말투 취향은 걸지 않는다."
)
BLIND_CRITERIA = " 낯선 표현 자체는 걸지 않는다."  # 시험지(blind)에만 — 처음 보는 쪽 말투를 낯섦으로 걸지 않게(§6.4)
CHUNK = 90  # 조각 하나의 대화 수(설계 §2.4 — 80~100)
SFT6_CHECK_STAGE = "tool_train_sft6_check"  # 다시 채운 말의 덮어쓰기 캐시 키 단계(§2.4)
CHECK_CACHE = phrasing.LLM_DIR / "r6" / "check_cache.jsonl"
BLIND_STAGE = "tool_ctx_blind"  # 시험지 조각 섞기 난수 단계(§6.4)
DIALOG_AFTER = "앞 대화:\n"
NOW_MARK = "이번 말: "
TODAY_MARK = "\n오늘: "


def criteria(blind: bool) -> str:
    """에이전트에 붙여 줄 걸림 기준 — 시험지(blind) 조각만 BLIND_CRITERIA를 덧붙인다"""
    return CRITERIA + (BLIND_CRITERIA if blind else "")


def _check_name(set_name: str) -> None:
    """세트 이름에 '-'가 있으면 조각 glob(ctx-<세트>-*)이 다른 세트의 조각을 잡는다 — 막는다"""
    if "-" in set_name:
        raise ValueError(f"세트 이름 {set_name!r}에 '-' — 조각 이름이 다른 세트와 겹친다")


def split_key(variant_key: str) -> tuple[str, int]:
    """변형 열쇠 'tr-007-1' → (뼈대 id 'tr-007', 변형 번호 1)"""
    skeleton, v = variant_key.rsplit("-", 1)
    return skeleton, int(v)


def _history(text: str) -> list[tuple[str, str]]:
    """앞 대화 글 → [(직원 말, 비서 답)] — 카드 줄은 뺀다"""
    turns: list[list[str]] = []
    for line in text.splitlines():
        if line.startswith("직원: "):
            turns.append([line[len("직원: ") :], ""])
        elif line.startswith("AI 비서: ") and turns:
            turns[-1][1] = line[len("AI 비서: ") :]
        elif line.startswith("카드: "):
            continue
        elif turns and turns[-1][1]:
            turns[-1][1] += "\n" + line
        elif line.strip():
            print(f"앞 대화의 표시 없는 줄을 버림: {line[:40]!r}", file=sys.stderr)
    return [(u, r.strip()) for u, r in turns]


def _turns_of(row: dict) -> list[dict]:
    """줄 하나의 프롬프트 → 그 턴까지의 [{user, reply}] (이번 턴 답은 빈칸)"""
    text = next(m["content"] for m in reversed(row["prompt"]) if m["role"] == "user")
    now = text.split(NOW_MARK)[-1].split("\n</external_data>")[0].strip()
    prior = []
    if DIALOG_AFTER in text:
        head = text.split(DIALOG_AFTER, 1)[1].split(TODAY_MARK, 1)[0]
        prior = _history(head)
    return [*({"user": u, "reply": r} for u, r in prior), {"user": now, "reply": ""}]


def dialogs(rows: list[dict]) -> list[dict]:
    """줄 → 서로 다른 대화 하나씩 [{id, variant_key, turns, gold}] — 줄 id 'tr-001-1:3'의 앞부분(뼈대-변형)이 같으면
    한 대화, 가장 늦은 턴 줄에서 앞 대화 전체를 읽는다(마지막 턴의 답은 줄에 없어 빈칸). id 차례.
    gold = 턴마다 그 말의 정답 호출(`gold_turn`의 tools·args, 줄이 없는 턴은 None). 줄에 pair·side가 있으면 따라 나온다"""
    by: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by[r["id"].rsplit(":", 1)[0]].append(r)
    out = []
    for key in sorted(by):
        group = by[key]
        last = max(group, key=lambda r: r["meta"]["turn"])
        turns = _turns_of(last)
        gold: list[dict | None] = [None] * len(turns)
        for r in group:
            g = r["gold_turn"]
            gold[r["meta"]["turn"]] = {"tools": g["tools"], "args": g["args"]}
        d = {"id": key, "variant_key": key, "turns": turns, "gold": gold}
        for extra in ("pair", "side"):
            if extra in last:
                d[extra] = last[extra]
        out.append(d)
    return out


def jobs_dir(root: Path) -> Path:
    return root / "jobs" / "ctx"


def results_dir(root: Path) -> Path:
    return root / "results" / "ctx"


def blind_map_path(private: Path, set_name: str) -> Path:
    """blind 짝 지도 — 시험지 줄 열쇠가 들어 있어 커밋 안 되는 data/r6(에이전트가 읽는 폴더 밖)"""
    return private / f"{set_name}.blind_map.json"


def log_path(root: Path) -> Path:
    return root / "check_log.jsonl"


def blind_log_path(private: Path) -> Path:
    """시험지(blind) 판정 기록 — 이유에 시험지 말이 인용되므로 커밋 안 되는 data/r6"""
    return private / "check_log_blind.jsonl"


def _chunk_path(root: Path, set_name: str, n: int) -> Path:
    return jobs_dir(root) / f"ctx-{set_name}-{n:03d}.jsonl"


def _blind_chunks(items: list[dict], size: int, rng: random.Random) -> list[list[dict]]:
    """짝 두 쪽이 서로 다른 조각에 들게 나눈다 — 짝 차례를 섞고 j번째 짝의 한 쪽은 j % k, 다른 쪽은 다른 조각 중
    가장 적게 찬 곳(같으면 난수로) — 조각마다 size + 1 이하"""
    pairs: dict[str, list[dict]] = defaultdict(list)
    for d in items:
        pairs[d["pair"]].append(d)
    bad = sorted(n for n, sides in pairs.items() if len(sides) != 2)
    if bad:
        raise ValueError(
            f"짝이 두 쪽이 아닌 열쇠: {bad[:5]} — 익숙한·처음 보는 두 쪽이 있어야 한다"
        )
    k = max(2, -(-len(items) // size))
    chunks: list[list[dict]] = [[] for _ in range(k)]
    order = sorted(pairs)
    rng.shuffle(order)
    for j, name in enumerate(order):
        sides = pairs[name]
        rng.shuffle(sides)
        c = j % k
        chunks[c].append(sides[0])
        others = [i for i in range(k) if i != c]
        low = min(len(chunks[i]) for i in others)
        chunks[rng.choice([i for i in others if len(chunks[i]) == low])].append(sides[1])
    for c in chunks:
        rng.shuffle(c)
    return [c for c in chunks if c]


def export(
    set_name: str,
    rows: list[dict],
    root: Path,
    seed,
    blind: bool = False,
    chunk: int = CHUNK,
    private: Path = r6.R6,
) -> list[Path]:
    """줄 → 조각 파일 목록. 옛 조각(같은 세트)은 지운다. blind면 짝 두 쪽을 섞고 쪽·짝 표시를 지운 id(c-<세트>-NNNN)로
    내며 id → {key, pair}는 조각 밖 지도 파일에만 둔다(§6.4). 판정 기록이 있는 세트를 다른 방식(blind·일반)으로 내면
    옛 기록이 섞이므로 멈춘다(다른 세트 이름으로)"""
    _check_name(set_name)
    if any(e["blind"] != blind for e in _log(root, private) if e["set"] == set_name):
        raise ValueError(
            f"세트 {set_name}은 다른 방식(blind {not blind})의 판정 기록이 있다 — 다른 세트 이름으로"
        )
    found = dialogs(rows)
    jobs_dir(root).mkdir(parents=True, exist_ok=True)
    for old in jobs_dir(root).glob(f"ctx-{set_name}-*.jsonl"):
        old.unlink()
    if not blind:
        blind_map_path(private, set_name).unlink(
            missing_ok=True
        )  # 옛 시험지 지도가 남아 섞이지 않게
    if blind:
        rng = random.Random(f"{seed}:{BLIND_STAGE}:{set_name}")
        groups = _blind_chunks(found, chunk, rng)
        mapping, n = {}, 0
        shown = []
        for g in groups:
            part = []
            for d in g:
                n += 1
                pid = f"c-{set_name}-{n:04d}"
                mapping[pid] = {"key": d["id"], "pair": d["pair"]}
                part.append({"id": pid, "turns": d["turns"], "gold": d["gold"]})
            shown.append(part)
        private.mkdir(parents=True, exist_ok=True)
        blind_map_path(private, set_name).write_text(
            json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    else:
        shown = [
            [{"id": d["id"], "turns": d["turns"], "gold": d["gold"]} for d in found[i : i + chunk]]
            for i in range(0, len(found), chunk)
        ]
    paths = []
    for n, part in enumerate(shown):
        paths.append(_chunk_path(root, set_name, n))
        phrasing.write_jsonl(paths[-1], part)
    return paths


def _result_files(root: Path, set_name: str | None) -> list[Path]:
    folder = results_dir(root)
    pattern = f"ctx-{set_name}-*.claude-code.jsonl" if set_name else "*.claude-code.jsonl"
    return sorted(folder.glob(pattern)) if folder.exists() else []


def read_verdicts(root: Path, set_name: str | None = None) -> dict[str, str | None]:
    """세트(없으면 전부)의 결과 파일 → {대화 id: 걸림 이유 | None(통과)}"""
    out: dict[str, str | None] = {}
    for f in _result_files(root, set_name):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                out[r["id"]] = None if r["verdict"] == "pass" else (r.get("reason") or "이유 없음")
    return out


def _log(root: Path, private: Path) -> list[dict]:
    """판정 기록 — 일반 세트(llm/r6, 커밋)와 시험지 세트(data/r6, 커밋 안 함)를 함께 읽는다"""
    out = []
    for path in (log_path(root), blind_log_path(private)):
        out += phrasing.read_jsonl(path) if path.exists() else []
    return out


def import_verdicts(set_name: str, root: Path, private: Path = r6.R6) -> dict[str, int]:
    """그 세트의 결과 파일 → 판정 기록에 한 회차로 추가하고 그 세트의 결과 파일만 치운다. 조각에 있는데 판정이 없는
    대화 수를 missing으로 센다(있으면 기록하지 않는다). blind 세트는 지도로 짝 열쇠에 되돌려 data/r6 기록에 쓴다"""
    _check_name(set_name)
    expected = [
        d["id"]
        for f in sorted(jobs_dir(root).glob(f"ctx-{set_name}-*.jsonl"))
        for d in phrasing.read_jsonl(f)
    ]
    verdicts = read_verdicts(root, set_name)
    missing = [i for i in expected if i not in verdicts]
    report = {"pass": 0, "flag": 0, "missing": len(missing)}
    if missing:
        return report
    map_file = blind_map_path(private, set_name)
    mapping = json.loads(map_file.read_text(encoding="utf-8")) if map_file.exists() else None
    target = blind_log_path(private) if mapping else log_path(root)
    log = phrasing.read_jsonl(target) if target.exists() else []
    rnd = 1 + max((e["round"] for e in log if e["set"] == set_name), default=0)
    for i in expected:
        reason = verdicts[i]
        report["pass" if reason is None else "flag"] += 1
        log.append(
            {
                "set": set_name,
                "round": rnd,
                "key": mapping[i]["pair"] if mapping else i,
                "blind": mapping is not None,
                "verdict": "pass" if reason is None else "flag",
                "reason": reason or "",
            }
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    phrasing.write_jsonl(target, log)
    for f in _result_files(root, set_name):
        f.unlink()
    return report


def _flags(root: Path, set_name: str, private: Path) -> dict[str, set[int]]:
    out: dict[str, set[int]] = defaultdict(set)
    for e in _log(root, private):
        if e["set"] == set_name and e["verdict"] == "flag":
            out[e["key"]].add(e["round"])
    return out


def flagged(root: Path, set_name: str, private: Path = r6.R6) -> set[str]:
    """한 번이라도 걸린 열쇠(회차 무관)"""
    return set(_flags(root, set_name, private))


def checked(root: Path, set_name: str, private: Path = r6.R6) -> set[str]:
    """판정 기록이 있는 열쇠(통과·걸림 무관) — 6차 빌드가 판정 없는 train 변형을 잡는다(§2.4)"""
    return {e["key"] for e in _log(root, private) if e["set"] == set_name}


def last_round(root: Path, set_name: str, private: Path = r6.R6) -> dict[str, int]:
    """열쇠마다 판정 기록의 마지막 회차 — 시험지 check-export가 낸 뒤 회차의 판정만 받게(§6.2)"""
    out: dict[str, int] = {}
    for e in _log(root, private):
        if e["set"] == set_name:
            out[e["key"]] = max(out.get(e["key"], 0), e["round"])
    return out


def latest_flagged(root: Path, set_name: str, private: Path = r6.R6) -> set[str]:
    """가장 최근 판정(그 열쇠의 마지막 회차)이 걸림인 열쇠 — 다시 채운 뒤 아직 새 판정을 받지 않은 변형을 가린다"""
    last: dict[str, dict] = {}
    for e in _log(root, private):
        if e["set"] == set_name and e["round"] >= last.get(e["key"], {}).get("round", 0):
            last[e["key"]] = e
    return {k for k, e in last.items() if e["verdict"] == "flag"}


def to_refill(root: Path, set_name: str, private: Path = r6.R6) -> set[str]:
    """다시 채울 변형 — 가장 최근 회차에 처음 걸린 것(blind 세트는 다시 채우지 않는다)"""
    log = [e for e in _log(root, private) if e["set"] == set_name]
    if not log or any(e["blind"] for e in log):
        return set()
    latest = max(e["round"] for e in log)
    return {k for k, rounds in _flags(root, set_name, private).items() if rounds == {latest}}


def dropped(root: Path, set_name: str, private: Path = r6.R6) -> set[str]:
    """뺄 열쇠 — 두 회차 걸린 변형(그 변형만), blind 세트는 한 번이라도 걸린 짝(짝째)"""
    blind = {e["key"] for e in _log(root, private) if e["set"] == set_name and e["blind"]}
    return {
        k
        for k, rounds in _flags(root, set_name, private).items()
        if k in blind or len(rounds) >= 2
    }


def overlay_key(job_key: str, variant: int) -> str:
    """덮어쓰기 캐시 열쇠 — 말투 작업 키 + SFT6_CHECK_STAGE + 변형 번호"""
    return _hash([job_key, SFT6_CHECK_STAGE, variant])


def add_refill(check_cache: Path, cache: dict, item: str, variant: int, turns: list[dict]) -> None:
    """뼈대 item의 variant번(1부터) 변형을 다시 채운 turns로 덮어쓰기 캐시에 쓴다 — 5차 캐시는 건드리지 않는다"""
    lines = phrasing.read_jsonl(check_cache) if check_cache.exists() else []
    key = overlay_key(cache[item]["key"], variant)
    lines = [x for x in lines if x["key"] != key]
    lines.append(
        {
            "key": key,
            "item": item,
            "variant": variant,
            "stage": SFT6_CHECK_STAGE,
            "turns": turns,
        }
    )
    phrasing.write_jsonl(check_cache, sorted(lines, key=lambda x: (x["item"], x["variant"])))


def overlay(cache: dict, check_cache: Path) -> dict:
    """말투 캐시({뼈대 id: 항목}) 사본에 덮어쓰기 캐시의 변형을 얹어 돌려준다 — 원본·5차 파일은 그대로. 열쇠가
    지금 작업과 맞지 않는 줄(작업이 바뀜)은 쓰지 않는다"""
    out = dict(cache)
    for x in phrasing.read_jsonl(check_cache) if check_cache.exists() else []:
        entry = out.get(x["item"])
        if entry is None or x["key"] != overlay_key(entry["key"], x["variant"]):
            continue
        if entry is cache[x["item"]]:
            entry = out[x["item"]] = copy.deepcopy(entry)
        entry["output"]["variants"][x["variant"] - 1] = {"turns": x["turns"]}
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    exp = sub.add_parser("export", help="줄 파일 → 검사 조각(과금 없음)")
    exp.add_argument("set")
    exp.add_argument("rows", type=Path)
    exp.add_argument("--blind", action="store_true", help="시험지 — 짝을 섞고 쪽 표시를 지운다")
    exp.add_argument("--seed", type=int, default=None)
    imp = sub.add_parser("import", help="결과 → 판정 기록")
    imp.add_argument("set")
    args = parser.parse_args(argv)
    root = r6.LLM_ROOT
    if args.cmd == "export":
        rows = phrasing.read_jsonl(args.rows)
        seed = _seed() if args.seed is None else args.seed
        for p in export(args.set, rows, root, seed, blind=args.blind):
            print(p)
        print(f"기준(에이전트 지시에 그대로):\n{criteria(args.blind)}")
        return 0
    report = import_verdicts(args.set, root)
    print(", ".join(f"{k} {v}" for k, v in report.items()))
    if report["missing"]:
        return 1
    print(
        f"다시 채울 변형 {len(to_refill(root, args.set))}, 뺄 열쇠 {len(dropped(root, args.set))}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

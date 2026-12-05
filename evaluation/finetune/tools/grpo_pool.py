"""GRPO 문제 묶음 — 튜닝 설계 §6.2. SFT 모델(5차)이 학습 문제를 거의 외워 GRPO 신호가 적어, 고르기에 올릴 줄을 세
출처에서 모은다. SFT 파일(sft_*·grpo_train·grpo_valid·assistant_train.json·coverage.json)·skeletons.json·말투
cache.jsonl은 읽기만 한다(빌드가 앞뒤 sha256을 견준다).

- 학습 줄: grpo_train에서 grpo_pick.sample(표본 층마다 돌아가며)로 TRAIN_N — 앞 600줄이 맥 고르기가 본 줄과 같다
- A: 보강 11단계 뒤 뼈대(examples.FIX11_TAGS)에서 SFT 빌드가 변형 상한으로 버린 통과 변형(examples pool_mode "A" — 같은
  차례·같은 거르기) → train 쪽에서 표본 층마다 돌아가며 A_N. 상황은 SFT가 본 것, 말만 새것
- C: dev2에서 틀린 종류를 겨냥해 이미 있는 뼈대 갈래(SLOTS)를 새 단계 난수(GRPO6_STAGE)로 다시 뽑은 GRPO 전용 뼈대
  (data/skeletons_grpo.json, id gr-NNN, 꼬리표 grpo6)와 전용 말투(llm/grpo/ — 지시 = 기존 지시 + PROMPT_MORE, 캐시
  llm/grpo/cache.jsonl) → examples pool_mode "C" → train 쪽에서 C_N
  · 격리: 환자·날짜는 보강 5단계부터와 같이 dev·test·떼어 둔 환자(확장 평가셋 환자 포함)를 피하고, 씨앗 문장은 기존
    dev·test 닮음(_attempt)에 더해 dev2 문장 닮음(skeletons.SIMILAR)·dev2 구절 포함(dev2_phrases)도 거른다. test·test2는
    읽지 않는다(dev2가 같은 틀에서 나온 test2의 대리)
  · "첫 시간" 묶음(FIRST_FORCED)은 첫 턴 이름 예약 + 오전 가장 이른 칸(정답 window=오전, start 없음) — 앞 목록이 없어
    정답이 갈리지 않는 갈래만, must.keep의 "오전"은 빼고 must.note로 그 시간대의 첫 자리를 말하게 한다(오전·아침은
    아래 시각 읽기가 본다)
  · 말투 검사(variant_problems에 더하는 c_problems): 턴마다 바꿔 쓴 말의 시각 읽기(reading — 하네스 시각 읽기
    backend.assistant_ground.times의 숫자·우리말 시각 + 오전·오후 + 늦은 시각 + N시 이후)가 씨앗과 같아야 하고, dev2
    문장과 닮지 않고 dev2 구절을 담지 않는다. 걸린 변형은 버리고 import가 llm/grpo/rejected.jsonl에 모아 둔다
- 검증 줄(data/grpo6_hold.jsonl): A·C의 valid 쪽(뼈대 분할 — 풀 줄과 뼈대가 겹치지 않는다) 각 HOLD_EACH + grpo_valid
  HOLD_TRAIN — 노트북이 단계를 고르는 데만 쓴다
- 고르기 목록(data/grpo6_picklist.jsonl): 1부(build a) = 학습 줄 + A, 2부(build c) = 1부 그대로 + C. grpo_pick pick
  --pool이 같은 예측 파일에 이어 쓰므로 나눠 돌려도 한 번에 돌린 것과 같다. 풀(data/grpo6_pool.jsonl) = A·C train
  줄 전부 — 노트북 출처 확인이 grpo_train과 합쳐 본다. 줄에 출처 칸을 두지 않는다(줄 해시·출처 확인이 그대로 — 출처는
  id로: gr- = C, 풀에 있는 tr- = A)

  python -m evaluation.finetune.tools.grpo_pool build a            # 학습 줄 + A (1부)
  python -m evaluation.finetune.tools.grpo_pool skeletons          # C 뼈대 → data/skeletons_grpo.json
  python -m evaluation.finetune.tools.grpo_pool export|split|check FILE|import   # C 말투(phrasing과 같은 흐름)
  python -m evaluation.finetune.tools.grpo_pool build c            # + C (2부)
"""

import argparse
import hashlib
import itertools
import json
import random
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from backend.assistant_ground import times
from evaluation.finetune.tools import examples, grpo_pick, kinds, phrasing, workers
from evaluation.finetune.tools import skeletons as sks
from generator.paths import ROOT, output_paths
from shared.clinic import load_clinic

GRPO6_STAGE = "tool_train_grpo6"  # C 뼈대 난수 단계
TAG = "grpo6"
DATA = examples.DATA
SKELETONS = DATA / "skeletons_grpo.json"
LLM_ROOT = phrasing.LLM_DIR / "grpo"
PROMPT_MORE = ROOT / "prompts" / "tool_train_phrasing_grpo.md"
POOL = DATA / "grpo6_pool.jsonl"
HOLD = DATA / "grpo6_hold.jsonl"
PICKLIST = grpo_pick.PICKLIST
COVERAGE = DATA / "coverage_grpo6.json"
TRAIN_N, A_N, C_N = 1200, 700, 900  # 고르기에 올리는 줄 수(출처마다)
HOLD_EACH, HOLD_TRAIN = 150, 400  # 검증 줄 — A·C valid 쪽 각각, grpo_valid
FIRST_FORCED = (
    "name_first_more#am_first"  # "첫 시간" 묶음 — 갈래 name_first_more + 오전 가장 이른 칸
)
# (유형, 갈래): 뼈대 수 — 겨냥 종류마다(튜닝 설계 §6.2). 갈래는 이미 있는 생성기(skeletons) 그대로
SLOTS = {
    ("booking", FIRST_FORCED): 10,  # 첫 시간 — window=오전
    ("booking", "latest"): 10,  # 제일 늦은 — free_slots 먼저, 마지막 칸
    ("booking", "latest_more"): 8,
    ("booking", sks.LATEST_FIRST): 8,
    ("booking", "latest_next_one"): 4,
    ("booking", "after_direct"): 6,  # N시 이후 — free_slots 먼저, 그 뒤 첫 칸
    ("booking", "after_chart"): 6,
    ("booking", sks.AFTER_FIRST): 5,
    ("booking", "after_next_one"): 3,
    ("reference", "long_ref"): 11,  # n번째 → 그 줄의 환자
    ("reference", "ref_more"): 6,
    ("reference", "ref_call"): 8,
    ("lookup", "claims_list_chart"): 5,
    ("booking", "long_homonym"): 8,  # 목록 뒤 이름 예약·동명이인
    ("booking", "homonym_book"): 6,
    ("booking", "name_pick"): 6,
    ("refuse", "homonym_out"): 5,
    ("refuse", "long_nochart"): 5,
    ("booking", "far_book"): 15,  # 날짜 — 다다음 주·N일
    ("booking", "name_first_more"): 10,
    ("booking", "ask_fill"): 5,  # 값 빠진 예약 뒤 채우기
    ("booking", "call_ask_fill"): 5,
    ("booking", "ask_fill_pron"): 5,
    ("lookup", "calls_book_words"): 7,  # 비슷한 도구
    ("lookup", "span_calls"): 6,
    ("lookup", "claims_after"): 6,
    ("lookup", "next_tool"): 6,
    ("delegate", "doc_question"): 7,  # 문서 질문 뒤 짧은 추가 질문
    ("delegate", "doc_swap"): 8,
}
FIRST_TRIES = 6  # "첫 시간" 자리 — 오전 가장 이른 칸이 나올 때까지 MAX_TRIES의 이 배수
FIRST_NOTE = (
    "몇 시라고 말하지 않고, 오전(또는 아침) 중 가장 이른 빈 자리로 잡아 달라는 뜻으로 말한다"
)
PHRASE_MIN = (
    8  # dev2 구절 — 이름·날짜·시술을 뺀 조각이 공백 빼고 이 글자 수 이상이면 그대로 담지 못한다
)
CLAUSE_RE = re.compile(r"[,.?!·…]|\s—\s")
STRIP_RE = re.compile(
    r"(?<![가-힣])(?!원장|선생|실장|팀장)[가-힣]{2,4} ?(님|씨|환자분|어린이)|C-\d{5}|\d+|"
    + kinds.DATE_RE.pattern
)
AM_RE, PM_RE = re.compile("오전|아침"), re.compile("오후")
PROTECTED = (  # 빌드 앞뒤로 바뀌지 않아야 하는 파일
    DATA / "sft_train.jsonl",
    DATA / "sft_valid.jsonl",
    DATA / "grpo_train.jsonl",
    DATA / "grpo_valid.jsonl",
    DATA / "coverage.json",
    sks.OUT,
    examples.CACHE,
)


# ── 검사 ────────────────────────────────────────────────────


def reading(text: str) -> tuple:
    """말의 시각 읽기 — (시각 {(시 % 12, 분)}, 오전·오후, 늦은 시각 말, N시 이후 말). 시각은 하네스 근거 판정과 같은
    읽기(숫자·우리말)"""
    window = ("am" if AM_RE.search(text) else "") + ("pm" if PM_RE.search(text) else "")
    late = bool(kinds.LATE_RE.search(text))
    return (frozenset(times(text)), window, late, bool(kinds.AFTER_RE.search(text)))


def dev2_phrases(texts: list[str], procs: tuple[str, ...] = ()) -> set[str]:
    """dev2 문장의 절(쉼표·마침표로 나눔)에서 이름·차트번호·숫자·날짜 말·시술을 뺀 조각 중 공백 빼고 PHRASE_MIN자
    이상인 것(공백 없앤 꼴)"""
    strip = STRIP_RE.pattern + "".join(f"|{re.escape(p)}" for p in sorted(procs, key=len)[::-1])
    out = set()
    for t in texts:
        for clause in CLAUSE_RE.split(t):
            for part in re.split(strip, clause):
                frag = re.sub(r"\s", "", part or "")
                if len(frag) >= PHRASE_MIN:
                    out.add(frag)
    return out


def has_phrase(text: str, phrases: set[str]) -> str | None:
    flat = re.sub(r"\s", "", text)
    return next((p for p in sorted(phrases) if p in flat), None)


def c_checker(dev2: list[str], phrases: set[str]):
    """C 말투의 더 보는 검사(phrasing.variant_problems extra) — 턴마다 시각 읽기가 씨앗과 같고, dev2 문장과 닮지 않고,
    dev2 구절을 담지 않는다"""

    def extra(job: dict, variant) -> list[str]:
        seeds = [t["seed"] for t in json.loads(job["user"])["turns"]]
        out = []
        for n, (seed, t) in enumerate(zip(seeds, variant["turns"], strict=True), 1):
            if reading(t["user"]) != reading(seed):
                out.append(f"턴 {n}: 시각 읽기가 씨앗과 다름")
            if sks.similar(t["user"], dev2):
                out.append(f"턴 {n}: dev2 문장과 닮음")
            if p := has_phrase(t["user"], phrases):
                out.append(f"턴 {n}: dev2 구절 {p}")
        return out

    return extra


def _dev2_texts() -> list[str]:
    from evaluation.assistant import load_scenarios

    return [t["user"] for s in load_scenarios("dev2") for t in s["turns"]]


def _procs() -> tuple[str, ...]:
    from evaluation.finetune.tools.audit import proc_words

    conn = sqlite3.connect(f"file:{output_paths()['source']}?mode=ro", uri=True)
    try:
        return proc_words(conn)
    finally:
        conn.close()


def system_prompt() -> str:
    return phrasing.PROMPT.read_text(encoding="utf-8") + "\n" + PROMPT_MORE.read_text("utf-8")


# ── C 뼈대 ──────────────────────────────────────────────────


def _first_ok(got: dict) -> bool:
    """ "첫 시간" 묶음 — 초안 턴이 오전 가장 이른 칸(when am·earliest)"""
    whens = [tuple(c["when"]) for t in got["plan"][2:] for c in t["calls"] if "draft" in c]
    return whens == [("am", "earliest")]


def _first_must(got: dict) -> dict:
    """ "첫 시간" 묶음 — 초안 턴 must의 keep "오전"을 빼고(시각 읽기가 오전·아침을 본다) note를 단다"""
    k = next(i for i, t in enumerate(got["plan"][2:]) for c in t["calls"] if "draft" in c)
    must = dict(got["must"][k])
    keep = [w for w in must.get("keep", ()) if w != "오전"]
    must = {key: v for key, v in must.items() if key != "keep"} | ({"keep": keep} if keep else {})
    got["must"][k] = must | {"note": FIRST_NOTE}
    return got


def make_skeletons(
    conn, clinic, *, seed: int, base: list[dict], dev2: list[str], phrases: set[str], rejects
) -> list[dict]:
    """C 뼈대 — SLOTS 차례로 자리마다 skeletons._attempt(기준일·값·정답·격리·dev·test 닮음·같은 plan 거르기 — 보강
    5단계부터와 같은 환자 피하기)에 dev2 닮음·dev2 구절 거르기를 더한다. 난수는 GRPO6_STAGE 하나. id gr-NNN"""
    taken = sks.taken_keys()
    texts = sks.dev_test_texts()
    avoid = {**taken, "patient": sks.avoid_patients(taken)}
    seen = {sks.plan_key(s["plan"]) for s in base}
    rng = random.Random(f"{seed}:{GRPO6_STAGE}")
    days = itertools.cycle(sks.base_dates(conn, clinic, taken["day"] | taken["month"], 10**6, rng))
    procs, out = sks._procs(conn), []
    for (type_, forced), n in SLOTS.items():
        gen = forced.split("#")[0]
        tries = sks.MAX_TRIES * (FIRST_TRIES if forced == FIRST_FORCED else 1)
        for _ in range(n):
            for _ in range(tries):
                cx = sks._Cx(conn, clinic, next(days), rng, avoid, procs)
                cx.extra = True
                got = sks._attempt(conn, cx, type_, gen, taken, texts, rejects, seen=seen)
                if not got:
                    continue
                if forced == FIRST_FORCED and not _first_ok(got):
                    rejects["첫 시간 — 오전 가장 이른 칸 아님"] += 1
                    continue
                if any(sks.similar(s, dev2) for s in got["seeds"]):
                    rejects["dev2 문장과 닮음"] += 1
                    continue
                if any(has_phrase(s, phrases) for s in got["seeds"]):
                    rejects["dev2 구절"] += 1
                    continue
                if forced == FIRST_FORCED:
                    got = _first_must(got)
                got["tags"] = sorted({*got["tags"], TAG})
                out.append({"id": f"gr-{len(out) + 1:03d}", "slot": forced, **got})
                seen.add(sks.plan_key(got["plan"]))
                break
            else:
                rejects[f"자리 못 채움({forced})"] += 1
    return out


def skeletons_cmd(jobs: int) -> int:
    paths, clinic = output_paths(), load_clinic()
    base = json.loads(sks.OUT.read_text(encoding="utf-8"))
    dev2 = _dev2_texts()
    conn = sks.gold_conn(paths["source"], paths["app"])
    rejects, errors = Counter(), []
    try:
        rows = make_skeletons(
            conn,
            clinic,
            seed=sks._seed(),
            base=base,
            dev2=dev2,
            phrases=dev2_phrases(dev2, _procs()),
            rejects=rejects,
        )
        built = {
            s["id"]: s
            for s in sks.build_skeletons(conn, clinic, rows, errors, jobs=jobs, paths=paths)
        }
    finally:
        conn.close()
    rows = [
        s | {"split": "train", "turns": built[s["id"]]["turns"]} for s in rows if s["id"] in built
    ]
    SKELETONS.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"C 뼈대 {len(rows)}개(자리 {sum(SLOTS.values())}) → {SKELETONS}")
    print("갈래:", dict(Counter(s["slot"] for s in rows)))
    print(f"뽑다 버린 수 {sum(rejects.values())}:", dict(rejects.most_common()))
    print(f"정답 계산에서 버린 수 {len(errors)}", errors[:5])
    return 0


# ── 말투(phrasing과 같은 흐름, 폴더·지시·뼈대만 다르다) ─────────


def _inputs(jobs: int) -> list[dict]:
    p = output_paths()
    rows = json.loads(SKELETONS.read_text(encoding="utf-8"))
    clinic, conn = load_clinic(), phrasing.gold_conn(p["source"], p["app"])
    try:
        inputs, errors = phrasing.job_inputs(
            rows, conn, clinic, app_db=p["app"], source_db=p["source"], jobs=jobs
        )
    finally:
        conn.close()
    if errors:
        print(f"1차 잡기 실패 {len(errors)}: {errors[:3]}")
    return inputs


def _texts_and_extra():
    dev2 = _dev2_texts()
    return sks.dev_test_texts(), c_checker(dev2, dev2_phrases(dev2, _procs()))


def log_rejected(root: Path, extra) -> int:
    """결과 파일의 변형 중 C 검사(extra)에 걸린 것을 root/rejected.jsonl에 덧붙인다(버린 표현 모으기) → 줄 수"""
    jobs = phrasing._jobs(root)
    rows = []
    for f in sorted((root / "results").glob("*.jsonl")):
        for _n, r, bad in phrasing._results(f):
            job = jobs.get(r["key"]) if r else None
            if bad or job is None or not phrasing._shape_ok(r.get("output")):
                continue
            for v, variant in enumerate(r["output"]["variants"], 1):
                if not isinstance(variant, dict) or len(variant.get("turns") or []) != len(
                    job["checks"]["turns"]
                ):
                    continue
                if not all(phrasing._ok_turn(t) for t in variant["turns"]):
                    continue
                for why in extra(job, variant):
                    n = int(why.split(":")[0].removeprefix("턴 "))
                    rows.append(
                        {
                            "item": job["item"],
                            "variant": v,
                            "user": variant["turns"][n - 1]["user"],
                            "why": why,
                        }
                    )
    with open(root / "rejected.jsonl", "a", encoding="utf-8") as f:
        f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
    return len(rows)


# ── 빌드 ────────────────────────────────────────────────────


def _sha(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def _sk(row_id: str) -> str:
    return row_id.split(":")[0].rsplit("-", 1)[0]


def overlap_problems(pool_rows: list[dict], sft_ids: set[str], sft_said: dict) -> list[str]:
    """풀 줄 id가 SFT·GRPO 줄과 겹치거나, 같은 뼈대의 SFT 줄과 이번 말이 같으면 문제(빌드 실패). sft_said = {뼈대 id:
    SFT 줄의 이번 말 집합}"""
    out = [f"id 겹침 {r['id']}" for r in pool_rows if r["id"] in sft_ids]
    out += [
        f"같은 말 {r['id']}"
        for r in pool_rows
        if examples._said({"messages": r["prompt"]}) in sft_said.get(_sk(r["id"]), ())
    ]
    return out


def reads_as_refuse(g: dict) -> bool:
    """이번 말이 쓰기 요청(kinds.intent refuse — "수납"·"취소" 같은 말)으로 읽히는데 턴 정답에 도구가 있는 줄 — 입력이
    거절 턴과 갈리지 않는다(audit conflict). GRPO 풀에서는 뺀다"""
    said = examples._said({"messages": g["prompt"]})
    return kinds.intent(said) == "refuse" and bool(g["gold_turn"]["tools"])


def drop_ambiguous(out: dict) -> list[str]:
    """reads_as_refuse 줄을 뺀다(SFT·GRPO 같은 줄) → 뺀 id"""
    gone = []
    for side in ("train", "valid"):
        stay = [i for i, g in enumerate(out["grpo"][side]) if not reads_as_refuse(g)]
        gone += [g["id"] for i, g in enumerate(out["grpo"][side]) if i not in set(stay)]
        for kind in ("sft", "grpo"):
            out[kind][side] = [out[kind][side][i] for i in stay]
    return gone


def part_rows(out: dict, n_pick: int, seed: int, procs: tuple[str, ...], tag: str) -> dict:
    """풀 빌드 결과 → {pool: train 줄 전부, hold: valid 쪽 HOLD_EACH, pick: train 쪽 n_pick}(표본 층마다 돌아가며)"""
    train, valid = out["grpo"]["train"], out["grpo"]["valid"]
    return {
        "pool": train,
        "hold": grpo_pick.sample(valid, HOLD_EACH, f"{seed}:{GRPO6_STAGE}:{tag}:hold", procs),
        "pick": grpo_pick.sample(train, n_pick, f"{seed}:{GRPO6_STAGE}:{tag}:pick", procs),
    }


def _read(path: Path) -> list[dict]:
    return grpo_pick._read(path)


def write_part(part: str, rows: dict, *, train_pick: list[dict], hold_train: list[dict]) -> None:
    """1부(a): 풀 = A, 검증 = A + grpo_valid 표본, 목록 = 학습 줄 + A. 2부(c): 1부 파일의 C 아닌 줄 그대로 + C"""
    if part == "a":
        POOL.write_text(_jsonl(rows["pool"]), encoding="utf-8")
        HOLD.write_text(_jsonl(rows["hold"] + hold_train), encoding="utf-8")
        PICKLIST.write_text(_jsonl(train_pick + rows["pick"]), encoding="utf-8")
        return
    for path, key in ((POOL, "pool"), (HOLD, "hold"), (PICKLIST, "pick")):
        keep = [r for r in _read(path) if not r["id"].startswith("gr-")]
        path.write_text(_jsonl(keep + rows[key]), encoding="utf-8")


def build_cmd(part: str, jobs: int) -> int:
    if part == "c" and not (POOL.exists() and SKELETONS.exists()):
        print("1부(build a)와 C 뼈대·말투가 먼저")
        return 1
    before = {p: _sha(p) for p in PROTECTED}
    p, clinic = output_paths(), load_clinic()
    kw = {"app_db": p["app"], "source_db": p["source"], "clinic": clinic}
    seed, procs = sks._seed(), _procs()
    if part == "a":
        skels = json.loads(sks.OUT.read_text(encoding="utf-8"))
        want = [s for s in skels if examples.FIX11_TAGS & set(s.get("tags", ()))]
        cache_file, system = examples.CACHE, None
    else:
        skels = want = json.loads(SKELETONS.read_text(encoding="utf-8"))
        cache_file, system = LLM_ROOT / "cache.jsonl", system_prompt()
    conn = phrasing.gold_conn(p["source"], p["app"])
    try:
        if system is None:
            cache = examples.current_entries(want, cache_file, conn, **kw, jobs=jobs)
        else:
            cache = _current(want, cache_file, conn, system, kw, jobs)
    finally:
        conn.close()
    out = examples.build(
        skels, cache, seed=seed, simple=True, jobs=jobs, pool_mode=part.upper(), **kw
    )
    sft_ids = {
        r["id"] for r in _read(DATA / "grpo_train.jsonl") + _read(DATA / "grpo_valid.jsonl")
    }
    sft_said: dict[str, set[str]] = {}
    for name in ("sft_train.jsonl", "sft_valid.jsonl"):
        with open(DATA / name, encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                sft_said.setdefault(_sk(r["id"]), set()).add(examples._said(r))
    bad = overlap_problems(out["grpo"]["train"] + out["grpo"]["valid"], sft_ids, sft_said)
    if bad:
        print(f"SFT 줄과 겹침 {len(bad)}: {bad[:5]} — 쓰지 않음")
        return 1
    ambiguous = drop_ambiguous(out)
    rows = part_rows(out, A_N if part == "a" else C_N, seed, procs, part)
    train_pick = hold_train = []
    if part == "a":
        train_pick = grpo_pick.sample(_read(grpo_pick.TRAIN), TRAIN_N, seed, procs)
        hold_train = grpo_pick.sample(
            _read(DATA / "grpo_valid.jsonl"), HOLD_TRAIN, f"{seed}:{GRPO6_STAGE}:hold", procs
        )
    write_part(part, rows, train_pick=train_pick, hold_train=hold_train)
    cover = json.loads(COVERAGE.read_text(encoding="utf-8")) if COVERAGE.exists() else {}
    cover[part.upper()] = {
        "dropped": dict(out["dropped"].most_common()),
        "late": {k: len(v) for k, v in out["late"].items()},
        "row_drops": {k: len(v) for k, v in out["simplified"]["dropped"].items()}
        | {"쓰기 요청으로 읽히는 조회 턴": len(ambiguous)},
        "kinds": {
            k: {"rows": v["rows"], "kept": v["kept"], "variants": v["variants"]}
            for k, v in sorted(out["coverage"].items())
        },
    }
    COVERAGE.write_text(json.dumps(cover, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    changed = [str(p) for p in PROTECTED if _sha(p) != before[p]]
    n = {k: len(_read(v)) for k, v in (("pool", POOL), ("hold", HOLD), ("pick", PICKLIST))}
    print(
        f"{part.upper()}: 풀 train {len(out['grpo']['train'])} · valid {len(out['grpo']['valid'])}"
        f" · 고르기에 {len(rows['pick'])} · 검증에 {len(rows['hold'])}"
    )
    print(f"버린 변형 {sum(out['dropped'].values())}:", dict(out["dropped"].most_common(8)))
    print("줄 단위로 뺀 것:", cover[part.upper()]["row_drops"], cover[part.upper()]["late"])
    print(f"파일 줄 수 {n} → {PICKLIST}")
    if changed:
        print("바뀌면 안 되는 파일이 바뀜:", changed)
        return 1
    return 0


def _current(skels, cache_file, conn, system, kw, jobs) -> dict:
    """examples.current_entries와 같은 규칙 — C 지시(system)로 해시를 맞춘다"""
    from generator.llm_jobs import Cache

    found = Cache(cache_file)
    inputs, _errors = phrasing.job_inputs(
        skels, conn, kw["clinic"], app_db=kw["app_db"], source_db=kw["source_db"], jobs=jobs
    )
    out = {}
    for x in inputs:
        output, _next = found.find(
            x["item"], *phrasing.job_hashes(x["payload"], x["checks"], system)
        )
        if output is not None:
            out[x["item"]] = {
                "output": output,
                "cards": [t["cards"] for t in x["checks"]["turns"]],
            }
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("skeletons", "export", "build"):
        sp = sub.add_parser(name)
        sp.add_argument("--jobs", type=int, default=workers.default_jobs())
        if name == "build":
            sp.add_argument("part", choices=("a", "c"))
    sp = sub.add_parser("split")
    sp.add_argument("--size", type=int, default=phrasing.CHUNK_SIZE)
    sp = sub.add_parser("check")
    sp.add_argument("file", type=Path)
    sub.add_parser("import")
    args = parser.parse_args(argv)
    if args.cmd == "skeletons":
        return skeletons_cmd(args.jobs)
    if args.cmd == "build":
        return build_cmd(args.part, args.jobs)
    if args.cmd == "export":
        r = phrasing.export(_inputs(args.jobs), LLM_ROOT, system_prompt())
        print(f"작업 {r['jobs']}건(캐시 {r['cached']}, 시도 다 씀 {len(r['exhausted'])})")
        return 1 if r["exhausted"] else 0
    if args.cmd == "split":
        from generator import llm_jobs

        for chunk in llm_jobs.split_jobs(phrasing.paths(LLM_ROOT), args.size):
            print(chunk.relative_to(ROOT))
        return 0
    texts, extra = _texts_and_extra()
    if args.cmd == "check":
        bad = phrasing.check(LLM_ROOT, args.file, texts, extra)
        for key, errors in bad.items():
            print(f"{key}: {'; '.join(errors)}")
        print(f"실패 {len(bad)}건" if bad else "전부 통과")
        return 1 if bad else 0
    print(f"버린 표현 {log_rejected(LLM_ROOT, extra)}줄 → {LLM_ROOT / 'rejected.jsonl'}")
    report = phrasing.import_results(LLM_ROOT, texts, extra)
    print(", ".join(f"{k} {v}" for k, v in report.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

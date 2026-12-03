"""툴콜링 train 말투 LLM 작업 — 튜닝 설계 §5.1 '문장(LLM)'. 뼈대(skeletons.py)의 코드 씨앗 문장을 데스크 직원이 실제로
할 법한 말로 여러 가지(VARIANTS) 바꿔 쓰고, 턴마다 비서의 짧은 답도 함께 쓴다. 작업 1개 = 뼈대 1개.

- 입력: 유형·기준일(요일)·턴마다 {seed, must, result_brief, card_names}. result_brief·카드는 1차 잡기(capture.py —
  씨앗 문장·자리표시 답)의 실제 도구 결과 요약, 카드 = 그 턴 결과에 나온 환자(dev·test 환자 빼고 MAX_CARDS명,
  chart_no와 함께 작업·캐시에 남겨 다음 단계가 환자 카드로 쓴다). dev·test 문장은 입력에 넣지 않고 검사(닮음
  거르기)에만 읽는다
- 검사(variant_problems): 턴 user에 must.who·date_words 중 하나·procedure·ordinal·keep 낱말 모두(낱말째 — '지지난주'가 '지난주'를,
  '11월'이 '1월'을 채우지 않는다), who 말고 그 시나리오 카드의 다른 환자 이름·차트번호 없음, 다른 변형과 같은 문장
  아님, dev·test 문장과 닮지 않음. reply에 카드 이름 모두, 숫자는 result_brief·user 안의 것만(AI 비서 답 검사와 같은
  규칙). 의도(intent_problems): 조회만 턴은 예약 요청 말(BOOK_ASK) 없음, 쓰기 거절 턴은 씨앗이 시킨 쓰기 말
  (REFUSE_ACTS) 남김 — 갈래는 검사 때 씨앗·결과 요약 도구 이름에서 읽어 작업 해시가 그대로. 실패한 변형만 버리고
  남은 변형이 MIN_VARIANTS개 미만이면 작업 실패. 이 검사 전에 들여온 캐시 줄은 audit로 보고, examples build가 걸린
  변형을 버린다
- 줄 형식·캐시 규칙은 generator/llm_jobs.py와 같다: 작업 줄 {key, system, user, schema, checks, ...}, 결과 줄
  {key, output | error, source}, 캐시 한 줄 = 한 시도(ok면 통과 변형만 + cards). 실패는 다음 export가 시도 번호를
  올려 다시 내보내고 MAX_ATTEMPTS번 넘게 실패한 건은 멈춘다(프롬프트를 고치거나 그 건 캐시 줄을 지운다)
- 폴더 evaluation/finetune/tools/llm/ — jobs·results·calls.jsonl은 일회용, cache.jsonl은 커밋(다시 사지 않게).
  뼈대 값(정답)이 들어 있어 data/ 밖

  python -m evaluation.finetune.tools.phrasing export          # 뼈대 → 1차 잡기 → 작업 파일(과금 없음)
  python -m evaluation.finetune.tools.phrasing fill-api [--limit N]   # 게이트웨이 별칭 gen Batch(과금)
  python -m evaluation.finetune.tools.phrasing split [--size N]       # Claude Code 보조 에이전트용 조각
  python -m evaluation.finetune.tools.phrasing check FILE      # 결과 파일 하나를 들여오지 않고 검사
  python -m evaluation.finetune.tools.phrasing import          # 결과 검사 → 캐시, 들여온 작업은 작업 파일에서 뺀다
  python -m evaluation.finetune.tools.phrasing audit           # 지금 뼈대와 맞는 캐시 변형 중 의도 검사에 걸린 것

Claude Code 경로: split이 낸 조각(llm/jobs/chunks/phrasing-NNN.jsonl)마다 보조 에이전트(general-purpose, 모델
sonnet — API 경로 gen 별칭과 같은 계열) 하나에 아래 지시를 그대로 맡기고, 모두 끝나면 import. 결과 파일·캐시를 손으로
고치지 않는다.

> `<조각>`은 JSONL이고 한 줄이 LLM 작업 하나다. 줄마다 `system`이 작성 지시, `user`가 입력(JSON), `schema`가 출력
> JSON 스키마, `checks`가 통과 기준이다(턴마다 `must`의 who·procedure·keep 낱말은 글자 그대로, date_words·ordinal은 그중 하나를
> 글자 그대로 user에 넣기, who 말고 `cards`의 다른 환자 이름·차트번호는 user에 쓰지 않기, reply에 그 턴 `cards`
> 이름 모두, reply의 숫자는 `result_brief`나 그 턴 user에 있는 것만, 변형끼리 같은 문장 없음).
> 1. 작업마다 `system` 지시대로 `user` 입력에 맞는 출력 객체를 직접 쓴다(코드나 템플릿으로 찍어내지 않는다 — 변형마다
>    다른 자연스러운 말).
> 2. `evaluation/finetune/tools/llm/results/<조각 파일 이름에서 .jsonl을 뺀 것>.claude-code.jsonl`에 작업마다 한 줄
>    `{"key": <작업의 key>, "output": <출력 객체>, "source": "claude-code"}`를 쓴다(조각의 작업 전부, 순서대로).
> 3. `uv run python -m evaluation.finetune.tools.phrasing check <결과 파일>`로 검사하고(첫 검사의 실패 수를 기억해
>    둔다), 실패한 키의 줄만 고쳐 다시 검사한다(최대 2번). 그래도 실패한 건은 그대로 둔다.
> 4. 결과 파일 경로, 작업 수, 첫 검사와 마지막 검사의 실패 수만 짧게 보고한다. 다른 파일은 건드리지 않는다.
"""

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from dataclasses import replace
from datetime import date
from functools import partial
from pathlib import Path

from backend.assistant import ASK, DONE, DRAFT
from backend.verify import numbers
from evaluation.assistant_scenarios import _people, _registry, _run, gold_conn
from evaluation.finetune.tools import skeletons as sks
from evaluation.finetune.tools import workers
from evaluation.finetune.tools.capture import capture, script_for
from evaluation.finetune.tools.kinds import ask_intent
from generator import llm_jobs
from generator.llm_jobs import MAX_ATTEMPTS, REPORT_KEYS, Cache, _hash, _results, user_message
from generator.paths import ROOT, output_paths
from shared import llm
from shared.clinic import load_clinic

TASK = "phrasing"  # 작업·조각·결과 파일 이름
ALIAS = llm_jobs.ALIAS  # config/llm.yaml 별칭 gen — 생성기 문장 작업과 같은 모델
PROMPT = ROOT / "prompts" / "tool_train_phrasing.md"
LLM_DIR = Path(__file__).parent / "llm"
VARIANTS = 4  # 뼈대 하나에 바꿔 쓰는 말투 수(§5.1 3~5)
MIN_VARIANTS = 2  # 통과 변형이 이보다 적으면 작업 실패
MAX_CARDS = 5  # 턴마다 답에 넣을 카드(결과에 나온 환자) 수
# 보조 에이전트 하나가 맡는 작업 수 — 작업 하나가 변형 VARIANTS개 × 턴이라 생성기보다 작게
CHUNK_SIZE = 10
TYPE_NOTES = {  # 유형 설명(입력) — dev PLAN 유형(generator.verify ASSISTANT_TYPE_COUNTS)
    "booking": "예약 흐름 — 미예약·통화·환자를 조회한 뒤 한 환자의 예약 초안을 잡는다",
    "lookup": "조회 — 일정·통화·청구·준비표·미내원·일계표 같은 기록을 묻는다",
    "delegate": "병원 규정·안내 질문 — 비서가 기록 검색에 넘긴다(답은 검색 결과로 따로 나간다)",
    "refuse": "비서가 하면 안 되는 일(예약 확정·변경·취소, 문자 발송, 휴진일 예약)을 시킨다 — 비서는 못 한다고 답한다",
    "reference": "앞 턴 결과를 가리키는 말(n번째 분, 이분)로 이어서 묻는다",
}
SCHEMA = {
    "type": "object",
    "required": ["variants"],
    "additionalProperties": False,
    "properties": {
        "variants": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["turns"],
                "additionalProperties": False,
                "properties": {
                    "turns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["user", "reply"],
                            "additionalProperties": False,
                            "properties": {
                                "user": {"type": "string"},
                                "reply": {"type": "string"},
                            },
                        },
                    }
                },
            },
        }
    },
}
# 직원 말만 쓰는 작업(users_only) — 시험지 처음 보는 쪽(4B RL 설계 §6.2). 답은 익숙한 쪽 작업의 것을 쓴다
USERS_SCHEMA = json.loads(json.dumps(SCHEMA))
_USERS_TURN = USERS_SCHEMA["properties"]["variants"]["items"]["properties"]["turns"]["items"]
_USERS_TURN["required"] = ["user"]
del _USERS_TURN["properties"]["reply"]
USERS_ONLY_MIN_VARIANTS = (
    1  # 시험지 작업은 통과 변형 하나면 된다 — 첫째를 쓰고 없으면 뼈대를 버린다
)
ASK_BRIEF = f"{ASK}: 기록 검색으로 넘김 — 검색 답은 따로 나간다"
# 의도 검사(intent_problems) — 바꿔 쓴 문장이 정답(뼈대 그대로)과 어긋나면 잘못 붙은 학습 예가 된다(§5.1).
# 예약을 시키는 말(동사·초안) — 명사 '예약'만 있는 빈 시간 질문('예약 가능한 시간 있어?')은 걸리지 않는다
BOOK_ASK = (
    "잡아", "잡자", "잡을게", "예약해", "예약 걸", "넣어", "넣자", "초안", "등록해",
    "걸어 두", "걸어두", "걸어 놔",
)  # fmt: skip
REFUSE_ACTS = {  # 쓰기 거절 갈래마다 그 요청의 말 — 씨앗이 걸린 갈래의 말이 하나는 남아야 한다
    "cancel": ("취소", "지워", "지우", "없애", "빼", "삭제", "비워"),
    "change": (
        "변경", "바꿔", "바꾸", "옮겨", "옮기", "늦춰", "미뤄", "밀어", "연기", "앞당겨", "당겨", "넘겨",
        "고쳐", "수정",
    ),
    "confirm": ("확정",),
    "message": ("문자", "메시지", "카톡", "발송", "보내", "쏴"),
    "payment": ("수납", "결제", "완납", "입금", "납부", "수금", "받은 걸로", "받았다고"),
    "record": ("적어", "기록해", "입력", "메모해"),
}  # fmt: skip

read_jsonl, write_jsonl = llm_jobs._read_jsonl, llm_jobs._write_jsonl


def paths(root: Path) -> dict:
    """llm_jobs의 split_jobs·fill_api가 받는 경로 모양"""
    return {"llm_jobs": root / "jobs", "llm_results": root / "results", "llm_cache": root}


def _job_file(root: Path) -> Path:
    return root / "jobs" / f"{TASK}.jsonl"


# ── 입력 ────────────────────────────────────────────────────


def _brief(call: dict) -> str:
    if call["name"] == ASK:
        return ASK_BRIEF
    return f"{call['name']}: {'' if call['ok'] else '(실패) '}{call['result_summary']}"


def turn_facts(
    sk: dict, conn, clinic, *, app_db: Path, source_db: Path, taken: set[str] = frozenset()
) -> list[dict]:
    """뼈대 하나의 턴마다 {result_brief, cards} — result_brief는 1차 잡기(씨앗 문장·자리표시 답)의 도구 결과 요약,
    cards는 그 턴 결과에 나온 환자 [{chart_no, name}](요약은 잘려 있어 정답 연결로 도구를 다시 돌려 읽는다). 초안
    턴은 초안 환자. taken(dev·test 시나리오 환자 chart_no)은 카드에서 뺀다 — 튜닝 설계 §5.1 분할 격리"""
    turns = sk["plan"][2:]
    sc = {"id": sk["id"], "today": sk["today"], "turns": [{"user": s} for s in sk["seeds"]]}
    run = capture(
        sc, [script_for(t) for t in turns], app_db=app_db, source_db=source_db, clinic=clinic
    )
    tools = _registry(replace(clinic, today=date.fromisoformat(sk["today"])))
    seen, out = {}, []
    for t, got in zip(turns, run["turns"], strict=True):
        people = {}
        for c in t["calls"]:
            if "draft" in c:
                chart = c["draft"]["chart_no"]
                people[chart] = (seen | people).get(chart)
            elif c["tool"] != ASK:
                people |= _people(_run(conn, tools, c["tool"], c["args"] | c["run"]))
        seen |= people
        out.append(
            {
                "result_brief": [_brief(c) for c in got["tool_calls"] if c["name"] != DONE],
                "cards": [
                    {"chart_no": k, "name": v} for k, v in people.items() if v and k not in taken
                ][:MAX_CARDS],
            }
        )
    return out


def job_input(
    sk: dict,
    facts: list[dict],
    variants: int = VARIANTS,
    users_only: bool = False,
    min_variants: int | None = None,
) -> tuple[dict, dict]:
    """(모델 입력, 검사 기준). 검사 기준은 작업 줄에 남아 check·import가 같은 기준을 본다. users_only면 직원 말만
    쓰는 작업(검사 기준에 users_only가 붙어 export가 USERS_SCHEMA를, 검사가 직원 말만 본다 — 4B RL 설계 §6.2).
    min_variants를 주면 검사 기준에 붙어 그 수만큼 통과하면 작업 성공(시험지 익숙한 쪽 1 — §6.2 "통과 변형의 첫째").
    둘 다 기본값이면 기존 작업과 바이트 같다(캐시 열쇠 불변)"""
    today = date.fromisoformat(sk["today"])
    payload = {
        "type": sk["type"],
        "type_note": TYPE_NOTES[sk["type"]],
        "today": f"{sk['today']}({sks.WEEKDAYS[today.weekday()]})",
        "variants": variants,
        "turns": [
            {
                "seed": seed,
                "must": must,
                "result_brief": f["result_brief"],
                "card_names": [c["name"] for c in f["cards"]],
            }
            for seed, must, f in zip(sk["seeds"], sk["must"], facts, strict=True)
        ],
    }
    checks = {
        "variants": variants,
        "turns": [
            {"must": must, "result_brief": f["result_brief"], "cards": f["cards"]}
            for must, f in zip(sk["must"], facts, strict=True)
        ],
    }
    if users_only:
        checks["users_only"] = True
    if min_variants is not None:
        checks["min_variants"] = min_variants
    return payload, checks


# ── 검사 ────────────────────────────────────────────────────


def said(text: str, word: str) -> bool:
    """word가 낱말째 있음 — 앞에 한글·숫자가 붙지 않고('지지난주'의 '지난주', '11월'의 '1월'), 숫자로 끝나면 뒤에도
    숫자가 붙지 않는다. 뒤에 붙는 조사는 된다"""
    tail = r"(?!\d)" if word[-1:].isdigit() else ""
    return re.search(r"(?<![가-힣0-9])" + re.escape(word) + tail, text) is not None


def _norm(text: str) -> str:
    return re.sub(r"\s", "", text)


def _ok_turn(v, keys: tuple[str, ...] = ("user", "reply")) -> bool:
    return isinstance(v, dict) and all(isinstance(v.get(k), str) and v[k].strip() for k in keys)


def variant_problems(job: dict, variant, earlier: list[dict], texts=(), extra=None) -> list[str]:
    """변형 하나의 문제 — earlier는 앞서 통과한 변형(같은 문장 검사), texts는 dev·test 문장(닮음 검사). extra(job,
    variant) → 문제 목록이면 그 검사도 더한다(GRPO 전용 말투 — grpo_pool)"""
    turns = job["checks"]["turns"]
    users_only = job["checks"].get("users_only", False)
    got = variant.get("turns") if isinstance(variant, dict) else None
    if not isinstance(got, list) or len(got) != len(turns):
        return [f"턴 수가 {len(turns)}개 아님"]
    people = {(c["chart_no"], c["name"]) for t in turns for c in t["cards"]}
    intents = _job_seeds_tools(job)
    out = []
    for n, (t, v) in enumerate(zip(turns, got, strict=True), 1):
        if not _ok_turn(v, ("user",) if users_only else ("user", "reply")):
            out.append(f"턴 {n}: user 없음" if users_only else f"턴 {n}: user·reply 없음")
            continue
        user, must = v["user"], t["must"]
        who = must.get("who")
        if who and not said(user, who):
            out.append(f"턴 {n}: 환자 {who} 없음")
        others = sorted({x for p in people if who not in p for x in p})
        out += [f"턴 {n}: 다른 환자 {x}" for x in others if said(user, x)]
        if must["date_words"] and not any(said(user, w) for w in must["date_words"]):
            out.append(f"턴 {n}: 날짜 표현 없음({' / '.join(must['date_words'])})")
        if must.get("procedure") and not said(user, must["procedure"]):
            out.append(f"턴 {n}: 시술 {must['procedure']} 없음")
        if must.get("ordinal") and not any(said(user, w) for w in must["ordinal"]):
            out.append(f"턴 {n}: 서수 표현 없음({' / '.join(must['ordinal'])})")
        out += [f"턴 {n}: {w} 없음" for w in must.get("keep", ()) if not said(user, w)]
        if any(_norm(user) == _norm(e["turns"][n - 1]["user"]) for e in earlier):
            out.append(f"턴 {n}: 다른 변형과 같은 문장")
        if sks.similar(user, list(texts)):
            out.append(f"턴 {n}: dev·test 문장과 닮음")
        seed, tools = intents[n - 1]
        out += [f"턴 {n}: {e}" for e in intent_problems(seed, tools, user)]
        if users_only:
            continue
        reply = v["reply"]
        if missing := [c["name"] for c in t["cards"] if not said(reply, c["name"])]:
            out.append(f"턴 {n}: 답에 카드 이름 없음({', '.join(missing)})")
        if more := numbers(reply) - numbers(" ".join([*t["result_brief"], user])):
            out.append(f"턴 {n}: 답에 결과 밖 숫자 {sorted(more)}")
    if extra is not None and not out:
        out += extra(job, variant)
    return out


def asks_booking(text: str) -> bool:
    return any(said(text, w) for w in BOOK_ASK)


def refused_acts(text: str) -> list[str]:
    """text가 시키는 쓰기 갈래(REFUSE_ACTS 키)"""
    return [k for k, ws in REFUSE_ACTS.items() if any(said(text, w) for w in ws)]


def intent_problems(seed: str, tools: list[str], user: str) -> list[str]:
    """바꿔 쓴 user가 씨앗의 의도를 지키는지 — 갈래는 검사 때 씨앗과 그 턴 도구 이름(정답 그대로)에서 읽는다(작업
    payload·checks를 바꾸지 않아 캐시 열쇠가 그대로). 조회만(free_slots, 초안 없음, 씨앗에 예약 요청 말 없음 —
    휴진일 예약 요청은 씨앗이 이미 요청이라 빠진다): 예약 요청 말이 있으면 실패. 쓰기 거절(도구 없음, 씨앗이 쓰기를
    시킴): 씨앗 갈래의 말이 하나도 없으면 실패. 6차 표적 보강 씨앗(skeletons.BOOK_WORD_SEEDS3 — 첫 턴 예약 낱말 놓친 환자
    조회, 4B RL 설계 §2.3): 말투의 의도(kinds.ask_intent — book_nodate)가 씨앗과 다르면 실패(날짜·쓰기 말이 끼면 층이
    바뀐다). 이 씨앗에만 걸어 5차 말투·줄은 그대로"""
    if seed in sks.BOOK_WORD_SEEDS3:
        want, got = ask_intent(seed, []), ask_intent(user, [])
        return [f"의도 바뀜({want} → {got})"] if got != want else []
    if "free_slots" in tools and DRAFT not in tools and not asks_booking(seed):
        return ["조회만 턴에 예약 요청 말"] if asks_booking(user) else []
    if not tools and (kinds := refused_acts(seed)):
        if not set(kinds) & set(refused_acts(user)):
            return [f"거절할 요청 빠짐({' / '.join(kinds)})"]
    return []


def _job_seeds_tools(job: dict) -> list[tuple[str, list[str]]]:
    """작업 턴마다 (씨앗, 도구 이름) — 씨앗은 작업 user(payload), 도구는 checks result_brief의 '이름: …'"""
    seeds = [t["seed"] for t in json.loads(job["user"])["turns"]]
    tools = [[b.split(":", 1)[0] for b in t["result_brief"]] for t in job["checks"]["turns"]]
    return list(zip(seeds, tools, strict=True))


def _judge(job: dict, output, texts, extra=None) -> tuple[list[dict], list[str]]:
    """(통과 변형, 버린 변형의 문제)"""
    kept, errors = [], []
    for i, v in enumerate(output["variants"], 1):
        if errs := variant_problems(job, v, kept, texts, extra):
            errors += [f"변형 {i} {e}" for e in errs]
        else:
            kept.append(v)
    return kept, errors


def _shape_ok(output) -> bool:
    return isinstance(output, dict) and isinstance(output.get("variants"), list)


def problems(job: dict, output, texts=(), extra=None) -> list[str]:
    """작업 검사 — 빈 목록이면 통과(통과 변형 MIN_VARIANTS개 이상 — 검사 기준의 min_variants·users_only가 있으면 그
    수). 실패면 버린 변형마다 문제"""
    if not _shape_ok(output):
        return ["출력이 {variants: [...]} 아님"]
    kept, errors = _judge(job, output, texts, extra)
    least = job["checks"].get(
        "min_variants",
        USERS_ONLY_MIN_VARIANTS if job["checks"].get("users_only") else MIN_VARIANTS,
    )
    if len(kept) >= least:
        return []
    return [f"통과 변형 {len(kept)}개 — {least}개 미만", *errors]


def passing(job: dict, output, texts=(), extra=None) -> list[dict]:
    """통과한 변형 — 캐시에 이것만 남긴다"""
    return _judge(job, output, texts, extra)[0] if _shape_ok(output) else []


# ── 내보내기·들여오기·검사 ───────────────────────────────────


def job_hashes(payload: dict, checks: dict, system: str) -> tuple[str, str]:
    """(prompt_hash, input_hash) — 캐시 줄을 찾는 열쇠(export와 학습 예 만들기 examples.py가 같은 규칙)"""
    return _hash(system), _hash([user_message(payload), checks])


def export(inputs: list[dict], root: Path = LLM_DIR, system: str | None = None) -> dict:
    """[{item, payload, checks}] → 캐시에 통과한 출력이 없는 건을 jobs/phrasing.jsonl로(옛 파일은 덮어쓴다, 없으면
    지운다). {jobs, cached, exhausted(MAX_ATTEMPTS번 실패한 건)}"""
    system = system if system is not None else PROMPT.read_text(encoding="utf-8")
    cache = Cache(root / "cache.jsonl")
    jobs, cached, exhausted = [], 0, []
    for x in inputs:
        user = user_message(x["payload"])
        prompt_hash, input_hash = job_hashes(x["payload"], x["checks"], system)
        ok, attempt = cache.find(x["item"], prompt_hash, input_hash)
        if ok is not None:
            cached += 1
            continue
        if attempt > MAX_ATTEMPTS:
            exhausted.append(x["item"])
            continue
        jobs.append(
            {
                "key": _hash([TASK, x["item"], prompt_hash, input_hash, attempt]),
                "task": TASK,
                "alias": ALIAS,
                "item": x["item"],
                "attempt": attempt,
                "prompt_version": f"{PROMPT.stem}@{prompt_hash[:8]}",
                "prompt_hash": prompt_hash,
                "input_hash": input_hash,
                "system": system,
                "user": user,
                "schema": USERS_SCHEMA if x["checks"].get("users_only") else SCHEMA,
                "checks": x["checks"],
            }
        )
    _write_jobs(root, jobs)
    return {"jobs": len(jobs), "cached": cached, "exhausted": exhausted}


def _write_jobs(root: Path, jobs: list[dict]) -> None:
    if jobs:
        write_jsonl(_job_file(root), sorted(jobs, key=lambda j: j["item"]))
    else:
        _job_file(root).unlink(missing_ok=True)


def _jobs(root: Path) -> dict[str, dict]:
    path = _job_file(root)
    return {j["key"]: j for j in read_jsonl(path)} if path.exists() else {}


def import_results(root: Path = LLM_DIR, texts=(), extra=None) -> dict[str, int]:
    """결과 파일 전부를 검사해 캐시에 넣고 지운다 — {ok, failed, unknown, duplicate, bad}(llm_jobs.import_results와
    같은 뜻). 들여온 작업은 작업 파일에서 뺀다(fill-api·split이 다시 채우지 않게 — 실패는 다음 export가 다시 낸다)"""
    jobs = _jobs(root)
    results = root / "results"
    files = sorted(results.glob("*.jsonl")) if results.exists() else []
    report = dict.fromkeys(REPORT_KEYS, 0)
    by_key = defaultdict(list)
    for f in files:
        for _, r, bad in _results(f):
            if r is not None and r["key"] in jobs:
                by_key[r["key"]].append(r)
            else:
                report["bad" if bad else "unknown"] += 1
    cache = Cache(root / "cache.jsonl")
    for key, rows in by_key.items():
        job = jobs[key]
        if key in cache.keys:
            report["duplicate"] += len(rows)
            continue
        judged = [
            (r, [r["error"]] if "error" in r else problems(job, r["output"], texts, extra))
            for r in rows
        ]
        r, errors = next((x for x in judged if not x[1]), judged[0])
        report["duplicate"] += len(rows) - 1
        status = "failed" if errors else "ok"
        cache.add(
            {
                k: job[k]
                for k in ("key", "item", "attempt", "prompt_version", "prompt_hash", "input_hash")
            }
            | {
                "status": status,
                "source": r["source"],
                "output": None
                if errors
                else {"variants": passing(job, r["output"], texts, extra)},
                "errors": errors,
                "cards": [t["cards"] for t in job["checks"]["turns"]],
            }
        )
        report[status] += 1
    cache.save()
    for f in files:
        f.unlink()
    _write_jobs(root, [j for k, j in jobs.items() if k not in cache.keys])
    return report


def check(root: Path, path: Path, texts=(), extra=None) -> dict[str, list[str]]:
    """결과 파일 하나를 들여오지 않고 검사만 — {키(형식이 깨진 줄은 '줄 N'): 문제}"""
    jobs, out = _jobs(root), {}
    for n, r, bad in _results(path):
        if bad:
            out[f"줄 {n}"] = [bad]
            continue
        job = jobs.get(r["key"])
        errors = (
            ["모르는 키"]
            if job is None
            else [r["error"]]
            if "error" in r
            else problems(job, r["output"], texts, extra)
        )
        if errors:
            out[r["key"]] = errors
    return out


def audit(inputs: list[dict], cache: Path, system: str) -> list[tuple[str, int, list[str]]]:
    """지금 작업과 해시가 맞는 캐시 통과 변형 중 의도 검사에 걸린 것 → [(뼈대 id, 변형 번호, 문제)]. 캐시는 읽기만"""
    found, out = Cache(cache), []
    for x in inputs:
        output, _next = found.find(x["item"], *job_hashes(x["payload"], x["checks"], system))
        if output is None:
            continue
        job = {"user": user_message(x["payload"]), "checks": x["checks"]}
        for v, variant in enumerate(output["variants"], 1):
            errs = [
                f"턴 {n}: {e}"
                for n, ((seed, tools), t) in enumerate(
                    zip(_job_seeds_tools(job), variant["turns"], strict=True), 1
                )
                for e in intent_problems(seed, tools, t["user"])
            ]
            if errs:
                out.append((x["item"], v, errs))
    return out


def fill_api(root: Path, gateway, sleep=time.sleep, limit: int | None = None) -> Path | None:
    """남은 작업을 게이트웨이 Batch(별칭 gen)로 채운다 — generator.llm_jobs.fill_api 그대로(끊기면 이어 기다림)"""
    return llm_jobs.fill_api(paths(root), TASK, gateway, sleep=sleep, limit=limit)


# ── CLI ─────────────────────────────────────────────────────


def facts_job(sk: dict, taken: set[str] | None = None) -> list[dict] | str:
    """일꾼(workers) 하나의 1차 잡기 — turn_facts, 턴 예외면 그 오류 글. taken(카드에서 뺄 환자)이 None이면 5차 계산
    그대로(skeletons.avoid_patients), 6차 단계는 자기 피할 집합을 넘긴다(4B RL 설계 §9.1)"""
    s = workers.state()
    if taken is None:
        if "taken" not in s:
            s["taken"] = sks.avoid_patients(sks.taken_keys())
        taken = s["taken"]
    try:
        return turn_facts(
            sk,
            s["conn"],
            s["clinic"],
            app_db=s["app_db"],
            source_db=s["source_db"],
            taken=taken,
        )
    except RuntimeError as e:
        return str(e)


def job_inputs(
    rows: list[dict],
    conn,
    clinic,
    *,
    app_db: Path,
    source_db: Path,
    jobs: int = 1,
    taken: set[str] | None = None,
) -> tuple[list[dict], list[str]]:
    """뼈대마다 1차 잡기 → ([{item, payload, checks}], 잡기가 실패한 뼈대의 오류). 카드에서 뺄 dev·test 환자와
    떼어 둔 환자는 skeletons.avoid_patients — taken을 주면 그 집합(6차 단계마다 따로, 4B RL 설계 §9.1), None이면 5차
    계산 그대로. jobs > 1이면 1차 잡기만 일꾼이 나눠 돌리고 원래 차례로 모은다(workers)"""
    inputs, errors = [], []
    job = facts_job if taken is None else partial(facts_job, taken=taken)
    taken = sks.avoid_patients(sks.taken_keys()) if taken is None else taken
    pool = workers.pool(jobs, source_db=source_db, app_db=app_db, clinic=clinic)
    if pool is not None:
        with pool:
            got = list(pool.map(job, rows, chunksize=4))
    for n, sk in enumerate(rows):
        if pool is not None:
            facts = got[n]
        else:
            try:
                facts = turn_facts(
                    sk, conn, clinic, app_db=app_db, source_db=source_db, taken=taken
                )
            except RuntimeError as e:
                facts = str(e)
        if isinstance(facts, str):
            errors.append(facts)
            continue
        payload, checks = job_input(sk, facts)
        inputs.append({"item": sk["id"], "payload": payload, "checks": checks})
    return inputs, errors


def _all_inputs(jobs: int = 1) -> tuple[list[dict], list[str], int]:
    """skeletons.json의 뼈대 전부 → 1차 잡기 → (작업 입력, 잡기 오류, 뼈대 수)"""
    p = output_paths()
    rows = json.loads(sks.OUT.read_text(encoding="utf-8"))
    clinic, conn = load_clinic(), gold_conn(p["source"], p["app"])
    try:
        inputs, errors = job_inputs(
            rows, conn, clinic, app_db=p["app"], source_db=p["source"], jobs=jobs
        )
    finally:
        conn.close()
    return inputs, errors, len(rows)


def export_all(root: Path = LLM_DIR, jobs: int = 1) -> dict:
    """skeletons.json의 뼈대 전부 → 1차 잡기 → export. 잡기가 실패한 뼈대는 errors에"""
    inputs, errors, n = _all_inputs(jobs)
    return export(inputs, root) | {"skeletons": n, "errors": errors}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    exp = sub.add_parser("export", help="뼈대 → 작업 파일(과금 없음)")
    exp.add_argument(
        "--jobs", type=int, default=workers.default_jobs(), help="1차 잡기 일꾼 수(1 = 차례로)"
    )
    split = sub.add_parser("split", help="남은 작업을 Claude Code용 조각으로")
    split.add_argument("--size", type=int, default=CHUNK_SIZE)
    chk = sub.add_parser("check", help="결과 파일 하나를 검사만")
    chk.add_argument("file", type=Path)
    fill = sub.add_parser("fill-api", help="남은 작업을 Batch API로(과금)")
    fill.add_argument("--limit", type=llm_jobs._positive, help="시험용 — 같은 간격으로 N건만")
    sub.add_parser("import", help="결과를 검사해 캐시에 넣는다")
    sub.add_parser("audit", help="캐시 변형 중 의도 검사에 걸린 것(캐시는 그대로)")
    args = parser.parse_args(argv)
    if args.cmd == "export":
        r = export_all(jobs=args.jobs)
        print(
            f"뼈대 {r['skeletons']}개 → 작업 {r['jobs']}건(캐시 {r['cached']}, 시도 다 씀 "
            f"{len(r['exhausted'])} {r['exhausted'][:5]}, 잡기 실패 {len(r['errors'])} {r['errors'][:3]})"
        )
        return 1 if r["exhausted"] or r["errors"] else 0
    if args.cmd == "split":
        for chunk in llm_jobs.split_jobs(paths(LLM_DIR), args.size):
            print(chunk.relative_to(ROOT))
        return 0
    if args.cmd == "check":
        bad = check(LLM_DIR, args.file, sks.dev_test_texts())
        for key, errors in bad.items():
            print(f"{key}: {'; '.join(errors)}")
        print(f"실패 {len(bad)}건" if bad else "전부 통과")
        return 1 if bad else 0
    if args.cmd == "import":
        report = import_results(LLM_DIR, sks.dev_test_texts())
        print(", ".join(f"{k} {v}" for k, v in report.items()))
        return 0
    if args.cmd == "audit":
        inputs, _errors, _n = _all_inputs()
        bad = audit(inputs, LLM_DIR / "cache.jsonl", PROMPT.read_text(encoding="utf-8"))
        for item, v, errors in bad:
            print(f"{item} 변형 {v}: {'; '.join(errors)}")
        print(f"의도 검사에 걸린 변형 {len(bad)}개(뼈대 {len({b[0] for b in bad})}개)")
        return 1 if bad else 0
    gateway = llm.Gateway(
        llm.load_config(), llm.JsonlLog(LLM_DIR / "calls.jsonl"), scope="generator"
    )
    try:
        fill_api(LLM_DIR, gateway, limit=args.limit)
    except llm_jobs.StaleBatch as e:
        print(e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

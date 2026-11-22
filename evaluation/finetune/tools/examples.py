"""툴콜링 학습 예 만들기 — 튜닝 설계 §5.2·§6.2. 뼈대(skeletons.py)의 말투 변형(phrasing.py 캐시)마다 실제 AI 비서 턴을
대본 게이트웨이로 다시 돌려(2차 잡기, capture.py) 도구 단계 호출마다 받은 입력을 shared/qwen_tools.to_qwen으로 Qwen 채팅
형식에 옮긴다 — 게이트웨이 mlx 갈래와 같은 함수라 학습 입력과 추론 입력이 같다.

- 2차 잡기: 사용자 글은 변형 문장(ask_records의 question도), 답 단계는 실제 답 모양(history.reply_for — 변형의 짧은
  답 + 결과 목록, 도구별 카드) — assistant._reply가 결과 안 대상만 남겨 다음 턴 앞 대화에 들어간다. 대본은 그 앞 대화로
  정답을 알 수 있게 바꾼다(history.rewrite — 이름 조회·앞 목록 다시 부르기, 알 수 없으면 변형을 버리고 센다). 답
  검사(assistant._check)에 걸려 FAILED_TEXT가 된 턴(상태 ok 아님)이 있는 변형은 버리고 센다 — 일부러 실패로 둔 앞 턴은 뺀다
- 쉬운 유형(THIN_TYPES)의 기존 뼈대는 첫 변형만, "그날 가장 늦은 시각" 뼈대는 LATEST_KEEP개만 쓴다
- 회복 예(§5.2): 예약·빈 시간 호출이 있는 뼈대의 RECOVER_SHARE(뼈대 id로 정함)는 첫 그 호출 앞에 시술 이름만 틀린
  호출(wrong_name — 다른 시술 첫 낱말을 붙인 등록 안 된 이름)을 넣는다. 틀린 호출 예(train False)는 SFT·GRPO 목표에서 빼고,
  다음 예의 prior_calls에 실패한 호출로 남는다
- 의도 검사(phrasing.intent_problems — 조회만 턴의 예약 요청 말, 쓰기 거절 턴의 빠진 요청)에 걸린 변형은 잡기 전에
  버리고 센다 — 그 검사 전에 들여온 캐시 줄도 잘못 붙은 정답이 학습 파일에 들어가지 않게
- 대본의 학습 목표 호출이 실제 도구에서 실패한 변형(정답 계산과 도구가 어긋난 뼈대)도 버리고 센다
- done_tools 줄이기(§5.2): 결과 뒤 끝(이번 턴 앞 호출이 모두 성공한 뒤의 done_tools) 줄은 train DONE_KEEP개만 남긴다
  — 앞 성공 호출 도구별로 고르게(그 도구 뒤 다른 목표의 DONE_FLOOR배는 남긴다), valid는 같은 비율. 즉시 끝(앞 호출 없음)·회복 예(실패한 호출 뒤)·도구 호출 줄은 다
  남긴다
- 분할: 뼈대 VALID_SHARE(최소 1개)가 valid — 같은 뼈대의 변형은 한쪽에만. 버린 뒤 어느 쪽이든 비면 쓰지 않고 실패
- SFT 줄 {id, messages: to_qwen 메시지 + 목표 assistant 메시지(tool_calls), tools}, GRPO 줄 {id, prompt: to_qwen 메시지,
  tools, gold_turn, prior_calls}(같은 순서 — 목표는 같은 줄 SFT의 마지막 메시지). id = <시나리오 id>:<예 번호>.
  prior_calls의 ok는 capture가 실제 도구 결과로 채운 것
- train 정답 ground_truth/assistant_train.json: 남긴 변형마다 {id: tr-NNN-v, split: train, type, today, turns: [{user,
  gold}]} — gold는 뼈대 그대로, make verify가 dev·test와 격리를 본다(check_assistant_train_isolation)
- data/tool_params.json: assistant_score.tool_params()를 목록으로(Colab이 바꿔 낀다, §6.2)

- 말투는 지금 뼈대의 작업 해시(phrasing.job_hashes)와 맞는 캐시 줄만 쓴다 — 뼈대를 다시 뽑은 뒤의 옛 줄은 안 쓴다

  python -m evaluation.finetune.tools.examples build   # 맞는 캐시 줄이 없으면 실패(phrasing export → 채우기 → import)
"""

import argparse
import json
import random
import statistics
import sys
from collections import Counter
from dataclasses import replace
from datetime import date
from pathlib import Path

from backend.assistant import ASK, DONE, FAILED_TEXT
from evaluation.assistant_scenarios import _registry as sc_registry
from evaluation.assistant_scenarios import _run as sc_run
from evaluation.assistant_scenarios import gold_conn
from evaluation.assistant_score import tool_params
from evaluation.finetune.tools import history, phrasing
from evaluation.finetune.tools import skeletons as sks
from evaluation.finetune.tools.capture import RECOVER_TOOLS, capture, script_for, with_recovery
from generator.llm_jobs import Cache
from generator.paths import output_paths
from shared.clinic import Clinic, load_clinic
from shared.qwen_tools import to_qwen

VALID_SHARE = 0.1  # valid로 떼는 뼈대 비율
RECOVER_SHARE = 0.1  # 예약·빈 시간 호출이 있는 뼈대 중 회복 예를 넣는 비율
# 회복 예의 틀린 시술 이름 = 이름 + 이것("레진 시술") — 등록 이름·별칭 어디에도 없어 unknown_procedure가 난다
WRONG_SUFFIX = " 시술"
# 결과 뒤 끝 done_tools 줄(train)을 이만큼만 — 그대로면 목표의 절반 넘게(4705행)가 결과 뒤 끝이라 쉬운 끝내기에
# 학습이 쏠리고 즉시 끝(쓰기 거절, 약 200행)·도구 고르기가 묻힌다(§5.2)
DONE_KEEP = 1000
DONE_STAGE = "tool_train_done"  # 줄일 줄 고르는 난수 단계 이름
# 쉬운 유형(첫 호출 도구 고르기가 이미 98~100%)은 기존 뼈대의 첫 변형만 — 새 모양 예에 학습을 더 쓴다(1 epoch 맞추기)
THIN_TYPES = ("lookup", "delegate")
FIX2 = "fix2"  # 보강 2단계 뼈대 꼬리표 — 변형을 줄이지 않는다
# "그날 가장 늦은 시각" 보강 뼈대는 이만큼만 — 많으면 빈 시간 조회 뒤 늦은 시각 초안이 끝내기보다 흔해진다
LATEST_KEEP = 12
HISTORY_STAGE = "tool_train_history"  # 카드 모양·앞 턴 실패·틀린 호출을 고르는 난수 단계 이름
# 결과 뒤 끝 줄이기의 하한 — 같은 앞 도구 뒤 다른 목표(초안·다시 조회) 수의 이 배수만큼은 끝내기를 남긴다
DONE_FLOOR = 2
SKELETONS = sks.OUT
CACHE = phrasing.LLM_DIR / "cache.jsonl"
DATA = Path(__file__).parent / "data"


def tool_params_listing() -> dict[str, list[str]]:
    return {name: sorted(params) for name, params in sorted(tool_params().items())}


def current_entries(
    skeletons: list[dict], cache: Path, conn, clinic: Clinic, *, app_db: Path, source_db: Path
) -> dict[str, dict]:
    """뼈대마다 지금 작업(1차 잡기 → phrasing.job_input)의 해시와 맞는 통과 줄 → {뼈대 id: {output, cards}}.
    캐시의 시도 번호는 (건, prompt_hash, input_hash)마다라 다시 뽑은 뼈대의 옛 줄을 고르지 않게 해시로만 찾는다.
    cards는 지금 작업의 것(턴마다)"""
    found = Cache(cache)
    system = phrasing.PROMPT.read_text(encoding="utf-8")
    inputs, _errors = phrasing.job_inputs(
        skeletons, conn, clinic, app_db=app_db, source_db=source_db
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


def _pick(ids: list[str], share: float, stage: str, seed: int) -> set[str]:
    if not ids:
        return set()
    rng = random.Random(f"{seed}:{stage}")
    return set(rng.sample(sorted(ids), max(1, round(len(ids) * share))))


def wrong_name(proc: str, names: list[str], rng: random.Random) -> str:
    """회복 예의 틀린 시술 이름 — 다른 시술 이름의 첫 낱말을 앞에 붙인 등록 안 된 이름("임플란트 상담"처럼 실제로
    헷갈릴 법한 꼴). 오류 결과의 이름 목록에서 글자가 비슷한 다른 시술이 아니라 직원이 말한 시술을 고르게 배운다.
    만들 수 없으면 이름 + WRONG_SUFFIX"""
    heads = sorted({n.split()[0] for n in names if n != proc and n.split()[0] not in proc})
    for head in rng.sample(heads, len(heads)):
        if (wrong := f"{head} {proc}") not in names:
            return wrong
    return proc + WRONG_SUFFIX


def _with_history(sk, users, shorts, scripts, conn, clinic, rng, taken):
    """변형 하나의 (대본, 답, 실패로 둔 턴) — 답은 실제 답 모양(history.reply_for), 대본은 입력에 맞게(history.rewrite).
    버리면 이유 문자열"""
    tools = sc_registry(replace(clinic, today=date.fromisoformat(sk["today"])))
    turns = sk["plan"][2:]
    shape = rng.choice(history.CALL_SHAPES)
    depends = [k for k in range(1, len(turns)) if any(_chart_args(c) for c in turns[k]["calls"])]
    fail_at = depends[0] - 1 if depends and rng.random() < history.FAILED_SHARE else None
    replies, out_scripts, visible, lists = [], [], set(), []
    for k, (t, script) in enumerate(zip(turns, scripts, strict=True)):
        new = history.rewrite(
            script,
            who=t.get("who"),
            ref=t.get("ref"),
            said="\n".join(users[: k + 1]),
            visible=visible,
            lists=lists,
            name_matches=lambda n: history.rows_of(
                sc_run(conn, tools, "query_patient", {"name": n})
            ),
            wrong_chart=rng.random() < history.WRONG_CHART_SHARE,
        )
        if new is None:
            return "앞 대화로 정답을 알 수 없음(목록 밖)"
        out_scripts.append(new)
        calls = []
        for c in t["calls"]:
            if "draft" in c:
                continue
            args = c["args"] | c["run"]
            calls.append(
                (
                    c["tool"],
                    args,
                    None if c["tool"] == ASK else sc_run(conn, tools, c["tool"], args),
                )
            )
        close = rng.random() < history.CLOSING_SHARE
        r = history.reply_for(shorts[k], calls, taken, shape, users[k], close)
        listed = {history._name(x) for _t, _a, sh, _rs in r["shown"] for x in sh}
        hidden = {history._name(x) for _t, _a, _sh, rs in r["shown"] for x in rs} - listed - {""}
        if k != fail_at and any(history.says_name(shorts[k], n) for n in hidden):
            return "짧은 답 이름이 목록 밖"
        lists = [(tool, a, shown, rows) for tool, a, shown, rows in r["shown"] if shown] + lists
        if (
            k == fail_at
        ):  # 실패 답 — 카드·목록은 안 보이지만 직원 말로 같은 목록을 다시 부를 수 있다
            replies.append({"text": FAILED_TEXT, "cards": []})
            continue
        drafts = [c["draft"]["chart_no"] for c in t["calls"] if "draft" in c]
        cards = r["cards"] + [{"type": "patient", "id": ch} for ch in drafts]
        replies.append({"text": r["text"], "cards": cards})
        visible |= {c["id"] for c in cards if c["type"] in ("patient", "call")}
    return out_scripts, replies, {fail_at} - {None}


def _chart_args(c: dict) -> bool:
    return bool((c.get("args") or {}).get("chart_no") or "draft" in c)


def _failed_gold_calls(scripts: list[list[dict]], turns: list[dict]) -> list[str]:
    """대본의 학습 목표 호출(train True) 중 실제 도구에서 실패한 것 — 정답 계산(booking_end)과 도구가 어긋난 뼈대
    (예: 토요일 13:00 — 정답 pm은 PM_START부터, 도구 오후는 점심 끝부터, 뼈대가 이제 피한다). 그 뒤 목표가 정답과
    맞지 않아 버린다"""
    return [
        s["name"]
        for script, t in zip(scripts, turns, strict=True)
        for s, c in zip(script, t["tool_calls"], strict=True)
        if s["train"] and not c["ok"]
    ]


def _rows(ex: dict, row_id: str, gold: dict) -> tuple[dict, dict]:
    """잡힌 예 하나 → (SFT 줄, GRPO 줄). 목표는 Anthropic 모양 assistant 메시지로 붙여 to_qwen에 같이 넣는다"""
    target = ex["target"]
    block = {"type": "tool_use", "id": "target", "name": target["name"], "input": target["args"]}
    hf, hf_tools = to_qwen(
        ex["system"], [*ex["messages"], {"role": "assistant", "content": [block]}], ex["tools"]
    )
    sft = {"id": row_id, "messages": hf, "tools": hf_tools}
    grpo = {
        "id": row_id,
        "prompt": hf[:-1],
        "tools": hf_tools,
        "gold_turn": gold,
        "prior_calls": ex["prior_calls"],
        "target": target,  # GRPO 보상 score_train_step의 목표 호출
    }
    return sft, grpo


def build(
    skeletons: list[dict],
    cache: dict[str, dict],
    *,
    app_db: Path,
    source_db: Path,
    clinic: Clinic,
    seed: int,
    done_keep: int | None = DONE_KEEP,
) -> dict:
    """뼈대 + 말투({뼈대 id: {output, cards}}, current_entries) → {scenarios, sft: {train, valid}, grpo: {train, valid},
    dropped: 이유별 버린 변형 수, recovered: 회복 예 변형 수, thinned: 쪽마다 줄인 결과 뒤 끝 줄 수(thin_done,
    done_keep None이면 줄이지 않음), chars: 남은 예마다 입력(메시지 + 도구 설명) 문자 수}"""
    turns_of = {sk["id"]: sk["plan"][2:] for sk in skeletons}
    can_recover = [
        sid
        for sid, turns in turns_of.items()
        if any(s["name"] in RECOVER_TOOLS for t in turns for s in script_for(t))
    ]
    valid = _pick([sk["id"] for sk in skeletons], VALID_SHARE, "tool_train_valid", seed)
    recover = _pick(can_recover, RECOVER_SHARE, "tool_train_recover", seed)
    out = {
        "scenarios": [],
        "sft": {"train": [], "valid": []},
        "grpo": {"train": [], "valid": []},
        "dropped": Counter(),
        "recovered": 0,
        "chars": [],
    }
    strata = {"train": [], "valid": []}  # 줄마다 결과 뒤 끝이면 앞 성공 호출 도구, 아니면 None
    after = {
        "train": Counter(),
        "valid": Counter(),
    }  # 앞 성공 호출 도구별 끝내기 아닌 목표 수(_after_tool)
    late = [sk["id"] for sk in skeletons if "latest" in sk.get("tags", ())]
    latest = _pick(late, LATEST_KEEP / max(1, len(late)), "tool_train_latest", seed)
    rng = random.Random(f"{seed}:{HISTORY_STAGE}")
    taken = sks.taken_keys()["patient"]
    conn = gold_conn(source_db, app_db)
    names = [r[0] for r in conn.execute("SELECT name FROM source.emr_procedures")]
    for sk in skeletons:
        entry = cache.get(sk["id"])
        if entry is None:
            out["dropped"]["말투 없음(뼈대)"] += 1
            continue
        if "latest" in sk.get("tags", ()) and sk["id"] not in latest:
            out["dropped"]["가장 늦은 시각 뼈대 줄임"] += 1
            continue
        side = "valid" if sk["id"] in valid else "train"
        for v, variant in enumerate(entry["output"]["variants"], 1):
            sid = f"{sk['id']}-{v}"
            users = [t["user"] for t in variant["turns"]]
            if wrong := [
                e
                for t, u in zip(turns_of[sk["id"]], users, strict=True)
                for e in phrasing.intent_problems(
                    t["user"], [x["name"] for x in script_for(t) if x["name"] != DONE], u
                )
            ]:
                out["dropped"][f"의도 바뀜({wrong[0]})"] += 1
                continue
            if v > 1 and sk["type"] in THIN_TYPES and FIX2 not in sk.get("tags", ()):
                out["dropped"]["쉬운 유형 변형 줄임"] += 1
                continue
            scripts = [script_for(t, u) for t, u in zip(turns_of[sk["id"]], users, strict=True)]
            made = _with_history(
                sk,
                users,
                [t["reply"] for t in variant["turns"]],
                scripts,
                conn,
                clinic,
                rng,
                taken,
            )
            if isinstance(made, str):
                out["dropped"][made] += 1
                continue
            scripts, replies, failed_turns = made
            # 회복 예는 대본을 입력에 맞춘 뒤에 — 틀린 호출 바로 다음이 고친 같은 호출이게
            if sk["id"] in recover:
                n, proc = next(
                    (i, x["args"]["procedure"])
                    for i, s in enumerate(scripts)
                    for x in s
                    if x["name"] in RECOVER_TOOLS and x["train"]
                )
                scripts[n] = with_recovery(scripts[n], wrong_name(proc, names, rng))
            sc = {"id": sid, "today": sk["today"], "turns": [{"user": u} for u in users]}
            try:
                got = capture(
                    sc, scripts, app_db=app_db, source_db=source_db, clinic=clinic, replies=replies
                )
            except RuntimeError:
                out["dropped"]["잡기 실패(턴 예외)"] += 1
                continue
            bad = [
                t["status"]
                for k, t in enumerate(got["turns"])
                if t["status"] != "ok" or (t["text"] == FAILED_TEXT and k not in failed_turns)
            ]
            if bad:
                out["dropped"][f"답 검사 실패({bad[0]})"] += 1
                continue
            if failed := _failed_gold_calls(scripts, got["turns"]):
                out["dropped"][f"정답 호출 실패({failed[0]})"] += 1
                continue
            golds = [t["gold"] for t in sk["turns"]]
            out["scenarios"].append(
                {
                    "id": sid,
                    "split": "train",
                    "type": sk["type"],
                    "today": sk["today"],
                    "turns": [{"user": u, "gold": g} for u, g in zip(users, golds, strict=True)],
                }
            )
            out["recovered"] += sk["id"] in recover
            for i, x in enumerate(got["examples"], 1):
                if not x["train"]:
                    continue
                sft, grpo = _rows(x, f"{sid}:{i}", golds[x["turn"]])
                out["sft"][side].append(sft)
                out["grpo"][side].append(grpo)
                strata[side].append(_done_stratum(x))
                after[side][_after_tool(x)] += 1
    conn.close()
    out["thinned"] = thin_done(out, strata, done_keep, seed, after)
    out["shared"] = drop_shared_valid(out)
    out["chars"] = [
        len(json.dumps([g["prompt"], g["tools"]], ensure_ascii=False))
        for side in ("train", "valid")
        for g in out["grpo"][side]
    ]
    return out


def _done_stratum(ex: dict) -> str | None:
    """결과 뒤 끝(목표 done_tools, 앞 호출이 있고 모두 성공) 예면 이번 턴 마지막 성공 호출 도구, 아니면 None —
    즉시 끝(앞 호출 없음)·회복 예(실패한 호출 뒤)는 줄이지 않는다"""
    prior = ex["prior_calls"]
    if ex["target"]["name"] != DONE or not prior or not all(p["ok"] for p in prior):
        return None
    return prior[-1]["name"]


def _even(sizes: dict[str, int], total: int) -> dict[str, int]:
    """층마다 고르게 total개 — 적은 층은 다 넣고 남은 몫을 나머지 층에 나눈다(이름순으로 하나씩 더)"""
    out, left = {}, total
    order = sorted(sizes, key=lambda k: (sizes[k], k))
    for i, k in enumerate(order):
        out[k] = min(sizes[k], left // (len(order) - i))
        left -= out[k]
    for k in sorted(k for k in order if out[k] < sizes[k])[:left]:
        out[k] += 1
    return out


def _said(row: dict) -> str:
    text = row["messages"][1]["content"]
    return text.split("이번 말: ", 1)[-1]


def drop_shared_valid(out: dict) -> int:
    """valid 중 이번 말이 train에도 있는 줄을 뺀다(균형 전용 고정 문장 — valid 손실이 낙관적이 되지 않게) → 뺀 수"""
    seen = {_said(r) for r in out["sft"]["train"]}
    keep = [i for i, r in enumerate(out["sft"]["valid"]) if _said(r) not in seen]
    n = len(out["sft"]["valid"]) - len(keep)
    for kind in ("sft", "grpo"):
        out[kind]["valid"] = [out[kind]["valid"][i] for i in keep]
    return n


def _after_tool(ex: dict) -> str | None:
    """끝내기 아닌 목표가 앞 호출이 모두 성공한 뒤에 오면 마지막 성공 호출 도구 — 끝내기 줄이기 하한(DONE_FLOOR)에 센다"""
    prior = ex["prior_calls"]
    if ex["target"]["name"] == DONE or not prior or not all(p["ok"] for p in prior):
        return None
    return prior[-1]["name"]


def thin_done(
    out: dict, strata: dict, keep: int | None, seed: int, after: dict | None = None
) -> dict[str, int]:
    """결과 뒤 끝 줄(strata가 도구 이름인 줄)을 train keep개로 줄인다(§5.2, SFT·GRPO 같은 줄) — 층(앞 성공 호출
    도구)마다 고르게(_even), 층 안은 DONE_STAGE 난수로 고른다. valid는 train과 같은 비율(반올림)로 같은 방식.
    train이 keep 이하이거나 keep None이면 그대로 → 쪽마다 줄인 수"""
    n_train = sum(k is not None for k in strata["train"])
    if keep is None or n_train <= keep:
        return {"train": 0, "valid": 0}
    rng = random.Random(f"{seed}:{DONE_STAGE}")
    cut = {}
    for side in ("train", "valid"):
        groups: dict[str, list[int]] = {}
        for i, k in enumerate(strata[side]):
            if k is not None:
                groups.setdefault(k, []).append(i)
        n = sum(map(len, groups.values()))
        want = keep if side == "train" else round(n * keep / n_train)
        quota = _even({k: len(v) for k, v in groups.items()}, want)
        for (
            k,
            v,
        ) in (
            groups.items()
        ):  # 같은 앞 도구 뒤 다른 목표보다 끝내기가 드물면 "결과 보면 더 한다"를 배운다
            quota[k] = max(
                quota[k], min(len(v), DONE_FLOOR * (after or {}).get(side, {}).get(k, 0))
            )
        chosen = {i for k in sorted(groups) for i in rng.sample(groups[k], quota[k])}
        stay = [i for i, k in enumerate(strata[side]) if k is None or i in chosen]
        for kind in ("sft", "grpo"):
            out[kind][side] = [out[kind][side][i] for i in stay]
        cut[side] = len(strata[side]) - len(stay)
    return cut


# ── CLI ─────────────────────────────────────────────────────


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def write(out: dict, data: Path, train_json: Path) -> None:
    data.mkdir(parents=True, exist_ok=True)
    for kind in ("sft", "grpo"):
        for side in ("train", "valid"):
            _write_jsonl(data / f"{kind}_{side}.jsonl", out[kind][side])
    (data / "tool_params.json").write_text(
        json.dumps(tool_params_listing(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    train_json.write_text(
        json.dumps(out["scenarios"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def empty_sides(out: dict) -> list[str]:
    """버린 뒤 빈 쪽 — ["sft valid", …]. 하나라도 있으면 쓰지 않는다(빈 valid면 노트북 확인·convert 맞춰 보기가 0건)"""
    return [f"{k} {s}" for s in ("train", "valid") for k in ("sft", "grpo") if not out[k][s]]


def _spread(xs: list[int]) -> str:
    if not xs:
        return "없음"
    q = statistics.quantiles(xs, n=10) if len(xs) > 1 else xs * 9
    return f"최소 {min(xs)} · 중앙 {int(statistics.median(xs))} · 90% {int(q[8])} · 최대 {max(xs)}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build", help="말투 캐시 → SFT·GRPO 파일과 train 정답")
    parser.parse_args(argv)
    if not SKELETONS.exists():
        print(f"뼈대 파일 없음: {SKELETONS} — python -m evaluation.finetune.tools.skeletons 먼저")
        return 1
    skeletons = json.loads(SKELETONS.read_text(encoding="utf-8"))
    if not CACHE.exists() or not any(e["status"] == "ok" for e in phrasing.read_jsonl(CACHE)):
        print(f"말투 캐시에 통과한 줄이 없음: {CACHE} — phrasing export → 채우기 → import 먼저")
        return 1
    p, clinic = output_paths(), load_clinic()
    kw = {"app_db": p["app"], "source_db": p["source"], "clinic": clinic}
    conn = gold_conn(p["source"], p["app"])
    try:
        cache = current_entries(skeletons, CACHE, conn, **kw)
    finally:
        conn.close()
    if not cache:
        print("지금 뼈대와 맞는 말투 캐시 줄이 없음 — 뼈대를 다시 뽑았으면 phrasing export부터")
        return 1
    out = build(skeletons, cache, seed=sks._seed(), **kw)
    if empty := empty_sides(out):
        print(
            f"버린 뒤 빈 쪽 {', '.join(empty)} — 쓰지 않음. 버린 수:",
            dict(out["dropped"].most_common()),
        )
        return 1
    train_json = p["assistant_scenarios"].with_name("assistant_train.json")
    write(out, DATA, train_json)
    n = {k: {s: len(out[k][s]) for s in ("train", "valid")} for k in ("sft", "grpo")}
    used = len({s["id"].rsplit("-", 1)[0] for s in out["scenarios"]})
    print(
        f"뼈대 {len(skeletons)}개(캐시 {len(cache)}, 쓴 것 {used}) → 시나리오(변형) {len(out['scenarios'])}개"
    )
    print(f"예: SFT {n['sft']} · GRPO {n['grpo']} · 회복 예 변형 {out['recovered']}")
    print(f"줄인 결과 뒤 끝 done_tools 줄(train {DONE_KEEP}개만 남김): {out['thinned']}")
    print(f"train과 같은 말이라 뺀 valid 줄: {out['shared']}")
    print(f"버린 수 {sum(out['dropped'].values())}:", dict(out["dropped"].most_common()))
    print("입력 길이(문자, 메시지 + 도구 설명):", _spread(out["chars"]))
    print(f"→ {train_json} · {DATA}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

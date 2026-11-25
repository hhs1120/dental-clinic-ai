"""툴콜링 학습 예 잡기 — 튜닝 설계 §5.2. 모델 입력을 손으로 짜 맞추지 않고 실제 AI 비서 턴(backend.assistant.turn)을
시나리오 DB에서 대본 게이트웨이로 돌려, 도구 단계 호출마다 게이트웨이가 받은 system·messages·tools를 그대로 잡는다 —
학습 입력이 실행 입력과 글자 하나까지 같다. 목표는 대본의 다음 호출 하나(턴 끝은 done_tools), 답 단계는 정해 둔 짧은 답
(다음 턴의 앞 대화에 그대로 들어간다). 회복 예(§5.2)는 시술 이름만 틀린 호출을 앞에 넣어 실제 오류 결과를 받는다.
TOOL_ALIAS 기본("chat")으로 돌아 폴백(AI 비서 설계 §7.1)이 끼지 않고, 입력은 assistant.DATE_TABLE을 켜 로컬 도구 단계와
같게(날짜 표, 튜닝 설계 §6.4) 잡는다."""

import copy
import json
from dataclasses import replace
from datetime import date
from pathlib import Path

from backend import assistant
from evaluation.assistant import run_scenario
from shared.clinic import Clinic
from shared.llm import LLMResult

DEFAULT_REPLY = "확인했습니다."  # 답 단계 대신 넣는 답 — 숫자가 없어 답 검사(_check)를 지난다
WINDOWS = {"am": "오전", "pm": "오후"}
RECOVER_TOOLS = (assistant.DRAFT, "free_slots")  # 회복 예를 넣는 호출 — 시술 이름을 받는 도구
TURN_KEYS = ("tool_calls", "cards", "status", "text")


def _draft_args(c: dict) -> dict:
    """D 뼈대 → draft_appointment 인자. when은 시간대(window)·시각(start)·earliest만 — 거르는 when(latest·after)은
    도구 인자로 옮길 수 없어 train 뼈대가 쓰지 않는다"""
    d = c["draft"]
    args = {"chart_no": d["chart_no"], "date": d["date"], "procedure": d["procedure"]}
    if d.get("staff"):
        args["staff"] = d["staff"]
    for w in c["when"]:
        if w in WINDOWS:
            args["window"] = WINDOWS[w]
        elif len(w) == 5 and w[2] == ":" and w.replace(":", "").isdigit():
            args["start"] = w
        elif w != "earliest":  # 가장 이른 시각은 도구 기본 동작
            raise ValueError(f"인자로 옮길 수 없는 when: {w}")
    return args


def script_for(turn: dict, user: str | None = None) -> list[dict]:
    """뼈대 턴(U의 calls) → 대본 [{name, args, train}] — C는 정답 인자 + run, D는 draft_appointment. 끝에 done_tools.
    ask_records의 question(필수, 채점 밖)은 그 턴 사용자 글 — user를 주면 그 글(2차 잡기의 바꿔 쓴 문장)"""
    out = []
    for c in turn["calls"]:
        if "draft" in c:
            out.append({"name": assistant.DRAFT, "args": _draft_args(c), "train": True})
        else:
            ask = {"question": user or turn["user"]} if c["tool"] == assistant.ASK else {}
            out.append({"name": c["tool"], "args": ask | c["args"] | c["run"], "train": True})
    return [*out, {"name": assistant.DONE, "args": {}, "train": True}]


def with_recovery(script: list[dict], wrong_procedure: str) -> list[dict]:
    """첫 draft_appointment·free_slots 앞에 시술 이름만 틀린 같은 호출(학습 목표 아님, train False)을 넣는다 — 그
    오류 결과(unknown_procedure, 등록 시술 이름)를 본 다음 예가 고친 호출을 배운다(§5.2)"""
    for i, s in enumerate(script):
        if s["name"] in RECOVER_TOOLS and s["train"]:
            wrong = {"name": s["name"], "args": {**s["args"], "procedure": wrong_procedure}}
            return [*script[:i], {**wrong, "train": False}, *script[i:]]
    raise ValueError("회복 예를 넣을 호출(draft_appointment·free_slots)이 없음")


def _used_up(script: list[dict], pos: int) -> bool:
    """턴 대본을 다 썼나 — 초안 뒤 done_tools 하나만 남았으면 다 쓴 것으로 본다: 초안이 고쳐 부를 수 없는 오류를 돌려주면
    하네스가 그 호출 뒤 도구 단계를 끝낸다(assistant.DRAFT_STOP, 튜닝 설계 §6.3) — 그 끝 줄은 실행에서 나오지 않는다"""
    if pos == len(script):
        return True
    return (
        pos == len(script) - 1
        and pos > 0
        and script[-1]["name"] == assistant.DONE
        and script[pos - 1]["name"] == assistant.DRAFT
    )


class _Log:
    total = 0.0  # run_scenario가 턴 비용을 읽는다 — 과금 없음


class ScriptedGateway:
    """대본 게이트웨이 — 도구 단계(task assistant)는 대본의 다음 호출을 돌려주고 받은 입력을 captured에 쌓는다. 새 턴은
    messages가 사용자 글 하나뿐인 호출로 안다(앞 턴 대본을 다 쓰지 않았으면 AssertionError). 답 단계는 replies[턴]
    (없으면 DEFAULT_REPLY) — 글 하나 또는 {text, cards: [{type, id}]}(카드는 실제 답처럼 assistant._reply가 이번 턴
    결과 안의 대상만 남긴다). 그 밖의 task는 AssertionError — 색인 없이 돌아 ③ 위임(chat.chat)은 부르지 않는다.
    captured의 prior_calls ok는 턴이 끝난 뒤 capture가 실제 도구 결과로 채운다(여기서는 None)"""

    def __init__(self, scripts: list[list[dict]], replies: list[str | dict] | None = None):
        self.scripts, self.replies = scripts, replies or []
        self.turn, self.pos, self.captured, self.log = -1, 0, [], _Log()

    def complete(self, alias, *, task, messages, system=None, tools=None, schema=None, **kw):
        if task == assistant.TASK:
            return self._tool(messages, system, tools)
        if task == assistant.REPLY_TASK:
            r = self.replies[self.turn] if self.turn < len(self.replies) else DEFAULT_REPLY
            r = {"text": r} if isinstance(r, str) else r
            data = {"text": r["text"], "cards": r.get("cards", []), "cited_ids": []}
            return _result(json.dumps(data, ensure_ascii=False), data=data)
        raise AssertionError(f"대본 밖 task: {task}")

    def _tool(self, messages, system, tools) -> LLMResult:
        if len(messages) == 1:
            assert self.turn < 0 or _used_up(self.scripts[self.turn], self.pos), (
                "앞 턴 대본이 남음"
            )
            self.turn, self.pos = self.turn + 1, 0
        script = self.scripts[self.turn]
        assert self.pos < len(script), f"대본 밖 호출: 턴 {self.turn}"
        s = script[self.pos]
        self.captured.append(
            {
                "turn": self.turn,
                "system": system,
                "messages": copy.deepcopy(messages),  # 하네스가 같은 목록에 이어 붙인다
                "tools": copy.deepcopy(tools),
                "target": {"name": s["name"], "args": s["args"]},
                "train": s["train"],
                "prior_calls": [
                    {"name": p["name"], "args": p["args"], "ok": None} for p in script[: self.pos]
                ],
            }
        )
        call = {"id": f"s{len(self.captured)}", "name": s["name"], "input": s["args"]}
        self.pos += 1
        return _result("", tool_calls=(call,), content=[{"type": "tool_use", **call}])


class CaptureMismatch(Exception):
    """대본과 실제 실행이 어긋남(코드 버그) — 턴 예외(RuntimeError, 변형을 버림)와 달리 잡지 않고 멈춘다"""


def _result(text: str, **kw) -> LLMResult:
    return LLMResult(True, text, kw.pop("data", None), "scripted", False, 0, 0, 0.0, 0, **kw)


def capture(
    sc: dict,
    scripts: list[list[dict]],
    *,
    app_db: Path,
    source_db: Path,
    clinic: Clinic,
    replies: list[str | dict] | None = None,
) -> dict:
    """시나리오 하나를 대본으로 돌려 → {examples, turns: [{tool_calls, cards, status, text}]}. 시나리오에 today가
    있으면 그 날을 기준일로(§5.1). 턴이 예외로 끝나면 RuntimeError. 답 검사에 걸린 턴은 status로 보인다"""
    if sc.get("today"):
        clinic = replace(clinic, today=date.fromisoformat(sc["today"]))
    gw = ScriptedGateway(scripts, replies)
    table, assistant.DATE_TABLE = assistant.DATE_TABLE, True
    try:
        turns = run_scenario(sc, app_db=app_db, source_db=source_db, gw=gw, clinic=clinic)["turns"]
    finally:
        assistant.DATE_TABLE = table
    if errors := [t["error"] for t in turns if "error" in t]:
        raise RuntimeError(f"{sc.get('id')}: {errors[0]}")
    if not (len(turns) == len(scripts) == gw.turn + 1 and _used_up(scripts[-1], gw.pos)):
        raise CaptureMismatch(
            f"{sc.get('id')}: 대본을 다 쓰지 않았다(턴 {len(turns)}/{len(scripts)})"
        )
    for ex in gw.captured:  # ok = 실제 도구 결과(assistant._tool_log와 같은 규칙)
        logged = turns[ex["turn"]]["tool_calls"]
        for p, real in zip(ex["prior_calls"], logged, strict=False):
            if p["name"] != real["name"]:
                raise CaptureMismatch(f"{sc.get('id')}: 앞 호출 {p['name']} ≠ 기록 {real['name']}")
            p["ok"] = real["ok"]
    return {"examples": gw.captured, "turns": [{k: t[k] for k in TURN_KEYS} for t in turns]}

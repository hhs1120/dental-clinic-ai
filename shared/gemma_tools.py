"""Anthropic 모양 메시지·도구 ↔ Gemma 4(HF 채팅 템플릿) 도구 형식 변환 (툴콜링 튜닝 설계 §3·§6.1).

게이트웨이 로컬 갈래(shared/llm.py)가 모델 줄 `tool_format: gemma`일 때 쓴다 — 표준 라이브러리만.
Gemma 4 템플릿은 호출을 `<|tool_call>call:이름{키:값,…}<tool_call|>`로 렌더링하고, 글 값은 `<|"|>…<|"|>`로 감싸며
숫자·불·null·목록·객체는 그대로 쓴다(객체 키는 따옴표 없음). 도구 결과는 `<|tool_response>response:이름{…}`라
tool 메시지에 도구 이름을 붙인다. 템플릿은 JSON 스키마의 `anyOf`를 읽지 못해(타입이 빈 글로 나온다) `[X, null]`
모양은 X + `nullable`로 펴서 넣는다. 메시지 변환은 Qwen과 같다(shared/qwen_tools.to_qwen).
"""

import json

from shared.qwen_tools import to_qwen

_OPEN, _CLOSE, _Q = "<|tool_call>", "<tool_call|>", '<|"|>'
_LITERALS = {"true": True, "false": False, "null": None}


def _flat(schema):
    """`anyOf: [X, {type: null}]` → X + nullable(기본값·제목은 남긴다). 다른 모양은 그대로, 안쪽까지"""
    if isinstance(schema, list):
        return [_flat(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: _flat(v) for k, v in schema.items()}
    alts = out.get("anyOf")
    if isinstance(alts, list) and len(alts) == 2 and {"type": "null"} in alts:
        (inner,) = [a for a in alts if a != {"type": "null"}]
        out.pop("anyOf")
        out = {**inner, **out, "nullable": True}
    return out


def to_gemma(
    system: str | None, messages: list[dict], tools: list[dict]
) -> tuple[list[dict], list[dict]]:
    """(HF 채팅 메시지, HF 도구) — to_qwen에 tool 메시지 도구 이름과 펴진 스키마를 더한다. 도구 결과의 이름은 바로 앞
    assistant 메시지의 호출에서 찾는다(게이트웨이 로컬 갈래의 호출 id는 응답마다 local_0부터라 대화 전체로는 겹친다)"""
    hf, hf_tools = to_qwen(system, messages, tools)
    names, last = [], {}
    for m in messages:
        blocks = [] if isinstance(m["content"], str) else m["content"]
        if m["role"] == "assistant":
            last = {b["id"]: b["name"] for b in blocks if b["type"] == "tool_use"}
        else:
            names += [
                last.get(b["tool_use_id"], "unknown") for b in blocks if b["type"] == "tool_result"
            ]
    tool_msgs = [m for m in hf if m["role"] == "tool"]
    for m, name in zip(tool_msgs, names, strict=True):
        m["name"] = name
    for t in hf_tools:
        t["function"]["parameters"] = _flat(t["function"]["parameters"])
    return hf, hf_tools


class _Broken(ValueError):
    pass


def _skip(s: str, i: int) -> int:
    """i부터 공백을 건너뛴 위치"""
    while i < len(s) and s[i].isspace():
        i += 1
    return i


def _value(s: str, i: int):
    """s[i:]의 값 하나(앞 공백은 건너뜀) → (값, 뒤 공백을 건너뛴 다음 위치)"""
    i = _skip(s, i)
    if s.startswith(_Q, i):
        end = s.find(_Q, i + len(_Q))
        if end < 0:
            raise _Broken
        return s[i + len(_Q) : end], _skip(s, end + len(_Q))
    if s.startswith("{", i):
        out, i = _object(s, i)
        return out, _skip(s, i)
    if s.startswith("[", i):
        out, i = [], _skip(s, i + 1)
        while not s.startswith("]", i):
            v, i = _value(s, i)
            out.append(v)
            if s.startswith(",", i):
                i += 1
            elif not s.startswith("]", i):
                raise _Broken
        return out, _skip(s, i + 1)
    j = i
    while j < len(s) and s[j] not in ",}]":
        j += 1
    raw = s[i:j].strip()
    if raw in _LITERALS:
        return _LITERALS[raw], j
    try:
        num = json.loads(raw)
    except json.JSONDecodeError as e:
        raise _Broken from e
    if not isinstance(num, int | float):  # 글은 `<|"|>`로만 — JSON 따옴표 글은 형식 오류
        raise _Broken
    return num, j


def _object(s: str, i: int):
    """s[i] == '{' → ({키: 값}, 닫는 } 다음 위치). 키는 따옴표 없는 글 또는 `<|"|>`로 감싼 글. 콜론·쉼표 앞뒤 공백은
    건너뛴다"""
    out, i = {}, _skip(s, i + 1)
    while not s.startswith("}", i):
        if s.startswith(_Q, i):
            key, i = _value(s, i)
        else:
            j = s.find(":", i)
            if j < 0:
                raise _Broken
            key, i = s[i:j].strip(), j
        if not key or not s.startswith(":", i):
            raise _Broken
        out[key], i = _value(s, i + 1)
        if s.startswith(",", i):
            i = _skip(s, i + 1)
        elif not s.startswith("}", i):
            raise _Broken
    return out, i + 1


def _call(raw: str) -> dict | None:
    """`call:이름{…}` → {name, input}. 모양이 깨졌거나 } 뒤에 글이 남으면 None"""
    raw = raw.strip()
    if not raw.startswith("call:") or "{" not in raw:
        return None
    brace = raw.index("{")
    name = raw[len("call:") : brace].strip()
    try:
        args, end = _object(raw, brace)
    except (_Broken, IndexError):
        return None
    if not name or raw[end:].strip():
        return None
    return {"name": name, "input": args}


def parse_tool_calls(text: str) -> tuple[str, list[dict]] | None:
    """모델 출력 → (호출 밖의 글, [{name, input}]). 깨진 호출·닫히지 않은 호출이 하나라도 있으면 None.
    생각 채널(`<|channel>…<channel|>`)은 버린다"""
    while "<|channel>" in text:
        a = text.index("<|channel>")
        b = text.find("<channel|>", a)
        text = text[:a] + (text[b + len("<channel|>") :] if b >= 0 else "")
    calls, rest, i = [], [], 0
    while (a := text.find(_OPEN, i)) >= 0:
        rest.append(text[i:a])
        b = text.find(_CLOSE, a)
        if b < 0:
            return None
        call = _call(text[a + len(_OPEN) : b])
        if call is None:
            return None
        calls.append(call)
        i = b + len(_CLOSE)
    rest.append(text[i:])
    outside = "".join(rest).replace("<|tool_response>", "")
    if _CLOSE in outside:
        return None
    return outside.strip(), calls

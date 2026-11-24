"""Anthropic 모양 메시지·도구 ↔ Qwen(HF 채팅 템플릿) 도구 형식 변환 (툴콜링 튜닝 설계 §3·§6.1).

게이트웨이 로컬 갈래(shared/llm.py)가 추론 때, 학습 데이터 렌더링·Colab이 같은 모듈을 쓴다 — 표준 라이브러리만.
`<tool_call>` 안의 호출은 두 모양을 읽는다: JSON(`{"name", "arguments"}`)과 Qwen3.5 채팅 템플릿이 렌더링하는 XML
(`<function=이름>` 안에 `<parameter=키>\n값\n</parameter>`). XML 값은 도구 스키마(schemas)를 주면 글 인자는 글 그대로
읽는다(게이트웨이) — 주지 않으면(학습 보상·노트북) 숫자만인 글도 JSON 숫자로 읽는다(채점은 값을 글로 맞춰 같다).
"""

import json
import re

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_THINK_TAG = re.compile(r"</?think>")  # 짝 없이 남은 여는·닫는 태그
_CALL = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL)
_FUNCTION = re.compile(r"\s*<function=([^>\n]+)>(.*)</function>\s*", re.DOTALL)
_PARAM = re.compile(r"<parameter=([^>\n]+)>(.*?)</parameter>", re.DOTALL)
# 템플릿은 파이썬 값을 `| string`으로 렌더링한다 — 불은 True/False로 나와 JSON으로는 안 읽힌다
_PY_BOOL = {"True": True, "False": False}


def to_qwen(
    system: str | None, messages: list[dict], tools: list[dict]
) -> tuple[list[dict], list[dict]]:
    """(HF 채팅 메시지, HF 도구). tool_result 블록은 블록마다 tool 메시지 하나(순서 유지)"""
    hf: list[dict] = [{"role": "system", "content": system}] if system is not None else []
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            hf.append({"role": m["role"], "content": content})
        elif m["role"] == "assistant":
            text = "".join(b["text"] for b in content if b["type"] == "text")
            msg: dict = {"role": "assistant", "content": text}
            calls = [
                {"type": "function", "function": {"name": b["name"], "arguments": b["input"]}}
                for b in content
                if b["type"] == "tool_use"
            ]
            if calls:
                msg["tool_calls"] = calls
            hf.append(msg)
        else:
            for b in content:
                if b["type"] == "tool_result":
                    hf.append({"role": "tool", "content": b["content"]})
                elif b["type"] == "text":
                    hf.append({"role": "user", "content": b["text"]})
    hf_tools = [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in tools
    ]
    return hf, hf_tools


def _types(prop: dict | None) -> set[str]:
    """인자 스키마의 타입 이름들 — type 또는 anyOf 각각의 type"""
    if not prop:
        return set()
    if "type" in prop:
        return {prop["type"]} if isinstance(prop["type"], str) else set(prop["type"])
    return {a.get("type") for a in prop.get("anyOf", ())} - {None}


def _xml_value(raw: str, prop: dict | None = None):
    """템플릿이 값 앞뒤에 붙인 줄바꿈을 떼고 JSON으로 읽어 본다(3 → 정수, true·목록·객체). 안 되면 글 그대로
    (날짜·차트 번호). 템플릿의 파이썬 불(True/False)은 불로. 인자 스키마(prop)가 글(과 null)뿐이면 글 그대로 —
    숫자만인 이름·번호(4321)가 정수가 되어 도구 인자 검사에 걸리지 않게(null을 받으면 null·None은 None)"""
    value = raw.removeprefix("\n").removesuffix("\n")
    types = _types(prop)
    if "string" in types and types <= {"string", "null"}:
        return None if "null" in types and value in ("null", "None") else value
    if value in _PY_BOOL:
        return _PY_BOOL[value]
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _xml_call(raw: str, schemas: dict | None = None) -> dict | None:
    """`<function=이름>…</function>` 하나 → {name, input}. 함수 이름 없음·닫히지 않은 태그·함수 밖 인자·인자 밖
    글이면 None. schemas = {도구 이름: 입력 스키마}(있으면 인자 타입대로 — _xml_value)"""
    m = _FUNCTION.fullmatch(raw)
    if m is None:
        return None
    body = m.group(2)
    if _PARAM.sub("", body).strip():
        return None
    props = ((schemas or {}).get(m.group(1)) or {}).get("properties", {})
    return {
        "name": m.group(1),
        "input": {k: _xml_value(v, props.get(k)) for k, v in _PARAM.findall(body)},
    }


def _json_call(raw: str) -> dict | None:
    try:
        obj = json.loads(raw)
        name, args = obj["name"], obj.get("arguments", {})
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    return {"name": name, "input": args}


def parse_tool_calls(text: str, schemas: dict | None = None) -> tuple[str, list[dict]] | None:
    """모델 출력 → (호출 밖의 글, [{name, input}]). 호출은 JSON·XML 모양(모듈 독스트링). 깨진 호출이 하나라도 있으면
    None. 생각 블록과 짝 없이 남은 생각 태그는 버린다. schemas = {도구 이름: 입력 스키마}(XML 값 타입 — _xml_value)"""
    text = _THINK_TAG.sub("", _THINK.sub("", text))
    calls = []
    for raw in _CALL.findall(text):
        call = _xml_call(raw, schemas) if raw.lstrip().startswith("<") else _json_call(raw)
        if call is None:
            return None
        calls.append(call)
    if "<tool_call>" in _CALL.sub("", text):  # 닫히지 않은 호출
        return None
    return _CALL.sub("", text).strip(), calls

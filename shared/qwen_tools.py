"""Anthropic 모양 메시지·도구 ↔ Qwen(HF 채팅 템플릿) 도구 형식 변환 (툴콜링 튜닝 설계 §3·§6.1).

게이트웨이 로컬 갈래(shared/llm.py)가 추론 때, 학습 데이터 렌더링·Colab이 같은 모듈을 쓴다 — 표준 라이브러리만.
`<tool_call>` 안의 호출은 두 모양을 읽는다: JSON(`{"name", "arguments"}`)과 Qwen3.5 채팅 템플릿이 렌더링하는 XML
(`<function=이름>` 안에 `<parameter=키>\n값\n</parameter>`).
"""

import json
import re

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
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


def _xml_value(raw: str):
    """템플릿이 값 앞뒤에 붙인 줄바꿈을 떼고 JSON으로 읽어 본다(3 → 정수, true·목록·객체). 안 되면 글 그대로
    (날짜·차트 번호). 템플릿의 파이썬 불(True/False)은 불로"""
    value = raw.removeprefix("\n").removesuffix("\n")
    if value in _PY_BOOL:
        return _PY_BOOL[value]
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _xml_call(raw: str) -> dict | None:
    """`<function=이름>…</function>` 하나 → {name, input}. 함수 이름 없음·닫히지 않은 태그·함수 밖 인자·인자 밖
    글이면 None"""
    m = _FUNCTION.fullmatch(raw)
    if m is None:
        return None
    body = m.group(2)
    if _PARAM.sub("", body).strip():
        return None
    return {"name": m.group(1), "input": {k: _xml_value(v) for k, v in _PARAM.findall(body)}}


def _json_call(raw: str) -> dict | None:
    try:
        obj = json.loads(raw)
        name, args = obj["name"], obj.get("arguments", {})
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    return {"name": name, "input": args}


def parse_tool_calls(text: str) -> tuple[str, list[dict]] | None:
    """모델 출력 → (호출 밖의 글, [{name, input}]). 호출은 JSON·XML 모양(모듈 독스트링). 깨진 호출이 하나라도 있으면
    None"""
    text = _THINK.sub("", text)
    calls = []
    for raw in _CALL.findall(text):
        call = _xml_call(raw) if raw.lstrip().startswith("<") else _json_call(raw)
        if call is None:
            return None
        calls.append(call)
    if "<tool_call>" in _CALL.sub("", text):  # 닫히지 않은 호출
        return None
    return _CALL.sub("", text).strip(), calls

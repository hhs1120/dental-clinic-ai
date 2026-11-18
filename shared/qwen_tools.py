"""Anthropic 모양 메시지·도구 ↔ Qwen(HF 채팅 템플릿) 도구 형식 변환 (툴콜링 튜닝 설계 §3).

게이트웨이 로컬 갈래(shared/llm.py)가 추론 때, 학습 데이터 렌더링·Colab이 같은 모듈을 쓴다 — 표준 라이브러리만.
"""

import json
import re

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_CALL = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL)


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


def parse_tool_calls(text: str) -> tuple[str, list[dict]] | None:
    """모델 출력 → (호출 밖의 글, [{name, input}]). 깨진 호출이 하나라도 있으면 None"""
    text = _THINK.sub("", text)
    calls = []
    for raw in _CALL.findall(text):
        try:
            obj = json.loads(raw)
            name, args = obj["name"], obj.get("arguments", {})
        except (json.JSONDecodeError, KeyError, TypeError):
            return None
        if not isinstance(name, str) or not isinstance(args, dict):
            return None
        calls.append({"name": name, "input": args})
    if "<tool_call>" in _CALL.sub("", text):  # 닫히지 않은 호출
        return None
    return _CALL.sub("", text).strip(), calls

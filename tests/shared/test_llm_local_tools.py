"""게이트웨이 로컬 MLX 갈래의 도구 호출 (툴콜링 튜닝 설계 §3)"""

from shared import llm
from tests.shared.test_llm import MLX_CONFIG, MSGS, NOW, StubClient

TOOLS = [{"name": "free_slots", "description": "d", "input_schema": {"type": "object"}}]
CALL = '<tool_call>\n{"name": "free_slots", "arguments": {"date": "2026-12-04"}}\n</tool_call>'


def _gw(tmp_path, gen):
    return llm.Gateway(
        MLX_CONFIG,
        llm.JsonlLog(tmp_path / "calls.jsonl"),
        scope="runtime",
        client=StubClient(),
        local_generate=gen,
        clock=lambda: NOW,
    )


def _run(tmp_path, text, tools=TOOLS):
    seen = {}

    def gen(name, cfg, messages, tools=None):
        seen["tools"] = tools
        return llm.LocalOutput(text, 30, 7, "qwen@abcd")

    r = _gw(tmp_path, gen).complete("q", task="assistant", messages=MSGS, tools=tools)
    return r, seen


def test_tool_call_text_becomes_tool_use(tmp_path):
    r, seen = _run(tmp_path, "찾아볼게요\n" + CALL)
    assert r.ok and r.stop_reason == "tool_use"
    assert r.tool_calls == (
        {"id": "local_0", "name": "free_slots", "input": {"date": "2026-12-04"}},
    )
    assert r.content == [
        {"type": "text", "text": "찾아볼게요"},
        {
            "type": "tool_use",
            "id": "local_0",
            "name": "free_slots",
            "input": {"date": "2026-12-04"},
        },
    ]
    assert seen["tools"][0]["function"]["name"] == "free_slots"


def test_plain_text_is_end_turn(tmp_path):
    r, _ = _run(tmp_path, "조회를 마쳤습니다")
    assert r.ok and r.stop_reason == "end_turn" and r.tool_calls == ()
    assert r.text == "조회를 마쳤습니다"
    assert r.content == [{"type": "text", "text": "조회를 마쳤습니다"}]


def test_unknown_tool_name_fails(tmp_path):
    r, _ = _run(tmp_path, CALL.replace("free_slots", "nope"))
    assert r.ok is False and "도구 호출 형식" in r.error


def test_broken_call_fails(tmp_path):
    r, _ = _run(tmp_path, '<tool_call>{"name": "free_slots", </tool_call>')
    assert r.ok is False and "도구 호출 형식" in r.error


def test_no_tools_keeps_judge_path(tmp_path):
    seen = []

    def gen(name, cfg, messages, tools=None):
        seen.append(tools)
        return llm.LocalOutput('{"label": "예약"}', 5, 1, "qwen@abcd")

    r = _gw(tmp_path, gen).complete(
        "q",
        task="judge",
        messages=MSGS,
        schema={"type": "object", "properties": {"label": {"type": "string"}}},
    )
    assert r.ok and r.data == {"label": "예약"} and r.stop_reason is None and r.content is None
    assert seen == [None]

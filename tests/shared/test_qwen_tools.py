"""Qwen 도구 형식 변환 (툴콜링 튜닝 설계 §3)"""

from shared.qwen_tools import parse_tool_calls, to_qwen


def test_to_qwen_round_trip_shapes():
    msgs = [
        {"role": "user", "content": "<external_data>…</external_data>"},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "a",
                    "name": "free_slots",
                    "input": {"date": "2026-12-04"},
                }
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "a", "content": "{…}"}],
        },
    ]
    hf, tools = to_qwen(
        "지침",
        msgs,
        [{"name": "free_slots", "description": "d", "input_schema": {"type": "object"}}],
    )
    assert [m["role"] for m in hf] == ["system", "user", "assistant", "tool"]
    assert hf[2]["tool_calls"][0]["function"] == {
        "name": "free_slots",
        "arguments": {"date": "2026-12-04"},
    }
    assert tools[0]["function"]["parameters"] == {"type": "object"}


def test_parse_multiple_calls_and_think():
    text = (
        '<think>\n</think>\n<tool_call>\n{"name": "a", "arguments": {}}\n</tool_call>\n'
        '<tool_call>\n{"name": "b", "arguments": {"x": 1}}\n</tool_call>'
    )
    assert parse_tool_calls(text) == (
        "",
        [{"name": "a", "input": {}}, {"name": "b", "input": {"x": 1}}],
    )


def test_parse_broken_json_is_none():
    assert parse_tool_calls('<tool_call>{"name": "a", </tool_call>') is None


def test_plain_text_has_no_calls():
    assert parse_tool_calls("조회를 마쳤습니다") == ("조회를 마쳤습니다", [])


def test_multiple_tool_results_keep_order():
    msgs = [
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "a", "content": "1"},
                {"type": "tool_result", "tool_use_id": "b", "content": "2"},
            ],
        }
    ]
    hf, _ = to_qwen(None, msgs, [])
    assert hf == [{"role": "tool", "content": "1"}, {"role": "tool", "content": "2"}]

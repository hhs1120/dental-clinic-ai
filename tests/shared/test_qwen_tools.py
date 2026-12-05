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


# Qwen3.5 채팅 템플릿(mlx-community/Qwen3.5-2B-bf16 = Qwen/Qwen3.5-2B chat_template.jinja)이 assistant tool_calls
# 두 개(초안 인자 여섯 개 + done_tools)를 렌더링한 글을 그대로 옮김(apply_chat_template, enable_thinking=False,
# 생성 프롬프트 뒷부분 — 게이트웨이 출력처럼 <|im_end|>는 뺌)
XML_TWO = (
    "<tool_call>\n<function=draft_appointment>\n<parameter=chart_no>\nC-00002\n</parameter>\n"
    "<parameter=date>\n2026-11-04\n</parameter>\n<parameter=n>\n3\n</parameter>\n"
    '<parameter=urgent>\nTrue\n</parameter>\n<parameter=tags>\n["a", "b"]\n</parameter>\n'
    '<parameter=opt>\n{"k": 1}\n</parameter>\n</function>\n</tool_call>\n'
    "<tool_call>\n<function=done_tools>\n</function>\n</tool_call>"
)
DRAFT_INPUT = {
    "chart_no": "C-00002",
    "date": "2026-11-04",
    "n": 3,
    "urgent": True,
    "tags": ["a", "b"],
    "opt": {"k": 1},
}


def test_parse_xml_single_call():
    text = "<tool_call>\n<function=query_patient>\n<parameter=chart_no>\nC-00001\n</parameter>\n</function>\n</tool_call>"  # noqa: E501
    assert parse_tool_calls(text) == (
        "",
        [{"name": "query_patient", "input": {"chart_no": "C-00001"}}],
    )


def test_parse_xml_multiple_calls_typed_values():
    assert parse_tool_calls(XML_TWO) == (
        "",
        [{"name": "draft_appointment", "input": DRAFT_INPUT}, {"name": "done_tools", "input": {}}],
    )


def test_parse_xml_json_literals_and_multiline():
    text = (
        "앞 글\n\n<tool_call>\n<function=f>\n<parameter=a>\nfalse\n</parameter>\n"
        "<parameter=b>\n줄 하나\n줄 둘\n</parameter>\n</function>\n</tool_call>"
    )
    assert parse_tool_calls(text) == (
        "앞 글",
        [{"name": "f", "input": {"a": False, "b": "줄 하나\n줄 둘"}}],
    )


def test_parse_xml_malformed_is_none():
    bad = [
        "<tool_call>\n<function=f>\n<parameter=a>\n1\n</function>\n</tool_call>",  # 인자 안 닫힘
        "<tool_call>\n<function=f>\n<parameter=a>\n1\n</parameter>\n</tool_call>",  # 함수 안 닫힘
        "<tool_call>\n<function=>\n</function>\n</tool_call>",  # 함수 이름 없음
        "<tool_call>\n<parameter=a>\n1\n</parameter>\n<function=f>\n</function>\n</tool_call>",  # 함수 밖 인자
        "<tool_call>\n<function=f>\n잡글\n</function>\n</tool_call>",  # 인자 밖 글
        "<tool_call>\n<function=f>\n</function>\n",  # tool_call 안 닫힘
    ]
    assert [parse_tool_calls(t) for t in bad] == [None] * len(bad)


def test_template_round_trip_when_tokenizer_cached():
    """로컬 HF 캐시에 토크나이저가 있으면 실제 템플릿으로 렌더링해 되읽는다(네트워크 없음 — 없으면 건너뜀)"""
    import pytest

    transformers = pytest.importorskip("transformers")
    try:
        tok = transformers.AutoTokenizer.from_pretrained(
            "mlx-community/Qwen3.5-2B-bf16", local_files_only=True
        )
    except Exception as e:  # noqa: BLE001 — 캐시 없음·오프라인
        pytest.skip(f"토크나이저 없음: {e}")
    msgs = [{"role": "user", "content": "hi"}]
    calls = [
        {"type": "function", "function": {"name": "draft_appointment", "arguments": DRAFT_INPUT}},
        {"type": "function", "function": {"name": "done_tools", "arguments": {}}},
    ]
    kw = {"enable_thinking": False, "tokenize": False}
    prompt = tok.apply_chat_template(msgs, add_generation_prompt=True, **kw)
    full = tok.apply_chat_template(
        msgs + [{"role": "assistant", "content": "", "tool_calls": calls}], **kw
    )
    out = full[len(prompt) :].removesuffix("\n").removesuffix("<|im_end|>")
    assert out == XML_TWO
    assert parse_tool_calls(out)[1] == [
        {"name": "draft_appointment", "input": DRAFT_INPUT},
        {"name": "done_tools", "input": {}},
    ]


NAME_CALL = (
    "<tool_call>\n<function=query_patient>\n<parameter=name>\n4321\n</parameter>\n"
    "<parameter=limit>\n3\n</parameter>\n<parameter=memo>\nNone\n</parameter>\n</function>\n</tool_call>"
)
SCHEMAS = {
    "query_patient": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "limit": {"type": "integer"},
            "memo": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        },
    }
}


def test_parse_xml_string_args_by_schema():
    """스키마를 주면 글 인자는 숫자만이어도 글 그대로(null을 받는 글은 None) — 주지 않으면(학습 보상·노트북) 예전대로
    JSON으로 읽는다"""
    assert parse_tool_calls(NAME_CALL, SCHEMAS)[1] == [
        {"name": "query_patient", "input": {"name": "4321", "limit": 3, "memo": None}}
    ]
    assert parse_tool_calls(NAME_CALL)[1] == [
        {"name": "query_patient", "input": {"name": 4321, "limit": 3, "memo": "None"}}
    ]
    # 스키마에 없는 도구·인자는 예전대로
    assert parse_tool_calls(NAME_CALL, {"other": {}})[1][0]["input"]["name"] == 4321


def test_parse_drops_lone_think_tags():
    """짝 없이 남은 생각 태그는 글에서 뺀다 — 호출은 그대로"""
    call = '<tool_call>{"name": "f", "arguments": {}}</tool_call>'
    assert parse_tool_calls("</think>\n\n" + call) == ("", [{"name": "f", "input": {}}])
    assert parse_tool_calls("<think>음 " + call) == ("음", [{"name": "f", "input": {}}])
    assert parse_tool_calls("<think>음</think>끝") == ("끝", [])

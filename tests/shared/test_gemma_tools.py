"""Gemma 4 도구 형식 변환·파서와 게이트웨이 tool_format 고르기 (툴콜링 튜닝 설계 §3)"""

import copy

from shared import llm
from shared.gemma_tools import parse_tool_calls, to_gemma
from shared.qwen_tools import to_qwen
from tests.shared.test_llm import MLX_CONFIG, MSGS, NOW, StubClient

Q = '<|"|>'
TOOLS = [
    {
        "name": "free_slots",
        "description": "d",
        "input_schema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "format": "date"},
                "staff": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
            },
            "required": ["date"],
        },
    }
]


def test_parse_call_with_string_number_bool_null_list():
    raw = (
        f"찾아볼게요<|tool_call>call:free_slots{{date:{Q}2026-12-04{Q},limit:3,ok:true,"
        f"staff:null,codes:[{Q}a,b{Q},2],o:{{k:{Q}v:}}{Q}}}}}<tool_call|><|tool_response>"
    )
    text, calls = parse_tool_calls(raw)
    assert text == "찾아볼게요"
    assert calls == [
        {
            "name": "free_slots",
            "input": {
                "date": "2026-12-04",
                "limit": 3,
                "ok": True,
                "staff": None,
                "codes": ["a,b", 2],
                "o": {"k": "v:}"},
            },
        }
    ]


def test_parse_empty_args_and_two_calls():
    raw = "<|tool_call>call:done_tools{}<tool_call|><|tool_call>call:x{a:1}<tool_call|>"
    assert parse_tool_calls(raw) == (
        "",
        [{"name": "done_tools", "input": {}}, {"name": "x", "input": {"a": 1}}],
    )


def test_plain_text_and_thinking_channel():
    assert parse_tool_calls("<|channel>thought\n음<channel|>조회를 마쳤습니다") == (
        "조회를 마쳤습니다",
        [],
    )


def test_broken_calls_are_none():
    for raw in (
        "<|tool_call>call:free_slots{date:2026-12-04}<tool_call|>",  # 따옴표 없는 글
        f"<|tool_call>call:free_slots{{date:{Q}2026<tool_call|>",  # 닫히지 않은 글
        "<|tool_call>call:free_slots{a:1",  # 닫히지 않은 호출
        "<|tool_call>free_slots{a:1}<tool_call|>",  # call: 없음
        "<|tool_call>call:{a:1}<tool_call|>",  # 이름 없음
        "<|tool_call>call:x{a:1}뒤<tool_call|>",  # } 뒤 글
        "call:x{a:1}<tool_call|>",  # 여는 토큰 없음
        '<|tool_call>call:x{a:"1"}<tool_call|>',  # JSON 따옴표 글
    ):
        assert parse_tool_calls(raw) is None, raw


def test_to_gemma_names_tool_results_and_flattens_nullable():
    msgs = [
        {"role": "user", "content": "말"},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "a", "name": "free_slots", "input": {"date": "d"}},
                {"type": "tool_use", "id": "b", "name": "done_tools", "input": {}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "a", "content": "r1"},
                {"type": "tool_result", "tool_use_id": "b", "content": "r2"},
            ],
        },
    ]
    before = copy.deepcopy(TOOLS)
    hf, tools = to_gemma("지침", msgs, TOOLS)
    assert TOOLS == before  # 원본 스키마를 바꾸지 않는다
    assert [(m["role"], m.get("name")) for m in hf] == [
        ("system", None),
        ("user", None),
        ("assistant", None),
        ("tool", "free_slots"),
        ("tool", "done_tools"),
    ]
    props = tools[0]["function"]["parameters"]["properties"]
    assert props["staff"] == {"type": "string", "default": None, "nullable": True}
    assert props["date"] == {"type": "string", "format": "date"}
    q_hf, _ = to_qwen("지침", msgs, TOOLS)
    assert [{k: v for k, v in m.items() if k != "name"} for m in hf] == q_hf


def _gw(tmp_path, cfg, gen):
    return llm.Gateway(
        cfg,
        llm.JsonlLog(tmp_path / "calls.jsonl"),
        scope="runtime",
        client=StubClient(),
        local_generate=gen,
        clock=lambda: NOW,
    )


def _gemma_config():
    cfg = copy.deepcopy(MLX_CONFIG)
    for m in cfg["aliases"]["q"]:
        cfg["models"][m]["tool_format"] = "gemma"
    return cfg


def test_gateway_reads_gemma_calls_when_tool_format_gemma(tmp_path):
    seen = {}

    def gen(name, cfg, messages, tools=None):
        seen["tools"] = tools
        return llm.LocalOutput(
            f"<|tool_call>call:free_slots{{date:{Q}2026-12-04{Q}}}<tool_call|>", 30, 7, "g"
        )

    r = _gw(tmp_path, _gemma_config(), gen).complete(
        "q", task="assistant", messages=MSGS, tools=TOOLS
    )
    assert r.ok and r.stop_reason == "tool_use"
    assert r.tool_calls == (
        {"id": "local_0", "name": "free_slots", "input": {"date": "2026-12-04"}},
    )
    assert seen["tools"][0]["function"]["parameters"]["properties"]["staff"]["nullable"]


def test_gemma_format_rejects_qwen_calls_and_qwen_default_rejects_gemma(tmp_path):
    qwen_call = '<tool_call>{"name": "free_slots", "arguments": {}}</tool_call>'
    gemma_call = "<|tool_call>call:free_slots{}<tool_call|>"

    def gen_of(text):
        return lambda name, cfg, messages, tools=None: llm.LocalOutput(text, 1, 1, "m")

    r = _gw(tmp_path, _gemma_config(), gen_of(qwen_call)).complete(
        "q", task="assistant", messages=MSGS, tools=TOOLS
    )
    # Qwen 모양은 Gemma 파서에선 호출이 아닌 글 — 끝난 턴(형식 오류 아님)
    assert r.ok and r.stop_reason == "end_turn" and r.tool_calls == ()
    r = _gw(tmp_path, MLX_CONFIG, gen_of(gemma_call)).complete(
        "q", task="assistant", messages=MSGS, tools=TOOLS
    )
    assert r.ok and r.stop_reason == "end_turn" and r.tool_calls == ()


def test_parse_allows_spaces_around_colons_and_commas():
    """콜론·쉼표 앞뒤 공백(`{a: <|"|>x<|"|>, b: 3}`)도 읽는다"""
    raw = f"<|tool_call>call:free_slots{{ date: {Q}2026-12-04{Q} , limit: 3, codes: [ {Q}a{Q} , 2 ] }}<tool_call|>"
    assert parse_tool_calls(raw) == (
        "",
        [{"name": "free_slots", "input": {"date": "2026-12-04", "limit": 3, "codes": ["a", 2]}}],
    )


def _use(id_, name):
    return {"type": "tool_use", "id": id_, "name": name, "input": {}}


def _result(id_):
    return {"type": "tool_result", "tool_use_id": id_, "content": "r"}


def test_to_gemma_pairs_results_with_the_previous_call_across_rounds():
    """게이트웨이 로컬 갈래의 호출 id는 응답마다 local_0부터 — 3라운드 이상이어도 도구 결과 이름은 바로 앞 assistant
    메시지의 호출에서 찾는다(뒤 라운드가 앞 이름을 덮어쓰지 않게)"""
    msgs = [
        {"role": "user", "content": "말"},
        {"role": "assistant", "content": [_use("local_0", "free_slots")]},
        {"role": "user", "content": [_result("local_0")]},
        {
            "role": "assistant",
            "content": [_use("local_0", "query_patient"), _use("local_1", "free_slots")],
        },
        {"role": "user", "content": [_result("local_0"), _result("local_1")]},
        {"role": "assistant", "content": [_use("local_0", "draft_appointment")]},
        {"role": "user", "content": [_result("local_0")]},
    ]
    hf, _tools = to_gemma(None, msgs, TOOLS)
    assert [m["name"] for m in hf if m["role"] == "tool"] == [
        "free_slots",
        "query_patient",
        "free_slots",
        "draft_appointment",
    ]

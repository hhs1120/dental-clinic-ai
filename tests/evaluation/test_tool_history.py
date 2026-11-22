"""툴콜링 학습 예 앞 대화 모양(evaluation/finetune/tools/history.py)·점검(audit.py)"""

import random

from evaluation.finetune.tools import audit, history
from evaluation.finetune.tools.examples import wrong_name

UNBOOKED = [
    {"call_uid": "c-1", "chart_no": "C-00001", "name": "가", "summary": "요약1"},
    {"call_uid": "c-2", "chart_no": None, "name": "나", "summary": "요약2"},
    {"call_uid": "c-3", "chart_no": "C-00003", "name": "다", "summary": "요약3"},
]


def _draft(chart):
    return [
        {
            "name": "draft_appointment",
            "args": {"chart_no": chart, "date": "2026-07-14"},
            "train": True,
        },
        {"name": "done_tools", "args": {}, "train": True},
    ]


def test_reply_lists_rows_in_order_with_no_chart_mark():
    r = history.reply_for(
        "세 분입니다.", [("unbooked_requests", {}, {"patients": UNBOOKED})], set(), "call"
    )
    assert r["text"].splitlines()[1:] == [
        "- 가 — 요약1",
        "- 나(차트 없음) — 요약2",
        "- 다 — 요약3",
    ]
    assert r["cards"] == [{"type": "call", "id": f"c-{i}"} for i in (1, 2, 3)]


def test_call_list_card_shapes():
    def ids(shape):
        return [
            (c["type"], c["id"]) for c in history.cards_for("unbooked_requests", UNBOOKED, shape)
        ]

    assert ids("pair") == [
        ("patient", "C-00001"),
        ("call", "c-1"),
        ("call", "c-2"),
        ("patient", "C-00003"),
        ("call", "c-3"),
    ]
    assert ids("patient_first")[:2] == [("patient", "C-00001"), ("patient", "C-00003")]
    assert ids("nochart_call") == [("patient", "C-00001"), ("call", "c-2"), ("patient", "C-00003")]


def test_claim_items_get_claim_cards_only():
    rows = [{"claim_id": 7, "chart_no": "C-00001", "name": "가"}]
    assert history.cards_for("claim_items", rows, "pair") == [{"type": "claim", "id": "7"}]


def test_shown_rows_cut_before_taken_patient():
    assert [r["name"] for r in history.shown_rows(UNBOOKED, {"C-00003"})] == ["가", "나"]
    assert (
        len(history.shown_rows([{"chart_no": f"C-{i}"} for i in range(9)], set()))
        == history.SHOW_TOP
    )


def _rewrite(script, **kw):
    base = {
        "who": None,
        "ref": None,
        "said": "",
        "visible": set(),
        "lists": [("unbooked_requests", {"date_from": "2026-07-01"}, UNBOOKED, UNBOOKED)],
        "name_matches": lambda n: [{"chart_no": "C-00003"}, {"chart_no": "C-09999"}],
        "wrong_chart": False,
    }
    return history.rewrite(script, **(base | kw))


def test_chart_in_words_keeps_script():
    s = _draft("C-00003")
    assert _rewrite(s, said="C-00003 예약") == s


def test_name_unique_adds_patient_lookup():
    got = _rewrite(_draft("C-00003"), who="다", name_matches=lambda n: [{"chart_no": "C-00003"}])
    assert [x["name"] for x in got] == ["query_patient", "draft_appointment", "done_tools"]
    assert got[0]["args"] == {"name": "다"}


def test_name_duplicate_not_visible_requeries_list_with_source_call():
    got = _rewrite(_draft("C-00003"), who="다")
    assert [x["name"] for x in got] == [
        "query_patient",
        "unbooked_requests",
        "draft_appointment",
        "done_tools",
    ]
    assert got[1]["args"] == {"date_from": "2026-07-01"}
    assert got[2]["args"]["source_call_uid"] == "c-3"


def test_name_duplicate_visible_card_needs_no_requery():
    got = _rewrite(_draft("C-00003"), who="다", visible={"C-00003"})
    assert [x["name"] for x in got] == ["query_patient", "draft_appointment", "done_tools"]


def test_ordinal_must_match_shown_position():
    assert _rewrite(_draft("C-00003"), ref=3, visible={"C-00003"}) == _draft("C-00003")
    assert _rewrite(_draft("C-00003"), ref=1, visible={"C-00003"}) is None


def test_ordinal_not_visible_requeries_and_wrong_chart_is_not_target():
    hidden = _rewrite(
        _draft("C-00001"), ref=1, wrong_chart=True
    )  # 통화 카드가 안 보였으면(앞 턴 실패) 넣지 않는다
    assert all(x["train"] for x in hidden)
    got = _rewrite(_draft("C-00001"), ref=1, wrong_chart=True, visible={"c-1"})
    assert [(x["name"], x["train"]) for x in got[:3]] == [
        ("draft_appointment", False),
        ("unbooked_requests", True),
        ("draft_appointment", True),
    ]
    assert got[0]["args"]["chart_no"] == "c-1"


def test_chart_not_in_any_list_drops():
    assert _rewrite(_draft("C-05555")) is None


def test_wrong_name_is_unregistered_other_head():
    names = ["상담", "임플란트 1차", "레진"]
    w = wrong_name("상담", names, random.Random(0))
    assert w not in names and w.endswith(" 상담")


def _row(user, target, prior=()):
    msgs = [{"role": "system", "content": ""}, {"role": "user", "content": user}]
    for name in prior:
        msgs.append(
            {"role": "assistant", "tool_calls": [{"function": {"name": name, "arguments": {}}}]}
        )
        msgs.append({"role": "tool", "content": ""})
    msgs.append({"role": "assistant", "tool_calls": [{"function": target}]})
    return {"id": "x", "messages": msgs}


def test_audit_known_flags_guessed_chart():
    ok = _row("카드: C-00001", {"name": "query_patient", "arguments": {"chart_no": "C-00001"}})
    bad = _row("없음", {"name": "query_patient", "arguments": {"chart_no": "C-00002"}})
    assert audit.check_known([ok]) == []
    assert len(audit.check_known([bad])) == 1


def test_audit_done_after_ratio():
    rows = [
        _row(
            "이번 말: 잡아 줘\n</external",
            {"name": "draft_appointment", "arguments": {}},
            ["free_slots"],
        )
    ]
    rows += [_row("u", {"name": "done_tools", "arguments": {}}, ["free_slots"])]
    assert audit.check_done_after(rows)
    rows += [_row("u", {"name": "done_tools", "arguments": {}}, ["free_slots"])]
    assert audit.check_done_after(rows) == []


def test_audit_flags_unrequested_draft():
    rows = [
        _row(
            "이번 말: 자리 봐 줘\n</external",
            {"name": "draft_appointment", "arguments": {}},
            ["find_calls"],
        )
    ]
    assert any("요청 없는 초안" in x for x in audit.check_done_after(rows))


def test_audit_recover_next_call_is_same_tool():
    row = _row("u", {"name": "query_patient", "arguments": {"name": "가"}}, ["draft_appointment"])
    row["messages"][-2]["content"] = '{"error": ["unknown_procedure"]}'
    assert audit.check_recover([row])
    row["messages"][-1]["tool_calls"][0]["function"]["name"] = "draft_appointment"
    assert audit.check_recover([row]) == []


def test_slot_list_follows_asked_window():
    """빈 시간 줄은 실제 답 모양(날짜·시각·체어), 물은 시간대·"N시 이후"만, 닫는 문장은 close일 때"""
    slots = {
        "date": "2026-12-04",
        "closed": False,
        "slots": [{"start": t, "free_chairs": 2} for t in ("09:30", "11:30", "14:00", "17:00")],
    }
    said = "빈 시간입니다."
    r = history.reply_for(said, [("free_slots", {}, slots)], set(), "call", "오후에 봐 줘", True)
    assert r["text"].splitlines()[1:] == [
        "- 12월 4일 14:00 — 체어 2개 비어 있음",
        "- 12월 4일 17:00 — 체어 2개 비어 있음",
        history.CLOSING["free_slots"],
    ]
    later = history.reply_for(said, [("free_slots", {}, slots)], set(), "call", "5시 이후로 봐 줘")
    assert later["text"].splitlines()[1:] == ["- 12월 4일 17:00 — 체어 2개 비어 있음"]


def test_train_reward_target_full_and_guessed_draft_negative():
    """GRPO 보상: 학습 목표(이름 조회)는 만점, 입력에 없는 차트로 바로 초안은 −1, 입력에 있으면 score_step 그대로"""
    from evaluation.assistant_score import score_step, score_train_step

    gold = {"tools": ["draft_appointment"], "args": {"chart_no": "C-00003"}, "end": {"draft": {}}}
    target = {"name": "query_patient", "args": {"name": "다"}}
    prompt = "앞 대화 … 다 님"
    assert score_train_step(gold, [], target, prompt, target)["reward"] == 1.5
    assert score_step(gold, [], target)["reward"] == 0  # 턴 정답만으로는 0점(고친 이유)
    guess = {"name": "draft_appointment", "args": {"chart_no": "C-00003"}}
    assert score_train_step(gold, [], guess, prompt, target)["reward"] == -1.0
    seen = score_train_step(gold, [], guess, prompt + " C-00003", target)
    assert seen == score_step(gold, [], guess)


def test_says_name_whole_name_only():
    assert history.says_name("이수 님 예약", "이수")
    assert not history.says_name("이수진 님 예약", "이수")


def test_train_reward_other_patient_draft_negative():
    from evaluation.assistant_score import score_train_step

    gold = {"tools": ["draft_appointment"], "args": {"chart_no": "C-00003"}, "end": {"draft": {}}}
    target = {"name": "query_patient", "args": {"name": "다"}}
    other = {"name": "draft_appointment", "args": {"chart_no": "C-00001"}}
    assert score_train_step(gold, [], other, "C-00001 C-00003", target)["reward"] == -1.0

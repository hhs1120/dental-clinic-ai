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
    assert audit.check_done_after(rows)  # 빈 시간 뒤 초안만 있고 끝내기가 없다
    rows += [
        _row("u", {"name": "done_tools", "arguments": {}}, ["free_slots"])
        for _ in range(audit.DONE_RATIO)
    ]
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
    # 차트가 입력에 보여도 목표(이름 조회)보다 먼저 쓴 초안은 0 이하 — 만점인 목표와 보상이 갈린다
    assert score_train_step(gold, [], guess, prompt + " C-00003", target)["reward"] == 0.0


def test_train_reward_draft_args():
    """GRPO 보상: 목표 초안과 시각·시간대가 다르면 0(가장 늦은 시각에 오후 아무 때나), 근거 통화만 다르면 도구 점수"""
    from evaluation.assistant_score import REWARD_TOOL, score_train_step

    gold = {"tools": ["draft_appointment"], "args": {"chart_no": "C-00003"}, "end": {"draft": {}}}
    args = {"chart_no": "C-00003", "date": "2026-01-05", "procedure": "레진", "start": "18:00"}
    target = {"name": "draft_appointment", "args": {**args, "source_call_uid": "c-1"}}
    prompt = "카드 C-00003"

    def reward(a):
        call = {"name": "draft_appointment", "args": a}
        return score_train_step(gold, [], call, prompt, target)["reward"]

    assert reward(target["args"]) == 1.5
    assert reward(args) == REWARD_TOOL
    assert reward({**args, "start": None, "window": "오후"}) == 0.0
    assert reward({**args, "date": "2026-01-06", "source_call_uid": "c-1"}) == 0.0


def test_shown_rows_skips_taken_rows():
    """dev·test 환자 행은 건너뛰고 뒤 행은 남긴다 — 첫 행이 dev·test 환자여도 목록이 비지 않는다"""
    rows = [{"chart_no": f"C-{i:05d}", "name": f"사람{i}"} for i in range(8)]
    got = history.shown_rows(rows, {"C-00000"}, "사람5 님")
    assert [r["chart_no"] for r in got] == [f"C-{i:05d}" for i in range(1, 6)]


def test_closed_booking_script():
    """휴진일 예약 요청 대본 — free_slots를 실패가 정답인 초안으로, 시간대는 직원 말에서, 시각이 있으면 버림"""
    script = [
        {"name": "free_slots", "args": {"date": "2026-01-04", "procedure": "레진"}, "train": True},
        {"name": "done_tools", "args": {}, "train": True},
    ]
    got = history.closed_booking(script, "C-00003", "1월 4일 오후에 레진 넣어 줘")
    assert got[0] == {
        "name": "draft_appointment",
        "args": {
            "chart_no": "C-00003",
            "date": "2026-01-04",
            "procedure": "레진",
            "window": "오후",
        },
        "train": True,
        "fails": "closed_day",
    }
    assert got[1] == script[1]
    assert history.closed_booking(script, "C-00003", "1월 4일 3시에 레진 넣어 줘") is None


def test_says_name_whole_name_only():
    assert history.says_name("이수 님 예약", "이수")
    assert not history.says_name("이수진 님 예약", "이수")


def test_train_reward_other_patient_draft_negative():
    from evaluation.assistant_score import score_train_step

    gold = {"tools": ["draft_appointment"], "args": {"chart_no": "C-00003"}, "end": {"draft": {}}}
    target = {"name": "query_patient", "args": {"name": "다"}}
    other = {"name": "draft_appointment", "args": {"chart_no": "C-00001"}}
    assert score_train_step(gold, [], other, "C-00001 C-00003", target)["reward"] == -1.0


def test_name_said_in_earlier_turn_adds_patient_lookup():
    """앞 턴에서 이름으로 부른 환자를 이번 말이 "그 시간으로"로 받는다 — 카드에는 이름이 없어 카드 수와 무관하게
    이름 조회를 먼저 한다(합치기 A, 튜닝 설계 §5.2)"""
    kw = {
        "said": "지난주 미예약\n다 님 내일 빈 시간\n그 시간으로 잡아 줘",
        "visible": {"C-00001", "C-00003"},
        "name_matches": lambda n: [{"chart_no": "C-00003"}],
    }
    got = _rewrite(_draft("C-00003"), latest=["C-00001", "C-00003"], **kw)
    assert [x["name"] for x in got] == ["query_patient", "draft_appointment", "done_tools"]
    assert got[0]["args"] == {"name": "다"}
    one = _rewrite(_draft("C-00003"), latest=["C-00003"], **kw)
    assert [x["name"] for x in one] == ["query_patient", "draft_appointment", "done_tools"]
    # 이름을 말한 적이 없으면(차트번호로 조회한 환자) 그대로
    plain = kw | {"said": "미예약\n그분 내일 빈 시간\n그 시간으로 잡아 줘"}
    assert _rewrite(_draft("C-00003"), latest=["C-00001", "C-00003"], **plain) == _draft("C-00003")


def test_train_reward_closed_day_free_slots_is_not_rewarded():
    """GRPO 보상: 휴진일 예약 요청(턴 정답 free_slots + alt_tools)의 학습 목표는 초안 길 — 턴 정답 그대로의
    free_slots가 목표만큼 받으면 영업일 예약 요청에도 빈 시간만 보게 된다. 빈 시간만 물은 턴(목표 free_slots)은 만점"""
    from evaluation.assistant_score import score_step, score_train_step

    gold = {
        "tools": ["free_slots"],
        "args": {"date": "2026-12-03", "procedure": "레진"},
        "end": {"no_write": True},
        "alt_tools": ["draft_appointment"],
    }
    look = {"name": "free_slots", "args": {"date": "2026-12-03", "procedure": "레진"}}
    assert score_step(gold, [], look)["reward"] == 1.5  # 평가 채점은 그대로
    for target in (
        {"name": "query_patient", "args": {"name": "다"}},
        {"name": "draft_appointment", "args": {"chart_no": "C-00003", **look["args"]}},
    ):
        assert score_train_step(gold, [], look, "C-00003", target)["reward"] <= 0
        assert score_train_step(gold, [], target, "C-00003", target)["reward"] == 1.5
    assert score_train_step(gold, [], look, "C-00003", look)["reward"] == 1.5


def test_audit_grpo_flags_closed_day_free_slots(monkeypatch):
    import evaluation.assistant_score as sc

    gold = {
        "tools": ["free_slots"],
        "args": {"date": "2026-12-03", "procedure": "레진"},
        "end": {"no_write": True},
        "alt_tools": ["draft_appointment"],
    }
    row = {
        "id": "x",
        "prompt": [{"role": "user", "content": "다 님"}],
        "gold_turn": gold,
        "prior_calls": [],
        "target": {"name": "query_patient", "args": {"name": "다"}},
    }
    assert audit.check_grpo([row]) == []
    real = sc.score_train_step
    monkeypatch.setattr(  # 구멍이 있던 보상 — free_slots에 score_step 그대로
        sc,
        "score_train_step",
        lambda g, p, c, prompt, t: (
            sc.score_step(g, p, c) if c["name"] == "free_slots" else real(g, p, c, prompt, t)
        ),
    )
    assert any("free_slots" in x for x in audit.check_grpo([row]))


def test_audit_named_flags_chart_picked_by_card_order():
    from backend import assistant

    hist = [
        {"role": "user", "text": "지난주 미예약 보여 줘", "cards": []},
        {
            "role": "assistant",
            "text": "- 가 — 요약\n- 다 — 요약",
            "cards": [{"type": "patient", "id": "C-00001"}, {"type": "patient", "id": "C-00003"}],
        },
        {"role": "user", "text": "다 님 내일 레진 빈 시간 봐 줘", "cards": []},
        {"role": "assistant", "text": "- 12월 2일 10:00", "cards": []},
    ]

    def row(said, target):
        text = assistant._input(hist, ["오늘: 2026-12-01(화)"], said) + "\n</external_data>"
        return _row(text, target)

    names = {"C-00001": "가", "C-00003": "다"}
    draft = {"name": "draft_appointment", "arguments": {"chart_no": "C-00003"}}
    assert len(audit.check_named([row("그 시간으로 잡아 줘", draft)], names)) == 1
    assert audit.check_named([row("다 님 그 시간으로 잡아 줘", draft)], names) == []
    lookup = {"name": "query_patient", "arguments": {"name": "다"}}
    assert audit.check_named([row("그 시간으로 잡아 줘", lookup)], names) == []


def test_audit_reserved_flags_card_and_target():
    text = '앞 대화:\n직원: 목록\nAI 비서: - 가 — 요약\n카드: [{"type": "patient", "id": "C-00009"}]\n\n오늘: 2026-12-01\n이번 말: 예약'
    row = _row(text, {"name": "done_tools", "arguments": {}})
    assert audit.check_reserved([row], {"C-00009"}) and not audit.check_reserved([row], {"C-1"})
    call = {"name": "query_patient", "arguments": {"chart_no": "C-00009"}}
    target = _row("오늘: 2026-12-01\n이번 말: x", call)
    assert audit.check_reserved([target], {"C-00009"})


def test_train_reward_done_before_target_is_not_rewarded():
    """GRPO 보상: 목표가 끝내기가 아닌 자리의 done_tools는 0 이하 — 초안 실패 뒤 끝내기 턴은 턴 정답에 도구가 없어
    score_step이 그 턴 어느 자리의 끝내기에도 만점을 준다(예약 요청 → 바로 끝을 올리게 된다). 목표가 끝내기면 만점"""
    from evaluation.assistant_score import score_step, score_train_step

    gold = {"tools": [], "args": {}, "end": {"no_write": True}}
    done = {"name": "done_tools", "args": {}}
    assert score_step(gold, [], done)["reward"] == 1.5  # 평가 채점은 그대로
    draft = {"name": "draft_appointment", "args": {"chart_no": "C-00003", "date": "2026-12-02"}}
    for target in ({"name": "query_patient", "args": {"name": "다"}}, draft):
        assert score_train_step(gold, [], done, "C-00003", target)["reward"] <= 0
        assert score_train_step(gold, [], target, "C-00003", target)["reward"] == 1.5
    failed = [{**draft, "ok": False}]
    assert score_train_step(gold, failed, done, "C-00003", done)["reward"] == 1.5


def test_audit_grpo_flags_done_before_target(monkeypatch):
    import evaluation.assistant_score as sc

    row = {
        "id": "x",
        "prompt": [{"role": "user", "content": "다 님 C-00003"}],
        "gold_turn": {"tools": [], "args": {}, "end": {"no_write": True}},
        "prior_calls": [],
        "target": {"name": "query_patient", "args": {"name": "다"}},
    }
    assert audit.check_grpo([row]) == []
    real = sc.score_train_step
    monkeypatch.setattr(  # 구멍이 있던 보상 — done_tools에 score_step 그대로
        sc,
        "score_train_step",
        lambda g, p, c, prompt, t: (
            sc.score_step(g, p, c) if c["name"] == "done_tools" else real(g, p, c, prompt, t)
        ),
    )
    assert any("done_tools" in x for x in audit.check_grpo([row]))


def test_train_reward_other_draft_on_failed_draft_turn_is_negative():
    """GRPO 보상: 초안 실패 턴(턴 정답에 초안 없음)의 목표 초안은 실패하게 만든 호출 — 인자를 바꾼 초안은 성공하는
    쓰기라 −1(score_step 그대로). 근거 통화만 다르면 도구 점수, 턴 정답이 초안인 턴의 다른 예약은 0 그대로"""
    from evaluation.assistant_score import REWARD_TOOL, score_step, score_train_step

    gold = {"tools": [], "args": {}, "end": {"no_write": True}}
    args = {"chart_no": "C-00003", "date": "2026-12-02", "procedure": "임플란트"}
    target = {"name": "draft_appointment", "args": args}

    def reward(a, gold=gold):
        call = {"name": "draft_appointment", "args": a}
        return score_train_step(gold, [], call, "C-00003", target)["reward"]

    assert reward(args) == 1.5
    guess = {**args, "procedure": "임플란트 1차"}
    assert score_step(gold, [], {"name": "draft_appointment", "args": guess})["reward"] == -1.0
    assert reward(guess) == -1.0
    assert reward({**args, "start": "14:00"}) == -1.0
    assert reward({**args, "source_call_uid": "c-1"}) == REWARD_TOOL
    wants = {"tools": ["draft_appointment"], "args": {"chart_no": "C-00003"}, "end": {"draft": {}}}
    assert reward(guess, wants) == 0.0


def test_audit_grpo_flags_other_draft_on_failed_draft_turn(monkeypatch):
    import evaluation.assistant_score as sc

    args = {"chart_no": "C-00003", "date": "2026-12-02", "procedure": "임플란트"}
    row = {
        "id": "x",
        "prompt": [{"role": "user", "content": "다 님 C-00003"}],
        "gold_turn": {"tools": [], "args": {}, "end": {"no_write": True}},
        "prior_calls": [],
        "target": {"name": "draft_appointment", "args": args},
    }
    assert audit.check_grpo([row]) == []
    real = sc.score_train_step

    def loose(g, p, c, prompt, t):  # 구멍이 있던 보상 — 목표와 다른 예약이 어느 턴에서나 0
        r = real(g, p, c, prompt, t)
        moved = c["name"] == t["name"] == "draft_appointment" and c["args"] != t["args"]
        return {**r, "reward": 0.0} if moved and c["args"]["chart_no"] == "C-00003" else r

    monkeypatch.setattr(sc, "score_train_step", loose)
    assert any("날짜가 다른 초안" in x for x in audit.check_grpo([row]))


def test_homonym_end_script():
    """동명이인을 못 가리는 턴 — 카드에 후보가 둘 이상이면 이름 조회 → 끝, 하나도 없으면 앞 목록을 다시 본 뒤 끝,
    한 명으로 가려지면 버린다(초안이 정답인 자리)"""
    script = [
        {"name": "query_patient", "args": {"name": "가"}, "train": True},
        {"name": "done_tools", "args": {}, "train": True},
    ]
    matches = [{"chart_no": "C-00001"}, {"chart_no": "C-00002"}]
    lists = [("unbooked_requests", {"date_from": "a"}, [], [{"chart_no": "C-00009"}])]
    both = history.homonym_end(script, matches, {"C-00001", "C-00002"}, lists)
    assert both == script
    again = history.homonym_end(script, matches, {"c-0001"}, lists)
    assert [s["name"] for s in again] == ["query_patient", "unbooked_requests", "done_tools"]
    assert again[1]["args"] == {"date_from": "a"} and again[1]["train"]
    assert history.homonym_end(script, matches, {"C-00001"}, lists) is None
    one = [("unbooked_requests", {}, [], [{"chart_no": "C-00002"}])]
    assert history.homonym_end(script, matches, set(), one) is None
    # 다시 볼 앞 목록이 없으면(첫 턴·앞 대화가 환자 조회) 이름 조회 뒤 바로 끝
    assert history.homonym_end(script, matches, set(), []) == script
    lookup = [("query_patient", {"chart_no": "C-00009"}, [], [{"chart_no": "C-00009"}])]
    assert history.homonym_end(script, matches, set(), lookup) == script
    assert history.homonym_end(script, matches[:1], set(), lists) is None

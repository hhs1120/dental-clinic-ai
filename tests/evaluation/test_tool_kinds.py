"""학습 줄 종류(evaluation/finetune/tools/kinds.py)와 올리기 전 점검(audit.py)의 종류별 검사"""

import json

from backend import assistant
from evaluation.finetune.tools import audit, kinds


def _input(history, said):
    return assistant._input(history, ["오늘: 2026-01-05(월)"], said)


LIST = {
    "role": "assistant",
    "text": "미예약은 2건입니다.\n- 가나다 — 예약 원함\n- 라마바(차트 없음) — 신환\n원하시면 예약 초안을 만들어 드릴게요.",
    "cards": [{"type": "call", "id": "c-0001"}, {"type": "patient", "id": "C-00001"}],
}
ASK = {"role": "user", "text": "지난주 미예약 보여 줘", "cards": []}


def _grpo(said, target, *, history=(ASK, LIST), prior=(), gold=None, tags=(), kind="k"):
    msgs = [{"role": "system", "content": ""}, {"role": "user", "content": _input(history, said)}]
    for name, result in prior:
        call = {"type": "function", "function": {"name": name, "arguments": {}}}
        msgs.append({"role": "assistant", "content": "", "tool_calls": [call]})
        msgs.append({"role": "tool", "content": "<external_data>\n" + json.dumps(result)})
    return {
        "id": "x",
        "prompt": msgs,
        "target": {"name": target, "args": {}},
        "gold_turn": gold or {"tools": [target], "args": {}, "end": None},
        "prior_calls": [],
        "meta": {"type": "booking", "tags": list(tags), "turn": 1, "turn_kind": kind},
    }


def test_failed_text_matches_backend():
    assert kinds.FAILED == assistant.FAILED_TEXT


def test_parse_input_reads_real_turn_input():
    p = kinds.parse_input(_input([ASK, LIST], "가나다 님 내일 레진 잡아 줘"))
    assert p["said"] == "가나다 님 내일 레진 잡아 줘"
    assert p["turns"][0]["user"] == ASK["text"] and p["turns"][0]["cards"] == LIST["cards"]
    assert kinds.reply_kind(p["turns"][0]["reply"]) == "people"


def test_situation_values():
    s = kinds.situation(_input([ASK, LIST], "가나다 님 내일 레진 잡아 줘"), [], "C-00001")
    assert (s["turns"], s["last"], s["cards"], s["ref"], s["intent"]) == (
        1,
        "people",
        "call+patient",
        "name",
        "book",
    )
    assert s["seen"] is True
    assert kinds.ref_mode(
        "라마바 님 내일 잡아 줘", kinds.parse_input(_input([ASK, LIST], ""))["turns"]
    ) == ("name_nochart")
    assert kinds.ref_mode("김 선생님 일정으로 봐 줘", []) == "none"
    assert kinds.intent("제일 늦은 칸으로 넣어 줘") == "book_late"
    assert kinds.intent("다음 주 평일 중에 잡아 줘") == "book_span"
    assert kinds.intent("내일 비는 시간 있어?") == "look"
    assert kinds.intent("이분이 걸어 온 전화 기록 보여 줘") == "other"
    assert kinds.intent("이분 예약 확정해 줘") == "refuse"
    assert kinds.intent("내일 오후에 예약해 놓을래요? 확정까지요") == "book"
    assert kinds.intent("다음주 수요일에서 금요일 중으로 넣어 줘") == "book_span"


def test_named_before_reads_whether_cards_tell_the_patient():
    """앞 턴에서 이름으로 부른 환자를 이번 말이 "그 시간으로"로 받을 때 — 환자 카드가 한 장이면 one, 여러 장이면 many"""
    look = [
        {"role": "user", "text": "가나다 님 내일 빈 시간 봐 줘", "cards": []},
        {"role": "assistant", "text": "빈 시간입니다.\n- 1월 6일 10:00", "cards": []},
    ]
    one = kinds.parse_input(_input([ASK, LIST, *look], ""))["turns"]
    two = LIST | {"cards": [*LIST["cards"], {"type": "patient", "id": "C-00002"}]}
    many = kinds.parse_input(_input([ASK, two, *look], ""))["turns"]
    assert kinds.named_before("그 시간으로 잡아 줘", one) == "one"
    assert kinds.named_before("그 시간으로 잡아 줘", many) == "many"
    assert kinds.named_before("가나다 님 그 시간으로 잡아 줘", many) == "-"
    assert kinds.named_before("첫 번째 분 잡아 줘", many[:1]) == "-"


def test_prior_and_action_names():
    row = _grpo(
        "잡아 줘",
        "done_tools",
        prior=[
            ("query_patient", {"matches": [{"chart_no": "a"}, {"chart_no": "b"}]}),
            ("draft_appointment", {"error": ["closed_day"]}),
        ],
    )
    assert kinds.prior_of(row) == ["query_patient#many", "draft_appointment!closed_day"]
    call = {"name": "claim_items", "args": {"kind": "pre_claim_warning"}}
    assert kinds.action(call) == "claim_items(kind=pre_claim_warning)"
    assert kinds.row_kind(row).endswith("→ done_tools")


def test_turn_kind_names_what_the_turn_teaches():
    sk = {
        "tags": ["closed_day"],
        "plan": [
            "train",
            "refuse",
            {"calls": [{"tool": "claim_items", "args": {"kind": "adjusted"}, "run": {}}]},
            {
                "calls": [{"tool": "free_slots", "args": {"date": "d"}, "run": {}}],
                "who": "가나다",
                "end": {"no_write": True},
            },
            {"calls": [], "end": {"no_write": True}},
        ],
    }
    assert kinds.turn_kind(sk, 0) == "claim_items(kind=adjusted)"
    assert kinds.turn_kind(sk, 1) == "free_slots @name"
    assert kinds.turn_kind(sk, 2) == "(도구 없음) #refuse"
    sk["plan"][-1] |= {"fail": {"args": {}, "code": "no_slot"}, "who": "가나다"}
    assert kinds.turn_kind(sk, 2) == "draft_appointment!no_slot @name"


def test_coverage_fails_kind_with_no_rows():
    """뼈대는 있는데 train 줄이 없는 종류는 실패 — 거르기가 한 종류를 통째로 버린 경우"""
    cov = {
        "a": {"skeletons": 44, "variants": 170, "kept": 0, "dropped": {"이유": 170}},
        "k": {"skeletons": 2, "variants": 8, "kept": 8, "dropped": {}},
    }
    grpo = [
        _grpo("x", "free_slots") | {"id": f"tr-{i % audit.MIN_KIND_SKELETONS:03d}-1:{i}"}
        for i in range(audit.MIN_KIND_ROWS)
    ]
    bad = audit.check_coverage(grpo, cov)
    assert len(bad) == 1 and bad[0].startswith("a:")
    # 줄 수가 차도 한 뼈대의 변형뿐이면 실패 — 같은 환자·날짜라 한 상황이다
    one = [g | {"id": f"tr-001-{i}:1"} for i, g in enumerate(grpo)]
    assert any(x.startswith("k:") for x in audit.check_coverage(one, cov))


def test_enums_fails_unused_enum_value():
    tool = {
        "function": {
            "name": "claim_items",
            "parameters": {"properties": {"kind": {"enum": ["adjusted", "pre_claim_warning"]}}},
        }
    }
    call = {"function": {"name": "claim_items", "arguments": {"kind": "adjusted"}}}
    row = {"messages": [{"role": "assistant", "tool_calls": [call]}], "tools": [tool]}
    assert audit.check_enums([row] * audit.MIN_ENUM) == ["claim_items.kind=pre_claim_warning: 0줄"]


def test_conflict_fails_when_same_input_has_two_booking_targets():
    """같은 상황(이름으로 예약 요청)에서 목표가 이름 조회와 빈 시간으로 갈리면 실패 — 휴진일을 free_slots로 가르친 경우"""
    said = "가나다 님 내일 레진 잡아 줘"
    rows = [_grpo(said, "query_patient") for _ in range(12)]
    rows += [_grpo(said, "free_slots") for _ in range(8)]
    assert audit.check_conflict(audit.situations(rows))
    same = [_grpo(said, "query_patient") for _ in range(20)]
    assert not audit.check_conflict(audit.situations(same))
    lists = [_grpo(said, "unbooked_requests") for _ in range(10)]
    lists += [_grpo(said, "find_calls") for _ in range(10)]
    assert not audit.check_conflict(audit.situations(lists))  # 어느 목록인지는 앞 대화가 정한다


def test_contrast_counts_and_bounds():
    closed = ("draft_appointment", {"error": ["closed_day"]})
    rows = [_grpo("가나다 님 내일 레진 잡아 줘", "done_tools", prior=[closed])]
    rows += [_grpo("가나다 님 내일 레진 잡아 줘", "free_slots")]
    counts = audit.contrast_counts(audit.situations(rows))
    assert counts["휴진 초안 뒤 끝"] == 1 and counts["예약 요청 → free_slots(하루)"] == 1
    bad = audit.check_contrast(counts)
    assert any("예약 요청 → free_slots(하루) 1 ≠ 0" in x for x in bad)
    # 휴진 초안 뒤 끝은 하한이 없다 — 하네스가 그 오류 뒤 도구 단계를 끝낸다(튜닝 설계 §6.3)
    assert not any(x.startswith("휴진 초안 뒤 끝") for x in bad)


def test_dev_shapes_fails_only_on_zero_rows():
    rows = [_grpo("가나다 님 내일 레진 잡아 줘", "query_patient")]
    sits = audit.situations(rows)
    dev = {"as-x:1": _input([ASK, LIST], "가나다 님 모레 잡아 줘"), "as-y:0": _input([], "9월은?")}
    bad = audit.check_dev_shapes(sits, dev)
    assert len(bad) == 1 and bad[0].startswith("as-y:0")
    # 의도가 다르면 같은 모양이 아니다 — 예약 턴 모양을 조회 줄이 채우지 않는다
    look = {"as-z:1": _input([ASK, LIST], "가나다 님 건도 봐 줘")}
    assert len(audit.check_dev_shapes(sits, look)) == 1


def test_contrast_counts_by_tags_and_gold_not_words():
    """휴진일 예약 요청·기간만 말한 예약·초안 실패 뒤는 낱말이 아니라 꼬리표·턴 정답으로 센다 — 낱말 목록에 없는 말로
    예약을 시킨 줄도 샌 줄로 보인다"""
    closed = {"tools": ["free_slots"], "args": {}, "end": {"no_write": True}}
    closed |= {"alt_tools": ["draft_appointment"]}
    said = "가나다 님 내일 레진 예약 부탁해요"  # 낱말 목록(BOOK_WORDS)에 없는 예약 요청
    rows = [_grpo(said, "free_slots", gold=closed, tags=["closed_day"])]
    rows += [_grpo(said, "free_slots", gold=closed, tags=["closed_day", "look_only"])]
    slots = ("free_slots", {"date": "d", "date_to": "e", "slots": [{"start": "10:00"}]})
    span = {"tools": ["free_slots"], "args": {"date_to": "e"}, "end": None}
    rows += [
        _grpo(
            "다음 주 중에 잡아 줘",
            "draft_appointment",
            gold=span,
            prior=[slots],
            kind="free_slots(date_to) #span_book",
        )
    ]
    rows += [
        _grpo(
            "다음 주 중에 잡아 줘",
            "done_tools",
            gold=span,
            prior=[slots],
            kind="free_slots(date_to) #span_book",
        )
    ]
    fail = ("draft_appointment", {"error": ["staff_busy", "no_chair"]})
    rows += [_grpo("3시에 잡아 줘", "free_slots", prior=[fail])]
    counts = audit.contrast_counts(audit.situations(rows))
    assert counts["휴진 예약 요청(꼬리표) → free_slots"] == 1
    assert counts["기간 예약: 빈 시간 뒤 초안"] == 1 and counts["기간 예약: 빈 시간 뒤 끝"] == 1
    assert counts["초안 실패(staff_busy) 뒤 다른 호출"] == 1
    bad = audit.check_contrast(counts)
    for name in (
        "휴진 예약 요청(꼬리표) → free_slots",
        "기간 예약: 빈 시간 뒤 초안",
        "초안 실패(staff_busy) 뒤 다른 호출",
    ):
        assert any(x.startswith(f"{name} 1 ≠ 0") for x in bad), name
    # 초안 실패 코드는 모두 하네스가 끝내는 코드라 끝 줄 하한이 없다(튜닝 설계 §6.3)
    assert not any(x.startswith("초안 실패(no_slot) 뒤 끝 0 <") for x in bad)


def test_conflict_looks_at_small_groups_and_allows_listed_ones(monkeypatch):
    said = "가나다 님 내일 레진 잡아 줘"
    rows = [_grpo(said, "query_patient") for _ in range(4)] + [_grpo(said, "free_slots")]
    bad = audit.check_conflict(audit.situations(rows))
    assert len(bad) == 1
    monkeypatch.setattr(audit, "CONFLICT_OK", {bad[0].split(" → ")[0]: "근거"})
    assert not audit.check_conflict(audit.situations(rows))


TWO = {"matches": [{"chart_no": "C-00001", "name": "가나다"}, {"chart_no": "C-00002"}]}
BOTH = LIST | {
    "cards": [{"type": "patient", "id": "C-00001"}, {"type": "patient", "id": "C-00002"}]
}
CALLS = LIST | {"cards": [{"type": "call", "id": "c-0001"}]}


def _named(target, prior, history, chart=None):
    row = _grpo("가나다 님 내일 레진 잡아 줘", target, prior=prior, history=history)
    for m in row["prompt"][2::2]:  # 이름 조회 호출에는 이름 인자가 있다
        f = m["tool_calls"][0]["function"]
        if f["name"] == "query_patient":
            f["arguments"] = {"name": "가나다"}
    if chart:
        row["target"]["args"] = {"chart_no": chart}
    return row


def test_prior_marks_name_lookup_by_how_many_can_be_told_apart():
    """이름 조회 결과 — 0명 #none, 여러 명 #many, 여러 명인데 끝까지 한 명으로 못 가리면 #open(앞 카드에 후보가 둘
    이상이거나, 앞 목록을 다시 봐도 한 명이 아님)"""
    none = _named("done_tools", [("query_patient", {"matches": []})], (ASK, LIST))
    assert kinds.prior_of(none) == ["query_patient#none"]
    q = ("query_patient", TWO)
    assert kinds.prior_of(_named("draft_appointment", [q], (ASK, LIST))) == ["query_patient#pick"]
    assert kinds.prior_of(_named("done_tools", [q], (ASK, BOTH))) == ["query_patient#open"]
    assert kinds.prior_of(_named("unbooked_requests", [q], (ASK, CALLS))) == ["query_patient#many"]
    one = ("unbooked_requests", {"patients": [{"chart_no": "C-00002"}]})
    assert kinds.prior_of(_named("draft_appointment", [q, one], (ASK, CALLS))) == [
        "query_patient#pick",
        "unbooked_requests",
    ]
    for rows in ([], [{"chart_no": "C-00001"}, {"chart_no": "C-00002"}]):
        again = ("unbooked_requests", {"patients": rows})
        assert kinds.prior_of(_named("done_tools", [q, again], (ASK, CALLS)))[0] == (
            "query_patient#open"
        )
    assert kinds.name_candidates(_named("done_tools", [q], (ASK, BOTH))) == {"C-00001", "C-00002"}
    assert kinds.name_candidates(none) is None


def test_prior_errors_lists_every_code():
    fail = ("draft_appointment", {"error": ["staff_busy", "no_chair"]})
    row = _grpo("3시에 잡아 줘", "done_tools", prior=[("query_patient", TWO), fail])
    assert kinds.prior_errors(row) == [[], ["staff_busy", "no_chair"]]
    assert kinds.prior_of(row)[-1] == "draft_appointment!staff_busy"


def test_audit_homonym_flags_draft_when_candidates_are_not_one():
    """이름 조회 여러 명 뒤 차트를 쓰는 목표 — 가릴 수 있는 후보가 정확히 한 명이고 그 사람이어야 한다"""
    q = ("query_patient", TWO)
    guess = _named("draft_appointment", [q], (ASK, BOTH), chart="C-00001")
    assert len(audit.check_homonym([guess])) == 1
    known = _named("draft_appointment", [q], (ASK, LIST), chart="C-00001")
    assert audit.check_homonym([known]) == []
    other = _named("draft_appointment", [q], (ASK, LIST), chart="C-00002")
    assert len(audit.check_homonym([other])) == 1
    assert audit.check_homonym([_named("done_tools", [q], (ASK, BOTH))]) == []


def test_contrast_counts_name_lookup_ends_and_first_call_done():
    """이름 조회 0명·동명이인 못 가림 뒤는 끝내기만, 예약 턴의 첫 호출이 바로 끝·조회만 턴의 다른 호출은 0이어야,
    초안 실패는 들어 있는 코드마다 센다"""
    q = ("query_patient", TWO)
    rows = [_named("done_tools", [("query_patient", {"matches": []})], (ASK, LIST))]
    rows += [_named("draft_appointment", [("query_patient", {"matches": []})], (ASK, LIST))]
    rows += [_named("done_tools", [q], (ASK, BOTH)), _named("draft_appointment", [q], (ASK, BOTH))]
    booking = {"tools": ["draft_appointment"], "args": {}, "end": {"draft": {}}}
    rows += [_grpo("가나다 님 내일 레진 잡아 줘", "done_tools", gold=booking)]
    look = {"tools": ["free_slots"], "args": {}, "end": None}
    rows += [_grpo("내일 레진 비는 시간 있어?", "query_patient", gold=look)]
    fail = ("draft_appointment", {"error": ["staff_busy", "no_chair"]})
    rows += [_grpo("3시에 잡아 줘", "done_tools", prior=[fail])]
    counts = audit.contrast_counts(audit.situations(rows))
    assert counts["이름 조회 0명 → 끝"] == 1 and counts["이름 조회 0명 → 다른 호출"] == 1
    assert counts["동명이인 못 가림 → 끝"] == 1 and counts["동명이인 못 가림 → 다른 호출"] == 1
    assert counts["예약 턴 첫 호출 → 바로 끝"] == 1
    assert counts["조회만: free_slots·끝 아닌 호출"] == 1
    assert counts["초안 실패(staff_busy) 뒤 끝"] == 1 and counts["초안 실패(no_chair) 뒤 끝"] == 1
    bad = audit.check_contrast(counts)
    for name in (
        "이름 조회 0명 → 다른 호출",
        "동명이인 못 가림 → 다른 호출",
        "예약 턴 첫 호출 → 바로 끝",
        "조회만: free_slots·끝 아닌 호출",
    ):
        assert any(x.startswith(f"{name} 1 ≠ 0") for x in bad), name


def test_contrast_relist_counts_list_tools_only():
    """ "차트 안 보임 → 앞 목록 다시"는 목표가 앞 목록 도구인 줄만 — 이름 조회 먼저는 다른 행동이다"""
    gold = {"tools": ["draft_appointment"], "args": {"chart_no": "C-00009"}, "end": {"draft": {}}}
    said = "첫 번째 분 내일 레진 잡아 줘"
    rows = [_grpo(said, "unbooked_requests", history=(ASK, CALLS), gold=gold)]
    rows += [_grpo(said, "query_patient", history=(ASK, CALLS), gold=gold)]
    counts = audit.contrast_counts(audit.situations(rows))
    assert counts["예약 요청·차트 안 보임 → 앞 목록 다시"] == 1


def test_audit_draft_target_matches_request():
    """초안 목표는 턴 정답의 차트·날짜·시술과 같고 시각이 정답 범위 안 — 초안 실패 턴은 뼈대의 실패 인자와 같다"""
    gold = {
        "tools": ["draft_appointment"],
        "args": {"chart_no": "C-00001", "date": "2026-01-06", "procedure": "레진"},
        "end": {"draft": {"start_range": ["14:00", "15:00"]}},
    }

    def row(args, gold=gold, rid="tr-001-1:3"):
        g = _grpo("잡아 줘", "draft_appointment", gold=gold) | {"id": rid}
        g["target"]["args"] = args
        return g

    ok = gold["args"] | {"start": "14:30"}
    assert audit.check_draft_target([row(ok), row(gold["args"] | {"window": "오후"})], {}) == []
    assert len(audit.check_draft_target([row(ok | {"start": "16:00"})], {})) == 1
    assert len(audit.check_draft_target([row(ok | {"date": "2026-01-07"})], {})) == 1
    none = {"tools": [], "args": {}, "end": {"no_write": True}}
    sk = {"id": "tr-001", "plan": ["train", "refuse", {}, {"fail": {"args": ok, "code": "lunch"}}]}
    fails = audit.fail_args([sk])
    assert fails == {("tr-001", 1): ok}
    assert audit.check_draft_target([row(ok | {"source_call_uid": "c-1"}, none)], fails) == []
    assert len(audit.check_draft_target([row(ok | {"start": "13:00"}, none)], fails)) == 1


def test_audit_draft_target_needs_start_when_time_was_set():
    """뼈대가 시각을 정한 초안("N시에"·"N시 이후")은 start가 있어야 한다 — 없으면 도구가 그날 가장 이른 칸을 잡는다.
    오전·오후만 정한 초안은 window가 그 말, "가장 이른 시각"은 start·window 없이도 된다(정답 범위는 셋 다 한 칸일 수 있다)"""
    args = {"chart_no": "C-00001", "date": "2026-01-06", "procedure": "레진"}
    gold = {
        "tools": ["draft_appointment"],
        "args": args,
        "end": {"draft": {"start_range": ["17:00", "17:00"]}},
    }

    def bad(target, when):
        g = _grpo("잡아 줘", "draft_appointment", gold=gold) | {"id": "tr-001-1:3"}
        g["target"]["args"] = target
        draft = {"draft": args | {"staff": None}, "when": list(when)}
        sk = {"id": "tr-001", "plan": ["train", "booking", {"calls": []}, {"calls": [draft]}]}
        whens = audit.draft_whens([sk])
        assert whens == {("tr-001", 1): tuple(when)}
        return audit.check_draft_target([g], {}, whens)

    assert bad(args | {"start": "17:00"}, ["17:00"]) == []
    assert len(bad(args, ["17:00"])) == 1  # start가 빠짐
    assert len(bad(args | {"window": "오후"}, ["17:00"])) == 1
    assert len(bad(args, ["after 16:00"])) == 1
    assert bad(args | {"window": "오후"}, ["pm", "earliest"]) == []
    assert len(bad(args, ["pm", "earliest"])) == 1  # window가 빠짐 — 오전 첫 칸을 잡는다
    assert len(bad(args | {"window": "오전"}, ["pm"])) == 1
    assert bad(args, ["earliest"]) == []
    assert bad(args, ()) == []  # 뼈대에 초안이 없는 턴(휴진일 예약 요청의 초안 길)


def test_situation_reads_what_the_request_leaves_out():
    """입력에 없는 값 — 날짜 없는 예약 요청, 시술 없는 요청, "N시 이후" 예약, 차트 없는 사람을 가리키는 순번,
    누구인지 정해지지 않는 "이분\""""
    procs = ("레진", "임플란트")
    turns = kinds.parse_input(_input([ASK, LIST], ""))["turns"]
    assert kinds.ask_intent("가나다 님 레진 예약 잡아 줘", turns, procs) == "book_nodate"
    assert kinds.ask_intent("가나다 님 내일 오전 예약 잡아 줘", turns, procs) == "book_noproc"
    assert kinds.ask_intent("가나다 님 내일 임플란트 잡아 줘", turns, procs) == "book"
    assert kinds.ask_intent("가나다 님 내일 4시 이후로 레진 잡아 줘", turns, procs) == "book_after"
    assert kinds.ask_intent("내일 오후 비는 시간 있어?", turns, procs) == "look_noproc"
    slots = [
        {"role": "user", "text": "가나다 님 내일 레진 빈 시간 봐 줘", "cards": []},
        {"role": "assistant", "text": "빈 시간입니다.\n- 1월 6일 10:00", "cards": []},
    ]
    after = kinds.parse_input(_input([ASK, LIST, *slots], ""))["turns"]
    assert (
        kinds.ask_intent("10시로 잡아 줘", after, procs) == "book"
    )  # 날짜·시술을 앞 턴에서 이어받는다
    assert kinds.ref_mode("두 번째 분 내일 레진 잡아 줘", turns) == "ordinal_nochart"
    assert kinds.ref_mode("첫 번째 분 내일 레진 잡아 줘", turns) == "ordinal"
    assert kinds.ref_mode("이분 내일 레진 잡아 줘", turns) == "pronoun"  # 환자 카드 한 장
    two = LIST | {"cards": [*LIST["cards"], {"type": "patient", "id": "C-00002"}]}
    many = kinds.parse_input(_input([ASK, two], ""))["turns"]
    assert kinds.ref_mode("이분 내일 레진 잡아 줘", many) == "pronoun_open"
    none = kinds.parse_input(_input([ASK, CALLS], ""))["turns"]
    assert kinds.ref_mode("그분 내일 레진 잡아 줘", none) == "pronoun_open"


def test_prior_marks_procedure_error_without_matching_name():
    """시술 이름 오류 — 결과의 names에 넣은 말과 맞는 이름이 있으면 고쳐 다시, 없으면 #nomatch(고를 수 없다)"""

    def row(tried):
        r = _grpo("잡아 줘", "done_tools", prior=[("draft_appointment", {})])
        r["prompt"][2]["tool_calls"][0]["function"]["arguments"] = {"procedure": tried}
        body = {"error": ["unknown_procedure"], "names": ["레진", "스케일링"]}
        r["prompt"][3]["content"] = "<external_data>\n" + json.dumps(body, ensure_ascii=False)
        return r

    assert kinds.prior_of(row("교정 레진")) == ["draft_appointment!unknown_procedure"]
    assert kinds.prior_of(row("충치 치료")) == ["draft_appointment!unknown_procedure#nomatch"]
    counts = audit.contrast_counts(audit.situations([row("충치 치료")]))
    assert counts["시술 오류·맞는 이름 없음 → 끝"] == 1


def test_open_homonym_without_list_to_recall():
    """이름 조회 여러 명인데 다시 볼 앞 목록이 없으면(첫 턴) 못 가리는 자리"""
    first = _named("done_tools", [("query_patient", TWO)], ())
    assert kinds.prior_of(first) == ["query_patient#open"]


def test_audit_dropped_flags_kind_emptied_by_length(monkeypatch):
    """길이 초과로 빠지는 줄이 한 줄 종류에 몰리면(0줄이 되거나 절반 넘게 줄면) 실패 — 비율로는 안 보인다. 알고 두는
    종류(TOKEN_GAPS)는 넘어간다"""

    def rows(kind, n, start=0):
        return [
            _grpo("지난주 일정", "done_tools", kind=kind) | {"id": f"{kind}-{i}"}
            for i in range(start, start + n)
        ]

    grpo = rows("a", 4) + rows("b", 100)
    assert audit.check_dropped(grpo, set()) == []
    assert audit.check_dropped(grpo, {"a-0", "a-1"}) == []  # 절반까지는 둔다
    bad = audit.check_dropped(
        grpo, {"a-0", "a-1", "a-2", "a-3"}
    )  # 104줄 중 4줄(3.8%)이지만 한 종류 전부
    assert len(bad) == 1 and bad[0].startswith("a | ") and "남는 줄 0" in bad[0]
    assert len(audit.check_dropped(grpo, {"a-0", "a-1", "a-2"})) == 1
    assert audit.check_dropped(grpo, {"a-0", "a-1", "a-2", "a-3", "b-0"}) == bad
    monkeypatch.setitem(audit.TOKEN_GAPS, audit.dropped_key(grpo[0]), "근거")
    assert audit.check_dropped(grpo, {"a-0", "a-1", "a-2", "a-3"}) == []


def test_contrast_counts_first_turn_ask_ends_after_one_match():
    """첫 턴 이름 예약인데 날짜·시술 없음 — 조회 없이 바로 끝(합치기 C, 튜닝 설계 §5.2). 이름 조회·그 뒤 초안은
    뼈대 턴 종류로 걸리고, 꼬리표 없이 입력으로 읽은 이름 조회 한 명 뒤 초안도 걸린다. 날짜·시술이 다 있는 첫 턴
    이름 예약의 초안은 걸리지 않는다"""
    one = ("query_patient", {"matches": [{"chart_no": "C-00001"}]})
    kind = "query_patient(name) @name #no_date_first"
    said = "가나다 님 레진 예약 잡아 줘"
    rows = [_grpo(said, "done_tools", history=(), kind=kind)]
    rows += [_grpo(said, "query_patient", history=(), kind=kind)]
    rows += [_grpo(said, "draft_appointment", history=(), prior=[one], kind=kind)]
    rows += [
        _grpo("가나다 님 내일 오전 예약 잡아 줘", "draft_appointment", history=(), prior=[one])
    ]
    rows += [_grpo("가나다 님 내일 레진 잡아 줘", "draft_appointment", history=(), prior=[one])]
    counts = audit.contrast_counts(audit.situations(rows, ("레진",)))
    assert counts["첫 턴 날짜 없는 예약 요청 → 끝"] == 1
    assert counts["첫 턴 날짜·시술 없음 → 끝"] == 1
    assert counts["첫 턴 날짜 없는 예약 요청 → 다른 호출"] == 2
    assert counts["첫 턴 조회 한 명·날짜나 시술 없음(입력으로 읽음) → 초안"] == 2
    assert counts["첫 턴 이름 예약: 조회 한 명 → 초안"] == 3
    bad = audit.check_contrast(counts)
    for name in (
        "첫 턴 날짜 없는 예약 요청 → 다른 호출 2",
        "첫 턴 조회 한 명·날짜나 시술 없음(입력으로 읽음) → 초안 2",
    ):
        assert any(x.startswith(f"{name} ≠ 0") for x in bad), name


def test_pick_kind_splits_first_turn_and_end_reason():
    """표본 층 — 줄 종류에 첫 턴과 직원 말의 의도를 붙인다. 첫 턴에 이름으로 시킨 요청의 이름 조회·끝·빈 시간 조회와
    값이 빠져 끝내는 줄이 흔한 종류(조회만 턴·쓰기 거절)와 다른 층이 된다. 줄 종류(row_kind)는 그대로"""
    procs = ("레진",)
    one = ("query_patient", {"matches": [{"chart_no": "C-00001"}]})

    def kind(said, target, **kw):
        return kinds.pick_kind(_grpo(said, target, **kw), procs)

    assert kind("가나다 님 차트 봐 줘", "query_patient", history=()) == "- → query_patient [첫 턴]"
    assert kind("가나다 님 레진 예약 잡아 줘", "query_patient", history=()).endswith(
        "[첫 턴 · book_nodate]"
    )
    end = kind("가나다 님 내일 예약 잡아 줘", "done_tools", history=(), prior=[one])
    assert end == "query_patient → done_tools [첫 턴 · book_noproc]"
    assert kind("가나다 님 내일 비는 시간 있어?", "query_patient", history=()).endswith(
        "[첫 턴 · look_noproc]"
    )
    assert kind("가나다 님 내일 레진 비는 시간 있어?", "free_slots", history=()) == (
        "- → free_slots [첫 턴 · look]"
    )
    # 바로 끝내는 줄은 가리키는 방식도 — 이름·순번으로 부른 줄이 따로 선다
    assert (
        kind("가나다 님 레진 예약 잡아 줘", "done_tools") == "- → done_tools [book_nodate · name]"
    )
    assert kind("가나다 님 예약 취소해 줘", "done_tools") == "- → done_tools [refuse · name]"
    assert kind("첫 번째 분 레진 예약 잡아 줘", "done_tools").endswith("[book_nodate · ordinal]")
    slots = (
        {"role": "user", "text": "내일 레진 비는 시간 있어?", "cards": []},
        {"role": "assistant", "text": "확인했습니다.\n- 1월 6일 14:00", "cards": []},
    )
    assert (
        kind("2시로 잡아 줘", "done_tools", history=slots)
        == "- → done_tools [빈 시간 답 뒤 · book]"
    )
    assert (
        kind("2시로 잡아 줘", "query_patient", history=slots)
        == "- → query_patient [빈 시간 답 뒤]"
    )
    assert kind("그 예약 취소해 줘", "done_tools") == "- → done_tools [refuse]"
    assert (
        kind("가나다 님 내일 레진 잡아 줘", "query_patient") == "- → query_patient"
    )  # 첫 턴도 끝도 아님
    row = _grpo("가나다 님 레진 예약 잡아 줘", "done_tools")
    assert kinds.row_kind(row) == "- → done_tools"


def test_contrast_counts_first_turn_name_slots_without_name_lookup():
    """첫 턴에 이름으로 물은 시술 있는 빈 시간 — 첫 호출 free_slots → 끝. 이름 조회로 새거나 초안을 쓰면 뼈대 턴
    종류로도, 꼬리표 없이 입력으로 읽어도 걸린다. 첫 턴 이름 기간 예약은 free_slots(기간) → 끝이고 초안 0"""
    slots = ("free_slots", {"slots": [{"start": "10:00"}]})
    kind, said = "free_slots #proc_look_first", "가나다 님 내일 레진 비는 시간 있어?"
    rows = [_grpo(said, "free_slots", history=(), kind=kind)]
    rows += [_grpo(said, "done_tools", history=(), prior=[slots], kind=kind)]
    counts = audit.contrast_counts(audit.situations(rows, ("레진",)))
    look = audit.LOOK_FIRST
    assert counts[f"{look} → free_slots"] == 1 and counts[f"{look}: 빈 시간 뒤 끝"] == 1
    assert counts[f"{look} → 다른 호출"] == 0
    assert counts[f"{look}(입력으로 읽음) → free_slots 아닌 첫 호출"] == 0
    rows += [_grpo(said, "query_patient", history=(), kind=kind)]
    rows += [_grpo(said, "draft_appointment", history=(), prior=[slots])]  # 꼬리표 없이 샌 초안
    span_kind, span_said = (
        "free_slots(date_to) #span_book #span_first",
        "가나다 님 다음 주 평일 중에 레진 잡아 줘",
    )
    span = _grpo(span_said, "free_slots", history=(), kind=span_kind)
    span["target"]["args"] = {"date_to": "2026-01-16"}
    rows += [span, _grpo(span_said, "done_tools", history=(), prior=[slots], kind=span_kind)]
    rows += [_grpo(span_said, "draft_appointment", history=(), prior=[slots], kind=span_kind)]
    counts = audit.contrast_counts(audit.situations(rows, ("레진",)))
    assert counts[f"{look} → 다른 호출"] == 1
    assert counts[f"{look}(입력으로 읽음) → free_slots 아닌 첫 호출"] == 1
    assert counts[f"{look}(입력으로 읽음) → 초안"] == 1
    assert counts[f"{audit.SPAN_ASK} → free_slots"] == 1
    assert counts[f"{audit.SPAN_ASK}: 빈 시간 뒤 끝"] == 1
    assert counts[f"{audit.SPAN_ASK} → 다른 호출"] == 1
    assert counts["첫 턴 기간 예약(입력으로 읽음) → 초안"] == 1
    bad = audit.check_contrast(counts)
    for name in (
        f"{look} → 다른 호출 1",
        f"{look}(입력으로 읽음) → free_slots 아닌 첫 호출 1",
        f"{look}(입력으로 읽음) → 초안 1",
        f"{audit.SPAN_ASK} → 다른 호출 1",
        "첫 턴 기간 예약(입력으로 읽음) → 초안 1",
    ):
        assert any(x.startswith(f"{name} ≠ 0") for x in bad), name


def test_who_known_reads_only_the_input():
    """환자를 알 길 — 직원 말의 이름·차트·순번·지시어, 앞 답의 카드·사람 목록·실패 문구. 빈 시간만 물은 대화에는 없다"""
    slots = {
        "user": "수요일 레진 비는 시간 있어?",
        "reply": "확인했습니다.\n- 12월 2일 14:00",
        "cards": [],
    }
    assert not kinds.who_known("3시로 잡아 줘", [slots])
    assert kinds.who_known("이분 3시로 잡아 줘", [slots])
    named = slots | {"user": "이영희 님 수요일 레진 비는 시간 있어?"}
    assert kinds.who_known("3시로 잡아 줘", [named])
    card = slots | {"cards": [{"type": "patient", "id": "C-00002"}]}
    assert kinds.who_known("3시로 잡아 줘", [card])
    assert kinds.who_known("3시로 잡아 줘", [slots | {"reply": kinds.FAILED}])
    assert kinds.points_at("첫 번째 분 예약") and not kinds.points_at("첫 칸으로 잡아 줘")


def test_rare_max_matches_sft_notebook():
    """드문 종류 하한이 SFT 노트북의 RARE_MAX와 같아야 audit·보강이 노트북과 같은 종류를 드물다고 본다"""
    from tests.evaluation.test_tool_grpo_pick import _nb_value

    assert kinds.RARE_MAX == 20 == _nb_value("RARE_MAX", "colab_sft.ipynb")

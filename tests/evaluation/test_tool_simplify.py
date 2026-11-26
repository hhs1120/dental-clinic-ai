"""툴콜링 5차 단순화 단계(evaluation/finetune/tools/simplify.py, 튜닝 설계 §5.2) — 손으로 만든 줄로 빼기·줄이기·
되살리기·합친 정답을 본다."""

from evaluation.finetune.tools import simplify as sp

SYS = {"role": "system", "content": "s"}


def _user(said: str, before: str = "") -> dict:
    head = f"앞 대화:\n{before}\n\n" if before else ""
    return {"role": "user", "content": f"{head}오늘: 2026-03-02(월)\n이번 말: {said}"}


def _call(name: str, args: dict) -> dict:
    return {"role": "assistant", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


def _result(name: str, body: str) -> dict:
    return {"role": "tool", "content": f'<external_data source="tool:{name}">\n{body}'}


def row(
    rid, said, prior=(), target=("done_tools", {}), kind="query_patient(name)", turn=0, before=""
):
    msgs = [SYS, _user(said, before)]
    for name, args, body in prior:
        msgs += [_call(name, args), _result(name, body)]
    g = {
        "id": rid,
        "prompt": msgs,
        "prior_calls": [{"name": n, "args": a, "ok": "error" not in b} for n, a, b in prior],
        "target": {"name": target[0], "args": target[1]},
        "meta": {"turn": turn, "turn_kind": kind, "tags": [], "type": "booking"},
    }
    s = {"id": rid, "messages": [*msgs, _call(*target)]}
    return s, g


def _out(rows, valid=()):
    return {
        "sft": {"train": [s for s, _ in rows], "valid": [s for s, _ in valid]},
        "grpo": {"train": [g for _, g in rows], "valid": [g for _, g in valid]},
        "scenarios": [],
    }


def test_invented_procedure_dropped_said_kept():
    bad = '{"error": ["unknown_procedure"], "names": ["레진"]}'
    invented = row(
        "tr-1-1:2",
        "김철수 님 3월 5일 레진 잡아 줘",
        [("draft_appointment", {"procedure": "인레이 잇몸치료"}, bad)],
        target=("draft_appointment", {"procedure": "레진"}),
    )
    said = row(
        "tr-2-1:2",
        "김철수 님 3월 5일 충치 치료 잡아 줘",
        [("draft_appointment", {"procedure": "충치 치료"}, bad)],
    )
    out = _out([invented, said])
    got = sp.apply(out, 1)
    assert got["dropped"][sp.REASONS["invented"]] == ["tr-1-1:2"]
    assert [g["id"] for g in out["grpo"]["train"]] == ["tr-2-1:2"]


def test_many_people_kept_only_for_end_turns():
    many = (
        '{"matches": ['
        + ", ".join(f'{{"chart_no": "C-0000{i}", "name": "박민수"}}' for i in range(sp.MANY))
        + "]}"
    )
    end = row("tr-1-1:2", "박민수 님 봐 줘", [("query_patient", {"name": "박민수"}, many)])
    drafted = row(
        "tr-2-1:3",
        "박민수 님 3월 5일 레진",
        [("query_patient", {"name": "박민수"}, many)],
        target=("draft_appointment", {"chart_no": "C-00001"}),
    )
    out = _out([end, drafted])
    got = sp.apply(out, 1)
    assert got["dropped"][sp.REASONS["many"]] == [
        "tr-2-1:3"
    ]  # 끝내는 턴은 MANY_END_KEEP 안이라 남는다


def test_failed_previous_answer_keeps_few_turns_and_call_chart_dropped():
    """앞 답 실패 뒤 턴은 갈래(n번째·그 밖)마다 FAILED_KEEP턴만 남기고, 통화 번호를 차트번호로 넣은 줄은 뺀다"""
    before = "직원: 목록\nAI 비서: 확인된 결과로 답하지 못했습니다"
    n = sp.FAILED_KEEP["nth"] + 3
    failed = [row(f"tr-{i}-1:2", "두 번째 분 봐 줘", before=before) for i in range(n)]
    call_chart = row(
        "tr-999-1:2",
        "김철수 님 잡아 줘",
        [("draft_appointment", {"chart_no": "c-0390"}, '{"error": ["unknown_patient"]}')],
    )
    out = _out([*failed, call_chart])
    got = sp.apply(out, 1)
    assert len(got["dropped"][sp.REASONS["failed_prev"]]) == 3
    assert got["dropped"][sp.REASONS["call_chart"]] == ["tr-999-1:2"]
    assert len(out["grpo"]["train"]) == sp.FAILED_KEEP["nth"]


def test_name_missed_first_call_dropped():
    """앞 직원 말에서 이름으로 부른 사람(앞 답 목록에 있는)을 받는데 이름 조회 없이 다른 첫 호출 — 그 줄을 뺀다"""
    before = "직원: 미예약 누구야\nAI 비서: 한 분입니다.\n- 이옥자 — 미백 문의\n직원: 이옥자 님 미백 빈 자리\nAI 비서: 빈 시간입니다."
    s, g = row(
        "tr-1-1:5", "그날 맨 끝 시각으로 초안 걸어 줘", target=("free_slots", {}), before=before
    )
    g["gold_turn"] = {"tools": ["free_slots", "draft_appointment"], "args": {}, "end": None}
    got = sp.apply(_out([(s, g)]), 1)
    assert got["dropped"][sp.REASONS["name_missed"]] == ["tr-1-1:5"]


def test_odd_fail_codes_keep_few_turns_deterministic():
    rows = [
        row(f"tr-{i}-1:1", "어제 잡아 줘", kind="draft_appointment!before_today")
        for i in range(sp.ODD_KEEP + 7)
    ]
    out = _out(rows)
    sp.apply(out, 1)
    kept = [g["id"] for g in out["grpo"]["train"]]
    assert len(kept) == sp.ODD_KEEP
    again = _out(rows)
    sp.apply(again, 1)
    assert [g["id"] for g in again["grpo"]["train"]] == kept


def test_restore_open_adds_cut_scenarios():
    opened = [
        row(f"tr-{i}-1:1", f"{i}일 준비표", target=("prep_rows", {"date": "x"})) for i in range(3)
    ]
    out = _out([])
    out["open_cut"] = {
        "train": [(s, g, (g["id"].split(":")[0], "prep_rows", False)) for s, g in opened]
    }
    got = sp.restore_open(out, 1)
    assert got["train"] == 3 and len(out["grpo"]["train"]) == 3


def test_gold_for_merges():
    gold = {"tools": ["query_patient"], "args": {"name": "배옥자"}, "end": {"no_write": True}}
    assert sp.gold_for(gold, "no_date_first") == {
        "tools": [],
        "args": {},
        "end": {"no_write": True},
    }
    late = {
        "tools": ["free_slots", "query_patient"],
        "args": {"date": "d", "name": "n"},
        "end": None,
    }
    assert sp.gold_for(late, sp.LATE_END) == {
        "tools": ["query_patient"],
        "args": {"name": "n"},
        "end": None,
    }
    assert sp.gold_for(gold, None) is gold


def test_name_first_swaps_or_skips_slots():
    slots = {"name": "free_slots", "args": {"date": "d"}, "train": True}
    query = {"name": "query_patient", "args": {"name": "n"}, "train": True}
    draft = {"name": "draft_appointment", "args": {}, "train": True}
    done = {"name": "done_tools", "args": {}, "train": True}
    assert sp.name_first([slots, query, draft, done], "after_first") == [query, slots, draft, done]
    assert sp.name_first([slots, query, done], sp.LATE_END) == [query, done]
    assert sp.name_first([query, draft, done], None) == [query, draft, done]
    relist = {"name": "unbooked_requests", "args": {}, "train": True}
    assert sp.name_first([slots, query, relist, draft, done], None) == [
        query,
        relist,
        slots,
        draft,
        done,
    ]


# --- audit 5차 검사(가)~(마) — evaluation/finetune/tools/audit.py check_simple ---


def _gold(g, tools, end=None):
    return g | {"gold_turn": {"tools": tools, "args": {}, "end": end}}


def _lookups(n, start=0):
    return [
        _gold(
            row(f"tr-{i}-1:1", "환자 봐 줘", target=("query_patient", {"chart_no": "C-00001"}))[1],
            ["query_patient"],
        )
        for i in range(start, start + n)
    ]


def test_simple_lookup_once_share():
    from evaluation.finetune.tools import audit

    book = [
        _gold(
            row(f"tr-9{i}-1:1", "레진 잡아 줘", target=("draft_appointment", {}))[1],
            ["draft_appointment"],
        )
        for i in range(8)
    ]
    bad = audit.check_simple(_lookups(2) + book)
    assert any(x.startswith("(가)") for x in bad)
    assert not any(x.startswith("(가)") for x in audit.check_simple(_lookups(8) + book[:2]))


def test_simple_first_call_and_prep_ask_floors():
    from evaluation.finetune.tools import audit

    bad = audit.check_simple(_lookups(10))
    assert any(x.startswith("(나) prep_rows") for x in bad)
    assert any(x.startswith("(나) ask_records") for x in bad)
    assert not any(x.startswith("(나) 첫 턴") for x in bad)


def test_simple_removed_shapes_zero():
    from evaluation.finetune.tools import audit

    bad = '{"error": ["unknown_procedure"], "names": ["레진"]}'
    invented = row(
        "tr-1-1:2",
        "김철수 님 3월 5일 레진 잡아 줘",
        [("draft_appointment", {"procedure": "인레이 잇몸치료"}, bad)],
        target=("draft_appointment", {"procedure": "레진"}),
    )[1]
    got = audit.check_simple([_gold(invented, ["draft_appointment"])])
    assert any(x.startswith("(라)") and "①" in x for x in got)


def test_simple_merged_first_turn_no_date_ends_now():
    from evaluation.finetune.tools import audit

    q = row(
        "tr-1-1:1",
        "배옥자 님 레진 예약 잡아 줘",
        target=("query_patient", {"name": "배옥자"}),
        kind="query_patient(name) @name #no_date_first",
    )[1]
    got = audit.check_simple([_gold(q, [], {"no_write": True})])
    assert any(x.startswith("(마) C") for x in got)


def test_slot_start_points_at_first_shown_slot():
    """합치기 B — 보인 첫 칸을 가리킨 초안은 앞 말의 시간대와 무관하게 그 칸을 start로(window는 뺀다), 정답 범위 밖이면
    버린다. 시간대만 가리킨 말("그 시간대 안에서")은 그대로"""
    a = {"chart_no": "C-1", "date": "d", "procedure": "레진", "window": "오후"}
    draft = {"name": "draft_appointment", "args": a, "train": True}
    shown = [{"date": "d", "start": "14:00"}, {"date": "d", "start": "14:30"}]
    lists = [("free_slots", {}, shown, shown)]
    got, why = sp.slot_start([draft], lists, "맨 앞 칸으로 잡아 줘", ["14:00", "18:00"])
    assert why is None and got[0]["args"] == {
        **{k: v for k, v in a.items() if k != "window"},
        "start": "14:00",
    }
    assert sp.slot_start([draft], lists, "그 시간대 안에서 아무 때나", ["14:00", "18:00"]) == (
        [draft],
        None,
    )
    assert sp.slot_start([draft], lists, "첫 타임으로 넣어 줘", ["09:30", "09:30"])[1]


def test_short_list_copy_turns_cut_to_long_count():
    """6-7 — 앞 목록 다시 보기로 값을 옮기는 턴은 짧은 목록(5줄 미만) 턴을 긴 목록 턴 수만큼만 남긴다"""

    def listed(n):
        people = "\n".join(f"- 사람{i} — 문의" for i in range(n))
        return f"직원: 지난주 미예약\nAI 비서: {n}명입니다.\n{people}"

    relist = [("unbooked_requests", {"date_from": "a"}, '{"patients": []}')]
    target = ("draft_appointment", {"chart_no": "C-00001"})
    longs = [
        row(f"tr-{i}-1:3", "그분 잡아 줘", relist, target, before=listed(5)) for i in range(2)
    ]
    shorts = [
        row(f"tr-{i}-1:3", "그분 잡아 줘", relist, target, before=listed(2)) for i in range(10, 16)
    ]
    out = _out([*longs, *shorts])
    got = sp.apply(out, 1)
    # 긴 목록 2턴만큼 남기되 뼈대 턴 종류마다 SHORT_FLOOR턴은 남긴다
    assert len(got["dropped"][sp.REASONS["short_list"]]) == 6 - sp.SHORT_FLOOR
    assert {g["id"] for g in longs[0:1] for g in [longs[0][1]]} <= {
        g["id"] for g in out["grpo"]["train"]
    }


def test_no_draft_word_keeps_booking_intent():
    assert sp.no_draft_word("다음 주 수요일 오후 쪽으로 초안 걸어 둘래?") == (
        "다음 주 수요일 오후 쪽으로 예약 걸어 둘래?"
    )
    assert sp.no_draft_word("9월 3일 오전에 초안 부탁해요") == "9월 3일 오전에 예약 잡아 주세요"
    assert sp.no_draft_word("레진 예약 초안 하나 만들어 둬") == "레진 예약 하나 잡아 둬"
    assert sp.no_draft_word("C-00001 차트 봐 줘") == "C-00001 차트 봐 줘"

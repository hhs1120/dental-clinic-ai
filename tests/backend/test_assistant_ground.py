"""예약 초안 근거 판정(backend/assistant_ground.py) — 차트번호는 근거가 없으면 막고, 시각은 근거가 없으면 버린다.
근거는 그 턴 도구 단계가 실제로 본 것(입력 글·앞 대화 카드가 가리키는 환자·이번 턴 앞 조회 결과)뿐이다."""

import pytest

from backend import assistant_ground as g


def step(tool, args, result, is_error=False, hook_status="pass"):
    return {
        "tool": tool,
        "args": args,
        "result": result,
        "is_error": int(is_error),
        "hook_status": hook_status,
    }


def by_name(name, *charts):
    return step(
        "query_patient",
        {"chart_no": None, "name": name},
        {"matches": [{"chart_no": c, "name": name} for c in charts]},
    )


TEXT = "오늘: 2026-12-01(화)\n이번 말: 김지훈 수요일 오후 레진 잡아 줘"


def blocked(chart, text=TEXT, cards=(), prior=()):
    return g.chart_block(chart, text, set(cards), list(prior)) is not None


def test_chart_in_this_utterance():
    assert not blocked("C-00002", "이번 말: C-00002 수요일 레진")


def test_chart_in_previous_reply_text_or_patient_card():
    prev = "앞 대화:\nAI 비서: 이영희(C-00002) 님입니다\n\n이번 말: 그분 수요일 레진"
    assert not blocked("C-00002", prev)
    assert not blocked("C-00002", cards={"C-00002"})


def test_chart_of_previous_call_card():
    """앞 목록의 통화 카드가 그 환자를 가리킴(A dev as-004 모양) — 이름 조회가 여러 명이어도 통과"""
    prior = [by_name("류도현", "C-00690", "C-00100", "C-00200", "C-00300")]
    assert not blocked("C-00690", cards={"C-00690"}, prior=prior)


def test_single_name_lookup():
    assert not blocked("C-02304", prior=[by_name("김지훈", "C-02304")])


def test_homonym_guess_is_blocked():
    """이름 조회 2명 중 하나, 다른 근거 없음(as-191) — 이유에 후보 수"""
    prior = [by_name("김지훈", "C-01000", "C-02304")]
    why = g.chart_block("C-02304", TEXT, set(), prior)
    assert why and "C-02304" in why and "2명" in why


def test_homonym_with_this_turn_list():
    """이름 조회 2명 + 이번 턴 find_calls 결과에 그중 한 명(as-152 맞힌 뽑기)"""
    calls = step(
        "find_calls",
        {"date_from": "2026-11-01", "date_to": "2026-11-30", "chart_no": None},
        {"calls": [{"call_uid": "c-1", "chart_no": "C-01391"}]},
    )
    prior = [by_name("김예원", "C-01391", "C-00315"), calls]
    assert not blocked("C-01391", prior=prior)
    assert blocked("C-00315", prior=prior)


def test_homonym_with_chartless_previous_call():
    """앞 목록의 그 이름 통화는 차트 없음(as-191·193) — 카드가 아무 차트도 가리키지 않는다"""
    prev = '앞 대화:\nAI 비서: 김지훈 통화\n카드: [{"type": "call", "id": "c-0737"}]\n\n' + TEXT
    assert blocked("C-02304", prev, prior=[by_name("김지훈", "C-01000", "C-02304")])


def test_chart_nowhere():
    """통화 id c-0737을 바꿔 쓴 C-00737(as-192)"""
    assert blocked("C-00737", 'AI 비서: 목록\n카드: [{"type": "call", "id": "c-0737"}]')


def test_zero_match_lookup():
    assert blocked("C-02304", prior=[by_name("김지훈")])


@pytest.mark.parametrize(
    "bad",
    [
        step("find_calls", {"chart_no": None}, {"calls": [{"chart_no": "C-02304"}]}, True),
        step("find_calls", {"chart_no": None}, "막힘: C-02304", True, "blocked"),
        step("find_calls", {"chart_no": None}, {"error": ["x"], "chart_no": "C-02304"}),
    ],
    ids=["exception", "blocked", "error_result"],
)
def test_failed_lookup_is_not_evidence(bad):
    assert blocked("C-02304", prior=[bad])


def test_own_argument_lookup_is_not_evidence():
    """짐작한 차트를 인자로 넣은 조회의 결과에는 그 차트가 늘 나온다 — 근거가 아니다(리뷰 M1)"""
    prior = [
        step(
            "query_patient",
            {"chart_no": "C-00737", "name": None},
            {"matches": [{"chart_no": "C-00737", "name": "김지훈"}]},
        ),
        step("find_calls", {"chart_no": "C-00737"}, {"calls": [{"chart_no": "C-00737"}]}),
    ]
    assert blocked("C-00737", prior=prior)
    assert not blocked("C-00737", "이번 말: C-00737 레진", prior=prior)  # 입력에 있으면 그대로


def test_ask_records_result_is_not_evidence():
    """ask_records 결과({queued: 모델이 쓴 질문})는 모델이 쓴 글이다"""
    prior = [step("ask_records", {"question": "C-02304 주의사항"}, {"queued": "C-02304"})]
    assert blocked("C-02304", prior=prior)


def test_call_id_in_chart_slot_passes():
    """통화 id를 차트 자리에(as-145 hc-0237) — 글자가 입력에 있어 통과, 도구가 unknown_patient"""
    assert not blocked("hc-0237", '카드: [{"type": "call", "id": "hc-0237"}]')


def test_chart_needs_whole_token():
    assert blocked("C-0000", "이번 말: C-00001 레진")
    assert not blocked("C-00001", "이번 말: 김철수(C-00001)님 레진")


def test_homonym_with_clue_is_blocked():
    """이름 조회 여러 명 + 직원 말의 단서(어린이)로 고른 초안 — 다른 근거가 없으면 막혀 되묻는다(리뷰 M3)"""
    prior = [by_name("류도현", "C-00690", "C-00100")]
    assert blocked("C-00690", "이번 말: 류도현 어린이 수요일 레진", prior=prior)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("3시", {(3, 0)}),
        ("오후 3시 반", {(3, 30)}),
        ("11시 20분", {(11, 20)}),
        ("15:30", {(3, 30)}),
        ("12시", {(0, 0)}),
        ("세 시", {(3, 0)}),
        ("열한 시 반", {(11, 30)}),
        ("두 시에", {(2, 0)}),
        ("2시간", set()),
        ("9일", set()),
        ("3주 뒤", set()),
        ("2026-11-25 13:45:00", set()),
        ("필요한 시술", set()),
        ("두 시술 다", set()),
        ("세 시간", set()),
    ],
)
def test_times(text, want):
    assert g.times(text) == want


SLOTS = step(
    "free_slots",
    {"date": "2026-12-02", "procedure": "레진"},
    {"date": "2026-12-02", "closed": False, "slots": [{"start": "16:30", "free_chairs": 1}]},
)


@pytest.mark.parametrize(
    ("start", "text", "prior", "grounded"),
    [
        ("09:00", "이번 말: 아침 첫 시간으로", [], False),
        ("09:00", "이번 말: 9시로", [], True),
        ("15:00", "이번 말: 3시", [], True),
        ("15:00", "앞 대화:\nAI 비서: 15:00이 비어 있습니다\n\n이번 말: 그걸로", [], True),
        ("16:30", "이번 말: 제일 늦은 시간", [SLOTS], True),
        ("16:30", "이번 말: 제일 늦은 시간", [], False),
        ("16:00", "이번 말: 제일 늦은 시간", [SLOTS], False),
        ("15:00", "이번 말: 세 시", [], True),
    ],
)
def test_start_grounded(start, text, prior, grounded):
    assert g.start_grounded(start, text, prior) is grounded


def test_failed_free_slots_is_not_evidence():
    bad = {**SLOTS, "is_error": 1}
    assert not g.start_grounded("16:30", "이번 말: 늦게", [bad])

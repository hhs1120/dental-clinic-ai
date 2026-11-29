"""GRPO 문제 묶음(evaluation/finetune/tools/grpo_pool.py) — 시각 읽기·dev2 구절·C 말투 검사·"첫 시간" must·파일 나눠 쓰기"""

import json

from evaluation.assistant import load_scenarios
from evaluation.finetune.tools import grpo_pick as gp
from evaluation.finetune.tools import grpo_pool as gpool


def test_reading_same_meaning_same_reading():
    assert gpool.reading("오전 쪽으로 잡아 줘") == gpool.reading("아침에 제일 이른 자리로")
    assert gpool.reading("3시로 넣어 줘") == gpool.reading("세 시로 넣어 줘")
    assert gpool.reading("3시로") != gpool.reading("4시로")
    assert gpool.reading("오후로") != gpool.reading("오전으로")
    assert gpool.reading("그날 제일 늦게") != gpool.reading("그날 아무 때나")
    assert gpool.reading("3시 이후로") != gpool.reading("3시로")
    assert gpool.reading("2시간쯤 걸려?") == gpool.reading(
        "얼마나 걸려?"
    )  # 시간 길이는 시각이 아님


def test_dev2_phrases_strip_names_dates_procedures():
    texts = ["김민수 님 다음 주 화요일 레진 예약 원장님께서 꼭 보자고 하셨거든, 잡아 줘"]
    got = gpool.dev2_phrases(texts, ("레진",))
    assert "원장님께서꼭보자고하셨거든" in "".join(got)
    assert not any("김민수" in p or "레진" in p or "화요일" in p for p in got)
    assert gpool.has_phrase("아 그리고 예약 원장님께서 꼭 보자고 하셨거든요", got)  # 조각째
    assert not gpool.has_phrase("잡아 줘", got)


def _job(seeds):
    return {"user": json.dumps({"turns": [{"seed": s} for s in seeds]}, ensure_ascii=False)}


def test_c_checker_rejects_time_mismatch_dev2_like_and_phrase():
    extra = gpool.c_checker(["이분 다음 주 목요일 오후로 넣어 줘"], {"손님기다리시는중이라"})
    job = _job(["오전 쪽으로 예약 잡아 줘"])
    assert extra(job, {"turns": [{"user": "아침 일찍 비는 자리로 넣어 줘"}]}) == []
    assert "시각 읽기" in extra(job, {"turns": [{"user": "오후 3시로 넣어 줘"}]})[0]
    assert (
        "dev2 구절"
        in extra(job, {"turns": [{"user": "손님 기다리시는 중이라 오전에 넣어 줘"}]})[0]
    )
    job2 = _job(["이분 다음 주 목요일 오후로 넣어 줘"])
    assert "닮음" in extra(job2, {"turns": [{"user": "이분 다음 주 목요일 오후로 넣어 줘요"}]})[0]


def test_first_must_drops_am_keep_and_adds_note():
    got = {
        "plan": [
            None,
            None,
            {"calls": [{"tool": "query_patient"}, {"draft": {}, "when": ["am", "earliest"]}]},
        ],
        "must": [{"date_words": ["5월 3일"], "who": "김", "keep": ["오전"]}],
    }
    assert gpool._first_ok(got)
    m = gpool._first_must(got)["must"][0]
    assert "keep" not in m and m["note"] == gpool.FIRST_NOTE and m["who"] == "김"


def test_prompt_addendum_and_note_have_no_dev2_phrase():
    """지시 덧붙임·note는 dev2를 보지 않고 썼다 — dev2 구절을 담지 않는다(지시의 예시는 말투 작성 모델이 베낀다)"""
    dev2 = [t["user"] for s in load_scenarios("dev2") for t in s["turns"]]
    phrases = gpool.dev2_phrases(dev2)
    assert not gpool.has_phrase(gpool.PROMPT_MORE.read_text(encoding="utf-8"), phrases)
    assert not gpool.has_phrase(gpool.FIRST_NOTE, phrases)


def _r(i, src="tr"):
    return {"id": f"{src}-{i:03d}-3:1", "x": i}


def test_write_part_c_keeps_part_a_rows(tmp_path, monkeypatch):
    """2부는 1부 파일의 줄을 그대로 두고 C 줄만 바꿔 붙인다 — 2부를 다시 돌려도 같다"""
    for name in ("POOL", "HOLD", "PICKLIST"):
        monkeypatch.setattr(gpool, name, tmp_path / f"{name}.jsonl")
    a = {"pool": [_r(1)], "hold": [_r(2)], "pick": [_r(1)]}
    gpool.write_part("a", a, train_pick=[_r(9, "tq")], hold_train=[_r(8, "tq")])
    first = gpool.PICKLIST.read_text(encoding="utf-8")
    c = {"pool": [_r(5, "gr")], "hold": [_r(6, "gr")], "pick": [_r(5, "gr")]}
    gpool.write_part("c", c, train_pick=[], hold_train=[])
    gpool.write_part("c", c, train_pick=[], hold_train=[])
    got = gpool.PICKLIST.read_text(encoding="utf-8")
    assert got.startswith(first) and [r["id"] for r in gp._read(gpool.PICKLIST)] == [
        "tq-009-3:1",
        "tr-001-3:1",
        "gr-005-3:1",
    ]
    assert [r["id"] for r in gp._read(gpool.HOLD)] == ["tr-002-3:1", "tq-008-3:1", "gr-006-3:1"]


def test_overlap_problems():
    row = {
        "id": "tr-001-3:1",
        "prompt": [{}, {"content": "앞\n이번 말: 잡아 줘"}],
        "meta": {"turn": 0},
    }
    assert gpool.overlap_problems([row], {"tr-001-3:1"}, {}) == ["id 겹침 tr-001-3:1"]
    assert gpool.overlap_problems([row], set(), {"tr-001": {"잡아 줘"}}) == ["같은 말 tr-001-3:1"]
    assert gpool.overlap_problems([row], set(), {"tr-001": {"넣어 줘"}}) == []


def test_slots_use_existing_generators_and_about_200():
    from evaluation.finetune.tools import skeletons as sks

    gens = {g for _t, gs in sks.FIX_GENS for g in gs} | set(sks.FIX_SLOTS)
    assert all(f.split("#")[0] in gens for _t, f in gpool.SLOTS)
    assert 190 <= sum(gpool.SLOTS.values()) <= 220


def test_audit_sft_of_matches_examples_rows():
    """audit --grpo가 GRPO 줄로 다시 만든 SFT 줄이 examples._rows의 SFT 줄과 같다"""
    from evaluation.finetune.tools import audit
    from evaluation.finetune.tools import examples as ex

    x = {
        "system": "지침",
        "messages": [{"role": "user", "content": "이번 말: 김 님 봐 줘"}],
        "tools": [{"name": "query_patient", "description": "환자", "input_schema": {}}],
        "target": {"name": "query_patient", "args": {"name": "김"}},
        "prior_calls": [],
    }
    sft, grpo = ex._rows(x, "tr-001-3:1", {"tools": ["query_patient"]})
    assert audit.sft_of(grpo) == sft


def test_drop_ambiguous_rows_that_read_as_write_requests():
    def g(i, said, tools):
        return {
            "id": f"tr-00{i}-3:1",
            "prompt": [{}, {"content": f"이번 말: {said}"}],
            "gold_turn": {"tools": tools},
        }

    out = {
        "grpo": {
            "train": [
                g(1, "그분 수납 취소해 줘", ["query_patient"]),
                g(2, "그분 차트 봐 줘", ["query_patient"]),
            ],
            "valid": [g(3, "예약 취소해 줘", [])],
        },
        "sft": {"train": ["a", "b"], "valid": ["c"]},
    }
    assert gpool.drop_ambiguous(out) == ["tr-001-3:1"]
    assert out["sft"] == {"train": ["b"], "valid": ["c"]}

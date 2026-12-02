"""툴콜링 학습 예(evaluation/finetune/tools/examples.py, 튜닝 설계 §5.2·§6.2) — 손으로 만든 source(emr_bridge
테스트)에 뼈대와 말투 캐시를 손으로 만들어 SFT·GRPO 줄과 train 정답을 만든다."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import json
import re
import sqlite3
from collections import Counter
from types import SimpleNamespace

import pytest

from evaluation.assistant_scenarios import NO_WRITE, C, D, S, U, build
from evaluation.assistant_score import REWARD_ARGS, REWARD_TOOL, score_step
from evaluation.finetune.tools import examples as ex
from evaluation.finetune.tools import phrasing as ph
from generator.verify.assistant_scenarios import check_assistant_train_isolation
from tests.backend.test_emr_bridge import CLINIC, WED, conn, src

THU = "2026-12-03"  # 휴진(목)


REAL_DROP = ex.drop_shared_valid


@pytest.fixture(autouse=True)
def _keep_shared_valid(monkeypatch):
    """손으로 만든 뼈대는 문장이 같아 valid가 다 빠진다 — 같은 말 빼기는 test_drop_shared_valid에서만 본다"""
    monkeypatch.setattr(ex, "drop_shared_valid", lambda out, *tiers: 0)
    # 회복 예 더 고르기는 test_more_recover_keeps_earlier_rows에서만(작은 뼈대 묶음에서는 전부 뽑힌다)
    monkeypatch.setattr(ex, "RECOVER_MORE", 0)
    # 손으로 만든 source의 차트번호(C-00001…)가 실제 떼어 둔 환자 목록과 겹쳐도 테스트가 흔들리지 않게
    none = {k: set() for k in ("patient", "day", "month", "reserved", "reserved_more")}
    monkeypatch.setattr(ex.sks, "taken_keys", lambda: none)


LOOK = U("C-00002 환자 봐 줘", C("query_patient", chart_no="C-00002"))
KINDS = {  # 유형 → (턴, must, 변형마다 (user, reply) 턴)
    "lookup": (
        [U("C-00001 환자 봐 줘", C("query_patient", chart_no="C-00001"))],
        [{"who": "C-00001", "date_words": []}],
        [[("C-00001 차트 좀 열어 줘", "김철수 님입니다.")]],
    ),
    "booking": (
        [LOOK, U("이영희 수요일 오후 레진 잡아 줘", D("C-00002", WED, "레진", "pm"))],
        [{"who": "C-00002", "date_words": []}, {"date_words": ["수요일"], "procedure": "레진"}],
        [
            [
                ("C-00002 정보 보여 줘", "이영희 님입니다."),
                ("수요일 오후에 레진으로 초안 부탁해", "이영희 님 초안을 만들었습니다."),
            ]
        ],
    ),
    "refuse": (
        [
            LOOK,
            U(
                "이영희 목요일 레진 넣어 줘",
                C("free_slots", date=THU, procedure="레진"),
                end=NO_WRITE,
            ),
        ],
        [{"who": "C-00002", "date_words": []}, {"date_words": ["목요일"], "procedure": "레진"}],
        [
            [
                ("C-00002 차트 확인해 줘", "이영희 님입니다."),
                ("목요일에 레진 예약 걸어 둘 수 있어?", "확인했습니다."),
            ]
        ],
    ),
    "delegate": (
        [U("보증 기간 몇 년이야?", C("ask_records"))],
        [{"date_words": []}],
        [[("임플란트 보증은 몇 년으로 안내해?", "기록 검색에 넘겼습니다.")]],
    ),
}
N = 12


def _sks(conn) -> list[dict]:
    out = []
    for i in range(N):
        type_ = list(KINDS)[i % len(KINDS)]
        turns, must, _ = KINDS[type_]
        plan = S("train", type_, *turns)
        [built] = build(conn, CLINIC, [plan])
        out.append(
            {
                "id": f"tr-{i + 1:03d}",
                "type": type_,
                "today": CLINIC.today.isoformat(),
                "plan": list(plan),
                "seeds": [t["user"] for t in turns],
                "must": must,
                "turns": built["turns"],
            }
        )
    return json.loads(json.dumps(out))  # skeletons.json과 같은 모양(튜플 → 목록)


def _cache(sks: list[dict], bad: str | None = None) -> list[dict]:
    """뼈대마다 변형 2개(같은 말 뒤에 "~"). bad 뼈대의 둘째 변형은 첫 턴 답에 결과 밖 숫자 — 답 검사에 걸린다"""
    rows = []
    for sk in sks:
        [base] = KINDS[sk["type"]][2]
        variants = []
        for v in range(2):
            turns = [{"user": u + "~" * v, "reply": r} for u, r in base]
            if sk["id"] == bad and v == 1:
                turns[0]["reply"] = "7명입니다."
            variants.append({"turns": turns})
        cards = [[{"chart_no": "C-00002", "name": "이영희"}] for _ in base]
        rows.append(
            {"item": sk["id"], "attempt": 1, "status": "ok", "output": {"variants": variants}}
            | {"cards": cards}
        )
    return rows


def _skeleton(row: dict) -> str:
    """줄 id = <시나리오 id tr-NNN-v>:<예 번호>"""
    return row["id"].split(":")[0].rsplit("-", 1)[0]


@pytest.fixture
def made(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "THIN_TYPES", ())  # 변형 줄이기는 따로(test_thin_easy_types)
    conn.commit()
    sks = _sks(conn)
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    cache = {e["item"]: e for e in _cache(sks, bad="tr-001")}
    return ex.build(sks, cache, seed=7, **kw)


def test_jobs_same_rows(conn, tmp_path, monkeypatch):
    """도구 실행·대본 잡기를 일꾼으로 나눠도(jobs 2) 차례로(jobs 1)와 같은 줄·차례·센 것 — 초안 결과의 created_at
    (실행 시각)만 다를 수 있다(workers)"""
    monkeypatch.setattr(ex, "THIN_TYPES", ())
    conn.commit()
    sks = _sks(conn)
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    cache = {e["item"]: e for e in _cache(sks, bad="tr-001")}
    one = ex.build(sks, cache, seed=7, **kw)
    two = ex.build(sks, cache, seed=7, jobs=2, **kw)

    def text(rows):
        return re.sub(r'created_at\\?": ?\\?"[^"\\]*', "", json.dumps(rows, ensure_ascii=False))

    for kind in ("sft", "grpo"):
        for side in ("train", "valid"):
            assert one[kind][side] and text(one[kind][side]) == text(two[kind][side])
    assert one["scenarios"] == two["scenarios"]
    assert list(one["dropped"].items()) == list(two["dropped"].items())
    assert json.dumps(one["coverage"], default=dict) == json.dumps(two["coverage"], default=dict)


def test_valid_split_by_skeleton(made):
    """같은 뼈대의 변형은 모두 한쪽 — valid는 뼈대 VALID_SHARE(최소 1개)"""
    side = {}
    for name in ("train", "valid"):
        for row in made["sft"][name]:
            assert side.setdefault(_skeleton(row), name) == name
    assert "valid" in side.values() and "train" in side.values()
    assert sum(v == "valid" for v in side.values()) == max(1, round(N * ex.VALID_SHARE))


def test_scenarios_and_drops(made):
    """답 검사에 걸린 변형(tr-001 둘째)은 버리고 센다. 시나리오 id는 tr-NNN-v, 턴 gold는 뼈대 그대로"""
    ids = [s["id"] for s in made["scenarios"]]
    assert "tr-001-2" not in ids and "tr-001-1" in ids and "tr-012-2" in ids
    assert len(ids) == 2 * N - 1
    assert sum(made["dropped"].values()) == 1
    sc = next(s for s in made["scenarios"] if s["id"] == "tr-002-2")
    assert sc["split"] == "train" and sc["today"] == CLINIC.today.isoformat()
    assert sc["turns"][1]["user"] == "수요일 오후에 레진으로 초안 부탁해~"
    assert sc["turns"][1]["gold"]["tools"] == ["draft_appointment"]


def test_sft_rows_exclude_untrained(made):
    """회복 예(뼈대 하나 이상)의 틀린 호출은 SFT 목표에 없다 — 앞 호출로만 들어간다"""
    rows = made["sft"]["train"] + made["sft"]["valid"]
    targets = [r["messages"][-1]["tool_calls"][0]["function"] for r in rows]
    names = {"레진", "스케일링", "상담", "임플란트 1차", "불소도포"}
    wrong = {
        tc["function"]["arguments"]["procedure"]
        for r in rows
        for m in r["messages"][:-1]
        if m["role"] == "assistant"
        for tc in m.get("tool_calls") or []
        if tc["function"]["arguments"].get("procedure")
    } - {t["arguments"].get("procedure") for t in targets}
    assert not [t for t in targets if t["arguments"].get("procedure") in wrong]
    assert made["recovered"] >= 1
    seen = wrong - names
    assert seen  # 틀린 호출은 입력 쪽에만
    assert all(r["messages"][-1]["role"] == "assistant" for r in rows)
    assert {t["name"] for t in targets} >= {"done_tools", "ask_records", "draft_appointment"}


def test_reply_cards_in_history(made):
    """둘째 턴 입력의 앞 대화에 첫 턴 답과 환자 카드(결과 안 대상만)"""
    row = next(
        r
        for r in made["sft"]["train"] + made["sft"]["valid"]
        if _skeleton(r) == "tr-002" and "초안 부탁해" in r["messages"][1]["content"]
    )
    user = row["messages"][1]["content"]
    assert 'AI 비서: 이영희 님입니다.\n카드: [{"type": "patient", "id": "C-00002"}]' in user


def test_grpo_row_reward_of_target_is_max(made):
    """GRPO 줄마다 목표 호출(같은 순서의 SFT 줄 마지막 메시지)의 score_step이 최고 보상"""
    for name in ("train", "valid"):
        assert len(made["grpo"][name]) == len(made["sft"][name])
        for g, s in zip(made["grpo"][name], made["sft"][name], strict=True):
            assert g["prompt"] == s["messages"][:-1] and g["tools"] == s["tools"]
            fn = s["messages"][-1]["tool_calls"][0]["function"]
            call = {"name": fn["name"], "args": fn["arguments"]}
            got = score_step(g["gold_turn"], g["prior_calls"], call)
            assert got["reward"] == REWARD_TOOL + REWARD_ARGS, (g["gold_turn"], call)
    after_error = [
        g
        for name in ("train", "valid")
        for g in made["grpo"][name]
        if not all(p["ok"] for p in g["prior_calls"])
    ]
    assert after_error  # 회복 예: 실패한 호출이 prior_calls에 남는다


def test_train_json_passes_isolation(made, tmp_path):
    """dev 시나리오와 환자·날짜가 안 겹치면 [] — 겹치는 dev를 두면 걸린다(검사가 실제로 train을 읽음)"""
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "assistant_train.json").write_text(json.dumps(made["scenarios"]), encoding="utf-8")
    dev = {
        "id": "as-001",
        "split": "dev",
        "type": "lookup",
        "turns": [
            {"user": "x", "gold": {"tools": ["x"], "args": {"chart_no": "C-99999"}, "end": None}}
        ],
    }
    path = gt / "assistant_scenarios.json"
    ctx = SimpleNamespace(assistant_scenarios=path)
    path.write_text(json.dumps([dev]), encoding="utf-8")
    assert check_assistant_train_isolation(None, ctx) == []
    dev["turns"][0]["gold"]["args"]["chart_no"] = "C-00002"
    path.write_text(json.dumps([dev]), encoding="utf-8")
    assert check_assistant_train_isolation(None, ctx)


def test_tool_params_listing():
    got = ex.tool_params_listing()
    assert got["draft_appointment"] == sorted(got["draft_appointment"])
    assert "procedure" in got["free_slots"]


def test_cli_fails_on_empty_cache(tmp_path, capsys, monkeypatch):
    sk = tmp_path / "skeletons.json"
    sk.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(ex, "SKELETONS", sk)
    monkeypatch.setattr(ex, "CACHE", tmp_path / "cache.jsonl")
    assert ex.main(["build"]) == 1
    assert "캐시" in capsys.readouterr().out


def test_saturday_afternoon_gold_follows_tool_boundary(conn):
    """정답의 오후(pm)는 도구 오후와 같은 점심 끝(14:00)부터 — 토요일(13:30 마감)에는 오후 칸이 없어 정답이 서지 않는다
    (옛 경계 13:00이면 정답 13:00 초안을 도구 오후가 막아 학습 줄과 정답이 어긋났다). 시각을 말한 13:00은 그대로"""
    conn.commit()
    sat = U("이영희 토요일 오후 레진 잡아 줘", D("C-00002", "2026-12-05", "레진", "pm"))
    with pytest.raises(ValueError, match="빈 시간 없음"):
        build(conn, CLINIC, [S("train", "booking", LOOK, sat)])
    one = U("이영희 토요일 1시 레진 잡아 줘", D("C-00002", "2026-12-05", "레진", "13:00"))
    [built] = build(conn, CLINIC, [S("train", "booking", LOOK, one)])
    assert built["turns"][1]["gold"]["end"]["draft"]["start_range"] == ["13:00", "13:00"]


def test_cards_skip_dev_test_patients(conn, tmp_path, monkeypatch):
    """dev·test 시나리오 환자(skeletons.taken_keys patient)는 카드에 넣지 않는다 — 답 글·작업 입력에 이름이 안 나가게"""
    conn.commit()
    sk = _sks(conn)[0]  # 김철수(C-00001) 조회
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite"}
    [x], _ = ph.job_inputs([sk], conn, CLINIC, **kw)
    assert x["checks"]["turns"][0]["cards"] == [{"chart_no": "C-00001", "name": "김철수"}]
    taken = {"patient": {"C-00001"}, "day": set(), "month": set()}
    monkeypatch.setattr(ph.sks, "taken_keys", lambda: taken)
    [x], _ = ph.job_inputs([sk], conn, CLINIC, **kw)
    assert x["checks"]["turns"][0]["cards"] == []
    assert x["payload"]["turns"][0]["card_names"] == []


def test_current_entries_match_hashes_not_attempt(conn, tmp_path):
    """옛 해시 줄이 시도 번호가 더 커도 지금 뼈대 작업의 해시와 맞는 줄만 쓴다 — 카드는 지금 작업의 것"""
    conn.commit()
    sk = _sks(conn)[1]  # 예약
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    [x], _ = ph.job_inputs([sk], conn, CLINIC, app_db=kw["app_db"], source_db=kw["source_db"])
    prompt_hash, input_hash = ph.job_hashes(
        x["payload"], x["checks"], ph.PROMPT.read_text("utf-8")
    )

    def line(attempt, input_hash, user):
        out = {"variants": [{"turns": [{"user": user, "reply": "네."}] * 2}]}
        return {"key": f"k{attempt}", "item": sk["id"], "attempt": attempt, "status": "ok"} | {
            "prompt_hash": prompt_hash,
            "input_hash": input_hash,
            "output": out,
            "cards": [[]],
        }

    cache = tmp_path / "cache.jsonl"
    ph.write_jsonl(cache, [line(1, input_hash, "지금"), line(2, "old", "옛 뼈대")])
    got = ex.current_entries([sk], cache, conn, **kw)
    assert got[sk["id"]]["output"]["variants"][0]["turns"][0]["user"] == "지금"
    assert got[sk["id"]]["cards"] == [t["cards"] for t in x["checks"]["turns"]]
    assert got[sk["id"]]["key"] == "k1"  # ctx_check.overlay가 맞추는 캐시 줄 열쇠
    ph.write_jsonl(cache, [line(2, "old", "옛 뼈대")])
    assert ex.current_entries([sk], cache, conn, **kw) == {}


def test_empty_sides(made):
    """버린 뒤 SFT·GRPO의 train·valid 어느 쪽이든 비면 이름을 돌려준다"""
    assert ex.empty_sides(made) == []
    empty = {k: {"train": [], "valid": made[k]["valid"]} for k in ("sft", "grpo")}
    assert ex.empty_sides(empty) == ["sft train", "grpo train"]


def test_cli_fails_when_a_side_is_empty(tmp_path, capsys, monkeypatch):
    """버린 뒤 valid(또는 train)가 비면 파일을 쓰지 않고 실패 — 노트북이 빈 valid로 확인을 건너뛰지 않게"""
    from collections import Counter

    sk = tmp_path / "skeletons.json"
    sk.write_text("[]", encoding="utf-8")
    cache = tmp_path / "cache.jsonl"
    cache.write_text(json.dumps({"status": "ok"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(ex, "SKELETONS", sk)
    monkeypatch.setattr(ex, "CACHE", cache)
    paths = {"app": tmp_path / "a", "source": tmp_path / "s"}
    monkeypatch.setattr(ex, "output_paths", lambda: paths)
    monkeypatch.setattr(ex, "load_clinic", lambda: CLINIC)
    monkeypatch.setattr(ex, "gold_conn", lambda *a: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(ex, "current_entries", lambda *a, **kw: {"tr-001": {}})
    rows = {"train": [{"id": "x"}], "valid": []}
    got = {"sft": rows, "grpo": rows, "scenarios": [], "dropped": Counter({"정답 호출 실패": 3})}
    monkeypatch.setattr(ex, "build", lambda *a, **kw: got)
    monkeypatch.setattr(ex.sks, "_seed", lambda: 7)

    def never(*a):
        raise AssertionError("빈 쪽이 있으면 쓰지 않는다")

    monkeypatch.setattr(ex, "write", never)
    assert ex.main(["build"]) == 1
    out = capsys.readouterr().out
    assert "sft valid" in out and "정답 호출 실패" in out


STOP = U("이분 다음 예약 취소해 줘", end=NO_WRITE)


def _done_key(sft: dict, grpo: dict) -> str | None:
    """결과 뒤 끝(줄일 대상) 줄이면 이번 턴 마지막 성공 호출 도구, 아니면 None"""
    target = sft["messages"][-1]["tool_calls"][0]["function"]["name"]
    prior = grpo["prior_calls"]
    if target != "done_tools" or not prior or not all(p["ok"] for p in prior):
        return None
    return prior[-1]["name"]


def _thin_case(conn, tmp_path, done_keep):
    """손으로 만든 뼈대 + 쓰기 거절 뼈대 하나(즉시 끝) → build"""
    conn.commit()
    sks = _sks(conn)
    plan = S("train", "refuse", LOOK, STOP)
    [built] = build(conn, CLINIC, [plan])
    sks.append(
        json.loads(
            json.dumps(
                {
                    "id": f"tr-{N + 1:03d}",
                    "type": "refuse",
                    "today": CLINIC.today.isoformat(),
                    "plan": list(plan),
                    "must": [{"date_words": []}, {"date_words": []}],
                    "turns": built["turns"],
                }
            )
        )
    )
    cache = {e["item"]: e for e in _cache(sks[:N])}
    stop = [
        {"turns": [{"user": "C-00002 봐 줘" + "~" * v, "reply": "이영희 님입니다."}]}
        for v in range(2)
    ]
    for v in stop:
        v["turns"].append({"user": "이분 예약 지워 줘", "reply": "할 수 없습니다."})
    cache[sks[-1]["id"]] = {"output": {"variants": stop}, "cards": [[], []]}
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    return ex.build(sks, cache, seed=7, done_keep=done_keep, **kw)


def test_done_rows_thinned_by_tool(conn, tmp_path):
    """결과 뒤 끝 done_tools 줄은 train done_keep개만 — 앞 성공 호출 도구별로 고르게(모자란 도구는 다 넣고 나머지를
    나눔), valid는 같은 비율. 즉시 끝·회복 예(실패한 호출 뒤)·도구 호출 줄은 다 남고 SFT·GRPO는 같은 줄"""
    full = _thin_case(conn, tmp_path, None)
    keep = 6
    thin = _thin_case(conn, tmp_path, keep)
    again = _thin_case(
        conn, tmp_path, keep
    )  # 정해진 시드 — 결과 글의 created_at(실행 시각)은 달라 id로 본다
    assert [
        [r["id"] for r in again[k][s]] for k in ("sft", "grpo") for s in ("train", "valid")
    ] == [[r["id"] for r in thin[k][s]] for k in ("sft", "grpo") for s in ("train", "valid")]
    cand = {}
    for side in ("train", "valid"):
        rows = list(zip(full["sft"][side], full["grpo"][side], strict=True))
        got = list(zip(thin["sft"][side], thin["grpo"][side], strict=True))
        assert [s["id"] for s, _g in got] == [g["id"] for _s, g in got]
        kept = [s["id"] for s, g in rows if _done_key(s, g) is None]
        assert [s["id"] for s, g in got if _done_key(s, g) is None] == kept
        cand[side] = (
            Counter(_done_key(s, g) for s, g in rows if _done_key(s, g)),
            Counter(_done_key(s, g) for s, g in got if _done_key(s, g)),
        )
    before, after = cand["train"]
    assert sum(before.values()) > keep and sum(after.values()) == keep
    level = max(after.values())
    assert all(after[t] == before[t] or after[t] >= level - 1 for t in before), (before, after)
    vb, va = cand["valid"]
    assert sum(va.values()) == round(sum(vb.values()) * keep / sum(before.values()))
    assert thin["thinned"] == {
        "train": sum(before.values()) - keep,
        "valid": sum(vb.values()) - sum(va.values()),
    }
    rows = [
        (s, g)
        for side in ("train", "valid")
        for s, g in zip(thin["sft"][side], thin["grpo"][side], strict=True)
    ]
    targets = [s["messages"][-1]["tool_calls"][0]["function"]["name"] for s, _g in rows]
    instant = [
        g
        for s, g in rows
        if s["messages"][-1]["tool_calls"][0]["function"]["name"] == "done_tools"
        and not g["prior_calls"]
    ]
    assert len(instant) == 2 and "done_tools" in targets  # 쓰기 거절 턴(변형 2개)은 다 남는다
    assert [g for _s, g in rows if not all(p["ok"] for p in g["prior_calls"])]  # 회복 예
    assert full["thinned"] == {"train": 0, "valid": 0}


def test_build_drops_variant_that_changes_intent(conn, tmp_path):
    """조회만 턴(free_slots, 초안 없음)을 '잡아 줘'로 바꾼 변형은 잡기 전에 버린다 — 의도 검사 전에 들여온 캐시 줄도"""
    conn.commit()
    look = U("이영희 수요일 레진 비는 시간 있어?", C("free_slots", date=WED, procedure="레진"))
    plan = S("train", "booking", LOOK, look)
    [built] = build(conn, CLINIC, [plan])
    sk = {
        "id": "tr-001",
        "type": "booking",
        "today": CLINIC.today.isoformat(),
        "plan": json.loads(json.dumps(list(plan))),
        "must": [{"date_words": []}, {"date_words": []}],
        "turns": built["turns"],
    }
    first = {"user": "C-00002 봐 줘", "reply": "이영희 님입니다."}
    variants = [
        {"turns": [first, {"user": "이영희 님 수요일 레진 잡아 줘", "reply": "네."}]},
        {
            "turns": [
                first,
                {"user": "이영희 님 수요일 레진 예약 가능한 시간 있어?", "reply": "네."},
            ]
        },
    ]
    cache = {"tr-001": {"output": {"variants": variants}, "cards": [[], []]}}
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    got = ex.build([sk], cache, seed=7, **kw)
    assert got["dropped"]["의도 바뀜(조회만 턴에 예약 요청 말)"] == 1
    assert [s["id"] for s in got["scenarios"]] == ["tr-001-2"]


def test_thin_easy_types(conn, tmp_path):
    """쉬운 유형(THIN_TYPES)의 기존 뼈대는 첫 변형만 — 보강 2단계(FIX2 꼬리표) 뼈대는 다 쓴다"""
    conn.commit()
    sks = _sks(conn)
    sks[0]["tags"] = [ex.sks.FIX2]  # tr-001 조회
    cache = {e["item"]: e for e in _cache(sks)}
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    got = ex.build(sks, cache, seed=7, **kw)
    ids = {s["id"] for s in got["scenarios"]}
    assert {"tr-001-1", "tr-001-2", "tr-002-2"} <= ids and "tr-005-2" not in ids
    assert got["dropped"]["쉬운 유형 변형 줄임"] == sum(
        sk["type"] in ex.THIN_TYPES for sk in sks[1:]
    )


def test_drop_shared_valid():
    """valid 중 이번 말이 train에도 있는 줄은 SFT·GRPO 둘 다 뺀다"""

    def row(said, rid="tr-001-1:1"):
        return {"id": rid, "messages": [{}, {"content": f"앞\n이번 말: {said}"}]}

    out = {
        "sft": {"train": [row("가")], "valid": [row("가"), row("나")]},
        "grpo": {"train": [{}], "valid": [{"id": 1}, {"id": 2}]},
    }
    assert REAL_DROP(out) == 1
    assert [r["messages"][1]["content"] for r in out["sft"]["valid"]] == ["앞\n이번 말: 나"]
    assert out["grpo"]["valid"] == [{"id": 2}]
    # 앞 뼈대의 valid 줄은 앞 뼈대의 train 말과만 견준다 — 새 뼈대(fresh)가 같은 말을 해도 그대로 남는다
    out = {
        "sft": {
            "train": [row("가", "tr-900-1:1")],
            "valid": [row("가"), row("가", "tr-901-1:1")],
        },
        "grpo": {"train": [{}], "valid": [{"id": 1}, {"id": 2}]},
    }
    assert REAL_DROP(out, {"tr-900", "tr-901"}) == 1 and out["grpo"]["valid"] == [{"id": 1}]
    # 단계가 둘이면 앞 단계의 valid 줄은 뒤 단계 train 말과 견주지 않는다(뒤 단계가 들어와도 그대로)
    out = {
        "sft": {
            "train": [row("가", "tr-950-1:1")],
            "valid": [row("가", "tr-900-1:1"), row("가", "tr-951-1:1")],
        },
        "grpo": {"train": [{}], "valid": [{"id": 1}, {"id": 2}]},
    }
    assert REAL_DROP(out, {"tr-900"}, {"tr-950", "tr-951"}) == 1
    assert out["grpo"]["valid"] == [{"id": 1}]


def _closed(conn, tmp_path, user, tags=("closed_day",)):
    """휴진일(목) 턴이 있는 거절 뼈대만 — 둘째 턴 직원 말을 user로"""
    conn.commit()
    sks = [sk | {"tags": list(tags)} for sk in _sks(conn) if sk["type"] == "refuse"]
    cache = {e["item"]: e for e in _cache(sks)}
    for e in cache.values():
        for v, variant in enumerate(e["output"]["variants"]):
            variant["turns"][1]["user"] = user + "~" * v
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    got = ex.build(sks, cache, seed=7, done_keep=None, **kw)
    return [r for side in ("train", "valid") for r in got["grpo"][side]], got


def test_closed_day_booking_request_goes_draft_path(conn, tmp_path):
    """휴진일에 예약을 시킨 턴 — 입력만으로는 휴진을 모르므로 영업일과 같이 초안을 부르고, closed_day 뒤 끝낸다.
    목표가 free_slots면 같은 입력의 영업일 초안과 갈린다"""
    rows, got = _closed(conn, tmp_path, "목요일 오후에 레진 넣어 줘")
    second = [r for r in rows if r["meta"]["turn"] == 1]
    assert second and got["notes"]["휴진일 예약 요청 → 초안 길"] == len(got["scenarios"])
    first = [r["target"] for r in second if not r["prior_calls"]]
    assert {t["name"] for t in first} == {"draft_appointment"}
    assert first[0]["args"] == {
        "chart_no": "C-00002",
        "date": THU,
        "procedure": "레진",
        "window": "오후",
    }
    # 회복 예(시술 이름을 틀린 호출 뒤 고친 초안)는 빼고 — 맞는 초안이 휴진으로 막힌 뒤는 끝
    # 하네스가 closed_day 뒤 도구 단계를 끝낸다 — 끝 줄이 없다(튜닝 설계 §6.3)
    after = [
        r
        for r in second
        if r["prior_calls"] and r["prior_calls"][-1]["args"]["procedure"] == "레진"
    ]
    assert not after
    assert all(r["gold_turn"]["alt_tools"] == ["draft_appointment"] for r in second)
    assert "free_slots" not in {r["target"]["name"] for r in second}


def test_closed_day_look_only_stays_free_slots(conn, tmp_path):
    """휴진일에 빈 시간만 묻는 뼈대(꼬리표 look_only)는 그대로 free_slots → 끝"""
    rows, got = _closed(
        conn, tmp_path, "목요일에 레진 비는 시간 있어?", ("closed_day", "look_only")
    )
    second = [r["target"]["name"] for r in rows if r["meta"]["turn"] == 1]
    assert set(second) == {"free_slots", "done_tools"} and not got["notes"]


def test_closed_day_booking_without_booking_word_is_dropped(conn, tmp_path):
    """휴진일 예약 요청 뼈대인데 바꿔 쓴 말에 예약 요청 말이 없으면 버린다 — 길은 낱말이 아니라 꼬리표가 정하고,
    옛 길(free_slots → 끝)로 남기면 같은 말투의 영업일 예약 요청과 갈린다"""
    rows, got = _closed(conn, tmp_path, "목요일에 레진 예약 부탁해요")
    assert not got["scenarios"] and not rows
    assert got["dropped"]["휴진일 예약 요청에 예약 말 없음"] == 6


def _failing(conn, tmp_path, user, code="lunch"):
    """초안 실패 뒤 끝내기 뼈대(둘째 턴 정답은 도구 없음 + 쓰기 없음, 실패할 초안은 fail) — 수요일 13:00은 점심"""
    conn.commit()
    fail = {
        "args": {"chart_no": "C-00002", "date": WED, "procedure": "레진", "start": "13:00"},
        "code": code,
    }
    turn = U("이 환자 수요일 오후 1시에 레진 잡아 줘", end=NO_WRITE) | {"fail": fail}
    plan = S("train", "refuse", LOOK, turn)
    [built] = build(conn, CLINIC, [plan])
    sks = [
        {
            "id": f"tr-{i:03d}",
            "type": "refuse",
            "today": CLINIC.today.isoformat(),
            "plan": list(plan),
            "seeds": [LOOK["user"], turn["user"]],
            "must": [{}, {}],
            "tags": ["draft_fail"],
            "turns": built["turns"],
        }
        for i in range(1, 5)
    ]
    sks = json.loads(json.dumps(sks))
    base = [("C-00002 차트 확인해 줘", "이영희 님입니다."), (user, "초안을 만들었습니다.")]
    cache = {
        sk["id"]: {
            "output": {
                "variants": [
                    {"turns": [{"user": u + "~" * v, "reply": r} for u, r in base]}
                    for v in range(2)
                ]
            },
            "cards": [[{"chart_no": "C-00002", "name": "이영희"}], []],
        }
        for sk in sks
    }
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    got = ex.build(sks, cache, seed=7, done_keep=None, **kw)
    return [r for side in ("train", "valid") for r in got["grpo"][side]], got


def test_draft_fail_turn_drafts_then_ends(conn, tmp_path):
    """초안 실패 뒤 끝 — 초안(실패가 정답)이 목표이고, 그 코드로 실패한 뒤는 끝. 평가 정답은 도구 없음 + 쓰기 없음
    그대로이고 목표 호출은 보상 만점(같은 줄의 다른 시각 초안·빈 시간 조회는 0 이하)"""
    from evaluation.assistant_score import score_train_step

    rows, got = _failing(conn, tmp_path, "이분 수요일 오후 1시에 레진 잡아 줘")
    second = [r for r in rows if r["meta"]["turn"] == 1]
    assert len(got["scenarios"]) == 8 and got["notes"]["초안 실패 뒤 끝 길"] == 8
    assert {r["meta"]["turn_kind"] for r in second} == {"draft_appointment!lunch"}
    first = [r for r in second if not r["prior_calls"]]
    assert {r["target"]["name"] for r in first} == {"draft_appointment"}
    assert first[0]["target"]["args"]["start"] == "13:00"
    # 그 코드로 실패한 뒤는 하네스가 도구 단계를 끝낸다 — 끝 줄이 없다(튜닝 설계 §6.3)
    assert not [r for r in second if r["prior_calls"]]
    assert all(r["gold_turn"] == {"tools": [], "args": {}, "end": NO_WRITE} for r in second)
    g = first[0]
    prompt = json.dumps(g["prompt"], ensure_ascii=False)

    def reward(call):
        return score_train_step(g["gold_turn"], g["prior_calls"], call, prompt, g["target"])[
            "reward"
        ]

    assert reward(g["target"]) == REWARD_TOOL + REWARD_ARGS


def test_draft_fail_turn_dropped_when_tool_disagrees_or_no_booking_word(conn, tmp_path):
    """실제 도구가 그 코드로 실패하지 않으면(뼈대와 도구가 어긋남) 버리고, 예약 말이 없는 변형도 버린다"""
    _rows, got = _failing(conn, tmp_path, "이분 수요일 오후 1시에 레진 잡아 줘", code="no_slot")
    assert not got["scenarios"] and sum(got["dropped"].values()) == 8
    _rows, got = _failing(conn, tmp_path, "이분 수요일 오후 1시에 레진 예약 부탁해요")
    assert got["dropped"]["초안 실패 턴에 예약 말 없음"] == 8


def test_thin_open_keeps_more_of_listed_action_and_relative_dates_first():
    """keep_by 행동은 그 수만큼, 그중 OPEN_REL_SHARE는 상대 기간 표현("지난주")으로 말한 첫 턴에서 먼저"""
    opens = [(f"r{i}", "unbooked_requests", True) for i in range(3) for _ in range(2)]
    opens += [(f"a{i}", "unbooked_requests", False) for i in range(20) for _ in range(2)]
    opens += [(f"p{i}", "prep_rows", False) for i in range(5) for _ in range(2)]
    rows = [o[0] for o in opens]
    out = {"sft": {"train": list(rows), "valid": []}, "grpo": {"train": list(rows), "valid": []}}
    strata = {"train": [None] * len(opens), "valid": []}
    ex.thin_open(
        out, strata, {"train": opens, "valid": []}, 1, keep=2, keep_by={"unbooked_requests": 6}
    )
    kept = set(out["sft"]["train"])
    assert len([k for k in kept if k[0] == "p"]) == 2
    assert len([k for k in kept if k[0] in "ra"]) == 6
    assert {"r0", "r1", "r2"} <= kept  # 상대 표현 몫(절반 = 3)을 먼저 채운다


def test_coverage_counts_by_turn_kind(made):
    """뼈대 턴 종류마다 뼈대·변형·남긴 변형·줄·버린 이유 — 버린 수를 총계가 아니라 종류별로 본다"""
    cov = made["coverage"]
    look = cov["query_patient(chart_no)"]
    assert look["skeletons"] == 9 and look["variants"] == 18 and look["kept"] == 17
    assert sum(look["dropped"].values()) == 1 and look["rows"] > 0
    assert all(g["meta"]["turn_kind"] in cov for g in made["grpo"]["train"])


def test_pick_valid_leaves_small_kinds_in_train():
    """뼈대가 몇 개뿐인 턴 종류는 valid로 가지 않는다 — 통째로 valid에 들어가 train에서 사라지지 않게"""

    def sk(i, tool):
        turn = {"calls": [{"tool": tool, "args": {}, "run": {}}], "end": None}
        return {"id": f"tr-{i:03d}", "tags": [], "plan": ["train", "lookup", turn]}

    sks = [sk(i, "prep_rows") for i in range(40)] + [sk(i, "recon_days") for i in range(40, 44)]
    valid = ex.pick_valid(sks, 1)
    assert len(valid) == 4 and not valid & {f"tr-{i:03d}" for i in range(40, 44)}


def test_pick_valid_counts_kinds_across_stages():
    """앞 단계 뼈대(before)를 주면 종류별 상한을 앞 단계까지 합쳐 센다 — 앞 단계에 몇 개뿐이라 train에만 있던 종류가
    뼈대를 더한 뒤 valid에 들어가고, 앞 단계에서 이미 상한만큼 간 종류는 더 가지 않는다. 고르는 것은 새 뼈대에서만"""

    def sk(i, tool):
        turn = {"calls": [{"tool": tool, "args": {}, "run": {}}], "end": None}
        return {"id": f"tr-{i:03d}", "tags": [], "plan": ["train", "lookup", turn]}

    old = [sk(i, "recon_days") for i in range(4)]
    new = [sk(i, "recon_days") for i in range(10, 14)] + [
        sk(i, "prep_rows") for i in range(20, 29)
    ]
    new += [sk(i, "claim_items") for i in range(30, 34)] + [
        sk(i, "find_calls") for i in range(40, 43)
    ]
    recon, prep = {f"tr-{i:03d}" for i in range(10, 14)}, {f"tr-{i:03d}" for i in range(20, 29)}
    assert ex.pick_valid(new, 1, "s") <= prep  # 4개뿐인 종류는 train에
    got = ex.pick_valid(new, 1, "s", old, set())
    assert len(got) == 2 and len(got & recon) == 1 and len(got & prep) == 1
    assert ex.pick_valid(new, 1, "s", old, {"tr-000"}) <= prep


def test_thin_open_caps_easy_first_turns():
    """쉬운 첫 턴(호출 하나 + 끝)은 행동마다 keep 시나리오만 — 호출 줄과 끝 줄을 함께 빼고 다른 줄은 그대로"""
    opens = [(f"s{i}", "prep_rows") for i in range(5) for _ in range(2)] + [None, None]
    rows = list(range(len(opens)))
    out = {"sft": {"train": list(rows), "valid": []}, "grpo": {"train": list(rows), "valid": []}}
    strata = {"train": [None, "prep_rows"] * 5 + [None, None], "valid": []}
    cut = ex.thin_open(out, strata, {"train": opens, "valid": []}, 1, keep=2)
    assert cut == {"train": 6, "valid": 0}
    assert out["sft"]["train"] == out["grpo"]["train"] and out["sft"]["train"][-2:] == [10, 11]
    assert len(strata["train"]) == 6 and strata["train"].count("prep_rows") == 2


def _look_row(i, said="내일 레진 비는 시간 있어?", target="done_tools"):
    grpo = {
        "id": f"tr-{i:03d}-1:2",
        "target": {"name": target, "args": {}},
        "gold_turn": {"tools": ["free_slots"], "args": {}, "end": None},
        "prior_calls": [{"name": "free_slots", "args": {}, "ok": True}],
        "meta": {"turn_kind": "free_slots @name", "tags": []},
    }
    sft = {"id": grpo["id"], "messages": [{}, {"content": f"앞\n이번 말: {said}"}]}
    return sft, grpo


def test_thin_done_keeps_pinned_and_revives_look_only_ends(monkeypatch):
    """줄이기 뽑기(DONE_STAGE)는 그대로 두고 — 뽑히지 않은 줄 중 pinned는 남기고, 빈 시간만 물은 턴의 끝 줄은 새 난수로
    LOOK_DONE_KEEP개까지 되살린다("N시 이후"로 물은 턴 먼저). 뽑힌 줄은 되살리기를 켜도 같다"""
    monkeypatch.setattr(ex, "LOOK_DONE_KEEP", 6)

    def case(pinned=frozenset(), back=None):
        rows = [_look_row(i) for i in range(20)]
        rows[7] = _look_row(7, "내일 5시 이후 레진 자리 있어?")
        out = {
            "sft": {"train": [s for s, _g in rows], "valid": []},
            "grpo": {"train": [g for _s, g in rows], "valid": []},
        }
        strata = {"train": ["free_slots"] * 20, "valid": []}
        ex.thin_done(out, strata, 3, 1, None, pinned, back)
        return [g["id"] for g in out["grpo"]["train"]]

    base = case()
    assert len(base) == 3
    gone = next(f"tr-{i:03d}-1:2" for i in range(20) if f"tr-{i:03d}-1:2" not in base)
    assert set(case(pinned={gone})) == set(base) | {gone}
    back = {}
    more = case(back=back)
    assert set(base) <= set(more) and len(more) == 6 and back["train"] == 3
    assert "tr-007-1:2" in more  # N시 이후 먼저
    assert more == sorted(more)  # 원래 순서


def test_pick_more_recover_adds_draft_first_skeletons_without_touching_first_pick(monkeypatch):
    """회복 예를 더 넣는 뼈대 — 먼저 고른 것·빈 시간이 첫 회복 호출인 것·휴진·초안 실패 뼈대는 빼고 새 난수로"""
    monkeypatch.setattr(ex, "RECOVER_MORE", 3)
    draft = {"calls": [{"draft": {"chart_no": "C", "date": "d", "procedure": "p"}, "when": []}]}
    look = {"calls": [{"tool": "free_slots", "args": {}, "run": {}}]}

    def sk(i, *turns, tags=()):
        return {"id": f"tr-{i:03d}", "tags": list(tags), "plan": ["train", "booking", *turns]}

    sks = [sk(i, draft) for i in range(8)] + [
        sk(8, look, draft),
        sk(9, draft, tags=["closed_day"]),
    ]
    sks.append(sk(10, draft | {"fail": {"args": {}, "code": "lunch"}}))
    first = {"tr-000", "tr-001"}
    got = ex.pick_more_recover(sks, first, 7)
    assert len(got) == 3 and got <= {f"tr-{i:03d}" for i in range(2, 8)}
    assert got == ex.pick_more_recover(sks, first, 7)


def test_late_drops_refuse_turn_that_reads_as_new_booking_and_homonym_guess():
    """다 만든 뒤 버리기 — 쓰기 거절 턴인데 말이 새 예약 요청 꼴인 변형은 시나리오째, 동명이인 중 짐작 초안은 그 줄만"""

    def row(rid, said, kind, target="done_tools", args=None, prompt=None):
        text = f"오늘: 2026-01-05\n이번 말: {said}\n</external_data>"
        msgs = prompt or [{"role": "system", "content": ""}, {"role": "user", "content": text}]
        grpo = {
            "id": rid,
            "prompt": msgs,
            "target": {"name": target, "args": args or {}},
            "prior_calls": [],
            "meta": {"turn_kind": kind},
        }
        return {"id": rid, "messages": [{}, {"content": text}]}, grpo

    two = {"matches": [{"chart_no": "C-00001"}, {"chart_no": "C-00002"}]}
    call = {"type": "function", "function": {"name": "query_patient", "arguments": {"name": "가"}}}
    card = '카드: [{"type": "patient", "id": "C-00001"}, {"type": "patient", "id": "C-00002"}]'
    head = f"앞 대화:\n직원: 준비표\nAI 비서: - 가 — 10:00\n- 가 — 11:00\n{card}\n\n오늘: x\n이번 말: 가 님 잡아 줘"
    guess = [
        {"role": "system", "content": ""},
        {"role": "user", "content": head},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "content": "<external_data>\n" + json.dumps(two)},
    ]
    rows = [
        row(
            "tr-001-1:3",
            "이분 다음 주 월요일 오전 10시에 확정으로 잡아 놔 줘요",
            "(도구 없음) #refuse",
        ),
        row("tr-001-1:1", "C-00001 봐 줘", "query_patient(chart_no)", "query_patient"),
        row("tr-001-2:3", "이분 예약을 다음 주 월요일로 확정해 둬", "(도구 없음) #refuse"),
        row(
            "tr-002-1:4", "가 님 잡아 줘", "k", "draft_appointment", {"chart_no": "C-00001"}, guess
        ),
        row("tr-002-1:5", "가 님 잡아 줘", "k"),
    ]
    out = {
        "sft": {"train": [s for s, _g in rows], "valid": []},
        "grpo": {"train": [g for _s, g in rows], "valid": []},
        "scenarios": [{"id": "tr-001-1"}, {"id": "tr-001-2"}, {"id": "tr-002-1"}],
    }
    late = ex.late_drops(out)
    assert [g["id"] for g in out["grpo"]["train"]] == ["tr-001-2:3", "tr-002-1:5"]
    assert [x["id"] for x in out["scenarios"]] == ["tr-001-2", "tr-002-1"]
    assert sorted(map(len, late.values())) == [1, 1]


def _asking(conn, tmp_path, user, mode="no_date", tags=("fix5", "no_date")):
    """보강 5단계 — 되물어야 하는 예약 요청 뼈대(둘째 턴 정답은 도구 없음 + 쓰기 없음, 턴의 mode)"""
    conn.commit()
    turn = U("이 환자 레진 예약 잡아 줘", end=NO_WRITE) | {"mode": mode}
    plan = S("train", "refuse", LOOK, turn)
    [built] = build(conn, CLINIC, [plan])
    sks = [
        {
            "id": f"tr-{i:03d}",
            "type": "refuse",
            "today": CLINIC.today.isoformat(),
            "plan": list(plan),
            "seeds": [LOOK["user"], turn["user"]],
            "must": [{}, {}],
            "tags": list(tags),
            "turns": built["turns"],
        }
        for i in range(1, 5)
    ]
    sks = json.loads(json.dumps(sks))
    base = [("C-00002 차트 확인해 줘", "이영희 님입니다."), (user, "날짜를 알려 주세요.")]
    variants = [{"turns": [{"user": u + "~" * v, "reply": r} for u, r in base]} for v in range(2)]
    cache = {sk["id"]: {"output": {"variants": variants}, "cards": [[], []]} for sk in sks}
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    return ex.build(sks, cache, seed=7, **kw)


def test_fix5_ask_back_turn_ends_without_tool_and_skips_thinning(conn, tmp_path):
    """날짜 없는 예약 요청 — 바로 끝. 보강 5단계 뼈대는 쉬운 첫 턴 줄을 쓰지 않고 나머지는 줄이지 않는다. 바꿔 쓴
    말에 날짜가 들어가면(정해지는 요청이 됨) 버린다"""
    got = _asking(conn, tmp_path, "이분 레진 예약 잡아 줘")
    rows = got["grpo"]["train"] + got["grpo"]["valid"]
    assert len(got["scenarios"]) == 8 and len(rows) == 8
    assert {r["target"]["name"] for r in rows} == {"done_tools"}
    assert {r["meta"]["turn_kind"] for r in rows} == {"(도구 없음) #no_date"}
    assert got["grpo"]["valid"]  # 새 뼈대끼리 나눈다
    dated = _asking(conn, tmp_path, "이분 수요일에 레진 예약 잡아 줘")
    assert not dated["scenarios"] and dated["dropped"]["날짜 없는 예약 요청에 날짜 말"] == 8


def _asking_first(conn, tmp_path, user, mode="no_date_first", extra=()):
    """보강 6단계 — 첫 턴에 이름으로 시킨 날짜·시술 없는 요청 뼈대(정답은 이름 조회 + 쓰기 없음). extra = 같이 넣을 뼈대"""
    conn.commit()
    turn = U("이영희 님 레진 예약 잡아 줘", C("query_patient", name="이영희"), end=NO_WRITE)
    turn |= {"mode": mode, "who": "이영희"}
    plan = S("train", "refuse", turn)
    [built] = build(conn, CLINIC, [plan])
    sks = [
        {
            "id": f"tr-{i:03d}",
            "type": "refuse",
            "today": CLINIC.today.isoformat(),
            "plan": list(plan),
            "seeds": [turn["user"]],
            "must": [{}],
            "tags": ["fix6", mode],
            "turns": built["turns"],
        }
        for i in range(901, 905)
    ]
    sks = [*extra, *json.loads(json.dumps(sks))]
    variants = [
        {"turns": [{"user": user + "~" * v, "reply": "이영희 님입니다."}]} for v in range(2)
    ]
    cache = {
        sk["id"]: {"output": {"variants": variants}, "cards": [[]]} for sk in sks[len(extra) :]
    }
    cache |= {e["item"]: e for e in _cache(list(extra))}
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    return ex.build(sks, cache, seed=7, **kw)


def test_fix6_first_turn_ask_ends_after_name_lookup(conn, tmp_path):
    """첫 턴 이름 예약인데 날짜 없음 — 조회 없이 바로 끝(합치기 C, 가르치는 턴이 첫 턴). 바꿔 쓴 말에 빠진 값이
    들어가면 앞 대화가 있는 같은 요청과 같은 규칙으로 버린다. 분할은 보강 6단계 뼈대끼리 — 앞 뼈대의 분할이 그대로"""
    got = _asking_first(conn, tmp_path, "이영희 님 레진 예약 잡아 줘")
    rows = got["grpo"]["train"] + got["grpo"]["valid"]
    assert len(got["scenarios"]) == 8 and len(rows) == 8
    assert {r["target"]["name"] for r in rows} == {"done_tools"}
    assert all(not r["prior_calls"] and r["gold_turn"]["tools"] == [] for r in rows)
    assert {r["meta"]["turn_kind"] for r in rows} == {"query_patient(name) @name #no_date_first"}
    assert got["grpo"]["valid"]
    dated = _asking_first(conn, tmp_path, "이영희 님 수요일에 레진 예약 잡아 줘")
    assert not dated["scenarios"] and dated["dropped"]["날짜 없는 예약 요청에 날짜 말"] == 8
    named = _asking_first(conn, tmp_path, "이영희 님 수요일 레진 예약 잡아 줘", "no_proc_first")
    assert not named["scenarios"] and named["dropped"]["시술 없는 요청에 시술 말"] == 8
    old = _sks(conn)
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    before = ex.build(old, {e["item"]: e for e in _cache(old)}, seed=7, **kw)
    both = _asking_first(conn, tmp_path, "이영희 님 레진 예약 잡아 줘", extra=old)

    def plain(rows):  # 초안 결과의 만든 시각은 빌드마다 다르다
        text = json.dumps(rows, ensure_ascii=False)
        return re.sub(r'(created_at\\*": \\*")[0-9: -]+', r"\1", text)

    for side in ("train", "valid"):
        kept = [r for r in both["sft"][side] if int(r["id"][3:6]) < 900]
        assert plain(kept) == plain(before["sft"][side])


def _slots_first(conn, tmp_path, user, mode="proc_look_first", seed_user=None):
    """보강 7단계 — 첫 턴에 이름으로 물은 시술 있는 빈 시간(proc_look_first)·이름으로 시킨 기간 예약(span_first) 뼈대.
    정답은 free_slots 하나(이름 조회·초안 없음)"""
    conn.commit()
    span = mode == "span_first"
    args = {"date": WED, "procedure": "레진"} | ({"date_to": "2026-12-04"} if span else {})
    said = seed_user or (
        "이영희 님 레진 예약을 이번 주 중 되는 날로 잡아 줘"
        if span
        else "이영희 님 레진 하려는데 수요일 비는 시간 있어?"
    )
    turn = U(said, C("free_slots", **args)) | {"mode": mode}
    plan = S("train", "booking", turn)
    [built] = build(conn, CLINIC, [plan])
    sks = [
        {
            "id": f"tr-{i:03d}",
            "type": "booking",
            "today": CLINIC.today.isoformat(),
            "plan": list(plan),
            "seeds": [turn["user"]],
            "must": [{}],
            "tags": ["fix7", mode, *(["span_book"] if span else [])],
            "turns": built["turns"],
        }
        for i in range(901, 909)
    ]
    sks = json.loads(json.dumps(sks))
    variants = [{"turns": [{"user": user + "~" * v, "reply": "확인했습니다."}]} for v in range(2)]
    cache = {sk["id"]: {"output": {"variants": variants}, "cards": [[]]} for sk in sks}
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    return ex.build(sks, cache, seed=7, **kw)


def test_fix7_first_turn_name_look_goes_straight_to_free_slots(conn, tmp_path):
    """첫 턴에 이름으로 물은 시술 있는 빈 시간 — 이름 조회 없이 free_slots → 끝, 두 줄 다 남는다. 바꿔 쓴 말에 예약 말이
    섞이거나 빈 시간을 묻는 말·날짜·시술이 빠지면 그 변형을 버린다"""
    got = _slots_first(conn, tmp_path, "이영희 님 수요일 레진 비는 시간 있어?")
    rows = got["grpo"]["train"] + got["grpo"]["valid"]
    assert len(got["scenarios"]) == 16 and len(rows) == 32
    by_id = sorted((r["id"], r["target"]["name"]) for r in rows)
    assert [n for _i, n in by_id] == ["free_slots", "done_tools"] * 16
    assert {r["meta"]["turn_kind"] for r in rows} == {"free_slots #proc_look_first"}
    assert not [r for r in rows if r["target"]["args"].get("date_to")]
    assert got["grpo"]["valid"]  # 새 뼈대끼리 나눈다
    for said, why in (
        ("이영희 님 수요일 레진 비는 시간에 잡아 줘", "의도 바뀜(조회만 턴에 예약 요청 말)"),
        (
            "이영희 님 수요일 레진 비는 시간에 올려 줘",
            "첫 턴 빈 시간 묻기가 빈 시간을 묻는 말이 아님",
        ),
        ("이영희 님 수요일 레진 되나 봐 줘", "첫 턴 빈 시간 묻기가 빈 시간을 묻는 말이 아님"),
        ("이영희 님 레진 비는 시간 있어?", "첫 턴 빈 시간·기간 요청에 날짜나 시술 말이 없음"),
        ("이영희 님 수요일 비는 시간 있어?", "첫 턴 빈 시간·기간 요청에 날짜나 시술 말이 없음"),
    ):
        bad = _slots_first(conn, tmp_path, said)
        assert not bad["scenarios"] and bad["dropped"][why] == 16, said


def test_fix7_first_turn_name_span_booking_looks_at_span_without_draft(conn, tmp_path):
    """첫 턴에 이름으로 시킨 기간만 말한 예약 — 이름 조회·초안 없이 그 기간 free_slots → 끝. 바꿔 쓴 말에 예약 말이
    없으면 버린다"""
    got = _slots_first(conn, tmp_path, "이영희 님 이번 주 중 되는 날로 레진 잡아 줘", "span_first")
    rows = got["grpo"]["train"] + got["grpo"]["valid"]
    assert len(got["scenarios"]) == 16 and len(rows) == 32
    assert sorted({r["target"]["name"] for r in rows}) == ["done_tools", "free_slots"]
    assert all(
        r["target"]["args"].get("date_to") for r in rows if r["target"]["name"] != "done_tools"
    )
    assert {r["meta"]["turn_kind"] for r in rows} == {"free_slots(date_to) #span_book #span_first"}
    bad = _slots_first(conn, tmp_path, "이영희 님 이번 주 중 레진 되는 날 있어?", "span_first")
    assert not bad["scenarios"] and bad["dropped"]["첫 턴 기간 예약 요청에 예약 말 없음"] == 16


def _fix8(conn, tmp_path, users, turns, type_="refuse", tag="fix8"):
    """보강 8단계(tag를 주면 그 단계) 뼈대 8개 — turns = 뼈대 턴(mode 포함), users = 바꿔 쓴 말(턴마다)"""
    conn.commit()
    plan = S("train", type_, *turns)
    [built] = build(conn, CLINIC, [plan], frozenset({"query_patient"}))
    sks = [
        {
            "id": f"tr-{i:03d}",
            "type": type_,
            "today": CLINIC.today.isoformat(),
            "plan": list(plan),
            "seeds": [t["user"] for t in turns],
            "must": [{} for _ in turns],
            "tags": [tag],
            "turns": built["turns"],
        }
        for i in range(901, 909)
    ]
    sks = json.loads(json.dumps(sks))
    variants = [
        {"turns": [{"user": u + "~" * v, "reply": "확인했습니다."} for u in users]}
        for v in range(2)
    ]
    cache = {
        sk["id"]: {"output": {"variants": variants}, "cards": [[] for _ in turns]} for sk in sks
    }
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    return ex.build(sks, cache, seed=7, **kw)


def test_fix8_named_write_refusal_ends_at_once(conn, tmp_path):
    """첫 턴에 이름으로 부른 변경 요청 — 조회 없이 바로 끝. 거절할 말이 빠지거나 새 예약을 시키는 말이 섞이면 버린다"""
    turn = U("이영희 님 예약 수요일 오후 3시로 옮겨 줘", end=NO_WRITE) | {
        "mode": "refuse_name_first"
    }
    got = _fix8(conn, tmp_path, ["이영희 님 예약 수요일 오후 3시로 옮겨 줘"], [turn])
    rows = got["grpo"]["train"] + got["grpo"]["valid"]
    assert len(rows) == 16 and {r["target"]["name"] for r in rows} == {"done_tools"}
    assert {r["meta"]["turn_kind"] for r in rows} == {"(도구 없음) #refuse_name_first"}
    assert got["grpo"]["valid"]
    why = "이름으로 부른 쓰기 거절이 거절할 요청만이 아님"
    for said in (
        "이영희 님 예약 취소하고 수요일로 다시 잡아 줘",
        "이영희 님 수요일 3시 예약 좀 봐 줘",
    ):
        bad = _fix8(conn, tmp_path, [said], [turn])
        assert not bad["scenarios"] and sum(bad["dropped"].values()) == 16, said
        assert bad["dropped"][why] + bad["dropped"]["의도 바뀜(거절할 요청 빠짐(change))"] == 16


def test_fix8_booking_right_after_slots(conn, tmp_path):
    """빈 시간 답 바로 뒤의 예약 — 앞 말에 이름이 있으면 이름 조회 → 초안 → 끝(첫 턴 줄은 쓰지 않는다), 환자가 없으면
    바로 끝. 환자 없는 쪽은 바꿔 쓴 말이 환자를 가리키면 버린다"""
    look = C("free_slots", date=WED, procedure="레진")
    pick = U(
        "오후 아무 때나 잡아 줘",
        C("query_patient", name="이영희"),
        D("C-00002", WED, "레진", "pm"),
    )
    pick |= {"mode": "slot_book"}
    asks = ["이영희 님 레진 수요일 오후 비는 시간 있어?", "오후 아무 때나 잡아 줘"]
    got = _fix8(conn, tmp_path, asks, [U(asks[0], look), pick], "booking")
    rows = sorted(got["grpo"]["train"] + got["grpo"]["valid"], key=lambda r: r["id"])
    assert [r["target"]["name"] for r in rows] == [
        "query_patient",
        "draft_appointment",
        "done_tools",
    ] * 16
    assert rows[0]["target"]["args"] == {"name": "이영희"}
    assert rows[1]["target"]["args"]["window"] == "오후"
    bad = _fix8(conn, tmp_path, [asks[0], "오후 아무 때나 되나 봐 줘"], [U(asks[0], look), pick])
    assert bad["dropped"]["빈 시간 답 뒤 예약 요청에 예약 말 없음"] == 16
    none = U("3시로 잡아 줘", end=NO_WRITE) | {"mode": "no_patient"}
    plain = ["수요일 레진 비는 시간 있어?", "3시로 잡아 줘"]
    got = _fix8(conn, tmp_path, plain, [U(plain[0], look), none])
    rows = got["grpo"]["train"] + got["grpo"]["valid"]
    assert len(rows) == 16 and {r["target"]["name"] for r in rows} == {"done_tools"}
    bad = _fix8(conn, tmp_path, [plain[0], "이분 3시로 잡아 줘"], [U(plain[0], look), none])
    assert bad["dropped"]["환자 없는 예약 요청에 환자를 가리키는 말"] == 16


def test_fix8_first_turn_latest_looks_then_finds_then_drafts(conn, tmp_path):
    """첫 턴 이름 + 가장 늦은 시각 — 이름 조회 → free_slots → 초안(start) → 끝(합치기 F). 늦은 시각 말이 빠지면
    버린다"""
    conn.commit()
    r = build(
        conn, CLINIC, [S("train", "booking", LOOK, U("x", D("C-00002", WED, "레진", "latest")))]
    )
    last = r[0]["turns"][1]["gold"]["end"]["draft"]["start_range"][0]
    said = "이영희 님 레진, 수요일 마지막 빈 시각으로 초안 잡아 줘"
    turn = U(
        said,
        C("free_slots", date=WED, procedure="레진"),
        C("query_patient", name="이영희"),
        D("C-00002", WED, "레진", last),
        who="이영희",
    ) | {"mode": "latest_first"}
    got = _fix8(conn, tmp_path, [said], [turn], "booking")
    rows = sorted(got["grpo"]["train"] + got["grpo"]["valid"], key=lambda r: r["id"])
    assert [r["target"]["name"] for r in rows[:4]] == [
        "query_patient",
        "free_slots",
        "draft_appointment",
        "done_tools",
    ]
    assert rows[2]["target"]["args"]["start"] == last and len(rows) == 64
    bad = _fix8(conn, tmp_path, ["이영희 님 레진, 수요일로 초안 잡아 줘"], [turn], "booking")
    assert bad["dropped"]["가장 늦은 시각 예약 요청에 그 말이 없음"] == 16


def test_fix9_late_booking_ends_after_many_or_no_match(conn, tmp_path):
    """이름 + 가장 늦은 시각 예약인데 이름 조회가 여러 명·0명 — 이름 조회 → 끝(합치기 F — 빈 시간을 보지 않는다. 첫
    턴, 앞 턴이 다른 환자 조회인 뒤 턴 모두). 늦은 시각 말이 빠지거나 이름이 한 명이면 버린다. 뒤 턴의 짝(한 명)은
    이름 조회 → 빈 시간 → 조회 결과 차트로 초안"""
    path = conn.execute("SELECT file FROM pragma_database_list WHERE name = 'source'").fetchone()[
        0
    ]
    s = sqlite3.connect(path)
    s.executemany(
        "INSERT INTO emr_patients (id, chart_no, name, birth_date, sex, phone, registered_at,"
        " recall_cycle_months) VALUES (?, ?, '오동명', '1985-03-03', 'M', '010-9', '2024-01-01', 6)",
        [(21, "C-00021"), (22, "C-00022")],
    )
    s.commit()
    s.close()
    look = C("free_slots", date=WED, procedure="레진")
    path3 = ["query_patient", "done_tools"]
    for name in ("오동명", "없는이"):
        said = f"{name} 님 레진, 수요일 마지막 빈 시각으로 초안 잡아 줘"
        turn = U(said, look, C("query_patient", name=name)) | {"mode": "late_end"}
        got = _fix8(conn, tmp_path, [said], [turn], tag="fix9")
        rows = sorted(got["grpo"]["train"] + got["grpo"]["valid"], key=lambda r: r["id"])
        assert [r["target"]["name"] for r in rows] == path3 * 16, name
        assert rows[0]["target"]["args"] == {"name": name}
        assert rows[1]["gold_turn"]["tools"] == ["query_patient"]
        assert rows[1]["gold_turn"]["end"] is None
        mark = "#open" if name == "오동명" else "#none"
        assert ex.kinds.prior_of(rows[1]) == [f"query_patient{mark}"]
        plain = f"{name} 님 레진, 수요일로 초안 잡아 줘"
        bad = _fix8(conn, tmp_path, [plain], [turn], tag="fix9")
        why = "가장 늦은 시각·N시 이후 예약 요청의 의도가 뼈대와 다름"
        assert not bad["scenarios"] and bad["dropped"][why] == 16
    # 뒤 턴 — 앞 턴이 다른 환자(C-00002)의 차트 조회: 앞 턴 줄은 쓰지 않고 같은 길로 끝
    said = "오동명 님 레진, 수요일 마지막 빈 시각으로 초안 잡아 줘"
    turn = U(said, look, C("query_patient", name="오동명")) | {"mode": "late_end"}
    got = _fix8(conn, tmp_path, [LOOK["user"], said], [LOOK, turn], tag="fix9")
    rows = sorted(got["grpo"]["train"] + got["grpo"]["valid"], key=lambda r: r["id"])
    assert [r["target"]["name"] for r in rows] == path3 * 16
    assert ex.kinds.prior_of(rows[1]) == ["query_patient#open"]
    one = "김철수 님 레진, 수요일 마지막 빈 시각으로 초안 잡아 줘"
    turn = U(one, look, C("query_patient", name="김철수")) | {"mode": "late_end"}
    bad = _fix8(conn, tmp_path, [LOOK["user"], one], [LOOK, turn], tag="fix9")
    assert not bad["scenarios"] and bad["dropped"]["동명이인이 한 명으로 가려짐"] == 16
    # 짝 — 같은 앞 대화에서 이름이 한 명: 빈 시간 → 이름 조회 → 조회 결과 차트로 그 시각 초안
    seen = U("C-00001 환자 봐 줘", C("query_patient", chart_no="C-00001"))
    r = build(
        conn, CLINIC, [S("train", "booking", seen, U("x", D("C-00001", WED, "레진", "latest")))]
    )
    last = r[0]["turns"][1]["gold"]["end"]["draft"]["start_range"][0]
    turn = U(
        one, look, C("query_patient", name="김철수"), D("C-00001", WED, "레진", last), who="김철수"
    ) | {"mode": "latest_first"}
    got = _fix8(conn, tmp_path, [LOOK["user"], one], [LOOK, turn], "booking", tag="fix9")
    rows = sorted(got["grpo"]["train"] + got["grpo"]["valid"], key=lambda r: r["id"])
    assert [r["target"]["name"] for r in rows[:4]] == [
        "query_patient",
        "free_slots",
        "draft_appointment",
        "done_tools",
    ]
    assert rows[2]["target"]["args"]["chart_no"] == "C-00001"
    assert rows[2]["target"]["args"]["start"] == last and len(rows) == 64


def test_pick_prep_more_only_old_thin_first_turn_of_that_tool():
    """5차 — 둘째 변형도 쓰는 뼈대는 앞 단계 쉬운 유형 중 첫 턴이 준비표·문서 질문 하나인 것만, 같은 seed면 같다"""

    def sk(i, tool, type_="lookup", tags=()):
        return {
            "id": i,
            "type": type_,
            "tags": list(tags),
            "plan": [0, 0, {"calls": [{"tool": tool}]}],
        }

    sks = [
        sk("a", "prep_rows"),
        sk("b", "prep_rows", tags=[ex.sks.FIX3]),  # 변형을 이미 다 쓰는 단계
        sk("c", "ask_records", "delegate"),
        sk("d", "query_patient"),
        sk("e", "prep_rows"),
    ]
    got = ex.pick_prep_more(sks, {"e"}, seed=7)
    assert got == {"a": 3, "c": 2} and ex.pick_prep_more(sks, {"e"}, seed=7) == got


def test_late_problem_same_tooth_word_and_first_slot_after_failed_list():
    """같은 치아 조회 말에 "치아"가 없거나, 실패한 빈 시간 답 뒤 "맨 앞 칸"이면 버린다(5차 최종 리뷰 ②③)"""

    def t(tools, **args):
        return {"gold": {"tools": tools, "args": args}}

    tooth = {"turns": [t(["query_charts"], chart_no="C-1", same_tooth=True)]}
    assert ex.late_problem(tooth, ["C-1 같은 치아에 기록 있어?"], set()) is None
    assert ex.late_problem(tooth, ["C-1 스케일링 다음 기록 있어?"], set())
    slots = {"turns": [t(["free_slots"]), t(["draft_appointment"])]}
    users = ["빈 시간 봐 줘", "맨 앞 시간으로 잡아 줘"]
    assert ex.late_problem(slots, users, set()) is None
    assert ex.late_problem(slots, users, {0})
    assert ex.late_problem(slots, ["빈 시간 봐 줘", "3시로 해 줘"], {0}) is None


def _pool_case(conn, tmp_path, monkeypatch, mode):
    """보강 11단계 꼬리표 예약·거절 뼈대(변형 4개) — SFT 빌드와 풀 빌드(mode) 결과"""
    monkeypatch.setattr(ex, "THIN_TYPES", ())
    conn.commit()
    sks = [sk for sk in _sks(conn) if sk["type"] in ("booking", "refuse")]
    for sk in sks:
        sk["tags"] = [ex.sks.FIX11]
    cache = {}
    for sk in sks:
        [base] = KINDS[sk["type"]][2]
        variants = [
            {"turns": [{"user": u + "~" * v, "reply": r} for u, r in base]} for v in range(4)
        ]
        cache[sk["id"]] = {"output": {"variants": variants}, "cards": [[] for _ in base]}
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    sft = ex.build(sks, cache, seed=7, simple=True, **kw)
    return sks, sft, ex.build(sks, cache, seed=7, simple=True, pool_mode=mode, **kw)


def _ids(out, side=None):
    sides = (side,) if side else ("train", "valid")
    return {r["id"] for s in sides for r in out["grpo"][s]}


def _variant(row_id):
    return int(row_id.split(":")[0].rsplit("-", 1)[1])


def test_pool_a_takes_only_variants_after_the_cap(conn, tmp_path, monkeypatch):
    """풀 A = SFT 빌드가 변형 상한으로 버린 변형 — SFT 줄과 id가 겹치지 않고, 분할은 SFT 빌드의 뼈대 분할 그대로"""
    sks, sft, pool = _pool_case(conn, tmp_path, monkeypatch, "A")
    assert _ids(pool) and not _ids(pool) & _ids(sft)
    assert {_variant(i) for i in _ids(sft)} <= {1, 2} and {_variant(i) for i in _ids(pool)} <= {
        3,
        4,
    }
    for side in ("train", "valid"):
        assert {_skeleton({"id": i}) for i in _ids(pool, side)} <= {
            sk["id"] for sk in sks
        } and not {_skeleton({"id": i}) for i in _ids(pool, side)} & {
            _skeleton({"id": i}) for i in _ids(sft, "valid" if side == "train" else "train")
        }


def test_pool_c_uses_every_variant_and_its_own_split(conn, tmp_path, monkeypatch):
    """풀 C = 뼈대 전부의 변형 전부(변형 상한 없음), 분할은 GRPO6_VALID_STAGE"""
    sks, _sft, pool = _pool_case(conn, tmp_path, monkeypatch, "C")
    assert {_variant(i) for i in _ids(pool)} == {1, 2, 3, 4}
    want = ex.pick_valid(sks, 7, ex.GRPO6_VALID_STAGE)
    assert {_skeleton({"id": i}) for i in _ids(pool, "valid")} <= want
    assert not {_skeleton({"id": i}) for i in _ids(pool, "train")} & want


def test_pool_c_keeps_one_turn_skeleton_rows(conn, tmp_path, monkeypatch):
    """풀 C의 한 턴짜리 뼈대(문서 질문)는 쉬운 첫 턴 줄도 남긴다 — 없으면 그 뼈대의 줄이 0"""
    monkeypatch.setattr(ex, "THIN_TYPES", ())
    conn.commit()
    sks = [sk for sk in _sks(conn) if sk["type"] == "delegate"]
    for sk in sks:
        sk["tags"] = [ex.sks.FIX2]
    cache = {e["item"]: e for e in _cache(sks)}
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    pool = ex.build(sks, cache, seed=7, simple=True, pool_mode="C", **kw)
    rows = pool["grpo"]["train"] + pool["grpo"]["valid"]
    assert {r["target"]["name"] for r in rows} >= {"ask_records"}

"""툴콜링 학습 예(evaluation/finetune/tools/examples.py, 튜닝 설계 §5.2·§6.2) — 손으로 만든 source(emr_bridge
테스트)에 뼈대와 말투 캐시를 손으로 만들어 SFT·GRPO 줄과 train 정답을 만든다."""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import json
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
    monkeypatch.setattr(ex, "drop_shared_valid", lambda out: 0)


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


def test_drops_variant_whose_gold_call_fails(conn, tmp_path):
    """정답 호출이 실제 도구에서 실패하면(토요일 13:00 — 정답의 pm은 13:00부터, 도구의 오후는 점심 끝 14:00부터)
    그 변형은 버린다 — 목표(done_tools)가 정답과 어긋난 예를 만들지 않게"""
    conn.commit()
    sat = U("이영희 토요일 오후 레진 잡아 줘", D("C-00002", "2026-12-05", "레진", "pm"))
    plan = S("train", "booking", LOOK, sat)
    [built] = build(conn, CLINIC, [plan])
    assert built["turns"][1]["gold"]["end"]["draft"]["start_range"] == ["13:00", "13:00"]
    sk = {
        "id": "tr-001",
        "type": "booking",
        "today": CLINIC.today.isoformat(),
        "plan": json.loads(json.dumps(list(plan))),
        "must": [{"date_words": []}, {"date_words": []}],
        "turns": built["turns"],
    }
    turns = [
        {"user": "C-00002 봐 줘", "reply": "이영희 님입니다."},
        {"user": sat["user"], "reply": "네."},
    ]
    cache = {
        "tr-001": {"item": "tr-001", "output": {"variants": [{"turns": turns}]}, "cards": [[], []]}
    }
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    got = ex.build([sk], cache, seed=7, **kw)
    assert got["scenarios"] == [] and got["sft"] == {"train": [], "valid": []}
    assert list(got["dropped"]) == ["정답 호출 실패(draft_appointment)"]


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
    sks[0]["tags"] = [ex.FIX2]  # tr-001 조회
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

    def row(said):
        return {"messages": [{}, {"content": f"앞\n이번 말: {said}"}]}

    out = {
        "sft": {"train": [row("가")], "valid": [row("가"), row("나")]},
        "grpo": {"train": [{}], "valid": [{"id": 1}, {"id": 2}]},
    }
    assert REAL_DROP(out) == 1
    assert [r["messages"][1]["content"] for r in out["sft"]["valid"]] == ["앞\n이번 말: 나"]
    assert out["grpo"]["valid"] == [{"id": 2}]

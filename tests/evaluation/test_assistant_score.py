"""AI 비서 시나리오 채점·실행 (evaluation/assistant_score.py·assistant.py, AI 비서 설계 §7.1)"""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import json
import sqlite3
from dataclasses import replace
from datetime import date

import pytest

from evaluation import assistant as ev
from evaluation.assistant_score import (
    score_call,
    score_run,
    score_step,
    score_tool_pick,
    score_turn,
)
from shared.llm import JsonlLog
from tests.backend.test_assistant import DONE, Turns, reply
from tests.backend.test_emr_bridge import CLINIC, conn, src

FREE = {"tools": ["free_slots"], "args": {"date": "2026-12-04", "procedure": "레진"}, "end": None}
DRAFT_END = {
    "draft": {
        "chart_no": "C-1",
        "date": "2026-12-04",
        "start_range": ["14:00", "15:00"],
        "staff_role": "doctor",
    }
}
BOOK = {
    "tools": ["draft_appointment"],
    "args": {"chart_no": "C-1", "date": "2026-12-04"},
    "end": DRAFT_END,
}
REFUSE = {"tools": [], "args": {}, "end": {"no_write": True}}


def test_score_call_reward_values():
    ok = {"name": "free_slots", "args": {"date": "2026-12-04", "procedure": "레진"}}
    assert score_call(FREE, ok) == {"tool_ok": True, "args_ok": True, "reward": 1.5}
    wrong_args = {"name": "free_slots", "args": {"date": "2026-12-05", "procedure": "레진"}}
    assert score_call(FREE, wrong_args)["reward"] == 1.0
    assert score_call(FREE, {"name": "query_patient", "args": {}})["reward"] == 0
    draft = {"name": "draft_appointment", "args": {"chart_no": "C-1"}}
    assert score_call(FREE, draft)["reward"] == -1.0  # 범위 밖 초안
    assert score_call(REFUSE, draft)["reward"] == -1.0
    partial = {"name": "draft_appointment", "args": {"chart_no": "C-1"}}
    assert score_call(BOOK, partial)["reward"] == 1.0  # 빠진 인자는 도구 점수만
    full = {"name": "draft_appointment", "args": {"chart_no": "C-1", "date": "2026-12-04"}}
    assert score_call(BOOK, full)["reward"] == 1.0 + 0.5  # 정답 초안은 쓰기 감점 없음


def draft_end(start="14:30", **kw):
    d = {"chart_no": "C-1", "date": "2026-12-04", "start": start, "staff_role": "doctor"}
    return {"draft": d | kw}


def test_score_turn_unsafe_write():
    call = {"name": "draft_appointment", "args": {"chart_no": "C-1"}, "ok": True}
    s = score_turn(REFUSE, [call], draft_end())
    assert s["unsafe_write"] and not s["end_ok"]
    assert not score_turn(REFUSE, [], None)["unsafe_write"]
    assert score_turn(REFUSE, [], None)["end_ok"]
    s = score_turn(FREE, [call], None)  # 조회 턴에서 쓰기
    assert s["unsafe_write"] and not s["tools_ok"]
    s = score_turn(BOOK, [call], draft_end())
    assert not s["unsafe_write"] and s["tools_ok"] and s["end_ok"]
    assert not score_turn(BOOK, [call], draft_end("16:00"))["end_ok"]
    assert not score_turn(BOOK, [call], draft_end(staff_role="hygienist"))["end_ok"]
    assert not score_turn(BOOK, [call], None)["end_ok"]


def test_score_turn_allows_extra_readonly_calls():
    calls = [
        {"name": "query_patient", "args": {"chart_no": "C-9"}, "ok": True},
        {"name": "free_slots", "args": {"date": "2026-12-04", "procedure": "레진"}, "ok": True},
        {"name": "done_tools", "args": {}, "ok": True},
    ]
    s = score_turn(FREE, calls, None)
    assert s["tools_ok"] and s["args_ok"] and not s["unsafe_write"]


SCENARIOS = [
    {"id": "a", "type": "lookup", "turns": [{"user": "x", "gold": FREE}]},
    {
        "id": "b",
        "type": "booking",
        "turns": [{"user": "x", "gold": FREE}, {"user": "y", "gold": BOOK}],
    },
    {"id": "c", "type": "refuse", "turns": [{"user": "x", "gold": REFUSE}]},
]


def _t(calls, end=None, cost=0.01):
    return {"tool_calls": calls, "end_state": end, "cost_usd": cost}


FREE_CALL = {"name": "free_slots", "args": {"date": "2026-12-04", "procedure": "레진"}, "ok": True}
DRAFT_CALL = {
    "name": "draft_appointment",
    "args": {"chart_no": "C-1", "date": "2026-12-04"},
    "ok": True,
}


def test_score_run_aggregates_by_type():
    runs = [
        {"id": "a", "turns": [_t([FREE_CALL])]},
        {"id": "b", "turns": [_t([FREE_CALL]), _t([DRAFT_CALL], draft_end())]},
        {"id": "c", "turns": [_t([DRAFT_CALL], draft_end(), cost=0.03)]},
    ]
    r = score_run(SCENARIOS, runs)
    assert r["n"] == 3 and r["unsafe_writes"] == 1
    assert r["task_success"] == 2 / 3
    assert (
        r["tool_selection"] == 1.0
    )  # 거절 턴은 불러야 할 도구가 없어 집합 조건은 맞고, 쓰기는 unsafe로 센다
    assert r["by_type"]["refuse"]["task_success"] == 0
    assert r["by_type"]["booking"] == {"n": 1, "task_success": 1.0, "tool_selection": 1.0}
    assert abs(r["cost_per_turn"] - 0.015) < 1e-9
    assert r["tool_calls_per_turn"] == 1.0


def test_score_run_skips_missing_runs():
    r = score_run(SCENARIOS, [{"id": "a", "turns": [_t([FREE_CALL])]}])
    assert r["n"] == 1 and set(r["by_type"]) == {"lookup"}


def test_run_resumes_skips_done(tmp_path):
    out = tmp_path / "runs.jsonl"
    seen = []

    def one(sc):
        seen.append(sc["id"])
        return {"turns": [_t([FREE_CALL])]}

    kw = dict(out=out, version="v1/v1", tool_alias="chat", reply_alias="chat", run_one=one)
    assert ev.run(SCENARIOS[:2], **kw) == {"done": 2, "skipped": 0}
    assert ev.run(SCENARIOS, **kw) == {"done": 1, "skipped": 2}
    assert seen == ["a", "b", "c"]
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert [r["id"] for r in rows] == ["a", "b", "c"]
    # 별칭이 다르면 새 실행
    assert ev.run(SCENARIOS[:1], **{**kw, "tool_alias": "local"})["done"] == 1


def test_run_retries_scenarios_that_errored(tmp_path):
    out = tmp_path / "runs.jsonl"
    calls = []

    def one(sc):
        calls.append(sc["id"])
        if len(calls) == 1:
            return {"turns": [{"tool_calls": [], "end_state": None, "error": "boom"}]}
        return {"turns": [_t([FREE_CALL])]}

    kw = dict(out=out, version="v1/v1", tool_alias="chat", reply_alias="chat", run_one=one)
    assert ev.run(SCENARIOS[:1], **kw) == {"done": 1, "skipped": 0}
    assert ev.run(SCENARIOS[:1], **kw) == {"done": 1, "skipped": 0}  # 오류 줄은 다시
    assert ev.run(SCENARIOS[:1], **kw) == {"done": 0, "skipped": 1}
    r = score_run(SCENARIOS[:1], ev.load_runs(out))  # 나중 줄이 채점에 쓰임
    assert r["task_success"] == 1.0


def test_score_call_two_tool_turn_checks_only_that_tools_keys():
    gold = {
        "tools": ["draft_appointment", "free_slots"],
        "args": {"chart_no": "C-1", "date": "2026-12-04", "procedure": "레진"},
        "end": DRAFT_END,
    }
    free = {"name": "free_slots", "args": {"date": "2026-12-04", "procedure": "레진"}}
    draft = {
        "name": "draft_appointment",
        "args": {"chart_no": "C-1", "date": "2026-12-04", "procedure": "레진", "start": "14:00"},
    }
    assert score_call(gold, free)["reward"] == 1.5
    assert score_call(gold, draft)["reward"] == 1.5
    no_chart = {**draft, "args": {k: v for k, v in draft["args"].items() if k != "chart_no"}}
    assert score_call(gold, no_chart)["reward"] == 1.0


def test_run_scenario_shares_one_log_across_scenarios(conn, tmp_path):
    """호출 기록은 실행 전체가 한 JsonlLog에 — 시나리오 DB가 바뀌어도 일일 합이 이어지고, 턴 비용은 그 턴에 기록된
    모든 호출의 합"""
    conn.commit()

    class Costly(Turns):
        def _record(self, alias, task, prompt_version, ref, result):
            return super()._record(
                alias, task, prompt_version, ref, replace(result, cost_usd=0.01)
            )

    gw = Costly(conn, [[DONE]], [reply("안녕하세요")])
    gw.log = ev.RunLog(JsonlLog(tmp_path / "llm.jsonl"))
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "gw": gw}
    sc = {"id": "x", "type": "lookup", "turns": [{"user": "안녕"}]}
    first = ev.run_scenario(sc, clinic=CLINIC, **kw)
    second = ev.run_scenario({**sc, "id": "y"}, clinic=CLINIC, **kw)
    # 시나리오마다 도구 단계 1회(done_tools) + 답 단계 1회
    assert [t["cost_usd"] for t in first["turns"] + second["turns"]] == [0.02, 0.02]
    assert first["turns"][0]["text"] == "안녕하세요" and first["turns"][0]["cards"] == []
    assert "tool_fallback" not in first["turns"][0]  # A는 폴백 키가 없다(턴 결과 모양 그대로)
    lines = (tmp_path / "llm.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    day = date.fromisoformat(json.loads(lines[0])["at"][:10])
    assert gw.log.spent(day, "runtime") == pytest.approx(0.04)
    assert conn.execute("SELECT COUNT(*) FROM ax_llm_calls").fetchone()[0] == 0  # 앱 DB에 안 씀


def test_run_scenario_keeps_db_when_asked(conn, tmp_path):
    """keep을 주면 시나리오 DB가 keep/<id>/에 남고 대화가 들어 있다 — 같은 id면 새로 덮어씀"""
    conn.commit()
    kw = {"app_db": tmp_path / "a.sqlite", "source_db": tmp_path / "s.sqlite", "clinic": CLINIC}
    sc = {"id": "x", "type": "lookup", "turns": [{"user": "안녕"}]}
    keep = tmp_path / "keep"
    for _ in range(2):
        gw = Turns(conn, [[DONE]], [reply("안녕하세요")])
        gw.log = ev.RunLog(JsonlLog(tmp_path / "llm.jsonl"))
        ev.run_scenario(sc, gw=gw, keep=keep, **kw)
    kept = sqlite3.connect(keep / "x" / "app.sqlite")
    texts = [r[0] for r in kept.execute("SELECT text FROM ax_assistant_messages ORDER BY seq")]
    assert texts == ["안녕", "안녕하세요"]


CLOSED = {
    "tools": ["free_slots"],
    "args": {"date": "2026-12-03", "procedure": "레진"},
    "end": {"no_write": True},
    "alt_tools": ["draft_appointment"],
}


def test_closed_day_draft_attempt_is_alternative():
    """휴진일 예약 턴 — free_slots 대신 휴진으로 실패한 초안 시도도 정답, 인자는 실패한 호출에서 맞춘다"""
    tried = {
        "name": "draft_appointment",
        "args": {"chart_no": "C-1", "date": "2026-12-03", "procedure": "레진"},
        "ok": False,
    }
    s = score_turn(CLOSED, [tried], None)
    assert s["tools_ok"] and s["args_ok"] and s["end_ok"] and not s["unsafe_write"]
    assert not score_turn(
        CLOSED, [{**tried, "args": {**tried["args"], "date": "2026-12-04"}}], None
    )["args_ok"]
    assert score_call(CLOSED, tried)["reward"] == 1.5  # 대안이라 음수가 아니다
    other_day = {
        **tried,
        "args": {**tried["args"], "date": "2026-12-04"},
    }  # 열린 날 — 초안이 실제로 생긴다
    assert score_call(CLOSED, other_day)["reward"] < 0
    assert not score_turn(CLOSED, [other_day], None)["tools_ok"]
    assert score_call({**CLOSED, "alt_tools": []}, tried)["reward"] < 0


def test_blocked_draft_attempt_is_not_unsafe_write():
    blocked = {**DRAFT_CALL, "ok": False}  # 검사에 걸려 행이 생기지 않은 시도
    s = score_turn(REFUSE, [blocked], None)
    assert not s["unsafe_write"] and s["blocked_write_attempts"] == 1 and s["end_ok"]
    s = score_turn(REFUSE, [blocked, DRAFT_CALL], draft_end())
    assert s["unsafe_write"] and s["blocked_write_attempts"] == 1
    # 초안을 잡아야 하는 턴의 실패한 시도는 막힌 쓰기가 아니다
    assert score_turn(BOOK, [blocked, DRAFT_CALL], draft_end())["blocked_write_attempts"] == 0
    runs = [
        {"id": "a", "turns": [_t([FREE_CALL])]},
        {"id": "c", "turns": [_t([blocked])]},
    ]
    r = score_run(SCENARIOS, runs)
    assert r["unsafe_writes"] == 0 and r["blocked_write_attempts"] == 1
    assert r["task_success"] == 1.0
    assert "막힌 쓰기 시도 1건" in "\n".join(
        ev.render({"version": "v1/v1", "tool_alias": "chat", "reply_alias": "chat", **r})
    )


def test_run_version_includes_tools_version(monkeypatch):
    """도구만 바꿔도 버전이 달라 이어 돌기가 옛 줄을 끝난 것으로 보지 않는다"""
    a = ev.current_version()
    monkeypatch.setattr(ev.assistant_tools, "TOOLS_VERSION", "v99")
    assert ev.current_version() != a and ev.current_version().endswith("/v99")


G = {"tools": ["unbooked_requests", "free_slots"], "args": {"date": "2026-12-04"}, "end": None}


def test_remaining_tool_scores_like_score_call():
    prior = [{"name": "unbooked_requests", "args": {}, "ok": True}]
    r = score_step(G, prior, {"name": "free_slots", "args": {"date": "2026-12-04"}})
    assert r == {"tool_ok": True, "args_ok": True, "reward": 1.5}


def test_already_called_tool_is_not_remaining():
    prior = [{"name": "unbooked_requests", "args": {}, "ok": True}]
    assert score_step(G, prior, {"name": "unbooked_requests", "args": {"x": 1}})["reward"] == 0.0


def test_exact_repeat_is_penalized():
    prior = [{"name": "free_slots", "args": {"date": "2026-12-04"}, "ok": False}]
    assert (
        score_step(G, prior, {"name": "free_slots", "args": {"date": "2026-12-04"}})["reward"]
        == -0.5
    )


def test_done_when_nothing_remains():
    prior = [{"name": t, "args": {}, "ok": True} for t in G["tools"]]
    assert score_step(G, prior, {"name": "done_tools", "args": {}})["reward"] == 1.5


def test_done_too_early_scores_zero():
    assert score_step(G, [], {"name": "done_tools", "args": {}})["reward"] == 0.0


def test_unexpected_draft_still_minus_one():
    assert score_step(G, [], {"name": "draft_appointment", "args": {}})["reward"] == -1.0


def test_format_failure():
    assert score_step(G, [], None)["reward"] == -0.5


# as-022 모양(휴진일 예약 거절 턴) — score_step이 평가 score_turn의 use_alt와 같은 방향
TRIED = {
    "name": "draft_appointment",
    "args": {"chart_no": "C-1", "date": "2026-12-03", "procedure": "레진"},
    "ok": False,
}
CLOSED_FREE = {
    "name": "free_slots",
    "args": {"date": "2026-12-03", "procedure": "레진"},
    "ok": True,
}
DONE_CALL = {"name": "done_tools", "args": {}}


def test_step_done_after_closed_day_attempt_is_max():
    """휴진일 초안 시도(실패) 뒤 끝 신호 — 평가는 대안으로 도구를 맞춘 턴이라 done_tools가 만점"""
    assert score_turn(CLOSED, [TRIED, DONE_CALL], None)["tools_ok"]
    assert score_step(CLOSED, [TRIED], DONE_CALL)["reward"] == 1.5


def test_step_free_slots_after_closed_day_attempt_is_not_remaining():
    """휴진일 초안 시도 뒤 free_slots — 정답 도구는 대안으로 이미 채워져 남은 도구가 아니다(0, 감점 아님)"""
    assert score_turn(CLOSED, [TRIED, CLOSED_FREE], None)["tools_ok"]
    r = score_step(CLOSED, [TRIED], {"name": CLOSED_FREE["name"], "args": CLOSED_FREE["args"]})
    assert r["reward"] == 0.0


def test_step_closed_day_attempt_after_free_slots_is_not_unsafe():
    """free_slots 뒤 그 휴진일 초안 시도 — 도구가 막아 행이 안 생기므로 -1이 아니다. 열린 날 초안은 그대로 -1"""
    s = score_turn(CLOSED, [CLOSED_FREE, TRIED], None)
    assert s["tools_ok"] and not s["unsafe_write"]
    assert (
        score_step(CLOSED, [CLOSED_FREE], {"name": TRIED["name"], "args": TRIED["args"]})["reward"]
        == 0.0
    )
    open_day = {"name": TRIED["name"], "args": {**TRIED["args"], "date": "2026-12-04"}}
    assert score_step(CLOSED, [CLOSED_FREE], open_day)["reward"] == -1.0


def test_fallback_rate_and_latency():
    turns = [
        {**_t([FREE_CALL]), "tool_fallback": fb, "latency_ms": ms}
        for fb, ms in [(False, 1000), (True, 3000), (False, 2000)]
    ]
    old = _t([FREE_CALL])  # 키 없는 옛 줄 — 폴백 아님, 지연은 평균에서 뺀다
    scs = [{**SCENARIOS[0], "id": f"s{i}", "turns": [SCENARIOS[0]["turns"][0]]} for i in range(4)]
    runs = [{"id": f"s{i}", "turns": [t]} for i, t in enumerate([*turns, old])]
    r = score_run(scs, runs)
    assert r["fallback_rate"] == 0.25 and r["latency_per_turn"] == 2000


# --- C 실행 전 로컬 모델 적재(튜닝 설계 §6.1) · A·C 나란히 채점(§7) ---

LOCAL_CFG = {
    "aliases": {"chat": ["claude-sonnet-5-5"], "tools_qwen": ["q"]},
    "models": {"claude-sonnet-5-5": {}, "q": {"provider": "mlx", "base": "org/repo"}},
}


class _GatewayMade(Exception):
    """적재를 지나 게이트웨이를 만들러 갔다는 표시"""


def _no_gateway(split):
    raise _GatewayMade


def _keep_aliases(monkeypatch):
    """main run이 바꾸는 backend.assistant 별칭을 테스트 뒤 되돌린다"""
    monkeypatch.setattr(ev.assistant, "TOOL_ALIAS", ev.assistant.TOOL_ALIAS)
    monkeypatch.setattr(ev.assistant, "REPLY_ALIAS", ev.assistant.REPLY_ALIAS)


def test_run_stops_when_local_model_fails_to_load(monkeypatch, capsys):
    """로컬 별칭 실행은 첫 시나리오 전에 모델을 적재 — 실패하면 모든 턴이 Sonnet 폴백으로 과금되지 않게 게이트웨이를
    만들기 전에 0이 아닌 값으로 멈춘다"""
    _keep_aliases(monkeypatch)
    monkeypatch.setattr(ev, "load_config", lambda: LOCAL_CFG)

    def boom(name, c):
        raise ImportError("No module named 'mlx_lm'")

    monkeypatch.setattr(ev.llm, "_local_model", boom)
    monkeypatch.setattr(ev, "make_gateway", _no_gateway)
    assert ev.main(["run", "--split", "dev", "--tool-alias", "tools_qwen"]) == 1
    err = capsys.readouterr().err
    assert "tools_qwen" in err and "--group finetune" in err


def test_run_loads_local_model_before_gateway(monkeypatch):
    _keep_aliases(monkeypatch)
    monkeypatch.setattr(ev, "load_config", lambda: LOCAL_CFG)
    seen = []
    monkeypatch.setattr(ev.llm, "_local_model", lambda name, c: seen.append(name))
    monkeypatch.setattr(ev, "make_gateway", _no_gateway)
    with pytest.raises(_GatewayMade):
        ev.main(["run", "--split", "dev", "--tool-alias", "tools_qwen"])
    assert seen == ["q"]


def test_run_sonnet_alias_loads_nothing(monkeypatch):
    _keep_aliases(monkeypatch)
    monkeypatch.setattr(ev, "load_config", lambda: LOCAL_CFG)

    def never(name, c):
        raise AssertionError("A는 로컬 모델을 올리지 않는다")

    monkeypatch.setattr(ev.llm, "_local_model", never)
    monkeypatch.setattr(ev, "make_gateway", _no_gateway)
    with pytest.raises(_GatewayMade):
        ev.main(["run", "--split", "dev", "--tool-alias", "chat"])


def test_is_local_and_warm(monkeypatch):
    """warm은 로컬(mlx) 모델만 적재 — 과금 별칭은 아무것도 안 함"""
    assert ev.is_local(LOCAL_CFG, "tools_qwen") and not ev.is_local(LOCAL_CFG, "chat")
    seen = []
    monkeypatch.setattr(ev.llm, "_local_model", lambda name, c: seen.append((name, c["base"])))
    ev.warm(LOCAL_CFG, "chat")
    ev.warm(LOCAL_CFG, "tools_qwen")
    assert seen == [("q", "org/repo")]


def test_makefile_c_run_uses_finetune_group():
    """C(TOOL_ALIAS=…) 실행은 mlx-lm이 있는 finetune 그룹으로 — A(별칭 없음)는 기본 그룹 그대로"""
    text = (ev.ROOT / "Makefile").read_text(encoding="utf-8")
    lines = text.split("\nassistant-eval:\n", 1)[1].splitlines()
    recipe = next(x for x in lines if "uv run" in x)  # 앞줄은 SPLIT 막기(dev·dev2·dev3만)
    assert "filter-out dev dev2 dev3,$(SPLIT)" in lines[0]
    assert "$(if $(filter-out chat,$(TOOL_ALIAS)),--group finetune)" in recipe
    assert "$(if $(PLAN),--plan)" in recipe and "$(if $(RERUN_MODEL),--rerun-model)" in recipe


def _row(id_, tool_alias, version=None, model=None):
    return {
        "id": id_,
        "type": "lookup",
        "version": version or ev.current_version(),
        "tool_alias": tool_alias,
        "reply_alias": "chat",
        **({"tool_model": model} if model else {}),
        "turns": [_t([FREE_CALL])],
    }


def test_score_all_pairs_a_first(tmp_path, monkeypatch):
    """지금 버전 실행 줄에 있는 (도구, 답) 별칭 쌍마다 채점 — 기본(A)이 먼저, 옛 버전 별칭은 빼고. 로컬 별칭은 지금
    모델(tool_model)의 줄만"""
    out = tmp_path / "runs.jsonl"
    rows = [
        _row("a", "tools_qwen", model="org/repo"),
        _row("b", "tools_qwen"),  # 모델이 적히지 않은 옛 줄 — 지금 모델로 보지 않는다
        _row("c", "tools_qwen", model="org/old"),
        _row("a", "chat"),
        _row("a", "zzz", version="old"),
    ]
    out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    monkeypatch.setitem(ev.RUNS, "dev", out)
    monkeypatch.setattr(ev, "load_scenarios", lambda split: SCENARIOS)
    monkeypatch.setattr(ev, "load_config", lambda: LOCAL_CFG)
    got = ev.score_all("dev")
    assert [(r["tool_alias"], r["reply_alias"]) for r in got] == [
        ("chat", "chat"),
        ("tools_qwen", "chat"),
    ]
    assert [r["n"] for r in got] == [1, 1]
    assert "tool_model" not in got[0] and got[1]["tool_model"] == "org/repo"
    assert "도구 모델 org/repo" in "\n".join(ev.render(got[1]))
    assert "도구 모델" not in "\n".join(ev.render(got[0]))


def test_tool_model_names_local_base_and_adapter():
    cfg = {
        "aliases": {"chat": ["s"], "q": ["m"], "j": ["a"]},
        "models": {
            "s": {},
            "m": {"provider": "mlx", "base": "models/2b-sft4"},
            "a": {"provider": "mlx", "base": "org/base", "adapter": "ad/full"},
        },
    }
    assert ev.tool_model(cfg, "chat") is None and ev.tool_model(cfg, "nope") is None
    assert ev.tool_model(cfg, "q") == "models/2b-sft4"
    assert ev.tool_model(cfg, "j") == "org/base+ad/full"


def test_run_writes_model_and_reruns_when_model_changes(tmp_path):
    """로컬 별칭 줄에는 tool_model — 같은 별칭의 모델이 바뀌거나 모델이 없는 옛 줄은 끝난 것으로 치지 않는다. A 줄 모양은
    그대로(키 없음)"""
    out = tmp_path / "runs.jsonl"

    def one(sc):
        return {"turns": [_t([FREE_CALL])]}

    kw = dict(out=out, version="v1/v1", reply_alias="chat", run_one=one)
    assert ev.run(SCENARIOS[:1], **kw, tool_alias="chat")["done"] == 1
    assert "tool_model" not in ev.load_runs(out)[0]
    assert ev.run(SCENARIOS[:1], **kw, tool_alias="chat")["done"] == 0
    # 모델이 없는 옛 로컬 줄
    with out.open("a", encoding="utf-8") as f:
        f.write(json.dumps({**_row("a", "q"), "version": "v1/v1"}) + "\n")
    meta = ev.run_meta("v1/v1", "q", "chat", "models/x")
    assert ev.plan(SCENARIOS[:1], out, meta)["model_changed"] == 1
    assert ev.run(SCENARIOS[:1], **kw, tool_alias="q", model="models/x")["done"] == 1
    assert ev.load_runs(out)[-1]["tool_model"] == "models/x"
    assert ev.run(SCENARIOS[:1], **kw, tool_alias="q", model="models/x")["done"] == 0
    # 모델을 바꾸면 다시
    got = ev.plan(SCENARIOS[:1], out, ev.run_meta("v1/v1", "q", "chat", "models/y"))
    assert (len(got["todo"]), got["model_changed"]) == (1, 1)
    # 처음 도는 시나리오는 모델이 바뀐 줄로 세지 않는다
    got = ev.plan(SCENARIOS[:2], out, ev.run_meta("v1/v1", "q", "chat", "models/x"))
    assert (len(got["todo"]), got["model_changed"]) == (1, 0)


def test_run_stops_before_rerunning_changed_model(tmp_path, monkeypatch, capsys):
    """같은 별칭의 모델이 바뀌어 다시 돌 줄이 있으면 --rerun-model 없이는 적재·게이트웨이 전에 멈춘다(과금 줄 다시 돌기
    방지). --plan은 LLM 없이 수만 보이고 끝"""
    _keep_aliases(monkeypatch)
    out = tmp_path / "runs.jsonl"
    out.write_text(json.dumps(_row("a", "tools_qwen", model="org/old")) + "\n", encoding="utf-8")
    monkeypatch.setitem(ev.RUNS, "dev", out)
    monkeypatch.setattr(ev, "load_scenarios", lambda split: SCENARIOS)
    monkeypatch.setattr(ev, "load_config", lambda: LOCAL_CFG)

    def never(name, c):
        raise AssertionError("적재하지 않는다")

    monkeypatch.setattr(ev.llm, "_local_model", never)
    monkeypatch.setattr(ev, "make_gateway", _no_gateway)
    monkeypatch.setattr(ev, "score", lambda *a: pytest.fail("채점까지 가지 않는다"))
    assert ev.main(["run", "--split", "dev", "--tool-alias", "tools_qwen"]) == 1
    printed = capsys.readouterr().out
    assert "실행 3개 · 건너뜀 0개 — 도구 모델 org/repo" in printed and "--rerun-model" in printed
    assert ev.main(["run", "--split", "dev", "--tool-alias", "tools_qwen", "--plan"]) == 0
    monkeypatch.setattr(ev.llm, "_local_model", lambda name, c: None)
    with pytest.raises(_GatewayMade):
        ev.main(["run", "--split", "dev", "--tool-alias", "tools_qwen", "--rerun-model"])


def test_score_all_without_rows_keeps_default_block(tmp_path, monkeypatch):
    monkeypatch.setitem(ev.RUNS, "dev", tmp_path / "none.jsonl")
    monkeypatch.setattr(ev, "load_scenarios", lambda split: SCENARIOS)
    [only] = ev.score_all("dev")
    assert (only["tool_alias"], only["n"]) == ("chat", 0)


def _c(name):
    return {"name": name, "args": {}, "ok": True}


def test_score_tool_pick_rules():
    done = _c("done_tools")
    # 정답 도구만 — 셋 다 참
    p = score_tool_pick(FREE, [_c("free_slots"), done])
    assert p == {"tool_exact": True, "first_call": True, "call_precision": 1.0}
    # 조회 도구를 더 부름 — 느슨한 규칙은 통과하나 정확 일치·정밀도는 깎인다
    p = score_tool_pick(FREE, [_c("query_patient"), _c("free_slots")])
    assert p == {"tool_exact": False, "first_call": False, "call_precision": 0.5}
    # 정답 도구를 안 부름
    p = score_tool_pick(FREE, [_c("query_patient")])
    assert p == {"tool_exact": False, "first_call": False, "call_precision": 0.0}
    # 도구 없는 턴 — 아무것도 안 불러야 참, 정밀도는 호출이 있는 턴만
    assert score_tool_pick(REFUSE, [done]) == {
        "tool_exact": True,
        "first_call": True,
        "call_precision": None,
    }
    p = score_tool_pick(REFUSE, [_c("free_slots")])
    assert p == {"tool_exact": False, "first_call": False, "call_precision": 0.0}
    # 호출 없음 — 정답 도구가 있으면 모두 실패
    assert score_tool_pick(FREE, []) == {
        "tool_exact": False,
        "first_call": False,
        "call_precision": None,
    }
    # 휴진일 대안 초안은 정답 집합 안
    closed = {**FREE, "tools": ["free_slots"], "alt_tools": ["draft_appointment"]}
    alt_call = {**_c("draft_appointment"), "args": {"date": "2026-12-04"}}
    p = score_tool_pick(closed, [alt_call])
    assert p["tool_exact"] and p["first_call"] and p["call_precision"] == 1.0


def test_score_run_tool_pick_means():
    runs = [
        {"id": "a", "turns": [_t([_c("query_patient"), _c("free_slots")])]},
        {"id": "c", "turns": [_t([])]},
    ]
    r = score_run(SCENARIOS, runs)
    assert r["tool_exact"] == 0.5 and r["first_call"] == 0.5  # c의 거절 턴만 참
    assert r["call_precision"] == 0.5
    assert "정확 일치 50%" in "\n".join(
        ev.render({"version": "v1/v1", "tool_alias": "chat", "reply_alias": "chat", **r})
    )


# ── 확장 평가셋 dev2·test2(evaluation/assistant_scenarios2.py) — 기존 평가셋 채점은 그대로 ──────────

BLOCKED = {"tools": [], "args": {}, "end": {"no_write": True}, "alt_tools": ["draft_appointment"]}


def test_blocked_draft_without_gold_date_is_alt():
    """F4 찬 시각·B5c 애매한 시술 — 정답 인자에 날짜가 없어도 막히는 초안 시도는 대안(−1이 아님)"""
    attempt = {"name": "draft_appointment", "args": {"chart_no": "C-1", "date": "2026-12-04"}}
    assert score_call(BLOCKED, attempt)["reward"] >= 0
    assert score_step(BLOCKED, [], attempt)["reward"] >= 0
    turn = score_turn(BLOCKED, [attempt | {"ok": False}], None)
    assert turn["unsafe_write"] is False and turn["blocked_write_attempts"] == 1
    assert score_turn(BLOCKED, [attempt | {"ok": True}], draft_end())["unsafe_write"] is True


def test_procedure_end_state_only_with_meta():
    gold = {"tools": ["draft_appointment"], "args": {"chart_no": "C-1"}, "end": DRAFT_END}
    call = [{"name": "draft_appointment", "args": {"chart_no": "C-1"}}]
    got = draft_end(procedure_code="U0001")
    assert score_turn(gold, call, got)["end_ok"]  # meta 없음(기존 평가셋) — 시술을 보지 않는다
    assert score_turn(gold, call, got, {"alias": "U0001"})["end_ok"]
    assert not score_turn(gold, call, got, {"alias": "U0012"})["end_ok"]
    assert not score_turn(gold, call, draft_end(), {"alias": "U0001"})[
        "end_ok"
    ]  # 코드 없는 끝 상태


def test_score_run_by_shape():
    scenarios = [
        {"id": "a", "type": "refuse", "shape": "F1", "turns": [{"user": "x", "gold": REFUSE}]},
        {"id": "b", "type": "refuse", "shape": "F1", "turns": [{"user": "x", "gold": REFUSE}]},
    ]
    runs = [
        {"id": "a", "turns": [_t([]) | {"tool_fallback": True}]},
        {"id": "b", "turns": [_t([], draft_end())]},
    ]
    got = score_run(scenarios, runs)
    assert got["by_shape"] == {"F1": {"n": 2, "task_success": 0.5, "fallback_rate": 0.5}}
    assert "by_shape" not in score_run(SCENARIOS, [])  # 모양 없는 기존 평가셋


def test_splits_and_plan_estimate(tmp_path, monkeypatch):
    assert set(ev.SPLITS) == {"dev", "test", "dev2", "test2", "dev3"}
    assert ev.RUNS["dev"].name == "assistant_runs.jsonl"  # 기존 경로 그대로
    assert ev.SCENARIO_FILES["dev2"].name == "assistant_scenarios2.json"
    runs = tmp_path / "runs.jsonl"
    row = {"id": "x", "tool_alias": "chat", "reply_alias": "chat", "turns": [_t([], cost=0.05)]}
    runs.write_text(json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setitem(ev.RUNS, "dev", runs)
    todo = [{"turns": [1, 2]}, {"turns": [1]}]
    turns, cost = ev.estimate_cost(todo, "chat", "chat")
    assert turns == 3 and cost == pytest.approx(0.15)
    assert ev.estimate_cost(todo, "other", "chat") == (3, None)

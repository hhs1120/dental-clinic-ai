"""round6 순수 함수(evaluation/finetune/tools/round6.py) — 달 닿음·0점 층·보강 대상(4B RL 설계 §2.2·§2.3)"""

import hashlib
import json
import re
from collections import Counter

import pytest

from evaluation.finetune.tools import examples as ex
from evaluation.finetune.tools import kinds
from evaluation.finetune.tools import round6 as r6
from evaluation.finetune.tools import skeletons as sks
from evaluation.finetune.tools.grpo_pick import TOP
from generator.verify import assistant_scenarios as v
from generator.verify.assistant_scenarios import scenario_keys
from tests.evaluation.test_tool_skeletons import (  # noqa: F401 — fixture(conn·rich·src)를 가져와 쓴다
    CLINIC,
    _taken,
    conn,
    rich,
    src,
)

MONTHS = ("2026-07",)  # 시험 전용 달 대역 — 손으로 만든 source의 기준일 범위 안


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def sk(today, days=None, month_arg=None):
    turns = [
        {"user": "x", "gold": {"tools": ["prep_rows"], "args": {"date": d}, "end": None}}
        for d in days or []
    ]
    if month_arg:
        args = {"month": month_arg}
        turns.append({"user": "x", "gold": {"tools": ["recon_days"], "args": args, "end": None}})
    return {"id": "tr-001", "today": today, "turns": turns}


def test_touches_by_answer_day_month_arg_or_window():
    assert r6.touches(sk(today="2026-01-21", days=["2026-01-22"]))
    assert r6.touches(sk(today="2025-12-29", days=["2025-12-30"]))  # 창(다음 주)이 1월에 걸림
    assert r6.touches(sk(today="2025-11-10", month_arg="2026-02"))
    assert not r6.touches(sk(today="2025-11-10", days=["2025-11-12"]))


def test_touches_is_the_verify_predicate():
    assert r6.PROBE_MONTHS is v.PROBE_MONTHS
    for s in (sk("2026-01-21", ["2026-01-22"]), sk("2025-11-10", ["2025-11-12"])):
        assert r6.touches(s) == v.touches_probe_months(s)
    assert not r6.touches(sk("2026-01-21", ["2026-01-22"]), months=("2027-01",))


def _pred(kind, greedy, samples):
    return {
        "id": f"{kind}-{greedy}-{len(samples)}",
        "kind": kind,
        "reward": greedy,
        "samples": samples,
    }


def test_zero_kinds_counts_greedy_and_samples(tmp_path):
    # 탐욕만 맞힌 층은 0점이 아니다
    rows = [
        _pred("zero", 0.0, [0.0, -1.0]),
        _pred("zero", 0.0, [0.0, -1.0]),
        _pred("flat", -1.0, [-1.0, -1.0]),
        _pred("greedy_only", TOP, [0.0, -1.0]),  # 신호는 zero지만 탐욕이 만점
        _pred("mixed", 0.0, [TOP, 0.0]),
        _pred("easy", TOP, [TOP, TOP]),
        _pred("part", 0.0, [0.0, -1.0]),
        _pred("part", 0.0, [TOP, 0.0]),  # 층에 mixed 줄이 하나라도 있으면 제외
    ]
    path = tmp_path / "pool.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    assert r6.zero_kinds(path) == {"zero", "flat"}


def test_fix_targets_only_common_simple_kinds():
    assert r6.fix_targets(
        {"a", "b", "c"}, {"a": 5, "b": 30, "c": 2}, dev_keys={"a", "b"}, gaps={"c"}
    ) == {"a": kinds.RARE_MAX - 5}
    assert r6.fix_targets({"z"}, {}, dev_keys={"z"}, gaps=set()) == {"z": kinds.RARE_MAX}


def test_dev_kinds_matches_dev_situation_and_skips_dev2_gaps():
    from evaluation.finetune.tools import audit

    text = "오늘: 2026-03-02\n이번 말: 내일 빈 시간 알려줘"
    row = {
        "id": "tr-001-1:1",
        "prompt": [{"role": "system", "content": ""}, {"role": "user", "content": text}],
        "tools": [],
        "gold_turn": {"tools": ["free_slots"], "args": {}, "end": None},
        "prior_calls": [],
        "target": {"name": "free_slots", "args": {}},
    }
    kind = kinds.pick_kind(row)
    assert r6.dev_kinds([row], {"as-1:0": kinds.input_text(row)}) == {kind}
    assert r6.dev_kinds([row], {"as-1:0": "오늘: 2026-03-02\n이번 말: 김철수 환자 정보"}) == set()
    gap = next(iter(audit.DEV2_GAPS))
    assert r6.dev_kinds([row], {gap: kinds.input_text(row)}) == set()


# ── 다시 채움·보강 뼈대(§2.2·§2.3) ─────────────────────────────
# 손으로 만든 source(test_tool_skeletons rich)는 기준일이 2026-05-30~07월이라 시험 전용 달 대신 2026-07을 쓴다


@pytest.fixture
def five(rich):  # noqa: F811
    """5차 뼈대 대역(기존 + 균형) — 시험 달 대역(MONTHS)에 닿는 것이 있다"""
    old = sks.skeletons(rich, CLINIC, n=40, seed=3)
    old += sks.balance(rich, CLINIC, old, seed=3)
    built = {b["id"]: b for b in sks.build_skeletons(rich, CLINIC, old)}
    old = [s | {"split": "train", "turns": built[s["id"]]["turns"]} for s in old]
    assert any(r6.touches(s, MONTHS) for s in old)
    return old


def _refill(conn, old, seed=5, holdout=frozenset(), rejects=None):  # noqa: F811
    taken = r6.stage_avoid(_taken(), set(holdout))
    return r6.refill_skeletons(old, conn, CLINIC, taken, seed, months=MONTHS, rejects=rejects)


def test_stage_avoid_adds_holdout_to_patient_keys_only():
    taken = {"patient": {"C-1"}, "day": {"2026-01-02"}, "month": set(), "reserved": {"C-2"}}
    got = r6.stage_avoid(taken, {"C-9"})
    assert got == {**taken, "patient": {"C-1", "C-9"}}
    assert taken["patient"] == {"C-1"}  # 5차 키는 그대로


def test_branch_is_type_and_sorted_tags():
    assert r6.branch({"type": "lookup", "tags": []}) == ("lookup", ())
    assert r6.branch({"type": "booking", "tags": ["recover", "fix3"]}) == (
        "booking",
        ("fix3", "recover"),
    )
    # 보강 단계 꼬리표가 있으면 그 단계 자리만, 갈래 이름이 꼬리표에 든 자리가 앞
    slots = r6.branch_slots("booking", ("fix3", "span_book"))
    assert slots[0] == ("booking", "span_book")
    assert set(slots) <= {s for _st, tag, ss in sks.FIX_STAGES if tag == "fix3" for s in ss}
    assert ("refuse", "write") in r6.branch_slots("refuse", ("write_refuse",))


def test_refill_one_per_dropped_skeleton_same_branch_outside_months(rich, five):  # noqa: F811
    rejects = Counter()
    new = _refill(rich, five, rejects=rejects)
    dropped = {s["id"]: s for s in five if r6.touches(s, MONTHS)}
    assert new and set(Counter(s["refill"] for s in new).values()) == {1}
    assert {s["refill"] for s in new} <= set(dropped)
    assert len(new) + rejects["다시 채움 못 함"] == len(dropped)
    plans = {sks.plan_key(s["plan"]) for s in five}
    for s in new:
        assert r6.branch(s) == r6.branch(dropped[s["refill"]])  # 같은 갈래
        assert (s["type"], tuple(sorted(s["tags"]))) == (
            dropped[s["refill"]]["type"],
            tuple(sorted(dropped[s["refill"]]["tags"])),
        )
        assert sks.plan_key(s["plan"]) not in plans
    assert [s["id"] for s in new] == [f"r6-{i:03d}" for i in range(1, len(new) + 1)]
    built = sks.build_skeletons(rich, CLINIC, new)
    assert len(built) == len(new)
    assert not any(r6.touches(b, MONTHS) for b in built)


def test_r6_skeletons_avoid_holdout_and_keep_five_files(tmp_path, rich, five, monkeypatch):  # noqa: F811
    protected = [sks.OUT, ex.CACHE]
    before = [_sha(p) for p in protected]
    assert (
        before[1] is not None
    )  # 5차 캐시는 추적되는 파일 — 비교가 빈 비교(None == None)가 아니게
    hold = {"C-00003"}  # 영업일마다 예약이 있어 자주 뽑히는 환자
    new = _refill(rich, five, holdout=hold)
    assert any("C-00003" in json.dumps(s) for s in five)  # 5차 대역에는 나온다
    kind_turn = kinds.turn_kind(new[0], 0)
    sources = {
        "층": [{"branch": r6.branch(new[0]), "turn_kind": kind_turn, "rows": 3, "skeletons": 1}]
    }
    taken = r6.stage_avoid(_taken(), hold)
    more = r6.fix_skeletons(
        {"층": 4}, rich, CLINIC, taken, 7, sources=sources, base=five + new, months=MONTHS
    )
    assert len(more) == 2  # 뼈대 하나가 3줄 → 4줄에 둘
    # 2회차는 모자란 만큼만 — 앞 회차 뼈대는 그대로, id는 이어서, 난수 단계는 따로
    want = r6.topup_targets({"층": 8}, new + more)
    assert want == {"층": 2}
    again = r6.fix_skeletons(
        want,
        rich,
        CLINIC,
        taken,
        7,
        sources=sources,
        base=five + new + more,
        round_=2,
        months=MONTHS,
    )
    assert [s["id"] for s in again] == [f"r6-{len(new) + 3:03d}"]
    assert sks.plan_key(again[0]["plan"]) not in {sks.plan_key(s["plan"]) for s in more}
    assert [s["id"] for s in more] == [f"r6-{len(new) + i:03d}" for i in (1, 2)]
    for s in more:
        assert s["fix"] == "층" and r6.branch(s) == r6.branch(new[0])
        assert any(kinds.turn_kind(s, k) == kind_turn for k in range(len(s["plan"]) - 2))
    built = sks.build_skeletons(rich, CLINIC, new + more)
    for b in built:
        assert not scenario_keys(b)["patient"] & hold  # 정답 환자
        assert "C-00003" not in json.dumps(b, ensure_ascii=False)  # 씨앗·must·정답 어디에도
    # 카드 환자 — 6차 단계는 피할 집합을 넘긴다(phrasing.job_inputs taken)
    seen = {}

    def fake_facts(s, conn, clinic, *, app_db, source_db, taken):  # noqa: F811
        seen[s["id"]] = taken
        return [{"result_brief": [], "cards": []} for _ in s["seeds"]]

    monkeypatch.setattr(r6.phrasing, "turn_facts", fake_facts)
    avoid = sks.avoid_patients(taken)
    r6.phrasing.job_inputs(new[:1], rich, CLINIC, app_db=None, source_db=None, taken=avoid)
    assert hold <= seen[new[0]["id"]]
    out = tmp_path / "skeletons_r6.json"
    r6.write_skeletons(built, out)
    assert json.loads(out.read_text(encoding="utf-8")) == built
    assert [_sha(p) for p in protected] == before


def test_r6_skeletons_deterministic(rich, five):  # noqa: F811
    a = _refill(rich, five, seed=5)
    assert json.dumps(a) == json.dumps(_refill(rich, five, seed=5))
    assert a != _refill(rich, five, seed=6)


def test_fix_rounds_stop_after_two(rich):  # noqa: F811
    for bad in (0, r6.FIX_ROUNDS + 1):
        with pytest.raises(ValueError):
            r6.fix_skeletons({}, rich, CLINIC, _taken(), 1, sources={}, round_=bad)


def test_fix_sources_from_rows_of_target_strata():
    text = "오늘: 2026-03-02\n이번 말: 내일 빈 시간 알려줘"

    def row(i, tags, tk):
        return {
            "id": f"tr-00{i}-1:1",
            "prompt": [{"role": "system", "content": ""}, {"role": "user", "content": text}],
            "tools": [],
            "gold_turn": {"tools": ["free_slots"], "args": {}, "end": None},
            "prior_calls": [],
            "target": {"name": "free_slots", "args": {}},
            "meta": {"type": "booking", "tags": tags, "turn": 1, "turn_kind": tk},
        }

    rows = [
        row(1, ["b", "a"], "x"),
        row(1, ["a", "b"], "x"),
        row(2, ["a", "b"], "x"),
        row(3, [], "y"),
    ]
    kind = kinds.pick_kind(rows[0])
    got = r6.fix_sources(rows, {kind})
    assert got == {
        kind: [
            {"branch": ("booking", ("a", "b")), "turn_kind": "x", "rows": 3, "skeletons": 2},
            {"branch": ("booking", ()), "turn_kind": "y", "rows": 1, "skeletons": 1},
        ]
    }
    assert r6.fix_sources(rows, {"없는 층"}) == {}


def test_topup_targets_subtracts_credited_rows():
    have = [{"id": "r6-001", "refill": "tr-1"}, {"id": "r6-002", "fix": "a", "fix_rows": 2.5}]
    have += [
        {"id": "r6-003", "fix": "a", "fix_rows": 2.5},
        {"id": "r6-004", "fix": "b", "fix_rows": 9},
    ]
    assert r6.topup_targets({"a": 6, "b": 4, "c": 3}, have) == {"a": 1, "c": 3}


def test_boost_cap():
    r6.check_cap({"a": r6.BOOST_ROW_CAP})
    with pytest.raises(ValueError):
        r6.check_cap({"a": r6.BOOST_ROW_CAP, "b": 1})


@pytest.mark.parametrize("cmd", ["skeletons", "export", "build"])
def test_cli_refuses_without_holdout(tmp_path, monkeypatch, capsys, cmd):
    from evaluation import assistant_reserve

    file = tmp_path / "assistant_reserved.json"
    file.write_text(json.dumps({"patients": {}, "extra": {}}), encoding="utf-8")  # holdout 키 없음
    monkeypatch.setattr(assistant_reserve, "path", lambda: file)

    def boom(*a, **k):
        raise AssertionError("holdout 없이 돌면 안 된다")

    monkeypatch.setattr(r6, "output_paths", boom)
    monkeypatch.setattr(r6, "_inputs", boom)
    assert r6.main([cmd]) != 0
    assert "holdout" in capsys.readouterr().out


# ── audit 6차 검사(§2.5)·하한 칸 구조 함수(§2.1 ③) — 생성 코드보다 먼저 ─────────────


def _err_row(tried, rid="tr-001-1:3", kind="k"):
    """시술 오류 뒤 끝 줄 — 맞는 이름이 없으면 "시술 오류·맞는 이름 없음 → 끝" 짝을 센다(test_tool_kinds와 같은 모양)"""
    from tests.evaluation.test_tool_kinds import _grpo

    r = _grpo("잡아 줘", "done_tools", prior=[("draft_appointment", {})], kind=kind)
    r["prompt"][2]["tool_calls"][0]["function"]["arguments"] = {"procedure": tried}
    body = {"error": ["unknown_procedure"], "names": ["레진", "스케일링"]}
    r["prompt"][3]["content"] = "<external_data>\n" + json.dumps(body, ensure_ascii=False)
    return r | {"id": rid, "tools": []}


NOMATCH = "시술 오류·맞는 이름 없음 → 끝"


def test_audit_reserved_includes_holdout(monkeypatch):
    from evaluation.finetune.tools import audit

    monkeypatch.setattr(audit, "taken_keys", lambda: {"patient": set()})
    monkeypatch.setattr(audit, "avoid_patients", lambda keys: {"C-00007"})
    monkeypatch.setattr(audit, "holdout_patients", lambda: {"C-09999"})
    assert audit.reserved_set() == {"C-00007", "C-09999"}
    row = audit.sft_of(_err_row("충치 치료"))
    leak = json.loads(json.dumps(row))
    leak["messages"][1]["content"] = leak["messages"][1]["content"].replace(
        "가나다 — 예약 원함", "가나다 — 예약 원함 C-09999"
    )
    assert audit.check_reserved([row], audit.reserved_set()) == []
    assert len(audit.check_reserved([leak], audit.reserved_set())) == 1


def test_audit_boost_strata_reach_rare_max():
    from evaluation.finetune.tools import audit

    row = _err_row("충치 치료")
    stratum = kinds.pick_kind(row)
    rows = [row | {"id": f"tr-{i:03d}-1:1"} for i in range(kinds.RARE_MAX - 1)]
    bad = audit.check_boost(rows, {stratum, "없는 층"})
    assert len(bad) == 2 and any("없는 층" in b for b in bad)
    rows.append(row | {"id": "tr-999-1:1"})
    assert audit.check_boost(rows, {stratum}) == []


def test_shortfall_matches_contrast_and_coverage_failures():
    """구조 함수(실패 칸 → 모자란 수)는 규칙을 바꾸지 않는다 — check_contrast의 하한 실패마다 칸이 있고 수가 맞다"""
    from evaluation.finetune.tools import audit

    rows = [_err_row("충치 치료", rid=f"tr-00{i}-1:1") for i in range(3)]
    sits = audit.situations(rows)
    need = audit.shortfall(rows, {})
    assert need[f"contrast:{NOMATCH}"] == audit.MIN_ASK_END - 3
    lower = [x for x in audit.check_contrast(audit.contrast_counts(sits)) if " < " in x]
    for x in lower:
        label, n, floor = re.fullmatch(r"(.+) (\d+) < (\d+)", x).groups()
        assert need[f"contrast:{label}"] == int(floor) - int(n)
    assert not any(k.startswith("contrast:") and "≠" in k for k in need)
    assert f"contrast:{NOMATCH}" in audit.row_cells(*sits[0])
    cov = {"k": {"skeletons": 1, "variants": 1, "kept": 1, "dropped": {}}}
    need = audit.shortfall(rows, cov)
    assert need["coverage:k"] == audit.MIN_KIND_ROWS - 3
    assert need.get("coverage_sk:k", 0) == max(0, audit.MIN_KIND_SKELETONS - 3)
    assert bool(audit.check_coverage(rows, cov)) == ("coverage:k" in need)
    need = audit.shortfall(rows, {}, boost={kinds.pick_kind(rows[0])})
    assert need[f"boost:{kinds.pick_kind(rows[0])}"] == kinds.RARE_MAX - 3


def test_audit_data_r6_reads_r6_folder(tmp_path, monkeypatch, capsys):
    """audit --data r6는 R6 줄 파일을 읽고 5차 줄 파일(sft/grpo_train·valid·coverage)을 열지 않는다. 뼈대는
    skeletons.json·skeletons_r6.json 둘 다 읽는다. 시험 전용 달 검사(verify check_r6_months)도 H2 길목에서 돈다"""
    import sqlite3

    from evaluation.finetune.tools import audit

    five, r6dir = tmp_path / "five", tmp_path / "r6"
    five.mkdir()
    r6dir.mkdir()
    (five / "skeletons.json").write_text(json.dumps([{"id": "tr-001", "plan": []}]), "utf-8")
    (r6dir / "skeletons_r6.json").write_text(json.dumps([{"id": "r6-001", "plan": []}]), "utf-8")
    g = _err_row("충치 치료", rid="r6-001-1:1")
    g["tools"] = [{"type": "function", "function": {"name": "done_tools", "parameters": {}}}]
    (r6dir / "grpo_train.jsonl").write_text(json.dumps(g, ensure_ascii=False) + "\n", "utf-8")
    sft = json.dumps(audit.sft_of(g), ensure_ascii=False)
    (r6dir / "sft_train.jsonl").write_text(sft + "\n", "utf-8")
    (r6dir / "tool_params.json").write_text("{}", "utf-8")
    (r6dir / "coverage.json").write_text("{}", "utf-8")
    db = tmp_path / "source.sqlite"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE emr_patients (chart_no TEXT, name TEXT)")
        c.execute("CREATE TABLE emr_procedures (name TEXT)")
    monkeypatch.setattr(audit, "DATA", five)
    monkeypatch.setattr(audit, "SKELETONS", five / "skeletons.json")
    monkeypatch.setattr(r6, "R6", r6dir)
    monkeypatch.setattr(r6, "R6_SKELETONS", r6dir / "skeletons_r6.json")
    monkeypatch.setattr(r6, "BOOST_FILE", r6dir / "boost.json")
    monkeypatch.setattr(audit, "output_paths", lambda: {"source": db})
    monkeypatch.setattr(audit, "dev_inputs", dict)
    monkeypatch.setattr(audit, "dev2_inputs", dict)
    monkeypatch.setattr(audit, "MODELS", tmp_path / "no-models")
    monkeypatch.setattr(audit, "reserved_set", set)
    seen = []
    real = audit.fail_args
    monkeypatch.setattr(audit, "fail_args", lambda sks_: seen.extend(sks_) or real(sks_))
    month_bad = [
        {"file": "sft_train.jsonl", "id": "r6-001-1:1", "problem": "뼈대가 시험 전용 달에 닿음"}
    ]
    monkeypatch.setattr(v, "check_r6_months", lambda *a: month_bad)
    assert audit.main(["--data", "r6"]) == 1  # 한 줄짜리 묶음이라 하한 칸이 모자란다
    out = capsys.readouterr().out
    assert "[FAIL] 시험 전용 달" in out and "r6-001-1:1 뼈대가 시험 전용 달에 닿음" in out
    assert {s["id"] for s in seen} == {"tr-001", "r6-001"}
    assert (r6dir / "audit_kinds.txt").exists() and not (five / "audit_kinds.txt").exists()
    assert sorted(p.name for p in five.iterdir()) == [
        "skeletons.json"
    ]  # 5차 줄 파일은 없다 — 열면 실패


# ── 6차 SFT 줄(§2.1·§2.2·§2.4) ─────────────────────────────


def _look_row(rid):
    """다른 층의 줄 — 첫 턴 빈 시간 묻기"""
    from tests.evaluation.test_tool_kinds import _grpo

    return _grpo("내일 비는 시간 있어?", "free_slots", history=(), kind="k2") | {
        "id": rid,
        "tools": [],
    }


def test_audit_kept_floor_rows_by_id():
    from evaluation.finetune.tools import audit

    rows = [_err_row("충치 치료", rid=f"tr-{i:03d}-1:1") for i in range(30)]
    keep = r6.audit_kept(rows)
    first = {f"tr-{i:03d}-1:1" for i in range(audit.MIN_ASK_END)}
    assert first <= keep  # contrast 칸 하한만큼 id 차례로
    assert len(keep) < len(rows)
    assert r6.audit_kept(rows) == keep  # 정해진 차례


def test_cap_keeps_audit_rows_first_then_spreads_skeletons():
    a = [_err_row("충치 치료", rid=f"tr-001-{v}:1") for v in range(1, 11)]
    b = [_err_row("충치 치료", rid=f"tr-002-{v}:1") for v in (1, 2)]
    c = [_err_row("충치 치료", rid=f"tr-003-{v}:1") for v in (1, 2)]
    other = [_look_row(f"tr-009-{v}:1") for v in range(1, 4)]
    rows = a + b + c + other
    assert kinds.pick_kind(a[0]) != kinds.pick_kind(other[0])
    kept, dropped = r6.cap_rows(rows, (), {"tr-001-5:1"}, seed=1, cap=6)
    ids = {g["id"] for g in kept}
    assert "tr-001-5:1" in ids  # keep 줄은 남는다
    assert {g["id"] for g in b + c + other} <= ids  # 적은 뼈대·상한 밑 층은 그대로
    assert sum(g["id"].startswith("tr-001") for g in kept) == 2  # 많은 뼈대의 변형부터 줄인다
    assert len(kept) + len(dropped) == len(rows)
    assert [g["id"] for g in kept] == [g["id"] for g in rows if g["id"] in ids]  # 차례 그대로
    assert r6.cap_rows(rows, (), {"tr-001-5:1"}, seed=1, cap=6) == (kept, dropped)
    many = {g["id"] for g in a[:8]}  # keep이 상한보다 많으면 keep만
    kept, _ = r6.cap_rows(rows, (), many, seed=1, cap=6)
    assert {g["id"] for g in kept if not g["id"].startswith("tr-009")} == many
    assert r6.SFT6_CAP == 300


def test_restore_brings_back_failed_cell_rows():
    kept = [_look_row("tr-009-1:1")]
    dropped = [_err_row("충치 치료", rid=f"tr-{i:03d}-1:1") for i in range(5)] + [
        _look_row("tr-009-2:1")
    ]
    back = r6.restore(kept, dropped, {f"contrast:{NOMATCH}": 2})
    assert [g["id"] for g in back] == ["tr-000-1:1", "tr-001-1:1"]
    assert r6.restore(kept, dropped, {}) == []
    # 뼈대 수 칸은 남긴 줄에 없는 뼈대에서 한 줄씩
    same = [_err_row("충치 치료", rid=f"tr-007-{v}:1") for v in (1, 2)]
    back = r6.restore([], same + dropped[:1], {"coverage_sk:k": 2})
    assert {g["id"] for g in back} == {"tr-000-1:1", "tr-007-1:1"}


def _five_files(tmp_path):
    """5차 줄 파일 대역 — tr-001(달 밖)·tr-002(시험 전용 달에 닿음), tr-001 변형 2는 문맥 검사에 걸림"""
    from evaluation.finetune.tools import audit

    data = tmp_path / "data"
    data.mkdir()
    skel = [
        sk("2025-11-10", ["2025-11-12"]) | {"id": "tr-001"},
        sk("2026-01-21", ["2026-01-22"]) | {"id": "tr-002"},
    ]
    (data / "skeletons.json").write_text(json.dumps(skel), encoding="utf-8")
    ids = {
        "train": ["tr-001-1:1", "tr-001-1:2", "tr-001-2:1", "tr-002-1:1"],
        "valid": ["tr-001-3:1", "tr-002-2:1"],
    }
    for side, rids in ids.items():
        grpo = [_err_row("충치 치료", rid=i) for i in rids]
        for g in grpo:
            g["meta"]["score"] = 0.1 + 0.2  # 다시 쓰면 글자가 바뀔 수 있는 값
        (data / f"grpo_{side}.jsonl").write_text(
            "".join(json.dumps(g, ensure_ascii=False) + "\n" for g in grpo), encoding="utf-8"
        )
        (data / f"sft_{side}.jsonl").write_text(
            "".join(json.dumps(audit.sft_of(g), ensure_ascii=False) + "\n" for g in grpo),
            encoding="utf-8",
        )
    return data, skel


def _assemble(data, new=None, cap=r6.SFT6_CAP, holdout=frozenset()):
    five = {n: r6.five_lines(data / n, {"tr-002"}, {"tr-001-2"}) for n in r6.ROW_FILES}
    new = new or {k: {"train": [], "valid": []} for k in ("sft", "grpo")}
    return r6.assemble(five, new, seed=1, coverage={}, cap=cap, holdout=holdout)


def _leaky(rid, chart="C-09999"):
    """앞 대화에 holdout 환자가 보이는 줄"""
    g = _err_row("충치 치료", rid=rid)
    g["prompt"][1]["content"] = g["prompt"][1]["content"].replace(
        "가나다 — 예약 원함", f"가나다 — 예약 원함 {chart}"
    )
    return g


def test_r6_build_keeps_five_rows_bytes(tmp_path):
    data, _ = _five_files(tmp_path)
    before = {n: _sha(data / n) for n in r6.ROW_FILES}
    got = _assemble(data)
    for n in r6.ROW_FILES:
        src_lines = (data / n).read_text(encoding="utf-8").splitlines(keepends=True)
        kept = got["files"][n]
        assert set(kept) <= set(src_lines)  # 글자 그대로
        ids = [json.loads(x)["id"] for x in kept]
        assert not any(
            i.startswith(("tr-002", "tr-001-2:")) for i in ids
        )  # 닿는 뼈대·걸린 변형만 빠짐
        want = [
            x for x in src_lines if not json.loads(x)["id"].startswith(("tr-002", "tr-001-2:"))
        ]
        assert kept == want
    assert {n: _sha(data / n) for n in r6.ROW_FILES} == before  # 5차 파일은 그대로


def test_r6_build_has_no_probe_month_or_holdout(tmp_path, monkeypatch):
    from evaluation.finetune.tools import audit

    data, skel = _five_files(tmp_path)
    tools = tmp_path / "tools"
    r6dir = tools / "data" / "r6"
    r6dir.mkdir(parents=True)
    (tools / "data" / "skeletons.json").write_text(json.dumps(skel), encoding="utf-8")
    monkeypatch.setattr(v, "TOOLS_DIR", tools)
    monkeypatch.setattr(v, "R6_DIR", r6dir)
    for n in r6.ROW_FILES:  # 거르지 않은 5차 줄이면 달 검사가 잡는다
        (r6dir / n).write_text((data / n).read_text(encoding="utf-8"), encoding="utf-8")
    assert v.check_r6_months(None, None)
    new_row = _err_row("충치 치료", rid="r6-001-1:1")
    (r6dir / "skeletons_r6.json").write_text(
        json.dumps([sk("2025-11-10", ["2025-11-13"]) | {"id": "r6-001"}]), encoding="utf-8"
    )
    leak = _leaky("r6-001-2:1")
    new = {
        "sft": {"train": [audit.sft_of(new_row), audit.sft_of(leak)], "valid": []},
        "grpo": {"train": [new_row, leak], "valid": []},
    }
    assert audit.check_reserved([audit.sft_of(leak)], {"C-09999"})  # 거르기 전에는 잡힌다
    got = _assemble(data, new, holdout={"C-09999"})
    assert got["holdout_rows"] == 1
    for n, lines in got["files"].items():
        (r6dir / n).write_text("".join(lines), encoding="utf-8")
    assert "r6-001-1:1" in (r6dir / "grpo_train.jsonl").read_text(encoding="utf-8")
    assert v.check_r6_months(None, None) == []
    sft = [json.loads(x) for x in got["files"]["sft_train.jsonl"]]
    assert audit.check_reserved(sft, {"C-09999"}) == []  # holdout 환자 줄은 빠졌다
    assert all("r6-001-2" not in x for x in got["files"]["grpo_train.jsonl"] + got["ctx"])


def test_build_apart_rows_do_not_depend_on_other_skeletons(conn, tmp_path, monkeypatch):  # noqa: F811
    """6차 덧붙이기(examples.build apart) — 뼈대 하나의 줄은 함께 빌드한 다른 뼈대와 상관없이 같고, 분할은 apart 그대로,
    쉬운 첫 턴 줄도 남는다(F1 — 공용 난수·전체 집합 줄이기를 쓰지 않는다)"""
    from tests.evaluation import test_tool_examples as tex

    none = {k: set() for k in ("patient", "day", "month", "reserved", "reserved_more")}
    monkeypatch.setattr(ex.sks, "taken_keys", lambda: none)
    conn.commit()
    skels = tex._sks(conn)
    kw = {
        "app_db": tmp_path / "a.sqlite",
        "source_db": tmp_path / "s.sqlite",
        "clinic": tex.CLINIC,
    }
    cache = {e["item"]: e for e in tex._cache(skels)}
    full = ex.build(skels, cache, seed=7, simple=True, apart={skels[0]["id"]}, **kw)
    part = ex.build(skels[3:6], cache, seed=7, simple=True, apart=set(), **kw)

    def text(rows, ids):
        rows = [r for r in rows if tex._skeleton(r) in ids]
        return re.sub(r'created_at\\?": ?\\?"[^"\\]*', "", json.dumps(rows, ensure_ascii=False))

    ids = {s["id"] for s in skels[3:6]}
    assert text(part["grpo"]["train"], ids)  # 줄이 있다
    assert text(full["grpo"]["train"], ids) == text(part["grpo"]["train"], ids)
    assert {tex._skeleton(r) for r in full["grpo"]["valid"]} == {skels[0]["id"]}
    lookup = next(s["id"] for s in skels if s["type"] == "lookup")
    both = full["grpo"]["train"] + full["grpo"]["valid"]
    assert any(tex._skeleton(r) == lookup and r["meta"]["turn"] == 0 for r in both)  # 쉬운 첫 턴


# ── 고침 1회차: 다시 채움·보강 검증 줄 밖·전체 audit·검사 전 줄 ─────────────────


def test_refill_writes_overlay_and_reflag_drops_only_that_variant(tmp_path):
    """문맥 검사에 처음 걸린 변형 → 다시 채운 말이 덮어쓰기 캐시로 들어가고(build가 다시 빌드), 다시 걸리면 그 변형만
    뺀다(§2.4)"""
    from evaluation.finetune.tools import ctx_check as cc
    from tests.evaluation.test_tool_ctx_check import row

    priv, root = tmp_path / "priv", tmp_path / "llm"
    rows = [row(f"r6-001-{v}", 1, 0, [f"말 {v}"]) for v in (1, 2)]

    def judge(flag):
        cc.export(r6.SFT6_SET, rows, root, seed=1, private=priv)
        res = cc.results_dir(root)
        res.mkdir(parents=True, exist_ok=True)
        lines = [
            {"id": d, "verdict": "flag" if d == flag else "pass", "reason": "①"}
            for d in ("r6-001-1", "r6-001-2")
        ]
        (res / f"ctx-{r6.SFT6_SET}-000.claude-code.jsonl").write_text(
            "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8"
        )
        cc.import_verdicts(r6.SFT6_SET, root, priv)

    judge("r6-001-1")
    keys = cc.to_refill(root, r6.SFT6_SET, priv)
    assert keys == {"r6-001-1"}
    old = [{"turns": [{"user": f"옛 {v}", "reply": "r"}]} for v in (1, 2)]
    base = {"r6-001": {"key": "k1", "output": {"variants": old}}}
    fresh = {"r6-001": {"key": "k9", "output": {"variants": [{"turns": [{"user": "새 말"}]}] * 2}}}
    check = tmp_path / "check_cache.jsonl"
    assert r6.apply_refill(keys | {"r6-009-1"}, base, fresh, check) == (1, ["r6-009-1"])
    over = cc.overlay(base, check)
    assert r6.refilled(base, over) == {"r6-001-1"}  # 다시 채운 변형만 — build가 다시 빌드한다
    assert cc.flagged(root, r6.SFT6_SET, priv) == {"r6-001-1"}
    assert cc.checked(root, r6.SFT6_SET, priv) == {"r6-001-1", "r6-001-2"}
    judge("r6-001-1")  # 다시 채운 뒤 또 걸림
    assert cc.dropped(root, r6.SFT6_SET, priv) == {"r6-001-1"}


def test_refilled_variant_unchecked_until_new_verdict(tmp_path):
    """다시 채운 변형은 새 말이 판정을 받기 전까지 검사 안 본 것 — build가 멈춘다(§2.4)"""
    from evaluation.finetune.tools import ctx_check as cc
    from tests.evaluation.test_tool_ctx_check import row

    priv, root = tmp_path / "priv", tmp_path / "llm"
    rows = [row(f"r6-001-{v}", 1, 0, [f"말 {v}"]) for v in (1, 2)]
    train = [{"id": f"r6-001-{v}:1"} for v in (1, 2)]

    def judge(flag):
        cc.export(r6.SFT6_SET, rows, root, seed=1, private=priv)
        res = cc.results_dir(root)
        res.mkdir(parents=True, exist_ok=True)
        lines = [
            {"id": d, "verdict": "flag" if d == flag else "pass", "reason": "①"}
            for d in ("r6-001-1", "r6-001-2")
        ]
        (res / f"ctx-{r6.SFT6_SET}-000.claude-code.jsonl").write_text(
            "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8"
        )
        cc.import_verdicts(r6.SFT6_SET, root, priv)

    judge("r6-001-1")
    old = [{"turns": [{"user": f"옛 {v}", "reply": "r"}]} for v in (1, 2)]
    base = {"r6-001": {"key": "k1", "output": {"variants": old}}}
    fresh = {"r6-001": {"output": {"variants": [{"turns": [{"user": "새 말"}]}] * 2}}}
    check = tmp_path / "check_cache.jsonl"
    r6.apply_refill(cc.to_refill(root, r6.SFT6_SET, priv), base, fresh, check)
    again = r6.refilled(base, cc.overlay(base, check))
    seen = cc.checked(root, r6.SFT6_SET, priv)

    def stale():
        return again & cc.latest_flagged(root, r6.SFT6_SET, priv)

    assert r6.unchecked(train, seen, stale()) == ["r6-001-1"]  # 옛 걸림 판정뿐 — 새 말은 안 봄
    judge(None)  # 다시 채운 말을 검사 — 통과
    assert r6.unchecked(train, cc.checked(root, r6.SFT6_SET, priv), stale()) == []


def test_fix_skeletons_stay_in_train(conn):  # noqa: F811
    from tests.evaluation import test_tool_examples as tex

    conn.commit()
    skels = tex._sks(conn)
    for s in skels[:6]:
        s["fix"] = "층"
    valid = r6.r6_valid(skels, 7, [], set())
    assert valid and not valid & {s["id"] for s in skels[:6]}
    assert r6.r6_valid(skels[:6], 7, [], set()) == set()


def test_topup_targets_credits_built_train_rows():
    have = [{"id": "r6-001", "fix": "a", "fix_rows": 9}]  # 어림으로는 다 참
    assert r6.topup_targets({"a": 9, "b": 4}, have) == {"b": 4}
    built = Counter({"a": kinds.RARE_MAX - 3, "b": kinds.RARE_MAX})  # 실제로는 a가 3 모자람
    assert r6.topup_targets({"a": 9, "b": 4}, have, built) == {"a": 3}


def test_shortfall_tools_enums_dev_attributable():
    from evaluation.finetune.tools import audit

    spec = {
        "type": "function",
        "function": {
            "name": "free_slots",
            "parameters": {"properties": {"window": {"enum": ["am", "pm"]}}},
        },
    }
    rows = [_look_row(f"tr-{i:03d}-1:1") | {"tools": [spec]} for i in range(3)]
    rows[0]["target"]["args"] = {"window": "am"}
    sits = audit.situations(rows)
    dev_text = kinds.input_text(rows[0])
    need = audit.shortfall(rows, {}, dev={"dv-1": dev_text, "dv-2": "앞 대화 없이 아무 말"})
    assert need["tool:free_slots"] == audit.MIN_TOOL_TURNS - 1  # 입력 글이 같은 세 줄 = 한 턴
    assert need["enum:free_slots.window=am"] == audit.MIN_ENUM - 1
    assert need["enum:free_slots.window=pm"] == audit.MIN_ENUM
    keys = audit.dev_keys({"dv-1": dev_text, "dv-2": "앞 대화 없이 아무 말"})
    assert f"dev:{keys['dv-1']}" not in need  # train에 있는 dev 모양
    assert need[f"dev:{keys['dv-2']}"] == 1  # train 0줄인 dev 모양
    cells = audit.row_cells(*sits[0])
    assert {"tool:free_slots", "enum:free_slots.window=am"} <= cells
    assert any(c.startswith("dev:") for c in cells)
    # 도구 턴 칸은 남긴 줄에 없는 입력 글에서만 되살린다
    other = _look_row("tr-100-1:1") | {"tools": [spec]}
    other["prompt"][1]["content"] += " "
    back = r6.restore(rows[:1], rows[1:] + [other], {"tool:free_slots": 5})
    assert [g["id"] for g in back] == ["tr-100-1:1"]


def test_unchecked_variants_after_first_verdict():
    rows = [{"id": "r6-001-1:1"}, {"id": "r6-001-1:2"}, {"id": "r6-002-1:1"}]
    assert r6.unchecked(rows, set()) == []  # 첫 빌드 — 판정 없음
    assert r6.unchecked(rows, {"r6-001-1"}) == ["r6-002-1"]


def test_ctx_problem_blocks_first_build_and_unchecked():
    """올리기 전 문맥 검사 관문(§2.4) — 판정이 하나도 없으면(첫 빌드) 막고, 판정 없는 변형(valid 줄 포함)도 막는다"""
    rows = [{"id": "r6-001-1:1"}, {"id": "r6-002-1:1"}]
    assert "첫 빌드" in r6.ctx_problem(rows, set())
    assert "r6-002-1" in r6.ctx_problem(rows, {"r6-001-1"})
    assert "r6-001-1" in r6.ctx_problem(rows, {"r6-001-1", "r6-002-1"}, {"r6-001-1"})  # stale
    assert r6.ctx_problem(rows, {"r6-001-1", "r6-002-1"}) is None


def test_audit_rejects_grpo_with_r6():
    from evaluation.finetune.tools import audit

    with pytest.raises(SystemExit):
        audit.main(["--grpo", "--data", "r6"])


def test_refill_cli_refuses_without_holdout(tmp_path, monkeypatch, capsys):
    from evaluation import assistant_reserve

    file = tmp_path / "assistant_reserved.json"
    file.write_text(json.dumps({"patients": {}, "extra": {}}), encoding="utf-8")
    monkeypatch.setattr(assistant_reserve, "path", lambda: file)
    assert r6.main(["refill", "export"]) == 2
    assert "holdout" in capsys.readouterr().out


def test_ctx_rows_are_precap_candidates(tmp_path):
    """문맥 검사 입력은 상한 전 후보(train + valid) — 상한이 고른 줄이 바뀌어도 검사 묶음이 같다(§2.4)"""
    from evaluation.finetune.tools import audit

    data, _ = _five_files(tmp_path)
    look = [_look_row(f"r6-{i:03d}-1:1") for i in range(40)]
    for i, g in enumerate(look):
        g["prompt"][1]["content"] += f" {i}"  # 입력 글이 서로 다른 줄
    new = {
        "sft": {"train": [audit.sft_of(g) for g in look], "valid": []},
        "grpo": {"train": look, "valid": []},
    }
    small, big = _assemble(data, new, cap=1), _assemble(data, new)
    assert small["ctx"] == big["ctx"]
    assert len(small["files"]["grpo_train.jsonl"]) < len(big["files"]["grpo_train.jsonl"])
    assert set(big["files"]["grpo_train.jsonl"]) <= set(small["ctx"])


def test_topup_problem_stops_round2_without_file_or_fix_rows(tmp_path):
    """--round 2는 앞 회차 뼈대 파일이 있어야 하고, 빌드 전이면 보강 뼈대에 fix_rows가 있어야 한다 — 없으면 두 번
    보강하지 않게 멈춘다(§2.3)"""
    path, train = tmp_path / "skeletons_r6.json", tmp_path / "grpo_train.jsonl"
    assert "--round 1" in r6.topup_problem(path, train)
    path.write_text(json.dumps([{"id": "r6-001", "fix": "a"}]), encoding="utf-8")
    assert "fix_rows" in r6.topup_problem(path, train)
    train.write_text("", encoding="utf-8")  # 빌드한 뒤면 실제 train 줄로 센다 — fix_rows 없어도 됨
    assert r6.topup_problem(path, train) is None
    train.unlink()
    path.write_text(json.dumps([{"id": "r6-001", "fix": "a", "fix_rows": 2.5}]), encoding="utf-8")
    assert r6.topup_problem(path, train) is None


def test_job_inputs_parallel_path_passes_taken(monkeypatch):
    """일꾼 경로(jobs > 1)도 6차 피할 집합 taken을 1차 잡기에 넘긴다 — 일꾼 상태의 5차 집합을 쓰지 않는다(§9.1)"""
    from evaluation.finetune.tools import workers

    seen = {}

    def fake_facts(s, _conn, clinic, *, app_db, source_db, taken):
        seen[s["id"]] = taken
        return "잡기 건너뜀"

    class Inline:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def map(self, f, rows, chunksize=1):
            return [f(r) for r in rows]

    monkeypatch.setattr(r6.phrasing, "turn_facts", fake_facts)
    monkeypatch.setattr(workers, "pool", lambda jobs, **kw: Inline())
    state = {"conn": None, "clinic": None, "app_db": None, "source_db": None, "taken": {"5차"}}
    monkeypatch.setattr(workers, "_STATE", state)
    _, errors = r6.phrasing.job_inputs(
        [{"id": "r6-001"}], None, None, app_db=None, source_db=None, jobs=2, taken={"C-9"}
    )
    assert errors == ["잡기 건너뜀"] and seen == {"r6-001": {"C-9"}}


# ── 표적 보강(3회차, §2.3) ──────────────────────────────────


def _book_plan(entry):
    return sks.S("train", "lookup", *(t for t, _m in sks.book_word_turns(*entry)))


def test_target_seeds_make_the_short_stratum():
    """표적 보강 문장 — chip마다 12개, 5차 표와 겹치지 않고 서로 다르며, 의도가 book_nodate(예약 낱말·날짜 말 없음)이고
    턴 종류가 5차 출처와 같은 missed_patients(chip) #overlap"""
    rows = r6.BOOK_WORD_LOOK3
    chips = Counter(a["chip"] for _t, a, _x, _w in rows)
    assert chips == dict.fromkeys(
        ("noshow", "open_plan", "other_clinic", "recall", "scaling_unused"), 12
    )
    texts = [x for _t, _a, x, _w in rows]
    assert len(set(texts)) == len(texts)
    old = {x for _t, _a, x, _w in sks.BOOK_WORD_LOOK}
    assert not set(texts) & old
    for entry in rows:
        tool, args, text, word = entry
        assert tool == "missed_patients" and word in text
        assert kinds.ask_intent(text, [], ("스케일링",)) == "book_nodate"
        sk_ = {"type": "lookup", "tags": [sks.FIX12], "plan": _book_plan(entry)}
        assert kinds.turn_kind(sk_, 0) == f"missed_patients(chip={args['chip']}) #overlap"
        assert r6.branch(sk_) == ("lookup", (sks.FIX12,))
    # 5차 출처 문장과 같은 의도(층 이름의 book_nodate)
    src_ = next(e for e in sks.BOOK_WORD_LOOK if e[1] == {"chip": "noshow"})
    assert kinds.ask_intent(src_[2], [], ("스케일링",)) == "book_nodate"


def _target_sources(chip="recall"):  # 손으로 만든 source에 놓친 환자가 있는 칩
    tk = f"missed_patients(chip={chip}) #overlap"
    return {
        "층": [{"branch": ("lookup", (sks.FIX12,)), "turn_kind": tk, "rows": 2, "skeletons": 1}],
        "딴 층": [{"branch": ("booking", ()), "turn_kind": "x", "rows": 2, "skeletons": 1}],
    }


def test_target_skeletons_fill_stratum_without_dup_plans(rich, five):  # noqa: F811
    """표적 보강 — 그 층의 갈래·턴 종류인 한 턴 뼈대를 표 문장으로, base와 plan이 겹치는 문장은 건너뛰고, id는 base의
    r6- 뒤를 잇고, 시험 달·피할 환자 밖. 표에 없는 갈래의 층은 모자란 줄로 센다. 5차 파일은 그대로"""
    protected = [sks.OUT, ex.CACHE]
    before = [_sha(p) for p in protected]
    first = next(e for e in r6.BOOK_WORD_LOOK3 if e[1] == {"chip": "recall"})
    dup = {"id": "r6-001", "type": "lookup", "tags": [sks.FIX12], "plan": _book_plan(first)}
    hold = {"C-00003"}
    taken = r6.stage_avoid(_taken(), hold)
    rejects = Counter()
    base = five + [dup]
    got = r6.target_skeletons(
        {"층": 6, "딴 층": 4},
        rich,
        CLINIC,
        taken,
        7,
        sources=_target_sources(),
        base=base,
        months=MONTHS,
        rejects=rejects,
    )
    # 뼈대 하나가 2줄 → 6줄에 셋 + 여유 TARGET_MARGIN개
    assert len(got) == 3 + r6.TARGET_MARGIN, rejects
    assert rejects["보강 모자람(줄)"] == 4  # 딴 층은 표에 없는 갈래
    assert [s["id"] for s in got] == [f"r6-{i:03d}" for i in range(2, 2 + len(got))]
    keys = [sks.plan_key(s["plan"]) for s in got]
    assert len(set(keys)) == len(got) and not set(keys) & {sks.plan_key(s["plan"]) for s in base}
    for s in got:
        assert s["fix"] == "층" and s["fix_rows"] == 2 and s["slot"] == "book_word_look"
        assert r6.branch(s) == ("lookup", (sks.FIX12,))
        assert kinds.turn_kind(s, 0) == "missed_patients(chip=recall) #overlap"
        assert len(s["plan"]) == 3 and s["seeds"][0] in {e[2] for e in r6.BOOK_WORD_LOOK3}
    built = sks.build_skeletons(rich, CLINIC, got)
    assert len(built) == len(got)
    for b in built:
        assert not r6.touches(b, MONTHS)
        keys_ = scenario_keys(b)
        assert not keys_["patient"] & taken["patient"] and not keys_["day"] & taken["day"]
        assert b["today"][:7] not in MONTHS
    again = r6.target_skeletons(
        {"층": 6}, rich, CLINIC, taken, 7, sources=_target_sources(), base=base, months=MONTHS
    )
    assert again == got  # 같은 입력이면 같은 결과
    assert [_sha(p) for p in protected] == before


def test_target_round_needs_flag(monkeypatch):
    """3회차는 --targeted로만, --targeted는 3회차에만 — 일반 재생성 상한(FIX_ROUNDS)은 그대로 2"""
    assert r6.FIX_ROUNDS == 2 and r6.TARGET_ROUND == 3

    def boom(*a, **k):
        raise AssertionError("거절 전에 돌면 안 된다")

    monkeypatch.setattr(r6, "output_paths", boom)
    monkeypatch.setattr(r6, "holdout_missing", boom)
    assert r6.main(["skeletons", "--round", "3"]) == 2
    assert r6.main(["skeletons", "--round", "2", "--targeted"]) == 2
    assert r6.main(["skeletons", "--targeted"]) == 2


def test_target_skips_same_branch_other_turn_kind(rich):  # noqa: F811
    """같은 갈래(fix13h 조회)라도 턴 종류가 표 문장과 다른 층은 만들지 않고 모자람으로 센다"""
    rejects = Counter()
    tk = "missed_patients(chip=balance) #overlap"  # 표에 없는 chip
    sources = {
        "층": [{"branch": ("lookup", (sks.FIX12,)), "turn_kind": tk, "rows": 2, "skeletons": 1}]
    }
    got = r6.target_skeletons(
        {"층": 4}, rich, CLINIC, r6.stage_avoid(_taken(), set()), 7,
        sources=sources, months=MONTHS, texts=[], rejects=rejects,
    )  # fmt: skip
    assert got == [] and rejects["보강 모자람(줄)"] == 4


def test_intent_check_only_for_target_seeds():
    """표적 씨앗은 말투의 의도가 씨앗(book_nodate)과 다르면 실패 — 날짜·쓰기 말이 끼면. 5차 씨앗은 그대로(검사 안 함)"""
    seed = r6.BOOK_WORD_LOOK3[0][2]
    tools = ["missed_patients"]
    assert ex.phrasing.intent_problems(seed, tools, "예약 잡아 드렸는데 안 오신 분 명단 줘") == []
    assert ex.phrasing.intent_problems(seed, tools, "내일 예약 잡아 드린 분 중 안 오신 분 줘")
    assert ex.phrasing.intent_problems(seed, tools, "안 오신 분 예약 잡아 둔 거 취소해 줘")
    assert ex.phrasing.intent_problems(seed, tools, "안 오신 분들 명단 줘")  # 예약 낱말 잃음
    old = next(e for e in sks.BOOK_WORD_LOOK if e[1] == {"chip": "noshow"})[2]
    assert ex.phrasing.intent_problems(old, tools, "내일 예약 잡아 놓고 안 온 분") == []


def test_skeletons_cmd_targeted_appends_only_short_strata(tmp_path, rich, five, monkeypatch):  # noqa: F811
    """3회차 표적 — 앞 회차 뼈대는 파일 그대로(바이트), 다 찬 층은 건드리지 않고 모자란 층만 덧붙인다(out = prev + new)"""
    r6dir = tmp_path / "r6"
    r6dir.mkdir()
    prev = [
        {
            "id": "r6-001",
            "type": "lookup",
            "tags": [],
            "plan": [],
            "fix": "찬 층",
            "fix_rows": 2.0,
        },
    ]
    r6.write_skeletons(prev, r6dir / "skeletons_r6.json")
    before = (r6dir / "skeletons_r6.json").read_text(encoding="utf-8")
    old = tmp_path / "skeletons.json"
    old.write_text(json.dumps(five, ensure_ascii=False), encoding="utf-8")
    rows = tmp_path / "grpo_train.jsonl"
    rows.write_text("", encoding="utf-8")

    class Keep:  # 고정 연결을 닫지 않는다
        def __getattr__(self, name):
            return getattr(rich, name)

        def close(self):
            pass

    monkeypatch.setattr(r6, "R6", r6dir)
    monkeypatch.setattr(r6, "R6_SKELETONS", r6dir / "skeletons_r6.json")
    monkeypatch.setattr(r6, "BOOST_FILE", r6dir / "boost.json")
    monkeypatch.setattr(r6, "GRPO_TRAIN", rows)
    monkeypatch.setattr(r6.sks, "OUT", old)
    monkeypatch.setattr(r6, "holdout_missing", lambda: None)
    monkeypatch.setattr(r6, "output_paths", lambda: {"source": None, "app": None})
    monkeypatch.setattr(r6, "load_clinic", lambda: CLINIC)
    monkeypatch.setattr(r6.sks, "gold_conn", lambda *_a: Keep())
    monkeypatch.setattr(r6.sks, "taken_keys", _taken)
    monkeypatch.setattr(r6.sks, "dev_test_texts", list)
    monkeypatch.setattr(r6.audit, "proc_words", lambda _c: ())
    monkeypatch.setattr(r6.audit, "dev_inputs", dict)
    monkeypatch.setattr(r6.audit, "dev2_inputs", dict)
    monkeypatch.setattr(r6, "zero_kinds", lambda _p: set())
    monkeypatch.setattr(r6, "fix_targets", lambda *_a: {"층": 4, "찬 층": 2})
    monkeypatch.setattr(r6, "holdout_patients", set)
    monkeypatch.setattr(r6, "_seed", lambda: 7)
    monkeypatch.setattr(r6, "fix_sources", lambda _r, strata, _p: {
        k: v for k, v in _target_sources().items() if k in strata
    })  # fmt: skip
    assert r6.skeletons_cmd(r6.TARGET_ROUND, 1, targeted=True) == 0
    text = (r6dir / "skeletons_r6.json").read_text(encoding="utf-8")
    out = json.loads(text)
    assert out[: len(prev)] == prev
    assert text.startswith(before[: before.rindex("}")])  # 앞 뼈대 글자 그대로
    new = out[len(prev) :]
    assert len(new) == 2 + r6.TARGET_MARGIN and {s["fix"] for s in new} == {"층"}
    assert [s["id"] for s in new] == [f"r6-{i:03d}" for i in range(2, 2 + len(new))]
    assert all(s["split"] == "train" and s["turns"] for s in new)

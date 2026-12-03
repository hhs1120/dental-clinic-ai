"""pool6(evaluation/finetune/tools/pool6.py) — 6차 GRPO 묶음 C′+C·검증 줄·문제 늘리기 식(4B RL 설계 §3.2·§4.1)"""

# ruff: noqa: F401, F811  (다른 테스트 모듈의 fixture를 가져와 쓴다)

import hashlib
import json
from collections import Counter

import pytest

from evaluation.finetune.tools import audit, grpo_pick, kinds
from evaluation.finetune.tools import examples as ex
from evaluation.finetune.tools import pool6 as p6
from evaluation.finetune.tools import round6 as r6
from evaluation.finetune.tools import skeletons as sks
from generator.verify.assistant_scenarios import scenario_keys
from tests.evaluation.test_tool_round6 import MONTHS, five
from tests.evaluation.test_tool_skeletons import CLINIC, _taken, conn, rich, src


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


# ── 문제 늘리기 식(§3.2) ─────────────────────────────────────


def test_more_skeletons_formula():
    assert p6.more_skeletons(400, 8000) == 463  # ⌈200 ÷ 0.05 ÷ 10.8 × 1.25⌉
    assert p6.more_skeletons(0, 8000) == 600  # 신호율 0 → MORE_MAX
    assert p6.more_skeletons(10, 8000) == 600  # 상한
    assert p6.more_skeletons(grpo_pick.GATE_PICK, 8000) == 0  # 이미 넘었으면 늘리지 않는다


# ── C′ 뼈대(§4.1) ───────────────────────────────────────────


def _turn(user, calls=(), ref=None):
    return {"user": user, "calls": list(calls), "end": None, "ref": ref, "who": None}


def _draft(when):
    return {"draft": {"chart_no": "C-1", "date": "2026-03-02", "procedure": "x"}, "when": when}


def _plan(*turns):
    return {"plan": ["train", "booking", *turns], "tags": []}


def test_gap_combos_name_the_same_four_dev2_turns():
    """DEV2_GAP_COMBOS는 규칙이 아니라 DEV2_GAPS의 같은 네 턴을 뼈대 모양으로 가리킨다"""
    turns = [t for ts in audit.DEV2_GAP_COMBOS.values() for t in ts]
    assert sorted(turns) == sorted(audit.DEV2_GAPS) and len(turns) == len(set(turns))


def test_gap_combo_reads_skeleton_shape():
    look = _turn("목록 줘", [{"tool": "unbooked_requests", "args": {}, "run": {}}])
    late = _draft(["18:00"])
    assert p6.gap_combo(_plan(look, _turn("두 번째 분 4시 이후로 잡아 줘", [late], ref=2))) == (
        "ordinal_late"
    )
    assert p6.gap_combo(_plan(look, _turn("세 번째 분 제일 늦은 시간에", [late], ref=3))) == (
        "ordinal_late"
    )
    first = _turn("김 님 내일 오전에 잡아 줘", [_draft(["am", "earliest"])])
    assert p6.gap_combo(_plan(first, _turn("하나 더, 마지막 타임으로", [late]))) == (
        "late_after_draft"
    )
    assert p6.gap_combo(_plan(look, _turn("여섯 번째 분 차트", [], ref=6))) == "sixth"
    # 각각은 흔한 모양 — 순번만, 늦은 시각만, 초안 뒤 시각 지정 초안
    assert (
        p6.gap_combo(_plan(look, _turn("두 번째 분 내일 오전에", [_draft(["am"])], ref=2))) is None
    )
    assert p6.gap_combo(_plan(look, _turn("박 님 마지막 타임으로", [late]))) is None
    assert p6.gap_combo(_plan(first, _turn("하나 더 3시로", [_draft(["15:00"])]))) is None


def test_c7_targets_rotate_turn_kinds_and_skip_gap_skeletons(five):
    got = p6.c7_targets(five)
    pairs = {
        (kinds.turn_kind(s, k), r6.branch(s)) for s in five for k in range(len(s["plan"]) - 2)
    }
    assert {(k, b) for k, bs in got.items() for b in bs} == pairs
    assert list(got) == sorted(got) and all(bs == sorted(set(bs)) for bs in got.values())
    gap = five[0] | {"plan": ["train", "booking", _turn("여섯 번째 분", [], ref=6)]}
    assert kinds.turn_kind(gap, 0) not in p6.c7_targets([gap])


def _c7(rich, five, n=10, holdout=frozenset(), **kw):
    taken = r6.stage_avoid(_taken(), set(holdout))
    return p6.make_c7(
        n, p6.GRPO7_STAGE, rich, CLINIC, taken, 5, base=five, months=MONTHS, texts=[], **kw
    )


def test_c7_skips_dev2_gaps_and_months_and_holdout(rich, five, monkeypatch):
    hold = {"C-00003"}  # 영업일마다 예약이 있어 자주 뽑히는 환자
    assert any("C-00003" in json.dumps(s) for s in five)  # 5차 대역에는 나온다
    rejects = Counter()
    out = _c7(rich, five, holdout=hold, rejects=rejects)
    assert [s["id"] for s in out] == [f"gq-{i:03d}" for i in range(1, len(out) + 1)]
    assert len(out) == 10
    targets = p6.c7_targets(five)
    plans = {sks.plan_key(s["plan"]) for s in five}
    for s in out:
        assert s["stage"] == p6.GRPO7_STAGE and s["target"] in targets
        assert r6.branch(s) in targets[s["target"]]  # 행동 표의 그 턴 종류를 낸 갈래
        assert any(kinds.turn_kind(s, k) == s["target"] for k in range(len(s["plan"]) - 2))
        assert p6.gap_combo(s) is None
        assert sks.plan_key(s["plan"]) not in plans
    # 턴 종류마다 돌아가며 — 바퀴마다 정렬 차례로 한 번씩, 뒤 바퀴는 앞 바퀴의 종류 안에서(막힌 종류만 빠진다)
    order = list(targets)
    rounds = [[]]
    for s in out:
        if rounds[-1] and order.index(s["target"]) <= order.index(rounds[-1][-1]):
            rounds.append([])
        rounds[-1].append(s["target"])
    assert len(rounds) >= 2
    for prev, cur in zip(rounds, rounds[1:], strict=False):
        assert set(cur) <= set(prev)
    built = sks.build_skeletons(rich, CLINIC, out)
    assert len(built) == len(out)
    for b in built:
        assert not r6.touches(b, MONTHS)
        assert not scenario_keys(b)["patient"] & hold
        assert "C-00003" not in json.dumps(b, ensure_ascii=False)
    # 늘리기 — 다른 단계 난수, id를 이어서, 앞 뼈대와 plan이 겹치지 않는다
    again = p6.make_c7(
        3,
        p6.GRPO7_MORE_STAGE,
        rich,
        CLINIC,
        r6.stage_avoid(_taken(), hold),
        5,
        start=11,
        base=five,
        prior=out,
        months=MONTHS,
        texts=[],
    )
    assert [s["id"] for s in again] == [f"gq-{i:03d}" for i in (11, 12, 13)]
    assert {s["stage"] for s in again} == {p6.GRPO7_MORE_STAGE}
    assert not {sks.plan_key(s["plan"]) for s in again} & {sks.plan_key(s["plan"]) for s in out}
    # DEV2_GAPS 조합 거르기가 실제로 걸린다 — 새로 뽑은 뼈대(id 없음)를 모두 조합으로 읽게 하면 하나도 못 뽑는다
    monkeypatch.setattr(p6, "gap_combo", lambda s: None if "id" in s else "sixth")
    monkeypatch.setattr(r6, "SLOT_TRIES", 1)  # 모든 갈래가 막히므로 시도 수를 줄인다(시간)
    monkeypatch.setattr(sks, "MAX_TRIES", 3)
    gone = Counter()
    assert _c7(rich, five, n=2, rejects=gone) == [] and gone["C′ DEV2_GAPS 조합"] > 0


def test_c7_deterministic(rich, five):
    a = _c7(rich, five, n=4)
    assert json.dumps(a) == json.dumps(_c7(rich, five, n=4))


# ── 묶음·검증 줄(§4.1) ──────────────────────────────────────


def _row(sid, v, i, target="free_slots"):
    return {
        "id": f"{sid}-{v}:{i}",
        "prompt": [{"role": "system", "content": ""}, {"role": "user", "content": f"입력 {sid}"}],
        "tools": [],
        "gold_turn": {"tools": [target], "args": {}, "end": None},
        "prior_calls": [],
        "target": {"name": target, "args": {}},
    }


TARGETS = ("free_slots", "prep_rows", "recon_days", "query_patient")


def _rows(prefix, n_sk, per=8, start=1):
    return [
        _row(f"{prefix}-{s:03d}", 1 + i % 4, i, TARGETS[s % len(TARGETS)])
        for s in range(start, start + n_sk)
        for i in range(per)
    ]


def _sk(row_id):
    return row_id.split(":")[0].rsplit("-", 1)[0]


@pytest.fixture(scope="module")
def pool():
    c7 = _rows("gq", 700)
    c = _rows("gr", 200)
    first = {_sk(r["id"]) for r in c7}
    return c7, c, first, p6.build_pool(c7, c, first=first, seed=3)


def test_hold_by_skeleton_and_excluded_from_picklist(pool):
    c7, c, first, got = pool
    hold = got["hold"]
    assert len(hold) == sum(p6.HOLD_N.values()) == 600
    src = Counter("C7" if r["id"].startswith("gq-") else "C" for r in hold)
    assert src == {"C7": p6.HOLD_N["C7"], "C": p6.HOLD_N["C"]}  # C′ 450 · C 150
    hold_sks = {_sk(r["id"]) for r in hold}
    # 뼈대 단위 — 검증 줄 뼈대의 줄(검증 줄에 뽑히지 않은 줄까지)은 묶음·고르기 목록 어디에도 없다
    for key in ("pool", "pick"):
        assert not {_sk(r["id"]) for r in got[key]} & set(got["hold_skeletons"])
    assert hold_sks <= set(got["hold_skeletons"])
    n_c7 = len({_sk(r["id"]) for r in c7})
    assert len([s for s in got["hold_skeletons"] if s.startswith("gq-")]) == round(
        n_c7 * p6.HOLD_SHARE
    )
    # 고르기 목록 = 묶음 줄 전부(차례만 표본 층 돌기)
    assert sorted(r["id"] for r in got["pick"]) == sorted(r["id"] for r in got["pool"])
    everything = {r["id"] for r in c7 + c}
    hold_rows = {r["id"] for r in c7 + c if _sk(r["id"]) in set(got["hold_skeletons"])}
    assert {r["id"] for r in got["pool"]} == everything - hold_rows


def test_hold_stays_when_more_skeletons_are_added(pool):
    c7, c, first, got = pool
    more = _rows("gq", 50, start=701)
    again = p6.build_pool(c7 + more, c, first=first, seed=3)
    assert again["hold"] == got["hold"]  # 검증 줄은 첫 묶음에서 정한 그대로
    assert {r["id"] for r in more} <= {r["id"] for r in again["pick"]}  # 늘린 줄은 모두 고르기에


def test_hold_short_keeps_what_there_is():
    c7, c = _rows("gq", 30), _rows("gr", 10)
    got = p6.build_pool(c7, c, first={_sk(r["id"]) for r in c7}, seed=3)
    assert 0 < len(got["hold"]) < 600  # 모자라면 있는 만큼


def test_pool_has_no_train_or_A_rows():
    """기존 C 줄은 grpo6_pool의 gr- 줄 중 시험 전용 달에 닿지 않고 holdout 환자가 보이지 않는 것만 — 학습 줄·A(tr-)는
    넣지 않는다"""
    five_pool = _rows("tr", 5) + _rows("gr", 12)
    leak = _row("gr-005", 9, 0) | {"target": {"name": "query_patient", "args": {}}}
    leak["prompt"][1]["content"] = "앞 대화:\n직원: C-09999 차트\n이번 말: 예약\n오늘: 2026-03-02"
    five_pool.append(leak)
    c_sks = [{"id": f"gr-{i:03d}"} for i in range(1, 13)]
    touched = {"gr-003"}
    got = p6.c_rows(five_pool, c_sks, holdout={"C-09999"}, touches=lambda s: s["id"] in touched)
    assert got and all(r["id"].startswith("gr-") for r in got)
    assert not {_sk(r["id"]) for r in got} & touched
    assert leak["id"] not in {r["id"] for r in got}
    c7 = _rows("gq", 40) + _rows("tr", 2)
    out = p6.build_pool(p6.c7_rows(c7), got, first={f"gq-{i:03d}" for i in range(1, 41)}, seed=1)
    for key in ("pool", "hold", "pick"):
        assert out[key] and {r["id"][:3] for r in out[key]} <= {"gq-", "gr-"}


def test_source_of_marks_c7():
    assert grpo_pick.source_of("gq-001-1:0", set()) == "C′"
    assert grpo_pick.source_of("gr-001-1:0", set()) == "C"  # 기존 그대로


def test_build_c7_mode_has_no_valid_split_or_thinning(conn, tmp_path, monkeypatch):
    """examples.build C′ 모드 — build 안의 valid 나누기·줄이기가 없다(나누기는 pool6 검증 줄 하나, 설계 §4.1).
    줄은 풀 C 모드의 train + valid와 같다"""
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
    c7 = ex.build(skels, cache, seed=7, simple=True, pool_mode=p6.POOL_MODE, **kw)
    c = ex.build(skels, cache, seed=7, simple=True, pool_mode="C", **kw)
    assert c7["grpo"]["valid"] == [] and c7["sft"]["valid"] == []
    assert c["grpo"]["valid"]  # 풀 C는 제 분할이 있다
    ids = sorted(r["id"] for r in c["grpo"]["train"] + c["grpo"]["valid"])
    assert sorted(r["id"] for r in c7["grpo"]["train"]) == ids


def test_build_c7_mode_keeps_every_passing_variant(conn, tmp_path, monkeypatch):
    """C′ 모드는 변형 상한(FIX11_VARIANTS)으로도 줄이지 않는다 — 변형이 상한보다 많아도 통과 변형 전부(풀 C의
    train + valid와 같다)"""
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
    n = ex.FIX11_VARIANTS + 1
    for e in cache.values():
        first = e["output"]["variants"][0]["turns"]
        e["output"]["variants"] = [
            {"turns": [t | {"user": t["user"] + "~" * v} for t in first]} for v in range(n)
        ]
    c7 = ex.build(skels, cache, seed=7, simple=True, pool_mode=p6.POOL_MODE, **kw)
    c = ex.build(skels, cache, seed=7, simple=True, pool_mode="C", **kw)
    ids = sorted(r["id"] for r in c["grpo"]["train"] + c["grpo"]["valid"])
    assert sorted(r["id"] for r in c7["grpo"]["train"]) == ids
    assert any(r["id"].split(":")[0].endswith(f"-{n}") for r in c7["grpo"]["train"])
    assert "보강 11단계 변형 줄임" not in c7["dropped"]


def test_hold_skeletons_fixed_by_first_ids(pool):
    """첫 묶음 뼈대 하나가 빌드 사이에 줄을 다 잃어도 검증 뼈대는 그대로(모집단 = first 뼈대 id)"""
    c7, c, first, got = pool
    lost = sorted(first)[0]
    again = p6.build_pool([r for r in c7 if _sk(r["id"]) != lost], c, first=first, seed=3)
    assert again["hold_skeletons"] == got["hold_skeletons"]


def test_pool6_keeps_protected_files(tmp_path, monkeypatch):
    """5차 산출물·grpo6_* 파일은 읽기만 — 쓰는 파일은 data/r6의 새 파일뿐이고 쓰기 앞뒤 sha256이 같다"""
    names = {p.name for p in p6.PROTECTED}
    assert {"grpo6_pool.jsonl", "grpo6_hold.jsonl", "grpo6_picklist.jsonl"} <= names
    assert {"skeletons_grpo.json", "sft_train.jsonl", "grpo_train.jsonl", "cache.jsonl"} <= names
    outs = {p6.POOL6, p6.HOLD6, p6.PICK6, p6.C7_SKELETONS_FILE, p6.CTX_ROWS}
    assert not outs & set(p6.PROTECTED) and all(p.parent == r6.R6 for p in outs)
    fake = []
    for i, p in enumerate(p6.PROTECTED):
        f = tmp_path / "five" / f"{i}-{p.name}"
        f.parent.mkdir(exist_ok=True)
        f.write_text(f"줄 {i}\n", encoding="utf-8")
        fake.append(f)
    monkeypatch.setattr(p6, "PROTECTED", tuple(fake))
    r6dir = tmp_path / "r6"
    for name in ("POOL6", "HOLD6", "PICK6", "CTX_ROWS"):
        monkeypatch.setattr(p6, name, r6dir / getattr(p6, name).name)
    before = p6.shas()
    got = p6.build_pool(_rows("gq", 20), _rows("gr", 10), first=set(), seed=1)
    p6.write_pool(got, ctx=_rows("gq", 2))
    assert p6.shas() == before and p6.changed(before) == []
    assert p6.POOL6.exists() and p6.HOLD6.exists() and p6.PICK6.exists() and p6.CTX_ROWS.exists()
    fake[0].write_text("바뀜\n", encoding="utf-8")
    assert p6.changed(before) == [str(fake[0])]


# ── 대조군 K 학습 파일(4B RL 설계 §5.1) ─────────────────────


def test_ctl_rows_match_picked_order_and_messages():
    # 채팅 템플릿 렌더링 비교는 노트북 단언(CI 밖) — 여기서는 메시지 모양과 차례만
    picked = [
        {
            "id": f"gq-{i}",
            "prompt": [{"role": "user", "content": f"말 {i}"}],
            "tools": [{"type": "function", "function": {"name": "t"}}],
            "target": {"name": "find_patient", "args": {"q": str(i)}},
        }
        for i in (3, 1, 2)
    ]
    rows = p6.ctl_rows(picked)
    assert [r["id"] for r in rows] == ["gq-3", "gq-1", "gq-2"]
    for g, r in zip(picked, rows, strict=True):
        assert r["messages"][:-1] == g["prompt"]
        assert r["tools"] == g["tools"]
        last = r["messages"][-1]
        assert last["role"] == "assistant"
        assert last["tool_calls"][0]["function"] == {
            "name": "find_patient",
            "arguments": g["target"]["args"],
        }
    with pytest.raises(KeyError):
        p6.ctl_rows([{"id": "x", "prompt": [], "tools": []}])


def test_ctl_cmd_writes_same_ids_in_order(tmp_path, monkeypatch):
    monkeypatch.setattr(p6, "R6", tmp_path)
    picked = [
        {
            "id": i,
            "prompt": [{"role": "user", "content": i}],
            "tools": [],
            "target": {"name": "t", "args": {}},
        }
        for i in ("gq-2", "gq-1")
    ]
    (tmp_path / "grpo_train_hard_x.jsonl").write_text(
        "".join(json.dumps(g) + "\n" for g in picked), encoding="utf-8"
    )
    assert p6.ctl_cmd("x") == 0
    out = [
        json.loads(x)
        for x in (tmp_path / "ctl_train_x.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [r["id"] for r in out] == ["gq-2", "gq-1"]

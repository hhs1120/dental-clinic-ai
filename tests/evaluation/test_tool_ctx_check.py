"""ctx_check(evaluation/finetune/tools/ctx_check.py) — 문맥·자연스러움 검사 조각·판정·덮어쓰기 캐시(4B RL 설계 §2.4·§6.4)"""

import json

import pytest

from evaluation.finetune.tools import ctx_check as cc
from evaluation.finetune.tools import phrasing
from evaluation.finetune.tools import round6 as r6


@pytest.fixture(autouse=True)
def _real_r6_untouched():
    """테스트는 tmp의 private 폴더만 쓴다 — 실제 data/r6의 지도·판정 기록을 쓰거나 지우지 않는다"""
    before = sorted(p.name for p in r6.R6.glob("*")) if r6.R6.exists() else []
    yield
    after = sorted(p.name for p in r6.R6.glob("*")) if r6.R6.exists() else []
    assert after == before


TAIL = "\n오늘: 2026-07-10(금)\n날짜 표:\n어제 2026-07-09\n\n이번 말: {now}\n</external_data>"


def row(sid, n, turn, users, replies=(), gold=None, **extra):
    """grpo 줄 모양 — 앞 대화(users[:-1]와 replies)와 이번 말(users[-1])이 프롬프트에 든다"""
    hist = ""
    if turn:
        lines = []
        for u, r in zip(users[:-1], replies, strict=True):
            lines += [f"직원: {u}", f"AI 비서: {r}", '카드: [{"type": "patient", "id": "C-1"}]']
        hist = "앞 대화:\n" + "\n".join(lines) + "\n"
    user = '<external_data source="input">\n' + hist + TAIL.format(now=users[-1])
    return {
        "id": f"{sid}:{n}",
        "prompt": [{"role": "system", "content": "s"}, {"role": "user", "content": user}],
        "gold_turn": gold or {"tools": ["prep_rows"], "args": {"date": "2026-07-13"}},
        "meta": {"turn": turn},
        **extra,
    }


def two_turn(sid="tr-001-1"):
    """한 대화(2턴) — 첫 턴 줄 둘, 둘째 턴 줄 하나"""
    u = ["오늘 환자 누구야", "첫째 분 잔액"]
    r = ["세 분입니다.\n- 김하나\n- 이둘"]
    return [row(sid, 1, 0, u[:1]), row(sid, 2, 0, u[:1]), row(sid, 3, 1, u, r)]


def test_dialogs_one_per_conversation():
    rows = two_turn("tr-001-1") + [row("tr-001-2", 1, 0, ["다른 말"])]
    got = cc.dialogs(rows)
    assert [d["id"] for d in got] == [
        "tr-001-1",
        "tr-001-2",
    ]  # 같은 턴·같은 변형의 여러 줄은 한 대화
    first = got[0]
    assert first["variant_key"] == "tr-001-1"
    assert first["turns"][0]["user"] == "오늘 환자 누구야"
    assert first["turns"][0]["reply"].startswith("세 분입니다.")
    assert "카드:" not in first["turns"][0]["reply"]
    assert first["turns"][1] == {"user": "첫째 분 잔액", "reply": ""}  # 마지막 답은 줄에 없다
    assert [g["args"] for g in first["gold"]] == [{"date": "2026-07-13"}] * 2
    assert cc.split_key("tr-001-2") == ("tr-001", 2)


def pairs(n):
    rows = []
    for i in range(n):
        for side in ("familiar", "unseen"):
            rows.append(
                row(f"p{i:02d}-{side}", 1, 0, [f"말 {i}{side[0]}"], pair=f"p{i:02d}", side=side)
            )
    return rows


def chunk_dialogs(paths):
    return [json.loads(x) for p in paths for x in p.read_text(encoding="utf-8").splitlines()]


def test_blind_export_hides_side(tmp_path):
    priv = tmp_path / "priv"
    paths = cc.export("test", pairs(6), tmp_path, seed=7, blind=True, chunk=4, private=priv)
    texts = "".join(p.read_text(encoding="utf-8") for p in paths).lower()
    assert (
        "familiar" not in texts and "unseen" not in texts and "side" not in texts
    )  # 쪽 표시 없음
    assert "pair" not in texts and "p00" not in texts  # 짝을 가리키는 열쇠도 없다
    mapping = json.loads(cc.blind_map_path(priv, "test").read_text(encoding="utf-8"))
    chunk_of = {d["id"]: i for i, p in enumerate(paths) for d in chunk_dialogs([p])}
    assert len(chunk_of) == 12
    by_pair = {}
    for pid, key in mapping.items():
        by_pair.setdefault(key["pair"], []).append(pid)
    for a, b in by_pair.values():
        assert chunk_of[a] != chunk_of[b]  # 짝 두 쪽은 다른 조각
    order = [d["id"] for d in chunk_dialogs(paths)]
    assert order != sorted(order, key=lambda i: mapping[i]["key"])  # 뒤섞인 차례
    assert (
        cc.export("test", pairs(6), tmp_path, seed=7, blind=True, chunk=4, private=priv) == paths
    )  # 같은 시드 같은 결과


def test_plain_export_chunks_and_reads_verdicts(tmp_path):
    rows = [row(f"tr-{i:03d}-1", 1, 0, [f"말 {i}"]) for i in range(5)]
    paths = cc.export("sft6", rows, tmp_path, seed=1, chunk=2, private=tmp_path / "priv")
    assert [p.name for p in paths] == [f"ctx-sft6-00{i}.jsonl" for i in range(3)]
    assert "familiar" not in paths[0].read_text(encoding="utf-8")
    res = cc.results_dir(tmp_path)
    res.mkdir(parents=True)
    (res / "ctx-sft6-000.claude-code.jsonl").write_text(
        '{"id": "tr-000-1", "verdict": "pass", "reason": ""}\n'
        '{"id": "tr-001-1", "verdict": "flag", "reason": "직원이 초안이라 부름"}\n',
        encoding="utf-8",
    )
    assert cc.read_verdicts(tmp_path) == {"tr-000-1": None, "tr-001-1": "직원이 초안이라 부름"}


def make_cache(variants):
    return {
        "tr-001": {"key": "k1", "item": "tr-001", "output": {"variants": variants}},
        "tr-002": {"key": "k2", "item": "tr-002", "output": {"variants": variants}},
    }


def test_overlay_never_writes_five_cache(tmp_path):
    old = [{"turns": [{"user": f"옛 {v}", "reply": "r"}]} for v in range(3)]
    cache = make_cache(old)
    check = tmp_path / "check_cache.jsonl"
    new = [{"user": "새 말", "reply": "새 답"}]
    cc.add_refill(check, cache, "tr-001", 2, new)
    got = cc.overlay(cache, check)
    assert got["tr-001"]["output"]["variants"][1]["turns"] == new  # 덮어쓴 변형만 바뀜
    assert got["tr-001"]["output"]["variants"][0] == old[0]
    assert got["tr-001"]["output"]["variants"][2] == old[2]
    assert got["tr-002"] == cache["tr-002"]
    assert cache["tr-001"]["output"]["variants"] == old  # 원본 사전도 그대로
    assert cc.overlay_key("k1", 2) != cc.overlay_key("k1", 1)
    assert cc.SFT6_CHECK_STAGE in json.loads(check.read_text(encoding="utf-8"))["stage"]
    stale = make_cache(old) | {
        "tr-001": {"key": "바뀜", "item": "tr-001", "output": {"variants": old}}
    }
    assert cc.overlay(stale, check)["tr-001"]["output"]["variants"] == old  # 작업이 바뀌면 안 씀


def test_flagged_twice_drops_only_that_variant(tmp_path):
    priv = tmp_path / "priv"
    rows = [row(f"tr-001-{v}", 1, 0, [f"말 {v}"]) for v in (1, 2)]
    cc.export("sft6", rows, tmp_path, seed=1, private=priv)
    res = cc.results_dir(tmp_path)
    res.mkdir(parents=True)

    def verdicts(**kw):
        lines = [
            {"id": i, "verdict": "flag" if i in kw else "pass", "reason": kw.get(i, "")}
            for i in ("tr-001-1", "tr-001-2")
        ]
        (res / "ctx-sft6-000.claude-code.jsonl").write_text(
            "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8"
        )

    verdicts(**{"tr-001-1": "초안이라 부름"})
    report = cc.import_verdicts("sft6", tmp_path, priv)
    assert report == {"pass": 1, "flag": 1, "missing": 0}
    assert cc.to_refill(tmp_path, "sft6", priv) == {"tr-001-1"}
    assert cc.dropped(tmp_path, "sft6", priv) == set()
    assert not list(res.glob("*.jsonl"))  # 들여온 결과는 치운다
    cc.export("sft6", rows[:1], tmp_path, seed=1, private=priv)  # 다시 채운 변형만 2회차
    verdicts(**{"tr-001-1": "또 걸림"})
    cc.import_verdicts("sft6", tmp_path, priv)
    assert cc.dropped(tmp_path, "sft6", priv) == {"tr-001-1"}  # 그 변형만 뺀다
    assert cc.to_refill(tmp_path, "sft6", priv) == set()
    assert "tr-001-2" not in cc.dropped(tmp_path, "sft6", priv)  # 같은 뼈대 다른 변형은 남음


def test_blind_flag_drops_pair_together(tmp_path):
    priv = tmp_path / "priv"
    rows = pairs(2)
    paths = cc.export("test", rows, tmp_path, seed=3, blind=True, chunk=2, private=priv)
    mapping = json.loads(cc.blind_map_path(priv, "test").read_text(encoding="utf-8"))
    victim = next(i for i, k in mapping.items() if k["key"] == "p00-unseen")
    res = cc.results_dir(tmp_path)
    res.mkdir(parents=True)
    for p in paths:
        lines = [
            {"id": d["id"], "verdict": "flag" if d["id"] == victim else "pass", "reason": "어색"}
            for d in chunk_dialogs([p])
        ]
        (res / p.name.replace(".jsonl", ".claude-code.jsonl")).write_text(
            "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8"
        )
    cc.import_verdicts("test", tmp_path, priv)
    assert cc.dropped(tmp_path, "test", priv) == {
        "p00"
    }  # 한 쪽만 걸려도 짝째 — 다시 채우지 않는다
    assert cc.to_refill(tmp_path, "test", priv) == set()
    assert not cc.log_path(
        tmp_path
    ).exists()  # 시험지 판정(이유에 시험지 말)은 커밋되는 llm/r6에 쓰지 않는다
    assert "어색" in cc.blind_log_path(priv).read_text(encoding="utf-8")


def test_import_reports_missing(tmp_path):
    priv = tmp_path / "priv"
    cc.export("sft6", [row("tr-001-1", 1, 0, ["말"])], tmp_path, seed=1, private=priv)
    assert cc.import_verdicts("sft6", tmp_path, priv)["missing"] == 1


def test_criteria_and_agent_instructions():
    for mark in ("①", "②", "③", "④", "뼈대에 없는 조건"):
        assert mark in cc.CRITERIA
    assert cc.CHUNK == 90
    assert cc.CHECK_CACHE == phrasing.LLM_DIR / "r6" / "check_cache.jsonl"
    assert "claude-code.jsonl" in cc.__doc__


def test_import_is_scoped_to_its_set(tmp_path):
    priv = tmp_path / "priv"
    cc.export("sft6", [row("tr-001-1", 1, 0, ["말"])], tmp_path, seed=1, private=priv)
    cc.export("test", pairs(1), tmp_path, seed=1, blind=True, private=priv)
    res = cc.results_dir(tmp_path)
    res.mkdir(parents=True)
    other = res / "ctx-sft6-000.claude-code.jsonl"
    other.write_text('{"id": "tr-001-1", "verdict": "pass", "reason": ""}\n', encoding="utf-8")
    ids = [d["id"] for d in chunk_dialogs(sorted(cc.jobs_dir(tmp_path).glob("ctx-test-*.jsonl")))]
    assert all(i.startswith("c-test-") for i in ids)  # 시험지 id에 세트 이름 — 세트끼리 안 겹침
    mine = res / "ctx-test-000.claude-code.jsonl"
    mine.write_text(
        "".join(json.dumps({"id": i, "verdict": "pass", "reason": ""}) + "\n" for i in ids),
        encoding="utf-8",
    )
    assert cc.read_verdicts(tmp_path, "test").keys() == set(ids)
    assert cc.import_verdicts("test", tmp_path, priv)["missing"] == 0
    assert other.exists() and not mine.exists()  # 다른 세트의 끝난 결과는 그대로
    assert cc.import_verdicts("sft6", tmp_path, priv)["pass"] == 1


def test_blind_needs_two_sided_pairs_and_plain_export_clears_map(tmp_path):
    priv = tmp_path / "priv"
    one_sided = [r for r in pairs(2) if not r["id"].startswith("p01-unseen")]
    with pytest.raises(ValueError, match="p01"):
        cc.export("test", one_sided, tmp_path, seed=1, blind=True, private=priv)
    cc.export("test", pairs(1), tmp_path, seed=1, blind=True, private=priv)
    assert cc.blind_map_path(priv, "test").exists()
    cc.export("test", [row("tr-001-1", 1, 0, ["말"])], tmp_path, seed=1, private=priv)
    assert not cc.blind_map_path(priv, "test").exists()  # 옛 지도가 남아 섞이지 않는다


def test_blind_chunks_stay_within_size(tmp_path):
    """시험지 조각도 chunk 크기 안팎(많아야 하나 넘음) — 짝 다른 쪽은 가장 적게 찬 다른 조각에"""
    for seed in range(5):
        for size in (3, 10):
            paths = cc.export(
                "test", pairs(45), tmp_path, seed=seed, blind=True, chunk=size, private=tmp_path
            )
            assert max(len(chunk_dialogs([p])) for p in paths) <= size + 1


def test_set_name_without_dash_and_mode_is_fixed(tmp_path):
    """세트 이름에 '-'가 있으면 조각 glob이 다른 세트를 잡는다 — 막는다. 판정 기록이 있는 세트는 blind·일반을 바꿔
    내지 않는다(옛 기록이 섞인다)"""
    priv = tmp_path / "priv"
    with pytest.raises(ValueError, match="-"):
        cc.export("sft6-x", [row("tr-001-1", 1, 0, ["말"])], tmp_path, seed=1, private=priv)
    with pytest.raises(ValueError, match="-"):
        cc.import_verdicts("sft6-x", tmp_path, priv)
    cc.export("test", pairs(1), tmp_path, seed=1, blind=True, private=priv)
    ids = [d["id"] for d in chunk_dialogs(sorted(cc.jobs_dir(tmp_path).glob("ctx-test-*")))]
    cc.results_dir(tmp_path).mkdir(parents=True)
    (cc.results_dir(tmp_path) / "ctx-test-000.claude-code.jsonl").write_text(
        "".join(json.dumps({"id": i, "verdict": "pass", "reason": ""}) + "\n" for i in ids),
        encoding="utf-8",
    )
    assert cc.import_verdicts("test", tmp_path, priv)["pass"] == 2
    with pytest.raises(ValueError, match="blind"):
        cc.export("test", [row("tr-001-1", 1, 0, ["말"])], tmp_path, seed=1, private=priv)


def test_unfamiliar_wording_rule_only_for_blind():
    """'낯선 표현 자체는 걸지 않음'은 시험지(blind) 지시에만 — 학습 줄 검사에는 붙지 않는다"""
    assert "낯선 표현" not in cc.CRITERIA and "낯선 표현" in cc.criteria(blind=True)
    assert cc.criteria(blind=False) == cc.CRITERIA


def test_history_warns_on_unmarked_line(capsys):
    """표시(직원·AI 비서·카드) 없는 줄이 답 앞에 오면 버리되 경고한다"""
    got = cc._history("직원: 첫 말\n이어지는 직원 말\nAI 비서: 답\n둘째 줄")
    assert got == [("첫 말", "답\n둘째 줄")]
    assert "이어지는 직원 말" in capsys.readouterr().err

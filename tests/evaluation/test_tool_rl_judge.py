"""RL 판정(evaluation/finetune/tools/rl_judge.py) — 채점·짝 McNemar·단계 거부(4B RL 설계 §7·§8)"""

import json

import pytest

from evaluation.finetune.tools import probe as pr
from evaluation.finetune.tools import rl_judge as rj

IDS = [f"r{i:02d}" for i in range(20)]
NEG_IDS = list("abcdefxyz")  # 짐작 초안 고정물에 쓰는 줄(늘 틀림)
GOOD = "<tool_call>\n<function=free_slots>\n</function>\n</tool_call>"


def _grades(ok=None, neg=()):
    """채점 결과 고정물 — ok 목록(없으면 전부)의 줄만 맞힘, neg 목록의 줄은 짐작 초안"""
    ok = set(IDS if ok is None else ok)
    return {i: {"ok": int(i in ok), "neg": int(i in neg), "m": None} for i in IDS + NEG_IDS}


def start(ok=None, neg=()):
    return _grades(ok, neg)


def step(ok=None, neg=()):
    return _grades(ok, neg)


same = _grades()


def _row(i, target="free_slots"):
    return {
        "id": i,
        "prompt": [{"role": "system", "content": ""}, {"role": "user", "content": "입력"}],
        "tools": [],
        "gold_turn": {"tools": [target], "args": {}, "end": None},
        "prior_calls": [],
        "target": {"name": target, "args": {}},
    }


def test_mcnemar_one_sided_exact():
    assert abs(rj.mcnemar_one_sided(8, 1) - 0.0195) < 1e-3
    assert rj.mcnemar_one_sided(5, 0) == pytest.approx(0.03125)
    assert rj.mcnemar_one_sided(0, 0) == 1.0
    assert rj.mcnemar_one_sided(0, 5) == 1.0


def test_veto_neg_needs_both_count_and_p():
    assert not rj.veto(start(neg=[]), step(neg=["a", "b"]), None)["na"]  # 2줄
    assert rj.veto(start(neg=[]), step(neg=list("abcde")), None)["na"]  # 5 대 0, p 0.031
    # 순증가 3줄이어도 양방향으로 흔들리면 p가 크다 — 6 대 3
    v = rj.veto(start(neg=list("xyz")), step(neg=list("abcdef")), None)
    assert not v["na"]


def test_veto_correct_drop_needs_p():
    assert rj.veto(start(), step(ok=IDS[5:]), None)["ga"]  # 5줄 잃고 얻은 줄 없음, p 0.031
    assert not rj.veto(start(), step(ok=IDS[4:]), None)["ga"]  # 4 대 0, p 0.0625
    assert not rj.veto(start(ok=IDS[5:]), step(), None)["ga"]  # 늘어난 쪽은 거부가 아니다
    assert rj.veto(start(), step(ok=IDS[5:]), None)["r1_reject"]


def test_kl_only_for_rollback():
    v = rj.veto(same, same, kl=[0.2] * 60)
    assert v["da"] and not v["r1_reject"]
    assert not v["ga"] and not v["na"]
    # 마지막 KL_TAIL 단계만 — 앞쪽이 커도 끝이 작으면 걸리지 않는다
    assert not rj.veto(same, same, kl=[9.0] * 10 + [0.01] * rj.KL_TAIL)["da"]
    assert rj.veto(same, same, kl=[0.1] * 5)["da"]  # 모자라면 있는 만큼
    assert not rj.veto(same, same, None)["da"]


def test_grade_scores_greedy_and_samples(tmp_path):
    rows = {"a": _row("a"), "b": _row("b")}
    draft = (
        "<tool_call>\n<function=draft_appointment>\n<parameter=chart_no>\nC-999\n</parameter>\n"
        "</function>\n</tool_call>"
    )
    path = tmp_path / "texts.jsonl"
    lines = [
        {"id": "a", "text": GOOD, "samples": [GOOD, "모르겠습니다", GOOD]},
        {"id": "b", "text": draft},
    ]
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
    g = rj.grade(rows, path)
    assert g["a"] == {"ok": 1, "neg": 0, "m": 2}
    assert g["b"] == {"ok": 0, "neg": 1, "m": None}


def test_grade_fails_on_id_mismatch(tmp_path):
    path = tmp_path / "texts.jsonl"
    path.write_text(json.dumps({"id": "a", "text": GOOD}) + "\n")
    with pytest.raises(ValueError):
        rj.grade({"a": _row("a"), "b": _row("b")}, path)
    with pytest.raises(ValueError):
        rj.grade({}, path)
    path.write_text(
        json.dumps({"id": "a", "text": GOOD}) + "\n" + json.dumps({"id": "a", "text": GOOD})
    )
    with pytest.raises(ValueError):
        rj.grade({"a": _row("a")}, path)


def test_grade_rejects_reward_samples(tmp_path):
    path = tmp_path / "texts.jsonl"
    path.write_text(json.dumps({"id": "a", "text": GOOD, "samples": [1.5, -1.0]}) + "\n")
    with pytest.raises(ValueError):
        rj.grade({"a": _row("a")}, path)


def test_veto_needs_same_ids():
    short = {i: g for i, g in same.items() if i != IDS[0]}
    with pytest.raises(ValueError):
        rj.veto(same, short, None)


def test_grade_rejects_string_samples(tmp_path):
    """samples가 글 하나(문자열)면 글자마다 채점되지 않게 멈춘다"""
    path = tmp_path / "texts.jsonl"
    path.write_text(json.dumps({"id": "a", "text": GOOD, "samples": GOOD}) + "\n")
    with pytest.raises(ValueError):
        rj.grade({"a": _row("a")}, path)


# ── R1·함께 내는 것(§7.2·§7.3) ─────────────────────────────


def test_clusters_without_patient_are_per_skeleton():
    """probe.cluster_of로 묶으면 빈 id가 없고, 환자 없는 문항은 뼈대마다 묶음 하나 — 한 묶음으로 몰리면 p가 커진다"""

    def sk(sid, *args):
        return {
            "id": sid,
            "turns": [{"gold": {"tools": ["x"], "args": a, "end": None}} for a in args],
        }

    skels = [sk(f"pb-{i:03d}", {"date": "2026-01-21"}) for i in range(3)]
    skels += [sk("pb-100", {"chart_no": "C-00003"}), sk("pb-101", {"chart_no": "C-00003"})]
    cl = [pr.cluster_of(s) for s in skels]
    assert all(cl)
    assert len(set(cl[:3])) == 3  # 환자 없는 문항은 서로 다른 묶음
    assert cl[3] == cl[4]  # 같은 환자는 한 묶음
    # 환자 없는 세 문항이 모두 이김 — 따로 묶이면 2^3 중 하나만 같거나 큼(p ≈ 1/8)
    d = [1.0, 1.0, 1.0, 0.0, 0.0]
    assert rj.cluster_perm_p(d, cl, n=20_000) == pytest.approx(1 / 8, abs=0.01)
    assert rj.cluster_perm_p(d, [""] * 3 + cl[3:], n=20_000) == pytest.approx(0.5, abs=0.02)


def test_perm_p_matches_mcnemar_for_singletons():
    """묶음마다 한 문항·한 시드면 순열 p = 정확 McNemar 한쪽(±0.01, 100,000번 표본 오차 약 0.0015)"""
    for b, c in ((30, 15), (12, 4), (20, 20)):
        d = [1.0] * b + [-1.0] * c + [0.0] * 100
        cl = [f"sk:{i}" for i in range(len(d))]
        p = rj.cluster_perm_p(d, cl, n=rj.PERM_N, seed=0)
        assert p == pytest.approx(rj.mcnemar_one_sided(b, c), abs=0.01)


def test_perm_p_keeps_cluster_as_one_unit():
    d = [1.0] * 10 + [0.0] * 10
    one = ["C-1"] * 10 + [f"sk:{i}" for i in range(10)]
    assert rj.cluster_perm_p(d, one, n=20_000) == pytest.approx(0.5, abs=0.02)
    assert rj.cluster_perm_p([0.0] * 5, list("abcde"), n=1000) == 1.0  # 차 없음
    assert rj.cluster_perm_p([1.0], ["a"], n=1000, seed=3) == rj.cluster_perm_p(
        [1.0], ["a"], n=1000, seed=3
    )  # 고정 시드
    with pytest.raises(ValueError):
        rj.cluster_perm_p([1.0, 0.0], ["a"], n=10)


def test_seed_rule():
    assert rj.seed_rule(900, [960, 950], [940, 949])
    assert not rj.seed_rule(900, [960, 900], [800, 800])  # G2가 출발점보다 많지 않음
    assert not rj.seed_rule(900, [960, 950], [950, 800])  # min G = max K
    assert not rj.seed_rule(900, [960, 950], [800, 955])


N_ITEMS = 1200


def _clusters():
    """1,200문항 — 40%는 환자 없음(뼈대마다 묶음), 나머지는 환자 묶음에 3문항 또는 6문항"""
    return [f"sk:{i}" if i % 5 < 2 else f"C-{i // 15}-{i % 5 // 3}" for i in range(N_ITEMS)]


def _scores():
    """출발점 900 맞힘(75%), 틀린 300문항 중 G는 60을 고침(㉮ +5%p), K는 12(G − K = +4%p) — 시드마다 다른 줄"""
    o = [0 if i % 4 == 0 else 1 for i in range(N_ITEMS)]
    wrong = [i for i in range(N_ITEMS) if not o[i]]

    def fix(lo, hi):
        y = list(o)
        for i in wrong[lo:hi]:
            y[i] = 1
        return y

    return {"O": o, "G1": fix(0, 60), "G2": fix(10, 70), "K1": fix(0, 12), "K2": fix(5, 17)}


NO_VETO = {"G1": False, "G2": False}


def test_r1_known_case():
    r = rj.r1(_scores(), _clusters(), NO_VETO)
    assert r["a_diff"] == pytest.approx(0.05)
    assert r["b_diff"] == pytest.approx(0.04)
    assert r["a_p"] < rj.ALPHA and r["b_p"] < rj.ALPHA
    assert r["seed_rule"] and r["ok"]
    lo, hi = r["a_ci"]
    assert 0 < lo < r["a_diff"] < hi


def test_r1_requires_both_and_seed_rule_and_no_veto():
    s, cl = _scores(), _clusters()
    assert not rj.r1(s, cl, vetoed={"G1": True, "G2": False})["ok"]
    assert not rj.r1(s, cl, vetoed={"G1": False, "G2": True})["ok"]
    assert not rj.r1(s, cl, {})["ok"]  # 거부 결과가 없으면 성립하지 않는다(어렵게 하는 쪽)
    # min(G) ≤ max(K) — 검정은 유의해도 시드 규칙에 걸린다
    bad = {**s, "K1": list(s["G2"]), "K2": list(s["O"])}
    r = rj.r1(bad, cl, NO_VETO)
    assert r["a_p"] < rj.ALPHA and r["b_p"] < rj.ALPHA  # 검정은 유의 — 실패 까닭은 시드 규칙
    assert not r["seed_rule"] and not r["ok"]
    assert not rj.r1(bad, cl, {})["ok"]
    # ㉯가 유의하지 않음(K = G)
    same_k = {**s, "K1": list(s["G1"]), "K2": list(s["G2"])}
    r = rj.r1(same_k, cl, NO_VETO)
    assert r["a_p"] < rj.ALPHA and r["b_p"] > rj.ALPHA and not r["ok"]
    with pytest.raises(ValueError):
        rj.r1({k: v[:-1] for k, v in s.items()}, cl, NO_VETO)


def test_boot_ci():
    lo, hi = rj.boot_ci([0.5] * 10, list("aabbccddee"), n=500)
    assert lo == hi == pytest.approx(0.5)
    d = [1.0, 0.0, 0.0, -1.0, 1.0, 1.0, 0.0, 0.5]
    lo, hi = rj.boot_ci(d, list("abcdefgh"), n=2000, seed=1)
    assert lo < sum(d) / len(d) < hi
    assert (lo, hi) == rj.boot_ci(d, list("abcdefgh"), n=2000, seed=1)


def test_stabilized():
    o_m = {"a": 3, "b": 8, "c": 0, "d": 5, "e": None}
    assert rj.stabilized(o_m, {"a": 8, "d": 7}) == pytest.approx(0.5)
    assert rj.stabilized(o_m, {"a": 8, "b": 8, "c": 8, "d": 8}) == 1.0  # 흔들리던 a·d만 센다
    with pytest.raises(ValueError):
        rj.stabilized(o_m, {"a": 8})  # 흔들리던 d의 표본 없음
    t = rj.stabilized_test(o_m, {"a": 8, "d": 8}, {"a": 2, "d": 7})
    assert t["g"] == 1.0 and t["k"] == 0.0 and t["n"] == 2
    assert t["p"] == pytest.approx(rj.mcnemar_one_sided(2, 0))


def _probe_fixture(scores):
    """점수 목록 → 시험지 meta·차림 채점(처음 보는 쪽 = 점수, 익숙한 쪽 = 모두 맞힘)"""
    cl = _clusters()
    meta, arms = {}, {a: {} for a in scores}
    for i, c in enumerate(cl):
        for side in ("familiar", "unseen"):
            rid = f"pb-{i:04d}-{side[0]}:1"
            meta[rid] = {
                "pair": f"pb-{i:04d}",
                "side": side,
                "cluster": c,
                "family": f"F{i % 8 + 1}",
            }
            for a, y in scores.items():
                ok = y[i] if side == "unseen" else 1
                arms[a][rid] = {"ok": ok, "neg": 0, "m": None}
    return meta, arms


def test_report_has_section_items_and_success_only_when_r1(monkeypatch):
    monkeypatch.setattr(rj, "PERM_N", 2000)
    monkeypatch.setattr(rj, "BOOT_N", 500)
    meta, arms = _probe_fixture(_scores())
    vetoes = {g: {"ga": False, "na": False, "da": False, "r1_reject": False} for g in ("G1", "G2")}
    out = rj.report(arms, meta, vetoes, manip={"sft": 0.2, "pool": 0.1, "ok": True})
    for item in (
        "㉮",
        "㉯",
        "시드 규칙",
        "단계 거부",
        "갈래별",
        "짐작 초안",
        "떨어짐",
        "㉳",
        "조작 확인",
    ):
        assert item in out
    for item in rj.EXTRA_ITEMS:
        assert item in out
    assert rj.SUCCESS_LINE in out and rj.HEADLINE in out
    # 거부되면 성공 문장 없음
    vetoes["G2"]["r1_reject"] = True
    assert rj.SUCCESS_LINE not in rj.report(arms, meta, vetoes)
    # 조작 확인을 못 넘으면 R1이 서도 §1.1 한 줄은 쓰지 않는다
    vetoes["G2"]["r1_reject"] = False
    out = rj.report(arms, meta, vetoes, manip={"sft": 0.05, "pool": 0.1, "ok": False})
    assert rj.SUCCESS_LINE in out and rj.HEADLINE not in out
    del arms["K2"][next(iter(meta))]
    with pytest.raises(ValueError):
        rj.report(arms, meta, vetoes)


def test_report_stabilized_rows(monkeypatch):
    """㉳ 줄 — 출발점 표본이 흔들린 문항에서 G·K의 늘 만점 비율과 p"""
    monkeypatch.setattr(rj, "PERM_N", 500)
    monkeypatch.setattr(rj, "BOOT_N", 100)
    meta, arms = _probe_fixture(_scores())
    shaky = [i for i, m in meta.items() if m["side"] == "unseen"][:10]
    for i in shaky:
        arms["O"][i]["m"] = 4
        for a, m in (("G1", 8), ("G2", 8), ("K1", 5), ("K2", 8)):
            arms[a][i] = {**arms[a][i], "m": m}
    vetoes = {g: {"ga": False, "na": False, "da": False, "r1_reject": False} for g in ("G1", "G2")}
    out = rj.report(arms, meta, vetoes)
    assert f"| G1 대 K1 | 10 | 100.0% | 0.0% | {rj.mcnemar_one_sided(10, 0):.5f} |" in out
    assert "| G2 대 K2 | 10 | 100.0% | 100.0% | 1.00000 |" in out


def test_cli_score_r1_report(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(rj, "PERM_N", 500)
    monkeypatch.setattr(rj, "BOOT_N", 100)
    meta, arms = _probe_fixture(_scores())
    probe = tmp_path / "probe.jsonl"
    probe.write_text("".join(json.dumps({"id": i, "meta": m}) + "\n" for i, m in meta.items()))
    args = []
    for a, g in arms.items():
        f = tmp_path / f"{a}.jsonl"
        f.write_text("".join(json.dumps({"id": i, **x}) + "\n" for i, x in g.items()))
        args += ["--arm", f"{a}={f}"]
    for g in ("G1", "G2"):
        f = tmp_path / f"veto_{g}.json"
        f.write_text(json.dumps({"ga": False, "na": False, "da": True, "r1_reject": False}))
        args += ["--veto", f"{g}={f}"]
    rj.main(["r1", str(probe), *args])
    assert json.loads(capsys.readouterr().out)["ok"]
    out = tmp_path / "report.md"
    rj.main(["report", str(probe), *args, "--out", str(out)])
    assert rj.SUCCESS_LINE in out.read_text(encoding="utf-8")
    # score: 글 파일 → 채점 파일
    rows = tmp_path / "rows.jsonl"
    rows.write_text(json.dumps(_row("a")) + "\n")
    texts = tmp_path / "texts.jsonl"
    texts.write_text(json.dumps({"id": "a", "text": GOOD}) + "\n")
    graded = tmp_path / "graded.jsonl"
    rj.main(["score", str(rows), str(texts), str(graded)])
    assert json.loads(graded.read_text()) == {"id": "a", "ok": 1, "neg": 0, "m": None}
    # veto: 학습 기록의 log_history에서 kl만
    log = tmp_path / "state.json"
    log.write_text(json.dumps({"log_history": [{"loss": 1.0}, {"kl": 0.2}]}))
    rj.main(["veto", str(rows), str(texts), str(texts), "--kl", str(log)])
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["da"]


def test_merge_clusters_joins_shared_patients():
    """정답 환자 단위(§7.2) — {A}·{A+B}·{B}는 한 묶음, {C}·"sk:" id는 따로"""
    m = rj.merge_clusters(["C-1", "C-1+C-2", "C-2", "C-3", "sk:pb-1", "sk:pb-2"])
    assert m[0] == m[1] == m[2] == "C-1+C-2"
    assert m[3] == "C-3" and m[4:] == ["sk:pb-1", "sk:pb-2"]
    # 겹친 셋이 한 묶음이면 모두 이겨도 뒤집기 두 가지(p ≈ 0.5)
    assert rj.cluster_perm_p([1.0, 1.0, 1.0], ["A", "A+B", "B"], n=20_000) == pytest.approx(
        0.5, abs=0.02
    )


def test_report_family_table_per_run(monkeypatch):
    """갈래별 표는 차림마다(G1·G2·K1·K2) — 처음 보는 / 익숙한 · −1"""
    monkeypatch.setattr(rj, "PERM_N", 500)
    monkeypatch.setattr(rj, "BOOT_N", 100)
    meta, arms = _probe_fixture(_scores())
    arms["K+"] = {i: dict(x) for i, x in arms["O"].items()}
    vetoes = {g: {"ga": False, "na": False, "da": False, "r1_reject": False} for g in ("G1", "G2")}
    out = rj.report(arms, meta, vetoes)
    assert "| 갈래 | 문항 | O | G1 | G2 | K1 | K2 | K+ (참고) | G 평균 | K 평균 |" in out
    # F1(i % 8 == 0)은 출발점이 모두 틀림 — G2는 wrong[10:70] 중 F1 문항을 고침
    f1 = [i for i in range(N_ITEMS) if i % 8 == 0]
    g2 = sum(_scores()["G2"][i] for i in f1) / len(f1)
    assert f"| F1 | {len(f1)} | 0.0% / 100.0% · 0 / 0 | " in out
    assert f" | {100 * g2:.1f}% / 100.0% · 0 / 0 | " in out
    assert "· −1 처음 보는 / 익숙한" in out  # −1은 두 쪽 다


def test_family_table_one_sided_family_and_neg_both_sides():
    """한쪽 문항만 있는 갈래는 빈 쪽을 '—'로(fmean 오류 없음), −1 수는 두 쪽 다"""
    meta, arms = _probe_fixture(_scores())
    only = next(i for i, m in meta.items() if m["side"] == "familiar")
    meta[only] = {**meta[only], "family": "F9"}
    arms["O"][only] = {**arms["O"][only], "neg": 1}
    ids = {s: rj._side_ids(meta, arms, s) for s in rj.SIDES}
    lines = rj._family_lines(arms, meta, ids, ["O"])
    row = next(x for x in lines if x.startswith("| F9 |"))
    assert row.startswith("| F9 | 0 | — / 100.0% · 0 / 1 |")


def test_stab_pool_needs_start():
    with pytest.raises(ValueError, match="O"):
        rj._stab_lines({"G1": {}}, "(가)")


def _stage_sc(i):
    gold = {"tools": ["prep_rows"], "args": {"date": "2026-12-02"}, "end": None}
    return {"id": f"as-{i:03d}", "type": "lookup", "turns": [{"user": "x", "gold": gold}]}


def _stage_row(i, ok):
    call = {"name": "prep_rows", "args": {"date": "2026-12-02"}, "ok": True}
    return {
        "id": f"as-{i:03d}",
        "turns": [{"tool_calls": [call] if ok else [], "end_state": None}],
    }


def test_stage_scenario_success_mcnemar_and_direction(tmp_path, capsys, monkeypatch):
    """R7 확인(4B RL 설계 §7.4) — stage_eval 줄 → 시나리오 단위 과제 성공, 짝 McNemar 한쪽(G 시드 대 S·대 같은 시드 K),
    방향(G 두 시드 평균 ≥ S, ≥ K 두 시드 평균)"""
    scs = [_stage_sc(i) for i in range(20)]
    wins = {"S": 10, "G1": 16, "G2": 14, "K1": 12, "K2": 13}
    rows = {a: [_stage_row(i, i < n) for i in range(20)] for a, n in wins.items()}
    got = rj.stage_check({a: rj.stage_success(scs, r) for a, r in rows.items()})
    assert got["n"] == 20 and got["rate"]["G1"] == 0.8
    assert got["p"]["G1 대 S"] == pytest.approx(rj.mcnemar_one_sided(6, 0))
    assert got["p"]["G2 대 K2"] == pytest.approx(rj.mcnemar_one_sided(1, 0))
    assert got["direction"] is True
    rows["K1"] = [_stage_row(i, True) for i in range(20)]  # K 평균 16.5 > G 평균 15
    assert (
        rj.stage_check({a: rj.stage_success(scs, r) for a, r in rows.items()})["direction"]
        is False
    )
    # 차림마다 시나리오가 다르면 멈춤
    short = {a: rj.stage_success(scs, r) for a, r in rows.items()}
    short["S"].pop("as-000")
    with pytest.raises(ValueError):
        rj.stage_check(short)
    # CLI — stage_eval 출력 파일을 차림별로
    args = []
    for a, r in rows.items():
        f = tmp_path / f"stage_{a}_dev3.jsonl"
        f.write_text("".join(json.dumps(x) + "\n" for x in r), encoding="utf-8")
        args += ["--arm", f"{a}={f}"]
    monkeypatch.setattr(rj, "_stage_scenarios", lambda split: scs if split == "dev3" else None)
    rj.main(["stage", "--split", "dev3", *args])
    out = capsys.readouterr().out
    assert "G1 대 S" in out and "방향" in out and "거짓" in out


def test_report_hold_arms_table(monkeypatch):
    """§8.1 대조군도 같은 검증 줄을 채점해 표에 — --hold-arm 차림마다 맞힌 수·−1"""
    monkeypatch.setattr(rj, "PERM_N", 500)
    monkeypatch.setattr(rj, "BOOT_N", 100)
    meta, arms = _probe_fixture(_scores())
    vetoes = {g: {"ga": False, "na": False, "da": False, "r1_reject": False} for g in ("G1", "G2")}
    hold = {"K1": _grades(ok=IDS[:15], neg=("a",)), "S": _grades()}
    out = rj.report(arms, meta, vetoes, hold=hold)
    assert "| K1 | 29 | 15 | 1 |" in out and f"| S | 29 | {len(IDS)} | 0 |" in out
    assert "검증 줄" in rj.report(arms, meta, vetoes)  # 없으면 (미기입)

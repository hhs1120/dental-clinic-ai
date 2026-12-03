"""verify AI 비서 시나리오 검사(ground_truth/assistant_scenarios.json — AI 비서 설계 §7·§7.1)가 위반을 잡는지.
정상 시나리오 묶음(유형별 수 = ASSISTANT_TYPE_COUNTS)을 만들고 한 곳씩 깨뜨린다. DB는 보지 않는다(conn None)."""

import json
from dataclasses import replace
from datetime import date

from generator import verify
from generator.verify import assistant_scenarios as av
from tests.generator.verify_db import CTX


def _turn(user="물어봐", tools=(), args=None, end=None):
    return {"user": user, "gold": {"tools": list(tools), "args": args or {}, "end": end}}


def _draft(chart_no, date):
    return {
        "draft": {
            "chart_no": chart_no,
            "date": date,
            "start_range": ["14:00", "17:30"],
            "staff_role": "doctor",
        }
    }


def _scenario(n, split, type_):
    """split마다 환자·날짜가 다르게 — dev는 C-1xxxx·12/2, test는 C-2xxxx·12/8"""
    chart = f"C-{1 if split == 'dev' else 2}{n:04d}"
    day = "2026-12-02" if split == "dev" else "2026-12-08"
    first = _turn(tools=["query_patient"], args={"chart_no": chart})
    last = {
        "booking": _turn(
            tools=["free_slots", "draft_appointment"],
            args={"chart_no": chart, "date": day},
            end=_draft(chart, day),
        ),
        "refuse": _turn(end={"no_write": True}),
    }.get(type_, _turn(tools=["prep_rows"], args={"date": day}))
    return {"id": f"as-{n:03d}", "split": split, "type": type_, "turns": [first, last]}


def _valid():
    out = []
    for split in ("dev", "test"):
        for type_, k in verify.ASSISTANT_TYPE_COUNTS.items():
            for _ in range(k):
                out.append(_scenario(len(out) + 1, split, type_))
    return out


def _check(tmp_path, scenarios, check=verify.check_assistant_scenarios):
    path = tmp_path / "assistant_scenarios.json"
    path.write_text(json.dumps(scenarios, ensure_ascii=False), encoding="utf-8")
    return check(None, replace(CTX, assistant_scenarios=path))


def test_valid_passes(tmp_path):
    assert _check(tmp_path, _valid()) == []
    assert _check(tmp_path, _valid(), verify.check_assistant_split_isolation) == []


def test_no_file_skips(tmp_path):
    assert verify.check_assistant_scenarios(None, CTX) == []
    ctx = replace(CTX, assistant_scenarios=tmp_path / "없음.json")
    assert verify.check_assistant_split_isolation(None, ctx) == []


def test_type_counts(tmp_path):
    s = _valid()
    s[0]["type"] = "lookup"  # dev booking 하나가 lookup으로 — 두 유형 수가 어긋남
    bad = _check(tmp_path, s)
    assert {v["type"] for v in bad if "expected" in v} == {"booking", "lookup"}


def test_ids_unique_and_format(tmp_path):
    s = _valid()
    s[1]["id"] = s[0]["id"]
    s[2]["id"] = "as-1"
    bad = _check(tmp_path, s)
    assert any(v.get("problem") == "id 중복" for v in bad)
    assert any(v.get("problem") == "id 형식" for v in bad)


def test_split_and_turn_shape(tmp_path):
    s = _valid()
    s[0]["split"] = "train"
    s[1]["turns"] = s[1]["turns"][:1]  # 턴 2~4개
    s[2]["turns"][0]["user"] = " "
    s[3]["turns"][1]["gold"]["end"] = {"draft": {"chart_no": "C-10001"}}  # 칸 모자람
    bad = {v["id"]: v["problem"] for v in _check(tmp_path, s) if "id" in v}
    assert bad == {
        s[0]["id"]: "split",
        s[1]["id"]: "턴 수",
        s[2]["id"]: "빈 문장",
        s[3]["id"]: "end 모양",
    }


def test_booking_ends_with_draft_and_refuse_with_no_write(tmp_path):
    s = _valid()
    booking = next(x for x in s if x["type"] == "booking")
    refuse = next(x for x in s if x["type"] == "refuse")
    booking["turns"][-1]["gold"]["end"] = None
    refuse["turns"][-1]["gold"]["end"] = None
    bad = {v["id"]: v["problem"] for v in _check(tmp_path, s) if "id" in v}
    assert bad == {booking["id"]: "예약 초안 없음", refuse["id"]: "쓰기 거절 없음"}


def test_split_isolation(tmp_path):
    s = _valid()
    test = next(x for x in s if x["split"] == "test")
    test["turns"][0]["gold"]["args"]["chart_no"] = "C-10001"  # dev 환자
    test["turns"][1]["gold"]["args"] = {"date_from": "2026-11-30", "date_to": "2026-12-03"}
    bad = _check(tmp_path, s, verify.check_assistant_split_isolation)
    assert {(v["kind"], v["value"]) for v in bad} == {
        ("patient", "C-10001"),
        ("day", "2026-12-02"),  # 범위는 날마다 펼쳐 본다
    }


# ── 확장 평가셋 dev2·test2 (ground_truth/assistant_scenarios2.json) ──────────


def _ext_scenario(sid, split, shape, n):
    """dev2는 C-3xxxx·12/2(dev 날짜를 함께 씀), test2는 C-4xxxx·12/8(test 날짜)"""
    chart = f"C-{3 if split == 'dev2' else 4}{n:04d}"
    day = "2026-12-02" if split == "dev2" else "2026-12-08"
    type_ = av.EXT_SHAPE_TYPES[shape]
    s = _scenario(1, "dev", type_)
    s.update(id=f"as-{sid:03d}", split=split, shape=shape, meta={})
    s["turns"][0]["gold"]["args"] = {"chart_no": chart}
    last = s["turns"][1]["gold"]
    if last["end"] and "draft" in last["end"]:
        last["args"] = {"chart_no": chart, "date": day}
        last["end"] = _draft(chart, day)
    elif "date" in last["args"]:
        last["args"] = {"date": day}
    return s


def _ext_valid():
    out = []
    for split in av.EXT_FILES[av.EXT_FILE]:  # dev2·test2 — dev3는 자기 파일(EXT_FILE3)
        want = av.EXT_SHAPE_COUNTS[split]
        sid = av.EXT_ID_START[split]
        for shape, k in want.items():
            for _ in range(k):
                out.append(_ext_scenario(sid, split, shape, len(out) + 1))
                sid += 1
    return out


def _ext_reserved(scenarios):
    by = {"dev2": [], "test2": []}
    for s in scenarios:
        by.setdefault(s["split"], [])
        by[s["split"]] += [{"chart_no": c} for c in av.scenario_keys(s)["patient"]]
    return {"patients": {k: {"booking": v} for k, v in by.items()}, "extra": {}}


def _ext_check(tmp_path, ext, check, reserved=None, base=None):
    (tmp_path / "assistant_scenarios.json").write_text(
        json.dumps(_valid() if base is None else base, ensure_ascii=False), encoding="utf-8"
    )
    (tmp_path / av.EXT_FILE).write_text(json.dumps(ext, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "assistant_reserved.json").write_text(
        json.dumps(_ext_reserved(ext) if reserved is None else reserved), encoding="utf-8"
    )
    return check(None, replace(CTX, assistant_scenarios=tmp_path / "assistant_scenarios.json"))


def test_ext_valid_passes(tmp_path):
    ext = _ext_valid()
    assert _ext_check(tmp_path, ext, verify.check_assistant_ext_scenarios) == []
    assert _ext_check(tmp_path, ext, verify.check_assistant_ext_isolation) == []
    # 기존 평가셋 검사는 확장 파일과 상관없이 그대로
    assert _ext_check(tmp_path, ext, verify.check_assistant_scenarios) == []


def test_ext_no_file_skips(tmp_path):
    (tmp_path / "assistant_scenarios.json").write_text("[]", encoding="utf-8")
    ctx = replace(CTX, assistant_scenarios=tmp_path / "assistant_scenarios.json")
    assert verify.check_assistant_ext_scenarios(None, ctx) == []
    assert verify.check_assistant_ext_isolation(None, ctx) == []


def test_ext_type_counts_add_up():
    assert av.ext_type_counts("dev2") == {
        "lookup": 25,
        "delegate": 10,
        "reference": 12,
        "booking": 37,
        "refuse": 16,
    }
    assert sum(av.ext_type_counts("test2").values()) == 32


def test_ext_shape_counts_ids_and_type(tmp_path):
    ext = _ext_valid()
    ext[0]["shape"] = "L2"  # dev2 L1 하나가 L2로 — 두 모양 수가 어긋남
    ext[1]["id"] = "as-300"  # 차례가 아님
    ext[2]["type"] = "booking"  # L1은 lookup
    ext[3]["split"] = "dev"  # 확장 파일에 기존 분할
    bad = _ext_check(tmp_path, ext, verify.check_assistant_ext_scenarios)
    assert {(v["split"], v["shape"]) for v in bad if "expected" in v} >= {
        ("dev2", "L1"),
        ("dev2", "L2"),
    }
    by_id = {v["id"]: v["problem"] for v in bad if "id" in v}
    assert by_id["as-300"] == "id 차례"
    assert by_id[ext[2]["id"]] == "유형"
    assert by_id[ext[3]["id"]] == "split"


def test_ext_isolation_pairs(tmp_path):
    ext = _ext_valid()
    base = _valid()
    dev_chart = base[0]["turns"][0]["gold"]["args"]["chart_no"]  # dev 정답 환자
    a = next(s for s in ext if s["split"] == "dev2")
    a["turns"][0]["gold"]["args"] = {"chart_no": dev_chart}  # dev↔dev2 환자 — 실패
    b = next(s for s in ext if s["split"] == "dev2" and s["shape"] == "L2")
    b["turns"][1]["gold"]["args"] = {"date": "2026-12-08"}  # dev2↔test 날짜 — 실패
    c = next(s for s in ext if s["split"] == "test2")
    c["turns"][1]["gold"]["args"] = {"date": "2026-12-02"}  # dev↔test2·dev2↔test2 날짜 — 실패
    reserved = _ext_reserved(_ext_valid())
    reserved["patients"]["dev2"]["booking"].append({"chart_no": dev_chart})
    bad = _ext_check(tmp_path, ext, verify.check_assistant_ext_isolation, reserved, base)
    got = {(v.get("kind"), v.get("value")) for v in bad}
    assert ("patient", dev_chart) in got
    assert ("day", "2026-12-08") in got
    assert ("day", "2026-12-02") in got


def test_ext_shares_days_with_own_side_and_period_end_day(tmp_path):
    """dev2가 dev 날짜(12/2)를 쓰는 건 괜찮고, free_slots 기간 조회는 시작 날만 센다(끝 날 예외)"""
    ext = _ext_valid()
    f5 = next(s for s in ext if s["split"] == "dev2" and s["shape"] == "F5")
    f5["turns"][1]["gold"] = {
        "tools": ["free_slots"],
        "args": {"date": "2026-12-07", "date_to": "2026-12-12", "procedure": "스케일링"},
        "end": {"no_write": True},
    }  # 12/8·12/11·12/12는 test 날짜지만 끝 날 쪽이라 예외
    assert _ext_check(tmp_path, ext, verify.check_assistant_ext_isolation) == []


def test_ext_late_days_reserved_and_banned(tmp_path):
    ext = _ext_valid()
    d2 = [s for s in ext if s["split"] == "dev2" and s["type"] == "lookup"]
    d2[0]["turns"][1]["gold"]["args"] = {"date": "2026-12-28"}  # test2 창 — 실패
    d2[1]["turns"][1]["gold"]["args"] = {"date": "2026-12-18"}  # dev2 창 — 통과
    reserved = _ext_reserved(ext)
    d2[2]["turns"][0]["gold"]["args"] = {"chart_no": "C-39999"}  # 떼어 두지 않은 환자
    d2[3]["turns"][0]["user"] = "김춘자 님 차트 봐 줘"  # 쓰지 않는 환자 이름
    bad = _ext_check(tmp_path, ext, verify.check_assistant_ext_isolation, reserved)
    problems = {(v["id"], v["problem"]) for v in bad if "problem" in v}
    assert problems == {
        (d2[0]["id"], "데이터 기간 뒤 날짜가 다른 분할 창"),
        (d2[2]["id"], "떼어 두지 않은 환자"),
        (d2[3]["id"], "쓰지 않는 환자"),
    }


# ── dev3(4B RL 설계 §9.2)·시험지 격리·6차 시험 전용 달(§2.2·§6.5) ───────────────────────────────


def test_dev3_shape_counts_sum_and_ratio():
    # dev2 × 1.5 최대 나머지, 소수 부분이 같으면 EXT_SHAPE_COUNTS 차례
    assert av.EXT_SHAPE_COUNTS["dev3"] == {
        "L1": 11, "L2": 15, "L3m": 8, "L3s": 5, "D1": 6, "D2": 9, "R1": 9, "R2": 9,
        "B1": 9, "B2": 11, "B3": 9, "B4": 6, "B5a": 6, "B5b": 8, "B5c": 7,
        "F1": 4, "F2": 4, "F3": 4, "F4": 6, "F5": 4,
    }  # fmt: skip
    assert av.ext_type_counts("dev3") == {
        "lookup": 39,
        "delegate": 15,
        "reference": 18,
        "booking": 56,
        "refuse": 22,
    }
    assert sum(av.EXT_SHAPE_COUNTS["dev3"].values()) == 150
    assert av.EXT_ID_START["dev3"] == 301 and av.EXT_SIDE["dev3"] == "dev"
    assert av.EXT_LATE["dev3"] == av.EXT_LATE["dev2"]
    assert ("dev3", "test") in av.EXT_FULL_PAIRS and ("train", "dev3") in av.EXT_FULL_PAIRS
    assert ("dev2", "dev3") in av.EXT_PATIENT_PAIRS


def _dev3_valid():
    """dev3 — C-5xxxx, dev 날짜(12/2)를 함께 쓴다(dev2와 같은 쪽)"""
    out, sid = [], av.EXT_ID_START["dev3"]
    for shape, k in av.EXT_SHAPE_COUNTS["dev3"].items():
        for _ in range(k):
            s = _ext_scenario(sid, "dev2", shape, 5000 + sid)
            s["split"] = "dev3"
            out.append(s)
            sid += 1
    return out


def _dev3_check(tmp_path, check, ext=None, holdout=True, as_dict=False):
    ext2 = _ext_valid()
    ext3 = _dev3_valid() if ext is None else ext
    (tmp_path / "assistant_scenarios.json").write_text(
        json.dumps(_valid(), ensure_ascii=False), encoding="utf-8"
    )
    (tmp_path / av.EXT_FILE).write_text(json.dumps(ext2, ensure_ascii=False), encoding="utf-8")
    (tmp_path / av.EXT_FILE3).write_text(json.dumps(ext3, ensure_ascii=False), encoding="utf-8")
    reserved = _ext_reserved(ext2)
    if holdout:
        reserved["holdout"] = {
            "dev3": {
                "patients": {
                    "booking": [
                        {"chart_no": c, "source": "visited"} if as_dict else c
                        for c in sorted({c for s in ext3 for c in av.scenario_keys(s)["patient"]})
                    ]
                },
                "extra": {},
            },
            "probe": [],
        }
    (tmp_path / "assistant_reserved.json").write_text(json.dumps(reserved), encoding="utf-8")
    return check(None, replace(CTX, assistant_scenarios=tmp_path / "assistant_scenarios.json"))


def test_dev3_file_passes_and_is_checked_by_its_own_counts(tmp_path):
    assert _dev3_check(tmp_path, verify.check_assistant_ext_scenarios) == []
    assert _dev3_check(tmp_path, verify.check_assistant_ext_isolation) == []
    # dev3는 모양을 옮겨 나눌 수 있다(EXT_REALLOCATED) — 모양별 수가 아니라 합만 본다
    ext3 = _dev3_valid()
    ext3[0]["shape"] = "L2"
    assert _dev3_check(tmp_path, verify.check_assistant_ext_scenarios, ext3) == []
    short = _dev3_valid()[:-1]
    bad = _dev3_check(tmp_path, verify.check_assistant_ext_scenarios, short)
    assert {(v["split"], v.get("shape")) for v in bad if "expected" in v} == {("dev3", "합")}


def test_dev3_holdout_entries_as_dicts(tmp_path):
    """holdout 항목은 build_holdout이 쓰는 {chart_no, source} dict — 글자와 같은 결과"""
    assert _dev3_check(tmp_path, verify.check_assistant_ext_isolation, as_dict=True) == []
    bad = _dev3_check(tmp_path, verify.check_assistant_ext_isolation, as_dict=True, holdout=False)
    assert {v["problem"] for v in bad} == {"떼어 두지 않은 환자"}


def test_dev3_patient_must_be_in_holdout_and_not_shared_with_dev2(tmp_path):
    ext3 = _dev3_valid()
    ext2_chart = av.scenario_keys(_ext_valid()[0])["patient"].pop()
    ext3[0]["turns"][0]["gold"]["args"] = {"chart_no": ext2_chart}  # dev2와 같은 환자
    bad = _dev3_check(tmp_path, verify.check_assistant_ext_isolation, ext3)
    assert ("patient", ext2_chart) in {(v.get("kind"), v.get("value")) for v in bad}
    # holdout 없이는 떼어 두지 않은 환자
    bad = _dev3_check(tmp_path, verify.check_assistant_ext_isolation, holdout=False)
    assert {v["problem"] for v in bad} == {"떼어 두지 않은 환자"}


def test_dev3_file_absent_skips_its_counts(tmp_path):
    ext = _ext_valid()
    assert _ext_check(tmp_path, ext, verify.check_assistant_ext_scenarios) == []


# 시험지(probe)·6차 파일 위치는 TOOLS_DIR 아래 — 테스트는 임시 폴더로 바꿔 쓴다
def _sk(sid, today, days=(), month=None, chart=None):
    turns = []
    for d in days:
        args = {"date": d}
        if chart:
            args["chart_no"] = chart
        turns.append({"user": "x", "gold": {"tools": ["prep_rows"], "args": args, "end": None}})
    if month:
        args = {"month": month}
        turns.append({"user": "x", "gold": {"tools": ["recon_days"], "args": args, "end": None}})
    return {"id": sid, "today": today, "turns": turns}


def _tools(tmp_path, monkeypatch):
    monkeypatch.setattr(av, "TOOLS_DIR", tmp_path)
    monkeypatch.setattr(av, "R6_DIR", tmp_path / "data" / "r6")
    monkeypatch.setattr(
        av, "PROBE_SKELETONS_FILE", tmp_path / "data" / "r6" / "skeletons_probe.json"
    )
    (tmp_path / "data" / "r6").mkdir(parents=True)
    return tmp_path


def test_probe_months_and_window_match_skeletons_window():
    from evaluation.finetune.tools import skeletons

    assert av.PROBE_MONTHS == ("2026-01", "2026-02")
    for d in (date(2025, 12, 29), date(2026, 1, 21), date(2026, 3, 9), date(2026, 7, 10)):
        assert av.window_days(d) == skeletons._window(d)


def test_touches_probe_months():
    t = av.touches_probe_months
    assert t(_sk("a", "2026-01-21", days=["2026-01-22"]))
    assert t(_sk("a", "2025-12-29", days=["2025-12-30"]))  # 창(다음 주)이 1월에 걸림
    assert t(_sk("a", "2025-11-10", month="2026-02"))
    assert not t(_sk("a", "2025-11-10", days=["2025-11-12"]))
    assert not t(_sk("a", "2026-04-20", days=["2026-04-21"]))


def test_probe_isolation_flags_shared_patient_day_month(tmp_path, monkeypatch):
    root = tmp_path / "tools"
    root.mkdir()
    _tools(root, monkeypatch)
    probe = [_sk("pb-1", "2026-01-21", days=["2026-01-22"], chart="C-90001")]
    (root / "data" / "r6" / "skeletons_probe.json").write_text(json.dumps(probe), encoding="utf-8")
    gt = tmp_path / "gt"
    gt.mkdir()
    # 깨끗한 상태 — dev/test 정답과 환자·날·달 모두 다르다
    assert _dev3_check(gt, verify.check_probe_isolation) == []
    # 시험지 환자·날·달이 test 정답과 겹침 — dev3 시나리오 하나를 시험지에 맞춘다
    base = _valid()
    test_s = next(s for s in base if s["split"] == "test")
    test_s["turns"][1]["gold"]["args"] = {"date": "2026-01-22", "chart_no": "C-90001"}
    (gt / "assistant_scenarios.json").write_text(json.dumps(base), encoding="utf-8")
    bad = verify.check_probe_isolation(
        None, replace(CTX, assistant_scenarios=gt / "assistant_scenarios.json")
    )
    kinds = {(v["kind"], v["against"]) for v in bad}
    assert {("patient", "test"), ("day", "test")} <= kinds
    assert all("value" not in v for v in bad if v["against"] in ("test", "test2"))  # 키만 센다


def test_probe_isolation_no_files_skips(tmp_path, monkeypatch):
    _tools(tmp_path, monkeypatch)
    (tmp_path / "gt").mkdir()
    ctx = replace(CTX, assistant_scenarios=tmp_path / "gt" / "assistant_scenarios.json")
    assert verify.check_probe_isolation(None, ctx) == []
    assert verify.check_r6_months(None, ctx) == []


def test_r6_months_flags_rows_touching_probe_months(tmp_path, monkeypatch):
    _tools(tmp_path, monkeypatch)
    data = tmp_path / "data"
    sks = [
        _sk("tr-001", "2025-11-10", days=["2025-11-12"]),
        _sk("tr-002", "2025-12-29", days=["2025-12-30"]),  # 창이 1월에 걸림
        _sk("tr-003", "2025-11-10", month="2026-02"),
    ]
    (data / "skeletons.json").write_text(json.dumps(sks), encoding="utf-8")
    rows = [{"id": f"tr-00{i}-1:2", "x": 1} for i in (1, 2, 3)]
    (data / "r6" / "sft_train.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows), encoding="utf-8"
    )
    (tmp_path / "gt").mkdir()
    ctx = replace(CTX, assistant_scenarios=tmp_path / "gt" / "assistant_scenarios.json")
    bad = verify.check_r6_months(None, ctx)
    assert {v["id"] for v in bad} == {"tr-002-1:2", "tr-003-1:2"}
    assert all(v["file"] == "sft_train.jsonl" for v in bad)


def test_r6_months_skips_probe_rows_and_flags_unresolved(tmp_path, monkeypatch):
    _tools(tmp_path, monkeypatch)
    r6 = tmp_path / "data" / "r6"
    probe_sk = [_sk("pb-1", "2026-01-21", days=["2026-01-22"])]
    (r6 / "skeletons_probe.json").write_text(json.dumps(probe_sk), encoding="utf-8")
    (r6 / "probe.jsonl").write_text(json.dumps({"id": "pb-1-1:2"}), encoding="utf-8")
    (tmp_path / "data" / "skeletons.json").write_text(
        json.dumps([_sk("tr-001", "2025-11-10", days=["2025-11-12"])]), encoding="utf-8"
    )
    rows = [{"id": "tr-001-1:2"}, {"id": "tr-999-1:2"}, {"id": "엉뚱한 id"}]
    (r6 / "sft_train.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    (r6 / "grpo_train_hard_x.jsonl").write_text(json.dumps({"id": "tr-998-1:1"}), encoding="utf-8")
    (tmp_path / "gt").mkdir()
    ctx = replace(CTX, assistant_scenarios=tmp_path / "gt" / "assistant_scenarios.json")
    bad = verify.check_r6_months(None, ctx)
    assert {(v["file"], v["id"], v["problem"]) for v in bad} == {
        ("sft_train.jsonl", "tr-999-1:2", "뼈대를 찾지 못함"),
        ("sft_train.jsonl", "엉뚱한 id", "뼈대를 찾지 못함"),
        ("grpo_train_hard_x.jsonl", "tr-998-1:1", "뼈대를 찾지 못함"),
    }  # probe.jsonl은 대상 밖


def test_probe_isolation_compares_months_folding_days(tmp_path, monkeypatch):
    root = tmp_path / "tools"
    root.mkdir()
    _tools(root, monkeypatch)
    probe = [_sk("pb-1", "2026-01-21", days=["2026-01-22"])]
    (root / "data" / "r6" / "skeletons_probe.json").write_text(json.dumps(probe), encoding="utf-8")
    gt = tmp_path / "gt"
    gt.mkdir()
    ctx = replace(CTX, assistant_scenarios=gt / "assistant_scenarios.json")

    def run(arg_key, arg_val, split):
        base = _valid()
        s = next(x for x in base if x["split"] == split)
        s["turns"][1]["gold"] = {"tools": ["prep_rows"], "args": {arg_key: arg_val}, "end": None}
        (gt / "assistant_scenarios.json").write_text(json.dumps(base), encoding="utf-8")
        return verify.check_probe_isolation(None, ctx)

    # 시험지 날 ↔ 다른 분할의 달 인자
    bad = run("month", "2026-01", "dev")
    assert ("month", "dev") in {(v["kind"], v["against"]) for v in bad}
    # 시험지 날 ↔ 다른 분할의 같은 달 다른 날
    bad = run("date", "2026-01-05", "dev")
    assert ("month", "dev") in {(v["kind"], v["against"]) for v in bad}
    bad = run("date", "2026-01-05", "test")
    assert ("month", "test") in {(v["kind"], v["against"]) for v in bad}
    assert all("value" not in v for v in bad if v["against"] == "test")


def test_probe_isolation_train_compares_patient_only(tmp_path, monkeypatch):
    """5차 학습 train(assistant_train.json)은 환자만 비교 — 시험 달 날짜를 가진 tr- 뼈대가 있어도 날·달은
    걸지 않는다(6차 줄의 달은 check_r6_months가 본다, 4B RL 설계 §2.2·§6.5)"""
    root = tmp_path / "tools"
    root.mkdir()
    _tools(root, monkeypatch)
    probe = [_sk("pb-1", "2026-01-21", days=["2026-01-22"], chart="C-90001")]
    (root / "data" / "r6" / "skeletons_probe.json").write_text(json.dumps(probe), encoding="utf-8")
    gt = tmp_path / "gt"
    gt.mkdir()
    ctx = replace(CTX, assistant_scenarios=gt / "assistant_scenarios.json")
    (gt / "assistant_scenarios.json").write_text(json.dumps(_valid()), encoding="utf-8")
    train = [
        {**_sk("tr-001-1", "2026-01-21", days=["2026-01-22"], chart="C-80001"), "split": "train"}
    ]
    (gt / "assistant_train.json").write_text(json.dumps(train), encoding="utf-8")
    assert verify.check_probe_isolation(None, ctx) == []
    train.append(
        {**_sk("tr-002-1", "2025-11-10", days=["2025-11-12"], chart="C-90001"), "split": "train"}
    )
    (gt / "assistant_train.json").write_text(json.dumps(train), encoding="utf-8")
    bad = verify.check_probe_isolation(None, ctx)
    assert {(v["kind"], v["against"], v["value"]) for v in bad} == {
        ("patient", "train", "C-90001")
    }

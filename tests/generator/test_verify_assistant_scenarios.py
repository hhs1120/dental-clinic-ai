"""verify AI 비서 시나리오 검사(ground_truth/assistant_scenarios.json — AI 비서 설계 §7·§7.1)가 위반을 잡는지.
정상 시나리오 묶음(유형별 수 = ASSISTANT_TYPE_COUNTS)을 만들고 한 곳씩 깨뜨린다. DB는 보지 않는다(conn None)."""

import json
from dataclasses import replace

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
    for split, want in av.EXT_SHAPE_COUNTS.items():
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

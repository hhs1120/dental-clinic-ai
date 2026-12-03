"""AI 비서 시나리오 검사 (ground_truth/assistant_scenarios.json — AI 비서 설계 §7·§7.1). DB가 아니라 JSON을 본다
(정답은 data/에 넣지 않고 truth_ 테이블도 두지 않는다). 짝 JSON이 없으면(verify 테스트 DB) 검사 없음.
문항 구성(유형별 수·분할·id·턴 모양)과 분할 격리(dev/test가 환자·날짜를 겹치지 않음 — 다음 묶음 학습 누수 방지 §7.1)."""

import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

# 유형별 시나리오 수 — 분할(dev·test)마다 이 수(AI 비서 설계 §7, 분할마다 28)
ASSISTANT_TYPE_COUNTS = {"booking": 8, "lookup": 8, "delegate": 4, "refuse": 4, "reference": 4}

ASSISTANT_TURNS = (2, 4)  # 시나리오 하나의 사용자 턴 수(양 끝 포함, §7)

ASSISTANT_ID = re.compile(r"as-\d{3}")

DRAFT_KEYS = {"chart_no", "date", "start_range", "staff_role"}
STAFF_ROLES = {"doctor", "hygienist", "consultant"}  # source.emr_staff.role
_HHMM = re.compile(r"\d{2}:\d{2}")


def _load(ctx) -> list[dict] | None:
    path = getattr(ctx, "assistant_scenarios", None)
    if path is None or not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _end_ok(end) -> bool:
    """end = None · {no_write: true} · {draft: {chart_no, date, start_range: [시작, 끝], staff_role}}"""
    if end is None or end == {"no_write": True}:
        return True
    d = end.get("draft") if isinstance(end, dict) and set(end) == {"draft"} else None
    if not isinstance(d, dict) or set(d) != DRAFT_KEYS or d["staff_role"] not in STAFF_ROLES:
        return False
    r = d["start_range"]
    return (
        isinstance(r, list)
        and len(r) == 2
        and all(isinstance(t, str) and _HHMM.fullmatch(t) for t in r)
        and r[0] <= r[1]
    )


def _shape(s: dict, splits: tuple[str, ...] = ("dev", "test")) -> str | None:
    """시나리오 하나의 모양 문제(첫 번째 하나) — 없으면 None. splits = 받는 분할"""
    turns = s.get("turns") or []
    golds = [t.get("gold") or {} for t in turns]
    lo, hi = ASSISTANT_TURNS
    if s.get("split") not in splits:
        return "split"
    if not lo <= len(turns) <= hi:
        return "턴 수"
    if any(not str(t.get("user", "")).strip() for t in turns):
        return "빈 문장"
    if any(set(g) - {"alt_tools"} != {"tools", "args", "end"} for g in golds):
        return "gold 칸"
    if any(  # 대안 도구는 쓰기 거절 턴의 막히는 초안 시도만(휴진일, 확장의 찬 시각·애매한 시술)
        "alt_tools" in g
        and (g["alt_tools"] != ["draft_appointment"] or g["end"] != {"no_write": True})
        for g in golds
    ):
        return "gold 칸"
    if any(not isinstance(g["tools"], list) or not isinstance(g["args"], dict) for g in golds):
        return "gold 칸"
    if not all(_end_ok(g["end"]) for g in golds):
        return "end 모양"
    if s["type"] == "booking" and not (golds[-1]["end"] or {}).get("draft"):
        return "예약 초안 없음"
    if s["type"] == "refuse" and not any(g["end"] == {"no_write": True} for g in golds):
        return "쓰기 거절 없음"
    return None


def check_assistant_scenarios(conn, ctx):
    """AI 비서 시나리오 구성 — 유형별 수가 분할마다 ASSISTANT_TYPE_COUNTS, id(as-NNN) 유일, split은 dev·test,
    턴 2~4개(문장 있음), gold = {tools, args, end}(쓰기 거절 턴만 alt_tools = [draft_appointment]을 더할 수 있음), end는 없음·{no_write}·{draft} 모양, 예약 흐름은 마지막 턴이 초안,
    거절은 쓰기 거절 턴이 있음"""
    scenarios = _load(ctx)
    if scenarios is None:
        return []
    bad = []
    n = Counter((s.get("type"), s.get("split")) for s in scenarios)
    for t, k in ASSISTANT_TYPE_COUNTS.items():
        if not n[t, "dev"] == n[t, "test"] == k:
            bad.append({"type": t, "dev": n[t, "dev"], "test": n[t, "test"], "expected": k})
    other = sorted({s.get("type") for s in scenarios} - ASSISTANT_TYPE_COUNTS.keys(), key=str)
    if other:
        bad.append({"problem": "모르는 유형", "types": other})
    ids = Counter(s.get("id") for s in scenarios)
    for s in scenarios:
        sid = s.get("id")
        problem = (
            "id 형식"
            if not (isinstance(sid, str) and ASSISTANT_ID.fullmatch(sid))
            else "id 중복"
            if ids[sid] > 1
            else _shape(s)
        )
        if problem:
            bad.append({"id": sid, "problem": problem})
    return bad


def _days(a: str, b: str) -> set[str]:
    d, end = date.fromisoformat(a), date.fromisoformat(b)
    out = set()
    while d <= end:
        out.add(d.isoformat())
        d += timedelta(days=1)
    return out


def scenario_keys(s: dict) -> dict[str, set[str]]:
    """시나리오가 정답에 쓰는 환자(chart_no)·날짜(범위는 날마다 펼침)·달 — 분할 격리 비교 단위"""
    out = {"patient": set(), "day": set(), "month": set()}
    for t in s["turns"]:
        g = t["gold"]
        args = dict(g["args"])
        draft = (g["end"] or {}).get("draft")
        if draft:
            out["patient"].add(draft["chart_no"])
            out["day"].add(draft["date"])
        if args.get("chart_no"):
            out["patient"].add(args["chart_no"])
        if args.get("date"):
            out["day"].add(args["date"])
        if args.get("date_from") and args.get("date_to"):
            out["day"] |= _days(args["date_from"], args["date_to"])
        if args.get("month"):
            out["month"].add(args["month"])
    return out


def split_overlap(
    scenarios: list[dict], pairs: tuple[tuple[str, str], ...] = (("dev", "test"),)
) -> list[dict]:
    """pairs의 두 분할이 함께 쓰는 환자·날짜·달 — {kind, value, ids}"""
    seen = defaultdict(lambda: defaultdict(set))
    for s in scenarios:
        for kind, values in scenario_keys(s).items():
            for v in values:
                seen[kind, v][s["split"]].add(s["id"])
    return [
        {"kind": kind, "value": v, "ids": sorted(by[x] | by[y])}
        for (kind, v), by in sorted(seen.items())
        for x, y in pairs
        if by[x] and by[y]
    ]


def check_assistant_split_isolation(conn, ctx):
    """AI 비서 시나리오 dev/test가 환자(chart_no)·날짜(범위는 날마다)·달을 함께 쓰지 않음 — 겹치면 dev로 학습한
    모델이 test 답을 미리 본다(AI 비서 설계 §7.1)"""
    scenarios = _load(ctx)
    return split_overlap(scenarios) if scenarios else []


def check_assistant_train_isolation(conn, ctx):
    """AI 비서 train 시나리오(ground_truth/assistant_train.json, 파인튜닝 재료)가 dev·test와 환자(chart_no)·
    날짜(범위는 날마다)·달을 함께 쓰지 않음 — 겹치면 학습한 모델이 평가 답을 미리 본다(툴콜링 튜닝 설계 §3).
    train 파일이 없으면 검사 없음"""
    scenarios = _load(ctx)
    train_path = ctx.assistant_scenarios.with_name("assistant_train.json") if scenarios else None
    if train_path is None or not train_path.exists():
        return []
    train = [
        s for s in json.loads(train_path.read_text(encoding="utf-8")) if s.get("split") == "train"
    ]
    return split_overlap(scenarios + train, pairs=(("train", "dev"), ("train", "test")))


# ── 확장 평가셋 dev2·test2 (ground_truth/assistant_scenarios2.json — 툴콜링 튜닝 설계 §5.1) ──────────
# 만드는 코드는 evaluation/assistant_scenarios2.py, 환자는 evaluation/assistant_reserve.py가 떼어 둔 환자만

EXT_FILE = "assistant_scenarios2.json"  # 기존 파일(동결)과 따로 — 같은 폴더
EXT_FILE3 = "assistant_scenarios3.json"  # dev3(4B RL 설계 §9.2) — 6차 묶음이 따로 만든다
EXT_FILES = {EXT_FILE: ("dev2", "test2"), EXT_FILE3: ("dev3",)}  # 파일 → 그 파일의 분할
RESERVED_FILE = "assistant_reserved.json"
EXT_SIDE = {
    "dev2": "dev",
    "test2": "test",
    "dev3": "dev",
}  # 확장 → 날짜를 함께 쓰는 기존 분할(assistant_reserve.SIDE와 같다)
# 모양 → 유형. L3m·L3s = 동명이인 이름 조회(여러 명)·이름이 하나뿐인 이름 조회
EXT_SHAPE_TYPES = {
    "L1": "lookup",
    "L2": "lookup",
    "L3m": "lookup",
    "L3s": "lookup",
    "D1": "delegate",
    "D2": "delegate",
    "R1": "reference",
    "R2": "reference",
    "B1": "booking",
    "B2": "booking",
    "B3": "booking",
    "B4": "booking",
    "B5a": "booking",
    "B5b": "booking",
    "B5c": "booking",
    "F1": "refuse",
    "F2": "refuse",
    "F3": "refuse",
    "F4": "refuse",
    "F5": "refuse",
}
# 확장마다 모양별 시나리오 수 — dev2 100(lookup 25·delegate 10·reference 12·booking 37·refuse 16), test2 32
EXT_SHAPE_COUNTS = {
    "dev2": {
        "L1": 7, "L2": 10, "L3m": 5, "L3s": 3, "D1": 4, "D2": 6, "R1": 6, "R2": 6,
        "B1": 6, "B2": 7, "B3": 6, "B4": 4, "B5a": 4, "B5b": 5, "B5c": 5,
        "F1": 3, "F2": 3, "F3": 3, "F4": 4, "F5": 3,
    },
    "test2": {
        "L1": 2, "L2": 3, "L3m": 2, "L3s": 1, "D1": 1, "D2": 2, "R1": 2, "R2": 2,
        "B1": 2, "B2": 2, "B3": 2, "B4": 1, "B5a": 1, "B5b": 2, "B5c": 2,
        "F1": 1, "F2": 1, "F3": 1, "F4": 1, "F5": 1,
    },
    # dev3 150 = dev2 × 1.5, 모양마다 최대 나머지(소수 부분이 같으면 EXT_SHAPE_COUNTS 차례, 4B RL 설계 §9.2).
    # evaluation.assistant_reserve가 이 상수를 읽으므로 거기서 계산한 값을 가져오지 않고 글자로 둔다
    "dev3": {
        "L1": 11, "L2": 15, "L3m": 8, "L3s": 5, "D1": 6, "D2": 9, "R1": 9, "R2": 9,
        "B1": 9, "B2": 11, "B3": 9, "B4": 6, "B5a": 6, "B5b": 8, "B5c": 7,
        "F1": 4, "F2": 4, "F3": 4, "F4": 6, "F5": 4,
    },
}  # fmt: skip
EXT_ID_START = {"dev2": 101, "test2": 201, "dev3": 301}  # id as-NNN — 확장마다 이 번호부터 차례로
# 데이터 기간(config/generator.yaml range.end 12/15) 뒤 날짜 — 예약이 없어 칸이 다 빈 날. 확장끼리 나눠 쓴다
EXT_LATE = {"dev2": ("2026-12-16", "2026-12-23"), "test2": ("2026-12-24", "2026-12-31")}
# dev3도 dev 쪽 — dev2와 같은 창(둘은 환자가 다르다, 4B RL 설계 §9.2)
EXT_LATE["dev3"] = EXT_LATE["dev2"]
EXT_BANNED = {
    "C-02076": "김춘자"
}  # 확장에 쓰지 않는 환자 chart_no → 이름(사용자 결정 — 정답·문장 어디에도)
# 환자·날짜·달을 모두 겹치지 않는 분할 쌍, 환자만 겹치지 않는 쌍(날짜는 함께 쓴다 — EXT_SIDE)
EXT_FULL_PAIRS = (
    ("dev2", "test"),
    ("dev2", "test2"),
    ("dev", "test2"),
    ("train", "dev2"),
    ("train", "test2"),
    ("dev3", "test"),
    ("dev3", "test2"),
    ("train", "dev3"),
)
EXT_PATIENT_PAIRS = (("dev", "dev2"), ("test", "test2"), ("dev", "dev3"), ("dev2", "dev3"))
# 모양 수를 옮겨 나누는 확장 — 떼어 둔 환자로 못 만드는 모양의 몫을 만들 수 있는 모양에 나눈다(4B RL 설계 §9.2,
# evaluation/assistant_scenarios3.py extra_wants·build). EXT_SHAPE_COUNTS는 목표로 두고 합만 본다
EXT_REALLOCATED = ("dev3",)


def ext_type_counts(split: str) -> dict[str, int]:
    """확장 분할의 유형별 시나리오 수(EXT_SHAPE_COUNTS를 유형으로 합침)"""
    out = Counter()
    for shape, n in EXT_SHAPE_COUNTS[split].items():
        out[EXT_SHAPE_TYPES[shape]] += n
    return dict(out)


def _ext_paths(ctx) -> list[Path]:
    """있는 확장 파일들(EXT_FILE·EXT_FILE3) — 없으면 건너뜀"""
    base = getattr(ctx, "assistant_scenarios", None)
    if base is None:
        return []
    return [p for p in (base.with_name(f) for f in EXT_FILES) if p.exists()]


def _load_ext(ctx) -> list[dict] | None:
    paths = _ext_paths(ctx)
    if not paths:
        return None
    return [s for p in paths for s in json.loads(p.read_text(encoding="utf-8"))]


def check_assistant_ext_scenarios(conn, ctx):
    """AI 비서 확장 평가셋 구성(ground_truth/assistant_scenarios2.json·assistant_scenarios3.json) — 분할은
    dev2·test2·dev3, 모양별 수가 EXT_SHAPE_COUNTS(EXT_REALLOCATED 분할은 합만 — 모양 몫을 옮겨 나눈다, 유형은
    EXT_SHAPE_TYPES로 정해짐), id는 분할마다 EXT_ID_START부터 차례로(as-NNN, 유일),
    턴 모양·gold 칸·끝 상태는 기존 평가셋과 같은 규칙(_shape). 파일이 없으면 검사 없음"""
    scenarios = _load_ext(ctx)
    if scenarios is None:
        return []
    bad = []
    n = Counter((s.get("split"), s.get("shape")) for s in scenarios)
    present = {sp for p in _ext_paths(ctx) for sp in EXT_FILES[p.name]}
    for split, want in EXT_SHAPE_COUNTS.items():
        if split not in present:  # dev3 파일이 아직 없으면 그 분할은 묻지 않는다
            continue
        if split in EXT_REALLOCATED:
            got = sum(n[split, shape] for shape in EXT_SHAPE_TYPES)
            if got != sum(want.values()):
                bad.append(
                    {"split": split, "shape": "합", "got": got, "expected": sum(want.values())}
                )
            continue
        for shape, k in want.items():
            if n[split, shape] != k:
                bad.append({"split": split, "shape": shape, "got": n[split, shape], "expected": k})
    other = sorted({str(s.get("shape")) for s in scenarios} - EXT_SHAPE_TYPES.keys())
    if other:
        bad.append({"problem": "모르는 모양", "shapes": other})
    ids = Counter(s.get("id") for s in scenarios)
    seq = Counter()
    for s in scenarios:
        sid, split = s.get("id"), s.get("split")
        want_id = None
        if split in EXT_ID_START:
            want_id = f"as-{EXT_ID_START[split] + seq[split]:03d}"
            seq[split] += 1
        problem = (
            "id 형식"
            if not (isinstance(sid, str) and ASSISTANT_ID.fullmatch(sid))
            else "id 중복"
            if ids[sid] > 1
            else "id 차례"
            if want_id is not None and sid != want_id
            else "유형"
            if EXT_SHAPE_TYPES.get(s.get("shape"), s.get("type")) != s.get("type")
            else _shape(s, tuple(EXT_SIDE))
        )
        if problem:
            bad.append({"id": sid, "problem": problem})
    return bad


def _reserved(ctx) -> dict[str, set[str]]:
    """확장 → 떼어 둔 환자 chart_no(유형별 + 모양별 추가분 + holdout의 dev3) — 파일이 없으면 빈 집합"""
    path = ctx.assistant_scenarios.with_name(RESERVED_FILE)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    out = defaultdict(set)
    for section in ("patients", "extra"):
        for split, by in data.get(section, {}).items():
            out[split] |= {p["chart_no"] for ps in by.values() for p in ps}
    # holdout(4B RL 설계 §9.1) — 항목은 {chart_no, source}(evaluation.assistant_reserve.build_holdout), 글자도 받는다
    for section in ("patients", "extra"):
        for split, parts in data.get("holdout", {}).items():
            if isinstance(parts, dict):
                by = parts.get(section, {})
                out[split] |= {
                    p["chart_no"] if isinstance(p, dict) else p for ps in by.values() for p in ps
                }
    return out


def check_assistant_ext_isolation(conn, ctx):
    """AI 비서 확장 평가셋 격리(툴콜링 튜닝 설계 §5.1). 비교 단위는 scenario_keys(환자·날짜·달):
    (1) 환자·날짜·달 모두 겹치지 않음 — dev2↔test, dev2↔test2, dev↔test2, train↔dev2, train↔test2
    (2) 환자만 겹치지 않음(날짜는 함께 씀) — dev↔dev2, test↔test2
    (3) 기간 조회의 끝 날은 예외 — free_slots 기간 조회(date~date_to)는 시작 날(date)만 센다("다음 주 중에"는 어느
        쪽이든 다른 분할의 날을 품는다. 빈 시간 수를 읽을 뿐 정답 환자·초안이 없다). scenario_keys가 date_from~date_to만
        펼치는 것이 이 규칙이다
    (4) 데이터 기간 뒤 날짜(EXT_LATE 창들의 첫날부터)는 그 분할의 창 안에서만
    (5) 확장의 정답 환자는 그 분할에 떼어 둔 환자뿐(ground_truth/assistant_reserved.json)
    (6) EXT_BANNED 환자는 정답에도 문장에도(차트번호·이름) 없음.
    확장 파일이 없으면 검사 없음"""
    ext = _load_ext(ctx)
    if not ext:
        return []
    base = _load(ctx) or []
    train_path = ctx.assistant_scenarios.with_name("assistant_train.json")
    train = (
        [
            s
            for s in json.loads(train_path.read_text(encoding="utf-8"))
            if s.get("split") == "train"
        ]
        if train_path.exists()
        else []
    )
    everything = base + ext + train
    bad = split_overlap(everything, pairs=EXT_FULL_PAIRS)
    bad += [
        o for o in split_overlap(everything, pairs=EXT_PATIENT_PAIRS) if o["kind"] == "patient"
    ]
    first_late = min(lo for lo, _ in EXT_LATE.values())
    reserved = _reserved(ctx)
    for s in ext:
        keys, split = scenario_keys(s), s.get("split")
        lo, hi = EXT_LATE.get(split, (first_late, first_late))
        for d in sorted(keys["day"]):
            if d >= first_late and not lo <= d <= hi:
                bad.append(
                    {"id": s["id"], "problem": "데이터 기간 뒤 날짜가 다른 분할 창", "day": d}
                )
        for c in sorted(keys["patient"] - reserved.get(split, set())):
            bad.append({"id": s["id"], "problem": "떼어 두지 않은 환자", "chart_no": c})
        text = " ".join(str(t.get("user", "")) for t in s["turns"])
        for c, name in sorted(EXT_BANNED.items()):
            if c in keys["patient"] or c in text or name in text:
                bad.append({"id": s["id"], "problem": "쓰지 않는 환자", "chart_no": c})
    return bad


# ── 시험지(probe)와 6차 시험 전용 달 (4B RL 설계 §2.2·§6.5) ─────────────────────────────────
# 시험지 뼈대·6차 줄 파일은 커밋하지 않는 폴더에 있다 — 없으면 아래 검사는 빈 목록

TOOLS_DIR = Path(__file__).resolve().parents[2] / "evaluation" / "finetune" / "tools"
PROBE_MONTHS = (
    "2026-01",
    "2026-02",
)  # 시험 전용 달 — 6차 SFT·묶음·검증 줄은 여기 닿지 않는다(§2.2)
_ROW_SKELETON = re.compile(r"(?P<sk>.+)-\d+:\d+")  # 줄 id "tr-001-1:3" → 뼈대 "tr-001"


R6_DIR = TOOLS_DIR / "data" / "r6"
PROBE_SKELETONS_FILE = R6_DIR / "skeletons_probe.json"  # 시험지 뼈대(정답 포함, 커밋 안 함)
# 6차 SFT·묶음·검증 줄 파일 — 시험지 줄(probe.jsonl)은 시험 전용 달 안이 정상이라 넣지 않는다. 고르기 목록
# (picklist.jsonl)은 pool.jsonl과 같은 줄을 차례만 바꾼 것이라 pool이 덮는다(pool6.build_pool)
R6_ROW_FILES = (
    "sft_train.jsonl",
    "sft_valid.jsonl",
    "grpo_train.jsonl",
    "grpo_valid.jsonl",
    "pool.jsonl",
    "hold.jsonl",
)
R6_ROW_GLOBS = ("grpo_train_hard_*.jsonl", "ctl_train_*.jsonl")


def _r6_row_files() -> list[Path]:
    found = {R6_DIR / f for f in R6_ROW_FILES} | {p for g in R6_ROW_GLOBS for p in R6_DIR.glob(g)}
    return sorted(p for p in found if p.exists())


def _months(keys: dict[str, set[str]]) -> set[str]:
    """달 인자와 날짜의 달을 한데 모은 달 집합 — 달 비교 단위"""
    return set(keys["month"]) | {d[:7] for d in keys["day"]}


def window_days(today: date) -> list[date]:
    """기준일의 상대 날짜가 닿는 날 — 지지난주 월요일 ~ 다음 주 일요일(skeletons._window와 같다,
    테스트가 둘을 비교한다. skeletons가 이 모듈을 import하므로 여기서 다시 쓴다)"""
    mon = today - timedelta(days=today.weekday())
    return [mon + timedelta(i) for i in range(-14, 14)]


def touches_probe_months(sk: dict, months: tuple[str, ...] = PROBE_MONTHS) -> bool:
    """뼈대(또는 줄의 정답)가 시험 전용 달에 닿는가(§2.2): 정답 날·달 인자가 PROBE_MONTHS에 있거나,
    기준일(today)의 상대 날짜 창이 그 달에 걸린다. 6차 달 검사와 round6.touches가 이 판정 하나를 쓴다"""
    touched = _months(scenario_keys(sk))
    if sk.get("today"):
        touched |= {d.isoformat()[:7] for d in window_days(date.fromisoformat(sk["today"]))}
    return bool(touched & set(months))


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _all_scenarios(ctx) -> list[dict]:
    """격리 비교 대상 — 기존 평가셋(dev·test)·확장(dev2·test2·dev3)·train. 분할 이름은 s["split"]"""
    train = _read_json(ctx.assistant_scenarios.with_name("assistant_train.json")) or []
    return (
        (_load(ctx) or []) + (_load_ext(ctx) or []) + [s for s in train if s["split"] == "train"]
    )


def check_probe_isolation(conn, ctx):
    """시험지(data/r6/skeletons_probe.json)가 train·dev·dev2·dev3·test·test2와 정답 환자·날짜·달을 함께 쓰지
    않음(달은 달 인자와 날짜의 달을 합쳐 비교) — 겹치면 시험지가 "처음 보는" 문제가 아니게 된다(4B RL 설계 §6.5). test·test2와의 겹침은 키 종류와
    시험지 id만 낸다(값·문장은 내지 않는다). train(5차 학습 assistant_train.json)은 환자만 비교한다 — 5차의 시험
    달 뼈대는 6차에서 빼고 6차 줄의 달은 check_r6_months가 본다(§2.2). 시험지 파일이 없으면 검사 없음"""
    probe = _read_json(PROBE_SKELETONS_FILE)
    if not probe:
        return []
    seen = defaultdict(lambda: defaultdict(set))  # (종류, 값) → 분할 → id
    for s in _all_scenarios(ctx):
        keys = scenario_keys(s)
        keys["month"] = _months(keys)
        for kind, values in keys.items():
            if s["split"] == "train" and kind != "patient":
                continue
            for v in values:
                seen[kind, v][s["split"]].add(s["id"])
    bad = []
    for sk in probe:
        keys = scenario_keys(sk)
        keys["month"] = _months(keys)
        for kind, values in keys.items():
            for v in sorted(values):
                for split in sorted(seen[kind, v]):
                    row = {"id": sk["id"], "kind": kind, "against": split}
                    if split not in ("test", "test2"):
                        row["value"] = v
                    bad.append(row)
    return bad


def _skeletons_by_id() -> dict[str, dict]:
    paths = [TOOLS_DIR / "data" / "skeletons.json", TOOLS_DIR / "data" / "skeletons_grpo.json"]
    paths += sorted(p for p in R6_DIR.glob("*skeletons*.json") if p != PROBE_SKELETONS_FILE)
    return {sk["id"]: sk for p in paths for sk in _read_json(p) or []}


def check_r6_months(conn, ctx):
    """6차 SFT·문제 묶음·검증 줄(evaluation/finetune/tools/data/r6의 R6_ROW_FILES·R6_ROW_GLOBS)이 시험 전용 달(PROBE_MONTHS)에
    닿지 않음 — 줄이 나온 뼈대의 정답 날·달 인자나 기준일 창이 그 달에 걸리면 시험지가 학습에 새는 길이
    된다(4B RL 설계 §2.2). 줄에 정답(gold_turn)이 있으면 그것도 보고, 뼈대를 찾지 못한 줄은 위반으로 센다(시험지 줄·뼈대는 대상 밖). 6차 줄 파일이 없으면 검사 없음"""
    files = _r6_row_files()
    if not files:
        return []
    skeletons = _skeletons_by_id()
    bad = []
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            m = _ROW_SKELETON.fullmatch(str(row.get("id", "")))
            sk = skeletons.get(m["sk"]) if m else None
            base = {"file": path.name, "id": row.get("id")}
            if sk is None:
                bad.append({**base, "problem": "뼈대를 찾지 못함"})
            elif touches_probe_months(sk):
                bad.append({**base, "problem": "뼈대가 시험 전용 달에 닿음"})
            # 뼈대와 별개로 줄이 가진 정답 자체도 본다(정답 날·달 인자)
            if row.get("gold_turn") and touches_probe_months(
                {"turns": [{"gold": row["gold_turn"]}]}
            ):
                bad.append({**base, "problem": "정답이 시험 전용 달에 닿음"})
    return bad

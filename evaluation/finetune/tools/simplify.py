"""툴콜링 5차 학습 데이터 — 단순화 단계(튜닝 설계 §5.2, fix13). examples.build가 줄을 다 만든 뒤(late_drops 다음)
부른다. 앞 단계 뽑기는 그대로 두고 새 난수 단계(STAGE + 무엇 + 쪽)로만 고른다 — 이 단계가 건드리지 않은 줄은 4차와
같다. 줄을 읽는 값은 입력 글(kinds)과 뼈대 턴 종류(meta.turn_kind)뿐이다.

빼는 것(줄 단위 — 그 모양이 입력에 든 줄만):
- 지어낸 시술 이름 실수(INVENTED): 이번 턴 앞 호출이 unknown_procedure로 실패했는데 넣은 시술 말이 직원 말에 없다(모델이
  할 실수를 미리 넣어 둔 회복 예). 직원이 등록 안 된 말을 쓴 경우(넣은 말이 직원 말에 있음)는 남긴다
- 앞 답 실패(FAILED_PREV): 앞 대화의 답이 실패 문구인 줄 — 못 본 목록을 가리키는 말
- 통화 번호를 차트번호로(CALL_CHART): 앞 호출의 chart_no가 차트번호 꼴이 아님
- 동명이인 MANY명 이상(MANY_PEOPLE): 이번 턴 이름 조회 결과가 MANY명 이상. 단 "그 뒤 초안 없이 끝"인 턴은 train
  MANY_END_KEEP턴만 남긴다(폴백이 맡는 자리 — 모델이 멈추면 된다)
- 겹침(OVERLAP): 동명이인 풀기(이름 조회 여러 명) 뒤에 실패한 호출이 또 있는 줄

줄이는 것(턴 단위 — 그 턴의 줄을 함께):
- 직원이 안 할 요청으로 만든 초안 실패(ODD_CODES): 코드마다 train ODD_KEEP턴
- 그 밖의 초안 실패(COMMON_CODES, 휴진일 예약 요청 포함): 코드마다 train COMMON_SHARE
- 첫 턴 한 문장에 환자 청구 + 전체 청구 목록(TWO_ASKS): train TWO_ASK_SHARE
valid는 train이 남긴 비율로(반올림). 초안 실패 뒤 끝 줄은 하네스가 끝내 주므로(backend/assistant.py DRAFT_STOP) 잡기에서
이미 나오지 않는다.

되살리는 것: 쉬운 첫 턴(호출 하나 + 끝) 중 thin_open이 뺀 시나리오(out["open_cut"])를 행동마다 train OPEN_MORE개까지
(OPEN_MORE_BY에 있는 행동은 그 수 — 준비표·문서 질문은 뼈대마다 하나 이상) 되살린다 — 첫 호출 줄만(끝 줄은
thin_done의 DONE_KEEP 규칙대로 되살리지 않는다). valid는 같은 비율."""

import random
import re
from collections import defaultdict

from evaluation.finetune.tools import kinds

STAGE = "tool_train_fix13"
DONE, DRAFT, QUERY = "done_tools", "draft_appointment", "query_patient"
MANY = (
    5  # 이 명수 이상 이름 조회 결과는 폴백 자리(backend/assistant.py FALLBACK_PATIENTS와 같은 값)
)
MANY_END_KEEP = 30  # 그중 "초안 없이 끝" 턴은 train 이만큼
ODD_CODES = ("before_today", "off_slot", "outside_hours", "unknown_staff", "wrong_role")
ODD_KEEP = 5
COMMON_CODES = (
    "closed_day",
    "no_slot",
    "staff_busy",
    "no_chair",
    "lunch",
    "patient_same_day",
    "ambiguous_procedure",
)
COMMON_SHARE = 1 / 3
TWO_ASK_SHARE = 1 / 4
OPEN_MORE = 510  # 되살린 뒤 행동마다 train 쉬운 첫 턴 시나리오 수(남은 것 포함)
OPEN_MORE_BY = {"prep_rows": None, "ask_records": None}  # None = 뺀 것 전부(뼈대마다 하나 이상)
# 합친 정답 C(튜닝 설계 §5.2): 이름 + 날짜나 시술이 빠진 요청은 첫 턴에도 이름 조회 없이 바로 끝(뒤 턴과 같은 길) —
# 이 mode의 첫 턴은 대본을 done_tools 하나로, 정답을 도구 없음으로(examples._with_history·build)
END_FIRST = ("no_date_first", "no_proc_first", "no_proc_look_first")
ASK_REPLY = (
    "예약 초안을 만들려면 날짜와 시술이 필요합니다. 알려 주시면 빈 시간을 보고 만들어 드릴게요."
)
# "기간만 예약"·"N시 이후·제일 늦은" 턴(뼈대 턴 종류의 꼬리표) — train HALF_SHARE턴만
HALF_TAGS = {"#span_book", "#latest", "#after", "#latest_first", "#after_first", "#late_end"}
HALF_SHARE = 1 / 2
LATE_END = "late_end"  # skeletons.LATE_END — 이름 조회가 여러 명·0명이라 초안 없이 끝내는 턴
REASONS = {
    "invented": "① 지어낸 시술 이름 실수",
    "failed_prev": "③ 앞 답 실패 뒤",
    "call_chart": "⑤ 통화 번호를 차트번호로",
    "many": "④ 동명이인 5명 이상",
    "overlap": "⑧ 동명이인 × 실패 겹침",
    "odd": "② 직원이 안 할 요청의 초안 실패(턴 줄임)",
    "common": "⑦ 초안 실패(턴 줄임)",
    "two_asks": "⑥ 한 문장 두 요청(턴 줄임)",
    "half": "6-8 기간만·N시 이후·제일 늦은(턴 절반)",
    "name_missed": "앞 직원 말의 이름을 대본이 못 읽은 줄(이름 조회 없이 첫 호출)",
    "short_list": "6-7 짧은 목록에서 값을 옮기는 턴(긴 목록과 같은 수로)",
}
# ③을 다 빼면 dev 모양(앞 답 실패 뒤 "n번째 분" — 정답은 앞 목록 다시 보기)이 0줄이 된다 — 갈래마다 train 이만큼 턴을 남긴다
FAILED_KEEP = {"nth": 15, "other": 15}


def turn_key(g: dict) -> tuple[str, int]:
    return g["id"].split(":")[0], g["meta"]["turn"]


def features(g: dict) -> set[str]:
    """GRPO 줄 하나의 빼는 모양(REASONS 열쇠 중 줄 단위인 것)"""
    p = kinds.parse_input(kinds.input_text(g))
    said, turns = p["said"], p["turns"]
    calls = kinds._prior_results(g)
    errs = kinds.prior_errors(g)
    out = set()
    if any(kinds.reply_kind(t["reply"]) == "failed" for t in turns):
        out.add("failed_prev")
    for (name, args, body), e in zip(calls, errs, strict=True):
        if "unknown_procedure" in e and str(args.get("procedure")) not in said:
            out.add("invented")
        chart = args.get("chart_no")
        if chart and not kinds.CHART_RE.fullmatch(str(chart)):
            out.add("call_chart")
        if name == QUERY and len(kinds._matches(body) or []) >= MANY:
            out.add("many")
    if (
        not calls
        and turns
        and DRAFT in g.get("gold_turn", {}).get("tools", ())
        and g["target"]["name"] != QUERY
        and not kinds.CHART_RE.search(said)
        and kinds.named_before(said, turns) != "-"
    ):
        out.add("name_missed")
    prior = kinds.prior_of(g)
    homonym = any(x.split("#")[-1] in ("many", "pick", "open") for x in prior)
    if homonym and any(errs):
        out.add("overlap")
    return out


def _fail_code(g: dict) -> str | None:
    """뼈대 턴이 가르치는 초안 실패 코드 — 휴진일 예약 요청 턴은 closed_day"""
    kind = g["meta"]["turn_kind"]
    head = kind.split(" ")[0]
    if head.startswith(DRAFT + "!"):
        return head.split("!", 1)[1]
    if "#closed_day" in kind and "#look_only" not in kind and DRAFT in kind:
        return "closed_day"
    return None


def _two_asks(rows: list[dict]) -> bool:
    """첫 턴에 환자 청구(query_claims)와 전체 청구 목록(claim_items)을 같이 부른 턴"""
    if rows[0]["meta"]["turn"] != 0:
        return False
    names = {r["target"]["name"] for r in rows} | {
        c["name"] for r in rows for c in r["prior_calls"]
    }
    return {"query_claims", "claim_items"} <= names


def _sample(groups: dict, side: str, share: dict, rng: random.Random, fixed=None, ratio=None):
    """groups {열쇠: [턴]} → 남길 턴. train은 fixed(정수)개나 ratio 비율, valid는 train이 남긴 비율(share)"""
    keep = set()
    for k in sorted(groups):
        ts = sorted(groups[k])
        if side == "train":
            want = min(len(ts), fixed if fixed is not None else round(len(ts) * ratio))
            share[k] = want / len(ts)
        else:
            want = round(len(ts) * share.get(k, 1.0))
        keep |= set(rng.sample(ts, want))
    return keep


def apply(out: dict, seed: int) -> dict:
    """out(examples.build)의 SFT·GRPO 줄을 줄이고 되살린다 → {"dropped": {이유: [줄 id]}, "restored": {쪽: 줄 수}}"""
    dropped = defaultdict(list)
    shares: dict[str, dict] = defaultdict(dict)
    for side in ("train", "valid"):
        grpo = out["grpo"][side]
        by_turn = defaultdict(list)
        for g in grpo:
            by_turn[turn_key(g)].append(g)
        feats = {g["id"]: features(g) for g in grpo}
        # 턴 단위 줄이기 — 열쇠별로 고른다
        odd, common, two, many_end, half, failed = (defaultdict(list) for _ in range(6))
        for t, rows in by_turn.items():
            code = next((c for c in map(_fail_code, rows) if c), None)
            if code in ODD_CODES:
                odd[code].append(t)
            elif code in COMMON_CODES:
                common[code].append(t)
            if HALF_TAGS & set(rows[0]["meta"]["turn_kind"].split()):
                half["half"].append(t)
            if any("failed_prev" in feats[g["id"]] for g in rows):
                said = kinds.parse_input(kinds.input_text(rows[0]))["said"]
                failed["nth" if kinds.ORDINAL_RE.search(said) else "other"].append(t)
            if _two_asks(rows):
                two["two"].append(t)
            # 5명 이상 조회 뒤 바로 끝내는 턴만(설계 6-4) — 그 뒤 앞 목록을 다시 보거나 초안을 쓰는 턴은 남기지 않는다
            many = [g for g in rows if "many" in feats[g["id"]]]
            if many and all(g["target"]["name"] == DONE for g in many):
                many_end["many"].append(t)
        rng = random.Random(f"{seed}:{STAGE}:{side}")
        keep_odd = _sample(odd, side, shares["odd"], rng, fixed=ODD_KEEP)
        keep_common = _sample(common, side, shares["common"], rng, ratio=COMMON_SHARE)
        keep_two = _sample(two, side, shares["two"], rng, ratio=TWO_ASK_SHARE)
        keep_many = _sample(many_end, side, shares["many"], rng, fixed=MANY_END_KEEP)
        keep_half = _sample(half, side, shares["half"], rng, ratio=HALF_SHARE)
        keep_failed = (
            set()
        )  # 갈래마다 개수가 달라 _sample을 갈래별로(앞 뽑기 다음 난수라 앞 선택은 그대로)
        for k in sorted(failed):
            keep_failed |= _sample(
                {k: failed[k]}, side, shares["failed"], rng, fixed=FAILED_KEEP[k]
            )
        cut_turns = {
            **{t: "odd" for ts in odd.values() for t in ts if t not in keep_odd},
            **{t: "common" for ts in common.values() for t in ts if t not in keep_common},
            **{t: "two_asks" for ts in two.values() for t in ts if t not in keep_two},
            **{t: "half" for ts in half.values() for t in ts if t not in keep_half},
        }

        # 목록에서 값을 옮기는 턴은 긴 목록(LONG_LIST줄 이상)이 절반 이상이게 짧은 목록 턴을 줄인다(설계 6-7)
        eff = {}  # 줄마다 남길 턴을 빼고 남은 빼는 모양
        for g in grpo:
            t = turn_key(g)
            f = feats[g["id"]] - ({"many"} if t in keep_many else set())
            eff[g["id"]] = f - ({"failed_prev"} if t in keep_failed else set())
        sizes = {
            t: n
            for t, rows in by_turn.items()
            if t not in cut_turns
            and any(not eff[g["id"]] & REASONS.keys() for g in rows)
            and (n := list_copy_len(rows))
        }
        short = {"short": sorted(t for t, n in sizes.items() if n < LONG_LIST)}
        short = {k: v for k, v in short.items() if v}
        n_long = len(sizes) - sum(map(len, short.values()))
        if side == "train":
            want = min(1.0, n_long / len(short["short"])) if short else 1.0
        keep_short = _sample(short, side, shares["short"], rng, ratio=want)
        # 뼈대 턴 종류마다 SHORT_FLOOR턴은 남긴다(한 종류가 통째로 사라지지 않게 — 앞에서부터 차례로)
        by_kind = defaultdict(list)
        for t in short.get("short", ()):
            by_kind[by_turn[t][0]["meta"]["turn_kind"]].append(t)
        for ts in by_kind.values():
            kept = [t for t in ts if t in keep_short]
            keep_short |= set(
                [t for t in ts if t not in keep_short][: max(0, SHORT_FLOOR - len(kept))]
            )
        cut_turns |= {t: "short_list" for t in short.get("short", ()) if t not in keep_short}
        stay = []
        for i, g in enumerate(grpo):
            t, f = turn_key(g), eff[g["id"]]
            why = next((k for k in REASONS if k in f), None) or cut_turns.get(t)
            if why:
                dropped[REASONS[why]].append(g["id"])
            else:
                stay.append(i)
        for kind in ("sft", "grpo"):
            out[kind][side] = [out[kind][side][i] for i in stay]
    restored = restore_open(out, seed)
    gone = {g.split(":")[0] for ids in dropped.values() for g in ids}
    have = {g["id"].split(":")[0] for side in ("train", "valid") for g in out["grpo"][side]}
    # 줄이 하나도 안 남은 변형은 정답 파일에서도 뺀다(남은 변형은 정답 그대로)
    out["scenarios"] = [x for x in out["scenarios"] if x["id"] in have or x["id"] not in gone]
    return {"dropped": {k: sorted(v) for k, v in dropped.items()}, "restored": restored}


ROW_REASONS = ("invented", "failed_prev", "call_chart", "many", "overlap", "name_missed")


def drop_rows(out: dict) -> dict[str, list[str]]:
    """줄 단위로 빼는 모양(ROW_REASONS — 줄이기·되살리기 없이, GRPO 문제 묶음 examples pool_mode)만 뺀다 →
    {이유: [줄 id]}. 동명이인 MANY명 이상은 끝내는 턴도 모두 뺀다"""
    dropped = defaultdict(list)
    for side in ("train", "valid"):
        stay = []
        for i, g in enumerate(out["grpo"][side]):
            why = next((k for k in ROW_REASONS if k in features(g)), None)
            if why:
                dropped[REASONS[why]].append(g["id"])
            else:
                stay.append(i)
        for kind in ("sft", "grpo"):
            out[kind][side] = [out[kind][side][i] for i in stay]
    return {k: sorted(v) for k, v in dropped.items()}


def restore_open(out: dict, seed: int) -> dict[str, int]:
    """thin_open이 뺀 쉬운 첫 턴 시나리오를 되살린다(모듈 독스트링) → 쪽마다 되살린 줄 수. 되살린 줄은 그 쪽 끝에 붙는다"""
    cut = out.get("open_cut") or {}
    restored, share = {}, {}
    for side in ("train", "valid"):
        rows = cut.get(side, [])
        have = defaultdict(set)
        for g in out["grpo"][side]:
            if g["meta"]["turn"] == 0 and not g["prior_calls"] and g["target"]["name"] != DONE:
                have[kinds.action(g["target"])].add(g["id"].split(":")[0])
        groups = defaultdict(list)  # 행동 → 뺀 시나리오 id
        for _sft, _grpo, opened in rows:
            if opened[0] not in groups[opened[1]]:
                groups[opened[1]].append(opened[0])
        rng = random.Random(f"{seed}:{STAGE}:open:{side}")
        back = set()
        for act in sorted(groups):
            ids = groups[act]
            tool = act.split("(")[0]
            if side == "train":
                if tool in OPEN_MORE_BY:
                    want = len(ids) if OPEN_MORE_BY[tool] is None else OPEN_MORE_BY[tool]
                else:
                    want = max(0, OPEN_MORE - len(have[act]))
                want = min(want, len(ids))
                share[act] = want / len(ids)
            else:
                want = round(len(ids) * share.get(act, 0.0))
            back |= set(rng.sample(sorted(ids), want))
        n = 0
        for sft, grpo, opened in rows:
            # 호출 줄만 — 그 뒤 끝 줄은 결과 뒤 끝 줄이기(examples.thin_done, DONE_KEEP)와 같은 까닭으로 되살리지 않는다
            if opened[0] in back and grpo["target"]["name"] != DONE:
                out["sft"][side].append(sft)
                out["grpo"][side].append(grpo)
                n += 1
        restored[side] = n
    # valid 줄의 이번 말이 train에도 있으면 뺀다(examples.drop_shared_valid와 같은 규칙 — 되살린 줄이 만든 겹침만)
    seen = {_said(r) for r in out["sft"]["train"]}
    keep = [i for i, r in enumerate(out["sft"]["valid"]) if _said(r) not in seen]
    restored["shared_valid"] = sorted(
        {out["sft"]["valid"][i]["id"] for i in range(len(out["sft"]["valid"]))}
        - {out["sft"]["valid"][i]["id"] for i in keep}
    )
    for kind in ("sft", "grpo"):
        out[kind]["valid"] = [out[kind]["valid"][i] for i in keep]
    return restored


def _said(row: dict) -> str:
    return row["messages"][1]["content"].split("이번 말: ", 1)[-1]


def gold_for(gold: dict, mode: str | None) -> dict:
    """뼈대 턴 정답 → 5차 정답 — END_FIRST mode면 도구 없음(쓰기 없음은 그대로), LATE_END면 빈 시간 조회를 뺀
    이름 조회만(name_first)"""
    if mode in END_FIRST:
        return {"tools": [], "args": {}, "end": gold["end"]}
    if mode == LATE_END:
        return {
            "tools": [x for x in gold["tools"] if x != "free_slots"],
            "args": {k: v for k, v in gold["args"].items() if k == "name"},
            "end": gold["end"],
        }
    return gold


def name_first(script: list[dict], mode: str | None) -> list[dict]:
    """합친 정답 F(튜닝 설계 §5.2): 이름으로 시킨 "N시 이후·제일 늦은" 예약도 이름 조회가 먼저 — 대본이 free_slots →
    query_patient(name) 순이면 free_slots를 초안(없으면 끝) 바로 앞으로 옮긴다(동명이인이면 이름 조회 → 앞 목록 다시 →
    빈 시간 → 초안). 이름 조회가 여러 명·0명이라 끝내는 턴(LATE_END)은 빈 시간을 보지 않고 끝"""
    for i in range(len(script) - 1):
        a, b = script[i], script[i + 1]
        if a["name"] == "free_slots" and b["name"] == QUERY and b["args"].get("name"):
            if a["train"] and b["train"]:
                rest = [*script[:i], *script[i + 1 :]]
                if mode == LATE_END:
                    return rest
                at = next(k for k in range(i, len(rest)) if rest[k]["name"] in (DRAFT, DONE))
                return [*rest[:at], a, *rest[at:]]
    return script


def reduced(turn_kind: str) -> bool:
    """이 단계가 일부러 턴을 줄이는 뼈대 턴 종류인가(audit coverage가 하한을 보지 않는다) — 초안 실패·휴진 예약 요청,
    한 문장 두 요청, 기간만·N시 이후·제일 늦은"""
    head, tags = turn_kind.split(" ")[0], set(turn_kind.split())
    code = head.split("!", 1)[1] if head.startswith(DRAFT + "!") else None
    closed = "#closed_day" in tags and "#look_only" not in tags
    two = "query_claims" in head and "claim_items" in turn_kind  # 한 문장 두 요청(TWO_ASK_SHARE)
    return code in (*ODD_CODES, *COMMON_CODES) or closed or two or bool(HALF_TAGS & tags)


# 보인 빈 칸 중 첫 칸을 가리키는 말 — "맨 앞 칸"·"첫 타임"·"제일 빠른 시간"(시간대만 가리키는 "그 시간대 안에서"는 아님)
FIRST_SLOT_RE = re.compile(
    r"맨 ?앞|첫 ?(칸|타임|시간|시각|자리|번째 칸)|(제일|가장) ?(빠른|이른)|보이는 것 중"
)


def slot_start(
    script: list[dict], lists: list[tuple], said: str, start_range: list[str] | None
) -> tuple[list[dict], str | None]:
    """합친 정답 B(튜닝 설계 §5.2): 빈 시간 답 뒤에 보인 첫 칸을 가리켜 시킨 초안("맨 앞 칸으로"·"첫 타임으로")은
    앞 말의 시간대와 무관하게 그 칸 시각을 start에(window는 뺀다). 그 시각이 턴 정답 범위(start_range) 밖이면 정답이
    서지 않는 변형이라 버린다 → (대본, 버리는 이유 또는 None). lists = 앞 턴들이 답에 쓴 목록(가까운 턴 먼저)"""
    shown = next((sh for tool, _a, sh, _r in lists if tool == "free_slots" and sh), None)
    if not shown or not FIRST_SLOT_RE.search(said):
        return script, None
    out = []
    for x in script:
        a = x["args"]
        if (
            x["name"] == DRAFT
            and x["train"]
            and not a.get("start")
            and not a.get("staff")
            and shown[0].get("date") == a["date"]
        ):
            start = shown[0]["start"]
            if not start_range or not start_range[0] <= start <= start_range[1]:
                return script, "보인 첫 칸이 정답 범위 밖"
            x = {**x, "args": {k: v for k, v in a.items() if k != "window"} | {"start": start}}
        out.append(x)
    return out, None


SHORT_FLOOR = 5  # 짧은 목록 턴 줄이기에서도 뼈대 턴 종류마다 남기는 턴 수
LONG_LIST = 5  # 긴 목록 — 이 줄 수 이상(설계 6-7 "4줄 넘는 목록")
COPY_TOOLS = ("unbooked_requests", "find_calls", "prep_rows", "missed_patients")


def list_copy_len(rows: list[dict]) -> int | None:
    """턴이 앞 답 사람 목록에서 값을 옮기는 턴이면(이름 조회 뒤 가려 고르기 #pick·앞 목록 다시 보기·n번째 분) 가장
    가까운 사람 목록의 줄 수, 아니면 None"""
    if not any(r["target"]["args"].get("chart_no") for r in rows):
        return None  # 차트를 쓰는 호출이 없는 턴(조회만)은 값을 옮기지 않는다
    last = rows[-1]
    marks = kinds.prior_of(last)
    copy = any(x.endswith("#pick") or x.split("#")[0] in COPY_TOOLS for x in marks) or (
        "@ref" in last["meta"]["turn_kind"]
    )
    if not copy:
        return None
    turns = kinds.parse_input(kinds.input_text(last))["turns"]
    lists = [kinds._bullets(t["reply"]) for t in turns if kinds.people_list(t["reply"])]
    return len(lists[-1]) if lists else None


# "초안" 낱말 쏠림 줄이기(튜닝 설계 §5.2, 5차 리뷰) — 데스크 직원은 "잡아 줘·넣어 줘"라고 한다. 말투 변형 둘째부터는
# 직원 말의 "초안"을 예약 말로 바꾼다(첫 변형은 그대로 — 그 말도 실제로 나올 수 있다). 바꾼 말의 의도(kinds.intent)가
# 예약 요청이 아니게 되면 바꾸지 않는다
DRAFT_WORD_RULES = (
    (re.compile(r"(예약\s*)?초안\s*부탁해요"), "예약 잡아 주세요"),
    (re.compile(r"(예약\s*)?초안\s*부탁해"), "예약 잡아 줘"),
    (re.compile(r"(예약\s*)?초안(\s*하나)?\s*만들어"), r"예약\2 잡아"),
    (re.compile(r"예약\s*초안"), "예약"),
    (re.compile(r"[.,]?\s*초안으로\.?$"), ""),
    (re.compile(r"초안으로"), "예약으로"),
    (re.compile(r"초안"), "예약"),
    (re.compile(r"예약\s+예약"), "예약"),
    (re.compile(r"\s{2,}"), " "),
)


def no_draft_word(said: str) -> str:
    """직원 말의 "초안"을 예약 말로(DRAFT_WORD_RULES) — 예약 요청 의도가 그대로일 때만"""
    if "초안" not in said:
        return said
    out = said
    for pat, rep in DRAFT_WORD_RULES:
        out = pat.sub(rep, out)
    out = out.strip()
    if kinds.intent(said).startswith("book") and not kinds.intent(out).startswith("book"):
        return said
    return out

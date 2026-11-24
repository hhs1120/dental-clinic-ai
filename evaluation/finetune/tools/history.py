"""툴콜링 학습 예의 앞 대화를 실제 답 모양으로 — 튜닝 설계 §5.2. 실제 답 단계(A)는 결과 행을 "- 이름 — 요약" 목록으로
쓰고 카드를 도구마다 다르게 붙인다(통화 목록 → 통화 카드, 청구 목록 → 청구 카드만 등). 앞 대화에는 카드의 {type, id}만
남아(assistant._history) 차트번호가 입력에 안 보이는 턴이 생긴다 — 그때 정답 대본을 실제 A처럼 바꾼다(rewrite).

- 답(reply): 말투 변형의 짧은 답 + 결과 순서 그대로의 목록(차트 없는 사람은 "(차트 없음)"). 목록이 SHOW_ALL행 이하면
  다, 넘으면 앞 SHOW_TOP행. dev·test 환자 행(taken)은 건너뛴다(그 행만 빼고 뒤 행은 그대로) — 그 행 앞에서 자르면 첫
  행이 dev·test 환자인 목록(청구 점검처럼 날마다 같은 목록)은 통째로 비어 그 종류 학습 줄이 0이 된다. n번째 참조는
  답에 쓴 목록의 n번째 줄과 맞을 때만 남긴다(rewrite). 환자 한 명 조회 답은 DETAIL_SHARE만큼 주의사항·가족 리콜 줄을
  붙인다(실제 답이 그렇게 쓴다 — 가족 이름이 든 줄이 있어도 카드는 그 환자뿐)
- 카드(cards): CARD_RULES — 통화 목록은 CALL_SHAPES 중 하나(통화만·짝·환자 먼저·차트 없는 사람만 통화)
- 대본 바꾸기(rewrite): 차트번호를 쓰는 턴에서 그 번호가 입력(앞·이번 직원 말, 앞 답 환자 카드)에 없거나 이름으로
  부르면(이번 말이든, 앞 턴에서 이름으로 부르고 이번 말은 "그분"이든 — 앞 답 환자 카드가 그 환자 한 장뿐일 때만 빼고) —
  이름 → query_patient(name) 먼저. 한 명이 아니고 앞 환자 카드에도 없으면 그 환자가 나온 앞 목록 도구를 같은 인자로 다시
  부른 뒤 원래 호출. 순번·지시어 → 입력에 없으면 앞 목록 다시 부르기. 다시 부른 통화 목록에서 온 초안은
  source_call_uid(같은 턴 결과에서 그 차트와 한 행인 통화). 앞 목록에서 찾을 수 없으면 None(변형을 버린다)
- 휴진일 예약 요청(closed_booking): 직원이 예약을 시킨 턴은 그날이 휴진이어도 입력만으로는 알 수 없다 — 영업일과
  같은 길(이름 조회 → 초안)로 가고, 초안이 closed_day로 막힌 뒤 끝낸다(도구 지침·실제 A·평가 alt_tools와 같은 길).
  빈 시간만 물은 턴은 그대로 free_slots
- 동명이인을 못 가리는 예약 요청(homonym_end): 이름 조회가 여러 명이고 앞 답 카드·앞 목록으로 한 명을 가릴 수 없으면
  초안 없이 끝 — 카드에 후보가 둘 이상이면 이름 조회 → 끝, 하나도 없으면 이름 조회 → 앞 목록 다시 → 끝
- 앞 턴 실패(FAILED_SHARE): 뒤 턴이 앞 목록에 기대는 변형 일부는 앞 답을 실패 문구·카드 없음으로 둔다
- 차트번호 회복(WRONG_CHART_SHARE): 다시 부르기 전에 앞 통화 카드의 통화 id를 차트번호로 넣은 틀린 호출(학습 목표
  아님)을 넣어 unknown_patient 오류 뒤 고치는 예를 만든다
"""

import re

from evaluation.assistant_scenarios import AM_END, LIST_KEYS, PM_START

PM = PM_START  # 오후 칸 시작(정답 계산과 같은 경계)
AFTER_RE = re.compile(r"(\d{1,2})\s*시\s*(이후|넘어|넘어서|부터|뒤)")
EVENING, EVENING_FROM = ("저녁", "퇴근", "늦은 오후", "늦게"), "17:00"
# 목록 뒤 닫는 문장(실제 답 대부분이 붙인다) — 이 문장이 있어도 다음 턴 정답은 직원 말이 정한다(제안 ≠ 요청)
CLOSING = {
    "unbooked_requests": "원하시면 예약 초안을 만들어 드릴게요.",
    "find_calls": "원하시면 예약 초안을 만들어 드릴게요.",
    "missed_patients": "전체 명단은 미예약 환자 화면에서 볼 수 있습니다. 원하시면 예약 초안을 만들어 드릴게요.",
    "free_slots": "이 중에서 잡을지, 다른 시간도 볼지 알려 주세요.",
    "claim_items": "나머지 건은 청구 점검 화면에서 전체를 볼 수 있습니다.",
    "recon_days": "나머지 날짜까지 전체는 재무 대조 화면에서 볼 수 있습니다.",
    "prep_rows": "준비표 화면에서 전체를 볼 수 있습니다.",
}
CLOSING_SHARE = 0.7  # 실제 A 목록 답 26개 중 19개가 닫는 문장으로 끝난다

SHOW_ALL = 6  # 목록 행이 이 이하면 다 쓴다
SHOW_TOP = 5  # 넘으면 앞 이만큼(실제 답과 같은 모양)
SHOW_MAX = 10  # 짧은 답이 이름을 든 사람까지 목록을 늘릴 때 최대 행
CALL_LISTS = ("unbooked_requests", "find_calls")
RELIST_TOOLS = (
    *CALL_LISTS,
    "prep_rows",
    "missed_patients",
)  # 동명이인을 가리려고 다시 부르는 앞 목록
CALL_SHAPES = ("call", "pair", "patient_first", "nochart_call")
# 모양 비율 — 실제 A 미예약·통화 목록 답 12개 중 통화 카드만 4개(차트번호가 입력에 안 보여 앞 목록을 다시 불러야
# 하는 턴이 여기서 나온다), 나머지는 환자 카드가 섞인 모양
SHAPE_WEIGHTS = (2, 2, 1, 1)
PATIENT_CARDS = ("prep_rows", "missed_patients", "query_schedule", "query_charts", "query_patient")
NO_CARDS = ("free_slots", "ask_records", "done_tools", "draft_appointment")
FAILED_SHARE = 0.08  # 앞 목록에 기대는 턴이 있는 변형 중 앞 답을 실패로 두는 비율
WRONG_CHART_SHARE = (
    0.15  # 앞 목록 다시 부르기 변형 중 통화 id를 차트번호로 넣은 틀린 호출을 앞에 넣는 비율
)
DRAFT = "draft_appointment"
QUERY = "query_patient"
DETAIL_SHARE = 0.4  # 환자 한 명 조회 답에 주의사항·가족 리콜 줄을 붙이는 비율(있을 때)
NEUTRAL_SHORT = (
    "조회한 결과입니다."  # 짧은 답이 목록 밖 사람을 말할 때 대신 쓰는 답(변형을 버리지 않는다)
)
WINDOW_WORDS = ("오전", "오후")
CLOCK_RE = re.compile(r"\d{1,2} ?시|\d{1,2}:\d{2}")


def rows_of(result) -> list[dict]:
    if not isinstance(result, dict):
        return []
    if result.get("slots") is not None and "closed" not in result and "date_to" in result:
        return result["slots"]  # free_slots 기간 — 행마다 date가 있다
    if result.get("days") and "month" in result:  # recon_days
        return result["days"]
    if result.get("slots"):  # free_slots 하루
        return [{"date": result.get("date"), **x} for x in result["slots"]]
    for k in (*LIST_KEYS, "results"):
        if result.get(k):
            return result[k]
    return []


def _md(iso: str | None) -> str:
    """ "2026-12-04" → "12월 4일"(실제 답의 빈 시간 줄 모양 — 숫자는 결과 안의 것)"""
    if not iso:
        return ""
    _y, m, d = iso.split("-")
    return f"{int(m)}월 {int(d)}일"


NAME_END = "님씨 ,.·(은는이가을를과와의도에)"  # 이름 뒤에 올 수 있는 글자 — "이수"가 "이수진" 안에서 잡히지 않게


def says_name(text: str, name: str) -> bool:
    """text가 name을 이름으로(앞뒤가 다른 이름 글자가 아니게) 말하는가"""
    return bool(re.search(rf"(?<![가-힣]){re.escape(name)}(?=[{re.escape(NAME_END)}]|$)", text))


def _name(row: dict) -> str:
    return row.get("name") or row.get("patient") or ""


def bullet(tool: str, row: dict) -> str:
    """결과 행 하나 → 목록 줄(숫자는 결과 안의 것만 — 답 검사가 결과 밖 숫자를 막는다)"""
    who = _name(row) + ("(차트 없음)" if not row.get("chart_no") and _name(row) else "")
    if tool in CALL_LISTS:
        return f"- {who} — {row.get('summary', '')}"
    if tool == "claim_items":
        return f"- {who} — {row.get('procedure_name', '')}, {row.get('adjust_note') or ''}"
    if tool == "prep_rows":
        return f"- {who} — {row.get('time', '')} {row.get('procedure', '')} 예약"
    if tool == "missed_patients":
        return f"- {who} — 마지막 내원 {row.get('last_visit', '')}"
    if tool == "query_schedule":
        return f"- {who} — {row.get('scheduled_at', '')} {row.get('procedure', '')}"
    if tool == "query_claims":
        return f"- {row.get('service_date', '')} — {row.get('status', '')}"
    if tool == "query_charts":
        return f"- {str(row.get('performed_at', ''))[:10]} {row.get('procedure', '')}"
    if tool == "recon_days":
        return f"- {row.get('date', '')} — {row.get('count', '')}건 불일치"
    if tool == "free_slots":
        chairs = f" — 체어 {row['free_chairs']}개 비어 있음" if row.get("free_chairs") else ""
        when = " ".join(x for x in (_md(row.get("date")), row.get("start", "")) if x)
        return f"- {when}{chairs}"
    if tool == QUERY:
        return f"- {who} — {row.get('birth_date', '')}"
    return f"- {who}"


def shown_rows(rows: list[dict], taken: set[str], short: str = "") -> list[dict]:
    """답에 쓰는 행 — SHOW_ALL 넘으면 앞 SHOW_TOP(짧은 답이 이름을 든 사람이 더 뒤에 있으면 그 행까지, SHOW_MAX
    안), dev·test 환자 행은 건너뛴다"""
    n = len(rows) if len(rows) <= SHOW_ALL else SHOW_TOP
    named = [i for i, r in enumerate(rows[:SHOW_MAX]) if _name(r) and _name(r) in short]
    top = rows[: max(n, named[-1] + 1)] if named else rows[:n]
    return [r for r in top if r.get("chart_no") not in taken]


def _patients(rows: list[dict]) -> list[dict]:
    seen, out = set(), []
    for r in rows:
        if r.get("chart_no") and r["chart_no"] not in seen:
            seen.add(r["chart_no"])
            out.append({"type": "patient", "id": r["chart_no"]})
    return out


def cards_for(tool: str, rows: list[dict], shape: str) -> list[dict]:
    """도구별 카드 규칙(실제 답 단계가 붙이는 모양) — 행은 답에 쓴 행"""
    if tool in CALL_LISTS:
        calls = [{"type": "call", "id": r["call_uid"]} for r in rows if r.get("call_uid")]
        if shape == "call":
            return calls
        if shape == "patient_first":
            return [*_patients(rows), *calls]
        if shape == "nochart_call":
            return [
                {"type": "patient", "id": r["chart_no"]}
                if r.get("chart_no")
                else {"type": "call", "id": r["call_uid"]}
                for r in rows
                if r.get("chart_no") or r.get("call_uid")
            ]
        out = []  # pair
        for r in rows:
            if r.get("chart_no"):
                out.append({"type": "patient", "id": r["chart_no"]})
            if r.get("call_uid"):
                out.append({"type": "call", "id": r["call_uid"]})
        return out
    if tool == "claim_items":
        return [{"type": "claim", "id": str(r["claim_id"])} for r in rows if r.get("claim_id")]
    if tool == "query_claims":
        claims = [{"type": "claim", "id": str(r["claim_id"])} for r in rows if r.get("claim_id")]
        return [*_patients(rows), *claims]
    if tool == "recon_days":
        return [{"type": "recon_day", "id": r["date"]} for r in rows if r.get("date")]
    if tool in PATIENT_CARDS:
        return _patients(rows)
    return []


def window_rows(rows: list[dict], said: str) -> list[dict]:
    """빈 시간 목록을 직원 말의 시간대로 — 실제 답도 "오후"·"5시 이후"·"저녁"을 물으면 그 칸만 적는다"""
    if m := AFTER_RE.search(said):
        h = int(m.group(1))
        h = h + 12 if h < 9 else h  # 영업시간 안 "N시"는 9시 전이면 오후
        return [r for r in rows if r.get("start", "") >= f"{h:02d}:00"]
    if any(w in said for w in EVENING):
        return [r for r in rows if r.get("start", "") >= EVENING_FROM]
    if "오후" in said:
        return [r for r in rows if r.get("start", "") >= PM]
    if "오전" in said:
        return [r for r in rows if r.get("start", "99") < AM_END]
    return rows


def reply_for(
    short: str,
    calls: list[tuple[str, dict, object]],
    taken: set[str],
    shape: str,
    said: str = "",
    close: bool = False,
    detail: bool = False,
) -> dict:
    """턴 하나의 답 {text, cards, shown: [(도구, 인자, 쓴 행, 전체 행)]} — calls = [(도구, 인자, 결과)],
    said = 그 턴 직원 말(빈 시간 목록의 시간대), detail = 환자 한 명 조회 답에 세부 줄(detail_lines)"""
    lines, cards, shown = [short], [], []
    for tool, args, result in calls:
        if tool in ("done_tools", "ask_records"):
            continue
        rows = rows_of(result)
        if tool == "free_slots":
            rows = window_rows(rows, said)
        if tool == QUERY and len(rows) <= 1:  # 한 명이면 목록 없이 짧은 답 + 환자 카드
            rows_shown = [r for r in rows if r.get("chart_no") not in taken]
            if detail and rows_shown:
                lines += detail_lines(result, taken)
        else:
            rows_shown = shown_rows(rows, taken, short)
            lines += [bullet(tool, r) for r in rows_shown]
        cards += cards_for(tool, rows_shown, shape)
        shown.append((tool, args, rows_shown, rows))
    last = next((t for t, _a, sh, _r in reversed(shown) if sh and t in CLOSING), None)
    if close and last:
        lines.append(CLOSING[last])
    return {"text": "\n".join(lines), "cards": cards, "shown": shown}


def detail_lines(result: dict, taken: set[str]) -> list[str]:
    """환자 한 명 조회 결과의 주의사항·가족 리콜 줄(실제 답 모양) — dev·test 환자인 가족은 뺀다. 숫자는 결과 안의 것"""
    s = result.get("summary") or {}
    out = [f"- {a['label']} — 주의사항입니다." for a in s.get("alerts") or []]
    for f in s.get("family_recall") or []:
        if f.get("chart_no") in taken:
            continue
        when = (
            f"마지막 위생 진료는 {f['last_hygiene']}입니다"
            if f.get("last_hygiene")
            else "위생 진료 기록이 없습니다"
        )
        out.append(f"- {f['name']} — {when}.")
    return out


def closed_booking(script: list[dict], chart: str, said: str) -> list[dict] | None:
    """휴진일 예약 요청 턴의 대본을 초안 길로 — free_slots(그날) 호출을 같은 날·시술의 draft_appointment(실패가 정답:
    fails)로 바꾼다. 시간대는 직원 말의 "오전·오후"에서. 직원 말에 시각이 있으면 None(초안 인자를 정할 수 없다 — 버림)"""
    if CLOCK_RE.search(said):
        return None
    out = []
    for s in script:
        if s["name"] == "free_slots":
            args = {
                "chart_no": chart,
                "date": s["args"]["date"],
                "procedure": s["args"]["procedure"],
            }
            if w := [x for x in WINDOW_WORDS if x in said]:
                if len(w) > 1:
                    return None
                args["window"] = w[0]
            out.append({"name": DRAFT, "args": args, "train": True, "fails": "closed_day"})
        else:
            out.append(s)
    return out


def homonym_end(
    script: list[dict], matches: list[dict], visible: set[str], lists: list[tuple]
) -> list[dict] | None:
    """동명이인을 끝까지 못 가리는 예약 요청 턴의 대본 [이름 조회, 끝]을 입력에 맞게 — matches = 그 이름 조회 결과
    행(여러 명). 후보 중 앞 답 카드에 보이는 사람이 둘 이상이면 그대로(이름 조회 → 끝). 하나도 안 보이면 다른 예약
    턴과 같은 길로 가장 가까운 앞 목록을 같은 인자로 다시 부른 뒤 끝 — 그 목록에도 후보가 정확히 한 명으로 나오지
    않아야 한다. 다시 볼 앞 목록(RELIST_TOOLS)이 없으면 이름 조회 → 끝. 한 명으로 가려지면 None(초안이 정답인 자리 —
    변형을 버린다)"""
    cand = {m["chart_no"] for m in matches}
    seen = cand & visible
    if len(cand) < 2 or len(seen) == 1:
        return None
    lists = [x for x in lists if x[0] in RELIST_TOOLS]
    if (
        len(seen) > 1 or not lists
    ):  # 다시 볼 앞 목록이 없으면(첫 턴·앞 대화가 목록이 아님) 이름 조회 뒤 바로 끝
        return script
    tool, args, _shown, rows = lists[0]
    if len(cand & {r.get("chart_no") for r in rows}) == 1:
        return None
    return [*script[:-1], {"name": tool, "args": dict(args), "train": True}, script[-1]]


def _chart_of(call: dict) -> str | None:
    return call["args"].get("chart_no")


def rewrite(
    script: list[dict],
    *,
    who: str | None,
    ref: int | None,
    said: str,
    visible: set[str],
    lists: list[tuple],
    name_matches,
    wrong_chart: bool,
    latest: list[str] | tuple = (),
) -> list[dict] | None:
    """턴 대본 하나를 입력에 맞게(모듈 독스트링). said = 앞·이번 직원 말을 합친 글, visible = 앞 답 카드 id(환자 차트·통화 id),
    lists = 앞 턴들이 답에 쓴 목록(가까운 턴 먼저), name_matches(이름) → query_patient 결과 행, latest = 환자 카드가
    있는 가장 가까운 앞 답의 환자 카드 차트번호. None = 버림"""
    i = next((k for k, s in enumerate(script) if s["train"] and _chart_of(s)), None)
    if i is None:
        return script
    chart = _chart_of(script[i])
    if chart in said:
        return script
    src = next((x for x in lists if any(r.get("chart_no") == chart for r in x[2])), None)
    if ref is not None:  # n번째는 답에 쓴 목록의 n번째 행이어야 — 아니면 추측을 가르친다
        pos = [r.get("chart_no") for r in src[2]] if src else []
        if ref > len(pos) or pos[ref - 1] != chart:
            return None
    if not who and ref is None and list(latest) != [chart]:
        # 이번 말은 "그분·그 시간으로"인데 앞 턴에서 이름으로 부른 환자 — 카드에는 이름이 없어, 앞 답 환자 카드가 그
        # 환자 한 장뿐이 아니면 목록 줄과 카드의 순서를 맞춰 세어야만 차트를 안다. 이름 조회를 먼저 한다(실제 A와 같은 길)
        row = next((r for x in lists for r in x[3] if r.get("chart_no") == chart), None)
        if row and _name(row) and says_name(said, _name(row)):
            who = _name(row)
    by_name = bool(who) and who != chart
    pre = []
    if by_name:
        pre.append({"name": QUERY, "args": {"name": who}, "train": True})
        if len(name_matches(who)) == 1 or chart in visible:
            return [*script[:i], *pre, *script[i:]]
    elif chart in visible:
        return script
    if src is None:
        return None
    tool, args, shown, _rows = src
    wrong = []
    row = next(r for r in shown if r.get("chart_no") == chart)
    if (
        wrong_chart and script[i]["name"] == DRAFT and row.get("call_uid") in visible
    ):  # 앞 답에 보인 통화 카드만
        bad = {**script[i]["args"], "chart_no": row["call_uid"]}
        wrong = [{"name": script[i]["name"], "args": bad, "train": False}]
    again = {"name": tool, "args": dict(args), "train": True}
    target = dict(script[i])
    if (
        target["name"] == DRAFT
        and tool in ("unbooked_requests", "find_calls")
        and row.get("call_uid")
    ):
        target = {**target, "args": {**target["args"], "source_call_uid": row["call_uid"]}}
    return [*script[:i], *wrong, *pre, again, target, *script[i + 1 :]]

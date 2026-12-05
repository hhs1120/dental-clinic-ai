"""AI 비서 예약 초안의 근거 판정 (AI 비서 설계 §7.1, 튜닝 설계 §6.3). 초안(draft_appointment)의 값은 그 턴 도구
단계가 실제로 본 것 — 입력 글(앞 대화의 직원 말·비서 답 글·카드, 이번 말), 앞 대화 카드가 가리키는 환자, 이번 턴
앞 조회 결과 — 에 근거가 있어야 한다. 차트번호는 근거가 없으면 막고(backend/assistant.py 훅), 시각(start)은 근거가
없으면 버린다(backend/assistant.py registry가 초안 도구를 감싼다). 판정은 글자 그대로 — 있는 환자인지·순서가 맞는지는
보지 않는다(도구가 본다)."""

import json
import re

CHART_RULE = "assistant.ungrounded_chart"
DRAFT, DONE, ASK = "draft_appointment", "done_tools", "ask_records"
NATIVE = {
    "한": 1,
    "두": 2,
    "세": 3,
    "네": 4,
    "다섯": 5,
    "여섯": 6,
    "일곱": 7,
    "여덟": 8,
    "아홉": 9,
    "열": 10,
    "열한": 11,
    "열두": 12,
}
# "N시"·"N시 반"·"N시 M분" — "2시간"·"시각"·"시술"·"시작"은 시각이 아니다
_TAIL = r"\s*시(?!간|각|술|작)(?:\s*(반)|\s*(\d{1,2})\s*분)?"
NUM_RE = re.compile(r"(?<![\d.:])(\d{1,2})" + _TAIL)
# 토박이말 — 앞 글자가 한글이면 낱말의 끝이다("필요한 시술"의 "한")
NATIVE_RE = re.compile(
    r"(?<![가-힣])(" + "|".join(sorted(NATIVE, key=len, reverse=True)) + ")" + _TAIL
)
HHMM_RE = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?![\d:])")


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def times(text: str) -> set[tuple[int, int]]:
    """글의 시각 → {(시 % 12, 분)} — 오전·오후는 가리지 않는다(영업시간·빈 칸은 도구가 본다)"""
    out = set()
    for rx, hour in ((NUM_RE, int), (NATIVE_RE, NATIVE.get)):
        for m in rx.finditer(text):
            h, mi = hour(m.group(1)), 30 if m.group(2) else int(m.group(3) or 0)
            if h <= 24 and mi < 60:
                out.add((h % 12, mi))
    for m in HHMM_RE.finditer(text):
        h, mi = int(m.group(1)), int(m.group(2))
        if h < 24 and mi < 60:
            out.add((h % 12, mi))
    return out


def _ok(step: dict) -> bool:
    """성공한 조회 — 예외·훅 막힘·{error: …} 결과가 아니다. 초안·끝내기·ask_records(모델이 쓴 질문)는 빼고"""
    r = step["result"]
    return (
        step["tool"] not in (DRAFT, DONE, ASK)
        and not step["is_error"]
        and step["hook_status"] == "pass"
        and r is not None
        and not (isinstance(r, dict) and "error" in r)
    )


def _has(chart: str, text: str) -> bool:
    return re.search(rf"(?<![0-9A-Za-z-]){re.escape(chart)}(?![0-9A-Za-z-])", text) is not None


def chart_block(chart: str, text: str, cards: set, prior: list[dict]) -> str | None:
    """차트번호 근거가 없으면 막는 이유, 있으면 None. cards = 앞 대화 카드가 가리키는 차트, prior = 이번 턴 이
    초안보다 앞 도구 단계. 이름으로 찾은 query_patient는 한 명일 때만 근거, 그 차트를 인자로 넣은 조회의 결과는
    근거가 아니다"""
    if _has(chart, text) or chart in cards:
        return None
    many = []
    for s in filter(_ok, prior):
        args = s["args"] or {}
        if args.get("chart_no") == chart:
            continue
        if s["tool"] == "query_patient" and args.get("name") and not args.get("chart_no"):
            n = len(s["result"].get("matches", []))
            if n != 1:
                many.append(n)
                continue
        if _has(chart, _dump(s["result"])):
            return None
    found = f"(이름 조회 {max(many)}명)" if many else ""
    return (
        f"차트번호 {chart}는 이번 말·앞 대화·이번 턴 조회 결과로 정해지지 않음{found}."
        " 초안을 만들지 않음 — 어느 분인지 차트번호로 확인해야 함"
    )


def start_grounded(start: str, text: str, prior: list[dict]) -> bool:
    """시각(HH:MM)이 입력 글의 시각(12시간으로 접어)이나 이번 턴 free_slots 칸에 있나"""
    h, m = map(int, start.split(":"))
    if (h % 12, m) in times(text):
        return True
    return any(
        x.get("start") == start
        for s in filter(_ok, prior)
        if s["tool"] == "free_slots" and isinstance(s["result"], dict)
        for x in s["result"].get("slots", [])
    )

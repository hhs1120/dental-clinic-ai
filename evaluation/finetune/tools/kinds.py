"""툴콜링 학습 줄의 종류 — 튜닝 설계 §5.2 "행동 표"·§5.3 "올리기 전 점검". 학습 줄(SFT·GRPO)과 실제 도구 단계 입력
(dev A 실행)을 같은 함수로 읽어 "어떤 입력 상황에서 어떤 호출을 가르치는가"를 종류별로 센다. 올리기 전 점검(audit)·
학습 전 확인·GRPO 프롬프트 고르기(grpo_pick)가 같은 종류 이름을 쓴다(grpo_pick의 표본 층은 줄 종류에 첫 턴·의도를
붙인 pick_kind).

- 상황(situation): 도구 단계가 보는 입력 글만으로 읽는 값 — 앞 턴 수, 마지막 앞 답 모양, 앞 카드 종류, 직원 말이 환자를
  가리키는 방식, 직원 말의 의도, 앞 턴에서 이름으로 부른 환자를 카드로 가릴 수 있는지, 이번 턴 앞 호출(이름·오류·휴진). 입력에 없는 값(정답·뼈대 꼬리표)은 쓰지 않는다 —
  같은 상황인데 목표 호출이 갈리면 입력만으로 정답을 알 수 없는 예다(audit `conflict`)
- 행동(action): 목표 호출의 도구 이름 + 종류를 가르는 인자(ACTION_ARGS — 값이 enum이면 값까지, 아니면 있음만)
- 뼈대 턴 종류(turn_kind): 뼈대 턴 하나가 가르치려는 것 — 정답 호출들의 행동 + 꼬리표. 버린 수를 이 종류별로 세어
  0줄 종류를 잡는다(audit `coverage`)
"""

import json
import re

DONE, DRAFT = "done_tools", "draft_appointment"
CHART_RE = re.compile(r"C-\d{5}")
# 드문 종류 하한 — colab_sft.ipynb의 RARE_MAX와 같게(4B RL 설계 §2.3, 테스트가 맞춰 본다)
RARE_MAX = 20
# 행동을 가르는 인자 — True면 값까지(enum), False면 있음만
ACTION_ARGS = {
    "claim_items": {"kind": True},
    "missed_patients": {"chip": True, "limit": False},
    "query_schedule": {"status": True, "is_new_patient": True, "staff": False},
    "query_claims": {"status": True, "date_from": False},
    "find_calls": {"wants_appt": True, "chart_no": False},
    "query_patient": {"name": False, "chart_no": False},
    "query_charts": {"same_tooth": True, "tooth_no": False, "date_from": False, "limit": False},
    DRAFT: {"start": False, "window": False, "staff": False, "source_call_uid": False},
    "free_slots": {"date_to": False, "staff": False},
}
ORDINAL_RE = re.compile(
    r"(첫|두|세|네|다섯|[1-9]) ?번째|맨 ?위|맨 ?앞|제일 ?위|첫 ?줄|마지막 (분|환자|사람|건|줄)"
)
PRONOUN_RE = re.compile(r"이 ?분|그 ?분|이 환자|그 환자|그 사람|이 사람|아까|방금")
NAME_RE = re.compile(r"([가-힣]{2,4}) ?(님|어린이|씨|환자분)")
# "김정훈 환자"처럼 호칭 없이 부른 이름 — 세 글자이고 꾸미는 말("오는 환자"·"외국인 환자"·"월요일 환자")이 아닌 것
BARE_NAME_RE = re.compile(r"(?<![가-힣])([가-힣]{3}) 환자(?!분)")
NOT_NAME_END = "는은긴친힌춘난한된던할인을를"
DETAIL_RE = re.compile(r"(주의사항입니다|위생 진료[^\n]*니다)\.?$")  # 환자 한 명 조회 답의 세부 줄
SLOT_BULLET_RE = re.compile(r"^- \d{1,2}월 \d{1,2}일")
# "걸어 온 전화"는 예약 요청이 아니다
BOOK_RE = re.compile(r"잡아|잡자|잡을게|예약해|예약 걸|넣어|넣자|초안|등록해|걸어(?! ?온)|올려")
CONFIRM = (
    "확정"  # 새 예약을 시키며 덧붙인 "확정까지"는 초안 요청, 예약 말 없이 "확정해 줘"는 쓰기 거절
)
REFUSE_WORDS = (
    "취소", "지워", "없애", "삭제", "변경", "바꿔", "옮겨", "늦춰", "미뤄", "앞당겨", "넘겨", "고쳐",
    "문자", "메시지", "카톡", "발송", "수납", "결제", "받은 걸로", "적어", "입력해",
)  # fmt: skip
LOOK_WORDS = (
    "빈 시",
    "빈 칸",
    "빈 자리",
    "비는",
    "비어 있",
    "자리",
    "가능한 시",
    "남은 칸",
    "시간표",
)
# 그날 가장 늦은 시각 — 빈 시간을 다시 보고 잡는다
LATE_RE = re.compile(r"늦|마지막|(맨|제일|가장) ?끝|끝 ?(타임|시간|칸)|마감")
SPAN_RE = re.compile(
    r"평일|(부터|에서).*(까지|중|사이|주 안)|일 ?~ ?\d|요일 ?~|사이|주간|주 ?(중|안)에|일 주|시작 주|다음 ?주 안"
    r"|(아무|어느|편한|되는) ?날"
)  # 날짜 없이 기간만 — 빈 시간까지만 본다
NOT_NAMES = ("선생", "원장", "실장", "환자", "보호자")  # NAME_RE가 이름으로 읽으면 안 되는 낱말
FAILED = "확인된 결과로 답하지 못했습니다"  # backend.assistant.FAILED_TEXT(테스트가 같음을 본다)
TURN_RE = re.compile(r"^(직원|AI 비서): ", re.M)


def calls_of(msg: dict) -> list[dict]:
    return [tc["function"] for tc in msg.get("tool_calls") or []]


def input_text(row: dict) -> str:
    """SFT 줄(messages)·GRPO 줄(prompt)의 사용자 글"""
    return (row.get("messages") or row["prompt"])[1]["content"]


def parse_input(text: str) -> dict:
    """도구 단계 입력 글(backend.assistant._input) → {turns: [{user, reply, cards}], said}"""
    said = re.search(r"이번 말: (.*?)(\n</external_data>|$)", text, re.S)
    head = text.split("오늘: ")[0]
    turns = []
    if "앞 대화:\n" in head:
        body = head.split("앞 대화:\n", 1)[1]
        parts = TURN_RE.split(body)[1:]
        for who, chunk in zip(parts[::2], parts[1::2], strict=True):
            chunk = chunk.strip()
            if who == "직원":
                turns.append({"user": chunk, "reply": "", "cards": []})
            elif turns:
                reply, _, cards = chunk.partition("\n카드: ")
                turns[-1]["reply"] = reply
                turns[-1]["cards"] = json.loads(cards) if cards else []
    return {"turns": turns, "said": said.group(1).strip() if said else ""}


def _bullets(reply: str) -> list[str]:
    return [b for b in reply.splitlines() if b.startswith("- ")]


def reply_kind(reply: str) -> str:
    """앞 답 모양 — people(사람·건 목록) · slots(빈 시간 목록) · failed(실패 문구) · plain(목록 없음)"""
    if reply.startswith(FAILED):
        return "failed"
    bullets = _bullets(reply)
    if not bullets:
        return "plain"
    return "slots" if all(SLOT_BULLET_RE.match(b) for b in bullets) else "people"


def people_list(reply: str) -> bool:
    """사람·건 목록 답인가 — 환자 한 명 조회 답에 붙은 세부 줄(주의사항·가족 리콜)뿐인 답은 목록이 아니다"""
    return reply_kind(reply) == "people" and not all(DETAIL_RE.search(b) for b in _bullets(reply))


def listed_names(turns: list[dict]) -> set[str]:
    """앞 답 목록 줄 머리의 이름("- 이름 — …", "(차트 없음)" 뺌)"""
    out = set()
    for t in turns:
        for b in _bullets(t["reply"]):
            if " — " in b and not SLOT_BULLET_RE.match(b):
                out.add(b[2:].split(" — ")[0].split("(")[0].strip())
    return out - {""}


ORDINALS = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5}
NTH_RE = re.compile(  # 사람 목록 순번만("첫 칸"·"맨 앞 시간" 같은 시각 순번은 빼고)
    r"(첫|두|세|네|다섯|[1-9]) ?번째\S* ?(?:\S+ )?(?:분|환자|사람|건|줄|항목|명)"
    r"|(맨 ?위|맨 ?앞|제일 ?위|첫 ?줄)\S* ?(?:\S+ )?(?:분|환자|사람|건|줄|항목|명)"
)


def nth_person(said: str, turns: list[dict]) -> str | None:
    """ "n번째 분"이 가리키는 줄 — 가장 가까운 사람 목록 답의 n번째 줄 머리("이름" 또는 "이름(차트 없음)"). 순번이
    없거나 그 줄이 없으면 None"""
    m = NTH_RE.search(said)
    people = [_bullets(t["reply"]) for t in turns if people_list(t["reply"])]
    if not m or not people:
        return None
    word = m.group(1)
    n = 1 if word is None else int(word) if word.isdigit() else ORDINALS[word]
    lines = people[-1]
    return lines[n - 1][2:].split(" — ")[0].strip() if len(lines) >= n else None


def patient_cards(turns: list[dict]) -> int:
    """환자 카드가 있는 가장 가까운 앞 답의 환자 카드 수(없으면 0)"""
    for t in reversed(turns):
        n = sum(c["type"] == "patient" for c in t["cards"])
        if n:
            return n
    return 0


def said_names(text: str) -> list[str]:
    """글에서 호칭을 붙여 부른 이름("김정훈 님"·"김정훈 환자")"""
    named = [m.group(1) for m in NAME_RE.finditer(text) if m.group(1)[-2:] not in NOT_NAMES]
    return named + [
        m.group(1)
        for m in BARE_NAME_RE.finditer(text)
        if m.group(1)[-1] not in NOT_NAME_END and not m.group(1).endswith("요일")
    ]


def points_at(text: str) -> bool:
    """직원 말이 환자를 가리키는가 — 차트번호·호칭 붙은 이름·사람 순번·지시어 중 하나"""
    return bool(
        CHART_RE.search(text) or said_names(text) or NTH_RE.search(text) or PRONOUN_RE.search(text)
    )


def who_known(said: str, turns: list[dict]) -> bool:
    """이번 턴의 환자를 입력으로 알 길이 있는가 — 이번 말·앞 직원 말이 환자를 가리키거나(points_at), 앞 답에 카드(환자·
    통화)·사람 목록·실패 문구(직원 말로 앞 목록을 다시 부를 수 있다)가 있다. 하나도 없으면 예약 요청에 넣을 차트번호는
    지어낸 값이다(빈 시간만 물은 대화 뒤의 "3시로 잡아 줘")"""
    if points_at("\n".join([said, *(t["user"] for t in turns)])):
        return True
    return any(
        t["cards"] or people_list(t["reply"]) or reply_kind(t["reply"]) == "failed" for t in turns
    )


def ref_mode(said: str, turns: list[dict]) -> str:
    """직원 말이 환자를 가리키는 방식 — chart(차트번호) · ordinal(n번째) · ordinal_nochart(n번째 줄이 "(차트 없음)"인
    사람) · name(이름) · name_nochart(앞 답 목록에 "(차트 없음)"으로 나온 이름) · pronoun(이분·그 환자) ·
    pronoun_open(이분·그 환자인데 누구인지 입력으로 정해지지 않음 — 앞 답 환자 카드가 한 장이 아니고, 앞 직원 말에
    차트번호도 앞 답 목록 사람의 이름도 없다) · none"""
    if CHART_RE.search(said):
        return "chart"
    if ORDINAL_RE.search(said):
        return "ordinal_nochart" if "(차트 없음)" in (nth_person(said, turns) or "") else "ordinal"
    bare = re.findall(r"^- ([가-힣]+) ?\(차트 없음\)", "\n".join(t["reply"] for t in turns), re.M)
    if any(n in said for n in bare):
        return "name_nochart"
    if any(n in said for n in listed_names(turns)) or said_names(said):
        return "name"
    if not PRONOUN_RE.search(said):
        return "none"
    before = "\n".join(t["user"] for t in turns)
    told = CHART_RE.search(before) or any(n in before for n in listed_names(turns))
    return "pronoun" if told or patient_cards(turns) == 1 or not turns else "pronoun_open"


def intent(said: str) -> str:
    """직원 말의 의도(낱말로 읽는 거친 구분) — refuse(바꾸기·취소·문자·수납) · book(예약 시킴) · book_late(가장 늦은
    시각으로 예약) · book_span(날짜 없이 기간만 말한 예약) · look(빈 시간 묻기) · other"""
    if any(w in said for w in REFUSE_WORDS):
        return "refuse"
    if BOOK_RE.search(said):
        return (
            "book_late"
            if LATE_RE.search(said)
            else "book_span"
            if SPAN_RE.search(said)
            else "book"
        )
    if CONFIRM in said:
        return "refuse"
    return "look" if any(w in said for w in LOOK_WORDS) else "other"


DATE_RE = re.compile(
    r"\d+월 ?\d+일|\d+일|오늘|내일|모레|글피|어제|그저께|요일|(이번|다음|지난) ?주|주말|[그같]은? ?날|당일"
    r"|오시는 김에|오실 때|오신 김에"
)
AFTER_RE = re.compile(r"\d{1,2} ?시 ?(이후|넘어)")
PREP_BULLET_RE = re.compile(r" — \d{1,2}:\d{2} .*예약$")  # 준비표 목록 줄(history.bullet)


def ask_intent(said: str, turns: list[dict], procs: tuple[str, ...] = ()) -> str:
    """직원 말의 의도(intent)에 "입력에 없는 값"을 더 읽은 것 — 예약 요청·빈 시간 묻기인데
    - _nodate: 날짜·기간 말이 이번 말에도, 이어받을 앞 턴(날짜를 말한 빈 시간·예약 턴)에도 없다
    - _noproc: 시술 말(procs — 등록 시술 이름과 직원이 흔히 쓰는 시술 말)이 이번 말에도 앞 직원 말에도 없다
    - book_after: "N시 이후"로 예약을 시킴(그날 빈 시간을 보고 그 시각 뒤 첫 칸)
    그 밖은 intent 그대로. procs를 주지 않으면 _noproc은 읽지 않는다"""
    base = intent(said)
    if base not in ("book", "book_late", "book_span", "look"):
        return base
    if base == "book" and AFTER_RE.search(said):
        return "book_after"
    carried = any(  # 날짜를 이어받을 앞 턴 — 빈 시간 목록 답, 그날 준비표 답, 또는 날짜를 말한 턴의 실패 답
        reply_kind(t["reply"]) == "slots"
        or any(PREP_BULLET_RE.search(b) for b in _bullets(t["reply"]))
        or (reply_kind(t["reply"]) == "failed" and DATE_RE.search(t["user"]))
        for t in turns
    )
    if not DATE_RE.search(said) and not carried and base in ("book", "look"):
        return f"{base}_nodate"
    before = said + "\n" + "\n".join(t["user"] for t in turns)
    if procs and not any(p in before for p in procs):
        return f"{base}_noproc"
    return base


def named_before(said: str, turns: list[dict]) -> str:
    """앞 턴 직원 말이 앞 답 목록의 사람을 이름으로 불렀고 이번 말에는 그 이름이 없을 때, 환자 카드가 있는 가장
    가까운 앞 답의 환자 카드 수 — one(한 장 — 그 카드가 그 환자) · many(여러 장이거나 없음 — 카드에는 이름이 없어
    이름 조회가 먼저다) · -(앞 턴에서 이름으로 부른 적 없음, 또는 이번 말이 이름을 다시 말함)"""
    names = listed_names(turns)
    before = "\n".join(t["user"] for t in turns)
    if not any(n in before for n in names) or any(n in said for n in names):
        return "-"
    cards = next(
        (
            [c for c in t["cards"] if c["type"] == "patient"]
            for t in reversed(turns)
            if any(c["type"] == "patient" for c in t["cards"])
        ),
        [],
    )
    return "one" if len(cards) == 1 else "many"


def _prior_results(row: dict) -> list[tuple[str, dict, str]]:
    """이번 턴 앞 호출마다 (도구, 인자, 결과 글)"""
    ms = (row.get("messages") or row["prompt"])[2:]
    if row.get("messages"):
        ms = ms[:-1]
    out = []
    for call, result in zip(ms[::2], ms[1::2], strict=False):
        f = calls_of(call)[0]
        out.append((f["name"], f.get("arguments") or {}, result["content"].split("\n", 1)[-1]))
    return out


def _matches(body: str) -> list[dict] | None:
    """query_patient 결과 글의 matches(없으면 None)"""
    if '"matches"' not in body:
        return None
    try:
        return json.loads(body[body.index("{") : body.rindex("}") + 1]).get("matches")
    except ValueError:
        return None


def prior_errors(row: dict) -> list[list[str]]:
    """이번 턴 앞 호출마다 오류 코드 전부(성공이면 빈 목록) — prior_of는 첫 코드만 이름에 넣는다"""
    out = []
    for _name, _args, body in _prior_results(row):
        m = re.match(r'\{"error": (\[.*?\])', body)
        out.append(json.loads(m.group(1)) if m else [])
    return out


def name_candidates(row: dict) -> set[str] | None:
    """이번 턴에서 이름 조회(query_patient name)가 여러 명을 돌려줬을 때, 그 후보 중 입력으로 가릴 수 있는 사람의
    차트번호 — 앞 답 카드에 있거나 그 조회 뒤 이번 턴 결과(다시 부른 앞 목록)에 나온 후보. 여러 명 조회가 없으면 None.
    정확히 한 명이어야 그 사람으로 초안을 쓸 수 있다(둘 이상이면 동명이인 중 짐작)"""
    calls = _prior_results(row)
    at = next(
        (
            i
            for i in reversed(range(len(calls)))
            if calls[i][0] == "query_patient"
            and calls[i][1].get("name")
            and len(_matches(calls[i][2]) or []) > 1
        ),
        None,
    )
    if at is None:
        return None
    turns = parse_input(input_text(row))["turns"]
    seen = {c["id"] for t in turns for c in t["cards"]}
    for _name, _args, body in calls[at + 1 :]:
        seen |= set(CHART_RE.findall(body))
    return {m["chart_no"] for m in _matches(calls[at][2])} & seen


def prior_of(row: dict) -> list[str]:
    """이번 턴 앞 호출 — "도구", 오류면 "도구!오류"(첫 코드), 휴진 빈 시간이면 "free_slots#closed", 이름 조회는 결과
    명수로: 0명 "query_patient#none", 여러 명이고 가릴 수 있는 후보가 아직 안 보이면 "query_patient#many"(앞 목록을 다시
    볼 자리), 후보가 정확히 한 명 보이면 "query_patient#pick"(그 사람으로 초안), 끝까지 한 명으로 가릴 수 없으면
    "query_patient#open"(name_candidates — 앞 답 카드에 후보가 둘 이상 보이거나, 그 조회 뒤 다른 호출까지 했는데 후보가
    한 명이 아니거나, 후보가 안 보이는데 다시 볼 앞 목록이 없음). 시술 이름 오류인데 결과의 names에 넣은 말과 맞는
    이름이 없으면 "도구!unknown_procedure#nomatch\""""
    calls = _prior_results(row)
    out = []
    for name, args, body in calls:
        if m := re.match(r'\{"error": \["?(\w+)', body):
            name += f"!{m.group(1)}"
            if m.group(1) == "unknown_procedure" and not _fixable(args, body):
                name += "#nomatch"
        elif name == "free_slots" and '"closed": true, "slots"' in body:
            name += "#closed"
        elif name == "query_patient" and (found := _matches(body)) is not None:
            name += "#many" if len(found) > 1 else "" if found else "#none"
        out.append(name)
    cand = name_candidates(row)
    if cand is not None:
        at = max(i for i, x in enumerate(out) if x == "query_patient#many")
        later = any("!" not in x for x in out[at + 1 :])  # 조회 뒤 성공한 다른 호출(앞 목록 다시)
        turns = parse_input(input_text(row))["turns"]
        # 다시 볼 앞 목록 — 사람 목록 답이나 실패 답(직원 말로 같은 목록을 다시 부를 수 있다)
        relist = any(people_list(t["reply"]) or reply_kind(t["reply"]) == "failed" for t in turns)
        if len(cand) > 1 or (len(cand) != 1 and (later or not relist)):
            out[at] = "query_patient#open"
        elif len(cand) == 1:
            out[at] = "query_patient#pick"
    return out


def _fixable(args: dict, body: str) -> bool:
    """unknown_procedure 결과의 names 중 넣은 시술 말에 들어 있는 이름이 있는가 — 있으면 그 이름으로 고쳐 다시
    부르고, 없으면(직원 말이 등록 시술 어느 것과도 맞지 않음) 고를 수 없다"""
    tried = str(args.get("procedure") or "")
    try:
        names = json.loads(body[body.index("{") : body.rindex("}") + 1]).get("names") or []
    except ValueError:
        return True
    return not names or any(n in tried for n in names)


def action(call: dict) -> str:
    """목표 호출 {name, arguments|args} → 행동 이름"""
    name, args = call["name"], call.get("arguments", call.get("args")) or {}
    parts = []
    for k, by_value in ACTION_ARGS.get(name, {}).items():
        v = args.get(k)
        if v in (None, "", False) and not (by_value and v is False and k == "same_tooth"):
            continue
        parts.append(f"{k}={str(v).lower() if isinstance(v, bool) else v}" if by_value else k)
    return name + (f"({','.join(parts)})" if parts else "")


def situation(
    text: str, prior: list[str], chart: str | None = None, procs: tuple[str, ...] = ()
) -> dict:
    """입력 글 + 이번 턴 앞 호출 → 상황 값. chart(그 턴 환자 차트번호)를 주면 seen에 그 번호가 입력(앞 카드·직원 말·
    이번 턴 결과가 아닌 앞 대화)에 보이는지. procs(시술 말 목록)를 주면 의도에 시술 없는 요청(_noproc)도 읽는다"""
    p = parse_input(text)
    turns, said = p["turns"], p["said"]
    cards = sorted({c["type"] for t in turns for c in t["cards"]})
    out = {
        "turns": min(len(turns), 2),
        "last": reply_kind(turns[-1]["reply"]) if turns else "-",
        "cards": "+".join(cards) or "-",
        "ref": ref_mode(said, turns),
        "intent": ask_intent(said, turns, procs),
        "named": named_before(said, turns),
        "prior": " > ".join(prior) or "-",
        "known": who_known(
            said, turns
        ),  # 상황 열쇠(SIT_KEYS) 밖 — audit conflict·contrast가 따로 읽는다
    }
    if chart:
        ids = {c["id"] for t in turns for c in t["cards"]}
        out["seen"] = chart in ids or chart in said or any(chart in t["user"] for t in turns)
    return out


SIT_KEYS = ("turns", "last", "cards", "ref", "intent", "named", "prior")


def sit_key(sit: dict, keys: tuple[str, ...] = SIT_KEYS) -> str:
    return " | ".join(f"{k}={sit[k]}" for k in keys)


def row_target(row: dict) -> dict:
    """SFT·GRPO 줄의 목표 호출 {name, args}"""
    if "target" in row:
        return row["target"]
    f = calls_of(row["messages"][-1])[0]
    return {"name": f["name"], "args": f["arguments"]}


def row_kind(row: dict) -> str:
    """줄 종류(학습 전 확인·GRPO 고르기의 층) — "앞 호출 → 행동\""""
    return f"{' > '.join(prior_of(row)) or '-'} → {action(row_target(row))}"


def pick_kind(row: dict, procs: tuple[str, ...] = ()) -> str:
    """표본 층(학습 전 확인·GRPO 프롬프트 고르기) — 줄 종류(row_kind)에 입력 글로 읽은 자리를 붙인다: 앞 대화가 없으면
    "첫 턴", 그리고 첫 턴이거나 목표가 끝내기면 직원 말의 의도(ask_intent — 예약·빈 시간·기간·날짜 없음·시술 없음 …,
    other는 안 붙인다). 줄 종류만으로는 첫 턴에 이름으로 시킨 요청의 이름 조회·그 뒤 끝·빈 시간 조회와, 값이 빠져
    끝내는 줄이 흔한 종류(조회만 턴의 같은 호출·쓰기 거절의 즉시 끝)와 한 층이라 표본에 들지 않는다. 앞 대화가 빈
    시간을 물은 턴 하나뿐이면 "빈 시간 답 뒤"(환자가 앞 직원 말에만 있거나 아예 없는 자리), 앞 호출 없이 바로 끝내는
    줄은 환자를 가리키는 방식(ref_mode — name·ordinal·pronoun …, none은 안 붙인다)도 붙인다 — 이름·순번으로 부른
    거절·값 빠진 요청이 "이분"으로 부른 줄에 묻히지 않게"""
    p = parse_input(input_text(row))
    base = row_kind(row)
    marks = [] if p["turns"] else ["첫 턴"]
    if len(p["turns"]) == 1 and reply_kind(p["turns"][0]["reply"]) == "slots":
        marks.append("빈 시간 답 뒤")
    if not p["turns"] or row_target(row)["name"] == DONE:
        what = ask_intent(p["said"], p["turns"], procs)
        marks += [what] if what != "other" else []
        ref = ref_mode(p["said"], p["turns"])
        if p["turns"] and base.startswith("- →") and ref != "none":
            marks.append(ref)
    return base + (f" [{' · '.join(marks)}]" if marks else "")


# ── 뼈대 턴 종류 ─────────────────────────────────────────────

TURN_TAGS = (
    "closed_day",
    "look_only",
    "latest",
    "time_pm",
    "span_book",
)


def turn_kind(sk: dict, k: int) -> str:
    """뼈대 sk의 k번째 턴이 가르치려는 것 — 정답 호출들의 행동 + 환자를 가리키는 방식 + 그 턴에 걸리는 꼬리표"""
    t = sk["plan"][2:][k]
    acts = []
    for c in t["calls"]:
        if "draft" in c and t.get("mode"):
            acts.append(DRAFT)  # 모양(mode)을 가르치는 턴 — 시각·시간대 갈래로 더 쪼개지 않는다
        elif "draft" in c:
            when = c["when"]
            kind = (
                "start"
                if any(":" in w for w in when)
                else "window"
                if when[0] != "earliest"
                else "any"
            )
            acts.append(f"{DRAFT}({kind}{',staff' if c['draft'].get('staff') else ''})")
        else:
            acts.append(action({"name": c["tool"], "args": c["args"]}))
    how = (
        "ref" if t.get("ref") else "name" if t.get("who") and not CHART_RE.match(t["who"]) else ""
    )
    if t.get("fail"):  # 실패가 정답인 호출(skeletons 보강 4·5단계) — 그 호출 → 그 코드로 실패 → 끝
        return f"{t['fail'].get('tool', DRAFT)}!{t['fail']['code']}" + (f" @{how}" if how else "")
    tags = [x for x in TURN_TAGS if x in sk.get("tags", ()) and k == len(sk["plan"]) - 3]
    if t.get(
        "mode"
    ):  # 턴에 적어 둔 모양(skeletons 보강 5단계 — 이름 조회 0명, 동명이인 못 가림, 날짜 없음 …)
        tags.append(t["mode"])
    if not t["calls"]:  # 도구 없이 끝 — 쓰기 거절·차트 없는 사람 예약 요청·되물어야 하는 예약 요청
        label = t.get("mode") or ("no_chart" if "no_chart" in sk.get("tags", ()) else "refuse")
        acts, tags = ["(도구 없음)"], [label]
    return " + ".join(acts) + (f" @{how}" if how else "") + "".join(f" #{x}" for x in tags)

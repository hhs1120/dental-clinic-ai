"""AI 비서 에이전트 (AI 비서 설계 §4.1·§6·§7.1). 대화 1턴 = 실행 1개(ax_agent_runs, target = "대화 id:턴 번호").
한 턴은 도구 단계(하네스 실행, 끝내는 도구 done_tools) → ③ 위임(ask_records에 남긴 질문마다 chat.chat) → 답 단계
(게이트웨이 1회, 구조화 출력 {text, cards, cited_ids}, 같은 실행에 ref로 묶음)다. 두 단계의 별칭을 따로 받는다
(TOOL_ALIAS·REPLY_ALIAS — 다음 묶음에서 도구 단계만 로컬 모델로). 답의 숫자·인용이 이번 턴 도구 결과·입력 밖이면
이유를 붙여 답 단계를 한 번 다시 부르고, 또 어긋나면 고정 문구로 끝낸다(③과 같은 규칙). 이번 턴에 성공한 초안이
없는데 답이 초안·예약을 만든 것처럼 쓰거나(DRAFT_CLAIM_RE), 초안이 있어도 예약을 확정·승인한 것처럼 쓰면
(CONFIRM_CLAIM_RE) 같은 방식으로 다시 부른다. 카드는 이번 턴 결과에 나온
대상만 남기고 내용은 코드가 채우며, 성공한 초안 카드는 답이 빠뜨려도·답 단계가 실패해도 코드가 붙인다.
대화·메시지(그 턴의 도구 호출 포함)는 ax_assistant_* 에 저장한다(§6). 도구 단계 별칭이 FALLBACK_ALIAS가 아니면(로컬
모델) 실행 실패·도구 오류·같은 호출 반복·초안 고쳐 부르기 오류 여러 번·이름 조회 후보가 많을 때 그 턴의 도구 단계만
FALLBACK_ALIAS로 다시 돈다(§7.1, 초안이 성공했으면 안 함). 초안이 고쳐 부를 수 없는 오류(휴진·빈 시각 등)를 돌려주면
별칭과 무관하게 코드가 그 호출 뒤 도구 단계를 끝낸다(튜닝 설계 §6.3).
로컬 도구 단계 입력만 기준일 아래 날짜 표(date_table, 튜닝 설계 §6.4)를 더 받는다 — 폴백·A 입력은 그대로.
초안은 부르기 전에 근거를 본다(backend/assistant_ground.py, 튜닝 설계 §6.3) — 차트번호가 입력 글·앞 대화 카드가
가리키는 환자·이번 턴 앞 조회 결과 어디에도 없으면 훅이 막고 그 자리에서 도구 단계를 끝낸다(stop_rules, 로컬이면
tool_error로 폴백). 시각(start)이 입력 글의 시각에도 이번 턴 free_slots 칸에도 없으면 start를 빼고(window가 없으면
버린 시각의 오전·오후를 넣어) 부르고 결과에 start_dropped를 남긴다."""

import json
import re
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta

from backend import assistant_ground, assistant_tools, calls, chat, documents, prompts
from backend.assistant_tools import assistant_tools as make_tools
from backend.emr import _hours
from backend.harness.hooks import Rule
from backend.harness.loop import TRUST_NOTICE, AgentSpec, Runner, external
from backend.harness.store import RunStore
from backend.harness.tools import Tool, ToolRegistry
from backend.search_cards import card
from backend.verify import allowed_numbers, numbers_ok
from shared.clinic import Clinic
from shared.llm import BudgetExceeded

AGENT, TASK, REPLY_TASK = "assistant", "assistant", "assistant_reply"
FALLBACK_ALIAS = "chat"  # 로컬 도구 단계가 어긋나면 그 턴을 다시 도는 별칭(§7.1)
TOOL_ALIAS = "chat"  # 도구 단계 — 다음 묶음에서 로컬 모델 자리(§7.1)
REPLY_ALIAS = "chat"  # 답 단계
PROMPT_VERSION = "v5"
REPLY_VERSION = "v3"
MAX_TOOL_CALLS = (
    chat.CHAT_MAX_TOOL_CALLS
)  # 턴당 도구 호출(done_tools 포함) — ③ 값, dev 실측은 AI 실험 기록 §39
MAX_USD = chat.CHAT_MAX_USD
FAILED_TEXT = "확인된 결과로 답하지 못했습니다"
WEEKDAYS = "월화수목금토일"
# 도구 단계 입력에 날짜 표를 늘 붙인다 — 보통은 로컬 도구 단계(TOOL_ALIAS가 FALLBACK_ALIAS 아님)만 받는다. 학습 예 잡기
# (튜닝 설계 §5.2 capture)는 대본 게이트웨이로 기본 별칭을 쓰므로 이걸 켜 로컬 입력과 같게 잡는다
DATE_TABLE = False
TABLE_MONTHS = (10, 1)  # 날짜 표의 달 → 연도 범위: 기준일 달 앞 10달 ~ 뒤 1달
DONE, ASK, DRAFT = "done_tools", "ask_records", "draft_appointment"
# 초안 오류 중 고쳐 한 번 더 부르는 코드(지침 v5 — 시술 이름·차트번호·통화 번호를 잘못 넣은 것, backend/assistant_tools
# _draft). 이 밖의 초안 오류(휴진·빈 시각·지난 날짜·담당·모호한 시술·create_draft 검사 코드)는 다른 날·담당을 찾지
# 않으므로 코드가 그 호출 뒤 도구 단계를 끝낸다(DRAFT_STOP, 튜닝 설계 §6.3)
DRAFT_RETRY_CODES = frozenset({"unknown_procedure", "unknown_patient", "unknown_call"})
DRAFT_STOP = "draft_error"  # 위 오류로 끝낸 도구 단계의 종료 사유
FALLBACK_DRAFT_RETRIES = 2  # 이번 턴 초안의 고쳐 부르는 오류가 이 수 이상이면 폴백(§6.3)
FALLBACK_PATIENTS = 5  # 이번 턴 이름 조회(query_patient) 후보가 이 수 이상이면 폴백(§6.3)
TITLE_LEN = 40  # 대화 제목 = 첫 말 앞부분(LLM 없음, §6)
SUMMARY_LEN = 300  # 메시지에 남기는 도구 결과 요약 글자 수(§5.3 "재생성 때" 학습 재료)
CARD_TYPES = ("patient", "call", "draft", "claim", "recon_day", "source")
# 결과 안 이 키의 값이 그 종류 카드의 대상 id
ID_KEYS = {
    "chart_no": "patient",
    "call_uid": "call",
    "source_call_uid": "call",
    "claim_id": "claim",
}
CITE, NUMBER = "assistant.cite_outside", "assistant.number_unverified"
DRAFT_CLAIM = "assistant.draft_unbacked"
FAILED_STATUS = {CITE: "cite_failed", NUMBER: "number_failed", DRAFT_CLAIM: "draft_failed"}
_KEEP = r"\s*(두었|뒀|놓았|놨|드렸)"  # "잡아 두었습니다"·"넣어 드렸습니다"처럼 붙는 보조 동사
# 초안·예약을 만든(잡은·넣은·생긴) 것처럼 쓴 말 — 이번 턴에 성공한 draft_appointment가 없는데 이 말이 있으면 어긋남.
# "예약을 원했습니다"·"초안을 만들까요?"·"예약이 잡혀 있어요"·"예약을 하셨습니다"처럼 일을 끝냈다는 말이 아니면
# 걸리지 않게 끝난 동작 어미(능동·피동)만 본다
DRAFT_CLAIM_RE = re.compile(
    r"(초안|예약)\s*(을|를|도|이|가)?\s*("
    rf"(만들|잡|넣|등록해|생성해|작성해)(었|았){_KEEP}?|(만들어|잡아|넣어|등록해|생성해|작성해){_KEEP}"
    r"|생성했|작성했|등록했|했습니다|했어요|해\s*(두었|뒀|드렸)"
    r"|만들어졌|잡혔|(생성|작성|등록)?(되었|됐)(습|어))"
)
# 예약을 확정·승인(완료)한 것처럼 쓴 말 — 비서에는 승인 도구가 없어(승인은 직원이 초안 카드에서, §5.2) 초안을 만든
# 턴에도 언제나 어긋남. "승인하시면 확정됩니다"·"확정되어 있습니다"처럼 끝나지 않은 말은 걸리지 않는다
CONFIRM_CLAIM_RE = re.compile(
    rf"(확정|승인)(했|해{_KEEP})"
    r"|(예약|초안)\s*(을|를|이|가|도|은|는)?\s*(확정|승인|완료)\s*(처리)?\s*(되었|됐)"
)
# 다른 사람이 한 일임을 밝힌 말 — 통화에서 있었던 일("통화에서 12월 11일로 확정했습니다")이나 환자·직원이 한 일은
# 비서가 예약을 만들었다·확정했다는 말이 아니다. 위 두 검사는 문장마다 보고, 주장 앞에 이 말이 있으면 뺀다 — 단
# 사람 주어와 주장 사이에 절이 끊기면("김철수 님이 원하신 대로 … 잡았습니다", "원장이 담당하도록 … 확정했습니다")
# 주장의 주어는 비서라 빼지 않는다(CLAUSE_RE)
OTHER_ACTOR_RE = re.compile(
    r"(통화|전화)\s*(에서|중에?|때)|(환자|보호자|직원|원장)\s*(님)?\s*(이|가|께서)|님\s*(이|께서)\s"
)
CLAUSE_RE = re.compile(r"대로|도록|위해|면서|는데|해서|하여|하시|원하신|,")
SENTENCE_RE = re.compile(r"[^.!?\n]+")
EVIDENCE_SKIP = (*chat.EVIDENCE_SKIP, "question")  # 모델이 쓴 자유 글은 숫자 근거가 아니다
RETRY_REASON = {
    CITE: "cited_ids가 이번 턴 기록 검색·차트 조회 결과 밖임.",
    NUMBER: "답의 숫자가 이번 턴 도구 결과·입력에 없음.",
    DRAFT_CLAIM: "이번 턴에 만든 예약 초안이 없는데 답이 초안·예약을 만든 것처럼 썼거나, 예약을 확정·승인한"
    " 것처럼 씀. 지난 예약·이미 있는 예약은 그대로 설명해도 되지만, 이번 턴 결과에 초안 카드가 없으면 무엇도 새로"
    " 만들었다·잡았다고 쓰지 않는다. 확정·승인은 직원이 초안 카드에서 하므로 했다고 쓰지 않는다. 통화에서 있었던"
    ' 일은 "통화에서 ~했습니다"처럼 통화 내용임을 밝혀 쓴다.',
}
RETRY_HINT = " 이번 턴 결과에 있는 사실·숫자만 그대로 써서 다시 답한다."
REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": list(CARD_TYPES)},
                    "id": {"type": "string"},
                },
                "required": ["type", "id"],
                "additionalProperties": False,
            },
        },
        "cited_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "cards", "cited_ids"],
    "additionalProperties": False,
}


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def _with_event(tool: Tool, on_event) -> Tool:
    def run(ctx, args):
        on_event({"type": "step", "tool": tool.name, "args": args})
        return tool.fn(ctx, args)

    return replace(tool, fn=run)


def _draft_codes(result) -> list:
    return result["error"] if isinstance(result, dict) and "error" in result else []


def _draft_stop(result) -> str | None:
    """초안 결과가 고쳐 부르는 코드 밖의 오류면 도구 단계를 끝낸다 — A·로컬 모두(튜닝 설계 §6.3)"""
    return DRAFT_STOP if set(_draft_codes(result)) - DRAFT_RETRY_CODES else None


def _seen(ctx) -> tuple[str, list[dict]]:
    """이 실행의 도구 단계가 지금까지 본 것 — (입력 글, 앞 도구 단계)"""
    steps = ctx.store.steps(ctx.run_id)
    return steps[0]["result"], [s for s in steps if s["kind"] == "tool"]


def _ground_start(tool: Tool) -> Tool:
    """근거 없는 start는 버리고 부른다 — window가 없으면 버린 시각의 오전·오후를 넣는다(오후 요청이 그날 아침
    초안이 되지 않게). 결과에 start_dropped(답 단계가 인자와 잡힌 시각의 차이를 읽는다), 단계 args는 모델이 낸 그대로"""

    def run(ctx, args):
        start = args.get("start")
        if not start or assistant_ground.start_grounded(start, *_seen(ctx)):
            return tool.fn(ctx, args)
        half = "오전" if assistant_tools._in_window(ctx.store.conn, start, "오전") else "오후"
        got = tool.fn(ctx, {**args, "start": None, "window": args.get("window") or half})
        return {**got, "start_dropped": start} if isinstance(got, dict) else got

    return replace(tool, fn=run)


def registry(
    clinic: Clinic, searcher, ctx_turn: dict, on_event=None
) -> tuple[ToolRegistry, tuple]:
    reg = ToolRegistry()
    tools = make_tools(clinic, searcher, ctx_turn)
    for t in tools:
        if t.name == DRAFT:
            t = _ground_start(replace(t, ends_on=_draft_stop))
        reg.register(_with_event(t, on_event) if on_event and t.name != DONE else t)
    return reg, tuple(t.name for t in tools)


def spec(names: tuple) -> AgentSpec:
    return AgentSpec(
        name=AGENT,
        alias=TOOL_ALIAS,
        task=TASK,
        prompt_version=PROMPT_VERSION,
        system=lambda v: prompts.load(TASK, v)["system"],
        tools=names,
        max_tool_calls=MAX_TOOL_CALLS,
        max_usd=MAX_USD,
        end_tools=(DONE,),  # 글로 끝나면 한 번 되돌린다
        # 근거 없는 차트번호로 막히면 그 자리에서 끝낸다 — 모델에 돌려주면 다른 차트로 다시 짐작한다
        stop_rules=(assistant_ground.CHART_RULE,),
    )


def card_charts(conn: sqlite3.Connection, history: list[dict]) -> set:
    """앞 대화 카드가 가리키는 환자 — 환자 카드는 그 id, 통화·초안·청구 카드는 그 대상의 차트번호"""
    out = set()
    for m in history:
        for c in m["cards"]:
            if c["type"] == "patient":
                out.add(c["id"])
            elif c["type"] in ("call", "draft", "claim"):
                detail = card_detail(conn, c["type"], c["id"])
                if detail and detail.get("chart_no"):
                    out.add(detail["chart_no"])
    return out


def rules(conn: sqlite3.Connection, history: list[dict]) -> tuple[Rule, ...]:
    """도구 단계 훅 — 초안의 차트번호 근거(assistant_ground.chart_block). 카드 차트는 한 번 풀어 둔다"""
    cards = card_charts(conn, history)

    def chart(ctx, name, args):
        if name != DRAFT:
            return None
        text, prior = _seen(ctx)
        return assistant_ground.chart_block(args["chart_no"], text, cards, prior)

    return (Rule(assistant_ground.CHART_RULE, before=chart),)


def card_detail(conn: sqlite3.Connection, type_: str, id_: str, clinic: Clinic | None = None):
    """카드 내용(코드가 채움) — 대상이 없으면 None. recon_day만 clinic이 필요하다. 초안의 source_call_pool은 근거
    통화가 판정 풀이면 1 — 판정 풀 통화는 통화 화면에 없어 화면이 링크를 걸지 않는다(AI 비서 설계 §8)"""
    if type_ == "patient":
        r = conn.execute(
            "SELECT chart_no, name, birth_date FROM source.emr_patients WHERE chart_no = ?", (id_,)
        ).fetchone()
        return dict(r) if r else None
    if type_ == "call":
        rows = calls._rows(conn, "calls.call_uid = :u", {"u": id_})
        if not rows:
            return None
        c = calls._card(rows[0], {})
        return {
            k: c[k]
            for k in ("call_uid", "at", "direction", "name", "chart_no", "purpose", "summary")
        }
    if type_ == "draft":
        r = (
            id_.isdigit()
            and conn.execute(
                "SELECT w.id, w.scheduled_at, w.duration_min, w.type, w.chair_no, w.status, w.reason,"
                " w.source_call_uid, COALESCE(c.in_eval_pool, 0) AS source_call_pool,"
                " w.decided_by, w.decided_at, p.chart_no, p.name, s.name AS staff,"
                " s.role AS staff_role, r.name AS procedure FROM ax_emr_writes w"
                " JOIN source.emr_patients p ON p.id = w.patient_id"
                " JOIN source.emr_staff s ON s.id = w.staff_id"
                " LEFT JOIN source.emr_procedures r ON r.code = w.procedure_code"
                " LEFT JOIN source.ax_calls c ON c.call_uid = w.source_call_uid WHERE w.id = ?",
                (int(id_),),
            ).fetchone()
        )
        return dict(r) if r else None
    if type_ == "claim":
        r = (
            id_.isdigit()
            and conn.execute(
                "SELECT c.id AS claim_id, c.chart_no, p.name, c.service_date, r.name AS procedure_name,"
                " c.claim_amount, c.status, c.paid_amount, c.adjust_note FROM source.emr_claims c"
                " JOIN source.emr_patients p ON p.id = c.patient_id"
                " JOIN source.emr_procedures r ON r.code = c.procedure_code WHERE c.id = ?",
                (int(id_),),
            ).fetchone()
        )
        return dict(r) if r else None
    if type_ == "recon_day":
        got = assistant_tools._recon_days(clinic, conn, {"month": id_[:7]})
        return next((d for d in got.get("days", []) if d["date"] == id_), None)
    if type_ == "source":  # ③ 출처 카드와 같은 모양(api._chat_sources)
        r = conn.execute("SELECT * FROM ax_chunks WHERE id = ?", (id_,)).fetchone()
        return card(conn, dict(r), documents.replacements(conn)) if r else None
    return None


def _history(conn, conversation_id: int) -> list[dict]:
    """앞 메시지 — 역할·글·카드의 {type, id}만(앞 턴 도구 결과는 다시 넣지 않는다, §4.1)"""
    rows = conn.execute(
        "SELECT role, text, cards FROM ax_assistant_messages WHERE conversation_id = ? ORDER BY seq",
        (conversation_id,),
    ).fetchall()
    return [
        {
            "role": r["role"],
            "text": r["text"],
            "cards": [{"type": c["type"], "id": c["id"]} for c in json.loads(r["cards"] or "[]")],
        }
        for r in rows
    ]


def _today_lines(conn, clinic: Clinic) -> list[str]:
    """기준일(요일)과 휴진 요일 — 휴진은 원본 영업시간(emr_clinic.hours_json)에서 읽는다"""
    hours = json.loads(conn.execute("SELECT hours_json FROM emr_clinic").fetchone()[0])
    closed = "·".join(WEEKDAYS[d] for d in sorted(hours["closed_weekdays"]))
    today = clinic.today
    return [f"오늘: {today.isoformat()}({WEEKDAYS[today.weekday()]})", f"휴진 요일: {closed}"]


def date_table(today: date) -> list[str]:
    """도구 단계 날짜 표(튜닝 설계 §6.4) — 작은 로컬 모델은 "이번 주 금요일"·"지난주"·"11월"을 날짜로 셈하다 하루·한 해씩
    틀려 코드가 미리 푼다. 어제·내일·모레, 지지난주(기간), 지난주·이번 주·다음 주·다다음 주·3주 뒤(요일마다), 지난달,
    월만 말한 달의 연도, 월 없이 말한 "N일"의 달(기준일 날부터 말일까지는 이번 달, 그 앞 날은 다음 달)"""
    mon = today - timedelta(today.weekday())

    def week(start: date) -> str:
        return " · ".join(f"{WEEKDAYS[i]} {(start + timedelta(i)).isoformat()}" for i in range(7))

    def month(k: int) -> date:
        n = today.year * 12 + today.month - 1 + k
        return date(n // 12, n % 12 + 1, 1)

    before, after = TABLE_MONTHS
    months = [month(k) for k in range(-before, after + 1)]
    day = {k: (today + timedelta(k)).isoformat() for k in (-1, 1, 2)}
    return [
        "날짜 표:",
        f"어제 {day[-1]} · 내일 {day[1]} · 모레 {day[2]}",
        f"지지난주 {(mon - timedelta(14)).isoformat()} ~ {(mon - timedelta(8)).isoformat()}",
        f"지난주 {week(mon - timedelta(7))}",
        f"이번 주 {week(mon)}",
        f"다음 주 {week(mon + timedelta(7))}",
        f"다다음 주 {week(mon + timedelta(14))}",
        f"3주 뒤 {week(mon + timedelta(21))}",
        f"지난달 {month(-1):%Y-%m}",
        "달(월만 말하면): " + " · ".join(f"{m.month}월 {m:%Y-%m}" for m in months),
        f"월 없이 N일: {today.day}일~말일 {today:%Y-%m}"
        + (f" · 1일~{today.day - 1}일 {month(1):%Y-%m}" if today.day > 1 else ""),
    ]


def _input(history: list[dict], today_lines: list[str], text: str) -> str:
    parts = []
    if history:
        lines = []
        for m in history:
            line = f"{'직원' if m['role'] == 'user' else 'AI 비서'}: {m['text']}"
            if m["cards"]:
                line += f"\n카드: {json.dumps(m['cards'], ensure_ascii=False)}"
            lines.append(line)
        parts.append("앞 대화:\n" + "\n".join(lines))
    return "\n\n".join([*parts, "\n".join(today_lines), f"이번 말: {text}"])


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _tool_log(steps: list[dict]) -> list[dict]:
    return [
        {
            "name": s["tool"],
            "args": s["args"],
            # 성공 = 예외·훅 막힘이 없고 결과가 {error: [...]}가 아님(초안 검사에 걸린 호출도 실패)
            "ok": not s["is_error"]
            and s["hook_status"] == "pass"
            and not (isinstance(s["result"], dict) and "error" in s["result"]),
            "result_summary": _dump(s["result"])[:SUMMARY_LEN],
        }
        for s in steps
        if s["kind"] == "tool"
    ]


CLOSED_TEXT = (
    "{m}월 {d}일은 {why}이라 예약할 수 없습니다. 다른 날짜를 알려 주시면 빈 시간을 찾아 드릴게요."
)
SAT_PM_TEXT = (
    "토요일은 {close}까지 진료라 오후 예약은 할 수 없습니다. 오전이나 다른 날짜를 알려 주세요."
)
CLOSED_ONLY_TOOLS = {"free_slots", "query_patient", DRAFT}  # 휴진 확인 턴에 같이 나올 수 있는 도구
SAT_PM_ERRORS = {
    "no_slot",
    "outside_hours",
}  # 토요일 오후 초안이 마감 때문에 실패한 코드 — 다른 원인은 답 단계가


def _code_reply(conn: sqlite3.Connection, steps: list[dict]) -> str | None:
    """답 단계 대신 코드가 쓰는 답 — 휴진일·공휴일 하루 확인뿐인 턴, 토요일 오후 초안뿐인 턴. 아니면 None"""
    if day := _closed_only(steps):
        return CLOSED_TEXT.format(m=day.month, d=day.day, why=assistant_tools.day_off(conn, day))
    if day := _saturday_afternoon(conn, steps):
        return SAT_PM_TEXT.format(close=_hours(conn, day)["close"])
    return None


def _closed_only(steps: list[dict]) -> date | None:
    """이번 턴이 휴진일 하루 확인뿐이면 그 날 — 하루짜리 free_slots가 모두 closed이고(초안은 closed_day로 실패)
    다른 조회·성공한 초안이 없을 때. 기간 조회·다른 도구가 섞이면 None(답 단계가 쓴다)"""
    ok = _ok_steps(steps)
    if not ok or not _closed_turn_tools(ok):
        return None
    days = set()
    for s in ok:
        r, a = s["result"], s["args"]
        if s["tool"] == "free_slots":
            if a.get("date_to") or not (isinstance(r, dict) and r.get("closed") is True):
                return None
            days.add(a["date"])
        elif s["tool"] == DRAFT:
            if not (isinstance(r, dict) and "closed_day" in r.get("error", [])):
                return None
            days.add(a["date"])
    return date.fromisoformat(days.pop()) if len(days) == 1 else None


def _saturday_afternoon(conn: sqlite3.Connection, steps: list[dict]) -> date | None:
    """이번 턴이 토요일 오후 초안 실패뿐이면 그 날 — 초안이 모두 같은 토요일에 `window` 오후이거나 마감 뒤 시각이고
    실패했을 때(토요일은 점심 전에 마감, `backend.emr._hours`). 그날 하루 free_slots는 같이 나와도 된다"""
    ok = _ok_steps(steps)
    if not any(s["tool"] == DRAFT for s in ok) or not _closed_turn_tools(ok):
        return None
    days = set()
    for s in ok:
        r, a = s["result"], s["args"]
        if s["tool"] == "free_slots" and a.get("date_to"):
            return None
        if s["tool"] == DRAFT:
            day = date.fromisoformat(a["date"])
            late = (
                a["start"] >= _hours(conn, day)["close"]
                if a.get("start")
                else a.get("window") == "오후"
            )
            failed = set(r.get("error", [])) if isinstance(r, dict) else set()
            if day.weekday() != 5 or not late or not failed & SAT_PM_ERRORS:
                return None
        if s["tool"] != "query_patient":
            days.add(a["date"])
    return date.fromisoformat(days.pop()) if len(days) == 1 else None


def _closed_turn_tools(ok: list[dict]) -> bool:
    """코드 답을 낼 수 있는 도구 묶음 — CLOSED_ONLY_TOOLS 밖이 없고, 환자 조회는 이번 턴 초안 대상 확인뿐(다른 질문의
    조회가 섞이면 코드 문장이 그 답을 빠뜨린다)"""
    drafted = {s["args"].get("chart_no") for s in ok if s["tool"] == DRAFT}
    for s in ok:
        if s["tool"] not in CLOSED_ONLY_TOOLS:
            return False
        if s["tool"] == "query_patient":
            r = s["result"] if isinstance(s["result"], dict) else {}
            if not {m.get("chart_no") for m in r.get("matches") or []} & drafted:
                return False
    return True


def _ok_steps(steps: list[dict]) -> list[dict]:
    return [
        s
        for s in steps
        if s["kind"] == "tool"
        and not s["is_error"]
        and s["hook_status"] == "pass"
        and s["tool"] != DONE
    ]


def _walk(value, out: dict) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if k in ID_KEYS and isinstance(v, (str, int)):
                out[ID_KEYS[k]].add(str(v))
            _walk(v, out)
    elif isinstance(value, list):
        for v in value:
            _walk(v, out)


def _targets(ok: list[dict], records: list[dict]) -> dict[str, set]:
    """이번 턴 결과에 나온 카드 대상 id(종류별). source는 ③ 출처와 차트 조회 id — 인용 허용 범위와 같다"""
    out = {t: set() for t in CARD_TYPES}
    for s in ok:
        _walk(s["result"], out)
        if s["tool"] == DRAFT and "error" not in s["result"]:
            out["draft"].add(str(s["result"]["id"]))
            out["patient"].add(s["args"]["chart_no"])
        elif s["tool"] == "recon_days":
            out["recon_day"] |= {d["date"] for d in s["result"].get("days", [])}
        elif s["tool"] == "query_charts":
            out["source"] |= {r["id"] for r in s["result"]["results"]}
    for r in records:
        out["source"] |= {*r["cited_ids"], *r["retrieved_ids"]}
    return out


def _allowed(prompt: str, ok: list[dict], records: list[dict]) -> set[int]:
    sources = [
        prompt
    ] + [  # 실패한 호출·초안의 인자는 근거가 아니다 — 초안 시각은 성공한 결과의 scheduled_at
        _dump({k: v for k, v in s["args"].items() if k not in EVIDENCE_SKIP and v is not None})
        for s in ok
        if s["tool"] != DRAFT and not (isinstance(s["result"], dict) and "error" in s["result"])
    ]
    results = [s["result"] for s in ok] + [r["answer"] for r in records]
    return allowed_numbers(sources, results, True)


def _check(data: dict, nums: set[int], cites: set[str], drafted: bool) -> str | None:
    if not set(data["cited_ids"]) <= cites:
        return CITE
    if not numbers_ok(data["text"], nums):
        return NUMBER
    for s in SENTENCE_RE.findall(data["text"]):
        claims = [CONFIRM_CLAIM_RE.search(s), None if drafted else DRAFT_CLAIM_RE.search(s)]
        if any(m and not _other_actor(s, m.start()) for m in claims):
            return DRAFT_CLAIM
    return None


def _other_actor(sentence: str, at: int) -> bool:
    """주장(at) 앞이 통화 이야기이거나, 사람 주어가 절 끊김 없이 주장까지 이어진다 — 비서가 한 일이 아니다"""
    before = sentence[:at]
    m = None
    for m in OTHER_ACTOR_RE.finditer(before):
        if m.group(1):  # 통화·전화에서 — 통화에서 있었던 일
            return True
    return m is not None and not CLAUSE_RE.search(before[m.end() :])


def _reply_input(prompt: str, steps: list[dict], records: list[dict]) -> str:
    tools = [
        external(
            f"tool:{s['tool']}",
            _dump({"args": s["args"], "ok": not s["is_error"], "result": s["result"]}),
        )
        for s in steps
        if s["kind"] == "tool" and s["tool"] not in (DONE, ASK)
    ]
    asked = [external("ask_records", _dump(r)) for r in records]
    return "\n\n".join(
        [
            external("input", prompt),
            "이번 턴 도구 결과:\n" + ("\n".join(tools) or "없음"),
            *(["기록 검색 답:\n" + "\n".join(asked)] if asked else []),
        ]
    )


def _reply(conn, gw, store, run_id, prompt, steps, records, clinic) -> tuple[str, str, list]:
    """답 단계 → (상태, 글, 카드)"""
    ok = _ok_steps(steps)
    targets = _targets(ok, records)
    nums = _allowed(prompt, ok, records)
    system = prompts.load(REPLY_TASK, REPLY_VERSION)["system"] + TRUST_NOTICE
    messages = [{"role": "user", "content": _reply_input(prompt, steps, records)}]
    for attempt in range(2):
        try:
            r = gw.complete(
                REPLY_ALIAS,
                task=REPLY_TASK,
                system=system,
                messages=messages,
                schema=REPLY_SCHEMA,
                prompt_version=REPLY_VERSION,
                ref=("agent_run", run_id),
            )
        except BudgetExceeded:  # 도구 단계와 같게 — 하루 상한이면 고정 문구로 끝낸다
            return "budget", FAILED_TEXT, []
        if not r.ok or not r.data:
            return "failed", FAILED_TEXT, []
        data = r.data
        rule = _check(data, nums, targets["source"], bool(targets["draft"]))
        if rule is None:
            break
        with conn:
            store.add_block(rule)
        if attempt == 1:
            break
        messages = [  # 새 목록 — 앞 호출에 넘긴 목록을 바꾸지 않게
            *messages,
            {"role": "assistant", "content": r.text},
            {"role": "user", "content": RETRY_REASON[rule] + RETRY_HINT},
        ]
    # 고정 문구 아래 대상 카드가 붙으면 답과 어긋나 보인다 — 초안 카드만 _with_drafts가 붙인다
    if rule is not None:
        return FAILED_STATUS[rule], FAILED_TEXT, []
    cards, seen = [], set()
    for c in data["cards"]:  # 이번 턴 결과 밖 대상은 그 카드만 버린다
        key = (c["type"], c["id"])
        if key in seen or c["id"] not in targets.get(c["type"], ()):
            continue
        seen.add(key)
        if (detail := card_detail(conn, c["type"], c["id"], clinic)) is not None:
            cards.append({"type": c["type"], "id": c["id"], "data": detail})
    return "ok", data["text"], cards


def _with_drafts(conn, cards: list, steps: list[dict]) -> list:
    """이번 턴에 성공한 초안은 답의 상태와 상관없이 카드로 붙인다(답이 이미 넣었으면 그대로) — 답이 빠뜨리거나
    답 단계가 예산·실패로 끝나도 만든 초안이 보이고 승인·취소할 수 있게(§5.2)"""
    out, have = list(cards), {(c["type"], c["id"]) for c in cards}
    for s in _ok_steps(steps):
        if s["tool"] != DRAFT or "error" in s["result"]:
            continue
        id_ = str(s["result"]["id"])
        if ("draft", id_) not in have and (detail := card_detail(conn, "draft", id_)):
            have.add(("draft", id_))
            out.append({"type": "draft", "id": id_, "data": detail})
    return out


def _save(
    conn, conversation_id, seq, role, text, cards=None, tool_calls=None, run_id=None, status="ok"
):
    conn.execute(
        "INSERT INTO ax_assistant_messages (conversation_id, seq, role, text, cards, tool_calls,"
        " run_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            conversation_id,
            seq,
            role,
            text,
            None if cards is None else _dump(cards),
            None if tool_calls is None else _dump(tool_calls),
            run_id,
            status,
            _now(),
        ),
    )


NO_INDEX_SEARCHER = (
    object()
)  # 검색 색인이 없을 때 searcher 자리에 넣는다 — ask_records는 "색인 없음" 결과
NO_INDEX_TEXT = "자료실 색인 없음 — 기록 검색을 쓸 수 없습니다"


def turn(
    conn: sqlite3.Connection,
    gw,
    searcher,
    clinic: Clinic,
    *,
    conversation_id: int | None,
    text: str,
    part: str,
    on_event=None,
) -> dict:
    """사용자 말 1개 → {conversation_id, seq, status, text, cards, tool_calls, run_id}(seq = 어시스턴트 메시지).
    상태: ok · number_failed · cite_failed · draft_failed · failed · budget · cost_limit. 이번 턴에 성공한 초안은
    상태와 상관없이 카드로 붙는다(_with_drafts)"""
    if conversation_id is None:
        conversation_id = conn.execute(
            "INSERT INTO ax_assistant_conversations (title, part, created_at) VALUES (?, ?, ?)",
            (text[:TITLE_LEN], part, _now()),
        ).lastrowid
    history = _history(conn, conversation_id)
    seq = len(history) + 1
    _save(conn, conversation_id, seq, "user", text)
    conn.commit()  # Runner.start가 거절되면 미커밋 쓰기가 되돌아가므로
    target = f"{conversation_id}:{seq}"
    try:
        out = _turn(conn, gw, searcher, clinic, conversation_id, seq, history, text, on_event)
    except Exception:
        # 실행이 running으로 남지 않게 닫고, 실패 메시지를 남긴 뒤 원래 예외를 다시 던진다
        conn.rollback()
        try:
            conn.execute(
                "UPDATE ax_agent_runs SET status = 'failed', reason = '예외', locked_by = NULL"
                " WHERE agent = ? AND target = ? AND status = 'running'",
                (AGENT, target),
            )
            runs = conn.execute(
                "SELECT id FROM ax_agent_runs WHERE agent = ? AND target = ? ORDER BY id",
                (AGENT, target),
            ).fetchall()  # 폴백이 있으면 실행 둘 — 마지막이 이번 턴의 실행
            run_id = runs[-1]["id"] if runs else None
            steps = [s for r in runs for s in RunStore(conn).steps(r["id"])]
            try:
                _save(
                    conn,
                    conversation_id,
                    seq + 1,
                    "assistant",
                    FAILED_TEXT,
                    _with_drafts(conn, [], steps),
                    _tool_log(steps),
                    run_id,
                    "failed",
                )
            except sqlite3.IntegrityError:
                pass  # 같은 대화에 동시에 보낸 말이 그 자리를 먼저 썼다 — 실행만 닫는다
            conn.commit()
        except Exception:  # 정리가 실패해도 열린 트랜잭션을 남기지 않고 원래 예외를 던진다
            conn.rollback()
        raise
    if on_event:
        on_event({"type": "reply", **out})
    return out


def _fallback_reason(outcome, steps: list[dict]) -> str | None:
    """로컬 도구 단계의 어긋남 이유 — "failed"(실행 실패) · "tool_error"(도구 오류, 인자 검증 등) · "repeat"(같은
    (이름, 인자) 호출 반복) · "draft_retry"(초안의 고쳐 부르는 오류 FALLBACK_DRAFT_RETRIES번 이상) ·
    "many_patients"(이름 조회 후보 FALLBACK_PATIENTS명 이상), 어긋남이 없으면 None. 단 초안이 성공했으면 쓰기가 이미
    일어났으니 다시 돌지 않는다(§7.1, 튜닝 설계 §6.3)"""
    if any(s["tool"] == DRAFT and "error" not in s["result"] for s in _ok_steps(steps)):
        return None
    calls = [
        (s["tool"], _dump(s["args"])) for s in steps if s["kind"] == "tool" and s["tool"] != DONE
    ]
    if outcome.status == "failed":
        return "failed"
    if any(s["kind"] == "tool" and s["is_error"] for s in steps):
        return "tool_error"
    if len(calls) != len(set(calls)):
        return "repeat"
    tools = [s for s in steps if s["kind"] == "tool" and not s["is_error"]]
    retries = [
        s
        for s in tools
        if s["tool"] == DRAFT and set(_draft_codes(s["result"])) & DRAFT_RETRY_CODES
    ]
    if len(retries) >= FALLBACK_DRAFT_RETRIES:
        return "draft_retry"
    if any(
        s["tool"] == "query_patient"
        and isinstance(s["result"], dict)
        and len(s["result"].get("matches", [])) >= FALLBACK_PATIENTS
        for s in tools
    ):
        return "many_patients"
    return None


def _needs_fallback(outcome, steps: list[dict]) -> bool:
    return _fallback_reason(outcome, steps) is not None


def _turn(conn, gw, searcher, clinic, conversation_id, seq, history, text, on_event) -> dict:
    today_lines = _today_lines(conn, clinic)
    # 도구 단계에는 휴진 요일을 주지 않는다 — 휴진은 도구(free_slots·draft_appointment)가 판단하고, 미리 알면
    # 조회 없이 끝내 코드 답(_code_reply)이 날짜를 모른다. 답 단계는 둘 다 본다
    prompt_tools = prompt = _input(history, today_lines[:1], text)
    if (
        DATE_TABLE or TOOL_ALIAS != FALLBACK_ALIAS
    ):  # 로컬 도구 단계만 날짜 표 — 폴백은 A 입력 그대로
        prompt = _input(history, today_lines[:1] + date_table(clinic.today), text)
    reg, names = registry(
        clinic, searcher, {"conversation_id": conversation_id, "turn": seq}, on_event
    )
    store = RunStore(conn)
    hooks = rules(conn, history)
    outcome = Runner(spec(names), gw, store, reg, hooks).start(f"{conversation_id}:{seq}", prompt)
    prompt = _input(history, today_lines, text)
    steps = store.steps(outcome.run_id)
    logged, reason = steps, None  # logged = 채점·카드가 보는, 이번 턴에 일어난 호출 전부
    if TOOL_ALIAS != FALLBACK_ALIAS and (reason := _fallback_reason(outcome, steps)):
        outcome = Runner(replace(spec(names), alias=FALLBACK_ALIAS), gw, store, reg, hooks).start(
            f"{conversation_id}:{seq}", prompt_tools
        )
        steps = store.steps(outcome.run_id)
        logged = [*logged, *steps]
    if outcome.status == "failed" or outcome.reason in ("budget", "cost_limit"):
        status = "failed" if outcome.status == "failed" else outcome.reason
        reply_text, cards = FAILED_TEXT, []
    else:  # done·call_limit — 모은 결과로 답한다
        records = []
        for s in _ok_steps(steps):
            if (
                s["tool"] == ASK
            ):  # 도구 단계가 끝난 뒤 ③에 맡긴다(도구 안에서 LLM을 부르지 않는 규칙)
                if searcher is NO_INDEX_SEARCHER:
                    got = {
                        "status": "no_index",
                        "answer_text": NO_INDEX_TEXT,
                        "cited_ids": [],
                        "retrieved_ids": [],
                    }
                else:
                    got = chat.chat(conn, gw, searcher, clinic, s["result"]["queued"])
                records.append(
                    {
                        "question": s["result"]["queued"],
                        "status": got["status"],
                        "answer": got["answer_text"],
                        "cited_ids": got["cited_ids"],
                        "retrieved_ids": got["retrieved_ids"],
                    }
                )
        if fixed := _code_reply(conn, steps):  # 다른 날·시각을 권하지 않게 문장을 코드가 쓴다
            status, reply_text, cards = "ok", fixed, []
        else:
            status, reply_text, cards = _reply(
                conn, gw, store, outcome.run_id, prompt, steps, records, clinic
            )
    cards = _with_drafts(conn, cards, logged)
    tool_calls = _tool_log(logged)
    _save(
        conn,
        conversation_id,
        seq + 1,
        "assistant",
        reply_text,
        cards,
        tool_calls,
        outcome.run_id,
        status,
    )
    conn.commit()
    return {
        "conversation_id": conversation_id,
        "seq": seq + 1,
        "status": status,
        "text": reply_text,
        "cards": cards,
        "tool_calls": tool_calls,
        "run_id": outcome.run_id,
        # 로컬 도구 별칭만(튜닝 설계 §6.3) — A(도구 별칭 = 폴백 별칭)의 결과 모양은 그대로
        **(
            {"tool_fallback": reason is not None, "tool_fallback_reason": reason}
            if TOOL_ALIAS != FALLBACK_ALIAS
            else {}
        ),
    }


def conversations(
    conn: sqlite3.Connection, limit: int = 20, before_id: int | None = None
) -> list[dict]:
    """대화 목록(최근 순) — before_id보다 작은 id만(다음 쪽)"""
    rows = conn.execute(
        "SELECT id, title, part, created_at FROM ax_assistant_conversations"
        " WHERE deleted_at IS NULL AND (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?",
        (before_id, before_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def conversation(conn: sqlite3.Connection, conversation_id: int) -> dict | None:
    """저장된 대화 그대로(모델을 부르지 않는다, §6) — 초안 카드만 지금 상태로 다시 채운다"""
    row = conn.execute(
        "SELECT id, title, part, created_at, deleted_at IS NOT NULL AS deleted"
        " FROM ax_assistant_conversations WHERE id = ?",
        (conversation_id,),
    ).fetchone()
    if row is None:
        return None
    messages = []
    for m in conn.execute(
        "SELECT seq, role, text, cards, tool_calls, status, run_id, created_at"
        " FROM ax_assistant_messages"
        " WHERE conversation_id = ? ORDER BY seq",
        (conversation_id,),
    ):
        cards = json.loads(m["cards"] or "[]")
        for c in cards:
            if c["type"] == "draft" and (detail := card_detail(conn, "draft", c["id"])):
                c["data"] = detail
        messages.append(
            {**dict(m), "cards": cards, "tool_calls": json.loads(m["tool_calls"] or "[]")}
        )
    return {**dict(row), "deleted": bool(row["deleted"]), "messages": messages}


def delete_conversation(conn: sqlite3.Connection, conversation_id: int, at: str) -> bool:
    """목록에서 숨김(행·메시지는 남는다 — 승인 예약의 근거). 이미 숨겼으면 그대로, 없으면 False"""
    cur = conn.execute(
        "UPDATE ax_assistant_conversations SET deleted_at = coalesce(deleted_at, ?) WHERE id = ?",
        (at, conversation_id),
    )
    return cur.rowcount > 0

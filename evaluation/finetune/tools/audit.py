"""툴콜링 학습 데이터 점검 — 튜닝 설계 §5.2. Colab에 올리기 전에 학습 입력·정답이 실제 실행(dev 기준선 A 실행 줄)과
같은 모양인지, 입력만으로 정답을 알 수 있는지 숫자로 본다. 하나라도 걸리면 exit 1(올리지 않는다). dev는 모양 비교에만
읽고 test 실행 줄은 읽지 않는다.

검사(CHECKS):
- known: 목표 호출의 chart_no·source_call_uid가 입력(앞 메시지 전체) 안에 있다 — 추측을 가르치는 예 0
- ordinal: "n번째"로 부른 턴의 첫 차트 목표 환자가 가장 가까운 사람 목록 답("- 이름 — …")의 n번째 줄 이름과 같다
- done_after: 빈 시간·환자 조회(LOOK_TOOLS) 뒤 끝내기가 초안 목표의 DONE_RATIO배 이상(조회 뒤 초안이 흔해지지 않게),
  그리고 모든 초안 목표의 직원 말에 예약 요청 말(phrasing.asks_booking·BOOK_MORE)이 있다 — 요청 없는 초안 0
- recover: 시술 이름 오류(unknown_procedure) 바로 뒤 목표가 같은 도구를 고친 호출이다
- grpo: GRPO 줄마다 학습 목표 호출이 보상(score_train_step) 만점이고, 같은 자리에서 차트를 짐작한 초안(입력에 없는
  차트번호)과 입력에 있는 다른 사람 차트로 만든 초안은 0 미만 — 데이터와 보상이 같은 행동을 가르친다
- params: 도구 인자 중 학습 목표에 한 번도 없는 것이 ALLOWED_UNUSED뿐
- tools: 도구마다 목표 턴이 MIN_TOOL_TURNS 이상
- cards: 앞 대화 카드에 통화 카드가 있다(실제 A 답 모양)
- tokens: MAX_LEN(노트북과 같은 값) 넘는 예 비율이 MAX_OVER 이하 — 토큰나이저는 models/ 아래 첫 모델(없으면 건너뜀)
보고(검사 아님): 앞 답 길이·목록 비율·카드 종류를 dev A와 나란히

  python -m evaluation.finetune.tools.audit
"""

import json
import re
import sqlite3
import statistics
import sys
from collections import Counter
from pathlib import Path

from evaluation.assistant import RUNS as A_RUNS
from evaluation.assistant import current_version, load_runs
from evaluation.finetune.tools import phrasing
from evaluation.finetune.tools.examples import DATA
from generator.paths import output_paths

DONE, DRAFT = "done_tools", "draft_appointment"
DONE_RATIO = 2  # examples.DONE_FLOOR와 같은 배수
LOOK_TOOLS = ("free_slots", "query_patient")  # 보기만 하는 턴과 예약 턴이 둘 다 부르는 조회
BOOK_MORE = re.compile(r"걸어|올려|넣어|잡아")  # asks_booking이 못 잡는 예약 요청 말
ALLOWED_UNUSED = {("query_claims", "procedure_code")}  # 직원이 코드를 말하지 않는다
MIN_TOOL_TURNS = 100  # 쉬운 조회 유형은 변형 1개만(examples.THIN_TYPES)이라 뼈대 수가 곧 턴 수
MAX_LEN = 8192  # colab_sft.ipynb MAX_LEN
MAX_OVER = 0.01
MODELS = Path(__file__).parent / "models"
CHART_RE = re.compile(r"C-\d{5}")
ORDINALS = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "맨위": 1, "맨앞": 1, "제일위": 1}
ORDINAL_RE = (
    re.compile(  # 사람 목록 순번만(시각 순번 빼고) — "두 번째로 나온 분"처럼 낱말 하나 끼어도
        r"(첫|두|세|네|다섯|[1-9]) ?번째\S* ?(?:\S+ )?(분|환자|사람|건|줄|항목|명)"
        r"|(맨 ?위|맨 ?앞|제일 ?위|마지막)\S* ?(?:\S+ )?(분|환자|사람|건|줄|항목|명)"
    )
)  # 사람 목록 순번만(시각 순번 빼고)


def _calls(msg: dict) -> list[dict]:
    return [tc["function"] for tc in msg.get("tool_calls") or []]


def _user(row: dict) -> str:
    return row["messages"][1]["content"]


def _said(row: dict) -> str:
    m = re.search(r"이번 말: (.*?)\n</external", _user(row), re.S)
    return m.group(1) if m else ""


def _replies(row: dict) -> list[str]:
    return _user(row).split("오늘:")[0].split("AI 비서: ")[1:]


def _last_reply(row: dict) -> str:
    replies = _replies(row)
    return replies[-1] if replies else ""


def check_known(rows: list[dict]) -> list[str]:
    bad = []
    for r in rows:
        ctx = json.dumps(r["messages"][:-1], ensure_ascii=False)
        for f in _calls(r["messages"][-1]):
            for k in ("chart_no", "source_call_uid"):
                v = f["arguments"].get(k)
                if v and str(v) not in ctx:
                    bad.append(f"{r['id']} {f['name']}.{k}={v}")
    return bad


def check_ordinal(rows: list[dict], names: dict[str, str]) -> list[str]:
    bad = []
    for r in rows:
        m = ORDINAL_RE.search(_said(r))
        target = next(
            (f for f in _calls(r["messages"][-1]) if f["arguments"].get("chart_no")), None
        )
        if not m or target is None or len(r["messages"]) != 3:
            continue  # 턴 첫 호출만 — 다시 부른 목록 뒤 호출은 그 결과에서 고른다
        people = [
            x for x in _replies(r) if any(" — " in b for b in x.splitlines() if b.startswith("- "))
        ]
        bullets = [b for b in (people[-1] if people else "").splitlines() if b.startswith("- ")]
        word = (m.group(1) or m.group(3)).replace(" ", "")
        n = len(bullets) if word == "마지막" else int(word) if word.isdigit() else ORDINALS[word]
        want = names.get(target["arguments"]["chart_no"])
        got = bullets[n - 1][2:].split(" — ")[0].split("(")[0] if len(bullets) >= n else None
        if want != got:
            bad.append(f"{r['id']} {n}번째 → 목록 {got} · 목표 {want}")
    return bad


def after_counts(rows: list[dict]) -> dict[str, Counter]:
    out: dict[str, Counter] = {}
    for r in rows:
        prior = [
            f["name"] for m in r["messages"][:-1] if m["role"] == "assistant" for f in _calls(m)
        ]
        if not prior:
            continue
        for f in _calls(r["messages"][-1]):
            if f["name"] in (DONE, DRAFT):
                out.setdefault(prior[-1], Counter())[f["name"] == DONE] += 1
    return out


def check_done_after(rows: list[dict]) -> list[str]:
    bad = [
        f"{t}: 끝내기 {c[True]} · 초안 {c[False]}"
        for t, c in sorted(after_counts(rows).items())
        if t in LOOK_TOOLS and c[False] and c[True] < DONE_RATIO * c[False]
    ]
    for r in rows:
        if any(f["name"] == DRAFT for f in _calls(r["messages"][-1])):
            said = _said(r)
            if not (phrasing.asks_booking(said) or BOOK_MORE.search(said)):
                bad.append(f"{r['id']} 요청 없는 초안: {said}")
    return bad


def check_recover(rows: list[dict]) -> list[str]:
    bad = []
    for r in rows:
        calls = [f for m in r["messages"][2:-1] if m["role"] == "assistant" for f in _calls(m)]
        results = [m["content"] for m in r["messages"][2:-1] if m["role"] == "tool"]
        if results and "unknown_procedure" in results[-1]:
            target = _calls(r["messages"][-1])[0]["name"]
            if target != calls[-1]["name"]:
                bad.append(f"{r['id']} {calls[-1]['name']} 오류 뒤 {target}")
    return bad


def check_grpo(grpo: list[dict]) -> list[str]:
    from evaluation.assistant_score import REWARD_ARGS, REWARD_TOOL, score_train_step

    bad, top = [], REWARD_TOOL + REWARD_ARGS
    for g in grpo:
        # 노트북은 렌더링한 글을 준다 — 차트번호가 들어 있는지는 같다
        prompt = json.dumps(g["prompt"], ensure_ascii=False)
        got = score_train_step(g["gold_turn"], g["prior_calls"], g["target"], prompt, g["target"])
        if got["reward"] != top:
            bad.append(f"{g['id']} 목표 {g['target']['name']} 보상 {got['reward']}")
        want = g["gold_turn"].get("args", {}).get("chart_no")
        # 입력에 있는 다른 사람 — 휴진일 대안(alt_tools) 초안은 도구가 막아 행이 안 생기므로(평가와 같은 뜻) 빼고 본다
        alt = DRAFT in g["gold_turn"].get("alt_tools", ())
        others = [] if alt else sorted(set(CHART_RE.findall(prompt)) - {want})[:1]
        for chart in ["C-99999", *others]:
            guess = {"name": DRAFT, "args": {**g["target"]["args"], "chart_no": chart}}
            r = score_train_step(g["gold_turn"], g["prior_calls"], guess, prompt, g["target"])
            if r["reward"] >= 0:
                bad.append(f"{g['id']} 초안 {chart}가 0 이상")
    return bad


def check_params(rows: list[dict], params: dict[str, list[str]]) -> list[str]:
    used = {
        (f["name"], k)
        for r in rows
        for f in _calls(r["messages"][-1])
        for k, v in f["arguments"].items()
        if v is not None
    }
    return [
        f"{t}.{p}"
        for t, ps in params.items()
        for p in ps
        if (t, p) not in used and (t, p) not in ALLOWED_UNUSED
    ]


def check_tools(rows: list[dict], params: dict[str, list[str]]) -> list[str]:
    turns: dict[str, set] = {}
    for r in rows:
        for f in _calls(r["messages"][-1]):
            turns.setdefault(f["name"], set()).add(_user(r))
    return [
        f"{t}: {len(turns.get(t, ()))}턴"
        for t in params
        if t != DONE and len(turns.get(t, ())) < MIN_TOOL_TURNS
    ]


def _cards(rows: list[dict]) -> Counter:
    seen, c = set(), Counter()
    for r in rows:
        u = _user(r)
        if u in seen:
            continue
        seen.add(u)
        for m in re.findall(r"카드: (\[.*?\])\n", u):
            c.update(x["type"] for x in json.loads(m))
    return c


def check_cards(rows: list[dict]) -> list[str]:
    return [] if _cards(rows)["call"] else ["앞 대화에 통화 카드 0"]


def check_tokens(rows: list[dict]) -> list[str]:
    model = next((p for p in sorted(MODELS.glob("*")) if (p / "tokenizer.json").exists()), None)
    if model is None:
        print("  (tokens 건너뜀 — models/에 토큰나이저 없음)")
        return []
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(model)
    over = 0
    for r in rows:
        text = tok.apply_chat_template(
            r["messages"], tools=r["tools"], tokenize=False, enable_thinking=False
        )
        over += len(tok(text, add_special_tokens=False)["input_ids"]) > MAX_LEN
    share = over / max(1, len(rows))
    return [f"{over}행({share:.1%}) > {MAX_LEN}"] if share > MAX_OVER else []


def report(rows: list[dict]) -> None:
    replies = {_last_reply(r) for r in rows if _last_reply(r)}
    lens = [len(x.split("\n카드:")[0]) for x in replies]
    lists = sum("\n- " in x for x in replies)
    a = [r for r in load_runs(A_RUNS["dev"]) if r["version"] == current_version()]
    a_texts = [t["text"] for r in a for t in r["turns"][:-1]]
    a_cards = Counter(c["type"] for r in a for t in r["turns"][:-1] for c in t["cards"])
    print(
        f"  앞 답 길이 중앙 {statistics.median(lens) if lens else 0} · 목록 {lists}/{len(replies)}"
        f"  | dev A 중앙 {statistics.median(len(t) for t in a_texts) if a_texts else 0}"
        f" · 목록 {sum(chr(10) + '- ' in t for t in a_texts)}/{len(a_texts)}"
    )
    print(f"  카드 {dict(_cards(rows))}  | dev A {dict(a_cards)}")
    for t, c in sorted(after_counts(rows).items()):
        print(f"  {t} 뒤: 끝내기 {c[True]} · 초안 {c[False]}")


def main(argv=None) -> int:
    rows = [json.loads(x) for x in (DATA / "sft_train.jsonl").read_text().splitlines() if x]
    grpo = [json.loads(x) for x in (DATA / "grpo_train.jsonl").read_text().splitlines() if x]
    params = json.loads((DATA / "tool_params.json").read_text())
    conn = sqlite3.connect(f"file:{output_paths()['source']}?mode=ro", uri=True)
    names = dict(conn.execute("SELECT chart_no, name FROM emr_patients"))
    conn.close()
    checks = {
        "known": check_known(rows),
        "ordinal": check_ordinal(rows, names),
        "done_after": check_done_after(rows),
        "recover": check_recover(rows),
        "grpo": check_grpo(grpo),
        "params": check_params(rows, params),
        "tools": check_tools(rows, params),
        "cards": check_cards(rows),
        "tokens": check_tokens(rows),
    }
    print(f"train {len(rows)}행")
    report(rows)
    for name, bad in checks.items():
        print(
            f"[{'OK ' if not bad else 'FAIL'}] {name}"
            + (f" {len(bad)}건: {bad[:5]}" if bad else "")
        )
    return 1 if any(checks.values()) else 0


if __name__ == "__main__":
    sys.exit(main())

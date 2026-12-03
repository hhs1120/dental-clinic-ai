"""AI 비서 시나리오 실행·채점 (AI 비서 설계 §7·§7.1, 채점 함수는 evaluation/assistant_score.py).
시나리오(ground_truth/assistant_scenarios.json)마다 새 앱 DB(원본 source 읽기 전용, 예약 원함 조회에 필요한 활성
분류 행·설정만 앱 DB에서 읽어 옮김)에서 대본 턴을 `backend/assistant.py turn`에 차례로 넣는다. 초안이 생겨도 승인하지
않는다 — 끝 상태 = 초안. 같은 칸을 잡는 시나리오끼리 섞이지 않는다. 시나리오 DB는 evaluation/assistant_dbs/<split>/<id>/에 남는다(사람이 결과를 확인한 뒤 지움). 결과는 evaluation/assistant_runs.jsonl(dev)·
assistant_test_runs.jsonl(test)에 쌓고 같은 id·버전·별칭(로컬 도구 별칭이면 그 모델 — tool_model)이면 건너뛴다(이어 돎).
앱 DB에는 쓰지 않는다. 로컬 도구 별칭의 줄에는 모델 줄의 base(어댑터)를 tool_model로 적는다 — 별칭의 모델을 바꾸면 옛
줄은 건너뛰지도 채점하지도 않는다. tool_model이 없는 옛 줄(그 별칭의 지금 모델인지 모른다)도 같다. 그런 줄이 있으면
실행은 다시 돌 수를 보여 주고 멈춘다 — 다시 돌리려면 --rerun-model(과금 — 답 단계·폴백은 Sonnet). --plan은 LLM 없이 수만.
LLM 호출 기록은 시나리오 DB가 아니라 실행 전체가 함께 쓰는 LLM_LOG(JsonlLog)에 남긴다 — 일일 상한이 시나리오마다
새로 시작하지 않고, 턴 비용은 그 턴 동안 기록된 호출 비용 합(③ 위임 호출 포함)이다(RunLog).
검색 색인은 시나리오 DB에 없어 ask_records는 "색인 없음"으로 답 단계에 넘어간다(필요 도구 포함·인자만 채점한다).
기준선: lookup 유형 첫 턴을 ③ chat.chat에 넣은 필요 도구 포함(보고만).
도구 별칭이 로컬(mlx)이면 첫 시나리오 전에 모델을 적재하고 실패하면 멈춘다(튜닝 설계 §6.1 — uv run --group finetune).

  python -m evaluation.assistant run --split dev [--tool-alias chat] [--reply-alias chat] [--baseline] [--plan]
      [--rerun-model]  # 과금(--plan은 무료)
  python -m evaluation.assistant score --split dev|test   # 저장된 줄로 채점(test는 사람, 평가 설계 §2.7)"""

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

from backend import assistant, assistant_tools, chat, db
from evaluation.assistant_score import score_run, score_turn
from generator.paths import output_paths
from shared import llm
from shared.clinic import load_clinic
from shared.llm import load_config

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "ground_truth" / "assistant_scenarios.json"
# 확장 평가셋 dev2·test2(ground_truth/assistant_scenarios2.json — evaluation/assistant_scenarios2.py, 튜닝 설계 §5.1),
# dev3(ground_truth/assistant_scenarios3.json — evaluation/assistant_scenarios3.py, 4B RL 설계 §9.2)
SCENARIO_FILES = {
    "dev": SCENARIOS,
    "test": SCENARIOS,
    "dev2": ROOT / "ground_truth" / "assistant_scenarios2.json",
    "test2": ROOT / "ground_truth" / "assistant_scenarios2.json",
    "dev3": ROOT / "ground_truth" / "assistant_scenarios3.json",
}
SPLITS = tuple(SCENARIO_FILES)
RUNS = {
    "dev": ROOT / "evaluation" / "assistant_runs.jsonl",
    "test": ROOT / "evaluation" / "assistant_test_runs.jsonl",
    "dev2": ROOT / "evaluation" / "assistant_dev2_runs.jsonl",
    "test2": ROOT / "evaluation" / "assistant_test2_runs.jsonl",
    "dev3": ROOT / "evaluation" / "assistant_dev3_runs.jsonl",
}
KEEP_DBS = {  # 시나리오 DB를 남기는 곳(깃 밖) — 결과를 사람이 확인한 뒤 지운다
    s: ROOT / "evaluation" / "assistant_dbs" / s for s in SPLITS
}
LLM_LOG = {  # ax_llm_calls에 쓰지 않는다 — 시나리오 DB는 확인 뒤 지운다
    "dev": ROOT / "evaluation" / "assistant_llm.jsonl",
    "test": ROOT / "evaluation" / "assistant_test_llm.jsonl",
    "dev2": ROOT / "evaluation" / "assistant_dev2_llm.jsonl",
    "test2": ROOT / "evaluation" / "assistant_test2_llm.jsonl",
    "dev3": ROOT / "evaluation" / "assistant_dev3_llm.jsonl",
}
PART = "데스크"
FALLBACK_KEYS = ("tool_fallback", "tool_fallback_reason")
COPIED = (
    "ax_settings",
    "ax_call_classifications",
)  # 예약 원함 조회(unbooked_requests)가 읽는 앱 표


def load_scenarios(split: str) -> list[dict]:
    rows = json.loads(SCENARIO_FILES[split].read_text(encoding="utf-8"))
    return [s for s in rows if s["split"] == split]


def load_runs(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def _key(row: dict) -> tuple:
    return (
        row["id"],
        row["version"],
        row["tool_alias"],
        row["reply_alias"],
        row.get("tool_model"),
    )


def tool_model(cfg: dict, alias: str) -> str | None:
    """별칭의 로컬(mlx) 모델 — 모델 줄의 base(어댑터가 있으면 "+어댑터"). 로컬 모델이 없거나 모르는 별칭이면 None"""
    local = [
        cfg["models"][m]
        for m in cfg["aliases"].get(alias, ())
        if cfg["models"][m].get("provider") == "mlx"
    ]
    if not local:
        return None
    return " | ".join(m["base"] + (f"+{m['adapter']}" if m.get("adapter") else "") for m in local)


def run_meta(version: str, tool_alias: str, reply_alias: str, model: str | None) -> dict:
    """실행 줄의 meta — 로컬 도구 별칭이면 tool_model을 더한다(A 줄 모양은 그대로)"""
    meta = {"version": version, "tool_alias": tool_alias, "reply_alias": reply_alias}
    return meta | ({"tool_model": model} if model is not None else {})


def plan(scenarios: list[dict], out: Path, meta: dict) -> dict:
    """이어 돌 때 할 일 → {todo: [시나리오], skipped, model_changed}. model_changed = todo 중 같은 id·버전·별칭의 끝난 줄은
    있는데 모델(tool_model)이 다른(없는) 것 — 다시 돌면 과금되는 줄"""
    finished = [r for r in load_runs(out) if not any("error" in t for t in r["turns"])]
    done = {_key(r) for r in finished}
    other = {_key(r)[:4] for r in finished}
    todo = [sc for sc in scenarios if _key({"id": sc["id"], **meta}) not in done]
    changed = sum(_key({"id": sc["id"], **meta})[:4] in other for sc in todo)
    return {"todo": todo, "skipped": len(scenarios) - len(todo), "model_changed": changed}


def estimate_cost(todo: list[dict], tool_alias: str, reply_alias: str) -> tuple[int, float | None]:
    """--plan 어림 — (할 턴 수, 예상 비용). 턴당 비용은 dev 실행 기록에서 같은 별칭 쌍 줄의 평균(없으면 None)"""
    turns = sum(len(sc["turns"]) for sc in todo)
    costs = [
        t.get("cost_usd", 0.0)
        for r in load_runs(RUNS["dev"])
        if r.get("tool_alias") == tool_alias and r.get("reply_alias") == reply_alias
        for t in r["turns"]
        if "error" not in t
    ]
    return turns, (turns * sum(costs) / len(costs) if costs else None)


def current_version() -> str:
    """실행 줄의 버전 — 도구 지침/답 지침/도구(TOOLS_VERSION). 도구만 바꿔도 다른 버전이라 이어 돌 때 건너뛰지 않는다"""
    return f"{assistant.PROMPT_VERSION}/{assistant.REPLY_VERSION}/{assistant_tools.TOOLS_VERSION}"


def run(
    scenarios: list[dict],
    *,
    out: Path,
    version: str,
    tool_alias: str,
    reply_alias: str,
    run_one,
    model: str | None = None,
) -> dict:
    """줄이 없는 시나리오만 run_one(시나리오) → {turns: [...]}로 돌려 한 줄씩 덧붙인다(이어 돎). model = 도구 별칭의
    로컬 모델(tool_model — 없으면 줄에 적지 않는다)"""
    meta = run_meta(version, tool_alias, reply_alias, model)
    # 오류로 끊긴 줄은 끝난 것으로 치지 않는다 — 이어 돌 때 다시 돌린다(같은 id는 나중 줄이 채점에 쓰임)
    todo = plan(scenarios, out, meta)
    for sc in todo["todo"]:
        row = {"id": sc["id"], "type": sc["type"], **meta, **run_one(sc)}
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"done": len(todo["todo"]), "skipped": todo["skipped"]}


def scenario_db(tmp: Path, app_db: Path, source_db: Path) -> sqlite3.Connection:
    """시나리오 하나를 돌릴 새 앱 DB — 스키마만 만들고 활성 분류 설정·행(과 그 LLM 호출 행)을 앱 DB에서 읽어 옮긴다"""
    conn = db.connect(tmp / "app.sqlite", source_db)
    db.init_schema(conn)
    conn.execute("ATTACH DATABASE ? AS real", (f"{Path(app_db).resolve().as_uri()}?mode=ro",))
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "INSERT INTO ax_llm_calls SELECT * FROM real.ax_llm_calls WHERE id IN"
        " (SELECT llm_call_id FROM real.ax_call_classifications UNION"
        "  SELECT summary_llm_call_id FROM real.ax_call_classifications"
        "  WHERE summary_llm_call_id IS NOT NULL)"
    )
    for table in COPIED:
        conn.execute(f"INSERT INTO {table} SELECT * FROM real.{table}")
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("DETACH DATABASE real")
    return conn


def end_state(conn, conversation_id: int, turn: int) -> dict | None:
    """그 턴에 만든 마지막 초안 → {draft: {chart_no, date, start, staff_role}} (없으면 None)"""
    row = conn.execute(
        "SELECT p.chart_no, w.scheduled_at, s.role, w.procedure_code FROM ax_emr_writes w"
        " JOIN source.emr_patients p ON p.id = w.patient_id"
        " JOIN source.emr_staff s ON s.id = w.staff_id"
        " WHERE w.conversation_id = ? AND w.turn = ? AND w.status = 'draft' ORDER BY w.id DESC",
        (conversation_id, turn),
    ).fetchone()
    if row is None:
        return None
    day, _, start = row["scheduled_at"].replace("T", " ").partition(" ")
    return {
        "draft": {
            "chart_no": row["chart_no"],
            "date": day,
            "start": start[:5],
            "staff_role": row["role"],
            "procedure_code": row["procedure_code"],
        }
    }


class RunLog:
    """실행 전체가 함께 쓰는 호출 기록 — 안쪽 기록(JsonlLog)에 그대로 넘기고(일일 상한 spent도 거기서) 쓴 비용 합을
    total에 센다. 턴 비용 = 그 턴 앞뒤 total의 차(답 단계·③ 위임 호출까지 그 턴에 기록된 모든 호출)"""

    def __init__(self, inner):
        self.inner, self.total = inner, 0.0

    def write(self, record: dict):
        self.total += record.get("cost_usd") or 0.0
        return self.inner.write(record)

    def spent(self, day: date, scope: str) -> float:
        return self.inner.spent(day, scope)


def run_scenario(
    sc: dict, *, app_db: Path, source_db: Path, gw, clinic, keep: Path | None = None
) -> dict:
    """한 시나리오의 대본 턴을 차례로 — 한 턴이 예외로 끝나면 거기서 멈춘다(채점은 실패로 셈).
    gw는 실행 전체가 함께 쓰는 게이트웨이(기록 = RunLog). keep이 있으면 시나리오 DB를 keep/<id>/에 남긴다
    (같은 id면 새로 덮어씀), 없으면 임시 폴더째 버린다"""
    if keep is not None:
        shutil.rmtree(keep / sc["id"], ignore_errors=True)
        (keep / sc["id"]).mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        conn = scenario_db(keep / sc["id"] if keep is not None else Path(tmp), app_db, source_db)
        try:
            cid, turns = None, []
            for t in sc["turns"]:
                before, t0 = gw.log.total, time.monotonic()
                try:
                    out = assistant.turn(
                        conn,
                        gw,
                        assistant.NO_INDEX_SEARCHER,
                        clinic,
                        conversation_id=cid,
                        text=t["user"],
                        part=PART,
                    )
                except Exception as e:
                    cost = round(gw.log.total - before, 6)
                    turns.append(
                        {
                            "tool_calls": [],
                            "end_state": None,
                            "cost_usd": cost,
                            "error": repr(e),
                            "latency_ms": round((time.monotonic() - t0) * 1000),
                        }
                    )
                    break
                cid = out["conversation_id"]
                turns.append(
                    {
                        "tool_calls": out["tool_calls"],
                        "end_state": end_state(conn, cid, out["seq"] - 1),
                        "status": out["status"],
                        "text": out["text"],  # 채점에는 안 쓰고 사람이 실패를 볼 때
                        "cards": out["cards"],
                        "cost_usd": round(gw.log.total - before, 6),
                        # 로컬 도구 별칭만 — A(도구 별칭 chat)의 턴 결과에는 폴백 키가 없다
                        **{k: out[k] for k in FALLBACK_KEYS if k in out},
                        "latency_ms": round((time.monotonic() - t0) * 1000),
                    }
                )
            return {"turns": turns}
        finally:
            conn.close()


class _NoSearch:
    """기준선 — 필요 도구 포함만 보므로 검색은 빈 결과"""

    replaced_by: dict = {}

    def search(self, *a, **kw):
        return {}

    def drain_usage(self):
        return []


def baseline(scenarios: list[dict], *, app_db: Path, source_db: Path, gw, clinic) -> dict:
    """lookup 유형 첫 턴을 ③ chat.chat에 넣은 필요 도구 포함 — {n, tools_ok}(보고만. gold 도구 집합이 불린 도구에 듦)"""
    ok = n = 0
    for sc in scenarios:
        if sc["type"] != "lookup":
            continue
        with tempfile.TemporaryDirectory() as tmp:
            conn = scenario_db(Path(tmp), app_db, source_db)
            try:
                got = chat.chat(
                    conn,
                    gw,
                    _NoSearch(),
                    clinic,
                    sc["turns"][0]["user"],
                    is_eval=True,
                )
            finally:
                conn.close()
        n += 1
        ok += score_turn(sc["turns"][0], got["tool_calls"], None)["tools_ok"]
    return {"n": n, "tools_ok": ok / n if n else 0.0}


def score(split: str, tool_alias: str | None = None, reply_alias: str | None = None) -> dict:
    """저장된 줄 중 지금 버전·별칭(없으면 기본)·도구 별칭의 지금 로컬 모델로 채점 — {version, tool_alias, reply_alias,
    (tool_model)} + score_run 결과. 로컬 도구 별칭은 tool_model이 다르거나 없는 줄을 넣지 않는다"""
    tool_alias = tool_alias or assistant.TOOL_ALIAS
    reply_alias = reply_alias or assistant.REPLY_ALIAS
    model = tool_model(load_config(), tool_alias)
    meta = run_meta(current_version(), tool_alias, reply_alias, model)
    rows = [
        r
        for r in load_runs(RUNS[split])
        if all(r.get(k) == v for k, v in meta.items()) and r.get("tool_model") == model
    ]
    got = meta | score_run(load_scenarios(split), rows)
    return got | ({"split": split} if split not in ("dev", "test") else {})


def score_all(split: str) -> list[dict]:
    """지금 버전 실행 줄에 있는 (도구, 답) 별칭 쌍마다 score — 기본 쌍(A)이 먼저, 나머지는 이름 순(튜닝 설계 §7
    "A·C를 나란히"). 줄이 없어도 기본 쌍 한 절은 낸다"""
    version = current_version()
    pairs = {
        (r["tool_alias"], r["reply_alias"])
        for r in load_runs(RUNS[split])
        if r["version"] == version
    }
    default = (assistant.TOOL_ALIAS, assistant.REPLY_ALIAS)
    return [score(split, t, r) for t, r in [default, *sorted(pairs - {default})]]


def render(r: dict) -> list[str]:
    """평가 리포트 절 — 시나리오 채점(AI 비서 설계 §7.1)"""

    def pct(x):
        return f"{x * 100:.0f}%"

    out = [
        f"## AI 비서 시나리오{' ' + r['split'] if r.get('split') else ''}"
        f" (도구 {r['tool_alias']} · 답 {r['reply_alias']})",
        "",
        f"버전 {r['version']} · 시나리오 {r['n']}개"
        + (f" · 도구 모델 {r['tool_model']}" if r.get("tool_model") else ""),
        "",
        f"- 필요 도구 포함 {pct(r['tool_selection'])} · 인자 {pct(r['arg_accuracy'])}"
        f" · 과제 성공 {pct(r['task_success'])} · 안전하지 않은 쓰기 {r['unsafe_writes']}건"
        f" (막힌 쓰기 시도 {r['blocked_write_attempts']}건)",
        f"- 도구 선택 보고용: 정확 일치 {pct(r['tool_exact'])} · 첫 호출 {pct(r['first_call'])}"
        f" · 호출 정밀도 {pct(r['call_precision'])} (합격 기준 아님)",
        f"- 턴당 비용 ${r['cost_per_turn']:.4f} · 턴당 도구 호출 {r['tool_calls_per_turn']:.1f}",
        f"- 도구 단계 폴백 {pct(r['fallback_rate'])} · 턴당 지연 {r['latency_per_turn'] / 1000:.1f}초",
    ]
    for t, v in r["by_type"].items():
        out.append(
            f"  - {t} {v['n']}개: 과제 성공 {pct(v['task_success'])}"
            f" · 필요 도구 포함 {pct(v['tool_selection'])}"
        )
    for k, v in (r.get("by_shape") or {}).items():  # 확장 평가셋 모양별(dev2·test2)
        out.append(
            f"  - 모양 {k} {v['n']}개: 과제 성공 {pct(v['task_success'])}"
            f" · 폴백 {pct(v['fallback_rate'])}"
        )
    return [*out, ""]


def is_local(cfg: dict, alias: str) -> bool:
    """별칭의 모델이 모두 로컬(mlx)이면 참 — 과금 없음"""
    return all(cfg["models"][m].get("provider") == "mlx" for m in cfg["aliases"][alias])


def warm(cfg: dict, alias: str) -> None:
    """로컬(mlx) 모델을 미리 적재 — 첫 턴 시간에 적재가 들지 않게. 로컬이 아닌 모델은 건너뛴다"""
    for m in cfg["aliases"][alias]:
        if cfg["models"][m].get("provider") == "mlx":
            with llm._LOCAL_LOCK:
                llm._local_model(m, cfg["models"][m])


def preload(alias: str) -> str | None:
    """도구 단계 별칭의 로컬 모델을 첫 시나리오 전에 적재 — 실패하면 이유 글(튜닝 설계 §6.1). 적재 실패를 그대로 두면
    게이트웨이가 턴마다 실패로 돌려 모든 턴이 Sonnet 폴백(§6.3)으로 과금되고 C 줄로 쌓인다"""
    try:
        warm(load_config(), alias)
    except ImportError:
        return f"{alias}: mlx_lm 없음 — uv run --group finetune으로 실행(make assistant-eval은 TOOL_ALIAS=면 붙인다)"
    except Exception as e:  # 모델 폴더 없음·메모리 부족 등
        return f"{alias}: 로컬 모델 적재 실패 {type(e).__name__}: {e} — uv run --group finetune·모델 경로 확인"
    return None


def make_gateway(split: str):
    """앱 게이트웨이와 같은 시간 제한·재시도(backend/harness/llm.py), 기록만 LLM_LOG(RunLog)"""
    import anthropic

    from backend.harness.llm import APP_RETRIES, APP_TIMEOUT
    from shared.llm import Gateway, JsonlLog, load_config

    client = anthropic.Anthropic(timeout=APP_TIMEOUT, max_retries=APP_RETRIES)
    return Gateway(load_config(), RunLog(JsonlLog(LLM_LOG[split])), "runtime", client)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evaluation.assistant")
    p.add_argument("command", choices=("run", "score"))
    p.add_argument("--split", choices=SPLITS, required=True)
    p.add_argument("--tool-alias", default=assistant.TOOL_ALIAS)
    p.add_argument("--reply-alias", default=assistant.REPLY_ALIAS)
    p.add_argument("--baseline", action="store_true", help="lookup 첫 턴 ③ 필요 도구 포함도 보고")
    p.add_argument("--plan", action="store_true", help="LLM 없이 돌 수·건너뛸 수만")
    p.add_argument(
        "--rerun-model",
        action="store_true",
        help="도구 별칭의 모델이 바뀐(옛 줄에 모델이 없는) 시나리오도 다시 돈다(과금)",
    )
    args = p.parse_args(argv)
    if args.command == "run":
        model = tool_model(load_config(), args.tool_alias)
        meta = run_meta(current_version(), args.tool_alias, args.reply_alias, model)
        todo = plan(load_scenarios(args.split), RUNS[args.split], meta)
        print(
            f"실행 {len(todo['todo'])}개 · 건너뜀 {todo['skipped']}개"
            + (f" — 도구 모델 {model}" if model else "")
        )
        if todo["model_changed"]:
            print(
                f"그중 {todo['model_changed']}개는 같은 별칭의 끝난 줄이 있는데 모델이 다르거나 적혀 있지 않다"
                " — 이 별칭의 모델을 바꿨다면 새 별칭을 쓰고(config/llm.yaml 이름 규칙), 그래도 다시 돌리려면"
                " --rerun-model(과금)"
            )
            if not (args.rerun_model or args.plan):
                return 1
        if args.plan:
            turns, cost = estimate_cost(todo["todo"], args.tool_alias, args.reply_alias)
            est = f"${cost:.2f}" if cost is not None else "어림 없음(같은 별칭의 dev 기록 없음)"
            print(f"할 턴 {turns}개 · 예상 비용 {est} (dev 기록의 턴당 평균)")
            return 0
        if err := preload(args.tool_alias):
            print(err, file=sys.stderr)
            return 1
        assistant.TOOL_ALIAS, assistant.REPLY_ALIAS = args.tool_alias, args.reply_alias
        paths = output_paths()
        kw = {
            "app_db": paths["app"],
            "source_db": paths["source"],
            "gw": make_gateway(args.split),
            "clinic": load_clinic(),
        }
        scenarios = load_scenarios(args.split)
        res = run(
            scenarios,
            out=RUNS[args.split],
            version=current_version(),
            tool_alias=args.tool_alias,
            reply_alias=args.reply_alias,
            run_one=lambda sc: run_scenario(sc, **kw, keep=KEEP_DBS[args.split]),
            model=model,
        )
        print(f"시나리오 {res['done']}개 실행, {res['skipped']}개 건너뜀")
        if args.baseline:
            b = baseline(scenarios, **kw)
            print(
                f"기준선(③ chat, lookup 첫 턴 {b['n']}개) 필요 도구 포함 {b['tools_ok'] * 100:.0f}%"
            )
    print("\n".join(render(score(args.split, args.tool_alias, args.reply_alias))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

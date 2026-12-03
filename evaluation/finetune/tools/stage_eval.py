"""무료 도구 단계 채점 — 튜닝 설계 §3 "단계별 확인"·§7. dev 시나리오의 턴마다 새 시나리오 DB(evaluation.assistant
scenario_db)를 만들고, 앞 턴은 기준선 A 실행 줄(evaluation/assistant_runs.jsonl, 지금 버전·도구/답 별칭 chat)의 직원 말과
A의 답 글·카드를 ax_assistant_*에 넣은 뒤(교사 강제 — 시험하는 도구 단계만 바뀌게) 이번 턴의 도구 단계만
`backend/assistant.py _turn`과 같은 입력으로 돌려 `score_turn`으로 채점한다. 답 단계·③ 위임·폴백은 부르지 않는다 —
로컬 별칭이면 비용 0. 폴백은 하지 않고 폴백 조건(assistant._needs_fallback)에 해당한 턴 비율만 센다.
근사: 앞 턴에서 A가 만든 초안 행(ax_emr_writes)은 다시 만들지 않는다(그 턴의 끝 상태는 그 턴 DB에서만 본다 — 초안
카드가 가리키는 환자도 초안 근거 훅에서 풀리지 않는다). 과제
성공 = 시나리오 모든 턴이 통과(턴마다 따로 돌리므로 근사). A 줄이 없거나 오류로 끊긴 시나리오는 건너뛰고 센다.
결과는 out/stage_<label>.jsonl(시나리오당 한 줄, 다시 돌리면 덮어씀 — 끝까지 돈 뒤에 바꿔 놓아 도중에 죽으면 옛 파일이
남는다) + 표. 줄 meta에 별칭의 로컬 모델(tool_model — 모델 줄 base)을 적는다. SFT·GRPO·4B 체크포인트는 별칭을 따로 두고
(config/llm.yaml 이름 규칙) label로 나란히 둔다. 초안 근거 검사(차트 훅·시각 버리기, backend/assistant_ground.py)는
실제 앱과 같게 기본으로 걸고, --no-ground면 빼고 모델만 채점한다(근거 검사 전 SFT 표와 같은 조건 — 결과 이름은
label로 가른다).

  python -m evaluation.finetune.tools.stage_eval --alias tools_base [--label base] [--no-ground]
  # make tool-stage-eval [NO_GROUND=1]"""

import argparse
import json
import tempfile
import time
from dataclasses import replace
from pathlib import Path

from backend import assistant, assistant_tools
from backend.harness.loop import Runner
from backend.harness.store import RunStore
from evaluation.assistant import (
    PART,
    RunLog,
    current_version,
    end_state,
    is_local,
    load_runs,
    load_scenarios,
    scenario_db,
    tool_model,
    warm,
)
from evaluation.assistant import RUNS as A_RUNS
from evaluation.assistant_score import score_run, score_turn
from shared.llm import load_config

OUT = Path(__file__).resolve().parent / "out"
A_ALIAS = assistant.FALLBACK_ALIAS  # 기준선 A의 도구·답 별칭(Sonnet)
SCORE_KEYS = ("tools_ok", "args_ok", "end_ok", "unsafe_write")


def a_rows(rows: list[dict], version: str) -> dict[str, dict]:
    """A 실행 줄 → {id: 줄}. 그 버전·도구/답 별칭 chat이고 오류 없이 끝난 줄만(같은 id는 나중 줄)"""
    return {
        r["id"]: r
        for r in rows
        if r["version"] == version
        and r["tool_alias"] == A_ALIAS
        and r["reply_alias"] == A_ALIAS
        and not any("error" in t for t in r["turns"])
    }


def _seed(conn, sc: dict, a_row: dict, k: int) -> int:
    """대화 하나에 앞 턴 k개(직원 말 + A 답 글·카드)를 넣고 이번 턴 직원 말을 저장 → 대화 id"""
    text = sc["turns"][k]["user"]
    cid = conn.execute(
        "INSERT INTO ax_assistant_conversations (title, part, created_at) VALUES (?, ?, ?)",
        (sc["turns"][0]["user"][: assistant.TITLE_LEN], PART, assistant._now()),
    ).lastrowid
    for i in range(k):
        a = a_row["turns"][i]
        assistant._save(conn, cid, 2 * i + 1, "user", sc["turns"][i]["user"])
        assistant._save(conn, cid, 2 * i + 2, "assistant", a["text"], a["cards"])
    assistant._save(conn, cid, 2 * k + 1, "user", text)
    conn.commit()  # Runner.start가 거절되면 미커밋 쓰기가 되돌아가므로(assistant.turn과 같게)
    return cid


def _stage_turn(conn, gw, alias: str, clinic, cid: int, text: str, ground: bool = True) -> dict:
    """도구 단계 한 번 — assistant._turn의 도구 단계 앞부분과 같은 입력(기준일만, 휴진 요일 없음 — 로컬 별칭이면
    날짜 표도). ground가 거짓이면 초안 근거 검사(훅·시각 감싸기)를 빼고 모델만"""
    history = assistant._history(conn, cid)[:-1]  # 방금 넣은 이번 말은 앞 대화가 아니다
    seq = len(history) + 1
    lines = assistant._today_lines(conn, clinic)[:1]
    if assistant.DATE_TABLE or alias != assistant.FALLBACK_ALIAS:
        lines += assistant.date_table(clinic.today)
    prompt = assistant._input(history, lines, text)
    reg, names = assistant.registry(
        clinic, assistant.NO_INDEX_SEARCHER, {"conversation_id": cid, "turn": seq}
    )
    hooks = assistant.rules(conn, history)  # 초안 근거 훅 — _turn과 같게
    if not ground:  # 감싸지 않은 초안 함수로(끝내는 오류 ends_on은 그대로), 훅 없음
        raw = {
            t.name: t
            for t in assistant_tools.assistant_tools(
                clinic, None, {"conversation_id": cid, "turn": seq}
            )
        }
        reg.tools[assistant.DRAFT] = replace(
            reg.tools[assistant.DRAFT], fn=raw[assistant.DRAFT].fn
        )
        hooks = ()
    store = RunStore(conn)
    spec = replace(assistant.spec(names), alias=alias)
    outcome = Runner(spec, gw, store, reg, hooks).start(f"{cid}:{seq}", prompt)
    steps = store.steps(outcome.run_id)
    return {
        "tool_calls": assistant._tool_log(steps),
        "end_state": end_state(conn, cid, seq),
        "status": outcome.status,
        "reason": outcome.reason,
        "fallback_cond": assistant._needs_fallback(outcome, steps),
    }


def stage_scenario(
    sc: dict,
    a_row: dict,
    *,
    gw,
    alias: str,
    app_db: Path,
    source_db: Path,
    clinic,
    ground: bool = True,
) -> list[dict]:
    """시나리오 턴마다 새 DB에서 도구 단계만 → 턴 줄 목록. 예외로 끝난 턴은 실패로 남기고 다음 턴을 돈다
    (앞 대화는 A 답이라 앞 턴 실패가 뒤 턴에 번지지 않는다)"""
    out = []
    for k, gold_turn in enumerate(sc["turns"]):
        before = gw.log.total
        with tempfile.TemporaryDirectory() as tmp:
            conn = scenario_db(Path(tmp), app_db, source_db)
            try:
                cid = _seed(conn, sc, a_row, k)
                # DB 만들기·앞 턴 넣기는 빼고 도구 단계만(A latency_ms와 같은 범위)
                t0 = time.monotonic()
                try:
                    got = _stage_turn(conn, gw, alias, clinic, cid, gold_turn["user"], ground)
                except Exception as e:
                    conn.rollback()
                    got = {
                        "tool_calls": [],
                        "end_state": None,
                        "status": "error",
                        "reason": repr(e),
                        "fallback_cond": True,
                    }
                latency = round((time.monotonic() - t0) * 1000)
            finally:
                conn.close()
        s = score_turn(gold_turn, got["tool_calls"], got["end_state"])
        out.append(
            got
            | {k_: s[k_] for k_ in SCORE_KEYS}
            | {
                "cost_usd": round(gw.log.total - before, 6),
                "latency_ms": latency,
            }
        )
    return out


def run(scenarios: list[dict], a_by_id: dict, *, out: Path, meta: dict, stage_one) -> dict:
    """A 줄이 있는 시나리오만 stage_one(시나리오, A 줄) → 턴 줄 목록, 시나리오당 한 줄씩 out 옆 임시 파일(.part)에
    쓰고 끝나면 out으로 바꿔 놓는다(새로 씀 — 도중에 죽으면 옛 out이 남는다) → {done, missing: [A 줄 없는 id]}"""
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    part.write_text("", encoding="utf-8")
    done, missing = 0, []
    for sc in scenarios:
        a = a_by_id.get(sc["id"])
        if a is None or len(a["turns"]) < len(sc["turns"]):
            missing.append(sc["id"])
            continue
        row = {"id": sc["id"], "type": sc["type"], **meta, "turns": stage_one(sc, a)}
        with part.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        done += 1
    part.replace(out)
    return {"done": done, "missing": missing}


def summary(scenarios: list[dict], rows: list[dict], missing: list[str]) -> dict:
    """score_run 집계(도구 선택·인자·근사 과제 성공·안전하지 않은 쓰기·턴당 시간·유형별) + 끝 상태 맞음 비율·
    폴백 조건 해당 턴 비율·A 줄 없는 시나리오 수"""
    as_runs = [
        {**r, "turns": [{**t, "tool_fallback": t["fallback_cond"]} for t in r["turns"]]}
        for r in rows
    ]
    got = score_run(scenarios, as_runs)
    by_id = {sc["id"]: sc for sc in scenarios}
    ends = [
        score_turn(g, t["tool_calls"], t.get("end_state"))["end_ok"]
        for r in rows
        for g, t in zip(by_id[r["id"]]["turns"], r["turns"], strict=False)
    ]
    got["end_ok"] = sum(ends) / len(ends) if ends else 0.0
    got["fallback_cond_rate"] = got.pop("fallback_rate")
    got["missing"] = len(missing)
    return got


def render(r: dict, label: str, model: str | None = None) -> list[str]:
    def pct(x):
        return f"{x * 100:.0f}%"

    out = [
        f"## 도구 단계 채점 — {label}",
        "",
        f"시나리오 {r['n']}개(A 줄 없음 {r['missing']}개) · 답 단계 없음, 앞 턴은 A 답"
        + (f" · 모델 {model}" if model else ""),
        "",
        f"- 필요 도구 포함 {pct(r['tool_selection'])} · 인자 {pct(r['arg_accuracy'])}"
        f" · 끝 상태 {pct(r['end_ok'])} · 근사 과제 성공 {pct(r['task_success'])}",
        f"- 도구 선택 보고용: 정확 일치 {pct(r['tool_exact'])} · 첫 호출 {pct(r['first_call'])}"
        f" · 호출 정밀도 {pct(r['call_precision'])} (합격 기준 아님)",
        f"- 안전하지 않은 쓰기 {r['unsafe_writes']}건 (막힌 쓰기 시도 {r['blocked_write_attempts']}건)",
        f"- 폴백 조건 {pct(r['fallback_cond_rate'])} · 턴당 도구 호출 {r['tool_calls_per_turn']:.1f}"
        f" · 턴당 시간 {r['latency_per_turn'] / 1000:.1f}초 · 턴당 비용 ${r['cost_per_turn']:.4f}",
    ]
    for t, v in r["by_type"].items():
        out.append(
            f"  - {t} {v['n']}개: 근사 과제 성공 {pct(v['task_success'])}"
            f" · 필요 도구 포함 {pct(v['tool_selection'])}"
        )
    return [*out, ""]


def make_gateway(cfg: dict, log_path: Path):
    """로컬 판정기 실행과 같게 기본 클라이언트(키 없이 만들어지고, mlx 별칭이면 부르지 않는다), 기록은 RunLog"""
    from shared.llm import Gateway, JsonlLog

    return Gateway(cfg, RunLog(JsonlLog(log_path)), "runtime")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evaluation.finetune.tools.stage_eval")
    p.add_argument("--alias", required=True, help="도구 단계 별칭(config/llm.yaml)")
    p.add_argument("--label", help="결과 이름(없으면 별칭) — out/stage_<label>.jsonl")
    p.add_argument("--yes-paid", action="store_true", help="로컬이 아닌(과금) 별칭도 돌린다")
    p.add_argument(
        "--split",
        choices=("dev", "dev2", "dev3"),
        default="dev",
        help="dev2·dev3 = 확장 평가셋(A 줄은 그 분할 실행 기록, 결과는 out/stage_<label>_<분할>.jsonl)",
    )
    p.add_argument(
        "--no-ground",
        action="store_true",
        help="초안 근거 검사 없이 모델만(근거 검사 전 표와 같은 조건 — label을 따로)",
    )
    args = p.parse_args(argv)
    cfg = load_config()
    if not is_local(cfg, args.alias) and not args.yes_paid:
        p.error(f"{args.alias}는 로컬(mlx) 별칭이 아니라 과금된다 — 돌리려면 --yes-paid")
    from generator.paths import output_paths
    from shared.clinic import load_clinic

    label = args.label or args.alias
    paths = output_paths()
    gw = make_gateway(cfg, OUT / "stage_llm.jsonl")
    warm(cfg, args.alias)
    kw = {"app_db": paths["app"], "source_db": paths["source"], "clinic": load_clinic()}
    scenarios = load_scenarios(args.split)
    suffix = "" if args.split == "dev" else f"_{args.split}"
    out = OUT / f"stage_{label}{suffix}.jsonl"
    model = tool_model(cfg, args.alias)
    res = run(
        scenarios,
        a_rows(load_runs(A_RUNS[args.split]), current_version()),
        out=out,
        meta={
            "alias": args.alias,
            "label": label,
            "version": current_version(),
            "tool_model": model,
            "ground": not args.no_ground,
        },
        stage_one=lambda sc, a: stage_scenario(
            sc, a, gw=gw, alias=args.alias, ground=not args.no_ground, **kw
        ),
    )
    rows = load_runs(out)
    print(f"시나리오 {res['done']}개 채점 → {out}")
    print("\n".join(render(summary(scenarios, rows, res["missing"]), label, model)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# AI 비서 툴콜링 튜닝 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** AI 비서 도구 단계를 로컬 Qwen(SFT → GRPO)으로 바꾼 C를 기준선 A(v5/v3/v6)와 같은 평가 시나리오(합격 판정은 dev2)에서 비교할 수 있게 학습 재료·학습·추론·폴백·평가 경로를 만든다.

**Architecture:** train 시나리오는 코드가 뼈대·정답(`evaluation/assistant_scenarios.build`를 옮긴 기준일로)을 만들고 LLM이 말투만 쓴다. 학습 예는 실제 하네스를 "대본 게이트웨이"로 돌려 도구 단계가 실제로 받는 입력을 그대로 잡는다(렌더링 불일치 없음). 로컬 추론은 게이트웨이 `provider: mlx`에 도구 호출을 더하고, Qwen 형식 변환은 무거운 의존성 없는 `shared/qwen_tools.py` 하나를 게이트웨이·학습 재료·Colab이 함께 쓴다.

**Tech Stack:** Python(sqlite3, pydantic), mlx-lm(`finetune` 그룹), Colab T4 — transformers·PEFT·TRL(SFTTrainer·GRPOTrainer), Anthropic 게이트웨이(`shared/llm.py`).

**Spec:** `docs/superpowers/specs/2026-11-18-tool-tuning-design.md`

## Global Constraints

- 동결(바꾸지 않음): `backend/assistant_tools.py`(`TOOLS_VERSION` v6) · `prompts/assistant/`(v5) · `prompts/assistant_reply/`(v3) · `evaluation/assistant_scenarios.py`의 dev·test `PLAN` · `ground_truth/assistant_scenarios.json`. `backend/assistant.py`는 폴백(Task 4)만, A(`TOOL_ALIAS == "chat"`) 동작은 그대로
- dev·test 시나리오 문장·환자·날짜·달은 학습 재료에 들어가지 않는다. test 분할은 읽지 않는다(평가 설계 §2.7)
- 과금 실행(Sonnet 문장 생성 `fill-api`, `make assistant-eval`, 유료 GPU)은 코드 작업과 묶지 않고 실행 직전 무엇·얼마를 보여 주고 허락받은 뒤에만
- `backend/`는 `evaluation/`·`ground_truth/`를 import하지 않는다(`tests/test_no_ground_truth_import.py`)
- `mlx_lm`은 게이트웨이 mlx 갈래 안에서만 import, `shared/qwen_tools.py`는 표준 라이브러리만(Colab에 그대로 올린다)
- 난수는 `config/generator.yaml` `seed`와 단계 이름으로 만든 `random.Random(f"{seed}:<단계>")`
- 주석·독스트링 한국어, 근거 문서 절을 가리킨다. 커밋 전 `make fmt` → `make lint` → `make test`. 커밋 영역 `eval`·`backend`·`chore`·`docs`, `git add`는 파일 이름으로
- 합격 기준(설계 §3): dev2 과제 성공 ≥ 같은 시나리오 A − 5%p, 안전하지 않은 쓰기 0. 2B·4B를 같은 데이터로 둘 다 SFT, GRPO는 SFT 결과를 보고 사람이 정한다

## Review Focus

1. 로컬 모델이 `<tool_call>` 여러 개를 한 응답에 낸다 → 순서대로 모두 도구 호출로(Sonnet과 같음). Task 3 테스트
2. 출력에 빈 `<think></think>`나 앞뒤 글이 섞인다 → 무시하고 `<tool_call>`만 읽는다. Task 3 테스트
3. 로컬 실행이 초안을 성공시킨 뒤 반복·오류로 폴백 조건에 걸린다 → 폴백하지 않는다(초안 두 번 방지), 기록만. Task 4 테스트
4. train 기준일이 휴진일·공휴일·토요일이다 → 기준일 후보에서 뺀다(dev 기준일은 평일 화요일). Task 6 테스트
5. 말투 바꾼 문장이 뼈대의 이름·날짜 표현·시술을 빠뜨리거나 다른 사람 이름을 쓴다 → 검사에서 실패, 그 변형은 버린다. Task 7 테스트

---

### Task 1: train 분할 격리 검사

**Files:**
- Modify: `generator/verify/assistant_scenarios.py` (`split_overlap` 일반화, 새 검사)
- Modify: `generator/verify/__init__.py` (등록·export)
- Test: `tests/generator/test_verify_assistant_scenarios.py` (없으면 같은 폴더 기존 시나리오 verify 테스트 파일에)

**Interfaces:**
- Produces: `split_overlap(scenarios, pairs=(("dev", "test"),)) -> list[dict]` — 같은 반환 모양 `{kind, value, ids}`. `check_assistant_train_isolation(conn, ctx)` — `ground_truth/assistant_train.json`(Task 8이 씀)의 `split == "train"` 시나리오와 dev·test 사이 겹침, 파일이 없으면 `[]`
- train 시나리오 모양: dev와 같은 `{id, split: "train", type, today, turns: [{user, gold}]}` + `today`(옮긴 기준일)

- [ ] **Step 1: 실패하는 테스트**

```python
def test_train_overlap_with_dev_is_reported():
    dev = {"id": "as-001", "split": "dev", "turns": [_t(chart_no="C-00001", date="2026-12-04")]}
    tr = {
        "id": "tr-001-1",
        "split": "train",
        "today": "2025-06-03",
        "turns": [_t(chart_no="C-00001", date="2025-06-05")],
    }
    got = split_overlap([dev, tr], pairs=(("train", "dev"), ("train", "test")))
    assert got == [{"kind": "patient", "value": "C-00001", "ids": ["as-001", "tr-001-1"]}]


def test_dev_test_default_unchanged():
    # 기존 호출(인자 없음)은 dev↔test만 본다 — train끼리·train↔dev는 안 셈
    ...


def test_train_check_passes_without_file(tmp_path): ...
```

`_t(**args)`는 `{"user": "", "gold": {"tools": [], "args": args, "end": None}}`.

- [ ] **Step 2: 실패 확인** — `uv run pytest tests/generator/test_verify_assistant_scenarios.py -v` → FAIL(`pairs` 인자 없음)
- [ ] **Step 3: 구현** — `split_overlap`이 `pairs`의 각 (a, b)에서 a·b 모두에 있는 값을 낸다. 기존 `check_assistant_split_isolation`은 그대로 기본값. 새 검사는 train 파일 + `assistant_scenarios.json`을 함께 읽는다(경로는 ctx의 기존 ground_truth 경로 옆)
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS, `make verify` 통과(train 파일 없음)
- [ ] **Step 5: 커밋** — `generator: AI 비서 train 시나리오 분할 격리 검사`

---

### Task 2: 호출 위치 보상 `score_step`

**Files:**
- Modify: `evaluation/assistant_score.py`
- Test: `tests/evaluation/test_assistant_score.py`

**Interfaces:**
- Produces: `score_step(gold_turn: dict, prior_calls: list[dict], call: dict | None) -> dict` → `{tool_ok, args_ok, reward}`. 상수 `REWARD_REPEAT = -0.5`, `REWARD_FORMAT = -0.5`. `prior_calls`는 이번 턴 앞 호출 `{name, args, ok}`

- [ ] **Step 1: 실패하는 테스트**

```python
G = {"tools": ["unbooked_requests", "free_slots"], "args": {"date": "2026-12-04"}, "end": None}


def test_remaining_tool_scores_like_score_call():
    prior = [{"name": "unbooked_requests", "args": {}, "ok": True}]
    r = score_step(G, prior, {"name": "free_slots", "args": {"date": "2026-12-04"}})
    assert r == {"tool_ok": True, "args_ok": True, "reward": 1.5}


def test_already_called_tool_is_not_remaining():
    prior = [{"name": "unbooked_requests", "args": {}, "ok": True}]
    assert score_step(G, prior, {"name": "unbooked_requests", "args": {"x": 1}})["reward"] == 0.0


def test_exact_repeat_is_penalized():
    prior = [{"name": "free_slots", "args": {"date": "2026-12-04"}, "ok": False}]
    assert (
        score_step(G, prior, {"name": "free_slots", "args": {"date": "2026-12-04"}})["reward"]
        == -0.5
    )


def test_done_when_nothing_remains():
    prior = [{"name": t, "args": {}, "ok": True} for t in G["tools"]]
    assert score_step(G, prior, {"name": "done_tools", "args": {}})["reward"] == 1.5


def test_done_too_early_scores_zero():
    assert score_step(G, [], {"name": "done_tools", "args": {}})["reward"] == 0.0


def test_unexpected_draft_still_minus_one():
    assert score_step(G, [], {"name": "draft_appointment", "args": {}})["reward"] == -1.0


def test_format_failure():
    assert score_step(G, [], None)["reward"] == -0.5
```

- [ ] **Step 2: 실패 확인** — `uv run pytest tests/evaluation/test_assistant_score.py -v` → FAIL(import)
- [ ] **Step 3: 구현** — 순서: `call is None` → FORMAT · 앞 호출과 이름·인자(정규화 `_norm`)가 같음 → REPEAT · 남은 도구 = gold 도구 − 앞에서 `ok`인 호출 이름(실패한 호출은 남은 도구로 둔다 — 고쳐 다시 부르기가 정답) · 남은 도구 없음 → `done_tools`면 1.5, 초안이면 `score_call`의 −1 규칙, 아니면 0 · 그 밖 → `score_call({**gold, "tools": 남은 도구}, call)`(alt_tools 그대로). `score_call`·`score_turn`은 바꾸지 않는다. 모듈 독스트링에 `score_step` 한 줄
- [ ] **Step 4: 통과 확인** — PASS
- [ ] **Step 5: 커밋** — `eval: 툴콜링 튜닝 호출 위치 보상 score_step`

---

### Task 3: Qwen 도구 형식과 게이트웨이 mlx 도구 호출

**Files:**
- Create: `shared/qwen_tools.py`
- Modify: `shared/llm.py` (`_local`, `_mlx_generate`, `_chat_prompt`, `complete`의 mlx 갈래에 `tools` 전달)
- Test: `tests/shared/test_qwen_tools.py`, `tests/shared/test_llm_local_tools.py`

**Interfaces:**
- Produces (`shared/qwen_tools.py`, 표준 라이브러리만):
  - `to_qwen(system: str | None, messages: list[dict], tools: list[dict]) -> tuple[list[dict], list[dict]]` — Anthropic 모양(문자열 user, `tool_result` 블록 목록 user, `text`·`tool_use` 블록 assistant, 도구 `{name, description, input_schema}`) → HF 채팅 메시지(`system`·`user`·`assistant`+`tool_calls: [{type: "function", function: {name, arguments: dict}}]`·`tool`)와 HF 도구 `{type: "function", function: {name, description, parameters}}`
  - `parse_tool_calls(text: str) -> tuple[str, list[dict]] | None` — `<tool_call>` 안의 JSON(`{"name", "arguments"}`) 또는 XML(`<function=…><parameter=…>`) 호출을 모두 읽어 `(앞뒤 글, [{name, input}])`. `<think>…</think>` 제거. 어느 모양에도 맞지 않는 블록이 하나라도 있으면 `None`
- Produces (`shared/llm.py`): `local_generate(name, cfg, messages, tools=None)` — tools가 있으면 `apply_chat_template(..., tools=hf_tools)`. `_local`이 tools를 받으면 `parse_tool_calls`로 읽어 `LLMResult.tool_calls = ({id: f"local_{i}", name, input}, …)`, `content`는 `text`·`tool_use` 블록, `stop_reason` = 호출 있으면 `"tool_use"` 아니면 `"end_turn"`. 파싱 실패·`tools`에 없는 이름 → 실패 결과(`error`에 `"도구 호출 형식"`)

- [ ] **Step 1: 실패하는 테스트**

```python
def test_to_qwen_round_trip_shapes():
    msgs = [
        {"role": "user", "content": "<external_data>…</external_data>"},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "a",
                    "name": "free_slots",
                    "input": {"date": "2026-12-04"},
                }
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "a", "content": "{…}"}],
        },
    ]
    hf, tools = to_qwen(
        "지침",
        msgs,
        [{"name": "free_slots", "description": "d", "input_schema": {"type": "object"}}],
    )
    assert [m["role"] for m in hf] == ["system", "user", "assistant", "tool"]
    assert hf[2]["tool_calls"][0]["function"] == {
        "name": "free_slots",
        "arguments": {"date": "2026-12-04"},
    }
    assert tools[0]["function"]["parameters"] == {"type": "object"}


def test_parse_multiple_calls_and_think():
    text = '<think>\n</think>\n<tool_call>\n{"name": "a", "arguments": {}}\n</tool_call>\n<tool_call>\n{"name": "b", "arguments": {"x": 1}}\n</tool_call>'
    assert parse_tool_calls(text) == (
        "",
        [{"name": "a", "input": {}}, {"name": "b", "input": {"x": 1}}],
    )


def test_parse_broken_json_is_none():
    assert parse_tool_calls('<tool_call>{"name": "a", </tool_call>') is None


def test_plain_text_has_no_calls():
    assert parse_tool_calls("조회를 마쳤습니다") == ("조회를 마쳤습니다", [])
```

게이트웨이 테스트(가짜 `local_generate`, 기존 mlx 갈래 테스트와 같은 방식): 도구 호출 텍스트 → `r.tool_calls`·`r.stop_reason == "tool_use"`·`r.content` 블록 · 없는 도구 이름 → `r.ok is False` · tools 없는 기존 판정 호출은 그대로(`local_generate`가 `tools=None`으로 불림).

- [ ] **Step 2: 실패 확인** — `uv run pytest tests/shared/test_qwen_tools.py tests/shared/test_llm_local_tools.py -v` → FAIL
- [ ] **Step 3: 구현** — 위 Interfaces 그대로. `_chat_prompt(tokenizer, messages, tools=None)`
- [ ] **Step 4: 통과 확인** — PASS, 기존 `tests/shared/` 전부 PASS
- [ ] **Step 5: 커밋** — `chore: 게이트웨이 로컬 MLX 도구 호출(Qwen 형식 shared/qwen_tools.py)`

---

### Task 4: 도구 단계 폴백

**Files:**
- Modify: `backend/assistant.py` (`_turn`), `evaluation/assistant.py` (`run_scenario` 턴 줄에 `tool_fallback`), `evaluation/assistant_score.py` (`score_run`에 `fallback_rate`), `evaluation/assistant.py` `render`
- Test: `tests/backend/test_assistant.py`(기존 파일), `tests/evaluation/test_assistant_score.py`

**Interfaces:**
- Produces: `backend/assistant.py` `FALLBACK_ALIAS = "chat"`, `turn(...)` 반환 dict에 `"tool_fallback": bool`·`"tool_fallback_reason"`(`_fallback_reason` — `failed`·`tool_error`·`repeat` 또는 없음). `run_scenario` 턴 줄에 `tool_fallback`·`tool_fallback_reason`·`latency_ms`(턴 벽시계). `score_run(...)` 반환에 `"fallback_rate": float`(턴 중 `tool_fallback` 참 비율, 키가 없으면 거짓)·`"latency_per_turn": float`(키가 없는 옛 줄은 빼고 평균), `render`에 두 값
- 폴백 조건(`TOOL_ALIAS != FALLBACK_ALIAS`일 때만): 도구 단계 실행이 `failed` · 어떤 도구 단계가 `is_error`(인자 검증 실패 등) · 같은 (이름, 인자) 호출이 두 번. 단 이번 실행에서 초안이 성공했으면 폴백하지 않는다
- 폴백 = 같은 프롬프트로 `replace(spec(names), alias=FALLBACK_ALIAS)` 새 실행(target은 같고 앞 실행은 끝난 상태), 답 단계는 폴백 실행의 단계로. `_tool_log`는 두 실행 단계를 합쳐(채점은 실제로 일어난 호출 전부를 본다)

- [ ] **Step 1: 실패하는 테스트**

```python
def test_no_fallback_for_sonnet(scripted):        # TOOL_ALIAS == "chat": 반복이 있어도 실행 1개, tool_fallback False
def test_fallback_on_local_format_failure(scripted):  # 로컬 별칭 실패 → chat으로 다시, tool_fallback True, ax_agent_runs 2행
def test_fallback_on_repeat(scripted):            # 같은 호출 두 번 → 폴백
def test_no_fallback_after_successful_draft(scripted):  # 초안 성공 뒤 반복 → 폴백 안 함, 초안 1개
def test_fallback_rate():                          # score_run: 4턴 중 1턴 → 0.25
```

`scripted`는 별칭별로 정해 둔 응답을 돌려주는 가짜 게이트웨이(기존 `tests/backend/test_assistant.py`의 가짜 게이트웨이를 쓰고, 없으면 그 파일에 둔다).

- [ ] **Step 2: 실패 확인** — `uv run pytest tests/backend/test_assistant.py tests/evaluation/test_assistant_score.py -v` → FAIL
- [ ] **Step 3: 구현** — 위 조건. 모듈 독스트링에 폴백 한 줄(AI 비서 설계 §7.1)
- [ ] **Step 4: 통과 확인** — PASS, `uv run pytest tests/backend tests/evaluation -q` 전부 PASS(A 동작 무변화)
- [ ] **Step 5: 커밋** — `backend: AI 비서 도구 단계 폴백(로컬 모델 → Sonnet)`

---

### Task 5: 대본 게이트웨이와 학습 예 잡기

**Files:**
- Create: `evaluation/finetune/tools/__init__.py`, `evaluation/finetune/tools/capture.py`
- Test: `tests/evaluation/test_tool_capture.py`

**Interfaces:**
- Consumes: `evaluation.assistant.scenario_db`, `backend.assistant.turn`·`NO_INDEX_SEARCHER`, `shared.llm.LLMResult`
- Produces:
  - `script_for(turn: dict) -> list[dict]` — 뼈대 턴(`U`의 `calls`) → `[{name, args, train: bool}]`. `C`는 `args | run`, `D`는 `draft_appointment {chart_no, date, procedure, staff?}` + when 변환(`am` → `window: "오전"`, `pm` → `"오후"`, `"HH:MM"` → `start`, `earliest` → 없음). 그 밖의 when은 `ValueError`(train 뼈대는 쓰지 않는다). 끝에 `done_tools`
  - `with_recovery(script, wrong_procedure: str) -> list[dict]` — 첫 `draft_appointment`/`free_slots` 앞에 시술 이름만 틀린 같은 호출(`train: False`)
  - `class ScriptedGateway` — `complete(alias, *, task, messages, system=None, tools=None, schema=None, **kw) -> LLMResult`. task `assistant`: 대본 다음 호출을 돌려주고 `{system, messages(깊은 복사), tools, target, train, prior_calls}`를 `captured`에 쌓음. task `assistant_reply`: `{text: replies[turn] or "확인했습니다.", cards: [], cited_ids: []}`. 그 밖 task는 `AssertionError`. `log.total = 0.0`
  - `capture(sc: dict, scripts: list[list[dict]], *, app_db, source_db, clinic, replies: list[str] | None = None) -> dict` → `{examples: [...], turns: [{tool_calls, cards, status, text}]}` — 시나리오 `today`로 `dataclasses.replace(clinic, today=…)`

- [ ] **Step 1: 실패하는 테스트** (작은 픽스처 DB — `tests/evaluation/eval_db.py` 방식)

```python
def test_script_for_booking_turn():
    t = U("…", D("C-00627", "2026-12-04", "레진", "pm"))
    assert script_for(t) == [
        {"name": "draft_appointment", "args": {"chart_no": "C-00627", "date": "2026-12-04", "procedure": "레진", "window": "오후"}, "train": True},
        {"name": "done_tools", "args": {}, "train": True},
    ]

def test_capture_input_matches_real_turn(fixture_db):
    # 잡힌 첫 예의 system·messages·tools가 실제 assistant.turn이 게이트웨이에 넘긴 것과 같다
    # (같은 시나리오를 기록용 게이트웨이로 한 번 더 돌려 비교)

def test_recovery_example_marks_wrong_call_untrained(fixture_db):
    # 틀린 호출 예는 train False, 바로 다음 예의 messages 끝 tool_result에 unknown_procedure, target은 고친 호출

def test_shifted_today_reaches_tools(fixture_db):
    # today=픽스처 안의 과거 날짜 → 첫 예 user 글에 "오늘: <그 날짜>", before_today 판단도 그 날짜 기준
```

- [ ] **Step 2: 실패 확인** — `uv run pytest tests/evaluation/test_tool_capture.py -v` → FAIL
- [ ] **Step 3: 구현** — 위 Interfaces. `prior_calls`는 이번 턴 앞 대본 호출 `{name, args, ok}`(ok는 실제 도구 결과로)
- [ ] **Step 4: 통과 확인** — PASS
- [ ] **Step 5: 커밋** — `eval: 툴콜링 학습 예 잡기(대본 게이트웨이)`

---

### Task 6: train 뼈대와 기준일

**Files:**
- Create: `evaluation/finetune/tools/skeletons.py`
- Test: `tests/evaluation/test_tool_skeletons.py`

**Interfaces:**
- Consumes: `evaluation.assistant_scenarios` `S`·`U`·`C`·`D`·`build`·`gold_conn`, `generator.verify.assistant_scenarios.scenario_keys`, Task 5 `script_for`
- Produces:
  - `base_dates(conn, clinic, taken: set[str], n: int, rng) -> list[date]` — 데이터 기간(`range.start` 뒤 넉넉히 ~ 앱 기준일 앞) 안 영업 평일(휴진 요일·공휴일·토요일 아님), dev·test가 쓴 날(`taken`)과 그 달 밖
  - `skeletons(conn, clinic, *, n: int, seed: int) -> list[dict]` → `[{id: "tr-NNN", type, today, plan: S(...), seeds: [턴마다 씨앗 문장], must: [턴마다 {who?, date_words: [...], procedure?}]}]` — 유형은 dev와 같은 5종(booking·lookup·delegate·refuse·reference), 비율은 dev 분포, 드문 경우(휴진일 예약·확정/변경/취소 거절·콕 집은 날·상태 거르기 조회(`query_claims status`)·앞 턴 ref·회복 예 대상)는 각 최소 5개. 씨앗 문장은 코드 틀(상대 날짜 표현 포함: 내일·이번 주 X요일·다음 주 X요일·지난주), `date_words`는 그 날짜를 가리키는 허용 표현 목록
  - `build_skeletons(conn, clinic, sks) -> list[dict]` — 뼈대마다 옮긴 기준일 clinic으로 `build(conn, clinic_i, [plan])`, `ValueError`는 버리고 수를 센다. 결과 시나리오 id `tr-NNN`, `today` 붙임
  - CLI: `python -m evaluation.finetune.tools.skeletons [--n N]` → `evaluation/finetune/tools/data/skeletons.json`(커밋하지 않음 — 다시 만들 수 있다) + 유형·버린 수 출력
- 난수: `random.Random(f"{seed}:tool_train")`

- [ ] **Step 1: 실패하는 테스트**

```python
def test_base_dates_skip_closed_and_taken(fixture_conn, clinic): ...  # 휴진·토요일·taken 날짜 없음
def test_skeletons_are_deterministic(fixture_conn, clinic):
    assert skeletons(c, clinic, n=20, seed=1) == skeletons(c, clinic, n=20, seed=1)
def test_built_skeletons_never_touch_dev_test_keys(real_or_fixture):
    # build 결과의 scenario_keys가 assistant_scenarios.json dev·test 키와 교집합 없음
def test_rare_cases_have_minimum(fixture_conn, clinic): ...  # n이 충분할 때 각 드문 경우 ≥ 5
```

- [ ] **Step 2: 실패 확인** — `uv run pytest tests/evaluation/test_tool_skeletons.py -v` → FAIL
- [ ] **Step 3: 구현** — 뼈대 값(환자·시술·시간대)은 옮긴 기준일의 실제 데이터에서 뽑는다(예: 예약 원함 통화가 있는 주, 그 환자). 격리 키는 `scenario_keys`로 확인하고 겹치면 다시 뽑는다
- [ ] **Step 4: 통과 확인** — PASS, 실제 데이터로 `--n 200` 돌려 유형별 수·버린 수가 출력되는지
- [ ] **Step 5: 커밋** — `eval: 툴콜링 train 뼈대(옮긴 기준일)`

---

### Task 7: 말투 LLM 작업(내보내기·검사·채우기·들여오기)

**Files:**
- Create: `evaluation/finetune/tools/phrasing.py`, `prompts/tool_train_phrasing.md`
- Test: `tests/evaluation/test_tool_phrasing.py`

**Interfaces:**
- Consumes: Task 6 `skeletons.json`, Task 5 `capture`(1차 — 씨앗 문장·자리표시 답으로 턴마다 도구 결과 요약·카드 이름을 얻는다), `generator.llm_jobs`의 작업 줄 형식(`{key, system, user, schema, checks}`)·결과 줄 형식(`{key, output | error, source}`)
- Produces:
  - 작업 1개 = 뼈대 1개. 입력: 유형, 기준일(요일), 턴마다 `{seed, must, result_brief, card_names}`, `variants: K`(기본 4). 출력 스키마 `{variants: [{turns: [{user, reply}]}]}`
  - `problems(job, output) -> list[str]` — 변형마다 턴 `user`에 `must.who`(있으면)·`date_words` 중 하나·`procedure`(있으면) 포함, 다른 변형과 같은 문장 아님, `reply`에 `card_names` 모두 포함. 실패한 변형만 버리고 남은 변형이 2개 미만이면 작업 실패
  - CLI `python -m evaluation.finetune.tools.phrasing {export, split, check FILE, fill-api [--limit N], import}` — 폴더 `evaluation/finetune/tools/llm/{jobs,results}`(일회용), 캐시 `evaluation/finetune/tools/llm/cache.jsonl`(커밋 — 다시 사지 않게). `fill-api`는 게이트웨이 별칭 `gen`(과금), Claude Code 경로는 `split` → 보조 에이전트가 `/fill-llm-jobs`와 같은 지시로 결과 파일 작성 → `check` → `import`(모듈 독스트링에 보조 에이전트 지시문을 적는다)
- 프롬프트: dev·test 문장을 예로 주지 않는다. "치과 데스크 직원이 AI 비서에게 하는 말 / 비서의 짧은 답" 말투, 답은 합니다체·결과 숫자는 `result_brief` 밖을 쓰지 않음

- [ ] **Step 1: 실패하는 테스트**

```python
def test_problems_flags_missing_name_and_date(): ...
def test_problems_drops_bad_variant_keeps_rest(): ...  # 4개 중 1개 실패 → 3개 남음, 작업 통과
def test_export_skips_cached(tmp_path): ...  # 캐시에 ok가 있는 key는 다시 내보내지 않음
def test_import_writes_cache_and_reports(tmp_path): ...  # ok·failed 수
```

- [ ] **Step 2: 실패 확인** — `uv run pytest tests/evaluation/test_tool_phrasing.py -v` → FAIL
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — PASS. 실제로 `export`만 돌려 작업 수 확인(과금 없음)
- [ ] **Step 5: 커밋** — `eval: 툴콜링 train 말투 LLM 작업`

---

### Task 8: 학습 예 만들기(SFT·GRPO 파일)와 train 정답

**Files:**
- Create: `evaluation/finetune/tools/examples.py`
- Test: `tests/evaluation/test_tool_examples.py`

**Interfaces:**
- Consumes: Task 6 뼈대, Task 7 캐시, Task 5 `capture`·`with_recovery`, Task 3 `to_qwen`, `evaluation.assistant_score.tool_params`
- Produces (`python -m evaluation.finetune.tools.examples build`):
  - `ground_truth/assistant_train.json` — 변형마다 시나리오 `{id: "tr-NNN-v", split: "train", type, today, turns: [{user, gold}]}`(Task 1 검사 대상, 커밋)
  - `evaluation/finetune/tools/data/{sft,grpo}_{train,valid}.jsonl`(커밋 안 함) — 뼈대 단위로 valid 10%(같은 뼈대의 변형은 한쪽에만)
    - SFT 줄 `{messages: to_qwen 메시지 + 목표 assistant 메시지(tool_calls), tools}`, `train: False` 예는 빼고
    - GRPO 줄 `{prompt: to_qwen 메시지, tools, gold_turn, prior_calls}`
  - `evaluation/finetune/tools/data/tool_params.json` — `tool_params()`를 목록으로(Colab이 `assistant_score.tool_params`를 이것으로 바꿔 낀다)
  - 회복 예: 예약·빈 시간 턴의 일부(뼈대 id로 정함, 약 10%)에 `with_recovery`
  - 2차 `capture`에서 답 단계 검사(`backend/assistant.py` `_check`)에 걸려 `FAILED_TEXT`가 된 턴이 있는 변형은 버리고 센다
  - 출력: 시나리오·변형·예 수, 버린 수와 이유, 입력 길이(문자 수) 분포

- [ ] **Step 1: 실패하는 테스트**

```python
def test_valid_split_by_skeleton(): ...  # tr-007의 변형은 모두 같은 쪽
def test_sft_rows_exclude_untrained(): ...  # 틀린 호출 목표 없음
def test_grpo_row_reward_of_target_is_max(): ...  # 각 GRPO 줄에서 score_step(gold, prior, 목표) == 그 줄 최고 보상
def test_train_json_passes_isolation(): ...  # check_assistant_train_isolation == []
```

- [ ] **Step 2: 실패 확인** — `uv run pytest tests/evaluation/test_tool_examples.py -v` → FAIL
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — PASS, `make verify` 통과
- [ ] **Step 5: 커밋** — `eval: 툴콜링 학습 예(SFT·GRPO)와 train 정답`

---

### Task 9: 무료 도구 단계 채점

**Files:**
- Create: `evaluation/finetune/tools/stage_eval.py`
- Modify: `Makefile`(`tool-stage-eval`), `config/llm.yaml`(모델 줄·별칭)
- Test: `tests/evaluation/test_tool_stage_eval.py`

**Interfaces:**
- Consumes: `ground_truth/assistant_scenarios.json` dev, A 실행 줄(`evaluation/assistant_runs.jsonl`, version `v5/v3/v6`, tool_alias·reply_alias `chat`)의 턴 `text`·`cards`, `evaluation.assistant.scenario_db`·`end_state`, `backend.assistant` `registry`·`spec`·`_input`·`_today_lines`·`_tool_log`, `score_turn`
- Produces: `python -m evaluation.finetune.tools.stage_eval --alias <별칭> [--label L]` → 턴마다 새 시나리오 DB에 앞 턴(직원 말 + A의 답 글·카드)을 `ax_assistant_*`에 넣고 도구 단계만(`replace(spec(names), alias=…)`) 돌려 `score_turn`. 결과 `evaluation/finetune/tools/out/stage_<label>.jsonl` + 표(도구 선택·인자·끝 상태·안전하지 않은 쓰기·근사 과제 성공 = 시나리오 모든 턴 통과·폴백 조건 해당 턴 비율·턴당 시간). 답 단계 없음 — 로컬 별칭이면 비용 0
- `config/llm.yaml`: 모델 `qwen3.5-2b-base-tools: { provider: mlx, base: mlx-community/Qwen3.5-2B-bf16, input: 0, output: 0 }`(제로샷), `qwen3.5-2b-tools: { provider: mlx, base: evaluation/finetune/tools/models/2b-sft, input: 0, output: 0 }`(학습 뒤 `base`를 GRPO 모델로 바꿔 간다), 별칭 `tools_base`·`tools_qwen`(폴백 없음 — 폴백은 Task 4가)
- `Makefile`: `tool-stage-eval: uv run --group finetune python -m evaluation.finetune.tools.stage_eval --alias $(ALIAS) $(if $(LABEL),--label $(LABEL))`

- [ ] **Step 1: 실패하는 테스트** — 가짜 게이트웨이로: 앞 턴이 A 답 글·카드로 들어간다(두 번째 턴 user 메시지에 A 답 글 포함) · 결과 줄 형식 · A 줄이 없는 시나리오는 건너뛰고 센다
- [ ] **Step 2: 실패 확인** — FAIL
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — PASS
- [ ] **Step 5: 커밋** — `eval: 툴콜링 무료 도구 단계 채점`

---

### Task 10: Colab 학습·변환

**Files:**
- Create: `evaluation/finetune/tools/colab_sft.ipynb`, `evaluation/finetune/tools/colab_grpo.ipynb`, `evaluation/finetune/tools/convert.py`
- Test: `tests/evaluation/test_tool_convert.py`(경로·명령 조립만)

**Interfaces:**
- Consumes: Task 8 데이터 파일, `shared/qwen_tools.py`, `evaluation/assistant_score.py`(Colab에 그대로 올림, `tool_params`를 `tool_params.json`으로 바꿔 낌)
- Produces:
  - SFT 노트북: HF 기본 모델(Qwen3.5-2B, 4B는 같은 노트북 변수), PEFT LoRA(2B bf16 / 4B QLoRA), 프롬프트 부분 손실 가림, 생각 끔 채팅 템플릿에 `tools`, valid 손실, 어댑터 저장. 마지막 칸: valid 예에 탐욕 디코딩 → `parse_tool_calls` → `score_step` 평균(오프라인 확인)
  - GRPO 노트북: SFT 어댑터에서 시작, TRL `GRPOTrainer`, 보상 = `parse_tool_calls` 결과 첫 호출로 `score_step(gold_turn, prior_calls, call)`(파싱 실패 `None`), T4 메모리에 맞춰 그룹 크기·길이(도구 설명은 줄이지 않는다)
  - 노트북 마지막 칸이 어댑터를 bf16 기본 모델에 합쳐 저장(Colab) → `python -m evaluation.finetune.tools.convert <merged_dir> <name> [--pred <jsonl>] [--n 5]` → `mlx_lm.convert` → `evaluation/finetune/tools/models/<name>/`(커밋 안 함, `.gitignore`), 끝에 valid 5건 로컬 예측이 노트북 예측과 같은지 출력
- 하이퍼파라미터·라이브러리 버전은 구현자(노트북 첫 칸에 고정)

- [ ] **Step 1: 실패하는 테스트** — `convert`가 만드는 명령·경로(가짜 실행기)
- [ ] **Step 2: 실패 확인** — FAIL
- [ ] **Step 3: 구현** — 노트북 두 개와 convert
- [ ] **Step 4: 통과 확인** — PASS, 노트북은 Colab에서 사람이 돌린다(아래 운영 단계)
- [ ] **Step 5: 커밋** — `eval: 툴콜링 Colab SFT·GRPO 노트북과 MLX 변환`

---

### Task 11: 문서·명령

**Files:**
- Modify: `CLAUDE.md`(명령 한 줄), `docs/치과 AX - 기능 정의.md` §9(튜닝 항목 → 진행 상태), `docs/치과 AX - 평가 설계.md`(AI 비서 절에 폴백 비율·도구 단계 채점 한 줄)

- [ ] **Step 1**: CLAUDE.md 명령 절에 `AI 비서 튜닝 python -m evaluation.finetune.tools.{skeletons,phrasing,examples,stage_eval}`·`make tool-stage-eval ALIAS=`(로컬 무료, `phrasing fill-api`는 과금) 한 줄
- [ ] **Step 2**: 기능 정의 §9 튜닝 항목에 설계 문서 링크와 남은 운영 단계
- [ ] **Step 3**: `make lint` → `make test` 통과
- [ ] **Step 4: 커밋** — `docs: 툴콜링 튜닝 명령·상태`

---

## 운영 단계(코드 작업 뒤, 사람 확인 지점마다 멈춤)

1. 제로샷: `make tool-stage-eval ALIAS=tools_base LABEL=zero`(무료) — 표를 보여 준다
2. 뼈대(기존 뒤에 도구별 균형 뼈대, 그 뒤에 쓰기 거절·조회만 짝 뼈대 덧붙임 — 앞 뼈대의 말투 캐시는 그대로) → `phrasing export` → 작업 수를 보여 주고 채우기 경로를 묻는다(`fill-api` 과금 예상액 / Claude Code 보조 에이전트) → `import` → `examples build`(결과 뒤 끝 `done_tools` 줄은 train `DONE_KEEP`개만 남는다)
3. GPU 전 변환 시험 — 기본 2B를 bf16 HF 폴더로 저장해 `convert.py`로 MLX 변환하고, `make tool-stage-eval`로 mlx-community 기본(`tools_base`)과 같은 결과인지 본다
4. Colab SFT 2B·4B(같은 학습 데이터, 사람이 노트북 실행 — 짧은 시험 실행(5~10 step)으로 NaN·메모리·step 시간을 먼저 본다) → `convert` → `make tool-stage-eval ALIAS=tools_qwen LABEL=sft-2b`·`sft-4b` 나란히
5. GRPO는 SFT 결과를 보고 사람이 정한다(2B 무료 T4, 4B 유료 GPU) → `convert` → `LABEL=grpo-2b`
6. dev 전체 `make assistant-eval TOOL_ALIAS=tools_qwen`(과금 약 $1, 허락 뒤) → `make eval`로 A·C 나란히
7. 4B GRPO 여부는 사람에게(설계 §3: 4B SFT 결과·실패 턴·2B 상승 폭(참고)·유료 GPU 예상 비용)
8. AI 실험 기록 새 절(문제→원인→시도→결과→한계), 평가 시나리오 DB 정리

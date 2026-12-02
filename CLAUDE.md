# dental-clinic-ai (치과 AX)

동네 치과 AX 포트폴리오 프로젝트. 가상 데이터(미니 EMR + 통화·문서·문자 + 정답)로 통화 분류·판정과 자동 개선·RAG 챗·진료 준비표와 업무 에이전트를 구현한다.

## 설계 문서
규칙·절차의 원본 — 코드와 어긋나면 문서를 먼저 확인한다. 단 **값**(숫자·enum·컬럼·인덱스)은 `generator/master.py`·`shared/source_schema.sql`·`shared/app_schema.sql`·`ground_truth/schema.sql`·`config/generator.yaml`이 원본이고(verify 허용치·기준값은 `generator/verify/`, 채점 상수는 `evaluation/metrics.py`, 검색 상수는 `backend/rag_index.py`·`backend/rag_search.py`) 문서는 이름으로 가리킨다.

- `docs/치과 AX - 기능 정의.md` — 무엇을 만드나, `make gate` 기준
- `docs/치과 AX - 가상 데이터 생성 설계.md` — `emr_*`·`fin_*`·생성기 적재 `ax_*` 스키마, 생성 규칙, `make verify` 검사 목록 (생성기가 읽음)
- `docs/치과 AX - 앱 설계.md` — 앱 `ax_*` 테이블, 도구 시그니처, 고정 쿼리, 앱 기술 선택, 화면 (backend·frontend가 읽음)
- `docs/치과 AX - 평가 설계.md` — 지표, 채점, 정답 저장소(`truth_*`) 테이블 정의
- `docs/치과 AX - 전환의 의미.md` — 전환 전후 업무 변화 (배경, 구현 스펙 아님)
- `docs/치과 AX - AI 실험 기록.md` — AI 품질 실험의 문제·원인·시도·수치·한계 (구현 스펙 아님, 설계 문서에 경위를 넣지 않는 대신 여기에)
- `docs/치과 AX - 프로젝트 소개.md` — 비개발자용 한 장 소개 (구현 스펙 아님)
- `docs/치과 AX - 기술 소개.md` — 포트폴리오용 기술 소개: 기술 스택·데이터 규모·기능별 AI·구조·보여 주는 것 (구현 스펙 아님)

## 폴더
- `generator/` 데이터 생성기 + verify (테스트는 `tests/generator/`, 게이트웨이는 `tests/shared/`, 평가는 `tests/evaluation/`, 앱 테스트는 `tests/backend/`에) · `shared/` 스키마·LLM 게이트웨이(`shared/llm.py`, 설정 `config/llm.yaml`)·앱 기준 날짜(`shared/clinic.py`) · `evaluation/` eval.py·튜닝 비교 tune.py·프롬프트 관문 prompt_gate.py·자동 개선 improve.py·AI 비서 시나리오 assistant.py
- `ground_truth/` 정답(truth.sqlite + JSON) · `data/` source.sqlite(생성기 출력)·app.sqlite(앱 테이블·FTS5·벡터) · `config/` 생성기·LLM 설정 · `generator/llm/` LLM 단계 캐시·작업(라벨이 들어 있어 `data/` 밖) · `prompts/` 프롬프트(앱은 버전 파일, 생성기는 작업당 파일 하나)
- `backend/` 에이전트 하네스(`backend/harness/`)·검색(`rag_index`·`rag_search`)·조회 도구(`query_tools`)·AI 비서(`assistant`·`assistant_tools`)·EMR 연동(`emr_bridge` — 예약·종이 차트 이관 쓰기는 여기서만)·FastAPI 앱(`backend/api.py`) · `frontend/` Next.js(Tailwind + shadcn/ui) · `demo/paper_charts/` 종이 차트 이관 샘플
- `.claude/` Claude Code 설정 — `agents/`(리뷰어·문서 점검, 읽기 전용 훅), `commands/`(`/fill-llm-jobs`), 훅 `settings.json` → `hooks/guard.py`(막기·확인 창·알림 목록은 그 모듈 독스트링, 테스트 `tests/test_claude_hooks.py`)·권한 허용 목록

## 절대 규칙
- `backend/`는 `ground_truth/`·`generator/`·`evaluation/`를 참조하지 않는다 (`tests/test_no_ground_truth_import.py`가 검사)
- 정답은 `data/`(source.sqlite·app.sqlite)에 한 줄도 넣지 않는다
- 프롬프트 관문과 자동 개선 루프는 `evaluation/`에서만 돌고 test 분할을 읽지 않는다. 개선 에이전트의 실행 기록은 `app.sqlite`에 쓰지 않고 앱에는 라벨 없는 집계·실수 후보만 넘긴다. 관문 기준 수정과 `--split test` 실행은 사람만(평가 설계 §2.7)
- 앱의 도구 설명·권한·훅·정책·입력 제한 변경은 개선 에이전트가 후보·재현 테스트까지만, 반영은 사람이 승인한다. 안전장치를 푸는 변경은 자동으로 만들지 않는다(평가 설계 §2.7)
- AI 비서의 쓰기(예약)는 `backend/emr_bridge.py`만 하고 `emr_*`에는 쓰지 않는다 — `ax_emr_writes`에만. 승인은 사람(`POST /assistant/drafts/{id}/approve`), 에이전트 도구에는 승인이 없다. 승인된 AX 예약을 합쳐 읽는 곳은 기능 정의 §4 AI 비서, 평가 경로는 원본만 읽는다
- 테이블 접두어는 소속 시스템 기준: `emr_` 전자차트 원본 · `fin_` 재무 원본 · `ax_` AX 시스템 · `truth_` 정답(별도 DB). `emr_`·`fin_`은 backend가 쓰지 않는다(가상 데이터 생성 설계 §0)
- 시드 고정(`config/generator.yaml`), 생성기는 단계마다 `seed`와 단계 이름으로 따로 만든 난수 생성기를 쓴다 — 단계를 더해도 기존 결과가 그대로(가상 데이터 생성 설계 §5.1)
- 데이터 상태(가상 데이터 생성 설계 §0)가 **고정**이면 기존 `emr_*`·`fin_*`를 수정하지 않고 추가 데이터는 새 테이블이나, 기존 행을 바꾸지 않는 새 단계로(번호 체계·분할을 따로 — 예: 어려운 통화 `hc-`). **재설계**로 여는 것은 사람이 정하고, 다시 고정하기 전에 전체 재생성·`make verify`·RAG 평가셋 재확인
- 정형(코드) 단계를 고치면 그 뒤 LLM 입력이 바뀐 건의 캐시가 다시 나간다(앞 단계일수록 넓게) — 고치기 전에 `make data`로 나갈 작업 수를 확인(단계 순서는 가상 데이터 생성 설계 §5.1)
- verify 검사를 생성 코드보다 먼저 작성한다 (TDD)
- 분류기의 통화 입력은 `transcript`·`direction`만(`backend/classify.py` `classify`)
- 병원 상수(시술·영업시간·스케일링 규칙)는 `generator/master.py`에만(하루 상한만 `config/generator.yaml` `visits_per_day`). 생성기·verify·테스트 모두 여기서 읽는다, backend는 생성기가 적재한 `source.ax_master_values`로 읽는다
- 문서에만 있는 생성 값을 코드로 옮기면 문서에서 지우고 코드 이름으로 가리키거나, 남기면 `tests/generator/test_doc_sync.py`에 비교를 더한다

## 명령
과금하는 명령은 (과금), 실패·빠진 건만 다시 도는 명령은 (이어 돎). 인자·동작은 Makefile 주석과 원본 모듈 독스트링.
- `uv sync` — lock 커밋 필수(Faker 버전이 이름 결정성에 영향), 파이썬은 uv 관리 빌드만(sqlite-vec이 확장을 연다). 그룹: `generator`·`backend`·`dev`, Qwen 파인튜닝은 `finetune`, 랭그래프 비교는 `langgraph`(둘 다 기본 아님 — `uv run --group …`)
- `make data` / `make verify` / `make test` — 테스트는 같은 생성을 임시 폴더에 돌린다(병렬, 작업자 수 `JOBS=`). `make data FAKE_LLM=1`은 가짜 게이트웨이
- LLM 단계: `make data`가 캐시에 없는 건을 `generator/llm/jobs/`로 내보내고 멈춤 → `make llm-fill-api TASK=…`(과금) 또는 `/fill-llm-jobs` → `make llm-import` → `make data`. 옛 캐시 줄은 `make llm-prune`
- `make index EMBEDDING=<모델>` — 검색 색인(과금, 이어 돎, 앱 설계 §3), `make data`와 따로
- `make dev` — 앱(API 8000 + 화면 3000, 검색은 색인이 있어야). `make e2e` — 화면 Playwright(로컬 전용, 켜 둔 `make dev`와 따로 `.next-e2e`로 띄운다)
- `make fmt` / `make lint` — 파이썬 ruff, 프론트 ESLint·Prettier·tsc
- `make eval` — dev 평가 리포트(`evaluation/eval.py`, 저장된 결과로 채점 — 검색 절은 질문 임베딩 API를 부른다). test는 `python -m evaluation.eval --split test --section …`(사람)
- `make gate` — 코어 합격 기준(기능 정의 §6), 마지막 dev 평가는 (과금), `make dev`를 끄고
- ① `make classify V=`(과금, 이어 돎) / `judge V=`(로컬 Qwen, 이어 돎) / `disagreements A= B=`(`backend/classify_batch.py`) · `make autoclose` / `auto-policy KIND= ON=1|0`(`backend/autoclose.py`)
- ① `make hard-label`(과금, 이어 돎) / `hard-review` — 어려운 통화 정답 라벨(`evaluation/hard_labels.py`, 평가 설계 §2.1)
- ① `make trust-eval`(과금, 이어 돎, 입력 신뢰 경계 `evaluation/input_trust.py` — 판정기 확인 `check-judge` 먼저, test는 `python -m evaluation.input_trust run --split test`(사람))
- ① `make followups`(과금, `backend/followup.py`) · `make action-label`(과금, 이어 돎) / `action-audit`(`evaluation/call_actions.py`) · `make followup-eval`(과금, 이어 돎, `evaluation/followup.py` — test는 `python -m evaluation.followup run --split test` 뒤 `python -m evaluation.eval --split test --section followup`(사람))
- ② `make blind-judge A= B= V=`(과금, 이어 돎, 평가 설계 §2.4) · `make gold-arbitrate`(과금, 이어 돎) / `gold-audit`(평가 설계 §2.3) · `make prompt-gate A= B= ITEM=`(과금, 이어 돎, 평가 설계 §2.7 — 같은 기준에 후보 `metrics.GATE_ATTEMPTS`개까지)
- ② `make improve TASK=classify ITEM=has_todo`(과금, 평가 설계 §2.7 — 개선 에이전트가 재료 오류로 후보를 쓰고 관문에 넣는다, `evaluation/improve.py`. 먼저 `python -m evaluation.improve run --plan`. 넘으면 대기 버전, 전환은 사람이 `make classify V=<대기 버전>`. 관문 밖 어려운 통화 점검은 `python -m evaluation.improve hard-check --a <기준> --b <후보>`(과금, 저장된 벌 재사용))
- ④ `make prep [DATE=] [NO_BATCH=1]`(과금, 이어 돎, `backend/prep.py`)
- ⑤ `make claim-check [SCOPE=all] [NO_BATCH=1]`(과금, 이어 돎, `backend/claim_check.py`) · `make claim-check-sample [N=] [BATCH=1]`(과금, 이어 돎, dev 고정 표본 — 프롬프트 고칠 때) / `claim-check-dev [NO_BATCH=1]`(과금, 이어 돎, dev 전부 — 버전을 정한 뒤, `evaluation/claim_check.py`) · `make claim-omission [SCOPE=all] [NO_BATCH=1]`(과금, 이어 돎, ⑤-2b 추가 처치 누락 `backend/claim_omission.py`) · `make claim-evidence [SCOPE=all] [NO_BATCH=1]`(과금, 이어 돎, ⑤-3 서류 사유 차트 문장) · `make claim-appeal-dev`(과금, 이어 돎, ⑤-4 재심 사유서 dev 초안 `evaluation/claim_appeal.py` — 채점은 `make eval`, test는 `python -m evaluation.claim_appeal run --split test`(사람)) · `make claim-qa-draft`(과금, 이어 돎) / `claim-qa-review`(사람, 브라우저) — ⑤-3 청구 기준 질문(`evaluation/claim_qa.py`, test는 `python -m evaluation.claim_qa score --split test`(사람)) · `make claim-omission-cases`(과금, 이어 돎, 합성 사례 문장) / `claim-omission-synth`(과금, 이어 돎, 합성 dev — test는 `python -m evaluation.claim_omission synth·real --split test`(사람))
- `make nightly [PLAN=1] [NO_BATCH=1] [FORCE=1]`(과금, 이어 돎, `backend/nightly.py` — 고정 순서로 모든 화면의 AI 결과를 최신으로. `PLAN=1`은 LLM 없이 단계별 건수·에이전트 예상 비용, Batch는 하루 상한 밖이라 첫 실행·버전 교체 전에 본다. `FORCE=1`은 죽은 실행이 남긴 running 행을 넘긴다)
- ⑥ `make report [NO_BATCH=1]`(과금, 이어 돎, `backend/report.py` — 채점은 `make eval`)
- ⑧ 랭그래프 비교 `uv run --env-file .env --group langgraph python -m evaluation.langgraph_recon run [--plan]`(과금, 이어 돎 — ⑧-1 조사 에이전트를 랭그래프로, dev만) / `… score`(무료, 하네스와 나란히)
- ⑧ `make recon [MONTHS="2026-08 2026-09"] [NO_BATCH=1]`(과금, 이어 돎, `backend/recon_agent.py` — 채점은 `make eval`, test는 test 달 `MONTHS=` 실행 뒤 `python -m evaluation.recon score --split test`(사람)) · `make expense-ai [MONTHS=] [NO_BATCH=1]`(과금, 이어 돎, `backend/expense_agent.py` — 채점은 `make eval`, test는 test 달 `MONTHS=` 실행 뒤 `python -m evaluation.expense score --split test`(사람))
- 종이 차트 이관 `make paper-charts`(샘플 PNG, 과금 없음) — 읽기는 화면 `/chart-ocr`에서(과금 — 업스테이지 OCR `.env` `UPSTAGE_API_KEY` + 정리 `chart_ocr` 별칭, `backend/chart_ocr.py`)
- AI 비서 `make assistant-eval`(과금, 이어 돎, dev 시나리오 `evaluation/assistant.py` — `SPLIT=dev2`(확장 평가셋, 툴콜링 합격 판정)·`TOOL_ALIAS=`·`REPLY_ALIAS=`·`BASELINE=1`·`PLAN=1`(무료, 수만)·`RERUN_MODEL=1`(같은 별칭의 모델이 바뀐 줄을 다시 — 별칭은 체크포인트마다 따로, 이름 규칙 `config/llm.yaml`), 채점은 `make eval`, test·test2는 각각 `python -m evaluation.assistant run --split test|test2` 뒤 `score --split test|test2`(사람)) · 정답 `python -m evaluation.assistant_scenarios build|check`(확장 평가셋 `evaluation.assistant_scenarios2`)
- AI 비서 툴콜링 튜닝 `python -m evaluation.finetune.tools.{skeletons,phrasing,examples,audit,stage_eval,convert,grpo_pool,grpo_pick}`(`phrasing export|split|check|fill-api|import` — `fill-api`만 과금, 이어 돎) · `make tool-stage-eval ALIAS=… [LABEL=…]`(로컬 무료, 도구 단계 채점 — 과금 별칭은 `--yes-paid`) · 올리기 전 `audit` 통과 · Colab SFT·GRPO는 사람이 `colab_sft.ipynb`·`colab_grpo.ipynb` 실행 뒤 `convert <merged_dir> <name>`(맞춰 보기만 다시 `--compare-only`) — 모델마다 `config/llm.yaml`에 모델 줄·별칭을 새로 두고 `make tool-stage-eval ALIAS=<그 별칭>`, 올리기 전 `grpo_pick check <앞 차수 모델>`·GRPO 전 `grpo_pool build a|c`(문제 묶음) 뒤 `grpo_pick pick <SFT 모델> --pool`(둘 다 로컬 무료, 이어 돎 — 학습 줄이 바뀐 예측은 줄 해시로 다시 낸다) · 평가셋 확장 환자 `python -m evaluation.assistant_reserve build|check`(다시 뽑으면 학습 데이터도 다시) (설계 `docs/superpowers/specs/2026-11-18-tool-tuning-design.md`)

## 코드 컨벤션
- Python은 **PEP 8**을 ruff로 지킨다(설정 `pyproject.toml` `[tool.ruff]` — 코드 99자, 한국어 독스트링·주석은 줄 길이 검사 제외). 코드를 고치면 커밋 전 `make fmt` → `make lint` → `make test`. 동작 없는 일괄 정리 커밋은 `.git-blame-ignore-revs`에 넣는다(로컬은 `git config blame.ignoreRevsFile .git-blame-ignore-revs`)
- 표준에 없는 이 프로젝트 관례:
  - 주석·독스트링은 한국어로, 규칙의 근거 문서 절을 가리킨다(예: `평가 설계 §3.2`). 모듈 첫 독스트링에 하는 일과 원본 문서
  - 값은 직접 쓰지 않고 `generator/master.py`·`config`·스키마의 이름으로 읽는다(위 절대 규칙)
  - verify 검사는 `check_*(conn, ctx) → 위반 행 목록`, 독스트링이 실패·경고 때 출력되는 규칙 설명
  - DB는 sqlite3에 SQL 그대로(ORM 없음)
- Next.js: ESLint `next/core-web-vitals`, TypeScript strict, Prettier. 컴포넌트 `PascalCase`, 훅 `useX`. 색·모서리·글꼴·그림자는 `frontend/app/globals.css` 토큰으로만 쓰고(직접 hex·임의 값·Tailwind 기본 색 이름 금지), 부품은 `frontend/components/ui/`(shadcn)만 쓴다 — 모양이 더 필요하면 그 파일에 variant를 더한다(예외: 전환 전 EMR 창 안은 옛 프로그램 부품 `components/emr/emr-ui.tsx`, 색은 `--emr-*` 토큰)

## 깃
- 브랜치는 작업 묶음마다 `feat/<묶음>`(예: `feat/eval-set`) — main에서 따고, PR 머지 뒤 main에서 다음 브랜치
- 커밋 메시지는 `<영역>: <무엇>` + 본문 글머리. 영역: `generator` · `eval` · `backend` · `frontend` · `docs` · `claude`(`.claude/` 설정) · `chore`(도구·의존성) · `style`(동작 없는 정리)
- `git add`는 파일 이름으로 — 폴더 단위·`-A` 금지(임시 파일이 섞이지 않게)
- PR은 `.github/pull_request_template.md`, CI(`.github/workflows/ci.yml`)가 `make lint`(파이썬·프론트)·`make test`·프론트 빌드를 따로 동시에 돌린다

## 현재 단계
다음 할 일은 `docs/치과 AX - 기능 정의.md` §9.

---

## Coding Guidelines

Behavioral guidelines to reduce common LLM coding mistakes.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

### 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

### 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

### 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

### 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

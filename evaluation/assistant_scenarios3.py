"""AI 비서 평가셋 dev3(150) — ground_truth/assistant_scenarios3.json을 만든다(4B RL 설계 §9.2).
dev2 빌더(evaluation/assistant_scenarios2.py)의 모양 함수·정답 계산(_turn)을 그대로 쓰고 문장만 dev3용으로 바꾼다.

- 환자: ground_truth/assistant_reserved.json의 holdout dev3(evaluation.assistant_reserve.holdout_patients — 5차 줄에 안
  나온 환자, 설계 §9.1)만. 날짜는 dev 쪽(dev·dev2와 함께), 늦은 창은 EXT_LATE["dev2"]와 같다
- 문장: evaluation/assistant_scenarios3_text.py(TEMPLATES3·FILLERS3·LIST_CLAIMS3·AMBIG_ANSWERS3·TOPIC_TEXT3·DOC_ASKS3·
  DOC_LOOKUP3) — dev·test·dev2·test2 문장을 본 적 없는 새 에이전트가 형식 명세만 받아 쓴다(§6.3 177행). 6차 SFT·묶음·
  검증 줄·시험지·dev2 문장과 skeletons.SIMILAR 이상 닮은 채움은 그 뼈대를 버리고 다음 후보로(정답이 안 서는 뼈대와 같게)
- 수: 목표는 EXT_SHAPE_COUNTS["dev3"]. holdout 환자로 못 만드는 모양(목록 뒤 모양 — 목록에 나오는 환자는 5차 줄에
  나온다 — 와 이름 묶음 수만큼인 동명이인)은 만들 수 있는 만큼, 모자란 합은 아직 더 만들 수 있는 모양에 목표 비율로
  최대 나머지로 나눈다(extra_wants — 같은 턴 수 모양 먼저, 각 모양이 실제로 만든 수가 상한, 앞 차례에 만든 것은 그대로 두고
  이어서 더 만든다, 더 둘 곳이 없을 때까지). 목록 모양은
  dev2가 잰다
- L1·L2 주제는 dev2 주제 표의 호출을 다른 날·주·달·환자로 두 번(라운드)까지, 문서 주제 셋을 더한다(DOC_TOPICS_EXTRA3 — D1 하나·D2 둘)
- 난수는 config/generator.yaml seed + STAGE + dev3 + 이름. check는 dev3 흩기 표·모양/유형별 목표 대 실제를 찍는다

  python -m evaluation.assistant_scenarios3 build            # JSON 쓰기(holdout·6차 비교 줄이 있어야)
  python -m evaluation.assistant_scenarios3 check            # 다시 계산해 JSON과 같은지 + 검사 + 표
  python -m evaluation.assistant_scenarios3 export <파일>    # dev3 문장을 턴 순서대로 — 사람이 읽기
"""

import argparse
import json
import math
import re
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from evaluation import assistant_scenarios2 as s2
from evaluation import assistant_scenarios3_text as text
from evaluation.assistant_reserve import HOLDOUT_SCALE, _seed, largest_remainder
from generator.paths import output_paths
from generator.verify.assistant_scenarios import (
    EXT_FILE,
    EXT_FILE3,
    EXT_SHAPE_COUNTS,
    EXT_SHAPE_TYPES,
    R6_DIR,
    RESERVED_FILE,
    check_assistant_ext_isolation,
    check_assistant_ext_scenarios,
)
from shared.clinic import Clinic, load_clinic

STAGE = "assistant_scenarios3"  # 난수 단계 이름
SPLIT = "dev3"
# 모양 → 턴 수(dev2에서 잰 많은 쪽). B5a·F4는 dev3에서 더 받는 몫이 두 턴(목록 뒤 B5a는 자리가 없고 F4 셋 턴은
# 많아야 둘) — 몫 다시 나누기가 같은 턴 수 모양에 먼저 나눠 턴 구성을 목표에 가깝게 둔다
SHAPE_TURNS3 = {s: 3 if s in ("B2", "B4", "B5c") else 2 for s in EXT_SHAPE_COUNTS[SPLIT]}
REALLOC_ROUNDS = 12  # 더 만들기 차례 상한 — 넘으면 거기서 멈춘다
TOPIC_ROUNDS = 2  # L1·L2 주제 하나를 다른 값으로 쓰는 최대 횟수
# dev2 몫 × HOLDOUT_SCALE(최대 나머지, 합은 올림) — 초안 턴의 시술 말·군말
SAY_QUOTA3 = {
    SPLIT: largest_remainder(
        {k: v * HOLDOUT_SCALE for k, v in s2.SAY_QUOTA["dev2"].items()},
        math.ceil(sum(s2.SAY_QUOTA["dev2"].values()) * HOLDOUT_SCALE),
    )
}
FILLER_QUOTA3 = {
    SPLIT: largest_remainder(
        {k: v * HOLDOUT_SCALE for k, v in s2.FILLER_QUOTA["dev2"].items()},
        math.ceil(sum(s2.FILLER_QUOTA["dev2"].values()) * HOLDOUT_SCALE),
    )
}
# 문서 주제 더하기 — dev2 표만으로는 기존 평가셋 낱말을 빼면 D2 목표에 모자란다(청구·보험 낱말이 든 둘은 D2, 실란트는
# D1). 근거 문장은 문서 본문 그대로
# (질문 글은 DOC_ASKS3). check가 본문에서 찾는다
DOC_TOPICS_EXTRA3 = [
    {"shape": "D1", "doc": 61, "word": "실란트",
     "asks": [(None, "만 12세 이하인 어린이와 청소년이 대상입니다."),
              (None, "충치(우식)가 생기지 않은 건강한 어금니여야 합니다.")]},
    {"shape": "D2", "doc": 24, "word": "본인부담률",
     "asks": [(None, "급여 진료의 본인부담률은 30%입니다."),
              (None, "건강보험이 적용되지 않는 비급여 항목은 이 비율로 계산하지 않으므로")]},
    {"shape": "D2", "doc": 26, "word": "잇몸치료 건강보험",
     "asks": [(None, "이런 잇몸치료는 건강보험 급여 항목에 해당합니다."),
              (None, "실제로 치석제거를 받고 90일 안에 잇몸치료를 이어서 받는 분이 많습니다.")]},
]  # fmt: skip

# ── 문장 자리 규칙 (작성 에이전트 형식 명세·테스트가 읽는다) ─────────────────────────
DT, PROC, TIME = {"dt_e", "dt_ro"}, {"proc", "proc_eul", "proc_ro"}, {"time_e", "time_ro"}
# 틀 자리 → 꼭 하나씩 담을 묶음들(묶음 안에서 정확히 하나). 묶음 밖 자리는 못 쓴다
SLOT_GROUPS = {
    "list_calls": [{"week"}],
    "list_unbooked": [{"week"}],
    "nth_book": [{"nth"}, DT, PROC],
    "name_book_list": [{"name"}, DT, PROC],
    "name_book": [{"name"}, DT, PROC],
    "this_book": [DT, PROC],
    "again_book": [DT, PROC],
    "date_answer": [DT],
    "card_chart": [{"chart"}],
    "name_lookup": [{"name"}],
    "chart_pick": [{"chart", "birth"}],
    "nth_lookup": [{"nth"}],
    "slot_ask": [{"name"}, DT, PROC],
    "time_pick": [TIME],
    "refuse_change": [],
    "this_more": [],
    "list_prep": [{"day"}],
}
MORE_TOOLS = ("find_calls", "query_claims")  # this_more 항목의 도구
# 자리마다 틀 최소 수 — dev3 몫(다시 나눈 뒤)으로 한 번 만들 때 그 자리를 부르는 수(잰 값) × 1.3(닮은 채움으로 버리는
# 몫) ÷ TEMPLATE_MAX_USES, 6 미만은 6(지금 안 쓰는 목록 자리는 4). 한 틀이 TEMPLATE_MAX_USES번을 넘지 않게
MIN_TEMPLATES3 = {
    "list_calls": 6, "list_unbooked": 4, "nth_book": 4, "name_book_list": 6, "name_book": 6,
    "this_book": 24, "again_book": 8, "date_answer": 6, "card_chart": 47, "name_lookup": 9,
    "chart_pick": 6, "nth_lookup": 4, "slot_ask": 18, "time_pick": 18, "refuse_change": 6,
    "this_more": 10, "list_prep": 6,
}  # fmt: skip
MIN_MORE_EACH = 4  # this_more 도구마다 최소 틀 수
MIN_FILLERS3 = 12  # 군말 최소 수(dev3 군말 턴 FILLER_QUOTA3 합 20 — 돌려 쓴다)
MIN_AMBIG3 = 6  # 애매한 시술 되묻기 답 틀 최소 수
MIN_LIST_CLAIMS3 = 2  # 청구 목록 종류마다 최소 문장 수
TOPIC_SUFFIXES = (
    "",
    "_eun",
    "_eul",
    "_i",
    "_ro",
)  # 주제 값 자리에 붙는 조사(은/는·을/를·이/가·으로/로)
JOSA = {"_eun": "은/는", "_eul": "을/를", "_i": "이/가", "_ro": "으로/로"}
# 주제 → (첫 턴, 둘째 턴) 꼭 담을 값 자리. 둘째 턴은 같은 값을 다시 말해도 된다(TOPIC_OPTIONAL)
TOPIC_FIELDS = {
    "l1_schedule": ({"day"}, set()),
    "l1_noshow": ({"day"}, set()),
    "l1_chips": (set(), set()),
    "l1_recon": ({"month"}, {"month2"}),
    "l1_claims": (set(), set()),
    "l1_prep": ({"day"}, {"day2"}),
    "l1_calls": ({"week"}, set()),
    "l1_patient": ({"chart"}, set()),
    "l2_balance_prep": ({"day"}, set()),
    "l2_balance_chart": ({"chart"}, {"day"}),
    "l2_balance_pick": (set(), {"chart"}),
    "l2_balance_count": ({"day"}, set()),
    "l2_caution": ({"day"}, {"chart"}),
    "l2_allergy": ({"chart"}, {"day"}),
    "l2_adjusted": (set(), {"chart"}),
    "l2_claims": ({"chart"}, set()),
    "l2_appeal": (set(), {"chart"}),
    "l2_calls": ({"week"}, set()),
    "l2_unbooked": ({"week"}, set()),
}
TOPIC_OPTIONAL = {"l2_calls": {"week"}, "l2_unbooked": {"week"}, "l1_calls": {"week"}}
FIXED_TOPICS = {"l1_chips", "l1_claims"}  # 값이 없어 한 번만 쓰는 주제


def fields(template: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", template))


# ── 문장 ─────────────────────────────────────────────────────


def ambiguous() -> dict[str, list[tuple[str, str]]]:
    """애매한 말 → [(되묻기 답, 등록 이름)] — 답은 AMBIG_ANSWERS3 틀에 등록 이름을 차례로 넣는다"""
    out, k = {}, 0
    for word, pairs in s2.AMBIGUOUS.items():
        out[word] = []
        for _, canon in pairs:
            out[word].append(
                (s2.fill(text.AMBIG_ANSWERS3[k % len(text.AMBIG_ANSWERS3)], proc=canon), canon)
            )
            k += 1
    return out


def doc_topics() -> list[dict]:
    """dev2 문서 주제 + DOC_TOPICS_EXTRA3, 질문 글은 DOC_ASKS3·DOC_LOOKUP3로(근거 문장·호출은 그대로)"""
    out = []
    for t in s2.DOC_TOPICS + DOC_TOPICS_EXTRA3:
        asks = text.DOC_ASKS3[t["doc"]]
        new = dict(t, asks=[(q, ev) for q, (_, ev) in zip(asks, t["asks"], strict=True)])
        if "lookup" in t:
            new["lookup"] = (text.DOC_LOOKUP3[t["doc"]], *t["lookup"][1:])
        out.append(new)
    return out


def topic_fill(template: str, **v) -> str:
    """주제 문장 — 값 자리마다 조사 붙은 꼴(TOPIC_SUFFIXES)도 만든다"""
    full = {}
    for k, x in v.items():
        full[k] = x
        for suf, pair in JOSA.items():
            full[k + suf] = x + s2.josa(x, pair)
    return re.sub(r"\s+", " ", template.format(**full)).strip()


# ── 재료 ─────────────────────────────────────────────────────


class Ctx3(s2.Ctx):
    """dev3 — 문장·몫·난수 단계만 다르다. refs(audit.probe_refs 꼴)가 있으면 닮은 채움의 뼈대를 버린다"""

    stage = STAGE
    filler_quota = FILLER_QUOTA3
    say_quota = SAY_QUOTA3
    name_mix: dict = {}  # 같은 이름 수 목표는 목록 뒤 예약(B1·B3)용 — dev3는 목록 모양이 없다
    today_splits = (SPLIT,)

    def __init__(self, *a, refs: dict | None = None, **kw):
        self.templates = text.TEMPLATES3
        self.fillers = text.FILLERS3
        self.list_claims = text.LIST_CLAIMS3
        self.ambiguous = ambiguous()
        self.doc_topics = doc_topics()
        self.refs = refs
        self.rejected = 0
        self.done: set = set()  # 앞 차례에 쓴 주제(이름#라운드)·문서 낱말 — 다시 만들지 않는다
        super().__init__(*a, **kw)

    def lookup_topics(self, charts):
        l1, l2 = lookup_topics3(self, charts)
        return [t for t in l1 if t[0] not in self.done], [t for t in l2 if t[0] not in self.done]

    def docs(self, shape, n, skip):
        return s2.shape_docs(self, shape, n, skip | self.done)

    def gold(self, turns):
        if self.refs and any(too_close(t["user"], self.refs) for t in turns):
            self.rejected += 1
            return None
        return super().gold(turns)


def too_close(sentence: str, refs: dict) -> bool:
    """비교 문장과 같거나 skeletons.SIMILAR 이상 닮음(audit.like_ref)"""
    from evaluation.finetune.tools.audit import like_ref

    return like_ref(sentence, refs) is not None


def lookup_topics3(ctx: Ctx3, charts: list[str]) -> tuple[list, list]:
    """L1·L2 주제 — dev2 주제 표(assistant_scenarios2._lookup_topics)와 같은 호출을 라운드마다 다른 날·주·달·환자로.
    문장은 TOPIC_TEXT3[주제][라운드]. 값이 안 서는 라운드는 뺀다"""
    sc = s2.sc
    rng = ctx.rng("topics")
    fut = ctx.order("lday", ctx.existing, rng)

    def has(day_, **more):
        return sc._has_result(
            ctx.run("query_schedule", {"date_from": day_, "date_to": day_} | more)
        )

    consults = [d for d in fut if has(d, type="consult")]
    pasts = [
        d for d in reversed(ctx.past) if has(d, status="noshow") and has(d, status="cancelled")
    ]
    it = iter(charts)
    l1, l2 = [], []
    for r in range(TOPIC_ROUNDS):
        d1, d2 = fut[(2 * r) % len(fut)], fut[(2 * r + 1) % len(fut)]
        week = ctx.weeks[-1 - r] if len(ctx.weeks) > r else None
        span = (
            {"date_from": week.isoformat(), "date_to": (week + timedelta(6)).isoformat()}
            if week
            else None
        )
        m = ctx.months
        months = (m[-1 - r], m[r]) if len(m) >= 2 * (r + 1) else None

        def day(d, tag, r=r):
            return s2._say_day(ctx, d, f"{tag}:{r}")[0]

        def wk(tag, r=r, week=week):
            style = "상대" if ctx.rng(f"{tag}:{r}").random() < 0.5 else "날짜"
            return s2.say_week(week, ctx.today, style)

        C = sc.C  # noqa: N806
        cs = [next(it, None) for _ in range(8)]
        q = lambda a, b, **more: {"date_from": a, "date_to": b} | more  # noqa: E731
        specs = {  # 주제 → (값, [호출 둘]) — 값이 없으면 None
            "l1_schedule": (lambda d: ({"day": day(d, "l1a")}, [C("query_schedule", **q(d, d)), C("query_schedule", **q(d, d), type="consult")]))(consults[r]) if len(consults) > r else None,
            "l1_noshow": (lambda d: ({"day": day(d, "l1b")}, [C("query_schedule", **q(d, d), status="noshow"), C("query_schedule", **q(d, d), status="cancelled")]))(pasts[r]) if len(pasts) > r else None,
            "l1_chips": ({}, [C("missed_patients", chip="noshow"), C("missed_patients", chip="other_clinic")]),
            "l1_recon": ({"month": f"{int(months[0][5:])}월", "month2": f"{int(months[1][5:])}월"}, [C("recon_days", month=months[0]), C("recon_days", month=months[1])]) if months else None,
            "l1_claims": ({}, [C("claim_items", kind="appeal_soon"), C("claim_items", kind="pre_claim_warning")]),
            "l1_prep": ({"day": day(d1, "l1c"), "day2": day(d2, "l1d")}, [C("prep_rows", date=d1), C("prep_rows", date=d2)]) if d1 != d2 else None,
            "l1_calls": ({"week": wk("l1e")}, [C("find_calls", **span), C("find_calls", **span, wants_appt=True)]) if span else None,
            "l1_patient": ({"chart": cs[0]}, [C("query_patient", chart_no=cs[0]), C("query_claims", chart_no=cs[0])]) if cs[0] else None,
            "l2_balance_prep": ({"day": day(d1, "l2a")}, [C("prep_rows", date=d1), C("missed_patients", chip="balance")]),
            "l2_balance_chart": ({"chart": cs[1], "day": day(d2, "l2b")}, [C("query_patient", chart_no=cs[1]), C("prep_rows", date=d2)]) if cs[1] else None,
            "l2_balance_pick": ({"chart": cs[2]}, [C("missed_patients", chip="balance"), C("query_patient", chart_no=cs[2])]) if cs[2] else None,
            "l2_balance_count": ({"day": day(d1, "l2i")}, [C("query_schedule", **q(d1, d1), has_unpaid_balance=True), C("prep_rows", date=d1)]),
            "l2_caution": ({"day": day(d2, "l2c"), "chart": cs[3]}, [C("prep_rows", date=d2), C("query_patient", chart_no=cs[3])]) if cs[3] else None,
            "l2_allergy": ({"chart": cs[4], "day": day(d1, "l2d")}, [C("query_patient", chart_no=cs[4]), C("prep_rows", date=d1)]) if cs[4] else None,
            "l2_adjusted": ({"chart": cs[5]}, [C("claim_items", kind="adjusted"), C("query_claims", chart_no=cs[5])]) if cs[5] else None,
            "l2_claims": ({"chart": cs[6]}, [C("query_claims", chart_no=cs[6]), C("claim_items", kind="pre_claim_warning")]) if cs[6] else None,
            "l2_appeal": ({"chart": cs[7]}, [C("claim_items", kind="appeal_soon"), C("query_claims", chart_no=cs[7])]) if cs[7] else None,
            "l2_calls": ({"week": wk("l2e")}, [C("find_calls", **span), C(sc.UNBOOKED, **span)]) if span else None,
            "l2_unbooked": ({"week": wk("l2g")}, [C(sc.UNBOOKED, **span), C("find_calls", **span)]) if span else None,
        }  # fmt: skip
        for key, spec in specs.items():
            if spec is None or (r and key in FIXED_TOPICS):
                continue
            vals, calls = spec
            alts = text.TOPIC_TEXT3[key]
            if r >= len(alts):
                continue
            pair = [(topic_fill(t, **vals), c) for t, c in zip(alts[r], calls, strict=True)]
            (l1 if key.startswith("l1") else l2).append((f"{key}#{r}", pair))
    return l1, l2


# ── 몫 다시 나누기 ───────────────────────────────────────────


def extra_wants(
    target: dict[str, int], have: dict[str, int], capped: set[str], turns: dict[str, int]
) -> dict[str, int]:
    """다음 차례에 더 만들 수 — 목표 합(150)에 모자란 만큼을 capped(바란 만큼 못 만든 모양) 밖 모양에 target 비율로
    최대 나머지(4B RL 설계 §9.2). 턴 수(turns)가 같은 모양끼리 먼저(턴 수 묶음마다 목표 합에 모자란 만큼), 남은 몫은
    턴 수와 상관없이. 둘 곳이 없으면 모두 0"""
    out = dict.fromkeys(target, 0)
    deficit = sum(target.values()) - sum(have.values())
    open_ = [s for s in target if s not in capped and target[s] > 0]
    for k in sorted({turns.get(s) for s in target}, key=str):
        group = [s for s in target if turns.get(s) == k]
        mine = [s for s in open_ if s in group]
        n = min(sum(target[s] for s in group) - sum(have[s] for s in group), deficit)
        if mine and n > 0:
            out = _add(out, target, mine, n)
            deficit -= n
    return _add(out, target, open_, deficit) if open_ and deficit > 0 else out


def _add(out: dict, target: dict, shapes: list[str], n: int) -> dict:
    total = sum(target[s] for s in shapes)
    add = largest_remainder({s: target[s] * n / total for s in shapes}, n)
    return {s: out[s] + add.get(s, 0) for s in out}


def build(
    conn, clinic: Clinic, base: list[dict], reserved: dict, seed, refs: dict | None = None
) -> tuple[list[dict], dict]:
    """dev3 시나리오와 정보 {passes: 만든 차례 수, rejected: 닮은 채움으로 버린 뼈대 수}. reserved =
    {"patients": {"dev3": …}, "extra": {"dev3": …}}(holdout에서 — reserved_from).
    첫 차례는 목표(EXT_SHAPE_COUNTS["dev3"])대로 만든다. 모자란 합은 다음 차례에 extra_wants로 나눠 **같은 재료
    상태에 이어서** 더 만든다 — 앞 차례에 만든 것은 그대로라 더 받은 모양이 다른 모양의 첫 몫을 빼앗지 않는다.
    바란 만큼 못 만든 모양은 더 받지 않는다(실제로 만든 수가 상한). 더 둘 곳이 없거나 합을 채우면 끝"""
    target = EXT_SHAPE_COUNTS[SPLIT]
    ctx = Ctx3(conn, clinic, SPLIT, seed, base, reserved, refs=refs)
    made: dict[str, list] = {s: [] for s in target}
    want, capped, passes = dict(target), set(), 0
    while any(want.values()) and passes < REALLOC_ROUNDS:
        passes += 1
        part = s2.make_shapes(ctx, want, base)
        for shape, items in part.items():
            made[shape] += items
            for _, metas in items:
                ctx.done |= {m["topic"] for m in metas if "topic" in m}
        capped |= {s for s in want if len(part[s]) < want[s]}
        want = extra_wants(target, {s: len(v) for s, v in made.items()}, capped, SHAPE_TURNS3)
    return s2.assemble(ctx, made, target), {"passes": passes, "rejected": ctx.rejected}


def reserved_from(data: dict) -> dict:
    """assistant_reserved.json → Ctx가 읽는 꼴(holdout dev3) — 없으면 ValueError"""
    hold = (data.get("holdout") or {}).get(SPLIT)
    if not hold:
        raise ValueError(
            "holdout dev3 없음 — python -m evaluation.assistant_reserve holdout 먼저(설계 §9.1)"
        )
    return {"patients": {SPLIT: hold["patients"]}, "extra": {SPLIT: hold["extra"]}}


# ── 비교 문장 ────────────────────────────────────────────────

R6_REF_FILES = ("sft_train.jsonl", "sft_valid.jsonl", "pool.jsonl", "hold.jsonl", "probe.jsonl")


def ref_texts(root: Path = R6_DIR, ext: Path | None = None) -> tuple[list[str], list[str]]:
    """닮음 비교 문장 — 6차 SFT·검증 줄·묶음·시험지 직원 말(data/r6) + dev2 문장. → (문장, 없는 파일)"""
    from evaluation.finetune.tools.audit import staff_texts

    ext = ext or output_paths()["assistant_scenarios"].with_name(EXT_FILE)
    texts = [
        t["user"]
        for s in json.loads(ext.read_text(encoding="utf-8"))
        if s["split"] == "dev2"
        for t in s["turns"]
    ]
    missing = []
    for name in R6_REF_FILES:
        p = root / name
        if not p.exists():
            missing.append(str(p))
            continue
        with p.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    texts += staff_texts(json.loads(line))
    return texts, missing


def refs_of(texts: list[str]) -> dict:
    from evaluation.finetune.tools.audit import probe_refs

    return probe_refs(texts)


# ── 검사 ─────────────────────────────────────────────────────


def text_items() -> list[tuple[str, str]]:
    """문장 모듈의 글 전부 (자리 이름, 글) — 자리 표시는 그대로"""
    t = text
    out = []
    for k, xs in t.TEMPLATES3.items():
        out += [
            (f"TEMPLATES3[{k}][{i}]", x[0] if isinstance(x, tuple) else x)
            for i, x in enumerate(xs)
        ]
    out += [(f"FILLERS3[{i}]", x) for i, x in enumerate(t.FILLERS3)]
    out += [(f"AMBIG_ANSWERS3[{i}]", x) for i, x in enumerate(t.AMBIG_ANSWERS3)]
    for k, xs in t.LIST_CLAIMS3.items():
        out += [(f"LIST_CLAIMS3[{k}][{i}]", x) for i, x in enumerate(xs)]
    for k, alts in t.TOPIC_TEXT3.items():
        for r, pair in enumerate(alts):
            out += [(f"TOPIC_TEXT3[{k}][{r}][{n}]", x) for n, x in enumerate(pair)]
    for k, xs in t.DOC_ASKS3.items():
        out += [(f"DOC_ASKS3[{k}][{i}]", x) for i, x in enumerate(xs)]
    out += [(f"DOC_LOOKUP3[{k}]", x) for k, x in t.DOC_LOOKUP3.items()]
    return out


def text_strings() -> list[str]:
    return [x for _, x in text_items()]


def format_problems() -> list[str]:
    """문장 모듈이 형식 명세(자리·수·도구)를 지키는지 — 빈 목록이면 통과"""
    bad = []
    for slot, groups in SLOT_GROUPS.items():
        items = text.TEMPLATES3.get(slot)
        if not items:
            bad.append(f"{slot}: 틀 없음")
            continue
        allowed = set().union(*groups)
        for i, t in enumerate(items):
            if slot == "this_more":
                if not (isinstance(t, tuple) and len(t) == 2 and t[1] in MORE_TOOLS):
                    bad.append(f"{slot}#{i}: (문장, 도구) 꼴이 아님")
                    continue
                t = t[0]
            f = fields(t)
            if f - allowed:
                bad.append(f"{slot}#{i}: 못 쓰는 자리 {sorted(f - allowed)}")
            for g in groups:
                if len(f & g) != 1:
                    bad.append(f"{slot}#{i}: {sorted(g)} 중 하나만 있어야")
        if len(items) < MIN_TEMPLATES3[slot]:
            bad.append(f"{slot}: 틀 {len(items)}개 — {MIN_TEMPLATES3[slot]}개 이상")
        if slot == "this_more":
            tools = Counter(t[1] for t in items if isinstance(t, tuple))
            if any(tools[x] < MIN_MORE_EACH for x in MORE_TOOLS):
                bad.append(f"{slot}: 도구마다 {MIN_MORE_EACH}개 이상")
        if slot == "chart_pick" and not any("{birth}" not in t for t in items):
            bad.append(f"{slot}: 생년월 없는 틀이 있어야")
    if len(text.AMBIG_ANSWERS3) < MIN_AMBIG3:
        bad.append(f"AMBIG_ANSWERS3: {MIN_AMBIG3}개 이상")
    if len(text.FILLERS3) < MIN_FILLERS3:
        bad.append(f"FILLERS3: {MIN_FILLERS3}개 이상")
    for i, t in enumerate(text.AMBIG_ANSWERS3):
        if len(fields(t) & PROC) != 1 or fields(t) - PROC:
            bad.append(f"AMBIG_ANSWERS3#{i}: 시술 자리 하나만")
    for k in ("appeal_soon", "adjusted", "pre_claim_warning"):
        got = text.LIST_CLAIMS3.get(k) or []
        if len(got) < MIN_LIST_CLAIMS3 or any(fields(t) for t in got):
            bad.append(f"LIST_CLAIMS3[{k}]: 자리 없는 문장 {MIN_LIST_CLAIMS3}개 이상")
    if any(fields(t) for t in text.FILLERS3) or not text.FILLERS3:
        bad.append("FILLERS3: 자리 없는 문장이어야")
    for key, need in TOPIC_FIELDS.items():
        alts = text.TOPIC_TEXT3.get(key) or []
        if len(alts) < (1 if key in FIXED_TOPICS else TOPIC_ROUNDS):
            bad.append(f"TOPIC_TEXT3[{key}]: 라운드 수만큼 있어야")
        for r, pair in enumerate(alts):
            if len(pair) != 2:
                bad.append(f"TOPIC_TEXT3[{key}][{r}]: 두 턴이어야")
                continue
            have = set().union(*need)
            for n, (t, req) in enumerate(zip(pair, need, strict=True)):
                base = {re.sub(r"_(eun|eul|i|ro)$", "", f) for f in fields(t)}
                ok = have | (TOPIC_OPTIONAL.get(key, set()) if n else set())
                if base - ok or not req <= base:
                    bad.append(f"TOPIC_TEXT3[{key}][{r}] 턴 {n + 1}: 자리 {sorted(req)} 필요")
    for t in s2.DOC_TOPICS + DOC_TOPICS_EXTRA3:
        asks = text.DOC_ASKS3.get(t["doc"])
        if not asks or len(asks) != len(t["asks"]) or any(fields(q) for q in asks):
            bad.append(f"DOC_ASKS3[{t['doc']}]: 질문 {len(t['asks'])}개(자리 없음)")
        if "lookup" in t:
            q = text.DOC_LOOKUP3.get(t["doc"])
            want = {"week"} if isinstance(t["lookup"][2], str) else set()
            if q is None or fields(q) != want:
                bad.append(f"DOC_LOOKUP3[{t['doc']}]: 자리 {sorted(want)}")
    return bad


def _phrase_texts(base: list[dict], ext: list[dict]) -> list[str]:
    """8자 절 비교 글 — dev 문장·dev2 문장·dev2 틀(자리 표시는 절을 끊는 쉼표로). test·test2는 넣지 않는다"""
    out = [t["user"] for s in base if s["split"] == "dev" for t in s["turns"]]
    out += [t["user"] for s in ext if s["split"] == "dev2" for t in s["turns"]]
    for xs in s2.TEMPLATES.values():
        out += [re.sub(r"\{\w+\}", ",", x[0] if isinstance(x, tuple) else x) for x in xs]
    return out


def text_overlaps(base: list[dict], ext: list[dict]) -> list[tuple[str, str]]:
    """문장 모듈 글 중 dev2 틀 문장과 같은 것("dev2 틀과 같음")·dev·dev2 문장의 8자 이상 절(이름·날짜·시술 뺀 것)을
    품는 것("8자 절") — (자리 이름, 까닭). dev·dev2 글은 돌려주지 않는다(설계 §6.3 177행)"""
    from evaluation.finetune.tools.probe import prompt_dev_phrases

    def flat(x):
        return re.sub(r"\s", "", re.sub(r"\{\w+\}", "", x))

    olds = {flat(x[0] if isinstance(x, tuple) else x) for xs in s2.TEMPLATES.values() for x in xs}
    texts = _phrase_texts(base, ext)
    # 걸린 절은 한 번에 모은 뒤 글마다 찾는다
    hits = set(
        prompt_dev_phrases("|".join(re.sub(r"\{\w+\}", "|", x) for x in text_strings()), texts)
    )
    out = []
    for key, x in text_items():
        if flat(x) in olds:
            out.append((key, "dev2 틀과 같음"))
        hay = re.sub(r"\s", "", re.sub(r"\{\w+\}", "|", x))
        if any(h in hay for h in hits):
            out.append((key, "8자 절"))
    return out


# text 자기 검사에서 자리에 넣는 보기 값(fill·topic_fill과 같은 꼴) — 실제 빌드 값과 달라 점수는 어림이다
SAMPLE_VALUES = {
    "name": "홍길동", "chart": "C-01234", "birth": "1985년 3월", "nth": "두 번째", "week": "지난주",
    "day": "내일", "day2": "모레", "month": "9월", "month2": "10월", "proc": "스케일링",
    "time": "오후 3시",
}  # fmt: skip


def sample_fill(template: str) -> str:
    """보기 값으로 채운 글 — 틀 자리(dt_e·proc_eul·time_ro …)와 주제 조사 꼴(_eun …)을 모두 채운다"""
    v = dict(SAMPLE_VALUES)
    v |= {"proc_eul": "스케일링을", "proc_ro": "스케일링으로", "dt_e": "내일 오후 3시에"}
    v |= {"dt_ro": "내일 오후 3시로", "time_e": "오후 3시에", "time_ro": "오후 3시로"}
    for k, x in SAMPLE_VALUES.items():
        for suf, pair in JOSA.items():
            v.setdefault(k + suf, x + s2.josa(x, pair))
    return re.sub(r"\s+", " ", template.format(**v)).strip()


def text_similar(ext: list[dict]) -> list[tuple[str, float]]:
    """보기 값으로 채운 작성 글 중 dev2 문장과 skeletons.SIMILAR 이상 닮은 것 — (자리 이름, 가장 높은 비율).
    dev2 글은 돌려주지 않는다(빌드의 닮은 채움 버리기를 미리 보는 어림)"""
    import difflib

    from evaluation.finetune.tools.skeletons import SIMILAR

    dev2 = sorted({t["user"] for s in ext if s["split"] == "dev2" for t in s["turns"]})
    out = []
    for key, x in text_items():
        filled = sample_fill(x)
        best = max(difflib.SequenceMatcher(None, filled, d).ratio() for d in dev2)
        if best >= SIMILAR:
            out.append((key, round(best, 2)))
    return out


def dev2_text_problems(base: list[dict], ext: list[dict]) -> dict[str, int]:
    """text_overlaps의 까닭별 글 수"""
    why = Counter(r for _, r in text_overlaps(base, ext))
    return {"same_template": why["dev2 틀과 같음"], "clauses": why["8자 절"]}


def similar_fills(scenarios: list[dict], refs: dict) -> int:
    """만든 문장(군말 포함) 중 비교 문장과 같거나 닮은 수"""
    return sum(too_close(t["user"], refs) for s in scenarios for t in s["turns"])


def target_table(scenarios: list[dict]) -> tuple[dict, dict]:
    """모양별·유형별 (목표, 실제)"""
    got = Counter(s["shape"] for s in scenarios)
    target = EXT_SHAPE_COUNTS[SPLIT]
    shapes = {s: (k, got[s]) for s, k in target.items()}
    types: dict[str, list[int]] = {}
    for s, (k, n) in shapes.items():
        t = types.setdefault(EXT_SHAPE_TYPES[s], [0, 0])
        t[0] += k
        t[1] += n
    return shapes, {t: tuple(v) for t, v in types.items()}


def _print_targets(scenarios: list[dict]) -> None:
    shapes, types = target_table(scenarios)
    print("모양 목표/실제:", ", ".join(f"{s} {k}/{n}" for s, (k, n) in shapes.items()))
    print("유형 목표/실제:", ", ".join(f"{t} {k}/{n}" for t, (k, n) in types.items()))


# ── CLI ─────────────────────────────────────────────────────


def path() -> Path:
    return output_paths()["assistant_scenarios"].with_name(EXT_FILE3)


def export(scenarios: list[dict], file: Path) -> None:
    """dev3 문장을 턴 순서대로(모양·턴 역할 표시) — 사람이 읽기"""
    lines = ["# dev3 문장 (evaluation/assistant_scenarios3.py export)", ""]
    for s in scenarios:
        lines.append(f"## {s['id']} {s['shape']} ({s['type']})")
        for n, (t, m) in enumerate(zip(s["turns"], s["meta"]["turns"], strict=True), 1):
            lines.append(
                f"{n}. {t['user']}  — [{m['role']}] {','.join(t['gold']['tools']) or '-'}"
            )
        lines.append("")
    file.write_text("\n".join(lines), encoding="utf-8")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("cmd", choices=("build", "check", "export", "text"))
    p.add_argument("file", nargs="?", help="export 파일")
    args = p.parse_args(argv)
    paths = output_paths()
    target = path()
    if args.cmd == "export":
        export(json.loads(target.read_text(encoding="utf-8")), Path(args.file))
        print(f"dev3 문장 → {args.file}")
        return 0
    if (
        args.cmd == "text"
    ):  # 문장 모듈만 — 형식·dev2 겹침(작성 글의 자리·글만, dev·dev2 글은 내지 않는다)
        base = json.loads(paths["assistant_scenarios"].read_text(encoding="utf-8"))
        ext = json.loads(
            paths["assistant_scenarios"].with_name(EXT_FILE).read_text(encoding="utf-8")
        )
        got = format_problems()
        items = dict(text_items())
        got += [f"{k} — {why}: {items[k]}" for k, why in text_overlaps(base, ext)]
        got += [f"{k} — dev2 문장과 닮음 {r}: {items[k]}" for k, r in text_similar(ext)]
        print("\n".join(got) if got else "문장 모듈 검사 통과")
        return 1 if got else 0
    if text.TODO:
        print(
            "문장 모듈이 아직 자리 표시(evaluation/assistant_scenarios3_text.py TODO) — 작성 에이전트의 글이 먼저"
        )
        return 1
    base = json.loads(paths["assistant_scenarios"].read_text(encoding="utf-8"))
    ext = json.loads(paths["assistant_scenarios"].with_name(EXT_FILE).read_text(encoding="utf-8"))
    data = json.loads(
        paths["assistant_scenarios"].with_name(RESERVED_FILE).read_text(encoding="utf-8")
    )
    reserved = reserved_from(data)
    texts, missing = ref_texts()
    if missing:
        print("6차 비교 줄 파일 없음(H2 뒤에 만든다):", *missing, sep="\n  ")
        return 1
    refs = refs_of(texts)
    bad = [f"문장 모듈 형식: {x}" for x in format_problems()]
    bad += [f"dev2 글 겹침 {k} {n}건" for k, n in dev2_text_problems(base, ext).items() if n]
    conn = s2.sc.gold_conn(paths["source"], paths["app"])
    try:
        scenarios, info = build(conn, load_clinic(), base, reserved, _seed(), refs)
        bad += [f"답이 본문에 없는 문서 질문: {q}" for q in s2.doc_problems(conn, doc_topics())]
    finally:
        conn.close()
    print(
        f"차례 {info['passes']} · 닮은 채움으로 버린 뼈대 {info['rejected']} · 비교 문장 {len(texts)}"
    )
    _print_targets(scenarios)
    # 군말을 붙인 뒤 문장도 비교 문장과 닮지 않아야 한다(뼈대 고르기는 군말 전 문장만 본다)
    close = similar_fills(scenarios, refs)
    bad += [f"닮은 채움 {close}건"] if close else []
    if args.cmd == "build":
        if bad:
            print("\n".join(bad))
            return 1
        target.write_text(s2._dump(scenarios), encoding="utf-8")
        print(SPLIT, s2.summary(scenarios))
        print(f"{len(scenarios)}개 → {target}")
        return 0
    old = json.loads(target.read_text(encoding="utf-8")) if target.exists() else []
    if old != scenarios:
        bad.append(f"JSON이 지금 데이터와 다름(개수 {len(old)} → {len(scenarios)})")
    ctx = SimpleNamespace(assistant_scenarios=paths["assistant_scenarios"])
    bad += [f"verify 구성: {v}" for v in check_assistant_ext_scenarios(None, ctx)]
    iso = check_assistant_ext_isolation(None, ctx)
    bad += [f"verify 격리 {len(iso)}건"] if iso else []
    bad += [f"dev3 {x}" for x in s2.spread_problems(s2.spread(scenarios))]
    bad += [f"dev3 {x}" for x in s2.template_problems(scenarios)]
    print(SPLIT, s2.summary(scenarios))
    print("dev3 흩기 표(초안/초안 없음):")
    s2._print_table(s2.spread(scenarios))
    print("\n".join(bad) if bad else "dev3 검사 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

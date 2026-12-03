"""AI 비서 평가셋 dev3(evaluation/assistant_scenarios3.py, 4B RL 설계 §9.2) — 문장 모듈 형식, dev2 글과 겹치지 않음,
닮은 채움 버리기, 몫 다시 나누기, 분할 연결. 6차 줄(data/r6)·holdout이 있어야 하는 확인은 로컬 명령(check)으로 하고
여기서는 작은 픽스처로 본다. test·test2 글은 읽지도 내지도 않는다."""

import json
from types import SimpleNamespace

import pytest

from evaluation import assistant as ev
from evaluation import assistant_scenarios2 as s2
from evaluation import assistant_scenarios3 as s3
from evaluation import assistant_scenarios3_text as text
from evaluation.assistant_reserve import holdout_patients
from evaluation.finetune.tools import stage_eval
from generator.paths import output_paths
from generator.verify import assistant_scenarios as av

BASE = output_paths()["assistant_scenarios"]


def _base_ext():
    base = json.loads(BASE.read_text(encoding="utf-8"))
    ext = json.loads(BASE.with_name(av.EXT_FILE).read_text(encoding="utf-8"))
    return base, ext


# ── 만든 JSON(holdout·6차 줄 뒤에 생긴다) ─────────────────────


def test_dev3_counts_turns_patients():
    """150(목표 합), 유형은 모양에서, 턴 2~3, 정답 환자 ⊂ holdout dev3. 파일이 없으면(H1·H2 전) 건너뜀"""
    path = BASE.with_name(av.EXT_FILE3)
    if not path.exists():
        pytest.skip("dev3 JSON 없음 — holdout(H1)·6차 줄(H2) 뒤 build")
    dev3 = json.loads(path.read_text(encoding="utf-8"))
    assert len(dev3) == sum(av.EXT_SHAPE_COUNTS["dev3"].values())
    assert {s["split"] for s in dev3} == {"dev3"}
    assert all(s["type"] == av.EXT_SHAPE_TYPES[s["shape"]] for s in dev3)
    assert {len(s["turns"]) for s in dev3} <= {2, 3}
    gold = {c for s in dev3 for c in av.scenario_keys(s)["patient"]}
    assert gold <= holdout_patients(part="dev3")
    ctx = SimpleNamespace(assistant_scenarios=BASE)
    assert av.check_assistant_ext_scenarios(None, ctx) == []
    assert s2.spread_problems(s2.spread(dev3)) == []
    assert s2.template_problems(dev3) == []


# ── 문장 모듈 ────────────────────────────────────────────────


def test_text_module_follows_format():
    assert s3.format_problems() == []


def test_format_problems_catch_bad_slots(monkeypatch):
    bad = dict(text.TEMPLATES3)
    bad["card_chart"] = ["{name} 이분"] * s3.MIN_TEMPLATES3[
        "card_chart"
    ]  # 차트 자리 없음·이름 자리
    bad["this_book"] = bad["this_book"][:1]  # 수 모자람
    monkeypatch.setattr(text, "TEMPLATES3", bad)
    got = s3.format_problems()
    assert any(x.startswith("card_chart#0: 못 쓰는 자리") for x in got)
    assert any(x.startswith("card_chart#0: ['chart']") for x in got)
    assert any(x.startswith("this_book: 틀 1개") for x in got)


def test_dev3_templates_not_from_dev2(monkeypatch):
    """문장 모듈 글에 dev2 틀 문장이 없고, dev·dev2 문장의 8자 이상 절(이름·날짜·시술 뺀 것)이 없다(설계 §6.3 177행).
    dev2 틀 하나·dev2 문장 하나를 넣으면 잡는다(수만 비교)"""
    base, ext = _base_ext()
    assert s3.dev2_text_problems(base, ext) == {"same_template": 0, "clauses": 0}
    old = next(t for t in s2.TEMPLATES["card_chart"])
    sentence = max(
        (t["user"] for s in ext if s["split"] == "dev2" for t in s["turns"]),
        key=len,
    )
    tpl = dict(text.TEMPLATES3)
    tpl["card_chart"] = [*tpl["card_chart"], old]
    monkeypatch.setattr(text, "TEMPLATES3", tpl)
    monkeypatch.setattr(text, "FILLERS3", [*text.FILLERS3, sentence])
    got = s3.dev2_text_problems(base, ext)
    assert got["same_template"] >= 1 and got["clauses"] >= 1


# ── 닮은 채움 ────────────────────────────────────────────────


def test_dev3_fills_not_similar_to_training(monkeypatch):
    """비교 문장(6차 SFT·묶음·검증 줄·시험지·dev2)과 같거나 SIMILAR 이상 닮은 채움이 든 뼈대는 정답을 세우지 않고 버린다
    — 정답이 안 서는 뼈대처럼 모양 함수가 다음 후보로 간다"""
    refs = s3.refs_of(["김민수 님 내일 오후에 스케일링 잡아 줘", "차트 좀 열어 줘"])
    ctx = s3.Ctx3.__new__(s3.Ctx3)
    ctx.refs, ctx.rejected = refs, 0
    monkeypatch.setattr(s2.Ctx, "gold", lambda self, turns: ["정답"])
    assert ctx.gold([{"user": "김민수 님 내일 오후에 스케일링 잡아 줘."}]) is None  # 닮음
    assert ctx.gold([{"user": "차트좀 열어 줘"}]) is None  # 띄어쓰기만 다름
    assert ctx.gold([{"user": "전혀 다른 말로 묻는 새 문장입니다"}]) == ["정답"]
    assert ctx.rejected == 2
    scen = [{"turns": [{"user": "차트 좀 열어 줘"}, {"user": "새 문장"}]}]
    assert s3.similar_fills(scen, refs) == 1


def test_ref_texts_reads_dev2_and_r6_staff_turns_not_test2(tmp_path, monkeypatch):
    from evaluation.finetune.tools import audit

    ext = tmp_path / "ext.json"
    ext.write_text(
        json.dumps(
            [
                {"split": "dev2", "turns": [{"user": "dev2 말"}]},
                {"split": "test2", "turns": [{"user": "test2 말"}]},
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "sft_train.jsonl").write_text('{"x": 1}\n\n{"x": 2}\n', encoding="utf-8")
    monkeypatch.setattr(audit, "staff_texts", lambda row: [f"줄 {row['x']}"])
    texts, missing = s3.ref_texts(tmp_path, ext)
    assert texts == ["dev2 말", "줄 1", "줄 2"]
    assert len(missing) == len(s3.R6_REF_FILES) - 1


# ── 몫 다시 나누기 ───────────────────────────────────────────


def _fake_build(target, caps, shared=None, turns=None):
    """build의 차례 돌기 흉내 — 모양마다 상한(caps), shared = (풀 크기, 차례대로 풀을 나눠 쓰는 모양들). 앞 차례에
    만든 것은 그대로 두고 이어서 만든다"""
    made, capped, want = dict.fromkeys(target, 0), set(), dict(target)
    left = shared[0] if shared else 0
    for _ in range(20):
        if not any(want.values()):
            return made
        for s in target:
            n = min(want[s], caps.get(s, 10**6) - made[s])
            if shared and s in shared[1]:
                n = min(n, left)
                left -= n
            if n < want[s]:
                capped.add(s)
            made[s] += n
        want = s3.extra_wants(target, made, capped, turns or {})
    raise AssertionError("안 끝남")


def test_extra_wants_spreads_shortfall_by_target_largest_remainder():
    target = {"A": 4, "B": 2, "C": 2, "D": 2}
    got = _fake_build(target, {"A": 0})  # A는 못 만든다 → 4를 B·C·D에 2:2:2
    assert got == {"A": 0, "B": 4, "C": 3, "D": 3}  # 같은 소수 부분은 target 차례
    assert sum(got.values()) == 10


def test_extra_wants_caps_at_what_can_be_built_and_keeps_total():
    target = {"A": 4, "B": 2, "C": 2, "D": 2}
    got = _fake_build(target, {"A": 0, "B": 3})
    assert got["B"] == 3 and sum(got.values()) == 10


def test_extra_wants_keeps_first_pass_of_later_shape_in_shared_pool():
    """같은 환자 묶음을 쓰는 앞 모양(B)이 더 받아도 뒤 모양(C)의 첫 차례 몫은 그대로"""
    target = {"A": 4, "B": 2, "C": 2, "D": 2}
    got = _fake_build(target, {"A": 0}, shared=(5, {"B", "C"}))
    assert got["C"] >= 2 and got["B"] >= 2 and got["B"] + got["C"] == 5
    assert sum(got.values()) == 10


def test_extra_wants_prefers_same_turn_count():
    """모자란 모양(A, 두 턴)의 몫은 두 턴 모양(B)에 먼저 — 세 턴 모양(C)은 두 턴 쪽이 다 막힌 뒤에만"""
    target = {"A": 4, "B": 2, "C": 4}
    turns = {"A": 2, "B": 2, "C": 3}
    assert _fake_build(target, {"A": 0}, turns=turns) == {"A": 0, "B": 6, "C": 4}
    assert _fake_build(target, {"A": 0, "B": 3}, turns=turns) == {"A": 0, "B": 3, "C": 7}


def test_extra_wants_short_total_when_nothing_left():
    target = {"A": 4, "B": 2}
    assert _fake_build(target, {"A": 1, "B": 3}) == {"A": 1, "B": 3}


def test_build_passes_keep_first_amounts_prefer_turns_and_skip_done_topics(monkeypatch):
    """진짜 s3.build — make_shapes·assemble·Ctx3을 가짜로(모양마다 상한, 주제 모양은 ctx.done에 없는 주제만).
    합 150, 상한·첫 차례 몫 지킴, 세 턴 모양이 목표보다 많으면 두 턴 모양은 다 막힘, 주제·문서는 차례를 건너 한 번씩"""
    target = av.EXT_SHAPE_COUNTS["dev3"]
    caps = {s: 0 for s in ("R1", "R2", "B1", "B3", "F3", "B5b")}
    caps |= {"L3m": 4, "L1": 14, "L2": 18, "D1": 9, "D2": 10, "F1": 8, "F2": 6, "F5": 5}
    # 두 턴 모양 모두 상한 — 모자람(52)이 두 턴 여유(23)를 넘어 세 턴 모양으로 넘친다
    caps |= {"L3s": 7, "B5a": 8, "F4": 8}
    topical = {"L1", "L2", "D1", "D2"}
    calls = []

    class FakeCtx:
        def __init__(self, *a, **kw):
            self.rejected, self.done = 0, set()

    built = dict.fromkeys(target, 0)

    def make(ctx, want, base):
        calls.append(dict(want))
        made = {}
        for shape, n in want.items():
            k = min(n, caps.get(shape, 10**6) - built[shape])
            built[shape] += k
            free = (f"{shape}-{j}" for j in range(10**3) if f"{shape}-{j}" not in ctx.done)
            # 주제 모양은 ctx.done(앞 차례에 build가 적은 것)에 없는 주제를 차례로 — 차례 사이 겹침은 build 몫
            made[shape] = [
                (
                    "g",
                    [
                        {"role": "lookup", "topic": next(free)}
                        if shape in topical
                        else {"role": "lookup"}
                    ],
                )
                for _ in range(k)
            ]
        return made

    def assemble(ctx, made, want):
        return made

    monkeypatch.setattr(s3, "Ctx3", FakeCtx)
    monkeypatch.setattr(s2, "make_shapes", make)
    monkeypatch.setattr(s2, "assemble", assemble)
    made, info = s3.build(None, None, [], {}, 0)
    got = {s: len(v) for s, v in made.items()}
    assert sum(got.values()) == sum(target.values())
    assert info["passes"] == len(calls) >= 2 and info["rejected"] == 0
    assert calls[0] == target
    for s, k in target.items():
        assert got[s] <= caps.get(s, 10**6)
        assert got[s] >= min(k, caps.get(s, 10**6))  # 첫 차례 몫은 그대로
    assert got["L3m"] == 4 and all(got[s] == 0 for s in ("R1", "R2", "B1", "B3", "F3", "B5b"))
    three = [s for s in target if s3.SHAPE_TURNS3[s] == 3]
    two = [s for s in target if s3.SHAPE_TURNS3[s] == 2]
    assert all(s in caps for s in two)
    assert any(got[s] > target[s] for s in three)  # 세 턴 모양이 더 받은 것은
    assert all(got[s] == caps[s] for s in two)  # 두 턴 모양이 다 막힌 뒤
    topics = [m["topic"] for v in made.values() for _, ms in v for m in ms if "topic" in m]
    assert len(topics) == len(set(topics)) == sum(got[s] for s in topical)


# ── 갈고리·주제·문서 ─────────────────────────────────────────


def test_dev2_ctx_keeps_dev2_tables_and_dev3_overrides():
    """dev2 Ctx는 dev2 표 그대로(dev2 결과 바이트 같음은 assistant_scenarios2 check로), dev3는 문장 모듈"""
    assert s2.Ctx.templates is s2.TEMPLATES and s2.Ctx.fillers is s2.FILLERS
    assert s2.Ctx.stage == s2.STAGE and s2.Ctx.today_splits == ("dev2",)
    assert s2.Ctx.doc_topics is s2.DOC_TOPICS and s2.Ctx.ambiguous is s2.AMBIGUOUS
    assert s3.Ctx3.stage == s3.STAGE and s3.Ctx3.today_splits == ("dev3",)
    assert s3.Ctx3.name_mix == {} and "dev3" in s3.Ctx3.say_quota


def test_ambiguous_answers_name_registered_procedure():
    amb = s3.ambiguous()
    assert set(amb) == set(s2.AMBIGUOUS)
    for word, pairs in amb.items():
        assert [c for _, c in pairs] == [c for _, c in s2.AMBIGUOUS[word]]
        assert all(c in a for a, c in pairs)


def test_doc_topics_swap_questions_keep_evidence_and_calls():
    topics = s3.doc_topics()
    old = {t["doc"]: t for t in s2.DOC_TOPICS + s3.DOC_TOPICS_EXTRA3}
    assert len(topics) == len(old)
    for t in topics:
        assert [ev for _, ev in t["asks"]] == [ev for _, ev in old[t["doc"]]["asks"]]
        assert [q for q, _ in t["asks"]] == text.DOC_ASKS3[t["doc"]]
        if "lookup" in t:
            assert t["lookup"][1:] == old[t["doc"]]["lookup"][1:]
    assert sum(t["shape"] == "D2" for t in topics) > sum(t["shape"] == "D2" for t in s2.DOC_TOPICS)


def test_topic_fill_particles():
    assert s3.topic_fill(
        "{day_eun} {chart_eul} {month}", day="내일", chart="C-00001", month="9월"
    ) == ("내일은 C-00001를 9월")


def test_reserved_from_holdout():
    hold = {"patients": {"booking": [{"chart_no": "C-1", "source": "visited"}]}, "extra": {}}
    assert s3.reserved_from({"holdout": {"dev3": hold}}) == {
        "patients": {"dev3": hold["patients"]},
        "extra": {"dev3": {}},
    }
    with pytest.raises(ValueError):
        s3.reserved_from({})


# ── 분할 연결 ────────────────────────────────────────────────


def test_dev3_split_wired(monkeypatch):
    assert ev.SCENARIO_FILES["dev3"].name == av.EXT_FILE3
    assert ev.RUNS["dev3"].name == "assistant_dev3_runs.jsonl"
    assert ev.LLM_LOG["dev3"].name == "assistant_dev3_llm.jsonl"
    assert "dev3" in ev.KEEP_DBS
    assert "dev3" in ev.SPLITS
    with pytest.raises(SystemExit):
        stage_eval.main(["--alias", "x", "--split", "test"])

    class Parsed(Exception):
        pass

    def stop():
        raise Parsed

    monkeypatch.setattr(stage_eval, "load_config", stop)
    with pytest.raises(Parsed):  # 인자 해석은 통과(dev3 받음) — 설정을 읽으러 가서 멈춘다
        stage_eval.main(["--alias", "x", "--split", "dev3"])


def test_makefile_allows_dev3_not_test():
    text_ = (ev.ROOT / "Makefile").read_text(encoding="utf-8")
    for target in ("assistant-eval", "tool-stage-eval"):
        guard = text_.split(f"\n{target}:", 1)[1].splitlines()[1]
        assert "filter-out dev dev2 dev3,$(SPLIT)" in guard
        assert "test" not in guard.split("filter-out", 1)[1].split(",")[0]


def test_text_similar_flags_writer_key_without_dev2_text(monkeypatch):
    """text 자기 검사 — 보기 값으로 채운 작성 글이 dev2 문장과 SIMILAR 이상이면 (자리 이름, 비율)만 낸다"""
    _, ext = _base_ext()
    sentence = next(t["user"] for s in ext if s["split"] == "dev2" for t in s["turns"])
    monkeypatch.setattr(text, "FILLERS3", [*text.FILLERS3, sentence])
    key = f"FILLERS3[{len(text.FILLERS3) - 1}]"
    got = dict(s3.text_similar(ext))
    assert got[key] == 1.0
    assert all(isinstance(k, str) and isinstance(r, float) for k, r in got.items())
    assert "{" not in s3.sample_fill("{name} {dt_e} {proc_eul} {day_eun} {time_ro}")

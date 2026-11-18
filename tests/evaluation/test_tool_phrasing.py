"""툴콜링 train 말투 LLM 작업(evaluation/finetune/tools/phrasing.py, 튜닝 설계 §5.1) — 검사·내보내기·들여오기·
API 채우기(가짜 게이트웨이)."""

import json
from types import SimpleNamespace

from evaluation.finetune.tools import phrasing as ph

SK = {
    "id": "tr-001",
    "type": "booking",
    "today": "2026-07-10",
    "seeds": [
        "지난주 예약 못 잡은 사람 알려 줘",
        "최성민 님 다음 주 화요일 오전 레진 초안 잡아 줘",
    ],
    "must": [
        {"date_words": ["지난주", "지난 주", "6월 29일"]},
        {
            "who": "최성민",
            "date_words": ["다음 주 화요일", "다음주 화요일", "7월 14일"],
            "procedure": "레진",
        },
    ],
}
FACTS = [
    {
        "result_brief": ['unbooked_requests: {"count": 2, "patients": [...]}'],
        "cards": [
            {"chart_no": "C-02497", "name": "최성민"},
            {"chart_no": "C-00100", "name": "박지수"},
        ],
    },
    {
        "result_brief": ['draft_appointment: {"scheduled_at": "2026-07-14 09:30:00"}'],
        "cards": [{"chart_no": "C-02497", "name": "최성민"}],
    },
]


def _job(**kw):
    payload, checks = ph.job_input(SK, FACTS, **kw)
    return {"item": SK["id"], "user": ph.user_message(payload), "checks": checks}


def _variant(i: int, first=None, second=None, reply1=None, reply2=None) -> dict:
    return {
        "turns": [
            {
                "user": first
                or f"지난주에 예약 원하던 분들 중 아직 안 잡힌 사람 보여줘요 {'!' * i}",
                "reply": reply1 or "최성민 님, 박지수 님 2명입니다.",
            },
            {
                "user": second or f"최성민 님 다음 주 화요일 오전에 레진 잡아 줘 {'~' * i}",
                "reply": reply2 or "최성민 님 7월 14일 9시 30분 초안을 만들었습니다.",
            },
        ]
    }


def test_job_input_payload_and_checks():
    payload, checks = ph.job_input(SK, FACTS)
    assert payload["today"] == "2026-07-10(금)"
    assert payload["variants"] == ph.VARIANTS
    assert payload["turns"][0] == {
        "seed": SK["seeds"][0],
        "must": SK["must"][0],
        "result_brief": FACTS[0]["result_brief"],
        "card_names": ["최성민", "박지수"],
    }
    assert checks["turns"][1]["cards"] == FACTS[1]["cards"]


def test_said_whole_expression():
    """지난주는 지지난주에, 1월은 11월에, 1번째는 11번째에 맞지 않는다 — 뒤에 붙는 조사는 된다"""
    assert ph.said("지난주에 온 전화", "지난주")
    assert not ph.said("지지난주에 온 전화", "지난주")
    assert ph.said("1월 통계", "1월")
    assert not ph.said("11월 통계", "1월")
    assert not ph.said("11번째 분", "1번째")
    assert not ph.said("C-012345", "C-01234")


def test_problems_flags_missing_name_and_date():
    job = _job()
    v = _variant(0, second="그분 다음 주에 레진 잡아 줘")
    out = {"variants": [v] * 1}
    errs = ph.variant_problems(job, v, [])
    assert any("최성민" in e for e in errs)
    assert any("날짜" in e for e in errs)
    assert ph.problems(job, out)  # 남은 변형 2개 미만 → 작업 실패


def test_problems_flags_whole_word_dates_and_ordinal():
    """'지지난주'로 '지난주'를 채울 수 없다. ordinal도 낱말째"""
    job = _job()
    v = _variant(0, first="지지난주에 예약 못 잡은 분 보여 줘")
    assert any("날짜" in e for e in ph.variant_problems(job, v, []))
    sk = {**SK, "must": [SK["must"][0], {"date_words": [], "ordinal": ["1번째", "첫 번째"]}]}
    payload, checks = ph.job_input(sk, FACTS)
    job2 = {"item": "x", "user": ph.user_message(payload), "checks": checks}
    bad = _variant(0, second="11번째 분 예약 잡아 줘", reply2="최성민 님 초안입니다.")
    good = _variant(0, second="첫 번째 분 예약 잡아 줘", reply2="최성민 님 초안입니다.")
    assert any("서수" in e for e in ph.variant_problems(job2, bad, []))
    assert ph.variant_problems(job2, good, []) == []


def test_problems_flags_other_patient_name():
    """who 대신(또는 함께) 그 시나리오 결과의 다른 환자 이름을 쓰면 실패"""
    job = _job()
    v = _variant(0, second="박지수 님 다음 주 화요일 레진 잡아 줘, 최성민 님 말고")
    assert any("박지수" in e for e in ph.variant_problems(job, v, []))


def test_problems_reply_cards_numbers_and_duplicates():
    job = _job()
    v = _variant(0, reply1="박지수 님 1명입니다.")  # 최성민 빠짐
    assert any("카드" in e for e in ph.variant_problems(job, v, []))
    v = _variant(0, reply1="최성민 님, 박지수 님 5명입니다.")  # 5는 결과에 없음
    assert any("숫자" in e for e in ph.variant_problems(job, v, []))
    a = _variant(0)
    assert any("같은 문장" in e for e in ph.variant_problems(job, a, [a]))
    texts = [a["turns"][0]["user"]]  # dev·test 문장과 닮음
    assert any("dev·test" in e for e in ph.variant_problems(job, a, [], texts))


def test_problems_drops_bad_variant_keeps_rest():
    """4개 중 1개 실패 → 3개 남음, 작업 통과"""
    job = _job()
    out = {
        "variants": [
            _variant(0),
            _variant(1),
            _variant(2, second="그분 레진 잡아 줘"),
            _variant(3),
        ]
    }
    assert ph.problems(job, out) == []
    assert len(ph.passing(job, out)) == 3
    out = {"variants": [_variant(0), _variant(1, second="그분 레진 잡아 줘")]}
    assert ph.problems(job, out)  # 1개만 남음
    assert ph.problems(job, {"variants": "x"}) and ph.problems(job, None)
    short = {"variants": [{"turns": _variant(0)["turns"][:1]}] * 3}
    assert ph.problems(job, short)


def _inputs():
    payload, checks = ph.job_input(SK, FACTS)
    return [{"item": SK["id"], "payload": payload, "checks": checks}]


def test_export_skips_cached(tmp_path):
    """캐시에 ok가 있는 key는 다시 내보내지 않음 — 실패만 있으면 다음 시도 번호로"""
    report = ph.export(_inputs(), tmp_path)
    assert report["jobs"] == 1
    [job] = ph.read_jsonl(tmp_path / "jobs" / f"{ph.TASK}.jsonl")
    assert job["attempt"] == 1 and job["alias"] == ph.ALIAS
    assert set(job) >= {"key", "system", "user", "schema", "checks"}
    entry = {k: job[k] for k in ("key", "item", "attempt", "prompt_hash", "input_hash")}
    cache = tmp_path / "cache.jsonl"
    ph.write_jsonl(cache, [entry | {"status": "failed", "output": None, "errors": ["x"]}])
    ph.export(_inputs(), tmp_path)
    [job] = ph.read_jsonl(tmp_path / "jobs" / f"{ph.TASK}.jsonl")
    assert job["attempt"] == 2
    ph.write_jsonl(cache, [entry | {"status": "ok", "output": {"variants": []}, "errors": []}])
    assert ph.export(_inputs(), tmp_path) == {"jobs": 0, "cached": 1, "exhausted": []}
    assert not (tmp_path / "jobs" / f"{ph.TASK}.jsonl").exists()


def test_import_writes_cache_and_reports(tmp_path):
    """ok·failed 수, 통과한 변형만 캐시에, 들여온 결과 파일은 지우고 작업 파일에서 뺀다"""
    sk2 = {**SK, "id": "tr-002"}
    inputs = _inputs()
    payload, checks = ph.job_input(sk2, FACTS)
    inputs.append({"item": "tr-002", "payload": payload, "checks": checks})
    ph.export(inputs, tmp_path)
    jobs = ph.read_jsonl(tmp_path / "jobs" / f"{ph.TASK}.jsonl")
    good = {"variants": [_variant(0), _variant(1), _variant(2, second="그분 잡아 줘")]}
    rows = [
        {"key": jobs[0]["key"], "source": "claude-code", "output": good},
        {"key": jobs[1]["key"], "source": "claude-code", "output": {"variants": [_variant(0)]}},
        {"key": "nope", "source": "claude-code", "output": good},
    ]
    res = tmp_path / "results" / f"{ph.TASK}-000.claude-code.jsonl"
    ph.write_jsonl(res, rows)
    assert ph.check(tmp_path, res, texts=[]) == {
        jobs[1]["key"]: ph.problems(jobs[1], {"variants": [_variant(0)]}),
        "nope": ["모르는 키"],
    }
    report = ph.import_results(tmp_path, texts=[])
    assert report == {"ok": 1, "failed": 1, "unknown": 1, "duplicate": 0, "bad": 0}
    cache = {e["item"]: e for e in ph.read_jsonl(tmp_path / "cache.jsonl")}
    assert len(cache["tr-001"]["output"]["variants"]) == 2
    assert cache["tr-001"]["cards"] == [t["cards"] for t in checks["turns"]]
    assert cache["tr-002"]["status"] == "failed" and cache["tr-002"]["errors"]
    assert not res.exists()
    assert not (tmp_path / "jobs" / f"{ph.TASK}.jsonl").exists()  # 들여온 작업은 빠진다
    assert ph.export(inputs, tmp_path)["jobs"] == 1  # 실패한 건만 다음 시도로


class FakeBatchGateway:
    def __init__(self):
        self.submitted = []

    def submit_batch(self, alias, requests, **kw):
        self.submitted.append((alias, requests))
        return "b1"

    def batch_status(self, batch_id, alias):
        return "ended"

    def batch_results(self, batch_id, alias, **kw):
        _, requests = self.submitted[-1]
        out = {"variants": [_variant(0), _variant(1)]}
        return {
            r["custom_id"]: SimpleNamespace(ok=True, data=out, error=None, model="fake")
            for r in requests
        }


def test_fill_api_with_fake_gateway(tmp_path):
    ph.export(_inputs(), tmp_path)
    gw = FakeBatchGateway()
    out = ph.fill_api(tmp_path, gw, sleep=lambda s: None)
    alias, requests = gw.submitted[0]
    assert alias == ph.ALIAS and len(requests) == 1
    assert json.loads(requests[0]["messages"][0]["content"])["variants"] == ph.VARIANTS
    assert ph.import_results(tmp_path, texts=[])["ok"] == 1
    assert out is not None and not out.exists()

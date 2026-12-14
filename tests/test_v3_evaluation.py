"""Data integrity, grading parity, local measurement and multi-arm comparison contracts."""

import asyncio
from collections import Counter
from copy import deepcopy
from itertools import combinations
import json
from types import SimpleNamespace

import httpx
import pytest

from course_content.sql_tasks import SCENARIOS, TASK_IDS, _get_task
from evals.local_experiment import _cases_and_jobs, _clean_profile, context_variant, sample, STUDIES
from evals.local_ollama import LocalOllama, response_grammar
from evals.nonstandard import examples
from evals.retrieval_v3 import challenge_cases
from evals.sql_audit import aggregate_status, observations
from evals.workbench_profiles import synthetic_profiles
from evals.workbench_v3 import CASES, TASK_SPLITS, select_cases, suite_hash
from sql_lab.assessment import classify
from sql_lab.workbench import evaluate
from tutor.provider import measure_calls


def test_v3_identity_semantics_and_splits():
    assert suite_hash() == "e171583248ab01a5d601ff67f522a2df106b90076e6b8e15b7c735c6c80fba18"
    assert len(CASES) == len({c.sql for c in CASES}) == len({c.id for c in CASES}) == 2290
    assert set(TASK_IDS) == {c.task_id for c in CASES if c.family == "reference_control"}
    assert Counter(c.expected for c in CASES) == dict(mismatch=1484, passed=576, rejected=222, requirement_mismatch=8)
    assert Counter(c.split for c in CASES) == dict(dev=1097, validation=334, test=533, challenge=326)
    tables = [{t.name for i in task_ids for t in _get_task(i).tables} for task_ids in TASK_SPLITS.values()]
    for a, b in combinations(tables, 2):
        assert not a.intersection(b)
    with pytest.raises(ValueError):
        select_cases("test", ids=[select_cases("challenge")[0].id])


@pytest.mark.parametrize("expected", ["mismatch", "passed", "rejected", "requirement_mismatch"])
def test_batch_replays_same_observable_grade(expected):
    case = next(c for c in CASES if c.expected == expected)
    rows = observations(case, tuple((s, 17) for s in SCENARIOS))
    assert aggregate_status({r["status"] for r in rows}) == evaluate(case.task_id, case.sql, seed=17)["status"] == expected


def test_incomplete_does_not_get_credit():
    assert aggregate_status({"timeout", "rejected"}) == "timeout"
    assert aggregate_status({"passed", "error"}) == "error"
    assert classify({"query": {"status": "ok"}}) == "inconclusive"
    assert classify({"check": {"status": "passed", "passed": True, "checked": 5, "total": 5}}) == "inconclusive"
    assert classify({"check": {"status": "error", "message": "reference_execution_failed"}}) == "system_error"
    assert classify({"query": {"status": "timeout"}}) == "inconclusive"
    assert classify({"check": {"status": "mismatch"}}) == "inconclusive"


def test_independent_suites_have_unique_keys_and_explicit_goals():
    invalid = list(examples())
    assert 405 == len(invalid) == len({(c.task, c.name) for c in invalid})
    assert all(c.expected != "passed" for c in invalid if c.action == "run")
    prompts = list(challenge_cases())
    assert len(prompts) == len({c["id"] for c in prompts})
    assert len({c["family"] for c in prompts if c["kind"] == "short"}) == 42


def test_jobs_keep_all_arms_paired_and_data_frozen():
    cases = sample("test", 300, 3407)
    assert len(set(c.id for c in cases)) == 300
    assert len({c.task_id for c in cases}) == 18 and all(c.family != "reference_control" for c in cases)
    assert cases == sample("test", 300, 3407)
    with pytest.raises(ValueError):
        sample("test", 534, 3407)
    profiles = {c.task_id: synthetic_profiles(c.task_id) for c in cases[:8]}
    args = SimpleNamespace(seed=3407, repeats=2, study="context")
    jobs = _cases_and_jobs(args, profiles, cases[:8])
    assert len(jobs) == 16
    assert all(set(group) == set(STUDIES["context"]) for _, _, _, group in jobs)
    assert len({tuple(group) for _, _, _, group in jobs}) > 1
    assert set(Counter((c.id, idx) for c, idx, _, _ in jobs).values()) == {2}


def test_context_variants_are_independent():
    profile = synthetic_profiles("both_terms")[0]
    profile["epikt"]["candidates"] = [{"item_id": 789, "predicted_correct_probability": .45}]
    old = deepcopy(profile)
    clean = _clean_profile(profile)
    assert "provenance" not in clean and "item_id" not in clean["epikt"]["candidates"][0]
    assert not context_variant(clean, "none")
    assert "epikt" not in context_variant(clean, "rule")
    assert "guidance" not in context_variant(clean, "recent")
    assert "recent_independent_attempts" not in context_variant(clean, "epikt")
    assert context_variant(clean, "epikt_recent") == clean
    assert profile == old


def test_local_grammar_with_no_rag_hides_answer_and_prevents_repeated_tool():
    payload = {"available_citations": [], "completed_actions": [{"name": "inspect_student_sql"}],
               "remaining_tools": 1, "remaining_model_calls_after_this": 1, "unknown": "PRIVATE"}
    out = json.dumps(response_grammar([{"content": "课程检索工具已禁用"}, {"content": json.dumps(payload)}]))
    assert "inspect_student_sql" not in out and "search_course" not in out and "PRIVATE" not in out
    assert "check_student_sql" in out and "clarify" in out and "insufficient" in out


def test_local_stream_records_timings_and_never_sends_credentials():
    def handle(request):
        assert request.url.host == "127.0.0.1"
        assert request.url.path == "/api/chat" and "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["stream"] and body["options"]["temperature"] == 0 and body["format"]["additionalProperties"] is False
        events = [{"message": {"content": "{"}}, {"message": {"content": "}"},
                  "done": True, "done_reason": "stop", "eval_count": 10, "prompt_eval_count": 12,
                  "load_duration": 1000000, "prompt_eval_duration": 2000000, "eval_duration": 3000000}]
        return httpx.Response(200, content="\n".join(map(json.dumps, events)))

    async def run():
        model = LocalOllama(transport=httpx.MockTransport(handle))
        try:
            with pytest.raises(ValueError):
                await model.reply_json([], timeout=3, model="test:cloud")
            with measure_calls() as calls:
                result = await model.reply_json([{"content": "{}"}], timeout=3, model="dummy-local")
            assert result["content"] == "{}" and len(calls) == 1
            assert calls[0]["total_tokens"] == 22 and calls[0]["eval_ms"] == 3
            assert calls[0]["prompt_eval_ms"] == 2 and calls[0]["load_ms"] == 1
            assert 0 <= calls[0]["ttft_ms"] <= calls[0]["latency_ms"]
        finally:
            await model.aclose()
    asyncio.run(run())


def test_six_arm_challenge_keeps_unmapped_topics_without_borrowed_histories(monkeypatch):
    from api.catalog import Catalog
    from evals import local_experiment as study

    cases = sample("challenge", 314, 3407)
    assert {c.id for c in cases} == {c.id for c in select_cases("challenge") if c.family != "reference_control"}
    assert len({c.task_id for c in cases}) == 12
    monkeypatch.setattr(Catalog, "load", lambda _: SimpleNamespace(items={}))
    args = SimpleNamespace(epikt_run=True, catalog="unused", allow_unmapped=True)
    profiles = study._contexts(args, cases)
    assert set(profiles) == {c.task_id for c in cases}
    for group in profiles.values():
        assert len(group) == 1
        assert group[0]["provenance"]["kind"] == "unmapped_topic"
        assert _clean_profile(group[0]) == {}
        assert all(context_variant(_clean_profile(group[0]), arm) == {} for arm in STUDIES["six"])


def test_outcome_denominators_keep_absences_and_assistance_separate():
    from evals.workbench_profiles import assigned_outcomes

    roster = [{"assignment_id": str(i), "learner_code": f"anonymous-{i//2}", "arm": "rule"} for i in range(4)]
    first = {"assignment_id": "0", "arm": "rule", "stage": "revision", "correct": True, "assisted": False}
    rows = [first, {**first, "stage": "transfer"}, {**first, "assignment_id": "1", "assisted": True},
            {**first, "assignment_id": "2", "correct": False}]
    result = assigned_outcomes(roster, rows)
    assert "anonymous" not in str(result) and result["learner_count"] == 2
    arm = result["arms"]["rule"]
    assert arm["independent_both_stages"] == 1
    revision = arm["stages"]["revision"]
    assert revision["missing"] == revision["assisted"] == revision["independent_correct"] == 1
    assert revision["independent"] == 2
    assert revision["correct_given_independent"]["value"] == .5
    assert arm["stages"]["transfer"]["missing"] == 3
    assert arm["stages"]["transfer"]["correct_given_independent"]["status"] == "one_cluster"
    assert assigned_outcomes(roster, [])["arms"]["rule"]["stages"]["transfer"]["correct_given_independent"]["value"] is None
    for new in [first, {**first, "arm": "recent"}, {**first, "assignment_id": "4"},
                {**first, "assignment_id": "3", "assisted": "false"}]:
        with pytest.raises(ValueError):
            assigned_outcomes(roster, rows+[new])
    with pytest.raises(ValueError):
        assigned_outcomes(roster+roster, rows)

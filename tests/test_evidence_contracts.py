from copy import deepcopy

import pytest

from course_content.sql_tasks import SCENARIOS
from evals.evidence_replay import replay_decision
from evals.report_checks import routing_report
from evals.route_study import aggregate, cases, grade, intent_summary
from sql_lab.assessment import assessment, classify
from tutor.workbench_routes import route_for


@pytest.mark.parametrize("error,expected", [
    ("unknown_column", "syntax_error"), ("syntax_error", "syntax_error"),
    ("unsupported_sql", "unsupported"), ("unsafe_operation", "unsafe_operation"),
    ("sandbox_unavailable", "system_error"), ("query_timeout", "inconclusive"),
])
def test_inspector_errors_can_be_classified_without_execution(error, expected):
    entry = {"tool": "inspect_student_sql", "data": {"valid": False, "error": error}}
    assert classify({"evidence": [entry]}) == expected
    assert classify({"evidence": [{**entry, "data": {"valid": True}}]}) == "inconclusive"
    assert classify({"evidence": [{**entry, "error": "tool_error"}]}) == "system_error"
    assert classify({"metrics": {"finish_reason": "tool_error"}}) == "system_error"


def test_partial_method_violation_does_not_assert_full_semantic_coverage():
    check = {"status": "requirement_mismatch", "passed": False, "checked": 2, "total": 2,
             "requirements": {"satisfied": False, "allow_alternative": False}}
    verdict = assessment({"check": check})
    assert verdict["method"] == "unmet"
    assert verdict["semantic"] == "unverified"
    check["total"] = check["checked"] = len(SCENARIOS)
    assert assessment({"check": check})["semantic"] == "matched"


def observed(id, scenarios, seed=0):
    return {"id": id, "tool": "check_student_sql", "args": {"seed": seed, "scenarios": list(scenarios)},
            "data": {"passed": True, "status": "passed", "checked": len(scenarios), "total": len(scenarios)}}


def test_replay_never_uses_a_label_or_combines_different_seeds():
    a, b = observed("a", SCENARIOS[:2]), observed("b", SCENARIOS[2:])
    assert replay_decision({"evidence": [a, b]}, [a, b]) == "passed"
    b["args"]["seed"] = 17
    assert replay_decision({"evidence": [a, b]}, [a, b]) == "unknown"
    assert replay_decision({"evidence": [a, dict(b, error="timeout")]}, [a, b]) == "unknown"
    with pytest.raises(ValueError, match="Duplicate"):
        replay_decision({"evidence": [a, a]}, [a])
    forged = deepcopy(b)
    forged["data"]["status"] = "rejected"
    with pytest.raises(ValueError, match="observation"):
        replay_decision({"evidence": [a, forged]}, [a, b])
    unknown = observed("x", ["invented"])
    with pytest.raises(ValueError, match="Unknown scenario"):
        replay_decision({"evidence": [unknown]}, [unknown])


def test_intent_challenge_does_not_reward_accidental_tool_use_or_unscored_answers():
    sample = list(cases())
    assert len(sample) == len({row["id"] for row in sample}) == 96
    routes = [{**row, "route": route_for(row["message"]).kind} for row in sample]
    counts = intent_summary(routes)
    assert counts["wrong_shortcut"] == 0
    assert counts["direct"] >= 70
    response = {"question": "先看哪一列？", "metrics": {"route": "hint", "tool_calls": 0}}
    assert grade({"intent": "hint"}, response)
    response["metrics"]["tool_calls"] = 1
    assert not grade({"intent": "hint"}, response)
    assert grade({"intent": "agent"}, response) is None
    response["evidence"] = [{"tool": "run_student_sql", "error": "failed"}]
    assert not grade({"intent": "hint"}, response)


def test_delegated_router_trials_must_use_identical_planner_results():
    row = {"case": "multi", "intent": "agent", "observable_success": None,
           "calls": 1, "tools": 0, "ms": 10, "tokens": 60}
    simple = {**row, "case": "simple", "intent": "hint", "observable_success": False}
    rows = {"planner": [row, simple], "hybrid": [{**row, "delegated": True},
                                               {**simple, "observable_success": True, "calls": 0, "tokens": 0}]}
    data = {"planner": "test", "selector": {"cases": 2, "direct": 1}, "rows": rows,
            "summary": {k: aggregate(v) for k, v in rows.items()}}
    assert routing_report(data)["paired_outcomes"] == {"not_scored": 1, "hybrid_only": 1}
    rows["hybrid"][0]["tokens"] = 0
    data["summary"]["hybrid"] = aggregate(rows["hybrid"])
    with pytest.raises(ValueError, match="Delegated"):
        routing_report(data)

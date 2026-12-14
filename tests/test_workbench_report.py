from copy import deepcopy

import numpy as np
import pytest

from evals.inference import Grouped, planning, summarize_values
from evals.workbench_report import _grade, _usage, audit_report, contrast, matched, retrieval_report


def test_planning_assumes_independent_trials():
    assert planning()["worst_case_normal_approximation"]["0.05"] == 385
    assert planning()["zero_events_exact_one_sided"]["0.01"] == 299
    upper = planning()["zero_events_upper_bound_examples"]
    assert upper["299"] < .01 < upper["40"] < upper["28"] < upper["12"]
    assert (1 - upper["40"])**40 == pytest.approx(.05)
    with pytest.raises(ValueError):
        planning(margins=[0])


def test_cluster_draw_preserves_mutation_counts_and_does_not_shrink_with_repeats():
    # Unequal cluster sizes. Two rows in the first, one in the second.
    g = Grouped(["a", "a", "b"])
    base = g.ratio([1, 1, 0])
    many = Grouped(["a", "a", "b"]*100).ratio([1, 1, 0]*100)
    assert base["value"] == pytest.approx(2/3)
    assert base["ci95"] == many["ci95"] == [0.0, 1.0]
    assert base["support_clusters"] == 2
    assert g.ratio([0, 0, 0])["status"] == "degenerate"
    assert g.ratio([0, 0, 0], [0, 0, 0])["value"] is None
    assert g.ratio([1, 0, 0], [1, 1, 0])["ci95"] is None
    with pytest.raises(ValueError):
        g.ratio([1, 0, 0], [0, 0, 0])
    with pytest.raises(ValueError):
        g.ratio([None, 0, 1])


def test_paired_quantiles_resample_the_same_clusters():
    labels = ["a", "b", "a", "c"]
    t = [10, -2, 10, 100]
    c = [9, 1, 7, 20]
    grouped = Grouped(labels, draws=250)
    rows = [np.array([0, 2]), np.array([1]), np.array([3])]
    for p in (0, .5, .95, 1):
        result = grouped.quantile_difference(t, c, p)
        deltas = []
        for counts in np.random.default_rng(3407).multinomial(3, [1/3]*3, size=250):
            indices = np.concatenate([np.tile(r, n) for r, n in zip(rows, counts)])
            deltas.append(np.quantile(np.array(t)[indices], p)-np.quantile(np.array(c)[indices], p))
        assert result["ci95"] == pytest.approx(np.percentile(deltas, [2.5, 97.5]))
    assert grouped.difference(t, t)["status"] == "degenerate"
    assert grouped.difference(t, c)["larger"] == 3


def test_accuracy_abstention_and_false_positives_use_different_denominators():
    rows = [{"task_id": i, "expected": label, "predicted": pred}
            for i, (label, pred) in enumerate([("mismatch", "mismatch"), ("mismatch", "unknown"),
                                                ("passed", "mismatch"), ("rejected", "passed")])]
    report = _grade(rows)
    assert report["accuracy"]["value"] == report["abstention"]["value"] == .25
    assert report["false_accusation"]["value"] == 1
    assert report["false_acceptance"]["value"] == pytest.approx(1/3)
    assert report["mismatch_f1"]["value"] == .5
    assert report["method_recall"]["status"] == "undefined"


def test_missing_cost_is_not_imputed_and_pairing_is_strict():
    row = {"usage": [{"total_tokens": 10}, {}], "model_attempts": 2, "tool_attempts": 1,
           "case_id": "a", "task_id": "t", "input_hash": "abc", "expected": "passed", "predicted": "passed",
           "budget": {"limit": 2}, "input": {"question": 1}, "context_hash": "X", "elapsed_ms": 20}
    assert _usage(row, "total_tokens") is None
    assert summarize_values([None])["mean"] is None
    other = deepcopy(row)
    other["usage"][1] = {"total_tokens": 7}
    assert _usage(other, "total_tokens") == 17
    assert contrast(matched([row], [other]))["total_tokens_delta"] is None
    for field in ("context_hash", "budget", "expected", "input_hash", "input", "task_id", "case_id"):
        with pytest.raises(ValueError):
            matched([row], [{**other, field: "different"}])
    with pytest.raises(ValueError):
        matched([row, row], [other])
    assert matched([row], [{**other, "context_hash": "Y"}], same_context=False)


def test_audit_rejects_missing_data_and_retrieval_rejects_shuffled_cases():
    with pytest.raises(ValueError):
        audit_report({"label_validation": {"seeds": [0], "scenarios": ["sample"], "runs": []},
                      "case_manifest": [{"id": "X"}], "task_splits": {}})
    row = {"case": 0, "kind": "short", "family": "card", "required": 1, "matched": 1, "reciprocal_rank": 1, "ndcg": 1}
    alt = {**row, "case": 1}
    with pytest.raises(ValueError):
        retrieval_report({"cases": 2, "reports": {"keyword": {"rows": [row, alt], "summary": {}},
                                                  "hybrid": {"rows": [alt, row], "summary": {}}}})


def test_distinguishes_displayed_tier_and_raw_planner_even_with_no_context():
    from evals.workbench_report import arm_report

    example = {"task_id": "a", "expected": "passed", "predicted": "passed", "tool_verdict": "passed",
               "verdict_basis": "finite", "tool_audit": [], "model_attempts": 0, "tool_attempts": 0,
               "usage": [], "timeout": False, "fallback_reason": None, "elapsed_ms": 1,
               "counterexamples": [], "target_tier": "foundation", "requested_tier": "foundation",
               "evidence_consistent": True, "result": {"metrics": {"model_context_use": "boundary",
                    "context_use": "foundation", "context_policy": "epikt", "added_citations": ["e1"]}}}
    second = {**example, "task_id": "b", "requested_tier": None, "result": {
        "metrics": {"model_context_use": "boundary", "context_use": "none", "context_policy": "no_history"}}}
    result = arm_report([example, second])
    assert result["tier_overridden"] == 2
    assert result["requests_with_citations_added"] == 1
    assert result["displayed_supplied_tier_followed"]["value"] == 1
    assert result["model_supplied_tier_followed"]["value"] == 0
    assert result["displayed_target_tier_match"]["value"] == .5
    assert result["model_target_tier_match"]["value"] == 0


def test_trial_must_match_actual_input_and_all_budget_limits():
    from evals.workbench_report import _validate_trial
    from evals.workbench import arm_budget, digest

    case = {"task_id": "test", "expected": "passed", "sql": "SELECT 1", "message": "hint"}
    budget = arm_budget("agent", matched=True)
    request = {"task": {"id": "test"}, "sql": "SELECT 1", "message": "hint"}
    row = {"input": request, "task_id": "test", "input_hash": digest(request), "expected": "passed",
           "budget": budget, "model_attempts": 1, "tool_attempts": 0, "requested_output_tokens": [256],
           "model_input_bytes": [2000]}
    _validate_trial(row, case, budget)
    for field, value in (("input_hash", "forged"), ("expected", "mismatch"), ("budget", {}),
                         ("model_attempts", 4), ("tool_attempts", 3), ("requested_output_tokens", [257]),
                         ("model_input_bytes", [90000])):
        with pytest.raises(ValueError):
            _validate_trial({**row, field: value}, case, budget)


def test_report_rejects_missing_input_records_and_does_not_publish_review_key():
    from evals.report_checks import input_report, regression_gate, review_report

    assert not regression_gate({})["passed"]
    with pytest.raises(ValueError):
        input_report({"cases": 1, "rows": []})
    trial = {"case_id": "1", "arm": "agent", "random": True, "alert": False}
    key = {"fingerprint": "one", "selection": {"unique_cases": 1, "responses": 1, "random_cases": 1,
            "alert_cases": 0, "focus": "agent", "seed": 3407, "confidential": "secret"},
           "trials": [trial], "bodies": ["secret"], "map": {"A": "secret"}}
    six = {"fingerprint": "one", "repeats": 1, "arms": {"agent": {}}}
    result = review_report(key, six)
    assert "secret" not in str(result) and not result["human_scores_included"]
    with pytest.raises(ValueError):
        review_report(key, {**six, "fingerprint": "two"})


def test_load_comparison_requires_same_tasks_and_keeps_failed_cases():
    from evals.workbench_load import compare_batches

    rows = [{"phase": phase, "user": user, "task": "task", "iteration": 0, "total": latency,
             "success": not (user and phase == "warm")}
            for phase, latency in (("cold", 20), ("warm", 12), ("sequential_cold", 25), ("sequential_warm", 18))
            for user in (0, 1)]
    value = compare_batches(rows)
    assert value["warm"]["assigned"] == 2 and value["warm"]["successful_pairs"] == 1
    assert value["warm"]["paired_total_delta_ms"]["p50_ms"] == -6
    assert value["cold"]["faster"] == 2
    with pytest.raises(ValueError):
        compare_batches(rows[:-1])


def test_online_witness_expectation_uses_first_failure_and_exact_order():
    from types import SimpleNamespace
    from evals.online_parity import expectation, signature
    from course_content.sql_tasks import SCENARIOS

    case = SimpleNamespace(expected="mismatch")
    observations = [{"scenario": s, "seed": 0, "status": "mismatch" if i else "passed"}
                    for i, s in enumerate(SCENARIOS)]
    assert expectation(case, observations, 0) == ("mismatch", 2, SCENARIOS[1])
    with pytest.raises(ValueError):
        expectation(case, observations[::-1], 0)
    assert signature({"rows": [[None]], "elapsed_ms": 2}) == signature({"rows": [[None]], "elapsed_ms": 4})
    assert signature({"rows": [[0]]}) != signature({"rows": [[None]]})


def test_trace_matching_includes_actions_arguments_and_observations():
    from evals.workbench_report import same_trace

    row = {"model_attempts": 1, "tool_attempts": 1, "tool_audit": [{
        "tool": "read", "args": {"seed": 0}, "data": {"rows": [[1]], "fingerprint": "xyz"}, "elapsed_ms": 2}],
        "task_id": "a", "elapsed_ms": 3, "expected": "passed", "predicted": "passed", "usage": []}
    same = deepcopy(row)
    same["tool_audit"][0]["elapsed_ms"] = 8
    same["tool_audit"][0]["data"]["fingerprint"] = "another"
    assert same_trace([(row, same)])["matched_pairs"] == 1
    for field, value in (("args", {"seed": 1}), ("data", {"rows": [[2]]}), ("tool", "check")):
        different = deepcopy(row)
        different["tool_audit"][0][field] = value
        assert same_trace([(row, different)])["contrast"] is None


def test_regression_entry_point_never_runs_a_model_or_overwrites_an_existing_output(tmp_path, monkeypatch):
    from evals import verify_workbench as verify

    commands = list(verify.steps(tmp_path, 2))
    assert "--validate-labels" in commands[0] and "--require-regression-pass" in commands[-1]
    assert all("--study" not in command for command in commands)
    monkeypatch.setattr(verify.sys, "argv", ["test", "--output", str(tmp_path)])
    with pytest.raises(SystemExit):
        verify.main()
    assert not list(tmp_path.iterdir())

def test_load_report_recomputes_all_quantiles_and_checks_assignments():
    from evals.report_checks import load_report
    from evals.workbench_load import phase_stats, stats

    matrix = []
    for n in (1, 3, 6):
        requests = [{"iteration": 0, "phase": phase, "user": i, "task": "one", "success": True,
                     "queue": 1, "execution": 3, "total": 10+i}
                    for i in range(n) for phase in ("cold", "warm")]
        matrix.append({"records": requests, "rounds": phase_stats(requests), "users": n, "repeats": 1})
    mcp = {"records": [{"iteration": 0, "phase": "start_and_first", "ms": 25},
                       {"iteration": 0, "phase": "reuse", "ms": 6}],
           "start_and_first": stats([25]), "reuse": stats([6])}
    data = {"asgi": matrix, "mcp": mcp}
    assert "records" not in str(load_report(data))
    for target, key in ((matrix[-1]["rounds"]["warm"]["total"], "p95_ms"),
                        (matrix[-1]["records"][2], "user"), (mcp["reuse"], "p50_ms")):
        old = target[key]
        target[key] = 99
        with pytest.raises(ValueError):
            load_report(data)
        target[key] = old


def test_external_panel_coverage_never_treats_rejections_as_confirmed_failures():
    from evals.report_checks import panel_coverage

    info = {"numerator": 3, "denominator": 4, "value": .75}
    result = {"by_panel": {"all_full": {"matched": 1, "different": 1, "unsupported": 3},
                           "all_below_full": {"different": 2, "invalid": 1},
                           "split": {"matched": 1}},
              "strong_panel_cases": 8, "comparable_to_panel": 4,
              "agreement_on_comparable": info, "agreement_by_learner": info}
    coverage = panel_coverage(result)
    assert coverage["all_full"] == {"total": 5, "comparable": 2, "agreed": 1,
                                    "disagreed": 1, "not_comparable": 3}
    assert coverage["all_below_full"]["agreed"] == 2
    with pytest.raises(ValueError):
        panel_coverage({**result, "strong_panel_cases": 9})
    with pytest.raises(ValueError):
        panel_coverage({**result, "agreement_by_learner": {**info, "numerator": 4}})

def test_registered_study_requires_same_draw_and_each_seed_scenario_once():
    from dataclasses import asdict
    from evals.local_experiment import sample
    from evals.workbench_report import _registered_inputs
    from evals.workbench_v3 import SCENARIOS, SEEDS, suite_hash

    c, = sample("test", 1, 3407)
    obs = [{"scenario": s, "seed": k, "status": c.expected} for s in SCENARIOS for k in SEEDS]
    check = {"case_id": c.id, "valid": True, "problems": [], "expected": c.expected, "observations": obs}
    data = {"split": "test", "case_manifest": [asdict(c)], "selected_cases": [c.id],
            "seed": 3407, "suite_hash": suite_hash(),
            "label_validation": {"scenarios": list(SCENARIOS), "seeds": list(SEEDS),
                                 "scenario_seed_checks": len(obs), "runs": [check]}}
    assert _registered_inputs(data)[c.id]["sql"] == c.sql
    with pytest.raises(ValueError):
        _registered_inputs({**data, "split": "challenge"})
    with pytest.raises(ValueError):
        _registered_inputs({**data, "case_manifest": [{**asdict(c), "sql": "SELECT 1"}]})
    obs[0]["status"] = "error"
    with pytest.raises(ValueError):
        _registered_inputs(data)
    obs[0] = obs[1]
    with pytest.raises(ValueError):
        _registered_inputs(data)

def test_latency_stage_deltas_are_paired_and_do_not_impute_missing_timers():
    before = {"task_id": "a", "expected": "passed", "predicted": "passed", "elapsed_ms": 60,
              "model_attempts": 2, "tool_attempts": 1, "tool_audit": [{"elapsed_ms": 8}],
              "usage": [{"ttft_ms": 12, "prompt_eval_ms": 11}, {"ttft_ms": 14, "prompt_eval_ms": 13}]}
    after = {**before, "elapsed_ms": 50, "tool_audit": [{"elapsed_ms": 11}],
             "usage": [{"ttft_ms": 7, "prompt_eval_ms": 6}, {"ttft_ms": 10, "prompt_eval_ms": 9}]}
    result = contrast([(after, before)])
    timers = result["mean_stage_deltas_ms"]
    assert result["mean_delta_ms"]["value"] == -10
    assert timers["first_call_ttft_ms"]["value"] == -5
    assert timers["tool_sum_ms"]["value"] == 3
    assert timers["model_sum_prompt_eval_ms"]["value"] == -9
    assert timers["model_sum_eval_ms"] is None
    assert timers["model_sum_latency_ms"] is None
    assert contrast([({**after, "tool_audit": []}, before)])["mean_stage_deltas_ms"]["tool_sum_ms"] is None

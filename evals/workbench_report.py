"""Offline V3 report. Read existing audits and local experiment artifacts without invoking models.

All published output is aggregate. Never include learner identifiers, SQL, prompts,
provider payloads or evaluation keys. Bootstrap intervals are exploratory.
"""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

from evals.inference import Grouped, planning, summarize_values
from evals.sql_audit import aggregate_status
from evals.report_checks import (external_report, input_report, profile_report, property_report,
                                 regression_gate, review_report, routing_report)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _metric(g, rows, event, include=lambda r: True):
    return g.ratio([int(include(r) and event(r)) for r in rows], [int(include(r)) for r in rows])


def _grade(rows, group="task_id"):
    g = Grouped(r[group] for r in rows)
    positive = lambda r: r["expected"] == "mismatch"
    decision = lambda r: r["predicted"] == "mismatch"
    tp = [int(positive(r) and decision(r)) for r in rows]
    pp = [int(decision(r)) for r in rows]
    actual = [int(positive(r)) for r in rows]
    confusion = defaultdict(Counter)
    for r in rows:
        confusion[r["expected"]][r["predicted"]] += 1
    return {"rows": len(rows), "clusters": g.clusters, "expected_by_predicted": dict(confusion),
            "accuracy": _metric(g, rows, lambda r: r["predicted"] == r["expected"]),
            "abstention": _metric(g, rows, lambda r: r["predicted"] == "unknown"),
            "false_accusation": _metric(g, rows, lambda r: r["predicted"] in
                                       {"mismatch", "rejected", "requirement_mismatch"}, lambda r: r["expected"] == "passed"),
            "false_acceptance": _metric(g, rows, lambda r: r["predicted"] == "passed", lambda r: r["expected"] != "passed"),
            "mismatch_precision": g.ratio(tp, pp), "mismatch_recall": g.ratio(tp, actual),
            "mismatch_f1": g.ratio([2*n for n in tp], [a+b for a, b in zip(pp, actual, strict=True)]),
            "method_recall": _metric(g, rows, lambda r: r["predicted"] == "requirement_mismatch",
                                    lambda r: r["expected"] == "requirement_mismatch"),
            "rejection_recall": _metric(g, rows, lambda r: r["predicted"] == "rejected",
                                       lambda r: r["expected"] == "rejected")}


def audit_report(report):
    validation = report["label_validation"]
    groups = {k: name for name, tasks in report["task_splits"].items() for k in tasks}
    cases = {c["id"]: c for c in report["case_manifest"]}
    coverage = {(seed, s) for seed in validation["seeds"] for s in validation["scenarios"]}
    if (not coverage or not cases or len(cases) != len(report["case_manifest"])
            or len(cases) != len(validation["runs"]) or set(cases) != {r["case_id"] for r in validation["runs"]}):
        raise ValueError("Incomplete case audit.")
    if report.get("split") == "all" and report.get("suite_version") == "workbench-mutations-v3":
        payload = {"version": report["suite_version"], "cases": report["case_manifest"],
                   "splits": report["task_splits"], "provenance": report["provenance"],
                   "seeds": validation["seeds"], "scenarios": validation["scenarios"]}
        if (hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest() != report["suite_hash"]
                or report["selected_cases"] != list(cases)):
            raise ValueError("SQL labels, selection or task splits differ from the frozen audit.")
    grades, missed = [], Counter()
    for row in validation["runs"]:
        case = cases[row["case_id"]]
        obs = row["observations"]
        if (len(obs) != len(coverage) or {(o["seed"], o["scenario"]) for o in obs} != coverage or
                row["expected"] != case["expected"]):
            raise ValueError("Missing, repeated or inconsistent audit observation.")
        statuses = {aggregate_status({o["status"] for o in obs if o["seed"] == seed}) for seed in validation["seeds"]}
        verdict = next(iter(statuses)) if len(statuses) == 1 else "inconsistent"
        grades.append({"task_id": case["task_id"], "split": groups[case["task_id"]],
                       "expected": row["expected"], "predicted": verdict})
        if row["expected"] == "mismatch":
            for count, scenario in enumerate(validation["scenarios"], 1):
                included = set(validation["scenarios"][:count])
                for seed in validation["seeds"][:1]:
                    if not any(o["seed"] == seed and o["scenario"] in included and o["status"] == "mismatch" for o in obs):
                        missed[scenario] += 1
    return {"suite": report["suite_version"], "suite_hash": report["suite_hash"],
            "engine_sources": report["engine_source_sha256"],
            "cases": len(cases), "seeds": validation["seeds"], "scenarios": validation["scenarios"],
            "observations": len(cases)*len(coverage), "passed": validation["passed"],
            "failures": len(validation["failures"]), "labels_changed": validation["labels_changed"],
            "families": Counter(c["family"] for c in cases.values()),
            "first_seed_mismatches_still_missed_after": {s: missed[s] for s in validation["scenarios"]},
            "first_witness": report["engine_baseline"]["first_counterexample"],
            "all": _grade(grades),
            "splits": {s: _grade([r for r in grades if r["split"] == s]) for s in set(groups.values())
                       if any(r["split"] == s for r in grades)}}


def _usage(row, metric):
    if row["model_attempts"] == 0:
        return 0
    if len(row["usage"]) != row["model_attempts"] or any(c.get(metric) is None for c in row["usage"]):
        return None
    return sum(c[metric] for c in row["usage"])


def _tier(r, *, raw=False):
    # On pre-policy traces the displayed tier was the planner suggestion.
    metrics = r["result"].get("metrics", {})
    displayed = metrics.get("context_use")
    return metrics.get("model_context_use", displayed) if raw else displayed


def _complete_sum(values):
    return sum(values) if all(v is not None for v in values) else None


def _performance(rows):
    usage = {name: [_usage(r, name) for r in rows] for name in
             ("prompt_tokens", "completion_tokens", "total_tokens", "ttft_ms", "load_ms", "prompt_eval_ms", "eval_ms", "latency_ms")}
    first = [r["usage"][0].get("ttft_ms") if r["usage"] else None for r in rows]
    totals = {name: _complete_sum(v) for name, v in usage.items() if name.endswith("_tokens")}
    return {"elapsed_ms": summarize_values(r["elapsed_ms"] for r in rows),
            "tokens": totals, "model_attempts": sum(r["model_attempts"] for r in rows),
            "tool_attempts": sum(r["tool_attempts"] for r in rows),
            "tools": Counter(t["tool"] for r in rows for t in r["tool_audit"]),
            "first_call_ttft_ms": summarize_values(first),
            "sums_per_request": {name: summarize_values(values) for name, values in usage.items()},
            "tool_time_per_request_ms": summarize_values(sum(t["elapsed_ms"] for t in r["tool_audit"]) for r in rows),
            "timeout_requests": sum(bool(r["timeout"]) for r in rows),
            "fallback_requests": sum(bool(r["fallback_reason"]) for r in rows)}


def arm_report(rows):
    g = Grouped(r["task_id"] for r in rows)
    tools = [r for r in rows if r.get("tool_verdict") is not None]
    mis = lambda r: r["expected"] == "mismatch"
    out = {**_grade(rows), "performance": _performance(rows),
           "verdict_basis": Counter(r["verdict_basis"] for r in rows),
           "tool_verdict_coverage": len(tools),
           "tool_verdict_correct": sum(r["expected"] == r["tool_verdict"] for r in tools),
           "answer_differs_from_tool": sum(r["tool_verdict"] != r["predicted"] for r in tools),
           "evidence_consistency": _metric(g, rows, lambda r: r["evidence_consistent"],
                                         lambda r: r["evidence_consistent"] is not None),
           "verified_witness_or_locator_recall": _metric(g, rows, lambda r: any(
               c["valid"] for c in r["counterexamples"]), mis),
           "verified_full_witness_recall": _metric(g, rows, lambda r: any(
               c["payload_verified"] for c in r["counterexamples"]), mis),
           "first_tool": Counter(r["tool_audit"][0]["tool"] if r["tool_audit"] else "none" for r in rows),
           "fallbacks": Counter(r["fallback_reason"] for r in rows if r["fallback_reason"]),
           "tier_use": Counter(_tier(r) or "unreported" for r in rows)}
    if any(_tier(r) is not None for r in rows):
        out["model_tier_use"] = Counter(_tier(r, raw=True) or "unreported" for r in rows)
        metrics = [r["result"].get("metrics", {}) for r in rows]
        out["policy"] = Counter(m.get("context_policy", "unreported") for m in metrics)
        out["citation_policy"] = Counter(m.get("evidence_policy", "unreported") for m in metrics)
        out["requests_with_citations_added"] = sum(bool(m.get("added_citations")) for m in metrics)
        out["tier_overridden"] = sum(_tier(r) != _tier(r, raw=True) for r in rows)
        for raw, prefix in ((False, "displayed_"), (True, "model_")):
            out[prefix+"target_tier_match"] = _metric(g, rows, lambda r: _tier(r, raw=raw) == r["target_tier"],
                                                        lambda r: bool(r.get("target_tier")))
            out[prefix+"supplied_tier_followed"] = _metric(g, rows, lambda r: _tier(r, raw=raw) == r["requested_tier"],
                                                            lambda r: bool(r.get("requested_tier")))
    return out


def _index(rows):
    index = {(r["case_id"], r.get("profile_index", 0), r.get("repeat", 0)): r for r in rows}
    if not rows or len(index) != len(rows):
        raise ValueError("Empty or duplicated arm observations.")
    return index


def matched(treatment, control, *, same_context=True, same_budget=True):
    a, b = _index(treatment), _index(control)
    if set(a) != set(b):
        raise ValueError("Unpaired inputs.")
    pairs = []
    for k in sorted(a):
        t, c = a[k], b[k]
        if (any(t[name] != c[name] for name in ("task_id", "input_hash", "expected", "input"))
                or (same_budget and t["budget"] != c["budget"])):
            raise ValueError("Unequal task, input, label or budget in paired experiment.")
        if same_context:
            if "context_hash" in t and "context_hash" in c:
                same = t["context_hash"] == c["context_hash"]
            else:
                same = ("learning_context" in t["result"] and "learning_context" in c["result"] and
                        t["result"]["learning_context"] == c["result"]["learning_context"])
            if not same:
                raise ValueError("Missing or unequal paired context.")
        pairs.append((t, c))
    return pairs


def contrast(pairs):
    g = Grouped(t["task_id"] for t, _ in pairs)
    def difference(func):
        return g.difference([func(a) for a, _ in pairs], [func(b) for _, b in pairs])
    left, right = zip(*pairs)
    lt, rt = [[r["elapsed_ms"] for r in side] for side in (left, right)]
    result = {"pairs": len(pairs), "clusters": g.clusters,
              "accuracy_delta": difference(lambda r: r["predicted"] == r["expected"]),
              "mean_delta_ms": difference(lambda r: r["elapsed_ms"]),
              "p50_delta_ms": g.quantile_difference(lt, rt, .50),
              "p95_delta_ms": g.quantile_difference(lt, rt, .95),
              "model_call_delta": difference(lambda r: r["model_attempts"]),
              "tool_call_delta": difference(lambda r: r["tool_attempts"])}
    # Provider stages, time to first content, and total latency overlap. Never add
    # them as disjoint components. Suppress a series if either side lacks a timer.
    def tool_duration(row):
        entries = row.get("tool_audit", [])
        if len(entries) != row["tool_attempts"]:
            return None
        return _complete_sum([item.get("elapsed_ms") for item in entries])

    clocks = {"tool_sum_ms": tool_duration,
              "first_call_ttft_ms": lambda r: r["usage"][0].get("ttft_ms") if r["usage"] else None}
    for metric in ("load_ms", "prompt_eval_ms", "eval_ms", "latency_ms"):
        clocks["model_sum_"+metric] = lambda row, key=metric: _usage(row, key)
    result["mean_stage_deltas_ms"] = {
        name: difference(timer) if all(timer(r) is not None for side in (left, right) for r in side) else None
        for name, timer in clocks.items()}
    for name in ("total_tokens", "prompt_tokens", "completion_tokens"):
        if all(_usage(r, name) is not None for side in (left, right) for r in side):
            result[name+"_delta"] = difference(lambda r: _usage(r, name))
            amounts = [sum(_usage(r, name) for r in side) for side in (left, right)]
            result[name+"_relative_change"] = amounts[0]/amounts[1]-1 if amounts[1] else None
        else:
            result[name+"_delta"] = result[name+"_relative_change"] = None
    return result


def same_trace(pairs):
    """Exploratory subset only. Conditioning on actions can introduce selection bias."""
    from evals.workbench import _without_volatile

    selected = []
    for a, b in pairs:
        if (a["model_attempts"] == b["model_attempts"] and a["tool_attempts"] == b["tool_attempts"]
                and len(a["tool_audit"]) == len(b["tool_audit"]) == a["tool_attempts"]
                and _without_volatile(a["tool_audit"]) == _without_volatile(b["tool_audit"])):
            selected.append((a, b))
    return {"eligible": len(pairs), "matched_pairs": len(selected),
            "scope": "Post-hoc subset with equal call counts, ordered tool names, arguments and observations "
                     "after removing elapsed time and result fingerprints. Not randomized within this subset.",
            "contrast": contrast(selected) if selected else None}


def _validate_trial(row, case, budget):
    request = row["input"]
    digest = hashlib.sha256(json.dumps(request, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if (digest != row["input_hash"] or row["task_id"] != case["task_id"] or request["task"]["id"] != row["task_id"]
            or row["expected"] != case["expected"] or request["sql"] != case["sql"] or request["message"] != case["message"]):
        raise ValueError("Trial inputs or expected labels differ from the manifest.")
    if (row["budget"] != budget or row["model_attempts"] > budget["model_call_limit"]
            or row["tool_attempts"] > budget["tool_call_limit"]
            or sum(row["requested_output_tokens"]) > budget["total_requested_output_token_limit"]
            or any(n > budget["per_call_output_token_limit"] for n in row["requested_output_tokens"])
            or any(n > budget["per_call_input_utf8_byte_limit"] for n in row["model_input_bytes"])):
        raise ValueError("Unmatched or exceeded request budget.")


def _registered_inputs(data):
    """Rebuild the declared sample and coverage before trusting any model measurements."""
    from dataclasses import asdict
    from evals.local_experiment import sample
    from evals.workbench import frozen_input
    from evals.workbench_v3 import SCENARIOS, SEEDS, suite_hash

    audit = data["label_validation"]
    cases = sample(data["split"], len(data["case_manifest"]), data["seed"])
    expected = {c.id: c.expected for c in cases}
    grid = {(seed, scene) for seed in SEEDS for scene in SCENARIOS}
    if (data["suite_hash"] != suite_hash() or data["selected_cases"] != list(expected)
            or data["case_manifest"] != [asdict(c) for c in cases]):
        raise ValueError("Study does not match the registered SQL sample.")
    if (audit["scenarios"] != list(SCENARIOS) or audit["seeds"] != list(SEEDS)
            or audit["scenario_seed_checks"] != len(cases)*len(grid) or len(audit["runs"]) != len(cases)
            or {r["case_id"] for r in audit["runs"]} != set(expected)):
        raise ValueError("Incomplete study label audit.")
    for item in audit["runs"]:
        obs = item["observations"]
        if (not item["valid"] or item["problems"] or expected[item["case_id"]] != item["expected"]
                or len(obs) != len(grid) or {(o["seed"], o["scenario"]) for o in obs} != grid
                or any(aggregate_status({o["status"] for o in obs if o["seed"] == seed}) != item["expected"]
                       for seed in SEEDS)):
            raise ValueError("Unexpected label observation in the study audit.")
    return {c.id: frozen_input(c) for c in cases}


def study_report(data):
    from evals.local_experiment import STUDIES

    by_arm = defaultdict(list)
    manifest = {c["id"]: c for c in data["case_manifest"]}
    designs = tuple(data["arms"])
    validation = data["label_validation"]
    if (not validation["passed"] or validation["failures"] or validation["labels_changed"]
            or not manifest or len(manifest) != len(data["case_manifest"]) or validation["cases"] != len(manifest)
            or set(designs) != set(STUDIES[data["study"]]) or len(designs) != len(set(designs))):
        raise ValueError("Unexpected arms, duplicate cases or unverified labels.")
    inputs = _registered_inputs(data)
    for row in data["runs"]:
        if row["arm"] not in designs or row["case_id"] not in manifest:
            raise ValueError("Unregistered arm or case.")
        if (row["input"] != inputs[row["case_id"]] or row["split"] != data["split"]
                or row["verdict_correct"] is not (row["predicted"] == row["expected"])):
            raise ValueError("Trial task, split or computed grade is inconsistent.")
        _validate_trial(row, manifest[row["case_id"]], data["budgets"][row["arm"]])
        by_arm[row["arm"]].append(row)
    if set(by_arm) != set(designs):
        raise ValueError("Missing study arm.")
    main = {"context": "epikt_recent", "factorial": "compact_state"}.get(data["study"], "agent")
    expected_ids = set(manifest)
    expected_keys = {(key, i) for key in expected_ids for i in range(data["repeats"])}
    for rows in by_arm.values():
        if len(rows) != len(expected_keys) or {(r["case_id"], r["repeat"]) for r in rows} != expected_keys:
            raise ValueError("Incorrect number of unique inputs or repeats.")
    contrasts = {}
    for arm in designs:
        if arm == main:
            continue
        pairs = matched(by_arm[main], by_arm[arm], same_budget=data["matched_ceilings"],
                        same_context=data["study"] != "context" and arm != "agent_without_context")
        if any(t["target_tier"] != c["target_tier"] for t, c in pairs):
            raise ValueError("Paired profiles have different target tiers.")
        contrasts[f"{main} - {arm}"] = contrast(pairs)
    if data["study"] == "factorial":
        # The interaction is a paired difference of differences, *not*
        # a comparison of aggregate medians over unmatched requests.
        contrasts["compact - schema"] = contrast(matched(by_arm["compact"], by_arm["schema"]))
        contrasts["schema_state - schema"] = contrast(matched(by_arm["schema_state"], by_arm["schema"]))
        with_state = matched(by_arm["compact_state"], by_arm["schema_state"])
        without_state = matched(by_arm["compact"], by_arm["schema"])
        contrasts["compact_vs_schema_identical_trace_with_state"] = same_trace(with_state)
        contrasts["compact_vs_schema_identical_trace_without_state"] = same_trace(without_state)
        g = Grouped(t["task_id"] for t, _ in with_state)
        interaction = {}
        for key in ("elapsed_ms", "total_tokens"):
            def value(r):
                return r["elapsed_ms"] if key == "elapsed_ms" else _usage(r, "total_tokens")
            if all(value(r) is not None for block in (with_state, without_state) for pair in block for r in pair):
                interaction[key] = g.difference(*[[value(a)-value(b) for a, b in pairs]
                                                  for pairs in (with_state, without_state)])
        contrasts["interaction"] = interaction
    if data["study"] in ("six", "planning"):
        tool = [{**r, "predicted": r["tool_verdict"] or "unknown"} for r in by_arm["fixed"]]
        contrasts["agent - fixed_tool"] = contrast(matched(by_arm["agent"], tool, same_budget=data["matched_ceilings"]))
    return {**{k: data.get(k) for k in ("model", "model_digest", "model_interface", "fingerprint", "suite_hash",
             "study", "split", "repeats", "arm_order", "profiles", "distinct_learners_used", "matched_ceilings",
             "index_sha256", "budgets", "seed", "unmapped_tasks")},
            "cases": len(expected_ids), "expected": Counter(c["expected"] for c in data["case_manifest"]),
            "source_sha256": {**data["engine_source_sha256"], **data["pipeline_source_sha256"], **data["sources"]},
            "runs": len(data["runs"]), "tiers": Counter(r["target_tier"] or "unavailable" for r in by_arm[main]),
            "arms": {arm: arm_report(by_arm[arm]) for arm in designs}, "contrasts": contrasts}


def historical(v3, v4):
    if (v3.get("coach_protocol") != "v3" or v4.get("coach_protocol") != "v4" or v3["model"] != v4["model"]):
        raise ValueError("Historical comparison expects v3 and v4 on the same model.")
    before, after = ([r for r in data["runs"] if r["arm"] == "agent"] for data in (v3, v4))
    return {"model": v3["model"], "concurrency": [v3.get("concurrency"), v4.get("concurrency")],
            "co_scheduled_arms": [sorted({r["arm"] for r in d["runs"]}) for d in (v3, v4)],
            "verified": "same frozen user input, learner snapshot, model and per-arm budget",
            "limitations": "Separate runs; different co-scheduled arms. Prompt and state representation changed together.",
            "before": _performance(before), "after": _performance(after),
            "v4_minus_v3": contrast(matched(after, before)),
            "v4_minus_v3_identical_trace": same_trace(matched(after, before))}


def retrieval_report(data):
    modes = data["reports"]
    base = modes["keyword"]["rows"]
    if (len({r["case"] for r in base}) != data["cases"] or len(base) != data["cases"] or
            {r["case"] for r in base} != {r["case"] for r in modes["hybrid"]["rows"]}):
        raise ValueError("Missing or duplicate retrieval IDs.")
    def paired_key(r):
        return r["case"], r["kind"], r["family"], r["required"]
    out = {}
    for mode, value in modes.items():
        rows = value["rows"]
        if list(map(paired_key, rows)) != list(map(paired_key, base)):
            raise ValueError("Unmatched knowledge queries.")
        positives = [r for r in rows if r["required"]]
        g_rows = [r for r in positives if r["family"]]
        g = Grouped(r["family"] for r in g_rows)
        out[mode] = {**value["summary"], "matched": sum(r["matched"] for r in positives),
                     "required": sum(r["required"] for r in positives),
                     "grouped_subset": {"questions": len(g_rows), "clusters": g.clusters,
                                        "recall_at_3": g.ratio([r["matched"] for r in g_rows],
                                                               [r["required"] for r in g_rows]),
                                        "mrr_at_3": g.ratio(r["reciprocal_rank"] for r in g_rows),
                                        "ndcg_at_3": g.ratio(r["ndcg"] for r in g_rows)}}
    pairs = [(r, b) for r, b in zip(modes["hybrid"]["rows"], base, strict=True) if r["required"] and r["family"]]
    g = Grouped(r["family"] for r, _ in pairs)
    return {"cases": len(base), "cases_sha256": data["cases_sha256"], "modes": out,
            "grouped_subset": "Positive short and composed questions grouped by first card. Shared second cards remain.",
            "hybrid_minus_keyword_on_grouped_subset": {
                "recall_at_3": g.ratio([a["matched"]-b["matched"] for a, b in pairs], [a["required"] for a, _ in pairs]),
                **{metric: g.difference([a[metric] for a, _ in pairs], [b[metric] for _, b in pairs])
                   for metric in ("reciprocal_rank", "ndcg")}}}


def diagnosis_report(data):
    result = {}
    for name, summary in data["summary"].items():
        rows = [r for r in data["runs"] if r["strategy"] == name]
        if len(rows) != len(set(r["case_id"] for r in rows)) or len(rows) != summary["cases"]:
            raise ValueError("Duplicate or incomplete diagnosis rows.")
        g = Grouped(r["fixture_id"] for r in rows)
        result[name] = {**summary, "fixture_clusters": g.clusters, "completion_rate": g.ratio(
            r["complete_diagnosis"] for r in rows), "miss_ids": [r["case_id"] for r in rows if not r["complete_diagnosis"]]}
    return result


def compile_reports(args):
    report = {"version": "workbench-v3.1",
              "methods": {"draws": 5000, "seed": 3407, "interval": "paired percentile cluster bootstrap, 95%",
                          "estimand": "Ratio of totals. Keep repeats and variants in their task cluster. Unknown counts as incorrect.",
                          "limits": "Internal regression; no production claims. Few, degenerate or sparse clusters are inconclusive.",
                          "units": "SQL task; primary course card for new retrieval subset; diagnosis fixture; KT learner (existing report).",
                          "latency": "ms; provider timing parts can overlap. Quantiles descriptive, especially small-sample tails.",
                          "comparison": "Treatment minus control. Exploratory, no family-wise multiplicity correction."},
              "sample_planning": planning()}
    for key, func in [("audit", audit_report), ("inputs", input_report), ("retrieval", retrieval_report),
                      ("diagnosis", diagnosis_report), ("properties", property_report), ("profiles", profile_report),
                      ("routing", routing_report), ("external", external_report)]:
        if path := getattr(args, key):
            report[key] = func(read(path))
    if args.kt:
        d = read(args.kt)
        report["kt"] = {k: d[k] for k in ("fold", "protocol", "supported_targets", "covered_targets",
                        "passes_scoring_gate", "common_coverage", "strongest_baseline", "paired_brier_delta_95")}
    if bool(args.history_v3) != bool(args.history_v4):
        raise ValueError("Provide both historical reports.")
    if args.history_v3:
        report["historical"] = historical(read(args.history_v3), read(args.history_v4))
    if args.load:
        from evals.report_checks import load_report
        report["load"] = load_report(read(args.load))
    studies = {}
    for path in args.study:
        study = study_report(read(path))
        name = study["study"]
        if name == "six" and study["split"] == "challenge":
            name = "six_challenge"
        if name in report:
            raise ValueError("Duplicate study.")
        report[name] = study
        studies[name] = path
    report["source_artifact_sha256"] = {k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in vars(args).items()
                                        if k != "output" and isinstance(v, Path)}
    for name, path in studies.items():
        report["source_artifact_sha256"]["study_"+name] = hashlib.sha256(path.read_bytes()).hexdigest()
    if args.parity:
        data = read(args.parity)
        if data["audit_sha256"] != report["source_artifact_sha256"].get("audit"):
            raise ValueError("Parity must use the supplied audit.")
        sources = report["audit"]["engine_sources"]
        if data["sources"] != {k+".py": sources["sql_lab."+k] for k in ("workbench", "query_worker")}:
            raise ValueError("The interactive and offline audits used different SQL engines.")
        report["parity"] = {key: data[key] for key in ("audit_sha256", "suite_hash", "cases", "seed", "paired",
                            "task_count", "outcomes", "first_witness", "sources", "passed", "scope")}
        report["parity"]["failures"] = len(data["failures"])
    if args.replay or args.review_key:
        if "six" not in report:
            raise ValueError("Supply the original six-arm study to verify replay and review selection.")
        if args.replay:
            replay = read(args.replay)
            if (replay["source_sha256"] != report["source_artifact_sha256"]["study_six"]
                    or replay["input_fingerprint"] != report["six"]["fingerprint"]
                    or replay["trials"] != report["six"]["runs"]):
                raise ValueError("Replay source differs from the six-arm study.")
            report["replay"] = {key: replay[key] for key in ("source_sha256", "input_fingerprint", "trials",
                                                               "method", "arms", "changed_predictions")}
        if args.review_key:
            report["review"] = review_report(read(args.review_key), report["six"])
    if args.challenge_review_key:
        if "six_challenge" not in report:
            raise ValueError("Supply the corresponding six-arm challenge study.")
        report["challenge_review"] = review_report(read(args.challenge_review_key), report["six_challenge"])
    if len({v["suite_hash"] for v in report.values() if isinstance(v, dict) and "suite_hash" in v}) > 1:
        raise ValueError("Do not combine results from different SQL suites.")
    report["regression_gate"] = regression_gate(report)
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("audit", "inputs", "kt", "retrieval", "diagnosis", "history-v3", "history-v4", "load",
                 "properties", "profiles", "routing", "external", "review-key", "challenge-review-key", "replay", "parity"):
        cli.add_argument("--"+name, type=Path)
    cli.add_argument("--require-regression-pass", action="store_true",
                     help="Write the aggregate and exit nonzero on missing or failed SQL/input checks.")
    cli.add_argument("--study", action="append", default=[], type=Path)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    result = compile_reports(args)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        f.write("\n")
    if args.require_regression_pass and not result["regression_gate"]["passed"]:
        raise SystemExit("SQL regression gate failed or incomplete. See the output report.")


if __name__ == "__main__":
    main()

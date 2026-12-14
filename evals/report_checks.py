"""Cross-check local evidence before publishing aggregate V3 results."""

from collections import Counter
import hashlib
import json


def input_report(data):
    rows = data["rows"]
    failures = [r for r in rows if r["expected"] != r["predicted"]]
    if (not rows or len(rows) != data["cases"] or len({r["id"] for r in rows}) != len(rows)
            or Counter(r["expected"] for r in rows) != data["expected"] or failures != data["failures"]
            or data["passed"] != (not failures)):
        raise ValueError("Inconsistent or incomplete nonstandard input results.")
    from evals.nonstandard import examples
    registered = {(c.task+"/"+c.name, c.task, c.expected) for c in examples()}
    if len(rows) == len(registered) and {(r["id"], r["task"], r["expected"]) for r in rows} != registered:
        raise ValueError("Input IDs or labels are inconsistent with the registered suite.")
    return {**{k: data[k] for k in ("cases", "expected", "passed", "sha256", "scope")}, "failures": len(failures)}


def property_report(data):
    c = data["counts"]
    remaining = data["negative_controls_without_witness"]
    # Five transformations per seed and one reference permutation per task.
    repeats = len(data["fixture_seeds"])
    inspected = sum(c.get(status, 0) for status in ("passed", "requirement_mismatch", "mismatch"))
    if (c["variant_observations"] != inspected*repeats*5
            or c["reference_permutation_checks"] != c["tasks"]*repeats
            or c["mismatch"] != c.get("negative_witnesses", 0) + len(remaining)
            or len(set(remaining)) != len(remaining) or bool(data["failures"]) == data["passed"]):
        raise ValueError("Inconsistent property audit.")
    return {**{k: data[k] for k in ("suite_hash", "selection_hash", "seed", "fixture_seeds", "passed", "counts",
               "negative_per_task", "negative_controls_without_witness", "interpretation")}, "failures": len(data["failures"])}


def profile_report(data):
    if (data["tasks"]+len(data["unmapped_tasks"]) != data["catalog_tasks"]
            or data["tasks"]*data["profiles_per_task"] != sum(data["task_profile_tiers"].values())):
        raise ValueError("Invalid learner profile denominator.")
    return {k: data[k] for k in ("suite", "tasks", "profiles_per_task", "catalog_tasks", "unmapped_tasks",
                                "mapped_topics", "distinct_learner_rows", "task_profile_tiers")}


def routing_report(data):
    from evals.route_study import aggregate

    rows = data["rows"]
    counts = data["selector"]
    n = counts["cases"]
    expected = {"hybrid", "planner"} if data["planner"] else {"hybrid"}
    if set(rows) != expected or set(data["summary"]) != expected:
        raise ValueError("Unexpected routing arms.")
    indices = {}
    for name, arm in rows.items():
        indices[name] = {row["case"]: row for row in arm}
        target = n if data["planner"] else counts["direct"]
        if (len(arm) != target or len(indices[name]) != target or aggregate(arm) != data["summary"][name]):
            raise ValueError("Incomplete or inconsistent routing measurements.")
    out = {k: data.get(k) for k in ("version", "input_sha256", "selector", "planner", "model_digest",
                                    "sources", "limitations", "summary")}
    if data["planner"]:
        if set(indices["hybrid"]) != set(indices["planner"]):
            raise ValueError("Unpaired routing cases.")
        paired = Counter()
        delegated = 0
        for key, row in indices["hybrid"].items():
            planner = indices["planner"][key]
            if row["intent"] != planner["intent"]:
                raise ValueError("Intent changed between arms.")
            if row.get("delegated"):
                if row != {**planner, "delegated": True}:
                    raise ValueError("Delegated result differs from the recorded planner response.")
                delegated += 1
            elif row["calls"] != 0:
                raise ValueError("A direct response made model calls.")
            a, b = row["observable_success"], planner["observable_success"]
            if (a is None) != (b is None):
                raise ValueError("Mismatched grade support.")
            paired["not_scored" if a is None else "both" if a and b else
                   "hybrid_only" if a else "planner_only" if b else "neither"] += 1
        if delegated != n-counts["direct"]:
            raise ValueError("Inconsistent delegation count.")
        out["paired_outcomes"] = paired
    return out


def panel_coverage(results):
    """Show supported, agreeing and excluded counts for each unanimous vote, not just accuracy."""
    output = {}
    for vote, match in (("all_full", "matched"), ("all_below_full", "different")):
        group = Counter(results["by_panel"].get(vote, {}))
        observed = group["matched"] + group["different"]
        output[vote] = {"total": group.total(), "comparable": observed, "agreed": group[match],
                        "disagreed": observed-group[match], "not_comparable": group.total()-observed}
    total, covered, agreed = (sum(r[key] for r in output.values()) for key in ("total", "comparable", "agreed"))
    if total != results["strong_panel_cases"] or covered != results["comparable_to_panel"]:
        raise ValueError("Inconsistent unanimous panel denominator.")
    for name in ("agreement_on_comparable", "agreement_by_learner"):
        if covered:
            metric = results[name]
            if (metric["denominator"] != covered or metric["numerator"] != agreed
                    or abs(metric["value"]-agreed/covered) > 1e-7):
                raise ValueError("Inconsistent conditional agreement.")
    return output


def external_report(data):
    """Copy only the aggregate fields written by evals.external_sql."""
    from evals.external_sql import ARCHIVE

    if data["source"] != ARCHIVE:
        raise ValueError("Unexpected public dataset or input version.")
    stats = data["source_stats"]
    sizes = {"graded": stats["panel_submissions"], "all": stats["course_submissions"],
             "source_flagged": stats["course_categories"]["cheating"]}
    selected = {}
    for name, group in data["groups"].items():
        if name not in {*sizes, "first_per_learner_exercise"} or group["n"] != sizes.get(name, group["n"]):
            raise ValueError("Unexpected external group size.")
        matrix = group["transition"]
        before = Counter({k: sum(row.values()) for k, row in matrix.items()})
        after = Counter()
        for row in matrix.values():
            after.update(row)
        entry = {k: group[k] for k in ("n", "distinct_learners", "distinct_programs", "issues", "transition")}
        for phase, totals in (("original", before), ("augmented", after)):
            results = group[phase]
            if (sum(totals.values()) != group["n"] or totals != results["decisions"]
                    or totals["matched"]+totals["different"] != results["executed_both_results"]):
                raise ValueError("Incomplete public submission outcomes.")
            for dimension in ("by_source_category", "by_panel", "by_exercise"):
                grouped = Counter()
                for part in results[dimension].values():
                    if any(type(v) is not int or v < 0 for v in part.values()):
                        raise ValueError("Invalid external count.")
                    grouped.update(part)
                if grouped != totals:
                    raise ValueError("Broken external subgroup totals.")
            include = ("decisions", "by_source_category", "by_panel", "by_exercise",
                       "strong_panel_cases", "comparable_to_panel", "executed_both_results",
                       "agreement_on_comparable", "agreement_by_learner", "comparable_fraction",
                       "panel_full_credit_mismatches_by_task", "mean_human_score_by_decision")
            entry[phase] = {k: results[k] for k in include if k in results}
            if name == "graded":
                entry[phase]["unanimous_coverage"] = panel_coverage(results)
        if added := group.get("additional_witnesses"):
            changed = matrix.get("matched", {}).get("different", 0)
            eligible = changed+matrix.get("matched", {}).get("matched", 0)
            if (changed != added["changed"] or eligible != added["eligible"]
                    or added["changed_programs"] > changed or added["changed_learners"] > changed
                    or sum(added["by_exercise"].values()) != changed
                    or sum(added["by_first_stress_instance"].values()) != changed
                    or any((added[k]["numerator"], added[k]["denominator"]) != (changed, eligible)
                           for k in ("fraction_by_learner", "fraction_by_exercise"))):
                raise ValueError("Inconsistent stress witness counts.")
            entry["additional_witnesses"] = added
        selected[name] = entry
    if "graded" not in selected or len(data["reference_controls"]) != stats["course_exercises"]:
        raise ValueError("Missing graded panel or external controls.")
    result = {**{k: data[k] for k in ("source", "source_stats", "code", "reference_controls",
                      "control_timeouts_before_single_retry", "scope", "panel_policy", "limitations")},
              "groups": selected}
    if "paired_panel" in data:
        pair = data["paired_panel"]
        if pair["comparable_both"] > min(selected["graded"][s]["comparable_to_panel"] for s in ("original", "augmented")):
            raise ValueError("Unpaired panel comparison.")
        n = pair["comparable_both"]
        if n:
            change = pair["augmented_agreement"]-pair["original_agreement"]
            for label in ("delta_by_exercise", "delta_by_learner"):
                delta = pair[label]
                if (delta["denominator"] != n or delta["numerator"] != change
                        or delta["larger"]-delta["smaller"] != change
                        or delta["same"]+delta["smaller"]+delta["larger"] != n):
                    raise ValueError("Inconsistent paired panel changes.")
            for phase in ("original", "augmented"):
                metrics = selected["graded"][phase]
                if (n == metrics["comparable_to_panel"]
                        and pair[phase+"_agreement"] != metrics["agreement_on_comparable"]["numerator"]):
                    raise ValueError("Incorrect paired panel agreement.")
        result["paired_panel"] = pair
    if follow := data.get("stress_follow_up"):
        counts = follow["first_instance_programs"]
        added = selected["all"]["additional_witnesses"]
        first = added["by_first_stress_instance"]
        if (sum(counts.values()) > added["changed_programs"] or
                sum(counts.values()) > first.get("1", first.get(1, 0))):
            raise ValueError("Inconsistent supplementary study population.")
        for exercise, probes in follow["probes"].items():
            for change in probes.values():
                if (not change["reference_checked"] or exercise not in counts
                        or sum(change["outcomes"].values()) != counts[exercise]):
                    raise ValueError("Unverified stress probe or missing responses.")
        result["stress_follow_up"] = follow
    return result


def review_report(key, six):
    """Describe the selection only. A prepared packet is not completed human review."""
    fields = ("focus", "seed", "random_cases", "alert_cases", "unique_cases", "responses")
    selected = {k: key["selection"][k] for k in fields}
    trials = key["trials"]
    if (key["fingerprint"] != six["fingerprint"] or selected["responses"] != len(trials)
            or len({r["case_id"] for r in trials}) != selected["unique_cases"]
            or len({r["case_id"] for r in trials if r["random"]}) != selected["random_cases"]
            or len({r["case_id"] for r in trials if r["alert"]}) != selected["alert_cases"]
            or Counter(r["arm"] for r in trials) != {a: selected["unique_cases"]*six["repeats"] for a in six["arms"]}):
        raise ValueError("Review selection is not paired to this source study.")
    return {"selection": selected, "status": "prepared_only", "human_scores_included": False}


def regression_gate(report):
    """Strict local engineering checks, never a claim about real student outcomes."""
    from course_content.sql_tasks import SCENARIOS
    from evals.nonstandard import examples
    from evals.workbench_cases import SEEDS
    from evals.workbench_v3 import CASES, TASK_IDS, suite_hash

    checks = {}
    audit = report.get("audit")
    if audit:
        checks["complete_frozen_suite"] = (
            audit["suite_hash"] == suite_hash() and audit["cases"] == len(CASES)
            and audit["scenarios"] == list(SCENARIOS) and audit["seeds"] == list(SEEDS)
            and audit["observations"] == len(CASES)*len(SCENARIOS)*len(SEEDS))
        checks["all_frozen_labels"] = (audit["passed"] and not audit["failures"] and not audit["labels_changed"]
                                       and audit["all"]["accuracy"]["numerator"] == len(CASES))
    if inputs := report.get("inputs"):
        cases = [vars(c) for c in examples()]
        expected = hashlib.sha256(json.dumps(cases, sort_keys=True).encode()).hexdigest()
        checks["nonstandard_inputs"] = (inputs["passed"] and not inputs["failures"]
                                        and inputs["cases"] == len(cases) and inputs["sha256"] == expected)
    if props := report.get("properties"):
        counts = props["counts"]
        checks["metamorphic_consistency"] = (
            props["suite_hash"] == suite_hash() and props["passed"] and not props["failures"]
            and counts["tasks"] == len(TASK_IDS) and len(set(props["fixture_seeds"])-set(SEEDS)) >= 2
            and counts["passed"] == sum(c.expected == "passed" and c.family != "reference_control" for c in CASES)
            and counts["requirement_mismatch"] == sum(c.expected == "requirement_mismatch" for c in CASES)
            and counts["mismatch"] >= 2*len(TASK_IDS))
    if parity := report.get("parity"):
        checks["online_parity"] = (bool(audit) and parity["passed"] and not parity["failures"]
            and parity["cases"] == len(CASES) and parity["task_count"] == len(TASK_IDS)
            and parity["outcomes"] == Counter(c.expected for c in CASES)
            and parity["paired"] == sum(c.family in {"reference_control", "regression"}
                                        or c.expected == "requirement_mismatch" for c in CASES)
            and parity["seed"] == audit["first_witness"]["seed"]
            and parity["first_witness"] == audit["first_witness"]["counts"])
    required = ("complete_frozen_suite", "all_frozen_labels", "nonstandard_inputs", "metamorphic_consistency")
    missing = [name for name in required if name not in checks]
    return {"checks": checks, "missing": missing, "passed": not missing and all(checks.values()),
            "scope": "Frozen SQL and input regressions only. No requirement to rediscover every negative control. "
                     "Does not certify SQL equivalence, teaching quality, latency or production readiness."}

def load_report(data):
    """Verify phase coverage and recompute marginal and paired latencies from the same requests."""
    from evals.workbench_load import compare_batches, phase_stats, stats

    matrix, mcp = data["asgi"], data["mcp"]
    if [r["users"] for r in matrix] != [1, 3, 6] or len({r["repeats"] for r in matrix}) != 1:
        raise ValueError("Expected a complete 1/3/6-user load matrix with equal repeats.")
    repeats = matrix[0]["repeats"]
    for row in matrix:
        records = row["records"]
        phases = ["cold", "warm"]
        if row.get("batch_minus_sequential") is not None:
            phases.extend(["sequential_cold", "sequential_warm"])
            if compare_batches(records) != row["batch_minus_sequential"]:
                raise ValueError("Incorrect paired load statistics.")
        expected = {(i, user, phase) for i in range(repeats) for user in range(row["users"]) for phase in phases}
        keys = {(r["iteration"], r["user"], r["phase"]) for r in records}
        tasks = {(r["iteration"], r["user"], r["task"]) for r in records}
        if (not keys or keys != expected or len(records) != len(keys) or len(tasks) != repeats*row["users"]
                or phase_stats(records) != row["rounds"]):
            raise ValueError("Inconsistent ASGI load data.")
    phases = ("start_and_first", "reuse")
    observed = mcp["records"]
    if (len(observed) != 2*repeats or {(r["iteration"], r["phase"]) for r in observed}
            != {(i, name) for i in range(repeats) for name in phases}
            or any(mcp[name] != stats([r["ms"] for r in observed if r["phase"] == name]) for name in phases)):
        raise ValueError("Inconsistent MCP startup data.")
    return {"asgi": [{k: r[k] for k in ("users", "repeats", "rounds", "seed", "batch_minus_sequential", "environment")
                       if k in r} for r in matrix], "mcp": {k: mcp[k] for k in phases}}

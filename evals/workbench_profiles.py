"""Paired teaching profiles. Never treat synthetic histories as learner data."""

from collections import Counter
from copy import deepcopy

from course_content.sql_tasks import task_view


def synthetic_profiles(task_id):
    from api.workbench import epikt_guidance_for_topic

    task = task_view(task_id)
    topic = task["topic"]
    profiles = []
    for n, (probability, history) in enumerate(((.35, "00010"), (.64, "01010"), (.65, "01011"),
                                                (.85, "11100"), (.86, "10111"), (.97, "11111")), 1):
        candidates = [{"topic": topic, "predicted_correct_probability": probability}]
        guidance = epikt_guidance_for_topic(topic, candidates, concepts=task["concepts"])
        guidance["source"] = "synthetic"
        profiles.append({
            "provenance": {"kind": "synthetic_fixture", "version": "tiers-v2", "profile": n,
                           "actual_learner_data": False, "actual_epikt_inference": False},
            "recent_independent_attempts": [{"topic": topic, "sequence": i, "correct": label == "1"}
                                            for i, label in enumerate(history, 1)],
            "epikt": {"available": False, "reason": "synthetic_profile", "candidates": []},
            "guidance": guidance, "confirmed_notes": [], "practice_activity": [],
            "constraints": ["合成分层测试，无真实学生数据或模型预测。"],
        })
    return profiles


def matrix(cases, by_task, fallback):
    """Each arm sees the same frozen task and profile; no outcome-driven selection."""
    for case in cases:
        profiles = by_task[case.task_id] if by_task else [fallback]
        for number, profile in enumerate(profiles, 1):
            yield case, number, deepcopy(profile)


def profile_summary(rows):
    counts = {}
    for row in rows:
        group = counts.setdefault(row["arm"], {})
        tier = row["target_tier"]
        bucket = group.setdefault(tier, Counter())
        bucket["runs"] += 1
        bucket["verdict_correct"] += int(row["verdict_correct"])
        observed = row["result"].get("metrics", {}).get("context_use")
        if row["arm"].startswith("agent"):
            expected = "none" if row["arm"] == "agent_without_context" else tier
            if expected:
                bucket["tier_matches"] += int(observed == expected)
                bucket["tier_denominator"] += 1
        bucket["fallback"] += int(bool(row["fallback_reason"]))
    return counts


def summarize_outcomes(rows):
    """Score separately collected unaided responses, linked by a blinded ID."""
    seen = set()
    totals = {}
    arms = {}
    for row in rows:
        key = (row["assignment_id"], row["stage"])
        if not isinstance(row["arm"], str) or not row["arm"].strip() or arms.setdefault(key[0], row["arm"]) != row["arm"]:
            raise ValueError("An assignment may not switch arms.")
        if not key[0] or key in seen or key[1] not in {"revision", "transfer"}:
            raise ValueError("Unique assignment ID and revision/transfer stage required.")
        seen.add(key)
        if type(row["correct"]) is not bool or type(row["assisted"]) is not bool:
            raise ValueError("Outcome flags must be boolean.")
        if row["assisted"]:
            continue
        bucket = totals.setdefault(row["arm"], {}).setdefault(row["stage"], Counter())
        bucket["attempts"] += 1
        bucket["correct"] += int(row["correct"])
    for stages in totals.values():
        for counts in stages.values():
            counts["rate"] = counts["correct"] / counts["attempts"]
    return totals


def assigned_outcomes(assignments, rows):
    """Separate missing and assisted outcomes from independently observed successes.

    An assignment list determines the denominator before outcomes are observed.
    Multiple assignments for one learner travel together in the bootstrap.
    No identifiers or free text appear in the returned report.
    """
    from collections import defaultdict
    from evals.inference import Grouped

    roster = {}
    groups = defaultdict(list)
    for entry in assignments:
        if (set(entry) != {"assignment_id", "learner_code", "arm"}
                or any(not isinstance(value, str) or not value.strip() for value in entry.values())
                or entry["assignment_id"] in roster):
            raise ValueError("Provide one unique assignment ID, a learner code and an arm.")
        roster[entry["assignment_id"]] = entry
        groups[entry["arm"]].append(entry)
    if not roster:
        raise ValueError("Missing assignment list.")
    rows = list(rows)
    summarize_outcomes(rows)  # Validate outcome types and uniqueness even for assisted attempts.
    observations = {}
    for row in rows:
        assignment = roster.get(row["assignment_id"])
        if not assignment or assignment["arm"] != row["arm"]:
            raise ValueError("Outcome has no matching assignment in the declared arm.")
        observations[row["assignment_id"], row["stage"]] = row
    result = {}
    for arm, entries in groups.items():
        grouped = Grouped(r["learner_code"] for r in entries)
        stages = {}
        independent = {}
        for stage in ("revision", "transfer"):
            data = [observations.get((r["assignment_id"], stage)) for r in entries]
            flags = [r is not None and not r["assisted"] for r in data]
            successes = [ok and row["correct"] for row, ok in zip(data, flags, strict=True)]
            independent[stage] = flags
            stages[stage] = {"missing": data.count(None), "assisted": sum(r is not None and r["assisted"] for r in data),
                             "independent": sum(flags), "independent_correct": sum(successes),
                             "independent_coverage": grouped.ratio(flags),
                             "correct_given_independent": grouped.ratio(successes, flags)}
        result[arm] = {"assigned": len(entries), "learners": grouped.clusters, "stages": stages,
                       "independent_both_stages": sum(a and b for a, b in zip(
                           independent["revision"], independent["transfer"], strict=True))}
    return {"assignments": len(roster), "arms": result, "learner_count": len({r["learner_code"] for r in roster.values()}),
            "interpretation": "Descriptive conditional rates. Missing and assisted attempts are separate. "
                              "Learner-cluster bootstrap. No causal effect is inferred."}


def main():
    """Summarize profile coverage or independent follow-ups without calling a provider."""
    import argparse
    from contextlib import redirect_stdout
    import json
    from pathlib import Path
    import sys

    cli = argparse.ArgumentParser(description=__doc__)
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument("--epikt-run", type=Path)
    source.add_argument("--outcomes", type=Path, help="JSON array of consented, pseudonymous follow-up attempts.")
    cli.add_argument("--catalog", type=Path)
    cli.add_argument("--assignments", type=Path, help="Prespecified assignment roster for --outcomes, including nonrespondents.")
    cli.add_argument("--suite", choices=("v2", "v3"), default="v2")
    cli.add_argument("--profiles", type=int, choices=range(2, 11), default=5)
    args = cli.parse_args()
    if args.assignments and not args.outcomes:
        cli.error("--assignments requires --outcomes")
    if args.outcomes:
        rows = json.loads(args.outcomes.read_text(encoding="utf-8"))
        result = (assigned_outcomes(json.loads(args.assignments.read_text(encoding="utf-8")), rows)
                  if args.assignments else summarize_outcomes(rows))
    else:
        if not args.catalog:
            cli.error("--epikt-run requires --catalog")
        from evals.workbench import build_epikt_snapshots
        from api.catalog import Catalog
        if args.suite == "v3":
            from evals.workbench_v3 import CASES
        else:
            from evals.workbench_v2 import CASES
        topics = {i.topic for i in Catalog.load(args.catalog).items.values()}
        tasks = {c.task_id: c for c in CASES}
        missing = {k for k in tasks if task_view(k)["topic"] not in topics}
        mapped = [c for k, c in tasks.items() if k not in missing]
        with redirect_stdout(sys.stderr):
            by_task = build_epikt_snapshots(args.epikt_run, args.catalog, mapped, profiles=args.profiles)
        profiles = [item for entries in by_task.values() for item in entries]
        result = {
            "suite": args.suite, "tasks": len(by_task), "profiles_per_task": args.profiles,
            "catalog_tasks": len(tasks), "unmapped_tasks": sorted(missing),
            "mapped_topics": sorted({task_view(k)["topic"] for k in by_task}),
            "distinct_learner_rows": len({p["provenance"]["learner_row_index"] for p in profiles}),
            "task_profile_tiers": Counter(p["guidance"]["recommended_context_use"] for p in profiles),
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

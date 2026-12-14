"""Extra, reproducible metamorphic checks on trusted course fixtures only.

Permuting physical inserts must leave a deterministic query's result unchanged.
Deleting or duplicating leaf facts need not preserve the result, but any pair
declared equivalent must still agree. All SQL uses the normal bounded worker.
"""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import random

from course_content.sql_tasks import TASK_IDS, _dataset, _get_task
from evals.workbench_v3 import CASES, suite_hash
from sql_lab.query_worker import MAX_REQUEST_BYTES
from sql_lab.workbench import _invoke, _requirements, _same_result


def instances(task_id, seed):
    """Do not mix source schemas or copy a child without its parent."""
    rng = random.Random(f"property-v1-{task_id}-{seed}")
    tables = _dataset(task_id, "mixed", seed)["tables"]
    yield "fresh", tables
    shuffled = deepcopy(tables)
    for table in shuffled:
        rng.shuffle(table["rows"])
    yield "permuted", shuffled
    # Every current leaf table has a single integer ID as its only key.
    # The worker enforces the actual constraints on insertion for each variant.
    base = tables[-1]["rows"]
    thin = deepcopy(tables)
    thin[-1]["rows"] = [r for r in base if rng.random() < .5]
    yield "subsampled", thin
    more = deepcopy(tables)
    next_key = max(r[0] for r in base)+1
    copies = rng.choices(base, k=min(6, len(base)))
    more[-1]["rows"].extend([[next_key+i, *r[1:]] for i, r in enumerate(copies)])
    yield "repeated", more
    isolated = deepcopy(tables)
    isolated[-1]["rows"] = [rng.choice(base)]
    yield "single_leaf", isolated


def execute(task, sql, fixtures):
    payload = {"mode": "audit", "fixtures": fixtures, "sql": sql, "allowed_tables": [t.name for t in task.tables],
               "ddl": [t.ddl for t in task.tables]}
    if len(json.dumps(payload, ensure_ascii=True).encode()) > MAX_REQUEST_BYTES:
        raise ValueError(f"Reduce seeds per batch for {task.id}.")
    output = _invoke(payload)
    if "results" not in output:
        return [output]*len(fixtures)
    return [{**row, "features": output["features"]} for row in output["results"]]


def run(*, seed=9137, rounds=2, negative_per_task=2):
    if not 1 <= rounds <= 3 or negative_per_task < 0:
        raise ValueError("Choose 1..3 rounds and a nonnegative number of negative controls.")
    rng = random.Random(seed)
    seeds = rng.sample(range(1000, 1_000_001), rounds)
    by_task = defaultdict(list)
    for c in CASES:
        by_task[c.task_id].append(c)
    counts, failures, unobserved = Counter(), [], []
    cases = []
    for key in TASK_IDS:
        task = _get_task(key)
        inputs = [(s, name, tables) for s in seeds for name, tables in instances(key, s)]
        fixtures = [f for _, _, f in inputs]
        reference = execute(task, task.reference_sql, fixtures)
        if any(r["status"] != "ok" for r in reference):
            raise RuntimeError(f"Reference worker failure for {key}.")
        stride = len(inputs)//rounds
        for i in range(0, len(reference), stride):
            if not _same_result(reference[i], reference[i+1], task.ordered):
                failures.append({"task": key, "seed": inputs[i][0], "reason": "unstable_reference"})
            counts["reference_permutation_checks"] += 1
        positive = [c for c in by_task[key] if c.family != "reference_control" and c.expected in ("passed", "requirement_mismatch")]
        pool = [c for c in by_task[key] if c.expected == "mismatch"]
        selected = positive + rng.sample(pool, min(negative_per_task, len(pool)))
        counts["tasks"] += 1
        for case in selected:
            actual = execute(task, case.sql, fixtures)
            cases.append(case.id)
            counts[case.expected] += 1
            counts["variant_observations"] += len(fixtures)
            different = False
            for (s, name, tables), a, e in zip(inputs, actual, reference, strict=True):
                problem = None
                if a["status"] != "ok":
                    problem = a.get("error") or a["status"]
                elif not _same_result(a, e, task.ordered):
                    different = True
                    if case.expected != "mismatch":
                        problem = "equivalence_counterexample"
                elif case.expected != "mismatch":
                    method = _requirements(task, a)
                    violation = bool(method and not method["satisfied"] and not method["allow_alternative"])
                    if violation != (case.expected == "requirement_mismatch"):
                        problem = "method_disagreement"
                if problem:
                    failures.append({"task": key, "case": case.id, "seed": s, "variant": name, "reason": problem,
                                     "fixture_sha256": sha256(json.dumps(tables, sort_keys=True).encode()).hexdigest()})
                    break
            else:
                if case.expected == "mismatch":
                    if different:
                        counts["negative_witnesses"] += 1
                    else:
                        unobserved.append(case.id)
        if counts["tasks"] % 10 == 0:
            print(f"{counts['tasks']} tasks, {len(cases)} programs", flush=True)
    return {"suite_hash": suite_hash(), "seed": seed, "fixture_seeds": seeds, "counts": counts,
            "selection_hash": sha256(json.dumps(cases).encode()).hexdigest(),
            "failures": failures, "negative_controls_without_witness": unobserved,
            "passed": not failures, "negative_per_task": negative_per_task,
            "interpretation": "No additional witness does not imply equivalence. Negative controls need not fail on every instance."}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--seed", type=int, default=9137)
    cli.add_argument("--rounds", type=int, default=2)
    cli.add_argument("--negative-per-task", type=int, default=2)
    args = cli.parse_args()
    result = run(seed=args.seed, rounds=args.rounds, negative_per_task=args.negative_per_task)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False, allow_nan=False)
    print(result["counts"], "failures", len(result["failures"]))
    raise SystemExit(int(not result["passed"]))

"""Check that the interactive path agrees with a full offline V3 audit.

Actual online results are compared with the frozen, seed-specific offline
observations, including the first mismatch rather than just a pass rate.
Reference controls and hand-picked regressions also run in sequential mode.
Only aggregate counts, hashes and registered failure IDs are retained.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

from evals.workbench_v3 import CASES, SCENARIOS, suite_hash
from sql_lab import query_worker, workbench


def normalized(value):
    if isinstance(value, dict):
        return {key: normalized(v) for key, v in value.items() if key != "elapsed_ms"}
    if isinstance(value, list):
        return [normalized(v) for v in value]
    return value


def signature(result):
    return sha256(json.dumps(normalized(result), sort_keys=True, allow_nan=False).encode()).hexdigest()


def expectation(case, observations, seed):
    rows = [row for row in observations if row["seed"] == seed]
    if [r["scenario"] for r in rows] != list(SCENARIOS):
        raise ValueError("Missing, duplicate or reordered offline observations.")
    if case.expected == "mismatch":
        for i, row in enumerate(rows, 1):
            if row["status"] == "mismatch":
                return "mismatch", i, row["scenario"]
        raise ValueError("Missing mismatch witness.")
    if not all(r["status"] == case.expected for r in rows):
        raise ValueError("Inconsistent offline outcome.")
    return case.expected, 0 if case.expected == "rejected" else len(rows), None


def evaluate(audit, *, seed, concurrency):
    data = audit["label_validation"]
    items = {r["case_id"]: r for r in data["runs"]}
    if (audit["suite_hash"] != suite_hash() or not data["passed"] or data["failures"] or data["labels_changed"]
            or seed not in data["seeds"] or len(data["runs"]) != len(CASES) or set(items) != {c.id for c in CASES}):
        raise ValueError("Provide a complete validated V3 label audit.")
    paired = [case for case in CASES if case.family in {"reference_control", "regression"}
              or case.expected == "requirement_mismatch"]
    reference_hashes = {}
    failed = []
    counter = Counter()
    witnesses = Counter()

    def check(c):
        result = workbench.evaluate(c.task_id, c.sql, seed=seed)
        ce = result.get("counterexample") or {}
        observed = result["status"], result["checked"], ce.get("scenario")
        expected = expectation(c, items[c.id]["observations"], seed)
        consistent = (observed == expected and result["total"] == len(SCENARIOS)
                      and result["passed"] == (c.expected == "passed") and (not ce or ce["seed"] == seed))
        return c.id, *observed, consistent, signature(result)

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for enabled, cases in ((False, paired), (True, CASES)):
            # Standalone benchmark process. Never change flags on a live service.
            with patch.object(workbench, "_BATCH_REMAINING", enabled):
                with workbench._reference_lock:
                    workbench._references.clear()
                for i, (key, outcome, _, witness, valid, digest) in enumerate(pool.map(check, cases), 1):
                    if not valid or (key in reference_hashes and digest != reference_hashes[key]):
                        failed.append({"case": key, "batch": enabled, "outcome": outcome,
                                       "audit_disagreement": not valid, "evidence_disagreement": (
                                           key in reference_hashes and digest != reference_hashes[key])})
                    if enabled:
                        counter[outcome] += 1
                        if witness:
                            witnesses[witness] += 1
                    else:
                        reference_hashes[key] = digest
                    if i % 200 == 0 or i == len(cases):
                        print(f"Batch {enabled}, {i}/{len(cases)}, discrepancies {len(failed)}", flush=True)
    return {"suite_hash": suite_hash(), "seed": seed, "cases": len(CASES), "paired": len(paired),
            "task_count": len({c.task_id for c in paired}), "outcomes": counter, "first_witness": witnesses,
            "sources": {Path(m.__file__).name: sha256(Path(m.__file__).read_bytes()).hexdigest()
                        for m in (workbench, query_worker)}, "failures": failed, "passed": not failed,
            "scope": "Online first witness and check count vs frozen audit. Sequential and batched evidence hash "
                     "comparison excludes elapsed time and includes all reference controls and regression cases."}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--audit", required=True, type=Path)
    cli.add_argument("--seed", type=int, default=0)
    cli.add_argument("--concurrency", type=int, choices=(1, 2, 3), default=2)
    cli.add_argument("--output", required=True, type=Path)
    opts = cli.parse_args()
    raw = opts.audit.read_bytes()
    result = evaluate(json.loads(raw), seed=opts.seed, concurrency=opts.concurrency)
    result["audit_sha256"] = sha256(raw).hexdigest()
    with opts.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
    raise SystemExit(int(not result["passed"]))

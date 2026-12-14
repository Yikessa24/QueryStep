"""Reduce a *registered synthetic* counterexample without exposing a reference query.

The offline reducer tests chunk deletions, then each remaining row. It preserves
the schema, foreign keys and row order. The result is one-row minimal on the
chosen fixture, not necessarily the smallest possible database.
"""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from course_content.sql_tasks import SCENARIOS, _dataset, _get_task
from evals.property_audit import execute
from evals.sql_audit import observations
from evals.workbench_v3 import select_cases, suite_hash
from sql_lab.workbench import _same_result


def _size(tables):
    return sum(len(table["rows"]) for table in tables)


def _valid(task, tables):
    # Strictly server-authored DDL and bound literal rows. Never run any of
    # the two competing queries in this process.
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("PRAGMA foreign_keys=ON")
            for definition, table in zip(task.tables, tables, strict=True):
                db.execute(definition.ddl)
                params = ",".join("?" for _ in definition.columns)
                db.executemany(f'INSERT INTO "{definition.name}" VALUES ({params})', table["rows"])
    except sqlite3.IntegrityError:
        return False
    return True


def _deletions(task, tables, chunk):
    for index in reversed(range(len(tables))):
        rows = tables[index]["rows"]
        for start in range(0, len(rows), chunk):
            candidate = list(tables)
            candidate[index] = {**tables[index], "rows": rows[:start] + rows[start+chunk:]}
            if _valid(task, candidate):
                yield candidate


def _compare(task, case, variants):
    actual = execute(task, case.sql, variants)
    expected = execute(task, task.reference_sql, variants)
    for db, a, b in zip(variants, actual, expected, strict=True):
        if a["status"] != "ok" or b["status"] != "ok":
            raise RuntimeError("Sandbox failure in witness reduction. No claim of minimality.")
        if not _same_result(a, b, task.ordered):
            return db, a, b
    return None


def reduce_case(case_id, seed=0):
    case = select_cases("all", ids=[case_id])[0]
    if case.expected != "mismatch":
        raise ValueError("Only a registered semantic error is eligible for data reduction.")
    task = _get_task(case.task_id)
    findings = observations(case, tuple((scenario, seed) for scenario in SCENARIOS))
    if any(r["status"] not in {"passed", "mismatch", "requirement_mismatch"} for r in findings):
        raise RuntimeError("Incomplete original fixture audit.")
    candidates = [(r["scenario"], _dataset(task.id, r["scenario"], seed)["tables"])
                  for r in findings if r["status"] == "mismatch"]
    if not candidates:
        raise ValueError("No witness on the selected seed.")
    scenario, initial = min(candidates, key=lambda item: _size(item[1]))
    if not _valid(task, initial):
        raise ValueError("Invalid original fixture.")
    original = _size(initial)
    if original > 120:
        raise ValueError("Choose a smaller fixture for offline reduction.")
    tables = initial
    tested = 0
    chunk = max((original+1)//2, 1)
    while chunk:
        options = list(_deletions(task, tables, chunk))
        for offset in range(0, len(options), 12):
            batch = options[offset:offset+12]
            tested += len(batch)
            if hit := _compare(task, case, batch):
                tables = hit[0]
                break
        else:
            chunk //= 2
    confirmed = _compare(task, case, [tables])
    if not confirmed:
        raise RuntimeError("Final database did not reproduce the mismatch.")
    _, actual, expected = confirmed
    return {"case_id": case.id, "task_id": task.id, "seed": seed, "scenario": scenario, "ordered": task.ordered,
            "input_sha256": sha256(json.dumps(initial, sort_keys=True).encode()).hexdigest(),
            "original_rows": original, "remaining_rows": _size(tables), "tested_deletions": tested,
            "query": case.sql, "tables": tables, "actual_rows": actual["rows"], "expected_rows": expected["rows"],
            "actual_width": len(actual["columns"]), "expected_width": len(expected["columns"])}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--case", action="append", default=[], help="Registered V3 case ID. Repeatable.")
    cli.add_argument("--properties", type=Path, help="Also reduce negative controls with no extra witness.")
    cli.add_argument("--seed", type=int, default=0)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    identifiers = list(args.case)
    if args.properties:
        data = json.loads(args.properties.read_text(encoding="utf-8"))
        if data["suite_hash"] != suite_hash():
            cli.error("Unexpected V3 suite.")
        identifiers.extend(data["negative_controls_without_witness"])
    if not identifiers:
        cli.error("Provide a registered case or a property audit with unresolved negatives.")
    results = []
    for identifier in dict.fromkeys(identifiers):
        value = reduce_case(identifier, args.seed)
        print(identifier, value["original_rows"], "->", value["remaining_rows"], flush=True)
        results.append(value)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump({"suite_hash": suite_hash(), "scope": "Synthetic data, locally minimal under single-row deletion "
                   "with declared constraints and fixed SQL. Not a global minimum.", "witnesses": results},
                  f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()

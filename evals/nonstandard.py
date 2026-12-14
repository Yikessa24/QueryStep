"""Input-contract, sandbox and grading regressions. No external inference or learner records."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from pydantic import ValidationError

from api.workbench import SQLRequest
from course_content.sql_tasks import TASK_IDS, _get_task
from sql_lab.assessment import classify, input_verdict
from sql_lab.workbench import evaluate, run_query


@dataclass(frozen=True)
class Example:
    task: str
    name: str
    sql: object
    expected: str
    action: str = "check"


def examples():
    for i, sql in enumerate(("", "   ", "\n\t", "\u3000")):
        yield Example("filter_paid", f"blank-{i}", sql, "unanswered")
    for i, sql in enumerate((None, 0, [], {}, True, "SELECT 1\x00", "x"*6001, "中"*2731)):
        yield Example("filter_paid", f"invalid-{i}", sql, "invalid_format")
    for key in ("dry_only", "race_goal"):
        import re
        sql = re.sub(r" GROUP BY [^ ]+ HAVING ", " HAVING ", _get_task(key).reference_sql)
        yield Example(key, "having_without_group", sql, "syntax_error")
    tables = set()
    for key in TASK_IDS:
        task = _get_task(key)
        # A projection with an unbound column, an incomplete expression and a
        # valid but out-of-scope statement exercise different validation layers.
        answer = task.reference_sql
        yield Example(key, "unknown_column", f"SELECT missing_field FROM ({answer}) q", "syntax_error")
        yield Example(key, "unfinished", f"SELECT * FROM ({answer}) q WHERE (", "syntax_error")
        yield Example(key, "unsupported", f"WITH result AS ({answer}) SELECT * FROM result", "unsupported")
        yield Example(key, "wrong_projection", f"SELECT *, 0 AS extra FROM ({answer}) q", "semantic_error")
        for table in task.tables:
            if table.name not in tables:
                tables.add(table.name)
                yield Example(key, "readonly-" + table.name, f"DELETE FROM {table.name}", "unsafe_operation")
    for key in ("both_terms", "offline_only", "free_rooms", "zero_moves", "unused_capacity", "missing_play", "sinks"):
        from evals.workbench_v3 import _REGRESSIONS
        for expected, sql, _ in _REGRESSIONS[key]:
            if expected == "requirement_mismatch":
                yield Example(key, "wrong_method", sql, expected)
        yield Example(key, "valid_method", _get_task(key).reference_sql, "passed")
        yield Example(key, "sample_only", _get_task(key).reference_sql, "inconclusive", "run")


def measure(case):
    try:
        request = SQLRequest(sql=case.sql, action=case.action, idempotency_key="offline-test")
    except ValidationError:
        predicted = input_verdict(case.sql)
    else:
        if case.action == "check":
            result = {"check": evaluate(case.task, request.sql.strip())}
        else:
            result = {"query": run_query(case.task, request.sql.strip())}
        predicted = classify(result)
    return {"id": f"{case.task}/{case.name}", "task": case.task, "expected": case.expected, "predicted": predicted}


def report(cases, *, concurrency=3):
    cases = list(cases)
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        rows = list(pool.map(measure, cases))
    failures = [r for r in rows if r["expected"] != r["predicted"]]
    return {"cases": len(rows), "expected": dict(Counter(r["expected"] for r in rows)),
            "passed": not failures, "failures": failures, "rows": rows,
            "sha256": sha256(json.dumps([vars(c) for c in cases], sort_keys=True).encode()).hexdigest(),
            "scope": "Synthetic Pydantic and sandbox teaching outcomes. Shares tasks with V3. Excludes agent judgments."}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    with args.output.open("x", encoding="utf-8") as f:
        result = report(examples())
        json.dump(result, f, ensure_ascii=False, indent=2)
    print({k: v for k, v in result.items() if k != "rows"})
    raise SystemExit(int(not result["passed"]))

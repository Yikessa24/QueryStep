"""Efficient offline audit of server-authored fixtures, never exposed as a tool."""

from functools import lru_cache

from course_content.sql_tasks import _dataset, _get_task, _validate_dataset_args
from sql_lab.input_rules import sql_error
from sql_lab.workbench import _invoke, _requirements, _same_result


@lru_cache(maxsize=128)
def _fixtures(identifier, pairs):
    for scenario, seed in pairs:
        _validate_dataset_args(scenario, seed)
    return [_dataset(identifier, scenario, seed)["tables"] for scenario, seed in pairs]


def execute_batch(task_id, sql, pairs):
    task = _get_task(task_id)
    error = sql_error(sql)
    if error:
        raise ValueError(error)
    response = _invoke({"mode": "audit", "sql": sql, "fixtures": _fixtures(task_id, pairs),
                        "allowed_tables": [table.name for table in task.tables],
                        "ddl": [table.ddl for table in task.tables]})
    if "results" not in response:
        # A parse-time rejection applies to every dataset. Preserve execution
        # failures separately, never let timeouts pass a rejection label.
        if response.get("error") in {"audit_output_limit", "request_too_large", "sandbox_unavailable"}:
            response["status"] = "error"
        return [response] * len(pairs)
    if len(response["results"]) != len(pairs):
        raise RuntimeError("Incomplete sandbox batch.")
    return [{**r, "features": response["features"]} for r in response["results"]]


@lru_cache(maxsize=128)
def references(task_id, pairs):
    rows = execute_batch(task_id, _get_task(task_id).reference_sql, pairs)
    if any(row["status"] != "ok" for row in rows):
        raise ValueError(f"Reference failed in {task_id}: {[r['error'] for r in rows]}")
    return rows


def observations(case, pairs):
    task = _get_task(case.task_id)
    actual = execute_batch(case.task_id, case.sql, pairs)
    expected = references(case.task_id, pairs)
    rows = []
    for (scenario, seed), a, e in zip(pairs, actual, expected, strict=True):
        status = a["status"]
        if status == "ok":
            method = _requirements(task, a)
            if not _same_result(a, e, task.ordered):
                status = "mismatch"
            elif method and not method["satisfied"] and not method["allow_alternative"]:
                status = "requirement_mismatch"
            else:
                status = "passed"
        rows.append({"seed": seed, "scenario": scenario, "status": status,
                     **({"error": a["error"]} if a.get("error") else {})})
    return rows


def aggregate_status(values):
    """Primary outcome for a complete offline check, with failures visible."""
    for code in ("error", "timeout", "rejected", "mismatch", "requirement_mismatch", "passed"):
        if code in values:
            return code
    return "inconclusive"

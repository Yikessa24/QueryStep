"""Parity checks for the online bounded verification path."""

from copy import deepcopy
import json
import os
from threading import Event

import pytest

from course_content.sql_tasks import SCENARIOS, _get_task
from evals.external_sql import Grader
from evals.moviedb import solutions, synthetic
from sql_lab import workbench


@pytest.fixture(autouse=True)
def clear_reference_cache():
    workbench._references.clear()
    yield
    workbench._references.clear()


def _untimed(result):
    if isinstance(result, dict):
        return {k: _untimed(v) for k, v in result.items() if k != "elapsed_ms"}
    if isinstance(result, list):
        return [_untimed(v) for v in result]
    return result


@pytest.mark.parametrize("task,query", [
    ("both_terms", "SELECT course_id FROM exams GROUP BY course_id HAVING COUNT(DISTINCT term)=2"),
    ("left_join_counts", "SELECT c.customer_id, COUNT(*) FROM customers c LEFT JOIN orders o "
                         "ON c.customer_id=o.customer_id GROUP BY c.customer_id"),
    ("order_top", "SELECT product_id,name,score FROM products ORDER BY COALESCE(score,0) DESC,product_id LIMIT 3"),
    ("meter_gap", None),
    ("free_rooms", "SELECT room_id,floor_no FROM rooms WHERE room_id NOT IN (SELECT room_id FROM works)"),
    ("sinks", None),
])
def test_online_batch_matches_sequential_check_including_evidence_and_fingerprints(monkeypatch, task, query):
    sql = query or _get_task(task).reference_sql
    monkeypatch.setattr(workbench, "_BATCH_REMAINING", False)
    sequential = workbench.evaluate(task, sql, seed=51)
    workbench._references.clear()
    monkeypatch.setattr(workbench, "_BATCH_REMAINING", True)
    batched = workbench.evaluate(task, sql, seed=51)
    assert sequential["status"] in {"passed", "mismatch", "requirement_mismatch"}
    assert _untimed(batched) == _untimed(sequential)
    assert _untimed(workbench.evaluate(task, sql, seed=51)) == _untimed(sequential)


def test_passes_use_two_student_workers_and_never_provide_teacher_sql(monkeypatch):
    task = _get_task("sum_totals")
    sql = "SELECT sum(amount) AS student_alias FROM line_items"
    received = []
    invoke = workbench._invoke

    def trace(payload, **kwargs):
        received.append(deepcopy(payload))
        return invoke(payload, **kwargs)

    monkeypatch.setattr(workbench, "_invoke", trace)
    for _ in range(2):
        assert workbench.evaluate(task.id, sql)["passed"]
    assert [p["mode"] for p in received] == ["query", "query", "audit", "verify", "query", "verify"]
    assert sum(p["sql"] == sql for p in received) == 4
    student = [p for p in received if p["mode"] == "verify"]
    for payload in student:
        assert task.reference_sql not in json.dumps(payload)
        assert len(payload["fixtures"]) == len(payload["expected"]) == len(SCENARIOS)-1
        assert all(set(v) == {"columns", "rows"} for v in payload["expected"])
    assert len(workbench._references) == len(SCENARIOS)


def test_partial_match_stops_before_an_unusable_fixture():
    task = _get_task("sum_totals")
    data = workbench.dataset_view(task.id)["tables"]
    payload = {"mode": "verify", "sql": "SELECT 1", "allowed_tables": [t.name for t in task.tables],
               "ddl": [t.ddl for t in task.tables], "fixtures": [data, data, []], "ordered": False,
               "expected": [{"columns": [None], "rows": [[x]]} for x in (1, 2, 1)]}
    answer = workbench._invoke(payload)
    assert answer["matched"] == 1 and answer["terminal"]["rows"] == [[1]]


@pytest.mark.parametrize("mode", ["invalid_result", "bad_reference", "cancelled", "timeout"])
def test_batch_infrastructure_failures_never_return_a_false_pass(monkeypatch, mode):
    event = Event()
    invoke = workbench._invoke
    calls = []

    def fail(payload, **kwargs):
        calls.append(payload["mode"])
        if payload["mode"] == "audit":
            if mode == "bad_reference":
                return {"results": []}
            if mode == "cancelled":
                event.set()
        if payload["mode"] == "verify":
            if mode == "timeout":
                return workbench._failure("timeout", "query_timeout")
            return {"matched": 0, "terminal": None}
        return invoke(payload, **kwargs)

    monkeypatch.setattr(workbench, "_invoke", fail)
    task = _get_task("sum_totals")
    outcome = workbench.evaluate(task.id, task.reference_sql, cancel_event=event)
    assert outcome["checked"] == 1 and not outcome["passed"] and outcome["counterexample"] is None
    assert outcome["message"] == {"invalid_result": "worker_error", "bad_reference": "reference_execution_failed",
                                  "cancelled": "query_cancelled", "timeout": "query_timeout"}[mode]
    if mode in ("bad_reference", "cancelled"):
        assert "verify" not in calls and len(workbench._references) == 1


def _interrupt_second_fixture(monkeypatch, tmp_path, mode, interrupt):
    # Exercise the real worker protocol. Simulate a watchdog exit or a parent
    # deadline *after* the first database, without requiring a costly query.
    worker = tmp_path / "interrupted.py"
    worker.write_text(f"""import os, sys, time
sys.path.insert(0, {str(workbench._WORKER.parent.parent)!r})
from sql_lab import query_worker
original = query_worker._query
def query(payload):
    if payload["mode"] == {mode!r}:
        if query.completed:
            sys.stdout.write('{{"features":')
            sys.stdout.flush()
            {interrupt}
        query.completed = True
    return original(payload)
query.completed = False
query_worker._query = query
query_worker.main()
""")
    monkeypatch.setattr(workbench, "_WORKER", worker)


@pytest.mark.parametrize("cause", ["watchdog", "parent"])
def test_external_audit_retains_original_on_batch_timeout(monkeypatch, tmp_path, cause):
    if cause == "parent":
        monkeypatch.setattr(workbench, "WALL_SECONDS", 1.0)
    _interrupt_second_fixture(monkeypatch, tmp_path, "audit",
                              "time.sleep(5)" if cause == "parent" else "os._exit(74)")
    data = synthetic(0)
    count = solutions(data)[1][0][0]
    result = Grader(data).grade(1, f"SELECT {count}")
    assert result == {"original": "matched", "augmented": "inconclusive",
                      "issue": "query_timeout", "first_change": None}


def test_verify_timeout_counts_only_completed_scenarios(monkeypatch, tmp_path):
    _interrupt_second_fixture(monkeypatch, tmp_path, "verify", "os._exit(74)")
    task = _get_task("sum_totals")
    result = workbench.evaluate(task.id, task.reference_sql)
    assert result["checked"] == 2  # the initial independent check and one batch match
    assert result["message"] == "query_timeout" and result["status"] == "timeout"
    assert not result["passed"] and result["counterexample"] is None


def test_incomplete_batch_cannot_claim_a_pass_or_hide_an_output_limit():
    payload = {"mode": "verify", "fixtures": [[], []]}
    missing_frame = b'{"features":[],"matched":2,"terminal":null}'
    assert workbench._worker_result(payload, missing_frame)["error"] == "worker_error"
    first = b'{"features":[],"matched":1,"terminal":null}\n'
    interrupted = workbench._worker_result(payload, first + missing_frame, timed_out=True)
    assert interrupted["matched"] == 1 and interrupted["terminal"]["error"] == "query_timeout"
    rejected = workbench._failure("rejected", "audit_output_limit")
    partial = b'{"features":[],"results":[{}]}\n'
    assert workbench._worker_result({**payload, "mode": "audit"}, partial + json.dumps(rejected).encode()) == rejected


@pytest.mark.parametrize("persistent", [True, False])
def test_transient_rss_monitor_failure_is_rechecked_and_persistent_failure_is_closed(monkeypatch, tmp_path, persistent):
    worker = tmp_path/"slow.py"
    worker.write_text("import sys,time\nsys.stdin.buffer.read()\ntime.sleep(.3)\nprint('{}')\n")
    monkeypatch.setattr(workbench, "_WORKER", worker)
    original = workbench._resident_bytes
    reads = []

    def monitor(pid):
        if pid != os.getpid():
            reads.append(pid)
            if persistent or len(reads) == 1:
                raise OSError("process state transition")
        return original(pid)

    monkeypatch.setattr(workbench, "_resident_bytes", monitor)
    result = workbench._invoke({})
    assert len(reads) > 1
    if persistent:
        assert result["error"] == "sandbox_unavailable"
    else:
        assert result == {}

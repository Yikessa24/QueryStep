"""Independent fixture semantics, frozen splits and regression witnesses."""
from collections import Counter, defaultdict
from threading import Event

import pytest
from pydantic import ValidationError

from course_content.practice_sets import EXTRA_TASKS
from course_content.sql_tasks import SCENARIOS, _dataset, _get_task
from evals.course_search import ranking_metrics
from evals.extended_cases import coach_cases, diagnosis_cases, memory_matrix, retrieval_cases
from evals.workbench import engine_baseline, extract_verdict, manifest
from evals.workbench_profiles import matrix, profile_summary, synthetic_profiles
from evals.workbench_v2 import CASES, DEV_TASKS, TEST_TASKS, select_cases, suite_hash
from sql_lab import workbench
from sql_lab.contracts import CheckStudentSQLRequest


def _answers(task, tables):
    labels = dict(tables[0]["rows"])
    events = tables[1]["rows"]
    by_owner, by_kind = defaultdict(list), defaultdict(list)
    for key, owner, kind, value in events:
        by_owner[owner].append(value)
        by_kind[kind].append(value)
    values = [v for _, _, _, v in events if v is not None]
    if task == "overdue":
        return [(k, v) for k, _, t, v in events if t == "open" and v is not None and v > 30]
    if task == "never_borrowed":
        return [(k, label) for k, label in labels.items() if k not in by_owner]
    if task == "open_books":
        return list({(labels[p],) for _, p, t, _ in events if t == "open"})
    if task == "loan_duration":
        return [(p, max((v for v in by_owner[p] if v is not None), default=None)) for p in labels]
    if task == "reading_band":
        return [(k, v) for k, _, t, v in events if t == "ok" and v is not None and 30 <= v <= 60]
    if task == "missing_readings":
        return [(p, rows.count(None)) for p, rows in by_owner.items()]
    if task == "max_readings":
        return [(k, v) for k, _, _, v in events if v is not None and v == max(values)]
    if task == "zone_min":
        zones = defaultdict(list)
        for _, owner, kind, v in events:
            if kind == "ok":
                zones[labels[owner]].append(v)
        return [(z, min((v for v in vs if v is not None), default=None)) for z, vs in zones.items()]
    if task == "passing_grades":
        return [(k, int(v >= 60) if v is not None else None) for k, _, _, v in events]
    if task == "scored_courses":
        counts = Counter(p for _, p, _, v in events if v is not None)
        return [(k, n) for k, n in counts.items() if n >= 2]
    if task == "both_terms":
        return list({(p,) for _, p, t, _ in events if t == "spring"} &
                    {(p,) for _, p, t, _ in events if t == "fall"})
    if task == "second_score":
        return [(v,) for v in sorted(set(values), reverse=True)[1:2]]
    if task == "online_total":
        return [(p, sum(v or 0 for _, owner, t, v in events if t == "web" and p == owner)) for p in labels]
    if task == "offline_only":
        return list({(p,) for _, p, t, _ in events if t == "store"} -
                    {(p,) for _, p, t, _ in events if t == "web"})
    if task == "sales_range":
        amounts = {t: [v for v in vs if v is not None] for t, vs in by_kind.items()}
        return [(t, max(vs) - min(vs) if vs else None) for t, vs in amounts.items()]
    if task == "zero_sales":
        return [(k, t) for k, _, t, v in events if v in (0, None)]
    if task == "best_matches":
        home = [(k, v) for k, _, t, v in events if t == "home" and v is not None]
        return sorted(home, key=lambda row: (-row[1], row[0]))[:2]
    if task == "away_points":
        return [(p, v) for _, p, t, v in events if t == "away" and v is not None and 0 < v < 60]
    if task == "division_teams":
        return [(d, sum(labels[k] == d for k in by_owner)) for d in set(labels.values())]
    if task == "perfect_teams":
        return [(p, labels[p]) for p in by_owner if 100 in by_owner[p]]
    raise AssertionError(task)


@pytest.mark.parametrize("task", EXTRA_TASKS, ids=lambda task: task.id)
def test_new_references_against_independent_python(task):
    for scenario in SCENARIOS:
        tables = _dataset(task.id, scenario, 17)["tables"]
        output = workbench.run_query(task.id, task.reference_sql, scenario, 17)
        assert output["status"] == "ok"
        actual = list(map(tuple, output["rows"]))
        expected = _answers(task.id, tables)
        assert actual == expected if task.ordered else Counter(actual) == Counter(expected)


@pytest.mark.parametrize("task,sql", [
    ("order_top", "SELECT product_id,name,score FROM products WHERE score IS NOT NULL "
                  "ORDER BY score DESC, product_id ASC LIMIT 3"),
    ("sum_totals", "SELECT SUM(NULLIF(amount,0)) FROM line_items"),
    ("sum_totals", "SELECT SUM(amount) FROM line_items WHERE amount>0"),
])
@pytest.mark.parametrize("seed", [0, 17, 73])
def test_sparse_witness(task, sql, seed):
    result = workbench.evaluate(task, sql, seed=seed)
    assert result["status"] == "mismatch" and result["checked"] == 5
    witness = result["counterexample"]
    assert witness["scenario"] == "sparse" and witness["seed"] == seed
    assert witness["expected"]["rows"] != witness["actual"]["rows"]


def test_reference_cache_never_reuses_student_results_or_exposes_mutable_rows(monkeypatch):
    workbench._references.clear()
    calls = []
    original = workbench.run_query

    def counted(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(workbench, "run_query", counted)
    wrong = "SELECT 0 FROM line_items"
    task = _get_task("sum_totals")
    first = workbench.evaluate(task.id, wrong, ["sample"])
    first["counterexample"]["expected"]["rows"].clear()
    second = workbench.evaluate(task.id, wrong, ["sample"])
    assert second["counterexample"]["expected"]["rows"]
    assert calls == [wrong, task.reference_sql, wrong]
    event = Event()
    event.set()
    assert workbench.evaluate(task.id, wrong, ["sample"], cancel_event=event)["status"] == "timeout"
    assert len(calls) == 3
    workbench.evaluate(task.id, wrong, ["sample"], seed=1)
    assert len(calls) == 5


def test_reference_failure_never_cached(monkeypatch):
    workbench._references.clear()
    task = _get_task("sum_totals")
    results = iter([{"status": "error"}, {"status": "ok"}])
    monkeypatch.setattr(workbench, "run_query", lambda *args, **kwargs: next(results))
    assert workbench._reference_result(task, "sample", 0, None)["status"] == "error"
    assert workbench._reference_result(task, "sample", 0, None)["status"] == "ok"
    workbench._references.clear()


def test_mutation_suite_is_versioned_disjoint_and_reproducible():
    assert len(CASES) == len({c.sql for c in CASES}) == len({c.id for c in CASES}) == 636
    assert suite_hash() == "bb6e9f6ac5b38a563ee3880158173af4d5dab1a8f9e70bdbfafbe2d81ffc776d"
    assert len({c.message for c in CASES}) == 12
    assert len(select_cases("test")) == 280
    for split in ("dev", "test"):
        assert {c.expected for c in select_cases(split)} == {"passed", "mismatch", "rejected"}
    schemas = lambda keys: {table.name for key in keys for table in _get_task(key).tables}
    assert not schemas(DEV_TASKS) & schemas(TEST_TASKS)
    assert manifest(CASES[:1], "all")["suite_hash"] == suite_hash()
    with pytest.raises(ValueError):
        select_cases("test", [CASES[0].id])


def test_four_passes_are_not_full_coverage_on_v2():
    data = {"passed": True, "status": "passed", "checked": 4, "total": 4}
    result = {"evidence": [{"id": "e1", "tool": "check_student_sql", "args": {"scenarios": SCENARIOS[:4]},
                            "data": data}], "citations": [{"id": "e1"}]}
    assert extract_verdict(result, "agent")[0] == "passed"
    assert extract_verdict(result, "agent", SCENARIOS)[0] == "unknown"
    case = CASES[0]
    validation = {"seeds": [0, 17], "runs": [{"case_id": case.id,
                  "observations": [{"seed": 0, "status": "mismatch"}, {"seed": 17, "status": "passed"}]}]}
    assert engine_baseline([case], validation)["all"]["mutation_detection_rate"] == 0


def test_paired_profiles_and_auxiliary_matrices():
    c = CASES[0]
    jobs = list(matrix([c], {c.task_id: synthetic_profiles(c.task_id)}, {}))
    assert len(jobs) == 6
    assert Counter(p["guidance"]["recommended_context_use"] for _, _, p in jobs) == {
        "foundation": 2, "boundary": 2, "transfer": 2}
    assert all(not p["provenance"]["actual_epikt_inference"] for _, _, p in jobs)
    rows = [{"arm": arm, "target_tier": "transfer", "verdict_correct": True, "fallback_reason": None,
             "result": {"metrics": {"context_use": use}}}
            for arm, use in (("agent", "transfer"), ("agent_without_context", "none"))]
    assert profile_summary(rows)["agent_without_context"]["transfer"]["tier_matches"] == 1
    assert len(diagnosis_cases()[0]) == 156 and len(list(coach_cases())) == 132
    assert len(list(memory_matrix())) == 128
    for kind, count in (("tutor", 187), ("course", 218)):
        cases = retrieval_cases(kind)
        assert len({r["query"] for r in cases}) == len({r["id"] for r in cases}) == count
    assert ranking_metrics(["a", "b", "c"], [{"a", "b"}, {"c"}])[1] < 1
    assert ranking_metrics(["other", "a"], [{"a"}])[0] == .5


@pytest.mark.parametrize("text", [" ", "\t\n", "中" * 2731, "\x00", "x" * 6001])
def test_mcp_rejects_invalid_input(text):
    with pytest.raises(ValidationError):
        CheckStudentSQLRequest(task_id="sum_totals", sql=text)

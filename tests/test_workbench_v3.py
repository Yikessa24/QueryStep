"""Regressions from independent examples found outside the original mutation set."""

import pytest

from course_content.sql_tasks import SCENARIOS, _get_task
from sql_lab.workbench import evaluate, dataset_view


@pytest.mark.parametrize("seed", [0, 17, 73, 421])
def test_real_zero_must_outrank_null_at_cutoff(seed):
    query = ("SELECT product_id, name, score FROM products "
             "ORDER BY COALESCE(score, 0) DESC, product_id ASC LIMIT 3")
    check = evaluate("order_top", query, seed=seed)
    assert check["status"] == "mismatch"
    ce = check["counterexample"]
    assert ce["scenario"] == "mixed"
    assert ce["actual"]["rows"][-1][2] is None and ce["expected"]["rows"][-1][2] == 0
    assert ce["tables"] == dataset_view("order_top", "mixed", seed)["tables"]


@pytest.mark.parametrize("query", [
    "SELECT course_id FROM exams GROUP BY course_id HAVING COUNT(DISTINCT term) = 2",
    "SELECT course_id FROM exams GROUP BY course_id HAVING COUNT(DISTINCT term) = 2 /* SELECT */",
    "SELECT course_id FROM exams WHERE EXISTS(SELECT 1) GROUP BY course_id HAVING COUNT(DISTINCT term)=2",
])
def test_correct_rows_do_not_satisfy_subquery_requirement(query):
    report = evaluate("both_terms", query)
    assert report["status"] == "requirement_mismatch" and not report["passed"]
    assert report["requirements"]["missing"] == ["subquery"]
    assert report["checked"] == len(SCENARIOS)
    assert report["counterexample"] is None
    assert "子查询" in report["message"]


@pytest.mark.parametrize("task_id", ["both_terms", "offline_only"])
def test_subquery_reference_and_alternative(task_id):
    task = _get_task(task_id)
    assert evaluate(task_id, task.reference_sql)["passed"]
    if task_id == "both_terms":
        alternative = ("SELECT DISTINCT a.course_id FROM exams a WHERE term='fall' AND EXISTS "
                       "(SELECT 1 FROM exams b WHERE b.course_id=a.course_id AND b.term='spring')")
        assert evaluate(task_id, alternative)["passed"]
    wrong = evaluate(task_id, "SELECT 1")
    assert wrong["status"] == "mismatch" and wrong["requirements"]["missing"] == ["subquery"]

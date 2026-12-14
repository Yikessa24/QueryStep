"""Replay the published, synthetic interview examples in the regular bounded worker."""

import json
from pathlib import Path

import pytest

from course_content.sql_tasks import _get_task
from evals.reduce_witness import _compare, _deletions, _size, _valid, reduce_case
from evals.workbench_v3 import select_cases, suite_hash

WITNESSES = json.loads((Path(__file__).parents[1]/"docs/workbench-v3-witnesses.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("item", WITNESSES["witnesses"], ids=lambda x: x["case_id"])
def test_each_published_counterexample_survives_replay_and_no_single_row_deletion(item):
    assert WITNESSES["suite_hash"] == suite_hash()
    case = select_cases("all", ids=[item["case_id"]])[0]
    task = _get_task(case.task_id)
    assert item["query"] == case.sql and item["task_id"] == task.id and item["ordered"] == task.ordered
    tables = item["tables"]
    assert _valid(task, tables)
    assert _size(tables) == item["remaining_rows"] < item["original_rows"]
    _, actual, expected = _compare(task, case, [tables])
    assert actual["rows"] == item["actual_rows"] and expected["rows"] == item["expected_rows"]
    smaller = list(_deletions(task, tables, 1))
    if smaller:
        assert _compare(task, case, smaller) is None


def test_reducer_does_not_turn_an_unsupported_query_or_alternative_method_into_a_witness():
    for expected in ("passed", "rejected", "requirement_mismatch"):
        case = next(c for c in select_cases("all") if c.expected == expected)
        with pytest.raises(ValueError):
            reduce_case(case.id)
    with pytest.raises(ValueError):
        reduce_case("unregistered")

from copy import deepcopy

import pytest

from evals.review import RUBRIC, agreement, merge, prepare
from evals.workbench import frozen_input
from evals.workbench_v3 import CASES, PROVENANCE, suite_hash


def _report():
    # Synthetic unit-test doubles only. No generated scores in evaluation reports.
    rows = [{"case_id": c.id, "split": c.split, "arm": arm, "expected": c.expected,
             "input": frozen_input(c), "target_tier": "boundary",
             "result": {"text": "核对计数范围", "learning_context": {"private": "hidden"},
                        "metrics": {"model": "hidden"}, "evidence": []},
             "verdict_correct": i != 1 or arm == "direct", "timeout": False,
             "fallback_reason": None, "evidence_consistent": True}
            for i, c in enumerate(CASES[:3]) for arm in ("agent", "direct")]
    return {"suite_hash": suite_hash(), "provenance": PROVENANCE, "runs": rows}


def _rate(packet, name, value):
    packet["reviewer"] = name
    for item in packet["items"]:
        item["ratings"] = dict.fromkeys(RUBRIC, value)


def test_blind_review_selects_every_arm_without_leaking_or_pregrading():
    key, a, b = prepare(_report(), 0)
    assert len(a["items"]) == len(b["items"]) == 2
    assert set(key["map"]["A"]).isdisjoint(key["map"]["B"])
    assert all(r["alert"] and not r["random"] for r in key["trials"])
    for packet in (a, b):
        assert "hidden" not in str(packet)
        assert CASES[1].id not in str(packet)
        for item in packet["items"]:
            assert set(item["ratings"].values()) == {None}
            assert not ({"arm", "case_id", "expected", "metrics"} & set(item))
    a["reviewer"], b["reviewer"] = "r1", "r2"
    output, pending = merge(key, a, b)
    assert output["fully_reviewed"] == 0 and not pending["items"]
    assert output["agreement_before_adjudication"]["hint_helpful"]["kappa"] is None


def test_raters_must_be_distinct_and_cannot_mutate_prompts_or_invent_numbers():
    key, a, b = prepare(_report(), 2)
    _rate(a, "r1", True)
    _rate(b, "R1", False)
    with pytest.raises(ValueError):
        merge(key, a, b)
    b["reviewer"] = "r2"
    for bad in (1, "true", [], {}):
        wrong = deepcopy(a)
        wrong["items"][0]["ratings"]["hint_helpful"] = bad
        with pytest.raises(ValueError):
            merge(key, wrong, b)
    wrong = deepcopy(a)
    wrong["items"][0]["response"]["text"] = "modified"
    with pytest.raises(ValueError):
        merge(key, wrong, b)
    a["items"][1] = a["items"][0]
    with pytest.raises(ValueError):
        merge(key, a, b)
    report = _report()
    report["runs"][0]["input"]["sql"] = "unregistered"
    with pytest.raises(ValueError):
        prepare(report, 3)


def test_third_rater_only_resolves_disagreements_and_no_null_becomes_failure():
    key, a, b = prepare(_report(), 3)
    _rate(a, "r1", True)
    _rate(b, "r2", True)
    b["items"][0]["ratings"]["hint_helpful"] = False
    b["items"][1]["ratings"]["level_appropriate"] = None
    initial, c = merge(key, a, b)
    assert initial["disputed"] == 1 and initial["fully_reviewed"] == 4
    assert len(c["items"]) == 1 and c["items"][0]["note"] is None
    _rate(c, "r1", False)
    with pytest.raises(ValueError):
        merge(key, a, b, c)
    c["reviewer"] = "r3"
    final, _ = merge(key, a, b, c)
    assert final["pending_adjudication"] == 0 and final["fully_reviewed"] == 5
    assert sum(not row["ratings"]["hint_helpful"] for row in final["confirmed"]) == 1
    assert all(row["ratings"]["diagnosis_appropriate"] for row in final["confirmed"])
    assert final["agreement_before_adjudication"]["level_appropriate"]["paired"] == 5


def test_kappa_handles_constant_marginals():
    assert agreement([(True, True)]*2)["kappa"] is None
    assert agreement([(True, True), (False, False)])["kappa"] == 1
    assert agreement([(False, True), (True, False), (None, False)])["kappa"] == -1


def test_form_only_exports_unmarked_public_items_and_supports_arbitration():
    from base64 import b64decode
    import json
    import re
    from evals.review_form import render

    key, a, b = prepare(_report(), 3)
    a["private"] = "should_not_appear"
    html = render(key, a)
    data = json.loads(b64decode(re.search(r'atob\("([^"]+)"\)', html)[1]))
    assert data["role"] == "A" and len(data["items"]) == 6
    assert "should_not_appear" not in str(data) and "hidden" not in str(data)
    assert not ({"trials", "map", "fingerprint", "selection"} & data.keys())
    assert not any(s in str(data) for s in key["map"]["B"])
    assert "innerHTML" not in html and "default-src 'none'" in html
    for malformed in ({**a, "items": a["items"][:-1]}, {**a, "instructions": "modified"},
                      {**a, "reviewer": "already-filled"}, {**a, "role": "X"}):
        with pytest.raises(ValueError):
            render(key, malformed)
    wrong = deepcopy(a)
    wrong["items"][0]["response"]["text"] = "not a registered response"
    with pytest.raises(ValueError):
        render(key, wrong)
    _rate(a, "first", True)
    _rate(b, "second", True)
    with pytest.raises(ValueError):
        render(key, a)
    _, empty = merge(key, a, b)
    with pytest.raises(ValueError):
        render(key, empty)
    a["items"][0]["ratings"]["reveals_solution"] = False
    _, adjudication = merge(key, a, b)
    assert len(adjudication["items"]) == 1
    assert "QueryStep" in render(key, adjudication)


def test_offline_browser_round_trip(tmp_path):
    """Optional integration with local Playwright. Test doubles only, never the actual packets."""
    import os
    import subprocess
    from pathlib import Path
    from evals.review import load
    from evals.review_form import render

    if os.getenv("QUERYSTEP_REVIEW_BROWSER") != "1":
        pytest.skip("Set QUERYSTEP_REVIEW_BROWSER=1 with local Playwright and Chromium.")
    report = _report()
    for row in report["runs"]:
        row["result"].update(text='</script><img src=x onerror="window.bad=1">',
                             evidence=[{"id": "e1", "tool": "run_student_sql", "data": {
                                 "columns": ["score"], "rows": [[1.0], [None]]}}])
    key, a, b = prepare(report, 0)
    (tmp_path/"review.html").write_text(render(key, a), encoding="utf-8")
    subprocess.run(["node", str(Path(__file__).with_name("browser_review.cjs")), str(tmp_path)],
                   check=True, timeout=60)
    returned = load(tmp_path/"returned.json")
    assert type(returned["items"][0]["response"]["evidence"][0]["data"]["rows"][0][0]) is float
    _rate(b, "test_b", True)
    summary, adjudication = merge(key, returned, b)
    assert summary["disputed"] == 1 and len(adjudication["items"]) == 1
    assert summary["agreement_before_adjudication"]["hint_helpful"]["paired"] == 1
    assert summary["fully_reviewed"] == 0 and summary["incomplete"] == 2
    _rate(adjudication, "test_c", False)
    final, _ = merge(key, returned, b, adjudication)
    assert final["fully_reviewed"] == 1 and final["pending_adjudication"] == 0

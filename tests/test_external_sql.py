"""Synthetic unit controls for the separate, pinned public benchmark."""

from collections import Counter
from datetime import datetime
import json
import sqlite3

import pytest

from evals.external_sql import Attempt, Grader, read_archive, summarize
from evals.moviedb import DDL, WIDTHS, as_tables, solutions, synthetic

# Authored SQL for controls whose published reference uses unsupported NATURAL
# JOIN or compound statements. Never send a submission to this connection.
ALTERNATIVES = {
    4: """SELECT p.id,p.first_name,p.last_name FROM person p JOIN writer w ON p.id=w.id
          JOIN director d ON (d.id,d.title,d.production_year)=(w.id,w.title,w.production_year)
          GROUP BY p.id HAVING COUNT(*)>=2""",
    11: """SELECT COUNT(*) FROM movie
           WHERE (title,production_year) NOT IN (
              SELECT title,production_year FROM actor_award WHERE lower(result)='won'
              UNION ALL SELECT title,production_year FROM crew_award WHERE lower(result)='won'
              UNION ALL SELECT title,production_year FROM director_award WHERE lower(result)='won'
              UNION ALL SELECT title,production_year FROM movie_award WHERE lower(result)='won'
              UNION ALL SELECT title,production_year FROM writer_award WHERE lower(result)='won')""",
    14: """WITH credits AS (SELECT id,title,production_year FROM writer
              UNION SELECT id,title,production_year FROM director),
           totals AS (SELECT id, COUNT(*) n FROM credits GROUP BY id)
           SELECT id FROM totals WHERE n=(SELECT MAX(n) FROM totals)""",
}


@pytest.mark.parametrize("version", range(3))
def test_recreated_schemas_are_valid_and_cover_unsupported_reference_controls(version):
    fixtures = synthetic(version)
    values = solutions(fixtures)
    assert set(values) == set(range(1, 16))
    assert all(len(row) == WIDTHS[i] for i, rows in values.items() for row in rows)
    with sqlite3.connect(":memory:") as db:
        db.execute("PRAGMA foreign_keys=ON")
        for ddl, table in zip(DDL, as_tables(fixtures), strict=True):
            db.execute(ddl)
            placeholders = ",".join("?" for _ in table["columns"])
            db.executemany(f'INSERT INTO "{table["name"]}" VALUES ({placeholders})', table["rows"])
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for i, sql in ALTERNATIVES.items():
            assert Counter(values[i]) == Counter(db.execute(sql).fetchall())
        assert db.execute("SELECT COUNT(*) FROM person WHERE year_born=(SELECT MAX(year_born) FROM person)").fetchone()[0] == 1
    assert len(values[3]) == (1 if version == 1 else 2)


def test_only_exact_archive_is_accepted(tmp_path):
    archive = tmp_path/"Submission.sqlite"
    archive.write_bytes(b"unverified dataset")
    with pytest.raises(ValueError):
        read_archive(archive)


def test_public_benchmark_worker_does_not_assume_sample_equality_is_general():
    rows = synthetic(0)
    grader = Grader(rows)
    count = solutions(rows)[1][0][0]
    constant = grader.grade(1, f"SELECT {count}")
    assert constant["original"] == "matched" and constant["augmented"] == "different"
    assert grader.grade(1, "SELECT * FROM exercises_result")["original"] == "unsupported"
    assert grader.grade(2, "  ")["original"] == "unanswered"
    assert grader.grade(2, "SELECT FROM movie")["original"] == "invalid"
    assert grader.grade(2, "SELECT COUNT(*) FROM movie")["original"] == "different"


def test_rater_splits_and_unsupported_are_not_counted_as_student_failures_or_successes():
    items = []
    for n, (lo, hi, status) in enumerate([(100, 100, "matched"), (90, 100, "different"),
                                         (0, 80, "unsupported"), (0, 0, "different")]):
        item = Attempt(n+1, "PRIVATE_EXAMPLE", "local", lo, hi, (lo+hi)/2, n+4, datetime(2020, 1, 1))
        items.append((item, {"original": status}))
    report = summarize(items, "original")
    assert report["strong_panel_cases"] == 3 and report["comparable_to_panel"] == 2
    assert report["agreement_on_comparable"]["value"] == 1
    assert report["by_panel"]["split"]["different"] == 1
    assert "PRIVATE_EXAMPLE" not in json.dumps(report)


def test_grading_agreement_uses_three_voters_and_handles_degeneracy():
    from evals.external_sql import full_credit_agreement

    result = full_credit_agreement([0, 1, 2, 3])
    assert result["unanimous"] == 2 and result["full_vote_share"] == .5
    assert result["mean_pair_agreement"] == pytest.approx(2/3)
    assert result["fleiss_kappa"] == pytest.approx(1/3)
    assert full_credit_agreement([0, 0])["fleiss_kappa"] is None
    with pytest.raises(ValueError):
        full_credit_agreement([4])


def test_panel_delta_is_paired_and_conflicts_with_human_scores_remain_open():
    from evals.external_sql import paired_panel

    items = []
    for i, (lo, hi, outcome) in enumerate([(100, 100, "different"), (0, 80, "different"),
                                           (70, 100, "different"), (100, 100, "inconclusive")]):
        item = Attempt(i+1, "PRIVATE", "none", lo, hi, (lo+hi)/2, i+1, datetime(2020, 1, 1))
        items.append((item, {"original": "matched", "augmented": outcome}))
    stats = paired_panel(items)
    assert stats["comparable_both"] == 2
    assert stats["original_agreement"] == stats["augmented_agreement"] == 1
    assert stats["delta_by_learner"]["value"] == 0
    assert stats["adjudication_queue_by_exercise"][3] == {"split": 1}
    assert "PRIVATE" not in json.dumps(stats)


@pytest.mark.parametrize("exercise", [3, 8, 9, 15])
def test_follow_up_uses_valid_alternate_tables_and_preserves_question_constraints(exercise):
    from evals.moviedb import review_control

    _, follow_up = review_control(exercise)
    baseline = solutions(synthetic(0))
    alternate = solutions(follow_up)
    with sqlite3.connect(":memory:") as db:
        db.execute("PRAGMA foreign_keys=ON")
        for ddl, table in zip(DDL, as_tables(follow_up), strict=True):
            db.execute(ddl)
            placeholders = ",".join("?" for _ in table["columns"])
            db.executemany(f'INSERT INTO "{table["name"]}" VALUES ({placeholders})', table["rows"])
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert len(alternate[7]) == 1
    if exercise in (8, 9):
        assert baseline[exercise] == alternate[exercise]
    else:
        assert len(baseline[exercise]) == 2*len(alternate[exercise]) > 0

def test_additional_witnesses_distinguish_attempts_programs_and_learners():
    from evals.external_sql import additional_witnesses

    items = []
    for task, learner, before, after in [
        (1, 1, "matched", "different"), (1, 1, "matched", "different"),
        (2, 2, "matched", "matched"), (2, 3, "matched", "inconclusive"),
        (2, 4, "different", "different")]:
        item = Attempt(task, "NEVER_EXPORTED", "local", None, None, None, learner, datetime(2020, 1, 1))
        items.append((item, {"original": before, "augmented": after, "first_change": 1}))
    out = additional_witnesses(items)
    assert out["eligible"] == 3 and out["changed"] == 2
    assert out["changed_learners"] == out["changed_programs"] == 1
    assert out["by_exercise"] == {1: 2} and out["by_first_stress_instance"] == {1: 2}
    assert out["fraction_by_exercise"]["denominator"] == 3
    assert out["fraction_by_learner"]["support_clusters"] == 2
    assert additional_witnesses(items[-2:]) is None
    assert "NEVER_EXPORTED" not in json.dumps(out)


@pytest.mark.parametrize("exercise", [3, 8, 9, 13, 15])
def test_sensitivity_probes_are_independent_and_respect_keys(exercise):
    from evals.moviedb import sensitivity_probes

    baseline = solutions(synthetic(0))[exercise]
    probes = list(sensitivity_probes(exercise))
    assert probes and len({name for name, _ in probes}) == len(probes)
    for name, rows in probes:
        with sqlite3.connect(":memory:") as db:
            db.execute("PRAGMA foreign_keys=ON")
            for ddl, t in zip(DDL, as_tables(rows), strict=True):
                db.execute(ddl)
                slots = ",".join("?" for _ in t["columns"])
                db.executemany(f'INSERT INTO "{t["name"]}" VALUES ({slots})', t["rows"])
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        changed = solutions(rows)[exercise]
        if name == "separate_nominee_from_winner":
            assert len(changed) == len(baseline)+1
        elif not name.startswith("break_"):
            assert baseline == changed

def test_stress_follow_up_replays_only_first_instance_disagreements_and_exports_no_sql():
    from evals.external_sql import probe_witnesses
    from evals.moviedb import review_control

    _, original = review_control(3)
    condition = (" FROM person WHERE year_born = (SELECT MAX(year_born) FROM person "
                 "WHERE year_born < (SELECT MAX(year_born) FROM person))")
    control = "SELECT id" + condition
    candidate = "SELECT MIN(id)" + condition
    result = Grader(original).grade(3, candidate)
    assert (result["original"], result["augmented"], result["first_change"]) == ("matched", "different", 1)
    cache = {(3, candidate): result, (3, control): {**result, "first_change": 2}}
    reply = probe_witnesses(cache, {3: control})
    assert reply["first_instance_programs"] == {3: 1}
    assert reply["probes"][3]["break_second_youngest_tie"] == {"reference_checked": True, "outcomes": {"matched": 1}}
    assert "SELECT" not in json.dumps(reply)
    with pytest.raises(RuntimeError, match="Unverified probe"):
        probe_witnesses(cache, {3: "SELECT 0"})

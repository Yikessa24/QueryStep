"""Re-evaluate public student submissions using the QueryStep worker and independent Python oracles.

Citation: wang jinshui, 2020. DOI 10.5281/zenodo.6526769. CC BY 4.0.
Changes: pin the archival database, select graded rows, rebuild in-memory
teaching tables only, add counterfactual fixtures, emit anonymized aggregates.
Never execute submissions against the source file or send them to a model.
"""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from evals.inference import Grouped
from evals.moviedb import REQUIRED, SCHEMA, WIDTHS, _ddl, affinity, review_control, sensitivity_probes, solutions, synthetic
from sql_lab.input_rules import sql_error
from sql_lab.query_worker import MAX_REQUEST_BYTES
from sql_lab.workbench import _invoke, _same_result


ARCHIVE_SHA256 = "7248ea9a868b3418c28799393abfd3463d6d22154ab388c1d63d124b1ca46817"
ARCHIVE = {"creator": "wang jinshui", "year": 2020, "doi": "https://doi.org/10.5281/zenodo.6526769",
           "title": "Combining dynamic and static analysis for automated grading SQL statements",
           "license": "https://creativecommons.org/licenses/by/4.0/", "file": "Submission.sqlite",
           "sha256": ARCHIVE_SHA256}
_NAMES = re.compile(r"\b(?:" + "|".join(SCHEMA) + r")\b", re.IGNORECASE)
# Only SQLite compilation failures are treated as known invalid syntax/names.
# Parser and subset refusals may include legitimate dialect-specific SQL.
_INVALID = frozenset({"invalid_aggregate", "syntax_error", "ambiguous_column", "unknown_column", "unknown_table"})
_INFRA = frozenset({"sandbox_unavailable", "worker_error", "sql_parser_unavailable", "request_too_large"})


@dataclass(frozen=True, repr=False)
class Attempt:
    exercise: int
    sql: str
    category: str
    minimum: float | None
    maximum: float | None
    mean: float | None
    learner_group: int
    submitted: datetime

    @property
    def panel(self):
        if self.minimum is None:
            return "ungraded"
        if self.minimum == 100:
            return "all_full"
        return "all_below_full" if self.maximum < 100 else "split"


def full_credit_agreement(votes):
    """Fleiss' kappa on full/below-full votes. Partial-credit distances are not scored."""
    counts = Counter(votes)
    n = sum(counts.values())
    if not n or set(counts)-{0, 1, 2, 3}:
        raise ValueError("Expected three binary votes per submission.")
    # A split has one agreeing pair among three. Unanimous rows have three.
    agreement = (3*(counts[0]+counts[3])+counts[1]+counts[2]) / (3*n)
    full = sum(k*v for k, v in counts.items())/(3*n)
    chance = full**2+(1-full)**2
    return {"full_votes_per_submission": counts, "unanimous": counts[0]+counts[3],
            "mean_pair_agreement": agreement, "full_vote_share": full,
            "fleiss_kappa": (agreement-chance)/(1-chance) if chance < 1 else None}


def read_archive(path):
    if path.stat().st_size != 3805184 or sha256(path.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("This evaluation requires the exact archived Submission.sqlite (Zenodo 6526769).")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        original = {}
        for name, relation in SCHEMA.items():
            info = list(db.execute(f'PRAGMA table_info("{name}")'))
            declared = [(c[1], {"CHAR(255)": "TEXT", "FLOAT": "REAL", "INTEGER": "INTEGER"}[c[2]]) for c in info]
            if (declared != [(k, affinity(name, k)) for k in relation.columns.split()] or
                    [c[1] for c in info if c[3]] != relation.key.split()):
                raise ValueError("Course schema differs from the pinned version.")
            original[name] = db.execute(f'SELECT * FROM "{name}"').fetchall()
        refs = dict(db.execute("SELECT id, ref FROM exercises_exercise ORDER BY id"))
        attempts = [Attempt(*row[:-1], datetime.fromisoformat(row[-1])) for row in db.execute("""
            SELECT r.exercise_id, r.submitted_answer, r.category, p.low, p.high, p.average,
                   DENSE_RANK() OVER (ORDER BY r.student_id), r.submission_time
            FROM exercises_result r LEFT JOIN (
                SELECT submission_id, MIN(grade) low, MAX(grade) high, AVG(grade) average
                FROM exercises_benchmark GROUP BY submission_id
            ) p ON p.submission_id=r.submission_id
            ORDER BY r.exercise_id, r.submission_id
        """)]
        n, n_submissions, n_raters = db.execute("""
            SELECT COUNT(*), COUNT(DISTINCT submission_id), COUNT(DISTINCT tutor) FROM exercises_benchmark
        """).fetchone()
        panel = [r for r in attempts if r.panel != "ungraded"]
        if n != 3*n_submissions or len(panel) != n_submissions:
            raise ValueError("Unexpected manual grade cardinality.")
        if db.execute("""SELECT 1 FROM exercises_benchmark GROUP BY submission_id
                         HAVING COUNT(DISTINCT tutor) != 3 OR COUNT(grade) != 3 LIMIT 1""").fetchone():
            raise ValueError("Unpaired manual grades.")
        stats = {"course_submissions": len(attempts), "course_exercises": len(refs),
                 "course_authors": db.execute("SELECT COUNT(DISTINCT student_id) FROM exercises_result").fetchone()[0],
                 "course_categories": Counter(r.category for r in attempts),
                 "panel_grades": n, "panel_tutors": n_raters, "panel_submissions": n_submissions,
                 "full_credit_agreement": full_credit_agreement(row[0] for row in db.execute(
                     "SELECT SUM(grade=100) FROM exercises_benchmark GROUP BY submission_id")),
                 "panel_unique_sql": len({r.sql for r in panel}),
                 "panel_authors": db.execute("""SELECT COUNT(DISTINCT student_id) FROM exercises_result
                    WHERE submission_id IN (SELECT submission_id FROM exercises_benchmark)""").fetchone()[0]}
    return original, refs, attempts, stats


def _decision(result, expected):
    code = result.get("error")
    if result["status"] == "ok":
        return "matched" if _same_result(result, expected, ordered=False) else "different"
    if code in _INFRA:
        return "system_error"
    if code in _INVALID:
        return "invalid"
    if result["status"] == "rejected" and code != "audit_output_limit":
        return "unsupported"
    return "inconclusive"


class Grader:
    def __init__(self, original, *, original_only=False):
        self.fixtures = [original] if original_only else [original] + [synthetic(i) for i in range(3)]
        self.expected = [solutions(rows) for rows in self.fixtures]

    def grade(self, exercise, sql):
        if sql_error(sql):
            status = "unanswered" if isinstance(sql, str) and not sql.strip() else "invalid_format"
            return {"original": status, "augmented": status, "issue": status, "first_change": None}
        # Lexical scan is only for bounded table copying. The worker still
        # independently parses, authorizes and enforces all resource limits.
        names = set(REQUIRED[exercise].split()) | {s.lower() for s in _NAMES.findall(sql) if s.lower() in SCHEMA}
        selected = [k for k in SCHEMA if k in names]
        payload = {"mode": "audit", "sql": sql, "allowed_tables": selected,
                   "ddl": [_ddl(k, SCHEMA[k], keys=False) for k in selected],
                   "fixtures": [[{"name": k, "columns": SCHEMA[k].columns.split(), "rows": data[k]}
                                 for k in selected] for data in self.fixtures]}
        if len(json.dumps(payload, ensure_ascii=True).encode()) > MAX_REQUEST_BYTES:
            return {"original": "inconclusive", "augmented": "inconclusive", "issue": "input_budget", "first_change": None}
        result = _invoke(payload)
        actual = result.get("results", [result]*len(self.fixtures))
        decisions = [_decision(a, {"columns": [None]*WIDTHS[exercise], "rows": ref[exercise]})
                     for a, ref in zip(actual, self.expected, strict=True)]
        overall = next((k for k in ("system_error", "inconclusive", "invalid", "unsupported", "different")
                        if k in decisions), "matched")
        return {"original": decisions[0], "augmented": overall,
                "issue": next((r["error"] for r in actual if r.get("error")), None),
                "first_change": next((i for i, v in enumerate(decisions) if v == "different"), None)}


def summarize(items, phase):
    outcomes = Counter(outcome[phase] for _, outcome in items)
    categories = defaultdict(Counter)
    panel = defaultdict(Counter)
    exercise = defaultdict(Counter)
    grade_sums = defaultdict(list)
    for attempt, result in items:
        status = result[phase]
        categories[attempt.category][status] += 1
        panel[attempt.panel][status] += 1
        exercise[attempt.exercise][status] += 1
        if attempt.mean is not None:
            grade_sums[status].append(attempt.mean)
    # Unanimous full credit vs unanimous non-full credit are a strict reference
    # policy. Partial credit has pedagogical meaning. It is not a binary SQL oracle.
    graded = [(a, r[phase]) for a, r in items if a.panel in {"all_full", "all_below_full"}]
    comparable = [(a, s) for a, s in graded if s in {"matched", "different"}]
    out = {"decisions": outcomes, "by_source_category": categories, "by_panel": panel, "by_exercise": exercise,
           "mean_human_score_by_decision": {k: round(sum(v)/len(v), 3) for k, v in grade_sums.items()},
           "strong_panel_cases": len(graded), "comparable_to_panel": len(comparable),
           "executed_both_results": outcomes["matched"]+outcomes["different"]}
    if comparable:
        agree = [int((a.panel == "all_full") == (s == "matched")) for a, s in comparable]
        out["agreement_on_comparable"] = Grouped(a.exercise for a, _ in comparable).ratio(agree)
        out["agreement_by_learner"] = Grouped(a.learner_group for a, _ in comparable).ratio(agree)
        out["comparable_fraction"] = len(comparable)/len(graded)
        out["panel_full_credit_mismatches_by_task"] = Counter(
            a.exercise for a, s in comparable if a.panel == "all_full" and s == "different")
    return out


def paired_panel(items):
    """Same submissions, same voters, both verdicts executable. No imputation."""
    executed = {"matched", "different"}
    changes = defaultdict(Counter)
    pairs = []
    for item, result in items:
        before, after = result["original"], result["augmented"]
        if before == "matched" and after == "different":
            changes[item.exercise][item.panel] += 1
        if (item.panel not in {"all_full", "all_below_full"} or before not in executed or after not in executed):
            continue
        target = "matched" if item.panel == "all_full" else "different"
        pairs.append((item.exercise, item.learner_group, int(before == target), int(after == target)))
    out = {"adjudication_queue_by_exercise": changes, "comparable_both": len(pairs),
           "scope": "Additional witnesses vs full-credit vote only, on identical comparable submissions. "
                    "Disagreements require review, not automatic changes to source grades."}
    if pairs:
        exercise, learner, original, augmented = zip(*pairs)
        out.update(original_agreement=sum(original), augmented_agreement=sum(augmented),
                   delta_by_exercise=Grouped(exercise).difference(augmented, original),
                   delta_by_learner=Grouped(learner).difference(augmented, original))
    return out


def examine_disagreements(items, references):
    """Post-hoc sensitivity checks, without changing any source score or computed verdict."""
    conflicts = defaultdict(list)
    for item, outcome in items:
        if item.panel == "all_full" and outcome["original"] == "matched" and outcome["augmented"] == "different":
            conflicts[item.exercise].append(item.sql)
    result = {}
    for exercise, programs in conflicts.items():
        if exercise not in {3, 8, 9, 15}:
            result[exercise] = {"n": len(programs), "status": "no_registered_probe"}
            continue
        name, altered = review_control(exercise)
        graders = (Grader(synthetic(0), original_only=True), Grader(altered, original_only=True))

        def classify(sql):
            return tuple(g.grade(exercise, sql)["original"] for g in graders)

        if classify(references[exercise]) != ("matched", "matched"):
            raise RuntimeError("A diagnostic reference control failed.")
        transitions = Counter(" -> ".join(classify(sql)) for sql in programs)
        result[exercise] = {"n": len(programs), "probe": name, "transitions": transitions,
                            "reference_checked": True}
    return {"cases": sum(map(len, conflicts.values())), "probes": result,
            "scope": "Post-hoc changes to synthetic fixture 0 only. Not a new accuracy estimate or adjudication."}


def additional_witnesses(items):
    """Conditional on matching the original and remaining executable. Keep repeated attempts clustered."""
    observed = [(a, r["augmented"] == "different") for a, r in items
                if r["original"] == "matched" and r["augmented"] in ("matched", "different")]
    if not observed:
        return None
    attempts, changed = zip(*observed)
    affected = [a for a, new in observed if new]
    return {"eligible": len(attempts), "changed": len(affected),
            "changed_learners": len({a.learner_group for a in affected}),
            "changed_programs": len({(a.exercise, a.sql) for a in affected}),
            "by_exercise": Counter(a.exercise for a in affected),
            "by_first_stress_instance": Counter(r["first_change"] for a, r in items
                                                 if r["original"] == "matched" and r["augmented"] == "different"),
            "fraction_by_exercise": Grouped(a.exercise for a in attempts).ratio(changed),
            "fraction_by_learner": Grouped(a.learner_group for a in attempts).ratio(changed)}


def probe_witnesses(cache, references):
    """Isolate sensitivities on distinct programs without treating them as teacher corrections."""
    groups = defaultdict(list)
    for (exercise, sql), r in cache.items():
        if r["original"] == "matched" and r["augmented"] == "different" and r["first_change"] == 1:
            groups[exercise].append(sql)
    results = {}
    for exercise, programs in sorted(groups.items()):
        for name, tables in sensitivity_probes(exercise):
            grader = Grader(tables, original_only=True)
            if grader.grade(exercise, references[exercise])["original"] != "matched":
                raise RuntimeError(f"Unverified probe for exercise {exercise}: {name}.")
            outcomes = Counter(grader.grade(exercise, sql)["original"] for sql in programs)
            results.setdefault(exercise, {})[name] = {"reference_checked": True, "outcomes": outcomes}
    return {"first_instance_programs": {k: len(v) for k, v in groups.items()}, "probes": results,
            "scope": "Post-hoc, distinct (exercise, SQL) programs matching the original but differing on the "
                     "first stress instance. Each change starts from that instance. Probes overlap. "
                     "Matches indicate sensitivity, not automatic corrections or independent student outcomes."}


def evaluate(path, *, full=False):
    original, refs, attempts, source_stats = read_archive(path)
    grader = Grader(original)
    controls = {i: grader.grade(i, sql) for i, sql in refs.items()}
    control_failures = {i: r for i, r in controls.items() if r["issue"] == "query_timeout"}
    for i in control_failures:
        controls[i] = grader.grade(i, refs[i])
    if set(i for i, r in controls.items() if r["augmented"] == "unsupported") != {4, 11, 14} or any(
            r["augmented"] not in ("matched", "unsupported") for r in controls.values()):
        raise ValueError(f"Disagreement or failure in the independent controls: {controls}")
    print("Reference control outcomes:", Counter(r["augmented"] for r in controls.values()), flush=True)
    groups = {"graded": [r for r in attempts if r.panel != "ungraded"],
              "source_flagged": [r for r in attempts if r.category == "cheating"]}
    if full:
        groups["all"] = attempts
        first = {}
        for a in sorted(attempts, key=lambda a: a.submitted):
            first.setdefault((a.exercise, a.learner_group), a)
        groups["first_per_learner_exercise"] = list(first.values())
    cache = {}
    tables = {}
    for key, records in groups.items():
        items = []
        for row in records:
            identity = row.exercise, row.sql
            if identity not in cache:
                cache[identity] = grader.grade(*identity)
                if len(cache) % 100 == 0:
                    print(f"{len(cache)} distinct task/SQL pairs processed.", flush=True)
            items.append((row, cache[identity]))
        if key == "graded":
            paired = paired_panel(items)
            paired["follow_up"] = examine_disagreements(items, refs)
        transitions = defaultdict(Counter)
        for _, r in items:
            transitions[r["original"]][r["augmented"]] += 1
        tables[key] = {"n": len(records), "distinct_learners": len({r.learner_group for r in records}), "distinct_programs": len({(r.exercise, r.sql) for r in records}),
                       "issues": Counter(r["issue"] for _, r in items if r["issue"]),
                       "original": summarize(items, "original"), "augmented": summarize(items, "augmented"),
                       "transition": transitions, "additional_witnesses": additional_witnesses(items)}
    probes = probe_witnesses(cache, refs) if full else None
    worker = Path(__file__).resolve().parents[1]/"sql_lab"
    sources = (Path(__file__), Path(__file__).with_name("moviedb.py"), worker/"workbench.py", worker/"query_worker.py")
    return {"source": ARCHIVE, "source_stats": source_stats, "reference_controls": controls, "paired_panel": paired,
            "control_timeouts_before_single_retry": control_failures,
            "code": {k.name: sha256(k.read_bytes()).hexdigest() for k in sources},
            "scope": "15 tasks, original SQLite tables plus 3 reconstructed stress fixtures; original result order ignored. "
                     "Source flagged rows overlap the panel. No raw submissions, grades, identifiers or SQL in the report.",
            "panel_policy": "Three full scores vs three below full. Exclude split decisions and unsupported or unresolved submissions "
                            "from conditional agreement. Compare only executable result pairs. Report coverage separately.",
            "limitations": "Three external graders evaluated full or partial credit, not pedagogical dialogue or general equivalence. "
                           "Separate cluster sensitivity analyses by exercise and by learner. Neither controls both dependencies.",
            "groups": tables, "stress_follow_up": probes}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--all", action="store_true", help="Include ungraded submissions as a separate group; slower")
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    result = evaluate(args.source, full=args.all)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    print(result["groups"]["graded"]["augmented"]["decisions"])


if __name__ == "__main__":
    main()

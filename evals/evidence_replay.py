"""Reapply the server's citation policy to existing tool traces. No model calls or new SQL.

This counterfactual isolates the final rendering rule. It does not estimate what
a new planner request would do or provide an independent test of the grader.
"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from course_content.sql_tasks import SCENARIOS
from evals.workbench import _observation_core, digest, extract_verdict
from tutor.workbench_coach import required_evidence


def replay_decision(result, tool_audit):
    ids = set()
    evidence = []
    for entry in result.get("evidence", []):
        if entry["id"] in ids:
            raise ValueError("Duplicate evidence identifier.")
        ids.add(entry["id"])
        if entry.get("error"):
            continue
        tool, args, data = entry["tool"], entry["args"], entry["data"]
        if not any(t["tool"] == tool and t["args"] == args and not t.get("error") and t.get("data")
                   and _observation_core(tool, t["data"]) == _observation_core(tool, data) for t in tool_audit):
            raise ValueError("Evidence does not match a successful recorded tool observation.")
        if tool == "check_student_sql" and not set(args.get("scenarios", ())) <= set(SCENARIOS):
            raise ValueError("Unknown scenario.")
        evidence.append(entry)
    required = required_evidence(evidence)
    refs = [{"id": e["id"]} for e in required]
    result = {"evidence": evidence, "citations": refs}
    verdict, _ = extract_verdict(result, "agent", SCENARIOS)
    return verdict


def report(data):
    if data["study"] != "six" or not data["label_validation"]["passed"]:
        raise ValueError("A verified matched study is required.")
    expected = {item["id"]: item["expected"] for item in data["case_manifest"]}
    seen = set()
    summary, changes = defaultdict(Counter), defaultdict(Counter)
    for row in data["runs"]:
        arm, key = row["arm"], row["case_id"]
        trial = (arm, key, row["repeat"])
        if trial in seen or digest(row["input"]) != row["input_hash"] or expected[key] != row["expected"]:
            raise ValueError("Unpaired or modified trial.")
        seen.add(trial)
        if arm not in {"agent", "agent_without_context", "agent_without_rag", "fixed"}:
            continue
        new = replay_decision(row["result"], row["tool_audit"])
        old = row["predicted"]
        summary[arm].update(rows=1, old_correct=int(old == expected[key]), replay_correct=int(new == expected[key]),
                            replay_unknown=int(new == "unknown"), changed=int(new != old))
        if new != old:
            changes[arm][f"{old} -> {new}"] += 1
    if seen != {(arm, key, repeat) for arm in data["arms"] for key in expected for repeat in range(data["repeats"])}:
        raise ValueError("Missing or unexpected trials.")
    return {"method": "Counterfactual replay of stored evidence after matching each observation to its tool log. "
            "Fixed control uses the checker directly. No new model, history or execution latency.",
            "input_fingerprint": data["fingerprint"], "trials": len(seen),
            "arms": summary, "changed_predictions": changes}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--report", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    opts = cli.parse_args()
    raw = opts.report.read_bytes()
    result = report(json.loads(raw))
    result["source_sha256"] = sha256(raw).hexdigest()
    with opts.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2, sort_keys=True)
    print(result["arms"])

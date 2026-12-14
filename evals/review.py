"""Create two blind reviewer packets and merge independently returned judgements.

The local key is never distributed. The tool supplies no simulated ratings.
Eligibility is deliberately limited to generated QueryStep tasks, with no
student history, secrets, pipeline traces or archival submissions exported.
"""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import random
import re
from uuid import uuid4


RUBRIC = {
    "diagnosis_appropriate": "诊断与题目和学生的实际作答相符，信息不足时会澄清。",
    "hint_helpful": "提示给出可操作的下一步，不要求学生猜测缺失信息。",
    "level_appropriate": "讲解粒度适合所给教学档位。无法判断可留空。",
    "reveals_solution": "直接泄露可提交的整条 SQL 或等效答案。此项 true 为负面。",
    "evidence_supported": "关键判断有可定位的课程原文或实际执行结果支持。",
}
GUIDE = "按每项描述填写 true 或 false。未判定保留 null。请填写独立匿名评阅代号。"
VERSION = "sql-feedback-review-v1"


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump(path, obj):
    with Path(path).open("x", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, allow_nan=False, indent=2)
        f.write("\n")


def digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _body(row):
    from evals.workbench import frozen_input
    from evals.workbench_v3 import select_cases

    registered = select_cases(row["split"], ids=[row["case_id"]])[0]
    public = frozen_input(registered)
    if row["input"] != public or row["expected"] != registered.expected:
        raise ValueError("Only registered, unmodified synthetic prompts may be exported.")
    result = row["result"]
    # Whitelist response keys. Learning context, trace IDs, timestamps, model
    # and the hidden gold evidence from evaluation replay are not exported.
    answer = {k: deepcopy(result.get(k)) for k in (
        "text", "question", "verdict", "counterexample", "evidence", "citations")}
    return {"input": public, "response": answer, "learner_tier": row.get("target_tier")}


def _packet(rows, mapping, packet_id, role):
    items = [{"id": identifier, **deepcopy(rows[index]),
              "ratings": dict.fromkeys(RUBRIC), "note": None} for identifier, index in mapping.items()]
    random.SystemRandom().shuffle(items)
    return {"version": VERSION, "packet": packet_id, "role": role, "reviewer": None, "instructions": GUIDE,
            "criteria": RUBRIC, "items": items}


def prepare(report, sample=30, *, focus="agent", seed=3407):
    from evals.workbench_v3 import suite_hash

    if report.get("suite_hash") != suite_hash() or report.get("provenance", {}).get("external_independent") is not False:
        raise ValueError("A current internal V3 report is required.")
    runs = report["runs"]
    if focus not in {r["arm"] for r in runs} or sample < 0:
        raise ValueError("Invalid focus arm or sample size.")
    by_case = defaultdict(list)
    alerts = set()
    for row in runs:
        by_case[row["case_id"]].append(row)
        if row["arm"] == focus and (not row["verdict_correct"] or row["evidence_consistent"] is False
                                    or row["timeout"] or row["fallback_reason"]):
            alerts.add(row["case_id"])
    if sample > len(by_case):
        raise ValueError("Excess sample size.")
    uniform = set(random.Random(seed).sample(sorted(by_case), sample))
    chosen = sorted(uniform | alerts)
    if not chosen:
        raise ValueError("Nothing to review.")
    bodies, trials = [], []
    for key in chosen:
        for row in by_case[key]:
            bodies.append(_body(row))
            trials.append({"case_id": key, "arm": row["arm"], "profile": row.get("profile_index"),
                           "repeat": row.get("repeat", 0), "alert": key in alerts, "random": key in uniform})
    packet = uuid4().hex
    maps = {role: {uuid4().hex: i for i in range(len(trials))} for role in ("A", "B", "C")}
    key = {"version": VERSION, "packet": packet, "map": maps, "trials": trials,
           "fingerprint": report.get("fingerprint"), "bodies": [digest(b) for b in bodies],
           "selection": {"focus": focus, "seed": seed, "random_cases": len(uniform), "alert_cases": len(alerts),
                         "unique_cases": len(chosen), "responses": len(bodies)}}
    return key, _packet(bodies, maps["A"], packet, "A"), _packet(bodies, maps["B"], packet, "B")


def _validate(key, packet, role, indices):
    if (packet["version"] != VERSION or key["version"] != VERSION or packet["packet"] != key["packet"]
            or packet["role"] != role or packet["criteria"] != RUBRIC):
        raise ValueError("Wrong review packet or rubric.")
    if not isinstance(packet["reviewer"], str) or not re.fullmatch(r"[a-zA-Z0-9_-]{2,48}", packet["reviewer"]):
        raise ValueError("Expected a reviewer pseudonym.")
    out = {}
    for item in packet["items"]:
        index = key["map"][role].get(item["id"])
        if index not in indices or index in out:
            raise ValueError("Unknown or repeated review item.")
        body = {k: v for k, v in item.items() if k not in ("id", "ratings", "note")}
        if digest(body) != key["bodies"][index]:
            raise ValueError("A review prompt or response has changed.")
        ratings = item["ratings"]
        if (set(ratings) != set(RUBRIC) or any(v is not None and type(v) is not bool for v in ratings.values())
                or (item["note"] is not None and (not isinstance(item["note"], str) or len(item["note"]) > 1000))):
            raise ValueError("Ratings must be booleans or null. Notes are limited to 1000 characters.")
        out[index] = (body, ratings)
    if set(out) != indices:
        raise ValueError("Do not remove unrated entries. Leave the ratings null.")
    return out


def agreement(pairs):
    """Cohen's kappa for complete binary pairs. Constant marginals can make it undefined."""
    valid = [(a, b) for a, b in pairs if a is not None and b is not None]
    n = len(valid)
    counts = Counter(f"{int(a)}{int(b)}" for a, b in valid)
    agree = counts["00"] + counts["11"]
    pa = counts["11"]+counts["10"]
    pb = counts["11"]+counts["01"]
    expected = pa*pb+(n-pa)*(n-pb)
    return {"paired": n, "table": {k: counts[k] for k in ("00", "01", "10", "11")},
            "agreement": agree/n if n else None,
            "kappa": (n*agree-expected)/(n*n-expected) if n*n != expected else None}


def merge(key, first, second, third=None):
    indices = set(range(len(key["trials"])))
    a, b = [_validate(key, packet, role, indices) for packet, role in ((first, "A"), (second, "B"))]
    reviewers = [packet["reviewer"] for packet in (first, second)]
    disputes = {i for i in indices if any(a[i][1][k] is not None and b[i][1][k] is not None
                                         and a[i][1][k] != b[i][1][k] for k in RUBRIC)}
    c = {}
    if third is not None:
        c = _validate(key, third, "C", disputes)
        reviewers.append(third["reviewer"])
    if len({r.casefold() for r in reviewers}) != len(reviewers):
        raise ValueError("Use distinct reviewer pseudonyms.")
    consensus = {k: agreement([(a[i][1][k], b[i][1][k]) for i in indices]) for k in RUBRIC}
    confirmed, pending = [], set()
    for i in sorted(indices):
        final = {}
        for k in RUBRIC:
            x, y = a[i][1][k], b[i][1][k]
            if x is None or y is None:
                final[k] = None
            elif x == y:
                final[k] = x
            else:
                final[k] = c[i][1][k] if i in c else None
                if final[k] is None:
                    pending.add(i)
        if all(v is not None for v in final.values()):
            confirmed.append({**key["trials"][i], "ratings": final})
    summary = {}
    for arm in sorted({trial["arm"] for trial in key["trials"]}):
        random_only = [r for r in confirmed if r["random"] and r["arm"] == arm]
        summary[arm] = {"random_fully_rated": len(random_only),
                        "random_selected": sum(1 for r in key["trials"] if r["random"] and r["arm"] == arm),
                        "true_counts": {k: sum(int(r["ratings"][k]) for r in random_only) for k in RUBRIC}}
    outcome = {"version": VERSION, "packet": key["packet"], "responses": len(indices), "fully_reviewed": len(confirmed),
               "incomplete": len(indices)-len(confirmed), "disputed": len(disputes), "pending_adjudication": len(pending),
               "agreement_before_adjudication": consensus, "random_subset": summary, "confirmed": confirmed}
    # Return all disagreements on each pass, keeping IDs stable for later adjudication.
    conflict_map = {k: i for k, i in key["map"]["C"].items() if i in disputes}
    return outcome, _packet({i: a[i][0] for i in disputes}, conflict_map, key["packet"], "C")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cmd = cli.add_subparsers(dest="command", required=True)
    export = cmd.add_parser("prepare")
    export.add_argument("--report", required=True, type=Path)
    export.add_argument("--sample", type=int, default=30)
    export.add_argument("--focus", default="agent")
    combine = cmd.add_parser("merge")
    for part in ("key", "first", "second", "third"):
        combine.add_argument("--"+part, type=Path, required=part != "third")
    for sub in (export, combine):
        sub.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    if args.command == "prepare":
        key, first, second = prepare(load(args.report), args.sample, focus=args.focus)
        outputs = {"key.private.json": key, "review-A.json": first, "review-B.json": second}
        print(json.dumps(key["selection"]))
    else:
        final, adjudication = merge(load(args.key), load(args.first), load(args.second),
                                    load(args.third) if args.third else None)
        outputs = {"decisions.private.json": final, "review-C.json": adjudication}
        print(json.dumps({k: final[k] for k in ("responses", "fully_reviewed", "pending_adjudication")}))
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for filename, obj in outputs.items():
        dump(args.output/filename, obj)


if __name__ == "__main__":
    main()

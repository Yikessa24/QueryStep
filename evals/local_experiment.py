"""Paired workbench studies on locally installed Ollama weights. No external API or dotenv.

Every run uses an actual model plus real MCP tools. All labels are audited first.
The loopback client ignores HTTP proxies and never downloads models.
"""

import argparse
import asyncio
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import random

from evals.local_ollama import LocalOllama
from evals.workbench import (ARMS, Oracle, arm_budget, blinded_annotations, build_epikt_snapshots,
                             digest, frozen_input, manifest, run_arm, summarize, validate_labels)
from evals.workbench_profiles import synthetic_profiles
from evals.workbench_v3 import select_cases
from sql_lab.client import open_lab

STUDIES = {
    "six": ARMS,
    "factorial": ("compact", "compact_state", "schema", "schema_state"),
    "context": ("none", "recent", "rule", "epikt", "epikt_recent"),
    "planning": ("fixed", "agent"),
}


def sample(split, n, seed):
    """Round-robin across tasks. Include regression cases, exclude literal reference controls."""
    pools = defaultdict(list)
    for c in select_cases(split):
        if c.family != "reference_control":
            pools[c.task_id].append(c)
    rng = random.Random(seed)
    tasks = sorted(pools)
    rng.shuffle(tasks)
    for cases in pools.values():
        rng.shuffle(cases)
        cases.sort(key=lambda c: c.family == "regression")
    selected = []
    while len(selected) < n:
        before = len(selected)
        for name in tasks:
            if pools[name]:
                selected.append(pools[name].pop())
                if len(selected) == n:
                    break
        if len(selected) == before:
            raise ValueError("Insufficient distinct SQL cases in this split.")
    return selected


def context_variant(profile, variant):
    """Ablate history and guidance without treating a rule as a model prediction."""
    if variant == "none":
        return {}
    context = deepcopy(profile)
    if variant == "epikt":
        context.pop("recent_independent_attempts", None)
    elif variant in ("recent", "rule"):
        context.pop("epikt", None)
        context.pop("guidance", None)
        if variant == "rule":
            recent = context["recent_independent_attempts"][-5:]
            rate = sum(int(a["correct"]) for a in recent)/len(recent)
            context["guidance"] = {"source": "history_rule",
                                   "recommended_context_use": "foundation" if rate < .6 else
                                   "boundary" if rate < .85 else "transfer"}
    return context


def _contexts(args, cases):
    if not args.epikt_run:
        return {c.task_id: synthetic_profiles(c.task_id) for c in cases}
    missing = set()
    if args.allow_unmapped:
        from api.catalog import Catalog
        from course_content.sql_tasks import task_view

        topics = {item.topic for item in Catalog.load(args.catalog).items.values()}
        missing = {key for key in {c.task_id for c in cases} if task_view(key)["topic"] not in topics}
    mapped = [c for c in cases if c.task_id not in missing]
    result = build_epikt_snapshots(args.epikt_run, args.catalog, mapped, profiles=args.profiles) if mapped else {}
    # Retain the case, never borrow another topic's scores or make up a history.
    for key in missing:
        result[key] = [{"provenance": {"kind": "unmapped_topic", "actual_learner_data": False,
                                      "actual_epikt_inference": False}}]
    return result


def _clean_profile(profile):
    # The model needs only the recent topic/outcome sequence and score summaries.
    context = deepcopy(profile)
    context.pop("provenance", None)
    epikt = context.get("epikt", {})
    for key in ("recommended_item_id", "model_version"):
        epikt.pop(key, None)
    for c in epikt.get("candidates", []):
        c.pop("item_id", None)
    return context


def _hash_file(path):
    return sha256(Path(path).read_bytes()).hexdigest() if path else None


def _cases_and_jobs(args, profiles, cases):
    rng = random.Random(args.seed + 1)
    counts = defaultdict(int)
    jobs = []
    for c in cases:
        count = len(profiles[c.task_id])
        index = counts[c.task_id] % count
        counts[c.task_id] += 1
        for repeat in range(args.repeats):
            arms = list(STUDIES[args.study])
            rng.shuffle(arms)
            jobs.append((c, index, repeat, arms))
    rng.shuffle(jobs)
    return jobs


def _report_row(row, variant, context, repeat, index, tier):
    row["result"].pop("learning_context", None)
    row.update(arm=variant, profile_index=index+1, repeat=repeat, target_tier=tier,
               requested_tier=context.get("guidance", {}).get("recommended_context_use"),
               context_hash=digest(context))
    checks = [t.get("data") or {} for t in row["tool_audit"] if t["tool"] == "check_student_sql"]
    # Separate the model's structured answer from what a deterministic
    # controller could certify. Never correct a model answer using a gold label.
    from course_content.sql_tasks import SCENARIOS

    decisive = [c["status"] for c in checks if c.get("status") in {"rejected", "requirement_mismatch"}
                or (c.get("status") == "mismatch" and c.get("counterexample"))]
    complete = any(c.get("status") == "passed" and c.get("passed") is True
                   and c.get("checked") == c.get("total") == len(SCENARIOS)
                   and set(c.get("scenarios", [])) == set(SCENARIOS) for c in checks)
    row["tool_verdict"] = decisive[0] if decisive else "passed" if complete else None
    return row


async def evaluate(args):
    cases = sample(args.split, args.cases, args.seed)
    oracle = Oracle()
    validation = validate_labels(cases, oracle=oracle, concurrency=3)
    if not validation["passed"]:
        raise ValueError(f"Unverified preassigned labels: {validation['failures']}")
    profiles = _contexts(args, cases)
    jobs = _cases_and_jobs(args, profiles, cases)
    real_ids = {p["provenance"]["learner_row_index"] for ps in profiles.values() for p in ps
                if p["provenance"]["actual_learner_data"]}
    base = manifest(cases, args.split)
    root = Path(__file__).resolve().parents[1]
    hashes = {name: _hash_file(root / name) for name in (
        "evals/local_ollama.py", "evals/local_experiment.py", "evals/sql_audit.py", "api/workbench.py")}
    knowledge = []
    if args.index:
        knowledge.extend(["--knowledge-index", str(args.index.resolve())])
    if args.embedding_model:
        knowledge.extend(["--embedding-model", str(args.embedding_model.resolve())])
    matched = args.study != "planning"
    config = {"model": args.model, "seed": args.seed, "study": args.study, "repeats": args.repeats,
              "model_interface": "Ollama constrained JSON, native stream, temperature 0, context 8192",
              "arm_order": "seeded shuffle per case and repeat, sequential, warm MCP",
              "profiles": "held-out calibrated" if args.epikt_run else "synthetic tiers-v2",
              "profiles_hash": digest(profiles), "unique_learner_rows_available": len(real_ids),
              "unmapped_tasks": sorted(k for k, p in profiles.items() if p[0]["provenance"]["kind"] == "unmapped_topic"),
              "sources": hashes, "matched_ceilings": matched, "index_sha256": _hash_file(args.index),
              "budgets": {a: arm_budget(a if a in ARMS else "agent", matched=matched) for a in STUDIES[args.study]}}
    base["metric_definitions"]["latency"] = "Warm MCP, arm elapsed time including model and tools. No audit or evaluator replay."
    base["metric_definitions"]["local_decoding"] = ("One untried action per planning step, full scenario check at seed 0, "
        "or an evidence-citing finish, clarification or abstention. Baselines can give a seed-0 locator. "
        "No model gets gold labels. Equal ceilings need not mean equal usage.")
    base["case_manifest"] = [asdict(c) for c in cases]
    base["arms"] = list(STUDIES[args.study])
    directory = args.output
    directory.mkdir(exist_ok=args.resume, parents=True)
    model = LocalOllama(args.seed)
    try:
        response = await model.client.get("/api/tags", timeout=5)
        tags = {m["name"]: m["digest"] for m in response.raise_for_status().json()["models"]}
        if args.model not in tags:
            raise ValueError("Selected model is not installed locally.")
        config["model_digest"] = tags[args.model]
        fingerprint = digest({"manifest": base, "config": config})
        plan = directory / "plan.json"
        if args.resume and plan.exists():
            if json.loads(plan.read_text())["fingerprint"] != fingerprint:
                raise ValueError("Source or data changed; use a new output directory.")
        else:
            with plan.open("x", encoding="utf-8") as f:
                json.dump({"fingerprint": fingerprint, "config": config, **base}, f, ensure_ascii=False)
        rows, used_ids = [], set()
        async with open_lab("workbench", knowledge_args=tuple(knowledge)) as lab:
            for step, (case, index, repeat, variants) in enumerate(jobs):
                public = frozen_input(case)
                profile = profiles[case.task_id][index]
                if profile["provenance"]["actual_learner_data"]:
                    used_ids.add(profile["provenance"]["learner_row_index"])
                tier = profile.get("guidance", {}).get("recommended_context_use")
                for variant in variants:
                    path = directory / f"{step:04d}-{variant}.json"
                    context = context_variant(_clean_profile(profile), variant)
                    if variant == "agent_without_context":
                        context = {}
                    if path.exists() and args.resume:
                        saved = json.loads(path.read_text())
                        if (saved["fingerprint"] != fingerprint or saved["row"]["case_id"] != case.id or
                                saved["row"]["arm"] != variant or saved["row"]["input_hash"] != digest(public) or
                                saved["row"]["context_hash"] != digest(context)):
                            raise ValueError("Resume row does not match the trial.")
                        rows.append(saved["row"])
                        continue
                    arm = variant if variant in ARMS else "agent"
                    row = await run_arm(case, arm, model, args.model, public, context=context,
                                        shared_lab=lab, oracle=oracle, matched=matched,
                                        schema_header=variant.startswith("schema"),
                                        coverage_hint=args.study != "factorial" or variant.endswith("_state"))
                    row = _report_row(row, variant, context, repeat, index, tier)
                    temp = path.with_suffix(".partial")
                    temp.write_text(json.dumps({"fingerprint": fingerprint, "row": row}, ensure_ascii=False, allow_nan=False))
                    temp.replace(path)
                    rows.append(row)
                print(f"{step+1}/{len(jobs)} {case.id} runs={len(rows)}", flush=True)
    finally:
        await model.aclose()
    report = {**base, **config, "fingerprint": fingerprint, "distinct_learners_used": len(used_ids),
              "label_validation": validation, "summary": summarize(rows), "runs": rows}
    annotations, key = blinded_annotations(rows)
    report["annotation_key"] = key
    for filename, data in (("report.json", report), ("blind.json", annotations)):
        with (directory/filename).open("x", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, allow_nan=False)
    print("Finished", len(rows), "trials", flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--study", choices=STUDIES, required=True)
    cli.add_argument("--model", default="qwen2.5:1.5b")
    cli.add_argument("--cases", type=int, required=True)
    cli.add_argument("--split", choices=("dev", "validation", "test", "challenge"), default="test")
    cli.add_argument("--seed", type=int, default=3407)
    cli.add_argument("--repeats", type=int, choices=range(1, 11), default=1)
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--resume", action="store_true")
    cli.add_argument("--epikt-run", type=Path)
    cli.add_argument("--catalog", type=Path)
    cli.add_argument("--profiles", type=int, choices=range(2, 11), default=5)
    cli.add_argument("--allow-unmapped", action="store_true",
                     help="Include unscored topics with no history in the six-arm study. No synthetic substitution.")
    cli.add_argument("--index", type=Path)
    cli.add_argument("--embedding-model", type=Path)
    args = cli.parse_args()
    if args.allow_unmapped and (args.study != "six" or not args.epikt_run):
        cli.error("--allow-unmapped requires --study six and --epikt-run.")
    if (args.cases < 1 or bool(args.epikt_run) != bool(args.catalog)
            or (args.embedding_model and not args.index)):
        cli.error("Use positive --cases, paired --epikt-run/--catalog and supply an index for embeddings.")
    asyncio.run(evaluate(args))


if __name__ == "__main__":
    main()

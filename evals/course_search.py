"""Paired retrieval evaluation on versioned SQL teaching prompts."""

import argparse
import json
from hashlib import sha256
from math import log2
from pathlib import Path
from statistics import median, quantiles
from time import monotonic

from course_content.knowledge_index import Embedder, KnowledgeIndex
from sql_lab.coach import search
from sql_lab.contracts import KnowledgeRequest


def ranking_metrics(ids, groups):
    if not groups:
        return None, None
    used, ranks = set(), []
    for rank, key in enumerate(ids[:3], 1):
        match = next((i for i, group in enumerate(groups) if key in group and i not in used), None)
        if match is not None:
            used.add(match)
            ranks.append(rank)
    ideal = sum(1 / log2(i + 2) for i in range(min(3, len(groups))))
    return (1 / ranks[0] if ranks else 0), sum(1 / log2(rank + 1) for rank in ranks) / ideal


def summarize(rows):
    positive = [r for r in rows if r["required"]]
    negative = [r for r in rows if not r["required"]]
    times = [r["elapsed_ms"] for r in rows]
    return {
        "count": len(rows), "positive": len(positive), "negative": len(negative),
        "false_hit": sum(bool(r["returned"]) for r in negative) if negative else None,
        "all_evidence": sum(r["matched"] == r["required"] for r in positive) if positive else None,
        "recall_at_3": sum(r["matched"] for r in positive) / sum(r["required"] for r in positive) if positive else None,
        "mrr_at_3": sum(r["reciprocal_rank"] for r in positive) / len(positive) if positive else None,
        "ndcg_at_3": sum(r["ndcg"] for r in positive) / len(positive) if positive else None,
        "p50_ms": round(median(times), 3),
        "p95_ms": round(quantiles(times, n=20, method="inclusive")[-1] if len(times) > 1 else times[0], 3),
    }


def evaluate(index, path, *, suite=None):
    if suite:
        from evals.extended_cases import retrieval_cases
        if suite == "v3":
            from evals.retrieval_v3 import all_queries
            cases = all_queries()
        else:
            cases = retrieval_cases(suite)
        missing = {key for case in cases for group in case["expected"] for key in group} - set(index.cards)
        if missing:
            raise ValueError(f"Rebuild the index. Missing cards: {sorted(missing)}")
    else:
        cases = json.loads(path.read_text(encoding="utf-8"))
    report = {}
    for mode in ("reviewed_cards", "keyword", "vector", "hybrid"):
        outcomes = []
        for case in cases:
            start = monotonic()
            result = search(KnowledgeRequest(query=case["query"], topic=case["topic"],
                                             mode=mode if mode != "reviewed_cards" else "keyword"),
                            None if mode == "reviewed_cards" else index)
            ids = [card["id"] for card in result["cards"]]
            groups = [set(group) for group in case["expected"]]
            hit = sum(bool(set(ids) & group) for group in groups)
            reciprocal, ndcg = ranking_metrics(ids, groups)
            outcomes.append({"case": case["id"], "kind": case["kind"], "family": case.get("family"),
                             "matched": hit,
                             "required": len(groups), "returned": ids, "reciprocal_rank": reciprocal, "ndcg": ndcg,
                             "elapsed_ms": (monotonic() - start) * 1000})
        report[mode] = {"rows": outcomes, "summary": summarize(outcomes), "groups": {}}
        for kind in sorted({case["kind"] for case in cases}):
            report[mode]["groups"][kind] = summarize([r for r in outcomes if r["kind"] == kind])
    return {"manifest": index.manifest, "suite": suite or path.name, "cases": len(cases),
            "cases_sha256": sha256(json.dumps(cases, sort_keys=True).encode()).hexdigest(), "reports": report}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--model", required=True)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--suite", choices=("course", "tutor", "v3"))
    options.add_argument("--cases", type=Path, default=Path(__file__).with_name("course_search_cases.json"))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    index = KnowledgeIndex(args.index, Embedder(args.model))
    if index.embedder is None:
        parser.error("the embedding model must match the index")
    try:
        report = evaluate(index, args.cases, suite=args.suite)
    finally:
        index.close()
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(json.dumps({mode: result["groups"] for mode, result in report["reports"].items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()

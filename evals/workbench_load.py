"""Local, synthetic ASGI load check. No provider, network socket or live database."""

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
from pathlib import Path
from statistics import median, quantiles
import random
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

import httpx

from api.catalog import Catalog, DEFAULT_CATALOG
from api.main import create_app
from api.recommend import Recommender
from course_content.sql_tasks import _get_task
from sql_lab import workbench
from tutor.agent import TutorAgent


def stats(values):
    if not values:
        return {"n": 0, "p50_ms": None, "p95_ms": None, "p99_ms": None}
    if len(values) == 1:
        return {"n": 1, "p50_ms": round(values[0], 2), "p95_ms": None, "p99_ms": None}
    points = quantiles(values, n=100, method="inclusive")
    return {"n": len(values), "p50_ms": round(median(values), 2),
            "p95_ms": round(points[94], 2), "p99_ms": round(points[98], 2)}


def phase_stats(records):
    summary = {}
    for phase in sorted({r["phase"] for r in records}):
        rows = [r for r in records if r["phase"] == phase]
        summary[phase] = {key: stats([r[key] for r in rows if r[key] is not None])
                          for key in ("queue", "execution", "total")}
        summary[phase]["failures"] = [r["failure"] for r in rows if not r["success"]]
    return summary


def compare_batches(records):
    """Matched ASGI observations. Retain failures and report same-task changes only."""
    comparisons = {}
    for phase in ("cold", "warm"):
        def index(name):
            rows = [r for r in records if r["phase"] == name]
            result = {(r["iteration"], r["user"], r["task"]): r for r in rows}
            if not result or len(result) != len(rows):
                raise ValueError("Missing or repeated load observation.")
            return result
        active, prior = index(phase), index("sequential_"+phase)
        if active.keys() != prior.keys():
            raise ValueError("Unpaired batch comparison.")
        pairs = [(active[k], prior[k]) for k in active if active[k]["success"] and prior[k]["success"]]
        comparisons[phase] = {"assigned": len(active), "successful_pairs": len(pairs),
                              "faster": sum(a["total"] < b["total"] for a, b in pairs),
                              "paired_total_delta_ms": stats([a["total"]-b["total"] for a, b in pairs])}
    return comparisons


async def exercise(users=6, repeats=1, *, seed=3407, compare_batching=False):
    tasks = ("left_join_counts", "order_top", "sum_totals", "reading_band", "both_terms", "online_total")
    if not 1 <= users <= 12 or not 1 <= repeats <= 8:
        raise ValueError("Use 1..12 users and 1..8 repeats.")
    if compare_batching and repeats > 5:
        raise ValueError("Use at most five repeats in the four-arm per-session run limit.")
    labels = ["cold", "warm"]
    if compare_batching:
        labels += ["sequential_cold", "sequential_warm"]
    rng = random.Random(seed)
    with TemporaryDirectory() as tmp, patch.dict("os.environ", {
            "QUERYSTEP_DIAGNOSTICS_ENABLED": "0", "QUERYSTEP_COACH_ENABLED": "0",
            "QUERYSTEP_SECURE_COOKIE": "0"}):
        app = create_app(database_url=f"sqlite:///{Path(tmp) / 'load.db'}",
                         catalog=Catalog.load(DEFAULT_CATALOG), recommender=Recommender(), tutor=TutorAgent(None))
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(app.router.lifespan_context(app))
            clients = []
            for _ in range(users):
                client = await stack.enter_async_context(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://testserver"))
                (await client.post("/api/session")).raise_for_status()
                clients.append(client)

            async def submit(i, client, phase, iteration):
                task = _get_task(tasks[(iteration + i) % len(tasks)])
                started = monotonic()
                submit = await client.post(f"/api/sql/tasks/{task.id}/runs", json={
                    "sql": task.reference_sql, "action": "check", "idempotency_key": f"load-{phase}-{iteration}-{i:02d}"})
                identifier = submit.raise_for_status().json()["id"]
                async with asyncio.timeout(90):
                    while True:
                        response = await client.get(f"/api/sql/runs/{identifier}")
                        run = response.raise_for_status().json()
                        if run["status"] not in {"running", "queued"}:
                            break
                        await asyncio.sleep(.05)
                result = run["result"] or {}
                check = result.get("check", {})
                passed = run["status"] == "completed" and check.get("passed") is True
                metrics = result.get("metrics", {})
                return {"success": passed, "failure": None if passed else check.get("message", run["status"]),
                        "queue": metrics.get("queue_wait_ms"), "execution": metrics.get("attempt_elapsed_ms"),
                        "total": round((monotonic() - started) * 1000, 2), "iteration": iteration,
                        "user": i, "task": task.id, "phase": phase}

            records = []
            for iteration in range(repeats):
                phases = labels.copy()
                if repeats > 1:
                    rng.shuffle(phases)
                for phase in phases:
                    with workbench._reference_lock:
                        workbench._references.clear()
                    if phase.endswith("warm"):
                        # Preload only server-owned reference results. No student
                        # query or HTTP response is cached. Exclude preload time.
                        for index in range(min(users, len(tasks))):
                            task = _get_task(tasks[(iteration+index) % len(tasks)])
                            for scenario in workbench.SCENARIOS:
                                value = await asyncio.to_thread(workbench._reference_result, task, scenario, 0, None)
                                if value["status"] != "ok":
                                    raise RuntimeError("Preload failed.")
                    with patch.object(workbench, "_BATCH_REMAINING", not phase.startswith("sequential_")):
                        records.extend(await asyncio.gather(
                            *(submit(i, c, phase, iteration) for i, c in enumerate(clients))))
    return {"users": users, "repeats": repeats, "rounds": phase_stats(records), "records": records, "seed": seed,
            "batch_minus_sequential": compare_batches(records) if compare_batching else None,
            "environment": "Synthetic ASGI SQLite. 2 workers. 50 ms polling. Paired reference cache empty/preloaded. "
                           "Warm preload costs excluded. Seeded phase order per repeat."}


async def lab_startup(repeats):
    from sql_lab.client import open_lab

    # Identical, read-only metadata call, isolated from SQLite work.
    rows = []
    for i in range(repeats):
        start = monotonic()
        async with open_lab("workbench") as lab:
            for phase in ("start_and_first", "reuse"):
                value = await lab.call("workbench", "describe_sql_task", {"task_id": "order_top"})
                elapsed = (monotonic()-start)*1000
                if value["id"] != "order_top":
                    raise RuntimeError("Unexpected MCP output.")
                rows.append({"iteration": i, "phase": phase, "ms": round(elapsed, 3)})
                start = monotonic()
    return {"records": rows, **{phase: stats([r["ms"] for r in rows if r["phase"] == phase])
                                for phase in ("start_and_first", "reuse")}}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--users", type=int, choices=range(1, 13), default=6)
    cli.add_argument("--repeats", type=int, choices=range(1, 9), default=1)
    cli.add_argument("--compare-batching", action="store_true", help="Match sequential and batched checks, cold and warm")
    cli.add_argument("--matrix", action="store_true", help="Test 1/3/6 users and MCP startup independently")
    cli.add_argument("--output", type=Path)
    opts = cli.parse_args()
    if opts.matrix:
        result = {"asgi": [asyncio.run(exercise(n, opts.repeats, compare_batching=opts.compare_batching)) for n in (1, 3, 6)],
                  "mcp": asyncio.run(lab_startup(opts.repeats))}
    else:
        result = asyncio.run(exercise(opts.users, opts.repeats, compare_batching=opts.compare_batching))
    if opts.output:
        with opts.output.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2, allow_nan=False)
    else:
        print(json.dumps(result, indent=2))
    checks = result["asgi"] if opts.matrix else [result]
    if any(not row["success"] for item in checks for row in item["records"]):
        raise SystemExit("Load failures recorded. Inspect the output before drawing conclusions.")

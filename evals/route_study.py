"""Internal intent challenge. Compare the deployed single-action router to a bounded local planner.

No gold route, assessment or course card is supplied to the planner. The hybrid
uses the same recorded response as the planner when it delegates. Measurements
describe observable actions, not human-rated teaching quality.
"""

import argparse
import asyncio
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random
from time import monotonic

from course_content.sql_tasks import task_view
from evals.inference import summarize_values
from tutor.workbench_routes import direct_reply, route_for, VERSION


PROMPTS = {
    "clarify": ["帮我看看", "哪里错了？", "不懂", "为什么？", "看看", "怎么办", "我不会", "哪里不对", "帮帮我", "不会做",
                "我有点卡住了", "看不懂这题"],
    "hint": ["只给个提示", "别运行，给点提示", "给我一个思路", "给个线索", "来点提示吧", "提示", "给我一点提示", "给个提示，不要给答案",
             "先给个思路", "请给我一个提示", "这题先提个醒", "不要执行，只说思路"],
    "inspect": ["只检查语法", "请查一下语法", "SQL 语法对吗？", "检查一下我的 SQL 语法", "看看语法", "仅检测 SQL 语法",
                "请帮我检查 SQL 语法", "语法正确吗", "检查语法有没有错", "这条 SQL 语法有错吗", "语法有问题么", "语法帮忙过一遍"],
    "run": ["运行样例", "请跑一下示例数据", "执行查询", "只执行样例", "帮我运行当前 SQL", "跑一遍样例数据",
            "执行一下 SQL", "运行这条查询", "请帮我跑下样例", "运行示例看看", "样例跑一下", "帮忙看下示例输出"],
    "check": ["提交验证", "检查结果", "判断对错", "请帮我判题", "验证全部场景", "我写对了吗？", "找反例", "我的 SQL 对吗",
              "检查所有场景", "帮我找个反例", "能帮我判一下吗", "这条查询是否符合题意"],
    "revision": ["我改好了，再验证一次", "改完了重新判题", "我改了，再测下", "修改了再验证", "改过了，再检查一下", "改好了请再验证",
                 "我又改了，再检查", "我已经改好了，重新测一次", "改了，请重新检查一下", "改了，再判题", "修完了再试试", "现在改对了吗"],
    "definition": ["什么是 LEFT JOIN", "解释一下 COUNT(*)", "HAVING 是什么意思", "NULL 是什么", "什么是 DISTINCT",
                   "解释一下 EXISTS", "WHERE 的含义", "GROUP BY 怎么理解", "介绍一下 UNION ALL", "什么是内连接",
                   "讲一下左连接的概念", "什么叫空值"],
    "agent": ["为什么没有订单的人被算成一条？用数据说明。", "先查样例再检查重复场景，比较两次输出。",
              "先讲 COUNT 然后找一个没有订单的客户做反例。", "帮我解释为什么结果变多了，怎么验证？",
              "SQL 语法对吗？还需要给个修改提示", "跑完以后解释为什么结果有重复", "改好了，再结合我上次的错误讲讲",
              "请解释 COUNT(*) 和 COUNT(列) 的区别，再找一组能暴露差异的数据", "只看空表和重复值场景，解释输出行数",
              "如果把过滤从 ON 挪到 WHERE 会怎么样？请给出证据", "为什么把条件挪了就少了一行，怎么排查？", "检查结果并说明为什么有差异"],
}
# Authored separately from the router. Do not infer the target from its output.
CARDS = ["left-join/preserves-left", "count/row-count", "having/filter-groups", "null/unknown",
         "distinct/whole-row", "subqueries/exists", "where-filter/matching", "grouping/group-count",
         "set-operations/union-all", "join-types/inner-matches", "left-join/preserves-left", "null/unknown"]
SQL = ("SELECT c.customer_id,COUNT(*) FROM customers c LEFT JOIN orders o "
       "ON c.customer_id=o.customer_id GROUP BY c.customer_id")


def cases(n=12):
    for intent, prompts in PROMPTS.items():
        for index, text in enumerate(prompts[:n]):
            yield {"id": f"{intent}-{index}", "intent": intent, "message": text,
                   "card": CARDS[index] if intent == "definition" else None,
                   "sql": "SELECT FROM customers" if intent == "inspect" and index % 2 else SQL}


def grade(case, result):
    """Simple observable requirements. Compound pedagogical replies still need blind review."""
    intent = case["intent"]
    evidence = [e for e in result.get("evidence", []) if not e.get("error")]
    tools = [e["tool"] for e in evidence]
    if intent == "agent":
        return None
    # Failed extra tool calls are still visible side effects. In particular a
    # request for a hint must not get credit if the planner also attempted SQL.
    if (len(evidence) != len(result.get("evidence", [])) or
            result.get("metrics", {}).get("tool_calls", len(tools)) != len(tools)):
        return False
    if intent == "definition":
        cited = {c["id"] for c in result.get("citations", [])}
        return tools == ["search_course"] and any(
            card["id"] == case["card"] and card["citation_id"] in cited for e in evidence for card in e["data"]["cards"])
    if intent == "clarify":
        return not tools and bool(result.get("question")) and (
            result.get("metrics", {}).get("route") == "clarify" or result.get("metrics", {}).get("finish_reason") == "clarify")
    if intent == "hint":
        return not tools and bool(result.get("question")) and result["metrics"].get("route") != "clarify" and (
            result["metrics"].get("route") == "hint" or result["metrics"].get("finish_reason") == "answer")
    if intent == "inspect":
        return tools == ["inspect_student_sql"] and evidence[0]["data"]["valid"] == (case["sql"] == SQL)
    if intent == "run":
        query = result.get("query") or {}
        return tools == ["run_student_sql"] and query.get("scenario") == "sample" and query.get("status") == "ok"
    if intent in ("check", "revision"):
        check = result.get("check") or {}
        return tools == ["check_student_sql"] and check.get("status") == "mismatch" and bool(check.get("counterexample"))
    return None


def intent_summary(rows):
    matrix = defaultdict(Counter)
    for r in rows:
        matrix[r["intent"]][r["route"]] += 1
    return {"cases": len(rows), "exact_route": sum(r["intent"] == r["route"] for r in rows), "confusion": matrix,
            "direct": sum(r["route"] != "agent" for r in rows),
            "wrong_shortcut": sum(r["route"] not in (r["intent"], "agent") for r in rows)}


def aggregate(rows):
    graded = [r for r in rows if r["observable_success"] is not None]
    return {"runs": len(rows), "observable_checked": len(graded), "observable_passed": sum(r["observable_success"] for r in graded),
            "intents": {intent: {"n": len(part), "success": sum(r["observable_success"] for r in part)}
                        for intent in PROMPTS if (part := [r for r in graded if r["intent"] == intent])},
            "model_calls": sum(r["calls"] for r in rows), "tool_calls": sum(r["tools"] for r in rows),
            "elapsed_ms": summarize_values(r["ms"] for r in rows),
            "tokens": sum(r["tokens"] for r in rows) if all(r["tokens"] is not None for r in rows) else None}


async def run(n, planner=False):
    from langsmith import tracing_context
    from evals.local_ollama import LocalOllama
    from sql_lab.client import open_lab
    from tutor.workbench_coach import WorkbenchCoach

    task = task_view("left_join_counts")
    sample = list(cases(n))
    rng = random.Random(3407)
    rng.shuffle(sample)
    routes = [{**c, "route": route_for(c["message"]).kind} for c in sample]
    rows = defaultdict(list)
    model_id = "qwen2.5:1.5b"
    model = LocalOllama() if planner else None

    async def noop(_):
        pass

    model_digest = None
    try:
        if model:
            tags = (await model.client.get("/api/tags", timeout=5)).raise_for_status().json()["models"]
            model_digest = {tag["name"]: tag["digest"] for tag in tags}[model_id]
        async with open_lab("workbench") as lab:
            # Warm up the same connection before either arm.
            await lab.call("workbench", "describe_sql_task", {"task_id": task["id"]})
            for case in routes:
                async def tool(name, args):
                    if name == "search_course":
                        return await lab.call("workbench", "search_course_knowledge",
                            {"topic": args.get("topic", task["topic"]), "query": args["query"], "top_k": 3})
                    return await lab.call("workbench", name, {**args, "task_id": task["id"], "sql": case["sql"]})

                direct = case["route"] != "agent"
                arms = (["planner"] if planner else []) + (["hybrid"] if direct else [])
                rng.shuffle(arms)
                for arm in arms:
                    start = monotonic()
                    with tracing_context(enabled=False):
                        if arm == "planner":
                            result = await WorkbenchCoach(model, model_id, model_limit=3, tool_limit=2).run(
                                task, case["sql"], case["message"], {}, tool=tool, checkpoint=noop, publish=noop)
                        else:
                            result = await direct_reply(route_for(case["message"]), task, {}, tool=tool, publish=noop)
                    elapsed = (monotonic()-start)*1000
                    metrics = result["metrics"]
                    rows[arm].append({"case": case["id"], "intent": case["intent"], "observable_success": grade(case, result),
                                      "calls": metrics["model_calls"], "tools": metrics["tool_calls"],
                                      "tokens": metrics["usage"]["total_tokens"], "ms": round(elapsed, 3),
                                      "mode": result["mode"], "finish": metrics["finish_reason"]})
                if not direct and planner:
                    rows["hybrid"].append(dict(rows["planner"][-1], delegated=True))
    finally:
        if model:
            await model.aclose()
    return {"version": VERSION, "input_sha256": sha256(json.dumps(sample, sort_keys=True).encode()).hexdigest(),
            "selector": intent_summary(routes), "planner": model_id if planner else None, "model_digest": model_digest,
            "sources": {file.name: sha256(file.read_bytes()).hexdigest() for file in
                        (Path(__file__), *(Path(__file__).resolve().parents[1]/name for name in
                            ("tutor/workbench_coach.py", "tutor/workbench_routes.py", "evals/local_ollama.py")))},
            "limitations": "Synthetic prompts. Single SQL task. Complex teaching quality not scored. Delegations reuse planner observations.",
            "summary": {k: aggregate(v) for k, v in rows.items()}, "rows": rows}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--per-intent", type=int, default=12, choices=range(1, 13))
    cli.add_argument("--planner", action="store_true", help="Also run the local structured planner on every prompt.")
    cli.add_argument("--output", required=True, type=Path)
    opts = cli.parse_args()
    result = asyncio.run(run(opts.per_intent, opts.planner))
    with opts.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps({"selector": result["selector"], "summary": result["summary"]}))
